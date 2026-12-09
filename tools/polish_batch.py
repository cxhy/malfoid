"""Polish batch protocol (pipeline v2, ticket 05).

Polish follows the same equal-length JSON contract as translation: N input
segments must return ``{"complete": true, "targets": [...]}`` with exactly one
non-empty polished target per segment. Protocol failures retry, then fall back to
one call per segment. Results are written back by segment identity, so a rejected
or failed polish leaves the original translation untouched and never changes
segment order or paragraph count.
"""

from __future__ import annotations

import re
from typing import Any, Callable

import glossary_render
from batch_translate import (
    DEFAULT_BATCH_BUDGET,
    DEFAULT_BATCH_SEGMENTS,
    MAX_PROTOCOL_RETRIES,
    ProtocolError,
    apply_targets,
    extract_targets,
    relevant_glossary_terms,
)
from model_client import call_client
from token_budget import estimate_tokens


def _protocol_preamble(count: int) -> list[str]:
    return [
        f"Return a JSON object with exactly two keys: complete (true) and targets "
        f"(an array of exactly {count} strings, one polished target per segment, "
        f"in order).",
        "Polish only each TARGET. The SOURCE is the fidelity reference: do not "
        "retranslate it, and keep every source fact, qualifier, speaker and tone.",
        "Do not add commentary, explanations, extra items or empty strings.",
        "Each target must remain one segment: do not merge or split segments, "
        "keep exactly the same number of blank-line paragraph breaks as the "
        "original TARGET, and do not add or remove --- separators. Keep each "
        "segment's quotation marks inside that segment; you may normalize "
        "punctuation or repair an unbalanced quote, but do not move a boundary "
        "quote across segments.",
        "",
    ]


def _paragraph_breaks(text: str) -> int:
    return len(re.findall(r"\n\s*\n", text))


def _preserves_paragraph_breaks(original: str, polished: str) -> bool:
    return _paragraph_breaks(original) == _paragraph_breaks(polished)


def _quote_signature(text: str) -> tuple[int, int, bool, bool]:
    return (
        text.count("“"),
        text.count("”"),
        text.startswith("“"),
        text.endswith("”"),
    )


def _preserves_quote_boundaries(original: str, polished: str, source: str | None = None) -> bool:
    """Report whether a quote-boundary signature matches the original layout.

    A segment can begin with the closing quote of the previous segment or end
    with an opening quote whose closing mark lives in the next segment, so the
    original itself may be unbalanced. The signature may match either the
    original target or the source: the latter lets polish repair a target that
    dropped a closing quote the source has. This helper now feeds the advisory
    ``quote_boundary_changed`` warning rather than a rejection.
    """
    signature = _quote_signature(polished)
    if signature == _quote_signature(original):
        return True
    if not isinstance(source, str) or not source.strip():
        return False
    # Repair only a target that is unbalanced while the source is balanced,
    # so a dropped closing quote can be restored. A mid-dialogue source stays
    # unbalanced and the candidate must keep that shape.
    original_balanced = original.count("“") == original.count("”")
    source_balanced = source.count("“") == source.count("”")
    return not original_balanced and source_balanced and signature == _quote_signature(source)


def _preserves_separators(original: str, polished: str) -> bool:
    return original.count("---") == polished.count("---")


def _quote_structure_changed(original: str, polished: str, source: str | None = None) -> bool:
    """Report a quote-boundary edit as a warning, not a rejection.

    Polish may repair punctuation or an author's unbalanced quote inside a segment.
    Paragraph breaks and separators stay hard constraints; quote layout is advisory
    because the review and delivery checks can inspect the final text.
    """
    return not _preserves_quote_boundaries(original, polished, source)


def _preserves_structure(original: str, polished: str, source: str | None = None) -> bool:
    """Check the hard segment structure: paragraph breaks and separators.

    Quote boundaries are reported separately through :func:`_quote_structure_changed`.
    ``source`` is kept in the signature for callers that used the old combined check.
    """
    return _preserves_paragraph_breaks(original, polished) and _preserves_separators(
        original, polished
    )


def _normalize_paragraph_shape(original: str, polished: str) -> str:
    """Collapse invented blank lines when the original target has none.

    A segment that used single newlines is one Markdown paragraph. Models often
    insert blank lines between those lines; restoring the single-newline shape
    keeps the delivered paragraph boundaries unchanged.
    """
    if _paragraph_breaks(original) == 0:
        return re.sub(r"\n\s*\n", "\n", polished)
    return polished


