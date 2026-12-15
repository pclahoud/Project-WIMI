"""Change tools for entries, notes, subjects, imports and weights
(#984 Wave 4; direct changes since #1117 Wave 2).

Every tool here goes through ``mcp_tools.proposals.propose`` -- the one
write path, which reads the write switch fresh, validates on the read-only
connection and records the change on the proposal-writer connection -- and
then, where WIMI's window is open, WIMI makes the change at once on the GUI
thread, marks it for the student and keeps an undo; a removal asks the
student first. The tool names keep their ``propose_`` prefix, because
renaming a tool breaks the clients that call it. The operations themselves
are in ``database.proposal_ops_*``.

**The student's own words** (decision 14). ``explanation`` and
``reflection`` are accepted only as the student's words, copied verbatim.
When this server has the conversation's student messages
(``ServerContext.student_messages``: the in-app panel), each such field
must appear in one of them, whitespace and markup aside, or the proposal
is refused with a sentence. An outside client's conversation is invisible
to WIMI, so its proposals are filed with ``words: "unverified"`` and the
card says so beside both fields.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from mcp.server.fastmcp import Context, FastMCP

from database.proposal_ops_content import (
    WORDS_CHECKED, WORDS_COPIED, WORDS_UNVERIFIED, markup_is_formatting_only, normalise_words,
)
from mcp_tools._paging import dump
from mcp_tools.context import ServerContext, student_messages_of
from mcp_tools.proposals import (
    READ_FIRST_CODE, _SessionBatches, _error, batches_for, notes_for, propose,
    proposing_tool, served_key,
)

__all__ = ["register", "check_student_words", "check_rows_in_messages",
           "WORDS_REFUSAL", "MARKUP_REFUSAL", "BLOCK_READ_TOOL_NAMES", "BLOCK_HOW_TO",
           "NO_SESSION_MESSAGE", "BLOCK_NOT_PREPARED_MESSAGE",
           "SESSION_FORMAT_UNREAD_MESSAGE", "SAME_FILE_MESSAGE", "READ_FIRST_CODE",
           "SAME_FILE_CODE", "SAME_QUESTION_CODE", "SAME_QUESTION_MESSAGE"]

MARKUP_REFUSAL = (
    "Nothing was proposed. The {name} carries markup beyond plain "
    "formatting (a link, an image, an attribute or a comment), so WIMI "
    "cannot tell that all of it is the student's own words. Send their "
    "words as plain text, with at most paragraphs, line breaks, bold, "
    "italics and lists."
)

WORDS_REFUSAL = (
    "Nothing was proposed. The {name} has to be the student's own words, "
    "copied exactly from what they wrote to you in this conversation, and "
    "these words are not in any of their messages. Ask the student what "
    "they want it to say, then use their words."
)

#: The tools this module adds, for the read sweep's exclusion list.
TOOL_NAMES = (
    "propose_entry", "propose_entry_change", "propose_note",
    "propose_note_change", "propose_note_attach", "propose_note_detach",
    "propose_note_deletion", "propose_subject", "propose_subject_rename",
    "propose_subject_move",
    # #1162 Wave 1: a second parent, and taking one away.
    "propose_subject_add_parent", "propose_subject_remove_parent",
    "propose_subject_archive",
    "propose_subject_restore", "propose_subject_alias", "propose_relation",
    "propose_import", "propose_weight", "propose_weight_range",
    "propose_rebalance", "propose_weight_batch", "propose_image_caption",
    # #831 Wave 4: block results and the bank's remembered categories.
    "propose_block_results", "propose_bank_category_subjects",
    # #1107: a session import file, as one proposal.
    "propose_session_import",
    # #1159 Wave 4: re-level subjects, add levels, remove a level.
    "propose_subject_levels", "propose_levels_add", "propose_level_remove",
)


def check_student_words(ctx: ServerContext, fields: Dict[str, Optional[str]]):
    """``(words, refusal)``: ``"checked"`` when every given field is in one
    of the student's messages, ``"unverified"`` when this server has no
    messages to check against, or a refusal sentence."""
    messages = student_messages_of(ctx)
    given = {k: v for k, v in fields.items() if v not in (None, "")}
    scope = getattr(ctx, "loop_run", None)
    if scope is not None and scope.collect_mode == "with_text":
        # #1102: in a run the student let copy text, these fields are the
        # question bank's words, not the student's, so decision 14's check
        # does not apply; the card labels them as copied (WORDS_COPIED).
        # The markup rule still does: nothing may ride unseen in the tags.
        for name, value in given.items():
            if not markup_is_formatting_only(value):
                return None, MARKUP_REFUSAL.format(name=name)
        return WORDS_COPIED, None
    if messages is None:
        return WORDS_UNVERIFIED, None
    said = [normalise_words(m) for m in messages]
    for name, value in given.items():
        # The comparison reads the text left after the tags are stripped,
        # so whatever rides inside the markup would pass unseen.
        if not markup_is_formatting_only(value):
            return None, MARKUP_REFUSAL.format(name=name)
        wanted = normalise_words(value)
        if wanted and not any(wanted in m for m in said):
            return None, WORDS_REFUSAL.format(name=name)
    return WORDS_CHECKED, None


def _session(context: Optional[Context]):
    try:
        return context.session if context is not None else None
    except Exception:  # noqa: BLE001 - no request context in a direct call
        return None


def _clean(payload: Dict[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in payload.items() if v is not None}


#: #1198 (owner, 2026-12-10, PR #1197 comment 15917, answer 1): a second
#: propose_entry for the same question in one conversation and session.
SAME_QUESTION_CODE = "already_entered"
SAME_QUESTION_MESSAGE = (
    "Nothing was proposed. This conversation already made an entry for "
    "question {question_id} in this session (change {proposal_id} in batch "
    "{batch_id}), and {where}. Never make it a second time: to correct it, "
    "use propose_entry_change{on_entry}. If this really is a different "
    "question, give it a different question_id.")
SAME_QUESTION_WHERE = {
    "applied": "that entry is still in WIMI",
    "pending": ("it is waiting for the student on WIMI's Assistant changes "
                "page; get_proposal_status(batch_id) says what they did"),
}


def _entry_question_key(db_key, review_session_id, session_proposal_id, question_id):
    """The note a filed entry leaves (#1198): its profile, its session (a
    review session id, or the proposal that makes one) and its question id,
    or ``None`` when the entry names no question id to compare."""
    qid = str(question_id).strip() if question_id is not None else ""
    if db_key is None or not qid:
        return None
    if review_session_id is not None:
        where = ("review_session", review_session_id)
    elif session_proposal_id is not None:
        where = ("session_proposal", session_proposal_id)
    else:
        return None
    return ("entry_question", db_key, where, qid)


def _entry_still_there(ctx: ServerContext, proposal_id) -> Optional[Dict[str, Any]]:
    """The earlier ``entry.create``'s row while its entry still exists
    (applied, and the entry not deleted since) or it is still waiting
    (stdio), with ``entry_id`` when there is one; else ``None``: undone,
    rejected, stale, failed or the entry deleted, so a redo goes in."""
    import json as _json
    from mcp_tools.context import open_served_profile
    try:
        with open_served_profile(ctx) as (_served, db):
            row = db.fetchone("SELECT id, batch_id, status, result_json"
                              " FROM assistant_proposals WHERE id = ?", (proposal_id,))
            if row is None or row["status"] not in SAME_QUESTION_WHERE:
                return None
            out = {"id": row["id"], "batch_id": row["batch_id"],
                   "status": row["status"], "entry_id": None}
            if row["status"] == "applied":
                try:
                    result = _json.loads(row["result_json"] or "null")
                except ValueError:
                    result = None
                if isinstance(result, dict) and "proposed_payload" in result:
                    result = result.get("result")
                entry_id = result.get("entry_id") if isinstance(result, dict) else None
                if entry_id is None or db.fetchone(
                        "SELECT 1 FROM question_entries WHERE id = ?", (entry_id,)) is None:
                    return None
                out["entry_id"] = entry_id
            return out
    except Exception:  # noqa: BLE001 - propose() reports the real problem
        return None


def register(mcp: FastMCP, ctx: ServerContext) -> None:
    """Add the Wave 4 change tools to ``mcp``."""
    # One map for the whole server (#1117 Wave 2): this module used to keep
    # its own, so a conversation's entries and its calendar plans landed in
    # two batches and batch undo covered only half of what it did.
    batches = batches_for(ctx)
    notes = notes_for(ctx)

    def file(op, payload, context, rationale, batch_id, depends_on=None):
        return propose(ctx, op, payload, rationale=rationale, batch_id=batch_id,
                       depends_on_proposal_id=depends_on, session=_session(context),
                       batches=batches)

    def words_or_refusal(explanation, reflection):
        return check_student_words(ctx, {"explanation": explanation,
                                         "reflection": reflection})

    # -- entries ------------------------------------------------------------

    @proposing_tool(mcp)
    def propose_entry(
        context: Context,
        review_session_id: Optional[int] = None,
        session_proposal_id: Optional[int] = None,
        user_answer: str = "",
        correct_answer: str = "",
        question_id: Optional[str] = None,
        explanation: Optional[str] = None,
        reflection: Optional[str] = None,
        primary_subject_ids: Optional[List[int]] = None,
        secondary_subject_ids: Optional[List[int]] = None,
        primary_parents: Optional[Dict[str, int]] = None,
        error_type_ids: Optional[List[int]] = None,
        perceived_difficulty: Optional[int] = None,
        time_spent_seconds: Optional[int] = None,
        rationale: Optional[str] = None,
        batch_id: Optional[int] = None,
        is_correct: bool = False,
    ) -> str:
        """Add a new entry (a question the student got wrong, or, with
        is_correct=true, one they answered correctly). WIMI saves it at once
        as a DRAFT for the student to go through, marks what you filled in as
        entered by the AI assistant, and they can undo it. The reply's result
        names the new entry; to fix it, use propose_entry_change on that
        entry, never a second propose_entry.

        The session: use the one the student names, as review_session_id
        (list_sessions), or session_proposal_id for a review session you
        made in this conversation (the reply that made it gives its id). Ask the student when none
        is named; there is no default.

        explanation and reflection must be the STUDENT'S OWN WORDS, copied
        exactly from what they told you; never write them yourself. Leave
        them out if the student has not said. primary_parents maps a subject
        id to the parent it is filed under, for a subject with several
        parents (otherwise WIMI uses its usual parent). error_type_ids must
        be on the exam's list (list_error_types). WIMI decides by itself
        whether the entry is a draft. A second propose_entry with the same
        question_id in the same session is refused in this conversation
        while the first entry still exists: change that one instead.

        is_correct: false (the default) is a mistake. true logs a question
        the student answered correctly; only a session that counts its
        totals from its entries takes one (list_sessions shows
        totals_source "logged"), and such an entry needs only a subject."""
        # #1198: the same question twice in one conversation and session.
        same_question = _entry_question_key(served_key(ctx), review_session_id,
                                            session_proposal_id, question_id)
        mcp_session = _session(context)
        if same_question is not None:
            earlier = notes.get(mcp_session, same_question)
            row = _entry_still_there(ctx, earlier) if earlier is not None else None
            if row is not None:
                return _error(SAME_QUESTION_CODE, SAME_QUESTION_MESSAGE.format(
                    question_id=same_question[-1], proposal_id=row["id"],
                    batch_id=row["batch_id"], where=SAME_QUESTION_WHERE[row["status"]],
                    on_entry=(f" on entry {row['entry_id']}" if row["entry_id"] is not None
                              else " on that entry once the student accepts it")),
                    proposal_id=row["id"], batch_id=row["batch_id"],
                    entry_id=row["entry_id"])
        words, refusal = words_or_refusal(explanation, reflection)
        if refusal:
            return _error("not_the_students_words", refusal)
        depends_on = None
        if session_proposal_id is not None:
            depends_on = session_proposal_id
            batch_id = batch_id if batch_id is not None else _batch_of(session_proposal_id)
        payload = _clean({
            "review_session_id": review_session_id,
            "session_proposal_id": session_proposal_id,
            "user_answer": user_answer, "correct_answer": correct_answer,
            "question_id": question_id, "explanation": explanation,
            "reflection": reflection,
            "primary_subject_ids": primary_subject_ids or [],
            "secondary_subject_ids": secondary_subject_ids or [],
            "primary_parents": primary_parents or {},
            "tag_ids": error_type_ids or [],
            "perceived_difficulty": perceived_difficulty,
            "time_spent_seconds": time_spent_seconds,
            "is_correct": bool(is_correct),
            "words": words,
        })
        reply = file("entry.create", payload, context, rationale, batch_id, depends_on)
        if same_question is not None:
            try:
                import json as _json
                body = _json.loads(reply)
            except ValueError:
                body = {}
            if body.get("status") in SAME_QUESTION_WHERE:
                notes.note(mcp_session, same_question, body.get("proposal_id"))
        return reply

    def _batch_of(proposal_id):
        from mcp_tools.context import open_served_profile
        try:
            with open_served_profile(ctx) as (_served, db):
                row = db.fetchone("SELECT batch_id FROM assistant_proposals WHERE id = ?",
                                  (proposal_id,))
                return row["batch_id"] if row else None
        except Exception:  # noqa: BLE001 - propose() reports the real problem
            return None

    @proposing_tool(mcp)
    def propose_entry_change(
        context: Context,
        entry_id: int,
        user_answer: Optional[str] = None,
        correct_answer: Optional[str] = None,
        question_id: Optional[str] = None,
        explanation: Optional[str] = None,
        reflection: Optional[str] = None,
        primary_subject_ids: Optional[List[int]] = None,
        secondary_subject_ids: Optional[List[int]] = None,
        primary_parents: Optional[Dict[str, int]] = None,
        error_type_ids: Optional[List[int]] = None,
        perceived_difficulty: Optional[int] = None,
        time_spent_seconds: Optional[int] = None,
        rationale: Optional[str] = None,
        batch_id: Optional[int] = None,
    ) -> str:
        """Change an existing entry, at once: only the fields you pass are
        replaced, WIMI marks them as entered by the AI assistant, and the
        student can undo it. A list you pass replaces the whole list. Use it
        to correct an entry you made, too. explanation and reflection must
        be the STUDENT'S OWN WORDS, copied exactly. If the student edited the
        entry after you read it, nothing is changed and the reply says it is
        out of date: read it again first."""
        words, refusal = words_or_refusal(explanation, reflection)
        if refusal:
            return _error("not_the_students_words", refusal)
        payload = _clean({
            "entry_id": entry_id, "user_answer": user_answer,
            "correct_answer": correct_answer, "question_id": question_id,
            "explanation": explanation, "reflection": reflection,
            "primary_subject_ids": primary_subject_ids,
            "secondary_subject_ids": secondary_subject_ids,
            "primary_parents": primary_parents, "tag_ids": error_type_ids,
            "perceived_difficulty": perceived_difficulty,
            "time_spent_seconds": time_spent_seconds, "words": words,
        })
        return file("entry.update", payload, context, rationale, batch_id)

    # -- notes --------------------------------------------------------------

    @proposing_tool(mcp)
    def propose_image_caption(context: Context, media_id: int, caption: str,
                              rationale: Optional[str] = None,
                              batch_id: Optional[int] = None) -> str:
        """Set an image's caption, at once: add one, change it, or clear it
        with an empty caption. media_id is an image's id from
        get_entry_detail's media list, which also shows its caption now. An
        image has ONE caption, shared by every entry it is on, so this
        changes it on all of them. WIMI marks it for the student, who can
        undo it. The caption is also the image's alt text. At most 1,000
        characters."""
        return file("media.set_caption", {"media_id": media_id, "caption": caption},
                    context, rationale, batch_id)

    @proposing_tool(mcp)
    def propose_note(context: Context, content_html: str,
                     entry_id: Optional[int] = None,
                     linked_subject_ids: Optional[List[int]] = None,
                     rationale: Optional[str] = None,
                     batch_id: Optional[int] = None) -> str:
        """Add a note, at once: on an entry (entry_id), or on its own with no
        entry. Tagging it with subjects is optional. WIMI marks it for the
        student, who can undo it; to fix it, use propose_note_change."""
        return file("note.create", _clean({"content_html": content_html,
                                           "entry_id": entry_id,
                                           "linked_subject_ids": linked_subject_ids}),
                    context, rationale, batch_id)

    @proposing_tool(mcp)
    def propose_note_change(context: Context, note_id: int,
                            content_html: Optional[str] = None,
                            linked_subject_ids: Optional[List[int]] = None,
                            rationale: Optional[str] = None,
                            batch_id: Optional[int] = None) -> str:
        """Change a note's text or subject tags, at once. WIMI marks it for
        the student, who can undo it."""
        return file("note.update", _clean({"note_id": note_id,
                                           "content_html": content_html,
                                           "linked_subject_ids": linked_subject_ids}),
                    context, rationale, batch_id)

    @proposing_tool(mcp)
    def propose_note_attach(context: Context, note_id: int, entry_id: int,
                            rationale: Optional[str] = None,
                            batch_id: Optional[int] = None) -> str:
        """Put an existing note on another entry as well, at once. The
        student can undo it."""
        return file("note.attach", {"note_id": note_id, "entry_id": entry_id},
                    context, rationale, batch_id)

    @proposing_tool(mcp)
    def propose_note_detach(context: Context, note_id: int, entry_id: int,
                            rationale: Optional[str] = None,
                            batch_id: Optional[int] = None) -> str:
        """Take a note off one entry. This is a removal, so WIMI asks the
        student first and waits for their answer. The note itself is kept; if
        that was its last entry it becomes a note on its own, and the card
        says so."""
        return file("note.detach", {"note_id": note_id, "entry_id": entry_id},
                    context, rationale, batch_id)

    @proposing_tool(mcp)
    def propose_note_deletion(context: Context, note_id: int,
                              rationale: Optional[str] = None,
                              batch_id: Optional[int] = None) -> str:
        """Delete a note, from every entry it is on. This is a removal, so
        WIMI asks the student first, showing the note and those entries, and
        waits for their answer. It can be undone, which recreates the note
        and puts it back on each entry that still exists."""
        return file("note.delete", {"note_id": note_id}, context, rationale, batch_id)

    # -- subjects -----------------------------------------------------------

    def _built_on(proposal_id, batch_id):
        """A proposal filed on another goes in that one's batch (#1023)."""
        if proposal_id is None:
            return None, batch_id
        return proposal_id, batch_id if batch_id is not None else _batch_of(proposal_id)

    @proposing_tool(mcp)
    def propose_subject(context: Context, name: str,
                        exam_context_id: Optional[int] = None,
                        parent_id: Optional[int] = None,
                        dimension_id: Optional[int] = None,
                        exam_proposal_id: Optional[int] = None,
                        parent_proposal_id: Optional[int] = None,
                        dimension_name: Optional[str] = None,
                        level_type: Optional[str] = None,
                        rationale: Optional[str] = None,
                        batch_id: Optional[int] = None) -> str:
        """Add a new subject, at once. Say where it goes with exactly one
        of: exam_context_id, for an exam that exists (with parent_id to put
        it under a subject that exists, or dimension_id for its axis at the
        top); exam_proposal_id, for the top of an exam you made in this
        conversation (dimension_name names its axis if that exam has axes);
        or parent_proposal_id, to put it under a subject you made in this
        conversation (the proposal_id its reply gave). Its level comes from
        the parent's unless given; a level_type the exam's level list does
        not have is added to the list too, after the parent's level, and
        the reply's card says so. It starts at 0% weight. WIMI marks it for
        the student, who can undo it. For a whole tree from an outline,
        propose_import is one change instead of one per subject."""
        depends_on, batch_id = _built_on(
            exam_proposal_id if exam_proposal_id is not None else parent_proposal_id,
            batch_id)
        return file("subject.create", _clean({
            "exam_context_id": exam_context_id, "name": name, "parent_id": parent_id,
            "dimension_id": dimension_id, "exam_proposal_id": exam_proposal_id,
            "parent_proposal_id": parent_proposal_id,
            "dimension_name": dimension_name, "level_type": level_type}),
            context, rationale, batch_id, depends_on)

    @proposing_tool(mcp)
    def propose_subject_rename(context: Context, subject_id: int, name: str,
                               rationale: Optional[str] = None,
                               batch_id: Optional[int] = None) -> str:
        """Rename a subject, at once. The student can undo it."""
        return file("subject.rename", {"subject_id": subject_id, "name": name},
                    context, rationale, batch_id)

    @proposing_tool(mcp)
    def propose_subject_move(context: Context, subject_id: int, new_parent_id: int,
                             from_parent_id: Optional[int] = None,
                             rationale: Optional[str] = None,
                             batch_id: Optional[int] = None) -> str:
        """Move a subject under another parent in the same axis. It takes
        the subject away from a parent, so WIMI asks the student first and
        waits for their answer. from_parent_id says which parent it leaves
        (its usual one if not given); entries filed under that parent move
        with it."""
        return file("subject.move", _clean({"subject_id": subject_id,
                                            "new_parent_id": new_parent_id,
                                            "from_parent_id": from_parent_id}),
                    context, rationale, batch_id)

    # #1162: a second parent. Adding writes no weight and is applied at
    # once; removing a link asks first (Op.asks_first on the operation).
    @proposing_tool(mcp)
    def propose_subject_add_parent(context: Context, subject_id: int, parent_id: int,
                                   rationale: Optional[str] = None,
                                   batch_id: Optional[int] = None) -> str:
        """Put a subject under another parent as well, keeping the parents
        it has, at once. The new link has no weight (it counts as 0%) until
        the student sets one. Same exam and axis only; WIMI refuses a link
        that would make a loop. WIMI marks it for the student, who can undo
        it. Find ids with get_subject_tree and a subject's parents with
        get_subject_weights."""
        return file("subject.add_parent", {"subject_id": subject_id,
                                           "parent_id": parent_id},
                    context, rationale, batch_id)

    @proposing_tool(mcp)
    def propose_subject_remove_parent(context: Context, subject_id: int, parent_id: int,
                                      entries_to_parent_id: Optional[int] = None,
                                      rationale: Optional[str] = None,
                                      batch_id: Optional[int] = None) -> str:
        """Take a subject out from under one of its parents, keeping the
        others. It removes a link, so WIMI asks the student first and waits
        for their answer. Not its main parent (use propose_subject_move for
        that). entries_to_parent_id says which remaining parent its entries
        filed under that one go to (its main parent if not given)."""
        return file("subject.remove_parent",
                    _clean({"subject_id": subject_id, "parent_id": parent_id,
                            "entries_to_parent_id": entries_to_parent_id}),
                    context, rationale, batch_id)

    # #1159 Wave 4 (owner's decision 5: "Re-level, add level, and remove
    # level"). Re-levelling and adding are made at once; removing a level
    # asks first, and the STUDENT chooses where its subjects go (decision 6).
    @proposing_tool(mcp)
    def propose_subject_levels(context: Context, changes: List[Dict[str, Any]],
                               rationale: Optional[str] = None,
                               batch_id: Optional[int] = None) -> str:
        """Change the level of one or more subjects of one exam, at once.
        changes is a list of {subject_id, level_type}, at most 100. Each
        level_type must already be in the exam's level list (read it with
        get_exam_detail; add one with propose_levels_add first). A
        subject's level comes from its level_type, never from how deep it
        sits in the tree. WIMI marks each subject for the student, who can
        undo the change."""
        return file("subject.set_level", {"changes": changes}, context, rationale, batch_id)

    @proposing_tool(mcp)
    def propose_levels_add(context: Context, exam_context_id: int,
                           levels: List[Dict[str, Any]],
                           rationale: Optional[str] = None,
                           batch_id: Optional[int] = None) -> str:
        """Add levels to an exam's level list, at once. levels is a list of
        {name, after?, before?}, at most 20: after or before (one of them)
        names a level already in the list, or one added earlier in the same
        call; with neither, the level goes at the end. Existing levels never
        move, and no subject's level changes. Names are at most 50
        characters and must not repeat a level the exam has. WIMI marks the
        new levels for the student, who can undo it while no subject uses
        them."""
        return file("levels.add", {"exam_context_id": exam_context_id, "levels": levels},
                    context, rationale, batch_id)

    @proposing_tool(mcp)
    def propose_level_remove(context: Context, exam_context_id: int, level: str,
                             suggest_move_to: Optional[str] = None,
                             rationale: Optional[str] = None,
                             batch_id: Optional[int] = None) -> str:
        """Remove one level from an exam's level list. It is a removal, so
        WIMI asks the student first and waits for their answer. When
        subjects are at that level (archived ones too), the STUDENT chooses
        which other level they move to on the card; suggest_move_to only
        shows your suggestion beside that choice and does not choose for
        them. An exam's only level cannot be removed. The student can undo
        it afterwards."""
        return file("levels.remove", _clean({"exam_context_id": exam_context_id,
                                             "level": level,
                                             "suggest_move_to": suggest_move_to}),
                    context, rationale, batch_id)

    @proposing_tool(mcp)
    def propose_subject_archive(context: Context, subject_id: int,
                                promote_children: bool = False,
                                rationale: Optional[str] = None,
                                batch_id: Optional[int] = None) -> str:
        """Archive a subject and what only it holds. This is a removal, so
        WIMI asks the student first, showing its own plan of what goes, and
        waits for their answer. It can be restored later."""
        return file("subject.archive", {"subject_id": subject_id,
                                        "promote_children": promote_children},
                    context, rationale, batch_id)

    @proposing_tool(mcp)
    def propose_subject_restore(context: Context, batch_id_to_restore: str,
                                kind: str = "subject",
                                rationale: Optional[str] = None,
                                batch_id: Optional[int] = None) -> str:
        """Restore an archive, at once: a subject archive, or with
        kind='dimension' a whole archived axis. batch_id_to_restore is the
        archive's id from the tree editor's Archived panel. The student can
        undo it."""
        return file("subject.restore", {"batch_id": batch_id_to_restore, "kind": kind},
                    context, rationale, batch_id)

    @proposing_tool(mcp)
    def propose_subject_alias(context: Context, alias_name: str,
                              subject_id: Optional[int] = None,
                              subject_proposal_id: Optional[int] = None,
                              alias_type: str = "alternate_name",
                              rationale: Optional[str] = None,
                              batch_id: Optional[int] = None) -> str:
        """Add another name for a subject, at once (alias_type:
        alternate_name, eponym, acronym or colloquial). Name the subject with
        subject_id if it exists, or subject_proposal_id for one you made in
        this conversation. The student can undo it."""
        depends_on, batch_id = _built_on(subject_proposal_id, batch_id)
        return file("alias.create", _clean({
            "subject_id": subject_id, "subject_proposal_id": subject_proposal_id,
            "alias_name": alias_name, "alias_type": alias_type}),
            context, rationale, batch_id, depends_on)

    @proposing_tool(mcp)
    def propose_relation(context: Context, from_subject_id: int, to_subject_id: int,
                         reason: str, relation_type_id: Optional[int] = None,
                         rationale: Optional[str] = None,
                         batch_id: Optional[int] = None) -> str:
        """Link two subjects as related topics, at once. The reason is
        required and should be the student's understanding. WIMI marks the
        link for the student, who can undo it. Call list_relation_rejections
        (kind not_related) first: a pair the student marked never related,
        with that relation type, is refused."""
        return file("relation.create", _clean({
            "from_subject_id": from_subject_id, "to_subject_id": to_subject_id,
            "reason": reason, "relation_type_id": relation_type_id}),
            context, rationale, batch_id)

    @proposing_tool(mcp)
    def propose_import(context: Context, file_json: Any,
                       exam_context_id: Optional[int] = None,
                       exam_proposal_id: Optional[int] = None,
                       level_conflicts: Optional[Any] = None,
                       rationale: Optional[str] = None,
                       batch_id: Optional[int] = None) -> str:
        """Import a subject-tree file into an exam: exam_context_id for one
        that exists, or exam_proposal_id for one you made in this
        conversation. Read get_import_format first: the file
        is WIMI's import format, one tree under root_nodes or a whole exam
        under dimensions (into a proposed exam with axes, the whole-exam form
        listing every one of its axes). Copy weights exactly as the outline
        gives them, as a {low, high} band when it gives a range; leave a
        weight out when the outline gives none; never invent or adjust one.
        Put other names for a subject in its aliases. WIMI imports it at
        once and the student can undo it; an import that would archive
        anything asks the student first and waits for their answer. If the
        file gives an existing exam its first axis, the import waits in WIMI
        for the student to say what happens to their existing subjects; do
        not answer for them.

        Level conflicts: when a subject the exam already has would get a
        different level only because of its position in the file (the file
        gives it no level_type), that is a conflict, and the import is
        refused with the list until you answer it in level_conflicts:
        'keep' (keep every current level), 'file' (take the file's), a map
        of subject id to 'keep' or 'file', or 'ask' to let the student
        choose on the card (the import then waits in WIMI). Pass 'ask' when
        unsure. A level_type the file writes out is not a conflict and
        changes the subject's level. level_conflicts is the only answer you
        may give on an import."""
        depends_on, batch_id = _built_on(exam_proposal_id, batch_id)
        return file("import.subjects", _clean({
            "exam_context_id": exam_context_id, "exam_proposal_id": exam_proposal_id,
            "file": file_json, "level_conflicts": level_conflicts}),
            context, rationale, batch_id, depends_on)

    # -- weights ------------------------------------------------------------

    @proposing_tool(mcp)
    def propose_weight(context: Context, value: float,
                       edge_id: Optional[int] = None,
                       subject_id: Optional[int] = None,
                       parent_id: Optional[int] = None,
                       unit: str = "%",
                       rationale: Optional[str] = None,
                       batch_id: Optional[int] = None) -> str:
        """Set the weight of a subject under one parent, at once, as a
        percentage of that parent (unit '%') or a number of questions (unit
        'Q'). Name the link by edge_id, or by subject_id and parent_id. Its
        siblings are not changed. WIMI marks it for the student, who can
        undo it."""
        return file("weight.set", _clean({"edge_id": edge_id, "subject_id": subject_id,
                                          "parent_id": parent_id, "value": value,
                                          "unit": unit}),
                    context, rationale, batch_id)

    @proposing_tool(mcp)
    def propose_weight_range(context: Context, subject_id: int, low: float,
                             high: Optional[float] = None,
                             rationale: Optional[str] = None,
                             batch_id: Optional[int] = None) -> str:
        """Set a subject's published weight, at once, as a percentage of the
        whole exam: low to high, or one value. Copy it from the student's
        document; never invent or rescale one. The student can undo it."""
        return file("weight.range", _clean({"subject_id": subject_id, "low": low,
                                            "high": high}),
                    context, rationale, batch_id)

    @proposing_tool(mcp)
    def propose_rebalance(context: Context, subject_id: int,
                          parent_id: Optional[int] = None,
                          rationale: Optional[str] = None,
                          batch_id: Optional[int] = None) -> str:
        """Rebalance siblings, at once: the subjects under this subject's
        parent share 100%, except weights the student typed. Only when the
        student asks for it; refused for a top-level subject. The student can
        undo it."""
        return file("weight.rebalance", _clean({"subject_id": subject_id,
                                                "parent_id": parent_id}),
                    context, rationale, batch_id)

    @proposing_tool(mcp)
    def propose_weight_batch(context: Context, items: List[Dict[str, Any]],
                             source: Optional[str] = None,
                             rationale: Optional[str] = None,
                             batch_id: Optional[int] = None) -> str:
        """Set several weights at once, as ONE change the student can undo
        whole: for a document you are working through together. Each item is {"kind": "weight", "edge_id" or "subject_id"
        and "parent_id", "value", "unit"} or {"kind": "range", "subject_id",
        "low", "high"}. One invalid item refuses the whole batch. The
        student sees each axis's and parent's total, as an import shows it;
        nothing is rescaled."""
        return file("weight.batch", _clean({"items": items, "source": source}),
                    context, rationale, batch_id)

    register_block_results(mcp, ctx, batches)
    register_session_import(mcp, ctx, batches)


