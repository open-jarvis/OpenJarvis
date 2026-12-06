"""Atomic adopt and rollback for Harness² active trees."""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any

from openjarvis.learning.harness2.audit import append_audit, read_audit_events
from openjarvis.learning.harness2.paths import harness2_root
from openjarvis.learning.harness2.tree import fingerprint, load_tree, write_tree


def _trees_dir(root: Path) -> Path:
    return root / "trees"


def active_tree_path(root: Path | None = None) -> Path:
    base = root if root is not None else harness2_root()
    return _trees_dir(base) / "active"


def staging_tree_path(root: Path | None = None) -> Path:
    base = root if root is not None else harness2_root()
    return _trees_dir(base) / "active.staging"


def snapshot_path(root: Path, fp: str) -> Path:
    return root / "audit" / "snapshots" / fp


def _fsync_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _save_snapshot(source: Path, fp: str, root: Path) -> None:
    if not fp:
        return
    dest = snapshot_path(root, fp)
    if dest.exists():
        return
    shutil.copytree(source, dest)


def _restore_snapshot(fp: str, root: Path) -> None:
    src = snapshot_path(root, fp)
    if not src.is_dir():
        raise FileNotFoundError(f"snapshot not found for fingerprint: {fp}")
    staging = staging_tree_path(root)
    if staging.exists():
        shutil.rmtree(staging)
    shutil.copytree(src, staging)
    _atomic_swap(staging, active_tree_path(root))


def _atomic_swap(staging: Path, active: Path) -> None:
    parent = active.parent
    parent.mkdir(parents=True, exist_ok=True)
    backup = parent / "active.prev"
    if backup.exists():
        shutil.rmtree(backup)
    if active.exists():
        active.rename(backup)
    staging.rename(active)
    _fsync_dir(parent)
    if backup.exists():
        shutil.rmtree(backup)


def adopt_tree(
    src: Path,
    *,
    reason: str,
    night_id: str = "",
    mode: str = "",
    k: int = 0,
    root: Path | None = None,
) -> str:
    """Stage *src*, atomically replace active tree, audit, snapshot for rollback."""
    base = root if root is not None else harness2_root()
    tree = load_tree(src)
    after_fp = fingerprint(tree)

    active = active_tree_path(base)
    before_fp = ""
    if active.is_dir():
        before_fp = fingerprint(load_tree(active))
        _save_snapshot(active, before_fp, base)

    staging = staging_tree_path(base)
    if staging.exists():
        shutil.rmtree(staging)
    write_tree(staging, tree)
    _fsync_dir(staging)
    _save_snapshot(staging, after_fp, base)

    append_audit(
        {
            "op": "adopt",
            "reason": reason,
            "before_fp": before_fp,
            "after_fp": after_fp,
            "night_id": night_id,
            "mode": mode,
            "k": k,
            "staging_path": str(staging),
        },
        base,
        durable=True,
    )
    _atomic_swap(staging, active)
    return after_fp


def rollback_previous(root: Path | None = None) -> str:
    """Restore the tree from the most recent adopt's ``before_fp`` snapshot."""
    base = root if root is not None else harness2_root()
    adopts = [e for e in read_audit_events(base) if e.get("op") == "adopt"]
    if not adopts:
        raise ValueError("no adopt event to rollback")
    last: dict[str, Any] = adopts[-1]
    target_fp = str(last.get("before_fp", ""))
    if not target_fp:
        raise ValueError("cannot rollback initial adopt")
    previous_active = str(last.get("after_fp", ""))

    _restore_snapshot(target_fp, base)

    append_audit(
        {
            "op": "rollback",
            "reason": "rollback_previous",
            "before_fp": previous_active,
            "after_fp": target_fp,
            "night_id": last.get("night_id", ""),
            "mode": last.get("mode", ""),
            "k": last.get("k", 0),
        },
        base,
    )
    return target_fp