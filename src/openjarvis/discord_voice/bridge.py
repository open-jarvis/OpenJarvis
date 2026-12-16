"""Discord bot that holds voice calls with one user.

Flow of a call: join the configured voice channel, DM the user a link when
ringing, then listen to that user only. Each utterance is transcribed; ones
that start with the wake word go to the agent and the reply is spoken back.
Talking over Jarvis pauses him; he stops for a command and carries on for
anything not addressed to him. Discord delivers every speaker as a separate
stream, so his own voice never reaches the recognizer.
"""

from __future__ import annotations

import asyncio
import io
import logging
import queue
import threading
import time
from concurrent.futures import Future
from contextlib import nullcontext
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, List, Optional

from openjarvis.cli._voice_chat import (
    VoiceSession,
    _split_for_speech,
    is_affirmative,
)
from openjarvis.discord_voice import DiscordVoiceError, dave
from openjarvis.discord_voice.audio import discord_to_stt, tts_to_discord
from openjarvis.discord_voice.calendar_calls import (
    CallLog,
    due_events,
    fetch_upcoming,
    in_quiet_hours,
)
from openjarvis.discord_voice.conversation import (
    COMMAND,
    HANG_UP,
    HUSH,
    IGNORE,
    WAKE,
    CallConversation,
    confirmation_speech,
    speakable,
    voice_query,
)
from openjarvis.discord_voice.segmenter import UtteranceSegmenter
from openjarvis.engine.streaming import (
    ReplyStream,
    SentenceChunker,
    stream_reply_to,
)
from openjarvis.snapshot.pin import ConversationPin, conversation_turn
from openjarvis.snapshot.service import get_snapshot_service, start_snapshot_service

logger = logging.getLogger(__name__)

# Events are due anywhere in the ``call_minutes_before`` window, so a
# one-minute poll rings at most a minute later and halves the Google calls.
_CALENDAR_POLL_SECONDS = 60
_CONFIRM_ANSWER_SECONDS = 30
# An approval waits for the reply spoken so far; it gives up (and denies) only
# when the speaker made no progress for this long.
_CONFIRM_STALL_SECONDS = 30
_WAIT_POLL_SECONDS = 0.1
_clock = time.monotonic  # patched in tests
_SEGMENT_POLL_SECONDS = 0.05  # end-of-speech check; adds half of this on average


def _secs(end: Optional[float], start: Optional[float]) -> str:
    """Format ``end - start`` for timing logs; "n/a" when either is unknown."""
    if end is None or start is None:
        return "n/a"
    return f"{end - start:.2f}s"


def call_engine_options(dv: Any) -> dict[str, Any]:
    """Engine options for agents answering on a call: the thinking switch."""
    return {"chat_template_kwargs": {"enable_thinking": bool(dv.thinking)}}


class CallEngine:
    """Engine proxy that adds per-call request options (the thinking switch).

    Wrapping the engine keeps the agents' engine-option allowlist untouched;
    everything else is delegated to the wrapped engine.
    """

    def __init__(self, engine: Any, options: dict[str, Any]) -> None:
        self._inner = engine
        self._options = options

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def _merge(self, kwargs: dict[str, Any]) -> dict[str, Any]:
        return {**self._options, **kwargs}

    def generate(self, messages: Any, **kwargs: Any) -> Any:
        return self._inner.generate(messages, **self._merge(kwargs))

    def stream(self, messages: Any, **kwargs: Any) -> Any:
        return self._inner.stream(messages, **self._merge(kwargs))

    def stream_full(self, messages: Any, **kwargs: Any) -> Any:
        return self._inner.stream_full(messages, **self._merge(kwargs))