def _segment_lines(segment: dict[str, Any]) -> list[str]:
    target = str(segment.get("target") or "")
    source = segment.get("source")
    lines = [f"[{segment.get('index')}]"]
    if isinstance(source, str) and source.strip():
        lines.extend(["SOURCE:", source.strip(), "TARGET:", target])
    else:
        lines.extend(["TARGET:", target])
    return lines


def _rule_lines(rules: str | None) -> list[str]:
    if not isinstance(rules, str) or not rules.strip():
        return []
    return ["Polish rules:", rules.strip(), ""]


def _glossary_lines(segments: list[dict[str, Any]], glossary_terms: list[Any] | None) -> list[str]:
    terms = relevant_glossary_terms(segments, glossary_terms)
    if not terms:
        return []
    lines = ["Glossary (keep these canonical targets):"]
    for term in terms:
        line = glossary_render.term_line(term)
        if line:
            lines.append(line)
    lines.append("")
    return lines


def build_polish_prompt(
    segments: list[dict[str, Any]],
    rules: str | None = None,
    glossary_terms: list[Any] | None = None,
) -> str:
    """Build a numbered polish request for exactly one target per segment."""
    lines = [
        "Polish each numbered Chinese translation segment.",
        "Keep the meaning, characters, plot and tone unchanged.",
        *_rule_lines(rules),
        *_glossary_lines(segments, glossary_terms),
        *_protocol_preamble(len(segments)),
    ]
    for segment in segments:
        lines.extend(_segment_lines(segment))
    return "\n".join(lines)


def build_single_polish_prompt(
    segment: dict[str, Any],
    rules: str | None = None,
    glossary_terms: list[Any] | None = None,
) -> str:
    """Build a one-segment polish request for the fallback path."""
    lines = [
        "Polish the Chinese translation segment.",
        "Keep the meaning, characters, plot and tone unchanged.",
        *_rule_lines(rules),
        *_glossary_lines([segment], glossary_terms),
        *_protocol_preamble(1),
        *_segment_lines(segment),
    ]
    return "\n".join(lines)


def validate_polish_output(text: Any, expected: int) -> list[str]:
    """Validate the completeness/count/non-empty contract for polished targets."""
    return extract_targets(text, expected)


def plan_polish_batches(
    segments: list[dict[str, Any]],
    budget: int,
    measure=None,
    max_segments: int | None = None,
) -> list[list[dict[str, Any]]]:
    """Pack segments by the token size of their existing translation target."""
    if budget <= 0:
        raise ValueError("batch budget must be positive")
    if max_segments is not None and max_segments <= 0:
        raise ValueError("max_segments must be positive")
    measure = measure or estimate_tokens
    batches: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    used = 0
    for segment in segments:
        size = measure(segment.get("target") or "")
        if size > budget:
            raise ValueError(
                f"segment {segment.get('index')} needs {size} units and exceeds "
                f"the batch budget of {budget}"
            )
        if current and (
            used + size > budget or (max_segments is not None and len(current) >= max_segments)
        ):
            batches.append(current)
            current = []
            used = 0
        current.append(segment)
        used += size
    if current:
        batches.append(current)
    return batches


def _result(
    segment: dict[str, Any],
    *,
    target: str | None,
    error: str | None,
    attempts: int,
    stage: str,
    structure_warnings: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "index": segment.get("index"),
        "source_hash": segment.get("source_hash"),
        "target": target,
        "original": segment.get("target"),
        "error": error,
        "attempts": attempts,
        "stage": stage,
        "structure_warnings": structure_warnings or [],
    }


def _error_text(exc: Exception) -> str:
    return str(exc) or exc.__class__.__name__


def _fallback(
    client: Any,
    segments: list[dict[str, Any]],
    rules: str | None = None,
    glossary_terms: list[Any] | None = None,
    check_deadline: Callable[[], None] | None = None,
    on_result: Callable[[dict[str, Any]], None] | None = None,
) -> list[dict[str, Any]]:
    results = []
    for segment in segments:
        if check_deadline is not None:
            check_deadline()
        try:
            targets = validate_polish_output(
                call_client(
                    client,
                    build_single_polish_prompt(segment, rules=rules, glossary_terms=glossary_terms),
                ),
                1,
            )
            targets[0] = _normalize_paragraph_shape(segment.get("target") or "", targets[0])
            if not _preserves_structure(
                segment.get("target") or "", targets[0], segment.get("source")
            ):
                raise ValueError("polished target changed segment structure")
            warnings = []
            if _quote_structure_changed(
                segment.get("target") or "", targets[0], segment.get("source")
            ):
                warnings.append("quote_boundary_changed")
        except Exception as exc:
            result = _result(
                segment,
                target=None,
                error=_error_text(exc),
                attempts=1,
                stage="fallback",
            )
        else:
            result = _result(
                segment,
                target=targets[0],
                error=None,
                attempts=1,
                stage="fallback",
                structure_warnings=warnings,
            )
        results.append(result)
        if on_result is not None:
            on_result(result)
    return results


