"""Read the user's existing shared GPG coffre (the "codex_access" session).

The user already has ONE credential vault, managed by the "Gestion PC" server
on another machine. They unlock it once with their single passphrase (from
KzyTray / the Casimir web page); the server then writes the decrypted secrets to
a plain env file on that machine with a TTL — what the dashboard shows as
"Coffre GPG : Ouvert · NN min". Codex already reads that file.

OpenJarvis reads the **same** already-open session over SSH, so there is one
code, one coffre, shared between Codex and OpenJarvis — exactly the unification
the user asked for. OpenJarvis:

* never holds the passphrase, and never opens or closes the coffre (the user
  does that from his own page);
* only reads while the coffre is open; when it is locked, tools get a clear
  "unlock it from KzyTray/Casimir" message;
* fetches a secret value only when a tool actually needs it, and marks those
  values sensitive so they never leave the machine toward a web tool.

This module is a *reader*, not a vault of its own.
"""

from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

# Short cache so repeated lookups in one exchange don't re-SSH every time.
_STATUS_TTL = 20.0  # seconds

_status_cache: Optional[Dict[str, Any]] = None
_status_at: float = 0.0


class VaultError(Exception):
    """Talking to the coffre failed."""


class VaultLocked(VaultError):
    """The coffre is closed — the user must unlock it from KzyTray/Casimir."""


def _cfg() -> Any:
    from openjarvis.core.config import load_config

    return load_config().security.coffre


def _ssh_base(cfg: Any) -> List[str]:
    args = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8"]
    port = int(getattr(cfg, "port", 0) or 0)
    if port:
        args += ["-p", str(port)]
    identity = str(getattr(cfg, "identity_file", "") or "")
    if identity:
        args += ["-i", str(Path(identity).expanduser())]
    args.append(str(getattr(cfg, "host", "")))
    return args


def _run(cfg: Any, remote_cmd: str, runner: Any = None, timeout: float = 15) -> Tuple[int, str]:
    runner = runner or subprocess.run
    args = _ssh_base(cfg) + [remote_cmd]
    try:
        proc = runner(
            args,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except FileNotFoundError as exc:
        raise VaultError("ssh client not found on this machine.") from exc
    except subprocess.TimeoutExpired as exc:
        raise VaultError(f"The coffre host did not answer in {int(timeout)}s.") from exc
    return proc.returncode, (proc.stdout or "")


def _sh_quote(value: str) -> str:
    return "'" + value.replace("'", "'\\''") + "'"


# -- status ------------------------------------------------------------------


def status(runner: Any = None, use_cache: bool = True) -> Dict[str, Any]:
    """Return the coffre state: open?, time left, entry count."""
    global _status_cache, _status_at
    now = time.time()
    if use_cache and _status_cache is not None and now - _status_at < _STATUS_TTL:
        return _status_cache

    cfg = _cfg()
    host = str(getattr(cfg, "host", "") or "")
    if not host:
        st = {"configured": False, "open": False, "expires_label": "", "remaining_seconds": 0, "entry_count": 0}
        _status_cache, _status_at = st, now
        return st

    env_path = str(cfg.env_path)
    meta_path = str(cfg.meta_path)
    # One round-trip: print meta json, a marker, then the entry count.
    cmd = (
        f"cat {_sh_quote(meta_path)} 2>/dev/null; echo '<<<OJSPLIT>>>'; "
        f"(test -f {_sh_quote(env_path)} && grep -cE '^[A-Za-z0-9_]+=' {_sh_quote(env_path)} || echo 0)"
    )
    try:
        rc, out = _run(cfg, cmd, runner=runner)
    except VaultError:
        st = {"configured": True, "open": False, "reachable": False,
              "expires_label": "", "remaining_seconds": 0, "entry_count": 0}
        _status_cache, _status_at = st, now
        return st

    meta_raw, _, count_raw = out.partition("<<<OJSPLIT>>>")
    meta: Dict[str, Any] = {}
    try:
        meta = json.loads(meta_raw.strip()) if meta_raw.strip() else {}
    except (ValueError, TypeError):
        meta = {}
    try:
        count = int(count_raw.strip() or 0)
    except ValueError:
        count = 0

    expires_at = float(meta.get("expires_at") or 0)
    remaining = max(0, int(expires_at - now)) if expires_at else 0
    is_open = count > 0 and remaining > 0
    st = {
        "configured": True,
        "reachable": True,
        "open": is_open,
        "expires_label": str(meta.get("expires_label", "")),
        "remaining_seconds": remaining,
        "entry_count": count if is_open else 0,
    }
    _status_cache, _status_at = st, now
    return st


def is_open(runner: Any = None) -> bool:
    return bool(status(runner=runner).get("open"))


def invalidate_cache() -> None:
    global _status_cache, _status_at
    _status_cache, _status_at = None, 0.0


# -- reading -----------------------------------------------------------------


def names(runner: Any = None) -> List[str]:
    """Secret names only (never values). Empty if the coffre is closed."""
    cfg = _cfg()
    if not getattr(cfg, "host", "") or not is_open(runner=runner):
        return []
    cmd = f"grep -oE '^[A-Za-z0-9_]+=' {_sh_quote(str(cfg.env_path))} | sed 's/=$//'"
    rc, out = _run(cfg, cmd, runner=runner)
    if rc != 0:
        return []
    return [line.strip() for line in out.splitlines() if line.strip()]


def get(name: str, runner: Any = None) -> Optional[str]:
    """Return one secret's value, or ``None`` if closed/absent.

    Only the requested secret ever leaves the coffre host.
    """
    name = (name or "").strip()
    if not name:
        return None
    cfg = _cfg()
    if not getattr(cfg, "host", "") or not is_open(runner=runner):
        return None
    # Print just this entry's value (everything after the first '='), stripped.
    cmd = (
        f"awk -F= -v k={_sh_quote(name)} "
        f"'$1==k{{sub(/^[^=]*=/,\"\"); print; exit}}' {_sh_quote(str(cfg.env_path))}"
    )
    rc, out = _run(cfg, cmd, runner=runner)
    if rc != 0:
        return None
    value = out.strip()
    if not value:
        # Distinguish "absent" from "empty value": check the key exists.
        return None
    # The server stores plain KEY=VALUE and strips the value; mirror that.
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        value = value[1:-1]
    return value


def require(name: str, runner: Any = None) -> str:
    """Return a secret, raising a clear error if closed or missing."""
    cfg = _cfg()
    if not getattr(cfg, "host", ""):
        raise VaultError("The coffre is not configured ([security.coffre] host).")
    if not is_open(runner=runner):
        raise VaultLocked(
            "The credential coffre is locked. Open it with your passphrase from "
            "KzyTray / the Casimir page (Coffre GPG), then try again."
        )
    value = get(name, runner=runner)
    if value is None:
        raise VaultError(f"No secret named '{name}' in the coffre.")
    return value


def allow_reveal() -> bool:
    """Whether a tool may show a secret value to the user when asked."""
    return bool(getattr(_cfg(), "allow_reveal", True))


__all__ = [
    "VaultError",
    "VaultLocked",
    "status",
    "is_open",
    "invalidate_cache",
    "names",
    "get",
    "require",
    "allow_reveal",
]
