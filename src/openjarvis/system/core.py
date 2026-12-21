"""JarvisSystem — the fully wired system dataclass."""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Dict, List, Optional

from openjarvis.core.config import JarvisConfig
from openjarvis.core.events import EventBus
from openjarvis.core.types import Message, Role
from openjarvis.engine._stubs import InferenceEngine
from openjarvis.system.bundles import (
    AgentRuntime,
    Observability,
    Scheduling,
    SecurityContext,
)
from openjarvis.tools._stubs import BaseTool, ToolExecutor

if TYPE_CHECKING:
    from openjarvis.agents._stubs import BaseAgent
    from openjarvis.agents.executor import AgentExecutor
    from openjarvis.agents.manager import AgentManager
    from openjarvis.agents.scheduler import AgentScheduler
    from openjarvis.channels._stubs import BaseChannel
    from openjarvis.learning._stubs import RouterPolicy
    from openjarvis.learning.learning_orchestrator import LearningOrchestrator
    from openjarvis.mcp.client import MCPClient
    from openjarvis.mcp.server import MCPServer
    from openjarvis.operators.manager import OperatorManager
    from openjarvis.sandbox.runner import ContainerRunner
    from openjarvis.scheduler.scheduler import TaskScheduler
    from openjarvis.scheduler.store import SchedulerStore
    from openjarvis.security.audit import AuditLogger
    from openjarvis.security.boundary import BoundaryGuard
    from openjarvis.security.capabilities import CapabilityPolicy
    from openjarvis.sessions.session import SessionStore
    from openjarvis.skills.manager import SkillManager
    from openjarvis.speech._stubs import SpeechBackend
    from openjarvis.system.orchestrator import QueryOrchestrator
    from openjarvis.telemetry.gpu_monitor import GpuMonitor
    from openjarvis.telemetry.store import TelemetryStore
    from openjarvis.tools.storage._stubs import MemoryBackend
    from openjarvis.traces.collector import TraceCollector
    from openjarvis.traces.store import TraceStore
    from openjarvis.workflow.engine import WorkflowEngine

logger = logging.getLogger(__name__)


