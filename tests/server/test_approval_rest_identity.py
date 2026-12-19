"""REST approval identity: no unauthenticated self-approval, fail closed.

Keyless local mode gives every caller the placeholder identity ``rest:local``.
That identity may list and DENY actions, but it must never APPROVE one: an
unauthenticated caller could otherwise create a privileged action (through chat)
and approve it itself. Approving needs a proven API key.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

fastapi = pytest.importorskip("fastapi")

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from openjarvis.server.app import create_app  # noqa: E402
from openjarvis.server.approval_routes import router  # noqa: E402
from openjarvis.tools.approval_execution import executed, uncertain  # noqa: E402
from openjarvis.tools.approval_store import (  # noqa: E402
    STATUS_DENIED,
    STATUS_EXECUTED,
    STATUS_PENDING,
    STATUS_UNCERTAIN,
    TIER_HIGH,
    ApprovalStore,
)

KEY = "oj_sk_test_key_123"
LOOPBACK = {"base_url": "http://127.0.0.1:8000", "client": ("127.0.0.1", 50123)}


@pytest.fixture()
def store(tmp_path):
    store = ApprovalStore(str(tmp_path / "approvals.db"))
    yield store
    store.close()


def _queue(store, requester="rest:local"):
    return store.queue_action(
        action_type="homeassistant_ha_call_write_tool",
        description="unlock the front door",
        payload={"entity_id": "lock.front_door"},
        permission_key="k",
        tier=TIER_HIGH,
        requester_id=requester,
    ).id


def _app(store, *, api_key, executor=None):
    engine = MagicMock()
    engine.engine_id = "mock"
    engine.health.return_value = True
    engine.list_models.return_value = ["test-model"]
    engine.generate.return_value = {"content": "ok"}
    app = create_app(engine, "test-model", api_key=api_key)
    app.state.approval_store = store
    if executor is not None:
        app.state.approval_executor = executor
    return app


def _auth(key=KEY):
    return {"Authorization": f"Bearer {key}"}


class _Executor:
    def __init__(self, result):
        self.result = result
        self.calls = 0

    def __call__(self, action):
        self.calls += 1
        return self.result


# --- keyless local mode ------------------------------------------------------


def test_keyless_caller_cannot_approve_its_own_privileged_action(store) -> None:
    action_id = _queue(store, "rest:local")
    executor = _Executor(executed("unlocked"))
    client = TestClient(_app(store, api_key="", executor=executor))

    listing = client.get("/v1/approvals/pending")
    assert listing.status_code == 200
    assert [a["id"] for a in listing.json()["actions"]] == [action_id]

    response = client.post(f"/v1/approvals/{action_id}/approve")

    assert response.status_code == 403
    assert "API-key" in response.json()["detail"]
    assert executor.calls == 0
    assert store.get_action(action_id).status == STATUS_PENDING


def test_keyless_caller_can_still_deny(store) -> None:
    action_id = _queue(store, "rest:local")
    client = TestClient(_app(store, api_key=""))
    assert client.post(f"/v1/approvals/{action_id}/deny").status_code == 200
    assert store.get_action(action_id).status == STATUS_DENIED


# --- keyed mode --------------------------------------------------------------


def test_missing_and_invalid_keys_are_rejected(store) -> None:
    action_id = _queue(store)
    executor = _Executor(executed("ok"))
    client = TestClient(_app(store, api_key=KEY, executor=executor), **LOOPBACK)

    assert client.post(f"/v1/approvals/{action_id}/approve").status_code == 401
    assert (
        client.post(
            f"/v1/approvals/{action_id}/approve", headers=_auth("wrong-key")
        ).status_code
        == 401
    )
    assert client.get("/v1/approvals/pending").status_code == 401
    assert executor.calls == 0
    assert store.get_action(action_id).status == STATUS_PENDING


def test_authenticated_local_owner_can_approve_once(store) -> None:
    action_id = _queue(store, "rest:local")
    executor = _Executor(executed("unlocked"))
    client = TestClient(_app(store, api_key=KEY, executor=executor), **LOOPBACK)

    first = client.post(f"/v1/approvals/{action_id}/approve", headers=_auth())
    replay = client.post(f"/v1/approvals/{action_id}/approve", headers=_auth())

    assert first.status_code == 200 and first.json()["status"] == "executed"
    assert replay.status_code == 409
    assert executor.calls == 1
    assert store.get_action(action_id).status == STATUS_EXECUTED


def test_shared_key_from_a_non_loopback_caller_cannot_touch_personal_approvals(
    store,
) -> None:
    action_id = _queue(store, "rest:local")
    executor = _Executor(executed("ok"))
    # Default TestClient address is not loopback => shared ``rest:key:*`` principal.
    client = TestClient(_app(store, api_key=KEY, executor=executor))

    for method, path in (
        ("get", "/v1/approvals/pending"),
        ("post", f"/v1/approvals/{action_id}/approve"),
        ("post", f"/v1/approvals/{action_id}/deny"),
    ):
        assert getattr(client, method)(path, headers=_auth()).status_code == 403
    assert executor.calls == 0
    assert store.get_action(action_id).status == STATUS_PENDING


def test_requester_mismatch_is_refused_even_when_authenticated(store) -> None:
    action_id = _queue(store, "telegram:user:alice")
    executor = _Executor(executed("ok"))
    client = TestClient(_app(store, api_key=KEY, executor=executor), **LOOPBACK)

    for action in ("approve", "deny"):
        response = client.post(f"/v1/approvals/{action_id}/{action}", headers=_auth())
        assert response.status_code == 403
    assert client.get("/v1/approvals/pending", headers=_auth()).json()["count"] == 0
    assert executor.calls == 0
    assert store.get_action(action_id).status == STATUS_PENDING


def test_uncertain_rest_execution_is_reported_and_never_retried(store) -> None:
    action_id = _queue(store, "rest:local")
    executor = _Executor(uncertain("timed out; check the device"))
    client = TestClient(_app(store, api_key=KEY, executor=executor), **LOOPBACK)

    first = client.post(f"/v1/approvals/{action_id}/approve", headers=_auth())
    replay = client.post(f"/v1/approvals/{action_id}/approve", headers=_auth())

    assert first.status_code == 502
    assert first.json()["detail"]["status"] == "uncertain"
    assert replay.status_code == 409
    assert executor.calls == 1
    assert store.get_action(action_id).status == STATUS_UNCERTAIN


# --- identity cannot be established -----------------------------------------


def test_missing_identity_fails_closed(store) -> None:
    action_id = _queue(store, "rest:local")
    app = FastAPI()  # router mounted WITHOUT the auth middleware
    app.state.approval_store = store
    app.include_router(router)
    client = TestClient(app)

    assert client.get("/v1/approvals/pending").status_code == 403
    assert client.post(f"/v1/approvals/{action_id}/approve").status_code == 403
    assert client.post(f"/v1/approvals/{action_id}/deny").status_code == 403
    assert store.get_action(action_id).status == STATUS_PENDING
