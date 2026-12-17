"""Tests for the proactive-agent approval queue API routes."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import pytest

from openjarvis.tools.approval_store import (
    STATUS_APPROVED,
    STATUS_DENIED,
    STATUS_EXECUTED,
    STATUS_EXECUTING,
    STATUS_EXPIRED,
    STATUS_PENDING,
    TIER_HIGH,
    TIER_LOW,
    TIER_MEDIUM,
    ApprovalStore,
)

try:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    HAS_FASTAPI = True
except ImportError:
    HAS_FASTAPI = False

TEST_REQUESTER_ID = "test-user"


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def approval_store(tmp_path):
    """A fresh ApprovalStore backed by a temp DB, injected into the routes module."""
    import openjarvis.server.approval_routes as ar

    store = ApprovalStore(db_path=str(tmp_path / "approvals.db"))
    original = ar._store
    original_executor = ar._executor_fn
    ar._store = store
    ar._executor_fn = None
    yield store
    ar._store = original
    ar._executor_fn = original_executor
    store.close()


@pytest.fixture
def client(approval_store):  # noqa: ARG001 — triggers store injection as a side-effect
    """TestClient with the approval router mounted on a minimal FastAPI app."""
    from openjarvis.server.approval_routes import router

    app = FastAPI()

    @app.middleware("http")
    async def authenticated_requester_middleware(request, call_next):
        request.state.requester_id = request.headers.get(
            "X-OpenJarvis-Requester-ID",
            TEST_REQUESTER_ID,
        )
        return await call_next(request)

    app.include_router(router)
    return TestClient(
        app,
        headers={"X-OpenJarvis-Requester-ID": TEST_REQUESTER_ID},
    )


def _queue(store: ApprovalStore, **kwargs) -> str:
    """Helper — queue an action and return its id."""
    defaults = dict(
        action_type="file_write",
        description="Write a report to ~/Desktop/report.txt",
        payload={"path": "~/Desktop/report.txt", "size_kb": 12},
        permission_key="file_write:path:~/Desktop",
        tier=TIER_MEDIUM,
        requester_id=TEST_REQUESTER_ID,
    )
    defaults.update(kwargs)
    action = store.queue_action(**defaults)
    return action.id


def _expire(store: ApprovalStore, action_id: str) -> None:
    """Force an action's expires_at into the past so list_pending skips it."""
    store._conn.execute(
        "UPDATE pending_actions SET expires_at = ? WHERE id = ?",
        ("2000-01-01T00:00:00+00:00", action_id),
    )
    store._conn.commit()


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