# -- block results (#831 Wave 4) ----------------------------------------------

#: The read tool that goes with ``propose_block_results``. It proposes
#: nothing, so it is not in :data:`TOOL_NAMES` (whose tools all PROPOSE);
#: the read sweep in tests/app/test_mcp_server_wave2.py calls it.
BLOCK_READ_TOOL_NAMES = ("prepare_block_results",)

#: The fields of one row an assistant may send.
ROW_KEYS = ("position", "bank_qid", "result", "bank_category", "subject_id")

NO_SESSION_MESSAGE = (
    "No entry form is open, so WIMI does not know which session these "
    "results belong to. Ask the student which session they belong to "
    "(list_sessions), or to start one in Session Setup and open it.")

# READ_FIRST_CODE (#1193 Wave 7: a change tool whose description says to
# read something first refuses until this conversation has read it) lives
# in mcp_tools.proposals since #1198, which uses it for a run's page read.

BLOCK_NOT_PREPARED_MESSAGE = (
    "Nothing was proposed. Call prepare_block_results for review session "
    "{session_id} first, in this conversation, and follow its how_to: it "
    "says how to read the table and which categories WIMI already maps to "
    "subjects. Then propose the block.")


def _block_prepared_key(db_key, review_session_id):
    return ("block_results_prepared", db_key, int(review_session_id))


