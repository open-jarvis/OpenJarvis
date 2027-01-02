"""CPU RAPL energy monitor — reads Intel/AMD RAPL counters from sysfs."""

from __future__ import annotations

import logging
import platform
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Dict, Generator, List, Optional, Tuple

from openjarvis.telemetry.energy_monitor import (
    EnergyMonitor,
    EnergySample,
    EnergyVendor,
)

logger = logging.getLogger(__name__)

_RAPL_BASE = Path("/sys/class/powercap/intel-rapl")
_UJ_PER_JOULE = 1_000_000


def _is_dram_domain(name: str) -> bool:
    """Return True if a RAPL domain name refers to a DRAM power plane."""
    return "dram" in name.lower()


def _is_psys_domain(name: str) -> bool:
    """Return True if a RAPL domain name refers to the platform (psys) domain."""
    lower = name.lower()
    return lower == "psys" or lower.startswith(("psys-", "psys_", "psys:"))


class RaplDomain:
    """A single RAPL power domain (e.g., intel-rapl:0, intel-rapl:0:0)."""

    def __init__(
        self,
        path: Path,
        domain_id: Optional[str] = None,
        parent_id: Optional[str] = None,
    ) -> None:
        self.path = path
        self.domain_id = domain_id if domain_id is not None else path.name
        self.parent_id = parent_id
        self.name = self._read_name()
        self.max_energy_uj = self._read_max_energy()

    def _read_name(self) -> str:
        name_file = self.path / "name"
        try:
            return name_file.read_text().strip()
        except (OSError, PermissionError) as exc:
            logger.debug("Failed to read RAPL domain name: %s", exc)
            return self.path.name

    def _read_max_energy(self) -> int:
        max_file = self.path / "max_energy_range_uj"
        try:
            return int(max_file.read_text().strip())
        except (OSError, PermissionError, ValueError) as exc:
            logger.debug("Failed to read RAPL max energy: %s", exc)
            return 0

    def read_energy_uj(self) -> int:
        """Read the current energy counter value in microjoules."""
        energy_file = self.path / "energy_uj"
        try:
            return int(energy_file.read_text().strip())
        except (OSError, PermissionError, ValueError) as exc:
            logger.debug("Failed to read RAPL energy: %s", exc)
            return 0


def _discover_domains(base: Optional[Path] = None) -> List[RaplDomain]:
    """Discover all RAPL domains under the sysfs powercap tree."""
    if base is None:
        base = _RAPL_BASE
    domains: List[RaplDomain] = []
    if not base.is_dir():
        return domains

    # Find top-level intel-rapl:N directories
    for entry in sorted(base.iterdir()):
        if entry.is_dir() and entry.name.startswith("intel-rapl:"):
            entry_id = entry.relative_to(base).as_posix()
            energy_file = entry / "energy_uj"
            if energy_file.exists():
                domains.append(RaplDomain(entry, domain_id=entry_id, parent_id=None))

            # Check for sub-domains (e.g., intel-rapl:0:0 for core/uncore/dram)
            for sub in sorted(entry.iterdir()):
                if sub.is_dir() and sub.name.startswith("intel-rapl:"):
                    sub_energy = sub / "energy_uj"
                    if sub_energy.exists():
                        sub_id = sub.relative_to(base).as_posix()
                        domains.append(
                            RaplDomain(sub, domain_id=sub_id, parent_id=entry_id)
                        )

    return domains


