# ruff: noqa: E501
"""Proactive Agent — runs on a cron (default 5am local) to autonomously handle
routine tasks based on learned user behavior.

Lifecycle per run
-----------------
1. Load USER.md + MEMORY.md for behavioral context.
2. Collect overnight data from connected sources via ``digest_collect``.
3. Use the LLM to classify each item and propose actions with a tier + permission key.
4. For each proposed action:
   - TRIVIAL tier          → queue + immediately approve
   - Known always_approve  → queue + immediately approve
   - Known always_deny     → skip silently
   - Everything else       → queue as pending, notify user
5. Execute all approved actions via ``execute_pending_actions``.
6. Send the user a concise summary: what was done + numbered list of what needs approval.

Approval reply format (user replies to the notification message):
    ``{action_id} yes``            approve one action
    ``{action_id} no``             deny one action
    ``always yes {action_id}``     approve + remember for this pattern
    ``always no {action_id}``      deny + remember for this pattern
    ``yes all`` / ``no all``       bulk decision

Wire up ``parse_approval_response`` from ``proactive_tools`` in your channel
message handler to process replies without running the full agent.

Scheduling
----------
The agent self-registers a 5am daily cron task when ``register_cron`` is
called from your app startup:

    from openjarvis.agents.proactive_agent import register_cron
    register_cron(scheduler, notification_channel_id="your-channel-id")
"""

from __future__ import annotations

import json
import logging
import os
import stat
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from openjarvis.agents._stubs import AgentContext, AgentResult, ToolUsingAgent
from openjarvis.core.config import load_config
from openjarvis.core.paths import get_config_dir
from openjarvis.core.registry import AgentRegistry
from openjarvis.core.types import Message, Role, ToolCall
from openjarvis.tools.approval_store import (
    DECISION_ALWAYS_APPROVE,
    DECISION_ALWAYS_DENY,
    STATUS_APPROVED,
    TIER_HIGH,
    TIER_MEDIUM,
    TIER_TRIVIAL,
    ApprovalStore,
    looks_like_homeassistant_payload,
)
from openjarvis.tools.proactive_tools import RESERVED_ACTION_PREFIXES, get_store

logger = logging.getLogger(__name__)

_PROACTIVE_CRON_PROMPT = (
    "Run the proactive agent: collect overnight data, execute approved actions, "
    "notify pending approvals."
)
_PROACTIVE_TASK_KEY = "proactive-daily"
_PROACTIVE_TASK_KEY_FIELD = "openjarvis_task_key"

_SYSTEM_PROMPT = """You are a proactive personal assistant agent. You have already collected
data from the user's connected sources (email, messages, calendar). Your job is to:

1. Analyze each item and decide what action (if any) should be taken.
2. For each action, output a JSON object in your response inside a ```json ... ``` block.

Each action object must have these fields:
  - action_type: one of email_delete | email_archive | sms_send | sms_draft_reply |
                 calendar_decline | calendar_accept | no_action
  - description: human-readable sentence explaining what you will do
  - payload: dict with the data needed to execute. ALWAYS include:
      - doc_id: copy the value of ``id=...`` from the digest line, EXACTLY
        as shown.  Example: a digest line ``[gmail id=gmail:18f9abc] From:
        ...`` means ``doc_id`` must be ``"gmail:18f9abc"``.  NEVER invent
        ids like ``"gmail:wells_fargo"`` or ``"msg_1"`` — the executor
        will fail.  If a digest line has no ``id=...`` segment, do not
        propose an action for that line.
      - For email actions: message_id MUST be the part of doc_id after
        the ``gmail:`` prefix (e.g. ``"18f9abc"``).
      - For sms actions: contact (phone/email), body (the message text)
      - For calendar actions: event_id (the part after ``gcalendar:`` in
        the digest's ``id=...``) and calendar_id (default "primary")
  - permission_key: pattern string like "email_delete:domain:noreply.github.com"
  - tier: one of trivial | low | medium | high
  - reasoning: one sentence why

Tier guidance:
  trivial — read-only or categorization only, no external effect
  low     — reversible, routine (delete a known-spam sender, archive newsletter)
  medium  — affects another party but is expected (reply to a simple scheduling text)
  high    — sends a message in the user's voice for the first time, or irreversible

Output a JSON array of action objects inside a single ```json ... ``` block.
Only include items where action_type is not 'no_action'.
If nothing needs to be done, output an empty array: ```json [] ```

HARD LIMITS — these keep responses parseable:
  - Output AT MOST 8 action objects.  Pick the highest-value ones (most
    clearly safe-to-delete or obviously useful to handle).
  - Keep each `reasoning` field to ONE short sentence (≤ 15 words).
  - Keep each `description` field to ONE short sentence (≤ 15 words).
  - No nested objects beyond what the schema requires.
  - Your entire visible response MUST be ONLY the fenced JSON block —
    no explanations, headers, or commentary before or after.

Example response when the digest has two newsletters and a calendar
invite (use exactly this shape; substitute real ids from the digest):

```json
[
  {
    "action_type": "email_archive",
    "description": "Archive Substack newsletter from on+stories@substack.com",
    "payload": {"doc_id": "gmail:18f9...", "message_id": "18f9..."},
    "permission_key": "email_archive:from:on+stories@substack.com",
    "tier": "low",
    "reasoning": "Routine newsletter — safe to archive."
  },
  {
    "action_type": "email_delete",
    "description": "Delete Wells Fargo marketing email",
    "payload": {"doc_id": "gmail:18fa...", "message_id": "18fa..."},
    "permission_key": "email_delete:from:wf.com",
    "tier": "low",
    "reasoning": "Marketing email, user already has account."
  }
]
```

Be generous about proposing low-tier actions for marketing emails,
newsletters, transactional receipts the user has already seen, and
calendar duplicates — these are the items the user wants triaged.

User context is provided below — use it to tailor decisions to their patterns.
"""


