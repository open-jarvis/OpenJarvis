"""Regression tests for proactive pending-action execution."""

from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import pytest

from openjarvis.tools.approval_store import (
    STATUS_APPROVED,
    STATUS_DENIED,
    STATUS_EXECUTED,
    STATUS_EXECUTING,
    STATUS_FAILED,
    STATUS_NOT_EXECUTED,
    STATUS_PENDING,
    TIER_HIGH,
    TIER_LOW,
    TIER_MEDIUM,
    ApprovalStore,
)
from openjarvis.tools.proactive_tools import (
    ExecutePendingActionsTool,
    GetPendingActionsTool,
    QueueActionTool,
    RecordDecisionTool,
)
from openjarvis.tools.request_context import request_context

_TEST_REQUESTER_ID = "test-requester"


@pytest.mark.parametrize(
    "payload",
    [
        {"contact": 15551234567, "body": "Hello"},
        {"contact": "+15551234567", "body": ["Hello"]},
    ],
)
def test_sms_send_requires_string_fields(payload):
    from openjarvis.tools.proactive_tools import _exec_sms_send

    success, message = _exec_sms_send(payload)
    assert success is False
    assert "payload" in message.lower()


def _approved_sms_draft(store: ApprovalStore, payload: dict[str, str]):
    action = store.queue_action(
        action_type="sms_draft_reply",
        description="Reply to the message",
        payload=payload,
        permission_key="sms_draft_reply:contact:+15551234567",
        tier=TIER_LOW,
        requester_id=_TEST_REQUESTER_ID,
    )
    store.update_status(
        action.id,
        STATUS_APPROVED,
        requester_id=action.requester_id,
    )
    return action


def test_sms_draft_uses_documented_body_and_marks_success(tmp_path) -> None:
    store = ApprovalStore(str(tmp_path / "approvals.db"))
    action = _approved_sms_draft(
        store,
        {
            "contact": "+15551234567",
            "body": "Sounds good, see you tomorrow.",
        },
    )

    tool = ExecutePendingActionsTool(store=store)
    tool.set_requester(_TEST_REQUESTER_ID)
    result = tool.execute()
    entry = json.loads(result.content)[0]

    assert entry["success"] is True
    assert entry["message"] == (
        "Draft for +15551234567: Sounds good, see you tomorrow."
    )
    persisted = store.get_action(action.id)
    assert persisted is not None
    assert persisted.status == STATUS_EXECUTED
    assert persisted.payload["body"] == "Sounds good, see you tomorrow."
    assert result.metadata == {
        "attempted": 1,
        "executed": 1,
        "failed": 0,
        "uncertain": 0,
    }
    store.close()


def test_invalid_sms_draft_does_not_report_or_mark_success(tmp_path) -> None:
    store = ApprovalStore(str(tmp_path / "approvals.db"))
    action = _approved_sms_draft(
        store,
        {"contact": "+15551234567", "body": " \n"},
    )

    tool = ExecutePendingActionsTool(store=store)
    tool.set_requester(_TEST_REQUESTER_ID)
    result = tool.execute()
    entry = json.loads(result.content)[0]

    assert entry["success"] is False
    assert entry["message"] == "Missing body in payload"
    assert result.success is False
    assert result.metadata == {
        "attempted": 1,
        "executed": 0,
        "failed": 1,
        "uncertain": 0,
    }
    persisted = store.get_action(action.id)
    assert persisted is not None
    # Proven not dispatched: terminal (single-use), never silently re-queued.
    assert persisted.status == STATUS_NOT_EXECUTED
    store.close()


