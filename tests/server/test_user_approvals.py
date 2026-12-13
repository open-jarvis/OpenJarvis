"""Web chat approvals: the agent waits for the bell, and no answer means no."""

from __future__ import annotations

import threading
import time

import pytest

from openjarvis.server.user_approvals import UserApprovalBroker

pytest.importorskip("fastapi")


def _ask_in_background(broker):
    answers = []
    thread = threading.Thread(target=lambda: answers.append(broker.ask("Delete X?")))
    thread.start()
    deadline = time.monotonic() + 5
    while not broker.pending() and time.monotonic() < deadline:
        time.sleep(0.01)
    return thread, answers


@pytest.mark.parametrize("verb,expected", [("approve", True), ("deny", False)])
def test_bell_answers_the_waiting_agent(tmp_path, monkeypatch, verb, expected):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from openjarvis.server import approval_routes
    from openjarvis.tools.approval_store import ApprovalStore

    broker = UserApprovalBroker(timeout=10)
    store = ApprovalStore(str(tmp_path / "a.db"))
    monkeypatch.setattr(approval_routes, "broker", broker)
    monkeypatch.setattr(approval_routes, "_store", store)
    app = FastAPI()
    app.include_router(approval_routes.router)
    client = TestClient(app)

    thread, answers = _ask_in_background(broker)
    (action,) = client.get("/v1/approvals/pending").json()["actions"]
    assert action["description"] == "Delete X?"
    url = f"/v1/approvals/{action['id']}/{verb}"
    assert client.post(url).status_code == 200
    thread.join(5)
    assert answers == [expected]
    assert client.post(url).status_code == 404
    store.close()


def test_no_answer_is_a_no_and_a_late_yes_is_ignored():
    broker = UserApprovalBroker(timeout=0.2)
    thread, answers = _ask_in_background(broker)
    question_id = broker.pending()[0]["id"]
    thread.join(5)
    assert answers == [False]
    assert broker.pending() == []
    assert broker.decide(question_id, True) is False