def _load_md_file(path: Path) -> str:
    try:
        if path.is_symlink():
            return ""
        absolute = path if path.is_absolute() else Path.cwd() / path
        absolute = Path(os.path.abspath(str(absolute)))
        current = Path("/")
        for index, part in enumerate(absolute.parts[1:]):
            current = current / part
            try:
                mode = os.lstat(current).st_mode
            except FileNotFoundError:
                return ""
            if stat.S_ISLNK(mode):
                return ""
            if index < len(absolute.parts[1:]) - 1 and not stat.S_ISDIR(mode):
                return ""
        if not path.is_file():
            return ""
        flags = os.O_RDONLY
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        fd = os.open(path, flags)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                return ""
            with os.fdopen(fd, "r", encoding="utf-8") as handle:
                fd = -1
                return handle.read()
        finally:
            if fd >= 0:
                os.close(fd)
    except (OSError, UnicodeDecodeError):
        return ""


def _extract_json_block(text: str) -> Optional[List[Dict[str, Any]]]:
    """Extract a JSON array from LLM output.

    Tries (in order):
      1. ```json ... ``` fenced block (preferred).
      2. ``` ... ``` fenced block with no language tag.
      3. First ``[ ... ]`` array in the raw text.

    Returns the parsed list, or ``None`` if nothing parses.
    """
    import re

    candidates: List[str] = []

    # 1. ```json ... ``` (case-insensitive)
    m = re.search(r"```(?:json|JSON)\s*(.*?)```", text, re.DOTALL)
    if m:
        candidates.append(m.group(1).strip())

    # 2. Any ``` ... ``` block (model may omit the language tag)
    for m in re.finditer(r"```\s*(.*?)```", text, re.DOTALL):
        candidates.append(m.group(1).strip())

    # 3. Raw top-level JSON array anywhere in the text (best-effort,
    #    balanced-bracket walk so nested objects don't trip us up).
    start = text.find("[")
    while start != -1:
        depth = 0
        for i in range(start, len(text)):
            ch = text[i]
            if ch == "[":
                depth += 1
            elif ch == "]":
                depth -= 1
                if depth == 0:
                    candidates.append(text[start : i + 1])
                    break
        next_start = text.find("[", start + 1)
        if next_start == start:
            break
        start = next_start

    for raw in candidates:
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, list):
            return parsed  # type: ignore[return-value]
        if isinstance(parsed, dict):
            return [parsed]
    return None