@pytest.mark.skipif(not HAS_FASTAPI, reason="fastapi not installed")
class TestListPendingApprovals:
    def test_empty_queue(self, client):
        resp = client.get("/v1/approvals/pending")
        assert resp.status_code == 200
        body = resp.json()
        assert body["actions"] == []
        assert body["count"] == 0

    def test_returns_queued_items(self, client, approval_store):
        _queue(approval_store)
        resp = client.get("/v1/approvals/pending")
        assert resp.status_code == 200
        body = resp.json()
        assert body["count"] == 1
        assert len(body["actions"]) == 1

    def test_returns_multiple_items(self, client, approval_store):
        _queue(approval_store, action_type="email_send", description="Send digest")
        _queue(approval_store, action_type="file_delete", description="Delete temps")
        resp = client.get("/v1/approvals/pending")
        assert resp.json()["count"] == 2

    def test_response_shape(self, client, approval_store):
        _queue(
            approval_store,
            action_type="sms_send",
            description="Reply to Alice",
            payload={"to": "+15550001234", "body": "On my way"},
            tier=TIER_HIGH,
        )
        resp = client.get("/v1/approvals/pending")
        action = resp.json()["actions"][0]

        required_fields = {
            "id",
            "action_type",
            "description",
            "payload",
            "permission_key",
            "tier",
            "status",
            "created_at",
            "expires_at",
        }
        assert required_fields.issubset(action.keys()), (
            f"Missing fields: {required_fields - action.keys()}"
        )

    def test_payload_is_dict_not_string(self, client, approval_store):
        """The route must deserialize payload — not return the raw JSON string."""
        _queue(approval_store, payload={"key": "value", "nested": {"x": 1}})
        action = client.get("/v1/approvals/pending").json()["actions"][0]
        assert isinstance(action["payload"], dict), (
            f"Expected dict, got {type(action['payload'])}"
        )
        assert action["payload"]["key"] == "value"

    def test_correct_field_values(self, client, approval_store):
        _queue(
            approval_store,
            action_type="calendar_create",
            description="Create meeting event",
            tier=TIER_LOW,
        )
        action = client.get("/v1/approvals/pending").json()["actions"][0]
        assert action["action_type"] == "calendar_create"
        assert action["description"] == "Create meeting event"
        assert action["tier"] == TIER_LOW
        assert action["status"] == STATUS_PENDING

    def test_does_not_return_approved_actions(self, client, approval_store):
        action_id = _queue(approval_store)
        approval_store.update_status(
            action_id,
            STATUS_APPROVED,
            requester_id=TEST_REQUESTER_ID,
        )
        resp = client.get("/v1/approvals/pending")
        assert resp.json()["count"] == 0

    def test_does_not_return_denied_actions(self, client, approval_store):
        action_id = _queue(approval_store)
        approval_store.update_status(
            action_id,
            STATUS_DENIED,
            requester_id=TEST_REQUESTER_ID,
        )
        resp = client.get("/v1/approvals/pending")
        assert resp.json()["count"] == 0

    def test_auto_expires_stale_actions(self, client, approval_store):
        """GET /pending must expire past-TTL items and exclude them."""
        action_id = _queue(approval_store)
        _expire(approval_store, action_id)
        resp = client.get("/v1/approvals/pending")
        assert resp.json()["count"] == 0

    def test_stale_expired_mixes_with_live(self, client, approval_store):
        """Only expired items are excluded; live items still appear."""
        stale_id = _queue(approval_store, description="Stale action")
        _queue(approval_store, description="Live action")
        _expire(approval_store, stale_id)
        resp = client.get("/v1/approvals/pending")
        body = resp.json()
        assert body["count"] == 1
        assert body["actions"][0]["description"] == "Live action"

    def test_timestamps_are_strings(self, client, approval_store):
        _queue(approval_store)
        action = client.get("/v1/approvals/pending").json()["actions"][0]
        assert isinstance(action["created_at"], str)
        assert isinstance(action["expires_at"], str)


