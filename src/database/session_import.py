"""The session import's file handling, shared by every caller (#1107).

The session import takes a JSON file of questions (a question-bank scraper's
output, or one written by hand or by an assistant) and makes ONE new review
session holding one entry per question. Two callers reach it:

* the student, through Session Setup's *Import Session* wizard
  (``session_import.js`` -> the ``executeSessionImport`` slot), and
* an assistant, through ``propose_session_import`` and the
  ``import.session`` proposal (``proposal_ops_session_import``).

Both go through :meth:`ImportExportMixin.import_session_questions`, which
uses the pure helpers here, so there is one reading of the file and one
writer (#67's rule: never a second path). The format these helpers read is
documented in ``docs/examples/session_import_format.md``; change one and
change the other.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

__all__ = [
    "TARGET_FIELDS", "TEXT_TARGETS", "NUMBER_TARGETS", "SKIP_TARGET",
    "SESSION_KINDS", "flatten_question_fields", "apply_field_mappings",
    "normalise_duration", "identity_mappings",
]

#: The entry fields a file's question fields can be mapped onto, in the
#: wizard's order. ``session_import.js``'s ``TARGET_FIELDS`` lists the same
#: values (tests/test_session_import_guide.py holds the two equal).
TARGET_FIELDS: Tuple[str, ...] = (
    "question_id", "user_answer", "correct_answer", "explanation",
    "reflection", "notes", "perceived_difficulty", "time_spent_seconds",
)

#: A mapping to this target is ignored.
SKIP_TARGET = "(skip)"

#: Targets whose value is a whole number: the first source with a value is
#: taken and the rest are ignored; a value that is not a whole number leaves
#: the field empty.
NUMBER_TARGETS = frozenset({"perceived_difficulty", "time_spent_seconds"})

#: Every other target: several sources mapped to one are joined in
#: ``merge_order`` with ``<hr>`` between them.
TEXT_TARGETS = tuple(t for t in TARGET_FIELDS if t not in NUMBER_TARGETS)

#: The kinds a session may be (#998); ``None`` is unspecified.
SESSION_KINDS = ("practice", "practice_exam")


def flatten_question_fields(question: Dict[str, Any]) -> Dict[str, Any]:
    """``question`` with its two nested lists made into mappable text.

    * ``answer_choices`` (a list of ``{letter, text, is_correct}``) becomes
      ``answer_choices_text``: one line per choice, ``"B. text"``, with
      `` [CORRECT]`` after a choice whose ``is_correct`` is true.
    * ``anki_cards`` (a list of ``{card_id, card_name, deck}``) becomes
      ``anki_card_ids``: each card's parts joined with `` | ``, cards
      joined with ``; ``.

    The original fields are kept (the images loop reads ``images``).
    """
    flat = dict(question)

    choices = question.get("answer_choices")
    if isinstance(choices, list) and choices:
        lines = []
        for c in choices:
            prefix = f"{c.get('letter', '')}. " if c.get("letter") else ""
            marker = " [CORRECT]" if c.get("is_correct") else ""
            lines.append(f"{prefix}{c.get('text', '')}{marker}")
        flat["answer_choices_text"] = "\n".join(lines)

    cards = question.get("anki_cards")
    if isinstance(cards, list) and cards:
        parts = []
        for c in cards:
            card_parts = []
            if c.get("card_id"):
                card_parts.append(c["card_id"])
            if c.get("card_name"):
                card_parts.append(c["card_name"])
            if c.get("deck"):
                card_parts.append(f"deck: {c['deck']}")
            if card_parts:
                parts.append(" | ".join(card_parts))
        if parts:
            flat["anki_card_ids"] = "; ".join(parts)

    return flat


def apply_field_mappings(question: Dict[str, Any], mappings: List[Dict[str, Any]]) -> Dict[str, Any]:
    """The entry fields ``mappings`` makes from one flattened question.

    Each mapping is ``{source, target, merge_order}``. A mapping with no
    source, no target or the target ``(skip)`` is ignored. Several sources
    on one text target are joined in ``merge_order`` with ``<hr>``; a number
    target takes the first source's value as a whole number, or nothing.
    A source the question does not have, or whose value is null, adds
    nothing.
    """
    target_groups: Dict[str, List[Tuple[Any, str]]] = {}
    for mapping in mappings or []:
        source = mapping.get("source", "")
        target = mapping.get("target", "")
        if not source or not target or target == SKIP_TARGET:
            continue
        merge_order = mapping.get("merge_order", 0)
        target_groups.setdefault(target, []).append((merge_order, source))

    result: Dict[str, Any] = {}
    for target, sources in target_groups.items():
        sources.sort(key=lambda x: x[0])
        values = []
        for _, source_key in sources:
            val = question.get(source_key)
            if val is not None:
                values.append(str(val))
        if values:
            if target in NUMBER_TARGETS:
                try:
                    result[target] = int(values[0])
                except (ValueError, TypeError):
                    pass
            else:
                result[target] = "<hr>".join(values) if len(values) > 1 else values[0]
    return result


def identity_mappings() -> List[Dict[str, Any]]:
    """Each entry field mapped from the question field of the same name:
    what ``propose_session_import`` uses when it is given no mappings."""
    return [{"source": t, "target": t, "merge_order": 0} for t in TARGET_FIELDS]


def normalise_duration(value: Any) -> Optional[int]:
    """A session length in minutes, or ``None`` for no limit: an absent,
    empty or zero value means no limit."""
    if value is None:
        return None
    duration = int(value) if value else None
    return None if duration == 0 else duration
