"""Tests for RaplEnergyMonitor -- mock sysfs (no real RAPL required)."""

from __future__ import annotations

import platform
from pathlib import Path
from unittest.mock import patch

import pytest

from openjarvis.telemetry.energy_rapl import (
    RaplEnergyMonitor,
    _discover_domains,
)
from tests.telemetry.energy_test_helpers import (
    assert_close_sets_uninitialized,
    assert_sample_result_basics,
)

_PLAT = "openjarvis.telemetry.energy_rapl.platform.system"
_BASE = "openjarvis.telemetry.energy_rapl._RAPL_BASE"

# The fake sysfs layout uses ``intel-rapl:0`` directory names; ``:`` is not
# allowed in Windows file names, so these tests only run on POSIX.
_NEEDS_POSIX_SYSFS = pytest.mark.skipif(
    platform.system() == "Windows",
    reason="fake sysfs uses ':' in directory names, which Windows forbids",
)


# ---------------------------------------------------------------------------
# Helpers: build a fake sysfs directory
# ---------------------------------------------------------------------------


def _create_rapl_domain(
    base: Path,
    name: str,
    dir_name: str,
    energy_uj: int = 100000,
    max_energy_uj: int = 262143328850,
) -> Path:
    """Create a single RAPL domain directory with required files."""
    domain_dir = base / dir_name
    domain_dir.mkdir(parents=True, exist_ok=True)
    (domain_dir / "name").write_text(name)
    (domain_dir / "energy_uj").write_text(str(energy_uj))
    (domain_dir / "max_energy_range_uj").write_text(str(max_energy_uj))
    return domain_dir


def _build_fake_sysfs(tmp_path: Path) -> Path:
    """Build a fake /sys/class/powercap/intel-rapl tree.

    Creates:
      intel-rapl:0/          (package-0)
      intel-rapl:0/intel-rapl:0:0/  (dram)
    """
    rapl_base = tmp_path / "intel-rapl"
    rapl_base.mkdir()

    _create_rapl_domain(
        rapl_base,
        "package-0",
        "intel-rapl:0",
        energy_uj=500000,
        max_energy_uj=262143328850,
    )
    _create_rapl_domain(
        rapl_base,
        "dram",
        "intel-rapl:0/intel-rapl:0:0",
        energy_uj=100000,
        max_energy_uj=65535999603,
    )
    return rapl_base


# ---------------------------------------------------------------------------
# Tests: available()
# ---------------------------------------------------------------------------


class TestAvailable:
    def test_available_false_on_non_linux(self):
        with patch(_PLAT, return_value="Darwin"):
            assert RaplEnergyMonitor.available() is False

    def test_available_false_when_no_sysfs(self):
        with (
            patch(_PLAT, return_value="Linux"),
            patch(_BASE, Path("/nonexistent")),
        ):
            assert RaplEnergyMonitor.available() is False


# ---------------------------------------------------------------------------
# Tests: energy_method()
# ---------------------------------------------------------------------------


class TestEnergyMethod:
    def test_returns_rapl(self):
        monitor = RaplEnergyMonitor.__new__(RaplEnergyMonitor)
        assert monitor.energy_method() == "rapl"


# ---------------------------------------------------------------------------
# Tests: domain discovery
# ---------------------------------------------------------------------------


@_NEEDS_POSIX_SYSFS
class TestDomainDiscovery:
    def test_discovers_domains_from_sysfs(self, tmp_path):
        rapl_base = _build_fake_sysfs(tmp_path)
        domains = _discover_domains(rapl_base)

        assert len(domains) == 2
        names = [d.name for d in domains]
        assert "package-0" in names
        assert "dram" in names

    def test_discovers_no_domains_from_empty_dir(self, tmp_path):
        rapl_base = tmp_path / "intel-rapl"
        rapl_base.mkdir()
        domains = _discover_domains(rapl_base)
        assert len(domains) == 0

    def test_discovers_no_domains_from_nonexistent_dir(self):
        domains = _discover_domains(Path("/nonexistent/intel-rapl"))
        assert len(domains) == 0


# ---------------------------------------------------------------------------
# Tests: sample() normal counter delta
# ---------------------------------------------------------------------------


