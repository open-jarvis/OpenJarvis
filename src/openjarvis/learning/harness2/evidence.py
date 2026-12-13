"""Evidence tree builder and cloud redaction for Harness² improver context."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

from openjarvis.learning.harness2.config import Harness2LimitsConfig
from openjarvis.learning.harness2.types import RunView

_FORBIDDEN_FIELD_RE = re.compile(r"(?i)\b(pass_rate|grader)\b")
_BEARER_RE = re.compile(r"Bearer\s+[A-Za-z0-9._-]{20,}")
_RUN_META_ALLOWED = frozenset({"label", "delivered"})


class EvidenceForbiddenError(ValueError):
    """Raised when improver evidence would include grader-like fields."""


class RedactionError(RuntimeError):
    """Raised when required secret redaction cannot be verified."""


def build_evidence_dir(
    dest: Path,
    *,
    task_text: str,
    collect_payload: str,
    run_views: list[RunView],
    library_dir: Path | None,
    reference_artifact_text: str | None = None,
    obs_trunc: int | None = None,
) -> Path:
    """Materialize a score-blind evidence tree under *dest* and return *dest*."""
    limit = obs_trunc if obs_trunc is not None else Harness2LimitsConfig().obs_trunc
    _reject_forbidden_text(task_text)
    _reject_forbidden_text(collect_payload)

    context = dest / "context"
    runs_root = context / "runs"
    runs_root.mkdir(parents=True, exist_ok=True)
    (context / "task.md").write_text(task_text, encoding="utf-8")
    (context / "collect.md").write_text(collect_payload, encoding="utf-8")
    if reference_artifact_text:
        _reject_forbidden_text(reference_artifact_text)
        (context / "reference_artifact.md").write_text(
            reference_artifact_text,
            encoding="utf-8",
        )

    if library_dir is not None:
        shutil.copytree(library_dir, context / "library", dirs_exist_ok=True)
        _scan_library_for_forbidden(context / "library")

    for view in run_views:
        _reject_forbidden_text(view.artifact_text)
        run_dir = runs_root / view.label
        run_dir.mkdir(parents=True, exist_ok=True)
        meta = {"label": view.label, "delivered": view.delivered}
        _write_run_meta(run_dir / "meta.json", meta)
        (run_dir / "artifact.md").write_text(view.artifact_text, encoding="utf-8")
        if view.trajectory_path is not None and view.trajectory_path.is_file():
            raw = view.trajectory_path.read_text(encoding="utf-8")
            truncated = _truncate_obs_in_trajectory(raw, limit)
            _reject_forbidden_text(truncated)
            (run_dir / "trajectory.txt").write_text(truncated, encoding="utf-8")

    return dest


def redact_for_cloud(evidence_dir: Path) -> Path:
    """Write a redacted sibling tree safe for cloud improver upload."""
    redacted = evidence_dir.parent / f"{evidence_dir.name}_redacted"
    if redacted.exists():
        shutil.rmtree(redacted)
    shutil.copytree(evidence_dir, redacted)

    for path in sorted(redacted.rglob("*")):
        if not path.is_file():
            continue
        if path.name == "google.json":
            path.write_text("{}", encoding="utf-8")
            continue
        text = path.read_text(encoding="utf-8")
        path.write_text(_redact_text(text), encoding="utf-8")

    _assert_redacted(redacted)
    return redacted


def _reject_forbidden_text(text: str) -> None:
    if _FORBIDDEN_FIELD_RE.search(text):
        raise EvidenceForbiddenError("grader-like fields are forbidden in evidence")


def _scan_library_for_forbidden(library_root: Path) -> None:
    for path in sorted(library_root.rglob("*")):
        if not path.is_file():
            continue
        _reject_forbidden_text(path.read_text(encoding="utf-8"))


def _write_run_meta(path: Path, meta: dict) -> None:
    extra = set(meta) - _RUN_META_ALLOWED
    if extra:
        raise EvidenceForbiddenError(f"unexpected run metadata keys: {sorted(extra)}")
    _reject_forbidden_text(json.dumps(meta))
    path.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")


def _truncate_obs_in_trajectory(text: str, limit: int) -> str:
    lines: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            lines.append(line)
            continue
        try:
            obj = json.loads(stripped)
        except json.JSONDecodeError:
            if len(line) > limit:
                lines.append(line[:limit] + "\n...[truncated]")
            else:
                lines.append(line)
            continue
        if isinstance(obj, dict):
            for key in list(obj):
                if re.match(r"(?i)^obs(ervation)?$", key) and isinstance(obj[key], str):
                    val = obj[key]
                    if len(val) > limit:
                        obj[key] = val[:limit]
        lines.append(json.dumps(obj))
    return "\n".join(lines) + ("\n" if text.endswith("\n") else "")


def _redact_text(text: str) -> str:
    return _BEARER_RE.sub("[REDACTED:bearer_token]", text)


def _assert_redacted(root: Path) -> None:
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        if path.name == "google.json":
            body = path.read_text(encoding="utf-8").strip()
            if body not in ("", "{}"):
                raise RedactionError(f"google.json still has content at {path}")
            continue
        if _BEARER_RE.search(path.read_text(encoding="utf-8")):
            raise RedactionError(f"bearer token remains in {path}")