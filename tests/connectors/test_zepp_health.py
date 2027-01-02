"""Tests for ZeppHealthConnector -- Zepp/Amazfit data via Apple Health export."""

from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from openjarvis.connectors._stubs import Document
from openjarvis.core.registry import ConnectorRegistry

# Mix of Zepp-sourced records and records written by other apps (iPhone / Watch)
# so the source filter can be exercised.
_SAMPLE_EXPORT_XML = """\
<?xml version="1.0" encoding="UTF-8"?>
<HealthData>
  <Record type="HKQuantityTypeIdentifierStepCount" \
startDate="2024-03-15 08:00:00 -0700" \
endDate="2024-03-15 08:30:00 -0700" \
value="1234" sourceName="Zepp" unit="count"/>
  <Record type="HKQuantityTypeIdentifierStepCount" \
startDate="2024-03-15 12:00:00 -0700" \
endDate="2024-03-15 12:15:00 -0700" \
value="500" sourceName="Amazfit Watch" unit="count"/>
  <Record type="HKQuantityTypeIdentifierStepCount" \
startDate="2024-03-15 18:00:00 -0700" \
endDate="2024-03-15 18:15:00 -0700" \
value="9999" sourceName="iPhone" unit="count"/>
  <Record type="HKCategoryTypeIdentifierSleepAnalysis" \
startDate="2024-03-15 22:00:00 -0700" \
endDate="2024-03-16 06:00:00 -0700" \
value="HKCategoryValueSleepAnalysisAsleepCore" sourceName="Zepp"/>
  <Record type="HKQuantityTypeIdentifierHeartRate" \
startDate="2024-03-15 09:00:00 -0700" \
value="65" unit="count/min" sourceName="Zepp"/>
  <Record type="HKQuantityTypeIdentifierHeartRate" \
startDate="2024-03-15 15:00:00 -0700" \
value="75" unit="count/min" sourceName="Zepp"/>
  <Record type="HKQuantityTypeIdentifierRestingHeartRate" \
startDate="2024-03-15 09:00:00 -0700" \
value="58" unit="count/min" sourceName="Zepp"/>
  <Record type="HKQuantityTypeIdentifierOxygenSaturation" \
startDate="2024-03-15 03:00:00 -0700" \
value="0.97" unit="percent" sourceName="Zepp"/>
  <Record type="HKQuantityTypeIdentifierBodyMass" \
startDate="2024-03-15 07:00:00 -0700" \
value="72.5" unit="kg" sourceName="Zepp"/>
  <Record type="HKQuantityTypeIdentifierActiveEnergyBurned" \
startDate="2024-03-15 07:30:00 -0700" \
value="350" unit="kcal" sourceName="Zepp"/>
  <Workout workoutActivityType="HKWorkoutActivityTypeRunning" \
duration="1800" \
startDate="2024-03-15 07:00:00 -0700" \
endDate="2024-03-15 07:30:00 -0700" \
totalDistance="5.2" totalEnergyBurned="300" sourceName="Zepp"/>
  <Workout workoutActivityType="HKWorkoutActivityTypeCycling" \
duration="3600" \
startDate="2024-03-15 09:00:00 -0700" \
endDate="2024-03-15 10:00:00 -0700" \
totalDistance="20.0" sourceName="Apple Watch"/>
</HealthData>
"""


def test_zepp_health_registered():
    """ZeppHealthConnector is discoverable via ConnectorRegistry."""
    from openjarvis.connectors.zepp_health import ZeppHealthConnector

    ConnectorRegistry.register_value("zepp_health", ZeppHealthConnector)
    assert ConnectorRegistry.contains("zepp_health")
    cls = ConnectorRegistry.get("zepp_health")
    assert cls.connector_id == "zepp_health"
    assert cls.display_name == "Zepp / Amazfit (via Apple Health)"
    assert cls.auth_type == "local"
    assert cls.indexed_sources == ("zepp_health",)


def test_not_connected_no_export(tmp_path):
    """is_connected() returns False when the export file is missing."""
    from openjarvis.connectors.zepp_health import ZeppHealthConnector

    connector = ZeppHealthConnector(export_path=str(tmp_path / "nope.xml"))
    assert connector.is_connected() is False


def test_connected_with_export(tmp_path):
    """is_connected() returns True when the export XML exists."""
    from openjarvis.connectors.zepp_health import ZeppHealthConnector

    export_file = tmp_path / "export.xml"
    export_file.write_text(_SAMPLE_EXPORT_XML, encoding="utf-8")

    connector = ZeppHealthConnector(export_path=str(export_file))
    assert connector.is_connected() is True


