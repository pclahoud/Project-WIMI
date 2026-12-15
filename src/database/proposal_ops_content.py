"""The assistant's content operations (#984 Wave 4).

Entries, notes, subjects, imports and weights. Each operation is an
:class:`~database.proposal_ops.Op` whose ``apply`` calls an existing public
mixin method -- the same one the entry form, Quick note, the tree editor or
the weight editor calls (#15, #67: never a second write path). The
operations live in five sibling modules, one per area; this module holds
what they share and :func:`register_all`, which
``proposal_ops.register_builtin_ops`` calls once per process.

The rules every operation here keeps, each one a test:

* **The student's own words** (decision 14). An entry's explanation and
  reflection are accepted only as the student's words. The MCP tool checks
  them against the student's messages when the server has them (the
  in-app panel, Wave 6) and records ``words: "checked"``; an outside
  client's conversation is invisible to WIMI, so its proposal records
  ``words: "unverified"`` and its card labels both fields with
  :data:`STUDENT_WORDS_LABEL`.
* **No device-local field and nothing parked** (#126, #831, #146): no
  operation here reads or writes a preference, and none names the
  score #146 retired, a node-weight write or a weight lock. #831 is
  decided (owner 2026-11-17): its block results are an operation here
  (``proposal_ops_block_results``), which logs entries and computes no
  figure.
* **AI text reaches the card only as a field value**; ``proposal_cards.js``
  renders ``rich`` fields through ``rich_html.js`` and everything else as
  text.
"""
from __future__ import annotations

import html as _html
import re
from typing import Any, Dict, Iterable, List, Optional

from .exceptions import ValidationError

__all__ = [
    "STUDENT_WORDS_LABEL", "COPIED_WORDS_LABEL", "WORDS_CHECKED", "WORDS_COPIED",
    "WORDS_UNVERIFIED", "words_value", "rich_pair",
    "REVIEW_SESSION_CREATE_OP", "field", "int_value", "int_list", "text_value",
    "subject_row", "subject_names", "names_line", "plain_text",
    "markup_is_formatting_only",
    "normalise_words", "register_all", "unregister_all", "content_operations",
]

#: What an outside client's entry card says beside the explanation and the
#: reflection (decision 14): WIMI cannot see that conversation.
STUDENT_WORDS_LABEL = "Your words, as given to the assistant. Check them."
WORDS_CHECKED = "checked"
WORDS_UNVERIFIED = "unverified"
#: #1102 (owner, on #1102 after Wave 1): in a loop run the student chose to
#: let copy text, the explanation is the question bank's words, copied by
#: the assistant, and the card says so in place of STUDENT_WORDS_LABEL.
WORDS_COPIED = "copied"
COPIED_WORDS_LABEL = "Copied from the question bank by the assistant. Check it."


def words_value(payload) -> str:
    """A payload's ``words``: ``checked``, ``copied`` or ``unverified``
    (anything else reads as unverified)."""
    value = (payload or {}).get("words")
    return value if value in (WORDS_CHECKED, WORDS_COPIED) else WORDS_UNVERIFIED

#: The operation an entry may depend on for its session (decision 17):
#: Wave 3's, in ``proposal_ops_plans``, filed by ``propose_review_session``.
#: Its apply returns what ``create_review_session`` made, as
#: ``{"session_id": ...}`` (``id`` and ``review_session_id`` are read too).
#: The name is Wave 3's; Wave 4 first assumed ``review_session.create``,
#: which nothing registers, and only the combined tree could see it
#: (tests/database/test_proposal_session_dependency_seam.py).
REVIEW_SESSION_CREATE_OP = "sessions.create_review_session"

#: How every session that operation makes counts its totals (#831 Wave 2):
#: from its entries. The proposal's payload never carries it, so an entry
#: filed against a still-pending session reads it from here (#1097).
PROPOSED_SESSION_TOTALS_SOURCE = "logged"


def field(key: str, label: str, value: Any, kind: str = "text",
          editable: bool = False, **extra) -> Dict[str, Any]:
    out = {"key": key, "label": label, "value": value, "kind": kind,
           "editable": editable}
    out.update(extra)
    return out


def rich_pair(key: str, label: str, value: Any, preview_label: str) -> List[Dict[str, Any]]:
    """An editable rich text and, beside it, the same text as it will look,
    rendered through ``rich_html.js`` (decision 16). The editable box shows
    the markup as text, so without the preview the student would accept
    formatted text they never saw rendered."""
    return [field(f"{key}_preview", preview_label, value, kind="rich"),
            field(key, label, value, kind="rich", editable=True)]


def int_value(payload: Dict[str, Any], key: str, label: str, *,
              required: bool = True, minimum: Optional[int] = None,
              maximum: Optional[int] = None) -> Optional[int]:
    value = payload.get(key)
    if value in (None, ""):
        if required:
            raise ValidationError(f"{label} is required.")
        return None
    if isinstance(value, bool):
        raise ValidationError(f"{label} must be a whole number.")
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ValidationError(f"{label} must be a whole number.") from None
    if isinstance(value, float) and value != number:
        raise ValidationError(f"{label} must be a whole number.")
    if minimum is not None and number < minimum:
        raise ValidationError(f"{label} must be at least {minimum}.")
    if maximum is not None and number > maximum:
        raise ValidationError(f"{label} must be at most {maximum}.")
    return number


