from pathlib import Path

from openjarvis.core.config import LearningConfig, load_config


def test_learning_config_defaults_harness2_disabled():
    cfg = LearningConfig()
    assert cfg.harness2.enabled is False
    assert cfg.harness2.k == 1
    assert cfg.harness2.mode == "parallel"
    assert cfg.harness2.improver.channel == "local"


def test_loads_harness2_nested_toml(tmp_path: Path) -> None:
    toml_file = tmp_path / "config.toml"
    toml_file.write_text(
        "[learning.harness2]\n"
        "enabled = true\n"
        'mode = "sequential"\n'
        "k = 2\n\n"
        '[learning.harness2.improver]\n'
        'channel = "cloud"\n'
    )
    cfg = load_config(toml_file)
    assert cfg.learning.harness2.enabled is True
    assert cfg.learning.harness2.mode == "sequential"
    assert cfg.learning.harness2.k == 2
    assert cfg.learning.harness2.improver.channel == "cloud"