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
from typing import Any, Dict, List, Optional, Tuple

from openjarvis.core.registry import ToolRegistry
from openjarvis.core.types import ToolResult
from openjarvis.tools._stubs import BaseTool, ToolSpec
from openjarvis.tools.approval_store import (
    DECISION_ALWAYS_APPROVE,
    DECISION_ALWAYS_DENY,
    STATUS_APPROVED,
    STATUS_DENIED,
    TIER_HIGH,
    TIER_LOW,
    TIER_MEDIUM,
    TIER_TRIVIAL,
    ApprovalStore,
    PendingAction,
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
            LOCAL_REQUESTER_ID,
            get_requester_id,
        )

        context_requester_id = get_requester_id()
    except Exception:
        LOCAL_REQUESTER_ID = "rest:local"
        context_requester_id = ""
    try:
        from openjarvis.tools.request_context import is_shared_personal_principal

        if is_shared_personal_principal(setter_requester_id):
            return ""
        if is_shared_personal_principal(context_requester_id):
            return ""
    except Exception:
        pass
    # Explicit legacy setters are used by direct CLI/tests and should remain
    # authoritative for the tool instance.  Live request context is used when
    # no setter was installed.
    if setter_requester_id:
        requester_id = setter_requester_id
    elif context_requester_id:
        requester_id = context_requester_id
    else:
        requester_id = ""
    if not requester_id:
        requester_id = LOCAL_REQUESTER_ID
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
        if action_type in ("sms_draft_reply", "sms_send"):
            fields, error = _validated_sms_draft_fields(payload)
            if fields is None:
                return ToolResult(
                    tool_name=self.spec.name,
                    success=False,
                    content=error,
                    metadata={"status": "rejected"},
                )
        action = store.queue_action(
            action_type=action_type,
            description=params["description"],
            payload=payload,
            permission_key=params["permission_key"],
            tier=params["tier"],
            requester_id=requester_id,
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
        actions = store.list_pending(requester_id=requester_id)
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
                        "message": "High-tier action requires explicit human approval.",
                    }
                )
                continue
            if not store.claim_for_execution(
                action.id,
                requester_id=requester_id,
            ):
                continue
            success, message = self._run_action(action)
            if success:
                store.complete_execution(action.id, requester_id=requester_id)
            else:
                store.fail_execution(action.id, requester_id=requester_id)
            results.append(
                {
                    "id": action.id,
                    "action_type": action.action_type,
                    "description": action.description,
                    "success": success,
                    "message": message,
                }
            )

        failed = sum(not entry["success"] for entry in results)
        return ToolResult(
            tool_name=self.spec.name,
            success=failed == 0,
            content=json.dumps(results, indent=2),
            metadata={
                "attempted": len(results),
                "executed": len(results) - failed,
                "failed": failed,
            },
        )

    def _run_action(self, action: PendingAction) -> Tuple[bool, str]:
        if self._executor_fn is not None:
            try:
                return self._executor_fn(action)
            except Exception as exc:
                return False, str(exc)

        # Built-in dispatcher — extend as connectors grow
        payload = action.payload
        atype = action.action_type

        try:
            if atype == "email_delete":
                return _exec_email_delete(payload)
            if atype == "email_archive":
                return _exec_email_archive(payload)
            if atype == "sms_send":
                return _exec_sms_send(payload)
            if atype == "sms_draft_reply":
                return _exec_sms_draft_reply(payload)
            if atype == "calendar_decline":
                return _exec_calendar_decline(payload)
            if atype == "calendar_accept":
                return _exec_calendar_accept(payload)
            return False, f"No executor registered for action_type '{atype}'"
        except Exception as exc:
            return False, str(exc)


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
        return False, error
    contact, body = fields
    return True, f"Draft for {contact}: {body[:80]}"


def _exec_email_delete(payload: Dict[str, Any]) -> Tuple[bool, str]:
    msg_id = payload.get("message_id", "")
    if not msg_id:
        return False, "Missing message_id in payload"
    try:
        from openjarvis.connectors.gmail import GmailConnector

        conn = GmailConnector()
        conn.delete_message(msg_id)
        return True, f"Deleted email {msg_id}"
    except Exception as exc:
        return False, str(exc)


def _exec_email_archive(payload: Dict[str, Any]) -> Tuple[bool, str]:
    msg_id = payload.get("message_id", "")
    if not msg_id:
        return False, "Missing message_id in payload"
    try:
        from openjarvis.connectors.gmail import GmailConnector

        conn = GmailConnector()
        conn.archive_message(msg_id)
        return True, f"Archived email {msg_id}"
    except Exception as exc:
        return False, str(exc)


def _exec_sms_send(payload: Dict[str, Any]) -> Tuple[bool, str]:
    if not isinstance(payload, dict):
        return False, "Invalid payload: expected an object"
    contact = payload.get("contact", "")
    body = payload.get("body", "")
    if not isinstance(contact, str) or not contact.strip():
        return False, "Missing contact in payload"
    if not isinstance(body, str) or not body.strip():
        return False, "Missing body in payload"
    contact = contact.strip()
    body = body.strip()
    try:
        from openjarvis.channels.imessage_daemon import send_imessage

        sent = send_imessage(contact, body)
        if not sent:
            return False, f"iMessage send failed for {contact}"
        return True, f"Sent iMessage to {contact}"
    except Exception as exc:
        return False, str(exc)


