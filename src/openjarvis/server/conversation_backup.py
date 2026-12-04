"""Server-side backup of the chat list the web UI keeps in localStorage.

The UI stores conversations only in the browser, so clearing site data, a new
browser profile or a mis-click on "Clear all data" used to lose them for good.
The UI now posts its list here after each change and asks for it back when it
starts with an empty list.

Files, under ``<config dir>/discussions/``:
- ``latest.json``: the last list received;
- ``historique/AAAA-MM-JJ.json``: the last non-empty list of each day, kept
  for ``KEEP_DAYS`` days, so an emptied list can still be recovered by hand.
"""

from __future__ import annotations

import json
import os
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from openjarvis.core.config import DEFAULT_CONFIG_DIR

KEEP_DAYS = 30
MAX_BYTES = 50 * 1024 * 1024

router = APIRouter(prefix="/v1/conversations", tags=["conversations"])
_LOCK = threading.Lock()
_backup_dir: Optional[Path] = None  # tests point this at a temp folder


def backup_dir() -> Path:
    return _backup_dir or (DEFAULT_CONFIG_DIR / "discussions")


def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _count(store: Dict[str, Any]) -> int:
    convs = store.get("conversations")
    return len(convs) if isinstance(convs, dict) else 0


def _read(path: Path) -> Optional[Dict[str, Any]]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and data.get("version") == 1 else None


def _updated(conv: Any) -> float:
    try:
        return float(conv.get("updatedAt") or 0)
    except (AttributeError, TypeError, ValueError):
        return 0.0


def _merge(old: Optional[Dict[str, Any]], new: Dict[str, Any]) -> Dict[str, Any]:
    """Union of both lists; for a conversation in both, the newer one wins.

    Several windows (Chrome, the desktop app, another address) each post their
    own list. Replacing would let one window wipe the others' conversations.
    Deleting in the UI therefore does not delete from the backup; the backup
    is only read back into a browser whose own list is empty.
    """
    if not old or not _count(old):
        return new
    convs = dict(old["conversations"])
    for cid, conv in new["conversations"].items():
        if cid not in convs or _updated(conv) >= _updated(convs[cid]):
            convs[cid] = conv
    return {**new, "conversations": convs}


def save_backup(store: Dict[str, Any], now: Optional[datetime] = None) -> int:
    """Merge *store* into the backup; return the backup's conversation count."""
    if store.get("version") != 1 or not isinstance(store.get("conversations"), dict):
        raise ValueError("expected an OpenJarvis conversation list (version 1)")
    root = backup_dir()
    with _LOCK:
        store = _merge(_read(root / "latest.json"), store)
        text = json.dumps(store, ensure_ascii=False)
        _write_atomic(root / "latest.json", text)
        if _count(store):
            day = (now or datetime.now()).strftime("%Y-%m-%d")
            history = root / "historique"
            _write_atomic(history / f"{day}.json", text)
            snapshots = sorted(history.glob("????-??-??.json"))
            for old in snapshots[:-KEEP_DAYS]:
                old.unlink(missing_ok=True)
    return _count(store)


def load_backup() -> Optional[Dict[str, Any]]:
    """The last non-empty list: latest.json, else the newest daily snapshot."""
    root = backup_dir()
    with _LOCK:
        latest = _read(root / "latest.json")
        if latest and _count(latest):
            return latest
        for snap in sorted((root / "historique").glob("????-??-??.json"), reverse=True):
            data = _read(snap)
            if data and _count(data):
                return data
    return None


@router.post("/backup")
async def post_backup(request: Request) -> Dict[str, Any]:
    body = await request.body()
    if len(body) > MAX_BYTES:
        raise HTTPException(status_code=413, detail="Conversation list too large")
    try:
        store = json.loads(body)
        count = save_backup(store)
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"saved": True, "conversations": count}


@router.get("/backup")
async def get_backup() -> JSONResponse:
    data = load_backup()
    if data is None:
        raise HTTPException(status_code=404, detail="No conversation backup yet")
    return JSONResponse(data)


__all__ = ["router", "save_backup", "load_backup", "backup_dir"]
