"""WIMI Question entry database operations."""

import json
import logging
from typing import Optional, List, Dict, Any, Tuple
from datetime import datetime, date
from ..base_db import DatabaseIntegrityError
from ..exceptions import ValidationError
from ..models import SubjectNode, Tag
from app_logging import ErrorCategory

#: Entries whose images carry a caption matching one LIKE parameter (#1031
#: decision 4). ACTIVE attachments only: an image is shared (decision 1), and
#: a caption match must return the entries the student would see it on, not
#: an entry it was removed from. Search is a finding surface (#13), so this
#: counts nothing.
CAPTION_MATCH_SQL = """
    SELECT emm.question_entry_id
    FROM entry_media_mapping emm
    JOIN entry_media em ON em.id = emm.media_id
    WHERE emm.is_active = 1 AND em.caption LIKE ?
"""

logger = logging.getLogger('wimi.graph')


#: The order an assistant's entries are worked through in (#1117 Wave 3):
#: the order it made them, session by session. The entry browser's
#: *From the assistant, to review* filter and its "Start with the first"
#: both use it, so the first one offered is the first one listed.
REVIEW_ORDER_SQL = ("rs.date_encountered ASC, qe.review_session_id ASC,"
                    " qe.entry_order ASC, qe.id ASC")


class EntriesMixin:
    """Mixin for question entry CRUD and query operations."""

    VALID_MISTAKE_CATEGORIES = {
        'knowledge_gap', 'misread_question', 'silly_mistake', 'time_pressure',
        'misunderstanding', 'memory_failure', 'calculation_error', 'wrong_approach',
        'incomplete_solution', 'anxiety_related', 'second_guessing',
        'elimination_error', 'careless_mistake', 'focus_problem',
        'fatigue_related', 'poor_prioritization', 'wrong_guess_strategy',
        'test_strategy_error'
    }

    VALID_ASSIGNMENT_TYPES = {'primary', 'secondary'}

    @staticmethod
    def _counts_toward_completion(is_draft: bool, is_correct: bool) -> bool:
        """THE one rule for whether an entry counts toward a session's
        ``entries_completed`` (#831): a finished mistake. A correct entry is
        never a draft, so without the second half every one would count as a
        finished mistake and complete a session early."""
        return not is_draft and not is_correct

    @staticmethod
    def _coerce_is_correct(value: Any) -> bool:
        """``is_correct`` as a bool; refuses anything but a bool or 0/1."""
        if isinstance(value, bool):
            return value
        if isinstance(value, int) and value in (0, 1):
            return bool(value)
        raise ValidationError(
            f"Whether an entry was answered correctly is true or false, not {value!r}")

    def _refuse_correct_in_typed_session(self, session, is_correct: bool) -> None:
        """Older (``typed``) sessions stay mistake-only (#831, owner
        2026-11-17): their totals are what the student typed, and a correct
        entry in one would disagree with them. Refused with a sentence."""
        if is_correct and session.totals_source != 'logged':
            raise ValidationError(
                "This session records only the questions you got wrong, so an "
                "entry answered correctly cannot be added to it; start a new "
                "session to log every question")

    def create_question_entry(
        self,
        review_session_id: int,
        user_answer: str,
        correct_answer: str,
        question_id: Optional[str] = None,
        perceived_difficulty: Optional[int] = None,
        time_spent_seconds: Optional[int] = None,
        reflection: Optional[str] = None,
        explanation: Optional[str] = None,
        notes: Optional[str] = None,
        reflection_json: Optional[str] = None,
        explanation_json: Optional[str] = None,
        notes_json: Optional[str] = None,
        primary_subject_ids: Optional[List[int]] = None,
        secondary_subject_ids: Optional[List[int]] = None,
        tag_ids: Optional[List[int]] = None,
        is_correct: bool = False,
        assistant_review: bool = False,
    ) -> 'QuestionEntry':
        """
        Create a new question entry.

        ``is_correct`` (#831) records a question answered correctly. Such an
        entry is never a draft once it has a primary subject, does not count
        toward the session's finished mistakes, and is refused in an older
        (``typed``) session, which stays mistake-only.

        ``assistant_review`` (#1117, m057) is set by the assistant's
        operations only: the entry is a draft, whatever it contains, until
        the student goes through it (:meth:`finish_assistant_review`).

        Args:
            review_session_id: ID of the review session
            user_answer: The user's answer
            correct_answer: The correct answer
            question_id: Optional question reference ID
            perceived_difficulty: Optional difficulty rating (1-5)
            time_spent_seconds: Optional time spent in seconds
            reflection: Optional metacognitive reflection (HTML/plain text)
            explanation: Optional explanation of correct answer (HTML/plain text)
            notes: Optional additional notes (HTML/plain text)
            reflection_json: Optional Quill Delta JSON for reflection
            explanation_json: Optional Quill Delta JSON for explanation
            notes_json: Optional Quill Delta JSON for notes
            primary_subject_ids: List of primary subject node IDs
            secondary_subject_ids: List of secondary subject node IDs
            tag_ids: List of tag IDs

        Returns:
            QuestionEntry object
        """
        from ..models import QuestionEntry
        from ..exceptions import QuestionEntryError, ReviewSessionNotFoundError

        self._ensure_phase4_schema()

        # Validate session exists
        session = self.get_review_session(review_session_id)
        if not session:
            raise ReviewSessionNotFoundError(f"Review session {review_session_id} not found")

        # Validate difficulty
        if perceived_difficulty is not None and not (1 <= perceived_difficulty <= 5):
            raise ValidationError("Perceived difficulty must be between 1 and 5")

        is_correct = self._coerce_is_correct(is_correct)
        self._refuse_correct_in_typed_session(session, is_correct)

        # Determine entry order
        row = self.fetchone("""
            SELECT COALESCE(MAX(entry_order), 0) + 1 as next_order
            FROM question_entries WHERE review_session_id = ?
        """, (review_session_id,))
        entry_order = row['next_order']

        # Determine if this is a draft: the same definition the update path
        # uses (#462), not a subset of it.
        from ..models import missing_required_fields
        missing_fields = missing_required_fields(
            user_answer, correct_answer, reflection, explanation,
            has_primary_subject=bool(primary_subject_ids),
            is_correct=is_correct)
        from ..models import entry_is_draft
        is_draft = entry_is_draft(missing_fields, assistant_review)

        try:
            with self.transaction():
                # is_correct is named only when true, so a mistake is the
                # column's default (m048) and a pre-m048 build in a migration
                # test can still create entries.
                correct_col = ", is_correct" if is_correct else ""
                correct_mark = ", 1" if is_correct else ""
                # The same for assistant_review (m057).
                if assistant_review:
                    correct_col += ", assistant_review"
                    correct_mark += ", 1"
                cursor = self.execute(f"""
                    INSERT INTO question_entries (
                        review_session_id, entry_order, question_id,
                        user_answer, correct_answer, perceived_difficulty,
                        time_spent_seconds, reflection, explanation, notes,
                        reflection_json, explanation_json, notes_json,
                        is_draft, draft_missing_fields, completed_at{correct_col}
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?{correct_mark})
                """, (
                    review_session_id, entry_order, question_id,
                    user_answer, correct_answer, perceived_difficulty,
                    time_spent_seconds, reflection, explanation, notes,
                    reflection_json, explanation_json, notes_json,
                    is_draft, json.dumps(missing_fields) if missing_fields else None,
                    None if is_draft else datetime.now().isoformat()
                ))

                entry_id = cursor.lastrowid

                # The DB unique index on (question_entry_id, subject_node_id)
                # is mapping_type-agnostic — the same subject cannot be both
                # primary and secondary on the same entry. Dedup defensively:
                # if a subject appears in both lists, keep it in primary and
                # drop the secondary copy so the save doesn't fail with an
                # IntegrityError. Also dedup within each list.
                primary_unique = list(dict.fromkeys(primary_subject_ids or []))
                secondary_unique = [
                    sid for sid in dict.fromkeys(secondary_subject_ids or [])
                    if sid not in primary_unique
                ]

                # Add subject mappings
                for subject_id in primary_unique:
                    self.execute("""
                        INSERT INTO entry_subject_mappings (question_entry_id, subject_node_id, mapping_type)
                        VALUES (?, ?, 'primary')
                    """, (entry_id, subject_id))

                for subject_id in secondary_unique:
                    self.execute("""
                        INSERT INTO entry_subject_mappings (question_entry_id, subject_node_id, mapping_type)
                        VALUES (?, ?, 'secondary')
                    """, (entry_id, subject_id))

                # Add tags
                if tag_ids:
                    for tag_id in tag_ids:
                        self.execute("""
                            INSERT INTO entry_tags (question_entry_id, tag_id)
                            VALUES (?, ?)
                        """, (entry_id, tag_id))

                # A finished mistake counts toward the session (#831).
                if self._counts_toward_completion(is_draft, is_correct):
                    self.increment_session_entries_completed(review_session_id)

                if self.error_logger:
                    self.error_logger.debug(
                        f"Created question entry (ID: {entry_id}, draft: {is_draft})",
                        category=ErrorCategory.DATABASE
                    )

            return self.get_question_entry(entry_id)

        except DatabaseIntegrityError as e:
            raise QuestionEntryError(f"Failed to create question entry: {e}") from e

    def get_question_entry(self, entry_id: int) -> Optional['QuestionEntry']:
        """Get question entry by ID"""
        from ..models import QuestionEntry

        row = self.fetchone(
            "SELECT * FROM question_entries WHERE id = ?",
            (entry_id,)
        )

        if not row:
            return None

        entry = QuestionEntry.from_db_row(row)

        # Load related data
        entry.primary_subjects = self._get_entry_subjects(entry_id, 'primary')
        entry.secondary_subjects = self._get_entry_subjects(entry_id, 'secondary')
        entry.tags = self._get_entry_tags(entry_id)
        entry.media = self._get_entry_media(entry_id)
        entry.notes_list = self._get_entry_notes(entry_id)

        return entry

    def get_session_entries(
        self,
        session_id: int,
        include_drafts: bool = True
    ) -> List['QuestionEntry']:
        """
        Get all entries for a review session.

        Args:
            session_id: ID of the review session
            include_drafts: Include draft entries

        Returns:
            List of QuestionEntry objects, ordered by entry_order
        """
        from ..models import QuestionEntry

        query = """
            SELECT * FROM question_entries
            WHERE review_session_id = ?
        """
        params = [session_id]

        if not include_drafts:
            query += " AND is_draft = FALSE"

        query += " ORDER BY entry_order"

        rows = self.fetchall(query, tuple(params))
        entries = []

        for row in rows:
            entry = QuestionEntry.from_db_row(row)
            entry.primary_subjects = self._get_entry_subjects(entry.id, 'primary')
            entry.secondary_subjects = self._get_entry_subjects(entry.id, 'secondary')
            entry.tags = self._get_entry_tags(entry.id)
            entry.media = self._get_entry_media(entry.id)
            entry.notes_list = self._get_entry_notes(entry.id)
            entries.append(entry)

        return entries

    def update_question_entry(
        self,
        entry_id: int,
        primary_subject_ids: Optional[List[int]] = None,
        secondary_subject_ids: Optional[List[int]] = None,
        tag_ids: Optional[List[int]] = None,
        **kwargs
    ) -> 'QuestionEntry':
        """
        Update a question entry.

        Args:
            entry_id: ID of the entry to update
            primary_subject_ids: New list of primary subject IDs (replaces existing)
            secondary_subject_ids: New list of secondary subject IDs (replaces existing)
            tag_ids: New list of tag IDs (replaces existing)
            **kwargs: Other fields to update

        Returns:
            Updated QuestionEntry object
        """
        from ..exceptions import QuestionEntryNotFoundError

        # Get existing entry
        entry = self.get_question_entry(entry_id)
        if not entry:
            raise QuestionEntryNotFoundError(f"Question entry {entry_id} not found")

        # Validate difficulty if provided
        if 'perceived_difficulty' in kwargs and kwargs['perceived_difficulty'] is not None:
            if not (1 <= kwargs['perceived_difficulty'] <= 5):
                raise ValidationError("Perceived difficulty must be between 1 and 5")

        if 'is_correct' in kwargs:
            kwargs['is_correct'] = self._coerce_is_correct(kwargs['is_correct'])
            if kwargs['is_correct'] and not entry.is_correct:
                self._refuse_correct_in_typed_session(
                    self.get_review_session(entry.review_session_id), True)

        updates = []
        params = []

        allowed_fields = {
            'question_id', 'user_answer', 'correct_answer', 'perceived_difficulty',
            'time_spent_seconds', 'reflection', 'explanation', 'notes',
            'reflection_json', 'explanation_json', 'notes_json', 'is_correct',
        }

        for field, value in kwargs.items():
            if field in allowed_fields:
                updates.append(f"{field} = ?")
                params.append(value)

        with self.transaction():
            # Update main entry fields
            if updates:
                params.append(entry_id)
                self.execute(f"""
                    UPDATE question_entries
                    SET {', '.join(updates)}
                    WHERE id = ?
                """, tuple(params))

            # Defensive cross-list dedup — see create_question_entry above
            # for the rationale (UNIQUE on (entry, subject) is
            # mapping_type-agnostic). Compute the canonical id sets up
            # front, then DELETE/INSERT each side as before.
            if primary_subject_ids is not None or secondary_subject_ids is not None:
                primary_unique = (
                    list(dict.fromkeys(primary_subject_ids))
                    if primary_subject_ids is not None
                    else None
                )
                secondary_unique = (
                    [
                        sid for sid in dict.fromkeys(secondary_subject_ids)
                        if primary_unique is None or sid not in primary_unique
                    ]
                    if secondary_subject_ids is not None
                    else None
                )

                # Subject mappings are replaced wholesale, but
                # primary_parent_id must survive that replacement.
                #
                # It is written by a SEPARATE call
                # (setPrimaryParentForEntry) and records which parent a
                # multi-parent subject was tagged under -- the thing the
                # entry form's Tag context pill exists to capture. A
                # delete-and-reinsert that omits the column silently
                # discards it on every save after the first, and the
                # caller has no way to notice: the mapping row is still
                # there, just with its context reset to NULL.
                #
                # So carry the existing value forward per subject. A
                # newly-added subject has no prior row and correctly
                # starts NULL.
                def _replace_mappings(mapping_type, subject_ids):
                    existing = {
                        row['subject_node_id']: row['primary_parent_id']
                        for row in self.fetchall(
                            "SELECT subject_node_id, primary_parent_id "
                            "FROM entry_subject_mappings "
                            "WHERE question_entry_id = ? AND mapping_type = ?",
                            (entry_id, mapping_type)
                        )
                    }
                    self.execute(
                        "DELETE FROM entry_subject_mappings "
                        "WHERE question_entry_id = ? AND mapping_type = ?",
                        (entry_id, mapping_type)
                    )
                    for subject_id in subject_ids:
                        self.execute("""
                            INSERT INTO entry_subject_mappings
                                (question_entry_id, subject_node_id,
                                 mapping_type, primary_parent_id)
                            VALUES (?, ?, ?, ?)
                        """, (entry_id, subject_id, mapping_type,
                              existing.get(subject_id)))

                if primary_unique is not None:
                    _replace_mappings('primary', primary_unique)

                if secondary_unique is not None:
                    _replace_mappings('secondary', secondary_unique)

            # Update tags if provided
            if tag_ids is not None:
                self.execute(
                    "DELETE FROM entry_tags WHERE question_entry_id = ?",
                    (entry_id,)
                )
                for tag_id in tag_ids:
                    self.execute("""
                        INSERT INTO entry_tags (question_entry_id, tag_id)
                        VALUES (?, ?)
                    """, (entry_id, tag_id))

            self._rederive_draft_status(entry)

        return self.get_question_entry(entry_id)

    def _rederive_draft_status(self, entry: 'QuestionEntry') -> None:
        """Derive ``is_draft`` again for ``entry`` (its state BEFORE the
        write) from the row as it is now, and keep the session's count and
        status in step. Call inside a transaction. The one definition
        (#462, ``entry_is_draft``) knows a correct entry needs only a
        subject (#831) and an assistant's entry waits for the student
        (#1117)."""
        from ..models import entry_is_draft, missing_required_fields
        entry_id = entry.id
        updated_entry = self.get_question_entry(entry_id)
        was_draft = entry.is_draft
        missing_fields = missing_required_fields(
            updated_entry.user_answer, updated_entry.correct_answer,
            updated_entry.reflection, updated_entry.explanation,
            has_primary_subject=bool(updated_entry.primary_subjects),
            is_correct=updated_entry.is_correct)
        is_now_draft = entry_is_draft(missing_fields, updated_entry.assistant_review)

        self.execute("""
            UPDATE question_entries
            SET is_draft = ?, draft_missing_fields = ?, completed_at = ?
            WHERE id = ?
        """, (
            is_now_draft,
            json.dumps(missing_fields) if missing_fields else None,
            None if is_now_draft else (entry.completed_at or datetime.now()).isoformat(),
            entry_id
        ))

        # Update session entries_completed if whether the entry counts
        # changed, in both directions (#462): an entry that stops being a
        # finished mistake comes back off the count, as
        # delete_question_entry already does. The rule is #831's.
        was_counted = self._counts_toward_completion(was_draft, entry.is_correct)
        now_counted = self._counts_toward_completion(
            is_now_draft, updated_entry.is_correct)
        if now_counted and not was_counted:
            self.increment_session_entries_completed(entry.review_session_id)
        elif was_counted and not now_counted:
            self.execute("""
                UPDATE review_sessions
                SET entries_completed = MAX(0, entries_completed - 1)
                WHERE id = ?
            """, (entry.review_session_id,))
        if not was_draft and is_now_draft:
            # A session is completed only while every entry in it is
            # finished (#714): one that now has a draft is back in
            # progress, so its card offers Continue to that draft.
            self.execute("""
                UPDATE review_sessions
                SET session_status = 'in_progress', completed_at = NULL
                WHERE id = ? AND session_status = 'completed'
            """, (entry.review_session_id,))

    def finish_assistant_review(self, entry_id: int) -> 'QuestionEntry':
        """The student has gone through an entry an assistant made (#1117,
        owner's decision 4): clear ``assistant_review`` and derive
        ``is_draft`` again, so the entry is a draft now only if it is
        missing something. The entry form's own Save calls this (Wave 3);
        an autosave does not. A no-op on an entry that is not waiting.

        The first such Save of an entry from a block of results also writes
        what that block would remember for its bank (owner 2026-11-25,
        "Once I Save one"; ``write_block_memory_on_save``), in the same
        transaction."""
        from ..exceptions import QuestionEntryNotFoundError
        entry = self.get_question_entry(entry_id)
        if not entry:
            raise QuestionEntryNotFoundError(f"Question entry {entry_id} not found")
        if not entry.assistant_review:
            return entry
        with self.transaction():
            self.execute(
                "UPDATE question_entries SET assistant_review = 0 WHERE id = ?",
                (entry_id,))
            self._rederive_draft_status(entry)
            self.write_block_memory_on_save(entry_id, entry.review_session_id)
        return self.get_question_entry(entry_id)

    def count_assistant_review_entries(
            self, exam_context_id: Optional[int] = None) -> Dict[str, Any]:
        """How many entries an assistant made that the student has not yet
        gone through (#1117 Wave 3), on one exam or on all of them, and the
        first of them in :data:`REVIEW_ORDER_SQL`:
        ``{'count': N, 'first': {'entry_id', 'review_session_id'} | None}``."""
        where = "rs.user_id = ? AND qe.assistant_review = 1"
        params: List[Any] = [self.user_id]
        if exam_context_id is not None:
            where += " AND rs.exam_context_id = ?"
            params.append(int(exam_context_id))
        row = self.fetchone(
            f"SELECT COUNT(*) AS n FROM question_entries qe JOIN review_sessions rs"
            f" ON rs.id = qe.review_session_id WHERE {where}", tuple(params))
        first = self.fetchone(
            f"SELECT qe.id, qe.review_session_id FROM question_entries qe"
            f" JOIN review_sessions rs ON rs.id = qe.review_session_id"
            f" WHERE {where} ORDER BY {REVIEW_ORDER_SQL} LIMIT 1", tuple(params))
        return {'count': int(row['n']) if row else 0,
                'first': ({'entry_id': first['id'],
                           'review_session_id': first['review_session_id']}
                          if first else None)}

    def set_entry_primary_parent(
        self,
        entry_id: int,
        subject_node_id: int,
        primary_parent_id: Optional[int],
    ) -> int:
        """Set (or clear, with ``None``) which parent an entry's subject is
        filed under (POLYHIERARCHY_MIGRATION §3.3 / §5.4).

        The entry form's Tag context pill writes this through
        ``setPrimaryParentForEntry``; an accepted entry proposal writes it
        for every multi-parent primary subject (Stage 9 polish: never NULL
        on a new entry). Returns the number of mapping rows changed.
        """
        with self.transaction():
            cursor = self.execute(
                "UPDATE entry_subject_mappings "
                "SET primary_parent_id = ? "
                "WHERE question_entry_id = ? AND subject_node_id = ?",
                (primary_parent_id, entry_id, subject_node_id),
            )
            return cursor.rowcount

    def delete_question_entry(self, entry_id: int) -> bool:
        """
        Delete a question entry and all related data.

        Args:
            entry_id: ID of the entry to delete

        Returns:
            True if deleted successfully
        """
        from ..exceptions import QuestionEntryNotFoundError

        entry = self.get_question_entry(entry_id)
        if not entry:
            raise QuestionEntryNotFoundError(f"Question entry {entry_id} not found")

        with self.transaction():
            # #848 decision 2, BEFORE the row goes: a note first written on
            # this entry is freed if another entry still holds it and deleted
            # if this was its only attachment. The column's own ON DELETE SET
            # NULL (m036) would leave the second kind as an unreachable orphan.
            self.release_notes_from_entries([entry_id])

            # Delete will cascade to mappings, tags, media via FK constraints
            self.execute("DELETE FROM question_entries WHERE id = ?", (entry_id,))

            # Decrement session entries_completed if it was a finished mistake
            if self._counts_toward_completion(entry.is_draft, entry.is_correct):
                self.execute("""
                    UPDATE review_sessions
                    SET entries_completed = MAX(0, entries_completed - 1)
                    WHERE id = ?
                """, (entry.review_session_id,))

        return True

    def search_subjects(
        self,
        exam_context_id: int,
        query: str,
        limit: int = 10
    ) -> List[Dict[str, Any]]:
        """
        Search subjects for autocomplete.

        Args:
            exam_context_id: ID of the exam context
            query: Search query
            limit: Maximum results

        Returns:
            List of matching subjects with full path
        """
        # Get exam context name
        exam_config = self.get_exam_context_config(exam_context_id)
        if not exam_config:
            return []

        exam_context = exam_config.exam_name

        # Search subjects (case-insensitive)
        rows = self.fetchall("""
            SELECT id, name, parent_id, level_type, exam_weight_low
            FROM subject_nodes
            WHERE exam_context = ? AND status = 'active' AND name LIKE ?
            ORDER BY level_type DESC, name
            LIMIT ?
        """, (exam_context, f"%{query}%", limit * 2))  # Get extra for path building

        results = []
        for row in rows:
            # Build full path.
            #
            # #301 filters archived ancestors out of this, and **no
            # omitted-ancestors key travels with it, deliberately**. This
            # feeds the entry form's subject search dropdown, where the path
            # is a disambiguator between same-named subjects in a transient,
            # keyboard-navigated option list -- each option is a clickable
            # element, so a `tabindex="0"` tooltip host inside one would put
            # a second tab stop between every result. The caveat belongs
            # where the path is presented as the subject's location (the
            # deep dive, the entry detail breadcrumb), not in a picker.
            path = self._build_subject_path(row['id'])
            results.append({
                'id': row['id'],
                'name': row['name'],
                'path': path,
                'level_type': row['level_type'],
                'weight': row['exam_weight_low']
            })
            if len(results) >= limit:
                break

        return results

    def count_subject_search_matches(self, exam_context_id: int,
                                     query: str) -> int:
        """How many subjects ``search_subjects`` would match with no limit.

        The same predicate as ``search_subjects``; the MCP server reports it
        as a page's ``total`` (#984 Wave 0).
        """
        exam_config = self.get_exam_context_config(exam_context_id)
        if not exam_config:
            return 0
        row = self.fetchone("""
            SELECT COUNT(*) AS n
            FROM subject_nodes
            WHERE exam_context = ? AND status = 'active' AND name LIKE ?
        """, (exam_config.exam_name, f"%{query}%"))
        return int(row['n']) if row else 0

    def get_entries_paginated(
        self,
        exam_context_id: Optional[int] = None,
        session_id: Optional[int] = None,
        subject_ids: Optional[List[int]] = None,
        include_child_subjects: bool = False,
        tag_ids: Optional[List[int]] = None,
        date_from: Optional[date] = None,
        date_to: Optional[date] = None,
        is_draft: Optional[bool] = None,
        search_query: Optional[str] = None,
        sort_by: str = 'date_desc',
        page: int = 1,
        per_page: int = 20,
        field_filters: Optional[Dict[str, str]] = None,
        subject_mode: str = 'or',
        difficulty_levels: Optional[List[int]] = None,
        time_min_seconds: Optional[float] = None,
        time_max_seconds: Optional[float] = None,
        missing_any: Optional[List[str]] = None,
        tag_mode: str = 'any',
        untagged: bool = False,
        counted_subject_id: Optional[int] = None,
        counted_parent_id: Optional[int] = None,
        session_kind: Optional[str] = None,
        is_correct: Optional[bool] = None,
        assistant_review: Optional[bool] = None,
    ) -> Tuple[List['QuestionEntry'], int]:
        """
        Get paginated entries with comprehensive filtering.

        Args:
            exam_context_id: Filter by exam context
            session_id: Filter by review session
            subject_ids: Filter by subject IDs (entries must have at least one)
            include_child_subjects: Include entries from child subjects
            tag_ids: Filter by tag IDs (entries must have at least one)
            date_from: Filter entries from this date
            date_to: Filter entries up to this date
            is_draft: Filter by draft status (None = all)
            search_query: Full-text search in reflection, explanation, notes
            sort_by: Sort order ('date_desc', 'date_asc', 'difficulty_desc', 'difficulty_asc', 'subject_asc')
            page: Page number (1-indexed)
            per_page: Items per page
            field_filters: Dict of field-specific filters, e.g. {'user_answer': 'ACE', 'subject': 'cardiology'}
            subject_mode: 'or' (entry matches any subject) or 'and' (entry matches all subjects)
            difficulty_levels: Rated one of these (integers 1-5). (#898)
            time_min_seconds: Time spent at least this (inclusive). Implies
                timed. A number: the card's median can end in .5. (#898)
            time_max_seconds: Time spent under this (exclusive). Implies
                timed. (#898)
            missing_any: Any of ``'difficulty'``, ``'time'``: the entry is
                missing at least one of those named. (#898)
            tag_mode: ``'any'`` (default, the old behaviour) matches an entry
                carrying one of ``tag_ids``; ``'all'`` one carrying every one.
            untagged: Only entries carrying no error type. Exclusive with
                ``tag_ids``. (#898)
            counted_subject_id: Only the entries the subject deep dive counts
                for this subject (primary-only, its subtree reading). (#898)
            counted_parent_id: The deep dive's parent context for
                ``counted_subject_id``.
            session_kind: The kind of the entry's session (#998):
                ``'practice'``, ``'practice_exam'``, ``'unspecified'``
                (sessions with no kind recorded), or ``None``/``'all'``.
            is_correct: The entry browser's Result filter (#831 Wave 2):
                ``False`` mistakes only, ``True`` correct answers only,
                ``None`` both. A finding view, so the default is both; the
                page sends its own remembered choice.
            assistant_review: ``True`` only the entries an assistant made
                that the student has not yet gone through (#1117 Wave 3,
                *From the assistant, to review*); ``False`` none of them;
                ``None`` both. With ``True`` the list is in the order the
                assistant made them -- session by session, oldest session
                first, then entry order -- whatever ``sort_by`` says, so a
                batch of 40 is worked through in the order it was logged.

        **The #898 filters land on exactly what the difficulty and time card
        counts.** *Rated* and *timed* are read here as
        ``analytics_advanced._dt_is_rated`` / ``_dt_is_timed`` read them in
        Python: rated is an integer 1-5 (``typeof = 'integer'``, so a REAL
        4.0 is not rated there and is not rated here), timed is a number
        above 0 (a stored 0 is not timed). *No error type* ignores group
        rows exactly as the card's ``tags_by_entry`` does. The counted
        subject reuses ``_deep_dive_counted_entries_sql`` rather than a copy,
        so it cannot drift from the card's deep-dive scope.
        ``tests/database/test_entry_browser_lands_on_the_card.py`` holds the
        browser's totals to the card's counts for every bucket.

        Raises:
            ValidationError: a malformed #898 filter (difficulty outside
                1-5, a non-numeric time, an unknown ``missing_any`` value or
                ``tag_mode``, ``untagged`` with ``tag_ids``, or a parent
                context without a counted subject).

        Returns:
            Tuple of (entries list, total count)
        """
        from ..models import QuestionEntry
        from ..exceptions import ValidationError

        self._ensure_phase4_schema()

        # ---- #898 arguments, validated before any SQL is built
        if tag_mode not in ('any', 'all'):
            raise ValidationError(
                f"tag_mode must be 'any' or 'all', not {tag_mode!r}")
        levels: List[int] = []
        for level in (difficulty_levels or []):
            if (isinstance(level, bool) or not isinstance(level, int)
                    or not 1 <= level <= 5):
                raise ValidationError(
                    f"difficulty_levels must be integers 1-5, not {level!r}")
            if level not in levels:
                levels.append(level)
        for name, bound in (('time_min_seconds', time_min_seconds),
                            ('time_max_seconds', time_max_seconds)):
            if bound is not None and (
                    isinstance(bound, bool)
                    or not isinstance(bound, (int, float))
                    or bound != bound):
                raise ValidationError(f"{name} must be a number, not {bound!r}")
        missing: List[str] = []
        for what in (missing_any or []):
            if what not in ('difficulty', 'time'):
                raise ValidationError(
                    f"missing_any takes 'difficulty' and 'time', not {what!r}")
            if what not in missing:
                missing.append(what)
        untagged = bool(untagged)
        if untagged and tag_ids:
            raise ValidationError(
                "No error type cannot be combined with picked error types")
        if counted_parent_id is not None and counted_subject_id is None:
            raise ValidationError("a parent context needs a counted subject")

        # Build WHERE conditions
        conditions = ["rs.user_id = ?"]
        params = [self.user_id]

        # Exam context filter
        if exam_context_id is not None:
            conditions.append("rs.exam_context_id = ?")
            params.append(exam_context_id)

        # Session filter
        if session_id is not None:
            conditions.append("qe.review_session_id = ?")
            params.append(session_id)

        # Session kind filter (#998). The one definition shared with the
        # analytics dashboard's filter, so Unspecified is IS NULL in both.
        kind_sql, kind_params = self.session_kind_condition(session_kind)
        if kind_sql:
            conditions.append(kind_sql)
            params.extend(kind_params)

        # Subject filter.
        #
        # This is a *finding* surface, so the scope rule is
        # _subject_filter_scope_sql, not the strict §5.4 predicate the
        # counting surfaces use: entries tagged the named subject directly
        # match whatever parent context they carry, and entries on its
        # descendants match only when their context routes through it.
        # See that helper's docstring, and the decision on Forgejo #13.
        #
        # The two id sets it takes are not interchangeable: the named
        # subjects drive the direct-tag clause, the descendant set drives
        # the rollup clause. The descendant set already includes the seed
        # node itself, so the equality case (primary_parent_id == the
        # filtered subject) is covered.
        #
        # No mapping_type filter, deliberately: an entry tagged
        # "also tested: DVT" is one the student looking for DVT wants.
        # Contrast get_subject_analytics, which totals mistakes and
        # filters to 'primary'.
        if subject_ids:
            if subject_mode == 'and' and len(subject_ids) > 1:
                # AND mode: entry must be tagged with at least one node from EACH subject's tree
                subject_conditions = []
                for sid in subject_ids:
                    sid_set = {sid}
                    if include_child_subjects:
                        sid_set.update(self._get_descendant_node_ids(sid))
                    scope_sql, scope_params = self._subject_filter_scope_sql(
                        {sid}, sid_set, alias='esm'
                    )
                    subject_conditions.append(f"""
                        qe.id IN (
                            SELECT DISTINCT esm.question_entry_id
                            FROM entry_subject_mappings esm
                            WHERE {scope_sql}
                        )
                    """)
                    params.extend(scope_params)
                conditions.append('(' + ' AND '.join(subject_conditions) + ')')
            else:
                # OR mode (default): entry matches any of the subjects
                all_subject_ids = set(subject_ids)
                if include_child_subjects:
                    for sid in subject_ids:
                        all_subject_ids.update(self._get_descendant_node_ids(sid))

                scope_sql, scope_params = self._subject_filter_scope_sql(
                    set(subject_ids), all_subject_ids, alias='esm'
                )
                conditions.append(f"""
                    qe.id IN (
                        SELECT DISTINCT esm.question_entry_id
                        FROM entry_subject_mappings esm
                        WHERE {scope_sql}
                    )
                """)
                params.extend(scope_params)

        # Tag filter. 'any' is the original behaviour; 'all' (#898) needs one
        # membership test per type, ANDed.
        if tag_ids and tag_mode == 'all':
            for tag_id in dict.fromkeys(tag_ids):
                conditions.append("""
                    qe.id IN (
                        SELECT question_entry_id FROM entry_tags
                        WHERE tag_id = ?
                    )
                """)
                params.append(tag_id)
        elif tag_ids:
            placeholders = ','.join(['?'] * len(tag_ids))
            conditions.append(f"""
                qe.id IN (
                    SELECT DISTINCT question_entry_id
                    FROM entry_tags
                    WHERE tag_id IN ({placeholders})
                )
            """)
            params.extend(tag_ids)

        # No error type (#898): carries no type. Group rows are not types,
        # and an entry_tags row naming no tags row is not one either, which
        # is how the card's tags_by_entry reads it (an inner JOIN on tags,
        # IFNULL(is_group, 0) = 0).
        if untagged:
            conditions.append("""
                NOT EXISTS (
                    SELECT 1 FROM entry_tags et
                    JOIN tags t ON t.id = et.tag_id
                    WHERE et.question_entry_id = qe.id
                      AND IFNULL(t.is_group, 0) = 0
                )
            """)

        # Difficulty and time (#898). RATED and TIMED mirror _dt_is_rated and
        # _dt_is_timed in analytics_advanced.py; see the docstring.
        rated_sql = ("(typeof(qe.perceived_difficulty) = 'integer' "
                     "AND qe.perceived_difficulty BETWEEN 1 AND 5)")
        timed_sql = ("(typeof(qe.time_spent_seconds) IN ('integer', 'real') "
                     "AND qe.time_spent_seconds > 0)")
        if levels:
            marks = ','.join('?' * len(levels))
            conditions.append(
                f"(typeof(qe.perceived_difficulty) = 'integer' "
                f"AND qe.perceived_difficulty IN ({marks}))")
            params.extend(levels)
        if time_min_seconds is not None or time_max_seconds is not None:
            conditions.append(timed_sql)
        if time_min_seconds is not None:
            conditions.append("qe.time_spent_seconds >= ?")
            params.append(time_min_seconds)
        if time_max_seconds is not None:
            conditions.append("qe.time_spent_seconds < ?")
            params.append(time_max_seconds)
        if missing:
            unmet = []
            if 'difficulty' in missing:
                unmet.append(f"NOT {rated_sql}")
            if 'time' in missing:
                unmet.append(f"NOT {timed_sql}")
            conditions.append('(' + ' OR '.join(unmet) + ')')

        # Counted under a subject (#898): the deep dive's own counting
        # population, from the one helper the card uses. Its SELECT returns
        # two columns, hence the outer SELECT id.
        if counted_subject_id is not None:
            counted_sql, counted_params = self._deep_dive_counted_entries_sql(
                counted_subject_id, counted_parent_id)
            conditions.append(
                f"qe.id IN (SELECT id FROM ({counted_sql}))")
            params.extend(counted_params)

        # Date filter
        if date_from:
            conditions.append("rs.date_encountered >= ?")
            params.append(date_from.isoformat())

        if date_to:
            conditions.append("rs.date_encountered <= ?")
            params.append(date_to.isoformat())

        # Draft filter
        if is_draft is not None:
            conditions.append("qe.is_draft = ?")
            params.append(is_draft)

        # Result filter (#831 Wave 2): right or wrong.
        if is_correct is not None:
            conditions.append("qe.is_correct = ?")
            params.append(1 if self._coerce_is_correct(is_correct) else 0)

        # From the assistant, to review (#1117 Wave 3, m057).
        if assistant_review is not None:
            conditions.append("qe.assistant_review = ?")
            params.append(1 if assistant_review else 0)

        # Search filter - searches in entry text fields AND associated subject names
        #
        # Deliberately no mapping_type filter (decided, not overlooked). This
        # is a free-text *search* over a browse surface: someone typing a
        # subject name is asking "which entries mention this", and an entry
        # where the subject was an "also tested" secondary tag is a legitimate
        # hit. Filtering to 'primary' here would silently hide entries whose
        # text the user can see matches. Contrast get_related_subjects, which
        # is a mistake count and does filter. Also no §5.4 predicate: this
        # branch names an exact subject by name with no descendant set, so it
        # does not aggregate and §5.4 is inapplicable.
        if search_query:
            search_term = f"%{search_query}%"
            conditions.append("""
                (qe.reflection LIKE ? OR qe.explanation LIKE ? OR qe.notes LIKE ?
                 OR qe.user_answer LIKE ? OR qe.correct_answer LIKE ?
                 OR qe.id IN (
                     SELECT esm.question_entry_id
                     FROM entry_subject_mappings esm
                     JOIN subject_nodes sn ON esm.subject_node_id = sn.id
                     WHERE sn.name LIKE ?
                 )
                 OR qe.id IN (""" + CAPTION_MATCH_SQL + """))
            """)
            params.extend([search_term] * 7)

        # Field-specific filters
        if field_filters:
            ALLOWED_DIRECT_FIELDS = {
                'user_answer': 'qe.user_answer',
                'correct_answer': 'qe.correct_answer',
                'reflection': 'qe.reflection',
                'explanation': 'qe.explanation',
            }
            for field_name, field_value in field_filters.items():
                if field_name in ALLOWED_DIRECT_FIELDS:
                    col = ALLOWED_DIRECT_FIELDS[field_name]
                    conditions.append(f"{col} LIKE ?")
                    params.append(f"%{field_value}%")
                elif field_name == 'subject':
                    # Same call as the free-text branch above: a name search
                    # on a browse surface, so no mapping_type filter and no
                    # §5.4 predicate (exact name match, no ancestor walk).
                    # The structured, hierarchy-aware subject filter is
                    # `subject_ids` + `include_child_subjects`, which does
                    # apply §5.4.
                    conditions.append("""
                        qe.id IN (
                            SELECT esm.question_entry_id
                            FROM entry_subject_mappings esm
                            JOIN subject_nodes sn ON esm.subject_node_id = sn.id
                            WHERE sn.name LIKE ?
                        )
                    """)
                    params.append(f"%{field_value}%")
                elif field_name == 'notes':
                    conditions.append("""
                        (qe.notes LIKE ? OR qe.id IN (
                            SELECT en.question_entry_id
                            FROM entry_notes en
                            WHERE en.content_html LIKE ?
                        ))
                    """)
                    params.append(f"%{field_value}%")
                    params.append(f"%{field_value}%")
                elif field_name == 'question_id':
                    conditions.append("qe.question_id LIKE ?")
                    params.append(f"{field_value}%")
                # Unknown field names are silently ignored

        where_clause = " AND ".join(conditions)

        # Sort order mapping
        sort_mapping = {
            'date_desc': 'rs.date_encountered DESC, qe.created_at DESC',
            'date_asc': 'rs.date_encountered ASC, qe.created_at ASC',
            'difficulty_desc': 'qe.perceived_difficulty DESC NULLS LAST, qe.created_at DESC',
            'difficulty_asc': 'qe.perceived_difficulty ASC NULLS LAST, qe.created_at DESC',
            # #898. A stored 0 is "no time" (it reads blank everywhere), so
            # it sorts with the NULLs rather than as the shortest time.
            'time_desc': ('CASE WHEN qe.time_spent_seconds > 0 THEN 0 ELSE 1 END, '
                          'qe.time_spent_seconds DESC, qe.created_at DESC'),
            'time_asc': ('CASE WHEN qe.time_spent_seconds > 0 THEN 0 ELSE 1 END, '
                         'qe.time_spent_seconds ASC, qe.created_at DESC'),
            'subject_asc': 'qe.created_at DESC'  # Will be improved with subject join
        }
        order_clause = sort_mapping.get(sort_by, sort_mapping['date_desc'])
        if assistant_review:
            order_clause = REVIEW_ORDER_SQL

        # Count total
        count_query = f"""
            SELECT COUNT(DISTINCT qe.id) as total
            FROM question_entries qe
            JOIN review_sessions rs ON qe.review_session_id = rs.id
            WHERE {where_clause}
        """
        count_row = self.fetchone(count_query, tuple(params))
        total = count_row['total'] if count_row else 0

        # Get paginated results
        offset = (page - 1) * per_page
        query = f"""
            SELECT DISTINCT qe.*
            FROM question_entries qe
            JOIN review_sessions rs ON qe.review_session_id = rs.id
            WHERE {where_clause}
            ORDER BY {order_clause}
            LIMIT ? OFFSET ?
        """
        params.extend([per_page, offset])

        rows = self.fetchall(query, tuple(params))
        entries = []

        for row in rows:
            entry = QuestionEntry.from_db_row(row)
            # Load related data
            entry.primary_subjects = self._get_entry_subjects(entry.id, 'primary')
            entry.secondary_subjects = self._get_entry_subjects(entry.id, 'secondary')
            entry.tags = self._get_entry_tags(entry.id)
            entry.media = self._get_entry_media(entry.id)
            entries.append(entry)

        return entries, total

    def get_entry_with_context(self, entry_id: int) -> Optional[Dict[str, Any]]:
        """
        Get a full entry with all context (session, exam, source info).

        Args:
            entry_id: Question entry ID

        Returns:
            Dictionary with entry and all context, or None if not found
        """
        from ..models import QuestionEntry

        row = self.fetchone(f"""
            SELECT qe.*,
                   rs.session_name, rs.date_encountered, {self.session_totals_select('rs')},
                   ec.id AS exam_context_id, ec.exam_name, ec.exam_description,
                   qs.source_name, qs.source_type
            FROM question_entries qe
            JOIN review_sessions rs ON qe.review_session_id = rs.id
            LEFT JOIN exam_contexts ec ON rs.exam_context_id = ec.id
            LEFT JOIN question_sources qs ON rs.question_source_id = qs.id
            WHERE qe.id = ?
        """, (entry_id,))

        if not row:
            return None

        entry = QuestionEntry.from_db_row(row)
        entry.primary_subjects = self._get_entry_subjects(entry_id, 'primary')
        entry.secondary_subjects = self._get_entry_subjects(entry_id, 'secondary')
        entry.tags = self._get_entry_tags(entry_id)
        entry.media = self._get_entry_media(entry_id)
        entry.notes_list = self._get_entry_notes(entry_id)

        # Build subject path from primary subject
        subject_path = ""
        if entry.primary_subjects:
            subject_path = self._build_subject_path(entry.primary_subjects[0].id)

        return {
            'entry': self._entry_to_dict(entry),
            'session': {
                'id': entry.review_session_id,
                'name': row['session_name'],
                'date': row['date_encountered'],
                'total_questions': row['counted_total_questions'],
                'total_incorrect': row['counted_total_incorrect']
            },
            'exam': {
                # The id the detail page scopes Related Topics, subject-name
                # resolution and its Back/per-subject links to. NULL only when
                # the session's exam context row is gone (the join is LEFT).
                'id': row['exam_context_id'],
                'name': row['exam_name'],
                'description': row['exam_description']
            },
            'source': {
                'name': row['source_name'],
                'type': row['source_type']
            } if row['source_name'] else None,
            'subject_path': subject_path
        }

    def get_related_subjects(
        self,
        subject_id: int,
        exam_context_id: int,
        limit: int = 4,
        include_correct: bool = False,
    ) -> List[Dict[str, Any]]:
        """
        Get related subjects for the 'Related Topics to Review' panel.

        Strategy:
        1. Get siblings (every parent's other children) - prioritized
        2. Get parents' siblings (aunts/uncles)
        3. Get children of the current node
        4. Prioritize subjects with more entries (mistakes)

        **This function does NOT aggregate up a hierarchy.** The count is a
        direct per-node count: each candidate is matched on
        ``esm.subject_node_id = sn.id`` with no descendant set and no
        ancestor walk, so ``POLYHIERARCHY_MIGRATION.md`` §5.4 (and
        :meth:`SharedHelpersMixin._primary_parent_scope_sql`) is
        definitionally inapplicable here — a disambiguated entry is still
        this subject's own mistake whichever branch it rolls into. Changing
        the tag context cannot change this function's output. Do not add
        the §5.4 predicate here; it would *remove* entries the student
        explicitly tagged on the node.

        What it did carry (all fixed):

        * **Legacy ``subject_nodes.parent_id``** in all three discovery
          steps, so a relative attached only through ``subject_edges`` was
          invisible. Discovery now walks ``subject_edges`` (the canonical
          source per CLAUDE.md), which also means a multi-parent subject
          contributes siblings from *every* parent rather than only the
          legacy one. Falls back to ``parent_id`` only when the node has no
          edges at all (legacy DBs predating m004, and tests that seed
          ``subject_nodes`` by raw INSERT).
        * **No ``mapping_type`` filter**, so "also tested" secondary tags
          were counted as mistakes. This is a *mistake count* used to rank
          what to review next, so it now filters to ``'primary'`` — the
          same choice Top Subjects, the subject sunburst and the dimension
          sunburst make. (Contrast the free-text search branches in this
          file, which deliberately stay unfiltered; see
          :meth:`get_entries_paginated`.)
        * **No session scoping at all** — ``exam_context_id`` was accepted,
          used once for an early-return config lookup, and never reached
          the query. Every other user's and every other exam's entries
          were counted. Now joined through ``review_sessions`` and scoped
          to both.
        * ``COUNT(esm.id)`` rather than
          ``COUNT(DISTINCT esm.question_entry_id)``. Kept as the distinct
          form for intent, though note the two are equivalent in practice:
          ``idx_unique_entry_subject`` is UNIQUE on
          ``(question_entry_id, subject_node_id)`` and is mapping_type
          agnostic, so one entry can never hold two mappings on the same
          node (``create_question_entry`` dedups defensively for exactly
          this reason).

        **Questions answered correctly are counted only with
        ``include_correct``** (#831): the panel ranks mistakes by default,
        and since the owner's decision of 2026-11-19 it has its own
        remembered *Include correct answers* switch (view key
        ``entry_detail.related_topics``).

        ``is_draft`` is deliberately NOT filtered — see the ledger in
        ``docs/planning/ENTRY_COUNT_AUDIT.md``; picking a side belongs to
        that decision, not to this fix.

        Args:
            subject_id: Current subject ID
            exam_context_id: Exam context — scopes the entry counts, and
                gates the early return
            limit: Maximum results
            include_correct: count questions answered correctly too (the
                panel's switch); off counts mistakes only

        Returns:
            List of related subjects with entry counts
        """
        # Get exam context name
        exam_config = self.get_exam_context_config(exam_context_id)
        if not exam_config:
            return []

        current = self.get_subject_node(subject_id)
        if not current:
            return []

        edges_available = self.fetchone(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='subject_edges'"
        ) is not None

        def _parents_of(node_id: int, legacy_parent_id: Optional[int] = None) -> List[int]:
            """Parent ids from ``subject_edges``, legacy column as fallback.

            A node may have several parents; all of them contribute
            relatives. The legacy fallback fires only when the node has no
            edge rows at all, matching the dual-mode shape of
            ``_get_descendant_node_ids``.
            """
            if edges_available:
                rows = self.fetchall(
                    "SELECT parent_id FROM subject_edges WHERE child_id = ?",
                    (node_id,),
                )
                if rows:
                    return [row['parent_id'] for row in rows]
            if legacy_parent_id is None:
                row = self.fetchone(
                    "SELECT parent_id FROM subject_nodes WHERE id = ?",
                    (node_id,),
                )
                legacy_parent_id = row['parent_id'] if row else None
            return [legacy_parent_id] if legacy_parent_id else []

        def _children_of(node_ids: List[int]) -> List[int]:
            """Active child ids of any of ``node_ids``, edges first."""
            if not node_ids:
                return []
            placeholders = ','.join(['?'] * len(node_ids))
            if edges_available:
                rows = self.fetchall(
                    f"""
                    SELECT DISTINCT se.child_id AS id
                    FROM subject_edges se
                    JOIN subject_nodes sn ON sn.id = se.child_id
                    WHERE se.parent_id IN ({placeholders})
                      AND sn.status = 'active'
                    """,
                    tuple(node_ids),
                )
                if rows:
                    return [row['id'] for row in rows]
            rows = self.fetchall(
                f"""
                SELECT id FROM subject_nodes
                WHERE parent_id IN ({placeholders}) AND status = 'active'
                """,
                tuple(node_ids),
            )
            return [row['id'] for row in rows]

        related_ids = set()

        # 1. Siblings — other children of every parent this node has.
        parent_ids = _parents_of(subject_id, current.parent_id)
        related_ids.update(_children_of(parent_ids))
        related_ids.discard(subject_id)

        # 2. Aunts/uncles — other children of every grandparent.
        if len(related_ids) < limit and parent_ids:
            grandparent_ids = []
            for pid in parent_ids:
                grandparent_ids.extend(_parents_of(pid))
            related_ids.update(_children_of(grandparent_ids))
            related_ids.difference_update(parent_ids)
            related_ids.discard(subject_id)

        # 3. Children of the current node.
        if len(related_ids) < limit:
            related_ids.update(_children_of([subject_id]))
            related_ids.discard(subject_id)

        if not related_ids:
            return []

        # Rank by mistake count. The count is a correlated scalar subquery
        # rather than a LEFT JOIN + GROUP BY so that a candidate whose only
        # entries fall outside this user/exam still appears with a count of
        # 0 instead of being dropped from the result set entirely.
        ids = list(related_ids)
        placeholders = ','.join(['?'] * len(ids))
        results = self.fetchall(f"""
            SELECT sn.id, sn.name, (
                SELECT COUNT(DISTINCT esm.question_entry_id)
                FROM entry_subject_mappings esm
                JOIN question_entries qe ON qe.id = esm.question_entry_id
                JOIN review_sessions rs ON rs.id = qe.review_session_id
                WHERE esm.subject_node_id = sn.id
                  AND esm.mapping_type = 'primary'
                  AND rs.user_id = ?
                  AND rs.exam_context_id = ?
                  -- #831: mistakes only unless the panel's switch is on.
                  {self.correct_and(include_correct)}
            ) AS entry_count
            FROM subject_nodes sn
            WHERE sn.id IN ({placeholders})
              AND sn.status = 'active'
            ORDER BY entry_count DESC, sn.name ASC
            LIMIT ?
        """, tuple([self.user_id, exam_context_id] + ids + [limit]))

        return [
            {
                'id': row['id'],
                'name': row['name'],
                'path': self._build_subject_path(row['id']),
                'entry_count': row['entry_count']
            }
            for row in results
        ]

    def search_entries_fulltext(
        self,
        query: str,
        exam_context_id: Optional[int] = None,
        limit: int = 50
    ) -> List['QuestionEntry']:
        """
        Full-text search across entry fields.

        Does not aggregate — the subject sub-query matches a node by name
        with no descendant set, so §5.4 is inapplicable. The missing
        ``mapping_type`` filter is deliberate for the same reason as the
        search branch of :meth:`get_entries_paginated`: a name search on a
        browse surface should return entries where the subject was a
        secondary ("also tested") tag.

        Args:
            query: Search query
            exam_context_id: Optional filter by exam context
            limit: Maximum results

        Returns:
            List of matching entries
        """
        from ..models import QuestionEntry

        self._ensure_phase4_schema()

        search_term = f"%{query}%"

        sql = """
            SELECT DISTINCT qe.*
            FROM question_entries qe
            JOIN review_sessions rs ON qe.review_session_id = rs.id
            WHERE rs.user_id = ?
            AND (
                qe.reflection LIKE ? OR
                qe.explanation LIKE ? OR
                qe.notes LIKE ? OR
                qe.user_answer LIKE ? OR
                qe.correct_answer LIKE ? OR
                qe.question_id LIKE ? OR
                qe.id IN (
                    SELECT esm.question_entry_id
                    FROM entry_subject_mappings esm
                    JOIN subject_nodes sn ON esm.subject_node_id = sn.id
                    WHERE sn.name LIKE ?
                ) OR
                qe.id IN (""" + CAPTION_MATCH_SQL + """)
            )
        """
        params = [self.user_id] + [search_term] * 8

        if exam_context_id:
            sql += " AND rs.exam_context_id = ?"
            params.append(exam_context_id)

        sql += " ORDER BY rs.date_encountered DESC LIMIT ?"
        params.append(limit)

        rows = self.fetchall(sql, tuple(params))
        entries = []

        for row in rows:
            entry = QuestionEntry.from_db_row(row)
            entry.primary_subjects = self._get_entry_subjects(entry.id, 'primary')
            entry.secondary_subjects = self._get_entry_subjects(entry.id, 'secondary')
            entry.tags = self._get_entry_tags(entry.id)
            entry.media = self._get_entry_media(entry.id)
            entries.append(entry)

        return entries

    def get_entries_by_question_id(
        self,
        question_id: str,
        exam_context_id: int,
        exclude_entry_id: Optional[int] = None
    ) -> List['QuestionEntry']:
        """
        Look up entries with the same question_id in an exam context.
        Used for auto-fill functionality in the question entry form.

        Args:
            question_id: The user's question reference (e.g., "Q15", "Page 42")
            exam_context_id: Exam context to search within
            exclude_entry_id: Optional entry ID to exclude (to avoid self-matching)

        Returns:
            List of matching entries with subjects and tags populated
        """
        from ..models import QuestionEntry

        self._ensure_phase4_schema()

        if not question_id or not question_id.strip():
            return []

        sql = """
            SELECT qe.*
            FROM question_entries qe
            JOIN review_sessions rs ON qe.review_session_id = rs.id
            WHERE rs.user_id = ?
            AND rs.exam_context_id = ?
            AND qe.question_id = ?
        """
        params = [self.user_id, exam_context_id, question_id.strip()]

        if exclude_entry_id:
            sql += " AND qe.id != ?"
            params.append(exclude_entry_id)

        sql += " ORDER BY qe.created_at DESC"

        rows = self.fetchall(sql, tuple(params))
        entries = []

        for row in rows:
            entry = QuestionEntry.from_db_row(row)
            entry.primary_subjects = self._get_entry_subjects(entry.id, 'primary')
            entry.secondary_subjects = self._get_entry_subjects(entry.id, 'secondary')
            entry.tags = self._get_entry_tags(entry.id)
            entries.append(entry)

        return entries

    def count_entries_for_exam(self, exam_context_id: int) -> int:
        """Count the entries logged on one exam, drafts included (#686).

        The dashboard exam card's "N logged" figure. It read
        ``len(get_recent_questions(...))`` until #686, which counted the
        ``question_analyses`` table -- a table nothing in the application
        writes -- and was capped at 50, so the card read "0 logged" on every
        profile WIMI created. Entries live in ``question_entries``, scoped to
        an exam through their review session.

        Drafts are counted: a draft is a mistake that happened with its
        reflection unfinished, and #12's policy is that drafts count
        everywhere except goals.
        """
        row = self.fetchone(
            """
            SELECT COUNT(*) AS n
            FROM question_entries qe
            JOIN review_sessions rs ON qe.review_session_id = rs.id
            WHERE rs.user_id = ? AND rs.exam_context_id = ?
            """,
            (self.user_id, exam_context_id),
        )
        return int(row['n']) if row else 0

    def get_entry_statistics(
        self,
        exam_context_id: Optional[int] = None
    ) -> Dict[str, Any]:
        """
        Get statistics about entries for display.

        Args:
            exam_context_id: Optional filter by exam context

        Returns:
            Dictionary with entry statistics
        """
        self._ensure_phase4_schema()

        base_query = """
            FROM question_entries qe
            JOIN review_sessions rs ON qe.review_session_id = rs.id
            WHERE rs.user_id = ?
        """
        params = [self.user_id]

        if exam_context_id:
            base_query += " AND rs.exam_context_id = ?"
            params.append(exam_context_id)

        # Total entries
        total_row = self.fetchone(
            f"SELECT COUNT(*) as count {base_query}",
            tuple(params)
        )
        total = total_row['count'] if total_row else 0

        # Draft count
        draft_row = self.fetchone(
            f"SELECT COUNT(*) as count {base_query} AND qe.is_draft = TRUE",
            tuple(params)
        )
        drafts = draft_row['count'] if draft_row else 0

        # Correct answers (#831 Wave 2): the entry browser's header shows
        # them beside the drafts. ``incorrect`` is the rest of ``total``.
        correct_row = self.fetchone(
            f"SELECT COUNT(*) as count {base_query} AND qe.is_correct = 1",
            tuple(params)
        )
        correct = correct_row['count'] if correct_row else 0

        # #1117 Wave 3: made by an assistant and not yet gone through.
        review_row = self.fetchone(
            f"SELECT COUNT(*) as count {base_query} AND qe.assistant_review = 1",
            tuple(params)
        )
        to_review = review_row['count'] if review_row else 0

        # Entries this week
        week_row = self.fetchone(
            f"SELECT COUNT(*) as count {base_query} AND qe.created_at >= date('now', '-7 days')",
            tuple(params)
        )
        this_week = week_row['count'] if week_row else 0

        # Entries this month
        month_row = self.fetchone(
            f"SELECT COUNT(*) as count {base_query} AND qe.created_at >= date('now', '-30 days')",
            tuple(params)
        )
        this_month = month_row['count'] if month_row else 0

        # By difficulty breakdown
        difficulty_rows = self.fetchall(f"""
            SELECT qe.perceived_difficulty, COUNT(*) as count
            {base_query}
            GROUP BY qe.perceived_difficulty
            ORDER BY qe.perceived_difficulty
        """, tuple(params))

        by_difficulty = {row['perceived_difficulty']: row['count'] for row in difficulty_rows if row['perceived_difficulty']}

        # Top tags
        top_tags = self.fetchall(f"""
            SELECT t.tag_name, t.color_hex, COUNT(*) as count
            FROM entry_tags et
            JOIN tags t ON et.tag_id = t.id
            JOIN question_entries qe ON et.question_entry_id = qe.id
            JOIN review_sessions rs ON qe.review_session_id = rs.id
            WHERE rs.user_id = ?
            {' AND rs.exam_context_id = ?' if exam_context_id else ''}
            GROUP BY t.id, t.tag_name, t.color_hex
            ORDER BY count DESC
            LIMIT 5
        """, tuple(params))

        return {
            'total': total,
            'drafts': drafts,
            'completed': total - drafts,
            'correct': correct,
            'incorrect': total - correct,
            'to_review': to_review,
            'this_week': this_week,
            'this_month': this_month,
            'by_difficulty': by_difficulty,
            'top_tags': [
                {'name': row['tag_name'], 'color': row['color_hex'], 'count': row['count']}
                for row in top_tags
            ]
        }

    def get_entries_by_subject(
        self,
        subject_id: int,
        include_children: bool = True,
        limit: Optional[int] = None,
        exam_context_id: Optional[int] = None
    ) -> List['QuestionEntry']:
        """
        Get entries for a specific subject (for related topics navigation).

        **This function AGGREGATES up a hierarchy** when
        ``include_children`` is set: the scope is ``subject_id`` plus
        ``_get_descendant_node_ids(subject_id)``, and entries are matched
        against that whole set. That makes ``POLYHIERARCHY_MIGRATION.md``
        §5.4 apply, and it was absent — an entry whose student pinned it to
        one parent was still returned under every other parent of a shared
        subject. Scoping now goes through
        :meth:`SharedHelpersMixin._subject_filter_scope_sql`, the same
        helper :meth:`get_entries_paginated` uses; see its docstring for
        why the predicate is a conditional with an unconditional
        direct-tag clause in front of it. Do not re-derive it inline.

        Two further changes:

        * **The graph-first shortcut is gone.** It asked LadybugDB for the
          entry ids and returned that answer whenever it was non-empty,
          which bypassed the SQL above entirely — including the §5.4
          predicate. The graph's ETL built ``HAS_CHILD`` exclusively from
          the legacy ``subject_nodes.parent_id`` column and ``EdgesMixin``
          performed no graph dual-write, so the graph could not see a
          second parent and answered every polyhierarchy question with the
          legacy single-parent one. Its read-ready flag defaulted to True,
          so the shortcut fired in production. Same defect, same cause and
          same resolution as the one recorded on
          :meth:`SharedHelpersMixin._get_descendant_node_ids` and
          :meth:`SharedHelpersMixin._build_subject_path`: **do not re-add
          it.** The whole graph layer was removed in #1007 Wave 0
          (2026-11-15); SQLite is the only store.
        * **``exam_context_id`` is now accepted** so a caller can scope to
          one exam. It defaults to None (no scoping) to keep the existing
          signature working.

        Deliberately NOT filtered:

        * ``mapping_type`` — this is a *browse/navigation* surface that
          answers "show me the entries on this subject", not a mistake
          count. A student who navigates to a topic plausibly wants the
          questions where it was a secondary ("also tested") tag too. The
          mistake-count surfaces (Top Subjects, both sunbursts,
          :meth:`get_related_subjects`) filter to ``'primary'``; this one
          matches :meth:`get_entries_paginated`'s subject filter instead.
        * ``is_draft`` — see the ledger in
          ``docs/planning/ENTRY_COUNT_AUDIT.md``.

        Former quirk, fixed in the shared helper (Forgejo #13, decided
        2026-09-14): an entry tagged on a shared leaf *and* pinned to a
        parent used not to be returned when the scope was the leaf alone,
        because the predicate asked whether the chosen parent was in
        scope. It is now returned — the leaf is the subject the entry
        actually carries. Pinned by
        ``test_entry_filter_on_the_leaf_finds_entries_scoped_to_another_parent``
        and ``test_entries_by_subject_finds_the_leaf_whatever_the_context``
        in ``tests/database/``.

        Args:
            subject_id: Subject node ID
            include_children: Include entries from child subjects
            limit: Maximum results
            exam_context_id: Optional exam context to scope entries to

        Returns:
            List of entries
        """
        from ..models import QuestionEntry

        subject_ids = {subject_id}
        if include_children:
            subject_ids.update(self._get_descendant_node_ids(subject_id))

        scope_sql, scope_params = self._subject_filter_scope_sql(
            {subject_id}, subject_ids, alias='esm'
        )

        query = f"""
            SELECT DISTINCT qe.*
            FROM question_entries qe
            JOIN entry_subject_mappings esm ON qe.id = esm.question_entry_id
            JOIN review_sessions rs ON qe.review_session_id = rs.id
            WHERE rs.user_id = ? AND {scope_sql}
        """
        params = [self.user_id] + scope_params
        if exam_context_id is not None:
            query += " AND rs.exam_context_id = ?"
            params.append(exam_context_id)
        query += " ORDER BY rs.date_encountered DESC, qe.created_at DESC"
        if limit:
            query += " LIMIT ?"
            params.append(limit)
        rows = self.fetchall(query, tuple(params))

        entries = []
        for row in rows:
            entry = QuestionEntry.from_db_row(row)
            entry.primary_subjects = self._get_entry_subjects(entry.id, 'primary')
            entry.secondary_subjects = self._get_entry_subjects(entry.id, 'secondary')
            entry.tags = self._get_entry_tags(entry.id)
            entries.append(entry)

        return entries