def _build_notification_channel(channel_spec: str) -> Optional[Any]:
    """Parse a ``"type:identifier"`` string into a channel backend instance.

    Supports:
      ``imessage:+15551234567``  — sends via AppleScript directly
      ``telegram:123456789``     — instantiates TelegramChannel
      ``slack:D0123456789``      — instantiates registered Slack channel
      Any other type registered in ChannelRegistry

    Returns ``None`` (silently) if the spec is empty or the channel can't
    be instantiated so the agent degrades gracefully to no notifications.
    """
    if not channel_spec or ":" not in channel_spec:
        return None

    channel_type, _, channel_id = channel_spec.partition(":")

    # iMessage: wrap send_imessage() in a minimal BaseChannel-compatible shim
    if channel_type == "imessage":
        from openjarvis.channels._stubs import (
            BaseChannel,
            ChannelStatus,
        )

        class _IMessageShim(BaseChannel):
            channel_id = "imessage"

            def __init__(self, handle: str) -> None:
                self._handle = handle

            def connect(self) -> None:
                pass

            def disconnect(self) -> None:
                pass

            def send(
                self, channel: str, content: str, *, conversation_id: str = ""
            ) -> bool:
                from openjarvis.channels.imessage_daemon import send_imessage

                return send_imessage(self._handle, content)

            def status(self) -> ChannelStatus:
                return ChannelStatus.CONNECTED

            def list_channels(self) -> List[str]:
                return [self._handle]

            def on_message(self, handler: Any) -> None:
                pass

        return _IMessageShim(channel_id)

    # All other channel types: look up in ChannelRegistry
    try:
        import openjarvis.channels  # noqa: F401  trigger registration
        from openjarvis.core.registry import ChannelRegistry

        if ChannelRegistry.contains(channel_type):
            channel_cls = ChannelRegistry.get(channel_type)
            # Load credentials from config so the channel uses bot_token from
            # config.toml rather than falling back to a bare env var.
            try:
                from openjarvis.core.config import load_config
                from openjarvis.system._channel_kwargs import build_channel_kwargs

                _cfg = load_config()
                _kwargs = build_channel_kwargs(_cfg.channel, channel_type)
            except Exception:
                _kwargs = {}
            instance = channel_cls(**_kwargs)
            # Telegram.send() is self-contained, while connect() starts a
            # getUpdates loop.  A second loop for the same bot token conflicts
            # with the server's main listener.  Other channel implementations
            # may initialize resources required by send() in connect(), so keep
            # their established lifecycle intact.
            if channel_type != "telegram":
                instance.connect()
            return instance
    except Exception:
        logger.warning(
            "Failed to build proactive notification channel %s",
            channel_type,
            exc_info=True,
        )

    return None


