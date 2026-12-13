from pathlib import Path

from openjarvis.learning.harness2.bootstrap import bootstrap_tree
from openjarvis.learning.harness2.shadow import shadow_digest
from openjarvis.learning.harness2.tree import load_tree


def test_shadow_never_calls_tts(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(
        "openjarvis.tools.text_to_speech.TextToSpeechTool.execute",
        lambda *a, **k: calls.append("tts") or (_ for _ in ()).throw(AssertionError("tts")),
    )
    run_dir = tmp_path / "r1"
    view = shadow_digest(
        tree=bootstrap_tree("jarvis", ["calendar"], "sir"),
        collect_payload="CALENDAR: standup at 9",
        run_dir=run_dir,
        solver=lambda messages: "Good morning sir. Standup at nine.",
    )
    assert view.delivered is True
    assert "Standup" in view.artifact_text
    assert calls == []
    assert (run_dir / "artifact.txt").read_text(encoding="utf-8") == view.artifact_text
    assert (run_dir / "trajectory.jsonl").is_file()
    loaded = load_tree(run_dir / "harness")
    assert "calendar" in loaded["system.md"].casefold()


def test_morning_digest_frozen_collect_skips_collect_and_tts(tmp_path):
    from unittest.mock import MagicMock, patch

    from openjarvis.agents.morning_digest import MorningDigestAgent

    mock_engine = MagicMock()
    mock_engine.generate.return_value = {
        "content": "Good morning sir. Frozen briefing.",
        "finish_reason": "stop",
        "usage": {},
    }
    agent = MorningDigestAgent(
        mock_engine,
        "test-model",
        tools=[],
        digest_store_path=str(tmp_path / "digest.db"),
    )
    with patch.object(agent._executor, "execute") as execute:
        result = agent.run(
            "shadow",
            frozen_collect="CALENDAR: standup",
            delivery=False,
        )
    execute.assert_not_called()
    assert "Frozen briefing" in result.content
    assert len(result.tool_results) == 0
    assert result.metadata.get("audio_path", "") == ""