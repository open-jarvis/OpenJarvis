import json
from pathlib import Path

import pytest

from openjarvis.learning.harness2.config import Harness2LimitsConfig
from openjarvis.learning.harness2.evidence import (
    EvidenceForbiddenError,
    RedactionError,
    build_evidence_dir,
    redact_for_cloud,
)
from openjarvis.learning.harness2.types import RunView


def test_build_evidence_layout_and_trajectory(tmp_path: Path) -> None:
    traj = tmp_path / "traj.jsonl"
    traj.write_text(json.dumps({"role": "tool", "obs": "step one"}) + "\n", encoding="utf-8")
    views = [
        RunView(
            label="base1",
            run_dir=tmp_path / "r1",
            delivered=True,
            artifact_text="Good morning.",
            trajectory_path=traj,
        ),
    ]
    dest = tmp_path / "evidence"
    out = build_evidence_dir(
        dest,
        task_text="digest task",
        collect_payload="CALENDAR: standup",
        run_views=views,
        library_dir=None,
    )
    assert out == dest
    assert (dest / "context/task.md").read_text(encoding="utf-8") == "digest task"
    assert (dest / "context/collect.md").read_text(encoding="utf-8") == "CALENDAR: standup"
    run_dir = dest / "context/runs/base1"
    assert (run_dir / "artifact.md").read_text(encoding="utf-8") == "Good morning."
    assert (run_dir / "trajectory.txt").read_text(encoding="utf-8").strip().startswith("{")
    meta = json.loads((run_dir / "meta.json").read_text(encoding="utf-8"))
    assert meta == {"label": "base1", "delivered": True}


def test_build_evidence_includes_reference_artifact(tmp_path: Path) -> None:
    dest = tmp_path / "evidence"
    build_evidence_dir(
        dest,
        task_text="digest task",
        collect_payload="CALENDAR: standup",
        run_views=[],
        library_dir=None,
        reference_artifact_text="Prior live digest body.",
    )
    ref = dest / "context" / "reference_artifact.md"
    assert ref.read_text(encoding="utf-8") == "Prior live digest body."


def test_rejects_grader_like_fields_in_collect(tmp_path: Path) -> None:
    with pytest.raises(EvidenceForbiddenError):
        build_evidence_dir(
            tmp_path / "ev",
            task_text="ok",
            collect_payload='{"pass_rate": 0.9}',
            run_views=[],
            library_dir=None,
        )


def test_rejects_grader_keyword_in_task(tmp_path: Path) -> None:
    with pytest.raises(EvidenceForbiddenError):
        build_evidence_dir(
            tmp_path / "ev",
            task_text="grader: opus",
            collect_payload="ok",
            run_views=[],
            library_dir=None,
        )


def test_obs_truncation_default_limit(tmp_path: Path) -> None:
    limit = Harness2LimitsConfig().obs_trunc
    long_obs = "x" * (limit + 5000)
    traj = tmp_path / "traj.jsonl"
    traj.write_text(json.dumps({"obs": long_obs}) + "\n", encoding="utf-8")
    view = RunView(
        label="base1",
        run_dir=tmp_path,
        delivered=False,
        trajectory_path=traj,
    )
    dest = build_evidence_dir(
        tmp_path / "ev",
        task_text="t",
        collect_payload="c",
        run_views=[view],
        library_dir=None,
    )
    body = (dest / "context/runs/base1/trajectory.txt").read_text(encoding="utf-8")
    parsed = json.loads(body.splitlines()[0])
    assert len(parsed["obs"]) == limit
    assert parsed["obs"].endswith("x")


def test_rejects_pass_rate_in_trajectory(tmp_path: Path) -> None:
    traj = tmp_path / "traj.jsonl"
    traj.write_text(json.dumps({"pass_rate": 0.5}) + "\n", encoding="utf-8")
    view = RunView(
        label="base1",
        run_dir=tmp_path,
        delivered=False,
        artifact_text="ok",
        trajectory_path=traj,
    )
    with pytest.raises(EvidenceForbiddenError):
        build_evidence_dir(
            tmp_path / "ev",
            task_text="t",
            collect_payload="c",
            run_views=[view],
            library_dir=None,
        )


def test_rejects_grader_in_library(tmp_path: Path) -> None:
    lib = tmp_path / "library"
    lib.mkdir()
    (lib / "EXPERIENCE.md").write_text("tune the grader threshold\n", encoding="utf-8")
    with pytest.raises(EvidenceForbiddenError):
        build_evidence_dir(
            tmp_path / "ev",
            task_text="t",
            collect_payload="c",
            run_views=[],
            library_dir=lib,
        )


def test_library_dir_copied(tmp_path: Path) -> None:
    lib = tmp_path / "library"
    lib.mkdir()
    (lib / "EXPERIENCE.md").write_text("# cue\n", encoding="utf-8")
    dest = build_evidence_dir(
        tmp_path / "ev",
        task_text="t",
        collect_payload="c",
        run_views=[],
        library_dir=lib,
    )
    assert (dest / "context/library/EXPERIENCE.md").read_text(encoding="utf-8") == "# cue\n"


def test_redact_strips_bearer_and_google_json(tmp_path: Path) -> None:
    ev = tmp_path / "ev"
    ev.mkdir()
    token = "Bearer " + ("a" * 24)
    (ev / "note.md").write_text(f"auth {token}\n", encoding="utf-8")
    (ev / "google.json").write_text(
        '{"installed": {"client_secret": "sekret", "refresh_token": "rtok"}}',
        encoding="utf-8",
    )
    redacted_root = redact_for_cloud(ev)
    assert redacted_root.name == f"{ev.name}_redacted"
    note = (redacted_root / "note.md").read_text(encoding="utf-8")
    assert token not in note
    assert "[REDACTED" in note
    creds = (redacted_root / "google.json").read_text(encoding="utf-8")
    assert "sekret" not in creds
    assert "rtok" not in creds


def test_redact_raises_when_bearer_survives(monkeypatch, tmp_path: Path) -> None:
    ev = tmp_path / "ev"
    ev.mkdir()
    (ev / "x.md").write_text("Bearer " + ("z" * 24) + "\n", encoding="utf-8")

    def _noop_redact(text: str) -> str:
        return text

    monkeypatch.setattr(
        "openjarvis.learning.harness2.evidence._redact_text",
        _noop_redact,
    )
    with pytest.raises(RedactionError):
        redact_for_cloud(ev)