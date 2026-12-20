"""Review-to-glossary tests (offline)."""

from __future__ import annotations

import json
from pathlib import Path

import book_state
import glossary_from_review
import pytest
import segment_state


class DecisionClient:
    def __init__(self, decisions: list[dict]) -> None:
        self.decisions = decisions
        self.calls: list[str] = []

    def __call__(self, prompt: str) -> str:
        self.calls.append(prompt)
        return json.dumps({"decisions": self.decisions}, ensure_ascii=False)


def _book(tmp_path: Path, source: str, target: str) -> Path:
    root = tmp_path / "series"
    book_state.create_series(
        root,
        series_id="hp",
        title="Test",
        author="A",
        books=[{"number": 1, "title": "Book 1"}],
    )
    book = book_state.resolve_book(root, 1)
    chapter = {
        "chapter": 1,
        "title": "Chapter One",
        "heading_level": 1,
        "segments": [
            {
                "index": 0,
                "kind": "heading",
                "source": "Chapter One",
                "source_hash": segment_state.source_hash("Chapter One"),
                "target": "第一章",
            },
            {
                "index": 1,
                "kind": "text",
                "source": source,
                "source_hash": segment_state.source_hash(source),
                "target": target,
            },
        ],
    }
    segment_state.save_chapter(segment_state.chapter_path(book, 1), chapter)
    return book


def _term(term_id: str, source: str, target: str) -> dict:
    return {
        "id": term_id,
        "source": source,
        "target": target,
        "aliases": [],
        "category": "person",
        "confidence": "high",
        "evidence_refs": [],
        "frequency": 0,
        "notes": "",
    }


def _set_master(book: Path, terms: list[dict]) -> None:
    path = book.parent.parent / "glossary.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["terms"] = terms
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    book_state.sync_glossary(book)


def _review(book: Path, message: str, proposal: str = "") -> Path:
    review_dir = book / "translation" / "review" / "ch-01"
    review_dir.mkdir(parents=True)
    data = {
        "version": 1,
        "kind": "review-block",
        "block": 0,
        "issues": [
            {
                "chapter": 1,
                "segment_index": 1,
                "category": "terminology",
                "severity": "high",
                "message": message,
                "proposal": proposal,
            }
        ],
    }
    (review_dir / "block-001.json").write_text(
        json.dumps(data, ensure_ascii=False), encoding="utf-8"
    )
    return review_dir


def _issue_id(review_dir: Path) -> str:
    data = json.loads((review_dir / "block-001.json").read_text(encoding="utf-8"))
    issue = data["issues"][0]
    return glossary_from_review._issue_id(
        issue["chapter"], issue["segment_index"], issue["message"]
    )


def test_review_glossary_adds_forbidden_variant(tmp_path: Path) -> None:
    book = _book(tmp_path, "Harry walked down Magnolia Crescent.", "哈利走在木兰新月街上。")
    _set_master(book, [_term("Magnolia Crescent", "Magnolia Crescent", "木兰新月路")])
    review_dir = _review(book, "木兰新月街与术语表不一致。")
    client = DecisionClient(
        [
            {
                "issue_id": _issue_id(review_dir),
                "action": "variant",
                "term_id": "Magnolia Crescent",
                "forbidden_targets": ["木兰新月街"],
            }
        ]
    )
    result = glossary_from_review.align_review_glossary(book, review_dir, client)
    assert result["applied"] is True
    assert result["variants"] == [
        {"term_id": "Magnolia Crescent", "forbidden_targets": ["木兰新月街"]}
    ]
    master = json.loads((book.parent.parent / "glossary.json").read_text(encoding="utf-8"))
    term = next(item for item in master["terms"] if item["id"] == "Magnolia Crescent")
    assert "木兰新月街" in term["forbidden_targets"]
    copied = book_state.load_glossary_terms(book)
    copied_term = next(item for item in copied if item["id"] == "Magnolia Crescent")
    assert "木兰新月街" in copied_term["forbidden_targets"]


def test_review_glossary_adds_new_term(tmp_path: Path) -> None:
    book = _book(tmp_path, "Dudders laughed.", "迪迪笑了。")
    _set_master(book, [_term("Diddy", "Diddy", "迪迪")])
    review_dir = _review(book, "Dudders 是另一个昵称，应与 Diddy 区分。")
    client = DecisionClient(
        [
            {
                "issue_id": _issue_id(review_dir),
                "action": "new",
                "source": "Dudders",
                "target": "迪德斯",
                "category": "person",
            }
        ]
    )
    result = glossary_from_review.align_review_glossary(book, review_dir, client)
    assert result["applied"] is True
    master = json.loads((book.parent.parent / "glossary.json").read_text(encoding="utf-8"))
    term = next(item for item in master["terms"] if item["id"] == "Dudders")
    assert term["target"] == "迪德斯"
    assert term["canonical_forms"] == ["迪德斯"]


def test_review_glossary_rejects_unresolved(tmp_path: Path) -> None:
    book = _book(tmp_path, "Dudders laughed.", "迪迪笑了。")
    _set_master(book, [_term("Diddy", "Diddy", "迪迪")])
    review_dir = _review(book, "Dudders 是否需要单独建词？")
    client = DecisionClient([{"issue_id": _issue_id(review_dir), "action": "unresolved"}])
    with pytest.raises(glossary_from_review.GlossaryReviewError):
        glossary_from_review.align_review_glossary(book, review_dir, client)
    master = json.loads((book.parent.parent / "glossary.json").read_text(encoding="utf-8"))
    assert [item["id"] for item in master["terms"]] == ["Diddy"]


def test_review_glossary_drops_variant_that_is_already_canonical(tmp_path: Path) -> None:
    book = _book(tmp_path, "Harry walked down Magnolia Crescent.", "哈利走在木兰新月街上。")
    _set_master(book, [_term("Magnolia Crescent", "Magnolia Crescent", "木兰新月路")])
    review_dir = _review(book, "木兰新月街与术语表不一致。")
    client = DecisionClient(
        [
            {
                "issue_id": _issue_id(review_dir),
                "action": "variant",
                "term_id": "Magnolia Crescent",
                "forbidden_targets": ["木兰新月路", "木兰新月街"],
            }
        ]
    )
    result = glossary_from_review.align_review_glossary(book, review_dir, client)
    assert result["applied"] is True
    assert result["variants"] == [
        {"term_id": "Magnolia Crescent", "forbidden_targets": ["木兰新月街"]}
    ]
