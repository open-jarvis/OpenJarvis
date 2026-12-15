"""Voice input/output helpers for the interactive chat session."""

from __future__ import annotations

import logging
import queue
import re
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from typing import Any, Optional

from rich.markup import escape

logger = logging.getLogger(__name__)

VOICE_EXIT = object()

# Replies are spoken sentence by sentence so playback can start after the
# first chunk is synthesized instead of after the whole reply. Fragments
# shorter than this are merged into the next one ("Sim, senhor." alone would
# add a pause for little gain).
_SENTENCE_BREAK = re.compile(r"(?<=[.!?…])\s+")
_MIN_SPEECH_CHUNK_CHARS = 20

# Only local backends are warmed up with a real synthesis: for API backends
# it would be a billed request the user never asked for.
_LOCAL_TTS_BACKENDS = frozenset({"kokoro"})

# Backend selection is shared with the API server and lives in
# openjarvis.speech._tts_discovery. Importing that at module level would pull
# the whole speech stack -- numpy included -- into every `jarvis` invocation,
# which tests/cli/test_cli.py guards against, so these aliases resolve lazily.
_LAZY_TTS_NAMES = {
    "_TTS_BACKEND_ORDER": "TTS_BACKEND_ORDER",
    "_BACKEND_DEFAULT_VOICE": "BACKEND_DEFAULT_VOICE",
}


def __getattr__(name: str) -> Any:
    target = _LAZY_TTS_NAMES.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    from openjarvis.speech import _tts_discovery

    return getattr(_tts_discovery, target)


def _terminal_safe_text(value: object) -> str:
    """Remove terminal controls and escape Rich markup from dynamic text."""
    printable = "".join(
        char for char in str(value) if char in ("\n", "\t") or char.isprintable()
    )
    return escape(printable)