#: How to read a block, given to the model by ``prepare_block_results``.
#: Summarised in ``mcp_server.INSTRUCTIONS``.
BLOCK_HOW_TO = (
    "One row per question in the selection, and only questions that are in it.",
    "Take each result from the row's own text: Correct/Incorrect, a check "
    "or a cross, C/I, 1/0, Omitted, or an icon's label. Never guess one. If "
    "no column says right or wrong for every row, propose nothing: tell the "
    "student which columns you found and ask which questions they missed.",
    "Say how you read the table in format: result_column (the column the "
    "result came from), category_columns (up to 4) and question_id_column. "
    "When remembered_format is given, read the table that way. When it is "
    "null, work the format out yourself from the selection. The block is "
    "saved at once, and WIMI remembers your reading for this bank on this "
    "exam once the student saves one of its entries.",
    "Give each row its category as one string per category column, in "
    "bank_category. Leave subject_id out for a category in "
    "remembered_categories: WIMI fills it. Otherwise find the subject with "
    "search_subjects, and leave subject_id out when unsure; the student "
    "chooses on the card.",
    "position is the table's own question number, or the row's place in it; "
    "bank_qid is the bank's question id when the table shows one.",
    "If the selection ends with WIMI's note that it was longer and cut, "
    "propose nothing and ask for the table in two halves.",
    "At most 100 rows in one proposal.",
)


