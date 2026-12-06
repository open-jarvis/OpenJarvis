"""Shadow integration: full PPC night through adopt with delivery spies."""

from datetime import datetime, timedelta, timezone
from pathlib import Path

from openjarvis.agents.digest_store import DigestArtifact, DigestStore
from openjarvis.learning.harness2.adopt import active_tree_path, adopt_tree
from openjarvis.learning.harness2.audit import read_audit_events
from openjarvis.learning.harness2.bootstrap import bootstrap_tree
from openjarvis.learning.harness2.improver import FakeImprover
from openjarvis.learning.harness2.night import Harness2NightRunner
from openjarvis.learning.harness2.tree import fingerprint, load_tree, write_tree


def _stub_solver(_messages: list[dict[str, str]]) -> str:
    return "Good morning sir. Integration shadow briefing."


def _artifact(at: datetime) -> DigestArtifact:
    return DigestArtifact(
        text="Prior live digest for contrast.",
        audio_path=Path("/tmp/prior.mp3"),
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


def _install_delivery_spies(monkeypatch, counts: dict[str, int]) -> None:
    def _tts(*_args, **_kwargs):
        counts["tts"] += 1
        raise AssertionError("TTS must not run during harness2 night probes")

    def _whatsapp_send(*_args, **_kwargs):
        counts["whatsapp"] += 1
        raise AssertionError("WhatsApp send must not run during harness2 night probes")

    monkeypatch.setattr(
        "openjarvis.tools.text_to_speech.TextToSpeechTool.execute",
        _tts,
    )
    monkeypatch.setattr(
        "openjarvis.channels.whatsapp.WhatsAppChannel.send",
        _whatsapp_send,
    )


def test_full_night_shadow_integrates_ppc_adopt_without_delivery(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("OPENJARVIS_HOME", str(tmp_path))
    recent = datetime.now(timezone.utc) - timedelta(hours=2)
    store = _seed_store(tmp_path / "digest.db", recent)

    seed = tmp_path / "seed-candidate"
    write_tree(seed, bootstrap_tree("jarvis", ["calendar"], "sir"))
    before_fp = adopt_tree(seed, reason="integration_seed")
    assert active_tree_path().is_dir()

    delivery = {"tts": 0, "whatsapp": 0}
    _install_delivery_spies(monkeypatch, delivery)

    collect_marker = "INTEGRATION_COLLECT_PAYLOAD"
    runner = Harness2NightRunner(
        store=store,
        collect_fn=lambda: collect_marker,
        improver=FakeImprover(),
        solver=_stub_solver,
    )

    result = runner.run_night(dry_night=False, force=True)

    assert result.outcome == "completed"
    assert result.adopted is True
    after_fp = fingerprint(load_tree(active_tree_path()))
    assert after_fp != before_fp
    assert result.after_fp == after_fp
    assert collect_marker in load_tree(active_tree_path())["guardrails.md"]

    adopt_events = [e for e in read_audit_events() if e.get("op") == "adopt"]
    assert len(adopt_events) >= 2
    night_adopt = adopt_events[-1]
    assert night_adopt["reason"] == "night_ppc"
    assert night_adopt["before_fp"] == before_fp
    assert night_adopt["after_fp"] == after_fp

    assert delivery == {"tts": 0, "whatsapp": 0}