def number_value(payload: Dict[str, Any], key: str, label: str, *,
                 required: bool = True) -> Optional[float]:
    value = payload.get(key)
    if value in (None, ""):
        if required:
            raise ValidationError(f"{label} is required.")
        return None
    if isinstance(value, bool):
        raise ValidationError(f"{label} must be a number.")
    try:
        return float(value)
    except (TypeError, ValueError):
        raise ValidationError(f"{label} must be a number.") from None


def int_list(payload: Dict[str, Any], key: str, label: str) -> Optional[List[int]]:
    value = payload.get(key)
    if value is None:
        return None
    if not isinstance(value, (list, tuple)):
        raise ValidationError(f"{label} must be a list of ids.")
    out: List[int] = []
    for item in value:
        if isinstance(item, bool):
            raise ValidationError(f"{label} must be a list of ids.")
        try:
            out.append(int(item))
        except (TypeError, ValueError):
            raise ValidationError(f"{label} must be a list of ids.") from None
    return list(dict.fromkeys(out))


def text_value(payload: Dict[str, Any], key: str, label: str, *,
               required: bool = False, limit: int = 100_000) -> Optional[str]:
    value = payload.get(key)
    if value is None:
        if required:
            raise ValidationError(f"{label} is required.")
        return None
    if not isinstance(value, str):
        raise ValidationError(f"{label} must be text.")
    if required and not value.strip():
        raise ValidationError(f"{label} is required.")
    if len(value) > limit:
        raise ValidationError(f"{label} is longer than {limit:,} characters.")
    return value


def subject_row(db, subject_id: int, *, active: bool = True):
    row = db.fetchone(
        "SELECT id, name, exam_context, dimension_id, status, level_type,"
        " exam_weight_low, exam_weight_high, relative_weight,"
        " deleted_batch_id FROM subject_nodes WHERE id = ?", (subject_id,))
    if row is None or (active and row["status"] != "active"):
        return None
    return row


def subject_names(db, ids: Iterable[int]) -> List[str]:
    names = []
    for sid in ids or []:
        row = subject_row(db, sid, active=False)
        names.append(row["name"] if row else f"subject {sid} (gone)")
    return names


def names_line(names: Iterable[str]) -> Optional[str]:
    names = list(names)
    return ", ".join(names) if names else None


_TAG = re.compile(r"<[^>]*>")


def plain_text(value: Optional[str]) -> str:
    """``value`` with markup removed and entities decoded, for comparing
    words, never for display."""
    return _html.unescape(_TAG.sub(" ", value or ""))


#: Tags that only format the student's words: bare, no attributes. Anything
#: else -- a link, an image, a ``title`` tooltip, a comment -- carries text
#: or an address the words check cannot see, so it is not "checked".
_FORMATTING_TAG = re.compile(
    r"</?(?:p|br|b|strong|i|em|u|s|ul|ol|li|sub|sup)\s*/?>", re.IGNORECASE)


def markup_is_formatting_only(value: Optional[str]) -> bool:
    """True when every tag in ``value`` is a bare formatting tag, so its
    plain text is ALL it carries (decision 14). A comment, an attribute or
    any other element makes it False."""
    text = value or ""
    if "<!--" in text:
        return False
    return all(_FORMATTING_TAG.fullmatch(m.group(0)) for m in _TAG.finditer(text))


def normalise_words(value: Optional[str]) -> str:
    """Whitespace-normalised plain text (decision 14's comparison)."""
    return " ".join(plain_text(value).split())


def content_operations():
    """Every Wave 4 operation, from the five area modules, #1031's
    image caption (``proposal_ops_media``) and #1107's session import
    (``proposal_ops_session_import``)."""
    from . import (
        proposal_ops_block_results, proposal_ops_entries, proposal_ops_imports,
        proposal_ops_levels, proposal_ops_media, proposal_ops_notes,
        proposal_ops_session_import, proposal_ops_subjects, proposal_ops_weights,
    )
    return (proposal_ops_entries.OPERATIONS + proposal_ops_notes.OPERATIONS
            + proposal_ops_subjects.OPERATIONS + proposal_ops_imports.OPERATIONS
            + proposal_ops_weights.OPERATIONS
            + proposal_ops_media.OPERATIONS  # #1031: image captions
            + proposal_ops_block_results.OPERATIONS  # #831 Wave 4
            + proposal_ops_session_import.OPERATIONS  # #1107: session import
            + proposal_ops_levels.OPERATIONS)  # #1159 Wave 4: levels


def register_all() -> None:
    """Register every Wave 4 operation. Idempotent."""
    from . import proposal_ops
    for op in content_operations():
        proposal_ops.register(op)


def unregister_all() -> None:
    from . import proposal_ops
    for op in content_operations():
        proposal_ops.unregister(op.name)
