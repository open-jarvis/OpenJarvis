"""Discord voice bridge: the parts that don't need a live Discord connection."""

from __future__ import annotations

import asyncio
import io
import struct
import wave
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import numpy as np
import pytest

from openjarvis.discord_voice import DiscordVoiceError
from openjarvis.discord_voice import bridge as mod
from openjarvis.discord_voice.audio import (
    FRAME_BYTES,
    discord_to_stt,
    tts_to_discord,
)
from openjarvis.discord_voice.calendar_calls import (
    CallLog,
    due_events,
    in_quiet_hours,
)
from openjarvis.discord_voice.conversation import (
    COMMAND,
    HANG_UP,
    HUSH,
    IGNORE,
    WAKE,
    CallConversation,
    speakable,
)
from openjarvis.discord_voice.credentials import load_token
from openjarvis.discord_voice.dave import OPUS_SILENCE, decrypt_frame
from openjarvis.discord_voice.segmenter import UtteranceSegmenter

# --- credentials ---------------------------------------------------------------


def _token_file(tmp_path, text, mode=0o600):
    path = tmp_path / "discord.env"
    path.write_text(text)
    path.chmod(mode)
    return str(path)


def test_token_from_file(tmp_path, monkeypatch):
    monkeypatch.delenv("DISCORD_BOT_TOKEN", raising=False)
    path = _token_file(tmp_path, "# bot\nDISCORD_BOT_TOKEN='abc.def'\n")
    assert load_token(path) == "abc.def"


def test_token_env_wins(tmp_path, monkeypatch):
    monkeypatch.setenv("DISCORD_BOT_TOKEN", "from-env")
    assert load_token(str(tmp_path / "missing")) == "from-env"


def test_bare_token_line_is_rejected_without_echoing_it(tmp_path, monkeypatch):
    monkeypatch.delenv("DISCORD_BOT_TOKEN", raising=False)
    path = _token_file(tmp_path, "SECRET.TOKEN.VALUE\n")
    with pytest.raises(DiscordVoiceError) as err:
        load_token(path)
    assert "SECRET" not in str(err.value)


def test_world_readable_token_file_is_rejected(tmp_path, monkeypatch):
    monkeypatch.delenv("DISCORD_BOT_TOKEN", raising=False)
    path = _token_file(tmp_path, "DISCORD_BOT_TOKEN=x\n", mode=0o644)
    with pytest.raises(DiscordVoiceError, match="chmod 600"):
        load_token(path)


# --- audio -----------------------------------------------------------------------


def test_discord_to_stt_downmixes_and_decimates():
    stereo = np.array([[1000, 3000]] * 960, dtype="<i2").tobytes()  # 20 ms
    mono = np.frombuffer(discord_to_stt(stereo), dtype="<i2")
    assert len(mono) == 320  # 20 ms at 16 kHz
    assert set(mono.tolist()) == {2000}


def test_tts_to_discord_upsamples_to_whole_stereo_frames():
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(24000)
        wf.writeframes(struct.pack("<480h", *([8000] * 480)))  # 20 ms
    pcm = tts_to_discord(buf.getvalue())
    assert len(pcm) % FRAME_BYTES == 0 and len(pcm) == FRAME_BYTES
    samples = np.frombuffer(pcm, dtype="<i2").reshape(-1, 2)
    assert (samples[:, 0] == samples[:, 1]).all()
    assert abs(int(samples[10, 0]) - 8000) < 5


# --- DAVE ------------------------------------------------------------------------


class _Session:
    def __init__(self, fail=False, passthrough=False):
        self.fail, self.passthrough = fail, passthrough
        self.calls = []

    def decrypt(self, user_id, media_type, data):
        self.calls.append((user_id, media_type, data))
        if self.fail:
            raise ValueError("no key")
        return b"plain:" + data

    def can_passthrough(self, user_id):
        return self.passthrough


def test_dave_decrypts_per_user():
    session = _Session()
    state = SimpleNamespace(dave_session=session, dave_protocol_version=1)
    assert decrypt_frame(state, 42, b"enc") == b"plain:enc"
    assert session.calls[0][0] == 42


