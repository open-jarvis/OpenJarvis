"""``jarvis harness2`` — nightly harness improver status, run, rollback, schedule."""

from __future__ import annotations

from typing import Optional

import click
import tomlkit
from rich.console import Console

from openjarvis.core.config import DEFAULT_CONFIG_PATH, load_config
from openjarvis.learning.harness2.adopt import active_tree_path, rollback_previous
from openjarvis.learning.harness2.audit import read_audit_events
from openjarvis.learning.harness2.night import Harness2NightRunner
from openjarvis.learning.harness2.paths import harness2_root
from openjarvis.learning.harness2.tree import fingerprint, load_tree

_AGENT_ID = "harness2_night"


def _resolve_timezone(cfg) -> str:
    tz = cfg.learning.harness2.timezone.strip()
    if tz:
        return tz
    return cfg.digest.timezone


def _save_harness2_enable(cron: str, timezone_name: str) -> None:
    """Set learning.harness2 enabled and ensure harness2_night is allowlisted."""
    config_path = DEFAULT_CONFIG_PATH
    if config_path.exists():
        doc = tomlkit.parse(config_path.read_text(encoding="utf-8"))
    else:
        doc = tomlkit.document()
        config_path.parent.mkdir(parents=True, exist_ok=True)

    if "learning" not in doc:
        doc.add("learning", tomlkit.table())
    if "harness2" not in doc["learning"]:
        doc["learning"].add("harness2", tomlkit.table())
    h2 = doc["learning"]["harness2"]
    h2["enabled"] = True
    h2["schedule"] = cron
    if timezone_name:
        h2["timezone"] = timezone_name

    if "scheduler" not in doc:
        doc.add("scheduler", tomlkit.table())
    sched = doc["scheduler"]
    agents = [str(a) for a in (sched.get("allowed_agents") or [])]
    if _AGENT_ID not in agents:
        agents.append(_AGENT_ID)
    sched["allowed_agents"] = agents

    config_path.write_text(tomlkit.dumps(doc), encoding="utf-8")


def _create_scheduler_task(cron: str, timezone_name: str) -> Optional[str]:
    try:
        from openjarvis.scheduler.scheduler import TaskScheduler
        from openjarvis.scheduler.store import open_default_store

        store = open_default_store()
        scheduler = TaskScheduler(store)
        for task in scheduler.list_tasks(status="active"):
            if task.agent == _AGENT_ID:
                scheduler.cancel_task(task.id)

        task = scheduler.create_task(
            prompt="Run Harness² night improvement",
            schedule_type="cron",
            schedule_value=cron,
            agent=_AGENT_ID,
            metadata={"timezone": timezone_name},
        )
        store.close()
        return task.id
    except Exception:
        return None


@click.group()
def harness2() -> None:
    """Harness² nightly improver for the morning digest harness."""


@harness2.command("run")
@click.option(
    "--dry-night",
    is_flag=True,
    help="Run probes and selection without adopting to trees/active.",
)
@click.option(
    "--force",
    is_flag=True,
    help="Run even when learning.harness2.enabled is false.",
)
def run_cmd(dry_night: bool, force: bool) -> None:
    """Run one Harness² night cycle now."""
    console = Console()
    cfg = load_config()
    if not cfg.learning.harness2.enabled and not force:
        console.print(
            "[red]Harness² is disabled.[/red] Set learning.harness2.enabled=true "
            "or pass --force."
        )
        raise SystemExit(1)
    console.print("[yellow]Running Harness² night...[/yellow]")
    result = Harness2NightRunner().run_night(dry_night=dry_night, force=force)
    console.print(
        f"[bold]{result.outcome}[/bold]: {result.detail}"
        + (f" (night_id={result.night_id})" if result.night_id else "")
    )
    if result.after_fp:
        console.print(f"  Active fingerprint: {result.after_fp}")


@harness2.command("status")
def status_cmd() -> None:
    """Show Harness² config, active tree, lock, and recent audit events."""
    console = Console()
    cfg = load_config()
    h2 = cfg.learning.harness2
    root = harness2_root()
    tz = _resolve_timezone(cfg)

    status = "enabled" if h2.enabled else "disabled"
    console.print(f"[bold]Harness²:[/bold] {status}")
    console.print(f"  Schedule: {h2.schedule}")
    console.print(f"  Timezone: {tz or '(unset)'}")
    console.print(f"  Mode: {h2.mode} (k={h2.k})")
    console.print(f"  Home: {root}")

    active = active_tree_path(root)
    if active.is_dir():
        try:
            fp = fingerprint(load_tree(active))
            console.print(f"  Active tree: {active} (fp={fp})")
        except (FileNotFoundError, OSError, ValueError) as exc:
            console.print(f"  Active tree: [red]invalid ({exc})[/red]")
    else:
        console.print("  Active tree: [dim]none[/dim]")

    if (root / "LOCK").is_file():
        console.print("  Night lock: [yellow]LOCK present[/yellow]")
    else:
        console.print("  Night lock: free")

    events = read_audit_events(root)
    if events:
        console.print("  Recent audit:")
        for row in events[-5:]:
            op = row.get("op", "?")
            reason = row.get("reason", "")
            console.print(f"    - {op}" + (f" ({reason})" if reason else ""))
    else:
        console.print("  Recent audit: [dim]none[/dim]")


@harness2.command("rollback")
def rollback_cmd() -> None:
    """Restore the harness tree from the previous adopt snapshot."""
    console = Console()
    try:
        fp = rollback_previous()
    except (ValueError, FileNotFoundError) as exc:
        console.print(f"[red]Rollback failed:[/red] {exc}")
        raise SystemExit(1) from exc
    console.print(f"[green]Rolled back[/green] to fingerprint {fp}")


@harness2.command("enable-schedule")
def enable_schedule_cmd() -> None:
    """Enable config, allowlist harness2_night, and create the scheduler cron task."""
    console = Console()
    cfg = load_config()
    h2 = cfg.learning.harness2
    cron = h2.schedule
    tz = _resolve_timezone(cfg)

    _save_harness2_enable(cron, tz)
    load_config.cache_clear()

    task_id = _create_scheduler_task(cron, tz)
    console.print(f"[green]Harness² schedule enabled:[/green] {cron}")
    console.print(f"  Agent {_AGENT_ID!r} added to scheduler.allowed_agents")
    if task_id:
        console.print(f"  Scheduler task created: {task_id}")
    else:
        console.print(
            "  [dim]Scheduler task not created (start the scheduler separately "
            "or use `jarvis scheduler add`).[/dim]"
        )


__all__ = ["harness2"]