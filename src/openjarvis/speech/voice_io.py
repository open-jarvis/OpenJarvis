"""Microphone recording with silence detection and audio playback helpers."""

from __future__ import annotations

import io
import logging
import threading
import wave
from collections import deque
from pathlib import Path
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)

_SAMPLE_RATE = 16000
_CHANNELS = 1
_CHUNK = 1024
_SILENCE_THRESHOLD = 500  # RMS below this → silence
_SILENCE_SECONDS = 1.5  # seconds of silence before auto-stop
_STARTUP_SILENCE_SECONDS = 5.0  # give up early if speech never begins
_MAX_RECORD_SECONDS = 30  # safety ceiling, counted from when speech starts
_PREROLL_SECONDS = 0.5  # audio kept from just before speech starts
_NOISE_MARGIN = 2.5  # speech must be this many times louder than the noise floor


def _rms(data: bytes) -> float:
    """Compute RMS amplitude of 16-bit PCM bytes."""
    import struct

    n = len(data) // 2
    if n == 0:
        return 0.0
    shorts = struct.unpack(f"{n}h", data[: n * 2])
    return (sum(s * s for s in shorts) / n) ** 0.5


class AmbientNoise:
    """Learn the level and sound of constant background noise (fans, hum).

    The noise floor is the quietest chunk heard in the last few seconds:
    speech always has pauses, but a PC fan never stops, so the minimum
    tracks the fan and ignores the talking. Anything not clearly louder than
    that floor (``margin`` times) is treated as silence. Quiet chunks are
    also kept as a noise sample, which ``denoise`` subtracts from a recording
    before it goes to speech-to-text.

    One instance is shared by a whole voice session (see ``ambient_noise``),
    so what it learns carries over between utterances.
    """

    _HISTORY_SECONDS = 3.0
    _SAMPLE_SECONDS = 1.0
    _MIN_CHUNKS = 3  # until this many chunks are heard, trust no floor
    _DENOISE_MIN_FLOOR = 40.0  # below this the room is quiet; leave audio alone

    def __init__(
        self, *, margin: float = _NOISE_MARGIN, sample_rate: int = _SAMPLE_RATE
    ) -> None:
        self.margin = margin
        chunks_per_second = sample_rate / _CHUNK
        self._history: deque[float] = deque(
            maxlen=max(self._MIN_CHUNKS, int(self._HISTORY_SECONDS * chunks_per_second))
        )
        self._sample: deque[bytes] = deque(
            maxlen=max(1, int(self._SAMPLE_SECONDS * chunks_per_second))
        )
        self._lock = threading.Lock()

    @property
    def floor(self) -> float:
        """RMS level of the background noise (0 until anything is heard)."""
        with self._lock:
            return min(self._history) if self._history else 0.0

    def observe(self, data: bytes, amplitude: Optional[float] = None) -> float:
        """Record one chunk; return the RMS level speech must now exceed."""
        if amplitude is None:
            amplitude = _rms(data)
        with self._lock:
            self._history.append(amplitude)
            floor = min(self._history)
            # Too little heard yet: the current chunk may be the noise itself,
            # so nothing counts as speech until the floor has settled.
            if len(self._history) < self._MIN_CHUNKS:
                return float("inf")
            if amplitude <= floor * 1.5:
                self._sample.append(data)
            return floor * self.margin

    def threshold(self, base: float) -> float:
        """The higher of ``base`` and the learned floor times the margin."""
        return max(base, self.floor * self.margin)

    def noise_sample(self) -> bytes:
        with self._lock:
            return b"".join(self._sample)

    def denoise(self, pcm: bytes) -> bytes:
        """Subtract the learned noise from 16-bit PCM; unchanged if not useful."""
        if self.floor < self._DENOISE_MIN_FLOOR:
            return pcm
        sample = self.noise_sample()
        try:
            return reduce_stationary_noise(pcm, sample)
        except Exception:  # numpy missing or odd input: send the audio as-is
            logger.debug("Noise reduction skipped", exc_info=True)
            return pcm

    def reset(self) -> None:
        with self._lock:
            self._history.clear()
            self._sample.clear()


_N_FFT = 512  # 32 ms at 16 kHz