def test_dave_passes_through_when_not_negotiated_or_silent():
    session = _Session()
    off = SimpleNamespace(dave_session=session, dave_protocol_version=0)
    on = SimpleNamespace(dave_session=session, dave_protocol_version=1)
    assert decrypt_frame(off, 42, b"raw") == b"raw"
    assert decrypt_frame(on, 42, OPUS_SILENCE) == OPUS_SILENCE
    assert session.calls == []


def test_dave_keeps_plain_frames_the_client_left_unencrypted():
    class _Plain(_Session):
        def decrypt(self, user_id, media_type, data):
            raise ValueError(
                "Failed to decrypt: DecryptionFailed("
                "UnencryptedWhenPassthroughDisabled)"
            )

    state = SimpleNamespace(dave_session=_Plain(), dave_protocol_version=1)
    assert decrypt_frame(state, 42, b"opus") == b"opus"


def test_dave_status_normalises_string_user_ids():
    from openjarvis.discord_voice.dave import status

    session = SimpleNamespace(ready=True, get_user_ids=lambda: ["42", "7"])
    state = SimpleNamespace(dave_session=session, dave_protocol_version=1)
    assert status(state) == (True, {42, 7})


def test_dave_failure_drops_frame_unless_passthrough_allowed():
    state = SimpleNamespace(dave_session=_Session(fail=True), dave_protocol_version=1)
    assert decrypt_frame(state, 42, b"enc") is None
    assert decrypt_frame(state, None, b"enc") is None
    state.dave_session = _Session(fail=True, passthrough=True)
    assert decrypt_frame(state, 42, b"enc") == b"enc"


def test_dave_never_passes_through_a_frame_still_encrypted():
    state = SimpleNamespace(
        dave_session=_Session(fail=True, passthrough=True), dave_protocol_version=1
    )
    assert decrypt_frame(state, 42, b"cipher\x01\xfa\xfa") is None


def test_corrupt_opus_frame_does_not_stop_receive():
    """One bad frame used to kill voice_recv's thread: no replies after that."""
    import pytest

    discord_opus = pytest.importorskip("discord.opus")
    recv_opus = pytest.importorskip("discord.ext.voice_recv.opus")
    from openjarvis.discord_voice.dave import harden_receive

    original = recv_opus.Decoder
    try:
        harden_receive()
        harden_receive()  # idempotent
        if not discord_opus.is_loaded():
            try:
                discord_opus._load_default()
            except Exception:  # noqa: BLE001
                pytest.skip("libopus not available")
        if not discord_opus.is_loaded():
            pytest.skip("libopus not available")
        decoder = recv_opus.Decoder()
        with pytest.raises(discord_opus.OpusError):
            original().decode(b"\x03\xff", fec=False)  # "corrupted stream"
        assert isinstance(decoder.decode(b"\x03\xff", fec=False), bytes)
        assert decoder.decode(OPUS_SILENCE, fec=False)
    finally:
        recv_opus.Decoder = original


def _packet(seq, ssrc=5):
    return SimpleNamespace(ssrc=ssrc, sequence=seq % 65536, timestamp=seq * 960)


def _drain(buffer):
    out = []
    while buffer.peek() is not None:
        out.append(buffer.pop().sequence)
    return out


def _jitter_buffer():
    from openjarvis.discord_voice.jitter import SequenceJitterBuffer

    return SequenceJitterBuffer()


def test_jitter_buffer_keeps_every_packet_of_a_burst():
    """A 1 s burst used to lose all but 10 packets: whole words went missing."""
    buffer = _jitter_buffer()
    for seq in range(100, 153):
        buffer.push(_packet(seq))
    assert _drain(buffer) == list(range(100, 153))


def test_jitter_buffer_restores_order_and_wraps():
    buffer = _jitter_buffer()
    got = []
    for seq in (65534, 0, 65535, 2, 1, 3):
        buffer.push(_packet(seq))
        got += _drain(buffer)
    assert got == [65534, 65535, 0, 1, 2, 3]


def test_jitter_buffer_skips_a_lost_packet_after_a_short_wait():
    buffer = _jitter_buffer()
    got = []
    for seq in (1, 2, 4, 5, 6, 7, 8, 9):  # 3 never arrives
        buffer.push(_packet(seq))
        got += _drain(buffer)
    assert got == [1, 2, 4, 5, 6, 7, 8, 9]
    buffer.push(_packet(3))  # far too late to play
    assert _drain(buffer) == []


