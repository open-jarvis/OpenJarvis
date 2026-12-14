"""Faster-Whisper speech-to-text backend (local, CTranslate2-based)."""

from __future__ import annotations

import logging
import os
import tempfile
import zlib
from inspect import signature
from typing import Callable, List, NamedTuple, Optional

from openjarvis.core.registry import SpeechRegistry
from openjarvis.speech._stubs import Segment, SpeechBackend, TranscriptionResult

try:
    from faster_whisper import WhisperModel
except ImportError:
    WhisperModel = None  # type: ignore[assignment, misc]

try:
    import ctranslate2
except ImportError:
    ctranslate2 = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)


def _merge_hotwords(configured: str, extra: Optional[str]) -> str:
    """Join the configured hint with a per-call one, skipping repeated words."""
    words: List[str] = []
    for part in f"{configured},{extra or ''}".split(","):
        word = part.strip()
        if word and word.lower() not in {w.lower() for w in words}:
            words.append(word)
    return ", ".join(words)


# Whisper always encodes a 30 s window; a 3 s command pays for 27 s of
# padding, which is ~95% of the time on CPU. The encoder also accepts a window
# cut to the speech, which on large-v3-turbo gives the same text 5-10x faster.
# The model was trained on 30 s windows only, so windows stay at 10 s or more,
# and the output is checked: doubtful text is decoded again from a full window.
_SHORT_MAX_FRAMES = 2500  # 25 s; longer speech goes through the normal path
_SHORT_MIN_WINDOW = 1000  # 10 s
_SHORT_MARGIN_FRAMES = 200  # 2 s of padding after the speech
_FULL_WINDOW_FRAMES = 3000
# A cut window mangles some one-word clips ("Yes." -> "Iege", "Jarvis" ->
# "Java's"). Those score under -0.5; words it gets right mostly score above.
_FEW_WORDS_FRAMES = 200  # 2 s of speech
_FEW_WORDS_LOG_PROB = -0.5
_LOG_PROB_THRESHOLD = -1.0  # faster-whisper's defaults for a retry
_COMPRESSION_RATIO_THRESHOLD = 2.4
_NO_SPEECH_THRESHOLD = 0.6
# How much surer the plain decoding must be to overrule a hotword that only
# the hinted one heard.
_HOTWORD_LOG_PROB_MARGIN = 0.2


class _Decoding(NamedTuple):
    text: str
    avg_logprob: float
    no_speech_prob: float = 0.0


def _pick_decoding(hinted: _Decoding, plain: _Decoding, hotwords: str) -> _Decoding:
    """Choose between decoding with and without the hotword hint.

    Whisper gets the hint as text that was already said. That helps it spell a
    name, but it may also skip the name ("Jarvis, play music" -> "play
    music") or hear it in an unrelated short word ("Yes." -> "Jarvis").
    """
    words = [word.strip().lower() for word in hotwords.split(",") if word.strip()]

    def has_hotword(decoding: _Decoding) -> bool:
        return any(word in decoding.text.lower() for word in words)

    if has_hotword(plain) and not has_hotword(hinted):
        return plain
    margin = 0.0
    if has_hotword(hinted) and not has_hotword(plain):
        margin = _HOTWORD_LOG_PROB_MARGIN
    return hinted if hinted.avg_logprob > plain.avg_logprob - margin else plain


def _short_window_frames(speech_frames: int) -> Optional[int]:
    """Encoder window for ``speech_frames`` of speech; ``None`` = use 30 s."""
    if speech_frames > _SHORT_MAX_FRAMES:
        return None
    return min(
        max(speech_frames + _SHORT_MARGIN_FRAMES, _SHORT_MIN_WINDOW),
        _FULL_WINDOW_FRAMES,
    )


def _is_repetitive(text: str) -> bool:
    data = text.encode("utf-8")
    return len(data) / len(zlib.compress(data)) > _COMPRESSION_RATIO_THRESHOLD


def _short_output_ok(
    text: str, avg_logprob: float, min_logprob: float = _LOG_PROB_THRESHOLD
) -> bool:
    """False for output that is empty, unsure, or repeating itself."""
    return bool(
        text.strip() and avg_logprob >= min_logprob and not _is_repetitive(text)
    )


def _decode_best_window(
    decode: Callable[[int], _Decoding], speech_frames: int
) -> Optional[_Decoding]:
    """Decode from the cut window, then from the full one if that is doubtful.

    ``decode`` takes the window size in frames. Returns ``None`` for speech too
    long for this path.
    """
    frames = _short_window_frames(speech_frames)
    if frames is None:
        return None
    min_logprob = (
        _FEW_WORDS_LOG_PROB
        if speech_frames < _FEW_WORDS_FRAMES
        else _LOG_PROB_THRESHOLD
    )
    best = decode(frames)
    if frames < _FULL_WINDOW_FRAMES and not _short_output_ok(
        best.text, best.avg_logprob, min_logprob
    ):
        logger.debug("Cut window doubtful (%.2f): %r", best.avg_logprob, best.text)
        best = decode(_FULL_WINDOW_FRAMES)
    silent = (
        best.no_speech_prob > _NO_SPEECH_THRESHOLD
        and best.avg_logprob < _LOG_PROB_THRESHOLD
    )  # same rule as faster-whisper
    if silent or _is_repetitive(best.text):
        return best._replace(text="")
    return best


