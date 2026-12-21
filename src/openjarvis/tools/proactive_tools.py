# ruff: noqa: E501
"""Proactive agent tools — check/record permissions, queue and execute actions.

These tools are used exclusively by ``ProactiveAgent`` to manage the
propose → approve → execute lifecycle for autonomous actions.

Permission key convention: ``"{action_type}:{context_key}"``

Approval response parsing
-------------------------
When the user replies to a pending-actions notification, their message is
expected to contain one or more tokens of the form:

    ``{action_id} yes``   or   ``{action_id} no``
    ``yes {action_id}``   or   ``no {action_id}``
    ``always yes {action_id}``  →  approve + remember
    ``always no {action_id}``   →  deny + remember
    ``yes all``  /  ``no all``  →  bulk approve/deny all pending

Call ``parse_approval_response(text, store)`` from any channel message handler
to process these replies without running the full agent.
"""

from __future__ import annotations

import json
import re
import threading
from typing import Any, Dict, Iterable, List, Optional, Tuple

from openjarvis.core.registry import ToolRegistry
from openjarvis.core.types import ToolResult
from openjarvis.tools._stubs import BaseTool, ToolSpec
from openjarvis.tools.approval_execution import (
    OUTCOME_NOT_CLAIMED,
    ExecutionResult,
    as_execution_result,
    execute_approved_action,
    executed,
    failed,
    not_executed,
    uncertain,
)
from openjarvis.tools.approval_store import (
    DECISION_ALWAYS_APPROVE,
    DECISION_ALWAYS_DENY,
    GENERIC_APPROVAL_ACTION_TYPES,
    OUTCOME_UNCERTAIN,
    STATUS_APPROVED,
    STATUS_DENIED,
    STATUS_PENDING,
    TIER_HIGH,
    TIER_LOW,
    TIER_MEDIUM,
    TIER_TRIVIAL,
    ApprovalStore,
    PendingAction,
    derive_generic_approval_metadata,
    looks_like_homeassistant_payload,
)


def _resolved_requester_id(tool: Any) -> str:
    """Resolve trusted request context, with legacy setter compatibility."""
    setter_requester_id = str(
        getattr(
            getattr(tool, "_requester_context", None),
            "requester_id",
            "",
        )
        or ""
    ).strip()
    try:
        from openjarvis.tools.request_context import (
            get_requester_id,
            is_request_context_active,
        )

        context_requester_id = get_requester_id()
        live_context_active = is_request_context_active()
    except Exception:
        context_requester_id = ""
        live_context_active = False
    try:
        from openjarvis.tools.request_context import is_shared_personal_principal

        if is_shared_personal_principal(setter_requester_id):
            return ""
        if is_shared_personal_principal(context_requester_id):
            return ""
    except Exception:
        pass
    # A live request context is authoritative.  A stale legacy setter must
    # never approve or execute a different requester's action.
    if live_context_active:
        if not context_requester_id:
            return ""
        if (
            setter_requester_id
            and context_requester_id
            and setter_requester_id != context_requester_id
        ):
            return ""
        requester_id = context_requester_id or setter_requester_id
    elif setter_requester_id:
        requester_id = setter_requester_id
    elif context_requester_id:
        requester_id = context_requester_id
    else:
        requester_id = ""
    if not requester_id:
        requester_id = "rest:local"
    try:
        from openjarvis.tools.request_context import is_shared_personal_principal

        if is_shared_personal_principal(requester_id):
            return ""
    except Exception:
        if requester_id.startswith("rest:key:"):
            return ""
        normalized = requester_id.lower()
        if normalized.startswith(
            ("shared:", "household:", "rest:shared:", "namespace:shared:")
        ):
            return ""
    if requester_id.startswith("rest:key:"):
        return ""
    return requester_id


def _resolved_chat_id() -> str:
    """Resolve the live presentation/chat identity for a tool call."""
    try:
        from openjarvis.tools.request_context import (
            get_chat_id,
            is_request_context_active,
        )

        if not is_request_context_active():
            return ""
        return str(get_chat_id() or "").strip()
    except Exception:
        return ""