def _norm_text(value) -> str:
    return " ".join(str(value).split()).casefold()


def check_rows_in_messages(ctx: ServerContext, rows) -> tuple:
    """``(source_check, refusal)``. With the panel's messages, every
    ``bank_qid`` and every ``bank_category`` part must appear in one of the
    student's messages (case and spacing aside), or the proposal is refused
    naming the row. An outside client's conversation is invisible to WIMI:
    ``unverified``, and the card says so."""
    messages = student_messages_of(ctx)
    if messages is None:
        return WORDS_UNVERIFIED, None
    said = [_norm_text(m) for m in messages]
    for index, row in enumerate(rows or [], start=1):
        if not isinstance(row, dict):
            continue
        number = row.get("position", index)
        wanted = []
        if row.get("bank_qid") not in (None, ""):
            wanted.append(("bank id", row["bank_qid"]))
        category = row.get("bank_category")
        parts = [category] if isinstance(category, str) else (category or [])
        wanted.extend(("category", p) for p in parts if isinstance(p, str) and p.strip())
        for what, value in wanted:
            needle = _norm_text(value)
            if needle and not any(needle in m for m in said):
                return None, (
                    f"Nothing was proposed. Question {number}'s {what} "
                    f"“{value}” is not in anything the student sent "
                    f"you. Use only what is in their selection; never add a "
                    f"row or a value that is not there.")
    return WORDS_CHECKED, None


