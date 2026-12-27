"""API-key and host configuration for OpenAI-compatible engines."""

from __future__ import annotations

import httpx
import pytest
import respx

from openjarvis.core.types import Message, Role
from openjarvis.engine.openai_compat_engines import (
    FreeLLMAPIEngine,
    OpenAICompatEngine,
    VLLMEngine,
    normalize_openai_base_url,
)

_CHAT_RESPONSE = {
    "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
    "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
    "model": "m",
}


class TestAuthorizationHeader:
    def test_bearer_header_sent_when_api_key_set(self) -> None:
        engine = OpenAICompatEngine(host="http://testhost:9000", api_key="sk-test")
        with respx.mock:
            route = respx.post("http://testhost:9000/v1/chat/completions").mock(
                return_value=httpx.Response(200, json=_CHAT_RESPONSE)
            )
            engine.generate([Message(role=Role.USER, content="hi")], model="m")
        assert route.calls.last.request.headers["Authorization"] == "Bearer sk-test"

    def test_no_authorization_header_without_api_key(self) -> None:
        engine = OpenAICompatEngine(host="http://testhost:9000")
        with respx.mock:
            route = respx.post("http://testhost:9000/v1/chat/completions").mock(
                return_value=httpx.Response(200, json=_CHAT_RESPONSE)
            )
            engine.generate([Message(role=Role.USER, content="hi")], model="m")
        assert "authorization" not in route.calls.last.request.headers

    def test_health_check_sends_bearer_header(self) -> None:
        engine = OpenAICompatEngine(host="http://testhost:9000", api_key="sk-test")
        with respx.mock:
            route = respx.get("http://testhost:9000/v1/models").mock(
                return_value=httpx.Response(200, json={"data": []})
            )
            assert engine.health() is True
        assert route.calls.last.request.headers["Authorization"] == "Bearer sk-test"

    def test_env_var_fallback_sanitizes_hyphen(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("OPENAI_COMPAT_API_KEY", "sk-env")
        engine = OpenAICompatEngine(host="http://testhost:9000")
        with respx.mock:
            route = respx.get("http://testhost:9000/v1/models").mock(
                return_value=httpx.Response(200, json={"data": []})
            )
            engine.health()
        assert route.calls.last.request.headers["Authorization"] == "Bearer sk-env"

    def test_vllm_env_var_fallback(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("VLLM_API_KEY", "sk-vllm")
        engine = VLLMEngine(host="http://testhost:8000")
        with respx.mock:
            route = respx.get("http://testhost:8000/v1/models").mock(
                return_value=httpx.Response(200, json={"data": []})
            )
            engine.health()
        assert route.calls.last.request.headers["Authorization"] == "Bearer sk-vllm"

    def test_explicit_api_key_beats_env_var(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("OPENAI_COMPAT_API_KEY", "sk-env")
        engine = OpenAICompatEngine(host="http://testhost:9000", api_key="sk-explicit")
        assert engine._api_key == "sk-explicit"


class TestFreeLLMAPIEngine:
    def test_registered_with_local_gateway_default(self) -> None:
        engine = FreeLLMAPIEngine()
        assert engine.engine_id == "freellmapi"
        assert engine._host == "http://127.0.0.1:3001"

    def test_reads_gateway_host_and_unified_key_from_environment(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("FREELLMAPI_HOST", "http://localhost:3001")
        monkeypatch.setenv("FREELLMAPI_API_KEY", "freellmapi-test-key")
        engine = FreeLLMAPIEngine()
        assert engine._host == "http://localhost:3001"
        assert engine._api_key == "freellmapi-test-key"

    def test_sends_unified_key_to_chat_completions(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("FREELLMAPI_API_KEY", "freellmapi-test-key")
        engine = FreeLLMAPIEngine(host="http://gateway.test:3001")
        with respx.mock:
            route = respx.post(
                "http://gateway.test:3001/v1/chat/completions"
            ).mock(return_value=httpx.Response(200, json=_CHAT_RESPONSE))
            result = engine.generate(
                [Message(role=Role.USER, content="hi")], model="auto"
            )
        assert result["content"] == "ok"
        assert route.calls.last.request.headers["Authorization"] == (
            "Bearer freellmapi-test-key"
        )


class TestNormalizeOpenAIBaseUrl:
    @pytest.mark.parametrize(
        ("url", "expected"),
        [
            ("http://h:8000", "http://h:8000"),
            ("http://h:8000/", "http://h:8000"),
            ("http://h:8000/v1", "http://h:8000"),
            ("http://h:8000/v1/", "http://h:8000"),
            ("http://h:8000/gateway/v1", "http://h:8000/gateway"),
            ("http://h:8000/v1x", "http://h:8000/v1x"),
            ("http://h:8000/v2", "http://h:8000/v2"),
        ],
    )
    def test_normalization(self, url: str, expected: str) -> None:
        assert normalize_openai_base_url(url) == expected

    def test_engine_requests_have_single_v1_prefix(self) -> None:
        host = normalize_openai_base_url("http://testhost:9000/v1")
        engine = OpenAICompatEngine(host=host)
        with respx.mock:
            route = respx.get("http://testhost:9000/v1/models").mock(
                return_value=httpx.Response(200, json={"data": []})
            )
            assert engine.health() is True
        assert route.calls.last.request.url.path == "/v1/models"
