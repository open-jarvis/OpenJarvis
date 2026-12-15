from fastapi import FastAPI
from fastapi.testclient import TestClient

from openjarvis.server.chat_ui import chat_ui_router
from openjarvis.server.dashboard import dashboard_router


def test_chat_ui_routes_are_available() -> None:
    app = FastAPI()
    app.include_router(chat_ui_router)
    client = TestClient(app)

    root = client.get("/")
    chat = client.get("/chat")

    assert root.status_code == 200
    assert chat.status_code == 200
    assert "Jarvis" in root.text
    assert "/v1/chat/completions" in root.text
    assert "api-key" in root.text
    assert "conversationHistory" in root.text
    assert "innerHTML" not in root.text
    assert "localStorage.getItem('jarvis-api-key')" in root.text


def test_dashboard_uses_local_api_key() -> None:
    app = FastAPI()
    app.include_router(dashboard_router)
    client = TestClient(app)

    response = client.get("/dashboard")

    assert response.status_code == 200
    assert "פתח צ׳אט" in response.text
    assert "localStorage.getItem('jarvis-api-key')" in response.text
    assert "/v1/savings" in response.text
    assert "API key required" in response.text
    assert "Invalid or missing API key" in response.text
    assert "setInterval(refresh, 30000)" in response.text