def _block_summary(prepared) -> Dict[str, Any]:
    """The reply's short form: counts and what the student still has to do,
    not the card (100 rows would not fit the reply cap)."""
    from database.proposal_ops_block_results import row_counts
    payload = prepared["payload"]
    fields = {f["key"]: f for f in prepared["preview"].get("fields", [])}
    out = {"sentence": prepared["preview"].get("sentence"),
           "counts": row_counts(payload),
           "format_is_new": "format_choice" in fields,
           "needs_subject_positions": [r["position"] for r in payload["rows"]
                                       if r["action"] == "log" and not r.get("subject_id")]}
    if "remember" in fields:
        out["remembering"] = fields["remember"]["value"]
    return out


def _fit_reply(out: Dict[str, Any]) -> Dict[str, Any]:
    """Keep ``prepare_block_results``' whole reply under the cap (review of
    PR #1076, finding 7): its two pages are each bounded on their own, so
    together they could pass it. Items come off the end of the bigger page,
    which then says it was truncated and where to go on from."""
    from mcp_tools._paging import MAX_REPLY_BYTES, reply_bytes
    pages = [out["remembered_categories"], out["logged_entries"]]
    while reply_bytes(out) > MAX_REPLY_BYTES:
        page = max((p for p in pages if p["items"]),
                   key=lambda p: reply_bytes(p["items"]), default=None)
        if page is None:
            break
        page["items"].pop()
        page["truncated"] = True
        page["next_offset"] = page["offset"] + len(page["items"])
    return out


