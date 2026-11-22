"""``jarvis doctor`` — run diagnostic checks on the OpenJarvis installation."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from typing import Any, Dict, List, Optional

import click
from rich.console import Console
from rich.table import Table

from openjarvis.core._network import endpoint_is_loopback
from openjarvis.core.config import DEFAULT_CONFIG_PATH, load_config
from openjarvis.sandbox.openshell_preflight import preflight as openshell_preflight


@dataclass
class CheckResult:
    """Result of a single diagnostic check."""

    name: str
    status: str  # "ok", "warn", "fail"
    message: str
    details: Optional[str] = None


@dataclass
class _EngineProbe:
    """One engine instance and the result of its single health probe."""

    engine: Any | None
    healthy: bool
    error: str | None = None
    skipped: bool = False


# -- Individual checks -------------------------------------------------------


def _check_python_version() -> CheckResult:
    """Check the supported Python 3.11–3.13 range."""
    ver = sys.version_info
    version_str = f"{ver.major}.{ver.minor}.{ver.micro}"
    if (3, 11) <= (ver.major, ver.minor) < (3, 14):
        return CheckResult("Python version", "ok", version_str)
    return CheckResult(
        "Python version", "fail", f"{version_str} (requires Python 3.11–3.13)"
    )


def _check_config_exists() -> CheckResult:
    """Check that the config file exists."""
    if DEFAULT_CONFIG_PATH.exists():
        return CheckResult("Config file", "ok", str(DEFAULT_CONFIG_PATH))
    return CheckResult(
        "Config file",
        "warn",
        f"Not found at {DEFAULT_CONFIG_PATH}",
        details="Run `jarvis init` to generate a config file.",
    )


def _check_config_parses() -> CheckResult:
    """Check that the config file parses successfully."""
    if not DEFAULT_CONFIG_PATH.exists():
        return CheckResult("Config parsing", "warn", "Skipped (no config file)")
    try:
        load_config()
        return CheckResult("Config parsing", "ok", "Config loaded successfully")
    except Exception as exc:
        return CheckResult("Config parsing", "fail", f"Parse error: {exc}")


def _ensure_engines_imported() -> None:
    """Import engine modules to trigger registration decorators."""
    try:
        import openjarvis.engine  # noqa: F401
    except Exception:
        pass


def _get_config() -> Any:
    """Load config or return a default if parsing fails."""
    try:
        return load_config()
    except Exception:
        from openjarvis.core.config import JarvisConfig

        return JarvisConfig()


def _is_local_endpoint(engine: Any) -> bool:
    """Recognize on-device endpoints without DNS or network requests."""
    try:
        host = getattr(engine, "_host", None) or getattr(engine, "host", None)
        if host is not None:
            return endpoint_is_loopback(host)
        # Hostless in-process engines are local; cloud SDK engines are not.
        return not bool(getattr(engine, "is_cloud", True))
    except Exception:
        return False


def _configured_endpoint_is_local(key: str, config: Any) -> bool:
    """Check factory configuration before constructing a remote client."""
    from openjarvis.core.registry import EngineRegistry
    from openjarvis.engine._discovery import _HOST_MAP

    cls = EngineRegistry.get(key)
    host_attr = _HOST_MAP.get(key)
    host = getattr(config.engine, host_attr, None) if host_attr else None
    if not host:
        prefix = getattr(cls, "engine_id", key).upper().replace("-", "_")
        host = os.environ.get(f"{prefix}_HOST") or getattr(
            cls, "_default_host", getattr(cls, "_DEFAULT_HOST", None)
        )
    if host is not None:
        return endpoint_is_loopback(host)
    return not bool(getattr(cls, "is_cloud", True))


def _probe_engines(
    config: Any | None = None, *, probe_remote: bool = False
) -> Dict[str, _EngineProbe]:
    """Instantiate and health-check every engine once, concurrently.

    Remote endpoints are skipped unless *probe_remote* is set.
    """
    _ensure_engines_imported()

    from openjarvis.core.registry import EngineRegistry
    from openjarvis.engine import _discovery

    resolved_config = config or _get_config()
    keys = sorted(EngineRegistry.keys())

    def probe(key: str) -> tuple[str, _EngineProbe]:
        engine = None
        try:
            if not probe_remote and not _configured_endpoint_is_local(
                key, resolved_config
            ):
                return key, _EngineProbe(engine=None, healthy=False, skipped=True)
            engine = _discovery._make_engine(key, resolved_config)
            if not probe_remote and not _is_local_endpoint(engine):
                return key, _EngineProbe(engine=engine, healthy=False, skipped=True)
            return key, _EngineProbe(engine=engine, healthy=bool(engine.health()))
        except Exception as exc:
            return key, _EngineProbe(
                engine=engine, healthy=False, error=type(exc).__name__
            )

    if not keys:
        return {}
    with ThreadPoolExecutor(max_workers=min(8, len(keys))) as pool:
        return dict(pool.map(probe, keys))


def _check_engines(
    probes: Optional[Dict[str, _EngineProbe]] = None,
) -> List[CheckResult]:
    """Probe each registered engine for health."""
    results: List[CheckResult] = []

    resolved_probes = probes if probes is not None else _probe_engines()

    for key, probe in resolved_probes.items():
        if probe.skipped:
            results.append(
                CheckResult(
                    f"Engine: {key}",
                    "info",
                    "Remote or unknown endpoint — not probed (use --probe-remote)",
                )
            )
        elif probe.healthy:
            results.append(CheckResult(f"Engine: {key}", "ok", "Reachable"))
        elif probe.error:
            results.append(
                CheckResult(f"Engine: {key}", "warn", f"Unreachable ({probe.error})")
            )
        else:
            results.append(CheckResult(f"Engine: {key}", "warn", "Unreachable"))

    if not results:
        results.append(CheckResult("Engines", "warn", "No engines registered"))

    return results


def _check_models(
    probes: Optional[Dict[str, _EngineProbe]] = None,
) -> List[CheckResult]:
    """List models from healthy engines."""
    results: List[CheckResult] = []

    resolved_probes = probes if probes is not None else _probe_engines()

    for key, probe in resolved_probes.items():
        try:
            if probe.healthy and probe.engine is not None:
                models = probe.engine.list_models()
                if models:
                    model_list = ", ".join(models[:5])
                    suffix = f" (+{len(models) - 5} more)" if len(models) > 5 else ""
                    results.append(
                        CheckResult(
                            f"Models: {key}",
                            "ok",
                            f"{model_list}{suffix}",
                        )
                    )
                else:
                    results.append(
                        CheckResult(
                            f"Models: {key}",
                            "warn",
                            "No models available",
                            details="Pull a model (e.g. `ollama pull qwen3.5:2b`).",
                        )
                    )
        except Exception:
            continue

    return results


def _check_default_model(
    probes: Optional[Dict[str, _EngineProbe]] = None,
) -> CheckResult:
    """Check whether the configured default model is available."""
    try:
        config = load_config()
    except Exception:
        return CheckResult("Default model", "warn", "Skipped (config unavailable)")

    default_model = config.intelligence.default_model
    if not default_model:
        return CheckResult(
            "Default model",
            "ok",
            "Not configured (auto-routing enabled)",
            details="Router will select a model dynamically.",
        )

    from openjarvis.intelligence.model_catalog import resolve_model_id_for_engine

    preferred = config.intelligence.preferred_engine or config.engine.default
    resolved_probes = probes if probes is not None else _probe_engines(config)
    preferred_probe = resolved_probes.get(preferred)
    if preferred_probe is not None and preferred_probe.skipped:
        return CheckResult(
            "Default model",
            "info",
            f"{default_model} not checked (use --probe-remote)",
        )
    check_order = []
    if preferred:
        check_order.append(preferred)
    check_order += [k for k in resolved_probes if k != preferred]

    for key in check_order:
        try:
            probe = resolved_probes.get(key)
            if probe is not None and probe.healthy and probe.engine is not None:
                models = probe.engine.list_models()
                resolved_model = resolve_model_id_for_engine(default_model, key)
                if resolved_model in models:
                    return CheckResult(
                        "Default model",
                        "ok",
                        f"{default_model} (on {key})",
                    )
        except Exception:
            continue

    return CheckResult(
        "Default model",
        "warn",
        f"{default_model} not found on probed engines",
    )


def _check_optional_deps() -> List[CheckResult]:
    """Check availability of optional dependency packages."""
    results: List[CheckResult] = []
    optional_packages = [
        ("fastapi", "openjarvis[server]", "REST API server"),
        ("torch", "pip install torch", "SFT/GRPO training"),
        ("pynvml", "openjarvis[gpu-metrics]", "NVIDIA energy monitoring"),
        ("amdsmi", "openjarvis[energy-amd]", "AMD energy monitoring"),
        ("colbert", "openjarvis[memory-colbert]", "ColBERT memory backend"),
        (
            "zeus_apple_silicon",
            "openjarvis[energy-apple]",
            "Apple Silicon energy monitoring",
        ),
        ("apple_fm_sdk", "openjarvis[afm]", "Apple Foundation Models (AFM 3)"),
    ]
    for pkg, install_hint, description in optional_packages:
        try:
            __import__(pkg)
            results.append(CheckResult(f"Optional: {description}", "ok", "Installed"))
        except Exception:
            results.append(
                CheckResult(
                    f"Optional: {description}",
                    "warn",
                    f"Not installed ({install_hint})",
                )
            )
    return results


def _check_speech_backend() -> CheckResult:
    """Check whether the configured speech backend can load."""
    try:
        from openjarvis.speech._discovery import get_speech_backend

        config = _get_config()
        backend = get_speech_backend(config)
        if backend is None:
            return CheckResult(
                "Speech backend",
                "warn",
                "Not configured",
                details="Install desktop dependencies with `uv sync --extra desktop`.",
            )

        if backend.health():
            return CheckResult(
                "Speech backend",
                "ok",
                f"{backend.backend_id} ready",
            )

        details = None
        last_error = getattr(backend, "last_error", None)
        if callable(last_error):
            details = last_error()
        return CheckResult(
            "Speech backend",
            "warn",
            f"{backend.backend_id} unavailable",
            details=details
            or "Install desktop dependencies with `uv sync --extra desktop`.",
        )
    except Exception as exc:
        return CheckResult(
            "Speech backend",
            "warn",
            f"Could not check: {exc}",
        )


def _check_security_profile() -> CheckResult:
    """Check if a security profile is configured."""
    try:
        from openjarvis.core.config import load_config

        config = load_config()
        if config.security.profile:
            return CheckResult(
                name="Security profile",
                status="ok",
                message=f"Profile '{config.security.profile}' active",
            )
        return CheckResult(
            name="Security profile",
            status="warn",
            message="No security profile set",
            details="Recommended: add security.profile = 'personal' to config.toml",
        )
    except Exception as exc:
        return CheckResult(
            name="Security profile",
            status="fail",
            message=f"Could not check: {exc}",
        )


def _check_nodejs() -> CheckResult:
    """Check Node.js version for Node-backed integrations."""
    node_path = shutil.which("node")
    if not node_path:
        return CheckResult(
            "Node.js",
            "warn",
            "Not found",
            details=(
                "Node.js 22+ is required for ClaudeCodeAgent and the "
                "WhatsApp Baileys channel bridge."
            ),
        )
    try:
        result = subprocess.run(
            ["node", "--version"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        version_str = result.stdout.strip()
        # Parse "v22.1.0" -> (22, 1, 0)
        parts = version_str.lstrip("v").split(".")
        major = int(parts[0])
        if major >= 22:
            return CheckResult("Node.js", "ok", version_str)
        return CheckResult(
            "Node.js",
            "warn",
            f"{version_str} (requires >= v22)",
            details=(
                "Upgrade Node.js for ClaudeCodeAgent and WhatsApp Baileys support."
            ),
        )
    except Exception as exc:
        return CheckResult("Node.js", "warn", f"Error checking version: {exc}")


# -- Main command -------------------------------------------------------------

_STATUS_ICONS = {
    "ok": "[green]\u2713[/green]",
    "info": "[blue]i[/blue]",
    "warn": "[yellow]![/yellow]",
    "fail": "[red]\u2717[/red]",
}


def _whatsapp_digest_configured(config: Any) -> bool:
    """True when the morning digest is set to read ``whatsapp_desktop``."""
    digest = getattr(config, "digest", None)
    if digest is None or not getattr(digest, "enabled", False):
        return False
    if "whatsapp" not in (getattr(digest, "sections", None) or []):
        return False
    section = getattr(digest, "whatsapp", None)
    sources = getattr(section, "sources", None) or []
    return "whatsapp_desktop" in sources


def _whatsapp_permission_result() -> CheckResult:
    """Full Disk Access has to be granted to the real interpreter, not a shim."""
    executable = os.path.realpath(sys.executable)
    return CheckResult(
        "WhatsApp desktop",
        "warn",
        "Cannot read WhatsApp data",
        details=f"Grant Full Disk Access to {executable}",
    )


def _check_whatsapp_desktop() -> Optional[CheckResult]:
    """Warn when WhatsApp desktop data is stale or this process cannot read it.

    The check runs when ChatStorage is present, or when the digest is
    configured to use it. An empty history is not stale. Permission failures
    name this interpreter so the user can grant Full Disk Access.
    """
    import sqlite3

    from openjarvis.connectors.whatsapp_desktop import WhatsAppDesktopConnector

    config = _get_config()
    connector = WhatsAppDesktopConnector()
    try:
        connected = bool(connector.is_connected())
    except OSError:
        connected = False
    if not connected and not _whatsapp_digest_configured(config):
        return None
    try:
        age = connector.newest_message_age_hours()
    except PermissionError:
        return _whatsapp_permission_result()
    except sqlite3.OperationalError as exc:
        if not connected:
            return CheckResult(
                "WhatsApp desktop",
                "warn",
                "WhatsApp database was not found",
            )
        if "unable to open database file" in str(exc).lower():
            return _whatsapp_permission_result()
        return CheckResult(
            "WhatsApp desktop",
            "warn",
            "WhatsApp database layout is not supported",
            details=str(exc),
        )
    except Exception as exc:
        return CheckResult(
            "WhatsApp desktop",
            "warn",
            f"Could not read WhatsApp data: {exc}",
        )
    if age is None:
        return CheckResult("WhatsApp desktop", "ok", "No messages stored")
    if age > 12:
        return CheckResult(
            "WhatsApp desktop",
            "warn",
            "Newest message is more than 12 hours old",
        )
    return CheckResult(
        "WhatsApp desktop",
        "ok",
        f"Newest message is {age:.1f} hours old",
    )


def _check_openshell(config: Any | None) -> List[CheckResult]:
    """Report the OpenShell sandbox runtime's pre-flight checks, if enabled."""
    if config is None or config.sandbox.runtime != "openshell":
        return []
    return [
        CheckResult(check.name, check.status, check.detail)
        for check in openshell_preflight(config.sandbox)
    ]


