"""Entries and notes (#984 Wave 2).

``list_entries`` takes the entry browser's filters
(``get_entries_paginated``), which retrieves by #13's finding rule: a
subject filter includes secondary tags. Notes are read strictly by their
own subject tags (#465), and a note on no entry is a free note (#848).
"""
from __future__ import annotations

from typing import List, Optional

from mcp_tools._common import BadArgument, NotFound, call, opt_date
from mcp_tools._paging import (
    MAX_REPLY_BYTES, clamp, cut_all_text, cut_text, envelope, page_of,
    reply_bytes,
)

ENTRY_SORTS = ("date_desc", "date_asc", "difficulty_desc", "difficulty_asc",
               "time_desc", "time_asc")


def entry_item(e) -> dict:
    return {
        "id": e.id,
        "question_id": e.question_id,
        "user_answer": e.user_answer,
        "correct_answer": e.correct_answer,
        "difficulty": e.perceived_difficulty,
        "is_draft": e.is_draft,
        # #831: answered correctly. Every entry before m048 is a mistake.
        "is_correct": e.is_correct,
        "subjects": [s.name for s in (e.primary_subjects or [])],
        "tags": [t.tag_name for t in (e.tags or [])],
    }


def note_item(n) -> dict:
    return cut_text({
        "id": n.id,
        "entry_id": n.question_entry_id,
        "content_html": n.content_html,
        "linked_subject_ids": n.linked_subject_ids,
        "attachment_count": getattr(n, "attachment_count", None),
        "sort_order": n.sort_order,
        "updated_at": n.updated_at,
    }, "content_html")


def page_entries(db, limit, offset, **filters):
    """One envelope page of entries through ``get_entries_paginated``,
    which pages by page number: read the one or two pages that cover
    ``[offset, offset + limit)`` and slice."""
    limit, offset = clamp(limit, offset)
    first = offset // limit + 1
    rows, total = db.get_entries_paginated(page=first, per_page=limit, **filters)
    skip = offset - (first - 1) * limit
    rows = list(rows)[skip:]
    if skip and len(rows) < limit and offset + len(rows) < total:
        more, total = db.get_entries_paginated(
            page=first + 1, per_page=limit, **filters)
        rows += list(more)[:limit - len(rows)]
    return envelope([entry_item(e) for e in rows], total, offset, limit)


def fit_entry_detail(result: dict) -> dict:
    """Keep one entry's detail under the reply cap (Wave 0 design item 7).

    Text is already cut field by field, but an entry's notes and media are
    lists with no bound. Drop notes from the end, then media, until the
    reply fits; say how many were shown and where the rest are
    (``omitted``), so a cut list never reads as the whole list.
    """
    entry = result.get("entry") or {}
    totals = {key: len(entry.get(key) or [])
              for key in ("notes_list", "media")}
    for key, see in (("notes_list", "get_entry_notes"), ("media", None)):
        items = entry.get(key) or []
        while items and reply_bytes(result) > MAX_REPLY_BYTES:
            items.pop()
            omitted = entry.setdefault("omitted", {})
            omitted[key] = {"shown": len(items), "total": totals[key]}
            if see:
                omitted[key]["see"] = see
    return result