class VoiceSession:
    """Cache healthy speech backends for one interactive chat session."""

    def __init__(self, config: object | None = None) -> None:
        self._config = config
        self._stt_resolved = False
        self._stt_backend: Any = None
        self._tts_backend: Any = None
        self._tts_attempted: set[str] = set()
        self._voice_prefs: tuple[str, str, float] | None = None
        self._voice_warned: set[str] = set()
        # Held while a backend is resolved or warmed up, so a turn that starts
        # mid warm-up waits for the loaded model instead of loading a second copy.
        self._stt_lock = threading.RLock()
        self._tts_lock = threading.RLock()
        self._synthesis_lock = threading.Lock()

    def _synthesize(
        self,
        backend: Any,
        text: str,
        synth_kwargs: dict[str, Any],
        *,
        cancel_event: threading.Event | None = None,
    ) -> Any:
        """Serialize generation across replies and cancel work waiting for a slot."""
        while True:
            if cancel_event is not None and cancel_event.is_set():
                raise RuntimeError("Speech synthesis cancelled")
            if self._synthesis_lock.acquire(timeout=0.05):
                break
        try:
            if cancel_event is not None and cancel_event.is_set():
                raise RuntimeError("Speech synthesis cancelled")
            return backend.synthesize(text, **synth_kwargs)
        finally:
            self._synthesis_lock.release()

    def warm_up(self) -> None:
        """Load the STT and TTS models in a background thread.

        Both load lazily on first use, which on CPU adds tens of seconds to
        the first voice turn. Failures are only logged here; the real call
        reports them to the user.
        """
        threading.Thread(target=self._warm_up, name="voice-warmup", daemon=True).start()

    def _warm_up(self) -> None:
        with self._stt_lock:
            try:
                ensure_model = getattr(self.get_stt_backend(), "_ensure_model", None)
                if callable(ensure_model):
                    ensure_model()
            except Exception:
                logger.debug("STT warm-up failed", exc_info=True)
        with self._tts_lock:
            try:
                backend = self.get_tts_backend()
                if getattr(backend, "backend_id", "") in _LOCAL_TTS_BACKENDS:
                    # A short synthesis also loads the language pipeline and
                    # voice tensor, not just the shared model.
                    self._synthesize(backend, "Ok.", self.synth_kwargs_for(backend))
            except Exception:
                logger.debug("TTS warm-up failed", exc_info=True)

    def get_stt_backend(self) -> Any:
        """Resolve and health-check STT once, then reuse the loaded backend."""
        with self._stt_lock:
            if not self._stt_resolved:
                from openjarvis.core.config import load_config
                from openjarvis.speech._discovery import get_speech_backend

                config = self._config if self._config is not None else load_config()
                self._stt_backend = get_speech_backend(config)
                self._stt_resolved = True
            return self._stt_backend

    def get_stt_language(self) -> Optional[str]:
        """Return the configured ``speech.language``, or None to auto-detect."""
        from openjarvis.core.config import load_config

        config = self._config if self._config is not None else load_config()
        return (getattr(config.speech, "language", "") or "").strip() or None

    def get_tts_backend(self) -> Any:
        """Return a cached healthy TTS backend, falling through once per key."""
        with self._tts_lock:
            if self._tts_backend is not None:
                return self._tts_backend

            from openjarvis.speech._tts_discovery import get_tts_backend

            preferred, _, _ = self.get_voice_preferences()
            self._tts_backend = get_tts_backend(
                preferred, attempted=self._tts_attempted
            )
            return self._tts_backend

    def synth_kwargs_for(self, backend: Any, console: Any = None) -> dict[str, Any]:
        """Keyword arguments for ``backend.synthesize`` from the voice config."""
        voice_id, speed = self.voice_for_backend(backend, console)
        synth_kwargs: dict[str, Any] = {"output_format": "wav", "speed": speed}
        if voice_id:
            synth_kwargs["voice_id"] = voice_id
        return synth_kwargs

    def get_voice_preferences(self) -> tuple[str, str, float]:
        """Resolve configured (tts_backend, voice_id, speed), cached per session."""
        if self._voice_prefs is None:
            from openjarvis.core.config import load_config
            from openjarvis.speech._tts_discovery import voice_preferences

            config = self._config if self._config is not None else load_config()
            self._voice_prefs = voice_preferences(config)
        return self._voice_prefs

    def voice_for_backend(self, backend: Any, console: Any = None) -> tuple[str, float]:
        """Return the voice ID valid for ``backend``, plus the configured speed.

        Voice IDs are not portable across backends, so the configured
        ``speech.voice_id`` is honored only when ``backend`` is the configured
        ``speech.tts_backend``. Otherwise the fallback backend's own default is
        used and the substitution is reported once per session.
        """
        want_backend, voice_id, speed = self.get_voice_preferences()
        active = getattr(backend, "backend_id", "") or ""
        if active == want_backend:
            return voice_id, speed

        from openjarvis.speech._tts_discovery import default_voice_for

        substitute = default_voice_for(active)
        if console is not None and active not in self._voice_warned:
            self._voice_warned.add(active)
            console.print(
                f"[dim yellow]Voice: {want_backend!r} unavailable — using "
                f"{active!r} with its default voice "
                f"({substitute or 'backend default'}).[/dim yellow]"
            )
        return substitute, speed

    def barge_in_settings(self) -> tuple[bool, int]:
        """Return (enabled, mic RMS threshold) for interrupting spoken replies."""
        from openjarvis.core.config import load_config

        config = self._config if self._config is not None else load_config()
        speech = config.speech
        return (
            bool(getattr(speech, "barge_in", True)),
            int(getattr(speech, "barge_in_threshold", 1500)),
        )

    def noise_filter(self) -> Any:
        """The shared background-noise tracker, or None when it is turned off."""
        from openjarvis.core.config import load_config
        from openjarvis.speech.voice_io import ambient_noise

        config = self._config if self._config is not None else load_config()
        speech = config.speech
        if not bool(getattr(speech, "noise_suppression", True)):
            return None
        ambient_noise.margin = max(1.0, float(getattr(speech, "noise_margin", 2.5)))
        return ambient_noise

    def discard_tts_backend(self) -> None:
        """Forget a backend that failed synthesis and allow the next fallback."""
        self._tts_backend = None


