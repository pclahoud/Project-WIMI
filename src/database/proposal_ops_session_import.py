"""The session import as ONE proposal (#1107).

``import.session`` carries a session import file's questions and the
settings the wizard asks for (exam, bank, name, day, kind, length, field
mappings). Accepting it calls
:meth:`ImportExportMixin.import_session_questions` -- the same writer
Session Setup's *Import Session* wizard uses (#67: one path, never a
second) -- with ``all_or_nothing=True``, so a question that cannot be saved
imports nothing rather than half a session.

What the proposal does NOT carry, and why:

* **Images.** The wizard reads them from an ``images/`` folder beside the
  file; a proposal has no folder. A question's ``images`` list is ignored
  and the card says how many questions named one, so the student can
  import the file themselves if the images matter.
* **Right or wrong, subjects, error types, totals.** The importer writes
  every question as one the student got wrong, with no subject and no
  error type, into a new ``logged`` session (#831). Every entry is
  therefore a draft until the student finishes it (#12, #462). Nothing
  here can say otherwise; the card says so.

The rules it adds on top of the importer, because an assistant wrote the
file: at most :data:`MAX_QUESTIONS` questions; every mapping names a real
entry field; every question gives at least one field; and a difficulty a
question gives is 1 to 5 (the importer would fail that one question). The
bank must be listed on the exam, as every proposal's is (#989).

**The student's words** (decision 14): a question's explanation and
reflection are the student's words. ``propose_session_import`` checks them
against the student's messages when it has them (``words: "checked"``);
otherwise the card labels both fields as unchecked.
"""
from __future__ import annotations

from datetime import date
from typing import Any, Dict, List

from .exceptions import ValidationError
from .proposal_ops import Op, digest
from .proposal_ops_content import (
    STUDENT_WORDS_LABEL, WORDS_CHECKED, WORDS_UNVERIFIED, field,
)
from .session_import import (
    NUMBER_TARGETS, SESSION_KINDS, SKIP_TARGET, TARGET_FIELDS,
    apply_field_mappings, flatten_question_fields, identity_mappings,
)

OP_NAME = "import.session"

#: The most questions one proposal may carry. A question bank block is at
#: most a few dozen; the card shows every question in full.
MAX_QUESTIONS = 200

ALLOWED = ("exam_context_id", "question_source_id", "session_name",
           "date_encountered", "session_duration_minutes", "session_kind",
           "questions", "field_mappings", "words")

LABELS = {
    "question_id": "Question id",
    "user_answer": "Your answer",
    "correct_answer": "Correct answer",
    "explanation": "Explanation",
    "reflection": "Reflection",
    "notes": "Notes",
    "perceived_difficulty": "Difficulty (1 to 5)",
    "time_spent_seconds": "Time spent (seconds)",
}
WORDS_FIELDS = ("explanation", "reflection")
RICH_FIELDS = ("explanation", "reflection", "notes")
_KIND_TEXT = {"practice": "Practice", "practice_exam": "Practice exam",
              None: "Unspecified"}
_WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday",
             "Saturday", "Sunday")

WHAT_EVERY_ENTRY_IS = (
    "A question you got wrong, with no subject and no error type yet, so "
    "each one is saved as a draft until you finish it in the entry form.")


def _long_date(iso):
    d = date.fromisoformat(iso)
    return f"{_WEEKDAYS[d.weekday()]} {d.day} {d.strftime('%B %Y')}"


def _mappings(payload) -> List[Dict[str, Any]]:
    raw = payload.get("field_mappings")
    if raw in (None, []):
        return identity_mappings()
    if not isinstance(raw, list):
        raise ValidationError("field_mappings must be a list of {source, target} objects.")
    out = []
    for i, m in enumerate(raw, start=1):
        if not isinstance(m, dict):
            raise ValidationError(f"Mapping {i} must be a {{source, target}} object.")
        source, target = m.get("source"), m.get("target")
        if not isinstance(source, str) or not source.strip():
            raise ValidationError(f"Mapping {i} needs a source: the question field it reads.")
        if target != SKIP_TARGET and target not in TARGET_FIELDS:
            raise ValidationError(
                f"Mapping {i}'s target {target!r} is not an entry field. It is one "
                f"of {', '.join(TARGET_FIELDS)}, or (skip).")
        order = m.get("merge_order", 0)
        if isinstance(order, bool) or not isinstance(order, int):
            raise ValidationError(f"Mapping {i}'s merge_order must be a whole number.")
        out.append({"source": source, "target": target, "merge_order": order})
    if not any(m["target"] != SKIP_TARGET for m in out):
        raise ValidationError("Every mapping is (skip), so no entry would get anything.")
    return out