@pytest.mark.parametrize(
    ("payload", "expected_message"),
    [
        ({"contact": None, "body": "hello"}, "Missing contact in payload"),
        ({"contact": 15551234567, "body": "hello"}, "Missing contact in payload"),
        ({"contact": "+15551234567", "body": None}, "Missing body in payload"),
        ({"contact": "+15551234567", "body": ["hello"]}, "Missing body in payload"),
    ],
)
def test_non_string_sms_fields_are_not_executed(
    tmp_path, payload, expected_message
) -> None:
    store = ApprovalStore(str(tmp_path / "approvals.db"))
    action = _approved_sms_draft(store, payload)

    tool = ExecutePendingActionsTool(store=store)
    tool.set_requester(_TEST_REQUESTER_ID)
    result = tool.execute()
    entry = json.loads(result.content)[0]

    assert result.success is False
    assert entry["success"] is False
    assert entry["message"] == expected_message
    assert result.metadata == {
        "attempted": 1,
        "executed": 0,
        "failed": 1,
        "uncertain": 0,
    }
    persisted = store.get_action(action.id)
    assert persisted is not None
    # Proven not dispatched: terminal (single-use), never silently re-queued.
    assert persisted.status == STATUS_NOT_EXECUTED
    store.close()


@pytest.mark.parametrize("payload", ["not-an-object", 7, ["sms"]])
def test_sms_send_rejects_non_object_payload(tmp_path, payload) -> None:
    store = ApprovalStore(str(tmp_path / "approvals.db"))
    tool = QueueActionTool(store=store)
    tool.set_requester(_TEST_REQUESTER_ID)
    result = tool.execute(
        action_type="sms_send",
        description="Send SMS",
        payload=payload,
        permission_key="sms_send:+15551234567",
        tier=TIER_LOW,
    )
    assert result.success is False
    assert "payload" in result.content.lower()
    assert store.list_pending(requester_id=_TEST_REQUESTER_ID) == []
    store.close()


@pytest.mark.parametrize(
    "payload",
    [
        {"contact": None, "body": "hello"},
        {"contact": 15551234567, "body": "hello"},
        {"contact": " \n", "body": "hello"},
        {"contact": "+15551234567", "body": None},
        {"contact": "+15551234567", "body": ["hello"]},
        {"contact": "+15551234567", "body": " \n"},
    ],
)
def test_invalid_sms_draft_is_rejected_before_queueing(tmp_path, payload) -> None:
    store = ApprovalStore(str(tmp_path / "approvals.db"))

    tool = QueueActionTool(store=store)
    tool.set_requester(_TEST_REQUESTER_ID)
    result = tool.execute(
        action_type="sms_draft_reply",
        description="Reply to the message",
        payload=payload,
        permission_key="sms_draft_reply:contact:+15551234567",
        tier=TIER_LOW,
    )

    assert result.success is False
    assert result.metadata == {"status": "rejected"}
    assert store.list_pending(requester_id=_TEST_REQUESTER_ID) == []
    assert store.list_approved(requester_id=_TEST_REQUESTER_ID) == []
    store.close()


def test_direct_local_execution_uses_rest_local_requester(tmp_path) -> None:
    store = ApprovalStore(str(tmp_path / "approvals.db"))
    tool = QueueActionTool(store=store)

    result = tool.execute(
        action_type="local_action",
        description="Local test action",
        payload={},
        permission_key="local_action:test",
        tier=TIER_LOW,
    )

    assert result.success is True
    action = store.get_action(result.metadata["action_id"])
    assert action is not None
    assert action.requester_id == "rest:local"
    store.close()


def test_shared_key_requester_is_blocked_by_context_and_legacy_setter(
    tmp_path,
) -> None:
    store = ApprovalStore(str(tmp_path / "approvals.db"))
    tool = QueueActionTool(store=store)
    params = {
        "action_type": "local_action",
        "description": "Shared-key test action",
        "payload": {},
        "permission_key": "local_action:shared",
        "tier": TIER_LOW,
    }

    tool.set_requester("rest:key:shared")
    setter_result = tool.execute(**params)
    assert setter_result.success is False
    assert setter_result.content == "Missing requester identity."

    with request_context(requester_id="rest:key:shared"):
        context_result = tool.execute(**params)
    assert context_result.success is False
    assert context_result.content == "Missing requester identity."
    assert store.list_pending(requester_id=_TEST_REQUESTER_ID) == []
    store.close()


