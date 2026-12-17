"""Tests for the trace SQLite store."""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path

import pytest

from openjarvis.core.events import EventBus, EventType
from openjarvis.core.types import StepType, Trace, TraceStep
from openjarvis.traces.store import TraceStore


def test_shared_principal_trace_is_not_persisted(tmp_path: Path) -> None:
    store = TraceStore(tmp_path / "traces.db")
    store.save(
        _make_trace(
            requester_id="rest:key:shared",
            owner_id="rest:key:shared",
        )
    )
    assert store.count() == 0


def _make_trace(
    query: str = "test query",
    agent: str = "orchestrator",
    model: str = "qwen3:8b",
    engine: str = "ollama",
    outcome: str | None = None,
    feedback: float | None = None,
    num_steps: int = 2,
    owner_id: str = "rest:local",
    requester_id: str = "rest:local",
) -> Trace:
    """Helper to create a trace with steps."""
    now = time.time()
    steps = []
    for i in range(num_steps):
        steps.append(
            TraceStep(
                step_type=StepType.GENERATE if i % 2 == 0 else StepType.TOOL_CALL,
                timestamp=now + i * 0.1,
                duration_seconds=0.1 * (i + 1),
                input={"model": model} if i % 2 == 0 else {"tool": "calculator"},
                output={"tokens": 50} if i % 2 == 0 else {"success": True},
            )
        )
    trace = Trace(
        query=query,
        agent=agent,
        model=model,
        engine=engine,
        result="test result",
        outcome=outcome,
        feedback=feedback,
        started_at=now,
        ended_at=now + 1.0,
        total_tokens=100,
        total_latency_seconds=1.0,
        steps=steps,
        owner_id=owner_id,
        requester_id=requester_id,
    )
    return trace


