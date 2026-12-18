"""Test ChannelBridge routes to DeepResearchAgent."""

from __future__ import annotations

from unittest.mock import MagicMock


def test_handle_chat_uses_deep_research_agent() -> None:
    """When a DeepResearch agent is configured, route through it."""
    from openjarvis.server.channel_bridge import ChannelBridge
    from openjarvis.server.session_store import SessionStore

    mock_agent = MagicMock()
    mock_agent.run.return_value = MagicMock(content="Found 3 results about Spain.")

    bridge = ChannelBridge(
        channels={},
        session_store=SessionStore(db_path=":memory:"),
        bus=MagicMock(),
        deep_research_agent=mock_agent,
    )

    result = bridge.handle_incoming(
        sender_id="+15551234567",
        content="When was my last trip to Spain?",
        channel_type="twilio",
    )

    assert "Spain" in result
    mock_agent.run.assert_called_once()


def test_deep_research_run_receives_immutable_request_context() -> None:
    from openjarvis.server.channel_bridge import ChannelBridge
    from openjarvis.server.session_store import SessionStore
    from openjarvis.tools.request_context import (
        get_chat_id,
        get_correlation_id,
        get_requester_id,
    )

    observed = {}

    class _Agent:
        def run(self, content):
            observed.update(
                {
                    "requester": get_requester_id(),
                    "chat": get_chat_id(),
                    "correlation": get_correlation_id(),
                }
            )
            return MagicMock(content="context attached")

    bridge = ChannelBridge(
        channels={},
        session_store=SessionStore(db_path=":memory:"),
        bus=MagicMock(),
        deep_research_agent=_Agent(),
        allowed_chat_ids={"telegram": "-222"},
        allowed_user_ids={"telegram": "111"},
    )

    result = bridge.handle_incoming(
        sender_id="+15551234567",
        content="Search",
        channel_type="telegram",
        authorization_id="111",
        chat_id="-222",
        requester_id="telegram:user:111",
        correlation_id="update-55",
    )

    assert result == "context attached"
    assert observed == {
        "requester": "telegram:user:111",
        "chat": "-222",
        "correlation": "update-55",
    }


def test_handle_chat_falls_back_to_system() -> None:
    """When no DeepResearch agent, fall back to system.ask()."""
    from openjarvis.server.channel_bridge import ChannelBridge
    from openjarvis.server.session_store import SessionStore

    mock_system = MagicMock()
    mock_system.ask.return_value = {"content": "Generic response"}

    bridge = ChannelBridge(
        channels={},
        session_store=SessionStore(db_path=":memory:"),
        bus=MagicMock(),
        system=mock_system,
    )

    result = bridge.handle_incoming(
        sender_id="+15551234567",
        content="Hello",
        channel_type="twilio",
    )

    assert result == "Generic response"
    mock_system.ask.assert_called_once()
