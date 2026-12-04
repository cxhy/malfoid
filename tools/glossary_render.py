"""Structured glossary rendering shared by translation and review prompts.

Terms carry metadata beyond source/target: aliases, gender, type, forbidden
targets and editor notes. Rendering it lets the model see pronoun and naming
constraints instead of only the name mapping. Notes are capped so one long note
cannot dominate a batch prompt.
"""

from __future__ import annotations

from typing import Any

MAX_NOTE_CHARS = 160


def term_line(term: Any, *, max_note: int = MAX_NOTE_CHARS) -> str:
    if not isinstance(term, dict):
        text = str(term).strip()
        return f"- {text}" if text else ""
    source = str(term.get("source") or term.get("id") or "").strip()
    target = str(term.get("target") or "").strip()
    if not source and not target:
        return ""
    line = f"- {source}"
    if target:
        line += f" => {target}"
    extras: list[str] = []
    aliases = [str(alias).strip() for alias in term.get("aliases") or [] if str(alias).strip()]
    if aliases:
        extras.append("aliases: " + ", ".join(aliases))
    gender = str(term.get("gender") or "").strip()
    if gender:
        extras.append(f"gender: {gender}")
    kind = str(term.get("type") or "").strip()
    if kind:
        extras.append(f"type: {kind}")
    forbidden = [
        str(value).strip() for value in term.get("forbidden_targets") or [] if str(value).strip()
    ]
    if forbidden:
        extras.append("forbidden: " + ", ".join(forbidden))
    notes = str(term.get("notes") or "").strip()
    if notes:
        extras.append("note: " + notes[:max_note])
    if extras:
        line += " (" + "; ".join(extras) + ")"
    return line
