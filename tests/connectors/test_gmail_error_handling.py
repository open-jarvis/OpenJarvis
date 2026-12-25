"""Gmail API 400 handling: transient precondition retries and error detail."""

from unittest.mock import patch

import httpx
import pytest

from openjarvis.connectors import gmail


def _response(status, payload):
    return httpx.Response(
        status,
        json=payload,
        request=httpx.Request(
            "GET", "https://gmail.googleapis.com/gmail/v1/users/me/messages"
        ),
    )


def _precondition_error(message="Precondition check failed."):
    return {
        "error": {
            "code": 400,
            "message": message,
            "errors": [
                {
                    "message": message,
                    "domain": "global",
                    "reason": "failedPrecondition",
                }
            ],
            "status": "FAILED_PRECONDITION",
        }
    }


@pytest.mark.parametrize("operation", ["list", "get"])
def test_transient_precondition_retries_read_request(operation):
    success = {"messages": []} if operation == "list" else {"id": "m1", "payload": {}}
    with (
        patch.object(
            gmail.httpx,
            "get",
            side_effect=[
                _response(400, _precondition_error()),
                _response(200, success),
            ],
        ) as get,
        patch("time.sleep") as sleep,
    ):
        if operation == "list":
            result = gmail._gmail_api_list_messages("test-token")
        else:
            result = gmail._gmail_api_get_message("test-token", "m1")

    assert result == success
    assert get.call_count == 2
    sleep.assert_called_once()
    assert 0 <= sleep.call_args.args[0] <= 10


def test_precondition_retry_exhaustion_surfaces_gmail_detail():
    with (
        patch.object(
            gmail.httpx,
            "get",
            return_value=_response(400, _precondition_error()),
        ) as get,
        patch("time.sleep") as sleep,
    ):
        with pytest.raises(httpx.HTTPStatusError, match="Precondition check failed"):
            gmail._gmail_api_list_messages("test-token")

    assert get.call_count == 3
    assert sleep.call_count == 2


def test_mail_service_not_enabled_is_not_retried():
    payload = _precondition_error("Mail service not enabled")
    with (
        patch.object(gmail.httpx, "get", return_value=_response(400, payload)) as get,
        patch("time.sleep") as sleep,
    ):
        with pytest.raises(httpx.HTTPStatusError, match="Mail service not enabled"):
            gmail._gmail_api_list_messages("test-token")

    assert get.call_count == 1
    sleep.assert_not_called()


def test_bad_request_detail_is_surfaced_without_retry():
    payload = {
        "error": {
            "code": 400,
            "message": "Invalid query",
            "errors": [
                {
                    "message": "Invalid query",
                    "domain": "global",
                    "reason": "badRequest",
                }
            ],
        }
    }
    with (
        patch.object(gmail.httpx, "get", return_value=_response(400, payload)) as get,
        patch("time.sleep") as sleep,
    ):
        with pytest.raises(httpx.HTTPStatusError, match="Invalid query"):
            gmail._gmail_api_get_message("test-token", "m1")

    assert get.call_count == 1
    sleep.assert_not_called()
