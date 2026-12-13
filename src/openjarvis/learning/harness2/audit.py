"""Append-only Harness² audit log."""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from openjarvis.learning.harness2.paths import harness2_root

_EVENTS = "events.jsonl"


def _events_path(root: Path | None = None) -> Path:
    base = root if root is not None else harness2_root()
    return base / "audit" / _EVENTS


def _fsync_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def append_audit(
    event: dict[str, Any],
    root: Path | None = None,
    *,
    durable: bool = False,
) -> None:
    path = _events_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    row = dict(event)
    row.setdefault("ts", datetime.now(timezone.utc).isoformat())
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, sort_keys=True) + "\n")
        handle.flush()
        if durable:
            os.fsync(handle.fileno())
    if durable:
        _fsync_dir(path.parent)


def read_audit_events(root: Path | None = None) -> list[dict[str, Any]]:
    path = _events_path(root)
    if not path.is_file():
        return []
    events: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            events.append(json.loads(line))
    return events