def _transcribe_short(
    model: "WhisperModel",
    path: str,
    *,
    language: str,
    hotwords: str,
    vad_filter: bool,
) -> Optional[TranscriptionResult]:
    """Transcribe with the encoder window cut to the speech.

    Returns ``None`` for long speech, which the normal path handles.
    """
    import ctranslate2 as ct2
    import numpy as np
    from faster_whisper.audio import decode_audio
    from faster_whisper.tokenizer import Tokenizer
    from faster_whisper.transcribe import get_suppressed_tokens
    from faster_whisper.vad import VadOptions, collect_chunks, get_speech_timestamps

    rate = model.feature_extractor.sampling_rate
    audio = decode_audio(path, sampling_rate=rate)
    duration = len(audio) / rate
    if vad_filter:
        speech = get_speech_timestamps(audio, VadOptions(), sampling_rate=rate)
        if not speech:
            return TranscriptionResult(
                text="", language=language, duration_seconds=duration
            )
        audio = np.concatenate(collect_chunks(audio, speech, sampling_rate=rate)[0])
    speech_seconds = len(audio) / rate
    speech_frames = int(speech_seconds * 100)
    if _short_window_frames(speech_frames) is None:
        return None

    tokenizer = Tokenizer(
        model.hf_tokenizer,
        model.model.is_multilingual,
        task="transcribe",
        language=language,
    )
    suppress_tokens = get_suppressed_tokens(tokenizer, [-1])
    all_features = model.feature_extractor(audio)

    def decode(frames: int) -> _Decoding:
        features = all_features[:, :frames]
        features = np.pad(features, ((0, 0), (0, frames - features.shape[-1])))
        encoder_output = model.model.encode(
            ct2.StorageView.from_array(np.ascontiguousarray(features[None]))
        )

        def generate(hint: Optional[str]) -> _Decoding:
            result = model.model.generate(
                encoder_output,
                [
                    model.get_prompt(
                        tokenizer, [], without_timestamps=True, hotwords=hint
                    )
                ],
                beam_size=5,
                max_length=model.max_length,
                return_scores=True,
                return_no_speech_prob=True,
                suppress_blank=True,
                suppress_tokens=suppress_tokens,
            )[0]
            tokens = result.sequences_ids[0]
            return _Decoding(
                text=tokenizer.decode(tokens).strip(),
                avg_logprob=result.scores[0] * len(tokens) / (len(tokens) + 1),
                no_speech_prob=result.no_speech_prob,
            )

        # Each takes ~0.05 s against ~0.45 s for the encoder pass they share.
        plain = generate(None)
        if not hotwords:
            return plain
        return _pick_decoding(generate(hotwords), plain, hotwords)

    best = _decode_best_window(decode, speech_frames)
    if best is None:
        return None
    text = best.text
    segments = [Segment(text=text, start=0.0, end=speech_seconds)] if text else []
    return TranscriptionResult(
        text=text,
        language=language,
        confidence=None,
        duration_seconds=duration,
        segments=segments,
    )