def test_concurrent_execute_claim_is_one_time(tmp_path) -> None:
    store = ApprovalStore(str(tmp_path / "approvals.db"))
    action = store.queue_action(
        action_type="sms_draft_reply",
        description="Reply to the message",
        payload={
            "contact": "+15550001234",
            "body": "One-time concurrent reply",
        },
        permission_key="sms_draft_reply:contact:+15550001234",
        tier=TIER_LOW,
        requester_id=_TEST_REQUESTER_ID,
    )
    store.update_status(
        action.id,
        STATUS_APPROVED,
        requester_id=action.requester_id,
    )

    executor_calls = []

    def executor(pending_action):
        executor_calls.append(pending_action.id)
        return True, "executed"

    tools = [
        ExecutePendingActionsTool(store=store, executor_fn=executor),
        ExecutePendingActionsTool(store=store, executor_fn=executor),
    ]
    for tool in tools:
        tool.set_requester(_TEST_REQUESTER_ID)

    def execute_in_request_context(tool):
        with request_context(requester_id=_TEST_REQUESTER_ID):
            return tool.execute()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(execute_in_request_context, tools))

    assert sum(entry.metadata["attempted"] for entry in results) == 1
    assert len(executor_calls) == 1
    assert store.get_action(action.id).status == STATUS_EXECUTED
    store.close()


def test_queue_or_get_pending_deduplicates_only_exact_identity(tmp_path) -> None:
    store = ApprovalStore(str(tmp_path / "approvals.db"))

    base = store.queue_or_get_pending(
        action_type="email_archive",
        description="Archive one message",
        payload={"message_id": "same"},
        permission_key="email_archive:first",
        tier=TIER_LOW,
        requester_id="alice",
        chat_id="chat-a",
    )
    identical = store.queue_or_get_pending(
        action_type="email_archive",
        description="A different description is allowed",
        payload={"message_id": "same"},
        permission_key="email_archive:second",
        tier=TIER_LOW,
        requester_id="alice",
        chat_id="chat-a",
    )

    assert identical.id == base.id

    variants = [
        store.queue_or_get_pending(
            action_type="email_delete",
            description="Different action type",
            payload={"message_id": "same"},
            permission_key="email_archive:first",
            tier=TIER_LOW,
            requester_id="alice",
            chat_id="chat-a",
        ),
        store.queue_or_get_pending(
            action_type="email_archive",
            description="Different payload",
            payload={"message_id": "different"},
            permission_key="email_archive:first",
            tier=TIER_LOW,
            requester_id="alice",
            chat_id="chat-a",
        ),
        store.queue_or_get_pending(
            action_type="email_archive",
            description="Different tier",
            payload={"message_id": "same"},
            permission_key="email_archive:first",
            tier=TIER_MEDIUM,
            requester_id="alice",
            chat_id="chat-a",
        ),
        store.queue_or_get_pending(
            action_type="email_archive",
            description="Different requester",
            payload={"message_id": "same"},
            permission_key="email_archive:first",
            tier=TIER_LOW,
            requester_id="bob",
            chat_id="chat-a",
        ),
        store.queue_or_get_pending(
            action_type="email_archive",
            description="Different chat",
            payload={"message_id": "same"},
            permission_key="email_archive:first",
            tier=TIER_LOW,
            requester_id="alice",
            chat_id="chat-b",
        ),
    ]

    assert len({base.id} | {action.id for action in variants}) == 6
    store.close()