def test_jitter_buffer_follows_a_restarted_sequence():
    """A client that restarts numbering must not be ignored for good."""
    buffer = _jitter_buffer()
    buffer.push(_packet(30_000))
    got = _drain(buffer)
    for seq in range(10, 110):
        buffer.push(_packet(seq))
        got += _drain(buffer)
    assert got[-1] == 109
    assert len(got) > 60


def test_harden_receive_makes_voice_recv_use_the_lossless_buffer():
    recv_opus = pytest.importorskip("discord.ext.voice_recv.opus")
    from openjarvis.discord_voice.dave import harden_receive
    from openjarvis.discord_voice.jitter import SequenceJitterBuffer

    harden_receive()
    waiter = SimpleNamespace(register=lambda d: None, unregister=lambda d: None)
    router = SimpleNamespace(
        waiter=waiter, sink=SimpleNamespace(wants_opus=lambda: True)
    )
    decoder = recv_opus.PacketDecoder(router, 5)
    assert isinstance(decoder._buffer, SequenceJitterBuffer)
    for seq in (1, 3, 4):  # 2 is late, not lost
        decoder.push_packet(_packet(seq))
    assert decoder._get_next_packet(0).sequence == 1
    assert decoder._get_next_packet(0) is None  # waits; used to flush and drop 4
    decoder.push_packet(_packet(2))
    assert [decoder._get_next_packet(0).sequence for _ in range(3)] == [2, 3, 4]


# --- segmenter -------------------------------------------------------------------


def _pcm(level, ms=20):
    return struct.pack(f"<{16 * ms}h", *([level] * 16 * ms))


def test_segmenter_ends_utterance_after_silence_by_time():
    started = []
    seg = UtteranceSegmenter(on_speech_start=lambda: started.append(1))
    t = 0.0
    for _ in range(25):  # 0.5 s of speech
        assert seg.feed(_pcm(3000), t) is None
        t += 0.02
    assert started == [1]
    assert seg.poll(t + 0.1) is None
    wav = seg.poll(t + 1.0)
    assert wav and wav.startswith(b"RIFF")


def test_segmenter_ignores_clicks_and_caps_length():
    seg = UtteranceSegmenter(max_seconds=1.0)
    seg.feed(_pcm(3000), 0.0)
    assert seg.poll(2.0) is None  # 20 ms click: discarded
    t, result = 3.0, None
    while result is None and t < 5:
        result = seg.feed(_pcm(3000), t)
        t += 0.02
    assert result is not None and t - 3.0 <= 1.1


# --- calendar ----------------------------------------------------------------------


NOW = datetime(2026, 12, 9, 9, 52, tzinfo=timezone.utc)


def _event(eid, minutes, **extra):
    start = (NOW + timedelta(minutes=minutes)).isoformat()
    return {"id": eid, "summary": eid, "start": {"dateTime": start}, **extra}


def test_due_events_window_and_filters():
    events = [
        _event("soon", 8),
        _event("later", 30),
        _event("started", -1),
        _event("cancelled", 5, status="cancelled"),
        _event("declined", 5, attendees=[{"self": True, "responseStatus": "declined"}]),
        {"id": "allday", "start": {"date": "2026-12-09"}},
    ]
    due = due_events(events, NOW, 10, set())
    assert [e.title for e in due] == ["soon"]
    assert due_events(events, NOW, 10, {due[0].key}) == []
    assert "in 8 minutes" in due[0].announcement(NOW)


def test_quiet_hours_across_midnight():
    at = lambda h, m=0: datetime(2026, 12, 9, h, m)  # noqa: E731
    assert in_quiet_hours(at(23), "22:00", "08:00")
    assert in_quiet_hours(at(7, 59), "22:00", "08:00")
    assert not in_quiet_hours(at(8), "22:00", "08:00")
    assert not in_quiet_hours(at(12), "22:00", "22:00")


def test_call_log_persists_and_prunes(tmp_path):
    path = tmp_path / "calls.json"
    log = CallLog(path)
    log.add("old", NOW - timedelta(days=3))
    log.add("new", NOW)
    assert CallLog(path).keys() == {"new"}


# --- conversation --------------------------------------------------------------------