def register(mcp, ctx) -> None:
    @mcp.tool()
    def list_entries(exam_context_id: Optional[int] = None,
                     session_id: Optional[int] = None,
                     subject_ids: Optional[List[int]] = None,
                     include_child_subjects: bool = False,
                     tag_ids: Optional[List[int]] = None,
                     untagged: bool = False,
                     date_from: Optional[str] = None,
                     date_to: Optional[str] = None,
                     is_draft: Optional[bool] = None,
                     session_kind: str = "all",
                     difficulty_levels: Optional[List[int]] = None,
                     search_query: Optional[str] = None,
                     sort_by: str = "date_desc",
                     limit: Optional[int] = None,
                     offset: Optional[int] = None) -> str:
        """List question entries with the entry browser's filters.

        subject_ids finds entries tagged with those subjects, secondary tags
        included (include_child_subjects adds their descendants); tag_ids
        are error-type ids (untagged: entries with none); dates are
        YYYY-MM-DD on the session's local date; difficulty_levels are 1-5;
        search_query matches the reflection, explanation and notes, and the
        captions of the entry's images. sort_by
        is one of date_desc, date_asc, difficulty_desc, difficulty_asc,
        time_desc, time_asc. session_kind is all, practice, practice_exam or
        unspecified (the entry's session records no kind)."""
        def read(db):
            if sort_by not in ENTRY_SORTS:
                raise BadArgument(f"sort_by must be one of {', '.join(ENTRY_SORTS)}")
            if session_kind not in ("all", "practice", "practice_exam", "unspecified"):
                raise BadArgument("session_kind must be one of all, practice, "
                                  "practice_exam, unspecified")
            return page_entries(
                db, limit, offset,
                exam_context_id=exam_context_id, session_id=session_id,
                subject_ids=subject_ids or None,
                include_child_subjects=include_child_subjects,
                tag_ids=tag_ids or None, untagged=untagged,
                date_from=opt_date(date_from, "date_from"),
                date_to=opt_date(date_to, "date_to"),
                is_draft=is_draft,
                session_kind=session_kind,
                difficulty_levels=difficulty_levels or None,
                search_query=search_query or None, sort_by=sort_by)
        return call(ctx, read)

    @mcp.tool()
    def search_entries(query: str, exam_context_id: Optional[int] = None,
                       limit: Optional[int] = None,
                       offset: Optional[int] = None) -> str:
        """Search entries' text: reflection, explanation, notes, answers,
        question id, the names of their subjects, and the captions of the
        images on them."""
        def read(db):
            if not query or not query.strip():
                raise BadArgument("query must not be empty")
            return page_of([entry_item(e) for e in db.search_entries_fulltext(
                query, exam_context_id=exam_context_id, limit=100_000)],
                limit, offset)
        return call(ctx, read)

    @mcp.tool()
    def get_entry_detail(entry_id: int) -> str:
        """Full detail for one entry. Text over 2,000 characters is cut, with
        its length in full_length; media is listed by metadata only,
        including each image's caption (null when it has none; one caption
        per image, shared by every entry it is on -- change one with
        propose_image_caption). When the
        notes or media would take the reply over the size cap, the rest are
        left out and entry.omitted says how many (page notes with
        get_entry_notes)."""
        def read(db):
            result = db.get_entry_with_context(entry_id)
            if result is None:
                raise NotFound(f"Entry {entry_id} not found")
            return fit_entry_detail(cut_all_text(result))
        return call(ctx, read)

    @mcp.tool()
    def get_entry_notes(entry_id: int, limit: Optional[int] = None,
                        offset: Optional[int] = None) -> str:
        """The notes attached to one entry."""
        return call(ctx, lambda db: page_of(
            [note_item(n) for n in db.get_entry_notes_list(entry_id)],
            limit, offset))

    @mcp.tool()
    def list_free_notes(limit: Optional[int] = None,
                        offset: Optional[int] = None) -> str:
        """Notes on no entry (written in Quick note), newest first."""
        return call(ctx, lambda db: page_of(
            [note_item(n) for n in db.list_free_notes(limit=100_000)],
            limit, offset))

    @mcp.tool()
    def get_notes_by_subjects(subject_ids: List[int],
                              limit: Optional[int] = None,
                              offset: Optional[int] = None) -> str:
        """Notes the student tagged with any of these subjects, on an entry
        or on none. Strict: a note on an entry tagged with the subject but
        not itself tagged with it is not included, and notes are not
        inherited from child subjects."""
        def read(db):
            if not subject_ids:
                raise BadArgument("subject_ids must name at least one subject")
            return page_of([note_item(n) for n in db.get_notes_by_subjects(
                list(subject_ids), limit=100_000)], limit, offset)
        return call(ctx, read)
