"""Tests for Faster-Whisper speech backend."""

from unittest.mock import MagicMock, create_autospec, patch

import pytest

from openjarvis.core.registry import SpeechRegistry
from openjarvis.speech.faster_whisper import FasterWhisperBackend


@pytest.fixture(autouse=True)
def _register_faster_whisper():
    """Re-register after any registry clear."""
    if not SpeechRegistry.contains("faster-whisper"):
        SpeechRegistry.register_value("faster-whisper", FasterWhisperBackend)


def test_faster_whisper_backend_registers():
    """Backend registers itself in SpeechRegistry."""
    assert SpeechRegistry.contains("faster-whisper")


def test_faster_whisper_transcribe():
    """Transcribe returns a TranscriptionResult."""
    from openjarvis.speech._stubs import TranscriptionResult

    mock_model = MagicMock()
    mock_segment = MagicMock()
    mock_segment.text = " Hello world"
    mock_segment.start = 0.0
    mock_segment.end = 1.2
    mock_segment.avg_logprob = -0.3

    mock_info = MagicMock()
    mock_info.language = "en"
    mock_info.language_probability = 0.95
    mock_info.duration = 1.5

    mock_model.transcribe.return_value = ([mock_segment], mock_info)

    with patch(
        "openjarvis.speech.faster_whisper.WhisperModel",
        return_value=mock_model,
    ):
        from openjarvis.speech.faster_whisper import FasterWhisperBackend

        backend = FasterWhisperBackend(model_size="base", device="cpu")
        result = backend.transcribe(b"fake audio bytes")

        assert isinstance(result, TranscriptionResult)
        assert result.text == "Hello world"
        assert result.language == "en"
        assert result.duration_seconds == 1.5


def test_faster_whisper_transcribe_temp_file_reopenable_and_removed():
    """The temp file must be closed before the model reads it, and gone after.

    On Windows, an open NamedTemporaryFile holds an exclusive handle, so
    PyAV's reopen of the path inside model.transcribe() fails with EACCES
    unless the file is closed first. Opening the path inside the mocked
    transcribe reproduces that failure mode on Windows.
    """
    import os

    mock_info = MagicMock()
    mock_info.language = "en"
    mock_info.language_probability = 0.95
    mock_info.duration = 1.5

    seen = {}

    def fake_transcribe(path, **kwargs):
        seen["path"] = path
        with open(path, "rb") as fh:
            seen["content"] = fh.read()
        return iter(()), mock_info

    mock_model = MagicMock()
    mock_model.transcribe.side_effect = fake_transcribe

    with patch(
        "openjarvis.speech.faster_whisper.WhisperModel",
        return_value=mock_model,
    ):
        backend = FasterWhisperBackend(model_size="base", device="cpu")
        backend.transcribe(b"fake audio bytes")

    assert seen["content"] == b"fake audio bytes"
    assert not os.path.exists(seen["path"])


def test_faster_whisper_transcribe_removes_temp_file_on_error():
    """The temp file is cleaned up even when transcription fails."""
    import os

    seen = {}

    def fake_transcribe(path, **kwargs):
        seen["path"] = path
        raise RuntimeError("decode failed")

    mock_model = MagicMock()
    mock_model.transcribe.side_effect = fake_transcribe

    with patch(
        "openjarvis.speech.faster_whisper.WhisperModel",
        return_value=mock_model,
    ):
        backend = FasterWhisperBackend(model_size="base", device="cpu")
        with pytest.raises(RuntimeError, match="decode failed"):
            backend.transcribe(b"fake audio bytes")

    assert "path" in seen
    assert not os.path.exists(seen["path"])
    assert "decode failed" in (backend.last_error() or "")


def test_faster_whisper_falls_back_from_unsupported_float16():
    mock_model = MagicMock()

    with (
        patch(
            "openjarvis.speech.faster_whisper.WhisperModel",
            return_value=mock_model,
        ) as mock_whisper,
        patch(
            "openjarvis.speech.faster_whisper.ctranslate2",
            MagicMock(
                get_supported_compute_types=MagicMock(return_value={"float32", "int8"})
            ),
        ),
    ):
        backend = FasterWhisperBackend(
            model_size="base",
            device="cpu",
            compute_type="float16",
        )
        assert backend._ensure_model() is mock_model

    mock_whisper.assert_called_once_with(
        "base", device="cpu", compute_type="int8", cpu_threads=0
    )