def _required_bool(params: Dict[str, Any], key: str) -> tuple[bool, Optional[str]]:
    value = params.get(key)
    if type(value) is not bool:
        return False, f"Invalid {key}: expected a boolean."
    return bool(value), None


def _optional_bool(params: Dict[str, Any], key: str) -> tuple[bool, Optional[str]]:
    if key not in params:
        return False, None
    value = params.get(key)
    if type(value) is not bool:
        return False, f"Invalid {key}: expected a boolean."
    return bool(value), None


# ---------------------------------------------------------------------------
# Shared store (lazily initialised, one per process)
# ---------------------------------------------------------------------------

_store: Optional[ApprovalStore] = None

# Action types only the server-side policy may create (their descriptions are
# generated from the exact payload a human later approves).
RESERVED_ACTION_PREFIXES = ("homeassistant_",)


def get_store() -> ApprovalStore:
    global _store
    if _store is None:
        _store = ApprovalStore()
    return _store


# ---------------------------------------------------------------------------
# check_permission
# ---------------------------------------------------------------------------


@ToolRegistry.register("check_permission")
class CheckPermissionTool(BaseTool):
    """Look up whether the user has a remembered decision for a permission key."""

    tool_id = "check_permission"

    def __init__(self, store: Optional[ApprovalStore] = None) -> None:
        self._store = store
        self._requester_context = threading.local()

    def set_requester(self, requester_id: str) -> None:
        self._requester_context.requester_id = str(requester_id or "").strip()

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="check_permission",
            description=(
                "Check whether the user has a remembered permission decision for "
                "an action pattern. Returns 'always_approve', 'always_deny', or 'unknown'."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "permission_key": {
                        "type": "string",
                        "description": (
                            "Permission pattern key, e.g. "
                            "'email_delete:domain:noreply.github.com'"
                        ),
                    },
                },
                "required": ["permission_key"],
            },
            category="proactive",
        )

    def execute(self, **params: Any) -> ToolResult:
        key = params.get("permission_key", "")
        store = self._store or get_store()
        requester_id = _resolved_requester_id(self)
        if not requester_id:
            return ToolResult(
                tool_name=self.spec.name,
                success=False,
                content="Missing requester identity.",
            )
        rule = store.get_permission(key, requester_id=requester_id)
        decision = rule.decision if rule else "unknown"
        return ToolResult(
            tool_name=self.spec.name,
            success=True,
            content=decision,
            metadata={"permission_key": key, "decision": decision},
        )


# ---------------------------------------------------------------------------
# queue_action
# ---------------------------------------------------------------------------