@AgentRegistry.register("proactive")
class ProactiveAgent(ToolUsingAgent):
    """Autonomous agent that handles routine tasks based on learned user behavior."""

    agent_id = "proactive"
    # Policy-driven (never model-driven) execution of already-approved actions.
    internal_tool_names = frozenset({"execute_pending_actions"})
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self._notification_channel_id: str = kwargs.pop("notification_channel_id", "")
        self._hours_back: int = kwargs.pop("hours_back", 24)
        self._approval_store: Optional[ApprovalStore] = kwargs.pop(
            "approval_store", None
        )
        self._timezone: str = kwargs.pop("timezone", "America/Los_Angeles")

        # Read config defaults before super().__init__ so we can inject tools
        try:
            cfg = load_config()
            p = cfg.proactive
            if not self._notification_channel_id:
                self._notification_channel_id = p.notification_channel
                self._hours_back = p.hours_back
                self._timezone = p.timezone
        except Exception:
            pass

        # Build the required tools and inject them into the executor.
        # This must happen before super().__init__ is called because
        # ToolUsingAgent builds the ToolExecutor from kwargs["tools"].
        store = self._approval_store or get_store()
        self._approval_store = store

        notification_channel = _build_notification_channel(
            self._notification_channel_id
        )
        self._notification_channel = notification_channel
        self._notification_destination = self._notification_channel_id.partition(":")[2]

        from openjarvis.tools.channel_tools import ChannelSendTool
        from openjarvis.tools.digest_collect import DigestCollectTool
        from openjarvis.tools.proactive_tools import (
            CheckPermissionTool,
            ExecutePendingActionsTool,
            GetPendingActionsTool,
            QueueActionTool,
        )

        proactive_tools = [
            DigestCollectTool(),
            ExecutePendingActionsTool(store=store),
            ChannelSendTool(channel=notification_channel),
            CheckPermissionTool(store=store),
            QueueActionTool(store=store),
            GetPendingActionsTool(store=store),
        ]

        # Merge with any tools passed by the caller
        caller_tools: List[Any] = kwargs.pop("tools", None) or []
        # Approval decisions and executions are human/REST/channel actions,
        # never model-callable tool capabilities in the proactive agent.
        caller_tools = [
            tool
            for tool in caller_tools
            if getattr(getattr(tool, "spec", None), "name", "")
            not in {"record_decision", "execute_pending_actions"}
        ]
        kwargs["tools"] = proactive_tools + caller_tools

        # The agent emits a JSON array of proposals — one entry per actionable
        # item — and a typical morning digest produces dozens. The default
        # max_tokens (often ~1024) truncates the array mid-element, which the
        # parser then rejects.  Give it real room unless the caller overrode.
        kwargs.setdefault("max_tokens", 8192)
        # Deterministic-ish output makes the JSON shape more reliable.
        kwargs.setdefault("temperature", 0.2)

        super().__init__(*args, **kwargs)

    def _get_already_seen_ids(
        self,
        store: ApprovalStore,
        requester_id: str,
    ) -> Set[str]:
        return store.get_seen_ids(requester_id=requester_id)

    def _store(self) -> ApprovalStore:
        if self._approval_store is None:
            self._approval_store = get_store()
        return self._approval_store

    def _build_system_prompt(self) -> str:
        user_md = _load_md_file(get_config_dir() / "USER.md")
        memory_md = _load_md_file(get_config_dir() / "MEMORY.md")
        now = datetime.now()
        context_block = ""
        if user_md or memory_md:
            context_block = "\n\n---\nUSER CONTEXT:\n"
            if user_md:
                context_block += f"\n{user_md.strip()}\n"
            if memory_md:
                context_block += f"\n{memory_md.strip()}\n"
        return (
            _SYSTEM_PROMPT
            + f"\nToday is {now.strftime('%A, %B %d, %Y')} ({self._timezone})."
            + context_block
        )

    def run(
        self,
        input: str = "",
        context: Optional[AgentContext] = None,
        **kwargs: Any,
    ) -> AgentResult:
        self._emit_turn_start(input or "proactive_run")

        store = self._store()
        store.expire_stale()
        requester_id = ""
        chat_id = ""
        correlation_id = ""
        owner_id = ""
        if context is not None:
            requester_id = str(
                context.requester_id or context.metadata.get("requester_id", "") or ""
            ).strip()
            chat_id = str(context.chat_id or "").strip()
            correlation_id = str(context.correlation_id or "").strip()
            owner_id = str(context.owner_id or "").strip()
        if not requester_id:
            requester_id = str(kwargs.get("requester_id", "")).strip()
        if not chat_id:
            chat_id = str(kwargs.get("chat_id", "")).strip()
        if not correlation_id:
            correlation_id = str(kwargs.get("correlation_id", "")).strip()
        if not owner_id:
            owner_id = str(kwargs.get("owner_id", "")).strip()
        try:
            from openjarvis.tools.request_context import (
                get_chat_id,
                get_correlation_id,
                get_owner_id,
                get_requester_id,
            )

            if not requester_id:
                requester_id = get_requester_id()
            if not chat_id:
                chat_id = get_chat_id()
            if not correlation_id:
                correlation_id = get_correlation_id()
            if not owner_id:
                owner_id = get_owner_id()
        except Exception:
            pass
        if not requester_id:
            return AgentResult(
                content="Missing requester identity.",
                tool_results=[],
                turns=1,
                metadata={"error": True, "security_denied": True},
            )
        try:
            from openjarvis.tools.request_context import is_shared_personal_principal

            if is_shared_personal_principal(requester_id):
                return AgentResult(
                    content="Shared or synthetic identities cannot collect personal data.",
                    tool_results=[],
                    turns=1,
                    metadata={"error": True, "security_denied": True},
                )
        except Exception:
            normalized = requester_id.lower()
            if (
                normalized.startswith("rest:key:")
                or normalized.startswith("process:")
                or normalized.startswith("daemon:")
                or normalized.startswith("worker:")
                or normalized.startswith("synthetic:")
                or normalized.startswith(
                    ("shared:", "household:", "rest:shared:", "namespace:shared:")
                )
            ):
                return AgentResult(
                    content="Shared or synthetic identities cannot collect personal data.",
                    tool_results=[],
                    turns=1,
                    metadata={"error": True, "security_denied": True},
                )

        # --- Step 1: Collect data — only items user hasn't acted on ---
        sources = ["gmail", "imessage", "gcalendar", "slack", "google_tasks"]
        seen_ids = self._get_already_seen_ids(store, requester_id)
        collect_call = ToolCall(
            id="proactive-collect-1",
            name="digest_collect",
            arguments=json.dumps(
                {
                    "sources": sources,
                    "hours_back": self._hours_back,
                    "unacted_only": True,
                    "seen_ids": list(seen_ids),
                }
            ),
            requester_id=requester_id,
            chat_id=chat_id,
            correlation_id=correlation_id,
            owner_id=owner_id,
        )
        collect_result = self._executor.execute(collect_call)
        if not collect_result.success or not collect_result.content.strip():
            self._emit_turn_end(turns=1)
            return AgentResult(
                content="No data collected from connectors — nothing to do.",
                turns=1,
            )

        # --- Step 2: Ask LLM to classify items and propose actions ---
        messages = [
            Message(role=Role.SYSTEM, content=self._build_system_prompt()),
            Message(
                role=Role.USER,
                content=(
                    f"Here is the data collected from the last {self._hours_back} hours:\n\n"
                    f"{collect_result.content}\n\n"
                    "Analyze each item and output the JSON array of proposed actions."
                ),
            ),
        ]
        llm_result = self._generate(messages)
        raw_full = llm_result.get("content", "")
        raw_output = self._strip_think_tags(raw_full)
        proposed: List[Dict[str, Any]] = _extract_json_block(raw_output) or []

        # Debug log — write the raw LLM output and what we parsed out so a
        # human can diagnose "Nothing to report" without re-running the
        # whole agent.  Best-effort; never fail the run because of logging.
        try:
            from openjarvis.core.config import DEFAULT_CONFIG_DIR
            from openjarvis.security.file_utils import secure_mkdir

            log_dir = DEFAULT_CONFIG_DIR / "logs"
            if log_dir.is_symlink():
                raise RuntimeError("Refusing symlinked proactive log directory")
            secure_mkdir(log_dir, mode=0o700)
            log_path = log_dir / "proactive_debug.log"
            if log_path.is_symlink():
                raise RuntimeError("Refusing symlinked proactive debug log")
            if log_path.exists() and log_path.stat().st_size >= 1024 * 1024:
                rotated = log_dir / "proactive_debug.log.1"
                if rotated.is_symlink():
                    rotated.unlink()
                os.replace(log_path, rotated)
            flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT
            if hasattr(os, "O_NOFOLLOW"):
                flags |= os.O_NOFOLLOW
            fd = os.open(log_path, flags, 0o600)
            try:
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    raise RuntimeError("Proactive debug log is not a regular file")
                if hasattr(os, "fchmod"):
                    os.fchmod(fd, 0o600)
                with os.fdopen(fd, "a", encoding="utf-8") as f:
                    fd = -1
                    f.write(f"\n===== {datetime.now().isoformat()} =====\n")
                    f.write(f"--- digest ({len(collect_result.content)} chars) ---\n")
                    f.write(collect_result.content + "\n")
                    f.write(f"--- llm raw ({len(raw_full)} chars) ---\n")
                    f.write(raw_full + "\n")
                    f.write(f"--- parsed proposals: {len(proposed)} ---\n")
                    f.write(json.dumps(proposed, indent=2, default=str) + "\n")
            finally:
                if fd >= 0:
                    os.close(fd)
        except Exception:
            pass

        # --- Step 3: Route each proposed action ---
        auto_approve_ids: List[str] = []
        pending_actions = []

        for item in proposed:
            if not isinstance(item, dict):
                continue
            action_type = item.get("action_type", "")
            if not isinstance(action_type, str):
                # Model-extracted JSON: one malformed item must not abort the run.
                continue
            tier = item.get("tier", TIER_MEDIUM)
            mutating_action_types = (
                "sms_send",
                "sms_draft_reply",
                "email_send",
                "email_delete",
                "email_archive",
                "calendar_create",
                "calendar_decline",
                "calendar_accept",
            )
            if (
                action_type.startswith("homeassistant_")
                or action_type in mutating_action_types
            ):
                tier = TIER_HIGH
            permission_key = item.get("permission_key", f"{action_type}:default")
            description = item.get("description", "")
            payload = item.get("payload", {})
            if not isinstance(payload, dict):
                payload = {}
            if looks_like_homeassistant_payload(payload):
                logger.warning(
                    "Ignoring model-proposed action containing an HA payload "
                    "under a non-server action type"
                )
                continue

            if not action_type or action_type == "no_action":
                continue
            if action_type.strip().lower().startswith(RESERVED_ACTION_PREFIXES):
                # Home Assistant approvals are authored only by the server-side
                # policy; a model-extracted one would carry model-written text.
                logger.warning("Ignoring model-proposed reserved action type")
                continue
            # Check remembered permission first
            rule = store.get_permission(
                permission_key,
                requester_id=requester_id,
            )
            if tier != TIER_HIGH and rule and rule.decision == DECISION_ALWAYS_DENY:
                continue

            # Queue the action
            action = store.queue_action(
                action_type=action_type,
                description=description,
                payload=payload,
                permission_key=permission_key,
                tier=tier,
                requester_id=requester_id,
            )

            if tier == TIER_TRIVIAL or (
                tier != TIER_HIGH and rule and rule.decision == DECISION_ALWAYS_APPROVE
            ):
                if store.claim_action(
                    action.id,
                    STATUS_APPROVED,
                    requester_id=requester_id,
                ):
                    auto_approve_ids.append(action.id)
                else:
                    continue
            else:
                pending_actions.append(action)

        # --- Step 4: Execute all auto-approved actions ---
        executed_results: List[Dict[str, Any]] = []
        if auto_approve_ids:
            exec_call = ToolCall(
                id="proactive-exec-1",
                name="execute_pending_actions",
                arguments=json.dumps({"action_ids": auto_approve_ids}),
                requester_id=requester_id,
                chat_id=chat_id,
                correlation_id=correlation_id,
                owner_id=owner_id,
            )
            exec_result = self._executor.execute(exec_call)
            if exec_result.success and exec_result.content:
                try:
                    executed_results = json.loads(exec_result.content)
                except json.JSONDecodeError:
                    pass

        # --- Step 5: Build and send notification ---
        notification = self._build_notification(executed_results, pending_actions)

        if notification and self._notification_destination:
            notification_channel_type = (
                self._notification_channel_id.partition(":")[0] or "telegram"
            )
            send_call = ToolCall(
                id="proactive-notify-1",
                name="channel_send",
                arguments=json.dumps(
                    {
                        "channel": notification_channel_type,
                        "recipient": self._notification_destination,
                        "content": notification,
                    }
                ),
                requester_id=requester_id,
                chat_id=chat_id or self._notification_destination,
                correlation_id=correlation_id or f"proactive:{uuid.uuid4().hex}",
                owner_id=owner_id,
            )
            send_result = self._executor.execute(send_call)
            delivered = False
            if hasattr(send_result, "success"):
                delivered = bool(send_result.success)
            elif isinstance(send_result, dict):
                delivered = bool(send_result.get("success", False))
            if delivered:
                for action in pending_actions:
                    store.mark_notification_sent(
                        action.id,
                        True,
                        requester_id=requester_id,
                    )

        self._emit_turn_end(turns=1)
        return AgentResult(
            content=notification or "Nothing to report.",
            turns=1,
            metadata={
                "auto_executed": len(executed_results),
                "pending_approval": len(pending_actions),
            },
        )

    def _build_notification(
        self,
        executed: List[Dict[str, Any]],
        pending: List[Any],
    ) -> str:
        lines: List[str] = []

        if executed:
            successes = [r for r in executed if r.get("success")]
            failures = [r for r in executed if not r.get("success")]
            lines.append(f"Done automatically ({len(successes)} actions):")
            for r in successes:
                lines.append(f"  ✓ {r['description']}")
            for r in failures:
                lines.append(f"  ✗ {r['description']} — {r.get('message', 'error')}")

        if pending:
            if lines:
                lines.append("")
            lines.append(f"Needs your approval ({len(pending)} actions):")
            for action in pending:
                tier_label = {
                    "low": "low-risk",
                    "medium": "medium",
                    "high": "HIGH",
                }.get(action.tier, action.tier)
                lines.append(f"  [{action.id}] ({tier_label}) {action.description}")
            lines.append("")
            lines.append(
                "Reply with: '{id} yes/no' to decide. "
                "Add 'always' to remember (e.g. 'always yes {id}'). "
                "'yes all' / 'no all' for bulk."
            )

        if not lines:
            return ""
        return "\n".join(lines)


