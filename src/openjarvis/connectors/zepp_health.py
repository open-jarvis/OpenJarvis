"""Zepp / Amazfit connector -- smartwatch health data via the local Apple Health export.

Zepp Health (Amazfit) exposes no public API for consumer health data, so the
supported, cloud-free path is:

1. The Zepp app on iOS syncs sleep, steps, heart rate, blood oxygen, stress,
   weight and workouts into Apple Health.
2. The user exports Apple Health and drops ``export.xml`` where the Apple
   Health connector already looks for it
   (``~/.openjarvis/connectors/apple_health_export/export.xml``).

This connector streams that export, keeps only records whose ``sourceName``
belongs to Zepp, and ingests them under ``source="zepp_health"`` so Zepp data
is queryable separately from everything else Apple Health holds.

The connector is optional and off-switchable: set ``OPENJARVIS_ZEPP_HEALTH``
to ``0``/``false``/``off`` to disable it (``is_connected()`` then returns
False and ``sync()`` yields nothing, leaving the rest of the system
unchanged).  ``OPENJARVIS_ZEPP_HEALTH_EXPORT`` overrides the export path so a
Gadgetbridge / Health export placed anywhere can be pointed at.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import xml.etree.ElementTree as ET
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

from openjarvis.connectors._stubs import BaseConnector, Document, SyncStatus
from openjarvis.connectors.apple_health import (
    _day_key,
    _format_duration,
    _is_before_since,
    _parse_health_date,
)
from openjarvis.core.config import DEFAULT_CONFIG_DIR
from openjarvis.core.registry import ConnectorRegistry

logger = logging.getLogger(__name__)

_DEFAULT_EXPORT_PATH = str(
    DEFAULT_CONFIG_DIR / "connectors" / "apple_health_export" / "export.xml"
)

# Apple Health ``Record/@type`` values we care about.
_STEP_COUNT = "HKQuantityTypeIdentifierStepCount"
_SLEEP_ANALYSIS = "HKCategoryTypeIdentifierSleepAnalysis"
_HEART_RATE = "HKQuantityTypeIdentifierHeartRate"
_RESTING_HEART_RATE = "HKQuantityTypeIdentifierRestingHeartRate"
_OXYGEN_SATURATION = "HKQuantityTypeIdentifierOxygenSaturation"
_BODY_MASS = "HKQuantityTypeIdentifierBodyMass"
_ACTIVE_ENERGY = "HKQuantityTypeIdentifierActiveEnergyBurned"

# ``Record/@sourceName`` fragments that identify the Zepp / Amazfit app.
_ZEPP_SOURCE_MARKERS = ("zepp", "amazfit", "huami")


def _enabled() -> bool:
    """Return True unless the connector was explicitly disabled."""
    raw = os.environ.get("OPENJARVIS_ZEPP_HEALTH", "").strip().lower()
    if not raw:
        return True
    return raw not in {"0", "false", "off", "no", "disabled"}


def _is_zepp_source(source_name: str) -> bool:
    """Return True when *source_name* was written by a Zepp / Amazfit app."""
    lowered = (source_name or "").lower()
    return any(marker in lowered for marker in _ZEPP_SOURCE_MARKERS)


def _to_float(value: Any) -> Optional[float]:
    """Parse an XML attribute into a float, returning None when invalid."""
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


@ConnectorRegistry.register("zepp_health")
class ZeppHealthConnector(BaseConnector):
    """Sync health data written by the Zepp / Amazfit app to Apple Health."""

    connector_id = "zepp_health"
    display_name = "Zepp / Amazfit (via Apple Health)"
    auth_type = "local"
    indexed_sources = ("zepp_health",)

    def __init__(self, *, export_path: Optional[str] = None) -> None:
        self._export_path = Path(
            export_path
            or os.environ.get("OPENJARVIS_ZEPP_HEALTH_EXPORT", "")
            or _DEFAULT_EXPORT_PATH
        )
        self._status = SyncStatus()

    # ------------------------------------------------------------------
    # BaseConnector interface
    # ------------------------------------------------------------------

    def is_connected(self) -> bool:
        return _enabled() and self._export_path.exists()

    def disconnect(self) -> None:
        # Local connector -- nothing to revoke.
        pass

    def sync(
        self, *, since: Optional[datetime] = None, cursor: Optional[str] = None
    ) -> Iterator[Document]:
        """Yield Zepp Documents parsed from the Apple Health export."""
        if not _enabled():
            logger.info("zepp_health disabled via OPENJARVIS_ZEPP_HEALTH")
            return
        if not self._export_path.exists():
            self._status.state = "error"
            self._status.error = f"export not found: {self._export_path}"
            return

        self._status.state = "syncing"
        try:
            yield from self._sync_export_xml(since=since)
            self._status.state = "idle"
            self._status.last_sync = datetime.now()
        except Exception as exc:
            self._status.state = "error"
            self._status.error = str(exc)
            raise

    def sync_status(self) -> SyncStatus:
        return self._status

    # ------------------------------------------------------------------
    # Export XML parsing
    # ------------------------------------------------------------------

    def _sync_export_xml(
        self, *, since: Optional[datetime] = None
    ) -> Iterator[Document]:
        """Stream-parse the export, keeping only Zepp-sourced records."""
        steps_by_day: Dict[str, float] = defaultdict(float)
        sleep_by_day: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        hr_by_day: Dict[str, List[float]] = defaultdict(list)
        resting_hr_by_day: Dict[str, List[float]] = defaultdict(list)
        spo2_by_day: Dict[str, List[float]] = defaultdict(list)
        weight_by_day: Dict[str, List[float]] = defaultdict(list)
        energy_by_day: Dict[str, float] = defaultdict(float)
        workouts: List[Dict[str, Any]] = []

        for _event, elem in ET.iterparse(str(self._export_path), events=("end",)):
            tag = elem.tag

            if tag == "Record":
                if not _is_zepp_source(elem.get("sourceName", "")):
                    elem.clear()
                    continue

                rec_type = elem.get("type", "")
                start_str = elem.get("startDate", "")
                if not start_str:
                    elem.clear()
                    continue

                try:
                    start_dt = _parse_health_date(start_str)
                except (ValueError, TypeError):
                    elem.clear()
                    continue

                if _is_before_since(start_dt, since):
                    elem.clear()
                    continue

                day = _day_key(start_dt)

                if rec_type == _STEP_COUNT:
                    val = _to_float(elem.get("value"))
                    if val is not None:
                        steps_by_day[day] += val

                elif rec_type == _SLEEP_ANALYSIS:
                    end_str = elem.get("endDate", start_str)
                    try:
                        end_dt = _parse_health_date(end_str)
                    except (ValueError, TypeError):
                        end_dt = start_dt
                    sleep_by_day[day].append(
                        {
                            "start": start_str,
                            "end": end_str,
                            "value": elem.get("value", ""),
                            "duration_seconds": (end_dt - start_dt).total_seconds(),
                        }
                    )

                elif rec_type == _HEART_RATE:
                    val = _to_float(elem.get("value"))
                    if val is not None:
                        hr_by_day[day].append(val)

                elif rec_type == _RESTING_HEART_RATE:
                    val = _to_float(elem.get("value"))
                    if val is not None:
                        resting_hr_by_day[day].append(val)

                elif rec_type == _OXYGEN_SATURATION:
                    val = _to_float(elem.get("value"))
                    if val is not None:
                        spo2_by_day[day].append(val)

                elif rec_type == _BODY_MASS:
                    val = _to_float(elem.get("value"))
                    if val is not None:
                        weight_by_day[day].append(val)

                elif rec_type == _ACTIVE_ENERGY:
                    val = _to_float(elem.get("value"))
                    if val is not None:
                        energy_by_day[day] += val

                elem.clear()

            elif tag == "Workout":
                if not _is_zepp_source(elem.get("sourceName", "")):
                    elem.clear()
                    continue

                start_str = elem.get("startDate", "")
                if not start_str:
                    elem.clear()
                    continue

                try:
                    start_dt = _parse_health_date(start_str)
                except (ValueError, TypeError):
                    elem.clear()
                    continue

                if _is_before_since(start_dt, since):
                    elem.clear()
                    continue

                workouts.append(
                    {
                        "activity_type": elem.get("workoutActivityType", ""),
                        "duration_seconds": _to_float(elem.get("duration")) or 0.0,
                        "start": start_str,
                        "end": elem.get("endDate", ""),
                        "total_distance": elem.get("totalDistance", ""),
                        "total_energy_burned": elem.get("totalEnergyBurned", ""),
                    }
                )
                elem.clear()

        yield from self._yield_step_docs(steps_by_day)
        yield from self._yield_sleep_docs(sleep_by_day)
        yield from self._yield_hr_docs(hr_by_day)
        yield from self._yield_resting_hr_docs(resting_hr_by_day)
        yield from self._yield_spo2_docs(spo2_by_day)
        yield from self._yield_weight_docs(weight_by_day)
        yield from self._yield_energy_docs(energy_by_day)
        yield from self._yield_workout_docs(workouts)

    # ------------------------------------------------------------------
    # Document builders
    # ------------------------------------------------------------------

    @staticmethod
    def _yield_step_docs(steps_by_day: Dict[str, float]) -> Iterator[Document]:
        for day in sorted(steps_by_day):
            total = int(steps_by_day[day])
            yield Document(
                doc_id=f"zepp_health-steps-{day}",
                source="zepp_health",
                doc_type="steps",
                content=json.dumps({"date": day, "steps": total}),
                title=f"{total:,} steps (Zepp)",
                timestamp=datetime.fromisoformat(day),
                metadata={"data_type": "steps", "day": day, "origin": "zepp"},
            )

    @staticmethod
    def _yield_sleep_docs(
        sleep_by_day: Dict[str, List[Dict[str, Any]]],
    ) -> Iterator[Document]:
        for day in sorted(sleep_by_day):
            entries = sleep_by_day[day]
            asleep_seconds = sum(
                e["duration_seconds"]
                for e in entries
                if "Asleep" in e.get("value", "")
            )
            in_bed_seconds = sum(
                e["duration_seconds"]
                for e in entries
                if "InBed" in e.get("value", "")
            )
            yield Document(
                doc_id=f"zepp_health-sleep-{day}",
                source="zepp_health",
                doc_type="sleep",
                content=json.dumps(
                    {
                        "date": day,
                        "asleep_seconds": asleep_seconds,
                        "in_bed_seconds": in_bed_seconds,
                        "entries": entries,
                    }
                ),
                title=f"{_format_duration(asleep_seconds)} sleep (Zepp)",
                timestamp=datetime.fromisoformat(day),
                metadata={"data_type": "sleep", "day": day, "origin": "zepp"},
            )

    @staticmethod
    def _aggregate_doc(
        day: str,
        doc_type: str,
        values: List[float],
        *,
        title: str,
        content: Dict[str, Any],
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Document:
        meta = {"data_type": doc_type, "day": day, "origin": "zepp"}
        if metadata:
            meta.update(metadata)
        return Document(
            doc_id=f"zepp_health-{doc_type}-{day}",
            source="zepp_health",
            doc_type=doc_type,
            content=json.dumps(content),
            title=title,
            timestamp=datetime.fromisoformat(day),
            metadata=meta,
        )

    @staticmethod
    def _yield_hr_docs(hr_by_day: Dict[str, List[float]]) -> Iterator[Document]:
        for day in sorted(hr_by_day):
            values = hr_by_day[day]
            if not values:
                continue
            avg = round(sum(values) / len(values), 1)
            yield ZeppHealthConnector._aggregate_doc(
                day,
                "heart_rate",
                values,
                title=f"Avg {avg} bpm heart rate (Zepp)",
                content={
                    "date": day,
                    "avg_bpm": avg,
                    "min_bpm": min(values),
                    "max_bpm": max(values),
                    "samples": len(values),
                },
            )

    @staticmethod
    def _yield_resting_hr_docs(
        resting_hr_by_day: Dict[str, List[float]],
    ) -> Iterator[Document]:
        for day in sorted(resting_hr_by_day):
            values = resting_hr_by_day[day]
            if not values:
                continue
            avg = round(sum(values) / len(values), 1)
            yield ZeppHealthConnector._aggregate_doc(
                day,
                "resting_heart_rate",
                values,
                title=f"Resting HR {avg} bpm (Zepp)",
                content={
                    "date": day,
                    "avg_bpm": avg,
                    "min_bpm": min(values),
                    "max_bpm": max(values),
                },
            )

    @staticmethod
    def _yield_spo2_docs(spo2_by_day: Dict[str, List[float]]) -> Iterator[Document]:
        for day in sorted(spo2_by_day):
            values = [v * 100.0 if v <= 1.0 else v for v in spo2_by_day[day]]
            if not values:
                continue
            avg = round(sum(values) / len(values), 1)
            yield ZeppHealthConnector._aggregate_doc(
                day,
                "blood_oxygen",
                values,
                title=f"SpO2 {avg}% (Zepp)",
                content={
                    "date": day,
                    "avg_percent": avg,
                    "min_percent": round(min(values), 1),
                    "max_percent": round(max(values), 1),
                    "samples": len(values),
                },
            )

    @staticmethod
    def _yield_weight_docs(weight_by_day: Dict[str, List[float]]) -> Iterator[Document]:
        for day in sorted(weight_by_day):
            values = weight_by_day[day]
            if not values:
                continue
            kg = round(sum(values) / len(values), 2)
            yield ZeppHealthConnector._aggregate_doc(
                day,
                "weight",
                values,
                title=f"{kg} kg (Zepp)",
                content={"date": day, "kg": kg, "samples": len(values)},
            )

    @staticmethod
    def _yield_energy_docs(energy_by_day: Dict[str, float]) -> Iterator[Document]:
        for day in sorted(energy_by_day):
            total = round(energy_by_day[day], 1)
            yield ZeppHealthConnector._aggregate_doc(
                day,
                "active_energy",
                [total],
                title=f"{total} kcal active energy (Zepp)",
                content={"date": day, "kcal": total},
            )

    @staticmethod
    def _yield_workout_docs(workouts: List[Dict[str, Any]]) -> Iterator[Document]:
        for w in workouts:
            raw = w["activity_type"]
            activity = (
                raw.replace("HKWorkoutActivityType", "")
                if raw.startswith("HKWorkoutActivityType")
                else raw
            )

            parts = [activity]
            if w.get("total_distance"):
                dist = _to_float(w["total_distance"])
                if dist is not None:
                    parts.append(f"{dist:.1f} km")
            if w.get("duration_seconds"):
                parts.append(_format_duration(float(w["duration_seconds"])))
            title = " -- ".join(parts) if len(parts) > 1 else activity

            digest = hashlib.sha256(json.dumps(w, sort_keys=True).encode()).hexdigest()[
                :12
            ]
            yield Document(
                doc_id=f"zepp_health-workout-{digest}",
                source="zepp_health",
                doc_type="workout",
                content=json.dumps(w),
                title=f"{title} (Zepp)",
                timestamp=datetime.fromisoformat(
                    _day_key(_parse_health_date(w["start"]))
                ),
                metadata={
                    "data_type": "workout",
                    "activity": activity,
                    "origin": "zepp",
                },
            )


__all__ = ["ZeppHealthConnector"]
