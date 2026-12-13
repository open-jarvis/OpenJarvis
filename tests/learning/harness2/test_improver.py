import copy
import json
from pathlib import Path

import pytest

from openjarvis.learning.harness2.evidence import RedactionError, build_evidence_dir
from openjarvis.learning.harness2.improver import (
    ChannelSwitchingImprover,
    CloudImproverError,
    Experience,
    FakeImprover,
    ImproverValidationError,
    LocalChatImprover,
    resolve_evidence_channel,
)
from openjarvis.learning.harness2.tree import validate_tree
from openjarvis.learning.harness2.types import RunView


def _minimal_tree() -> dict:
    return {
        "system.md": "sys",
        "guardrails.md": "base rules",
        "memory.md": "",
        "tools.md": "tools base",
        "skills": {},
        "scripts": {},
        "subagents": {},
        "plugins": {},
    }


def _evidence_with_collect(tmp_path: Path, collect: str) -> Path:
    dest = tmp_path / "evidence"
    build_evidence_dir(
        dest,
        task_text="digest",
        collect_payload=collect,
        run_views=[
            RunView(
                label="base1",
                run_dir=tmp_path / "r1",
                delivered=True,
                artifact_text="Morning briefing.",
            ),
        ],
        library_dir=None,
    )
    return dest


def test_fake_improver_dom_edits_guardrails_from_evidence(tmp_path: Path) -> None:
    marker = "CALENDAR: standup at nine"
    ev = _evidence_with_collect(tmp_path, marker)
    tree = _minimal_tree()
    out = FakeImprover().propose("dom", ev, tree)
    assert out["guardrails.md"] != tree["guardrails.md"]
    assert marker in out["guardrails.md"]
    assert not validate_tree(out, always_on_char_cap=24000)


def test_keep_base_returns_identical_tree(tmp_path: Path) -> None:
    ev = _evidence_with_collect(tmp_path, "data")
    tree = _minimal_tree()
    improver = FakeImprover(keep_base=True)
    out = improver.propose("inv", ev, tree)
    assert out == tree


def test_resolve_cloud_uses_redacted_evidence(tmp_path: Path) -> None:
    ev = _evidence_with_collect(tmp_path, "ok")
    (ev / "google.json").write_text("{}", encoding="utf-8")
    channel, resolved = resolve_evidence_channel("cloud", ev)
    assert channel == "cloud"
    assert resolved.name.endswith("_redacted")


def test_resolve_cloud_falls_back_when_redaction_fails(monkeypatch, tmp_path: Path) -> None:
    ev = tmp_path / "ev"
    ev.mkdir()
    (ev / "bad.md").write_text("Bearer " + ("x" * 24), encoding="utf-8")

    monkeypatch.setattr(
        "openjarvis.learning.harness2.improver.redact_for_cloud",
        lambda _p: (_ for _ in ()).throw(RedactionError("fail")),
    )
    channel, resolved = resolve_evidence_channel("cloud", ev, on_redaction_failure="fallback")
    assert channel == "local"
    assert resolved == ev


def test_resolve_cloud_raises_when_configured(monkeypatch, tmp_path: Path) -> None:
    ev = tmp_path / "ev"
    ev.mkdir()

    monkeypatch.setattr(
        "openjarvis.learning.harness2.improver.redact_for_cloud",
        lambda _p: (_ for _ in ()).throw(RedactionError("fail")),
    )
    with pytest.raises(CloudImproverError):
        resolve_evidence_channel("cloud", ev, on_redaction_failure="raise")


def test_channel_switching_uses_local_backend_on_redaction_fallback(
    monkeypatch, tmp_path: Path
) -> None:
    ev = tmp_path / "ev"
    ev.mkdir()
    calls: list[str] = []

    class _Local(FakeImprover):
        def propose(self, dimension, evidence_dir, base_tree):  # type: ignore[override]
            calls.append("local")
            return super().propose(dimension, evidence_dir, base_tree)

    class _Cloud(FakeImprover):
        def propose(self, dimension, evidence_dir, base_tree):  # type: ignore[override]
            calls.append("cloud")
            return super().propose(dimension, evidence_dir, base_tree)

    monkeypatch.setattr(
        "openjarvis.learning.harness2.improver.resolve_evidence_channel",
        lambda *a, **k: ("local", ev),
    )
    client = ChannelSwitchingImprover(channel="cloud", local=_Local(), cloud=_Cloud())
    tree = _minimal_tree()
    client.propose("dom", ev, tree)
    assert calls == ["local"]


def test_local_chat_improver_keep_base_from_model(tmp_path: Path) -> None:
    ev = _evidence_with_collect(tmp_path, "c")
    tree = _minimal_tree()

    def complete(_prompt: str) -> str:
        return json.dumps({"action": "KEEP_BASE"})

    out = LocalChatImprover(complete=complete).propose("inv", ev, tree)
    assert out == tree


def test_local_chat_improver_retries_once_on_invalid_tree(tmp_path: Path) -> None:
    ev = _evidence_with_collect(tmp_path, "c")
    tree = _minimal_tree()
    attempts = 0
    valid = copy.deepcopy(tree)
    valid["guardrails.md"] = "edited"

    def complete(_prompt: str) -> str:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            bad = copy.deepcopy(tree)
            bad["system.md"] = 123  # wrong type → validation error
            return json.dumps({"tree": bad})
        return json.dumps({"tree": valid})

    out = LocalChatImprover(complete=complete).propose("dom", ev, tree)
    assert out["guardrails.md"] == "edited"
    assert attempts == 2