@_NEEDS_POSIX_SYSFS
class TestSampleNormalDelta:
    def test_normal_counter_delta(self, tmp_path):
        """Start reading, then update energy files, verify delta."""
        rapl_base = _build_fake_sysfs(tmp_path)

        with patch(_PLAT, return_value="Linux"):
            monitor = RaplEnergyMonitor(
                poll_interval_ms=50,
                rapl_base=rapl_base,
            )
            assert monitor._initialized is True
            assert len(monitor._domains) == 2

        # Set start values
        pkg_energy = rapl_base / "intel-rapl:0" / "energy_uj"
        dram_energy = rapl_base / "intel-rapl:0" / "intel-rapl:0:0" / "energy_uj"
        pkg_energy.write_text("500000")
        dram_energy.write_text("100000")

        with monitor.sample() as result:
            # Simulate energy consumption during block
            pkg_energy.write_text("600000")
            dram_energy.write_text("120000")

        # package delta: 600000 - 500000 = 100000 uJ = 0.1 J (cpu)
        # dram delta: 120000 - 100000 = 20000 uJ = 0.02 J
        # total: 120000 uJ = 0.12 J
        assert result.cpu_energy_joules == pytest.approx(100000 / 1e6)
        assert result.dram_energy_joules == pytest.approx(20000 / 1e6)
        assert result.energy_joules == pytest.approx(120000 / 1e6)
        assert_sample_result_basics(result, vendor="cpu_rapl", energy_method="rapl")


# ---------------------------------------------------------------------------
# Tests: sample() counter wrap-around
# ---------------------------------------------------------------------------


@_NEEDS_POSIX_SYSFS
class TestSampleWrapAround:
    def test_counter_wrap_around(self, tmp_path):
        """When end < start, uses max_energy_range_uj."""
        rapl_base = tmp_path / "intel-rapl"
        rapl_base.mkdir()

        max_energy = 1000000
        _create_rapl_domain(
            rapl_base,
            "package-0",
            "intel-rapl:0",
            energy_uj=900000,
            max_energy_uj=max_energy,
        )

        with patch(_PLAT, return_value="Linux"):
            monitor = RaplEnergyMonitor(
                poll_interval_ms=50,
                rapl_base=rapl_base,
            )
            assert monitor._initialized is True

        pkg_energy = rapl_base / "intel-rapl:0" / "energy_uj"
        pkg_energy.write_text("900000")

        with monitor.sample() as result:
            # Counter wraps: end=200000 < start=900000
            pkg_energy.write_text("200000")

        # wrap = (max - start) + end = 100000 + 200000 = 300000 uJ
        expected_uj = (max_energy - 900000) + 200000
        assert result.energy_joules == pytest.approx(expected_uj / 1e6)
        assert result.cpu_energy_joules == pytest.approx(
            expected_uj / 1e6,
        )


# ---------------------------------------------------------------------------
# Tests: sample() domain categorization
# ---------------------------------------------------------------------------


@_NEEDS_POSIX_SYSFS
class TestSampleDomainCategorization:
    def test_package_domains_categorized_as_cpu(self, tmp_path):
        rapl_base = _build_fake_sysfs(tmp_path)

        with patch(_PLAT, return_value="Linux"):
            monitor = RaplEnergyMonitor(
                poll_interval_ms=50,
                rapl_base=rapl_base,
            )

        # Set start values
        pkg_energy = rapl_base / "intel-rapl:0" / "energy_uj"
        dram_energy = rapl_base / "intel-rapl:0" / "intel-rapl:0:0" / "energy_uj"
        pkg_energy.write_text("1000")
        dram_energy.write_text("2000")

        with monitor.sample() as result:
            pkg_energy.write_text("5000")
            dram_energy.write_text("3000")

        # package-0 delta (4000 uJ) -> cpu_energy_joules
        assert result.cpu_energy_joules == pytest.approx(4000 / 1e6)
        # dram delta (1000 uJ) -> dram_energy_joules
        assert result.dram_energy_joules == pytest.approx(1000 / 1e6)


# ---------------------------------------------------------------------------
# Tests: close()
# ---------------------------------------------------------------------------


@_NEEDS_POSIX_SYSFS
class TestClose:
    def test_close_clears_domains(self, tmp_path):
        rapl_base = _build_fake_sysfs(tmp_path)

        with patch(_PLAT, return_value="Linux"):
            monitor = RaplEnergyMonitor(
                poll_interval_ms=50,
                rapl_base=rapl_base,
            )
            assert len(monitor._domains) == 2
            assert monitor._initialized is True

        assert_close_sets_uninitialized(monitor)
        assert monitor._domains == []


# ---------------------------------------------------------------------------
# Tests: hierarchy anti-double-counting (package + core + uncore + dram)
# ---------------------------------------------------------------------------