def mapped_questions(payload) -> List[Dict[str, Any]]:
    """What each question becomes, exactly as the importer reads it."""
    return [apply_field_mappings(flatten_question_fields(q), payload["field_mappings"])
            for q in payload["questions"]]


def _validate(db, payload):
    if not isinstance(payload, dict):
        raise ValidationError("The proposal's details must be an object.")
    unknown = sorted(set(payload) - set(ALLOWED))
    if unknown:
        raise ValidationError(f"Unknown field(s): {', '.join(unknown)}.")
    questions = payload.get("questions")
    if not isinstance(questions, list) or not questions:
        raise ValidationError("A session import needs a non-empty questions list.")
    if len(questions) > MAX_QUESTIONS:
        raise ValidationError(
            f"One proposal takes at most {MAX_QUESTIONS} questions; this has "
            f"{len(questions)}. Split it into several sessions.")
    for i, q in enumerate(questions, start=1):
        if not isinstance(q, dict):
            raise ValidationError(f"Question {i} must be an object.")
    kind = payload.get("session_kind")
    if kind is not None and kind not in SESSION_KINDS:
        raise ValidationError(f"A session's kind is practice or practice_exam, not {kind!r}.")
    duration = payload.get("session_duration_minutes")
    if duration in ("", 0):
        duration = None
    try:
        checked = db.validate_review_session(
            payload.get("exam_context_id"), None, None,
            question_source_id=payload.get("question_source_id"),
            date_encountered=payload.get("date_encountered") or None,
            session_duration_minutes=duration,
            session_name=payload.get("session_name"),
            session_kind=kind, totals_source="logged")
    except ValidationError:
        raise
    except Exception as exc:  # noqa: BLE001 - the domain's sentence
        raise ValidationError(str(exc)) from None
    out = {
        "exam_context_id": checked["exam_context_id"],
        "question_source_id": checked.get("question_source_id"),
        "session_name": checked.get("session_name"),
        "date_encountered": str(checked["date_encountered"]),
        "session_duration_minutes": checked.get("session_duration_minutes"),
        "session_kind": checked.get("session_kind"),
        "questions": questions,
        "field_mappings": _mappings(payload),
        "words": WORDS_CHECKED if payload.get("words") == WORDS_CHECKED else WORDS_UNVERIFIED,
    }
    for i, entry in enumerate(mapped_questions(out), start=1):
        if not any(v not in (None, "") for v in entry.values()):
            raise ValidationError(
                f"Question {i} gives none of the mapped fields, so it would be an "
                f"empty entry.")
        difficulty = entry.get("perceived_difficulty")
        if difficulty is not None and not 1 <= difficulty <= 5:
            raise ValidationError(
                f"Question {i}: a difficulty is 1 to 5, not {difficulty}.")
    return out


def _label(name, words):
    label = LABELS[name]
    if name in WORDS_FIELDS and words != WORDS_CHECKED:
        return f"{label}. {STUDENT_WORDS_LABEL}"
    return label


