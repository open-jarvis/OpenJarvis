"""Experience library: persist adopted trees with gated EXPERIENCE.md entries."""

from __future__ import annotations

import re
from pathlib import Path

from openjarvis.learning.harness2.paths import harness2_root
from openjarvis.learning.harness2.tree import fingerprint, write_tree

_SECTION_HEADING = re.compile(r"(?im)^#+\s*(cue|lesson|evidence)\s*$")


def _experience_sections_present(experience_md: str) -> bool:
    found = {m.group(1).lower() for m in _SECTION_HEADING.finditer(experience_md)}
    return {"cue", "lesson", "evidence"}.issubset(found)


def domain_library_dir(domain: str, *, home: Path | None = None) -> Path:
    return harness2_root(home) / "library" / domain


def library_index(domain: str, *, home: Path | None = None) -> str:
    index_path = domain_library_dir(domain, home=home) / "INDEX.md"
    if not index_path.is_file():
        return ""
    return index_path.read_text(encoding="utf-8")


def store_experience(
    domain: str,
    tree: dict,
    experience_md: str,
    *,
    home: Path | None = None,
) -> Path | None:
    if not _experience_sections_present(experience_md):
        return None

    entry_id = fingerprint(tree)
    domain_root = domain_library_dir(domain, home=home)
    entry_dir = domain_root / entry_id
    domain_root.mkdir(parents=True, exist_ok=True)
    write_tree(entry_dir, tree)
    (entry_dir / "EXPERIENCE.md").write_text(experience_md, encoding="utf-8")
    _rebuild_index(domain, home=home)
    return entry_dir


def _rebuild_index(domain: str, *, home: Path | None = None) -> None:
    domain_root = domain_library_dir(domain, home=home)
    domain_root.mkdir(parents=True, exist_ok=True)
    lines = ["# Index\n", "\n"]
    for child in sorted(domain_root.iterdir()):
        if not child.is_dir():
            continue
        if (child / "EXPERIENCE.md").is_file():
            lines.append(f"- `{child.name}`\n")
    (domain_root / "INDEX.md").write_text("".join(lines), encoding="utf-8")