from pathlib import Path

from openjarvis.learning.harness2.bootstrap import bootstrap_tree
from openjarvis.learning.harness2.library import library_index, store_experience
from openjarvis.learning.harness2.paths import harness2_root
from openjarvis.learning.harness2.tree import COMPONENT_FILES, fingerprint

_COMPLETE_EXPERIENCE = """\
# cue
Empty calendar day

# lesson
Omit calendar when no events

# evidence
base1 trajectory: skipped calendar block
"""


def _tree() -> dict:
    return bootstrap_tree("jarvis", ["calendar"], "sir")


def test_store_rejects_incomplete_experience(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENJARVIS_HOME", str(tmp_path))
    tree = _tree()
    missing_evidence = "# cue\nx\n\n# lesson\ny\n"

    result = store_experience("morning_digest", tree, missing_evidence)

    assert result is None
    lib = harness2_root() / "library" / "morning_digest"
    assert not lib.exists() or not any(lib.iterdir())


def test_store_writes_tree_and_updates_index(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENJARVIS_HOME", str(tmp_path))
    tree = _tree()
    fp = fingerprint(tree)

    entry = store_experience("morning_digest", tree, _COMPLETE_EXPERIENCE)

    assert entry is not None
    assert entry == harness2_root() / "library" / "morning_digest" / fp
    for name in COMPONENT_FILES:
        assert (entry / name).read_text(encoding="utf-8") == str(tree.get(name, ""))
    assert (entry / "EXPERIENCE.md").read_text(encoding="utf-8") == _COMPLETE_EXPERIENCE
    index = library_index("morning_digest")
    assert fp in index
    assert f"`{fp}`" in index