def test_sync_filters_zepp_sources(tmp_path):
    """Only records written by Zepp/Amazfit apps are ingested."""
    from openjarvis.connectors.zepp_health import ZeppHealthConnector

    export_file = tmp_path / "export.xml"
    export_file.write_text(_SAMPLE_EXPORT_XML, encoding="utf-8")

    connector = ZeppHealthConnector(export_path=str(export_file))
    docs = list(connector.sync())
    assert all(isinstance(d, Document) for d in docs)
    assert all(d.source == "zepp_health" for d in docs)
    assert all(d.metadata.get("origin") == "zepp" for d in docs)

    by_type = {}
    for d in docs:
        by_type.setdefault(d.doc_type, []).append(d)

    # Steps: only the Zepp (1234) + Amazfit (500) records are summed,
    # the iPhone 9999 record is excluded.
    assert "steps" in by_type
    step_doc = by_type["steps"][0]
    step_data = json.loads(step_doc.content)
    assert step_data["steps"] == 1734
    assert "1,734" in step_doc.title

    # Sleep
    assert "sleep" in by_type
    sleep_data = json.loads(by_type["sleep"][0].content)
    assert sleep_data["asleep_seconds"] == 8 * 3600

    # Heart rate (only the two Zepp samples: 65 and 75 -> avg 70)
    assert "heart_rate" in by_type
    hr_data = json.loads(by_type["heart_rate"][0].content)
    assert hr_data["avg_bpm"] == 70.0
    assert hr_data["min_bpm"] == 65.0
    assert hr_data["max_bpm"] == 75.0
    assert hr_data["samples"] == 2

    # Resting heart rate
    assert "resting_heart_rate" in by_type
    resting_data = json.loads(by_type["resting_heart_rate"][0].content)
    assert resting_data["avg_bpm"] == 58.0

    # Blood oxygen: 0.97 fraction normalised to 97.0 percent
    assert "blood_oxygen" in by_type
    spo2_data = json.loads(by_type["blood_oxygen"][0].content)
    assert spo2_data["avg_percent"] == 97.0

    # Weight
    assert "weight" in by_type
    weight_data = json.loads(by_type["weight"][0].content)
    assert weight_data["kg"] == 72.5

    # Active energy
    assert "active_energy" in by_type
    energy_data = json.loads(by_type["active_energy"][0].content)
    assert energy_data["kcal"] == 350.0

    # Workouts: only the Zepp Running workout, not the Apple Watch Cycling one
    assert "workout" in by_type
    assert len(by_type["workout"]) == 1
    workout_doc = by_type["workout"][0]
    assert "Running" in workout_doc.title
    assert "5.2" in workout_doc.title
    workout_data = json.loads(workout_doc.content)
    assert workout_data["duration_seconds"] == 1800.0


def test_sync_all_non_zepp_yields_nothing(tmp_path):
    """An export with no Zepp-sourced records yields no Documents."""
    from openjarvis.connectors.zepp_health import ZeppHealthConnector

    export_file = tmp_path / "export.xml"
    export_file.write_text(
        """<?xml version="1.0" encoding="UTF-8"?>
<HealthData>
  <Record type="HKQuantityTypeIdentifierStepCount" \
startDate="2024-03-15 08:00:00 -0700" \
endDate="2024-03-15 08:30:00 -0700" \
value="1234" sourceName="iPhone" unit="count"/>
</HealthData>""",
        encoding="utf-8",
    )
    connector = ZeppHealthConnector(export_path=str(export_file))
    assert list(connector.sync()) == []


def test_sync_with_since_filter(tmp_path):
    """Only records after the ``since`` date are included."""
    from openjarvis.connectors.zepp_health import ZeppHealthConnector

    export_file = tmp_path / "export.xml"
    export_file.write_text(_SAMPLE_EXPORT_XML, encoding="utf-8")

    connector = ZeppHealthConnector(export_path=str(export_file))
    # All sample data is from 2024-03-15; filtering after that yields nothing.
    docs = list(connector.sync(since=datetime(2025, 1, 1)))
    assert docs == []


def test_sync_since_compares_aware_instants(tmp_path):
    """Records use a single inclusive instant cutoff."""
    from openjarvis.connectors.zepp_health import ZeppHealthConnector

    export_file = tmp_path / "export.xml"
    export_file.write_text(
        """<?xml version="1.0" encoding="UTF-8"?>
<HealthData>
  <Record type="HKQuantityTypeIdentifierStepCount" \
startDate="2024-03-15 08:00:00 -0700" \
endDate="2024-03-15 08:30:00 -0700" \
value="100" sourceName="Zepp" unit="count"/>
</HealthData>""",
        encoding="utf-8",
    )
    connector = ZeppHealthConnector(export_path=str(export_file))

    # 08:00 -0700 == 15:00 UTC, so a cutoff at 15:00 UTC is inclusive.
    assert [d.doc_type for d in connector.sync(
        since=datetime(2024, 3, 15, 15, 0, tzinfo=timezone.utc)
    )] == ["steps"]
    # A cutoff later than the record excludes it.
    assert list(connector.sync(
        since=datetime(2024, 3, 15, 16, 0, tzinfo=timezone.utc)
    )) == []


def test_disabled_via_env(tmp_path, monkeypatch):
    """OPENJARVIS_ZEPP_HEALTH=0 disables both is_connected() and sync()."""
    from openjarvis.connectors.zepp_health import ZeppHealthConnector

    export_file = tmp_path / "export.xml"
    export_file.write_text(_SAMPLE_EXPORT_XML, encoding="utf-8")

    monkeypatch.setenv("OPENJARVIS_ZEPP_HEALTH", "0")
    connector = ZeppHealthConnector(export_path=str(export_file))
    assert connector.is_connected() is False
    assert list(connector.sync()) == []


def test_disconnect_is_noop(tmp_path):
    """disconnect() does not raise for a local connector."""
    from openjarvis.connectors.zepp_health import ZeppHealthConnector

    connector = ZeppHealthConnector(export_path=str(tmp_path / "nope.xml"))
    connector.disconnect()  # should not raise
