"""Approval execution state machine: no failed/uncertain action is ever retried.

``approved -> executing -> executed | not_executed | failed | uncertain``.
The target systems (Home Assistant, e-mail, ...) cannot guarantee exactly-once
execution, so every settled outcome is terminal; recovery is a NEW command with
a NEW human approval.
"""

from __future__ import annotations

import json
import threading
from datetime import datetime, timedelta, timezone

import pytest

from openjarvis.core.types import ToolResult
from openjarvis.smart_home.policy import execute_homeassistant_action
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
    ALLOWED_TRANSITIONS,
    OUTCOME_EXECUTED,
    OUTCOME_FAILED,
    OUTCOME_NOT_EXECUTED,
    OUTCOME_UNCERTAIN,
    STATUS_APPROVED,
    STATUS_DENIED,
    STATUS_EXECUTED,
    STATUS_EXECUTING,
    STATUS_EXPIRED,
    STATUS_FAILED,
    STATUS_NOT_EXECUTED,
    STATUS_PENDING,
    STATUS_UNCERTAIN,
    TERMINAL_STATUSES,
    TIER_HIGH,
    TIER_MEDIUM,
    ApprovalStore,
)
from openjarvis.tools.proactive_tools import parse_approval_response

OWNER = "telegram:user:owner"
OTHER = "telegram:user:other"


@pytest.fixture(autouse=True)
def _fast_readback(monkeypatch):
    import openjarvis.smart_home.policy as policy

    monkeypatch.setattr(policy, "_READBACK_DEADLINE_SECONDS", 0.05)


@pytest.fixture()
def store(tmp_path):
    store = ApprovalStore(str(tmp_path / "approvals.db"))
    yield store
    store.close()


def _approved(store, *, requester=OWNER, payload=None, tier=TIER_HIGH):
    action = store.queue_action(
        action_type="homeassistant_ha_call_write_tool",
        description="unlock the door",
        payload=payload or {"entity_id": "lock.front"},
        permission_key="k",
        tier=tier,
        requester_id=requester,
        chat_id="chat-a",
    )
    assert store.present_action(
        action.id,
        requester_id=requester,
        chat_id="chat-a",
    )
    assert store.claim_action(
        action.id,
        STATUS_APPROVED,
        requester_id=requester,
        chat_id="chat-a",
    )
    return action


def _status(store, action):
    return store.get_action(action.id).status


class _Counter:
    """An executor with a countable side effect."""

    def __init__(self, result):
        self.result = result
        self.calls = 0
        self.payloads = []

    def __call__(self, action):
        self.payloads.append(dict(action.payload))
        self.calls += 1
        if isinstance(self.result, BaseException):
            raise self.result
        return self.result


# ---------------------------------------------------------------------------
# State machine shape
# ---------------------------------------------------------------------------


def _sources_of(target):
    return {src for src, dsts in ALLOWED_TRANSITIONS.items() if target in dsts}


def test_transition_table_has_no_way_back() -> None:
    assert not any(STATUS_PENDING in dsts for dsts in ALLOWED_TRANSITIONS.values())
    assert _sources_of(STATUS_APPROVED) == {STATUS_PENDING}
    assert _sources_of(STATUS_EXECUTING) == {STATUS_APPROVED}
    for outcome in (
        STATUS_EXECUTED,
        STATUS_NOT_EXECUTED,
        STATUS_FAILED,
        STATUS_UNCERTAIN,
    ):
        assert outcome in TERMINAL_STATUSES
        assert outcome not in ALLOWED_TRANSITIONS  # nothing leaves a terminal state
        assert _sources_of(outcome) == {STATUS_EXECUTING}
    assert ALLOWED_TRANSITIONS[STATUS_APPROVED] == {STATUS_EXECUTING, STATUS_EXPIRED}


@pytest.mark.parametrize("terminal", sorted(TERMINAL_STATUSES))
def test_terminal_states_never_change(store, terminal) -> None:
    action = _approved(store)
    store._conn.execute(
        "UPDATE pending_actions SET status = ? WHERE id = ?", (terminal, action.id)
    )
    store._conn.commit()

    for status in (STATUS_PENDING, STATUS_APPROVED, STATUS_DENIED, STATUS_EXECUTING):
        store.update_status(action.id, status, requester_id=OWNER)
        assert _status(store, action) == terminal
    assert store.claim_action(action.id, STATUS_APPROVED, requester_id=OWNER) is False
    assert store.claim_action(action.id, STATUS_DENIED, requester_id=OWNER) is False
    assert store.claim_for_execution(action.id, requester_id=OWNER) is False
    assert (
        store.finish_execution(action.id, requester_id=OWNER, outcome=OUTCOME_EXECUTED)
        is False
    )
    assert store.fail_execution(action.id, requester_id=OWNER) is False
    assert _status(store, action) == terminal