def test_wake_word_rules():
    conv = CallConversation("Jarvis")
    assert conv.decide("what's the weather", 0).kind == IGNORE
    d = conv.decide("Jarvis, what's the weather?", 0)
    assert (d.kind, d.text) == (COMMAND, "what's the weather?")
    assert conv.decide("Jarvis.", 0).kind == WAKE
    d = conv.decide("what time is it", 5)  # follow-up window
    assert (d.kind, d.text) == (COMMAND, "what time is it")
    assert conv.decide("and tomorrow?", 6).kind == IGNORE  # window used up
    assert conv.decide("Jarvis", 10).kind == WAKE
    assert conv.decide("hello", 30).kind == IGNORE  # window expired
    assert conv.decide("Jarvis, goodbye", 31).kind == HANG_UP
    assert conv.decide("Jarvis stop", 32).kind == HUSH


def test_follow_up_after_reply_needs_no_wake_word():
    conv = CallConversation("Jarvis", follow_up_seconds=10)
    assert conv.decide("Jarvis, what's on today?", 0).kind == COMMAND
    assert conv.decide("chatter while he thinks", 3).kind == IGNORE
    conv.open_follow_up(20)  # reply finished speaking
    d = conv.decide("and tomorrow?", 25)
    assert (d.kind, d.text) == (COMMAND, "and tomorrow?")
    conv.open_follow_up(40)
    assert conv.decide("goodbye", 41).kind == HANG_UP
    conv.open_follow_up(60)
    assert conv.decide("talking to someone else", 71).kind == IGNORE  # too late


def test_follow_up_can_be_turned_off():
    conv = CallConversation("Jarvis", follow_up_seconds=0)
    conv.open_follow_up(0)
    assert conv.decide("and tomorrow?", 0.5).kind == IGNORE


def test_speakable_strips_markdown():
    text = "## Plan\n- **Buy** milk\n- See [docs](https://x.y) and `code`"
    assert speakable(text) == "Plan Buy milk See docs and code"


# --- bridge conversation loop ---------------------------------------------


class _FakeVC:
    def __init__(self):
        self.playing = self.paused = False
        self.stops = 0

    def is_playing(self):
        return self.playing

    def is_paused(self):
        return self.paused

    def pause(self):
        self.playing, self.paused = False, True

    def resume(self):
        self.playing, self.paused = True, False

    def stop(self):
        self.playing = self.paused = False
        self.stops += 1


def _bridge(monkeypatch, heard):
    from openjarvis.discord_voice import bridge as mod

    b = mod.DiscordVoiceBridge.__new__(mod.DiscordVoiceBridge)
    b.dv = SimpleNamespace(wake_word="Jarvis", idle_minutes=3, max_call_minutes=30)
    said, answered = [], []
    replies = iter(heard)
    monkeypatch.setattr(b, "_transcribe", lambda wav: next(replies), raising=False)

    async def say(call, text):
        said.append(text)

    async def answer(call, command, **kwargs):
        answered.append(command)

    monkeypatch.setattr(b, "_say", say, raising=False)
    monkeypatch.setattr(b, "_answer", answer, raising=False)
    call = mod._Call(
        conversation=CallConversation("Jarvis"), segmenter=UtteranceSegmenter()
    )
    call.vc = _FakeVC()
    return b, call, said, answered


def test_converse_routes_utterances(monkeypatch):
    heard = ["random chatter", "Jarvis", "email Maria", "Jarvis, goodbye"]
    b, call, said, answered = _bridge(monkeypatch, heard)

    async def run():
        for _ in heard:
            call.hear(b"wav")
        call.vc.playing = True
        call.pause_for_user()
        await b._converse(call)

    asyncio.run(run())
    assert said == ["Yes?", "Goodbye."]
    assert answered == ["email Maria"]
    # Chatter resumed the paused reply; the wake word stopped it.
    assert call.vc.stops >= 1


def test_converse_routes_answer_to_pending_confirmation(monkeypatch):
    b, call, said, answered = _bridge(monkeypatch, ["yes"])

    async def run():
        call.awaiting_confirmation = True
        call.hear(b"wav")
        task = asyncio.create_task(b._converse(call))
        await asyncio.sleep(0.05)
        call.ended.set()
        await task

    asyncio.run(run())
    assert call.confirm_answers.get_nowait() == "yes"
    assert answered == [] and said == []