def read_voice_input(console: Any, session: VoiceSession) -> Optional[str] | object:
    """Accept a typed command/message, or record after an empty submission."""
    try:
        typed = input("You> [type, or press Enter to speak] ")
    except (EOFError, KeyboardInterrupt):
        return VOICE_EXIT
    typed = typed.strip()
    return typed if typed else record_voice(console, session)


def record_voice(
    console: Any,
    session: VoiceSession | None = None,
) -> Optional[str] | object:
    """Record from mic, transcribe, and return text or a loop sentinel."""
    from openjarvis.speech.voice_io import record_until_silence

    active_session = session or VoiceSession()
    backend = active_session.get_stt_backend()
    if backend is None:
        console.print(
            "[red]No speech-to-text backend available. "
            "Install the voice dependencies with: "
            "pip install 'OpenJarvis[speech]', or configure a healthy "
            "OpenAI/Deepgram backend.[/red]"
        )
        return VOICE_EXIT

    console.print("[dim cyan]Listening… (speak now, stops on silence)[/dim cyan]")
    try:
        audio_bytes = record_until_silence(noise=active_session.noise_filter())
    except KeyboardInterrupt:
        return VOICE_EXIT
    except Exception as exc:
        # PortAudio failures are regular Exceptions (and can surface as
        # OSError), so report them without letting terminal control sequences
        # through. SystemExit deliberately continues to propagate, while
        # Ctrl-C maps to the chat loop's graceful-exit sentinel above.
        console.print(f"[red]Mic error: {_terminal_safe_text(exc)}[/red]")
        return VOICE_EXIT

    console.print("[dim]Transcribing…[/dim]")
    try:
        result = backend.transcribe(
            audio_bytes, format="wav", language=active_session.get_stt_language()
        )
        text = result.text.strip()
        if text:
            console.print(f"[bold]You (voice):[/bold] {_terminal_safe_text(text)}")
            return text
        console.print("[dim]Nothing heard — try again.[/dim]")
        return None
    except Exception as exc:
        console.print(f"[red]Transcription error: {_terminal_safe_text(exc)}[/red]")
        return None


# Hands-free mode: phrases that end the session, words that approve a tool
# call, and words that veto it even inside an otherwise affirmative reply.
_STOP_PHRASES = frozenset(
    {"goodbye", "good bye", "bye", "stop listening", "exit", "quit"}
)
_AFFIRMATIVE = frozenset({"yes", "yeah", "yep", "confirm", "confirmed", "affirmative"})
_NEGATIVE = frozenset(
    {"no", "nope", "not", "don't", "dont", "cancel", "stop", "deny", "wait"}
)


def _words(text: str) -> list[str]:
    return re.sub(r"[^\w\s']", " ", text.lower()).split()


def match_wake_word(text: str, wake_word: str) -> Optional[str]:
    """Return what follows the wake word, or None if the utterance lacks it.

    Only an utterance that *starts* with the wake word counts (an optional
    "hey"/"ok" before it is allowed), so the name merely appearing mid-sentence
    -- on the radio, say -- does not trigger. Returns ``""`` when the
    utterance is the wake word alone.
    """
    pattern = (
        r"^\W*(?:(?:hey|hi|ok|okay)\W+)?"
        + re.escape(wake_word.strip())
        + r"\b[\s,.!?:;\-]*(.*)$"
    )
    match = re.match(pattern, text.strip(), flags=re.IGNORECASE | re.DOTALL)
    if match is None:
        return None
    return match.group(1).strip()


def is_stop_phrase(command: str) -> bool:
    """True when a hands-free command asks to end the session."""
    return " ".join(_words(command)) in _STOP_PHRASES


def is_affirmative(reply: str) -> bool:
    """Approve only an explicit yes with no negation anywhere in the reply."""
    words = _words(reply)
    if not words or any(w in _NEGATIVE for w in words):
        return False
    return words[0] in _AFFIRMATIVE or (len(words) > 1 and words[1] in _AFFIRMATIVE)