def test_queue_or_get_pending_concurrent_exact_dedup_across_store_connections(
    tmp_path,
) -> None:
    db_path = str(tmp_path / "cross_store_approvals.db")
    store_a = ApprovalStore(db_path)
    store_b = ApprovalStore(db_path)
    barrier = threading.Barrier(12)

    def queue_exact(index):
        barrier.wait()
        store = store_a if index % 2 == 0 else store_b
        return store.queue_or_get_pending(
            action_type="email_archive",
            description="same description",
            payload={"message_id": "same"},
            permission_key="email_archive:same",
            tier=TIER_LOW,
            requester_id="alice",
            chat_id="chat-a",
        )

    with ThreadPoolExecutor(max_workers=12) as pool:
        actions = list(pool.map(queue_exact, range(12)))

    assert len({action.id for action in actions}) == 1
    row = store_a._conn.execute(
        "SELECT COUNT(*) FROM pending_actions WHERE status = ? AND requester_id = ?",
        ("pending", "alice"),
    ).fetchone()
    assert row is not None
    assert row[0] == 1
    store_a.close()
    store_b.close()


def test_high_tier_record_requires_human_approval(tmp_path) -> None:
    store = ApprovalStore(str(tmp_path / "approvals.db"))
    action = store.queue_action(
        action_type="email_delete",
        description="Delete an email",
        payload={"message_id": "m1"},
        permission_key="email_delete:m1",
        tier=TIER_HIGH,
        requester_id=_TEST_REQUESTER_ID,
    )
    tool = RecordDecisionTool(store=store)
    tool.set_requester(_TEST_REQUESTER_ID)

    denied_as_model = tool.execute(
        action_id=action.id,
        approved=True,
        human_approval=False,
    )
    assert denied_as_model.success is False
    assert store.get_action(action.id).status == STATUS_PENDING

    human_result = tool.execute(
        action_id=action.id,
        approved=True,
        human_approval=True,
    )
    assert human_result.success is True
    assert store.get_action(action.id).status == STATUS_APPROVED
    store.close()


def test_high_tier_execute_requires_human_approval(tmp_path) -> None:
    store = ApprovalStore(str(tmp_path / "approvals.db"))
    action = store.queue_action(
        action_type="email_delete",
        description="Delete an email",
        payload={"message_id": "m1"},
        permission_key="email_delete:m1",
        tier=TIER_HIGH,
        requester_id=_TEST_REQUESTER_ID,
    )
    store.update_status(
        action.id,
        STATUS_APPROVED,
        requester_id=action.requester_id,
    )

    tool = ExecutePendingActionsTool(store=store)
    tool.set_requester(_TEST_REQUESTER_ID)
    result = tool.execute(action_ids=[action.id])
    assert result.success is False
    assert "human approval" in result.content.lower()
    assert store.get_action(action.id).status == STATUS_APPROVED
    store.close()


def test_seen_ids_are_requester_scoped(tmp_path) -> None:
    store = ApprovalStore(str(tmp_path / "approvals.db"))
    store.queue_action(
        action_type="email_archive",
        description="Archive Alice email",
        payload={"message_id": "same-id"},
        permission_key="email_archive:same",
        tier=TIER_LOW,
        requester_id="alice",
    )
    store.queue_action(
        action_type="email_archive",
        description="Archive Bob email",
        payload={"message_id": "bob-id"},
        permission_key="email_archive:bob",
        tier=TIER_LOW,
        requester_id="bob",
    )

    assert "gmail:same-id" in store.get_seen_ids("alice")
    assert "gmail:bob-id" not in store.get_seen_ids("alice")
    assert "gmail:bob-id" in store.get_seen_ids("bob")
    store.close()


