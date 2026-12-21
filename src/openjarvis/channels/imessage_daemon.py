"""iMessage daemon — polls chat.db and routes to DeepResearchAgent.

Monitors a designated iMessage conversation for new messages, routes
them to the agent, and sends responses back via AppleScript.

Requires macOS with Full Disk Access for chat.db reading and
Accessibility permission for AppleScript Messages control.
"""

from __future__ import annotations

import logging
import os
import signal
import sqlite3
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List

from openjarvis.core.paths import get_config_dir

logger = logging.getLogger(__name__)

_DEFAULT_DB_PATH = str(Path.home() / "Library" / "Messages" / "chat.db")
_POLL_INTERVAL = 5
_PID_FILE = str(get_config_dir() / "imessage-agent.pid")


def _escape_applescript(value: str) -> str:
    return (
        str(value or "")
        .replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\r", "\\r")
        .replace("\n", "\\n")
        .replace("\t", "\\t")
    )


def _valid_imessage_recipient(recipient: str) -> bool:
    value = str(recipient or "").strip()
    if not value or any(ord(char) < 32 or ord(char) == 127 for char in value):
        return False
    if value.startswith("+"):
        digits = value[1:]
        return bool(digits) and digits.isascii() and digits.isdigit()
    if value.isascii() and value.isdigit():
        return True
    if "@" not in value:
        return False
    local, separator, domain = value.rpartition("@")
    return bool(
        separator
        and local
        and domain
        and "." in domain
        and " " not in value
        and '"' not in value
        and "\\" not in value
    )


def poll_new_messages(
    *,
    db_path: str = _DEFAULT_DB_PATH,
    last_rowid: int = 0,
    chat_identifier: str = "",
) -> List[Dict[str, Any]]:
    """Return new incoming messages since last_rowid."""
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
    except sqlite3.Error:
        return []

    try:
        try:
            rows = conn.execute(
                "SELECT m.ROWID as rowid, m.text, m.date, "
                "c.chat_identifier, h.id as sender_id "
                "FROM message m "
                "JOIN chat_message_join cmj "
                "ON cmj.message_id = m.ROWID "
                "JOIN chat c ON c.ROWID = cmj.chat_id "
                "LEFT JOIN handle h ON h.ROWID = m.handle_id "
                "WHERE m.ROWID > ? AND m.is_from_me = 0 "
                "AND m.text IS NOT NULL "
                "AND c.chat_identifier = ? "
                "ORDER BY m.ROWID ASC",
                (last_rowid, chat_identifier),
            ).fetchall()
        except sqlite3.Error:
            logger.warning("iMessage database query failed", exc_info=True)
            return []
        return [dict(row) for row in rows]
    finally:
        conn.close()