def _run_all_checks(*, probe_remote: bool = False) -> List[CheckResult]:
    """Run all diagnostic checks and return results."""
    checks: List[CheckResult] = []
    checks.append(_check_python_version())
    checks.append(_check_config_exists())
    checks.append(_check_config_parses())
    engine_probes = _probe_engines(probe_remote=probe_remote)
    try:
        checks.extend(_check_engines(engine_probes))
        checks.extend(_check_models(engine_probes))
        checks.append(_check_default_model(engine_probes))
    finally:
        for probe in engine_probes.values():
            if probe.engine is not None:
                try:
                    probe.engine.close()
                except Exception:
                    pass
    checks.extend(_check_optional_deps())
    checks.append(_check_speech_backend())
    checks.append(_check_nodejs())
    checks.append(_check_security_profile())
    whatsapp = _check_whatsapp_desktop()
    if whatsapp is not None:
        checks.append(whatsapp)
    checks.extend(_check_openshell(_get_config()))
    return checks


def _results_to_dicts(checks: List[CheckResult]) -> List[Dict[str, Any]]:
    """Convert CheckResult list to JSON-serializable dicts."""
    return [asdict(c) for c in checks]


@click.command()
@click.option("--json", "as_json", is_flag=True, help="Output results as JSON.")
@click.option(
    "--probe-remote",
    is_flag=True,
    help="Also probe engines outside this device (including LAN endpoints).",
)
def doctor(as_json: bool, probe_remote: bool) -> None:
    """Run diagnostic checks on your OpenJarvis installation."""
    checks = _run_all_checks(probe_remote=probe_remote)

    if as_json:
        click.echo(json.dumps(_results_to_dicts(checks), indent=2))
        return

    console = Console()
    console.print()
    console.print("[bold]OpenJarvis Doctor[/bold]")
    console.print()

    table = Table(show_header=True, header_style="bold")
    table.add_column("Status", width=3, justify="center")
    table.add_column("Check")
    table.add_column("Result")

    for check in checks:
        icon = _STATUS_ICONS.get(check.status, "?")
        message = check.message
        if check.details:
            message += f"\n  [dim]{check.details}[/dim]"
        table.add_row(icon, check.name, message)

    console.print(table)

    ok_count = sum(1 for c in checks if c.status == "ok")
    warn_count = sum(1 for c in checks if c.status == "warn")
    fail_count = sum(1 for c in checks if c.status == "fail")
    console.print()
    console.print(f"  {ok_count} passed, {warn_count} warnings, {fail_count} failures")
    console.print()

    # Background tasks section
    from openjarvis.cli._bg_state import get_status
    from openjarvis.core.paths import get_config_dir

    scripts_dir = get_config_dir() / ".scripts"
    console.print("[bold]Background tasks[/bold]")
    bg = get_status()
    bg_failed = False

    if bg.rust_extension == "ready":
        console.print("  [green]✓[/green] Rust extension: ready")
    elif bg.rust_extension == "failed":
        console.print(f"  [red]✗[/red] Rust extension: failed — {bg.rust_error[:80]}")
        console.print(
            f"    retry: {scripts_dir}/install-rust.sh && "
            f"{scripts_dir}/build-extension.sh"
        )
        bg_failed = True
    else:
        console.print(
            "  [yellow]…[/yellow] Rust extension: building (run in background)"
        )

    if not bg.models:
        console.print("  [dim]no model downloads tracked[/dim]")
    for model_id, state in bg.models.items():
        if state == "ready":
            console.print(f"  [green]✓[/green] {model_id}: ready")
        elif state == "failed":
            console.print(f"  [red]✗[/red] {model_id}: failed")
            console.print(f"    retry: {scripts_dir}/pull-model.sh {model_id}")
            bg_failed = True
        else:
            console.print(f"  [yellow]…[/yellow] {model_id}: downloading")

    if bg_failed:
        raise click.exceptions.Exit(code=1)