def test_local_chat_improver_raises_after_failed_retry(tmp_path: Path) -> None:
    ev = _evidence_with_collect(tmp_path, "c")
    tree = _minimal_tree()

    def complete(_prompt: str) -> str:
        bad = copy.deepcopy(tree)
        bad["system.md"] = ["not", "a", "string"]
        return json.dumps({"tree": bad})

    with pytest.raises(ImproverValidationError):
        LocalChatImprover(complete=complete).propose("inv", ev, tree)


def test_local_chat_improver_unwraps_harness_envelope(tmp_path: Path) -> None:
    """Live models often return {harness, evidence, diffs, action} instead of {tree}."""
    ev = _evidence_with_collect(tmp_path, "c")
    tree = _minimal_tree()
    edited = copy.deepcopy(tree)
    edited["guardrails.md"] = "from harness envelope"

    def complete(_prompt: str) -> str:
        return json.dumps(
            {
                "action": "propose",
                "harness": edited,
                "evidence": "trajectory base1",
                "diffs": "guardrails.md += craft note",
            }
        )

    out = LocalChatImprover(complete=complete).propose("dom", ev, tree)
    assert out["guardrails.md"] == "from harness envelope"
    assert "harness" not in out
    assert "evidence" not in out
    assert "diffs" not in out
    assert "action" not in out


def test_local_chat_improver_strips_unknown_metadata_keys(tmp_path: Path) -> None:
    ev = _evidence_with_collect(tmp_path, "c")
    tree = _minimal_tree()
    edited = copy.deepcopy(tree)
    edited["tools.md"] = "trimmed tools"
    edited["rationale"] = "should be stripped"

    def complete(_prompt: str) -> str:
        return json.dumps({"tree": edited})

    out = LocalChatImprover(complete=complete).propose("inv", ev, tree)
    assert out["tools.md"] == "trimmed tools"
    assert "rationale" not in out


def test_local_chat_improver_retries_then_raises_on_non_object_tree(
    tmp_path: Path,
) -> None:
    """Live models sometimes return {"tree": "..."} or {"tree": []}; must not crash."""
    ev = _evidence_with_collect(tmp_path, "c")
    tree = _minimal_tree()
    attempts = 0

    def complete(_prompt: str) -> str:
        nonlocal attempts
        attempts += 1
        return json.dumps({"tree": "not-an-object"})

    with pytest.raises(ImproverValidationError):
        LocalChatImprover(complete=complete).compose(ev, tree, tree, tree)
    assert attempts == 2


def test_local_chat_improver_coerces_tree_json_string(tmp_path: Path) -> None:
    ev = _evidence_with_collect(tmp_path, "c")
    tree = _minimal_tree()
    edited = copy.deepcopy(tree)
    edited["guardrails.md"] = "from nested string"

    def complete(_prompt: str) -> str:
        return json.dumps({"tree": json.dumps(edited)})

    out = LocalChatImprover(complete=complete).compose(ev, tree, tree, tree)
    assert out["guardrails.md"] == "from nested string"


def test_compose_merges_inv_and_dom(tmp_path: Path) -> None:
    ev = _evidence_with_collect(tmp_path, "c")
    base = _minimal_tree()
    inv = copy.deepcopy(base)
    inv["tools.md"] = "inv tools"
    dom = copy.deepcopy(base)
    dom["guardrails.md"] = "dom guard"
    out = FakeImprover().compose(ev, base, inv, dom)
    assert out["tools.md"] == "inv tools"
    assert out["guardrails.md"] == "dom guard"


def test_select_maps_anonymized_letter_to_label() -> None:
    finals = [("agg1", "first digest"), ("agg2", "second digest")]

    def complete(prompt: str) -> str:
        assert "A:" in prompt and "B:" in prompt
        assert "agg1" not in prompt and "agg2" not in prompt
        return "B"

    label = LocalChatImprover(complete=complete).select(finals)
    assert label == "agg2"


def test_select_parses_natural_language_choose() -> None:
    finals = [("agg1", "first"), ("agg2", "second")]

    def complete(_prompt: str) -> str:
        return "I choose B"

    label = LocalChatImprover(complete=complete).select(finals)
    assert label == "agg2"


def test_select_falls_back_to_first_final_on_invalid_letter() -> None:
    finals = [("agg1", "first"), ("agg2", "second")]

    def complete(_prompt: str) -> str:
        return "choice: Z"

    label = LocalChatImprover(complete=complete).select(finals)
    assert label == "agg1"


def test_reflect_returns_none_when_incomplete() -> None:
    def complete(_prompt: str) -> str:
        return "## Cue\nx\n## Lesson\ny\n"

    exp = LocalChatImprover(complete=complete).reflect(
        evidence_dir=Path("."),
        adopted_tree=_minimal_tree(),
        selected_label="agg1",
    )
    assert exp is None


def test_reflect_returns_experience_when_complete() -> None:
    def complete(_prompt: str) -> str:
        return (
            "## Cue\nWhen calendar dense\n"
            "## Lesson\nLead with conflicts\n"
            "## Evidence\nbase1 trajectory line 3\n"
            "## Confidence\nmedium\n"
        )

    exp = LocalChatImprover(complete=complete).reflect(
        evidence_dir=Path("."),
        adopted_tree=_minimal_tree(),
        selected_label="agg1",
    )
    assert isinstance(exp, Experience)
    assert "calendar" in exp.cue.casefold()
    assert exp.lesson
    assert exp.evidence