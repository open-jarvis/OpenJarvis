"""coffre — read the user's shared GPG credential coffre.

This exposes the *existing* coffre (managed by the Gestion PC server, unlocked by
the user from KzyTray / the Casimir page) to the assistant. OpenJarvis does not
own or unlock the coffre; it only reads the session the user already opened, and
only while it is open. See :mod:`openjarvis.security.vault`.

Actions:
* ``status`` — is the coffre open, how long is left, how many entries;
* ``list``   — the secret *names* (never values), to discover what is available;
* ``get``    — one secret's value. Returned only when the user allows reveal
  ([security.coffre] allow_reveal). The value is marked sensitive.

Other tools (e.g. ftp) read credentials from the coffre *internally* with
``vault.require(...)`` and never route them through this tool.
"""

from __future__ import annotations

from typing import Any

from openjarvis.core.registry import ToolRegistry
from openjarvis.core.types import ToolResult
from openjarvis.security import vault
from openjarvis.tools._stubs import BaseTool, ToolSpec


@ToolRegistry.register("coffre")
class CoffreTool(BaseTool):
    """Read the user's shared credential coffre (status, names, one value)."""

    tool_id = "coffre"

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="coffre",
            description=(
                "Read the user's shared credential coffre (passwords, tokens, SSH "
                "access), which the user unlocks from KzyTray / the Casimir page. "
                "action=status: is it open and for how long; action=list: the "
                "available secret names (no values); action=get: one secret's value "
                "(only if the user allows it). If the coffre is locked, ask the user "
                "to open it (Coffre GPG) rather than retrying."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["status", "list", "get"],
                        "description": "What to do.",
                    },
                    "name": {
                        "type": "string",
                        "description": "Secret name, required for action=get.",
                    },
                },
                "required": ["action"],
            },
            category="system",
            timeout_seconds=30.0,
        )

    def execute(self, **params: Any) -> ToolResult:
        action = str(params.get("action", "status"))
        try:
            if action == "status":
                return self._status()
            if action == "list":
                return self._list()
            if action == "get":
                return self._get(str(params.get("name", "")))
        except vault.VaultError as exc:
            return self._fail(str(exc))
        return self._fail(f"Unknown action: {action}")

    def _status(self) -> ToolResult:
        st = vault.status()
        if not st.get("configured"):
            return self._fail("The coffre is not configured ([security.coffre] host).")
        if not st.get("reachable", True):
            return self._fail("The coffre host is unreachable right now.")
        if st.get("open"):
            mins = st["remaining_seconds"] // 60
            return self._ok(
                f"Coffre open: {st['entry_count']} secrets, ~{mins} min left "
                f"(until {st['expires_label']})."
            )
        return self._ok(
            "Coffre locked. Open it with your passphrase from KzyTray / the Casimir "
            "page (Coffre GPG), then try again."
        )

    def _list(self) -> ToolResult:
        if not vault.is_open():
            return self._ok("Coffre locked — open it to list the secrets.")
        ns = vault.names()
        return self._ok(
            f"{len(ns)} secrets in the coffre:\n" + "\n".join(ns) if ns else "Coffre empty."
        )

    def _get(self, name: str) -> ToolResult:
        if not name:
            return self._fail("A secret name is required for action=get.")
        if not vault.allow_reveal():
            return self._fail(
                "Showing secret values is disabled ([security.coffre] allow_reveal). "
                "Tools can still use this secret internally."
            )
        value = vault.require(name)  # raises VaultLocked / VaultError
        res = self._ok(f"{name} = {value}")
        res.metadata["sensitive"] = True
        return res

    def _ok(self, content: str) -> ToolResult:
        return ToolResult(tool_name="coffre", success=True, content=content)

    def _fail(self, content: str) -> ToolResult:
        return ToolResult(tool_name="coffre", success=False, content=content)
