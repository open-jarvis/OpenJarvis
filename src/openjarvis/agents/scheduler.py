"""AgentScheduler — cron/interval tick scheduling for managed agents."""

from __future__ import annotations

import inspect
import logging
import threading
import time
import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from openjarvis.core.events import EventType

if TYPE_CHECKING:
    from openjarvis.agents.executor import AgentExecutor
    from openjarvis.agents.manager import AgentManager

logger = logging.getLogger(__name__)


def _next_cron_fire(
    cron_expr: str,
    now: float | None = None,
    timezone_name: str | None = None,
) -> float:
    """Calculate the next fire time for a cron expression.

    ``timezone_name`` is an optional IANA timezone. Without one, preserve the
    historical host-local interpretation. Missing cron support is fatal: an
    hourly approximation would silently change the schedule's meaning.
    """
    try:
        from croniter import croniter
    except ImportError as exc:
        raise RuntimeError(
            "croniter is required for cron schedules; reinstall OpenJarvis"
        ) from exc

    base = time.time() if now is None else now
    tz = ZoneInfo(timezone_name) if timezone_name else None
    dt = (
        datetime.fromtimestamp(base, tz=tz)
        if tz is not None
        else datetime.fromtimestamp(base).astimezone()
    )
    cron = croniter(cron_expr, dt)
    next_dt = cron.get_next(datetime)
    return next_dt.timestamp()