class _StreamedReply:
    """One call answer on its way from the agent thread to the speaker.

    The agent thread feeds :attr:`stream`; sentence pieces reach
    :attr:`pieces` on the event loop, where ``_say_stream`` speaks them.
    ``None`` ends the reply; a :class:`threading.Event` in the queue is a
    sync point the speaker sets once everything queued before it has played.
    """

    def __init__(
        self, loop: asyncio.AbstractEventLoop, pieces: "asyncio.Queue[Any]"
    ) -> None:
        self._loop = loop
        self.pieces = pieces
        self._chunker = SentenceChunker(self._put)
        self.stream = ReplyStream(self._chunker.feed)
        self._lock = threading.Lock()
        self._sync_points: set[threading.Event] = set()
        self._speaker_done = False
        self._stalled = False
        self._last_progress = _clock()

    def _put(self, item: Any) -> None:
        # Runs under ReplyStream's lock on the agent thread: must not block.
        try:
            self._loop.call_soon_threadsafe(self.pieces.put_nowait, item)
        except RuntimeError:  # the loop closed: the bot is shutting down
            pass

    def finish(self, content: Optional[str]) -> None:
        """Agent thread: the agent is done; queue what was not streamed, then
        the end. ``content`` is None when the agent failed."""
        try:
            if content is not None:
                self._chunker.flush()
                rest = speakable(self.stream.remainder(content))
                if rest:
                    for part in _split_for_speech(rest):
                        self._put(part)
                elif not speakable(self.stream.text):
                    self._put("Done.")
        finally:
            self._put(None)

    def mark_progress(self) -> None:
        """Event loop: a piece started or finished playing."""
        self._last_progress = _clock()

    def speaker_done(self) -> None:
        """Event loop: the speaker stopped; nothing more of this reply plays,
        so sync points it will never reach are released."""
        with self._lock:
            self._speaker_done = True
            points, self._sync_points = self._sync_points, set()
        for point in points:
            point.set()

    def wait_until_spoken(self) -> bool:
        """Agent thread: let everything said so far play before a question.

        Called from the approval callback, so no more text is written
        meanwhile. A sync point is queued after the text so far (a half
        sentence is flushed first) and the speaker sets it once that text has
        played. Long speech is waited out while pieces keep playing. Returns
        False when the speaker made no progress for ``_CONFIRM_STALL_SECONDS``;
        the reply then counts as stuck for the rest of the turn.
        """
        self._chunker.flush()
        point = threading.Event()
        with self._lock:
            if self._speaker_done:
                return True
            if self._stalled:
                return False
            self._sync_points.add(point)
            self._last_progress = _clock()
            self._put(point)
        while not point.wait(_WAIT_POLL_SECONDS):
            if _clock() - self._last_progress > _CONFIRM_STALL_SECONDS:
                with self._lock:
                    if point.is_set():
                        return True
                    self._stalled = True
                    self._sync_points.discard(point)
                return False
        return True


def _snowflake(value: str, name: str) -> int:
    try:
        return int(str(value).strip())
    except ValueError:
        raise DiscordVoiceError(
            f"[discord_voice] {name} must be a numeric Discord ID"
        ) from None


@dataclass
class _Call:
    conversation: CallConversation
    segmenter: UtteranceSegmenter
    vc: Any = None
    # (wav, monotonic time the speech began)
    utterances: "asyncio.Queue[tuple[bytes, float]]" = field(
        default_factory=asyncio.Queue
    )
    user_joined: asyncio.Event = field(default_factory=asyncio.Event)
    ended: asyncio.Event = field(default_factory=asyncio.Event)
    speak_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    confirm_answers: "queue.Queue[str]" = field(default_factory=queue.Queue)
    awaiting_confirmation: bool = False
    # When the current approval question started (monotonic).
    confirm_asked_at: float = 0.0
    busy: bool = False
    cut: bool = False
    # Counts barge-ins on a streamed reply: it stops for good once this
    # changes, even though the next ``_say`` resets ``cut``.
    cuts: int = 0
    # A streamed reply has started playing and has not finished.
    reply_speaking: bool = False
    # The answer being spoken while the agent writes it.
    reply: Optional[_StreamedReply] = None
    paused_for_user: bool = False
    heard_audio: bool = False
    speech_started_at: float = 0.0
    agent: Any = None
    # The agent's UserConfirmation; each request is scoped with it.
    approvals: Any = None
    history: List[Any] = field(default_factory=list)
    pin: ConversationPin = field(default_factory=ConversationPin)
    snapshot_ready: Optional[Future] = None

    def user_started_speaking(self) -> None:
        self.speech_started_at = time.monotonic()
        self.pause_for_user()

    def hear(self, wav: bytes) -> None:
        """Queue a finished utterance with the time it began.

        The segmenter announces an utterance's start before it ends, and the
        next one cannot start before that, so ``speech_started_at`` is this
        utterance's start.
        """
        self.utterances.put_nowait((wav, self.speech_started_at))

    def pause_for_user(self) -> None:
        """The user started talking over Jarvis: hold the reply."""
        if self.vc is not None and self.vc.is_playing():
            self.vc.pause()
            self.paused_for_user = True

    def resume(self) -> None:
        if self.paused_for_user and self.vc is not None and self.vc.is_paused():
            self.vc.resume()
        self.paused_for_user = False

    def stop_speaking(self, *, reply: bool = True) -> None:
        """Stop the audio now, and the rest of a streamed reply that has
        started speaking. ``reply=False`` stops only what is playing (an
        approval question). A reply not yet started is no barge-in: it is
        still spoken after, say, "Yes?" or "One moment"."""
        self.cut = True
        if reply and self.reply_speaking:
            self.cuts += 1
        self.paused_for_user = False
        if self.vc is not None and (self.vc.is_playing() or self.vc.is_paused()):
            self.vc.stop()