def register_block_results(mcp: FastMCP, ctx: ServerContext,
                           batches: _SessionBatches) -> None:
    from mcp_tools._paging import page_of
    from mcp_tools.context import open_served_profile, open_session_of
    notes = notes_for(ctx)

    @mcp.tool()
    def prepare_block_results(context: Context,
                              review_session_id: Optional[int] = None,
                              limit: Optional[int] = None,
                              offset: Optional[int] = None,
                              entries_offset: Optional[int] = None) -> str:
        """Read what WIMI needs before you log a block's results from a
        question bank (a table the student selected in the question-bank
        pane and sent you): the session they go into, its bank, the format
        WIMI remembers for that bank's results on the session's exam (or null
        on its first block there),
        the bank's categories WIMI already maps to subjects, the entries the
        session already has, and how_to, the rules for reading the table.
        Reads only. With no review_session_id it uses the session open in
        WIMI's entry form; with neither it says so: ask the student. The
        remembered categories are paged (limit, offset) and so are the
        session's entries (entries_offset); the whole reply stays under the
        reply cap, so a page may hold fewer than asked (truncated, with
        next_offset)."""
        from database.exceptions import ProfileSchemaMismatchError
        from database.proposal_ops_block_results import MAX_BLOCK_ROWS
        from database.block_results import session_entries
        from database.proposal_ops_entries import session_for
        from mcp_tools.context import ProfileUnavailable
        chosen_by = "named"
        if review_session_id is None:
            review_session_id = open_session_of(ctx)
            chosen_by = "open_in_entry_form"
        if review_session_id is None:
            return _error("no_session", NO_SESSION_MESSAGE)
        try:
            with open_served_profile(ctx) as (served, db):
                session = session_for(db, review_session_id)
                if session is None:
                    return _error("not_found",
                                  f"There is no review session {review_session_id}.")
                # #1193 Wave 7: propose_block_results' prerequisite.
                notes.note(_session(context),
                           _block_prepared_key(str(served.db_path), session.id))
                source_id = session.question_source_id
                bank = None
                remembered_format, categories = None, []
                if source_id is not None:
                    row = db.fetchone("SELECT source_name FROM question_sources"
                                      " WHERE id = ?", (source_id,))
                    bank = row["source_name"] if row else None
                    remembered_format = db.get_bank_result_format(
                        source_id, session.exam_context_id)
                    if remembered_format:
                        remembered_format.pop("updated_at", None)
                    categories = [
                        {"category": m["category_label"], "subject_id": m["subject_id"],
                         "subject": m["subject_path"]}
                        for m in db.get_bank_category_subjects(source_id,
                                                               session.exam_context_id)
                        if not m["stale"]]
                names = {}
                entries = []
                for e in session_entries(db, review_session_id):
                    subjects = []
                    for sid in e["primaries"]:
                        if sid not in names:
                            r = db.fetchone("SELECT name FROM subject_nodes WHERE id = ?",
                                            (sid,))
                            names[sid] = r["name"] if r else str(sid)
                        subjects.append(names[sid])
                    entries.append({"entry_id": e["id"], "question_id": e["question_id"],
                                    "result": "correct" if e["is_correct"] else "incorrect",
                                    "subjects": subjects})
                out = {
                    "profile": served.username,
                    "chosen_by": chosen_by,
                    "session": {
                        "id": session.id, "name": session.session_name,
                        "date": str(session.date_encountered),
                        "exam_context_id": session.exam_context_id,
                        "exam_name": session.exam_name,
                        "question_source_id": source_id, "bank": bank,
                        "totals_source": session.totals_source},
                    "accepts_block_results": session.totals_source == "logged",
                    "remembered_format": remembered_format,
                    "format_is_new": remembered_format is None,
                    "remembered_categories": page_of(categories, limit, offset),
                    "logged_entries": page_of(entries, 100, entries_offset),
                    "max_rows": MAX_BLOCK_ROWS,
                    "how_to": list(BLOCK_HOW_TO),
                }
                if session.totals_source != "logged":
                    out["refused"] = (
                        "This session records only the questions the student got "
                        "wrong, so it cannot take a block's results. Ask them to "
                        "start a new session in Session Setup.")
                if bank is None:
                    out["no_bank"] = ("This session has no question bank, so WIMI "
                                      "will remember neither the format nor the "
                                      "categories. To have them remembered, the student "
                                      "sets the session's bank in Session Setup.")
                return dump(_fit_reply(out))
        except ProfileUnavailable as exc:
            return _error(exc.code, str(exc))
        except ProfileSchemaMismatchError as exc:
            return _error(f"profile_schema_{exc.state}", str(exc))

    @proposing_tool(mcp)
    def propose_block_results(context: Context,
                              rows: List[Dict[str, Any]],
                              result_column: str,
                              category_columns: Optional[List[str]] = None,
                              question_id_column: Optional[str] = None,
                              review_session_id: Optional[int] = None,
                              bank_label: Optional[str] = None,
                              remember: bool = True,
                              rationale: Optional[str] = None) -> str:
        """Log a question bank's results for one block, from a table the
        student selected in the question-bank pane and sent you, as ONE
        change: WIMI saves the block at once (a question with no subject as a
        draft) and the student can undo it whole, including on a bank's
        first block on an exam. Call
        prepare_block_results for the same session first, in this
        conversation, and follow its how_to; until then the block is
        refused. Each row is
        {"position", "bank_qid", "result": "correct"|"incorrect"|"omitted",
        "bank_category": [one string per category column], "subject_id"}.
        Take every result from the table's own text; never guess one. Say
        which column the result came from (result_column), the category
        columns and the question id column: WIMI remembers that reading for
        the bank once the student saves one of the block's entries. Every row is matched against the session's entries: by
        the bank's question id, by a position the student typed as an entry's
        id, by being the same block accepted before (same positions,
        categories and results), and, for a wrong row, by subject. So a block
        sent twice logs nothing twice; a block with no bank ids is recognised
        only while it is unchanged, and if two different blocks without ids
        go into one session, only their wrong rows can be matched, by
        subject. With no review_session_id it
        uses the session open in WIMI's entry form; with neither it is
        refused: ask the student. The block gets a batch of its own, so it
        is undone on its own. The reply carries counts, not the table."""
        from mcp_tools.context import open_session_of as _open
        if review_session_id is None:
            review_session_id = _open(ctx)
        if review_session_id is None:
            return _error("no_session", NO_SESSION_MESSAGE)
        db_key = served_key(ctx)
        if db_key is not None and isinstance(review_session_id, int) and not notes.get(
                _session(context), _block_prepared_key(db_key, review_session_id)):
            return _error(READ_FIRST_CODE, BLOCK_NOT_PREPARED_MESSAGE.format(
                session_id=review_session_id))
        source_check, refusal = check_rows_in_messages(ctx, rows)
        if refusal:
            return _error("block_results_refused", refusal)
        payload = {
            "review_session_id": review_session_id,
            "bank_label": bank_label,
            "format": {"result_column": result_column,
                       "category_columns": category_columns or [],
                       "question_id_column": question_id_column},
            "remember": bool(remember),
            "source_check": source_check,
            # Only what a row of the bank's table can say: the student's own
            # marks and the card's match/action are WIMI's to set, never a
            # client's (review of PR #1076, finding 4).
            "rows": [{k: r[k] for k in ROW_KEYS if k in r} if isinstance(r, dict) else r
                     for r in (rows or [])],
        }
        title = f"Block results: {bank_label}" if bank_label else "Block results"
        reply = propose(ctx, "entry.block_results", payload, rationale=rationale,
                        session=_session(context), batches=batches,
                        new_batch_title=title[:120], summarise=_block_summary)
        try:
            import json as _json
            body = _json.loads(reply)
        except ValueError:
            return reply
        if body.get("code") == "proposal_refused":
            body["code"] = "block_results_refused"
            body["next"] = "Fix the row it names and propose the block again."
            return dump(body)
        if body.get("status") == "pending":
            summary = body.get("summary") or {}
            steps = []
            if summary.get("needs_subject_positions"):
                # Optional (owner 2026-11-21): without one they are saved as drafts.
                steps.append("may choose a subject for questions "
                             + ", ".join(str(p) for p in summary["needs_subject_positions"])
                             + ", or leave them to be saved as drafts")
            body["next"] = (
                "Nothing has changed yet. The student checks the table in WIMI's "
                "Assistant changes page"
                + (" (they will " + " and ".join(steps) + ")" if steps else "")
                + " and accepts or rejects it; get_proposal_status(batch_id) says which.")
            return dump(body)
        if body.get("status") == "applied":
            body["next"] = ("Done: WIMI logged the block and marks it for the "
                            "student, who can undo it whole. A question with no "
                            "subject is a draft for them to finish. Never send "
                            "the same block again.")
            return dump(body)
        return reply

    @proposing_tool(mcp)
    def propose_bank_category_subjects(context: Context,
                                       question_source_id: int,
                                       exam_context_id: int,
                                       mappings: Optional[List[Dict[str, Any]]] = None,
                                       forget: Optional[List[Any]] = None,
                                       rationale: Optional[str] = None,
                                       batch_id: Optional[int] = None) -> str:
        """Correct the subjects WIMI remembers for a question
        bank's categories on one exam (the ones it fills block results with):
        mappings is a list of {"category": the bank's category, one string or
        one per column, "subject_id"}; forget is a list of categories to
        forget.
        Read the current ones with prepare_block_results. Only when the
        student asks. Setting one is done at once; forgetting one is a
        removal, so WIMI asks the student first and waits for their
        answer."""
        return propose(ctx, "bank.category_subjects", _clean({
            "question_source_id": question_source_id,
            "exam_context_id": exam_context_id,
            "set": mappings or [], "remove": forget or []}),
            rationale=rationale, batch_id=batch_id, session=_session(context),
            batches=batches)


