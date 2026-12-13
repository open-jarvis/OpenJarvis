import json
from pathlib import Path

from openjarvis.learning.harness2.adopt import adopt_tree, rollback_previous
from openjarvis.learning.harness2.audit import append_audit, read_audit_events
from openjarvis.learning.harness2.bootstrap import bootstrap_tree
from openjarvis.learning.harness2.lock import NightLock
from openjarvis.learning.harness2.paths import harness2_root
from openjarvis.learning.harness2.tree import fingerprint, load_tree, write_tree


def _candidate(tmp_path: Path, honorific: str) -> Path:
    tree = bootstrap_tree("jarvis", ["calendar"], honorific)
    path = tmp_path / f"candidate-{honorific}"
    write_tree(path, tree)
    return path


def _active_dir(root: Path) -> Path:
    return root / "trees" / "active"


def test_adopt_atomic_and_audited(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENJARVIS_HOME", str(tmp_path))
    root = harness2_root()
    src = _candidate(tmp_path, "sir")

    after_fp = adopt_tree(src, reason="probe_won")

    assert load_tree(_active_dir(root)) == load_tree(src)
    assert fingerprint(load_tree(_active_dir(root))) == after_fp
    assert (_active_dir(root).parent / "active.staging").exists() is False

    events = read_audit_events(root)
    assert len(events) == 1
    row = events[0]
    assert row["op"] == "adopt"
    assert row["before_fp"] == ""
    assert row["after_fp"] == after_fp
    assert row["reason"] == "probe_won"
    assert (root / "audit" / "snapshots" / after_fp).is_dir()


def test_rollback_restores_previous(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENJARVIS_HOME", str(tmp_path))
    root = harness2_root()
    src_a = _candidate(tmp_path, "sir")
    src_b = _candidate(tmp_path, "captain")

    fp_a = adopt_tree(src_a, reason="first")
    fp_b = adopt_tree(src_b, reason="second")
    assert fingerprint(load_tree(_active_dir(root))) == fp_b

    restored = rollback_previous()
    assert restored == fp_a
    assert fingerprint(load_tree(_active_dir(root))) == fp_a

    events = [e for e in read_audit_events(root) if e["op"] in {"adopt", "rollback"}]
    assert events[-1]["op"] == "rollback"
    assert events[-1]["after_fp"] == fp_a
    assert events[-1]["before_fp"] == fp_b


def test_lock_blocks_second_acquire(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENJARVIS_HOME", str(tmp_path))
    lock = NightLock()
    assert lock.acquire()
    assert lock.acquire() is False
    lock.release()
    assert lock.acquire()


def test_adopt_records_night_metadata(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENJARVIS_HOME", str(tmp_path))
    src = _candidate(tmp_path, "sir")
    adopt_tree(src, reason="night", night_id="n-1", mode="parallel", k=2)
    row = read_audit_events()[-1]
    assert row["night_id"] == "n-1"
    assert row["mode"] == "parallel"
    assert row["k"] == 2


def test_adopt_durable_audit_before_active_swap(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENJARVIS_HOME", str(tmp_path))
    from openjarvis.learning.harness2 import adopt as adopt_mod

    root = harness2_root()
    src = _candidate(tmp_path, "sir")
    audit_seen: list[int] = []
    original = adopt_mod._atomic_swap

    def _wrapped(staging, active):
        events = read_audit_events(root)
        assert any(e.get("op") == "adopt" for e in events)
        assert events[-1].get("after_fp")
        audit_seen.append(1)
        return original(staging, active)

    monkeypatch.setattr(adopt_mod, "_atomic_swap", _wrapped)
    adopt_tree(src, reason="order_check", root=root)
    assert audit_seen == [1]


def test_append_audit_jsonl_append_only(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENJARVIS_HOME", str(tmp_path))
    root = harness2_root()
    append_audit({"op": "skipped", "detail": "no_task"})
    append_audit({"op": "kept_base"})
    path = root / "audit" / "events.jsonl"
    lines = path.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 2
    assert json.loads(lines[0])["op"] == "skipped"
    assert "ts" in json.loads(lines[1])