def reduce_stationary_noise(
    pcm: bytes,
    noise_pcm: bytes,
    *,
    strength: float = 1.5,
    min_gain: float = 0.1,
) -> bytes:
    """Spectral-gate constant noise out of 16-bit mono PCM.

    ``noise_pcm`` is a recording of the noise alone. Its average spectrum is
    subtracted from every frame of ``pcm``; bins that are mostly noise are
    turned down to ``min_gain`` rather than to zero, which keeps the
    "underwater" artefacts that confuse speech-to-text away. Returns ``pcm``
    unchanged when the noise sample is shorter than one analysis frame.
    """
    import numpy as np

    x = np.frombuffer(pcm[: len(pcm) // 2 * 2], dtype="<i2").astype(np.float32)
    noise = np.frombuffer(noise_pcm[: len(noise_pcm) // 2 * 2], dtype="<i2").astype(
        np.float32
    )
    if len(noise) < _N_FFT or len(x) == 0:
        return pcm

    hop = _N_FFT // 2
    # sqrt of a periodic Hann window, used for analysis and synthesis: their
    # product overlaps to exactly 1 at 50% hop, so untouched audio comes back
    # unchanged.
    window = np.sqrt(0.5 - 0.5 * np.cos(2 * np.pi * np.arange(_N_FFT) / _N_FFT))

    def frames(signal: Any) -> Any:
        count = 1 + (len(signal) - _N_FFT) // hop
        idx = np.arange(_N_FFT)[None, :] + hop * np.arange(count)[:, None]
        return signal[idx] * window

    noise_mag = np.abs(np.fft.rfft(frames(noise), axis=1)).mean(axis=0)

    padded = np.concatenate(
        [np.zeros(_N_FFT, np.float32), x, np.zeros(_N_FFT + hop, np.float32)]
    )
    spec = np.fft.rfft(frames(padded), axis=1)
    mag = np.abs(spec)
    gain = np.clip(1.0 - strength * noise_mag / (mag + 1e-6), min_gain, 1.0)
    # Smooth over neighbouring frames so isolated bins don't flicker on and
    # off ("musical noise").
    if len(gain) >= 3:
        gain[1:-1] = (gain[:-2] + gain[1:-1] + gain[2:]) / 3.0
    out_frames = np.fft.irfft(spec * gain, n=_N_FFT, axis=1) * window

    out = np.zeros(len(padded), np.float32)
    for i, frame in enumerate(out_frames):
        out[i * hop : i * hop + _N_FFT] += frame
    out = out[_N_FFT : _N_FFT + len(x)]
    return np.clip(np.round(out), -32768, 32767).astype("<i2").tobytes()


ambient_noise = AmbientNoise()  # shared by every recording in this process


def record_until_silence(
    *,
    sample_rate: int = _SAMPLE_RATE,
    silence_threshold: int = _SILENCE_THRESHOLD,
    silence_seconds: float = _SILENCE_SECONDS,
    startup_silence_seconds: Optional[float] = _STARTUP_SILENCE_SECONDS,
    max_seconds: float = _MAX_RECORD_SECONDS,
    require_speech: bool = False,
    noise: Optional[AmbientNoise] = None,
    denoise: bool = True,
) -> bytes:
    """Record from the default microphone until silence is detected.

    Returns raw WAV bytes (16-bit mono). With ``require_speech`` set, returns
    ``b""`` when no chunk ever rose above ``silence_threshold``, so callers
    that listen continuously never transcribe (and hallucinate on) silence.

    With ``noise`` (usually the shared ``ambient_noise``), constant
    background noise is learned while recording: "silence" then means "no
    louder than the noise", so a whirring PC neither starts a recording nor
    keeps one from ending, and with ``denoise`` the noise is subtracted from
    the audio before it is returned. The noise is only learned before speech
    starts, so a long sentence never comes to look like background noise.

    ``startup_silence_seconds`` is how long to wait for speech to begin
    (``None``: wait as long as it takes). ``max_seconds`` counts from when
    speech begins; the recording keeps the last ``_PREROLL_SECONDS`` before
    it so the first word is not clipped.
    Raises RuntimeError if sounddevice is not installed.
    """
    try:
        import sounddevice as sd
    except ImportError:
        raise RuntimeError(
            "sounddevice is required for voice input. "
            "Install with: pip install sounddevice"
        )

    chunks_per_second = sample_rate / _CHUNK
    silence_chunks = int(silence_seconds * chunks_per_second)
    startup_silence_chunks = (
        None
        if startup_silence_seconds is None
        else max(1, int(startup_silence_seconds * chunks_per_second))
    )
    max_chunks = max(1, int(max_seconds * chunks_per_second))
    preroll_chunks = max(1, int(_PREROLL_SECONDS * chunks_per_second))

    preroll: deque[bytes] = deque(maxlen=preroll_chunks)
    frames: list[bytes] = []
    silence_count = 0
    waited = 0
    has_speech = False

    with sd.RawInputStream(
        samplerate=sample_rate,
        channels=_CHANNELS,
        dtype="int16",
        blocksize=_CHUNK,
    ) as stream:
        while True:
            raw, _ = stream.read(_CHUNK)
            data = bytes(raw)
            amplitude = _rms(data)

            if not has_speech:
                threshold: float = silence_threshold
                if noise is not None:
                    threshold = max(threshold, noise.observe(data, amplitude))
                preroll.append(data)
                waited += 1
                if amplitude > threshold:
                    has_speech = True
                    frames = list(preroll)
                elif startup_silence_chunks is not None and (
                    waited >= startup_silence_chunks
                ):
                    break
                continue

            # Speaking: compare against the floor learned before speech began.
            frames.append(data)
            threshold = silence_threshold
            if noise is not None:
                threshold = noise.threshold(threshold)
            if amplitude > threshold:
                silence_count = 0
            else:
                silence_count += 1
            if silence_count >= silence_chunks or len(frames) >= max_chunks:
                break

    if not has_speech:
        if require_speech:
            return b""
        frames = list(preroll)
    if noise is not None and denoise:
        frames = [noise.denoise(b"".join(frames))]
    return _frames_to_wav(frames, sample_rate)


def _frames_to_wav(frames: list[bytes], sample_rate: int) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(_CHANNELS)
        wf.setsampwidth(2)  # 16-bit
        wf.setframerate(sample_rate)
        wf.writeframes(b"".join(frames))
    return buf.getvalue()


def play_audio_file(path: str | Path) -> None:
    """Decode and play an audio file using its own sample rate.

    Decode errors propagate. Encoded or corrupt file bytes must never be
    interpreted as raw PCM, unlike the raw-audio fallback in ``play_wav``.
    """
    try:
        import sounddevice as sd
        import soundfile as sf
    except ImportError:
        raise RuntimeError(
            "sounddevice and soundfile are required for audio playback. "
            "Install with: pip install 'openjarvis[speech]'"
        ) from None

    data, sample_rate = sf.read(str(path), dtype="float32")
    try:
        sd.play(data, sample_rate)
        sd.wait()
    finally:
        sd.stop()


def _decode_wav(audio: bytes, sample_rate: int) -> tuple[Any, int]:
    """Decode WAV bytes to float32 samples, falling back to raw 16-bit PCM."""
    import numpy as np
    import soundfile as sf

    buf = io.BytesIO(audio)
    try:
        data, sr = sf.read(buf, dtype="float32")
    except Exception:
        # Fall back: treat as raw PCM
        import struct

        n = len(audio) // 2
        data = (
            np.array(struct.unpack(f"{n}h", audio[: n * 2]), dtype="float32") / 32768.0
        )
        sr = sample_rate
    return data, sr


def _require_playback_deps() -> None:
    try:
        import numpy  # noqa: F401
        import sounddevice  # noqa: F401
        import soundfile  # noqa: F401
    except ImportError:
        raise RuntimeError(
            "sounddevice, numpy, and soundfile are required for voice output. "
            "Install with: pip install sounddevice numpy soundfile"
        )


def play_wav(audio: bytes, sample_rate: int = 24000) -> None:
    """Play raw WAV bytes through the default output device.

    If the bytes are a valid WAV file, sample rate is read from the header;
    otherwise ``sample_rate`` is used as a fallback.
    """
    _require_playback_deps()
    import sounddevice as sd

    data, sr = _decode_wav(audio, sample_rate)
    sd.play(data, sr)
    sd.wait()


def play_wav_interruptible(
    audio: bytes,
    sample_rate: int = 24000,
    *,
    interrupt: threading.Event,
) -> bool:
    """Play WAV bytes, stopping as soon as ``interrupt`` is set.

    Returns True when the clip played to the end, False when it was cut off.
    """
    _require_playback_deps()
    import sounddevice as sd

    if interrupt.is_set():
        return False
    data, sr = _decode_wav(audio, sample_rate)
    sd.play(data, sr)
    try:
        if interrupt.wait(timeout=len(data) / float(sr)):
            sd.stop()
            return False
        sd.wait()
        return True
    except BaseException:
        sd.stop()
        raise


class BargeInMonitor:
    """Watch the microphone while Jarvis speaks and capture an interruption.

    Runs on a background thread. While idle it keeps a short pre-roll buffer
    and looks for sustained sound above ``threshold`` (set higher than the
    normal silence threshold so the speakers leaking into the mic don't
    trigger it). Once triggered, ``triggered`` is set immediately -- so
    playback can stop at once -- and recording continues until the speaker
    falls silent; ``wait_for_utterance`` then returns the WAV bytes.
    ``resume`` re-arms the monitor after a false trigger.
    """

    _WINDOW_CHUNKS = 5  # ~0.32 s at 16 kHz / 1024-sample chunks
    _LOUD_CHUNKS = 4  # loud chunks within the window needed to trigger

    def __init__(
        self,
        *,
        threshold: int = 1500,
        sample_rate: int = _SAMPLE_RATE,
        silence_threshold: int = _SILENCE_THRESHOLD,
        silence_seconds: float = 1.0,
        max_seconds: float = _MAX_RECORD_SECONDS,
        preroll_seconds: float = 0.5,
        stream_factory: Optional[Callable[[], Any]] = None,
        noise: Optional[AmbientNoise] = None,
    ) -> None:
        self.threshold = threshold
        # Read-only here: the floor learned while listening. Jarvis's own
        # voice is playing now, so it must not be learned as "noise".
        self._noise = noise
        self.sample_rate = sample_rate
        self.silence_threshold = silence_threshold
        chunks_per_second = sample_rate / _CHUNK
        self._silence_chunks = max(1, int(silence_seconds * chunks_per_second))
        self._max_chunks = max(1, int(max_seconds * chunks_per_second))
        self._preroll_chunks = max(1, int(preroll_seconds * chunks_per_second))
        self._stream_factory = stream_factory or self._default_stream
        self.triggered = threading.Event()
        self._done = threading.Event()
        self._closed = threading.Event()
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self.error: Optional[BaseException] = None
        self._reset_state()

    def _default_stream(self) -> Any:
        import sounddevice as sd

        return sd.RawInputStream(
            samplerate=self.sample_rate,
            channels=_CHANNELS,
            dtype="int16",
            blocksize=_CHUNK,
        )

    def _reset_state(self) -> None:
        self._recording = False
        self._preroll: deque[bytes] = deque(maxlen=self._preroll_chunks)
        self._window: deque[bool] = deque(maxlen=self._WINDOW_CHUNKS)
        self._frames: list[bytes] = []
        self._silence = 0
        self._utterance = b""

    def start(self) -> "BargeInMonitor":
        self._thread = threading.Thread(
            target=self._run, name="voice-barge-in", daemon=True
        )
        self._thread.start()
        return self

    def _run(self) -> None:
        try:
            with self._stream_factory() as stream:
                while not self._closed.is_set():
                    raw, _ = stream.read(_CHUNK)
                    self.feed(bytes(raw))
        except Exception as exc:  # mic busy/missing: barge-in just stays off
            self.error = exc
            logger.debug("Barge-in monitor stopped", exc_info=True)
        finally:
            self._done.set()

    def feed(self, data: bytes) -> None:
        """Process one chunk of 16-bit mono PCM (called by the reader thread)."""
        with self._lock:
            if self._done.is_set():
                return
            amplitude = _rms(data)
            trigger = self.threshold
            silence = self.silence_threshold
            if self._noise is not None:
                trigger = self._noise.threshold(trigger)
                silence = self._noise.threshold(silence)
            if not self._recording:
                self._preroll.append(data)
                self._window.append(amplitude > trigger)
                if sum(self._window) >= self._LOUD_CHUNKS:
                    self._recording = True
                    self._frames = list(self._preroll)
                    self._silence = 0
                    self.triggered.set()
                return
            self._frames.append(data)
            if amplitude > silence:
                self._silence = 0
            else:
                self._silence += 1
            if (
                self._silence >= self._silence_chunks
                or len(self._frames) >= self._max_chunks
            ):
                frames = self._frames
                if self._noise is not None:
                    frames = [self._noise.denoise(b"".join(frames))]
                self._utterance = _frames_to_wav(frames, self.sample_rate)
                self._done.set()

    def wait_for_utterance(self, timeout: Optional[float] = None) -> bytes:
        """Block until the interrupting utterance ends; return it as WAV."""
        self._done.wait(timeout)
        with self._lock:
            return self._utterance

    def resume(self) -> None:
        """Re-arm after a false trigger (echo or noise)."""
        with self._lock:
            if self._closed.is_set() or self.error is not None:
                return
            self._reset_state()
            self.triggered.clear()
            self._done.clear()

    def close(self) -> None:
        self._closed.set()
        self._done.set()
        if self._thread is not None:
            self._thread.join(timeout=0.5)


__all__ = [
    "AmbientNoise",
    "BargeInMonitor",
    "ambient_noise",
    "play_audio_file",
    "play_wav",
    "play_wav_interruptible",
    "record_until_silence",
    "reduce_stationary_noise",
]
