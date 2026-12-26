"""Tests for citation styling in ``jarvis ask --research`` output."""

from __future__ import annotations

from rich.console import Console
from rich.markdown import Markdown

from openjarvis.cli.ask import _style_citations


def _render(text: str) -> str:
    console = Console(width=120, color_system=None, record=True)
    console.print(Markdown(_style_citations(text)))
    return console.export_text().strip()


def test_single_citations_become_inline_code() -> None:
    assert _style_citations("Total [1] and [12].") == "Total `[1]` and `[12]`."


def test_adjacent_citations_render_without_stray_backticks() -> None:
    # The model sometimes writes "[1][2]" despite the prompt. Wrapped back to
    # back that was `[1]``[2]`, shown with literal backticks.
    assert _style_citations("4 500 kg [1][2]") == "4 500 kg `[1]` `[2]`"
    assert _render("4 500 kg [1][2][3]") == "4 500 kg [1] [2] [3]"


def test_non_citation_brackets_are_left_alone() -> None:
    assert _style_citations("see [note] and [a1]") == "see [note] and [a1]"
