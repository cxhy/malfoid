"""Structured glossary rendering tests (offline)."""

from __future__ import annotations

import glossary_render


def test_term_line_includes_metadata() -> None:
    line = glossary_render.term_line(
        {
            "source": "Dracaena",
            "target": "德拉科妮娅",
            "aliases": ["Dracaena"],
            "gender": "female",
            "type": "person",
            "forbidden_targets": ["达西", "德拉科"],
            "notes": "女性德拉科；代词她。",
        }
    )
    assert "Dracaena => 德拉科妮娅" in line
    assert "aliases: Dracaena" in line
    assert "gender: female" in line
    assert "type: person" in line
    assert "forbidden: 达西, 德拉科" in line
    assert "note: 女性德拉科" in line


def test_term_line_truncates_long_notes() -> None:
    line = glossary_render.term_line(
        {"source": "X", "target": "某", "notes": "很长" * 200}, max_note=12
    )
    assert "note: " + "很长" * 6 in line
    assert "很长" * 7 not in line


def test_term_line_handles_missing_fields() -> None:
    assert glossary_render.term_line({"source": "Harry"}) == "- Harry"
    assert glossary_render.term_line({}) == ""
    assert glossary_render.term_line("Ron") == "- Ron"
