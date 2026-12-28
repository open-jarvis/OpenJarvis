"""``/v1/savings`` must not count calls served by the cloud engine as local."""

from __future__ import annotations

import time

import pytest

pytest.importorskip("fastapi")

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from openjarvis.core.types import TOKEN_COUNTING_VERSION, TelemetryRecord  # noqa: E402
from openjarvis.server.routes import router  # noqa: E402
from openjarvis.telemetry.store import TelemetryStore  # noqa: E402


@pytest.mark.parametrize(
    ("engine", "model", "counted"),
    [
        # Paid models whose names match none of the cloud name prefixes.
        ("cloud", "deepseek-v4-pro", 0),
        ("cloud", "MiniMax-M2.5", 0),
        ("cloud", "codex/gpt-4o", 0),
        # Local engines keep counting, wherever their host is.
        ("vllm", "deepseek-v4-pro", 1),
        ("ollama", "qwen3:8b", 1),
    ],
)
def test_savings_skips_cloud_engine_rows(
    tmp_path, monkeypatch, engine, model, counted
) -> None:
    monkeypatch.setattr("openjarvis.core.config.DEFAULT_CONFIG_DIR", tmp_path)
    store = TelemetryStore(tmp_path / "telemetry.db")
    store.record(
        TelemetryRecord(
            timestamp=time.time(),
            model_id=model,
            engine=engine,
            prompt_tokens=1000,
            completion_tokens=500,
            total_tokens=1500,
            token_counting_version=TOKEN_COUNTING_VERSION,
        )
    )
    store.close()
    app = FastAPI()
    app.include_router(router)

    data = TestClient(app).get("/v1/savings").json()

    assert data["total_calls"] == counted
    assert data["total_tokens"] == 1500 * counted