@SpeechRegistry.register("faster-whisper")
class FasterWhisperBackend(SpeechBackend):
    """Local speech-to-text using Faster-Whisper (CTranslate2)."""

    backend_id = "faster-whisper"
    supports_hotwords = True

    def __init__(
        self,
        model_size: str = "base",
        device: str = "auto",
        compute_type: str = "float16",
        vad_filter: bool = True,
        hotwords: str = "",
        cpu_threads: int = 0,
        language: str = "",
        short_window: bool = False,
    ) -> None:
        self._model_size = model_size
        # Silero VAD drops silence and noise before decoding, which stops
        # Whisper hallucinating words ("Thank you.") on quiet audio.
        self._vad_filter = vad_filter
        # Vocabulary always hinted to the model (names it otherwise mishears).
        self._hotwords = hotwords.strip()
        self._cpu_threads = cpu_threads  # 0 = CTranslate2 default (4)
        # Used when a caller names no language; language detection costs a
        # whole extra encoder pass and can misfire on short clips.
        self._language = language.strip()
        # Cut the encoder window to the speech (see ``_transcribe_short``).
        self._short_window = short_window
        self._device = device
        self._compute_type = compute_type
        self._model: Optional[WhisperModel] = None
        self._last_error: Optional[str] = None

    def _resolve_compute_type(self) -> str:
        """Pick a CTranslate2 compute type supported by the configured device."""
        if ctranslate2 is None:
            return self._compute_type

        try:
            supported = set(ctranslate2.get_supported_compute_types(self._device))
        except Exception as exc:
            logger.debug(
                "Could not inspect CTranslate2 compute types for %s: %s",
                self._device,
                exc,
            )
            return self._compute_type

        if self._compute_type in supported:
            return self._compute_type

        preferences = (
            ("int8", "float32", "int8_float32", "int16")
            if self._compute_type == "float16"
            else ("float32", "int8", "int8_float32", "int16")
        )
        fallback = next((value for value in preferences if value in supported), None)
        if fallback is None:
            return self._compute_type

        logger.warning(
            "CTranslate2 compute_type=%r is not supported on device=%r; "
            "using %r instead",
            self._compute_type,
            self._device,
            fallback,
        )
        return fallback

    def _ensure_model(self) -> WhisperModel:
        """Lazy-load the Whisper model on first use."""
        if self._model is None:
            if WhisperModel is None:
                self._last_error = (
                    "faster-whisper is not installed. "
                    "Install with: uv sync --extra desktop"
                )
                raise ImportError(self._last_error)
            compute_type = self._resolve_compute_type()
            self._model = WhisperModel(
                self._model_size,
                device=self._device,
                compute_type=compute_type,
                cpu_threads=self._cpu_threads,
            )
        self._last_error = None
        return self._model

    def transcribe(
        self,
        audio: bytes,
        *,
        format: str = "wav",
        language: Optional[str] = None,
        hotwords: Optional[str] = None,
    ) -> TranscriptionResult:
        """Transcribe audio bytes using Faster-Whisper."""
        try:
            model = self._ensure_model()

            # Write audio to a temp file (faster-whisper needs a file path).
            # delete=False + manual unlink: on Windows an open
            # NamedTemporaryFile holds an exclusive handle, so PyAV's reopen
            # of tmp.name inside model.transcribe() fails with EACCES.
            suffix = f".{format}" if not format.startswith(".") else format
            tmp = tempfile.NamedTemporaryFile(suffix=suffix, delete=False)
            try:
                with tmp:
                    tmp.write(audio)

                kwargs: dict = {}
                language = language or self._language
                if language:
                    kwargs["language"] = language
                hint = _merge_hotwords(self._hotwords, hotwords)
                if self._short_window and language:
                    try:
                        short = _transcribe_short(
                            model,
                            tmp.name,
                            language=language,
                            hotwords=hint,
                            vad_filter=self._vad_filter,
                        )
                    except Exception as exc:
                        logger.debug("Short-window transcription failed: %s", exc)
                        short = None
                    if short is not None:
                        self._last_error = None
                        return short
                params = signature(model.transcribe).parameters
                # Older supported Faster-Whisper releases lack this keyword.
                if hint and "hotwords" in params:
                    # A vocabulary hint fixes names Whisper otherwise
                    # mishears ("Jarvis" -> "Charis", "Service"). On its own
                    # it can make the model "hear" the hinted word in noise,
                    # so it always comes with the VAD filter (#1301).
                    kwargs["hotwords"] = hint
                    kwargs["vad_filter"] = True
                elif self._vad_filter and "vad_filter" in params:
                    kwargs["vad_filter"] = True

                segments_iter, info = model.transcribe(tmp.name, **kwargs)
                segments_list = list(segments_iter)
            finally:
                try:
                    os.unlink(tmp.name)
                except OSError as unlink_exc:
                    logger.debug(
                        "Could not remove temp audio file %s: %s",
                        tmp.name,
                        unlink_exc,
                    )
        except Exception as exc:
            self._last_error = str(exc)
            raise

        # Build result
        text = "".join(seg.text for seg in segments_list).strip()
        segments = [
            Segment(
                text=seg.text.strip(),
                start=seg.start,
                end=seg.end,
                confidence=None,
            )
            for seg in segments_list
        ]

        self._last_error = None
        return TranscriptionResult(
            text=text,
            language=getattr(info, "language", None),
            confidence=getattr(info, "language_probability", None),
            duration_seconds=getattr(info, "duration", 0.0),
            segments=segments,
        )

    def health(self) -> bool:
        """Check if model is loaded or loadable."""
        try:
            self._ensure_model()
            return True
        except Exception as exc:
            self._last_error = str(exc)
            logger.debug("Faster-Whisper health check failed: %s", exc)
            return False

    def last_error(self) -> Optional[str]:
        """Return the last model load or transcription error, if any."""
        return self._last_error

    def supported_formats(self) -> List[str]:
        """Supported audio formats (same as ffmpeg/Whisper)."""
        return ["wav", "mp3", "m4a", "ogg", "flac", "webm"]