@pytest.mark.parametrize(
    "params",
    [
        {"approved": "false", "human_approval": True},
        {"approved": True, "human_approval": "false"},
        {"approved": 1, "human_approval": True},
    ],
)
def test_record_decision_rejects_string_boolean_values(tmp_path, params) -> None:
    store = ApprovalStore(str(tmp_path / "approvals.db"))
    action = store.queue_action(
        action_type="email_delete",
        description="Delete an email",
        payload={"message_id": "m1"},
        permission_key="email_delete:m1",
        tier=TIER_HIGH,
        requester_id=_TEST_REQUESTER_ID,
    )
    tool = RecordDecisionTool(store=store)
    tool.set_requester(_TEST_REQUESTER_ID)

    result = tool.execute(action_id=action.id, **params)
    assert result.success is False
    assert "boolean" in result.content.lower()
    assert store.get_action(action.id).status == STATUS_PENDING
    store.close()


def test_sms_send_failure_is_not_reported_success(tmp_path) -> None:
    store = ApprovalStore(str(tmp_path / "approvals.db"))
    action = store.queue_action(
        action_type="sms_send",
        description="Send SMS",
        payload={"contact": "+15551234567", "body": "Hello"},
        permission_key="sms_send:+15551234567",
        tier=TIER_LOW,
        requester_id=_TEST_REQUESTER_ID,
    )
    store.update_status(
        action.id,
        STATUS_APPROVED,
        requester_id=action.requester_id,
    )
    tool = ExecutePendingActionsTool(store=store)
    tool.set_requester(_TEST_REQUESTER_ID)

    with patch(
        "openjarvis.channels.imessage_daemon.send_imessage",
        return_value=False,
    ):
        result = tool.execute()

    assert result.success is False
    entry = json.loads(result.content)[0]
    assert entry["success"] is False
    assert "send failed" in entry["message"].lower()
    assert entry["outcome"] == "failed"
    # The daemon reported failure: terminal, never auto-retried.
    assert store.get_action(action.id).status == STATUS_FAILED
    store.close()


def test_execution_mutations_require_owner(tmp_path) -> None:
    store = ApprovalStore(str(tmp_path / "approvals.db"))
    action = store.queue_action(
        action_type="email_delete",
        description="Delete an email",
        payload={"message_id": "m1"},
        permission_key="email_delete:m1",
        tier=TIER_HIGH,
        requester_id="alice",
    )
    assert store.claim_action(
        action.id,
        STATUS_APPROVED,
        requester_id="alice",
    )
    assert store.claim_for_execution(
        action.id,
        requester_id="alice",
    )

    assert (
        store.complete_execution(
            action.id,
            requester_id="bob",
        )
        is False
    )
    assert (
        store.fail_execution(
            action.id,
            requester_id="bob",
        )
        is False
    )
    store.update_status(
        action.id,
        STATUS_DENIED,
        requester_id="bob",
    )
    store.mark_notification_sent(
        action.id,
        True,
        requester_id="bob",
    )
    mutated = store.get_action(action.id)
    assert mutated.status == STATUS_EXECUTING
    assert mutated.notification_sent is False
    store.close()


def test_execute_rejects_string_human_approval(tmp_path) -> None:
    store = ApprovalStore(str(tmp_path / "approvals.db"))
    action = store.queue_action(
        action_type="email_delete",
        description="Delete an email",
        payload={"message_id": "m1"},
        permission_key="email_delete:m1",
        tier=TIER_HIGH,
        requester_id=_TEST_REQUESTER_ID,
    )
    store.update_status(
        action.id,
        STATUS_APPROVED,
        requester_id=action.requester_id,
    )
    tool = ExecutePendingActionsTool(store=store)
    tool.set_requester(_TEST_REQUESTER_ID)

    result = tool.execute(
        action_ids=[action.id],
        human_approval="false",
    )
    assert result.success is False
    assert "boolean" in result.content.lower()
    store.close()


def test_legacy_setter_cannot_override_live_requester(tmp_path) -> None:
    store = ApprovalStore(str(tmp_path / "approvals.db"))
    action = store.queue_action(
        action_type="email_delete",
        description="Delete an email",
        payload={"message_id": "m1"},
        permission_key="email_delete:m1",
        tier=TIER_HIGH,
        requester_id="user:A",
    )
    tool = RecordDecisionTool(store=store)
    tool.set_requester("user:A")

    with request_context(requester_id="user:B"):
        result = tool.execute(
            action_id=action.id,
            approved=True,
            human_approval=True,
        )

    assert result.success is False
    assert store.get_action(action.id).status == STATUS_PENDING
    store.close()