class DiscordVoiceBridge:
    def __init__(self, config: Any, *, test_call: str = "") -> None:
        import discord

        dv = config.discord_voice
        self.config = config
        self.dv = dv
        self.guild_id = _snowflake(dv.guild_id, "guild_id")
        self.channel_id = _snowflake(dv.voice_channel_id, "voice_channel_id")
        self.user_id = _snowflake(dv.user_id, "user_id")
        self.channel_url = (
            f"https://discord.com/channels/{self.guild_id}/{self.channel_id}"
        )
        self.voice = VoiceSession(config)
        self.call_log = CallLog()
        self._test_call = test_call
        self._call: Optional[_Call] = None
        self._system: Any = None
        self._calendar_task: Optional[asyncio.Task] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None

        intents = discord.Intents.default()  # guilds + voice states + DMs
        self.client = discord.Client(intents=intents)
        self.client.event(self.on_ready)
        self.client.event(self.on_voice_state_update)

    # -- lifecycle -------------------------------------------------------------

    def run(self, token: str) -> None:
        check_dave_compat()
        _ensure_opus()
        self.client.run(token, log_handler=None)

    async def on_ready(self) -> None:
        import discord

        self._loop = asyncio.get_running_loop()
        guild = self.client.get_guild(self.guild_id)
        channel = guild.get_channel(self.channel_id) if guild else None
        if guild is None or not isinstance(channel, discord.VoiceChannel):
            logger.error(
                "Bot cannot see voice channel %s in server %s; check the IDs "
                "in [discord_voice] and that the bot was invited.",
                self.channel_id,
                self.guild_id,
            )
            await self.client.close()
            return
        logger.info("Connected as %s; voice channel #%s", self.client.user, channel)
        self.voice.warm_up()
        try:
            start_snapshot_service(self.config)
        except Exception as exc:  # noqa: BLE001 - calls work without it
            logger.warning("snapshot service not started: %s", type(exc).__name__)
        if self._system is None:
            self._system = await asyncio.to_thread(self._build_system)
            await asyncio.to_thread(self._warm_prompt_cache)
        if self._calendar_task is None and self.dv.call_minutes_before > 0:
            self._calendar_task = asyncio.create_task(self._calendar_loop())
        if self._test_call:
            text, self._test_call = self._test_call, ""
            self._start_call(text, ring=True)

    async def on_voice_state_update(self, member: Any, before: Any, after: Any) -> None:
        if member.id != self.user_id:
            return
        was_in = before.channel is not None and before.channel.id == self.channel_id
        is_in = after.channel is not None and after.channel.id == self.channel_id
        if is_in and not was_in:
            if self._call is not None:
                self._call.user_joined.set()
            else:
                self._start_call(
                    f"Hi, I'm listening. Say {self.dv.wake_word}, then your question.",
                    ring=False,
                )
        elif was_in and not is_in and self._call is not None:
            logger.info("User left the voice channel; ending the call")
            self._call.ended.set()

    # -- calls -----------------------------------------------------------------

    def _start_call(self, intro: str, *, ring: bool) -> None:
        if self._call is not None:
            return
        call = _Call(
            conversation=CallConversation(self.dv.wake_word, self.dv.follow_up_seconds),
            segmenter=UtteranceSegmenter(),
        )
        service = get_snapshot_service()
        if service is not None:
            try:
                call.snapshot_ready = service.refresh_soon()
            except Exception as exc:  # noqa: BLE001
                logger.warning("snapshot refresh failed: %s", type(exc).__name__)
        self._call = call
        asyncio.create_task(self._run_call(call, intro, ring))

    async def _run_call(self, call: _Call, intro: str, ring: bool) -> None:
        from discord.ext import voice_recv

        poller: Optional[asyncio.Task] = None
        try:
            channel = self.client.get_channel(self.channel_id)
            call.vc = await channel.connect(cls=voice_recv.VoiceRecvClient)
            if self.user_id not in channel.voice_states:
                if not ring:
                    return
                await self._dm(f"📞 Jarvis is calling: {intro}\n{self.channel_url}")
                try:
                    await asyncio.wait_for(
                        call.user_joined.wait(), timeout=self.dv.join_timeout_seconds
                    )
                except asyncio.TimeoutError:
                    await self._dm(f"Missed call: {intro}")
                    return
            loop = asyncio.get_running_loop()
            call.segmenter = UtteranceSegmenter(
                on_speech_start=lambda: loop.call_soon_threadsafe(
                    call.user_started_speaking
                )
            )
            dave.harden_receive()
            self._listen(call)
            poller = asyncio.create_task(self._poll_segmenter(call))
            await self._wait_for_e2ee(call)
            await self._say(call, intro)
            await self._converse(call)
        except Exception:
            logger.exception("Call failed")
        finally:
            call.ended.set()
            if poller is not None:
                poller.cancel()
            if call.vc is not None:
                # Frames that failed to decrypt are gaps in what we heard.
                logger.info(
                    "Audio: %s", dave.describe(call.vc._connection, self.user_id)
                )
                try:
                    await call.vc.disconnect(force=True)
                except Exception:  # noqa: BLE001
                    logger.debug("Disconnect failed", exc_info=True)
            self._call = None
            logger.info("Call ended")

    async def _wait_for_e2ee(self, call: _Call, timeout: float = 10.0) -> None:
        """Wait until the user is in the DAVE group, so they can hear us.

        When the user joins, Discord re-keys the call. Audio sent before that
        finishes is encrypted with keys their client never gets: silence.
        """
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline and not call.ended.is_set():
            ready, members = dave.status(call.vc._connection)
            if ready is None or (ready and self.user_id in members):
                break
            await asyncio.sleep(0.2)
        else:
            logger.warning("E2EE not ready for the user after %.0fs", timeout)
        logger.info("E2EE: %s", dave.describe(call.vc._connection, self.user_id))
        await asyncio.sleep(0.5)  # let the user's client apply the new keys

    def _listen(self, call: _Call) -> None:
        loop = asyncio.get_running_loop()
        call.vc.listen(_make_sink(call, self.user_id, loop))
        dave.install(call.vc)

    async def _poll_segmenter(self, call: _Call) -> None:
        while not call.ended.is_set():
            if call.vc.is_connected() and not call.vc.is_listening():
                # The receive thread died: without this the call goes deaf
                # after the first exchange.
                logger.warning("Voice receive stopped; listening again")
                try:
                    self._listen(call)
                except Exception:  # noqa: BLE001
                    logger.exception("Could not restart voice receive")
            wav = call.segmenter.poll(time.monotonic())
            if wav:
                call.hear(wav)
            await asyncio.sleep(_SEGMENT_POLL_SECONDS)

    async def _next_utterance(
        self, call: _Call, timeout: float
    ) -> Optional[tuple[bytes, float]]:
        getter = asyncio.ensure_future(call.utterances.get())
        ender = asyncio.ensure_future(call.ended.wait())
        done, pending = await asyncio.wait(
            {getter, ender}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED
        )
        for task in pending:
            task.cancel()
        return getter.result() if getter in done else None

    async def _converse(self, call: _Call) -> None:
        started = time.monotonic()
        idle_seconds = max(30, self.dv.idle_minutes * 60)
        limit_seconds = max(60, self.dv.max_call_minutes * 60)
        while not call.ended.is_set():
            remaining = limit_seconds - (time.monotonic() - started)
            if remaining <= 0:
                await self._say(call, "We've reached the call time limit. Goodbye.")
                return
            utterance = await self._next_utterance(call, min(idle_seconds, remaining))
            if call.ended.is_set():
                return
            if utterance is None:
                if call.busy or call.awaiting_confirmation:
                    continue
                await self._say(
                    call, "I'll hang up now. Join the channel again if you need me."
                )
                return
            wav, began = utterance
            speech_ended = time.monotonic()
            heard = await asyncio.to_thread(self._transcribe, wav)
            logger.info("Heard (STT %.2fs): %r", time.monotonic() - speech_ended, heard)
            if call.awaiting_confirmation:
                if began < call.confirm_asked_at:
                    # Begun before the question (e.g. over the reply): no answer.
                    logger.info("Ignored: began before the confirmation question")
                    call.resume()
                    continue
                call.stop_speaking(reply=False)
                call.confirm_answers.put(heard)
                continue
            # Judge the follow-up window by when the user began talking, so a
            # long sentence or slow transcription does not push it past the end.
            started_at = began or time.monotonic()
            decision = call.conversation.decide(heard, started_at)
            if decision.kind == IGNORE:
                if heard:
                    logger.info("Ignored: no wake word and no follow-up window open")
                call.resume()
                continue
            call.stop_speaking()
            if decision.kind == WAKE:
                await self._say(call, "Yes?")
                call.conversation.open_follow_up(time.monotonic())
            elif decision.kind == HUSH:
                continue
            elif decision.kind == HANG_UP:
                await self._say(call, "Goodbye.")
                return
            elif decision.kind == COMMAND:
                if call.busy:
                    await self._say(call, "One moment, I'm still on the last request.")
                    continue
                call.busy = True
                asyncio.create_task(
                    self._answer(call, decision.text, speech_ended=speech_ended)
                )

    async def _answer(
        self, call: _Call, command: str, *, speech_ended: Optional[float] = None
    ) -> None:
        """Run the agent and speak its answer while it is still being written."""
        reply = _StreamedReply(asyncio.get_running_loop(), asyncio.Queue())
        call.reply = reply
        cuts = call.cuts
        speaker = asyncio.create_task(self._speak_reply(call, reply))
        try:
            agent_started = time.monotonic()
            try:
                await asyncio.to_thread(self._run_streamed, call, command, reply)
            except Exception:
                logger.exception("Agent turn failed")
                # The worker queued the end already; this covers a worker
                # that never ran. What was queued before still plays.
                reply.pieces.put_nowait(None)
                await speaker
                if not call.ended.is_set():
                    await self._say(call, "Sorry, something went wrong with that.")
                return
            agent_done = time.monotonic()
            first_audio = await speaker
            if not call.ended.is_set():
                logger.info(
                    "Turn timing: agent %.2fs, agent start to first audio %s, "
                    "speech end to first audio %s",
                    agent_done - agent_started,
                    _secs(first_audio, agent_started),
                    _secs(first_audio, speech_ended),
                )
                if call.cuts == cuts:
                    call.conversation.open_follow_up(time.monotonic())
        finally:
            if call.reply is reply:
                call.reply = None
            call.busy = False

    async def _speak_reply(self, call: _Call, reply: _StreamedReply) -> Optional[float]:
        try:
            return await self._say_stream(
                call, reply.pieces, on_progress=reply.mark_progress
            )
        except Exception:
            logger.exception("Speaking the answer failed")
            return None
        finally:
            reply.speaker_done()

    # -- speech ----------------------------------------------------------------

    def _transcribe(self, wav: bytes) -> str:
        backend = self.voice.get_stt_backend()
        if backend is None:
            logger.error("No speech-to-text backend available")
            return ""
        kwargs: dict[str, Any] = {
            "format": "wav",
            "language": self.voice.get_stt_language(),
        }
        if getattr(backend, "supports_hotwords", False):
            kwargs["hotwords"] = self.dv.wake_word
        try:
            return backend.transcribe(wav, **kwargs).text.strip()
        except Exception:
            logger.exception("Transcription failed")
            return ""

    def _synthesize(self, text: str) -> bytes:
        for _ in range(3):
            backend = self.voice.get_tts_backend()
            if backend is None:
                break
            try:
                result = self.voice._synthesize(
                    backend, text, self.voice.synth_kwargs_for(backend)
                )
                return tts_to_discord(result.audio, result.sample_rate)
            except Exception:
                logger.warning(
                    "TTS backend %r failed", getattr(backend, "backend_id", "?")
                )
                self.voice.discard_tts_backend()
        logger.error("No working TTS backend")
        return b""

    async def _say(self, call: _Call, text: str) -> Optional[float]:
        """Speak *text*; returns when (monotonic) the first audio started."""
        chunks = _split_for_speech(text)
        first_audio: Optional[float] = None
        async with call.speak_lock:
            call.cut = False
            upcoming = asyncio.ensure_future(
                asyncio.to_thread(self._synthesize, chunks[0])
            )
            for index in range(len(chunks)):
                pcm = await upcoming
                if index + 1 < len(chunks):
                    upcoming = asyncio.ensure_future(
                        asyncio.to_thread(self._synthesize, chunks[index + 1])
                    )
                if call.cut or call.ended.is_set():
                    break
                if pcm:
                    if first_audio is None:
                        first_audio = time.monotonic()
                    await self._play(call, pcm)
        return first_audio

    async def _say_stream(
        self,
        call: _Call,
        pieces: "asyncio.Queue[Any]",
        *,
        on_progress: Optional[Callable[[], None]] = None,
    ) -> Optional[float]:
        """Speak text pieces as they arrive, until ``None``.

        Synthesizes one piece ahead while the current one plays, and takes
        ``speak_lock`` per piece so a question can be asked between pieces.
        A :class:`threading.Event` in the queue is a sync point: it is set
        once everything before it has played. Stops for good on a barge-in
        (``call.cuts`` changes) or when the call ends; what is left is
        dropped. A barge-in counts only once the reply has started playing.
        Returns when (monotonic) the first audio started.
        """
        cuts = call.cuts
        first_audio: Optional[float] = None

        def stopped() -> bool:
            return call.cuts != cuts or call.ended.is_set()

        def progress() -> None:
            if on_progress is not None:
                on_progress()

        async def fetch() -> tuple[Any, bytes]:
            while True:
                item = await pieces.get()
                if not isinstance(item, str):
                    return item, b""  # the end, or a sync point
                text = speakable(item)
                if text:
                    return text, await asyncio.to_thread(self._synthesize, text)

        ahead = asyncio.ensure_future(fetch())
        try:
            while True:
                item, pcm = await ahead
                if item is None or stopped():
                    break
                ahead = asyncio.ensure_future(fetch())
                if isinstance(item, threading.Event):
                    item.set()  # everything before it has played
                    continue
                if not pcm:
                    continue
                async with call.speak_lock:
                    if stopped():
                        break
                    if first_audio is None:
                        first_audio = time.monotonic()
                        call.reply_speaking = True
                    progress()
                    await self._play(call, pcm)
                    progress()
        finally:
            ahead.cancel()
            call.reply_speaking = False
        return first_audio

    async def _play(self, call: _Call, pcm: bytes) -> None:
        import discord

        if call.vc is None or not call.vc.is_connected():
            return
        loop = asyncio.get_running_loop()
        finished = asyncio.Event()
        call.vc.play(
            discord.PCMAudio(io.BytesIO(pcm)),
            after=lambda _err: loop.call_soon_threadsafe(finished.set),
        )
        await finished.wait()
        logger.debug(
            "Played %.1fs; %s",
            len(pcm) / 4 / 48_000,
            dave.describe(call.vc._connection, self.user_id),
        )

    # -- agent -----------------------------------------------------------------

    def _build_system(self) -> Any:
        from openjarvis.system.builder import SystemBuilder

        system = (
            SystemBuilder(self.config)
            .telemetry(False)
            .scheduler(False)
            .workflow(False)
            .sessions(False)
            .speech(False)
            .build()
        )
        from openjarvis.activity import attach_activity_recorder

        attach_activity_recorder(system.bus, "discord")
        return system

    def _warm_prompt_cache(self) -> None:
        """Prime llama-server with a call agent's prompt so the first spoken
        question doesn't wait for ~5k tokens of tool schemas to be read."""
        from openjarvis.agents.warmup import warm_up_in_background

        try:
            warm_up_in_background(self._make_agent(None))
        except Exception as exc:
            logger.info("Prompt-cache warm-up skipped: %s", exc)

    def _make_agent(self, call: Optional[_Call]) -> Any:
        import inspect

        import openjarvis.agents  # noqa: F401 - registers agents
        from openjarvis.core.registry import AgentRegistry
        from openjarvis.security.runtime import (
            agent_security_kwargs,
            wire_agent_security,
        )

        system = self._system or self._build_system()
        self._system = system
        name = system.agent_name or self.config.agent.default_agent or "orchestrator"
        agent_cls = AgentRegistry.get(name)
        from openjarvis.tools.user_approval import UserConfirmation

        kwargs: dict[str, Any] = {"bus": system.bus}
        approvals = UserConfirmation(lambda prompt: self._confirm(call, prompt))
        if call is not None:  # None: the start-up warm-up agent
            call.approvals = approvals
        if getattr(agent_cls, "accepts_tools", False):
            tools = list(system.tools)
            names = {t.spec.name for t in tools}
            tools += [t for t in system.mcp_tools if t.spec.name not in names]
            kwargs.update(
                tools=tools,
                max_turns=self.config.agent.max_turns,
                interactive=True,
                confirm_callback=approvals,
            )
        kwargs.update(
            agent_security_kwargs(
                agent_cls,
                capability_policy=system.capability_policy,
                rate_limiter=system.rate_limiter,
                agent_id=name,
            )
        )
        if "prompt_builder" in inspect.signature(agent_cls.__init__).parameters:
            from openjarvis.prompt.builder import SystemPromptBuilder

            kwargs["prompt_builder"] = SystemPromptBuilder(
                agent_template=self.config.agent.default_system_prompt or "",
                memory_files_config=self.config.memory_files,
                system_prompt_config=self.config.system_prompt,
            )
        # Calls answer without the model's thinking pass unless the config
        # asks for it (``[discord_voice] thinking``).
        engine = CallEngine(system.engine, call_engine_options(self.dv))
        agent = agent_cls(engine, system.model, **kwargs)
        wire_agent_security(
            agent,
            bus=system.bus,
            capability_policy=system.capability_policy,
            rate_limiter=system.rate_limiter,
            agent_id=name,
        )
        return agent

    def _render_snapshot(self, call: _Call) -> str:
        """Wait briefly, once per call, for the call-start refresh, then render."""
        ready, call.snapshot_ready = call.snapshot_ready, None
        if ready is not None:
            try:
                ready.result(timeout=2.0)
            except Exception:  # noqa: BLE001 - timeout or failed refresh
                pass
        service = get_snapshot_service()
        return service.render() if service is not None else ""

    def _run_streamed(self, call: _Call, command: str, reply: _StreamedReply) -> str:
        """Worker thread: run the agent with ``reply`` as its reply stream.

        The stream is entered here, in the thread, so the agent's engine calls
        see it. The end of the reply is always queued, even on error.
        """
        content: Optional[str] = None
        try:
            with stream_reply_to(reply.stream):
                content = self._run_agent(call, command)
        finally:
            reply.finish(content)
        return content

    def _run_agent(self, call: _Call, command: str) -> str:
        """Runs in a worker thread; the confirmation callback blocks here."""
        from openjarvis.agents._stubs import AgentContext
        from openjarvis.core.types import Message, Role

        if call.agent is None:
            call.agent = self._make_agent(call)
        context = AgentContext()
        for message in call.history:
            context.conversation.add(message)
        request = call.approvals.request() if call.approvals else nullcontext()
        # One request: the caller's first yes covers the rest of it.
        with conversation_turn(call.pin, lambda: self._render_snapshot(call)), request:
            response = call.agent.run(voice_query(command), context=context)
        content = getattr(response, "content", None) or str(response)
        call.history += [
            Message(role=Role.USER, content=command),
            Message(role=Role.ASSISTANT, content=content),
        ]
        try:
            from openjarvis.activity import get_activity_store

            get_activity_store().log(
                f"Answered: {command}",
                source="discord",
                kind="exchange",
                level="success",
            )
        except Exception:
            logger.debug("Activity journal write failed", exc_info=True)
        return content

    def _confirm(self, call: _Call, prompt: str) -> bool:
        """Ask out loud and wait for the next utterance; deny unless "yes".

        Runs on the agent's thread. The answer streamed so far is spoken
        first; only then is the question asked and an answer collected. A
        speaker that stops making progress means "no", without asking.
        """
        if call.ended.is_set() or self._loop is None:
            return False
        reply = call.reply
        if reply is not None and not reply.wait_until_spoken():
            logger.warning(
                "Confirmation denied: Jarvis was still speaking, so the question "
                "could not be asked safely"
            )
            return False
        if call.ended.is_set():
            return False
        while not call.confirm_answers.empty():
            call.confirm_answers.get_nowait()
        call.confirm_asked_at = time.monotonic()
        call.awaiting_confirmation = True
        answer = ""
        try:
            asyncio.run_coroutine_threadsafe(
                self._say(call, confirmation_speech(prompt)), self._loop
            ).result(timeout=180)
            answer = call.confirm_answers.get(timeout=_CONFIRM_ANSWER_SECONDS)
        except Exception:  # noqa: BLE001 - timeout or hang-up means "no"
            answer = ""
        finally:
            call.awaiting_confirmation = False
        approved = is_affirmative(answer)
        logger.info("Confirmation %r -> %s", answer, approved)
        return approved

    # -- calendar & messages -------------------------------------------------

    async def _calendar_loop(self) -> None:
        lead = self.dv.call_minutes_before
        while True:
            try:
                now = datetime.now().astimezone()
                events = await asyncio.to_thread(fetch_upcoming, lead + 1)
                due = due_events(events, now, lead, self.call_log.keys())
                if due:
                    for event in due:
                        self.call_log.add(event.key, now)
                    text = " ".join(event.announcement(now) for event in due)
                    await self._announce(text, now)
            except Exception:
                logger.exception("Calendar check failed")
            await asyncio.sleep(_CALENDAR_POLL_SECONDS)

    async def _announce(self, text: str, now: datetime) -> None:
        if in_quiet_hours(now, self.dv.quiet_start, self.dv.quiet_end):
            await self._dm(f"🔕 {text}")
        elif self._call is not None:
            await self._say(self._call, text)
        else:
            self._start_call(text, ring=True)

    async def _dm(self, text: str) -> None:
        try:
            user = self.client.get_user(self.user_id) or await self.client.fetch_user(
                self.user_id
            )
            await user.send(text)
        except Exception:
            logger.exception("Could not send a Discord DM")