@pytest.mark.skipif(not HAS_FASTAPI, reason="fastapi not installed")
class TestApproveAction:
    def test_approve_returns_200(self, client, approval_store):
        action_id = _queue(approval_store)
        resp = client.post(f"/v1/approvals/{action_id}/approve")
        assert resp.status_code == 200

    def test_approve_rejects_wrong_requester(
        self,
        client,
        approval_store,
    ):
        action_id = _queue(approval_store)
        resp = client.post(
            f"/v1/approvals/{action_id}/approve",
            headers={"X-OpenJarvis-Requester-ID": "different-user"},
        )
        assert resp.status_code == 403
        assert approval_store.get_action(action_id).status == STATUS_PENDING

    def test_approve_response_body(self, client, approval_store):
        action_id = _queue(approval_store)
        body = client.post(f"/v1/approvals/{action_id}/approve").json()
        assert body["status"] == "approved"
        assert body["id"] == action_id

    def test_approve_updates_db_status(self, client, approval_store):
        action_id = _queue(approval_store)
        client.post(f"/v1/approvals/{action_id}/approve")
        action = approval_store.get_action(action_id)
        assert action is not None
        assert action.status == STATUS_APPROVED

    def test_approve_removes_from_pending_list(self, client, approval_store):
        action_id = _queue(approval_store)
        client.post(f"/v1/approvals/{action_id}/approve")
        resp = client.get("/v1/approvals/pending")
        ids = [a["id"] for a in resp.json()["actions"]]
        assert action_id not in ids

    def test_approve_nonexistent_returns_404(self, client):
        resp = client.post("/v1/approvals/doesnotexist/approve")
        assert resp.status_code == 404

    def test_approve_only_removes_target(self, client, approval_store):
        """Approving one action must leave others untouched."""
        id_a = _queue(approval_store, description="Action A")
        id_b = _queue(approval_store, description="Action B")
        client.post(f"/v1/approvals/{id_a}/approve")
        resp = client.get("/v1/approvals/pending")
        body = resp.json()
        assert body["count"] == 1
        assert body["actions"][0]["id"] == id_b

    def test_approve_replay_returns_conflict(self, client, approval_store):
        action_id = _queue(approval_store)
        first = client.post(f"/v1/approvals/{action_id}/approve")
        replay = client.post(f"/v1/approvals/{action_id}/approve")
        assert first.status_code == 200
        assert replay.status_code == 409

    def test_approve_expired_returns_conflict(self, client, approval_store):
        action_id = _queue(approval_store)
        _expire(approval_store, action_id)
        resp = client.post(f"/v1/approvals/{action_id}/approve")
        assert resp.status_code == 409

    def test_claim_for_execution_is_atomic(self, approval_store):
        action_id = _queue(approval_store)
        assert (
            approval_store.claim_action(
                action_id, STATUS_APPROVED, requester_id=TEST_REQUESTER_ID
            )
            is True
        )
        assert (
            approval_store.claim_for_execution(
                action_id, requester_id=TEST_REQUESTER_ID
            )
            is True
        )
        assert (
            approval_store.claim_for_execution(
                action_id, requester_id=TEST_REQUESTER_ID
            )
            is False
        )

    def test_failed_execution_can_be_retried(self, approval_store):
        action_id = _queue(approval_store)
        assert (
            approval_store.claim_action(
                action_id, STATUS_APPROVED, requester_id=TEST_REQUESTER_ID
            )
            is True
        )
        assert (
            approval_store.claim_for_execution(
                action_id, requester_id=TEST_REQUESTER_ID
            )
            is True
        )

        approval_store.fail_execution(
            action_id,
            requester_id=TEST_REQUESTER_ID,
        )

        assert approval_store.get_action(action_id).status == STATUS_PENDING
        assert (
            approval_store.claim_action(
                action_id, STATUS_APPROVED, requester_id=TEST_REQUESTER_ID
            )
            is True
        )
        assert (
            approval_store.claim_for_execution(
                action_id, requester_id=TEST_REQUESTER_ID
            )
            is True
        )

    def test_expired_execution_fails_and_returns_success(self, approval_store):
        action_id = _queue(approval_store)
        assert (
            approval_store.claim_action(
                action_id,
                STATUS_APPROVED,
                requester_id=TEST_REQUESTER_ID,
            )
            is True
        )
        assert (
            approval_store.claim_for_execution(
                action_id,
                requester_id=TEST_REQUESTER_ID,
            )
            is True
        )
        now = datetime.now(timezone.utc) - timedelta(hours=1)
        with approval_store._lock:
            approval_store._conn.execute(
                "UPDATE pending_actions SET expires_at = ? WHERE id = ?",
                (now.isoformat(), action_id),
            )
            approval_store._conn.commit()

        assert (
            approval_store.fail_execution(
                action_id,
                requester_id=TEST_REQUESTER_ID,
            )
            is True
        )
        assert approval_store.get_action(action_id).status == STATUS_EXPIRED

    def test_completed_execution_is_not_expired_by_ttl(self, approval_store):
        action_id = _queue(approval_store)
        assert (
            approval_store.claim_action(
                action_id, STATUS_APPROVED, requester_id=TEST_REQUESTER_ID
            )
            is True
        )
        assert (
            approval_store.claim_for_execution(
                action_id, requester_id=TEST_REQUESTER_ID
            )
            is True
        )
        _expire(approval_store, action_id)
        assert (
            approval_store.complete_execution(
                action_id,
                requester_id=TEST_REQUESTER_ID,
            )
            is True
        )
        assert approval_store.get_action(action_id).status == STATUS_EXECUTED

    def test_notification_metadata_does_not_revert_status(self, approval_store):
        action_id = _queue(approval_store)
        assert (
            approval_store.claim_action(
                action_id, STATUS_APPROVED, requester_id=TEST_REQUESTER_ID
            )
            is True
        )
        approval_store.mark_notification_sent(
            action_id,
            True,
            requester_id=TEST_REQUESTER_ID,
        )
        action = approval_store.get_action(action_id)
        assert action is not None
        assert action.status == STATUS_APPROVED
        assert action.notification_sent is True

    def test_expire_stale_approved_and_executing(self, approval_store):
        approved_id = _queue(approval_store)
        executing_id = _queue(approval_store)
        assert (
            approval_store.claim_action(
                approved_id, STATUS_APPROVED, requester_id=TEST_REQUESTER_ID
            )
            is True
        )
        assert (
            approval_store.claim_action(
                executing_id, STATUS_APPROVED, requester_id=TEST_REQUESTER_ID
            )
            is True
        )
        assert (
            approval_store.claim_for_execution(
                executing_id, requester_id=TEST_REQUESTER_ID
            )
            is True
        )
        _expire(approval_store, approved_id)
        _expire(approval_store, executing_id)
        assert approval_store.expire_stale() >= 1
        assert approval_store.get_action(approved_id).status == STATUS_EXPIRED
        assert approval_store.get_action(executing_id).status == STATUS_EXECUTING