class AgentScheduler:
    """Schedules managed agent ticks based on cron/interval configs.

    Runs a background thread that checks for due agents and dispatches
    ticks to the executor.
    """

    def __init__(
        self,
        manager: AgentManager,
        executor: AgentExecutor | Any,
        tick_interval: float = 1.0,
        event_bus: Any = None,
    ) -> None:
        self._manager = manager
        self._executor = executor
        self._tick_interval = tick_interval
        self._bus = event_bus
        # agent_id -> {schedule_type, schedule_value, next_fire}
        self._agents: dict[str, dict] = {}
        self._tick_counts: dict[str, int] = {}
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()

    @property
    def registered_agents(self) -> set[str]:
        with self._lock:
            return set(self._agents.keys())

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def register_agent(self, agent_id: str) -> None:
        """Register an agent for scheduling."""
        agent = self._manager.get_agent(agent_id)
        if agent is None:
            raise ValueError(f"Agent {agent_id} not found")

        config = agent.get("config", {}) or {}
        owner_id = str(
            agent.get("owner_id")
            or config.get("_openjarvis_owner_id")
            or config.get("_openjarvis_requester_id")
            or ""
        ).strip()
        if not owner_id:
            try:
                pending = self._manager.get_pending_messages(agent_id)
            except Exception:
                pending = []
            oldest_owner = ""
            if pending:
                oldest_owner = str(pending[0].get("owner_id") or "").strip()
                if not oldest_owner:
                    oldest_owner = str(pending[0].get("requester_id") or "").strip()
            owner_id = oldest_owner
        try:
            from openjarvis.tools.request_context import is_shared_personal_principal

            if is_shared_personal_principal(owner_id):
                raise PermissionError(
                    "Shared or synthetic principals cannot own scheduled managed agents"
                )
        except PermissionError:
            raise
        except Exception:
            if owner_id.startswith("rest:key:") or owner_id.startswith(
                ("synthetic:", "process:", "daemon:", "worker:")
            ):
                raise PermissionError(
                    "Shared or synthetic principals cannot own scheduled managed agents"
                )
        chat_id = str(config.get("_openjarvis_chat_id", "") or "").strip()
        correlation_id = str(config.get("_openjarvis_correlation_id", "") or "").strip()
        schedule_type = config.get("schedule_type", "manual")
        schedule_value = config.get("schedule_value", 0)
        timezone_name = config.get("timezone") or None

        now = time.time()
        if schedule_type == "cron":
            next_fire = _next_cron_fire(str(schedule_value), now, timezone_name)
        elif schedule_type == "interval":
            next_fire = now + float(schedule_value)
        else:
            next_fire = float("inf")  # Manual: never auto-fires

        # Owner is the authoritative scheduler identity.  Do not fall back to
        # chat metadata or infer it after the config block.
        requester_id = owner_id
        chat_id = str(config.get("_openjarvis_chat_id") or "").strip()
        correlation_id = str(config.get("_openjarvis_correlation_id") or "").strip()

        with self._lock:
            self._agents[agent_id] = {
                "schedule_type": schedule_type,
                "schedule_value": schedule_value,
                "timezone": timezone_name,
                "next_fire": next_fire,
                "requester_id": requester_id,
                "chat_id": chat_id,
                "correlation_id": correlation_id,
                "owner_id": owner_id,
            }

        logger.info(
            "Registered agent %s (%s), next fire: %s",
            agent_id,
            schedule_type,
            next_fire,
        )

    def deregister_agent(self, agent_id: str) -> None:
        """Remove an agent from scheduling."""
        with self._lock:
            self._agents.pop(agent_id, None)
        logger.info("Deregistered agent %s", agent_id)

    def start(self) -> None:
        """Start the scheduler background thread."""
        if self.is_running:
            return
        if self._bus:
            self._bus.subscribe(EventType.AGENT_TICK_END, self._on_tick_event)
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._loop, daemon=True, name="agent-scheduler"
        )
        self._thread.start()
        logger.info("Agent scheduler started")

    def request_stop(self) -> None:
        """Prevent new scheduled ticks without waiting for the worker."""

        self._stop_event.set()
        if self._bus:
            self._bus.unsubscribe(EventType.AGENT_TICK_END, self._on_tick_event)

    def wait_stopped(self, timeout: float = 10.0) -> bool:
        """Wait for an active tick to finish, retaining live thread state."""

        thread = self._thread
        if thread is None:
            return True
        if thread is threading.current_thread():
            return False
        thread.join(timeout=timeout)
        if thread.is_alive():
            logger.warning("Agent scheduler did not stop within %.1fs", timeout)
            return False
        if self._thread is thread:
            self._thread = None
        return True

    def stop(self, timeout: float = 10.0) -> None:
        """Stop dispatching and wait for the scheduler worker."""

        self.request_stop()
        if self.wait_stopped(timeout=timeout):
            logger.info("Agent scheduler stopped")

    def _loop(self) -> None:
        """Main scheduler loop."""
        last_reconcile = 0.0
        reconcile_interval = 30
        while not self._stop_event.is_set():
            try:
                self._check_due_agents()
                now = time.time()
                if now - last_reconcile >= reconcile_interval:
                    self._reconcile()
                    last_reconcile = now
            except Exception:
                logger.exception("Scheduler tick error")
            self._stop_event.wait(self._tick_interval)

    def _check_due_agents(self) -> None:
        """Check all registered agents and fire those that are due."""
        now = time.time()

        with self._lock:
            due = [
                (aid, info)
                for aid, info in self._agents.items()
                if info["next_fire"] <= now
            ]

        for agent_id, info in due:
            if self._stop_event.is_set():
                break
            agent = self._manager.get_agent(agent_id)
            if agent is None or agent["status"] in (
                "paused",
                "archived",
                "running",
                "budget_exceeded",
                "stalled",
            ):
                continue

            logger.info("Firing tick for agent %s", agent_id)
            try:
                from openjarvis.tools.request_context import request_context

                config = agent.get("config", {}) or {}
                owner_id = str(
                    agent.get("owner_id")
                    or info.get("owner_id")
                    or config.get("_openjarvis_owner_id")
                    or config.get("_openjarvis_requester_id")
                    or ""
                ).strip()
                requester_id = str(info.get("requester_id") or "").strip()
                chat_id = str(
                    info.get("chat_id") or config.get("_openjarvis_chat_id") or ""
                ).strip()
                correlation_id = str(
                    info.get("correlation_id")
                    or config.get("_openjarvis_correlation_id")
                    or ""
                ).strip()
                if not owner_id:
                    owner_id = requester_id or "rest:local"
                pending = self._manager.get_pending_messages(
                    agent_id,
                    requester_id=owner_id,
                )
                if pending:
                    pending_by_age = sorted(
                        pending,
                        key=lambda message: float(message.get("created_at") or 0),
                    )
                    oldest = pending_by_age[0]
                    pending_requester = str(oldest.get("requester_id") or "").strip()
                    if pending_requester:
                        requester_id = pending_requester
                        chat_id = str(oldest.get("chat_id") or chat_id or "").strip()
                        correlation_id = str(
                            oldest.get("correlation_id") or correlation_id or ""
                        ).strip()
                elif not requester_id:
                    requester_id = owner_id or "rest:local"
                if not chat_id:
                    chat_id = f"rest:{requester_id}"
                if not correlation_id:
                    correlation_id = uuid.uuid4().hex
                try:
                    from openjarvis.tools.request_context import (
                        is_shared_personal_principal,
                    )

                    shared_principal = is_shared_personal_principal(requester_id)
                    owner_shared_principal = is_shared_personal_principal(owner_id)
                except Exception:
                    shared_principal = requester_id.startswith("rest:key:")
                    owner_shared_principal = owner_id.startswith("rest:key:")
                if shared_principal or owner_shared_principal:
                    logger.warning(
                        "Skipping scheduled tick for shared or synthetic principal"
                    )
                    with self._lock:
                        if agent_id in self._agents:
                            if info["schedule_type"] == "cron":
                                self._agents[agent_id]["next_fire"] = _next_cron_fire(
                                    str(info["schedule_value"]),
                                    now,
                                    info.get("timezone"),
                                )
                            elif info["schedule_type"] == "interval":
                                self._agents[agent_id]["next_fire"] = now + float(
                                    info["schedule_value"]
                                )
                    continue
                with request_context(
                    requester_id=requester_id,
                    chat_id=chat_id,
                    correlation_id=correlation_id,
                    owner_id=str(
                        info.get("owner_id")
                        or agent.get("owner_id")
                        or config.get("_openjarvis_owner_id")
                        or requester_id
                    ).strip(),
                    lane="scheduled",
                ):
                    execute_tick = getattr(self._executor, "execute_tick", None)
                    if not callable(execute_tick):
                        raise RuntimeError("Executor does not support execute_tick")
                    try:
                        signature = inspect.signature(execute_tick)
                        accepts_context = "requester_id" in signature.parameters or any(
                            parameter.kind == inspect.Parameter.VAR_KEYWORD
                            for parameter in signature.parameters.values()
                        )
                    except (TypeError, ValueError):
                        accepts_context = False
                    if accepts_context:
                        execute_tick(
                            agent_id,
                            requester_id=requester_id,
                            chat_id=chat_id,
                            correlation_id=correlation_id,
                            owner_id=str(
                                info.get("owner_id")
                                or agent.get("owner_id")
                                or config.get("_openjarvis_owner_id")
                                or requester_id
                            ).strip(),
                        )
                    else:
                        execute_tick(agent_id)
            except Exception:
                logger.exception("Error executing tick for agent %s", agent_id)

            # Update next fire time
            with self._lock:
                if agent_id in self._agents:
                    if info["schedule_type"] == "cron":
                        self._agents[agent_id]["next_fire"] = _next_cron_fire(
                            str(info["schedule_value"]),
                            now,
                            info.get("timezone"),
                        )
                    elif info["schedule_type"] == "interval":
                        self._agents[agent_id]["next_fire"] = now + float(
                            info["schedule_value"]
                        )
                    # Manual: stays at inf

    def _reconcile(self) -> None:
        """Check running agents for stalls and handle retries."""
        agents = self._manager.list_agents()
        now = time.time()

        for agent in agents:
            if agent["status"] != "running":
                continue

            config = agent.get("config", {})
            timeout = config.get("timeout_seconds", 0)
            if timeout <= 0:
                continue

            last_activity = agent.get("last_activity_at")
            if last_activity is None:
                continue

            if now - last_activity <= timeout:
                continue

            # Agent is stalled
            max_retries = config.get("max_stall_retries", 5)
            current_retries = agent.get("stall_retries", 0)

            if current_retries >= max_retries:
                self._manager.update_agent(agent["id"], status="error")
                logger.warning(
                    "Agent %s stall retries exhausted (%d/%d), setting error",
                    agent["id"],
                    current_retries,
                    max_retries,
                )
            else:
                self._manager.end_tick(agent["id"])  # Release concurrency guard
                self._manager.update_agent(
                    agent["id"],
                    stall_retries=current_retries + 1,
                )
                if self._bus:
                    self._bus.publish(
                        EventType.AGENT_STALL_DETECTED,
                        {
                            "agent_id": agent["id"],
                            "last_activity_at": last_activity,
                            "stall_retries": current_retries + 1,
                        },
                    )
                logger.warning(
                    "Agent %s stalled (retry %d/%d)",
                    agent["id"],
                    current_retries + 1,
                    max_retries,
                )

    # -- Learning tick counting ------------------------------------------------

    def _on_tick_completed(self, agent_id: str) -> None:
        """Track completed ticks and trigger learning if schedule is met."""
        self._tick_counts[agent_id] = self._tick_counts.get(agent_id, 0) + 1

        agent = self._manager.get_agent(agent_id)
        if agent is None:
            return

        config = agent.get("config", {})
        if not config.get("learning_enabled", False):
            return

        schedule = config.get("learning_schedule", "every_20_ticks")
        if schedule.startswith("every_"):
            try:
                threshold = int(schedule.split("_")[1].replace("ticks", ""))
            except (IndexError, ValueError):
                threshold = 20
        else:
            return

        if self._tick_counts[agent_id] >= threshold:
            self._tick_counts[agent_id] = 0
            if self._bus:
                self._bus.publish(
                    EventType.AGENT_LEARNING_STARTED,
                    {
                        "agent_id": agent_id,
                    },
                )
            logger.info(
                "Learning triggered for agent %s after %d ticks",
                agent_id,
                threshold,
            )

    def _on_tick_event(self, event: Any) -> None:
        """Handle AGENT_TICK_END to count ticks."""
        agent_id = event.data.get("agent_id")
        if agent_id and event.data.get("status") == "ok":
            self._on_tick_completed(agent_id)