def _make_sink(call: _Call, user_id: int, loop: asyncio.AbstractEventLoop) -> Any:
    from discord.ext import voice_recv

    class _UserSink(voice_recv.AudioSink):
        """Feed only the configured user's decoded audio to the segmenter."""

        def wants_opus(self) -> bool:
            return False

        def write(self, user: Any, data: Any) -> None:
            source = getattr(user, "id", None)
            if source is None and call.vc is not None:
                source = call.vc._get_id_from_ssrc(data.packet.ssrc)
            if source != user_id or not data.pcm:
                return
            if not call.heard_audio:
                call.heard_audio = True
                logger.info("Receiving the user's audio")
            wav = call.segmenter.feed(discord_to_stt(data.pcm), time.monotonic())
            if wav:
                loop.call_soon_threadsafe(call.hear, wav)

        def cleanup(self) -> None:
            pass

    return _UserSink()


def check_dave_compat() -> None:
    """Refuse a davey release that discord.py 2.7 cannot drive.

    davey 0.2 requires ``prepare_transition``/``execute_transition`` after
    every welcome or commit; discord.py 2.7 never calls them, so the session
    never becomes ready and the user hears nothing.
    """
    import davey

    if hasattr(davey.DaveSession, "prepare_transition"):
        import discord

        if discord.version_info[:2] <= (2, 7):
            raise DiscordVoiceError(
                f"davey {davey.__version__} is incompatible with discord.py "
                f"{discord.__version__} (E2EE never becomes ready). Install: "
                "pip install 'davey>=0.1.4,<0.2'"
            )


def _ensure_opus() -> None:
    import discord

    if discord.opus.is_loaded():
        return
    for name in ("opus", "libopus.so.0", "libopus.so"):
        try:
            discord.opus.load_opus(name)
            return
        except OSError:
            continue
    raise DiscordVoiceError("libopus not found; install it with: sudo dnf install opus")