@pytest.mark.skipif(not HAS_FASTAPI, reason="fastapi not installed")
class TestDenyAction:
    def test_deny_returns_200(self, client, approval_store):
        action_id = _queue(approval_store)
        resp = client.post(f"/v1/approvals/{action_id}/deny")
        assert resp.status_code == 200

    def test_deny_response_body(self, client, approval_store):
        action_id = _queue(approval_store)
        body = client.post(f"/v1/approvals/{action_id}/deny").json()
        assert body["status"] == "denied"
        assert body["id"] == action_id

    def test_deny_updates_db_status(self, client, approval_store):
        action_id = _queue(approval_store)
        client.post(f"/v1/approvals/{action_id}/deny")
        action = approval_store.get_action(action_id)
        assert action is not None
        assert action.status == STATUS_DENIED

    def test_deny_removes_from_pending_list(self, client, approval_store):
        action_id = _queue(approval_store)
        client.post(f"/v1/approvals/{action_id}/deny")
        resp = client.get("/v1/approvals/pending")
        ids = [a["id"] for a in resp.json()["actions"]]
        assert action_id not in ids

    def test_deny_nonexistent_returns_404(self, client):
        resp = client.post("/v1/approvals/doesnotexist/deny")
        assert resp.status_code == 404

    def test_deny_replay_returns_conflict(self, client, approval_store):
        action_id = _queue(approval_store)
        first = client.post(f"/v1/approvals/{action_id}/deny")
        replay = client.post(f"/v1/approvals/{action_id}/deny")
        assert first.status_code == 200
        assert replay.status_code == 409

    def test_deny_expired_returns_conflict(self, client, approval_store):
        action_id = _queue(approval_store)
        _expire(approval_store, action_id)
        resp = client.post(f"/v1/approvals/{action_id}/deny")
        assert resp.status_code == 409

    def test_deny_only_removes_target(self, client, approval_store):
        id_a = _queue(approval_store, description="Action A")
        id_b = _queue(approval_store, description="Action B")
        client.post(f"/v1/approvals/{id_a}/deny")
        resp = client.get("/v1/approvals/pending")
        body = resp.json()
        assert body["count"] == 1
        assert body["actions"][0]["id"] == id_b


@pytest.mark.skipif(not HAS_FASTAPI, reason="fastapi not installed")
class TestApprovalStoreIntegration:
    """End-to-end scenarios: queue → inspect → decide."""

    def test_full_approve_flow(self, client, approval_store):
        """Queue an action, verify it appears, approve it, verify it's gone."""
        action_id = _queue(
            approval_store,
            action_type="email_delete",
            description="Delete promotional email from newsletters@company.com",
            payload={"message_id": "abc123", "subject": "Weekly promo"},
            tier=TIER_HIGH,
        )

        # Should appear in pending
        pending = client.get("/v1/approvals/pending").json()
        assert pending["count"] == 1
        assert pending["actions"][0]["id"] == action_id

        # Approve it
        resp = client.post(f"/v1/approvals/{action_id}/approve")
        assert resp.status_code == 200

        # Should be gone from pending
        assert client.get("/v1/approvals/pending").json()["count"] == 0

    def test_permission_memory_is_requester_scoped(
        self,
        approval_store,
    ):
        approval_store.set_permission(
            "file_write:path:/tmp",
            "always_approve",
            approved=True,
            requester_id="telegram:user:111",
        )

        assert (
            approval_store.get_permission(
                "file_write:path:/tmp",
                requester_id="telegram:user:111",
            ).decision
            == "always_approve"
        )
        assert (
            approval_store.get_permission(
                "file_write:path:/tmp",
                requester_id="telegram:user:222",
            )
            is None
        )

    def test_database_permissions_are_owner_only(self, tmp_path):
        import os
        import stat

        db_path = tmp_path / "secure-approvals.db"
        store = ApprovalStore(str(db_path))
        store.close()

        mode = stat.S_IMODE(os.stat(db_path).st_mode)
        assert mode & 0o077 == 0


