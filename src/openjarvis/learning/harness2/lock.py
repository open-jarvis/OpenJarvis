"""Single-flight lock for nightly Harness² runs."""

from __future__ import annotations

import os
import time
from datetime import datetime, timezone
from pathlib import Path

from openjarvis.learning.harness2.paths import harness2_root


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _parse_lock(text: str) -> tuple[int | None, float | None]:
    pid: int | None = None
    ts_epoch: float | None = None
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("pid="):
            try:
                pid = int(line.split("=", 1)[1])
            except ValueError:
                pid = None
        elif line.startswith("ts="):
            raw = line.split("=", 1)[1]
            try:
                if raw.isdigit():
                    ts_epoch = float(raw)
                else:
                    ts_epoch = datetime.fromisoformat(raw).timestamp()
            except ValueError:
                ts_epoch = None
    return pid, ts_epoch


class NightLock:
    def __init__(
        self,
        root: Path | None = None,
        *,
        timeout_sec: int | None = None,
    ) -> None:
        self._root = root if root is not None else harness2_root()
        if timeout_sec is not None:
            self._timeout_sec = timeout_sec
        else:
            from openjarvis.core.config import load_config

            self._timeout_sec = load_config().learning.harness2.limits.night_timeout_sec
        self._path = self._root / "LOCK"
        self._held = False

    def _is_stale(self, pid: int | None, ts_epoch: float | None) -> bool:
        if pid is not None and not _pid_alive(pid):
            return True
        if ts_epoch is not None and (time.time() - ts_epoch) >= self._timeout_sec:
            return True
        if pid is None and ts_epoch is None:
            return True
        return False

    def _read_existing(self) -> tuple[int | None, float | None] | None:
        if not self._path.is_file():
            return None
        return _parse_lock(self._path.read_text(encoding="utf-8"))

    def acquire(self) -> bool:
        if self._held:
            return False
        existing = self._read_existing()
        if existing is not None:
            pid, ts_epoch = existing
            if not self._is_stale(pid, ts_epoch):
                return False
            try:
                self._path.unlink(missing_ok=True)
            except OSError:
                return False

        self._root.mkdir(parents=True, exist_ok=True)
        now = datetime.now(timezone.utc)
        payload = f"pid={os.getpid()}\nts={now.isoformat()}\n"
        try:
            fd = os.open(self._path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        except FileExistsError:
            return False
        try:
            os.write(fd, payload.encode("utf-8"))
            os.fsync(fd)
        finally:
            os.close(fd)
        self._held = True
        return True

    def release(self) -> None:
        if not self._held:
            return
        existing = self._read_existing()
        if existing is not None:
            pid, _ = existing
            if pid == os.getpid():
                self._path.unlink(missing_ok=True)
        self._held = False