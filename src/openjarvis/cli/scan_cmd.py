"""``jarvis scan`` - audit your environment for privacy and security risks."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import click

from openjarvis.core.paths import get_config_dir, get_config_path
from openjarvis.security.data_boundary_audit import (
    DataBoundaryReport,
    build_data_boundary_report,
)

# Engine ports that should only be listening on localhost.
_ENGINE_PORTS = [11434, 8000, 8080, 1234, 30000]

_CLOUD_SYNC_PROCS = [
    "Dropbox",
    "OneDrive",
    "Google Drive",
    "GoogleDriveFS",
    "iCloudDrive",
    "MEGAsync",
]

_REMOTE_ACCESS_PROCS = [
    "TeamViewer",
    "AnyDesk",
    "x11vnc",
    "Xvnc",
    "xrdp",
    "ngrok",
    "tailscaled",
    "ScreenSharing",
]

_SCREEN_RECORDING_PROCS = [
    "TeamViewer",
    "AnyDesk",
    "obs",
    "obs64",
    "ffmpeg",
]

_EM_DASH = "\u2014"


@dataclass
class ScanResult:
    name: str
    status: str  # ok | warn | fail | skip
    message: str
    platform: str  # darwin | linux | win32 | all


class PrivacyScanner:
    """Runs local privacy and security checks."""

    # -- Subprocess helper -------------------------------------------------

    def _run(self, cmd: list[str]) -> subprocess.CompletedProcess:  # type: ignore[type-arg]
        return subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
        )

    # -- macOS -------------------------------------------------------------

    def check_filevault(self) -> ScanResult:
        """Check whether FileVault disk encryption is enabled (macOS)."""
        try:
            proc = self._run(["fdesetup", "status"])
            output = (proc.stdout or "").lower()
            if "filevault is on" in output:
                return ScanResult(
                    "FileVault", "ok", "FileVault disk encryption is on.", "darwin"
                )
            if "filevault is off" in output:
                return ScanResult(
                    "FileVault",
                    "fail",
                    "FileVault is off. Enable disk encryption.",
                    "darwin",
                )
            return ScanResult(
                "FileVault", "skip", "Could not read FileVault status.", "darwin"
            )
        except Exception:
            return ScanResult(
                "FileVault", "skip", "fdesetup is not available.", "darwin"
            )

    def check_mdm(self) -> ScanResult:
        """Check whether the Mac is enrolled in MDM (macOS)."""
        try:
            proc = self._run(["profiles", "status", "-type", "enrollment"])
            output = (proc.stdout or "").lower()
            # "not enrolled" is a strong negative signal - check it first.
            if "not enrolled" in output:
                return ScanResult(
                    "MDM Enrollment", "ok", "Not enrolled in MDM.", "darwin"
                )
            if "yes" in output:
                return ScanResult(
                    "MDM Enrollment",
                    "warn",
                    "Device is enrolled in MDM. An administrator may "
                    "have visibility into this machine.",
                    "darwin",
                )
            return ScanResult(
                "MDM Enrollment", "skip", "Could not read MDM status.", "darwin"
            )
        except Exception:
            return ScanResult(
                "MDM Enrollment", "skip", "profiles is not available.", "darwin"
            )

    def check_icloud_sync(self) -> ScanResult:
        """Check whether iCloud Drive sync is active (macOS)."""
        try:
            proc = self._run(
                ["defaults", "read", "com.apple.bird", "optimize-storage"]
            )
            if (proc.stdout or "").strip() == "1":
                return ScanResult(
                    "iCloud Sync",
                    "warn",
                    "iCloud Drive sync is active. Local files may be "
                    "uploaded to the cloud.",
                    "darwin",
                )
        except Exception:
            pass
        return ScanResult(
            "iCloud Sync", "ok", "No iCloud Drive sync detected.", "darwin"
        )

    def check_dns(self) -> ScanResult:
        """Check DNS resolver configuration (macOS)."""
        if sys.platform != "darwin":
            return ScanResult(
                "DNS", "skip", "DNS check is only available on macOS.", "darwin"
            )
        try:
            import ipaddress

            proc = self._run(["scutil", "--dns"])
            output = proc.stdout or ""
            lowered = output.lower()
            if "dns-over-https" in lowered or "dns-over-tls" in lowered:
                return ScanResult(
                    "DNS", "ok", "Encrypted DNS (DoH/DoT) detected.", "darwin"
                )

            servers = re.findall(r"nameserver\[\d+\]\s*:\s*(\S+)", output)
            public: list[str] = []
            for server in servers:
                try:
                    addr = ipaddress.ip_address(server)
                except ValueError:
                    continue
                if not (addr.is_private or addr.is_loopback):
                    public.append(server)

            if public:
                return ScanResult(
                    "DNS",
                    "warn",
                    f"Unencrypted public DNS resolver(s): {', '.join(public)}.",
                    "darwin",
                )
            if servers:
                return ScanResult(
                    "DNS",
                    "ok",
                    f"Using private DNS resolver(s): {', '.join(servers)}.",
                    "darwin",
                )
            return ScanResult(
                "DNS", "skip", "No DNS resolvers found.", "darwin"
            )
        except Exception:
            return ScanResult(
                "DNS", "skip", "scutil is not available.", "darwin"
            )

    # -- Windows -----------------------------------------------------------

    def check_bitlocker(self) -> ScanResult:
        """Check whether BitLocker disk encryption is enabled (Windows)."""
        name = "BitLocker Encryption"
        try:
            proc = self._run(
                [
                    "powershell",
                    "-NoProfile",
                    "-NonInteractive",
                    "-Command",
                    "Get-BitLockerVolume | "
                    "Select-Object MountPoint, VolumeStatus, "
                    "ProtectionStatus, EncryptionPercentage | "
                    "ConvertTo-Json -Compress",
                ]
            )
            if proc.returncode != 0 or not (proc.stdout or "").strip():
                return ScanResult(
                    name,
                    "skip",
                    "BitLocker status could not be retrieved.",
                    "win32",
                )

            data = json.loads(proc.stdout)
            volumes = data if isinstance(data, list) else [data]
            encrypted = [
                v
                for v in volumes
                if v.get("ProtectionStatus") == 1
                and v.get("EncryptionPercentage", 0) > 0
            ]
            if encrypted:
                drives = ", ".join(str(v.get("MountPoint", "?")) for v in encrypted)
                return ScanResult(
                    name,
                    "ok",
                    f"BitLocker protection is active on: {drives}.",
                    "win32",
                )
            return ScanResult(
                name,
                "fail",
                "No volume with active BitLocker protection was found.",
                "win32",
            )
        except Exception:
            return ScanResult(
                name, "skip", "BitLocker status could not be determined.", "win32"
            )

    def check_windows_defender(self) -> ScanResult:
        """Check Windows Defender antivirus and real-time protection."""
        name = "Windows Defender"
        try:
            proc = self._run(
                [
                    "powershell",
                    "-NoProfile",
                    "-NonInteractive",
                    "-Command",
                    "Get-MpComputerStatus | "
                    "Select-Object AntivirusEnabled, "
                    "RealTimeProtectionEnabled, AMServiceEnabled | "
                    "ConvertTo-Json -Compress",
                ]
            )
            if proc.returncode != 0 or not (proc.stdout or "").strip():
                return ScanResult(
                    name,
                    "skip",
                    "Windows Defender status could not be retrieved.",
                    "win32",
                )

            data = json.loads(proc.stdout)
            if not isinstance(data, dict):
                return ScanResult(
                    name,
                    "skip",
                    "Windows Defender returned an unexpected response.",
                    "win32",
                )

            required = (
                "AntivirusEnabled",
                "RealTimeProtectionEnabled",
                "AMServiceEnabled",
            )
            if any(data.get(key) is None for key in required):
                return ScanResult(
                    name,
                    "skip",
                    "Windows Defender status is incomplete.",
                    "win32",
                )
            if all(data[key] is True for key in required):
                return ScanResult(
                    name,
                    "ok",
                    "Antivirus and real-time protection are active.",
                    "win32",
                )
            return ScanResult(
                name,
                "warn",
                "Windows Defender protection is not fully active. "
                "Check whether another antivirus is protecting this PC.",
                "win32",
            )
        except Exception:
            return ScanResult(
                name,
                "skip",
                "Windows Defender status could not be determined.",
                "win32",
            )

    # -- Linux -------------------------------------------------------------

    def check_luks(self) -> ScanResult:
        """Check whether any block device uses LUKS encryption (Linux)."""
        try:
            proc = self._run(["lsblk", "-J", "-o", "NAME,TYPE,FSTYPE"])
            data = json.loads(proc.stdout)

            def has_luks(devices: list[dict]) -> bool:
                for dev in devices:
                    if dev.get("fstype") == "crypto_LUKS":
                        return True
                    if has_luks(dev.get("children", []) or []):
                        return True
                return False

            if has_luks(data.get("blockdevices", [])):
                return ScanResult(
                    "LUKS Encryption", "ok", "LUKS encryption detected.", "linux"
                )
            return ScanResult(
                "LUKS Encryption",
                "fail",
                "No LUKS-encrypted volume found. Consider encrypting your disk.",
                "linux",
            )
        except Exception:
            return ScanResult(
                "LUKS Encryption",
                "skip",
                "Could not read block devices (lsblk unavailable).",
                "linux",
            )

    # -- Process checks ----------------------------------------------------

    def _check_processes(
        self,
        names: list[str],
        check_name: str,
        ok_msg: str,
        warn_msg: str,
        platform: str,
    ) -> ScanResult:
        """Check whether any monitored process is currently running."""
        try:
            if sys.platform == "win32":
                proc = self._run(
                    [
                        "powershell",
                        "-NoProfile",
                        "-NonInteractive",
                        "-Command",
                        "Get-Process | Select-Object -ExpandProperty "
                        "ProcessName | ConvertTo-Json -Compress",
                    ]
                )
                if proc.returncode != 0 or not (proc.stdout or "").strip():
                    return ScanResult(
                        check_name,
                        "skip",
                        "Could not retrieve the Windows process list.",
                        platform,
                    )
                processes = json.loads(proc.stdout)
                if isinstance(processes, str):
                    processes = [processes]
                running = {str(item).casefold() for item in processes}
                for name in names:
                    if name.removesuffix(".exe").casefold() in running:
                        return ScanResult(
                            check_name,
                            "warn",
                            warn_msg.format(name=name),
                            platform,
                        )
            else:
                for name in names:
                    proc = self._run(["pgrep", "-x", name])
                    if proc.returncode == 0:
                        return ScanResult(
                            check_name,
                            "warn",
                            warn_msg.format(name=name),
                            platform,
                        )
                    if proc.returncode != 1:
                        return ScanResult(
                            check_name,
                            "skip",
                            "Could not complete the process check "
                            "(pgrep error).",
                            platform,
                        )
            return ScanResult(check_name, "ok", ok_msg, platform)
        except Exception:
            return ScanResult(
                check_name,
                "skip",
                "Could not retrieve the process list.",
                platform,
            )

    def check_cloud_sync_agents(self) -> ScanResult:
        return self._check_processes(
            names=_CLOUD_SYNC_PROCS,
            check_name="Cloud Sync Agents",
            ok_msg="No cloud sync agents processes detected.",
            warn_msg=(
                "{name} sync agent is running " + _EM_DASH
                + " weights may be uploaded to cloud."
            ),
            platform="all",
        )

    def check_screen_recording(self) -> ScanResult:
        return self._check_processes(
            names=_SCREEN_RECORDING_PROCS,
            check_name="Screen Recording",
            ok_msg="No screen recording processes detected.",
            warn_msg=(
                "{name} is running " + _EM_DASH
                + " screen may be accessible remotely."
            ),
            platform="all",
        )

    def check_remote_access(self) -> ScanResult:
        return self._check_processes(
            names=_REMOTE_ACCESS_PROCS,
            check_name="Remote Access",
            ok_msg="No remote access processes detected.",
            warn_msg=(
                "{name} is running " + _EM_DASH
                + " system may be accessible remotely."
            ),
            platform="all",
        )

    # -- Network -----------------------------------------------------------

    def check_network_exposure(self) -> ScanResult:
        """Check if engine ports are exposed on all network interfaces."""
        name = "Network Exposure"
        try:
            if sys.platform == "darwin":
                proc = self._run(["lsof", "-iTCP", "-sTCP:LISTEN", "-n", "-P"])
            elif sys.platform == "win32":
                proc = self._run(["netstat", "-ano", "-p", "tcp"])
            else:
                proc = self._run(["ss", "-tlnp"])

            if proc.returncode != 0:
                return ScanResult(
                    name,
                    "skip",
                    "Could not retrieve listening network ports.",
                    "all",
                )

            exposed: list[int] = []
            for line in (proc.stdout or "").splitlines():
                if sys.platform == "win32" and "LISTENING" not in line.upper():
                    continue
                normalized = line.replace(" ", "")
                for port in _ENGINE_PORTS:
                    patterns = (
                        f"*:{port}",
                        f"0.0.0.0:{port}",
                        f":::{port}",
                        f"[::]:{port}",
                    )
                    if any(p in normalized for p in patterns):
                        if port not in exposed:
                            exposed.append(port)

            if exposed:
                ports = ", ".join(str(p) for p in sorted(exposed))
                return ScanResult(
                    name,
                    "warn",
                    f"Engine port(s) {ports} exposed on all interfaces.",
                    "all",
                )
            return ScanResult(
                name,
                "ok",
                "No engine ports detected listening on all interfaces.",
                "all",
            )
        except Exception:
            return ScanResult(
                name,
                "skip",
                "Could not determine network exposure "
                "(netstat/lsof/ss unavailable).",
                "all",
            )

    # -- Orchestration -----------------------------------------------------

    def _get_all_checks(self) -> list[Callable[[], ScanResult]]:
        return [
            self.check_filevault,
            self.check_bitlocker,
            self.check_windows_defender,
            self.check_mdm,
            self.check_icloud_sync,
            self.check_cloud_sync_agents,
            self.check_luks,
            self.check_network_exposure,
            self.check_screen_recording,
            self.check_remote_access,
            self.check_dns,
        ]

    @staticmethod
    def _current_platform() -> str:
        if sys.platform in ("darwin", "win32"):
            return sys.platform
        return "linux"

    def run_all(self) -> list[ScanResult]:
        """Run all checks, filter to the current platform, hide 'skip'."""
        current = self._current_platform()
        results: list[ScanResult] = []
        for check_fn in self._get_all_checks():
            result = check_fn()
            if result.platform not in (current, "all"):
                continue
            if result.status == "skip":
                continue
            results.append(result)
        return results

    def run_quick(self) -> list[ScanResult]:
        """Run only critical checks: disk encryption + cloud sync agents."""
        current = self._current_platform()
        quick_checks: list[Callable[[], ScanResult]]
        if current == "darwin":
            quick_checks = [self.check_filevault, self.check_cloud_sync_agents]
        elif current == "win32":
            quick_checks = [
                self.check_bitlocker,
                self.check_windows_defender,
                self.check_cloud_sync_agents,
            ]
        else:
            quick_checks = [self.check_luks, self.check_cloud_sync_agents]

        results: list[ScanResult] = []
        for check_fn in quick_checks:
            result = check_fn()
            if result.status != "skip":
                results.append(result)
        return results


# ---------------------------------------------------------------------------
# CLI command
# ---------------------------------------------------------------------------

_RICH_ICONS = {
    "ok": "[green]\u2713[/green]",
    "warn": "[yellow]![/yellow]",
    "fail": "[red]\u2717[/red]",
    "info": "[blue]i[/blue]",
    "skip": "[dim]-[/dim]",
}


def _resolve_data_boundary_config_path() -> Path:
    env_config = os.environ.get("OPENJARVIS_CONFIG")
    if env_config:
        return Path(env_config).expanduser().resolve()
    return get_config_path()


def _load_data_boundary_config():
    """Load config without treating missing config as active."""
    root = None
    root_error = ""
    try:
        root = get_config_dir()
        config_path = _resolve_data_boundary_config_path()
    except Exception as exc:
        config_path = None
        root_error = f"{type(exc).__name__}: {exc}"

    if root_error:
        return None, root, False, "", root_error

    try:
        from openjarvis.core.config import JarvisConfig, load_config
    except Exception as exc:
        return None, root, False, f"{type(exc).__name__}: {exc}", ""

    if config_path is None or not config_path.exists():
        return JarvisConfig(), root, False, "", root_error
    try:
        return load_config(config_path), root, True, "", root_error
    except Exception as exc:
        return JarvisConfig(), root, False, f"{type(exc).__name__}: {exc}", root_error


def _render_results(results: list[ScanResult]) -> None:
    """Render scan results as a Rich table."""
    from rich.console import Console
    from rich.table import Table

    console = Console()
    console.print()
    console.print("[bold]OpenJarvis Security Scan[/bold]")
    console.print()

    table = Table(show_header=True, header_style="bold")
    table.add_column("", width=3)
    table.add_column("Check")
    table.add_column("Details")

    for r in results:
        table.add_row(_RICH_ICONS.get(r.status, "?"), r.name, r.message)

    console.print(table)

    fails = sum(1 for r in results if r.status == "fail")
    warns = sum(1 for r in results if r.status == "warn")
    console.print()
    if fails:
        console.print(f"  [red]{fails} critical issue(s) found.[/red]")
    if warns:
        console.print(
            "  [yellow]Review warnings above[/yellow] " + _EM_DASH
            + " they may not block you but deserve attention."
        )
    if not fails and not warns:
        console.print("  [green]All checks passed.[/green]")
    console.print()


def _render_data_boundary_report(
    report: DataBoundaryReport,
    *,
    show_paths: bool,
) -> None:
    from rich.console import Console
    from rich.table import Table

    console = Console()
    console.print()
    console.print("[bold]OpenJarvis Data Boundary Scan[/bold]")
    console.print(f"  Verdict: {report.verdict}")
    console.print()

    table = Table(show_header=True, header_style="bold")
    table.add_column("", width=3)
    table.add_column("Finding")
    table.add_column("Recommendation")

    for finding in report.findings:
        icon = _RICH_ICONS.get(finding.status, "?")
        style = {"fail": "red", "warn": "yellow", "info": "blue"}.get(
            finding.status,
            "white",
        )
        details = [f"[{style}]{finding.title}[/{style}]"]
        details.append(f"[dim]{finding.potential_data_path}[/dim]")
        if finding.location:
            location = finding.absolute_location if show_paths else finding.location
            details.append(f"[dim]Location: {location}[/dim]")
        table.add_row(icon, "\n".join(details), finding.recommendation)

    console.print(table)
    summary = report.summary()
    console.print()
    console.print(
        f"  [red]{summary['fail']} fail[/red], "
        f"[yellow]{summary['warn']} warning(s)[/yellow], "
        f"[blue]{summary['info']} info[/blue]"
    )
    if not show_paths:
        console.print(
            "  [dim]Absolute paths and connector basenames are redacted by "
            "default. Use --show-paths for local debugging.[/dim]"
        )
    console.print()


def _emit_data_boundary_json(
    report: DataBoundaryReport,
    *,
    show_paths: bool,
) -> None:
    click.echo(json.dumps(report.to_dict(show_paths=show_paths), indent=2))


@click.command()
@click.option("--quick", is_flag=True, default=False, help="Run only critical checks.")
@click.option("--json", "as_json", is_flag=True, default=False, help="Output as JSON.")
@click.option(
    "--data-boundaries",
    is_flag=True,
    default=False,
    help="Run application data-boundary checks instead of host checks.",
)
@click.option(
    "--strict",
    is_flag=True,
    default=False,
    help="Exit non-zero if data-boundary fail or warn findings are present.",
)
@click.option(
    "--show-paths",
    is_flag=True,
    default=False,
    help="Show absolute paths in data-boundary output.",
)
def scan(
    quick: bool,
    as_json: bool,
    data_boundaries: bool,
    strict: bool,
    show_paths: bool,
) -> None:
    """Audit your environment for privacy and security risks."""
    if data_boundaries:
        if quick:
            raise click.UsageError("--quick cannot be combined with --data-boundaries.")
        config, root, config_loaded, config_error, root_error = (
            _load_data_boundary_config()
        )
        report = build_data_boundary_report(
            config,
            root,
            config_loaded=config_loaded,
            config_error=config_error,
            root_error=root_error,
        )
        if as_json:
            _emit_data_boundary_json(report, show_paths=show_paths)
        else:
            _render_data_boundary_report(report, show_paths=show_paths)
        summary = report.summary()
        if strict and (summary["fail"] or summary["warn"]):
            raise click.exceptions.Exit(1)
        return

    if strict or show_paths:
        raise click.UsageError(
            "--strict and --show-paths are only supported with --data-boundaries."
        )

    scanner = PrivacyScanner()
    results: list[ScanResult] = scanner.run_quick() if quick else scanner.run_all()

    if as_json:
        output = [
            {
                "name": r.name,
                "status": r.status,
                "message": r.message,
                "platform": r.platform,
            }
            for r in results
        ]
        click.echo(json.dumps(output, indent=2))
        return

    if not results:
        click.echo("No applicable checks for this platform.")
        return

    _render_results(results)