def test_reply_opens_follow_up_window(speaking_bridge, monkeypatch):
    b, call, speaker = speaking_bridge
    monkeypatch.setattr(b, "_run_agent", lambda call, cmd: "**Sunny**", raising=False)
    call.busy = True
    asyncio.run(b._answer(call, "weather"))
    assert speaker.played == ["Sunny"] and not call.busy
    now = mod.time.monotonic()
    assert call.conversation.decide("and tomorrow?", now).kind == COMMAND


def test_converse_takes_only_answers_begun_after_the_question(monkeypatch):
    """Speech that began before the question (e.g. over the preamble) is no answer."""
    b, call, said, answered = _bridge(monkeypatch, ["yes", "no"])

    async def run():
        call.awaiting_confirmation = True
        call.confirm_asked_at = 100.0
        call.reply_speaking = True  # the reply waits at its sync point
        call.speech_started_at = 50.0
        call.hear(b"wav")  # began before the question: dropped
        call.speech_started_at = 150.0
        call.hear(b"wav")
        task = asyncio.create_task(b._converse(call))
        answer = await asyncio.to_thread(call.confirm_answers.get, True, 5)
        call.ended.set()
        await task
        return answer

    assert asyncio.run(run()) == "no"
    assert call.confirm_answers.empty()
    assert answered == [] and said == []
    # Answering the question stops the question, not the streamed reply.
    assert call.cuts == 0


# --- streamed replies ----------------------------------------------------------


def test_say_stream_plays_pieces_in_order_as_they_arrive(speaking_bridge):
    b, call, speaker = speaking_bridge

    async def run():
        pieces = asyncio.Queue()
        first_played = asyncio.Event()
        speaker.on_play = lambda text: first_played.set()
        task = asyncio.create_task(b._say_stream(call, pieces))
        pieces.put_nowait("**Hello** there, Nikos. ")
        await asyncio.wait_for(first_played.wait(), 5)
        assert not task.done()  # still waiting for the rest of the reply
        pieces.put_nowait("")  # nothing to say: skipped
        pieces.put_nowait("The second piece.")
        pieces.put_nowait(None)
        return await asyncio.wait_for(task, 5)

    first_audio = asyncio.run(run())
    assert speaker.played == ["Hello there, Nikos.", "The second piece."]
    assert first_audio is not None


def test_say_stream_stops_on_cut(speaking_bridge):
    b, call, speaker = speaking_bridge

    async def run():
        pieces = asyncio.Queue()
        speaker.on_play = lambda text: call.stop_speaking()
        for piece in ("First piece here. ", "Second piece here. ", None):
            pieces.put_nowait(piece)
        await asyncio.wait_for(b._say_stream(call, pieces), 5)

    asyncio.run(run())
    assert speaker.played == ["First piece here."]


def test_say_stream_stays_stopped_after_another_reply(speaking_bridge):
    """A "Yes?" after the barge-in resets ``call.cut``; the old reply stays cut."""
    b, call, speaker = speaking_bridge

    async def run():
        pieces = asyncio.Queue()
        cut, yes_played = asyncio.Event(), asyncio.Event()

        def on_play(text):
            if text == "First piece here.":
                call.stop_speaking()
                cut.set()
            elif text == "Yes?":
                yes_played.set()

        speaker.on_play = on_play
        task = asyncio.create_task(b._say_stream(call, pieces))
        pieces.put_nowait("First piece here. ")
        await asyncio.wait_for(cut.wait(), 5)
        await b._say(call, "Yes?")
        await asyncio.wait_for(yes_played.wait(), 5)
        pieces.put_nowait("Second piece here. ")
        pieces.put_nowait(None)
        await asyncio.wait_for(task, 5)

    asyncio.run(run())
    assert speaker.played == ["First piece here.", "Yes?"]


def test_say_stream_stops_when_the_call_ends(speaking_bridge):
    b, call, speaker = speaking_bridge

    async def run():
        pieces = asyncio.Queue()
        speaker.on_play = lambda text: call.ended.set()
        for piece in ("First piece here. ", "Second piece here. ", None):
            pieces.put_nowait(piece)
        await asyncio.wait_for(b._say_stream(call, pieces), 5)

    asyncio.run(run())
    assert speaker.played == ["First piece here."]