def test_faster_whisper_missing_dependency_hint_uses_desktop_extra():
    with patch("openjarvis.speech.faster_whisper.WhisperModel", new=None):
        backend = FasterWhisperBackend()

        with pytest.raises(ImportError) as excinfo:
            backend._ensure_model()

    assert "uv sync --extra desktop" in str(excinfo.value)
    assert "uv sync --extra speech" not in str(excinfo.value)


def test_faster_whisper_health_no_model():
    """Health returns False before model is loaded."""
    with patch(
        "openjarvis.speech.faster_whisper.WhisperModel",
        new=None,
    ):
        backend = FasterWhisperBackend()
        assert backend.health() is False
        assert "uv sync --extra desktop" in (backend.last_error() or "")


def test_faster_whisper_health_captures_load_error():
    with patch(
        "openjarvis.speech.faster_whisper.WhisperModel",
        side_effect=RuntimeError("missing cublas64_12.dll"),
    ):
        backend = FasterWhisperBackend()
        assert backend.health() is False
        assert "missing cublas64_12.dll" in (backend.last_error() or "")


def test_faster_whisper_supported_formats():
    """Backend supports standard audio formats."""
    with patch("openjarvis.speech.faster_whisper.WhisperModel"):
        from openjarvis.speech.faster_whisper import FasterWhisperBackend

        backend = FasterWhisperBackend.__new__(FasterWhisperBackend)
        formats = backend.supported_formats()
        assert "wav" in formats
        assert "mp3" in formats
        assert "webm" in formats


def _transcribe_signature(audio, *, language=None, hotwords=None, vad_filter=False):
    """Keyword shape of a current WhisperModel.transcribe."""


def _mock_model():
    model = MagicMock()
    info = MagicMock(language="en", language_probability=0.9, duration=1.0)
    model.transcribe = create_autospec(_transcribe_signature, return_value=([], info))
    return model


def test_faster_whisper_hotwords_enable_vad_filter():
    """A vocabulary hint is forwarded, always together with the VAD filter.

    Hotwords alone can make Whisper "hear" the hinted word in noise (#1301).
    """
    model = _mock_model()
    response = model.transcribe.return_value
    calls = []

    def transcribe(path, *, hotwords=None, vad_filter=False):
        calls.append((hotwords, vad_filter))
        return response

    model.transcribe = transcribe
    with patch("openjarvis.speech.faster_whisper.WhisperModel", return_value=model):
        backend = FasterWhisperBackend(model_size="base", device="cpu")
        backend.transcribe(b"audio", hotwords="Jarvis")

    assert calls == [("Jarvis", True)]


def test_faster_whisper_older_model_accepts_audio_without_unsupported_hint():
    model = _mock_model()
    response = model.transcribe.return_value
    calls = []

    def transcribe(path, *, language=None):
        calls.append(language)
        return response

    model.transcribe = transcribe
    with patch("openjarvis.speech.faster_whisper.WhisperModel", return_value=model):
        backend = FasterWhisperBackend(model_size="base", device="cpu")
        result = backend.transcribe(b"audio", language="en", hotwords="Jarvis")

    assert calls == ["en"]
    assert result.language == "en"


def test_faster_whisper_without_hotwords_keeps_defaults():
    model = _mock_model()
    with patch("openjarvis.speech.faster_whisper.WhisperModel", return_value=model):
        backend = FasterWhisperBackend(model_size="base", device="cpu")
        backend.transcribe(b"audio", language="en")

    assert model.transcribe.call_args.kwargs == {"language": "en", "vad_filter": True}


def test_faster_whisper_vad_can_be_turned_off():
    model = _mock_model()
    with patch("openjarvis.speech.faster_whisper.WhisperModel", return_value=model):
        backend = FasterWhisperBackend(
            model_size="base", device="cpu", vad_filter=False
        )
        backend.transcribe(b"audio", language="en")

    assert model.transcribe.call_args.kwargs == {"language": "en"}


def test_faster_whisper_configured_hotwords_merge_with_call_hotwords():
    """Configured vocabulary is always sent; a per-call hint is added once."""
    model = _mock_model()
    with patch("openjarvis.speech.faster_whisper.WhisperModel", return_value=model):
        backend = FasterWhisperBackend(
            model_size="base", device="cpu", hotwords="Jarvis, OpenJarvis, Firefox"
        )
        backend.transcribe(b"audio")
        first = model.transcribe.call_args.kwargs["hotwords"]
        backend.transcribe(b"audio", hotwords="jarvis")
        second = model.transcribe.call_args.kwargs["hotwords"]
        backend.transcribe(b"audio", hotwords="Discord")
        third = model.transcribe.call_args.kwargs["hotwords"]

    assert first == "Jarvis, OpenJarvis, Firefox"
    assert second == "Jarvis, OpenJarvis, Firefox"
    assert third == "Jarvis, OpenJarvis, Firefox, Discord"