# Quiet time that ends a spoken command. The recorder default (1.5 s) added
# about half a second to every voice turn; Discord calls use 0.8 s. A pause
# right after the wake word is fine: "Jarvis" alone gets "Yes?" and a
# follow-up listen.
_UTTERANCE_SILENCE_SECONDS = 0.9

def _transcribe_utterance(
    console: Any,
    session: VoiceSession,
    *,
    hotwords: Optional[str] = None,
    wait_forever: bool = False,
) -> Optional[str] | object:
    """Record one utterance and transcribe it.

    With ``wait_forever`` the microphone stays open until speech starts, so
    nothing is lost while it would otherwise be closed and reopened.

    Returns the text, ``None`` when nothing usable was heard, or ``VOICE_EXIT``
    on Ctrl-C. Silence is never sent to the STT model.
    """
    from openjarvis.speech.voice_io import record_until_silence

    backend = session.get_stt_backend()
    if backend is None:
        console.print(
            "[red]No speech-to-text backend available. "
            "Install the voice dependencies with: "
            "pip install 'OpenJarvis[speech]'.[/red]"
        )
        return VOICE_EXIT
    try:
        extra: dict[str, Any] = (
            {"startup_silence_seconds": None} if wait_forever else {}
        )
        audio_bytes = record_until_silence(
            require_speech=True,
            noise=session.noise_filter(),
            silence_seconds=_UTTERANCE_SILENCE_SECONDS,
            **extra,
        )
    except KeyboardInterrupt:
        return VOICE_EXIT
    except Exception as exc:
        console.print(f"[red]Mic error: {_terminal_safe_text(exc)}[/red]")
        time.sleep(2.0)  # don't spin on a missing or busy device
        return None
    return _transcribe_audio(console, session, backend, audio_bytes, hotwords=hotwords)


def _transcribe_audio(
    console: Any,
    session: VoiceSession,
    backend: Any,
    audio_bytes: bytes,
    *,
    hotwords: Optional[str] = None,
) -> Optional[str]:
    """Transcribe recorded WAV bytes; ``None`` for empty audio or failures."""
    if not audio_bytes or backend is None:
        return None
    kwargs: dict[str, Any] = {"format": "wav", "language": session.get_stt_language()}
    if hotwords and getattr(backend, "supports_hotwords", False):
        kwargs["hotwords"] = hotwords
    try:
        started = time.monotonic()
        text = backend.transcribe(audio_bytes, **kwargs).text.strip() or None
        logger.info("STT %.2fs", time.monotonic() - started)
        return text
    except Exception as exc:
        console.print(f"[red]Transcription error: {_terminal_safe_text(exc)}[/red]")
        return None


def listen_hands_free(
    console: Any, session: VoiceSession, wake_word: str = "Jarvis"
) -> str | object:
    """Listen continuously and return the next command addressed to Jarvis.

    Speech that does not start with ``wake_word`` is ignored. Saying the wake
    word alone gets a spoken "Yes?" and the next utterance is taken as the
    command. "<wake word>, goodbye" returns ``VOICE_EXIT``.
    """
    console.print(
        f"[dim cyan]Hands-free: say “{_terminal_safe_text(wake_word)}, …” "
        f"to talk, “{_terminal_safe_text(wake_word)}, goodbye” to quit."
        "[/dim cyan]"
    )
    while True:
        text = _transcribe_utterance(
            console, session, hotwords=wake_word, wait_forever=True
        )
        if text is VOICE_EXIT:
            return VOICE_EXIT
        if not isinstance(text, str):
            continue
        command = match_wake_word(text, wake_word)
        if command is None:
            logger.debug("Ignored speech without the wake word")
            continue
        if command == "":
            speak("Yes?", console, session)
            follow_up = _transcribe_utterance(console, session)
            if follow_up is VOICE_EXIT:
                return VOICE_EXIT
            if not isinstance(follow_up, str):
                continue
            # "Jarvis." ... "Jarvis, open Firefox" should not keep the name.
            command = match_wake_word(follow_up, wake_word) or follow_up
        if is_stop_phrase(command):
            return VOICE_EXIT
        console.print(f"[bold]You (voice):[/bold] {_terminal_safe_text(command)}")
        return command


