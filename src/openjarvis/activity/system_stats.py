"""Live host metrics for the dashboard's telemetry panel (via psutil)."""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path
from typing import Any, Optional

_lock = threading.Lock()
_last_net: Optional[tuple[float, int, int]] = None
_started = time.time()
_cpu_primed = False


def _net_rates() -> tuple[Optional[float], Optional[float]]:
    """Bytes per second received / sent since the previous call."""
    global _last_net
    import psutil

    counters = psutil.net_io_counters()
    now = time.monotonic()
    with _lock:
        previous = _last_net
        _last_net = (now, counters.bytes_recv, counters.bytes_sent)
    if previous is None or now - previous[0] < 0.2:
        return None, None
    elapsed = now - previous[0]
    return (
        max(0.0, (counters.bytes_recv - previous[1]) / elapsed),
        max(0.0, (counters.bytes_sent - previous[2]) / elapsed),
    )


def system_snapshot() -> dict[str, Any]:
    """CPU, memory, disk, network and uptime figures; missing ones are None."""
    try:
        import psutil
    except ImportError:
        return {"available": False}

    mem = psutil.virtual_memory()
    try:
        disk = psutil.disk_usage(str(Path.home()))
        disk_pct: Optional[float] = disk.percent
        disk_free: Optional[int] = disk.free
    except OSError:
        disk_pct = disk_free = None
    try:
        load = os.getloadavg()
    except (AttributeError, OSError):
        load = None
    global _cpu_primed
    # The first reading has no baseline; sample briefly once instead of 0%.
    cpu = psutil.cpu_percent(interval=None if _cpu_primed else 0.2)
    _cpu_primed = True
    rx, tx = _net_rates()
    return {
        "available": True,
        "timestamp": time.time(),
        "cpu_percent": cpu,
        "cpu_count": psutil.cpu_count() or 0,
        "load_avg": list(load) if load else None,
        "memory_percent": mem.percent,
        "memory_used": mem.total - mem.available,
        "memory_total": mem.total,
        "swap_percent": psutil.swap_memory().percent,
        "disk_percent": disk_pct,
        "disk_free": disk_free,
        "net_rx_bps": rx,
        "net_tx_bps": tx,
        "boot_time": psutil.boot_time(),
        "server_uptime_seconds": time.time() - _started,
    }
