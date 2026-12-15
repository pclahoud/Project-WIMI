"""Entry proposals (#984 Wave 4, design items 2, 7, 8 and 9).

``entry.create`` applies through ``create_question_entry`` and then
``set_entry_primary_parent`` for every primary subject with more than one
parent: the payload's choice, or the canonical first edge, never NULL
(Stage 9 polish). ``entry.update`` applies through ``update_question_entry``.

* **No operation takes ``is_draft``** (#12): it is derived by the write;
  a payload naming it is refused, and the card shows what the entry will
  be saved as.
* **An error type must be on the exam's list** (#888); an entry keeps every
  type it carries, but a proposal can only add a listed one.
* **Which session** (decision 17): ``review_session_id``, or
  ``session_proposal_id`` naming a review-session proposal in the same
  batch. The MCP tool sets ``depends_on_proposal_id`` from it, so the store
  applies the session first and hands its result to this apply.
* **The student's words** (decision 14): see ``proposal_ops_content``.
* **Right or wrong** (#831): ``is_correct`` is a boolean, absent meaning a
  mistake. A correct entry is never a draft once it has a subject, and an
  older (``typed``) session is mistake-only, so a correct entry there is
  refused with the domain's sentence.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from .exceptions import ValidationError
from .proposal_ops import Op, digest
from .proposal_ops_content import (
    PROPOSED_SESSION_TOTALS_SOURCE, REVIEW_SESSION_CREATE_OP,
    COPIED_WORDS_LABEL, STUDENT_WORDS_LABEL, WORDS_CHECKED, WORDS_COPIED, WORDS_UNVERIFIED,
    field, words_value, int_list, int_value, names_line, rich_pair,
    subject_names, subject_row, text_value,
)

TEXT_FIELDS = ("question_id", "user_answer", "correct_answer",
               "explanation", "reflection")
NUMBER_FIELDS = ("perceived_difficulty", "time_spent_seconds")
LIST_FIELDS = ("primary_subject_ids", "secondary_subject_ids", "tag_ids")
#: #831: whether the question was answered correctly.
BOOL_FIELDS = ("is_correct",)
#: The two fields decision 14 covers.
WORDS_FIELDS = ("explanation", "reflection")

IS_DRAFT_REFUSAL = (
    "WIMI works out whether an entry is a draft from what it contains, so a "
    "proposal cannot say. Leave is_draft out.")

LABELS = {
    "question_id": "Question id",
    "user_answer": "Your answer",
    "correct_answer": "Correct answer",
    "explanation": "Explanation",
    "reflection": "Reflection",
    "perceived_difficulty": "Difficulty (1 to 5)",
    "time_spent_seconds": "Time spent (seconds)",
    "primary_subject_ids": "Subjects",
    "secondary_subject_ids": "Also tested",
    "tag_ids": "Error types",
    "is_correct": "Right or wrong",
}

#: How the card shows ``is_correct``.
RIGHT_OR_WRONG = {True: "Right", False: "Wrong"}


def words_label(name: str, words: str) -> str:
    label = LABELS[name]
    if words == WORDS_COPIED:
        return f"{label}. {COPIED_WORDS_LABEL}"
    if words != WORDS_CHECKED:
        return f"{label}. {STUDENT_WORDS_LABEL}"
    return label


def _words(payload) -> str:
    return words_value(payload)


# -- shared reads -------------------------------------------------------------

def session_for(db, session_id: int):
    session = db.get_review_session(session_id)
    if session is None or session.user_id != db.user_id:
        return None
    return session


def exam_config(db, exam_id):
    if exam_id is None:
        return None
    return db.get_exam_context_config(exam_id)


def active_parents(db, subject_id: int) -> List[Dict[str, Any]]:
    return db.get_edges_for_child(subject_id)


def listed_tags(db, exam_name: str) -> Dict[int, str]:
    """The error types ``exam_name`` lists (#888), groups left out: an
    entry carries a type, never a group. ``get_tags_by_exam`` is the list
    the entry form's picker offers."""
    groups = {r["id"] for r in db.fetchall(
        "SELECT id FROM tags WHERE IFNULL(is_group, 0) = 1")}
    return {t.id: t.tag_name for t in db.get_tags_by_exam(exam_name)
            if t.id not in groups}


def tag_names(db, ids) -> List[str]:
    out = []
    for tid in ids or []:
        row = db.fetchone("SELECT tag_name FROM tags WHERE id = ?", (tid,))
        out.append(row["tag_name"] if row else f"error type {tid} (gone)")
    return out


def _check_subjects(db, ids, label, exam_name):
    for sid in ids or []:
        row = subject_row(db, sid)
        if row is None:
            raise ValidationError(f"{label}: there is no active subject {sid}.")
        if exam_name is not None and row["exam_context"] != exam_name:
            raise ValidationError(
                f"{label}: {row['name']} belongs to another exam.")


def check_against_exam(db, payload: Dict[str, Any], exam_name: Optional[str],
                       carried_tag_ids=()) -> None:
    """Every check that needs the entry's exam. Run when filing if the exam
    is known, and again inside the apply, where it always is.

    ``carried_tag_ids`` are the types the entry already carries: #888's
    list decides only what can be ADDED, so a type the exam has stopped
    listing may stay on an entry that has it."""
    _check_subjects(db, payload.get("primary_subject_ids"), "Subjects", exam_name)
    _check_subjects(db, payload.get("secondary_subject_ids"), "Also tested", exam_name)
    if payload.get("tag_ids") and exam_name is not None:
        listed = listed_tags(db, exam_name)
        carried = set(carried_tag_ids or ())
        for tid in payload["tag_ids"]:
            if tid not in listed and tid not in carried:
                name = (tag_names(db, [tid]) or [str(tid)])[0]
                raise ValidationError(
                    f"The error type {name} is not on {exam_name}'s list. Add "
                    f"it to the exam's list first (Manage Error Types), then "
                    f"propose the entry again.")


def _check_parents(db, payload):
    chosen = payload.get("primary_parents") or {}
    primaries = payload.get("primary_subject_ids") or []
    for key, parent in chosen.items():
        sid = int(key)
        if sid not in primaries:
            raise ValidationError(
                f"A parent context was given for subject {sid}, which is not "
                f"one of the entry's subjects.")
        parents = [e["parent_id"] for e in active_parents(db, sid)]
        if parent not in parents:
            row = subject_row(db, sid, active=False)
            raise ValidationError(
                f"{row['name'] if row else sid} is not filed under subject "
                f"{parent}; choose one of its parents.")


def _normalise_parents(payload) -> Dict[str, int]:
    raw = payload.get("primary_parents")
    if raw in (None, {}):
        return {}
    if not isinstance(raw, dict):
        raise ValidationError(
            "primary_parents maps a subject id to the parent it is filed under.")
    out = {}
    for key, value in raw.items():
        try:
            out[str(int(key))] = int(value)
        except (TypeError, ValueError):
            raise ValidationError(
                "primary_parents maps a subject id to the parent it is filed "
                "under.") from None
    return out


def apply_primary_parents(db, entry_id: int, primaries, chosen: Dict[str, int],
                          only_missing: bool = False) -> None:
    """Stage 9 polish: every multi-parent primary subject gets a non-NULL
    parent context -- the chosen one, else the canonical first edge."""
    for sid in primaries or []:
        parents = active_parents(db, sid)
        if len(parents) < 2:
            continue
        if only_missing and str(sid) not in chosen:
            row = db.fetchone(
                "SELECT primary_parent_id FROM entry_subject_mappings"
                " WHERE question_entry_id = ? AND subject_node_id = ?",
                (entry_id, sid))
            if row is not None and row["primary_parent_id"] is not None:
                continue
        parent = chosen.get(str(sid), parents[0]["parent_id"])
        db.set_entry_primary_parent(entry_id, sid, parent)


def _text_fields(payload, out):
    for name in TEXT_FIELDS:
        if name in payload:
            out[name] = text_value(payload, name, LABELS[name],
                                   limit=200 if name == "question_id" else 100_000)
    if "perceived_difficulty" in payload:
        out["perceived_difficulty"] = int_value(
            payload, "perceived_difficulty", LABELS["perceived_difficulty"],
            required=False, minimum=1, maximum=5)
    if "time_spent_seconds" in payload:
        out["time_spent_seconds"] = int_value(
            payload, "time_spent_seconds", LABELS["time_spent_seconds"],
            required=False, minimum=0, maximum=86_400)
    for name in LIST_FIELDS:
        if name in payload:
            out[name] = int_list(payload, name, LABELS[name]) or []
    if "is_correct" in payload:
        value = payload["is_correct"]
        if not isinstance(value, bool):
            raise ValidationError(
                f"{LABELS['is_correct']} is true (answered correctly) or false "
                f"(a mistake), not {value!r}.")
        out["is_correct"] = value


#: Said when a correct entry names a proposed session whose kind of totals
#: cannot be read (#1097): never the "records only mistakes" sentence,
#: which would be a claim about a session nobody has made.
ACCEPT_SESSION_FIRST = (
    "WIMI cannot tell yet whether the proposed session this entry belongs to "
    "counts the questions answered correctly. Ask the student to accept the "
    "session first, then send the entry again with its review_session_id.")


def _refuse_correct_in_typed(session, is_correct, totals_source=None):
    """The domain's own rule, checked before the card is made so the
    assistant hears it at once rather than at Accept (#831).

    ``session`` is an existing session. For one that exists only as a
    proposal it is None and ``totals_source`` says what that proposal will
    make (#1097); both None means the kind is unknown."""
    if not is_correct:
        return
    source = session.totals_source if session is not None else totals_source
    if source is None:
        raise ValidationError(ACCEPT_SESSION_FIRST)
    if source != "logged":
        raise ValidationError(
            "This session records only the questions the student got wrong, so "
            "an entry answered correctly cannot be added to it.")


def _proposed_session_totals_source(db, dep) -> Optional[str]:
    """What kind of totals the session proposal ``dep`` stands for (#1097).

    Still pending: what its operation makes, which the operation fixes
    rather than the payload. Already applied: the session it made, read
    from its result. Anything else (rejected, failed, stale, undone, or a
    session deleted since): None, unknown."""
    import json
    if dep["status"] == "pending":
        return PROPOSED_SESSION_TOTALS_SOURCE
    if dep["status"] == "applied" and dep["result_json"]:
        try:
            made = resolve_session_id({}, json.loads(dep["result_json"]))
        except (ValidationError, ValueError, TypeError):
            return None
        session = session_for(db, made)
        return session.totals_source if session is not None else None
    return None


def _refuse_is_draft(payload):
    if "is_draft" in payload:
        raise ValidationError(IS_DRAFT_REFUSAL)


#: #1117 decision 4: an entry the assistant makes waits for the student.
DRAFT_TO_REVIEW = "A draft for you to go through"


def _draft_line(user_answer, correct_answer, reflection, explanation, primaries,
                is_correct=False, made_by_assistant=False):
    from .models import missing_required_fields
    missing = missing_required_fields(user_answer, correct_answer, reflection,
                                      explanation, has_primary_subject=bool(primaries),
                                      is_correct=bool(is_correct))
    words = {"user_answer": "your answer", "correct_answer": "the correct answer",
             "reflection": "the reflection", "explanation": "the explanation",
             "primary_subjects": "a subject"}
    if made_by_assistant:
        if not missing:
            return DRAFT_TO_REVIEW + "; it has everything an entry needs."
        return (DRAFT_TO_REVIEW + ", still missing "
                + ", ".join(words[m] for m in missing) + ".")
    if not missing:
        return "A finished entry."
    return "A draft, still missing " + ", ".join(words[m] for m in missing) + "."


def _parent_lines(db, payload) -> Optional[str]:
    chosen = payload.get("primary_parents") or {}
    lines = []
    for sid in payload.get("primary_subject_ids") or []:
        parents = active_parents(db, sid)
        if len(parents) < 2:
            continue
        pid = chosen.get(str(sid), parents[0]["parent_id"])
        pname = next((p["parent_name"] for p in parents if p["parent_id"] == pid), str(pid))
        name = (subject_names(db, [sid]) or [str(sid)])[0]
        how = "" if str(sid) in chosen else " (its usual parent)"
        lines.append(f"{name} under {pname}{how}")
    return "; ".join(lines) or None


def _subject_state(db, ids):
    return [(sid, dict(subject_row(db, sid, active=False) or {}),
             [(e["parent_id"], e["is_primary"]) for e in active_parents(db, sid)])
            for sid in ids or []]


def entry_state(db, entry_id: int):
    """Everything about an entry that undoing its creation would destroy:
    the row, its subjects, its error types, its notes and its images. An
    image attached after the AI made the entry makes the undo skip it
    rather than cascade (the plan's *Undo of a create is a delete* risk)."""
    row = db.fetchone("SELECT * FROM question_entries WHERE id = ?", (entry_id,))
    if row is None:
        return digest("entry", entry_id, None)
    row = {k: row[k] for k in row.keys() if k not in ("updated_at", "last_modified")}
    maps = [tuple(r) for r in db.fetchall(
        "SELECT subject_node_id, mapping_type, primary_parent_id FROM"
        " entry_subject_mappings WHERE question_entry_id = ? ORDER BY subject_node_id",
        (entry_id,))]
    tags = [r["tag_id"] for r in db.fetchall(
        "SELECT tag_id FROM entry_tags WHERE question_entry_id = ? ORDER BY tag_id",
        (entry_id,))]
    notes = [tuple(r) for r in db.fetchall(
        "SELECT id, content_html FROM entry_notes WHERE question_entry_id = ?"
        " UNION SELECT en.id, en.content_html FROM entry_note_attachments a"
        " JOIN entry_notes en ON en.id = a.note_id WHERE a.question_entry_id = ?"
        " ORDER BY 1", (entry_id, entry_id))]
    media = [tuple(r) for r in db.fetchall(
        "SELECT media_id, is_active FROM entry_media_mapping"
        " WHERE question_entry_id = ? ORDER BY media_id", (entry_id,))]
    owned = [r["id"] for r in db.fetchall(
        "SELECT id FROM entry_media WHERE question_entry_id = ? ORDER BY id",
        (entry_id,))]
    return digest("entry", row, maps, tags, notes, media, owned)


# -- entry.create -------------------------------------------------------------

def _session_source(db, payload):
    """(session or None, exam name or None, sentence) for the card."""
    if payload.get("review_session_id") is not None:
        session = session_for(db, payload["review_session_id"])
        if session is None:
            return None, None, "a session that is no longer there"
        when = session.date_encountered
        name = session.session_name or "Untitled session"
        return session, session.exam_name, f"{name} ({when}, {session.exam_name})"
    dep = db.fetchone("SELECT payload_json, status, result_json FROM"
                      " assistant_proposals WHERE id = ?",
                      (payload["session_proposal_id"],))
    import json
    dep_payload = json.loads(dep["payload_json"]) if dep and dep["payload_json"] else {}
    exam = exam_config(db, dep_payload.get("exam_context_id"))
    name = dep_payload.get("session_name") or "a new session"
    where = f" ({exam.exam_name})" if exam else ""
    return None, exam.exam_name if exam else None, (
        f"{name}{where}, which this batch also proposes; it is made first")


def _create_validate(db, payload):
    _refuse_is_draft(payload)
    payload = dict(payload)
    out: Dict[str, Any] = {}
    session_id = int_value(payload, "review_session_id", "review_session_id",
                           required=False)
    session_proposal = int_value(payload, "session_proposal_id",
                                 "session_proposal_id", required=False)
    if (session_id is None) == (session_proposal is None):
        raise ValidationError(
            "Name the session this entry belongs to: review_session_id for "
            "a session that exists, or session_proposal_id for a session "
            "proposed in the same batch. There is no default session; ask "
            "the student which one.")
    exam_name = None
    if session_id is not None:
        session = session_for(db, session_id)
        if session is None:
            raise ValidationError(f"There is no review session {session_id}.")
        exam_name = session.exam_name
        _refuse_correct_in_typed(session, payload.get("is_correct") is True)
    else:
        dep = db.fetchone("SELECT op, status, payload_json, result_json FROM"
                          " assistant_proposals WHERE id = ?", (session_proposal,))
        if dep is None or dep["op"] != REVIEW_SESSION_CREATE_OP:
            raise ValidationError(
                f"Proposal {session_proposal} is not a proposed review session.")
        # #1097: a proposed session is a new (logged) one since #831 Wave 2;
        # this read "an older (typed) one" and refused every correct entry.
        _refuse_correct_in_typed(None, payload.get("is_correct") is True,
                                 _proposed_session_totals_source(db, dep))
        import json
        exam = exam_config(db, (json.loads(dep["payload_json"] or "{}")
                                .get("exam_context_id")))
        exam_name = exam.exam_name if exam else None
    out["review_session_id"] = session_id
    out["session_proposal_id"] = session_proposal
    for name in ("user_answer", "correct_answer"):
        payload.setdefault(name, "")
    _text_fields(payload, out)
    for name in LIST_FIELDS:
        out.setdefault(name, [])
    out.setdefault("is_correct", False)
    out["primary_parents"] = _normalise_parents(payload)
    out["words"] = _words(payload)
    check_against_exam(db, out, exam_name)
    _check_parents(db, out)
    return out


def _create_describe(db, payload):
    _session, _exam, where = _session_source(db, payload)
    words = payload.get("words")
    fields = [
        field("session", "Session", where),
        field("question_id", LABELS["question_id"], payload.get("question_id"), editable=True),
        field("user_answer", LABELS["user_answer"], payload.get("user_answer"), editable=True),
        field("correct_answer", LABELS["correct_answer"], payload.get("correct_answer"), editable=True),
        field("is_correct", LABELS["is_correct"],
              RIGHT_OR_WRONG[bool(payload.get("is_correct"))]),
        *rich_pair("explanation", words_label("explanation", words),
                   payload.get("explanation"), "Explanation, as it will look"),
        *rich_pair("reflection", words_label("reflection", words),
                   payload.get("reflection"), "Reflection, as it will look"),
        field("subjects", LABELS["primary_subject_ids"],
              names_line(subject_names(db, payload.get("primary_subject_ids")))),
        field("parent_context", "Filed under", _parent_lines(db, payload)),
        field("secondary", LABELS["secondary_subject_ids"],
              names_line(subject_names(db, payload.get("secondary_subject_ids")))),
        field("error_types", LABELS["tag_ids"],
              names_line(tag_names(db, payload.get("tag_ids")))),
        field("perceived_difficulty", LABELS["perceived_difficulty"],
              payload.get("perceived_difficulty"), kind="number", editable=True),
        field("time_spent_seconds", LABELS["time_spent_seconds"],
              payload.get("time_spent_seconds"), kind="number", editable=True),
        field("saved_as", "Will be saved as", _draft_line(
            payload.get("user_answer"), payload.get("correct_answer"),
            payload.get("reflection"), payload.get("explanation"),
            payload.get("primary_subject_ids"), payload.get("is_correct"),
            made_by_assistant=True)),
    ]
    return {"sentence": f"Add an entry to {where}.", "fields": fields}


def _create_fingerprint(db, payload):
    if payload.get("review_session_id") is not None:
        session = session_for(db, payload["review_session_id"])
        anchor = (session.id, session.exam_context_id) if session else None
    else:
        anchor = ("proposal", payload.get("session_proposal_id"))
    ids = (payload.get("primary_subject_ids") or []) + (payload.get("secondary_subject_ids") or [])
    tags = [(t, bool(db.fetchone("SELECT 1 FROM tags WHERE id = ? AND is_active = 1", (t,))))
            for t in payload.get("tag_ids") or []]
    return digest("entry.create", anchor, _subject_state(db, ids), tags)


def resolve_session_id(payload, dependency) -> int:
    if payload.get("review_session_id") is not None:
        return payload["review_session_id"]
    if isinstance(dependency, dict):
        for key in ("session_id", "review_session_id", "id"):
            if dependency.get(key) is not None:
                return int(dependency[key])
    raise ValidationError(
        "The session this entry belongs to has not been made yet; accept it first.")


def _create_apply(db, payload, dependency):
    session_id = resolve_session_id(payload, dependency)
    session = session_for(db, session_id)
    if session is None:
        raise ValidationError(f"There is no review session {session_id}.")
    check_against_exam(db, payload, session.exam_name)
    entry = db.create_question_entry(
        review_session_id=session_id,
        user_answer=payload.get("user_answer") or "",
        correct_answer=payload.get("correct_answer") or "",
        question_id=payload.get("question_id"),
        perceived_difficulty=payload.get("perceived_difficulty"),
        time_spent_seconds=payload.get("time_spent_seconds"),
        reflection=payload.get("reflection"),
        explanation=payload.get("explanation"),
        primary_subject_ids=payload.get("primary_subject_ids") or [],
        secondary_subject_ids=payload.get("secondary_subject_ids") or [],
        tag_ids=payload.get("tag_ids") or [],
        is_correct=bool(payload.get("is_correct")),
        # #1117 decision 4: a draft until the student goes through it.
        assistant_review=True,
    )
    apply_primary_parents(db, entry.id, payload.get("primary_subject_ids"),
                          payload.get("primary_parents") or {})
    return {"entry_id": entry.id, "review_session_id": session_id}


def _create_state(db, payload, result):
    return entry_state(db, result["entry_id"])


def _create_inverse(db, _before, result):
    db.delete_question_entry(result["entry_id"])


# -- entry.update -------------------------------------------------------------

def _entry(db, entry_id):
    row = db.fetchone(
        "SELECT qe.*, rs.exam_context_id, rs.user_id FROM question_entries qe"
        " JOIN review_sessions rs ON rs.id = qe.review_session_id WHERE qe.id = ?",
        (entry_id,))
    if row is None or row["user_id"] != db.user_id:
        return None
    return row


def _mappings(db, entry_id, mapping_type):
    return [r["subject_node_id"] for r in db.fetchall(
        "SELECT subject_node_id FROM entry_subject_mappings WHERE"
        " question_entry_id = ? AND mapping_type = ? ORDER BY id",
        (entry_id, mapping_type))]


def _current(db, entry_id, name):
    if name == "primary_subject_ids":
        return _mappings(db, entry_id, "primary")
    if name == "secondary_subject_ids":
        return _mappings(db, entry_id, "secondary")
    if name == "tag_ids":
        return [r["tag_id"] for r in db.fetchall(
            "SELECT tag_id FROM entry_tags WHERE question_entry_id = ? ORDER BY tag_id",
            (entry_id,))]
    if name in BOOL_FIELDS:
        return bool(_entry(db, entry_id)[name])
    return _entry(db, entry_id)[name]


def _changed_keys(payload):
    return [k for k in TEXT_FIELDS + NUMBER_FIELDS + LIST_FIELDS + BOOL_FIELDS
            if k in payload]


def _update_validate(db, payload):
    _refuse_is_draft(payload)
    entry_id = int_value(payload, "entry_id", "entry_id")
    entry = _entry(db, entry_id)
    if entry is None:
        raise ValidationError(f"There is no entry {entry_id}.")
    out: Dict[str, Any] = {"entry_id": entry_id}
    _text_fields(payload, out)
    if not _changed_keys(out) and not payload.get("primary_parents"):
        raise ValidationError("The proposal changes nothing.")
    if out.get("is_correct") is True and not entry["is_correct"]:
        _refuse_correct_in_typed(session_for(db, entry["review_session_id"]), True)
    out["primary_parents"] = _normalise_parents(payload)
    out["words"] = _words(payload)
    exam = exam_config(db, entry["exam_context_id"])
    check_against_exam(db, out, exam.exam_name if exam else None,
                       carried_tag_ids=_current(db, entry_id, "tag_ids"))
    if out["primary_parents"]:
        check = dict(out)
        check.setdefault("primary_subject_ids", _current(db, entry_id, "primary_subject_ids"))
        _check_parents(db, check)
    return out


def _list_names(db, name, ids):
    return names_line(tag_names(db, ids) if name == "tag_ids" else subject_names(db, ids))


def _update_describe(db, payload):
    entry_id = payload["entry_id"]
    entry = _entry(db, entry_id)
    title = entry["question_id"] or f"entry {entry_id}"
    words = payload.get("words")
    fields = []
    for name in _changed_keys(payload):
        now = _current(db, entry_id, name)
        if name in LIST_FIELDS:
            fields.append(field(f"now_{name}", f"{LABELS[name]} now", _list_names(db, name, now)))
            fields.append(field(f"new_{name}", f"{LABELS[name]} proposed",
                                _list_names(db, name, payload[name])))
            continue
        if name in BOOL_FIELDS:
            fields.append(field(f"now_{name}", f"{LABELS[name]} (now)", RIGHT_OR_WRONG[now]))
            fields.append(field(name, f"{LABELS[name]} (proposed)",
                                RIGHT_OR_WRONG[bool(payload[name])]))
            continue
        kind = "rich" if name in WORDS_FIELDS else ("number" if name in NUMBER_FIELDS else "text")
        label = words_label(name, words) if name in WORDS_FIELDS else LABELS[name]
        fields.append(field(f"now_{name}", f"{label} (now)", now, kind=kind))
        if kind == "rich":
            fields.extend(rich_pair(name, f"{label} (proposed)", payload[name],
                                    f"{LABELS[name]}, proposed, as it will look"))
        else:
            fields.append(field(name, f"{label} (proposed)", payload[name], kind=kind,
                                editable=True))
    if payload.get("primary_parents"):
        check = dict(payload)
        check.setdefault("primary_subject_ids", _current(db, entry_id, "primary_subject_ids"))
        fields.append(field("parent_context", "Filed under", _parent_lines(db, check)))
    merged = {k: (payload[k] if k in payload else entry[k])
              for k in ("user_answer", "correct_answer", "reflection", "explanation")}
    primaries = payload.get("primary_subject_ids", _current(db, entry_id, "primary_subject_ids"))
    is_correct = payload.get("is_correct", bool(entry["is_correct"]))
    fields.append(field("saved_as", "Will be saved as", _draft_line(
        merged["user_answer"], merged["correct_answer"], merged["reflection"],
        merged["explanation"], primaries, is_correct,
        # An entry the assistant made stays a draft to go through (#1117).
        made_by_assistant=bool("assistant_review" in entry.keys()
                               and entry["assistant_review"]))))
    return {"sentence": f"Change {title}.", "fields": fields}


def _replaced_state(db, entry_id, keys):
    entry = _entry(db, entry_id)
    if entry is None:
        return None
    state = {}
    for name in keys:
        state[name] = _current(db, entry_id, name)
        if name in WORDS_FIELDS:
            state[f"{name}_json"] = entry[f"{name}_json"]
    if "primary_subject_ids" in keys or "secondary_subject_ids" in keys:
        state["contexts"] = [tuple(r) for r in db.fetchall(
            "SELECT subject_node_id, primary_parent_id FROM entry_subject_mappings"
            " WHERE question_entry_id = ? ORDER BY subject_node_id", (entry_id,))]
    return state


def _update_keys(payload):
    keys = _changed_keys(payload)
    if payload.get("primary_parents") and "primary_subject_ids" not in keys:
        keys.append("primary_subject_ids")
    return keys


def _update_fingerprint(db, payload):
    """Exactly the fields being replaced (decision 16), so an edit the
    student made in between turns the proposal stale."""
    return digest("entry.update", payload["entry_id"],
                  _replaced_state(db, payload["entry_id"], _update_keys(payload)))


def _update_capture(db, payload):
    state = _replaced_state(db, payload["entry_id"], _update_keys(payload))
    if "contexts" not in state:
        state["contexts"] = [tuple(r) for r in db.fetchall(
            "SELECT subject_node_id, primary_parent_id FROM entry_subject_mappings"
            " WHERE question_entry_id = ? ORDER BY subject_node_id",
            (payload["entry_id"],))]
    return state


def _update_apply(db, payload, _dependency):
    entry_id = payload["entry_id"]
    kwargs = {k: payload[k] for k in TEXT_FIELDS + NUMBER_FIELDS + BOOL_FIELDS
              if k in payload}
    for name in WORDS_FIELDS:
        if name in payload:
            # The form prefers the editor's JSON when it has one, so a
            # replaced text must not leave the old JSON in front of it.
            kwargs[f"{name}_json"] = None
    db.update_question_entry(
        entry_id,
        primary_subject_ids=payload.get("primary_subject_ids"),
        secondary_subject_ids=payload.get("secondary_subject_ids"),
        tag_ids=payload.get("tag_ids"),
        **kwargs,
    )
    primaries = payload.get("primary_subject_ids", _current(db, entry_id, "primary_subject_ids"))
    apply_primary_parents(db, entry_id, primaries, payload.get("primary_parents") or {},
                          only_missing=True)
    return {"entry_id": entry_id}


def _update_state(db, payload, result):
    return digest("entry.update.after", payload["entry_id"],
                  _replaced_state(db, payload["entry_id"], _update_keys(payload)))


def _update_inverse(db, before, result):
    entry_id = result["entry_id"]
    kwargs = {k: v for k, v in before.items()
              if k in TEXT_FIELDS + NUMBER_FIELDS + BOOL_FIELDS or k.endswith("_json")}
    db.update_question_entry(
        entry_id,
        primary_subject_ids=before.get("primary_subject_ids"),
        secondary_subject_ids=before.get("secondary_subject_ids"),
        tag_ids=before.get("tag_ids"),
        **kwargs,
    )
    for sid, parent in before.get("contexts") or []:
        db.set_entry_primary_parent(entry_id, sid, parent)


# -- marks (#1117) -------------------------------------------------------------

def filled_fields(values: Dict[str, Any]) -> List[str]:
    """The entry fields ``values`` fills: a text or number that is not
    empty, a non-empty list of subjects or error types, and right or
    wrong, which an assistant's entry always states. In the form's order."""
    out = [n for n in TEXT_FIELDS + NUMBER_FIELDS if values.get(n) not in (None, "")]
    out += [n for n in LIST_FIELDS if values.get(n)]
    if "is_correct" in values:
        out.append("is_correct")
    return out


def _create_marks(db, payload, result):
    return [("entry", result["entry_id"], name) for name in filled_fields(payload)]


def _update_marks(db, payload, result):
    return [("entry", result["entry_id"], name) for name in _update_keys(payload)]


OPERATIONS = (
    Op(name="entry.create", target_kind="entry", title="New entry",
       validate=_create_validate, describe=_create_describe,
       fingerprint=_create_fingerprint, capture=lambda db, p: None,
       apply=_create_apply, applied_state=_create_state,
       inverse=_create_inverse, marks=_create_marks),
    Op(name="entry.update", target_kind="entry", title="Change an entry",
       validate=_update_validate, describe=_update_describe,
       fingerprint=_update_fingerprint, capture=_update_capture,
       apply=_update_apply, applied_state=_update_state,
       inverse=_update_inverse, target_key="entry_id", marks=_update_marks),
)