def confirm_by_voice(prompt: str, console: Any, session: VoiceSession) -> bool:
    """Ask for approval out loud; anything but a clear "yes" denies.

    The full prompt is printed; a readable version of it is spoken so the
    exact action (for example the shell command) is heard before approving.
    """
    console.print(f"[yellow]Confirm:[/yellow] {_terminal_safe_text(prompt)}")
    spoken = re.sub(r"[{}\[\]'\"_]", " ", prompt)
    speak(
        f"Confirmation needed. {spoken} Say yes to proceed, or no to cancel.",
        console,
        session,
    )
    console.print("[dim cyan]Listening for yes / no…[/dim cyan]")
    reply = _transcribe_utterance(console, session)
    approved = isinstance(reply, str) and is_affirmative(reply)
    heard = reply if isinstance(reply, str) else "(nothing)"
    console.print(
        f"[dim]Heard: {_terminal_safe_text(heard)} → "
        f"{'approved' if approved else 'denied'}[/dim]"
    )
    return approved


def speak(
    text: str,
    console: Any,
    session: VoiceSession | None = None,
    *,
    interruptible: bool = False,
    wake_word: Optional[str] = None,
) -> Optional[str]:
    """Synthesize and play text, reusing a healthy backend for the session.

    With ``interruptible`` (and ``speech.barge_in`` enabled) the microphone
    stays open during playback: speaking over the reply stops it at once, and
    the transcript of what was said is returned so the caller can treat it as
    the next request. Returns ``None`` when the reply was not interrupted.
    With a ``wake_word``, only speech starting with it interrupts; anything
    else is ignored and the reply resumes from the paused sentence.
    """
    return speak_stream(
        _split_for_speech(text),
        console,
        session,
        interruptible=interruptible,
        wake_word=wake_word,
    )


def speak_stream(
    chunks: Iterable[str],
    console: Any,
    session: VoiceSession | None = None,
    *,
    interruptible: bool = False,
    wake_word: Optional[str] = None,
    idle: Optional[threading.Event] = None,
    started_at: Optional[float] = None,
    on_progress: Optional[Callable[[], None]] = None,
) -> Optional[str]:
    """Speak pieces of a reply as they arrive, e.g. while it is being written.

    ``chunks`` may block until the next piece is written; each piece is
    synthesized only once it has arrived, while the previous one plays. Works
    like :func:`speak` otherwise: the first piece decides whether the backend
    works, and an interruption returns what the user said.

    An empty piece is a sync point: once everything before it has played, the
    barge-in monitor is closed and ``idle`` is set, so whoever sent it may use
    the speakers and the microphone until more text arrives. ``idle`` is also
    set when speaking ends. The monitor is likewise closed whenever the
    speaker runs out of text, and opened again for the next piece.

    ``started_at`` (``time.monotonic()``) is when the turn began, for the
    first-audio timing log; it defaults to now. ``on_progress`` is called
    just before and just after each piece plays, so a caller waiting for a
    sync point can tell a busy speaker from a stalled one.
    """
    from openjarvis.speech.voice_io import play_wav

    started_at = time.monotonic() if started_at is None else started_at
    active_session = session or VoiceSession()
    pieces = iter(chunks)
    try:
        # Resolved before the loop: a bad config value must surface as a
        # config error, not be swallowed by the per-backend fallback below.
        try:
            active_session.get_voice_preferences()
        except Exception as exc:
            console.print(
                f"[red]Invalid speech config: {_terminal_safe_text(exc)}[/red]"
            )
            return None

        # Load the backend while the reply is still being written.
        backend = active_session.get_tts_backend()
        first_text = ""
        if backend is not None:
            first_text = _next_speech(pieces, idle) or ""
            if not first_text:
                return None  # nothing to say
        while backend is not None:
            try:
                synth_kwargs = active_session.synth_kwargs_for(backend, console)
                # Only the first chunk decides whether this backend works; once
                # it is playing, falling back would restart the reply.
                started = time.monotonic()
                first = active_session._synthesize(backend, first_text, synth_kwargs)
                logger.info("TTS first chunk %.2fs", time.monotonic() - started)
            except Exception as exc:
                console.print(
                    f"[dim yellow]Voice backend "
                    f"{getattr(backend, 'backend_id', '?')!r} failed: "
                    f"{_terminal_safe_text(exc)}[/dim yellow]"
                )
                active_session.discard_tts_backend()
                backend = active_session.get_tts_backend()
                continue
            logger.info(
                "Speech first audio %.2fs after the turn started",
                time.monotonic() - started_at,
            )
            return _play_pipelined(
                backend,
                first,
                pieces,
                synth_kwargs,
                console,
                play_wav,
                active_session,
                first_text=first_text,
                interruptible=interruptible,
                wake_word=wake_word,
                idle=idle,
                on_progress=on_progress,
            )

        console.print(
            "[dim yellow]No TTS backend available — install kokoro: "
            "pip install kokoro[/dim yellow]"
        )
        return None
    finally:
        if idle is not None:
            idle.set()


