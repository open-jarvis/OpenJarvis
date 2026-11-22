from pathlib import Path

from openjarvis.connectors.whatsapp_businesses import (
    BusinessDecisions,
    is_approved,
    is_excluded,
    load_business_decisions,
    save_business_decisions,
)


def test_round_trip(tmp_path: Path):
    path = tmp_path / "whatsapp_businesses.toml"
    save_business_decisions(
        BusinessDecisions(approved={"a@s.whatsapp.net"}, excluded={"b@s.whatsapp.net"}),
        path,
    )
    loaded = load_business_decisions(path)
    assert loaded.approved == {"a@s.whatsapp.net"}
    assert loaded.excluded == {"b@s.whatsapp.net"}


def test_missing_file_is_empty(tmp_path: Path):
    loaded = load_business_decisions(tmp_path / "missing.toml")
    assert loaded.approved == set()
    assert loaded.excluded == set()


def test_unknown_keys_ignored(tmp_path: Path):
    path = tmp_path / "whatsapp_businesses.toml"
    path.write_text(
        'approved = ["a@s.whatsapp.net"]\n'
        'excluded = ["b@s.whatsapp.net"]\n'
        'note = "later"\n',
        encoding="utf-8",
    )
    loaded = load_business_decisions(path)
    assert loaded.approved == {"a@s.whatsapp.net"}
    assert loaded.excluded == {"b@s.whatsapp.net"}


def test_save_creates_parent_dirs(tmp_path: Path):
    path = tmp_path / "nested" / "whatsapp_businesses.toml"
    save_business_decisions(
        BusinessDecisions(approved={"a@s.whatsapp.net"}),
        path,
    )
    assert path.is_file()
    assert load_business_decisions(path).approved == {"a@s.whatsapp.net"}


def test_membership():
    decisions = BusinessDecisions(
        approved={"a@s.whatsapp.net"},
        excluded={"b@s.whatsapp.net"},
    )
    assert is_approved("a@s.whatsapp.net", decisions)
    assert not is_approved("b@s.whatsapp.net", decisions)
    assert is_excluded("b@s.whatsapp.net", decisions)
    assert not is_excluded("a@s.whatsapp.net", decisions)
