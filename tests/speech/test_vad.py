"""Voice-activity-detector selection and streaming behaviour."""

from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

from openjarvis.speech import vad as vad_module
from openjarvis.speech.vad import EnergyVAD, create_vad


def test_explicit_energy_backend_keeps_historic_frame_size() -> None:
    detector = create_vad(backend="energy")
    assert isinstance(detector, EnergyVAD)
    # 1024 keeps the pre-VAD chunking so the default path is unchanged.
    assert detector.frame_samples == 1024
    assert detector.sample_rate is None


def test_energy_detector_thresholds_on_rms() -> None:
    import numpy as np

    detector = EnergyVAD(threshold=500.0, frame_samples=512)
    assert detector.is_speech(np.zeros(512, dtype=np.float32)) is False
    loud = np.full(512, 0.5, dtype=np.float32)
    assert detector.is_speech(loud) is True


def test_unknown_backend_falls_back_to_energy() -> None:
    assert isinstance(create_vad(backend="does-not-exist"), EnergyVAD)


def test_silero_without_model_falls_back_to_energy(monkeypatch) -> None:
    monkeypatch.setattr(vad_module, "_resolve_model_path", lambda explicit: None)
    detector = create_vad(backend="silero")
    assert isinstance(detector, EnergyVAD)


def test_env_var_selects_backend(monkeypatch) -> None:
    monkeypatch.setenv("OPENJARVIS_VAD_BACKEND", "energy")
    monkeypatch.setattr(vad_module, "_resolve_model_path", lambda explicit: None)
    assert isinstance(create_vad(), EnergyVAD)


def _silero_model_path() -> str | None:
    return vad_module._resolve_model_path(None)


@pytest.mark.skipif(
    _silero_model_path() is None, reason="no silero_vad.onnx available locally"
)
def test_silero_runs_streaming_frames() -> None:
    pytest.importorskip("onnxruntime")
    import numpy as np

    detector = create_vad(backend="silero")
    assert detector.backend_id == "silero"
    assert detector.frame_samples == 512

    # Pure digital silence must not be reported as speech, and the streaming
    # state must survive repeated calls without raising.
    for _ in range(5):
        assert detector.is_speech(np.zeros(512, dtype=np.float32)) is False


def test_record_until_silence_uses_injected_vad(monkeypatch) -> None:
    calls = {"n": 0}

    class _Detector:
        backend_id = "test"
        frame_samples = 512
        sample_rate = None

        def reset(self) -> None:
            return None

        def is_speech(self, samples) -> bool:
            calls["n"] += 1
            return calls["n"] == 1  # first frame speech, then silence

    class _FakeStream:
        def __init__(self) -> None:
            self._frames = iter([bytes(512 * 2)] * 8)

        def __enter__(self):
            return self

        def __exit__(self, *exc_info):
            return None

        def read(self, chunk: int):
            return next(self._frames), False

    fake_sd = SimpleNamespace(RawInputStream=lambda **kwargs: _FakeStream())
    monkeypatch.setitem(sys.modules, "sounddevice", fake_sd)

    from openjarvis.speech.voice_io import record_until_silence

    record_until_silence(
        sample_rate=16000,
        silence_seconds=0.05,
        startup_silence_seconds=1,
        max_seconds=10,
        vad=_Detector(),
    )
    assert calls["n"] >= 2
