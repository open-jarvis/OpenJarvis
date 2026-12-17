"""Slack Socket Mode daemon — listens for DMs and responds with DeepResearch.

Run as a standalone process or import start_slack_daemon() to spawn
from the server. Uses slack-bolt for reliable Socket Mode handling.
"""

from __future__ import annotations

import logging
import os
import re
import signal
import sys
from pathlib import Path
from typing import Any

from openjarvis.core.paths import get_config_dir

logger = logging.getLogger(__name__)

_PID_FILE = str(get_config_dir() / "slack-daemon.pid")


def _to_slack_fmt(text: str) -> str:
    """Convert markdown to Slack mrkdwn format."""
    # Headers → bold
    text = re.sub(r"^#{1,6}\s+(.+)$", r"*\1*", text, flags=re.MULTILINE)
    # Bold: **text** → *text*
    text = re.sub(r"\*\*(.+?)\*\*", r"*\1*", text)
    # Strikethrough: ~~text~~ → ~text~
    text = re.sub(r"~~(.+?)~~", r"~\1~", text)
    # Links: [text](url) → <url|text>
    text = re.sub(r"\[(.+?)\]\((.+?)\)", r"<\2|\1>", text)
    # Remove LaTeX
    text = re.sub(r"\$\$.+?\$\$", "", text)
    text = re.sub(r"\$(.+?)\$", r"\1", text)
    # Clean whitespace
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def run_slack_daemon(
    bot_token: str,
    app_token: str,
    model: str = "qwen3.5:9b",
    *,
    allowed_user_ids: str = "",
    allowed_channel_ids: str = "",
    allowed_dm_ids: str = "",
    allowed_group_ids: str = "",
    owner_id: str = "",
    daemon_pid: int = 0,
) -> None:
    """Run the Slack daemon (blocking). Handles DMs with DeepResearch."""

    def normalize_allowlist(value: str) -> set[str]:
        return {
            str(item).strip()
            for item in str(value or "").split(",")
            if str(item).strip()
        }

    normalized_allowlists = {
        "users": normalize_allowlist(allowed_user_ids),
        "channels": normalize_allowlist(allowed_channel_ids),
        "dms": normalize_allowlist(allowed_dm_ids),
        "groups": normalize_allowlist(allowed_group_ids),
    }
    invalid_config = any(
        str(raw or "").strip() and not normalized_allowlists[key]
        for key, raw in (
            ("users", allowed_user_ids),
            ("channels", allowed_channel_ids),
            ("dms", allowed_dm_ids),
            ("groups", allowed_group_ids),
        )
    )
    if invalid_config or not any(normalized_allowlists.values()):
        logger.error("Slack daemon requires a valid explicit user/channel allowlist")
        return
    import threading

    from slack_bolt import App
    from slack_bolt.adapter.socket_mode import SocketModeHandler

    from openjarvis.agents.deep_research import DeepResearchAgent
    from openjarvis.core.config import load_config
    from openjarvis.core.credentials import inject_credentials
    from openjarvis.core.events import EventBus
    from openjarvis.engine.ollama import OllamaEngine
    from openjarvis.security import setup_security
    from openjarvis.server.agent_manager_routes import (
        _build_deep_research_tools,
    )

    inject_credentials()

    # Standalone channel daemons register their own PID, never a caller/
    # server PID that happens to be supplied to an embedded run helper.
    pid_path = Path(_PID_FILE)
    pid_path.parent.mkdir(parents=True, exist_ok=True)
    del daemon_pid
    pid_path.write_text(str(os.getpid()))

    # Build agent
    config = load_config()
    bus = EventBus(record_history=False)
    security = setup_security(config, OllamaEngine(), bus)
    engine = security.engine
    tools = _build_deep_research_tools(engine=engine, model=model)
    agent = DeepResearchAgent(
        engine=engine,
        model=model,
        tools=tools,
        max_turns=5,
        bus=bus,
        capability_policy=security.capability_policy,
        rate_limiter=security.rate_limiter,
        agent_id="channel:slack",
    )
    logger.info("Slack daemon: agent ready with %d tools", len(tools))

    app = App(token=bot_token)

    processing = threading.Event()
    allowed_users = {
        str(value).strip()
        for value in str(allowed_user_ids or "").split(",")
        if str(value).strip()
    }
    allowed_channels = {
        str(value).strip()
        for value in str(allowed_channel_ids or "").split(",")
        if str(value).strip()
    }
    allowed_dm_ids = {
        str(value).strip()
        for value in str(allowed_dm_ids or "").split(",")
        if str(value).strip()
    }
    allowed_group_ids = {
        str(value).strip()
        for value in str(allowed_group_ids or "").split(",")
        if str(value).strip()
    }

    @app.event("message")
    def handle_dm(event: dict, say: Any) -> None:
        text = event.get("text", "")
        if not text:
            return

        ts = event.get("ts", "")
        user_id = str(event.get("user") or "").strip()
        channel_id = str(event.get("channel") or "").strip()
        if not user_id and not channel_id:
            logger.warning("Slack DM missing sender and channel identity")
            return
        if allowed_users and user_id not in allowed_users:
            logger.warning("Rejected Slack message from non-allowlisted user")
            return
        if allowed_channels and channel_id not in allowed_channels:
            logger.warning("Rejected Slack message in non-allowlisted channel")
            return
        chat_id = channel_id or user_id
        channel_type = str(event.get("channel_type") or "").strip().lower()
        if not channel_type:
            channel_type = "dm" if channel_id.startswith("D") else "group"
        if channel_type in {"dm", "direct", "im"}:
            if allowed_dm_ids and channel_id not in allowed_dm_ids:
                logger.warning("Rejected Slack DM in non-allowlisted DM")
                return
            if (
                not allowed_dm_ids
                and allowed_channels
                and channel_id not in allowed_channels
            ):
                logger.warning("Rejected Slack DM outside allowlisted channels")
                return
        elif channel_type in {"group", "channel", "mpim"}:
            if allowed_group_ids and channel_id not in allowed_group_ids:
                logger.warning("Rejected Slack message in non-allowlisted group")
                return
            if (
                not allowed_group_ids
                and allowed_channels
                and channel_id not in allowed_channels
            ):
                logger.warning("Rejected Slack message outside allowlisted channels")
                return
        else:
            logger.warning("Rejected Slack message with unknown channel type")
            return
        logger.info("Slack DM: %s", text[:60])

        say(text="Message received! Working on it now...", thread_ts=ts)
        processing.set()

        # Progress updater
        stop = threading.Event()

        def _progress() -> None:
            while not stop.is_set():
                stop.wait(60)
                if stop.is_set():
                    break
                if processing.is_set():
                    say(
                        text="Still working! Will reply ASAP",
                        thread_ts=ts,
                    )

        pt = threading.Thread(target=_progress, daemon=True)
        pt.start()

        try:
            import uuid

            from openjarvis.tools.request_context import request_context

            native_user_id = str(event.get("user", "") or "").strip()
            if not native_user_id:
                raise RuntimeError("Slack event is missing sender identity")
            native_requester_id = f"slack:user:{native_user_id}"
            chat_id = str(event.get("channel", "") or "").strip()
            correlation_id = str(ts or uuid.uuid4().hex).strip()
            effective_owner_id = str(owner_id or "rest:local").strip()
            with request_context(
                requester_id=native_requester_id,
                chat_id=chat_id,
                correlation_id=correlation_id,
                owner_id=effective_owner_id,
            ):
                result = agent.run(text)
            reply = _to_slack_fmt(result.content or "No results found.")
        except Exception as exc:
            reply = f"Error: {exc}"
            logger.error("Slack daemon error: %s", exc)
        finally:
            processing.clear()
            stop.set()

        say(text=reply, thread_ts=ts)
        logger.info("Slack DM reply sent (%d chars)", len(reply))

    handler = SocketModeHandler(app, app_token)

    # Graceful shutdown
    def _stop(signum: int, frame: Any) -> None:
        logger.info("Slack daemon stopping...")
        handler.close()
        if pid_path.exists():
            pid_path.unlink()
        sys.exit(0)

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    logger.info("Slack daemon started, listening for DMs...")
    handler.start()  # Blocks until close()


