"""End-to-end: a revealed coffre secret must not reach an egress tool."""

from __future__ import annotations

from openjarvis.core.types import ToolCall, ToolResult
from openjarvis.security.taint import TaintLabel, auto_detect_taint
from openjarvis.tools._stubs import BaseTool, ToolExecutor, ToolSpec


class _Tool(BaseTool):
    def __init__(self, name, result):
        self._name = name
        self._result = result

    @property
    def spec(self):
        return ToolSpec(name=self._name, description=self._name, parameters={"type": "object"})

    def execute(self, **params):
        return self._result


def _call(name, args="{}"):
    return ToolCall(id="c", name=name, arguments=args)


def test_sensitive_coffre_output_blocks_web_search():
    coffre = _Tool("coffre", ToolResult(
        tool_name="coffre", content="SSH_PASS = hunter2", success=True,
        metadata={"sensitive": True},
    ))
    web = _Tool("web_search", ToolResult(tool_name="web_search", content="results", success=True))
    ex = ToolExecutor([coffre, web])
    ex.begin_session([])

    r1 = ex.execute(_call("coffre"))
    assert r1.success  # revealing is allowed

    r2 = ex.execute(_call("web_search", '{"query":"anything"}'))
    assert not r2.success
    assert "Taint violation" in r2.content


def test_sensitive_output_blocks_http_request_and_file_write():
    coffre = _Tool("coffre", ToolResult(
        tool_name="coffre", content="x", success=True, metadata={"sensitive": True},
    ))
    http = _Tool("http_request", ToolResult(tool_name="http_request", content="ok", success=True))
    fw = _Tool("file_write", ToolResult(tool_name="file_write", content="ok", success=True))
    ex = ToolExecutor([coffre, http, fw])
    ex.begin_session([])
    ex.execute(_call("coffre"))
    assert not ex.execute(_call("http_request")).success
    assert not ex.execute(_call("file_write")).success


def test_non_sensitive_tool_does_not_block_web_search():
    calc = _Tool("calculator", ToolResult(tool_name="calculator", content="42", success=True))
    web = _Tool("web_search", ToolResult(tool_name="web_search", content="r", success=True))
    ex = ToolExecutor([calc, web])
    ex.begin_session([])
    ex.execute(_call("calculator"))
    assert ex.execute(_call("web_search", '{"query":"q"}')).success


def test_env_style_secret_pattern_detected():
    for text in [
        "SSH_PASS=hunter2",
        "HOMEASSISTANT_TOKEN: eyJabc",
        "CHROME_WWW_NETFLIX_COM_PASS = s3cret",
        "KAZYMIR_API_TOKEN=abcd",
    ]:
        assert auto_detect_taint(text).has(TaintLabel.SECRET), text


def test_plain_text_not_flagged_secret():
    for text in ["the result is 42", "PASS the salt please", "my KEY takeaway is x"]:
        assert not auto_detect_taint(text).has(TaintLabel.SECRET), text