@ToolRegistry.register("queue_action")
class QueueActionTool(BaseTool):
    """Queue a proposed action for user approval or immediate execution."""

    tool_id = "queue_action"

    def __init__(self, store: Optional[ApprovalStore] = None) -> None:
        self._store = store
        self._requester_context = threading.local()

    def set_requester(self, requester_id: str) -> None:
        self._requester_context.requester_id = str(requester_id or "").strip()

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="queue_action",
            description=(
                "Queue a proposed action. Tier controls whether user approval is required:\n"
                f"  '{TIER_TRIVIAL}' — execute immediately, no approval needed\n"
                f"  '{TIER_LOW}'     — ask once per pattern, then remember\n"
                f"  '{TIER_MEDIUM}'  — ask each time unless user said 'always'\n"
                f"  '{TIER_HIGH}'    — always ask, never auto-remember\n"
                "Returns the action_id so you can reference it in notifications."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action_type": {
                        "type": "string",
                        "description": "Short slug, e.g. 'email_delete', 'sms_draft_reply'.",
                    },
                    "description": {
                        "type": "string",
                        "description": "Human-readable description of what will be done.",
                    },
                    "payload": {
                        "type": "object",
                        "description": "JSON payload the executor will use to carry out the action.",
                    },
                    "permission_key": {
                        "type": "string",
                        "description": "Pattern key for permission memory lookup.",
                    },
                    "tier": {
                        "type": "string",
                        "enum": [TIER_TRIVIAL, TIER_LOW, TIER_MEDIUM, TIER_HIGH],
                        "description": "Approval tier.",
                    },
                },
                "required": [
                    "action_type",
                    "description",
                    "payload",
                    "permission_key",
                    "tier",
                ],
            },
            category="proactive",
        )

    def execute(self, **params: Any) -> ToolResult:
        store = self._store or get_store()
        requester_id = _resolved_requester_id(self)
        if not requester_id:
            return ToolResult(
                tool_name=self.spec.name,
                success=False,
                content="Missing requester identity.",
            )
        payload = params.get("payload")
        if not isinstance(payload, dict):
            return ToolResult(
                tool_name=self.spec.name,
                success=False,
                content="Invalid payload: expected an object.",
                metadata={"status": "rejected"},
            )
        action_type = str(params.get("action_type", "")).strip()
        if action_type.lower().startswith(RESERVED_ACTION_PREFIXES):
            # The description a human approves must come from the server-side
            # policy, never from model-authored text.
            return ToolResult(
                tool_name=self.spec.name,
                success=False,
                content=(
                    "Home Assistant actions are queued only by the server-side "
                    "smart-home policy."
                ),
                metadata={"status": "rejected"},
            )
        if looks_like_homeassistant_payload(payload):
            return ToolResult(
                tool_name=self.spec.name,
                success=False,
                content=(
                    "Home Assistant write payloads cannot be queued as a "
                    "generic or model-authored action."
                ),
                metadata={"status": "rejected"},
            )
        if action_type not in GENERIC_APPROVAL_ACTION_TYPES:
            return ToolResult(
                tool_name=self.spec.name,
                success=False,
                content=f"Unsupported generic action_type '{action_type}'",
                metadata={"status": "rejected"},
            )
        payload, server_description, server_permission_key, error = (
            derive_generic_approval_metadata(action_type, payload)
        )
        if error:
            return ToolResult(
                tool_name=self.spec.name,
                success=False,
                content=error,
                metadata={"status": "rejected"},
            )
        action = store.queue_action(
            action_type=action_type,
            description=server_description,
            payload=payload,
            permission_key=server_permission_key,
            tier=params["tier"],
            requester_id=requester_id,
            chat_id=_resolved_chat_id(),
        )
        return ToolResult(
            tool_name=self.spec.name,
            success=True,
            content=action.id,
            metadata={"action_id": action.id, "status": action.status},
        )


# ---------------------------------------------------------------------------
# get_pending_actions
# ---------------------------------------------------------------------------


@ToolRegistry.register("get_pending_actions")
class GetPendingActionsTool(BaseTool):
    """Return all pending (not yet decided) actions as a JSON list."""

    tool_id = "get_pending_actions"

    def __init__(self, store: Optional[ApprovalStore] = None) -> None:
        self._store = store
        self._requester_context = threading.local()

    def set_requester(self, requester_id: str) -> None:
        self._requester_context.requester_id = str(requester_id or "").strip()

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="get_pending_actions",
            description="Return all pending actions awaiting user approval as a JSON list.",
            parameters={"type": "object", "properties": {}},
            category="proactive",
        )

    def execute(self, **params: Any) -> ToolResult:
        store = self._store or get_store()
        store.expire_stale()
        requester_id = _resolved_requester_id(self)
        if not requester_id:
            return ToolResult(
                tool_name=self.spec.name,
                success=False,
                content="Missing requester identity.",
            )
        chat_id = ""
        try:
            from openjarvis.tools.request_context import get_chat_id

            chat_id = get_chat_id()
        except Exception:
            chat_id = ""
        actions = store.list_pending(
            requester_id=requester_id,
            chat_id=chat_id,
        )
        data = [
            {
                "id": a.id,
                "action_type": a.action_type,
                "description": a.description,
                "tier": a.tier,
                "permission_key": a.permission_key,
                "created_at": a.created_at,
            }
            for a in actions
        ]
        return ToolResult(
            tool_name=self.spec.name,
            success=True,
            content=json.dumps(data, indent=2),
            metadata={"count": len(data)},
        )