def start_slack_daemon(
    bot_token: str,
    app_token: str,
    model: str = "qwen3.5:9b",
    *,
    allowed_user_ids: str = "",
    allowed_channel_ids: str = "",
    allowed_dm_ids: str = "",
    allowed_group_ids: str = "",
    owner_id: str = "",
) -> int:
    """Spawn the Slack daemon as a background subprocess.

    Returns the PID of the spawned process.
    """
    import subprocess

    argv = [
        sys.executable,
        "-m",
        "openjarvis.channels.slack_daemon",
        "--model",
        model,
    ]
    if allowed_user_ids:
        argv.extend(["--allowed-user-ids", allowed_user_ids])
    if allowed_channel_ids:
        argv.extend(["--allowed-channel-ids", allowed_channel_ids])
    if allowed_dm_ids:
        argv.extend(["--allowed-dm-ids", allowed_dm_ids])
    if allowed_group_ids:
        argv.extend(["--allowed-group-ids", allowed_group_ids])
    if owner_id:
        argv.extend(["--owner-id", owner_id])
    proc = subprocess.Popen(
        argv,
        env={
            **os.environ,
            "SLACK_BOT_TOKEN": bot_token,
            "SLACK_APP_TOKEN": app_token,
        },
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    return proc.pid


def is_running() -> bool:
    """Check if the Slack daemon is running."""
    pid_path = Path(_PID_FILE)
    if not pid_path.exists():
        return False
    try:
        pid = int(pid_path.read_text().strip())
        os.kill(pid, 0)
        return True
    except (ValueError, ProcessLookupError, PermissionError):
        pid_path.unlink(missing_ok=True)
        return False


def stop_daemon(pid: int = 0) -> bool:
    """Stop the running Slack daemon."""
    pid_path = Path(_PID_FILE)
    if pid <= 0:
        if not pid_path.exists():
            return False
        try:
            pid = int(pid_path.read_text().strip())
        except (ValueError, OSError):
            pid_path.unlink(missing_ok=True)
            return False
    if pid <= 0:
        return False
    try:
        os.kill(pid, signal.SIGTERM)
        pid_path.unlink(missing_ok=True)
        return True
    except (ValueError, ProcessLookupError, PermissionError):
        pid_path.unlink(missing_ok=True)
        return False


if __name__ == "__main__":
    import argparse

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(name)s %(message)s",
    )

    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--bot-token",
        default=os.environ.get("SLACK_BOT_TOKEN", ""),
    )
    parser.add_argument(
        "--app-token",
        default=os.environ.get("SLACK_APP_TOKEN", ""),
    )
    parser.add_argument("--model", default="qwen3.5:9b")
    parser.add_argument("--allowed-user-ids", default="")
    parser.add_argument("--allowed-channel-ids", default="")
    parser.add_argument("--allowed-dm-ids", default="")
    parser.add_argument("--allowed-group-ids", default="")
    parser.add_argument("--owner-id", default="")
    args = parser.parse_args()

    run_slack_daemon(
        bot_token=args.bot_token,
        app_token=args.app_token,
        model=args.model,
        allowed_user_ids=args.allowed_user_ids,
        allowed_channel_ids=args.allowed_channel_ids,
        allowed_dm_ids=args.allowed_dm_ids,
        allowed_group_ids=args.allowed_group_ids,
        owner_id=args.owner_id or "rest:local",
    )