# -- session import (#1107) -----------------------------------------------------

def _decoded_variants(message: str):
    """A message, and the same message with JSON string escapes undone, so
    a file the student pasted as JSON still matches the words in it."""
    yield message
    if "\\" in message:
        yield (message.replace("\\n", "\n").replace("\\t", "\t")
               .replace('\\"', '"').replace("\\/", "/").replace("\\\\", "\\"))


def check_session_import_words(ctx: ServerContext, mapped) -> tuple:
    """``(words, refusal)`` for every question's explanation and reflection
    (decision 14). A value found verbatim in one of the student's messages,
    markup and all, is theirs, attributes included; otherwise it must be
    plain formatting whose words appear in a message, as for one entry.
    ``unverified`` when this server has no messages (an outside client)."""
    messages = student_messages_of(ctx)
    if messages is None:
        return WORDS_UNVERIFIED, None
    variants = [v for m in messages for v in _decoded_variants(m)]
    raw = [" ".join(v.split()) for v in variants]
    said = [normalise_words(v) for v in variants]
    for number, entry in enumerate(mapped, start=1):
        for name in ("explanation", "reflection"):
            value = entry.get(name)
            if value in (None, ""):
                continue
            exact = " ".join(str(value).split())
            if any(exact in m for m in raw):
                continue
            if not markup_is_formatting_only(value):
                return None, f"Question {number}: " + MARKUP_REFUSAL.format(name=name)
            wanted = normalise_words(value)
            if wanted and not any(wanted in m for m in said):
                return None, f"Question {number}: " + WORDS_REFUSAL.format(name=name)
    return WORDS_CHECKED, None


SESSION_FORMAT_UNREAD_MESSAGE = (
    "Nothing was proposed. Read get_session_import_format first, in this "
    "conversation (with no section it lists the sections and which to read "
    "first), then propose the import.")