@_NEEDS_POSIX_SYSFS
class TestHierarchyNoDoubleCounting:
    def test_package_subdomains_core_and_uncore_not_double_counted(self, tmp_path):
        """core and uncore are inside package-0; only package-0 + dram sum."""
        rapl_base = tmp_path / "intel-rapl"
        rapl_base.mkdir()

        pkg = _create_rapl_domain(
            rapl_base, "package-0", "intel-rapl:0", energy_uj=500_000
        )
        core = _create_rapl_domain(
            rapl_base, "core", "intel-rapl:0/intel-rapl:0:0", energy_uj=300_000
        )
        uncore = _create_rapl_domain(
            rapl_base, "uncore", "intel-rapl:0/intel-rapl:0:1", energy_uj=50_000
        )
        dram = _create_rapl_domain(
            rapl_base, "dram", "intel-rapl:0/intel-rapl:0:2", energy_uj=100_000
        )

        with patch(_PLAT, return_value="Linux"):
            monitor = RaplEnergyMonitor(poll_interval_ms=50, rapl_base=rapl_base)

        by_id = {d.domain_id: d for d in monitor._domains}
        assert by_id["intel-rapl:0"].parent_id is None
        assert by_id["intel-rapl:0/intel-rapl:0:0"].parent_id == "intel-rapl:0"
        assert by_id["intel-rapl:0/intel-rapl:0:1"].parent_id == "intel-rapl:0"
        assert by_id["intel-rapl:0/intel-rapl:0:2"].parent_id == "intel-rapl:0"

        with monitor.sample() as result:
            (pkg / "energy_uj").write_text("600000")  # +100_000 uJ
            (core / "energy_uj").write_text("370000")  # +70_000 uJ (inside pkg)
            (uncore / "energy_uj").write_text("65000")  # +15_000 uJ (inside pkg)
            (dram / "energy_uj").write_text("120000")  # +20_000 uJ (external)

        assert result.cpu_energy_joules == pytest.approx(100_000 / 1e6)
        assert result.dram_energy_joules == pytest.approx(20_000 / 1e6)
        assert result.energy_joules == pytest.approx(120_000 / 1e6)
        assert result.soc_energy_joules == 0.0

    def test_orphan_core_and_uncore_counted_when_parent_package_absent(self, tmp_path):
        """If parent package-0 lacks energy_uj, core/uncore fall back to CPU."""
        rapl_base = tmp_path / "intel-rapl"
        pkg_dir = rapl_base / "intel-rapl:0"
        pkg_dir.mkdir(parents=True)
        (pkg_dir / "name").write_text("package-0")

        core = _create_rapl_domain(
            rapl_base, "core", "intel-rapl:0/intel-rapl:0:0", energy_uj=300_000
        )
        uncore = _create_rapl_domain(
            rapl_base, "uncore", "intel-rapl:0/intel-rapl:0:1", energy_uj=50_000
        )
        dram = _create_rapl_domain(
            rapl_base, "dram", "intel-rapl:0/intel-rapl:0:2", energy_uj=100_000
        )

        with patch(_PLAT, return_value="Linux"):
            monitor = RaplEnergyMonitor(poll_interval_ms=50, rapl_base=rapl_base)

        with monitor.sample() as result:
            (core / "energy_uj").write_text("370000")  # +70_000 uJ
            (uncore / "energy_uj").write_text("65000")  # +15_000 uJ
            (dram / "energy_uj").write_text("120000")  # +20_000 uJ

        assert result.cpu_energy_joules == pytest.approx(85_000 / 1e6)
        assert result.dram_energy_joules == pytest.approx(20_000 / 1e6)
        assert result.energy_joules == pytest.approx(105_000 / 1e6)


# ---------------------------------------------------------------------------
# Tests: platform psys domain handling
# ---------------------------------------------------------------------------