def test_answer_speaks_while_the_agent_runs(speaking_bridge, monkeypatch, caplog):
    import logging
    import threading

    from openjarvis.engine.streaming import current_reply

    b, call, speaker = speaking_bridge
    first_played = threading.Event()
    speaker.on_play = lambda text: first_played.set()
    spoken_early = []

    def run_agent(call, command):
        reply = current_reply()
        reply.feed("It is **sunny** today. ")
        reply.feed("Highs of twenty")
        spoken_early.append(first_played.wait(5))  # spoken while still writing
        reply.feed(" degrees.")
        return "It is **sunny** today. Highs of twenty degrees. Enjoy the walk!"

    monkeypatch.setattr(b, "_run_agent", run_agent, raising=False)
    call.busy = True
    with caplog.at_level(logging.INFO, logger=mod.logger.name):
        asyncio.run(b._answer(call, "weather", speech_ended=mod.time.monotonic()))
    assert spoken_early == [True]
    assert speaker.played == [
        "It is sunny today.",
        "Highs of twenty degrees.",
        "Enjoy the walk!",
    ]
    assert not call.busy and call.reply is None
    timing = [r.getMessage() for r in caplog.records if "Turn timing" in r.getMessage()]
    assert len(timing) == 1
    assert "agent start to first audio" in timing[0]
    assert "speech end to first audio" in timing[0]
    assert "n/a" not in timing[0]


def test_answer_speaks_done_when_reply_empty(speaking_bridge, monkeypatch):
    b, call, speaker = speaking_bridge
    monkeypatch.setattr(b, "_run_agent", lambda call, cmd: "", raising=False)
    asyncio.run(b._answer(call, "turn off the lights"))
    assert speaker.played == ["Done."]


def test_answer_speaks_done_when_only_markup_was_streamed(speaking_bridge, monkeypatch):
    from openjarvis.engine.streaming import current_reply

    b, call, speaker = speaking_bridge

    def run_agent(call, command):
        current_reply().feed("**")
        return "**"

    monkeypatch.setattr(b, "_run_agent", run_agent, raising=False)
    asyncio.run(b._answer(call, "turn off the lights"))
    assert speaker.played == ["Done."]


def test_answer_error_ends_the_speaker(speaking_bridge, monkeypatch):
    from openjarvis.engine.streaming import current_reply

    b, call, speaker = speaking_bridge

    def run_agent(call, command):
        current_reply().feed("Let me check that for you. ")
        raise RuntimeError("engine down")

    monkeypatch.setattr(b, "_run_agent", run_agent, raising=False)
    call.busy = True
    asyncio.run(asyncio.wait_for(b._answer(call, "weather"), 5))
    assert speaker.played == [
        "Let me check that for you.",
        "Sorry, something went wrong with that.",
    ]
    assert not call.busy and call.reply is None


def test_cut_answer_opens_no_follow_up(speaking_bridge, monkeypatch):
    b, call, speaker = speaking_bridge
    speaker.on_play = lambda text: call.stop_speaking()
    monkeypatch.setattr(
        b,
        "_run_agent",
        lambda call, cmd: "It is sunny today in Athens. Highs of twenty degrees.",
        raising=False,
    )
    asyncio.run(b._answer(call, "weather"))
    assert speaker.played == ["It is sunny today in Athens."]
    now = mod.time.monotonic()
    assert call.conversation.decide("and tomorrow?", now).kind == IGNORE


def _converse_while_thinking(speaking_bridge, monkeypatch, second):
    """Ask, then say ``second`` while the agent is still working on it."""
    import threading

    b, call, speaker = speaking_bridge
    b.dv.idle_minutes, b.dv.max_call_minutes = 3, 30
    heard = iter(["Jarvis, what's the weather", second])
    monkeypatch.setattr(b, "_transcribe", lambda wav: next(heard), raising=False)
    release = threading.Event()

    def run_agent(call, command):
        assert release.wait(5)
        return "It is sunny today in Athens."

    monkeypatch.setattr(b, "_run_agent", run_agent, raising=False)
    speaker.on_play = lambda text: (
        release.set() if text != "It is sunny today in Athens." else None
    )
    answer = b._answer

    async def run():
        answered = asyncio.Event()

        async def answer_and_note(*args, **kwargs):
            try:
                await answer(*args, **kwargs)
            finally:
                answered.set()

        monkeypatch.setattr(b, "_answer", answer_and_note, raising=False)
        call.hear(b"wav")
        call.hear(b"wav")
        task = asyncio.create_task(b._converse(call))
        await asyncio.wait_for(answered.wait(), 5)
        follow_up = call.conversation.decide("and tomorrow?", mod.time.monotonic())
        call.ended.set()
        await asyncio.wait_for(task, 5)
        return follow_up.kind

    return asyncio.run(run()), speaker.played