def test_update_status_cannot_skip_the_execution_lease(store) -> None:
    action = store.queue_action(
        action_type="x",
        description="d",
        payload={"a": 1},
        permission_key="k",
        tier=TIER_MEDIUM,
        requester_id=OWNER,
    )
    for status in (STATUS_EXECUTING, STATUS_EXECUTED, STATUS_UNCERTAIN, STATUS_FAILED):
        store.update_status(action.id, status, requester_id=OWNER)
        assert _status(store, action) == STATUS_PENDING


# ---------------------------------------------------------------------------
# Failure before external execution / after partial execution / timeouts
# ---------------------------------------------------------------------------


def test_failure_before_external_execution_is_not_executed_and_terminal(store) -> None:
    action = _approved(store)
    executor = _Counter(not_executed("validation rejected before dispatch"))

    report = execute_approved_action(
        store, action.id, requester_id=OWNER, executor=executor
    )

    assert report.outcome == OUTCOME_NOT_EXECUTED
    assert report.claimed and report.recorded and not report.success
    assert _status(store, action) == STATUS_NOT_EXECUTED
    # Single-use: the approval is consumed; re-approving or re-running is refused.
    assert store.list_approved(requester_id=OWNER) == []
    assert (
        parse_approval_response(
            f"yes {action.id}",
            store,
            OWNER,
            presented_action_ids={action.id},
            chat_id="chat-a",
        )
        == []
    )
    again = execute_approved_action(
        store, action.id, requester_id=OWNER, executor=executor
    )
    assert again.outcome == OUTCOME_NOT_CLAIMED
    assert len(executor.payloads) == 1


def test_failure_after_possible_partial_execution_is_uncertain_and_never_retried(
    store,
) -> None:
    action = _approved(store)
    executor = _Counter(RuntimeError("connection reset after the call was sent"))

    report = execute_approved_action(
        store, action.id, requester_id=OWNER, executor=executor
    )

    assert report.outcome == OUTCOME_UNCERTAIN
    assert _status(store, action) == STATUS_UNCERTAIN
    assert executor.calls == 1
    # No path leads back to execution.
    assert store.claim_for_execution(action.id, requester_id=OWNER) is False
    assert (
        parse_approval_response(
            f"yes {action.id}",
            store,
            OWNER,
            presented_action_ids={action.id},
            chat_id="chat-a",
        )
        == []
    )
    assert parse_approval_response("yes all", store, OWNER) == []
    retry = execute_approved_action(
        store, action.id, requester_id=OWNER, executor=executor
    )
    assert retry.outcome == OUTCOME_NOT_CLAIMED
    assert executor.calls == 1
    events = [e["event"] for e in store.list_audit(action.id)]
    assert "execution_uncertain" in events


def test_plain_failure_from_a_legacy_executor_is_uncertain(store) -> None:
    action = _approved(store)
    report = execute_approved_action(
        store, action.id, requester_id=OWNER, executor=lambda a: (False, "boom")
    )
    assert report.outcome == OUTCOME_UNCERTAIN
    assert _status(store, action) == STATUS_UNCERTAIN


def test_explicit_target_failure_is_failed_and_terminal(store) -> None:
    action = _approved(store)
    report = execute_approved_action(
        store,
        action.id,
        requester_id=OWNER,
        executor=lambda a: failed("Home Assistant rejected the request"),
    )
    assert report.outcome == OUTCOME_FAILED
    assert _status(store, action) == STATUS_FAILED
    assert store.claim_for_execution(action.id, requester_id=OWNER) is False


def test_success_is_recorded_once(store) -> None:
    action = _approved(store)
    executor = _Counter(executed("ok"))
    report = execute_approved_action(
        store, action.id, requester_id=OWNER, executor=executor
    )
    assert report.success and _status(store, action) == STATUS_EXECUTED
    assert [e["event"] for e in store.list_audit(action.id)] == [
        "queued",
        "presented",
        "approved",
        "executing",
        "executed",
    ]


def test_no_dispatcher_leaves_the_action_approved_and_unclaimed(store) -> None:
    action = _approved(store)
    report = execute_approved_action(
        store, action.id, requester_id=OWNER, executor=None
    )
    assert report.outcome == OUTCOME_NOT_CLAIMED and not report.claimed
    assert _status(store, action) == STATUS_APPROVED