def test_synthetic_requester_cannot_queue_or_list(tmp_path) -> None:
    store = ApprovalStore(str(tmp_path / "approvals.db"))
    with pytest.raises(ValueError, match="Shared or synthetic"):
        store.queue_action(
            action_type="email_delete",
            description="Delete email",
            payload={"message_id": "m1"},
            permission_key="email_delete:m1",
            tier=TIER_HIGH,
            requester_id="process:worker-1",
        )
    assert store.list_pending(requester_id="process:worker-1") == []
    store.close()


def test_generic_queue_derives_description_and_permission_from_payload(
    tmp_path,
) -> None:
    store = ApprovalStore(str(tmp_path / "approvals.db"))
    tool = QueueActionTool(store=store)
    tool.set_requester(_TEST_REQUESTER_ID)

    result = tool.execute(
        action_type="email_delete",
        description="Model-authored misleading text",
        payload={"message_id": "message-123"},
        permission_key="model:arbitrary",
        tier=TIER_MEDIUM,
    )

    assert result.success is True
    action = store.get_action(result.metadata["action_id"])
    assert action is not None
    assert action.description == "Delete email message message-123"
    assert action.permission_key == "email_delete:message_id:message-123"
    store.close()


def test_store_queue_also_derives_generic_metadata(tmp_path) -> None:
    store = ApprovalStore(str(tmp_path / "approvals.db"))

    action = store.queue_action(
        action_type="email_delete",
        description="Model-authored misleading text",
        payload={"message_id": "direct-message-123"},
        permission_key="model:arbitrary",
        tier=TIER_MEDIUM,
        requester_id=_TEST_REQUESTER_ID,
        chat_id="chat-a",
    )

    assert action.description == "Delete email message direct-message-123"
    assert action.permission_key == "email_delete:message_id:direct-message-123"
    store.close()


def test_generic_queue_rejects_unknown_action_type(tmp_path) -> None:
    store = ApprovalStore(str(tmp_path / "approvals.db"))
    tool = QueueActionTool(store=store)
    tool.set_requester(_TEST_REQUESTER_ID)

    result = tool.execute(
        action_type="unknown_side_effect",
        description="Unknown",
        payload={"target": "anything"},
        permission_key="unknown:anything",
        tier=TIER_MEDIUM,
    )

    assert result.success is False
    assert "Unsupported generic action_type" in result.content
    assert store.list_pending(requester_id=_TEST_REQUESTER_ID) == []
    store.close()


def test_pending_tool_lists_only_the_live_chat(tmp_path) -> None:
    store = ApprovalStore(str(tmp_path / "approvals.db"))
    chat_a = store.queue_action(
        action_type="email_send",
        description="Chat A action",
        payload={"recipient": "a"},
        permission_key="email_send:a",
        tier=TIER_MEDIUM,
        requester_id=_TEST_REQUESTER_ID,
        chat_id="chat-a",
    )
    store.queue_action(
        action_type="email_send",
        description="Chat B action",
        payload={"recipient": "b"},
        permission_key="email_send:b",
        tier=TIER_MEDIUM,
        requester_id=_TEST_REQUESTER_ID,
        chat_id="chat-b",
    )
    tool = GetPendingActionsTool(store=store)
    tool.set_requester(_TEST_REQUESTER_ID)

    with request_context(
        requester_id=_TEST_REQUESTER_ID,
        chat_id="chat-a",
    ):
        result = tool.execute()

    listed = json.loads(result.content)
    assert [item["id"] for item in listed] == [chat_a.id]
    store.close()
