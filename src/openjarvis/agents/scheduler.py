"""AgentScheduler — cron/interval tick scheduling for managed agents."""

from __future__ import annotations

import logging
import queue
import threading
import time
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

    Runs a background loop thread that checks for due agents and enqueues
    them for a bounded pool of daemon worker threads that run the ticks.
    """

    def __init__(
        self,
        manager: AgentManager,
        executor: AgentExecutor | Any,
        tick_interval: float = 1.0,
        event_bus: Any = None,
        *,
        max_workers: int = 4,
    ) -> None:
        if max_workers < 1:
            raise ValueError("max_workers must be at least 1")
        self._manager = manager
        self._executor = executor
        self._tick_interval = tick_interval
        self._bus = event_bus
        self._max_workers = max_workers
        self._jobs: queue.Queue[str] = queue.Queue()
        self._workers: list[threading.Thread] = []
        # Agent ids queued or executing; guarded by self._lock.
        self._in_flight: set[str] = set()
        # agent_id -> {schedule_type, schedule_value, next_fire}
        self._agents: dict[str, dict] = {}
        self._tick_counts: dict[str, int] = {}
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._reconcile_thread: threading.Thread | None = None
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

        config = agent.get("config", {})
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

        with self._lock:
            self._agents[agent_id] = {
                "schedule_type": schedule_type,
                "schedule_value": schedule_value,
                "timezone": timezone_name,
                "next_fire": next_fire,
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
        self._ensure_workers()
        self._thread = threading.Thread(
            target=self._loop, daemon=True, name="agent-scheduler"
        )
        self._thread.start()
        self._reconcile_thread = threading.Thread(
            target=self._reconcile_loop, daemon=True, name="agent-scheduler-reconcile"
        )
        self._reconcile_thread.start()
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
        deadline = time.monotonic() + timeout
        thread.join(timeout=timeout)
        if thread.is_alive():
            logger.warning("Agent scheduler did not stop within %.1fs", timeout)
            return False
        reconcile_thread = self._reconcile_thread
        if reconcile_thread is not None:
            reconcile_thread.join(timeout=max(0.0, deadline - time.monotonic()))
            if reconcile_thread.is_alive():
                logger.warning(
                    "Agent scheduler reconcile thread did not stop within %.1fs",
                    timeout,
                )
                return False
            if self._reconcile_thread is reconcile_thread:
                self._reconcile_thread = None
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
        while not self._stop_event.is_set():
            try:
                self._check_due_agents()
            except Exception:
                logger.exception("Scheduler tick error")
            self._stop_event.wait(self._tick_interval)
        # Exit only after active ticks drain; workers drop queued jobs once stop is set.
        with self._lock:
            workers = list(self._workers)
        for worker in workers:
            worker.join()
        with self._lock:
            self._workers = [w for w in self._workers if w.is_alive()]

    def _reconcile_loop(self) -> None:
        """Run stall reconciliation every 30s, independent of tick dispatch."""
        while not self._stop_event.is_set():
            try:
                self._reconcile()
            except Exception:
                logger.exception("Scheduler reconcile error")
            self._stop_event.wait(30)

    def _ensure_workers(self) -> None:
        """Top up the worker pool to ``max_workers`` live daemon threads."""
        with self._lock:
            self._workers = [w for w in self._workers if w.is_alive()]
            while len(self._workers) < self._max_workers:
                worker = threading.Thread(
                    target=self._worker_loop,
                    daemon=True,
                    name=f"agent-scheduler-worker-{len(self._workers)}",
                )
                self._workers.append(worker)
                worker.start()

    def _worker_loop(self) -> None:
        """Run queued ticks until stop is requested and the queue is empty."""
        while True:
            try:
                agent_id = self._jobs.get(timeout=0.1)
            except queue.Empty:
                if self._stop_event.is_set():
                    return
                continue
            try:
                if self._stop_event.is_set():
                    continue
                self._executor.execute_tick(agent_id)
            except Exception:
                logger.exception("Error executing tick for agent %s", agent_id)
            finally:
                with self._lock:
                    self._in_flight.discard(agent_id)
                self._jobs.task_done()

    def _wait_for_idle(self, timeout: float = 5.0) -> bool:
        """Poll until every queued tick finished; return False on timeout."""
        deadline = time.monotonic() + timeout
        while self._jobs.unfinished_tasks > 0:
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.005)
        return True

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

            with self._lock:
                if agent_id in self._in_flight:
                    continue
                self._in_flight.add(agent_id)

            logger.info("Firing tick for agent %s", agent_id)
            self._ensure_workers()
            self._jobs.put(agent_id)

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
        # Manager lookup stays outside self._lock.
        agent = self._manager.get_agent(agent_id)
        threshold = self._learning_threshold(agent)

        with self._lock:
            count = self._tick_counts.get(agent_id, 0) + 1
            triggered = threshold is not None and count >= threshold
            self._tick_counts[agent_id] = 0 if triggered else count

        if not triggered:
            return

        # Publish outside the lock: subscribers may re-enter the scheduler.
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

    @staticmethod
    def _learning_threshold(agent: dict | None) -> int | None:
        """Return the tick threshold for learning, or None if learning is off."""
        if agent is None:
            return None

        config = agent.get("config", {})
        if not config.get("learning_enabled", False):
            return None

        schedule = config.get("learning_schedule", "every_20_ticks")
        if not schedule.startswith("every_"):
            return None
        try:
            return int(schedule.split("_")[1].replace("ticks", ""))
        except (IndexError, ValueError):
            return 20

    def _on_tick_event(self, event: Any) -> None:
        """Handle AGENT_TICK_END to count ticks."""
        agent_id = event.data.get("agent_id")
        if agent_id and event.data.get("status") == "ok":
            self._on_tick_completed(agent_id)
