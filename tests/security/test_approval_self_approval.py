"""G-01: a model must never approve or execute its own sensitive actions."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from openjarvis.core.types import ToolCall
from openjarvis.tools._stubs import ToolExecutor
from openjarvis.tools.approval_store import (
    MAX_APPROVAL_TTL_MINUTES,
    STATUS_APPROVED,
    STATUS_EXPIRED,
    STATUS_PENDING,
    TIER_HIGH,
    ApprovalStore,
)
from openjarvis.tools.proactive_tools import (
    ExecutePendingActionsTool,
    RecordDecisionTool,
    parse_approval_response,
)

OWNER = "telegram:owner"
OTHER = "telegram:other"


@pytest.fixture()
def store(tmp_path):
    return ApprovalStore(str(tmp_path / "approvals.db"))


def _queue(store: ApprovalStore, **kwargs):
    action = store.queue_action(
        action_type="homeassistant_unlock",
        description="unlock door",
        payload={"entity_id": "lock.front"},
        permission_key="ha:unlock",
        tier=TIER_HIGH,
        requester_id=kwargs.pop("requester_id", OWNER),
        chat_id="chat-a",
        **kwargs,
    )
    store.present_action(
        action.id,
        requester_id=action.requester_id,
        chat_id="chat-a",
    )
    return action


def _executor(store, run):
    record = RecordDecisionTool(store=store)
    record.set_requester(OWNER)
    execute = ExecutePendingActionsTool(store=store, executor_fn=run)
    execute.set_requester(OWNER)
    return ToolExecutor([record, execute])


def test_model_cannot_call_approval_tools(store) -> None:
    action = _queue(store)
    ran: list[str] = []
    executor = _executor(store, lambda a: (ran.append(a.id) or True, "ok"))

    for name, args in (
        (
            "record_decision",
            {"action_id": action.id, "approved": True, "human_approval": True},
        ),
        (
            "execute_pending_actions",
            {"action_ids": [action.id], "human_approval": True},
        ),
    ):
        result = executor.execute(
            ToolCall(id="1", name=name, arguments=json.dumps(args))
        )
        assert result.success is False

    assert store.get_action(action.id).status == STATUS_PENDING
    assert ran == []


def test_human_only_tools_not_offered_to_model(store) -> None:
    executor = _executor(store, lambda a: (True, "ok"))
    names = {t["function"]["name"] for t in executor.get_openai_tools()}
    assert not names & {"record_decision", "execute_pending_actions"}
    assert not {s.name for s in executor.available_tools()} & {
        "record_decision",
        "execute_pending_actions",
    }


def test_agent_drops_human_only_tools(store) -> None:
    from openjarvis.agents._stubs import ToolUsingAgent

    class _Agent(ToolUsingAgent):
        agent_id = "t"

        def run(self, input, context=None, **kwargs):  # pragma: no cover
            raise NotImplementedError

    record = RecordDecisionTool(store=store)
    agent = _Agent(object(), "m", tools=[record])
    assert agent._tools == []


def test_human_reply_approves_once_and_cannot_be_replayed(store) -> None:
    action = _queue(store)
    first = parse_approval_response(
        f"approve {action.id}",
        store,
        requester_id=OWNER,
        presented_action_ids={action.id},
        chat_id="chat-a",
    )
    assert [d["id"] for d in first] == [action.id]
    assert store.get_action(action.id).status == STATUS_APPROVED

    again = parse_approval_response(
        f"approve {action.id}",
        store,
        requester_id=OWNER,
        presented_action_ids={action.id},
        chat_id="chat-a",
    )
    assert again == []

    assert store.claim_for_execution(action.id, requester_id=OWNER) is True
    assert store.claim_for_execution(action.id, requester_id=OWNER) is False


def test_other_requester_cannot_decide_or_execute(store) -> None:
    action = _queue(store)
    assert parse_approval_response(
        f"yes {action.id}",
        store,
        requester_id=OTHER,
        presented_action_ids={action.id},
        chat_id="chat-a",
    ) == []
    assert store.get_action(action.id).status == STATUS_PENDING

    parse_approval_response(
        f"yes {action.id}",
        store,
        requester_id=OWNER,
        presented_action_ids={action.id},
        chat_id="chat-a",
    )
    assert store.claim_for_execution(action.id, requester_id=OTHER) is False


def test_expired_approval_is_rejected(store) -> None:
    action = _queue(store, ttl_minutes=0)
    assert parse_approval_response(
        f"yes {action.id}",
        store,
        requester_id=OWNER,
        presented_action_ids={action.id},
        chat_id="chat-a",
    ) == []
    assert store.get_action(action.id).status == STATUS_EXPIRED


def test_approval_expires_after_approval_window(store) -> None:
    action = _queue(store)
    store.claim_action(action.id, STATUS_APPROVED, requester_id=OWNER)
    store._conn.execute(
        "UPDATE pending_actions SET expires_at = ? WHERE id = ?",
        ((datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(), action.id),
    )
    assert store.claim_for_execution(action.id, requester_id=OWNER) is False


def test_ttl_is_capped(store) -> None:
    action = _queue(store, ttl_minutes=24 * 60)
    ttl = datetime.fromisoformat(action.expires_at) - datetime.fromisoformat(
        action.created_at
    )
    assert ttl <= timedelta(minutes=MAX_APPROVAL_TTL_MINUTES)


def test_tampered_payload_is_not_executed(store) -> None:
    action = _queue(store)
    store.claim_action(action.id, STATUS_APPROVED, requester_id=OWNER)
    store._conn.execute(
        "UPDATE pending_actions SET payload = ? WHERE id = ?",
        (json.dumps({"entity_id": "alarm_control_panel.home"}), action.id),
    )
    assert store.claim_for_execution(action.id, requester_id=OWNER) is False


def test_audit_trail_records_lifecycle_and_rejections(store) -> None:
    action = _queue(store)
    parse_approval_response(
        f"yes {action.id}",
        store,
        requester_id=OTHER,
        presented_action_ids={action.id},
        chat_id="chat-a",
    )
    store.claim_action(
        action.id,
        STATUS_APPROVED,
        requester_id=OWNER,
        chat_id="chat-a",
    )
    store.claim_for_execution(action.id, requester_id=OWNER)
    store.complete_execution(action.id, requester_id=OWNER)
    store.claim_for_execution(action.id, requester_id=OWNER)

    events = [e["event"] for e in store.list_audit(action.id)]
    assert events == [
        "queued",
        "presented",
        "approved",
        "executing",
        "executed",
        "execution_rejected",
    ]