@dataclass
class JarvisSystem:
    """Fully wired system -- the single source of truth for primitive composition."""

    config: JarvisConfig
    bus: EventBus
    engine: InferenceEngine
    engine_key: str
    model: str
    agent: Optional[BaseAgent] = None
    agent_name: str = ""
    tools: List[BaseTool] = field(default_factory=list)
    tool_executor: Optional[ToolExecutor] = None
    memory_backend: Optional[MemoryBackend] = None
    channel_backend: Optional[BaseChannel] = None
    router: Optional[RouterPolicy] = None
    mcp_server: Optional[MCPServer] = None
    telemetry_store: Optional[TelemetryStore] = None
    trace_store: Optional[TraceStore] = None
    trace_collector: Optional[TraceCollector] = None
    gpu_monitor: Optional[GpuMonitor] = None
    scheduler_store: Optional[SchedulerStore] = None
    scheduler: Optional[TaskScheduler] = None
    container_runner: Optional[ContainerRunner] = None
    workflow_engine: Optional[WorkflowEngine] = None
    session_store: Optional[SessionStore] = None
    capability_policy: Optional[CapabilityPolicy] = None
    audit_logger: Optional[AuditLogger] = None
    boundary_guard: Optional[BoundaryGuard] = None
    operator_manager: Optional[OperatorManager] = None
    agent_manager: Optional[AgentManager] = None
    agent_scheduler: Optional[AgentScheduler] = None
    agent_executor: Optional[AgentExecutor] = None
    speech_backend: Optional[SpeechBackend] = None
    skill_manager: Optional[SkillManager] = None
    _learning_orchestrator: Optional[LearningOrchestrator] = None
    _mcp_clients: List[MCPClient] = field(default_factory=list)
    # Keep newly added fields after every pre-existing positional field so
    # older positional JarvisSystem(...) calls retain their original meaning.
    mcp_tools: List[BaseTool] = field(default_factory=list)
    rate_limiter: Optional[Any] = None

    @property
    def security(self) -> SecurityContext:
        return SecurityContext(
            capability_policy=self.capability_policy,
            audit_logger=self.audit_logger,
            boundary_guard=self.boundary_guard,
            rate_limiter=self.rate_limiter,
        )

    @property
    def observability(self) -> Observability:
        return Observability(
            telemetry_store=self.telemetry_store,
            trace_store=self.trace_store,
            trace_collector=self.trace_collector,
            gpu_monitor=self.gpu_monitor,
        )

    @property
    def agents(self) -> AgentRuntime:
        return AgentRuntime(
            agent=self.agent,
            agent_name=self.agent_name,
            manager=self.agent_manager,
            scheduler=self.agent_scheduler,
            executor=self.agent_executor,
        )

    @property
    def scheduling(self) -> Scheduling:
        return Scheduling(
            store=self.scheduler_store,
            runner=self.scheduler,
        )

    def _get_orchestrator(self) -> QueryOrchestrator:
        orch = self.__dict__.get("_orchestrator")
        if orch is None:
            from openjarvis.system.orchestrator import QueryOrchestrator

            orch = QueryOrchestrator(self)
            self.__dict__["_orchestrator"] = orch
        return orch

    def ask(
        self,
        query: str,
        *,
        context: bool = True,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        timeout: Optional[float] = None,
        requester_id: str = "",
        chat_id: str = "",
        correlation_id: str = "",
        owner_id: str = "",
        agent: Optional[str] = None,
        tools: Optional[List[str]] = None,
        system_prompt: Optional[str] = None,
        operator_id: Optional[str] = None,
        prior_messages: Optional[List[Message]] = None,
    ) -> Dict[str, Any]:
        return self._get_orchestrator().ask(
            query,
            context=context,
            temperature=temperature,
            max_tokens=max_tokens,
            timeout=timeout,
            requester_id=requester_id,
            chat_id=chat_id,
            correlation_id=correlation_id,
            owner_id=owner_id,
            agent=agent,
            tools=tools,
            system_prompt=system_prompt,
            operator_id=operator_id,
            prior_messages=prior_messages,
        )

    def _detect_agent_intent(self, query: str) -> Optional[str]:
        return self._get_orchestrator()._detect_agent_intent(query)

    def _build_tools(self, tool_names: List[str]) -> List[BaseTool]:
        return self._get_orchestrator()._build_tools(tool_names)

    def _run_agent(
        self,
        query,
        messages,
        agent_name,
        tool_names,
        temperature,
        max_tokens,
        *,
        system_prompt=None,
        operator_id=None,
        prior_messages=None,
        timeout=None,
    ) -> Dict[str, Any]:
        return self._get_orchestrator()._run_agent(
            query,
            messages,
            agent_name,
            tool_names,
            temperature,
            max_tokens,
            system_prompt=system_prompt,
            operator_id=operator_id,
            prior_messages=prior_messages,
            timeout=timeout,
        )

    def wire_channel(self, channel_bridge: Any) -> None:
        """Register a message handler on *channel_bridge* that routes every
        incoming message through this system (agent or engine) and replies.

        Sessions are isolated per ``"<channel>:<conversation_id>"`` key so
        each chat retains its own history.

        Parameters
        ----------
        channel_bridge:
            A connected :class:`~openjarvis.channels._stubs.BaseChannel`
            instance whose ``on_message`` method accepts a callable.
        """
        # ChannelBridge already owns the application routing and wraps this
        # JarvisSystem as ``system=``.  Registering a second JarvisSystem
        # handler on it would route and send every update twice.  Only wire
        # direct BaseChannel implementations through this legacy closure.
        try:
            from openjarvis.server.channel_bridge import ChannelBridge

            if isinstance(channel_bridge, ChannelBridge):
                channel_bridge._system = self
                self.channel_backend = channel_bridge
                return
        except Exception:
            pass

        from openjarvis.core.types import Message
        from openjarvis.sessions.session import SessionStore

        if self.session_store is None:
            from pathlib import Path

            self.session_store = SessionStore(
                db_path=Path(self.config.sessions.db_path).expanduser(),
                max_age_hours=self.config.sessions.max_age_hours,
                consolidation_threshold=self.config.sessions.consolidation_threshold,
            )

        _system = self  # capture for closure

        def _on_channel_message(cm) -> None:
            channel_sender = str(getattr(cm, "sender", "") or "").strip()
            if not channel_sender:
                logger.warning(
                    "Rejecting channel update without trusted sender identity"
                )
                return
            channel_principal = (
                f"{str(getattr(cm, 'channel', '') or '').strip()}:user:{channel_sender}"
            )
            channel_chat_id = str(
                getattr(cm, "conversation_id", "") or channel_sender or ""
            ).strip()
            if not channel_chat_id:
                logger.warning("Rejecting channel update without trusted chat identity")
                return
            try:
                from openjarvis.tools.request_context import (
                    is_shared_personal_principal,
                )

                if is_shared_personal_principal(channel_principal):
                    logger.warning("Rejecting shared or synthetic channel principal")
                    return
            except Exception:
                pass

            # Standalone BaseChannel sessions are keyed by the trusted native
            # principal, never by a contextless channel/chat label.
            session_key = (
                f"{channel_principal}:chat:{channel_chat_id}"
                if channel_chat_id
                else channel_principal
            )
            session = _system.session_store.get_or_create(
                session_key,
                channel=cm.channel,
                channel_user_id=channel_sender,
                owner_id=channel_principal,
            )

            prior_msgs: List[Message] = []
            for sm in session.messages:
                try:
                    role = Role(sm.role)
                except ValueError:
                    role = Role.USER
                prior_msgs.append(Message(role=role, content=sm.content))

            reply = ""
            try:
                if _system.agent_name and _system.agent_name != "none":
                    result = _system.ask(
                        cm.content,
                        context=False,
                        agent=_system.agent_name,
                        prior_messages=prior_msgs,
                        timeout=120.0,
                        requester_id=channel_principal,
                        chat_id=channel_chat_id,
                        correlation_id=str(
                            getattr(cm, "message_id", "") or uuid.uuid4().hex
                        ),
                    )
                    reply = result.get("content", "")
                else:
                    result = _system.ask(
                        cm.content,
                        context=False,
                        prior_messages=prior_msgs,
                        timeout=120.0,
                        requester_id=channel_principal,
                        chat_id=channel_chat_id,
                        correlation_id=str(
                            getattr(cm, "message_id", "") or uuid.uuid4().hex
                        ),
                    )
                    reply = result.get("content", "")
            except Exception as exc:
                logger.exception("Channel message handler error")
                try:
                    from openjarvis.agents._utility_commands import is_timeout_error

                    timed_out = is_timeout_error(exc)
                except Exception:
                    timed_out = False
                if timed_out:
                    import re

                    hebrew = bool(re.search(r"[א-ת]", cm.content))
                    reply = (
                        "לא הספקתי לסיים בתוך 120 שניות. "
                        "נסה שוב, או נסח את הבקשה בקצרה."
                        if hebrew
                        else (
                            "I couldn't finish within 120 seconds. "
                            "Please try again or ask more briefly."
                        )
                    )
                else:
                    reply = "לא הצלחתי להפיק תשובה כרגע. אפשר לנסות שוב?"

            if not str(reply or "").strip():
                reply = "לא הצלחתי להפיק תשובה כרגע. אפשר לנסות שוב?"

            try:
                _system.session_store.save_message(
                    session.session_id,
                    "user",
                    cm.content,
                    channel=cm.channel,
                    requester_id=channel_principal,
                    owner_id=channel_principal,
                )
                _system.session_store.save_message(
                    session.session_id,
                    "assistant",
                    reply,
                    channel=cm.channel,
                    requester_id=channel_principal,
                    owner_id=channel_principal,
                )
            except Exception:
                logger.debug("Session save error", exc_info=True)

            if reply:
                try:
                    # Canonical channel send contract (see BaseChannel.send):
                    # the first positional arg is the DESTINATION id, and the
                    # `conversation_id=` kwarg is the inbound message id used as
                    # a reply/thread reference.  ``cm.conversation_id`` holds the
                    # real per-adapter destination (Discord/Slack channel id,
                    # Telegram chat id, ...) while ``cm.channel`` is only the
                    # channel TYPE label ("discord", "telegram", ...).  Passing
                    # the type label as the destination produced HTTP 400s
                    # (#515) and using the channel id as a reply reference
                    # produced MESSAGE_REFERENCE_UNKNOWN_MESSAGE (#516).
                    channel_bridge.send(
                        cm.conversation_id,
                        reply,
                        conversation_id=getattr(cm, "message_id", ""),
                    )
                except Exception:
                    logger.exception("Channel send error")

        channel_bridge.on_message(_on_channel_message)

    def _close_mcp_clients(self) -> None:
        """Close all persistent MCP client connections."""
        for client in self._mcp_clients:
            try:
                client.close()
            except Exception:
                logger.debug("Error closing MCP client", exc_info=True)

    def close(self) -> None:
        """Release resources."""
        # Stop and drain every worker before closing stores or inference
        # transports.  Both schedulers are producer threads and can keep
        # touching the session/memory/engine resources after close begins.
        if self.scheduler and hasattr(self.scheduler, "stop"):
            self.scheduler.stop()
        if self.agent_scheduler is not None:
            stop_agent_scheduler = getattr(self.agent_scheduler, "stop", None)
            if callable(stop_agent_scheduler):
                stop_agent_scheduler()
        if self.agent_manager is not None:
            close_agent_manager = getattr(self.agent_manager, "close", None)
            if callable(close_agent_manager):
                close_agent_manager()
        if getattr(self, "channel_backend", None) is not None:
            disconnect_channel = getattr(self.channel_backend, "disconnect", None)
            if callable(disconnect_channel):
                disconnect_channel()
        self._close_mcp_clients()
        for resource in (
            self.scheduler_store,
            self.engine,
            self.gpu_monitor,
            self.telemetry_store,
            self.trace_store,
            self.memory_backend,
            self.session_store,
            self.channel_backend,
            self.workflow_engine,
            self.container_runner,
        ):
            if resource and hasattr(resource, "close"):
                resource.close()

    def __enter__(self) -> JarvisSystem:
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()


__all__ = ["JarvisSystem"]