# ---------------------------------------------------------------------------
# record_decision
# ---------------------------------------------------------------------------


@ToolRegistry.register("record_decision")
class RecordDecisionTool(BaseTool):
    """Record a user approval or denial for a queued action."""

    tool_id = "record_decision"

    def __init__(self, store: Optional[ApprovalStore] = None) -> None:
        self._store = store
        self._requester_context = threading.local()

    def set_requester(self, requester_id: str) -> None:
        self._requester_context.requester_id = str(requester_id or "").strip()

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="record_decision",
            description=(
                "Record the user's approval or denial for a pending action. "
                "Set remember=true to save the decision to permission memory so "
                "the same pattern is handled automatically in future."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action_id": {
                        "type": "string",
                        "description": "The action_id returned by queue_action.",
                    },
                    "approved": {
                        "type": "boolean",
                        "description": "True to approve, false to deny.",
                    },
                    "remember": {
                        "type": "boolean",
                        "description": "Save decision to permission memory for this pattern.",
                    },
                    "human_approval": {
                        "type": "boolean",
                        "description": (
                            "Must be true for a high-tier approval; set only "
                            "by an authenticated human approval endpoint."
                        ),
                    },
                    "notes": {
                        "type": "string",
                        "description": "Optional note to store alongside the permission rule.",
                    },
                },
                "required": ["action_id", "approved"],
            },
            category="proactive",
        )

    def execute(self, **params: Any) -> ToolResult:
        store = self._store or get_store()
        requester_id = _resolved_requester_id(self)
        if not requester_id:
            return ToolResult(
                tool_name=self.spec.name,
                success=False,
                content="Missing requester identity.",
            )
        action_id = params["action_id"]
        approved, approved_error = _required_bool(params, "approved")
        if approved_error:
            return ToolResult(
                tool_name=self.spec.name,
                success=False,
                content=approved_error,
            )
        remember, remember_error = _optional_bool(params, "remember")
        if remember_error:
            return ToolResult(
                tool_name=self.spec.name,
                success=False,
                content=remember_error,
            )
        human_approval, human_error = _optional_bool(params, "human_approval")
        if human_error:
            return ToolResult(
                tool_name=self.spec.name,
                success=False,
                content=human_error,
            )
        notes = params.get("notes", "")

        action = store.get_action(action_id)
        if action is None:
            return ToolResult(
                tool_name=self.spec.name,
                success=False,
                content=f"Action not found: {action_id}",
            )
        if not action.requester_id or action.requester_id != requester_id:
            return ToolResult(
                tool_name=self.spec.name,
                success=False,
                content="Action is not authorized for this requester.",
            )
        if approved and action.tier == TIER_HIGH and not human_approval:
            return ToolResult(
                tool_name=self.spec.name,
                success=False,
                content="High-tier actions require explicit human approval.",
            )

        new_status = STATUS_APPROVED if approved else STATUS_DENIED
        if not store.claim_action(
            action_id,
            new_status,
            requester_id=requester_id,
            chat_id=_resolved_chat_id(),
        ):
            return ToolResult(
                tool_name=self.spec.name,
                success=False,
                content=f"Action is no longer pending or has expired: {action_id}",
            )

        remembered = remember and action.tier in (TIER_LOW, TIER_MEDIUM)
        if remembered:
            decision = DECISION_ALWAYS_APPROVE if approved else DECISION_ALWAYS_DENY
            store.set_permission(
                action.permission_key,
                decision,
                approved=approved,
                notes=notes,
                requester_id=requester_id,
            )

        msg = f"Action {action_id} {'approved' if approved else 'denied'}."
        if remembered:
            msg += f" Permission '{action.permission_key}' saved as {decision}."
        return ToolResult(
            tool_name=self.spec.name,
            success=True,
            content=msg,
            metadata={
                "action_id": action_id,
                "approved": approved,
                "remembered": remembered,
            },
        )