def _next_speech(
    pieces: Iterator[str], idle: Optional[threading.Event]
) -> Optional[str]:
    """Next non-empty piece, honouring sync points; None at the end."""
    for piece in pieces:
        text = piece.strip()
        if text:
            if idle is not None:
                idle.clear()
            return text
        if idle is not None:
            idle.set()  # nothing is playing yet, so a sync point is reached
    return None


# Barge-in: a reply is replayed from the interrupted sentence when the
# interruption turns out to be echo or noise, at most this many times per
# reply; after that barge-in is switched off until the reply ends.
_MAX_FALSE_BARGE_INS = 2

# Said over a reply, these only silence Jarvis; nothing is sent to the model.
_HUSH_PHRASES = frozenset(
    {
        "stop",
        "stop talking",
        "stop it",
        "ok stop",
        "okay stop",
        "be quiet",
        "quiet",
        "shut up",
        "enough",
        "that's enough",
        "never mind",
        "nevermind",
        "cancel",
        "thanks",
        "thank you",
        "ok thanks",
        "okay thanks",
        "got it",
    }
)


def _start_barge_in(session: VoiceSession) -> Any:
    """Open the mic monitor for an interruptible reply, or None if disabled."""
    try:
        enabled, threshold = session.barge_in_settings()
        if not enabled or session.get_stt_backend() is None:
            return None
        from openjarvis.speech.voice_io import BargeInMonitor

        return BargeInMonitor(threshold=threshold, noise=session.noise_filter()).start()
    except Exception:
        logger.debug("Barge-in unavailable", exc_info=True)
        return None


def _bigrams(words: list[str]) -> set[tuple[str, str]]:
    return set(zip(words, words[1:]))


def is_echo(heard: str, spoken: str) -> bool:
    """True when ``heard`` is most likely Jarvis's own voice picked up by the mic.

    Compares word pairs: speech that mostly repeats consecutive words of the
    reply being spoken is echo. One- and two-word interruptions ("stop",
    "wait, no") are too short to judge and are never treated as echo.
    """
    heard_words = _words(heard)
    if len(heard_words) < 3:
        return False
    heard_pairs = _bigrams(heard_words)
    overlap = len(heard_pairs & _bigrams(_words(spoken)))
    return overlap / len(heard_pairs) >= 0.5