# ---------------------------------------------------------------------------
# Convenience: register the 5am cron task
# ---------------------------------------------------------------------------


def register_cron(
    scheduler: Any,
    *,
    notification_channel_id: str = "",
    cron_expr: str = "",
    hours_back: int = 0,
    timezone: str = "",
) -> Any:
    """Register the proactive agent as a daily cron task.

    All defaults are read from ``config.toml [proactive]`` when not explicitly
    passed.  Call this once from app startup after the scheduler is started.

    Parameters
    ----------
    scheduler:
        A ``TaskScheduler`` instance.
    notification_channel_id:
        Override the channel ID from config.  If empty, uses ``notification_channel``
        from ``[proactive]`` in config.toml.
    cron_expr:
        Override the cron schedule.  Defaults to config value (``"0 5 * * *"``).
    hours_back:
        Override hours of data to scan.  Defaults to config value (24).
    timezone:
        Override timezone string.  Defaults to config value.
    """
    try:
        cfg = load_config()
        p = cfg.proactive
        notification_channel_id = notification_channel_id or p.notification_channel
        cron_expr = cron_expr or p.schedule
        hours_back = hours_back or p.hours_back
        timezone = timezone or p.timezone
    except Exception:
        cron_expr = cron_expr or "0 5 * * *"
        hours_back = hours_back or 24
        timezone = timezone or "America/Los_Angeles"

    metadata = {
        "notification_channel_id": notification_channel_id,
        "hours_back": hours_back,
        "timezone": timezone,
        _PROACTIVE_TASK_KEY_FIELD: _PROACTIVE_TASK_KEY,
    }

    # Match the stable key for tasks created by this version and the historical
    # agent+prompt signature so existing installations are migrated on startup.
    existing = [
        task
        for task in scheduler.list_tasks()
        if task.status in {"active", "paused"}
        and task.agent == "proactive"
        and (
            task.metadata.get(_PROACTIVE_TASK_KEY_FIELD) == _PROACTIVE_TASK_KEY
            or (task.prompt == _PROACTIVE_CRON_PROMPT and task.schedule_type == "cron")
        )
    ]

    # A scheduler pause is an explicit user choice and must survive restart.
    # Keep one deterministically and remove any active or paused duplicates.
    paused = [task for task in existing if task.status == "paused"]
    if paused:
        keep = min(paused, key=lambda task: task.id)
        _cancel_proactive_duplicates(scheduler, existing, keep=keep)
        return keep

    matching = [
        task
        for task in existing
        if task.prompt == _PROACTIVE_CRON_PROMPT
        and task.schedule_type == "cron"
        and task.schedule_value == cron_expr
        and task.context_mode == "isolated"
        and task.metadata == metadata
    ]
    if matching:
        keep = min(matching, key=lambda task: task.id)
        _cancel_proactive_duplicates(scheduler, existing, keep=keep)
        return keep

    # Configuration changed. Replace stale active tasks so the schedule and
    # notification settings from config.toml take effect on this startup.
    _cancel_proactive_duplicates(scheduler, existing)

    return scheduler.create_task(
        prompt=_PROACTIVE_CRON_PROMPT,
        schedule_type="cron",
        schedule_value=cron_expr,
        agent="proactive",
        context_mode="isolated",
        metadata=metadata,
    )


def _cancel_proactive_duplicates(
    scheduler: Any, tasks: List[Any], *, keep: Optional[Any] = None
) -> None:
    """Cancel managed proactive tasks other than *keep*."""
    for task in tasks:
        if keep is not None and task.id == keep.id:
            continue
        try:
            scheduler.cancel_task(task.id)
        except Exception:
            logger.warning(
                "Failed to cancel duplicate proactive task %s",
                task.id,
                exc_info=True,
            )
