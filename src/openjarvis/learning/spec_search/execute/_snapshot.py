"""File snapshots used to undo an applied edit.

Most appliers' ``rollback()`` is a no-op ("delegated to the checkpoint store"),
but the orchestrator never stages edits in the checkpoint repo, so a edit
rejected by the benchmark gate would stay applied.  This captures the files the
appliers can touch (``config.toml``, ``agents/``, ``tools/``) before an edit and
puts them back afterwards.
"""

from __future__ import annotations

from pathlib import Path

TRACKED_PATHS = ("config.toml", "agents", "tools")


def _tracked_files(home: Path) -> list[Path]:
    files: list[Path] = []
    for rel in TRACKED_PATHS:
        target = home / rel
        if target.is_symlink():
            continue
        if target.is_file():
            files.append(target)
        elif target.is_dir():
            files.extend(
                p for p in target.rglob("*") if p.is_file() and not p.is_symlink()
            )
    return files


def snapshot_tracked(home: Path) -> dict[str, bytes]:
    """Return ``{relative path: contents}`` for every tracked file."""
    home = Path(home)
    return {str(p.relative_to(home)): p.read_bytes() for p in _tracked_files(home)}


def restore_tracked(home: Path, snapshot: dict[str, bytes]) -> None:
    """Make the tracked files match *snapshot* again.

    Files created since the snapshot are removed; changed or deleted files get
    their old contents back.
    """
    home = Path(home)
    for path in _tracked_files(home):
        if str(path.relative_to(home)) not in snapshot:
            path.unlink()
    for rel, data in snapshot.items():
        path = home / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