# ---------------------------------------------------------------------------
# execute_pending_actions
# ---------------------------------------------------------------------------


@ToolRegistry.register("execute_pending_actions")
class ExecutePendingActionsTool(BaseTool):
    """Execute all approved (or trivial) actions and return a summary."""

    tool_id = "execute_pending_actions"

    def __init__(
        self,
        store: Optional[ApprovalStore] = None,
        executor_fn: Optional[Any] = None,
    ) -> None:
        self._store = store
        # executor_fn(action: PendingAction) -> (success: bool, message: str)
        self._executor_fn = executor_fn
        self._requester_context = threading.local()

    def set_requester(self, requester_id: str) -> None:
        self._requester_context.requester_id = str(requester_id or "").strip()

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="execute_pending_actions",
            description=(
                "Execute all approved actions in the queue. "
                "Returns a JSON summary of what succeeded and what failed."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Optional list of specific action IDs to execute. "
                        "If omitted, executes all approved actions.",
                    },
                    "human_approval": {
                        "type": "boolean",
                        "description": (
                            "Must be true when executing high-tier actions; "
                            "set only by an authenticated human approval flow."
                        ),
                    },
                },
            },
            category="proactive",
        )

    def execute(self, **params: Any) -> ToolResult:
        store = self._store or get_store()
        requester_id = _resolved_requester_id(self)
        if not requester_id:
            return ToolResult(
                tool_name=self.spec.name,
                success=False,
                content="Missing requester identity.",
            )
        action_ids: Optional[List[str]] = params.get("action_ids")
        human_approval, human_error = _optional_bool(params, "human_approval")
        if human_error:
            return ToolResult(
                tool_name=self.spec.name,
                success=False,
                content=human_error,
            )

        if action_ids:
            actions = [
                a
                for a in store.list_approved(requester_id=requester_id)
                if a.id in set(action_ids) and a.requester_id == requester_id
            ]
        else:
            actions = [
                a
                for a in store.list_approved(requester_id=requester_id)
                if a.requester_id == requester_id
            ]

        results: List[Dict[str, Any]] = []
        for action in actions:
            if action.tier == TIER_HIGH and not human_approval:
                results.append(
                    {
                        "id": action.id,
                        "action_type": action.action_type,
                        "description": action.description,
                        "success": False,
                        "outcome": OUTCOME_NOT_CLAIMED,
                        "message": "High-tier action requires explicit human approval.",
                    }
                )
                continue
            report = execute_approved_action(
                store,
                action.id,
                requester_id=requester_id,
                executor=self._run_action,
            )
            if not report.claimed:
                continue
            results.append(
                {
                    "id": action.id,
                    "action_type": action.action_type,
                    "description": action.description,
                    "success": report.success,
                    "outcome": report.outcome,
                    "message": report.message,
                }
            )

        failed_count = sum(not entry["success"] for entry in results)
        uncertain_count = sum(
            entry.get("outcome") == OUTCOME_UNCERTAIN for entry in results
        )
        return ToolResult(
            tool_name=self.spec.name,
            success=failed_count == 0,
            content=json.dumps(results, indent=2),
            metadata={
                "attempted": len(results),
                "executed": len(results) - failed_count,
                "failed": failed_count,
                "uncertain": uncertain_count,
            },
        )

    def _run_action(self, action: PendingAction) -> ExecutionResult:
        """Run one leased action; an exception is settled as ``uncertain``."""
        if self._executor_fn is not None:
            return as_execution_result(self._executor_fn(action))

        # Built-in dispatcher — extend as connectors grow
        payload = action.payload
        atype = action.action_type

        try:
            if atype == "email_delete":
                return as_execution_result(_exec_email_delete(payload))
            if atype == "email_archive":
                return as_execution_result(_exec_email_archive(payload))
            if atype == "sms_send":
                return as_execution_result(_exec_sms_send(payload))
            if atype == "sms_draft_reply":
                return as_execution_result(_exec_sms_draft_reply(payload))
            if atype == "calendar_decline":
                return as_execution_result(_exec_calendar_decline(payload))
            if atype == "calendar_accept":
                return as_execution_result(_exec_calendar_accept(payload))
            return not_executed(f"No executor registered for action_type '{atype}'")
        except Exception as exc:  # noqa: BLE001 - the connector may have run
            return uncertain(str(exc))


