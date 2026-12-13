from pathlib import Path

from openjarvis.learning.harness2.paths import harness2_root


def test_harness2_root_under_config_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENJARVIS_HOME", str(tmp_path))
    root = harness2_root()
    assert root == tmp_path / "learning" / "harness2"