def test_faster_whisper_passes_cpu_threads_to_model():
    with patch("openjarvis.speech.faster_whisper.WhisperModel") as cls:
        backend = FasterWhisperBackend(
            model_size="base", device="cpu", compute_type="int8", cpu_threads=8
        )
        backend._ensure_model()

    assert cls.call_args.kwargs["cpu_threads"] == 8


def test_faster_whisper_uses_configured_language_when_call_has_none():
    """Skipping detection saves an encoder pass and avoids wrong-language guesses."""
    model = _mock_model()
    with patch("openjarvis.speech.faster_whisper.WhisperModel", return_value=model):
        backend = FasterWhisperBackend(model_size="base", device="cpu", language="en")
        backend.transcribe(b"audio")
        assert model.transcribe.call_args.kwargs["language"] == "en"
        backend.transcribe(b"audio", language="de")
        assert model.transcribe.call_args.kwargs["language"] == "de"


# -- short encoder window ------------------------------------------------------


def _short_result(text="Jarvis, open Firefox."):
    from openjarvis.speech._stubs import TranscriptionResult

    return TranscriptionResult(text=text, language="en", duration_seconds=2.0)


def test_short_window_result_skips_full_transcribe():
    model = _mock_model()
    with (
        patch("openjarvis.speech.faster_whisper.WhisperModel", return_value=model),
        patch(
            "openjarvis.speech.faster_whisper._transcribe_short",
            return_value=_short_result(),
        ) as short,
    ):
        backend = FasterWhisperBackend(
            model_size="base", device="cpu", language="en", short_window=True
        )
        result = backend.transcribe(b"audio", hotwords="Jarvis")

    assert result.text == "Jarvis, open Firefox."
    assert short.call_args.kwargs["language"] == "en"
    assert short.call_args.kwargs["hotwords"] == "Jarvis"
    model.transcribe.assert_not_called()


def test_short_window_falls_back_to_full_window():
    """``None`` (doubtful output, long clip) or an error means the 30 s path."""
    model = _mock_model()
    with patch("openjarvis.speech.faster_whisper.WhisperModel", return_value=model):
        backend = FasterWhisperBackend(
            model_size="base", device="cpu", language="en", short_window=True
        )
        with patch(
            "openjarvis.speech.faster_whisper._transcribe_short", return_value=None
        ):
            backend.transcribe(b"audio")
        with patch(
            "openjarvis.speech.faster_whisper._transcribe_short",
            side_effect=RuntimeError("boom"),
        ):
            backend.transcribe(b"audio")

    assert model.transcribe.call_count == 2


def test_short_window_needs_a_known_language():
    model = _mock_model()
    with (
        patch("openjarvis.speech.faster_whisper.WhisperModel", return_value=model),
        patch("openjarvis.speech.faster_whisper._transcribe_short") as short,
    ):
        backend = FasterWhisperBackend(
            model_size="base", device="cpu", short_window=True
        )
        backend.transcribe(b"audio")

    short.assert_not_called()
    model.transcribe.assert_called_once()


def test_short_window_is_off_by_default_in_the_backend():
    model = _mock_model()
    with (
        patch("openjarvis.speech.faster_whisper.WhisperModel", return_value=model),
        patch("openjarvis.speech.faster_whisper._transcribe_short") as short,
    ):
        FasterWhisperBackend(model_size="base", device="cpu", language="en").transcribe(
            b"audio"
        )

    short.assert_not_called()


def test_doubtful_short_window_output_is_rejected():
    from openjarvis.speech.faster_whisper import _short_output_ok

    assert _short_output_ok("Jarvis, open Firefox.", avg_logprob=-0.2)
    assert not _short_output_ok("", avg_logprob=-0.2)
    assert not _short_output_ok("Jarvis, open Firefox.", avg_logprob=-1.5)
    assert not _short_output_ok("the the the the " * 20, avg_logprob=-0.1)


def test_short_window_size_rules():
    """Very short or long speech keeps the 30 s window; others get >= 10 s."""
    from openjarvis.speech.faster_whisper import _short_window_frames

    assert _short_window_frames(200) is None  # 2 s: unreliable when cut short
    assert _short_window_frames(300) == 1000  # 3 s -> 10 s minimum window
    assert _short_window_frames(900) == 1100  # 9 s + 2 s margin
    assert _short_window_frames(2600) is None  # 26 s: normal path
