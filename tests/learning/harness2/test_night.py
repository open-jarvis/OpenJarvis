from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from openjarvis.agents.digest_store import DigestArtifact, DigestStore
from openjarvis.learning.harness2.adopt import active_tree_path
from openjarvis.learning.harness2.audit import read_audit_events
from openjarvis.learning.harness2.bootstrap import bootstrap_tree
from openjarvis.learning.harness2.improver import Experience, FakeImprover
from openjarvis.learning.harness2.lock import NightLock
from openjarvis.learning.harness2.night import Harness2NightRunner
from openjarvis.learning.harness2.paths import harness2_root
from openjarvis.learning.harness2.tree import fingerprint, load_tree, write_tree


def _minimal_tree() -> dict:
    return bootstrap_tree("jarvis", ["calendar"], "sir")


def _stub_solver(_messages: list[dict[str, str]]) -> str:
    return "Shadow digest narrative."


def _artifact(at: datetime) -> DigestArtifact:
    return DigestArtifact(
        text="Prior live digest.",
        audio_path=Path("/tmp/digest.mp3"),
        sections={"calendar": "standup"},
        sources_used=["gcalendar"],
        generated_at=at,
        model_used="test",
        voice_used="test",
    )


def _seed_store(db_path: Path, at: datetime) -> DigestStore:
    store = DigestStore(db_path=str(db_path))
    store.save(_artifact(at))
    return store


class _ReflectingImprover(FakeImprover):
    def reflect(
        self,
        *,
        evidence_dir: Path,
        adopted_tree: dict[str, Any],
        selected_label: str,
    ) -> Experience | None:
        _ = evidence_dir, adopted_tree, selected_label
        return Experience(
            cue="c",
            lesson="l",
            evidence="e",
            experience_md="# cue\nc\n\n# lesson\nl\n\n# evidence\ne\n",
        )


def test_no_digests_in_lookback_skips_without_adopt(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENJARVIS_HOME", str(tmp_path))
    old = datetime.now(timezone.utc) - timedelta(days=30)
    store = _seed_store(tmp_path / "digest.db", old)
    runner = Harness2NightRunner(
        store=store,
        collect_fn=lambda: "payload",
        improver=FakeImprover(),
        solver=_stub_solver,
    )

    result = runner.run_night()

    assert result.outcome == "skipped"
    assert result.detail == "skipped:no_task"
    assert result.adopted is False
    assert not active_tree_path().is_dir()
    assert read_audit_events()[-1]["reason"] == "no_task"


def test_happy_path_adopts_unless_dry_night(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENJARVIS_HOME", str(tmp_path))
    recent = datetime.now(timezone.utc) - timedelta(hours=1)
    store = _seed_store(tmp_path / "digest.db", recent)
    runner = Harness2NightRunner(
        store=store,
        collect_fn=lambda: "FROZEN_COLLECT",
        improver=_ReflectingImprover(),
        solver=_stub_solver,
    )

    dry = runner.run_night(dry_night=True)
    assert dry.outcome == "completed"
    assert dry.adopted is False
    assert not active_tree_path().is_dir()

    live = runner.run_night(dry_night=False)
    assert live.outcome == "completed"
    assert live.adopted is True
    assert active_tree_path().is_dir()
    assert "FROZEN_COLLECT" in load_tree(active_tree_path())["guardrails.md"]
    events = [e for e in read_audit_events() if e.get("op") == "adopt"]
    assert len(events) == 1
    lib = harness2_root() / "library" / "morning_digest"
    assert lib.is_dir() and any(lib.iterdir())


def test_lock_held_skips(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENJARVIS_HOME", str(tmp_path))
    recent = datetime.now(timezone.utc) - timedelta(hours=1)
    store = _seed_store(tmp_path / "digest.db", recent)
    lock = NightLock()
    assert lock.acquire()
    runner = Harness2NightRunner(
        store=store,
        collect_fn=lambda: "payload",
        improver=FakeImprover(),
        solver=_stub_solver,
        lock=lock,
    )

    result = runner.run_night()

    assert result.outcome == "skipped"
    assert result.detail == "skipped:lock_held"
    assert read_audit_events()[-1]["reason"] == "lock_held"
    lock.release()


def test_sequential_mode_rejected(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENJARVIS_HOME", str(tmp_path))
    recent = datetime.now(timezone.utc) - timedelta(hours=1)
    store = _seed_store(tmp_path / "digest.db", recent)
    monkeypatch.setattr(
        "openjarvis.learning.harness2.night.load_config",
        lambda: type(
            "Cfg",
            (),
            {
                "learning": type(
                    "L",
                    (),
                    {
                        "harness2": type(
                            "H2",
                            (),
                            {
                                "mode": "sequential",
                                "k": 1,
                                "max_tasks": 1,
                                "lookback_days": 7,
                                "domain": "morning_digest",
                                "improver": type("I", (), {"channel": "local"})(),
                                "limits": type(
                                    "Lim",
                                    (),
                                    {"always_on_char_cap": 24000},
                                )(),
                            },
                        )()
                    },
                )(),
                "digest": type(
                    "D",
                    (),
                    {
                        "persona": "jarvis",
                        "sections": ["calendar"],
                        "honorific": "sir",
                    },
                )(),
                "intelligence": type("Int", (), {"preferred_engine": "", "default_model": ""})(),
            },
        )(),
    )
    runner = Harness2NightRunner(
        store=store,
        collect_fn=lambda: "payload",
        improver=FakeImprover(),
        solver=_stub_solver,
    )

    import pytest

    with pytest.raises(NotImplementedError, match="parallel"):
        runner.run_night()