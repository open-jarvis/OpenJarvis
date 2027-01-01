"""Anonymous identity for external analytics.

One UUID v4 per install, persisted to disk on first use. The same file
is referenced by ``scripts/install/install.sh`` so install-time beacon
events tie back to the same person across the install→first-run funnel.

No email, no name, no hardware fingerprint — just an opaque UUID.
"""

from __future__ import annotations

import os
import uuid
from pathlib import Path

from openjarvis.core.config import AnalyticsConfig


def get_or_create_anon_id(path: Path | str) -> str:
    """Return the persisted anon ID, generating one on first call.

    Idempotent across processes — if the file already exists with a
    non-empty value, return it; otherwise generate a fresh UUID v4 and
    write atomically (rename-after-write so a crashed write leaves no
    half-file).
    """
    p = Path(path)
    if p.exists():
        existing = p.read_text(encoding="utf-8").strip()
        if existing:
            return existing
    new_id = str(uuid.uuid4())
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(new_id + "\n", encoding="utf-8")
    tmp.replace(p)
    return new_id


def reset_anon_id(path: Path | str) -> str:
    """Delete the persisted ID and generate a fresh one (privacy reset)."""
    p = Path(path)
    if p.exists():
        p.unlink()
    return get_or_create_anon_id(p)


def resolve_analytics_destination(cfg: AnalyticsConfig) -> tuple[str, str]:
    """Return the effective analytics ``(host, key)`` pair.

    The config file wins; the environment is the fallback. No endpoint is
    hardcoded: a destination that is not configured explicitly stays empty.
    """
    host = cfg.host or os.environ.get("OPENJARVIS_ANALYTICS_HOST", "")
    key = cfg.key or os.environ.get("OPENJARVIS_ANALYTICS_KEY", "")
    return host.strip(), key.strip()


def is_analytics_enabled(cfg: AnalyticsConfig) -> bool:
    """Return True if analytics is enabled *and* a destination is configured.

    Consent alone is not enough: without a host and a write key there is
    nowhere to send events, and falling back to a built-in endpoint would
    report usage to somebody else's analytics project.
    """
    if not cfg.enabled:
        return False
    host, key = resolve_analytics_destination(cfg)
    return bool(host and key)