def interruption_command(text: str, wake_word: Optional[str] = None) -> object:
    """Turn what the user said over a reply into the next loop input.

    Returns ``VOICE_EXIT`` for a stop phrase ("goodbye"), ``None`` when the
    user only wanted Jarvis to be quiet or (with a ``wake_word``) did not
    start with the wake word, and otherwise the request itself without it.
    """
    command = text.strip()
    if wake_word and wake_word.strip():
        stripped = match_wake_word(command, wake_word)
        if stripped is None:
            return None
        command = stripped
    normalized = " ".join(_words(command))
    if not normalized or normalized in _HUSH_PHRASES:
        return None
    if is_stop_phrase(command):
        return VOICE_EXIT
    return command


def _hear_interruption(
    console: Any, session: VoiceSession, monitor: Any, spoken_text: str
) -> Optional[str]:
    """Wait for the interrupting utterance to end and transcribe it.

    Returns ``None`` for echo, noise or an empty transcript.
    """
    console.print("[dim cyan]Interrupted — listening…[/dim cyan]")
    audio = monitor.wait_for_utterance(timeout=20.0)
    heard = _transcribe_audio(console, session, session.get_stt_backend(), audio)
    if not heard:
        return None
    if is_echo(heard, spoken_text):
        logger.debug("Ignored barge-in that echoed the reply: %r", heard)
        return None
    console.print(f"[bold]You (voice):[/bold] {_terminal_safe_text(heard)}")
    return heard


def _split_for_speech(text: str) -> list[str]:
    """Split a reply into sentence-sized chunks for incremental playback."""
    chunks: list[str] = []
    pending = ""
    for sentence in _SENTENCE_BREAK.split(text.strip()):
        pending = f"{pending} {sentence}".strip()
        if len(pending) >= _MIN_SPEECH_CHUNK_CHARS:
            chunks.append(pending)
            pending = ""
    if pending:
        chunks.append(pending)
    return chunks or [text]


# Marks a sync point (an empty piece) in the synthesized-audio queue.
_SYNC = object()


def _play_pipelined(
    backend: Any,
    first: Any,
    rest: Iterator[str],
    synth_kwargs: dict[str, Any],
    console: Any,
    play_wav: Any,
    session: VoiceSession,
    *,
    first_text: str = "",
    interruptible: bool = False,
    wake_word: Optional[str] = None,
    idle: Optional[threading.Event] = None,
    on_progress: Optional[Callable[[], None]] = None,
) -> Optional[str]:
    """Play ``first`` while prefetching at most one subsequent chunk.

    ``rest`` may block while the reply is still being written; playback ends
    once it is exhausted and everything synthesized has played. Cancellation
    prevents further synthesis. An already-running synchronous backend call
    may finish, so joining it on interruption is time-bounded. With
    ``interruptible``, the barge-in monitor is open while a chunk plays (closed
    while waiting for text) and what the user said over the reply is
    returned; a false trigger replays the interrupted sentence.
    """
    results: queue.Queue[Any] = queue.Queue()
    stop = threading.Event()
    finished = threading.Event()
    slots = threading.Semaphore(1)
    # True while the producer waits for the next piece of text.
    waiting_for_text = threading.Event()

    def synthesize_rest() -> None:
        try:
            while not stop.is_set():
                waiting_for_text.set()
                try:
                    piece = next(rest)
                except StopIteration:
                    return
                finally:
                    waiting_for_text.clear()
                if stop.is_set():
                    return
                text = piece.strip()
                if not text:
                    results.put(_SYNC)
                    continue
                while not stop.is_set():
                    if slots.acquire(timeout=0.05):
                        break
                else:
                    return
                if stop.is_set():
                    return
                result = session._synthesize(
                    backend, text, synth_kwargs, cancel_event=stop
                )
                if stop.is_set():
                    return
                # A slot is released only when the player consumes a result.
                results.put((text, result))
        except Exception as exc:
            if not stop.is_set():
                results.put(exc)
        finally:
            finished.set()

    false_triggers = [0]
    monitor: Any = None
    spoken: list[str] = []

    def close_monitor() -> None:
        nonlocal monitor
        if monitor is not None:
            monitor.close()
            monitor = None

    producer = threading.Thread(target=synthesize_rest, name="voice-tts", daemon=True)
    producer.start()

    try:
        item: Any = (first_text, first)
        while True:
            if item is _SYNC:
                close_monitor()
                if idle is not None:
                    idle.set()
            elif isinstance(item, Exception):
                console.print(
                    f"[dim yellow]Voice playback stopped: "
                    f"{_terminal_safe_text(item)}[/dim yellow]"
                )
                return None
            else:
                text, result = item
                spoken.append(text)
                if idle is not None:
                    idle.clear()
                if result.audio:
                    if on_progress is not None:
                        on_progress()
                    if (
                        interruptible
                        and monitor is None
                        and false_triggers[0] < _MAX_FALSE_BARGE_INS
                    ):
                        monitor = _start_barge_in(session)
                    if monitor is None:
                        play_wav(result.audio, sample_rate=result.sample_rate)
                    else:
                        heard = _play_interruptible(
                            result,
                            monitor,
                            console,
                            session,
                            " ".join(spoken),
                            false_triggers,
                            wake_word=wake_word,
                        )
                        if heard is not None:
                            return heard
                    if on_progress is not None:
                        on_progress()
            while True:
                try:
                    item = results.get(timeout=0.05)
                except queue.Empty:
                    if finished.is_set() and results.empty():
                        return None
                    if waiting_for_text.is_set():
                        close_monitor()  # no mic while the reply is unwritten
                else:
                    if item is not _SYNC and not isinstance(item, Exception):
                        slots.release()
                    break
    except Exception as exc:
        console.print(
            "[dim yellow]Voice playback failed: "
            f"{_terminal_safe_text(exc)}[/dim yellow]"
        )
    finally:
        stop.set()
        slots.release()
        close_monitor()
        # A producer blocked on unwritten text holds no synthesis to wait for.
        if not waiting_for_text.is_set():
            producer.join(timeout=0.25)
    return None


