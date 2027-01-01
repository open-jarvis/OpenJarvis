"""Wake-word backend selection and streaming behaviour."""

from __future__ import annotations

import importlib.util
from types import SimpleNamespace

import pytest

from openjarvis.speech import wake as wake_module
from openjarvis.speech.wake import OpenWakeWordBackend, create_wake_word


def _config(**kwargs) -> SimpleNamespace:
    """Config stand-in with just the ``[speech]`` wake fields the factory reads."""
    fields = {"wake_backend": "none", "wake_model": "hey_jarvis", "wake_threshold": 0.5}
    fields.update(kwargs)
    return SimpleNamespace(speech=SimpleNamespace(**fields))


def _has_openwakeword() -> bool:
    return importlib.util.find_spec("openwakeword") is not None


def test_disabled_by_default_returns_none() -> None:
    # "none" is the default: callers keep their previous (STT) wake strategy.
    assert create_wake_word(config=_config()) is None


def test_explicit_none_returns_none() -> None:
    assert create_wake_word(backend="none", config=_config(wake_backend="openwakeword")) is None


def test_unknown_backend_returns_none() -> None:
    assert create_wake_word(backend="does-not-exist", config=_config()) is None


def test_env_var_can_override_config(monkeypatch) -> None:
    monkeypatch.setenv("OPENJARVIS_WAKE_BACKEND", "none")
    assert create_wake_word(config=_config(wake_backend="openwakeword")) is None


def test_model_load_failure_returns_none(monkeypatch) -> None:
    def _boom(*args, **kwargs):
        raise RuntimeError("no model")

    monkeypatch.setattr(wake_module, "OpenWakeWordBackend", _boom)
    assert create_wake_word(backend="openwakeword", config=_config()) is None


@pytest.mark.skipif(not _has_openwakeword(), reason="openwakeword not installed")
def test_openwakeword_backend_streams_frames() -> None:
    import numpy as np

    backend = create_wake_word(backend="openwakeword", config=_config())
    assert isinstance(backend, OpenWakeWordBackend)
    assert backend.backend_id == "openwakeword"
    assert backend.sample_rate == 16000
    assert backend.frame_samples == 1280

    # Digital silence must not look like the wake word, and feeding frames
    # smaller than 1280 must survive the internal buffer boundary.
    for _ in range(4):
        assert backend.score(np.zeros(480, dtype=np.float32)) < backend.threshold


@pytest.mark.skipif(not _has_openwakeword(), reason="openwakeword not installed")
def test_detected_respects_threshold() -> None:
    import numpy as np

    backend = create_wake_word(backend="openwakeword", config=_config())
    backend.threshold = 1.1  # impossible score -> never detected
    assert backend.detected(np.zeros(1280, dtype=np.int16)) is False


@pytest.mark.skipif(not _has_openwakeword(), reason="openwakeword not installed")
def test_reset_clears_streaming_state() -> None:
    import numpy as np

    backend = create_wake_word(backend="openwakeword", config=_config())
    backend.score(np.zeros(1280, dtype=np.int16))
    backend.reset()
    assert backend._buffer.size == 0
