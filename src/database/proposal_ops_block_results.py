"""Block results through the assistant (#831 Wave 4).

Two operations:

``entry.block_results``
    A question bank's results for one block, read by the assistant from a
    selection the student sent, as ONE proposal with one editable table and
    one Accept (owner, #831). Every row is matched against the session's
    entries, right or wrong (:mod:`database.block_results`): a match is
    skipped and shown, a missing question id is filled on a matched entry,
    and the rest are logged through ``create_question_entry`` -- the entry
    form's own write. Up to :data:`MAX_BLOCK_ROWS` rows. An omitted question
    is logged as a mistake and labelled *Omitted* on the card. Only a new
    (``logged``) session takes block results; an older one is refused.
``bank.category_subjects``
    Correct the bank's remembered category -> subject mappings on one exam:
    set some, forget others (owner 2026-11-19: mappings are correctable on
    the next block's card, on an assistant proposal like this one, and in
    Settings -> Question banks).

**The bank's results format** (owner 2026-11-19, "the first run of the
assistant searches for itself, and then confirms with the user"; changed by
the owner 2026-11-25 on #1117). The payload names the columns the assistant
read: the result column, the category columns and the question id column.
A block applies at once, like a single entry, whether or not the bank has a
remembered format: nothing waits for a confirmation. What it would remember
(the format, when the bank has none on this exam or the assistant read
different columns, and the category -> subject mappings) is kept in the
result as ``pending_memory`` and written when the student first saves one of
the block's entries (owner: "Once I Save one";
:func:`write_pending_memory`, called from
``EntriesMixin.finish_assistant_review``), per (bank, exam)
(``SourcesMixin.set_bank_result_format``, m050). A later block on that exam
in the same format shows it as remembered.

**What the card may change.** Two editable fields: ``choices`` (per row: the
subject, the action and, so a misread can be put right, the result) and,
when the format is not the remembered one, ``format``. ``validate`` folds both into
the payload and matches again. The rows themselves -- which questions, their
bank ids and categories -- are never editable on the card; that is what the
MCP tool's source check vouches for.

**Undo is row by row** (owner's answer 7 on #984): each entry is deleted
only if it is exactly as accepting made it; one edited since is kept and
named; a filled question id is put back only if it still holds what was
written; the bank's memory is restored only where it still holds what was
written. A whole-proposal check would let one filled-in reflection block
undoing the other 39 rows.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from . import block_results as matching
from .exceptions import ValidationError
from .proposal_ops import Op, digest
from .proposal_ops_content import field, int_value
from .proposal_ops_entries import (
    IS_DRAFT_REFUSAL, _check_subjects, _subject_state, apply_primary_parents,
    entry_state, session_for,
)

__all__ = ["MAX_BLOCK_ROWS", "write_pending_memory", "BLOCK_RESULTS_OP", "BANK_MAPPINGS_OP", "OPERATIONS",
           "SOURCE_CHECKED", "SOURCE_UNVERIFIED", "UNVERIFIED_SOURCE_LINE",
           "format_line", "row_counts"]

BLOCK_RESULTS_OP = "entry.block_results"
BANK_MAPPINGS_OP = "bank.category_subjects"

#: Owner's answer 3 on the Wave 4 plan: a block of up to 100 questions.
MAX_BLOCK_ROWS = 100
MAX_BANK_LABEL_CHARS = 100
MAX_QID_CHARS = 40
MAX_MAPPING_ITEMS = 200

SOURCE_CHECKED = "checked"
SOURCE_UNVERIFIED = "unverified"
#: An outside client's rows: WIMI cannot see the text they were read from.
UNVERIFIED_SOURCE_LINE = ("Read by an assistant from text WIMI cannot see; "
                          "check each row.")

RESULT_LABELS = {"correct": "Right", "incorrect": "Wrong", "omitted": "Omitted"}
ACTIONS = ("log", "skip")
MAPPED_BY = ("remembered", "assistant", "student")


def _plural(n: int, one: str, many: Optional[str] = None) -> str:
    return f"{n} {one if n == 1 else (many or one + 's')}"


# -- shared reads -------------------------------------------------------------

def _bank_name(db, source_id) -> Optional[str]:
    if source_id is None:
        return None
    row = db.fetchone("SELECT source_name FROM question_sources WHERE id = ?",
                      (source_id,))
    return row["source_name"] if row else None


def _remembered_format(db, source_id, exam_id):
    """The format remembered for this bank ON THIS EXAM (m050 is per
    (bank, exam), owner #831 comment 14474), or None."""
    if source_id is None or exam_id is None:
        return None
    try:
        return db.get_bank_result_format(source_id, exam_id)
    except ValidationError:
        return None


def _remembered_map(db, source_id, exam_id) -> Dict[str, Dict[str, Any]]:
    """``{category_key: mapping}``, active subjects only."""
    if source_id is None:
        return {}
    try:
        rows = db.get_bank_category_subjects(source_id, exam_id)
    except ValidationError:
        return {}
    return {r["category_key"]: r for r in rows if not r["stale"]}


def format_status(db, payload) -> str:
    """``remembered`` (the format remembered for this bank on this exam is
    the one read), ``changed`` (there is one and the assistant read other
    columns), ``new`` (none yet on this exam) or ``no_bank`` (the session
    has no bank, so nothing can be remembered)."""
    source_id = payload.get("question_source_id")
    if source_id is None:
        return "no_bank"
    remembered = _remembered_format(db, source_id, payload.get("exam_context_id"))
    if remembered is None:
        return "new"
    return ("remembered" if db.bank_formats_equal(remembered, payload.get("format"))
            else "changed")


def format_line(fmt: Optional[Dict[str, Any]]) -> str:
    """WIMI's reading of a format, in one sentence."""
    if not fmt:
        return "No format."
    parts = [f"Result from column “{fmt['result_column']}”"]
    cats = fmt.get("category_columns") or []
    if cats:
        parts.append("categories from " + ", ".join(f"“{c}”" for c in cats))
    else:
        parts.append("no category columns")
    if fmt.get("question_id_column"):
        parts.append(f"question ids from “{fmt['question_id_column']}”")
    return "; ".join(parts) + "."


def _needs_subject(row) -> bool:
    """A row to log with no subject. Allowed (owner 2026-11-21, #831): it is
    logged with no subject and so arrives as a draft (#462's definition); the
    card says how many. The name is kept for row_counts' key."""
    return row["action"] == "log" and not row.get("subject_id")


def row_counts(payload) -> Dict[str, int]:
    rows = payload.get("rows") or []
    log = [r for r in rows if r["action"] == "log"]
    return {
        "rows": len(rows),
        "new_correct": sum(1 for r in log if r["result"] == "correct"),
        "new_incorrect": sum(1 for r in log if r["result"] != "correct"),
        "already_logged": sum(1 for r in rows if r["action"] == "skip" and r.get("match")
                              and r["match"]["kind"] == "already_logged"),
        "conflicts": sum(1 for r in rows if r.get("match")
                         and r["match"]["kind"] == "conflict"),
        "skipped": sum(1 for r in rows if r["action"] == "skip"),
        "needing_subject": sum(1 for r in rows if _needs_subject(r)),
    }


# -- entry.block_results: validate --------------------------------------------

def _clean_text(value, label, limit, *, required=False) -> Optional[str]:
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            raise ValidationError(f"{label} is required.")
        return None
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise ValidationError(f"{label} must be text.")
    clean = " ".join(str(value).split())
    if len(clean) > limit:
        raise ValidationError(f"{label} is longer than {limit} characters.")
    return clean


def _rows(db, raw_rows, trusted: bool = False) -> List[Dict[str, Any]]:
    """The rows, checked. ``trusted`` is True only when re-validating a
    STORED payload (the card's edits on Accept): then the student's marks
    (``mapped_by``/``result_by``/``action_by`` ``"student"``) and the match
    and action the card was drawn with are kept. From the assistant they
    are dropped, so a client cannot pass a row off as the student's choice
    (review of PR #1076, finding 4)."""
    if not isinstance(raw_rows, list) or not raw_rows:
        raise ValidationError(
            "Block results need at least one row: one per question in the "
            "selection.")
    if len(raw_rows) > MAX_BLOCK_ROWS:
        raise ValidationError(
            f"A block holds at most {MAX_BLOCK_ROWS} questions; this one has "
            f"{len(raw_rows)}. Propose it in two parts.")
    out, positions, qids = [], set(), {}
    for index, raw in enumerate(raw_rows, start=1):
        if not isinstance(raw, dict):
            raise ValidationError(f"Row {index} is not a question.")
        position = raw.get("position", index)
        if isinstance(position, bool):
            raise ValidationError(f"Row {index}'s position must be a whole number.")
        try:
            position = int(position)
        except (TypeError, ValueError):
            raise ValidationError(
                f"Row {index}'s position must be a whole number.") from None
        if not 1 <= position <= MAX_BLOCK_ROWS:
            raise ValidationError(
                f"Row {index}'s position must be from 1 to {MAX_BLOCK_ROWS}.")
        if position in positions:
            raise ValidationError(
                f"Question {position} appears twice. Each question is one row.")
        positions.add(position)
        qid = _clean_text(raw.get("bank_qid"), f"Question {position}'s bank id",
                          MAX_QID_CHARS)
        if qid is not None:
            key = matching.normalise_qid(qid)
            if key in qids:
                raise ValidationError(
                    f"Questions {qids[key]} and {position} have the same bank id "
                    f"({qid}). Each question is one row.")
            qids[key] = position
        result = raw.get("result")
        if result not in matching.RESULTS:
            raise ValidationError(
                f"Question {position} needs its result as the bank shows it: "
                f"correct, incorrect or omitted. WIMI never guesses one.")
        try:
            parts = db.bank_category_parts(raw.get("bank_category"))
        except ValidationError as exc:
            raise ValidationError(f"Question {position}: {exc}") from None
        if len(parts) > db.MAX_CATEGORY_COLUMNS:
            raise ValidationError(
                f"Question {position} has more than {db.MAX_CATEGORY_COLUMNS} "
                f"categories.")
        if any(len(p) > db.MAX_CATEGORY_PART_CHARS for p in parts):
            raise ValidationError(
                f"Question {position}'s category is longer than "
                f"{db.MAX_CATEGORY_PART_CHARS} characters.")
        subject_id = int_value(raw, "subject_id", f"Question {position}'s subject",
                               required=False)
        mapped_by = raw.get("mapped_by") if raw.get("mapped_by") in MAPPED_BY else None
        if not trusted and mapped_by == "student":
            mapped_by = None
        if subject_id is not None and mapped_by is None:
            mapped_by = "assistant"
        row = {"key": f"r{position}", "position": position, "bank_qid": qid,
               "result": result, "bank_category": parts, "subject_id": subject_id,
               "mapped_by": mapped_by if subject_id is not None else None}
        if trusted:
            for mark in ("result_by", "action_by"):
                if raw.get(mark) == "student":
                    row[mark] = "student"
            if raw.get("action") in ACTIONS:
                row["action"] = raw["action"]
            # What the card showed for this row, so a match that appears only
            # on Accept is never acted on unseen (review finding 1).
            row["drawn_match"] = raw.get("match") if isinstance(raw.get("match"), dict) else None
            row["drawn_action"] = row.get("action")
        out.append(row)
    out.sort(key=lambda r: r["position"])
    return out


def _fold_choices(rows, choices) -> None:
    """The card's edits, row by row: subject, action and result."""
    if choices in (None, {}):
        return
    if not isinstance(choices, dict):
        raise ValidationError("The table's choices are per row.")
    by_key = {r["key"]: r for r in rows}
    for key, choice in choices.items():
        row = by_key.get(str(key))
        if row is None:
            raise ValidationError(f"The table has no row {key!r}.")
        if not isinstance(choice, dict):
            raise ValidationError(f"Row {key}'s choice is a subject and an action.")
        if "subject_id" in choice:
            sid = choice["subject_id"]
            if sid in (None, ""):
                if row.get("subject_id") is not None:
                    row["subject_id"], row["mapped_by"] = None, None
            else:
                sid = int_value(choice, "subject_id",
                                f"Question {row['position']}'s subject")
                if sid != row.get("subject_id"):
                    row["subject_id"], row["mapped_by"] = sid, "student"
        if "action" in choice:
            if choice["action"] not in ACTIONS:
                raise ValidationError(
                    f"Question {row['position']} is either added or skipped.")
            # Only a CHANGE from what the card showed is the student's choice
            # (review finding 1): the card sends every row's action, and
            # treating an unchanged one as chosen kept "log" on a row that
            # now matches an entry, logging one mistake twice.
            if choice["action"] != row.get("action"):
                row["action"] = choice["action"]
                row["action_by"] = "student"
        if "result" in choice and choice["result"] != row["result"]:
            if choice["result"] not in matching.RESULTS:
                raise ValidationError(
                    f"Question {row['position']}'s result is right, wrong or omitted.")
            row["result"] = choice["result"]
            row["result_by"] = "student"


def _fill_from_memory(rows, remembered) -> None:
    """A remembered category beats the assistant's suggestion; the
    student's own choice on the card beats both."""
    for row in rows:
        if not row["bank_category"] or row.get("mapped_by") == "student":
            continue
        hit = remembered.get(matching_key(row))
        if hit is not None:
            row["subject_id"], row["mapped_by"] = hit["subject_id"], "remembered"


def matching_key(row) -> str:
    from .domains.sources import SourcesMixin
    return SourcesMixin.bank_category_key(row["bank_category"])


def _block_validate(db, payload):
    if "is_draft" in payload:
        raise ValidationError(IS_DRAFT_REFUSAL)
    session_id = int_value(payload, "review_session_id", "review_session_id")
    session = session_for(db, session_id)
    if session is None:
        raise ValidationError(f"There is no review session {session_id}.")
    if session.totals_source != "logged":
        raise ValidationError(
            "This session records only the questions the student got wrong, so "
            "a block's results cannot go into it. Ask the student to start a "
            "new session in Session Setup, then send the block again.")
    source_id = session.question_source_id
    bank_label = _clean_text(payload.get("bank_label"), "The bank's name",
                             MAX_BANK_LABEL_CHARS)
    raw_format = payload.get("format")
    if raw_format is None:
        raise ValidationError(
            "Say how the results were read: format.result_column (the column "
            "that says right or wrong) and format.category_columns.")
    fmt = db.normalise_bank_result_format(raw_format)
    confirmed = bool(payload.get("format_confirmed"))
    card_format = payload.get("format_choice")
    if isinstance(card_format, dict):
        fmt = db.normalise_bank_result_format(card_format)
        confirmed = card_format.get("confirmed") is True
    trusted = "choices" in payload or "format_choice" in payload
    rows = _rows(db, payload.get("rows"), trusted=trusted)
    _fold_choices(rows, payload.get("choices"))
    _fill_from_memory(rows, _remembered_map(db, source_id, session.exam_context_id))
    _check_subjects(db, [r["subject_id"] for r in rows if r.get("subject_id")],
                    "Subjects", session.exam_name)
    matched, unmatched, unusable = matching.match_rows(db, session_id, rows, fmt)
    for row in matched:
        if "action" not in row or row.get("action_by") != "student":
            row["action"] = "skip" if row["match"] is not None else "log"
        if row["match"] and row["match"]["kind"] == "conflict" and row.get("action_by") != "student":
            row["action"] = "skip"
    if trusted:
        # A row the card showed as unmatched, to be added, that matches an
        # entry only now (the student chose its subject, say): Accept must
        # never add or skip something the card did not show, so it waits
        # and says so (review finding 1).
        surprises = [r for r in matched
                     if r.get("drawn_match") is None and r.get("match") is not None
                     and r.get("drawn_action") == "log" and r.get("action_by") != "student"]
        # And the reverse (round-2 review C): a row the card showed as
        # already logged, to skip, that no longer matches after the student
        # changed its subject or result. It stays skipped, as the card shows
        # it, and is never added unseen; Add anyway (a changed action) adds
        # it. Round 3 (F3) replaced a refusal here: the card sends the drawn
        # Skip again on the next Accept, so a refusal could never be cleared
        # by choosing Skip.
        for r in matched:
            if (r.get("drawn_match") is not None and r.get("match") is None
                    and r.get("drawn_action") == "skip" and r.get("action_by") != "student"):
                r["action"] = "skip"
        if surprises:
            names = "; ".join(f"question {r['position']} now matches "
                              f"{r['match']['entry_label']}" for r in surprises)
            raise ValidationError(
                f"Nothing was added: {names}, which the table did not show. Set "
                f"{'it' if len(surprises) == 1 else 'them'} to Skip if "
                f"{'it is' if len(surprises) == 1 else 'they are'} already logged, "
                f"then Accept; if not, Reject and ask the assistant to send the "
                f"block again.")
    for row in matched:
        row.pop("drawn_match", None)
        row.pop("drawn_action", None)
    source_check = (SOURCE_CHECKED if payload.get("source_check") == SOURCE_CHECKED
                    else SOURCE_UNVERIFIED)
    return {
        "review_session_id": session_id,
        "question_source_id": source_id,
        "exam_context_id": session.exam_context_id,
        "bank_label": bank_label,
        "format": fmt,
        "format_confirmed": confirmed,
        "remember": payload.get("remember", True) is not False,
        "source_check": source_check,
        "rows": matched,
        "unmatched": unmatched,
        "unusable": unusable,
    }


# -- entry.block_results: describe --------------------------------------------

def _subject_label(db, sid) -> Optional[str]:
    if not sid:
        return None
    try:
        return db._subject_path_label(sid)
    except Exception:  # noqa: BLE001
        return f"subject {sid}"


def _match_label(row) -> Optional[str]:
    match = row.get("match")
    if not match:
        return None
    how = {"question_id": "by question id", "position": "by position",
           "subject": "by subject",
           "same_block": "from this same block, sent before"}[match["how"]]
    if match["kind"] == "conflict":
        text = (f"{match['entry_label']}, {how}: it is logged the other way, "
                f"so it is left as it is")
    else:
        text = f"{match['entry_label']}, {how}"
    if row.get("duplicate_entry_ids"):
        text += (f"; entr{'y' if len(row['duplicate_entry_ids']) == 1 else 'ies'} "
                 + ", ".join(f"#{i}" for i in row["duplicate_entry_ids"])
                 + " may be a duplicate")
    return text


def _remember_plan(db, payload):
    """``(items, conflicting_labels, new, changed)``: what accepting would
    remember for the bank on this exam."""
    by_key: Dict[str, set] = {}
    labels: Dict[str, str] = {}
    for row in payload["rows"]:
        if not row["bank_category"] or not row.get("subject_id"):
            continue
        # A skipped or conflicting row's subject was never acted on, so it is
        # remembered only when the student chose it (review finding 8).
        if row["action"] != "log" and row.get("mapped_by") != "student":
            continue
        key = matching_key(row)
        by_key.setdefault(key, set()).add(row["subject_id"])
        labels[key] = db.bank_category_label(row["bank_category"])
    remembered = _remembered_map(db, payload["question_source_id"],
                                 payload["exam_context_id"])
    items, conflicting, new, changed = [], [], 0, 0
    for key in sorted(by_key):
        subjects = by_key[key]
        if len(subjects) > 1:
            conflicting.append(labels[key])
            continue
        sid = next(iter(subjects))
        old = remembered.get(key)
        if old is not None and old["subject_id"] == sid:
            continue
        if old is None:
            new += 1
        else:
            changed += 1
        items.append({"category": labels[key], "category_key": key, "subject_id": sid})
    return items, conflicting, new, changed


def _remember_line(db, payload) -> str:
    bank = _bank_name(db, payload["question_source_id"])
    if bank is None:
        return ("This session has no question bank, so WIMI will not remember "
                "these categories or how the table reads. To have them remembered, "
                "set the session's bank in Session Setup.")
    if not payload.get("remember"):
        return f"WIMI will not remember these categories for {bank}."
    items, conflicting, new, changed = _remember_plan(db, payload)
    exam = db._owned_exam_name(payload["exam_context_id"])
    if items:
        line = (f"WIMI will remember {_plural(len(items), 'category', 'categories')} "
                f"for {bank} on {exam} ({new} new, {changed} changed) once you "
                f"save one of these entries.")
    else:
        line = f"Nothing new to remember for {bank} on {exam}."
    if conflicting:
        line += (" Not remembered, because rows give them different subjects: "
                 + ", ".join(f"“{c}”" for c in conflicting) + ".")
    return line


def _format_field(db, payload):
    status = format_status(db, payload)
    fmt = payload["format"]
    if status == "remembered":
        bank = _bank_name(db, payload["question_source_id"])
        exam = db._owned_exam_name(payload["exam_context_id"])
        return field("format_remembered", "Results format",
                     f"{format_line(fmt)} Remembered for {bank} on {exam}.")
    remembered = _remembered_format(db, payload.get("question_source_id"),
                                    payload.get("exam_context_id"))
    return field(
        "format_choice", "How WIMI read this table",
        {"result_column": fmt["result_column"],
         "category_columns": fmt["category_columns"],
         "question_id_column": fmt["question_id_column"],
         "status": status,
         "bank": _bank_name(db, payload.get("question_source_id")),
         "exam": db._owned_exam_name(payload["exam_context_id"]),
         "line": format_line(fmt),
         "remembered_line": format_line(remembered) if remembered else None},
        kind="block_format", editable=True)


def _local_day(stamp) -> Optional[str]:
    """SQLite's UTC ``applied_at`` as the student's own calendar day (#286)."""
    from datetime import datetime, timezone
    if not stamp:
        return None
    try:
        when = datetime.fromisoformat(str(stamp).replace(" ", "T"))
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return when.astimezone().date().isoformat()


def _block_describe(db, payload):
    session = session_for(db, payload["review_session_id"])
    if session is None:
        raise ValidationError("The session is no longer there.")
    bank = _bank_name(db, payload["question_source_id"])
    counts = row_counts(payload)
    where = session.session_name or "Untitled session"
    when = session.date_encountered
    to_add = counts["new_correct"] + counts["new_incorrect"]
    parts = [f"{counts['new_correct']} right and {counts['new_incorrect']} wrong to add"]
    if counts["already_logged"]:
        parts.append(f"{counts['already_logged']} already logged")
    if counts["conflicts"]:
        parts.append(f"{_plural(counts['conflicts'], 'conflict')}")
    sentence = (f"Log {_plural(counts['rows'], 'question')}"
                f"{' from ' + bank if bank else ''} in {where} ({when}): "
                + "; ".join(parts) + ".")
    if not to_add:
        sentence = (f"{_plural(counts['rows'], 'question')}"
                    f"{' from ' + bank if bank else ''} in {where} ({when}): "
                    f"nothing new to add; " + "; ".join(parts[1:] or ["every row is skipped"])
                    + ".")
    rows = []
    for row in payload["rows"]:
        rows.append({
            "key": row["key"], "position": row["position"],
            "bank_qid": row["bank_qid"], "result": row["result"],
            "result_label": RESULT_LABELS[row["result"]],
            "result_by": row.get("result_by"),
            "category_label": db.bank_category_label(row["bank_category"]) or None,
            "subject_id": row.get("subject_id"),
            "subject_label": _subject_label(db, row.get("subject_id")),
            "mapped_by": row.get("mapped_by"),
            "match_kind": row["match"]["kind"] if row.get("match") else None,
            "match_label": _match_label(row),
            "action": row["action"],
        })
    fields = []
    same = [r for r in payload["rows"] if r.get("match") and r["match"]["how"] == "same_block"]
    # Counted by what WIMI will do now: a row the student set to Add anyway
    # is no longer "marked Skip" (round-4 review, 2).
    still_skipped = [r for r in same if r["action"] == "skip"]
    if still_skipped:
        # Loud, at the top (round-3 review F2): a resend recognised without
        # bank ids could still be a new block that happens to look the same.
        # Its own name: `when` is the session's date, used by the Session
        # field below (round-4 review, 1).
        accepted_on = _local_day(same[0]["match"].get("accepted_at")) or "an earlier day"
        fields.append(field(
            "same_block", "This looks like a block you already accepted",
            f"This looks like the block you accepted on {accepted_on}; its "
            f"{len(still_skipped)} "
            f"rows are marked Skip. Choose Add anyway on any row that is new."))
    fields += [
        field("session", "Session",
              f"{where} ({when}, {session.exam_name})"
              + (f", {bank}" if bank else ", no question bank")),
    ]
    if payload.get("bank_label") and bank and (
            payload["bank_label"].casefold() not in bank.casefold()
            and bank.casefold() not in payload["bank_label"].casefold()):
        fields.append(field(
            "bank_mismatch", "Check the bank",
            f"The table says it is from {payload['bank_label']}, but this "
            f"session's bank is {bank}."))
    fields.append(_format_field(db, payload))
    fields.append(field(
        "choices", "The block", {
            "exam_context_id": payload["exam_context_id"],
            "rows": rows, "counts": counts},
        kind="block_results", editable=True))
    if payload.get("unusable"):
        fields.append(field(
            "unusable", "WIMI could not match these",
            ", ".join(u["entry_label"] for u in payload["unusable"])
            + ". They have no subject and no question id; if one is a row "
              "above, set that row to Skip."))
    if payload.get("unmatched"):
        fields.append(field(
            "unmatched", "Already in the session, not in this table",
            ", ".join(u["entry_label"] for u in payload["unmatched"]) + "."))
    fields.append(field("remember", "Remembering", _remember_line(db, payload)))
    if payload.get("source_check") != SOURCE_CHECKED:
        fields.append(field("source", "Where the rows came from", UNVERIFIED_SOURCE_LINE))
    return {"sentence": sentence, "fields": fields}


def _block_fingerprint(db, payload):
    session = session_for(db, payload["review_session_id"])
    anchor = None
    if session is not None:
        anchor = (session.id, session.exam_context_id, session.question_source_id,
                  session.totals_source)
    entries = [(e["id"], e["is_correct"], matching.normalise_qid(e["question_id"]),
                e["primaries"])
               for e in matching.session_entries(db, payload["review_session_id"])]
    subjects = sorted({r["subject_id"] for r in payload["rows"] if r.get("subject_id")})
    return digest(BLOCK_RESULTS_OP, anchor, entries, _subject_state(db, subjects))


def _memory_keys(db, payload) -> List[str]:
    items, *_ = _remember_plan(db, payload)
    return [i["category_key"] for i in items]


def _block_capture(db, payload):
    source_id = payload["question_source_id"]
    if source_id is None:
        return {"mappings": {}, "format": None}
    return {"mappings": db.bank_mapping_rows(source_id, payload["exam_context_id"],
                                             _memory_keys(db, payload)),
            "format": _remembered_format(db, source_id, payload["exam_context_id"])}


def _block_apply(db, payload, _dependency):
    session = session_for(db, payload["review_session_id"])
    if session is None or session.totals_source != "logged":
        raise ValidationError("This session cannot take a block's results.")
    # No format check (owner 2026-11-25, #1117): a block applies at once,
    # like a single entry; what it would remember waits for a Save below.
    entries = []
    for row in sorted(payload["rows"], key=lambda r: r["position"]):
        if row["action"] != "log":
            continue
        sid = row["subject_id"]
        entry = db.create_question_entry(
            review_session_id=session.id, user_answer="", correct_answer="",
            # The bank's id, or nothing: a row number is not a bank id, and
            # stored as one it made the next block in this session match by
            # position and log nothing (review finding 2).
            question_id=row["bank_qid"],
            primary_subject_ids=[sid] if sid else [],
            is_correct=row["result"] == "correct",
            # #1117 decision 4: a draft until the student goes through it.
            assistant_review=True)
        apply_primary_parents(db, entry.id, [sid] if sid else [], {})
        entries.append({"row_key": row["key"], "entry_id": entry.id,
                        "position": row["position"]})
    filled = []
    for row in payload["rows"]:
        match = row.get("match")
        if (row["action"] != "skip" or not match or match["kind"] != "already_logged"
                or not row["bank_qid"]):
            continue
        current = db.fetchone("SELECT question_id FROM question_entries WHERE id = ?",
                              (match["entry_id"],))
        if current is None or (current["question_id"] or "").strip():
            continue
        db.update_question_entry(match["entry_id"], question_id=row["bank_qid"])
        filled.append({"entry_id": match["entry_id"], "before": current["question_id"],
                       "after": row["bank_qid"]})
    # Owner 2026-11-25 (#1117), "Once I Save one": nothing is remembered
    # for the bank yet. The plan is kept in the result and written when the
    # student first saves one of these entries (write_pending_memory).
    pending = _pending_memory(db, payload)
    for item in entries:
        item["state"] = entry_state(db, item["entry_id"])
    for item in filled:
        item["state"] = entry_state(db, item["entry_id"])
    return {"review_session_id": session.id,
            "question_source_id": payload["question_source_id"],
            "exam_context_id": payload["exam_context_id"],
            "entries": entries, "filled": filled, "remembered": {},
            "format_written": None, "pending_memory": pending}


def _pending_memory(db, payload) -> Optional[Dict[str, Any]]:
    """What accepting would have remembered, held until a Save: the
    categories (when ``remember``) and the format (when it is new or read
    differently from the one remembered). None when there is nothing."""
    if payload["question_source_id"] is None:
        return None
    items: List[Dict[str, Any]] = []
    if payload.get("remember"):
        items, *_ = _remember_plan(db, payload)
    fmt = (payload["format"] if format_status(db, payload) in ("new", "changed")
           else None)
    if not items and fmt is None:
        return None
    return {"format": fmt, "categories": items}


def write_pending_memory(db, before, result, entry_id):
    """The student saved ``entry_id``, one of this block's entries (#1117,
    owner 2026-11-25): write what the block would remember, if it still
    waits. Returns ``(result, marks)``, the result updated so nothing is
    written twice, or ``(None, [])`` when nothing waits.

    Nothing is overwritten that changed after the block was applied: a
    category remembered since (whatever subject) or a format remembered
    since keeps what it holds. Only a value still as ``before`` captured it
    is written, so the block's Undo restores exactly what it found."""
    memory = (result or {}).get("pending_memory")
    if not memory:
        return None, []
    source_id = result.get("question_source_id")
    exam_id = result.get("exam_context_id")
    before = before or {}
    captured = before.get("mappings") or {}
    remembered = dict(result.get("remembered") or {})
    format_written = result.get("format_written")
    marks = []
    for item in memory.get("categories") or []:
        key = item["category_key"]
        try:
            now = db.bank_mapping_rows(source_id, exam_id, [key]).get(key)
        except ValidationError:
            break  # the bank is gone
        was = captured.get(key)
        if ((now or {}).get("subject_node_id")) != ((was or {}).get("subject_node_id")):
            continue  # remembered since: left as it is
        try:
            db.set_bank_category_subjects(source_id, exam_id, [
                {"category": item["category"], "subject_id": item["subject_id"]}])
        except ValidationError:
            continue  # the subject went since
        remembered[key] = item["subject_id"]
    if remembered and not result.get("remembered"):
        marks.append(("question_source", source_id, "category_subjects"))
    fmt = memory.get("format")
    if fmt is not None and format_written is None:
        now_format = _remembered_format(db, source_id, exam_id)
        if db.bank_formats_equal(now_format, before.get("format")):
            try:
                format_written = db.set_bank_result_format(source_id, exam_id, fmt)
                marks.append(("question_source", source_id, "result_format"))
            except ValidationError:
                pass
    updated = dict(result)
    updated.update({"remembered": remembered, "format_written": format_written,
                    "pending_memory": None, "memory_saved_with_entry": entry_id})
    return updated, marks


def _block_state(db, payload, result):
    # Row by row in the inverse, not here (see the module): only which
    # entries accepting made.
    return digest(BLOCK_RESULTS_OP, [e["entry_id"] for e in result.get("entries", [])])


def _block_inverse(db, before, result):
    notes: List[str] = []
    labels = {}
    for item in result.get("entries", []):
        row = db.fetchone("SELECT question_id FROM question_entries WHERE id = ?",
                          (item["entry_id"],))
        if row is None:
            continue  # already deleted: nothing to undo
        labels[item["entry_id"]] = row["question_id"]
        if entry_state(db, item["entry_id"]) != item["state"]:
            name = row["question_id"] or (
                f"question {item['position']}" if item.get("position") else
                f"entry #{item['entry_id']}")
            notes.append(f"Question {name} was kept: you changed it after accepting."
                         if row["question_id"] else
                         f"{name[:1].upper() + name[1:]} was kept: you changed it after "
                         f"accepting.")
            continue
        db.delete_question_entry(item["entry_id"])
    for item in result.get("filled", []):
        row = db.fetchone("SELECT question_id FROM question_entries WHERE id = ?",
                          (item["entry_id"],))
        if row is None or row["question_id"] != item["after"]:
            continue
        if entry_state(db, item["entry_id"]) != item["state"]:
            notes.append(f"The question id {item['after']} was kept on your entry: "
                         f"you changed the entry after accepting.")
            continue
        db.update_question_entry(item["entry_id"], question_id=item["before"])
    source_id = result.get("question_source_id")
    if source_id is not None:
        if result.get("remembered"):
            notes.extend(db.restore_bank_category_subjects(
                source_id, result["exam_context_id"], (before or {}).get("mappings") or {},
                result["remembered"]))
        if result.get("format_written"):
            notes.extend(db.restore_bank_result_format(
                source_id, result["exam_context_id"], (before or {}).get("format"),
                result["format_written"]))
    return {"notes": notes} if notes else None


# -- bank.category_subjects ---------------------------------------------------

def _mappings_validate(db, payload):
    source_id = int_value(payload, "question_source_id", "question_source_id")
    exam_id = int_value(payload, "exam_context_id", "exam_context_id")
    db._owned_bank(source_id)
    exam_name = db._owned_exam_name(exam_id)
    raw_set = payload.get("set") or []
    raw_remove = payload.get("remove") or []
    if not isinstance(raw_set, list) or not isinstance(raw_remove, list):
        raise ValidationError("set and remove are lists.")
    if not raw_set and not raw_remove:
        raise ValidationError("The proposal changes nothing.")
    if len(raw_set) + len(raw_remove) > MAX_MAPPING_ITEMS:
        raise ValidationError(f"At most {MAX_MAPPING_ITEMS} mappings at once.")
    items, keys = [], set()
    for number, item in enumerate(raw_set, start=1):
        if not isinstance(item, dict):
            raise ValidationError(f"Mapping {number} is a category and a subject.")
        parts = db.bank_category_parts(item.get("category"))
        if not parts:
            raise ValidationError(f"Mapping {number} needs the bank's category.")
        key = db.bank_category_key(parts)
        if key in keys:
            raise ValidationError(f"“{db.bank_category_label(parts)}” appears twice.")
        keys.add(key)
        sid = int_value(item, "subject_id", f"Mapping {number}'s subject")
        _check_subjects(db, [sid], "Subjects", exam_name)
        items.append({"category": db.bank_category_label(parts), "category_key": key,
                      "subject_id": sid})
    removes = []
    remembered = {r["category_key"]: r for r in db.get_bank_category_subjects(source_id, exam_id)}
    for value in raw_remove:
        key = db.bank_category_key(value)
        if not key:
            continue
        if key in keys:
            raise ValidationError(
                f"“{db.bank_category_label(value)}” is both set and removed.")
        if key not in remembered:
            raise ValidationError(
                f"WIMI remembers nothing for “{db.bank_category_label(value)}” "
                f"on this bank and exam.")
        keys.add(key)
        removes.append({"category": remembered[key]["category_label"], "category_key": key})
    return {"question_source_id": source_id, "exam_context_id": exam_id,
            "set": items, "remove": removes}


def _mappings_keys(payload):
    return [i["category_key"] for i in payload["set"]] + [
        i["category_key"] for i in payload["remove"]]


def _mappings_describe(db, payload):
    bank = _bank_name(db, payload["question_source_id"])
    exam = db._owned_exam_name(payload["exam_context_id"])
    now = db.bank_mapping_rows(payload["question_source_id"], payload["exam_context_id"],
                               _mappings_keys(payload))
    fields = []
    for number, item in enumerate(payload["set"], start=1):
        old = now.get(item["category_key"])
        was = (_subject_label(db, old["subject_node_id"]) if old else "nothing remembered")
        fields.append(field(f"set_{number}", f"“{item['category']}”",
                            f"{_subject_label(db, item['subject_id'])} (now: {was})"))
    for number, item in enumerate(payload["remove"], start=1):
        old = now.get(item["category_key"])
        was = _subject_label(db, old["subject_node_id"]) if old else "nothing"
        fields.append(field(f"remove_{number}", f"“{item['category']}”",
                            f"Forget it (now: {was})"))
    n = len(payload["set"]) + len(payload["remove"])
    return {"sentence": f"Correct {_plural(n, 'remembered category', 'remembered categories')}"
                        f" for {bank} on {exam}.",
            "fields": fields}


def _mappings_fingerprint(db, payload):
    return digest(BANK_MAPPINGS_OP, db.bank_mapping_rows(
        payload["question_source_id"], payload["exam_context_id"], _mappings_keys(payload)),
        _subject_state(db, [i["subject_id"] for i in payload["set"]]))


def _mappings_capture(db, payload):
    return db.bank_mapping_rows(payload["question_source_id"], payload["exam_context_id"],
                                _mappings_keys(payload))


def _mappings_apply(db, payload, _dependency):
    source_id, exam_id = payload["question_source_id"], payload["exam_context_id"]
    if payload["set"]:
        db.set_bank_category_subjects(source_id, exam_id, [
            {"category": i["category"], "subject_id": i["subject_id"]} for i in payload["set"]])
    if payload["remove"]:
        db.remove_bank_category_subjects(source_id, exam_id,
                                         [i["category_key"] for i in payload["remove"]])
    written = {i["category_key"]: i["subject_id"] for i in payload["set"]}
    written.update({i["category_key"]: None for i in payload["remove"]})
    return {"question_source_id": source_id, "exam_context_id": exam_id,
            "written": written}


def _mappings_state(db, payload, result):
    return digest(BANK_MAPPINGS_OP, "applied", sorted(result["written"].items()))


def _mappings_inverse(db, before, result):
    notes = db.restore_bank_category_subjects(
        result["question_source_id"], result["exam_context_id"], before or {},
        result["written"])
    return {"notes": notes} if notes else None


# -- marks (#1117) -------------------------------------------------------------

def _block_marks(db, payload, result):
    rows = {r["key"]: r for r in payload["rows"]}
    out = []
    for item in result.get("entries", []):
        row = rows.get(item["row_key"]) or {}
        out.append(("entry", item["entry_id"], "is_correct"))
        if row.get("bank_qid"):
            out.append(("entry", item["entry_id"], "question_id"))
        if row.get("subject_id"):
            out.append(("entry", item["entry_id"], "primary_subject_ids"))
    for item in result.get("filled", []):
        out.append(("entry", item["entry_id"], "question_id"))
    source_id = result.get("question_source_id")
    if source_id is not None and result.get("remembered"):
        out.append(("question_source", source_id, "category_subjects"))
    if source_id is not None and result.get("format_written"):
        out.append(("question_source", source_id, "result_format"))
    return out


def _mappings_marks(db, payload, result):
    return [("question_source", result["question_source_id"], "category_subjects")]


def _mappings_asks_first(db, payload):
    """A correction that forgets a remembered category removes something,
    so it asks first (#1117 decision 6); one that only sets does not."""
    return bool(payload.get("remove"))


OPERATIONS = (
    Op(name=BLOCK_RESULTS_OP, target_kind="session", title="A block's results",
       validate=_block_validate, describe=_block_describe,
       fingerprint=_block_fingerprint, capture=_block_capture,
       apply=_block_apply, applied_state=_block_state, inverse=_block_inverse,
       target_key="review_session_id", marks=_block_marks),
    Op(name=BANK_MAPPINGS_OP, target_kind="bank",
       title="A bank's remembered categories",
       validate=_mappings_validate, describe=_mappings_describe,
       fingerprint=_mappings_fingerprint, capture=_mappings_capture,
       apply=_mappings_apply, applied_state=_mappings_state,
       inverse=_mappings_inverse, target_key="question_source_id",
       marks=_mappings_marks, asks_first=_mappings_asks_first),
)
