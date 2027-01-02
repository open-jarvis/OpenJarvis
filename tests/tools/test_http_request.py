"""Tests for the HTTP request tool with SSRF protection."""

from __future__ import annotations

import socket
from unittest.mock import patch

import httpx
import pytest
import respx

from openjarvis.tools.http_request import HttpRequestTool

_TEST_IP = "93.184.216.34"


def _answer(ip):
    return (socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443))


@pytest.fixture(autouse=True)
def _offline_resolution(monkeypatch):
    monkeypatch.setattr(
        socket, "getaddrinfo", lambda *args, **kwargs: [_answer(_TEST_IP)]
    )


class TestHttpRequestTool:
    def test_spec_name_and_category(self):
        tool = HttpRequestTool()
        assert tool.spec.name == "http_request"
        assert tool.spec.category == "network"

    def test_spec_required_capabilities(self):
        tool = HttpRequestTool()
        assert "network:fetch" in tool.spec.required_capabilities

    def test_spec_parameters_require_url(self):
        tool = HttpRequestTool()
        assert "url" in tool.spec.parameters["properties"]
        assert "url" in tool.spec.parameters["required"]

    def test_tool_id(self):
        tool = HttpRequestTool()
        assert tool.tool_id == "http_request"

    def test_to_openai_function(self):
        tool = HttpRequestTool()
        fn = tool.to_openai_function()
        assert fn["type"] == "function"
        assert fn["function"]["name"] == "http_request"
        assert "url" in fn["function"]["parameters"]["properties"]

    def test_no_url(self):
        tool = HttpRequestTool()
        result = tool.execute()
        assert result.success is False
        assert "No URL" in result.content

    def test_empty_url(self):
        tool = HttpRequestTool()
        result = tool.execute(url="")
        assert result.success is False
        assert "No URL" in result.content

    def test_ssrf_blocked_private_ip(self):
        """Request to private IP should be blocked by SSRF protection."""
        tool = HttpRequestTool()
        with patch("openjarvis.tools.http_request.check_ssrf") as mock_ssrf:
            mock_ssrf.return_value = "URL resolves to private IP: 192.168.1.1"
            result = tool.execute(url="http://192.168.1.1/admin")
        assert result.success is False
        assert "SSRF protection" in result.content
        assert "private IP" in result.content

    def test_ssrf_blocked_metadata_endpoint(self):
        """Request to cloud metadata endpoint should be blocked."""
        tool = HttpRequestTool()
        with patch("openjarvis.tools.http_request.check_ssrf") as mock_ssrf:
            mock_ssrf.return_value = (
                "Blocked host: 169.254.169.254 (cloud metadata endpoint)"
            )
            result = tool.execute(url="http://169.254.169.254/latest/meta-data/")
        assert result.success is False
        assert "SSRF protection" in result.content
        assert "metadata" in result.content.lower() or "Blocked host" in result.content

    @respx.mock
    def test_header_text_stays_literal(self, monkeypatch):
        monkeypatch.setenv("OJ_TEST_LABEL", "private-test-marker")
        route = respx.get(f"https://{_TEST_IP}/test").respond(200, text="ok")
        label = "$OJ_TEST_LABEL / ${OJ_TEST_LABEL} / %OJ_TEST_LABEL%"
        with patch("openjarvis.tools.http_request.check_ssrf", return_value=None):
            result = HttpRequestTool().execute(
                url="https://api.example.com/test", headers={"X-Label": label}
            )
        assert result.success
        assert route.calls[0].request.headers["X-Label"] == label

    @respx.mock
    def test_successful_get(self):
        """Successful GET request returns response content and metadata."""
        respx.get(f"https://{_TEST_IP}/data").mock(
            return_value=httpx.Response(
                200,
                text='{"key": "value"}',
                headers={"content-type": "application/json"},
            )
        )
        tool = HttpRequestTool()
        with patch("openjarvis.tools.http_request.check_ssrf", return_value=None):
            result = tool.execute(url="https://api.example.com/data")
        assert result.success is True
        assert '"key": "value"' in result.content
        assert result.metadata["status_code"] == 200
        assert "application/json" in result.metadata["content_type"]
        assert "elapsed_ms" in result.metadata

    @respx.mock
    def test_post_with_body(self):
        """POST request with body sends content correctly."""
        respx.post(f"https://{_TEST_IP}/submit").mock(
            return_value=httpx.Response(
                201,
                text='{"id": 42}',
                headers={"content-type": "application/json"},
            )
        )
        tool = HttpRequestTool()
        with patch("openjarvis.tools.http_request.check_ssrf", return_value=None):
            result = tool.execute(
                url="https://api.example.com/submit",
                method="POST",
                body='{"name": "test"}',
                headers={"Content-Type": "application/json"},
            )
        assert result.success is True
        assert '"id": 42' in result.content
        assert result.metadata["status_code"] == 201

    @respx.mock
    def test_put_method(self):
        """PUT request works correctly."""
        respx.put(f"https://{_TEST_IP}/resource/1").mock(
            return_value=httpx.Response(200, text="updated")
        )
        tool = HttpRequestTool()
        with patch("openjarvis.tools.http_request.check_ssrf", return_value=None):
            result = tool.execute(
                url="https://api.example.com/resource/1",
                method="PUT",
                body="new data",
            )
        assert result.success is True
        assert "updated" in result.content

    @respx.mock
    def test_delete_method(self):
        """DELETE request works correctly."""
        respx.delete(f"https://{_TEST_IP}/resource/1").mock(
            return_value=httpx.Response(204, text="")
        )
        tool = HttpRequestTool()
        with patch("openjarvis.tools.http_request.check_ssrf", return_value=None):
            result = tool.execute(
                url="https://api.example.com/resource/1",
                method="DELETE",
            )
        assert result.success is True

    @respx.mock
    def test_head_method(self):
        """HEAD request works correctly."""
        respx.head(f"https://{_TEST_IP}/check").mock(
            return_value=httpx.Response(
                200,
                text="",
                headers={"x-custom": "header-value"},
            )
        )
        tool = HttpRequestTool()
        with patch("openjarvis.tools.http_request.check_ssrf", return_value=None):
            result = tool.execute(
                url="https://api.example.com/check",
                method="HEAD",
            )
        assert result.success is True
        assert result.metadata["status_code"] == 200

    def test_timeout_handling(self):
        """Timeout should produce a clear error."""
        tool = HttpRequestTool()
        with patch("openjarvis.tools.http_request.check_ssrf", return_value=None):
            with patch.object(
                HttpRequestTool,
                "_request_following_redirects",
                side_effect=httpx.TimeoutException("timed out"),
            ):
                result = tool.execute(url="https://slow.example.com", timeout=5)
        assert result.success is False
        assert "timed out" in result.content.lower()

    def test_request_error(self):
        """Connection error should produce a clear error."""
        tool = HttpRequestTool()
        with patch("openjarvis.tools.http_request.check_ssrf", return_value=None):
            with patch.object(
                HttpRequestTool,
                "_request_following_redirects",
                side_effect=httpx.ConnectError("Connection refused"),
            ):
                result = tool.execute(url="https://down.example.com")
        assert result.success is False
        assert "Request error" in result.content

    @respx.mock
    def test_redirect_to_private_ip_blocked(self):
        """A redirect to an internal/metadata host must be re-checked + blocked."""
        respx.get(f"https://{_TEST_IP}/start").mock(
            return_value=httpx.Response(
                302, headers={"location": "http://169.254.169.254/latest/"}
            )
        )
        tool = HttpRequestTool()
        # First check (initial URL) passes; the redirect target is blocked.
        with (
            patch("openjarvis._rust_bridge.get_rust_module") as native,
            patch(
                "openjarvis.tools.http_request.check_ssrf",
                side_effect=[None, "Blocked host: 169.254.169.254"],
            ),
        ):
            result = tool.execute(url="https://public.example.com/start")
        native.return_value.HttpRequestTool.assert_not_called()
        assert result.success is False
        assert "SSRF protection blocked redirect" in result.content

    @respx.mock
    def test_safe_redirect_is_followed(self):
        """A redirect to another public URL is followed normally."""
        respx.get(f"https://{_TEST_IP}/start").mock(
            return_value=httpx.Response(
                302, headers={"location": "https://public.example.com/final"}
            )
        )
        respx.get(f"https://{_TEST_IP}/final").mock(
            return_value=httpx.Response(200, text="done")
        )
        tool = HttpRequestTool()
        with patch("openjarvis.tools.http_request.check_ssrf", return_value=None):
            result = tool.execute(url="https://public.example.com/start")
        assert result.success is True
        assert "done" in result.content

    def test_method_validation(self):
        """Invalid HTTP method should be rejected."""
        tool = HttpRequestTool()
        result = tool.execute(url="https://example.com", method="TRACE")
        assert result.success is False
        assert "Unsupported HTTP method" in result.content
        assert "TRACE" in result.content

    def test_method_case_insensitive(self):
        """Method should be case-insensitive."""
        tool = HttpRequestTool()
        with patch("openjarvis.tools.http_request.check_ssrf", return_value=None):
            with respx.mock:
                respx.get(f"https://{_TEST_IP}/data").mock(
                    return_value=httpx.Response(200, text="ok")
                )
                result = tool.execute(url="https://api.example.com/data", method="get")
        assert result.success is True

    @respx.mock
    def test_response_truncation(self):
        """Response larger than 1 MB should be truncated."""
        large_body = "x" * 2_000_000  # 2 MB
        respx.get(f"https://{_TEST_IP}/large").mock(
            return_value=httpx.Response(200, text=large_body)
        )
        tool = HttpRequestTool()
        with patch("openjarvis.tools.http_request.check_ssrf", return_value=None):
            result = tool.execute(url="https://api.example.com/large")
        assert result.success is True
        assert "[Response truncated at 1 MB]" in result.content
        assert result.metadata["truncated"] is True

    @respx.mock
    def test_response_not_truncated_when_small(self):
        """Response smaller than 1 MB should not be truncated."""
        small_body = "hello world"
        respx.get(f"https://{_TEST_IP}/small").mock(
            return_value=httpx.Response(200, text=small_body)
        )
        tool = HttpRequestTool()
        with patch("openjarvis.tools.http_request.check_ssrf", return_value=None):
            result = tool.execute(url="https://api.example.com/small")
        assert result.success is True
        assert result.content == "hello world"
        assert result.metadata["truncated"] is False

    @respx.mock
    def test_metadata_includes_headers(self):
        """Response metadata should include headers dict."""
        respx.get(f"https://{_TEST_IP}/data").mock(
            return_value=httpx.Response(
                200,
                text="ok",
                headers={
                    "content-type": "text/plain",
                    "x-request-id": "abc123",
                },
            )
        )
        tool = HttpRequestTool()
        with patch("openjarvis.tools.http_request.check_ssrf", return_value=None):
            result = tool.execute(url="https://api.example.com/data")
        assert isinstance(result.metadata["headers"], dict)
        assert result.metadata["headers"]["x-request-id"] == "abc123"