@_NEEDS_POSIX_SYSFS
class TestPsysDomainHandling:
    def test_psys_not_summed_on_top_of_package_and_dram(self, tmp_path):
        """psys subsumes package + dram; never add it to CPU or total."""
        rapl_base = tmp_path / "intel-rapl"
        rapl_base.mkdir()

        pkg = _create_rapl_domain(
            rapl_base, "package-0", "intel-rapl:0", energy_uj=500_000
        )
        core = _create_rapl_domain(
            rapl_base, "core", "intel-rapl:0/intel-rapl:0:0", energy_uj=300_000
        )
        dram = _create_rapl_domain(
            rapl_base, "dram", "intel-rapl:0/intel-rapl:0:1", energy_uj=100_000
        )
        psys = _create_rapl_domain(
            rapl_base, "psys", "intel-rapl:1", energy_uj=1_000_000
        )

        with patch(_PLAT, return_value="Linux"):
            monitor = RaplEnergyMonitor(poll_interval_ms=50, rapl_base=rapl_base)

        with monitor.sample() as result:
            (pkg / "energy_uj").write_text("600000")  # +100_000 uJ
            (core / "energy_uj").write_text("370000")  # +70_000 uJ
            (dram / "energy_uj").write_text("120000")  # +20_000 uJ
            (psys / "energy_uj").write_text("1150000")  # +150_000 uJ

        assert result.cpu_energy_joules == pytest.approx(100_000 / 1e6)
        assert result.dram_energy_joules == pytest.approx(20_000 / 1e6)
        assert result.energy_joules == pytest.approx(120_000 / 1e6)
        assert result.soc_energy_joules == pytest.approx(150_000 / 1e6)
        if result.duration_seconds > 0:
            assert result.soc_power_watts == pytest.approx(
                result.soc_energy_joules / result.duration_seconds
            )

    def test_unwired_zero_psys_preserves_package_and_dram(self, tmp_path):
        """A stuck-at-zero psys sensor must not zero out energy_joules."""
        rapl_base = tmp_path / "intel-rapl"
        rapl_base.mkdir()

        pkg = _create_rapl_domain(
            rapl_base, "package-0", "intel-rapl:0", energy_uj=500_000
        )
        dram = _create_rapl_domain(
            rapl_base, "dram", "intel-rapl:0/intel-rapl:0:0", energy_uj=100_000
        )
        _create_rapl_domain(rapl_base, "psys", "intel-rapl:1", energy_uj=0)

        with patch(_PLAT, return_value="Linux"):
            monitor = RaplEnergyMonitor(poll_interval_ms=50, rapl_base=rapl_base)

        with monitor.sample() as result:
            (pkg / "energy_uj").write_text("600000")
            (dram / "energy_uj").write_text("120000")

        assert result.cpu_energy_joules == pytest.approx(100_000 / 1e6)
        assert result.dram_energy_joules == pytest.approx(20_000 / 1e6)
        assert result.energy_joules == pytest.approx(120_000 / 1e6)
        assert result.soc_energy_joules == 0.0

    def test_psys_only_system_uses_psys_for_total(self, tmp_path):
        """When only psys is exposed, energy_joules falls back to psys."""
        rapl_base = tmp_path / "intel-rapl"
        rapl_base.mkdir()

        psys = _create_rapl_domain(
            rapl_base, "psys", "intel-rapl:0", energy_uj=1_000_000
        )

        with patch(_PLAT, return_value="Linux"):
            monitor = RaplEnergyMonitor(poll_interval_ms=50, rapl_base=rapl_base)

        with monitor.sample() as result:
            (psys / "energy_uj").write_text("1150000")  # +150_000 uJ

        assert result.cpu_energy_joules == 0.0
        assert result.dram_energy_joules == 0.0
        assert result.energy_joules == pytest.approx(150_000 / 1e6)
        assert result.soc_energy_joules == pytest.approx(150_000 / 1e6)


# ---------------------------------------------------------------------------
# Tests: multi-socket non-collision
# ---------------------------------------------------------------------------


@_NEEDS_POSIX_SYSFS
class TestMultiSocketDomains:
    def test_dual_socket_dram_and_packages_do_not_overwrite(self, tmp_path):
        """Two sockets with identically named 'dram'/'core' subdomains sum cleanly."""
        rapl_base = tmp_path / "intel-rapl"
        rapl_base.mkdir()

        # Socket 0
        pkg0 = _create_rapl_domain(
            rapl_base, "package-0", "intel-rapl:0", energy_uj=500_000
        )
        core0 = _create_rapl_domain(
            rapl_base, "core", "intel-rapl:0/intel-rapl:0:0", energy_uj=300_000
        )
        dram0 = _create_rapl_domain(
            rapl_base, "dram", "intel-rapl:0/intel-rapl:0:1", energy_uj=100_000
        )

        # Socket 1
        pkg1 = _create_rapl_domain(
            rapl_base, "package-1", "intel-rapl:1", energy_uj=400_000
        )
        core1 = _create_rapl_domain(
            rapl_base, "core", "intel-rapl:1/intel-rapl:1:0", energy_uj=200_000
        )
        dram1 = _create_rapl_domain(
            rapl_base, "dram", "intel-rapl:1/intel-rapl:1:1", energy_uj=80_000
        )

        with patch(_PLAT, return_value="Linux"):
            monitor = RaplEnergyMonitor(poll_interval_ms=50, rapl_base=rapl_base)

        readings = monitor._read_all()
        assert len(readings) == 6
        assert "intel-rapl:0/intel-rapl:0:1" in readings
        assert "intel-rapl:1/intel-rapl:1:1" in readings

        with monitor.sample() as result:
            (pkg0 / "energy_uj").write_text("600000")  # +100_000 uJ
            (core0 / "energy_uj").write_text("370000")  # +70_000 uJ (inside pkg0)
            (dram0 / "energy_uj").write_text("120000")  # +20_000 uJ
            (pkg1 / "energy_uj").write_text("480000")  # +80_000 uJ
            (core1 / "energy_uj").write_text("255000")  # +55_000 uJ (inside pkg1)
            (dram1 / "energy_uj").write_text("95000")  # +15_000 uJ

        assert result.cpu_energy_joules == pytest.approx(180_000 / 1e6)
        assert result.dram_energy_joules == pytest.approx(35_000 / 1e6)
        assert result.energy_joules == pytest.approx(215_000 / 1e6)