# ---------------------------------------------------------------------------
# Built-in action executors (thin wrappers around connector/channel APIs)
# ---------------------------------------------------------------------------


def _validated_sms_draft_fields(
    payload: Dict[str, Any],
) -> Tuple[Optional[Tuple[str, str]], str]:
    """Return normalized SMS draft fields or an actionable validation error."""
    raw_contact = payload.get("contact")
    raw_body = payload.get("body")
    if not isinstance(raw_contact, str) or not raw_contact.strip():
        return None, "Missing contact in payload"
    if not isinstance(raw_body, str) or not raw_body.strip():
        return None, "Missing body in payload"
    return (raw_contact.strip(), raw_body.strip()), ""


def _exec_sms_draft_reply(payload: Dict[str, Any]) -> Tuple[bool, str]:
    """Validate and surface a draft without sending it."""

    fields, error = _validated_sms_draft_fields(payload)
    if fields is None:
        return not_executed(error)
    contact, body = fields
    return executed(f"Draft for {contact}: {body[:80]}")


def _exec_email_delete(payload: Dict[str, Any]) -> Tuple[bool, str]:
    msg_id = payload.get("message_id", "")
    if not msg_id:
        return not_executed("Missing message_id in payload")
    try:
        from openjarvis.connectors.gmail import GmailConnector

        conn = GmailConnector()
        conn.delete_message(msg_id)
        return executed(f"Deleted email {msg_id}")
    except Exception as exc:
        return uncertain(str(exc))


def _exec_email_archive(payload: Dict[str, Any]) -> Tuple[bool, str]:
    msg_id = payload.get("message_id", "")
    if not msg_id:
        return not_executed("Missing message_id in payload")
    try:
        from openjarvis.connectors.gmail import GmailConnector

        conn = GmailConnector()
        conn.archive_message(msg_id)
        return executed(f"Archived email {msg_id}")
    except Exception as exc:
        return uncertain(str(exc))


def _exec_sms_send(payload: Dict[str, Any]) -> Tuple[bool, str]:
    if not isinstance(payload, dict):
        return not_executed("Invalid payload: expected an object")
    contact = payload.get("contact", "")
    body = payload.get("body", "")
    if not isinstance(contact, str) or not contact.strip():
        return not_executed("Missing contact in payload")
    if not isinstance(body, str) or not body.strip():
        return not_executed("Missing body in payload")
    contact = contact.strip()
    body = body.strip()
    try:
        from openjarvis.channels.imessage_daemon import send_imessage

        sent = send_imessage(contact, body)
        if not sent:
            return failed(f"iMessage send failed for {contact}")
        return executed(f"Sent iMessage to {contact}")
    except Exception as exc:
        return uncertain(str(exc))


def _exec_calendar_decline(payload: Dict[str, Any]) -> Tuple[bool, str]:
    event_id = payload.get("event_id", "")
    calendar_id = payload.get("calendar_id", "primary")
    if not event_id:
        return not_executed("Missing event_id in payload")
    try:
        from openjarvis.connectors.gcalendar import GCalendarConnector

        conn = GCalendarConnector()
        conn.decline_event(event_id, calendar_id=calendar_id)
        return executed(f"Declined calendar event {event_id}")
    except Exception as exc:
        return uncertain(str(exc))