def send_imessage(chat_identifier: str, message: str) -> bool:
    """Send an iMessage via AppleScript.

    ``chat_identifier`` is the recipient handle:
      - phone number in E.164 format (e.g. ``+15551234567``)
      - or email address registered with iMessage

    Internally addresses the recipient via the iMessage service's
    ``participant`` lookup — the previous ``chat id "..."`` form
    expected an internal chat handle (e.g. ``iMessage;-;+1555...``)
    and silently failed on raw phone numbers, returning success while
    no message was actually sent.
    """
    recipient = str(chat_identifier or "").strip()
    if not _valid_imessage_recipient(recipient):
        logger.error("Rejected invalid iMessage recipient")
        return False
    escaped_recipient = _escape_applescript(recipient)
    escaped = _escape_applescript(str(message or ""))
    script = (
        'tell application "Messages"\n'
        "  set targetService to 1st account whose service type = iMessage\n"
        f'  set targetBuddy to participant "{escaped_recipient}" of targetService\n'
        f'  send "{escaped}" to targetBuddy\n'
        "end tell"
    )
    try:
        result = subprocess.run(
            ["osascript", "-e", script],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (
        subprocess.TimeoutExpired,
        FileNotFoundError,
        OSError,
        subprocess.SubprocessError,
    ):
        logger.error("Failed to invoke osascript for iMessage send")
        return False

    if result.returncode != 0:
        logger.error(
            "AppleScript iMessage send failed (rc=%s): %s",
            result.returncode,
            (result.stderr or "").strip(),
        )
        return False
    return True


def run_daemon(
    *,
    chat_identifier: str,
    db_path: str = _DEFAULT_DB_PATH,
    handler: Any = None,
    poll_interval: float = _POLL_INTERVAL,
    max_iterations: int = 0,
    daemon_pid: int = 0,
    owner_id: str = "",
    allowed_chat_ids: str = "",
    allowed_senders: str = "",
) -> None:
    """Run the iMessage polling daemon."""
    pid_path = Path(_PID_FILE)
    pid_path.parent.mkdir(parents=True, exist_ok=True)
    # Standalone channel daemons must register their own PID, never a caller/
    # server PID that happens to be supplied to an embedded run() helper.
    del daemon_pid
    pid_path.write_text(str(os.getpid()))

    allowed_chat_ids_set = {
        str(value).strip()
        for value in str(allowed_chat_ids or "").split(",")
        if str(value).strip()
    }
    allowed_senders_set = {
        str(value).strip()
        for value in str(allowed_senders or "").split(",")
        if str(value).strip()
    }
    if allowed_chat_ids_set and chat_identifier not in allowed_chat_ids_set:
        logger.warning("iMessage chat is not in the configured chat allowlist")
        pid_path.unlink(missing_ok=True)
        return

    last_rowid = _get_max_rowid(db_path)
    logger.info(
        "iMessage daemon started — monitoring %s from ROWID %d",
        chat_identifier,
        last_rowid,
    )

    running = True

    def _stop(signum: int, frame: Any) -> None:
        nonlocal running
        running = False

    # Signal handlers are process-level and may only be installed by the main
    # thread.  In-process embedding can run this function on a worker thread;
    # detached subprocess mode uses the explicit PID and normal process hooks.
    try:
        signal.signal(signal.SIGTERM, _stop)
        signal.signal(signal.SIGINT, _stop)
    except (ValueError, AttributeError):
        pass

    iterations = 0
    while running:
        messages = poll_new_messages(
            db_path=db_path,
            last_rowid=last_rowid,
            chat_identifier=chat_identifier,
        )

        for msg in messages:
            rowid = int(msg["rowid"])
            text = msg["text"]
            native_sender = str(msg.get("sender_id") or chat_identifier or "").strip()
            if allowed_senders_set and native_sender not in allowed_senders_set:
                logger.warning("Rejected iMessage message from non-allowlisted sender")
                last_rowid = max(last_rowid, rowid)
                continue
            logger.info("Received: %s", text[:100])

            if handler is not None:
                try:
                    from openjarvis.tools.request_context import request_context

                    native_requester_id = f"imessage:user:{native_sender}"
                    effective_owner_id = str(owner_id or "rest:local").strip()
                    with request_context(
                        requester_id=native_requester_id,
                        chat_id=chat_identifier,
                        correlation_id=uuid.uuid4().hex,
                        owner_id=effective_owner_id,
                        lane="interactive",
                        deadline_timeout=120.0,
                    ):
                        response = handler(text)
                    if response:
                        sent = send_imessage(chat_identifier, response)
                        if not sent:
                            logger.warning(
                                "iMessage delivery failed for chat %s",
                                chat_identifier,
                            )
                            break
                except Exception:
                    logger.exception(
                        "Handler failed for message %d",
                        msg["rowid"],
                    )
                    break
            last_rowid = max(last_rowid, rowid)

        iterations += 1
        if max_iterations and iterations >= max_iterations:
            break
        time.sleep(poll_interval)

    if pid_path.exists():
        pid_path.unlink()
    logger.info("iMessage daemon stopped")


def _get_max_rowid(db_path: str) -> int:
    """Get the current max ROWID from chat.db."""
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        row = conn.execute("SELECT MAX(ROWID) FROM message").fetchone()
        conn.close()
        return row[0] or 0
    except sqlite3.Error:
        return 0


def start_daemon(
    *,
    chat_identifier: str,
    db_path: str = _DEFAULT_DB_PATH,
    owner_id: str = "",
    allowed_chat_ids: str = "",
    allowed_senders: str = "",
) -> int:
    """Spawn the iMessage daemon with an explicit child PID."""
    argv = [
        sys.executable,
        "-m",
        "openjarvis.channels.imessage_daemon",
        "--chat",
        chat_identifier,
        "--db-path",
        db_path,
    ]
    if owner_id:
        argv.extend(["--owner-id", owner_id])
    if allowed_chat_ids:
        argv.extend(["--allowed-chat-ids", allowed_chat_ids])
    if allowed_senders:
        argv.extend(["--allowed-senders", allowed_senders])
    proc = subprocess.Popen(
        argv,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    return proc.pid


def is_running() -> bool:
    """Check if the daemon is currently running."""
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
    """Stop the running daemon. Returns True if stopped."""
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

    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--chat",
        "--chat_identifier",
        dest="chat_identifier",
        required=True,
    )
    parser.add_argument("--db-path", default=_DEFAULT_DB_PATH)
    parser.add_argument("--owner-id", default="")
    parser.add_argument("--allowed-chat-ids", default="")
    parser.add_argument("--allowed-senders", default="")
    args = parser.parse_args()

    from openjarvis.agents.deep_research import DeepResearchAgent
    from openjarvis.connectors.retriever import TwoStageRetriever
    from openjarvis.connectors.store import KnowledgeStore
    from openjarvis.core.config import load_config
    from openjarvis.core.credentials import inject_credentials
    from openjarvis.core.events import EventBus
    from openjarvis.engine.ollama import OllamaEngine
    from openjarvis.security import setup_security
    from openjarvis.tools.knowledge_search import KnowledgeSearchTool
    from openjarvis.tools.knowledge_sql import KnowledgeSQLTool
    from openjarvis.tools.scan_chunks import ScanChunksTool
    from openjarvis.tools.think import ThinkTool

    inject_credentials()
    config = load_config()
    bus = EventBus(record_history=False)
    security = setup_security(config, OllamaEngine(), bus)
    engine = security.engine
    store = KnowledgeStore()
    retriever = TwoStageRetriever(store)
    tools = [
        KnowledgeSearchTool(retriever=retriever),
        KnowledgeSQLTool(store=store),
        ScanChunksTool(store=store, engine=engine, model="qwen3.5:4b"),
        ThinkTool(),
    ]
    agent = DeepResearchAgent(
        engine=engine,
        model="qwen3.5:4b",
        tools=tools,
        bus=bus,
        capability_policy=security.capability_policy,
        rate_limiter=security.rate_limiter,
        agent_id="channel:imessage",
    )

    def handler(text: str) -> str:
        # run_daemon() supplies the native sender requester and owner context;
        # replacing those values here would lose the real native identity.
        from openjarvis.tools.request_context import (
            get_chat_id,
            get_correlation_id,
            get_owner_id,
            get_requester_id,
            request_context,
        )

        with request_context(
            requester_id=get_requester_id(),
            chat_id=get_chat_id(),
            correlation_id=get_correlation_id(),
            owner_id=get_owner_id(),
            lane="interactive",
            deadline_timeout=120.0,
        ):
            try:
                import inspect

                run_signature = inspect.signature(agent.run)
                accepts_timeout = "timeout" in run_signature.parameters or any(
                    parameter.kind == inspect.Parameter.VAR_KEYWORD
                    for parameter in run_signature.parameters.values()
                )
            except (TypeError, ValueError):
                accepts_timeout = False
            if accepts_timeout:
                result = agent.run(text, timeout=120.0)
            else:
                result = agent.run(text)
        return result.content or "No results found."

    run_daemon(
        chat_identifier=args.chat_identifier,
        db_path=args.db_path,
        handler=handler,
        owner_id=args.owner_id,
        allowed_chat_ids=args.allowed_chat_ids,
        allowed_senders=args.allowed_senders,
    )
