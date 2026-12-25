"""Tests for Faster-Whisper speech backend."""

from unittest.mock import MagicMock, patch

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

    mock_whisper.assert_called_once_with("base", device="cpu", compute_type="int8")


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


def _mock_model():
    model = MagicMock()
    info = MagicMock(language="en", language_probability=0.9, duration=1.0)
    model.transcribe.return_value = ([], info)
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

    assert model.transcribe.call_args.kwargs == {"language": "en"}


@pytest.mark.parametrize("lazy", [False, True])
def test_faster_whisper_auto_retries_missing_cuda_library_on_cpu(lazy):
    """Retry even if the GPU error occurs while consuming lazy segments."""
    from pathlib import Path
    from types import SimpleNamespace

    gpu, cpu = _mock_model(), _mock_model()
    error = RuntimeError("Library cublas64_12.dll is not found or cannot be loaded")
    paths = []

    def transcribe_gpu(path, *, language=None, hotwords=None, vad_filter=False):
        paths.append(path)
        if not lazy:
            raise error

        def segments():
            yield SimpleNamespace(text=" partial", start=0.0, end=0.5)
            raise error

        return segments(), gpu.transcribe_info

    gpu.transcribe = transcribe_gpu
    cpu_info = SimpleNamespace(language="en", language_probability=0.9, duration=1.0)

    def transcribe_cpu(path, *, language=None, hotwords=None, vad_filter=False):
        paths.append(path)
        assert Path(path).read_bytes() == b"audio"
        assert (language, hotwords, vad_filter) == ("en", "Jarvis", True)
        return [SimpleNamespace(text=" complete", start=0.0, end=1.0)], cpu_info

    cpu.transcribe = transcribe_cpu
    with (
        patch(
            "openjarvis.speech.faster_whisper.WhisperModel", side_effect=[gpu, cpu]
        ) as loader,
        patch("openjarvis.speech.faster_whisper.ctranslate2", new=None),
    ):
        backend = FasterWhisperBackend()
        result = backend.transcribe(b"audio", language="en", hotwords="Jarvis")
        # Subsequent requests reuse the working CPU model instead of retrying CUDA.
        again = backend.transcribe(b"audio", language="en", hotwords="Jarvis")

    assert result.text == again.text == "complete"
    assert result.language == "en"
    assert result.segments[0].text == "complete"
    assert backend.last_error() is None
    assert paths[0] == paths[1]
    assert not any(Path(path).exists() for path in paths)
    assert loader.call_args_list == [
        (("base",), {"device": "auto", "compute_type": "float16"}),
        (("base",), {"device": "cpu", "compute_type": "int8"}),
    ]


@pytest.mark.parametrize(
    ("device", "message"),
    [
        ("auto", "decode failed"),
        ("cuda", "Library cublas64_12.dll is not found or cannot be loaded"),
    ],
)
def test_faster_whisper_does_not_retry_other_errors_or_explicit_cuda(device, message):
    model = _mock_model()
    model.transcribe.side_effect = RuntimeError(message)
    with patch(
        "openjarvis.speech.faster_whisper.WhisperModel", return_value=model
    ) as loader:
        backend = FasterWhisperBackend(device=device)
        with pytest.raises(RuntimeError, match=message):
            backend.transcribe(b"audio")
    assert loader.call_count == 1
    assert backend.last_error() == message