# ---------------------------------------------------------------------------
# Tests: exact integer microjoule deltas and wrap-around edge cases
# ---------------------------------------------------------------------------


class TestExactIntegerDeltas:
    def test_compute_delta_returns_exact_int_above_float_precision(self):
        """Deltas stay exact ints even beyond IEEE-754 float64 2**53 limit."""
        big = 1 << 53
        start = {
            "intel-rapl:0": (big + 10, 1 << 54),
            "intel-rapl:1": ((1 << 54) - 7, 1 << 54),
        }
        end = {
            "intel-rapl:0": (big + 13, 1 << 54),
            "intel-rapl:1": (11, 1 << 54),
        }

        deltas = RaplEnergyMonitor._compute_delta(start, end)
        assert deltas == {"intel-rapl:0": 3, "intel-rapl:1": 18}
        assert all(type(v) is int for v in deltas.values())

    def test_compute_delta_wrap_guards_against_invalid_max_and_missing_start(self):
        """Invalid max_energy_uj or missing start key never yields negative/bogus uJ."""
        start = {
            "intel-rapl:0": (900_000, 0),
            "intel-rapl:1": (900_000, 500_000),  # max < start
        }
        end = {
            "intel-rapl:0": (200_000, 0),
            "intel-rapl:1": (100_000, 500_000),
            "intel-rapl:2": (750_000, 1_000_000),  # missing in start
        }

        deltas = RaplEnergyMonitor._compute_delta(start, end)
        assert deltas == {"intel-rapl:0": 0, "intel-rapl:1": 0}
        assert "intel-rapl:2" not in deltas

    @_NEEDS_POSIX_SYSFS
    def test_dual_socket_simultaneous_wrap_around_exact_sum(self, tmp_path):
        """Exact integer accumulation across simultaneous package & DRAM wraps."""
        rapl_base = tmp_path / "intel-rapl"
        rapl_base.mkdir()

        pkg0 = _create_rapl_domain(
            rapl_base,
            "package-0",
            "intel-rapl:0",
            energy_uj=999_990,
            max_energy_uj=1_000_000,
        )
        dram0 = _create_rapl_domain(
            rapl_base,
            "dram",
            "intel-rapl:0/intel-rapl:0:0",
            energy_uj=100_000,
            max_energy_uj=1_000_000,
        )
        pkg1 = _create_rapl_domain(
            rapl_base,
            "package-1",
            "intel-rapl:1",
            energy_uj=200_000,
            max_energy_uj=1_000_000,
        )
        dram1 = _create_rapl_domain(
            rapl_base,
            "dram",
            "intel-rapl:1/intel-rapl:1:0",
            energy_uj=999_950,
            max_energy_uj=1_000_000,
        )

        with patch(_PLAT, return_value="Linux"):
            monitor = RaplEnergyMonitor(poll_interval_ms=50, rapl_base=rapl_base)

        with monitor.sample() as result:
            (pkg0 / "energy_uj").write_text("40")  # wrap: 10 + 40 = 50 uJ
            (dram0 / "energy_uj").write_text("100025")  # +25 uJ
            (pkg1 / "energy_uj").write_text("200075")  # +75 uJ
            (dram1 / "energy_uj").write_text("50")  # wrap: 50 + 50 = 100 uJ

        # Exact integer microjoule sums: cpu = 125 uJ, dram = 125 uJ, total = 250 uJ
        assert result.cpu_energy_joules == 125 / 1_000_000
        assert result.dram_energy_joules == 125 / 1_000_000
        assert result.energy_joules == 250 / 1_000_000
