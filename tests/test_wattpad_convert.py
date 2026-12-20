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


def test_next_page_reads_pagination_url() -> None:
    html = b'<script>{"nextPage":"https://www.wattpad.com/1/page/2"}</script>'
    assert wattpad_convert._next_page(html) == "https://www.wattpad.com/1/page/2"
    assert wattpad_convert._next_page(b'<script>{"nextPage":null}</script>') is None


def test_part_body_reads_all_pages(tmp_path, monkeypatch) -> None:
    pages = {
        "https://www.wattpad.com/9": (
            b'<div class="page first-page"><p>Page one.</p></div>'
            b'<script>{"nextPage":"https://www.wattpad.com/9/page/2"}</script>'
        ),
        "https://www.wattpad.com/9/page/2": (
            b'<div class="page first-page"><p>Page two.</p></div><script>{"nextPage":null}</script>'
        ),
    }
    monkeypatch.setattr(wattpad_convert, "_get", lambda url: pages[url])
    body, fetched, cached = wattpad_convert._part_body("9", tmp_path, 0)
    assert body == "Page one.\n\nPage two."
    assert (fetched, cached) == (2, 0)


def test_text_from_part_keeps_inline_emphasis_without_extra_spaces() -> None:
    html = b"""
    <html><body>
    <div class="page first-page">
      <p><i>Of course</i>, he thought bitterly, <i>Uncle Vernon was talking.</i></p>
    </div>
    </body></html>
    """
    assert wattpad_convert._text_from_part(html) == (
        "Of course, he thought bitterly, Uncle Vernon was talking."
    )


def test_marker_normalizes_bare_half_chapter() -> None:
    assert wattpad_convert._marker("Book 5: Chapter .5") == "Ch 0.5"
    assert wattpad_convert._chapter_start("Book 5: Chapter .5") == 0.5
    assert wattpad_convert._marker("Book 5: Chapters .5+1") == "Ch 0.5+1"


def test_text_from_part_drops_bare_half_chapter_heading() -> None:
    html = b"""
    <html><body>
    <div class="page first-page">
      <p>Ch .5Shadow of the Blacks</p>
      <p>First paragraph.</p>
    </div>
    </body></html>
    """
    assert wattpad_convert._text_from_part(html) == "First paragraph."