def test_busy_command_before_the_answer_keeps_the_answer(speaking_bridge, monkeypatch):
    """ "One moment" while the agent thinks is no barge-in on the answer."""
    follow_up, played = _converse_while_thinking(
        speaking_bridge, monkeypatch, "Jarvis, what time is it"
    )
    assert played == [
        "One moment, I'm still on the last request.",
        "It is sunny today in Athens.",
    ]
    assert follow_up == COMMAND


def test_wake_word_before_the_answer_keeps_the_answer(speaking_bridge, monkeypatch):
    _, played = _converse_while_thinking(speaking_bridge, monkeypatch, "Jarvis")
    assert played == ["Yes?", "It is sunny today in Athens."]


def test_answer_history_gets_the_final_content(speaking_bridge, monkeypatch):
    from openjarvis.engine.streaming import current_reply

    b, call, speaker = speaking_bridge

    class Agent:
        def run(self, query, context=None):
            current_reply().feed("Checking now. ")
            return SimpleNamespace(content="Checking now. It is sunny.")

    monkeypatch.setattr(b, "_make_agent", lambda call: Agent(), raising=False)
    monkeypatch.setattr(mod, "get_snapshot_service", lambda: None)
    asyncio.run(b._answer(call, "weather"))
    assert speaker.played == ["Checking now.", "It is sunny."]
    assert [m.content for m in call.history] == [
        "weather",
        "Checking now. It is sunny.",
    ]


# --- thinking on calls -----------------------------------------------------------


def test_calls_turn_thinking_off_by_default():
    from openjarvis.core.config import DiscordVoiceConfig
    from openjarvis.discord_voice.bridge import call_engine_options

    assert DiscordVoiceConfig().thinking is False
    assert call_engine_options(DiscordVoiceConfig()) == {
        "chat_template_kwargs": {"enable_thinking": False}
    }


def test_call_thinking_can_be_turned_back_on():
    from openjarvis.core.config import DiscordVoiceConfig
    from openjarvis.discord_voice.bridge import call_engine_options

    options = call_engine_options(DiscordVoiceConfig(thinking=True))
    assert options == {"chat_template_kwargs": {"enable_thinking": True}}


def test_call_engine_adds_thinking_switch_to_requests():
    from unittest.mock import MagicMock

    from openjarvis.discord_voice.bridge import CallEngine

    inner = MagicMock()
    inner.engine_id = "llamacpp"
    engine = CallEngine(inner, {"chat_template_kwargs": {"enable_thinking": False}})
    engine.generate([], model="qwen3.5:9b", tools=[])
    sent = inner.generate.call_args.kwargs
    assert sent["chat_template_kwargs"] == {"enable_thinking": False}
    assert sent["tools"] == []
    assert engine.engine_id == "llamacpp"


def test_voice_query_asks_for_tools_before_the_short_answer():
    # With thinking off, a bare "answer in short sentences" note made the
    # model reply "Let me check your calendar" and never call the tool.
    from openjarvis.discord_voice.conversation import voice_query

    query = voice_query("check my calendar for upcoming events")
    assert query.endswith("check my calendar for upcoming events")
    note = query.lower()
    assert "call it now" in note
    assert "never just say you will" in note
    assert note.index("tool") < note.index("short spoken sentences")


def test_serve_logging_keeps_the_bridge_info_lines():
    # The CLI sets the "openjarvis" logger to WARNING; the service's call
    # logs ("Heard", "Turn timing") must still reach the journal.
    import logging

    from openjarvis.cli.discord_cmd import _configure_logging

    names = ("openjarvis", "openjarvis.discord_voice", "discord")
    saved = {n: logging.getLogger(n).level for n in names}
    try:
        logging.getLogger("openjarvis").setLevel(logging.WARNING)
        _configure_logging(debug=False)
        assert logging.getLogger("openjarvis.discord_voice.bridge").isEnabledFor(
            logging.INFO
        )
        assert not logging.getLogger("discord.gateway").isEnabledFor(logging.INFO)
    finally:
        for name, level in saved.items():
            logging.getLogger(name).setLevel(level)