def _exec_calendar_accept(payload: Dict[str, Any]) -> Tuple[bool, str]:
    event_id = payload.get("event_id", "")
    calendar_id = payload.get("calendar_id", "primary")
    if not event_id:
        return not_executed("Missing event_id in payload")
    try:
        from openjarvis.connectors.gcalendar import GCalendarConnector

        conn = GCalendarConnector()
        conn.accept_event(event_id, calendar_id=calendar_id)
        return executed(f"Accepted calendar event {event_id}")
    except Exception as exc:
        return uncertain(str(exc))


# ---------------------------------------------------------------------------
# Approval response parser (for channel message handlers)
# ---------------------------------------------------------------------------

_ID_PATTERN = r"[a-f0-9]{12}"
_YES_WORDS = frozenset({"yes", "approve", "כן", "אשר", "אישור", "מאשר"})
_NO_WORDS = frozenset({"no", "deny", "לא", "בטל", "דחה"})
_DECISION_PATTERN = "|".join(sorted(_YES_WORDS | _NO_WORDS, key=len, reverse=True))
_MAX_APPROVAL_MESSAGE_CHARS = 80

# Loose detector: "does this text mention an approval decision for an id?".
# It only decides whether a message must NEVER be forwarded to the model; it
# never approves anything (see ``parse_approval_text`` for that).
_APPROVAL_RE = re.compile(
    rf"\b(?:{_DECISION_PATTERN})\s+(?:{_ID_PATTERN}|all)\b"
    rf"|\b(?:{_ID_PATTERN}|all)\s+(?:always\s+)?(?:{_DECISION_PATTERN})\b",
    re.IGNORECASE,
)
_DECISION_FIRST_RE = re.compile(
    rf"(?:(?P<always>always)\s+)?(?P<decision>{_DECISION_PATTERN})\s+"
    rf"(?P<target>{_ID_PATTERN}|all)",
    re.IGNORECASE,
)
_TARGET_FIRST_RE = re.compile(
    rf"(?P<target>{_ID_PATTERN}|all)\s+(?:(?P<always>always)\s+)?"
    rf"(?P<decision>{_DECISION_PATTERN})",
    re.IGNORECASE,
)


def parse_approval_text(text: str) -> Optional[Dict[str, Any]]:
    """Strictly parse ONE whole-message approval decision, else ``None``.

    The decision must be the entire message (``yes <id>``, ``<id> כן``,
    ``always yes all`` ...), optionally followed by ``.``/``!``. Anything else
    — extra words, negation (``I do not approve <id>``), questions
    (``should I approve <id>?``), quotes, or a decision embedded in a longer
    message — is conversation, never an approval. Only text that arrived from
    an authenticated human sender is ever passed here; model/tool output is not.
    """
    cleaned = re.sub(r"[\[\]\{\}\(\)]", " ", str(text or ""))
    cleaned = " ".join(cleaned.split()).rstrip(".!").strip()
    if not cleaned or len(cleaned) > _MAX_APPROVAL_MESSAGE_CHARS:
        return None
    for pattern in (_DECISION_FIRST_RE, _TARGET_FIRST_RE):
        match = pattern.fullmatch(cleaned)
        if match is None:
            continue
        return {
            "target": match.group("target").lower(),
            "approved": match.group("decision").lower() in _YES_WORDS,
            "always": bool(match.group("always")),
        }
    return None


def looks_like_approval(text: str) -> bool:
    """Whether ``text`` mentions an approval decision (strict or not)."""
    return _APPROVAL_RE.search(str(text or "")) is not None


