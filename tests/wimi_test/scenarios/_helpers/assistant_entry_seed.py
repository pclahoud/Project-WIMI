"""Seed for the #1117 Wave 3 scenarios: an exam with one subject and a review
session, and entries an assistant made the way WIMI makes them -- a REAL
``entry.create`` (or ``entry.update``) proposal applied at once through
``apply_direct``, which writes the entry, its ``assistant_review`` flag and
its "Entered by the AI assistant" marks in one transaction.

(It was ``prefill_seed.py``, the #984 Wave 5 seed for the retired prefill
scenarios; ``seed_exam`` is unchanged and still used by the highlight-card
scenario.)"""
from __future__ import annotations

from datetime import date
from typing import Any, Dict, List

from database import proposal_ops

REFLECTION = "I picked preload because I skimmed the stem."
EXPLANATION = "Afterload is the pressure the ventricle ejects against."

#: The fields ``entry_payload`` fills, each drawn with a bubble.
FILLED = ["question_id", "user_answer", "correct_answer", "explanation",
          "reflection", "primary_subject_ids"]
#: The marks it leaves: ``is_correct`` too, which an assistant's entry
#: always states (Wave 1's ``filled_fields``). An older (typed) session has
#: no Result control, so that one is never drawn there.
MARKED = sorted(FILLED + ["is_correct"])


def seed_exam(db: Any, name: str) -> Dict[str, Any]:
    proposal_ops.register_builtin_ops()
    exam = db.create_exam_context(exam_name=name, exam_description="",
                                  hierarchy_levels=["System"])
    subject = db.create_subject_node(exam_context=exam.exam_name, name="Cardio",
                                     level_type="System")
    session = db.create_review_session(
        exam_context_id=exam.id, total_questions=20, total_incorrect=2,
        session_name=f"{name} block", date_encountered=date.today())
    return {"exam": exam, "subject": subject, "session": session}


def entry_payload(seeded: Dict[str, Any], **over: Any) -> Dict[str, Any]:
    payload = {
        "review_session_id": seeded["session"].id, "question_id": "Q-W3",
        "user_answer": "B", "correct_answer": "D",
        "primary_subject_ids": [seeded["subject"].id],
        "reflection": REFLECTION, "explanation": EXPLANATION,
        "words": "unverified"}
    payload.update(over)
    return payload


def apply_now(db: Any, op: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    """File ``op`` and apply it at once, as WIMI does when an assistant's
    change arrives (#1117 Wave 2). Returns ``apply_direct``'s answer plus
    the ``proposal_id``."""
    proposal_ops.register_builtin_ops()
    pid = db.create_proposal(op, payload)["proposal_id"]
    out = db.apply_direct(pid)
    assert out["status"] == "applied", out
    return dict(out, proposal_id=pid)


def assistant_entry(db: Any, seeded: Dict[str, Any], **over: Any) -> Dict[str, Any]:
    """An entry the assistant made: ``{entry_id, proposal_id, marks}``."""
    out = apply_now(db, "entry.create", entry_payload(seeded, **over))
    return {"entry_id": out["result"]["entry_id"], "proposal_id": out["proposal_id"],
            "marks": out["marks"]}


def mark_fields(db: Any, entry_id: int) -> List[str]:
    """The fields still marked on ``entry_id`` (active marks only)."""
    return sorted({m["field"] for m in db.get_assistant_marks("entry", [entry_id])})


def entry_row(db: Any, entry_id: int):
    return db.fetchone("SELECT * FROM question_entries WHERE id = ?", (entry_id,))


def entries_in(db: Any, session_id: int) -> int:
    return db.fetchone("SELECT COUNT(*) AS n FROM question_entries"
                       " WHERE review_session_id = ?", (session_id,))["n"]


#: The bubbles on the entry form, as {field: has Undo}.
BUBBLES_JS = (
    "(() => { const out = {}; document.querySelectorAll("
    "'#entry-form .assistant-mark').forEach(b => { out[b.dataset.markField] ="
    " !!b.querySelector('[data-testid=assistant-mark-undo]'); }); return out; })()")