class RaplEnergyMonitor(EnergyMonitor):
    """CPU energy monitor reading Intel RAPL counters from sysfs.

    No external dependencies — reads directly from
    ``/sys/class/powercap/intel-rapl/``.  Handles counter wrap-around
    using ``max_energy_range_uj``.
    """

    def __init__(
        self,
        poll_interval_ms: int = 50,
        rapl_base: Optional[Path] = None,
    ) -> None:
        self._poll_interval_ms = poll_interval_ms
        self._rapl_base = rapl_base if rapl_base is not None else _RAPL_BASE
        self._domains: List[RaplDomain] = []
        self._initialized = False

        if platform.system() == "Linux":
            try:
                self._domains = _discover_domains(self._rapl_base)
                self._initialized = len(self._domains) > 0
            except Exception as exc:
                logger.debug("RAPL monitor initialization failed: %s", exc)
                self._initialized = False

    @staticmethod
    def available() -> bool:
        if platform.system() != "Linux":
            return False
        return _RAPL_BASE.is_dir() and len(_discover_domains(_RAPL_BASE)) > 0

    def vendor(self) -> EnergyVendor:
        return EnergyVendor.CPU_RAPL

    def energy_method(self) -> str:
        return "rapl"

    def _read_all(self) -> Dict[str, Tuple[int, int]]:
        """Read (energy_uj, max_energy_uj) for all domains, keyed by domain ID."""
        readings: Dict[str, Tuple[int, int]] = {}
        for domain in self._domains:
            readings[domain.domain_id] = (
                domain.read_energy_uj(),
                domain.max_energy_uj,
            )
        return readings

    @staticmethod
    def _compute_delta(
        start: Dict[str, Tuple[int, int]],
        end: Dict[str, Tuple[int, int]],
    ) -> Dict[str, int]:
        """Compute exact integer microjoule deltas, handling wrap-around."""
        deltas: Dict[str, int] = {}
        for domain_id, (end_uj, end_max_uj) in end.items():
            if domain_id not in start:
                continue
            start_uj, start_max_uj = start[domain_id]
            max_uj = end_max_uj or start_max_uj
            if start_uj < 0 or end_uj < 0:
                delta = 0
            elif end_uj >= start_uj:
                delta = end_uj - start_uj
            elif max_uj >= start_uj:
                # Counter wrapped around at max_energy_range_uj
                delta = (max_uj - start_uj) + end_uj
            else:
                delta = 0
            deltas[domain_id] = delta
        return deltas

    def _aggregate_deltas_uj(
        self,
        deltas_uj: Dict[str, int],
    ) -> Tuple[int, int, int, int]:
        """Aggregate per-domain microjoule deltas without double-counting.

        Intel/AMD RAPL exposes a hierarchical powercap tree:

        - ``package-*`` (top-level ``intel-rapl:N``) already includes its
          ``core`` (PP0) and ``uncore`` (PP1) sub-domains (``intel-rapl:N:M``).
          Non-DRAM sub-domains are therefore skipped whenever their parent
          domain is present.
        - ``dram`` is a separate memory power plane outside the CPU package
          (even though sysfs mounts it under ``intel-rapl:N/``), so all
          ``dram`` domains are summed across sockets.
        - ``psys`` (top-level platform domain) subsumes ``package-*`` and
          ``dram`` (plus other platform rails). It is never added to CPU
          energy or summed on top of ``package-* + dram``; instead it is
          returned separately as platform/SoC energy and used as the total
          only when no component domains are present.

        Returns ``(total_uj, cpu_uj, dram_uj, psys_uj)`` as exact integers.
        """
        domains_by_id = {d.domain_id: d for d in self._domains}

        cpu_uj = 0
        dram_uj = 0
        psys_uj = 0
        has_component_domain = False

        for domain in self._domains:
            delta = deltas_uj.get(domain.domain_id, 0)
            if _is_dram_domain(domain.name):
                dram_uj += delta
                has_component_domain = True
            elif _is_psys_domain(domain.name):
                psys_uj += delta
            else:
                parent = (
                    domains_by_id.get(domain.parent_id)
                    if domain.parent_id is not None
                    else None
                )
                if (
                    parent is not None
                    and parent.domain_id in deltas_uj
                    and not _is_psys_domain(parent.name)
                ):
                    # Sub-domain (e.g., core, uncore) is already accounted for
                    # by its parent package domain.
                    continue
                cpu_uj += delta
                has_component_domain = True

        total_uj = (cpu_uj + dram_uj) if has_component_domain else psys_uj
        return total_uj, cpu_uj, dram_uj, psys_uj

    @contextmanager
    def sample(self) -> Generator[EnergySample, None, None]:
        result = EnergySample(
            vendor=EnergyVendor.CPU_RAPL.value,
            device_name="CPU (RAPL)",
            device_count=len(self._domains),
            energy_method=self.energy_method(),
        )

        if not self._initialized:
            t_start = time.monotonic()
            yield result
            result.duration_seconds = time.monotonic() - t_start
            return

        start_readings = self._read_all()
        t_start = time.monotonic()

        yield result

        wall = time.monotonic() - t_start
        end_readings = self._read_all()

        deltas_uj = self._compute_delta(start_readings, end_readings)
        total_uj, cpu_uj, dram_uj, psys_uj = self._aggregate_deltas_uj(deltas_uj)

        result.energy_joules = total_uj / _UJ_PER_JOULE
        result.cpu_energy_joules = cpu_uj / _UJ_PER_JOULE
        result.dram_energy_joules = dram_uj / _UJ_PER_JOULE
        if psys_uj > 0:
            result.soc_energy_joules = psys_uj / _UJ_PER_JOULE
        result.duration_seconds = wall
        if wall > 0:
            result.mean_power_watts = result.energy_joules / wall
            if psys_uj > 0:
                result.soc_power_watts = result.soc_energy_joules / wall

    def close(self) -> None:
        self._domains = []
        self._initialized = False


__all__ = ["RaplEnergyMonitor"]