#: #1193 Wave 7: the same file imported twice in one conversation.
SAME_FILE_CODE = "already_imported"
SAME_FILE_MESSAGE = (
    "Nothing was imported. This conversation already imported this file "
    "(change {proposal_id} in batch {batch_id}), and {where}. Never import "
    "the same file again: to correct one of its entries, use "
    "propose_entry_change on that entry.")
SAME_FILE_WHERE = {
    "applied": "it is still in WIMI",
    "pending": ("it is waiting for the student on WIMI's Assistant changes "
                "page; get_proposal_status(batch_id) says what they did"),
}


def _session_import_key(db_key, exam_context_id, questions) -> tuple:
    """The note a filed import leaves: its profile, exam and questions, so
    the same file sent again is recognised whatever its session name."""
    import hashlib
    import json as _json
    body = _json.dumps([exam_context_id, questions], sort_keys=True, default=str)
    return ("session_import", db_key, hashlib.sha256(body.encode("utf-8")).hexdigest())


def _still_in_force(ctx: ServerContext, proposal_id) -> Optional[Dict[str, Any]]:
    """The earlier import's row while it is applied or waiting, else
    ``None`` (undone, rejected, stale or failed: importing again is fine)."""
    from mcp_tools.context import open_served_profile
    try:
        with open_served_profile(ctx) as (_served, db):
            row = db.fetchone("SELECT id, batch_id, status FROM assistant_proposals"
                              " WHERE id = ?", (proposal_id,))
    except Exception:  # noqa: BLE001 - propose() reports the real problem
        return None
    if row is None or row["status"] not in SAME_FILE_WHERE:
        return None
    return dict(row)


def _session_import_summary(prepared) -> Dict[str, Any]:
    """The reply's short form: the card can hold 200 questions in full."""
    fields = {f["key"]: f.get("value") for f in prepared["preview"].get("fields", [])}
    out = {"sentence": prepared["preview"].get("sentence"),
           "questions": fields.get("count"),
           "how_the_file_is_read": fields.get("mappings")}
    if "images" in fields:
        out["images"] = fields["images"]
    return out


def register_session_import(mcp: FastMCP, ctx: ServerContext,
                            batches: _SessionBatches) -> None:
    from mcp_tools.import_format import SESSION_FORMAT_READ
    notes = notes_for(ctx)

    @proposing_tool(mcp)
    def propose_session_import(context: Context, exam_context_id: int,
                               file_json: Any,
                               field_mappings: Optional[List[Dict[str, Any]]] = None,
                               question_source_id: Optional[int] = None,
                               session_name: Optional[str] = None,
                               date_encountered: Optional[str] = None,
                               session_kind: Optional[str] = None,
                               session_duration_minutes: Optional[int] = None,
                               rationale: Optional[str] = None) -> str:
        """Import a session file: a question bank's block of missed
        questions, as ONE change the student can undo whole. Read
        get_session_import_format first. file_json is the file
        ({"questions": [...], optional "session_name" and "date_scraped"})
        as an object or as JSON text. WIMI makes one new review session
        on exam_context_id with one entry per question, through the same
        importer as Session Setup's Import Session; every entry is a
        question the student got wrong, with no subject and no error type,
        so each is a draft. It is refused until this conversation has read
        get_session_import_format, and refused for a file this conversation
        has already imported while that import still stands. field_mappings is a list of {"source": question
        field, "target": entry field, "merge_order"}; leave it out when the
        questions already use the entry field names (question_id,
        user_answer, correct_answer, explanation, reflection, notes,
        perceived_difficulty, time_spent_seconds). An explanation or
        reflection must be the student's own words, copied exactly. A
        question_source_id must be a bank listed on the exam. session_name
        and date_encountered (YYYY-MM-DD) default to the file's session_name
        and the date part of its date_scraped. At most 200 questions; images
        are not carried. It gets a batch of its own, so it is undone on its
        own."""
        import json as _json
        from database.proposal_ops_session_import import OP_NAME
        from database.session_import import (
            apply_field_mappings, flatten_question_fields, identity_mappings,
        )
        mcp_session = _session(context)
        if not notes.get(mcp_session, SESSION_FORMAT_READ):
            return _error(READ_FIRST_CODE, SESSION_FORMAT_UNREAD_MESSAGE)
        data = file_json
        if isinstance(data, str):
            try:
                data = _json.loads(data)
            except ValueError as exc:
                return _error("proposal_refused",
                              f"Nothing was proposed. The file is not JSON: {exc}")
        if not isinstance(data, dict):
            return _error("proposal_refused",
                          "Nothing was proposed. The file is one JSON object with a "
                          "questions list.")
        questions = data.get("questions")
        if session_name is None and isinstance(data.get("session_name"), str):
            session_name = data["session_name"]
        if date_encountered is None and isinstance(data.get("date_scraped"), str):
            date_encountered = data["date_scraped"].split("T")[0]
        db_key = served_key(ctx)
        same_file = (None if db_key is None
                     else _session_import_key(db_key, exam_context_id, questions))
        if same_file is not None:
            earlier = notes.get(mcp_session, same_file)
            row = _still_in_force(ctx, earlier) if earlier is not None else None
            if row is not None:
                return _error(SAME_FILE_CODE, SAME_FILE_MESSAGE.format(
                    proposal_id=row["id"], batch_id=row["batch_id"],
                    where=SAME_FILE_WHERE[row["status"]]),
                    proposal_id=row["id"], batch_id=row["batch_id"])
        mappings = field_mappings or identity_mappings()
        if isinstance(questions, list) and isinstance(mappings, list) and all(
                isinstance(m, dict) for m in mappings):
            mapped = [apply_field_mappings(flatten_question_fields(q), mappings)
                      for q in questions if isinstance(q, dict)]
            words, refusal = check_session_import_words(ctx, mapped)
            if refusal:
                return _error("not_the_students_words", refusal)
        else:
            words = WORDS_UNVERIFIED  # the operation's validation refuses the shape
        payload = _clean({
            "exam_context_id": exam_context_id,
            "question_source_id": question_source_id,
            "session_name": session_name,
            "date_encountered": date_encountered,
            "session_kind": session_kind,
            "session_duration_minutes": session_duration_minutes,
            "questions": questions,
            "field_mappings": field_mappings,
            "words": words,
        })
        title = f"Session import: {session_name}" if session_name else "Session import"
        reply = propose(ctx, OP_NAME, payload, rationale=rationale,
                        session=_session(context), batches=batches,
                        new_batch_title=title[:120], summarise=_session_import_summary)
        try:
            body = _json.loads(reply)
        except ValueError:
            return reply
        if same_file is not None and body.get("status") in SAME_FILE_WHERE:
            notes.note(mcp_session, same_file, body.get("proposal_id"))
        if body.get("status") == "pending":
            body["next"] = (
                "Nothing has changed yet. The student checks every question in "
                "WIMI's Assistant changes page and accepts or rejects the "
                "import; get_proposal_status(batch_id) says which. After it is "
                "accepted, each entry is a draft for the student to finish.")
            return dump(body)
        if body.get("status") == "applied":
            body["next"] = (
                "Done: WIMI made the session and its entries, and marks them for "
                "the student, who can undo the import whole. Each entry is a "
                "draft for them to finish. Never import the same file again.")
            return dump(body)
        return reply