def _describe(db, payload):
    exam = db.get_exam_context_config(payload["exam_context_id"])
    exam_name = exam.exam_name if exam else f"exam {payload['exam_context_id']}"
    bank = None
    if payload.get("question_source_id") is not None:
        source = db.get_question_source(payload["question_source_id"])
        bank = source.source_name if source else f"question bank {payload['question_source_id']}"
    questions = payload["questions"]
    n = len(questions)
    with_images = sum(1 for q in questions if isinstance(q, dict) and q.get("images"))
    fields = [
        field("exam", "Exam", exam_name),
        field("bank", "Question bank", bank or "None"),
        field("session_name", "Name", payload.get("session_name") or "", editable=True),
        field("date_encountered", "Day", payload["date_encountered"], editable=True),
        field("kind", "Kind", _KIND_TEXT.get(payload.get("session_kind"),
                                             payload.get("session_kind"))),
        field("length", "Length (minutes)", payload.get("session_duration_minutes") or "No limit"),
        field("count", "Questions", n, kind="number"),
        field("every_entry", "What each entry is", WHAT_EVERY_ENTRY_IS),
        field("mappings", "How the file is read",
              "; ".join(f"{m['source']} becomes {LABELS[m['target']].lower()}"
                        for m in payload["field_mappings"] if m["target"] != SKIP_TARGET)),
    ]
    if with_images:
        fields.append(field(
            "images", "Images",
            f"{with_images} question{'s' if with_images != 1 else ''} name an image. "
            f"A proposal cannot bring images; to keep them, import the file "
            f"yourself in Session Setup with its images folder beside it."))
    for i, entry in enumerate(mapped_questions(payload), start=1):
        for name in TARGET_FIELDS:
            value = entry.get(name)
            if value in (None, ""):
                continue
            kind = "rich" if name in RICH_FIELDS else (
                "number" if name in NUMBER_TARGETS else "text")
            fields.append(field(f"q{i}_{name}", f"Question {i}: {_label(name, payload['words'])}",
                                value, kind=kind))
    sentence = (f"Import {n} question{'s' if n != 1 else ''} into a new review session "
                f"for {exam_name} on {_long_date(payload['date_encountered'])}. "
                f"It counts its questions from these entries.")
    return {"sentence": sentence, "fields": fields}


def _fingerprint(db, payload):
    exam = db.fetchone("SELECT id, is_active FROM exam_contexts WHERE id = ?",
                       (payload["exam_context_id"],))
    bank = payload.get("question_source_id")
    return digest("import.session", dict(exam) if exam else None,
                  db.source_is_on_exam(bank, payload["exam_context_id"]) if bank else None)


def _apply(db, payload, _dependency):
    result = db.import_session_questions(
        payload["exam_context_id"], payload["questions"], payload["field_mappings"],
        question_source_id=payload.get("question_source_id"),
        session_name=payload.get("session_name"),
        date_encountered=payload["date_encountered"],
        session_duration_minutes=payload.get("session_duration_minutes"),
        session_kind=payload.get("session_kind"),
        all_or_nothing=True,
        # #1117 decision 4: every entry waits for the student.
        assistant_review=True)
    return {"session_id": result["session"].id,
            "entry_ids": [entry.id for _, entry in result["entries"]]}


def _state(db, payload, result):
    """The session and everything in it, so undo leaves alone a session
    the student has worked on since (owner's answer 7 on #984)."""
    sid = result["session_id"]
    session = db.fetchone(
        "SELECT id, exam_context_id, question_source_id, session_name, date_encountered,"
        " session_kind, session_duration_minutes FROM review_sessions WHERE id = ?", (sid,))
    entries = [dict(r) for r in db.fetchall(
        "SELECT * FROM question_entries WHERE review_session_id = ? ORDER BY id", (sid,))]
    ids = [e["id"] for e in entries]
    marks = ",".join("?" * len(ids)) or "NULL"
    related = [db.fetchone(
        f"SELECT COUNT(*) AS n FROM {table} WHERE question_entry_id IN ({marks})",
        tuple(ids))["n"]
        for table in ("entry_subject_mappings", "entry_tags", "entry_media_mapping",
                      "entry_note_attachments")]
    return digest("import.session", dict(session) if session else None, entries, related)


def _inverse(db, _before, result):
    # The applied-state check has already proved nothing in the session
    # changed since it was imported, so this deletes only what it made.
    db.delete_review_session(result["session_id"])


def _marks(db, payload, result):
    out = [("review_session", result["session_id"], None)]
    for entry_id, entry in zip(result["entry_ids"], mapped_questions(payload)):
        out.extend(("entry", entry_id, name) for name in TARGET_FIELDS
                   if entry.get(name) not in (None, ""))
    return out


OPERATIONS = (
    Op(name=OP_NAME, target_kind="review_session", title="Import a session file",
       validate=_validate, describe=_describe, fingerprint=_fingerprint,
       capture=lambda db, p: None, apply=_apply, applied_state=_state,
       inverse=_inverse, marks=_marks),
)
