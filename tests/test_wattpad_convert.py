"""Wattpad conversion tests (offline; no network)."""

from __future__ import annotations

import wattpad_convert


def test_marker_keeps_ranges_and_trailing_plus() -> None:
    assert wattpad_convert._marker("Book 5: Chapters 20+21+21.5") == "Ch 20+21+21.5"
    assert wattpad_convert._marker("Book 5: Chapter 25+") == "Ch 25+"
    assert wattpad_convert._marker("Book 5: Chapter 26.5-27") == "Ch 26.5-27"


def test_select_parts_filters_book_and_chapter() -> None:
    parts = [
        {"id": "1", "title": "Book 4: Chapter 36"},
        {"id": "2", "title": "Book 5: Chapter 18"},
        {"id": "3", "title": "Book 5: Ch 19+19.5"},
        {"id": "4", "title": "Book 5: Chapter 28"},
    ]
    selected = wattpad_convert._select_parts(parts, book=5, after_chapter=18)
    assert [part["id"] for part in selected] == ["3", "4"]


def test_text_from_part_drops_notes_and_inline_markers() -> None:
    html = b"""
    <html><body>
    <div class="page first-page">
      <p>This chapter has not been fully proofread yet.</p>
      <p>Ch 24</p>
      <p>First paragraph.</p>
      <p>Ch 24</p>
      <p>Second paragraph.</p>
    </div>
    </body></html>
    """
    assert wattpad_convert._text_from_part(html) == "First paragraph.\n\nSecond paragraph."