def _exec_calendar_decline(payload: Dict[str, Any]) -> Tuple[bool, str]:
    event_id = payload.get("event_id", "")
    calendar_id = payload.get("calendar_id", "primary")
    if not event_id:
        return False, "Missing event_id in payload"
    try:
        from openjarvis.connectors.gcalendar import GCalendarConnector

        conn = GCalendarConnector()
        conn.decline_event(event_id, calendar_id=calendar_id)
        return True, f"Declined calendar event {event_id}"
    except Exception as exc:
        return False, str(exc)


def _exec_calendar_accept(payload: Dict[str, Any]) -> Tuple[bool, str]:
    event_id = payload.get("event_id", "")
    calendar_id = payload.get("calendar_id", "primary")
    if not event_id:
        return False, "Missing event_id in payload"
    try:
        from openjarvis.connectors.gcalendar import GCalendarConnector

        conn = GCalendarConnector()
        conn.accept_event(event_id, calendar_id=calendar_id)
        return True, f"Accepted calendar event {event_id}"
    except Exception as exc:
        return False, str(exc)


# ---------------------------------------------------------------------------
# Approval response parser (for channel message handlers)
# ---------------------------------------------------------------------------

# Matches: "abc123 yes", "yes abc123", "always yes abc123", "yes all", etc.
_APPROVAL_RE = re.compile(
    r"\b(?P<always>always\s+)?(?P<decision>yes|no|approve|deny|כן|לא|אשר|אישור|מאשר|בטל|דחה)\s+(?P<target>[a-f0-9]{12}|all)\b"
    r"|"
    r"\b(?P<target2>[a-f0-9]{12}|all)\s+(?P<always2>always\s+)?(?P<decision2>yes|no|approve|deny|כן|לא|אשר|אישור|מאשר|בטל|דחה)\b",
    re.IGNORECASE,
)


def parse_approval_response(
    text: str,
    store: Optional[ApprovalStore] = None,
    requester_id: str = "",
) -> List[Dict[str, Any]]:
    """Parse a free-text message for approval tokens and update the store.

    Returns a list of dicts describing each decision that was processed,
    for use in an acknowledgement message back to the user.

    Call this from any channel message handler before routing the message
    to the main agent, e.g. inside the iMessage daemon or Telegram bot.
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

    s = store or get_store()
    processed: List[Dict[str, Any]] = []

    # Notification template displays ids as `[abc123]`; users naturally reply
    # with `{abc123} yes`, `(abc123) yes`, etc.  Strip those surrounding
    # brackets/braces/parens before regex matching so the word-boundary
    # check sees a clean id.
    text = re.sub(r"[\[\]\{\}\(\)]", " ", text)

    for m in _APPROVAL_RE.finditer(text):
        target = (m.group("target") or m.group("target2") or "").lower()
        raw_decision = (m.group("decision") or m.group("decision2") or "").lower()
        always = bool(m.group("always") or m.group("always2"))

        approved = raw_decision in ("yes", "approve", "כן", "אשר", "אישור", "מאשר")

        if target == "all":
            pending = s.list_pending(requester_id=requester_id)
            for action in pending:
                if not action.requester_id:
                    continue
                if action.requester_id != requester_id:
                    continue
                new_status = STATUS_APPROVED if approved else STATUS_DENIED
                if not s.claim_action(
                    action.id,
                    new_status,
                    requester_id=requester_id,
                ):
                    continue
                remembered = always and action.tier in (TIER_LOW, TIER_MEDIUM)
                if remembered:
                    decision = (
                        DECISION_ALWAYS_APPROVE if approved else DECISION_ALWAYS_DENY
                    )
                    s.set_permission(
                        action.permission_key,
                        decision,
                        approved=approved,
                        requester_id=requester_id,
                    )
                processed.append(
                    {"id": action.id, "approved": approved, "remembered": remembered}
                )
        else:
            action = s.get_action(target)
            if action is None:
                continue
            if not action.requester_id:
                continue
            if action.requester_id != requester_id:
                continue
            new_status = STATUS_APPROVED if approved else STATUS_DENIED
            if not s.claim_action(
                target,
                new_status,
                requester_id=requester_id,
            ):
                continue
            remember = always and action.tier in (TIER_LOW, TIER_MEDIUM)
            if remember:
                decision = DECISION_ALWAYS_APPROVE if approved else DECISION_ALWAYS_DENY
                s.set_permission(
                    action.permission_key,
                    decision,
                    approved=approved,
                    requester_id=requester_id,
                )
            processed.append(
                {"id": target, "approved": approved, "remembered": remember}
            )

    return processed


__all__ = [
    "CheckPermissionTool",
    "ExecutePendingActionsTool",
    "GetPendingActionsTool",
    "QueueActionTool",
    "RecordDecisionTool",
    "get_store",
    "parse_approval_response",
]
