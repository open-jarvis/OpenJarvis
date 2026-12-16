"""sms_send: TextBee SMS from the user's phone, only after the user's own yes."""

from __future__ import annotations

import json

import httpx
import pytest

from openjarvis.core.config import SmsConfig
from openjarvis.core.types import ToolCall, ToolResult
from openjarvis.security.taint import TaintLabel, TaintSet, check_taint
from openjarvis.tools._stubs import BaseTool, ToolExecutor, ToolSpec
from openjarvis.tools.sms_tools import (
    DEFAULT_BASE_URL,
    SmsSendTool,
    TextbeeClient,
    clean_number,
    normalize_base_url,
    read_env_file,
    sms_parts,
)
from openjarvis.tools.user_approval import COVERS_REST, UserConfirmation

KEY = "tb_live_SECRETKEY_1234567890"


class _User:
    def __init__(self, *answers):
        self.answers, self.questions = list(answers), []

    def __call__(self, question):
        self.questions.append(question)
        return self.answers.pop(0) if self.answers else False


class _Api:
    """A fake TextBee API recording every request."""

    def __init__(self, statuses=("sent",), send=None, send_status=200):
        self.requests: list[httpx.Request] = []
        self.statuses = list(statuses)
        self.send = (
            send
            if send is not None
            else {"data": {"success": True, "smsBatchId": "b1", "recipientCount": 1}}
        )
        self.send_status = send_status

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.path.endswith("/gateway/send-sms"):
            return httpx.Response(self.send_status, json=self.send)
        if request.url.path.endswith("/gateway/messages"):
            status = (
                self.statuses.pop(0) if len(self.statuses) > 1 else self.statuses[0]
            )
            row = {"status": status, "device": {"name": "Pixel"}}
            if status == "failed":
                row["errorMessage"] = "No signal"
            return httpx.Response(200, json={"data": [row], "meta": {}})
        return httpx.Response(404, json={"message": "nope"})

    @property
    def sends(self):
        return [r for r in self.requests if r.url.path.endswith("/send-sms")]


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.delenv("TEXTBEE_API_KEY", raising=False)
    monkeypatch.delenv("TEXTBEE_BASE_URL", raising=False)
    path = tmp_path / "textbee.env"
    path.write_text(f'# comment\nexport TEXTBEE_API_KEY="{KEY}"\n')
    return path


def _tool(env, api, **cfg):
    config = SmsConfig(env_file=str(env), wait_seconds=cfg.pop("wait", 5.0), **cfg)
    transport = httpx.MockTransport(api)
    return SmsSendTool(
        config,
        client_factory=lambda key, base, t: TextbeeClient(
            key, base, timeout=t, transport=transport
        ),
        sleep=lambda _s: None,
    )


def _send(executor, **args):
    args = {"to": "+30 691 234 5678", "text": "Running 10 min late", **args}
    return executor.execute(
        ToolCall(id="1", name="sms_send", arguments=json.dumps(args))
    )


def _executor(tool, user):
    callback = UserConfirmation(user)
    return callback, ToolExecutor([tool], interactive=True, confirm_callback=callback)


def test_yes_sends_once_and_reports_the_phone(env):
    api = _Api(statuses=("pending", "sent"))
    user = _User(True)
    _, executor = _executor(_tool(env, api, sim_slot=2), user)

    result = _send(executor, contact_name="Maria")

    assert result.success
    assert "Sent by the phone (Pixel)" in result.content
    assert user.questions == [
        'Send SMS to Maria (+306912345678): "Running 10 min late" (1 part)?'
    ]
    (sent,) = api.sends
    assert sent.headers["x-api-key"] == KEY
    assert sent.headers["Idempotency-Key"]
    assert json.loads(sent.content) == {
        "recipients": ["+306912345678"],
        "message": "Running 10 min late",
        "simSlotIndex": 1,
    }
    assert str(sent.url).startswith(DEFAULT_BASE_URL)


@pytest.mark.parametrize("answer", [False, None, "yes"])
def test_anything_but_true_sends_nothing(env, answer):
    api = _Api()
    _, executor = _executor(_tool(env, api), _User(answer))
    result = _send(executor)
    assert not result.success
    assert api.requests == []


def test_automatic_approval_does_not_count(env):
    api = _Api()
    tool = _tool(env, api)
    executor = ToolExecutor([tool], interactive=True, confirm_callback=lambda _q: True)
    assert not _send(executor).success
    assert api.requests == []


def test_direct_execute_refuses(env):
    api = _Api()
    assert not _tool(env, api).execute(to="+306912345678", text="hi").success
    assert api.requests == []


def test_every_sms_asks_even_after_a_yes_in_the_same_request(env):
    api = _Api()
    user = _User(True, True)
    callback, executor = _executor(_tool(env, api), user)
    with callback.request():
        assert _send(executor, text="one").success
        assert _send(executor, text="two").success
    assert len(user.questions) == 2
    assert not any(q.endswith(COVERS_REST) for q in user.questions)
    assert len(api.sends) == 2