@pytest.mark.skipif(not HAS_FASTAPI, reason="fastapi not installed")
class TestProductionRequesterIdentity:
    def test_valid_api_key_cannot_access_personal_approval(
        self,
        approval_store,
    ):
        from openjarvis.server.app import create_app

        api_key = "oj_sk_test123"
        requester_id = "telegram:user:alice"
        _queue(approval_store, requester_id=requester_id)

        engine = MagicMock()
        engine.engine_id = "mock"
        engine.health.return_value = True
        engine.list_models.return_value = ["test-model"]
        engine.generate.return_value = {
            "content": "ok",
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        }

        app = create_app(engine, "test-model", api_key=api_key)
        app.state.approval_store = approval_store
        client = TestClient(app)

        missing = client.get("/v1/approvals/pending")
        assert missing.status_code == 401

        response = client.get(
            "/v1/approvals/pending",
            headers={"Authorization": f"Bearer {api_key}"},
        )
        assert response.status_code == 403

    def test_keyless_local_mode_uses_local_requester(
        self,
        approval_store,
    ):
        from openjarvis.server.app import create_app

        action_id = _queue(
            approval_store,
            requester_id="rest:local",
        )
        engine = MagicMock()
        engine.engine_id = "mock"
        engine.health.return_value = True
        engine.list_models.return_value = ["test-model"]
        engine.generate.return_value = {"content": "ok"}

        app = create_app(engine, "test-model", api_key="")
        app.state.approval_store = approval_store
        client = TestClient(app)

        response = client.get("/v1/approvals/pending")
        assert response.status_code == 200
        assert [action["id"] for action in response.json()["actions"]] == [action_id]

        # Listing only; it must not falsely claim or execute the action.
        assert approval_store.get_action(action_id).status == STATUS_PENDING

    def test_full_deny_flow(self, client, approval_store):
        action_id = _queue(
            approval_store,
            action_type="file_delete",
            description="Delete ~/Documents/report.pdf",
            tier=TIER_HIGH,
        )

        assert client.get("/v1/approvals/pending").json()["count"] == 1

        resp = client.post(f"/v1/approvals/{action_id}/deny")
        assert resp.status_code == 200

        assert client.get("/v1/approvals/pending").json()["count"] == 0
        assert approval_store.get_action(action_id).status == STATUS_DENIED

    def test_mixed_queue_approve_one_deny_one(self, client, approval_store):
        id_a = _queue(approval_store, description="Send email")
        id_b = _queue(approval_store, description="Delete file")
        id_c = _queue(approval_store, description="Create calendar event")

        assert client.get("/v1/approvals/pending").json()["count"] == 3

        client.post(f"/v1/approvals/{id_a}/approve")
        client.post(f"/v1/approvals/{id_b}/deny")

        pending = client.get("/v1/approvals/pending").json()
        assert pending["count"] == 1
        assert pending["actions"][0]["id"] == id_c

        assert approval_store.get_action(id_a).status == STATUS_APPROVED
        assert approval_store.get_action(id_b).status == STATUS_DENIED
        assert approval_store.get_action(id_c).status == STATUS_PENDING

    def test_empty_payload_handled(self, client, approval_store):
        """Actions with empty payloads should serialize cleanly."""
        _queue(approval_store, payload={})
        action = client.get("/v1/approvals/pending").json()["actions"][0]
        assert isinstance(action["payload"], dict)
        assert action["payload"] == {}

    def test_nested_payload_preserved(self, client, approval_store):
        payload = {
            "email": {"to": "user@example.com", "subject": "Hello"},
            "metadata": {"priority": 1, "tags": ["newsletter", "promo"]},
        }
        _queue(approval_store, payload=payload)
        action = client.get("/v1/approvals/pending").json()["actions"][0]
        assert action["payload"]["email"]["to"] == "user@example.com"
        assert action["payload"]["metadata"]["tags"] == ["newsletter", "promo"]

    def test_all_tiers_accepted(self, client, approval_store):
        for tier in ["trivial", "low", "medium", "high"]:
            _queue(approval_store, tier=tier, description=f"{tier} action")
        resp = client.get("/v1/approvals/pending")
        tiers = {a["tier"] for a in resp.json()["actions"]}
        assert tiers == {"trivial", "low", "medium", "high"}