def _play_interruptible(
    result: Any,
    monitor: Any,
    console: Any,
    session: VoiceSession,
    spoken_text: str,
    false_triggers: list[int],
    *,
    wake_word: Optional[str] = None,
) -> Optional[str]:
    """Play one chunk under the barge-in monitor.

    Returns the user's words when they interrupted, ``None`` once the chunk
    has played to the end. With a ``wake_word``, speech that does not start
    with it counts as a false trigger and the chunk is replayed.
    """
    from openjarvis.speech.voice_io import play_wav, play_wav_interruptible

    while True:
        if false_triggers[0] >= _MAX_FALSE_BARGE_INS:
            play_wav(result.audio, sample_rate=result.sample_rate)
            return None
        if play_wav_interruptible(
            result.audio, sample_rate=result.sample_rate, interrupt=monitor.triggered
        ):
            return None
        heard = _hear_interruption(console, session, monitor, spoken_text)
        missing_wake_word = bool(
            heard
            and wake_word
            and wake_word.strip()
            and match_wake_word(heard, wake_word) is None
        )
        if heard is not None and not missing_wake_word:
            return heard
        if missing_wake_word:
            console.print(
                f"[dim]No wake word ({_terminal_safe_text(wake_word)}) — "
                "continuing.[/dim]"
            )
        false_triggers[0] += 1
        if false_triggers[0] >= _MAX_FALSE_BARGE_INS:
            monitor.close()
            if missing_wake_word:
                console.print(
                    "[dim yellow]Barge-in keeps hearing speech without the wake "
                    "word — off for this reply.[/dim yellow]"
                )
            else:
                console.print(
                    "[dim yellow]Barge-in keeps hearing the speakers — off for "
                    "this reply. Raise speech.barge_in_threshold or use "
                    "headphones.[/dim yellow]"
                )
        else:
            monitor.resume()


__all__ = [
    "VOICE_EXIT",
    "VoiceSession",
    "confirm_by_voice",
    "interruption_command",
    "is_affirmative",
    "is_echo",
    "is_stop_phrase",
    "listen_hands_free",
    "match_wake_word",
    "read_voice_input",
    "record_voice",
    "speak",
    "speak_stream",
]