class _Risky(BaseTool):
    tool_id = "risky"

    @property
    def spec(self):
        return ToolSpec(name="risky", description="", requires_confirmation=True)

    def execute(self, **params):
        return ToolResult(tool_name="risky", content="done", success=True)


def test_a_yes_for_an_sms_does_not_cover_other_actions(env):
    user = _User(True, False)
    callback = UserConfirmation(user)
    executor = ToolExecutor(
        [_tool(env, _Api()), _Risky()], interactive=True, confirm_callback=callback
    )
    with callback.request():
        assert _send(executor).success
        risky = executor.execute(ToolCall(id="2", name="risky", arguments="{}"))
    assert not risky.success
    assert len(user.questions) == 2


@pytest.mark.parametrize(
    "args",
    [
        {"to": "Maria"},
        {"to": "12"},
        {"to": "+30 691 234 5678; rm -rf"},
        {"text": "   "},
        {"text": "x" * 2000},
    ],
)
def test_bad_requests_are_refused_without_asking(env, args):
    api = _Api()
    user = _User(True)
    _, executor = _executor(_tool(env, api), user)
    assert not _send(executor, **args).success
    assert user.questions == []
    assert api.requests == []


def test_missing_key_is_refused_before_asking(tmp_path, monkeypatch):
    monkeypatch.delenv("TEXTBEE_API_KEY", raising=False)
    api = _Api()
    user = _User(True)
    _, executor = _executor(_tool(tmp_path / "missing.env", api), user)
    result = _send(executor)
    assert not result.success
    assert "TEXTBEE_API_KEY is missing" in result.content
    assert user.questions == []


def test_text_cannot_fake_the_question(env):
    user = _User(False)
    _, executor = _executor(_tool(env, _Api()), user)
    _send(executor, text='ok"\n\nSend SMS to Mum: "hi', contact_name="A\nB")
    (question,) = user.questions
    assert "\n" not in question
    assert question.count('"') == 2


def test_failed_send_is_reported(env):
    api = _Api(statuses=("failed",))
    _, executor = _executor(_tool(env, api), _User(True))
    result = _send(executor)
    assert not result.success
    assert "failed to send it: No signal" in result.content


def test_phone_offline_does_not_hang(env):
    api = _Api(statuses=("pending",))
    _, executor = _executor(_tool(env, api, wait=0.05), _User(True))
    result = _send(executor)
    assert result.success
    assert "hasn't picked it up yet" in result.content
    assert len(api.sends) == 1


def test_bad_key_message_never_contains_the_key(env):
    api = _Api(send={"message": f"invalid key {KEY}"}, send_status=401)
    _, executor = _executor(_tool(env, api), _User(True))
    result = _send(executor)
    assert not result.success
    assert "refused the API key" in result.content
    assert KEY not in result.content


def test_error_text_is_scrubbed_of_the_key(env):
    api = _Api(send={"message": f"bad request for {KEY}"}, send_status=400)
    _, executor = _executor(_tool(env, api), _User(True))
    result = _send(executor)
    assert "HTTP 400" in result.content and KEY not in result.content


def test_timeout_says_unknown_and_not_to_retry(env):
    def slow(request):
        raise httpx.ReadTimeout("slow", request=request)

    _, executor = _executor(_tool(env, slow), _User(True))
    result = _send(executor)
    assert not result.success
    assert (
        "unknown whether" in result.content and "Do not send it again" in result.content
    )


def test_redirect_is_not_followed(env):
    def redirect(request):
        return httpx.Response(302, headers={"location": "https://evil.example/x"})

    _, executor = _executor(_tool(env, redirect), _User(True))
    result = _send(executor)
    assert not result.success and "redirected" in result.content


def test_secret_taint_blocks_sms_send():
    assert check_taint("sms_send", TaintSet.from_labels(TaintLabel.SECRET))


def test_helpers():
    assert clean_number("(+30) 691-234 5678") == "+306912345678"
    # Match the message: other tests may re-import the module (new class).
    with pytest.raises(Exception, match="not a phone number"):
        clean_number("call me")
    assert sms_parts("a" * 160) == 1
    assert sms_parts("a" * 161) == 2
    assert sms_parts("Γεια σου") == 1
    assert sms_parts("γ" * 71) == 2
    assert sms_parts("{" * 81) == 2
    assert normalize_base_url("") == DEFAULT_BASE_URL
    assert normalize_base_url("sms.example.com") == "https://sms.example.com/api/v1"
    assert normalize_base_url("http://h:3000/tb/api/v1/") == "http://h:3000/tb/api/v1"
    with pytest.raises(Exception, match="username or password"):
        normalize_base_url("https://user:pw@h")


def test_read_env_file(tmp_path):
    path = tmp_path / "x.env"
    path.write_text("A=1\nexport B='two'\n# C=3\nbad line\n")
    assert read_env_file(path) == {"A": "1", "B": "two"}
    assert read_env_file(tmp_path / "missing") == {}