class TestTraceStore:
    def test_creates_tables(self, tmp_path: Path) -> None:
        store = TraceStore(tmp_path / "test.db")
        assert store.count() == 0
        store.close()

    def test_expands_user_in_db_path(
        self,
        tmp_path: Path,
        monkeypatch,
    ) -> None:
        home = tmp_path / "home"
        cwd = tmp_path / "cwd"
        cwd.mkdir()
        # Path.expanduser reads HOME on POSIX and USERPROFILE on Windows.
        monkeypatch.setenv("HOME", str(home))
        monkeypatch.setenv("USERPROFILE", str(home))
        monkeypatch.chdir(cwd)

        store = TraceStore("~/.openjarvis/traces.db")
        store.close()

        assert (home / ".openjarvis" / "traces.db").exists()
        assert not (cwd / "~").exists()

    def test_save_and_get(self, tmp_path: Path) -> None:
        store = TraceStore(tmp_path / "test.db")
        trace = _make_trace()
        store.save(trace)

        retrieved = store.get(trace.trace_id)
        assert retrieved is not None
        assert retrieved.trace_id == trace.trace_id
        assert retrieved.query == "test query"
        assert retrieved.model == "qwen3:8b"
        assert retrieved.engine == "ollama"
        assert len(retrieved.steps) == 2
        assert retrieved.steps[0].step_type == StepType.GENERATE
        assert retrieved.steps[1].step_type == StepType.TOOL_CALL
        store.close()

    def test_get_nonexistent(self, tmp_path: Path) -> None:
        store = TraceStore(tmp_path / "test.db")
        assert store.get("nonexistent") is None
        store.close()

    def test_get_rejects_cross_owner(self, tmp_path: Path) -> None:
        store = TraceStore(tmp_path / "test.db")
        trace = _make_trace(owner_id="alice", requester_id="alice")
        store.save(trace)
        assert store.get(trace.trace_id, owner_id="alice") is not None
        assert store.get(trace.trace_id, owner_id="bob") is None
        store.close()

    def test_update_feedback_scoped_rejects_cross_owner(self, tmp_path: Path) -> None:
        store = TraceStore(tmp_path / "test.db")
        trace = _make_trace(owner_id="alice", requester_id="alice")
        store.save(trace)

        assert not store.update_feedback(
            trace.trace_id,
            0.9,
            owner_id="bob",
            requester_id="bob",
        )
        untouched = store.get(trace.trace_id)
        assert untouched is not None
        assert untouched.feedback is None

        assert store.update_feedback(
            trace.trace_id,
            0.9,
            owner_id="alice",
            requester_id="alice",
        )
        updated = store.get(trace.trace_id, owner_id="alice", requester_id="alice")
        assert updated is not None
        assert updated.feedback == pytest.approx(0.9)
        store.close()

    def test_count(self, tmp_path: Path) -> None:
        store = TraceStore(tmp_path / "test.db")
        store.save(_make_trace(query="q1"))
        store.save(_make_trace(query="q2"))
        store.save(_make_trace(query="q3"))
        assert store.count() == 3
        store.close()

    def test_concurrent_saves_are_serialized(self, tmp_path: Path) -> None:
        """Concurrent trace writes must not be lost on the shared connection."""
        from concurrent.futures import ThreadPoolExecutor

        store = TraceStore(tmp_path / "test.db")
        traces = []
        for i in range(64):
            trace = _make_trace(query=f"q{i}")
            trace.trace_id = f"trace-{i}"
            traces.append(trace)

        with ThreadPoolExecutor(max_workers=8) as pool:
            futures = [pool.submit(store.save, trace) for trace in traces]
            for future in futures:
                future.result()

        assert store.count() == len(traces)
        store.close()

    def test_list_traces_no_filter(self, tmp_path: Path) -> None:
        store = TraceStore(tmp_path / "test.db")
        store.save(_make_trace(query="q1"))
        store.save(_make_trace(query="q2"))
        traces = store.list_traces()
        assert len(traces) == 2
        store.close()

    def test_list_traces_filter_agent(self, tmp_path: Path) -> None:
        store = TraceStore(tmp_path / "test.db")
        store.save(_make_trace(agent="simple"))
        store.save(_make_trace(agent="orchestrator"))
        store.save(_make_trace(agent="simple"))
        traces = store.list_traces(agent="simple")
        assert len(traces) == 2
        assert all(t.agent == "simple" for t in traces)
        store.close()

    def test_list_traces_filter_model(self, tmp_path: Path) -> None:
        store = TraceStore(tmp_path / "test.db")
        store.save(_make_trace(model="qwen3:8b"))
        store.save(_make_trace(model="llama3:70b"))
        traces = store.list_traces(model="llama3:70b")
        assert len(traces) == 1
        assert traces[0].model == "llama3:70b"
        store.close()

    def test_list_traces_filter_owner(self, tmp_path: Path) -> None:
        store = TraceStore(tmp_path / "test.db")
        alice = _make_trace(query="alice", owner_id="alice", requester_id="alice")
        bob = _make_trace(query="bob", owner_id="bob", requester_id="bob")
        store.save(alice)
        store.save(bob)
        traces = store.list_traces(owner_id="alice")
        assert [trace.trace_id for trace in traces] == [alice.trace_id]
        store.close()

    def test_list_traces_filter_outcome(self, tmp_path: Path) -> None:
        store = TraceStore(tmp_path / "test.db")
        store.save(_make_trace(outcome="success"))
        store.save(_make_trace(outcome="failure"))
        store.save(_make_trace(outcome="success"))
        traces = store.list_traces(outcome="success")
        assert len(traces) == 2
        store.close()

    def test_list_traces_time_range(self, tmp_path: Path) -> None:
        store = TraceStore(tmp_path / "test.db")
        now = time.time()
        t1 = _make_trace(query="old")
        t1.started_at = now - 3600  # 1 hour ago
        t2 = _make_trace(query="recent")
        t2.started_at = now
        store.save(t1)
        store.save(t2)
        traces = store.list_traces(since=now - 60)
        assert len(traces) == 1
        assert traces[0].query == "recent"
        store.close()

    def test_list_traces_limit(self, tmp_path: Path) -> None:
        store = TraceStore(tmp_path / "test.db")
        for i in range(10):
            store.save(_make_trace(query=f"q{i}"))
        traces = store.list_traces(limit=3)
        assert len(traces) == 3
        store.close()

    def test_bus_subscription(self, tmp_path: Path) -> None:
        store = TraceStore(tmp_path / "test.db")
        bus = EventBus()
        store.subscribe_to_bus(bus)

        trace = _make_trace()
        bus.publish(EventType.TRACE_COMPLETE, {"trace": trace})

        assert store.count() == 1
        retrieved = store.get(trace.trace_id)
        assert retrieved is not None
        assert retrieved.query == trace.query
        store.close()

    def test_step_data_roundtrip(self, tmp_path: Path) -> None:
        store = TraceStore(tmp_path / "test.db")
        trace = _make_trace(num_steps=3)
        store.save(trace)

        retrieved = store.get(trace.trace_id)
        assert retrieved is not None
        assert len(retrieved.steps) == 3
        for orig, retr in zip(trace.steps, retrieved.steps):
            assert orig.step_type == retr.step_type
            assert orig.input == retr.input
            assert orig.output == retr.output
        store.close()

    def test_close_and_reopen(self, tmp_path: Path) -> None:
        db_path = tmp_path / "test.db"
        store = TraceStore(db_path)
        store.save(_make_trace())
        store.close()

        store2 = TraceStore(db_path)
        assert store2.count() == 1
        store2.close()

    def test_metadata_roundtrip(self, tmp_path: Path) -> None:
        store = TraceStore(tmp_path / "test.db")
        trace = _make_trace()
        trace.metadata = {"key": "value", "nested": [1, 2, 3]}
        store.save(trace)

        retrieved = store.get(trace.trace_id)
        assert retrieved is not None
        assert retrieved.metadata["key"] == "value"
        assert retrieved.metadata["nested"] == [1, 2, 3]
        store.close()

    def test_bytes_in_step_output_saved_as_base64(self, tmp_path: Path) -> None:
        # Gemini tool calls carry a binary thought_signature, which reaches
        # the step output through the agent's generate result.
        store = TraceStore(tmp_path / "test.db")
        trace = _make_trace(num_steps=1)
        trace.steps[0].output = {
            "tool_calls": [
                {
                    "id": "google_web_search",
                    "name": "web_search",
                    "arguments": '{"query": "x"}',
                    "thought_signature": b"\x01\x02sig",
                }
            ]
        }
        store.save(trace)

        retrieved = store.get(trace.trace_id)
        assert retrieved is not None
        call = retrieved.steps[0].output["tool_calls"][0]
        assert call["name"] == "web_search"
        assert call["thought_signature"] == "AQJzaWc="
        store.close()

    def test_bytes_in_metadata_and_messages(self, tmp_path: Path) -> None:
        store = TraceStore(tmp_path / "test.db")
        trace = _make_trace()
        trace.metadata = {"blob": bytearray(b"\xff")}
        trace.messages = [{"role": "assistant", "signature": b"\x00"}]
        store.save(trace)

        retrieved = store.get(trace.trace_id)
        assert retrieved is not None
        assert retrieved.metadata["blob"] == "/w=="
        assert retrieved.messages[0]["signature"] == "AA=="
        store.close()

    def test_other_unserializable_values_still_raise(self, tmp_path: Path) -> None:
        store = TraceStore(tmp_path / "test.db")
        trace = _make_trace()
        trace.metadata = {"obj": object()}
        with pytest.raises(TypeError, match="not JSON serializable"):
            store.save(trace)
        store.close()

    def test_step_failure_does_not_commit_a_partial_trace(self, tmp_path: Path) -> None:
        path = tmp_path / "test.db"
        store = TraceStore(path)
        trace = _make_trace(num_steps=2)
        trace.steps[1].output = {"unsupported": object()}
        with pytest.raises(TypeError, match="not JSON serializable"):
            store.save(trace)

        repaired = _make_trace(num_steps=1)
        store.save(repaired)
        store.close()

        reopened = TraceStore(path)
        assert reopened.get(trace.trace_id) is None
        assert reopened.get(repaired.trace_id) is not None
        assert reopened.count() == 1
        reopened.close()

    def test_legacy_db_migrates_owner_and_requester(self, tmp_path: Path) -> None:
        db_path = tmp_path / "legacy.db"
        conn = sqlite3.connect(str(db_path))
        conn.execute(
            """\
CREATE TABLE traces (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    trace_id             TEXT    NOT NULL UNIQUE,
    query                TEXT    NOT NULL DEFAULT '',
    agent                TEXT    NOT NULL DEFAULT '',
    model                TEXT    NOT NULL DEFAULT '',
    engine               TEXT    NOT NULL DEFAULT '',
    result               TEXT    NOT NULL DEFAULT '',
    outcome              TEXT,
    feedback             REAL,
    started_at           REAL    NOT NULL DEFAULT 0.0,
    ended_at             REAL    NOT NULL DEFAULT 0.0,
    total_tokens         INTEGER NOT NULL DEFAULT 0,
    total_latency_seconds REAL   NOT NULL DEFAULT 0.0,
    metadata             TEXT    NOT NULL DEFAULT '{}',
    messages             TEXT    NOT NULL DEFAULT '[]'
)
"""
        )
        conn.execute(
            """\
CREATE TABLE trace_steps (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    trace_id         TEXT    NOT NULL,
    step_index       INTEGER NOT NULL,
    step_type        TEXT    NOT NULL,
    timestamp        REAL    NOT NULL DEFAULT 0.0,
    duration_seconds REAL    NOT NULL DEFAULT 0.0,
    input            TEXT    NOT NULL DEFAULT '{}',
    output           TEXT    NOT NULL DEFAULT '{}',
    metadata         TEXT    NOT NULL DEFAULT '{}'
)
"""
        )
        conn.execute(
            "INSERT INTO traces (trace_id, query, agent, result) "
            "VALUES ('legacy-trace', 'q', 'a', 'r')"
        )
        conn.commit()
        conn.close()

        store = TraceStore(db_path)
        trace = store.get("legacy-trace")
        assert trace is not None
        assert trace.owner_id == "rest:local"
        assert trace.requester_id == "rest:local"
        assert store.update_feedback(
            "legacy-trace",
            0.7,
            owner_id="rest:local",
            requester_id="rest:local",
        )
        updated = store.get(
            "legacy-trace",
            owner_id="rest:local",
            requester_id="rest:local",
        )
        assert updated is not None
        assert updated.feedback == pytest.approx(0.7)
        assert store.list_traces(owner_id="rest:local")
        store.close()
