"""Persistent queue for deferred, non-executable task descriptions.

Queued records are data, not shell commands or scripts. A worker must validate
and obtain the relevant permissions before performing any task.
"""
from __future__ import annotations

import json
import sqlite3
import time
import uuid
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class QueuedTask:
    task_id: str
    task_type: str
    payload: dict
    created_at: float
    status: str


class OfflineTaskQueue:
    def __init__(self, database_path: str | Path) -> None:
        self.database_path = str(database_path)
        Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute(
                """CREATE TABLE IF NOT EXISTS jarvis_x_tasks (
                    task_id TEXT PRIMARY KEY,
                    task_type TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending'
                )"""
            )

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.database_path, timeout=10)
        db.row_factory = sqlite3.Row
        return db

    def enqueue(self, task_type: str, payload: dict) -> QueuedTask:
        if not task_type or len(task_type) > 80:
            raise ValueError("task_type must contain 1 to 80 characters")
        if not isinstance(payload, dict):
            raise TypeError("payload must be a dictionary")
        task_id, created_at = str(uuid.uuid4()), time.time()
        encoded = json.dumps(payload, ensure_ascii=False)
        with self._connect() as db:
            db.execute(
                "INSERT INTO jarvis_x_tasks(task_id, task_type, payload, created_at) VALUES (?, ?, ?, ?)",
                (task_id, task_type, encoded, created_at),
            )
        return QueuedTask(task_id, task_type, payload, created_at, "pending")

    def list_pending(self, limit: int = 50) -> list[QueuedTask]:
        if not 1 <= limit <= 500:
            raise ValueError("limit must be between 1 and 500")
        with self._connect() as db:
            rows = db.execute(
                "SELECT * FROM jarvis_x_tasks WHERE status='pending' ORDER BY created_at LIMIT ?",
                (limit,),
            ).fetchall()
        return [
            QueuedTask(r["task_id"], r["task_type"], json.loads(r["payload"]), r["created_at"], r["status"])
            for r in rows
        ]

    def mark_completed(self, task_id: str) -> bool:
        with self._connect() as db:
            cur = db.execute(
                "UPDATE jarvis_x_tasks SET status='completed' WHERE task_id=? AND status='pending'",
                (task_id,),
            )
        return cur.rowcount == 1
