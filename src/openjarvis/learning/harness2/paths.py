from pathlib import Path

from openjarvis.core.paths import get_config_dir


def harness2_root(home: Path | None = None) -> Path:
    base = Path(home) if home is not None else get_config_dir()
    return base / "learning" / "harness2"