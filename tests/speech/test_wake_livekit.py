"""Tests for the LiveKit wake word backend wrapper."""

from __future__ import annotations

import numpy as np
import pytest

from openjarvis.speech import wake_livekit
from openjarvis.speech.wake_livekit import LiveKitWakeWordBackend


class _FakeStream:
    def __init__(self, scores):
        self._scores = scores
        self.reset_count = 0

    def feed(self, audio):
        return self._scores.pop(0) if self._scores else 0.0


class _FakeWakeWordModel:
    """Mimics livekit.wakeword.WakeWordModel with scripted scores."""

    instances = []

    def __init__(self, models=None, scores=None):
        self.loaded = []
        self.scores = scores or []
        self.reset_count = 0
        _FakeWakeWordModel.instances.append(self)

    def load_model(self, path, model_name=None):
        self.loaded.append((str(path), model_name))

    def predict(self, audio):
        score = self.scores.pop(0) if self.scores else 0.0
        return {"hydro": score}

    def reset(self):
        self.reset_count += 1


def _make_backend(monkeypatch, tmp_path, scores, threshold=0.5):
    model_file = tmp_path / "hydro.onnx"
    model_file.write_bytes(b"fake")
    scripted = []

    def factory(models=None, **kwargs):
        instance = _FakeWakeWordModel(models=models, scores=scores)
        scripted.append(instance)
        return instance

    monkeypatch.setattr(wake_livekit, "WakeWordModel", factory)
    backend = LiveKitWakeWordBackend(model_path=str(model_file), threshold=threshold)
    return backend, scripted


def _pcm(ms: int = 80) -> bytes:
    return np.zeros(16 * ms, dtype=np.int16).tobytes()


def test_process_returns_detection_above_threshold(monkeypatch, tmp_path):
    backend, _ = _make_backend(monkeypatch, tmp_path, scores=[0.1, 0.8])
    assert backend.process(_pcm()) is None
    detection = backend.process(_pcm())
    assert detection is not None
    assert detection.model == "hydro"
    assert detection.score == pytest.approx(0.8)


def test_process_none_below_threshold(monkeypatch, tmp_path):
    backend, _ = _make_backend(monkeypatch, tmp_path, scores=[0.49])
    assert backend.process(_pcm()) is None


def test_health_true_when_model_loads(monkeypatch, tmp_path):
    backend, _ = _make_backend(monkeypatch, tmp_path, scores=[])
    assert backend.health() is True


def test_health_false_when_model_file_missing(monkeypatch, tmp_path):
    monkeypatch.setattr(wake_livekit, "WakeWordModel", _FakeWakeWordModel)
    backend = LiveKitWakeWordBackend(model_path=str(tmp_path / "missing.onnx"))
    assert backend.health() is False
    assert "not found" in backend._last_error


def test_health_false_when_package_missing(monkeypatch, tmp_path):
    monkeypatch.setattr(wake_livekit, "WakeWordModel", None)
    model_file = tmp_path / "hydro.onnx"
    model_file.write_bytes(b"fake")
    backend = LiveKitWakeWordBackend(model_path=str(model_file))
    assert backend.health() is False
    assert "not installed" in backend._last_error


def test_reset_forwards_to_model(monkeypatch, tmp_path):
    backend, scripted = _make_backend(monkeypatch, tmp_path, scores=[0.1])
    backend.process(_pcm())  # force lazy load
    backend.reset()
    assert scripted[0].reset_count == 1


def test_reset_before_load_is_noop(monkeypatch, tmp_path):
    backend, _ = _make_backend(monkeypatch, tmp_path, scores=[])
    backend.reset()  # must not raise or load the model


def test_lazy_load_caches_model(monkeypatch, tmp_path):
    backend, scripted = _make_backend(monkeypatch, tmp_path, scores=[0.1, 0.1])
    backend.process(_pcm())
    backend.process(_pcm())
    assert len(scripted) == 1