def parse_approval_response(
    text: str,
    store: Optional[ApprovalStore] = None,
    requester_id: str = "",
    presented_action_ids: Optional[Iterable[str]] = None,
    batch_id: str = "",
    chat_id: str = "",
) -> List[Dict[str, Any]]:
    """Parse a whole-message approval and update the store.

    Returns a list of dicts describing each decision that was processed
    (at most one message-level decision; ``all`` may settle several actions),
    for use in an acknowledgement message back to the user.

    Call this from any channel message handler before routing the message
    to the main agent. ``all`` never approves a high-tier (sensitive) action.
    """
    requester_id = str(requester_id or "").strip()
    if not requester_id:
        return []
    try:
        from openjarvis.tools.request_context import is_shared_personal_principal

        if is_shared_personal_principal(requester_id):
            return []
    except Exception:
        if requester_id.startswith("rest:key:"):
            return []
        if requester_id.lower().startswith(
            ("shared:", "household:", "rest:shared:", "namespace:shared:")
        ):
            return []
    if requester_id.startswith("rest:key:"):
        return []

    parsed = parse_approval_text(text)
    if parsed is None:
        return []
    s = store or get_store()
    try:
        s.expire_stale()
    except Exception:
        pass
    processed: List[Dict[str, Any]] = []
    target = parsed["target"]
    approved = parsed["approved"]
    always = parsed["always"]

    if target == "all":
        # Bulk approval is allowed only for a server-created, persisted batch
        # presented to this requester. No context means no approval.
        chat_id = str(chat_id or "").strip()
        batch_id = str(batch_id or "").strip()
        if not chat_id or not batch_id:
            return []
        actions = s.verify_approval_batch(
            batch_id,
            requester_id,
            chat_id=chat_id,
        )
        if actions is None:
            return []
        try:
            s.expire_stale()
        except Exception:
            pass
        for action in actions:
            new_status = STATUS_APPROVED if approved else STATUS_DENIED
            if not s.claim_action(
                action.id,
                new_status,
                requester_id=requester_id,
                chat_id=chat_id,
            ):
                continue
            remembered = always and action.tier in (TIER_LOW, TIER_MEDIUM)
            if remembered:
                decision = DECISION_ALWAYS_APPROVE if approved else DECISION_ALWAYS_DENY
                s.set_permission(
                    action.permission_key,
                    decision,
                    approved=approved,
                    requester_id=requester_id,
                )
            processed.append(
                {"id": action.id, "approved": approved, "remembered": remembered}
            )
        s.consume_approval_batch(batch_id, requester_id)
        return processed

    action = s.get_action(target)
    if action is None or not action.requester_id:
        return processed
    if action.requester_id != requester_id:
        return processed
    chat_id = str(chat_id or "").strip()
    presented_ids = {
        str(action_id).strip().lower()
        for action_id in (presented_action_ids or ())
        if str(action_id).strip()
    }
    if not chat_id:
        return processed
    if target not in presented_ids:
        return processed
    if action.chat_id and action.chat_id != chat_id:
        return processed
    if not action.chat_id:
        return processed
    if action.status != STATUS_PENDING:
        return processed
    try:
        s.expire_stale()
    except Exception:
        pass
    action = s.get_action(target)
    if (
        action is None
        or action.status != STATUS_PENDING
        or action.requester_id != requester_id
        or action.chat_id != chat_id
    ):
        return processed
    verifier = getattr(s, "verify_presented_action", None)
    if callable(verifier) and not verifier(
        target,
        requester_id=requester_id,
        chat_id=chat_id,
    ):
        return processed
    new_status = STATUS_APPROVED if approved else STATUS_DENIED
    if not s.claim_action(
        target,
        new_status,
        requester_id=requester_id,
        chat_id=chat_id,
    ):
        return processed
    remember = always and action.tier in (TIER_LOW, TIER_MEDIUM)
    if remember:
        decision = DECISION_ALWAYS_APPROVE if approved else DECISION_ALWAYS_DENY
        s.set_permission(
            action.permission_key,
            decision,
            approved=approved,
            requester_id=requester_id,
        )
    processed.append({"id": target, "approved": approved, "remembered": remember})
    return processed


__all__ = [
    "CheckPermissionTool",
    "ExecutePendingActionsTool",
    "GetPendingActionsTool",
    "QueueActionTool",
    "RecordDecisionTool",
    "get_store",
    "looks_like_approval",
    "parse_approval_response",
    "parse_approval_text",
]