def test_execution_result_unpacks_like_the_legacy_tuple() -> None:
    result = uncertain("maybe")
    success, message = result
    assert (success, message) == (False, "maybe") and result == (False, "maybe")
    assert result.outcome == OUTCOME_UNCERTAIN
    assert executed("x").outcome == OUTCOME_EXECUTED
    assert as_execution_result((True, "x")).outcome == OUTCOME_EXECUTED
    assert as_execution_result((False, "x")).outcome == OUTCOME_UNCERTAIN
    assert as_execution_result("not a tuple").outcome == OUTCOME_UNCERTAIN
    # A "success" can never carry a failure class and vice versa.
    assert ExecutionResult(True, "x", OUTCOME_FAILED).outcome == OUTCOME_EXECUTED
    assert ExecutionResult(False, "x", "bogus").outcome == OUTCOME_UNCERTAIN


# ---------------------------------------------------------------------------
# Concurrency, replay, expiry
# ---------------------------------------------------------------------------


def test_concurrent_execution_has_exactly_one_side_effect(store) -> None:
    action = _approved(store)
    gate = threading.Barrier(12)
    executor = _Counter(executed("ok"))
    reports = []

    def run() -> None:
        gate.wait()
        reports.append(
            execute_approved_action(
                store, action.id, requester_id=OWNER, executor=executor
            )
        )

    threads = [threading.Thread(target=run) for _ in range(12)]
    [t.start() for t in threads]
    [t.join() for t in threads]

    assert executor.calls == 1
    assert sum(r.claimed for r in reports) == 1
    assert sum(r.outcome == OUTCOME_NOT_CLAIMED for r in reports) == 11
    assert _status(store, action) == STATUS_EXECUTED


