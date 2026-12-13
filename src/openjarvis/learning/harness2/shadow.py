"""Shadow morning-digest synthesis on a frozen collect payload (no delivery)."""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from openjarvis.learning.harness2.tree import COMPONENT_FILES, write_tree
from openjarvis.learning.harness2.types import RunView

_USER_BRIEFING_INSTRUCTION = (
    "The following collected data is the only factual evidence for "
    "the briefing:\n\n<collected_data>\n{collect}\n"
    "</collected_data>\n\nUse configured sections only. Omit missing "
    "data and sources. Do not add personal context or activities. "
    "Use the honorific no more than three times and keep the "
    "briefing under 200 words."
)

_DEFAULT_TIMEZONE = "America/Los_Angeles"


def _honorific_from_tree(tree: dict[str, Any]) -> str:
    system = str(tree.get("system.md", ""))
    match = re.search(r"preferred honorific is:\s*(\S+)", system, re.IGNORECASE)
    if not match:
        return "sir"
    return match.group(1).rstrip(".,;")


def build_system_prompt_from_tree(
    tree: dict[str, Any],
    *,
    timezone: str = _DEFAULT_TIMEZONE,
) -> str:
    """Assemble synthesis system prompt from harness components + runtime context."""
    parts = [str(tree.get(name, "")).strip() for name in COMPONENT_FILES]
    body = "\n\n".join(part for part in parts if part)
    honorific = _honorific_from_tree(tree)
    now = datetime.now()
    runtime = (
        f"Today is {now.strftime('%A, %B %d, %Y')}. "
        f"The time is {now.strftime('%I:%M %p')} in {timezone}.\n"
        f"The user's preferred honorific is: {honorific}"
    )
    return f"{body}\n\n{runtime}" if body else runtime


def _append_trajectory(path: Path, record: dict[str, Any]) -> None:
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def shadow_digest(
    *,
    tree: dict[str, Any],
    collect_payload: str,
    run_dir: Path,
    solver: Callable[[list[dict[str, str]]], str],
    timezone: str = _DEFAULT_TIMEZONE,
) -> RunView:
    """Run digest synthesis on a frozen collect payload without TTS or delivery."""
    run_dir = Path(run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    harness_dir = run_dir / "harness"
    write_tree(harness_dir, tree)

    system_prompt = build_system_prompt_from_tree(tree, timezone=timezone)
    user_content = _USER_BRIEFING_INSTRUCTION.format(collect=collect_payload)
    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_content},
    ]

    trajectory_path = run_dir / "trajectory.jsonl"
    if trajectory_path.exists():
        trajectory_path.unlink()
    _append_trajectory(
        trajectory_path,
        {"phase": "collect", "skipped": True, "reason": "frozen_payload"},
    )
    _append_trajectory(trajectory_path, {"role": "system", "content": system_prompt})
    _append_trajectory(
        trajectory_path,
        {"role": "user", "obs": collect_payload},
    )

    narrative = solver(messages).strip()
    _append_trajectory(trajectory_path, {"role": "assistant", "content": narrative})

    artifact_path = run_dir / "artifact.txt"
    artifact_path.write_text(narrative, encoding="utf-8")

    return RunView(
        label=run_dir.name,
        run_dir=run_dir,
        delivered=True,
        artifact_text=narrative,
        trajectory_path=trajectory_path,
    )