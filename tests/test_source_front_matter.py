"""Source parsing tests for YAML front matter."""

from __future__ import annotations

import segment_state


def test_parse_source_skips_yaml_front_matter() -> None:
    text = """---
title: "Example"
author: "A"
---

# Chapter 1: Opening

Body paragraph.
"""
    chapters = segment_state.parse_source(text)
    assert len(chapters) == 1
    assert chapters[0]["title"] == "Chapter 1: Opening"
    assert chapters[0]["segments"][0]["kind"] == "heading"
    assert [segment["source"] for segment in chapters[0]["segments"]].count("---") == 0
    assert chapters[0]["segments"][1]["source"] == "Body paragraph."


def test_parse_source_keeps_scene_separator_without_front_matter() -> None:
    text = """# Chapter 1

First scene.

---

Second scene.
"""
    chapters = segment_state.parse_source(text)
    assert len(chapters) == 1
    assert [segment["kind"] for segment in chapters[0]["segments"]].count("separator") == 1