def test_concurrent_approval_decides_once(store) -> None:
    action = store.queue_action(
        action_type="x",
        description="d",
        payload={"a": 1},
        permission_key="k",
        tier=TIER_HIGH,
        requester_id=OWNER,
        chat_id="chat-a",
    )
    assert store.present_action(
        action.id,
        requester_id=OWNER,
        chat_id="chat-a",
    )
    assert store.present_action(
        action.id,
        requester_id=OWNER,
        chat_id="chat-a",
    )
    assert store.present_action(
        action.id,
        requester_id=OWNER,
        chat_id="chat-a",
    )
    results = []
    gate = threading.Barrier(10)

    def approve() -> None:
        gate.wait()
        results.append(
            store.claim_action(
                action.id,
                STATUS_APPROVED,
                requester_id=OWNER,
                chat_id="chat-a",
            )
        )

    threads = [threading.Thread(target=approve) for _ in range(10)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert results.count(True) == 1


def test_replayed_approval_after_execution_changes_nothing(store) -> None:
    action = _approved(store)
    executor = _Counter(executed("ok"))
    execute_approved_action(store, action.id, requester_id=OWNER, executor=executor)

    assert (
        parse_approval_response(
            f"yes {action.id}",
            store,
            OWNER,
            presented_action_ids={action.id},
            chat_id="chat-a",
        )
        == []
    )
    assert (
        parse_approval_response(
            f"{action.id} yes",
            store,
            OWNER,
            presented_action_ids={action.id},
            chat_id="chat-a",
        )
        == []
    )
    assert store.claim_action(action.id, STATUS_APPROVED, requester_id=OWNER) is False
    replay = execute_approved_action(
        store, action.id, requester_id=OWNER, executor=executor
    )
    assert replay.outcome == OUTCOME_NOT_CLAIMED
    assert executor.calls == 1


def test_approved_but_expired_action_cannot_execute(store) -> None:
    action = _approved(store)
    store._conn.execute(
        "UPDATE pending_actions SET expires_at = ? WHERE id = ?",
        ((datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(), action.id),
    )
    store._conn.commit()
    executor = _Counter(executed("ok"))

    report = execute_approved_action(
        store, action.id, requester_id=OWNER, executor=executor
    )

    assert report.outcome == OUTCOME_NOT_CLAIMED
    assert executor.calls == 0
    store.expire_stale()
    assert _status(store, action) == STATUS_EXPIRED


def test_pending_action_expires_and_cannot_be_approved(store) -> None:
    action = store.queue_action(
        action_type="x",
        description="d",
        payload={"a": 1},
        permission_key="k",
        tier=TIER_HIGH,
        requester_id=OWNER,
        ttl_minutes=0,
    )
    assert (
        parse_approval_response(
            f"yes {action.id}",
            store,
            OWNER,
            presented_action_ids={action.id},
            chat_id="chat-a",
        )
        == []
    )
    assert _status(store, action) == STATUS_EXPIRED


# ---------------------------------------------------------------------------
# Requester and payload binding
# ---------------------------------------------------------------------------


def test_other_requester_cannot_lease_or_settle(store) -> None:
    action = _approved(store)
    executor = _Counter(executed("ok"))
    assert (
        execute_approved_action(
            store, action.id, requester_id=OTHER, executor=executor
        ).outcome
        == OUTCOME_NOT_CLAIMED
    )
    assert executor.calls == 0
    assert store.claim_for_execution(action.id, requester_id=OWNER)
    assert (
        store.finish_execution(action.id, requester_id=OTHER, outcome=OUTCOME_EXECUTED)
        is False
    )
    assert _status(store, action) == STATUS_EXECUTING


def test_tampered_payload_is_never_executed(store) -> None:
    action = _approved(store, payload={"entity_id": "light.kitchen"})
    store._conn.execute(
        "UPDATE pending_actions SET payload = ? WHERE id = ?",
        (json.dumps({"entity_id": "lock.front"}), action.id),
    )
    store._conn.commit()
    executor = _Counter(executed("ok"))

    report = execute_approved_action(
        store, action.id, requester_id=OWNER, executor=executor
    )

    assert report.outcome == OUTCOME_NOT_CLAIMED
    assert executor.calls == 0
    assert "payload mismatch" in [e["detail"] for e in store.list_audit(action.id)]


def test_executor_receives_the_verified_approved_payload(store) -> None:
    payload = {"entity_id": "light.kitchen", "service": "turn_on"}
    action = _approved(store, payload=payload)
    executor = _Counter(executed("ok"))
    execute_approved_action(store, action.id, requester_id=OWNER, executor=executor)
    assert executor.payloads == [
        {
            "tool_name": "ha_call_write_tool",
            "tool_arguments": {
                "name": "ha_call_service",
                "arguments": payload,
            },
        }
    ]


# ---------------------------------------------------------------------------
# Crash recovery of abandoned leases
# ---------------------------------------------------------------------------


def _age_lease(store, action, seconds):
    old = (datetime.now(timezone.utc) - timedelta(seconds=seconds)).isoformat()
    store._conn.execute(
        "UPDATE pending_actions SET decision_at = ? WHERE id = ?", (old, action.id)
    )
    store._conn.commit()


def test_abandoned_lease_becomes_uncertain_not_retryable(store) -> None:
    action = _approved(store)
    assert store.claim_for_execution(action.id, requester_id=OWNER)  # then "crash"
    _age_lease(store, action, 3600)

    settled = store.recover_interrupted()

    assert [a.id for a in settled] == [action.id]
    assert _status(store, action) == STATUS_UNCERTAIN
    assert store.recover_interrupted() == []  # idempotent
    assert store.claim_for_execution(action.id, requester_id=OWNER) is False
    assert [a.id for a in store.list_uncertain(OWNER)] == [action.id]
    assert store.list_approved(requester_id=OWNER) == []
    assert store.list_pending(requester_id=OWNER) == []


def test_pending_listing_is_scoped_to_the_presentation_chat(store) -> None:
    chat_a = store.queue_action(
        action_type="email_send",
        description="Send in chat A",
        payload={"recipient": "a"},
        permission_key="email_send:a",
        tier=TIER_MEDIUM,
        requester_id=OWNER,
        chat_id="chat-a",
    )
    chat_b = store.queue_action(
        action_type="email_send",
        description="Send in chat B",
        payload={"recipient": "b"},
        permission_key="email_send:b",
        tier=TIER_MEDIUM,
        requester_id=OWNER,
        chat_id="chat-b",
    )

    pending_a = store.list_pending(requester_id=OWNER, chat_id="chat-a")
    pending_b = store.list_pending(requester_id=OWNER, chat_id="chat-b")

    assert [action.id for action in pending_a] == [chat_a.id]
    assert [action.id for action in pending_b] == [chat_b.id]


def test_live_lease_is_not_stolen_by_expire_stale(store) -> None:
    action = _approved(store)
    assert store.claim_for_execution(action.id, requester_id=OWNER)
    store.expire_stale()
    assert _status(store, action) == STATUS_EXECUTING


def test_expire_stale_settles_abandoned_leases_as_uncertain(store) -> None:
    action = _approved(store)
    assert store.claim_for_execution(action.id, requester_id=OWNER)
    _age_lease(store, action, 3600)
    assert store.expire_stale() >= 1
    assert _status(store, action) == STATUS_UNCERTAIN


def test_unknown_outcome_is_recorded_as_uncertain(store) -> None:
    action = _approved(store)
    assert store.claim_for_execution(action.id, requester_id=OWNER)
    assert store.finish_execution(action.id, requester_id=OWNER, outcome="weird")
    assert _status(store, action) == STATUS_UNCERTAIN


# ---------------------------------------------------------------------------
# Home Assistant executor classification
# ---------------------------------------------------------------------------


class _Tool(BaseTool):
    def __init__(self, name, handler):
        self._name = name
        self._handler = handler
        self.calls = []

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(name=self._name, description=self._name, parameters={})

    def execute(self, **params):
        self.calls.append(params)
        return self._handler(params)


def _ha_action(
    arguments,
    tool_name="ha_call_write_tool",
    name="ha_call_service",
    action_type=None,
):
    class _A:
        pass

    _A.action_type = action_type or f"homeassistant_{tool_name}"
    _A.payload = {
        "tool_name": tool_name,
        "tool_arguments": {"name": name, "arguments": arguments},
    }

    return _A()


def _service(domain, service, entity_id, **extra):
    return {"domain": domain, "service": service, "entity_id": entity_id, **extra}


def _read(state):
    return _Tool(
        "ha_call_read_tool",
        lambda p: ToolResult(
            tool_name="ha_call_read_tool",
            content=json.dumps(
                {"data": {"entity_id": p["arguments"]["entity_id"], "state": state}}
            ),
            success=True,
        ),
    )


def _write_ok(entity_id, state):
    return _Tool(
        "ha_call_write_tool",
        lambda p: ToolResult(
            tool_name="ha_call_write_tool",
            content=json.dumps({"entity_id": entity_id, "state": state}),
            success=True,
        ),
    )


def _write_error(kind, content="boom"):
    return _Tool(
        "ha_call_write_tool",
        lambda p: ToolResult(
            tool_name="ha_call_write_tool",
            content=content,
            success=False,
            metadata={"error_kind": kind} if kind else {},
        ),
    )


def test_disguised_ha_action_type_is_not_executed() -> None:
    write = _write_ok("lock.front", "unlocked")
    result = execute_homeassistant_action(
        _ha_action(
            _service("lock", "unlock", "lock.front"),
            action_type="email_delete",
        ),
        [write, _read("unlocked")],
    )
    assert result.outcome == OUTCOME_NOT_EXECUTED
    assert write.calls == []


def test_ha_payload_tier_mismatch_is_not_executed() -> None:
    write = _write_ok("lock.front", "unlocked")
    action = _ha_action(
        _service("lock", "unlock", "lock.front"),
    )
    action.tier = TIER_MEDIUM
    result = execute_homeassistant_action(action, [write, _read("unlocked")])
    assert result.outcome == OUTCOME_NOT_EXECUTED
    assert write.calls == []


def test_ha_validation_failure_is_not_executed_and_never_dispatched() -> None:
    write = _write_ok("climate.midea_3", "cool")
    result = execute_homeassistant_action(
        _ha_action(
            _service(
                "climate",
                "set_temperature",
                "climate.midea_3",
                data={"temperature": 40},
            )
        ),
        [write, _read("cool")],
    )
    assert result.outcome == OUTCOME_NOT_EXECUTED and write.calls == []


def test_ha_unavailable_tool_is_not_executed() -> None:
    result = execute_homeassistant_action(
        _ha_action(_service("lock", "unlock", "lock.front")), [_read("unlocked")]
    )
    assert result.outcome == OUTCOME_NOT_EXECUTED


def test_ha_explicit_server_error_is_failed() -> None:
    result = execute_homeassistant_action(
        _ha_action(_service("lock", "unlock", "lock.front")),
        [_write_error("server", "entity not found"), _read("locked")],
    )
    assert result.outcome == OUTCOME_FAILED and "entity not found" in result[1]


@pytest.mark.parametrize(
    "text",
    [
        "Service call timed out after 30s",
        "502 Bad Gateway",
        "HTTP 504 from upstream",
        "Server disconnected without sending a response",
        "500 Server Error: Internal Server Error for url /api/services/lock/unlock",
        "Remote end closed connection without response",
        "ECONNRESET",
        "ReadError",
    ],
)
def test_ha_server_reported_timeout_or_gateway_error_is_uncertain_not_failed(
    text,
) -> None:
    """The MCP layer flags every error response ``server``; the text decides."""
    result = execute_homeassistant_action(
        _ha_action(_service("lock", "unlock", "lock.front")),
        [_write_error("server", text), _read("locked")],
    )
    assert result.outcome == OUTCOME_UNCERTAIN
    assert "לא ניסיתי שוב" in result[1]


def test_ha_server_reported_timeout_is_reconciled_by_a_verified_readback() -> None:
    result = execute_homeassistant_action(
        _ha_action(_service("lock", "unlock", "lock.front")),
        [_write_error("server", "request timed out"), _read("unlocked")],
    )
    assert result.outcome == OUTCOME_EXECUTED


def test_ha_in_band_failure_report_is_failed_even_without_a_readback() -> None:
    """``volume_set`` has no readback: ``success: false`` must not read as done."""
    tool = _Tool(
        "ha_call_write_tool",
        lambda p: ToolResult(
            tool_name="w",
            content=json.dumps(
                {
                    "success": False,
                    "entity_id": "media_player.tv",
                    "error": "volume out of range",
                }
            ),
            success=True,
        ),
    )
    result = execute_homeassistant_action(
        _ha_action(
            _service(
                "media_player",
                "volume_set",
                "media_player.tv",
                data={"volume_level": 0.3},
            )
        ),
        [tool, _read("on")],
    )
    assert result.outcome == OUTCOME_FAILED and "volume out of range" in result[1]


@pytest.mark.parametrize("kind", ["timeout", "transport", ""])
def test_ha_timeout_or_transport_error_with_unchanged_state_is_uncertain(kind) -> None:
    result = execute_homeassistant_action(
        _ha_action(_service("lock", "unlock", "lock.front")),
        [_write_error(kind, "Home Assistant operation timed out"), _read("locked")],
    )
    assert result.outcome == OUTCOME_UNCERTAIN
    assert "לא ניסיתי שוב" in result[1]


def test_ha_timeout_is_reconciled_only_by_a_verified_readback() -> None:
    result = execute_homeassistant_action(
        _ha_action(_service("lock", "unlock", "lock.front")),
        [_write_error("timeout", "timed out"), _read("unlocked")],
    )
    assert result.outcome == OUTCOME_EXECUTED and result[0] is True


def test_ha_timeout_without_a_verifiable_state_is_uncertain() -> None:
    result = execute_homeassistant_action(
        _ha_action(
            _service(
                "media_player",
                "volume_set",
                "media_player.tv",
                data={"volume_level": 0.3},
            )
        ),
        [_write_error("timeout", "timed out"), _read("on")],
    )
    assert result.outcome == OUTCOME_UNCERTAIN


def test_ha_write_exception_after_dispatch_is_uncertain() -> None:
    def boom(_):
        raise ConnectionError("reset")

    result = execute_homeassistant_action(
        _ha_action(_service("lock", "unlock", "lock.front")),
        [_Tool("ha_call_write_tool", boom), _read("locked")],
    )
    assert result.outcome == OUTCOME_UNCERTAIN and "ConnectionError" in result[1]


def test_ha_success_with_mismatched_readback_is_uncertain_not_executed() -> None:
    result = execute_homeassistant_action(
        _ha_action(_service("lock", "unlock", "lock.front")),
        [_write_ok("lock.front", "unlocked"), _read("locked")],
    )
    assert result.outcome == OUTCOME_UNCERTAIN


def test_ha_success_with_verified_readback_is_executed() -> None:
    result = execute_homeassistant_action(
        _ha_action(_service("lock", "unlock", "lock.front")),
        [_write_ok("lock.front", "unlocked"), _read("unlocked")],
    )
    assert result.outcome == OUTCOME_EXECUTED and result[0] is True


def test_ha_success_for_the_wrong_entity_is_uncertain() -> None:
    result = execute_homeassistant_action(
        _ha_action(_service("lock", "unlock", "lock.front")),
        [_write_ok("lock.back", "unlocked"), _read("unlocked")],
    )
    assert result.outcome == OUTCOME_UNCERTAIN


def test_ha_entity_less_configuration_success_is_executed() -> None:
    action = _ha_action({"config": {"alias": "night"}}, name="ha_config_set_automation")
    result = execute_homeassistant_action(
        action,
        [
            _Tool(
                "ha_call_write_tool",
                lambda p: ToolResult(
                    tool_name="w", content='{"ok": true}', success=True
                ),
            )
        ],
    )
    assert result.outcome == OUTCOME_EXECUTED


def test_ha_entity_less_tool_in_band_failure_is_failed_not_executed() -> None:
    action = _ha_action({"config": {"alias": "night"}}, name="ha_config_set_automation")
    tool = _Tool(
        "ha_call_write_tool",
        lambda p: ToolResult(
            tool_name="w",
            content=json.dumps({"success": False, "error": "invalid automation"}),
            success=True,
        ),
    )
    result = execute_homeassistant_action(action, [tool])
    assert result.outcome == OUTCOME_FAILED and "invalid automation" in result[1]


def _moving_lock_read(states):
    """A read proxy whose state changes on every call (a lock that is moving)."""
    remaining = list(states)

    def handler(p):
        state = remaining.pop(0) if len(remaining) > 1 else remaining[0]
        return ToolResult(
            tool_name="ha_call_read_tool",
            content=json.dumps(
                {"data": {"entity_id": p["arguments"]["entity_id"], "state": state}}
            ),
            success=True,
        )

    return _Tool("ha_call_read_tool", handler)


def test_ha_readback_waits_through_a_transitional_state(monkeypatch) -> None:
    """A lock still 'unlocking' right after the write is polled, not given up on."""
    import openjarvis.smart_home.policy as policy

    monkeypatch.setattr(policy, "_READBACK_DEADLINE_SECONDS", 2.0)
    result = execute_homeassistant_action(
        _ha_action(_service("lock", "unlock", "lock.front")),
        [
            _write_ok("lock.front", "unlocking"),
            _moving_lock_read(["unlocking", "unlocking", "unlocked"]),
        ],
    )
    assert result.outcome == OUTCOME_EXECUTED


def test_ha_lock_stuck_in_transition_stays_uncertain(monkeypatch) -> None:
    import openjarvis.smart_home.policy as policy

    monkeypatch.setattr(policy, "_READBACK_DEADLINE_SECONDS", 0.3)
    result = execute_homeassistant_action(
        _ha_action(_service("lock", "unlock", "lock.front")),
        [_write_ok("lock.front", "unlocking"), _moving_lock_read(["unlocking"])],
    )
    assert result.outcome == OUTCOME_UNCERTAIN


def test_ha_write_answer_with_a_final_wrong_state_is_still_uncertain() -> None:
    result = execute_homeassistant_action(
        _ha_action(_service("lock", "unlock", "lock.front")),
        [_write_ok("lock.front", "locked"), _moving_lock_read(["locked"])],
    )
    assert result.outcome == OUTCOME_UNCERTAIN


def test_ha_uncertain_execution_is_never_retried_end_to_end(store) -> None:
    action = store.queue_action(
        action_type="homeassistant_ha_call_write_tool",
        description="unlock",
        payload={
            "tool_name": "ha_call_write_tool",
            "tool_arguments": {
                "name": "ha_call_service",
                "arguments": _service("lock", "unlock", "lock.front"),
            },
        },
        permission_key="k",
        tier=TIER_HIGH,
        requester_id=OWNER,
        chat_id="chat-a",
    )
    assert store.present_action(
        action.id,
        requester_id=OWNER,
        chat_id="chat-a",
    )
    assert parse_approval_response(
        f"yes {action.id}",
        store,
        OWNER,
        presented_action_ids={action.id},
        chat_id="chat-a",
    )
    write = _write_error("timeout", "timed out")
    tools = [write, _read("locked")]

    def executor(a):
        return execute_homeassistant_action(a, tools)

    first = execute_approved_action(
        store, action.id, requester_id=OWNER, executor=executor
    )
    second = execute_approved_action(
        store, action.id, requester_id=OWNER, executor=executor
    )

    assert first.outcome == OUTCOME_UNCERTAIN
    assert second.outcome == OUTCOME_NOT_CLAIMED
    assert len(write.calls) == 1
    assert _status(store, action) == STATUS_UNCERTAIN


def test_late_result_after_an_abandoned_lease_keeps_the_conservative_state(
    store,
) -> None:
    action = _approved(store)
    assert store.claim_for_execution(action.id, requester_id=OWNER)
    _age_lease(store, action, 3600)
    store.recover_interrupted()

    recorded = store.finish_execution(
        action.id, requester_id=OWNER, outcome=OUTCOME_EXECUTED, detail="done"
    )

    assert recorded is False
    assert _status(store, action) == STATUS_UNCERTAIN
    events = [e["event"] for e in store.list_audit(action.id)]
    assert "late_outcome_ignored" in events


def test_late_success_report_is_uncertain_when_recording_is_rejected(store) -> None:
    action = _approved(store)

    def late_success(_claimed) -> ExecutionResult:
        old = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        store._conn.execute(
            "UPDATE pending_actions SET decision_at = ? WHERE id = ?",
            (old, action.id),
        )
        store._conn.commit()
        assert len(store.recover_interrupted()) == 1
        return executed("executor reported success")

    report = execute_approved_action(
        store,
        action.id,
        requester_id=OWNER,
        executor=late_success,
    )

    assert report.claimed
    assert report.recorded is True
    assert report.outcome == OUTCOME_UNCERTAIN
    assert report.success is False
    assert _status(store, action) == STATUS_UNCERTAIN


def test_finish_rejects_a_stale_lease_and_settles_uncertain(store) -> None:
    action = _approved(store)
    assert store.claim_for_execution(action.id, requester_id=OWNER)
    _age_lease(store, action, 3600)

    recorded = store.finish_execution(
        action.id,
        requester_id=OWNER,
        outcome=OUTCOME_EXECUTED,
        detail="late success",
    )

    assert recorded is False
    assert _status(store, action) == STATUS_UNCERTAIN
    assert store.claim_for_execution(action.id, requester_id=OWNER) is False
    assert "execution_uncertain" in [
        event["event"] for event in store.list_audit(action.id)
    ]


def test_payload_tamper_at_settlement_settles_uncertain(store) -> None:
    action = _approved(store)
    assert store.claim_for_execution(action.id, requester_id=OWNER)
    store._conn.execute(
        "UPDATE pending_actions SET payload = ? WHERE id = ?",
        (json.dumps({"entity_id": "lock.attacker"}), action.id),
    )
    store._conn.commit()

    recorded = store.finish_execution(
        action.id,
        requester_id=OWNER,
        outcome=OUTCOME_EXECUTED,
        detail="tampered success",
    )

    assert recorded is False
    assert _status(store, action) == STATUS_UNCERTAIN
    assert any(
        "payload mismatch at settlement" in event["detail"]
        for event in store.list_audit(action.id)
    )


def test_live_settlement_race_persists_uncertain(store) -> None:
    action = _approved(store)
    assert store.claim_for_execution(action.id, requester_id=OWNER)

    class RejectedCursor:
        rowcount = 0

    class RejectFinalSettlementUpdate:
        def __init__(self, connection):
            self.connection = connection

        def execute(self, sql, parameters=()):
            if "decision_at IS NOT NULL AND decision_at > ?" in " ".join(sql.split()):
                return RejectedCursor()
            return self.connection.execute(sql, parameters)

        def commit(self):
            return self.connection.commit()

        def __getattr__(self, name):
            return getattr(self.connection, name)

    store._conn = RejectFinalSettlementUpdate(store._conn)
    recorded = store.finish_execution(
        action.id,
        requester_id=OWNER,
        outcome=OUTCOME_EXECUTED,
        detail="live race",
    )

    assert recorded is False
    assert _status(store, action) == STATUS_UNCERTAIN
    assert "execution_uncertain" in [
        event["event"] for event in store.list_audit(action.id)
    ]


@pytest.mark.parametrize(
    ("executor_result",),
    [
        (RuntimeError("late transport exception"),),
        (failed("late target failure"),),
        (not_executed("late proven no dispatch"),),
    ],
)
def test_false_or_late_result_is_uncertain_when_finish_is_rejected(
    store,
    monkeypatch,
    executor_result,
) -> None:
    action = _approved(store)

    monkeypatch.setattr(store, "finish_execution", lambda *args, **kwargs: False)
    executor = _Counter(executor_result)
    report = execute_approved_action(
        store,
        action.id,
        requester_id=OWNER,
        executor=executor,
    )

    assert report.claimed
    assert report.recorded is True
    assert report.outcome == OUTCOME_UNCERTAIN
    assert report.success is False
    assert _status(store, action) == STATUS_UNCERTAIN
    assert "execution_uncertain" in [
        event["event"] for event in store.list_audit(action.id)
    ]


def test_finish_exception_is_uncertain_in_approval_execution(
    store,
    monkeypatch,
) -> None:
    action = _approved(store)

    def raise_finish(*args, **kwargs):
        raise RuntimeError("database settlement unavailable")

    monkeypatch.setattr(store, "finish_execution", raise_finish)
    report = execute_approved_action(
        store,
        action.id,
        requester_id=OWNER,
        executor=_Counter(executed("ok")),
    )

    assert report.claimed
    assert report.recorded is True
    assert report.outcome == OUTCOME_UNCERTAIN
    assert report.success is False
    assert _status(store, action) == STATUS_UNCERTAIN
    assert "execution_uncertain" in [
        event["event"] for event in store.list_audit(action.id)
    ]