def polish_batch(
    client: Any,
    segments: list[dict[str, Any]],
    *,
    budget: int = DEFAULT_BATCH_BUDGET,
    measure=None,
    max_retries: int = MAX_PROTOCOL_RETRIES,
    rules: str | None = None,
    glossary_terms: list[Any] | None = None,
    on_batch: Callable[[list[dict[str, Any]]], None] | None = None,
    check_deadline: Callable[[], None] | None = None,
    on_event: Callable[[str], None] | None = None,
    max_segments: int | None = DEFAULT_BATCH_SEGMENTS,
) -> list[dict[str, Any]]:
    """Polish translated segments with an equal-length completeness contract.

    Every input segment must already carry a non-empty target. Protocol failures
    are retried up to ``max_retries`` additional times. If the batch cannot be
    planned or all attempts fail, every segment gets one fallback call. The
    returned list follows input order and contains one result per segment.
    ``on_batch`` is called with each batch's results as soon as they are ready;
    during fallback it receives one result at a time so progress persists.
    ``check_deadline`` runs before each retry and fallback call.
    """
    segments = list(segments)
    if not segments:
        return []
    for segment in segments:
        target = segment.get("target")
        if not isinstance(target, str) or not target.strip():
            raise ValueError(f"segment {segment.get('index')} has no translation to polish")

    def event(message: str) -> None:
        if on_event is not None:
            on_event(message)

    def fallback(parts: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return _fallback(
            client,
            parts,
            rules,
            glossary_terms,
            check_deadline=check_deadline,
            on_result=(lambda result: on_batch([result])) if on_batch is not None else None,
        )

    try:
        batches = plan_polish_batches(segments, budget, measure, max_segments=max_segments)
    except ValueError:
        event("polish batch plan failed; falling back to single-segment calls")
        return fallback(segments)

    results: list[dict[str, Any]] = []
    for batch_number, batch in enumerate(batches, 1):
        batch_results: list[dict[str, Any]] = []
        attempts = 0
        fallback_used = False
        for _ in range(max_retries + 1):
            if check_deadline is not None:
                check_deadline()
            attempts += 1
            try:
                targets = validate_polish_output(
                    call_client(
                        client,
                        build_polish_prompt(batch, rules=rules, glossary_terms=glossary_terms),
                    ),
                    len(batch),
                )
            except ProtocolError:
                event(
                    f"polish batch {batch_number}/{len(batches)} protocol failure "
                    f"(attempt {attempts}/{max_retries + 1}, {len(batch)} segments)"
                )
                continue
            pairs = list(zip(batch, targets))
            normalized = []
            for segment, target in pairs:
                target = _normalize_paragraph_shape(segment.get("target") or "", target)
                normalized.append((segment, target))
            if any(
                not _preserves_structure(segment.get("target") or "", target, segment.get("source"))
                for segment, target in normalized
            ):
                event(
                    f"polish batch {batch_number}/{len(batches)} changed segment structure "
                    f"(attempt {attempts}/{max_retries + 1})"
                )
                continue
            for segment, target in normalized:
                warnings = []
                if _quote_structure_changed(
                    segment.get("target") or "", target, segment.get("source")
                ):
                    warnings.append("quote_boundary_changed")
                batch_results.append(
                    _result(
                        segment,
                        target=target,
                        error=None,
                        attempts=attempts,
                        stage="batch",
                        structure_warnings=warnings,
                    )
                )
            break
        else:
            event(
                f"polish batch {batch_number}/{len(batches)} falling back to "
                f"{len(batch)} single-segment calls"
            )
            batch_results.extend(fallback(batch))
            fallback_used = True
        results.extend(batch_results)
        if on_batch is not None and not fallback_used:
            on_batch(batch_results)

    return results


def apply_polished(chapter: dict[str, Any], results: list[dict[str, Any]]) -> dict[str, int]:
    """Write polished targets back by segment identity, leaving failures intact."""
    return apply_targets(chapter, results)
