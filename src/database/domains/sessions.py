"""WIMI Sessions database operations."""

import json
from typing import Optional, List, Dict, Any
from datetime import datetime, date
from ..base_db import DatabaseIntegrityError
from ..exceptions import ValidationError
from app_logging import ErrorCategory


class SessionsMixin:
    """Mixin for session operations. Composed into UserDatabase."""

    #: The longest a timed session may be, in minutes (the calendar's own
    #: ceiling for a planned session's length).
    MAX_SESSION_MINUTES = 1440

    #: A session's kind (#998, owner 2026-11-17). ``None`` is *unspecified*:
    #: every session made before m047, which nothing guesses.
    SESSION_KINDS = ('practice', 'practice_exam')
    #: What a kind filter may ask for. ``'unspecified'`` selects the NULLs;
    #: ``None`` or ``'all'`` filters nothing.
    SESSION_KIND_FILTERS = ('practice', 'practice_exam', 'unspecified')

    def check_session_kind(self, session_kind: Any) -> Optional[str]:
        """A kind as stored: one of :attr:`SESSION_KINDS`, or ``None`` for
        unspecified. Anything else raises ``ReviewSessionError``."""
        from ..exceptions import ReviewSessionError
        if session_kind is None:
            return None
        if session_kind not in self.SESSION_KINDS:
            raise ReviewSessionError(
                "A session's kind is 'practice' or 'practice_exam', "
                f"not {session_kind!r}")
        return session_kind

    def session_kind_condition(self, session_kind: Any, alias: str = 'rs'):
        """``(sql, params)`` restricting ``alias`` (a ``review_sessions``
        alias) to one kind, or ``(None, [])`` for no filter (#998).

        One definition for the entry browser and every analytics surface
        that honours the dashboard's Session kind filter, so *Unspecified*
        means ``IS NULL`` everywhere. Nothing calls this unless a filter is
        asked for: unfiltered analytics stay exactly as they were.
        """
        if session_kind is None or session_kind == 'all':
            return None, []
        if session_kind == 'unspecified':
            return f"{alias}.session_kind IS NULL", []
        if session_kind in self.SESSION_KINDS:
            return f"{alias}.session_kind = ?", [session_kind]
        raise ValidationError(
            "session_kind filter is one of 'practice', 'practice_exam', "
            f"'unspecified' or 'all', not {session_kind!r}")

    def correct_condition(self, include_correct: bool = False,
                          alias: str = 'qe') -> Optional[str]:
        """The SQL keeping ``alias`` (a ``question_entries`` alias) to
        mistakes, or ``None`` when questions answered correctly are wanted
        too (#831, owner 2026-11-17).

        **Every view that counts mistakes passes ``include_correct=False`` by
        default**, and each card's *Include correct answers* switch turns it
        on. Composed beside :meth:`session_kind_condition`: a caller appends
        it to its WHERE (or to a LEFT JOIN's ON, where a WHERE would still
        count the joined row). Activity views (streak, heatmap, Activity
        Over Time, calendar, the exam card's *N logged*) and finding views
        (#13) do not call it.
        """
        if include_correct:
            return None
        return f"{alias}.is_correct = 0"

    def correct_and(self, include_correct: bool = False,
                    alias: str = 'qe') -> str:
        """:meth:`correct_condition` as ``" AND ..."`` for splicing into a
        statement, or ``""``. One spelling, so a query that interpolates it
        names its correct-entry policy where it is read (the completeness
        guard in ``test_correct_policy_by_surface.py`` reads for it)."""
        cond = self.correct_condition(include_correct, alias)
        return f" AND {cond}" if cond else ""

    #: Where a session's totals come from (#831, m048). ``'typed'``: what
    #: the student typed, every session before m048, mistake-only.
    #: ``'logged'``: counted from the session's entries when read.
    TOTALS_SOURCES = ('typed', 'logged')

    #: What a ``logged`` session stores in its two totals columns.
    #: ``total_questions`` is ``CHECK (> 0)``, so it cannot hold a real 0;
    #: this pair is a placeholder and **is never read** (the readers go
    #: through :meth:`session_totals_select`, and a grep test holds them to it).
    LOGGED_PLACEHOLDER_TOTALS = (1, 0)

    def _has_totals_source(self) -> bool:
        """Whether this database has m048's columns. Every profile WIMI opens
        does; a migration test that builds a profile at an older version and
        then uses the domain does not, and m047 kept that working (its INSERT
        names ``session_kind`` only when there is one), so this does too."""
        cached = getattr(self, '_totals_source_present', None)
        if cached is None:
            cached = any(r['name'] == 'totals_source' for r in self.fetchall(
                "PRAGMA table_info(review_sessions)"))
            self._totals_source_present = cached
        return cached

    def session_totals_select(self, alias: str = 'rs') -> str:
        """Two SELECT items giving a session's totals as they are, whatever
        its ``totals_source`` (#831): ``counted_total_questions`` and
        ``counted_total_incorrect``.

        A ``typed`` session's are its stored columns. A ``logged`` session's
        are **counted when read** from its entries -- every entry, and the
        ones not answered correctly -- the rule goals follow (#70: counted on
        read, never stored). Every reader of a session's totals uses this;
        ``tests/database/test_session_totals_are_read_through_the_helper.py``
        fails on SQL that reads the stored columns anywhere else.
        """
        a = alias
        if not self._has_totals_source():
            # Before m048 every session is typed (see _has_totals_source).
            return (f"{a}.total_questions AS counted_total_questions,"
                    f" {a}.total_incorrect AS counted_total_incorrect")
        return (
            f"CASE WHEN {a}.totals_source = 'logged' THEN"
            f" (SELECT COUNT(*) FROM question_entries tq WHERE tq.review_session_id = {a}.id)"
            f" ELSE {a}.total_questions END AS counted_total_questions,"
            f" CASE WHEN {a}.totals_source = 'logged' THEN"
            f" (SELECT COUNT(*) FROM question_entries ti WHERE ti.review_session_id = {a}.id"
            f" AND ti.is_correct = 0)"
            f" ELSE {a}.total_incorrect END AS counted_total_incorrect")

    def check_totals_source(self, totals_source: Any) -> str:
        """``'typed'`` or ``'logged'``; anything else raises ``ReviewSessionError``."""
        from ..exceptions import ReviewSessionError
        if totals_source not in self.TOTALS_SOURCES:
            raise ReviewSessionError(
                "A session's totals are 'typed' or 'logged', "
                f"not {totals_source!r}")
        return totals_source

    def validate_review_session(
        self,
        exam_context_id: Any,
        total_questions: Any,
        total_incorrect: Any,
        question_source_id: Any = None,
        date_encountered: Any = None,
        session_duration_minutes: Any = None,
        session_name: Any = None,
        bank_must_be_listed: bool = True,
        session_kind: Any = None,
        totals_source: Any = 'typed',
    ) -> Dict[str, Any]:
        """Every check :meth:`create_review_session` makes before it writes,
        as one public read, returning the values it would write (#984 T3.3).

        The page and an assistant's proposal are refused by the same rules:
        the exam is this profile's; the counts are whole numbers, at least one
        question, and no more missed than there were questions (until #984
        only session setup checked that); a bank is this profile's and is
        listed on the exam (#989); the day is a local calendar day, today
        when none is given (#286: ``date.today()``, never SQLite's UTC
        ``date('now')``). Raises ``ReviewSessionError`` with a sentence.

        ``bank_must_be_listed=False`` is what :meth:`create_review_session`
        passes, and the one difference between the two paths: a session may
        name a bank that is not (or is no longer) listed on its exam, because
        taking a bank off an exam leaves every session that used it alone
        (#989), and a session import or a plugin reuses such a bank. A
        proposal is held to the listing, as the Calendar's plans are.

        ``totals_source='logged'`` (#831) skips the totals checks: a new
        session's totals are counted from its entries, so the two numbers are
        not asked for and the placeholder :attr:`LOGGED_PLACEHOLDER_TOTALS`
        is returned in their place.
        """
        from ..exceptions import ReviewSessionError

        def whole(value, what):
            if isinstance(value, bool) or not isinstance(value, int):
                raise ReviewSessionError(f"{what} must be a whole number")
            return value

        whole(exam_context_id, "exam_context_id")
        exam_context = self.get_exam_context_config(exam_context_id)
        if not exam_context or exam_context.user_id != self.user_id:
            raise ReviewSessionError(f"Exam context {exam_context_id} not found")
        totals_source = self.check_totals_source(totals_source)
        if totals_source == 'logged':
            total_questions, total_incorrect = self.LOGGED_PLACEHOLDER_TOTALS
        else:
            total_questions = whole(total_questions, "The number of questions")
            total_incorrect = whole(total_incorrect, "The number missed")
            if total_questions < 1:
                raise ReviewSessionError("A session has at least one question")
            if total_incorrect < 0:
                raise ReviewSessionError("The number missed cannot be below zero")
            if total_incorrect > total_questions:
                raise ReviewSessionError(
                    f"{total_incorrect} missed is more than the {total_questions} "
                    f"questions in the session")
        if question_source_id is not None:
            whole(question_source_id, "question_source_id")
            source = self.get_question_source(question_source_id)
            if not source or source.user_id != self.user_id:
                raise ReviewSessionError(f"Question source {question_source_id} not found")
            if bank_must_be_listed and not self.source_is_on_exam(
                    question_source_id, exam_context_id):
                raise ReviewSessionError(
                    f"The question bank {source.source_name} is not listed on "
                    f"{exam_context.exam_name}; list it on that exam first")
        if session_duration_minutes is not None:
            whole(session_duration_minutes, "The session length")
            if not 1 <= session_duration_minutes <= self.MAX_SESSION_MINUTES:
                raise ReviewSessionError(
                    f"A session lasts between 1 and {self.MAX_SESSION_MINUTES} minutes")
        if date_encountered is None:
            day = date.today()
        elif isinstance(date_encountered, datetime):
            day = date_encountered.date()
        elif isinstance(date_encountered, date):
            day = date_encountered
        else:
            try:
                day = date.fromisoformat(str(date_encountered))
            except ValueError:
                raise ReviewSessionError(
                    f"A session's day is written YYYY-MM-DD, not {date_encountered!r}") from None
        if session_name is not None:
            if not isinstance(session_name, str):
                raise ReviewSessionError("A session name is text")
            session_name = session_name.strip() or None
            if session_name and len(session_name) > 255:
                raise ReviewSessionError("A session name is at most 255 characters")
        session_kind = self.check_session_kind(session_kind)
        return {
            'session_kind': session_kind,
            'totals_source': totals_source,
            'exam_context_id': exam_context_id,
            'total_questions': total_questions,
            'total_incorrect': total_incorrect,
            'question_source_id': question_source_id,
            'date_encountered': day.isoformat(),
            'session_duration_minutes': session_duration_minutes,
            'session_name': session_name,
        }

    def create_review_session(
        self,
        exam_context_id: int,
        total_questions: int,
        total_incorrect: int,
        question_source_id: Optional[int] = None,
        session_name: Optional[str] = None,
        date_encountered: Optional[date] = None,
        session_duration_minutes: Optional[int] = None,
        session_kind: Optional[str] = None,
        totals_source: str = 'typed',
    ) -> 'ReviewSession':
        """
        Create a new review session.

        ``totals_source='logged'`` (#831) makes a new session whose totals
        are counted from its entries when read; the two totals given are
        ignored and the placeholder :attr:`LOGGED_PLACEHOLDER_TOTALS` is
        stored. ``'typed'`` (the default) is the older, mistake-only kind.

        ``session_kind`` is ``'practice'``, ``'practice_exam'`` or ``None``
        (unspecified, #998). The page always sends one; a caller that does
        not (a plugin, the scraper import before #998) records unspecified
        rather than a guess.

        Args:
            exam_context_id: ID of the exam context
            total_questions: Total questions in the practice session
            total_incorrect: Number of incorrect answers
            question_source_id: Optional source ID
            session_name: Optional session name (auto-generated if None)
            date_encountered: Date of the practice session (defaults to today)

        Returns:
            ReviewSession object
        """
        from ..models import ReviewSession
        from ..exceptions import ReviewSessionError

        self._ensure_phase4_schema()

        checked = self.validate_review_session(
            exam_context_id, total_questions, total_incorrect,
            question_source_id=question_source_id,
            date_encountered=date_encountered,
            session_duration_minutes=session_duration_minutes,
            bank_must_be_listed=False,
            session_kind=session_kind,
            totals_source=totals_source)
        date_encountered = date.fromisoformat(checked['date_encountered'])
        total_questions = checked['total_questions']
        total_incorrect = checked['total_incorrect']

        # Generate session name if not provided
        if not session_name:
            source_name = "Practice"
            if question_source_id:
                source = self.get_question_source(question_source_id)
                if source:
                    source_name = source.source_name
            encounter_date = date_encountered or date.today()
            session_name = f"{source_name} - {encounter_date.strftime('%b %d, %Y')}"

        try:
            with self.transaction():
                # The kind column is named only when there is a kind: an
                # unspecified session is the column's NULL default, and a
                # migration test building a profile at an older version
                # (before m047) can still create its sessions.
                kind = checked['session_kind']
                kind_col = ", session_kind" if kind is not None else ""
                kind_mark = ", ?" if kind is not None else ""
                # Likewise totals_source is named only for a logged session,
                # so a typed one is the column's default (and pre-m048
                # builds in migration tests can still create sessions).
                logged = checked['totals_source'] == 'logged'
                src_col = ", totals_source" if logged else ""
                src_mark = ", 'logged'" if logged else ""
                cursor = self.execute(f"""
                    INSERT INTO review_sessions (
                        user_id, exam_context_id, question_source_id,
                        session_name, date_encountered, total_questions, total_incorrect,
                        session_duration_minutes{kind_col}{src_col}
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?{kind_mark}{src_mark})
                """, (
                    self.user_id, exam_context_id, question_source_id,
                    session_name,
                    (date_encountered or date.today()).isoformat(),
                    total_questions, total_incorrect,
                    session_duration_minutes,
                ) + ((kind,) if kind is not None else ()))

                session_id = cursor.lastrowid

                # Auto-create round 1 for timed sessions
                if session_duration_minutes:
                    self.execute("""
                        INSERT INTO session_timer_rounds
                            (review_session_id, round_number, duration_minutes)
                        VALUES (?, 1, ?)
                    """, (session_id, session_duration_minutes))

                if self.error_logger:
                    self.error_logger.info(
                        f"Created review session: {session_name} (ID: {session_id})",
                        category=ErrorCategory.DATABASE
                    )

                return self.get_review_session(session_id)

        except DatabaseIntegrityError as e:
            raise ReviewSessionError(f"Failed to create review session: {e}") from e

    def get_review_session(self, session_id: int) -> Optional['ReviewSession']:
        """Get review session by ID with exam and source names"""
        from ..models import ReviewSession

        row = self.fetchone(f"""
            SELECT rs.*, {self.session_totals_select('rs')}, ec.exam_name, qs.source_name
            FROM review_sessions rs
            LEFT JOIN exam_contexts ec ON rs.exam_context_id = ec.id
            LEFT JOIN question_sources qs ON rs.question_source_id = qs.id
            WHERE rs.id = ?
        """, (session_id,))

        return ReviewSession.from_db_row(row) if row else None

    def get_review_sessions(
        self,
        exam_context_id: Optional[int] = None,
        include_completed: bool = True,
        limit: Optional[int] = None
    ) -> List['ReviewSession']:
        """
        Get review sessions for the user.

        Args:
            exam_context_id: Optional filter by exam context
            include_completed: Include completed sessions
            limit: Maximum number of sessions to return

        Returns:
            List of ReviewSession objects, most recent first
        """
        from ..models import ReviewSession

        self._ensure_phase4_schema()

        query = f"""
            SELECT rs.*, {self.session_totals_select('rs')}, ec.exam_name, qs.source_name
            FROM review_sessions rs
            LEFT JOIN exam_contexts ec ON rs.exam_context_id = ec.id
            LEFT JOIN question_sources qs ON rs.question_source_id = qs.id
            WHERE rs.user_id = ?
        """
        params = [self.user_id]

        if exam_context_id:
            query += " AND rs.exam_context_id = ?"
            params.append(exam_context_id)

        if not include_completed:
            query += " AND rs.session_status != 'completed'"

        query += " ORDER BY rs.last_activity_at DESC"

        if limit:
            query += f" LIMIT {limit}"

        rows = self.fetchall(query, tuple(params))
        return [ReviewSession.from_db_row(row) for row in rows]

    def update_review_session(
        self,
        session_id: int,
        **kwargs
    ) -> 'ReviewSession':
        """
        Update a review session.

        Args:
            session_id: ID of the session to update
            **kwargs: Fields to update

        Returns:
            Updated ReviewSession object
        """
        updates = []
        params = []

        allowed_fields = {
            'session_name', 'session_status', 'entries_completed', 'completed_at',
            'total_incorrect', 'total_questions', 'date_encountered', 'question_source_id',
            'session_kind',
        }

        # #998: a kind is set or changed here (Edit Session), including on an
        # unspecified session; None puts it back to unspecified.
        if 'session_kind' in kwargs:
            kwargs['session_kind'] = self.check_session_kind(kwargs['session_kind'])

        # #831 decision 5: a logged session's totals are counted from its
        # entries, so typing one is refused; entries are deleted from a list.
        if 'total_questions' in kwargs or 'total_incorrect' in kwargs:
            session = self.get_review_session(session_id)
            if session and session.totals_source == 'logged':
                from ..exceptions import ReviewSessionError
                raise ReviewSessionError(
                    "This session counts its questions from the entries logged in "
                    "it, so its totals cannot be typed; delete an entry instead")

        # Validate total_questions >= total_incorrect if total_questions is being changed
        if 'total_questions' in kwargs:
            session = self.get_review_session(session_id)
            if session:
                current_incorrect = kwargs.get('total_incorrect', session.total_incorrect)
                if kwargs['total_questions'] < current_incorrect:
                    raise ValueError(
                        f"total_questions ({kwargs['total_questions']}) cannot be less than "
                        f"total_incorrect ({current_incorrect})"
                    )

        # Validate total_incorrect >= entries_completed if total_incorrect is being changed
        if 'total_incorrect' in kwargs:
            session = self.get_review_session(session_id)
            if session:
                current_completed = kwargs.get('entries_completed', session.entries_completed)
                if kwargs['total_incorrect'] < current_completed:
                    raise ValueError(
                        f"total_incorrect ({kwargs['total_incorrect']}) cannot be less than "
                        f"entries_completed ({current_completed})"
                    )

        for field, value in kwargs.items():
            if field in allowed_fields:
                if field == 'completed_at' and value:
                    updates.append(f"{field} = ?")
                    params.append(value.isoformat() if isinstance(value, datetime) else value)
                else:
                    updates.append(f"{field} = ?")
                    params.append(value)

        if not updates:
            return self.get_review_session(session_id)

        params.append(session_id)

        with self.transaction():
            self.execute(f"""
                UPDATE review_sessions
                SET {', '.join(updates)}
                WHERE id = ?
            """, tuple(params))

        return self.get_review_session(session_id)

    def increment_session_entries_completed(self, session_id: int) -> 'ReviewSession':
        """Increment the entries_completed count for a session.

        A ``typed`` session completes itself when the count reaches its
        typed number missed. A ``logged`` session never does (#831): only
        *Finish session* completes it, because nothing tells WIMI how many
        questions there will be.
        """
        with self.transaction():
            self.execute("""
                UPDATE review_sessions
                SET entries_completed = entries_completed + 1
                WHERE id = ?
            """, (session_id,))

            # Check if session is now complete
            session = self.get_review_session(session_id)
            if session and session.totals_source == 'typed' and session.is_complete:
                self.execute("""
                    UPDATE review_sessions
                    SET session_status = 'completed', completed_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                """, (session_id,))

        return self.get_review_session(session_id)

    def finish_review_session(self, session_id: int) -> 'ReviewSession':
        """*Finish session* (#831 Wave 2): mark a new (``logged``) session
        completed, the only way one completes.

        Refused with a sentence while any entry in it is still a draft, the
        rule #714 gave the older form's Complete Review: a draft is a mistake
        still to finish (#12). An older (``typed``) session is refused too,
        because it completes itself once its typed count of mistakes is
        logged. Finishing an already finished session changes nothing.
        """
        from ..exceptions import ReviewSessionError
        session = self.get_review_session(session_id)
        if not session or session.user_id != self.user_id:
            raise ReviewSessionError(f"Session {session_id} not found")
        if session.totals_source != 'logged':
            raise ReviewSessionError(
                "This session completes itself once every mistake it records is "
                "logged; Finish session is for sessions that log every question")
        # Nothing logged is nothing to finish (#831 Wave 2, owner): a
        # finished empty session would count as a sitting of 0 questions.
        logged = self.fetchone(
            "SELECT COUNT(*) AS n FROM question_entries WHERE review_session_id = ?",
            (session_id,))
        if not logged or int(logged['n']) == 0:
            raise ReviewSessionError(
                "Nothing is logged in this session yet; log a question before "
                "finishing it")
        row = self.fetchone(
            "SELECT COUNT(*) AS n FROM question_entries "
            "WHERE review_session_id = ? AND is_draft = 1", (session_id,))
        drafts = int(row['n']) if row else 0
        if drafts:
            raise ReviewSessionError(
                f"{drafts} entr{'y is' if drafts == 1 else 'ies are'} still a "
                f"draft; finish {'it' if drafts == 1 else 'them'} before finishing "
                f"the session")
        if session.session_status != 'completed':
            with self.transaction():
                self.execute(
                    "UPDATE review_sessions SET session_status = 'completed', "
                    "completed_at = CURRENT_TIMESTAMP WHERE id = ?", (session_id,))
        return self.get_review_session(session_id)

    def pause_session_timer(self, session_id: int) -> Optional['ReviewSession']:
        """Pause the session timer by recording the current UTC time.

        Idempotent: no-op if already paused (timer_paused_at IS NOT NULL).
        """
        with self.transaction():
            self.execute("""
                UPDATE review_sessions
                SET timer_paused_at = datetime('now')
                WHERE id = ? AND timer_paused_at IS NULL
            """, (session_id,))
        return self.get_review_session(session_id)

    def unpause_session_timer(self, session_id: int) -> Optional['ReviewSession']:
        """Unpause the session timer, accumulating break seconds.

        Calculates seconds between timer_paused_at and now, adds to
        total_break_seconds, and clears timer_paused_at. No-op if not paused.
        """
        session = self.get_review_session(session_id)
        if not session or not session.timer_paused_at:
            return session

        with self.transaction():
            self.execute("""
                UPDATE review_sessions
                SET total_break_seconds = total_break_seconds +
                    CAST((julianday('now') - julianday(timer_paused_at)) * 86400 AS INTEGER),
                    timer_paused_at = NULL
                WHERE id = ? AND timer_paused_at IS NOT NULL
            """, (session_id,))
        return self.get_review_session(session_id)

    def delete_review_session(self, session_id: int) -> bool:
        """
        Delete a review session and all its entries.

        Args:
            session_id: ID of the session to delete

        Returns:
            True if deleted successfully

        Raises:
            ReviewSessionNotFoundError: If session not found
        """
        from ..exceptions import ReviewSessionNotFoundError

        session = self.get_review_session(session_id)
        if not session:
            raise ReviewSessionNotFoundError(f"Review session {session_id} not found")

        with self.transaction():
            # #848 decision 2 for every entry of the session at once: a note
            # attached only to entries of this session goes with it; a note
            # also attached to an entry of another session survives with a
            # NULL origin. This path bypasses delete_question_entry, so the
            # rule has to be applied here as well.
            entry_ids = [
                row['id'] for row in self.fetchall(
                    "SELECT id FROM question_entries WHERE review_session_id = ?",
                    (session_id,)
                )
            ]
            self.release_notes_from_entries(entry_ids)

            # Delete all entries (cascades to mappings, tags, media)
            self.execute(
                "DELETE FROM question_entries WHERE review_session_id = ?",
                (session_id,)
            )

            # Delete the session
            self.execute(
                "DELETE FROM review_sessions WHERE id = ?",
                (session_id,)
            )

            if self.error_logger:
                self.error_logger.info(
                    f"Deleted review session {session_id}",
                    category=ErrorCategory.DATABASE
                )

        return True
