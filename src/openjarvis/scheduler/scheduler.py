"""Task scheduler — cron/interval/once execution with background polling."""

from __future__ import annotations

import logging
import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

from openjarvis.scheduler.store import SchedulerStore

logger = logging.getLogger(__name__)

# Event type strings (avoids editing core EventType enum)
SCHEDULER_TASK_START = "scheduler_task_start"
SCHEDULER_TASK_END = "scheduler_task_end"

_CONTEXT_METADATA_KEYS = {
    "_openjarvis_requester_id",
    "_openjarvis_owner_id",
    "_openjarvis_chat_id",
    "_openjarvis_correlation_id",
    "requester_id",
    "owner_id",
    "chat_id",
    "correlation_id",
}


@dataclass(slots=True)
class ScheduledTask:
    """A task scheduled for future or recurring execution."""

    id: str
    prompt: str
    schedule_type: str  # "cron" | "interval" | "once"
    schedule_value: str  # cron expression, interval seconds, ISO datetime
    context_mode: str = "isolated"
    status: str = "active"
    next_run: Optional[str] = None
    last_run: Optional[str] = None
    agent: str = "simple"
    tools: str = ""
    metadata: Dict[str, Any] = field(default_factory=dict)
    requester_id: str = ""
    owner_id: str = ""
    chat_id: str = ""
    correlation_id: str = ""

    def __post_init__(self) -> None:
        """Keep transient execution identity outside task metadata."""
        metadata = dict(self.metadata or {})
        if not str(self.owner_id or "").strip():
            self.owner_id = str(
                metadata.get("_openjarvis_owner_id") or metadata.get("owner_id") or ""
            ).strip()
        if not str(self.requester_id or "").strip():
            self.requester_id = ""
        if not str(self.chat_id or "").strip():
            self.chat_id = str(
                metadata.get("_openjarvis_chat_id") or metadata.get("chat_id") or ""
            ).strip()
        if not str(self.correlation_id or "").strip():
            self.correlation_id = str(
                metadata.get("_openjarvis_correlation_id")
                or metadata.get("correlation_id")
                or ""
            ).strip()
        self.requester_id = str(self.requester_id or "").strip()
        self.chat_id = str(self.chat_id or "").strip()
        self.correlation_id = str(self.correlation_id or "").strip()
        self.owner_id = str(self.owner_id or "").strip()
        if not self.owner_id and self.requester_id:
            self.owner_id = self.requester_id
        if not self.owner_id:
            self.owner_id = "rest:local"
        if self.owner_id:
            self.requester_id = self.owner_id
        if not self.requester_id:
            self.requester_id = "rest:local"
        try:
            from openjarvis.tools.request_context import (
                is_shared_personal_principal,
            )

            if (
                self.requester_id and is_shared_personal_principal(self.requester_id)
            ) or (self.owner_id and is_shared_personal_principal(self.owner_id)):
                raise PermissionError(
                    "Shared or synthetic principals cannot own personal scheduled tasks"
                )
        except PermissionError:
            raise
        except Exception:
            if self.requester_id.startswith("rest:key:") or (
                self.owner_id and self.owner_id.startswith("rest:key:")
            ):
                raise PermissionError(
                    "Shared API-key principals cannot own personal scheduled tasks"
                )
        if not self.chat_id:
            self.chat_id = f"rest:{self.requester_id}"
        if not self.correlation_id:
            self.correlation_id = uuid.uuid4().hex
        self.metadata = {
            key: value
            for key, value in metadata.items()
            if key not in _CONTEXT_METADATA_KEYS
        }

    def to_dict(self) -> Dict[str, Any]:
        """Serialize to a plain dict for store persistence."""
        return {
            "id": self.id,
            "prompt": self.prompt,
            "schedule_type": self.schedule_type,
            "schedule_value": self.schedule_value,
            "context_mode": self.context_mode,
            "status": self.status,
            "next_run": self.next_run,
            "last_run": self.last_run,
            "agent": self.agent,
            "tools": self.tools,
            "metadata": {
                key: value
                for key, value in (self.metadata or {}).items()
                if key not in _CONTEXT_METADATA_KEYS
            },
            "requester_id": str(self.requester_id or "").strip(),
            "owner_id": str(self.owner_id or "").strip(),
            "chat_id": str(self.chat_id or "").strip(),
            "correlation_id": str(self.correlation_id or "").strip(),
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> ScheduledTask:
        """Deserialize from a plain dict."""
        return cls(
            id=d["id"],
            prompt=d["prompt"],
            schedule_type=d["schedule_type"],
            schedule_value=d["schedule_value"],
            context_mode=d.get("context_mode", "isolated"),
            status=d.get("status", "active"),
            next_run=d.get("next_run"),
            last_run=d.get("last_run"),
            agent=d.get("agent", "simple"),
            tools=d.get("tools", ""),
            metadata=d.get("metadata", {}),
            requester_id=d.get("requester_id", ""),
            owner_id=d.get("owner_id", ""),
            chat_id=d.get("chat_id", ""),
            correlation_id=d.get("correlation_id", ""),
        )


def _now_iso() -> str:
    """Return current UTC time as ISO 8601 string."""
    return datetime.now(timezone.utc).isoformat()


class TaskScheduler:
    """Scheduler that polls for due tasks and executes them.

    Parameters
    ----------
    store:
        The persistence backend.
    system:
        Optional ``JarvisSystem`` instance for executing prompts.
    poll_interval:
        Seconds between poll cycles (default 60).
    bus:
        Optional event bus for publishing scheduler events.
    """

    def __init__(
        self,
        store: SchedulerStore,
        system: Any = None,
        *,
        poll_interval: int = 60,
        bus: Any = None,
    ) -> None:
        self._store = store
        self._system = system
        self._poll_interval = poll_interval
        self._bus = bus
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()

    # -- Public API ----------------------------------------------------------

    def start(self) -> None:
        """Start the background polling daemon thread."""
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._poll_loop, daemon=True, name="jarvis-scheduler"
        )
        self._thread.start()
        logger.info("Scheduler started (poll_interval=%ds)", self._poll_interval)

    def stop(self) -> None:
        """Signal the background thread to stop and wait for it."""
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=self._poll_interval + 5)
            self._thread = None
        logger.info("Scheduler stopped")

    def create_task(
        self,
        prompt: str,
        schedule_type: str,
        schedule_value: str,
        **kwargs: Any,
    ) -> ScheduledTask:
        """Create and persist a new scheduled task."""
        try:
            from openjarvis.tools.request_context import get_owner_id, get_requester_id

            context_requester_id = get_requester_id()
            context_owner_id = get_owner_id()
        except Exception:
            context_requester_id = ""
            context_owner_id = ""
        metadata = dict(kwargs.get("metadata", {}) or {})
        legacy_chat_id = str(
            metadata.get("_openjarvis_chat_id") or metadata.get("chat_id") or ""
        ).strip()
        legacy_correlation_id = str(
            metadata.get("_openjarvis_correlation_id")
            or metadata.get("correlation_id")
            or ""
        ).strip()
        if "requester_id" in kwargs:
            requester_id = str(kwargs.get("requester_id") or "").strip()
        else:
            requester_id = context_requester_id or "rest:local"
        if "owner_id" in kwargs:
            owner_id = str(kwargs.get("owner_id") or "").strip()
        else:
            owner_id = context_owner_id or requester_id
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
            raise PermissionError(
                "Shared API-key principals cannot create personal scheduled tasks"
            )
        if not owner_id:
            owner_id = requester_id or "rest:local"
        if not requester_id:
            requester_id = owner_id or "rest:local"
        if owner_id:
            requester_id = owner_id
        if "chat_id" in kwargs:
            chat_id = str(kwargs.get("chat_id") or "").strip()
        else:
            chat_id = legacy_chat_id
        if "correlation_id" in kwargs:
            correlation_id = str(kwargs.get("correlation_id") or "").strip()
        else:
            correlation_id = legacy_correlation_id
        if requester_id and not chat_id:
            chat_id = f"rest:{requester_id}"
        if requester_id and not correlation_id:
            correlation_id = uuid.uuid4().hex
        for key in _CONTEXT_METADATA_KEYS:
            metadata.pop(key, None)
        task = ScheduledTask(
            id=uuid.uuid4().hex[:16],
            prompt=prompt,
            schedule_type=schedule_type,
            schedule_value=schedule_value,
            agent=kwargs.get("agent", "simple"),
            tools=kwargs.get("tools", ""),
            context_mode=kwargs.get("context_mode", "isolated"),
            metadata=metadata,
            requester_id=requester_id,
            owner_id=owner_id,
            chat_id=chat_id,
            correlation_id=correlation_id,
        )
        task.next_run = self._compute_next_run(task)
        with self._lock:
            self._store.save_task(task.to_dict())
        return task

    def list_tasks(
        self,
        *,
        status: Optional[str] = None,
        requester_id: str = "",
    ) -> List[ScheduledTask]:
        """Return tasks, optionally filtered by *status*."""
        if not requester_id:
            try:
                from openjarvis.tools.request_context import get_requester_id

                requester_id = get_requester_id()
            except Exception:
                requester_id = ""
        requester_id = str(requester_id or "").strip()
        try:
            from openjarvis.tools.request_context import (
                is_shared_personal_principal,
            )

            if is_shared_personal_principal(requester_id):
                return []
        except Exception:
            if requester_id.startswith("rest:key:"):
                return []
        with self._lock:
            rows = self._store.list_tasks(status=status)
        tasks: List[ScheduledTask] = []
        for row in rows:
            try:
                row_requester = str(row.get("requester_id") or "").strip()
                if not row_requester:
                    # Owner-less legacy rows are stale and must never become
                    # cross-principal scheduled tasks.
                    continue
                tasks.append(ScheduledTask.from_dict(row))
            except PermissionError:
                # Shared-key legacy rows are not personal tasks and must
                # never become listable or executable identities.
                continue
        if requester_id:
            tasks = [
                task
                for task in tasks
                if str(task.requester_id or "").strip() == requester_id
            ]
        return tasks

    def pause_task(self, task_id: str, *, requester_id: str = "") -> None:
        """Pause an active task."""
        if not requester_id:
            try:
                from openjarvis.tools.request_context import get_requester_id

                requester_id = get_requester_id()
            except Exception:
                requester_id = ""
        requester_id = str(requester_id or "").strip() or "rest:local"
        try:
            from openjarvis.tools.request_context import (
                is_shared_personal_principal,
            )

            if is_shared_personal_principal(requester_id):
                raise PermissionError(
                    "Shared or synthetic principals cannot mutate "
                    "personal scheduled tasks"
                )
        except PermissionError:
            raise
        except Exception:
            if requester_id.startswith("rest:key:"):
                raise PermissionError(
                    "Shared API-key principals cannot mutate personal scheduled tasks"
                )
        with self._lock:
            d = self._store.get_task(task_id)
            if d is None:
                raise KeyError(f"Task not found: {task_id}")
            d_requester = str(d.get("requester_id") or "").strip()
            if not d_requester:
                raise KeyError(f"Task not found: {task_id}")
            task = ScheduledTask.from_dict(d)
            if str(task.requester_id or "").strip() != requester_id:
                raise KeyError(f"Task not found: {task_id}")
            d["status"] = "paused"
            self._store.update_task(d)

    def resume_task(self, task_id: str, *, requester_id: str = "") -> None:
        """Resume a paused task."""
        if not requester_id:
            try:
                from openjarvis.tools.request_context import get_requester_id

                requester_id = get_requester_id()
            except Exception:
                requester_id = ""
        requester_id = str(requester_id or "").strip() or "rest:local"
        try:
            from openjarvis.tools.request_context import (
                is_shared_personal_principal,
            )

            if is_shared_personal_principal(requester_id):
                raise PermissionError(
                    "Shared or synthetic principals cannot mutate "
                    "personal scheduled tasks"
                )
        except PermissionError:
            raise
        except Exception:
            if requester_id.startswith("rest:key:"):
                raise PermissionError(
                    "Shared API-key principals cannot mutate personal scheduled tasks"
                )
        with self._lock:
            d = self._store.get_task(task_id)
            if d is None:
                raise KeyError(f"Task not found: {task_id}")
            d_requester = str(d.get("requester_id") or "").strip()
            if not d_requester:
                raise KeyError(f"Task not found: {task_id}")
            task = ScheduledTask.from_dict(d)
            if str(task.requester_id or "").strip() != requester_id:
                raise KeyError(f"Task not found: {task_id}")
            d["status"] = "active"
            # Recompute next_run from now
            task = ScheduledTask.from_dict(d)
            task.next_run = self._compute_next_run(task)
            self._store.update_task(task.to_dict())

    def cancel_task(self, task_id: str, *, requester_id: str = "") -> None:
        """Cancel a task (sets status to cancelled)."""
        if not requester_id:
            try:
                from openjarvis.tools.request_context import get_requester_id

                requester_id = get_requester_id()
            except Exception:
                requester_id = ""
        requester_id = str(requester_id or "").strip() or "rest:local"
        try:
            from openjarvis.tools.request_context import (
                is_shared_personal_principal,
            )

            if is_shared_personal_principal(requester_id):
                raise PermissionError(
                    "Shared or synthetic principals cannot mutate "
                    "personal scheduled tasks"
                )
        except PermissionError:
            raise
        except Exception:
            if requester_id.startswith("rest:key:"):
                raise PermissionError(
                    "Shared API-key principals cannot mutate personal scheduled tasks"
                )
        with self._lock:
            d = self._store.get_task(task_id)
            if d is None:
                raise KeyError(f"Task not found: {task_id}")
            d_requester = str(d.get("requester_id") or "").strip()
            if not d_requester:
                raise KeyError(f"Task not found: {task_id}")
            task = ScheduledTask.from_dict(d)
            if str(task.requester_id or "").strip() != requester_id:
                raise KeyError(f"Task not found: {task_id}")
            d["status"] = "cancelled"
            d["next_run"] = None
            self._store.update_task(d)

    # -- Background loop -----------------------------------------------------

    def _poll_loop(self) -> None:
        """Poll for due tasks and execute them until stopped."""
        while not self._stop_event.is_set():
            try:
                now = _now_iso()
                with self._lock:
                    due = self._store.get_due_tasks(now)
                for task_dict in due:
                    stored_requester = str(task_dict.get("requester_id") or "").strip()
                    stored_owner = str(task_dict.get("owner_id") or "").strip()
                    try:
                        from openjarvis.tools.request_context import (
                            is_shared_personal_principal,
                        )

                        if (
                            not stored_requester
                            or is_shared_personal_principal(stored_requester)
                            or (
                                stored_owner
                                and is_shared_personal_principal(stored_owner)
                            )
                        ):
                            continue
                    except Exception:
                        if (
                            not stored_requester
                            or stored_requester.startswith("rest:key:")
                            or (stored_owner and stored_owner.startswith("rest:key:"))
                        ):
                            continue
                    task = ScheduledTask.from_dict(task_dict)
                    self._execute_task(task)
            except Exception:
                logger.exception("Scheduler poll error")
            self._stop_event.wait(timeout=self._poll_interval)

    def _execute_task(self, task: ScheduledTask) -> None:
        """Execute a single due task and log the result."""
        started_at = _now_iso()
        meta = task.metadata or {}
        requester_id = str(
            getattr(task, "requester_id", "")
            or meta.get("_openjarvis_requester_id")
            or meta.get("requester_id")
            or ""
        ).strip()
        chat_id = str(
            getattr(task, "chat_id", "")
            or meta.get("_openjarvis_chat_id")
            or meta.get("chat_id")
            or ""
        ).strip()
        correlation_id = str(
            getattr(task, "correlation_id", "")
            or meta.get("_openjarvis_correlation_id")
            or meta.get("correlation_id")
            or ""
        ).strip()
        owner_id = str(
            getattr(task, "owner_id", "")
            or meta.get("_openjarvis_owner_id")
            or meta.get("owner_id")
            or requester_id
            or ""
        ).strip()
        if not requester_id:
            requester_id = owner_id or "rest:local"
        if not owner_id:
            owner_id = requester_id or "rest:local"
        if not chat_id:
            chat_id = f"rest:{requester_id}"
        if not correlation_id:
            correlation_id = uuid.uuid4().hex
        task.requester_id = requester_id
        task.owner_id = owner_id
        task.chat_id = chat_id
        task.correlation_id = correlation_id
        meta = dict(meta or {})
        meta["_openjarvis_requester_id"] = requester_id
        meta["_openjarvis_owner_id"] = owner_id
        meta["_openjarvis_chat_id"] = chat_id
        meta["_openjarvis_correlation_id"] = correlation_id

        # Publish start event
        if self._bus is not None:
            self._bus.publish(
                SCHEDULER_TASK_START,
                {
                    "task_id": task.id,
                    "prompt": task.prompt,
                    "requester_id": requester_id,
                    "owner_id": owner_id,
                    "chat_id": chat_id,
                    "correlation_id": correlation_id,
                },
            )

        success = False
        result_text = ""
        error_text = ""

        try:
            if not requester_id:
                raise RuntimeError(
                    "Scheduled task is missing authenticated requester identity"
                )
            try:
                from openjarvis.tools.request_context import (
                    is_shared_personal_principal,
                )

                if is_shared_personal_principal(requester_id) or (
                    owner_id and is_shared_personal_principal(owner_id)
                ):
                    raise PermissionError(
                        "Shared or synthetic principals cannot execute "
                        "personal scheduled tasks"
                    )
            except PermissionError:
                raise
            except Exception:
                pass
            if self._system is not None:
                raw_tools = (
                    task.tools
                    if isinstance(task.tools, list)
                    else task.tools.split(",")
                )
                tools_list = (
                    [t.strip() for t in raw_tools if t.strip()] if task.tools else []
                )
                ask_kwargs: Dict[str, Any] = {
                    "agent": task.agent,
                    "tools": tools_list if tools_list else None,
                    "requester_id": requester_id,
                    "owner_id": owner_id,
                    "chat_id": chat_id or f"rest:{requester_id}",
                    "correlation_id": correlation_id,
                }
                if meta.get("operator_id"):
                    ask_kwargs["system_prompt"] = meta.get("system_prompt", "")
                    ask_kwargs["operator_id"] = meta["operator_id"]
                from openjarvis.tools.request_context import request_context

                with request_context(
                    requester_id=requester_id,
                    chat_id=chat_id or f"rest:{requester_id}",
                    correlation_id=correlation_id,
                    owner_id=owner_id,
                    lane="scheduled",
                ):
                    result_text = self._system.ask(
                        task.prompt,
                        **ask_kwargs,
                    )
            else:
                result_text = f"[dry-run] Would execute: {task.prompt}"
            success = True
        except Exception as exc:
            error_text = str(exc)
            logger.error("Task %s failed: %s", task.id, exc)

        finished_at = _now_iso()

        # Log the run
        with self._lock:
            self._store.log_run(
                task_id=task.id,
                started_at=started_at,
                finished_at=finished_at,
                success=success,
                result=result_text,
                error=error_text,
            )

            # Update task state
            d = self._store.get_task(task.id)
            if d is not None:
                d["last_run"] = finished_at
                next_run = self._compute_next_run(ScheduledTask.from_dict(d))
                d["next_run"] = next_run
                if next_run is None:
                    d["status"] = "completed"
                self._store.update_task(d)

        # Publish end event
        if self._bus is not None:
            self._bus.publish(
                SCHEDULER_TASK_END,
                {
                    "task_id": task.id,
                    "success": success,
                    "result": result_text,
                    "error": error_text,
                    "requester_id": requester_id,
                    "owner_id": owner_id,
                    "chat_id": chat_id,
                    "correlation_id": correlation_id,
                },
            )

    def _compute_next_run(self, task: ScheduledTask) -> Optional[str]:
        """Compute the next run time for a task.

        Returns an ISO 8601 string, or ``None`` if the task should not run again.
        """
        now = datetime.now(timezone.utc)

        if task.schedule_type == "once":
            # If already run, no more runs
            if task.last_run is not None:
                return None
            # Otherwise the schedule_value is the target ISO datetime
            return task.schedule_value

        if task.schedule_type == "interval":
            seconds = float(task.schedule_value)
            next_time = now + timedelta(seconds=seconds)
            return next_time.isoformat()

        if task.schedule_type == "cron":
            timezone_name = str((task.metadata or {}).get("timezone") or "") or None
            return self._compute_next_cron(task.schedule_value, now, timezone_name)

        return None

    @staticmethod
    def _compute_next_cron(
        cron_expr: str,
        now: datetime,
        timezone_name: str | None = None,
    ) -> Optional[str]:
        """Compute the next run time from a cron expression.

        Evaluate in the configured IANA timezone and persist the result in UTC.
        Missing cron support is fatal instead of silently changing semantics.
        """
        try:
            from croniter import croniter  # type: ignore[import-untyped]
        except ImportError as exc:
            raise RuntimeError(
                "croniter is required for cron schedules; reinstall OpenJarvis"
            ) from exc

        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        local_now = now.astimezone(ZoneInfo(timezone_name)) if timezone_name else now
        next_local = croniter(cron_expr, local_now).get_next(datetime)
        if next_local.tzinfo is None:
            next_local = next_local.replace(tzinfo=local_now.tzinfo)
        return next_local.astimezone(timezone.utc).isoformat()


__all__ = [
    "SCHEDULER_TASK_END",
    "SCHEDULER_TASK_START",
    "ScheduledTask",
    "TaskScheduler",
]