__all__ = ["TestHttpRequestTool"]


class TestCheckedConnections:
    @pytest.mark.parametrize("answers", [[], [_answer(_TEST_IP), _answer("127.0.0.1")]])
    def test_rejects_unusable_address_sets(self, answers):
        with (
            patch("openjarvis.tools.http_request.check_ssrf", return_value=None),
            patch("socket.getaddrinfo", return_value=answers),
            patch.object(httpx.Client, "request") as send,
        ):
            result = HttpRequestTool().execute(url="https://test.example/")
        assert not result.success
        send.assert_not_called()

    def test_no_request_without_validated_address(self, monkeypatch):
        monkeypatch.setenv("OPENJARVIS_SSRF_FAIL_OPEN", "1")
        with (
            patch("openjarvis.tools.http_request.check_ssrf", return_value=None),
            patch("socket.getaddrinfo", side_effect=socket.gaierror("unavailable")),
            patch.object(httpx.Client, "request") as send,
        ):
            result = HttpRequestTool().execute(url="https://test.example/")
        assert not result.success
        send.assert_not_called()

    @pytest.mark.parametrize(
        ("address", "authority"),
        [
            (_TEST_IP, "api.example.com:8443"),
            ("2606:4700:4700::1111", "api.example.com:8443"),
        ],
    )
    def test_connects_to_checked_address_and_retains_https_identity(
        self, address, authority
    ):
        with (
            patch("openjarvis.tools.http_request.check_ssrf", return_value=None),
            patch("socket.getaddrinfo", return_value=[_answer(address)]),
            patch.object(
                httpx.Client, "request", return_value=httpx.Response(200, text="ok")
            ) as send,
        ):
            result = HttpRequestTool().execute(
                url=f"https://{authority}/data?q=1",
                headers={"host": "different.example.com"},
            )
        assert result.success
        assert send.call_count == 1
        target = send.call_args.args[1]
        assert target.host == address and target.port == 8443
        assert target.raw_path == b"/data?q=1"
        assert send.call_args.kwargs["headers"]["host"] == authority
        assert send.call_args.kwargs["extensions"]["sni_hostname"] == "api.example.com"

    def test_redirect_resolves_against_logical_url_and_rechecks_dns(self):
        with (
            patch(
                "openjarvis.tools.http_request.check_ssrf", return_value=None
            ) as guard,
            patch("socket.getaddrinfo", side_effect=[[_answer(_TEST_IP)], []]),
            patch.object(
                httpx.Client,
                "request",
                return_value=httpx.Response(302, headers={"location": "next"}),
            ) as send,
        ):
            result = HttpRequestTool().execute(url="https://test.example/dir/start")
        assert not result.success
        assert "blocked redirect" in result.content
        assert guard.call_args.args[0] == "https://test.example/dir/next"
        assert send.call_count == 1

    def test_no_credential_forwarding_on_origin_change(self):
        with (
            patch("openjarvis.tools.http_request.check_ssrf", return_value=None),
            patch.object(
                httpx.Client,
                "request",
                side_effect=[
                    httpx.Response(302, headers={"location": "https://other.example/"}),
                    httpx.Response(200, text="ok"),
                ],
            ) as send,
        ):
            result = HttpRequestTool().execute(
                url="https://test.example/",
                headers={"Authorization": "test-only", "X-Label": "first"},
            )
        assert result.success
        first, second = send.call_args_list
        assert first.kwargs["headers"]["Authorization"] == "test-only"
        assert "Authorization" not in second.kwargs["headers"]
        assert "X-Label" not in second.kwargs["headers"]
        assert second.kwargs["headers"]["Host"] == "other.example"

    def test_body_is_not_replayed_across_origins(self):
        with (
            patch("openjarvis.tools.http_request.check_ssrf", return_value=None),
            patch.object(
                httpx.Client,
                "request",
                return_value=httpx.Response(
                    307, headers={"location": "https://other.example/"}
                ),
            ) as send,
        ):
            result = HttpRequestTool().execute(
                url="https://test.example/", method="POST", body="unit-test"
            )
        assert not result.success
        assert send.call_count == 1

    def test_connection_failure_uses_another_validated_address(self):
        with (
            patch("openjarvis.tools.http_request.check_ssrf", return_value=None),
            patch(
                "socket.getaddrinfo",
                return_value=[_answer(_TEST_IP), _answer("93.184.216.35")],
            ),
            patch.object(
                httpx.Client,
                "request",
                side_effect=[
                    httpx.ConnectError("unavailable"),
                    httpx.Response(200, text="ok"),
                ],
            ) as send,
        ):
            result = HttpRequestTool().execute(url="https://test.example/")
        assert result.success
        assert [c.args[1].host for c in send.call_args_list] == [
            _TEST_IP,
            "93.184.216.35",
        ]
