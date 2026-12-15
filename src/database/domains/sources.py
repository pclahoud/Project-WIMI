"""WIMI Sources database operations."""

import re
from typing import Any, Dict, List, Optional

from ..base_db import DatabaseIntegrityError
from ..exceptions import ValidationError
from app_logging import ErrorCategory


class SourcesMixin:
    """Mixin for sources operations. Composed into UserDatabase."""

    def create_question_source(
        self,
        source_name: str,
        source_type: str = 'other',
        exam_context: Optional[str] = None,
        description: Optional[str] = None,
        url: Optional[str] = None,
        total_questions: Optional[int] = None,
        user_rating: Optional[int] = None,
        exam_ids: Optional[List[int]] = None,
    ) -> 'QuestionSource':
        """
        Create a new question source, listed on the given exams (#989).

        Args:
            source_name: Name of the source (e.g., "UWorld", "Kaplan")
            source_type: Type of source
            exam_context: Legacy: an exam NAME. Used only when ``exam_ids`` is
                not given, and resolved to that exam's id; a name no exam of
                this profile holds lists the bank on no exam. The name itself
                is not stored: ``question_sources.exam_context`` is read by
                nothing since m040.
            description: Optional description
            url: Optional URL
            total_questions: Optional total question count
            user_rating: Optional rating (1-5)
            exam_ids: The exams to list the bank on. Each must be one of this
                profile's exams.

        Returns:
            QuestionSource object
        """
        from ..models import QuestionSource
        from ..exceptions import QuestionSourceError

        self._ensure_phase4_schema()

        # Validate source type
        valid_types = QuestionSource.VALID_SOURCE_TYPES
        if source_type not in valid_types:
            raise ValidationError(f"Invalid source type: {source_type}. Must be one of {valid_types}")

        # Validate rating
        if user_rating is not None and not (1 <= user_rating <= 5):
            raise ValidationError("User rating must be between 1 and 5")

        if exam_ids is None:
            resolved = self._exam_id_for_name(exam_context) if exam_context else None
            links = [resolved] if resolved is not None else []
        else:
            links = self._validated_exam_ids(exam_ids)

        try:
            with self.transaction():
                cursor = self.execute("""
                    INSERT INTO question_sources (
                        user_id, source_name, source_type,
                        description, url, total_questions, user_rating
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """, (
                    self.user_id, source_name, source_type,
                    description, url, total_questions, user_rating
                ))

                source_id = cursor.lastrowid
                for exam_id in links:
                    self._link_bank_to_exam(source_id, exam_id)

                if self.error_logger:
                    self.error_logger.debug(
                        f"Created question source: {source_name} (ID: {source_id})",
                        category=ErrorCategory.DATABASE
                    )

                return self.get_question_source(source_id)

        except DatabaseIntegrityError as e:
            raise QuestionSourceError(f"Failed to create question source: {e}") from e

    def get_question_source(self, source_id: int) -> Optional['QuestionSource']:
        """Get question source by ID"""
        from ..models import QuestionSource

        row = self.fetchone(
            "SELECT * FROM question_sources WHERE id = ? AND is_active = TRUE",
            (source_id,)
        )
        if not row:
            return None
        source = QuestionSource.from_db_row(row)
        source.exam_ids = self._exam_ids_by_source([source.id]).get(source.id, [])
        return source

    def get_question_sources(
        self,
        exam_context: Optional[str] = None,
        include_inactive: bool = False,
        exam_context_id: Optional[int] = None,
    ) -> List['QuestionSource']:
        """
        Get the question sources of this profile, each carrying ``exam_ids``.

        Args:
            exam_context: Optional exam NAME (legacy callers: plugins, the MCP
                server). Resolved to an id; a name no exam holds matches no
                bank.
            include_inactive: Include inactive sources
            exam_context_id: Optional exam id: only the banks listed on it.

        Returns:
            List of QuestionSource objects
        """
        from ..models import QuestionSource

        self._ensure_phase4_schema()

        if exam_context_id is None and exam_context:
            exam_context_id = self._exam_id_for_name(exam_context)
            if exam_context_id is None:
                return []

        query = "SELECT qs.* FROM question_sources qs WHERE qs.user_id = ?"
        params: List[Any] = [self.user_id]

        if not include_inactive:
            query += " AND qs.is_active = TRUE"

        if exam_context_id is not None:
            query += (" AND EXISTS (SELECT 1 FROM question_source_exams qse"
                      " WHERE qse.question_source_id = qs.id"
                      " AND qse.exam_context_id = ?)")
            params.append(exam_context_id)

        query += " ORDER BY qs.source_name, qs.id"

        rows = self.fetchall(query, tuple(params))
        sources = [QuestionSource.from_db_row(row) for row in rows]
        links = self._exam_ids_by_source([s.id for s in sources])
        for s in sources:
            s.exam_ids = links.get(s.id, [])
        return sources

    # ------------------------------------------------------------------
    # Which exams a bank is listed on (#989)
    # ------------------------------------------------------------------

    def source_is_on_exam(self, source_id: int, exam_context_id: int) -> bool:
        """Whether this bank is listed on this exam. The one question the
        calendar and Anki checks ask (#989)."""
        return self.fetchone(
            "SELECT 1 AS ok FROM question_source_exams"
            " WHERE question_source_id = ? AND exam_context_id = ?",
            (source_id, exam_context_id)) is not None

    def set_question_source_exams(self, source_id: int,
                                  exam_ids: List[int]) -> List[int]:
        """Replace the exams a bank is listed on. Returns the new list.

        An empty list is allowed: the bank stays in the library, on no exam.
        Nothing that already names the bank (sessions, plans, templates) is
        touched.
        """
        if not self._owns_source(source_id):
            raise ValidationError(
                f"Question bank {source_id} is not one of this profile's banks")
        wanted = self._validated_exam_ids(exam_ids)
        with self.transaction():
            # Delete only the exams being dropped, so an exam that keeps the
            # bank keeps its place in that exam's order (#991).
            current = self._exam_ids_by_source([source_id]).get(source_id, [])
            for exam_id in current:
                if exam_id not in wanted:
                    self.execute(
                        "DELETE FROM question_source_exams"
                        " WHERE question_source_id = ? AND exam_context_id = ?",
                        (source_id, exam_id))
            for exam_id in wanted:
                self._link_bank_to_exam(source_id, exam_id)
        return self._exam_ids_by_source([source_id]).get(source_id, [])

    def add_question_source_to_exam(self, source_id: int,
                                    exam_context_id: int) -> List[int]:
        """List an existing bank on one more exam. Never copies the bank."""
        if not self._owns_source(source_id):
            raise ValidationError(
                f"Question bank {source_id} is not one of this profile's banks")
        self._validated_exam_ids([exam_context_id])
        with self.transaction():
            self._link_bank_to_exam(source_id, exam_context_id)
        return self._exam_ids_by_source([source_id]).get(source_id, [])

    def get_exam_question_source_ids(self, exam_context_id: int) -> List[int]:
        """The banks listed on one exam, in that exam's order (``link_order``,
        m041: the first is its default in the browser pane)."""
        return [r['question_source_id'] for r in self.fetchall(
            "SELECT qse.question_source_id FROM question_source_exams qse"
            " JOIN question_sources qs ON qs.id = qse.question_source_id"
            " WHERE qse.exam_context_id = ? AND qs.user_id = ?"
            " ORDER BY qse.link_order, qse.question_source_id",
            (exam_context_id, self.user_id))]

    #: Longest name a bank made in the exam wizard may have.
    MAX_BANK_NAME_CHARS = 100

    def set_exam_question_sources(self, exam_context_id: int,
                                  banks: List[Dict[str, Any]]) -> Dict[str, Any]:
        """The exam wizard's and Edit Exam's bank list (#831, owner
        2026-11-20): set the banks listed on ONE exam, in order.

        ``banks`` is ordered; each item is ``{"id": bank id}`` for a bank in
        the library or ``{"name", "url"}`` for a new one, and either may carry
        ``"copy_format_from": exam id`` to copy that bank's confirmed results
        format from another exam onto this one (the format only, never a
        category's subject). The exam's order becomes the list's order, so
        the first bank listed is the exam's default, as the wizard says
        (round-2 review D); a save that does not change the order rewrites
        nothing. A bank no longer in the list is taken off
        this exam only (#989: never deleted). Every link goes through
        :meth:`add_question_source_to_exam` / :meth:`remove_question_source_from_exam`,
        so ``_link_bank_to_exam`` stays the one writer. One transaction.

        A copy whose source exam no longer has a format (it was forgotten,
        or the exam deleted, since the offer) is skipped and reported, and
        the banks are still listed (round-2 review E).

        Returns ``{"source_ids": [...] in order, "created": [...],
        "formats_copied": [{source_id, from_exam_id}],
        "formats_skipped": [{source_id, from_exam_id}]}``.
        """
        self._owned_exam_name(exam_context_id)
        if not isinstance(banks, (list, tuple)):
            raise ValidationError("The exam's question banks must be a list.")
        plan: List[Dict[str, Any]] = []
        for number, item in enumerate(banks, start=1):
            if not isinstance(item, dict):
                raise ValidationError(f"Question bank {number} could not be read.")
            copy_from = item.get('copy_format_from')
            if copy_from is not None and (isinstance(copy_from, bool)
                                          or not isinstance(copy_from, int)):
                raise ValidationError(
                    f"Question bank {number}'s format must be copied from an exam id.")
            if item.get('id') is not None:
                sid = item['id']
                if isinstance(sid, bool) or not isinstance(sid, int):
                    raise ValidationError(f"Question bank {number} must be an id.")
                self._owned_bank(sid)
                plan.append({'id': sid, 'copy_from': copy_from})
                continue
            name = " ".join(str(item.get('name') or '').split())
            if not name:
                raise ValidationError(f"Question bank {number} needs a name.")
            if len(name) > self.MAX_BANK_NAME_CHARS:
                raise ValidationError(
                    f"The question bank name “{name[:40]}…” is longer than "
                    f"{self.MAX_BANK_NAME_CHARS} characters.")
            url = str(item.get('url') or '').strip() or None
            # Settings -> Question Banks' rule (_normalizeUrl): an address
            # with no scheme is read as https.
            if url and not re.match(r'^[a-z][a-z0-9+.-]*://', url, re.IGNORECASE):
                url = 'https://' + url
            plan.append({'name': name, 'url': url, 'copy_from': None})
        created: List[int] = []
        copied: List[Dict[str, int]] = []
        skipped: List[Dict[str, int]] = []
        with self.transaction():
            ordered: List[int] = []
            for step in plan:
                if 'id' in step:
                    sid = step['id']
                else:
                    sid = self.create_question_source(
                        step['name'], url=step['url'], exam_ids=[]).id
                    created.append(sid)
                if sid not in ordered:
                    ordered.append(sid)
                step['source_id'] = sid
            current = self.get_exam_question_source_ids(exam_context_id)
            if current != ordered:
                # Unlink and relink in the list's order, through the same two
                # methods, so link_order follows the list and
                # _link_bank_to_exam stays the one writer.
                for sid in current:
                    self.remove_question_source_from_exam(sid, exam_context_id)
                for sid in ordered:
                    self.add_question_source_to_exam(sid, exam_context_id)
            for step in plan:
                if step['copy_from'] is None:
                    continue
                if step['copy_from'] == exam_context_id:
                    raise ValidationError(
                        "A format is copied from another exam, not this one.")
                pair = {'source_id': step['source_id'], 'from_exam_id': step['copy_from']}
                try:
                    source_format = self.get_bank_result_format(
                        step['source_id'], step['copy_from'])
                except ValidationError:
                    source_format = None
                if source_format is None:
                    skipped.append(pair)
                    continue
                self.set_bank_result_format(step['source_id'], exam_context_id,
                                            source_format)
                copied.append(pair)
        return {'source_ids': self.get_exam_question_source_ids(exam_context_id),
                'created': created, 'formats_copied': copied,
                'formats_skipped': skipped}

    def _link_bank_to_exam(self, source_id: int, exam_context_id: int) -> None:
        """List a bank on an exam, last in that exam's order (#991, m041).

        A bank already on the exam keeps its place: the first bank set on an
        exam is that exam's default in the browser pane, so re-saving a
        bank's exams must not move it to the back.
        """
        self.execute(
            "INSERT OR IGNORE INTO question_source_exams"
            " (question_source_id, exam_context_id, link_order)"
            " VALUES (?, ?, (SELECT COALESCE(MAX(link_order), 0) + 1"
            "  FROM question_source_exams WHERE exam_context_id = ?))",
            (source_id, exam_context_id, exam_context_id))

    def remove_question_source_from_exam(self, source_id: int,
                                         exam_context_id: int) -> List[int]:
        """Take a bank off one exam (#989, owner 2026-11-12: session setup's
        *Remove from this exam*). Deletes that one ``question_source_exams``
        row; the bank, its other exams and every session that used it stay.
        Deleting a bank everywhere is Settings -> Question Banks' Delete."""
        if not self._owns_source(source_id):
            raise ValidationError(
                f"Question bank {source_id} is not one of this profile's banks")
        self._validated_exam_ids([exam_context_id])
        with self.transaction():
            self.execute(
                "DELETE FROM question_source_exams"
                " WHERE question_source_id = ? AND exam_context_id = ?",
                (source_id, exam_context_id))
        return self._exam_ids_by_source([source_id]).get(source_id, [])

    def _exam_ids_by_source(self, source_ids: List[int]) -> Dict[int, List[int]]:
        out: Dict[int, List[int]] = {}
        if not source_ids:
            return out
        marks = ",".join("?" * len(source_ids))
        for r in self.fetchall(
                "SELECT question_source_id, exam_context_id"
                " FROM question_source_exams"
                f" WHERE question_source_id IN ({marks})"
                " ORDER BY question_source_id, exam_context_id",
                tuple(source_ids)):
            out.setdefault(r['question_source_id'], []).append(r['exam_context_id'])
        return out

    def _exam_id_for_name(self, exam_name: str) -> Optional[int]:
        row = self.fetchone(
            "SELECT id FROM exam_contexts WHERE user_id = ? AND exam_name = ?",
            (self.user_id, exam_name))
        return row['id'] if row else None

    def _validated_exam_ids(self, exam_ids: Any) -> List[int]:
        """Distinct exam ids, each one of this profile's exams, or a refusal."""
        if not isinstance(exam_ids, (list, tuple)):
            raise ValidationError("exam_ids must be a list of exam ids")
        out: List[int] = []
        for exam_id in exam_ids:
            if isinstance(exam_id, bool) or not isinstance(exam_id, int):
                raise ValidationError(f"Not an exam id: {exam_id!r}")
            if exam_id in out:
                continue
            row = self.fetchone(
                "SELECT 1 AS ok FROM exam_contexts WHERE id = ? AND user_id = ?",
                (exam_id, self.user_id))
            if row is None:
                raise ValidationError(
                    f"Exam {exam_id} is not one of this profile's exams")
            out.append(exam_id)
        return out

    def update_question_source(
        self,
        source_id: int,
        **kwargs
    ) -> 'QuestionSource':
        """
        Update a question source.

        Args:
            source_id: ID of the source to update
            **kwargs: Fields to update

        Returns:
            Updated QuestionSource object
        """
        from ..models import QuestionSource

        # Validate source type if provided
        if 'source_type' in kwargs:
            valid_types = QuestionSource.VALID_SOURCE_TYPES
            if kwargs['source_type'] not in valid_types:
                raise ValidationError(f"Invalid source type. Must be one of {valid_types}")

        # Validate rating if provided
        if 'user_rating' in kwargs and kwargs['user_rating'] is not None:
            if not (1 <= kwargs['user_rating'] <= 5):
                raise ValidationError("User rating must be between 1 and 5")

        updates = []
        params = []

        allowed_fields = {
            'source_name', 'source_type', 'description',
            'url', 'total_questions', 'user_rating', 'is_active'
        }

        for field, value in kwargs.items():
            if field in allowed_fields:
                updates.append(f"{field} = ?")
                params.append(value)

        if not updates:
            return self.get_question_source(source_id)

        params.append(source_id)

        with self.transaction():
            self.execute(f"""
                UPDATE question_sources
                SET {', '.join(updates)}
                WHERE id = ?
            """, tuple(params))

        return self.get_question_source(source_id)

    def delete_question_source(self, source_id: int) -> bool:
        """Soft-delete a question source"""
        with self.transaction():
            self.execute(
                "UPDATE question_sources SET is_active = FALSE WHERE id = ?",
                (source_id,)
            )
        return True

    # ------------------------------------------------------------------
    # Browser pane
    # ------------------------------------------------------------------

    def get_pane_sources(
        self, session_id: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """Sources the browser pane offers as shortcut buttons.

        A source earns a button by having a web address. That makes the
        button row a consequence of data the student already maintains
        rather than a second list to curate, and it gives the settings
        panel an obvious empty state: fill in an address, get a button.

        **With a session, only that session's exam's banks (#991, owner
        2026-11-12, option 1).** The list is the banks listed on the
        session's exam, plus the session's own bank even if it has since
        been taken off the exam, because the pane opens that bank and must
        not open one its own row does not show. Each row then carries
        ``link_order``, its place on that exam (1 = the first bank set, the
        exam's default). Without a session, or for a session this profile
        does not hold, every bank, with ``link_order`` None.

        Ordered most-recently-opened first so the one or two banks in
        daily rotation stay visible when the row is capped and the rest
        overflow. Sources never opened in the pane sort after those that
        have, alphabetically, so a new source appears in a stable place
        rather than wherever its id happens to fall.

        **The MRU order and the desktop-site flag are per machine**
        (#126, m021). ``question_sources`` still carries the pre-m021
        columns, but they are not read here: a bank you opened on the
        desktop this morning is not one you opened on the laptop, and a
        qbank that needs a desktop user-agent in a 700px pane may not in
        a full-screen one. The LEFT JOIN is what makes a profile opened
        on a machine it has never met show every bank with defaults
        rather than another machine's history.

        Returns:
            List of dicts with ``id``, ``source_name``, ``url``,
            ``desktop_site`` (bool), ``last_opened_at``, ``link_order``
            and ``is_session_source`` (bool).
        """
        self._claim_legacy_device_rows()
        context = self.get_pane_session_context(session_id)
        exam_id = context['exam_context_id'] if context else None
        session_source = context['source_id'] if context else None

        params: List[Any] = [exam_id, self.device_id(), self.user_id]
        scope = ''
        if context is not None:
            scope = ('AND (qse.question_source_id IS NOT NULL'
                     ' OR qs.id IS ?)')
            params.append(session_source)
        rows = self.fetchall(
            f"""
            SELECT qs.id,
                   qs.source_name,
                   qs.url,
                   COALESCE(dss.pane_desktop_site, 1) AS pane_desktop_site,
                   dss.pane_last_opened_at            AS pane_last_opened_at,
                   qse.link_order                     AS link_order
            FROM question_sources qs
            LEFT JOIN question_source_exams qse
                   ON qse.question_source_id = qs.id
                  AND qse.exam_context_id = ?
            LEFT JOIN device_source_settings dss
                   ON dss.source_id = qs.id
                  AND dss.device_id = ?
            WHERE qs.user_id = ?
              AND qs.is_active = 1
              AND qs.url IS NOT NULL
              AND TRIM(qs.url) != ''
              {scope}
            ORDER BY
                CASE WHEN dss.pane_last_opened_at IS NULL THEN 1 ELSE 0 END,
                dss.pane_last_opened_at DESC,
                LOWER(qs.source_name)
            """,
            tuple(params),
        )
        return [
            {
                'id': r['id'],
                'source_name': r['source_name'],
                'url': r['url'],
                'desktop_site': bool(r['pane_desktop_site']),
                'last_opened_at': r['pane_last_opened_at'],
                'link_order': r['link_order'],
                'is_session_source': (session_source is not None
                                      and r['id'] == session_source),
            }
            for r in rows
        ]

    def get_pane_session_context(
        self, session_id: Optional[int],
    ) -> Optional[Dict[str, Any]]:
        """The exam and bank of a session this profile holds, or None (#991).

        ``source_id`` is None for a session recorded with no bank.
        """
        if session_id is None:
            return None
        row = self.fetchone(
            "SELECT id, exam_context_id, question_source_id"
            " FROM review_sessions WHERE id = ? AND user_id = ?",
            (session_id, self.user_id))
        if row is None or row['exam_context_id'] is None:
            return None
        return {
            'session_id': row['id'],
            'exam_context_id': row['exam_context_id'],
            'source_id': row['question_source_id'],
        }

    def touch_pane_source(self, source_id: int) -> None:
        """Record that this machine's pane opened this source, for MRU ordering.

        Scoped to the owning user so a stray id from another profile
        cannot reorder this one's shortcuts — the ownership check is
        explicit here because ``device_source_settings`` has no
        ``user_id`` of its own, only a foreign key.

        Millisecond precision, not ``CURRENT_TIMESTAMP``: that has
        second granularity, so two opens inside the same second tie and
        fall through to the alphabetical tiebreak. Real use is minutes
        apart and would rarely notice, but it made the ordering
        untestable and would surface as a shortcut row that sometimes
        ignores the click you just made.
        """
        if not self._owns_source(source_id):
            return
        stamp = self.fetchone(
            "SELECT strftime('%Y-%m-%d %H:%M:%f', 'now') AS ts"
        )['ts']
        self._upsert_device_source(source_id, 'pane_last_opened_at', stamp)

    def set_pane_desktop_site(self, source_id: int, enabled: bool) -> None:
        """Whether this machine's pane sends a desktop user-agent for this source.

        Per-source rather than global: one qbank may serve a cramped
        mobile layout to an embedded view while another is fine, and the
        student sets it once per site rather than toggling it mid-study.
        Per-device as well as per-source since m021 — the pane is half a
        window's width on one machine and a whole one on another.
        """
        if not self._owns_source(source_id):
            return
        self._upsert_device_source(
            source_id, 'pane_desktop_site', 1 if enabled else 0
        )

    def _owns_source(self, source_id: int) -> bool:
        """Whether ``source_id`` belongs to this profile's user."""
        row = self.fetchone(
            "SELECT 1 AS ok FROM question_sources WHERE id = ? AND user_id = ?",
            (source_id, self.user_id),
        )
        return bool(row)

    # ------------------------------------------------------------------
    # A bank's memory (#831 Wave 4): its category -> subject mappings per
    # exam (m048's bank_category_subjects) and the format its results page
    # was read in (m050's bank_result_formats). These are the ONLY writers
    # of both tables: the block-results proposal, the mapping-correction
    # proposal and Settings -> Question banks all come through here.
    # ------------------------------------------------------------------

    #: How many category columns a format may name.
    MAX_CATEGORY_COLUMNS = 4
    #: Longest column name and longest category part.
    MAX_COLUMN_CHARS = 60
    MAX_CATEGORY_PART_CHARS = 120

    @staticmethod
    def bank_category_parts(category: Any) -> List[str]:
        """``category`` (one string, or one string per category column) as
        its parts, whitespace collapsed, empty parts dropped."""
        if category is None:
            return []
        if isinstance(category, str):
            category = [category]
        if not isinstance(category, (list, tuple)):
            raise ValidationError("A bank category is text, or a list of text.")
        parts = []
        for part in category:
            if not isinstance(part, str):
                raise ValidationError("A bank category is text, or a list of text.")
            clean = " ".join(part.split())
            if clean:
                parts.append(clean)
        return parts

    @classmethod
    def bank_category_key(cls, category: Any) -> str:
        """The key a category is remembered under: its parts casefolded,
        whitespace collapsed, joined with ' > '. Pure; the operation and the
        MCP tools use it too, so "Cardiology" and "cardiology " are one."""
        return " › ".join(p.casefold() for p in cls.bank_category_parts(category))

    @classmethod
    def bank_category_label(cls, category: Any) -> str:
        """The category as the bank wrote it, parts joined with ' > '."""
        return " › ".join(cls.bank_category_parts(category))

    def _owned_bank(self, source_id: Any) -> Dict[str, Any]:
        row = None
        if isinstance(source_id, int) and not isinstance(source_id, bool):
            row = self.fetchone(
                "SELECT id, source_name, is_active FROM question_sources"
                " WHERE id = ? AND user_id = ?", (source_id, self.user_id))
        if row is None:
            raise ValidationError(f"There is no question bank {source_id!r}.")
        return dict(row)

    def _owned_exam_name(self, exam_context_id: Any) -> str:
        row = None
        if isinstance(exam_context_id, int) and not isinstance(exam_context_id, bool):
            row = self.fetchone(
                "SELECT exam_name FROM exam_contexts WHERE id = ? AND user_id = ?",
                (exam_context_id, self.user_id))
        if row is None:
            raise ValidationError(f"There is no exam {exam_context_id!r}.")
        return row['exam_name']

    def _subject_path_label(self, subject_id: int) -> str:
        """The subject's name, after its usual parents (root first)."""
        row = self.fetchone("SELECT name FROM subject_nodes WHERE id = ?", (subject_id,))
        if row is None:
            return f"subject {subject_id} (gone)"
        try:
            paths = self.get_paths_to_root(subject_id)
        except Exception:  # noqa: BLE001 - a label must never break a read
            paths = []
        if not paths:
            return row['name']
        names = []
        for sid in paths[0]:
            r = self.fetchone("SELECT name FROM subject_nodes WHERE id = ?", (sid,))
            names.append(r['name'] if r else str(sid))
        return " › ".join(names)

    def get_bank_category_subjects(
        self, source_id: int, exam_context_id: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """The bank's remembered mappings, on one exam or on every exam.

        A mapping whose subject is archived (or is no longer in that exam)
        is returned with ``stale: True``; nothing fills a row from it.
        """
        self._owned_bank(source_id)
        params: List[Any] = [source_id, self.user_id]
        where = ""
        if exam_context_id is not None:
            where = " AND b.exam_context_id = ?"
            params.append(exam_context_id)
        rows = self.fetchall(
            "SELECT b.id, b.exam_context_id, ec.exam_name, b.category_key,"
            " b.category_label, b.subject_node_id, sn.name AS subject_name,"
            " sn.status AS subject_status, sn.exam_context AS subject_exam,"
            " b.updated_at"
            " FROM bank_category_subjects b"
            " JOIN exam_contexts ec ON ec.id = b.exam_context_id"
            " LEFT JOIN subject_nodes sn ON sn.id = b.subject_node_id"
            " WHERE b.question_source_id = ? AND ec.user_id = ?" + where +
            " ORDER BY ec.exam_name, b.category_key", tuple(params))
        out = []
        for r in rows:
            stale = (r['subject_status'] != 'active'
                     or r['subject_exam'] != r['exam_name'])
            out.append({
                'id': r['id'],
                'exam_context_id': r['exam_context_id'],
                'exam_name': r['exam_name'],
                'category_key': r['category_key'],
                'category_label': r['category_label'],
                'subject_id': r['subject_node_id'],
                'subject_name': r['subject_name'],
                'subject_path': (self._subject_path_label(r['subject_node_id'])
                                 if not stale else r['subject_name']),
                'stale': stale,
                'updated_at': r['updated_at'],
            })
        return out

    def _mapping_row(self, source_id: int, exam_context_id: int,
                     key: str) -> Optional[Dict[str, Any]]:
        row = self.fetchone(
            "SELECT category_key, category_label, subject_node_id"
            " FROM bank_category_subjects WHERE question_source_id = ?"
            " AND exam_context_id = ? AND category_key = ?",
            (source_id, exam_context_id, key))
        return dict(row) if row else None

    def bank_mapping_rows(self, source_id: int, exam_context_id: int,
                          keys) -> Dict[str, Optional[Dict[str, Any]]]:
        """``{key: row or None}`` for ``keys``, as they are now: what a
        proposal captures before it writes, and what undo compares."""
        return {k: self._mapping_row(source_id, exam_context_id, k)
                for k in sorted(set(keys))}

    def set_bank_category_subjects(
        self, source_id: int, exam_context_id: int, items: List[Dict[str, Any]],
    ) -> List[Dict[str, Any]]:
        """Remember each item's category -> subject on this bank and exam.

        ``items`` are ``{"category": text or [text, ...], "subject_id": id}``.
        An upsert: a category already remembered is pointed at the new
        subject. The subject must be active and in this exam. Returns what
        was written, each with the subject it pointed at before (or None).
        """
        self._owned_bank(source_id)
        exam_name = self._owned_exam_name(exam_context_id)
        if not isinstance(items, (list, tuple)):
            raise ValidationError("The mappings to remember must be a list.")
        planned: Dict[str, Dict[str, Any]] = {}
        for item in items:
            if not isinstance(item, dict):
                raise ValidationError("Each mapping is a category and a subject.")
            if item.get('category_key') is not None and item.get('category') is None:
                # An existing mapping addressed by its key (Settings): its
                # parts are the stored label's, so a joined label longer than
                # one part's limit is not refused (review of PR #1076, 6).
                stored = self._mapping_row(source_id, exam_context_id,
                                           str(item['category_key']))
                if stored is None:
                    raise ValidationError(
                        "WIMI remembers nothing for that category on this bank and exam.")
                parts = stored['category_label'].split(' › ')
            else:
                parts = self.bank_category_parts(item.get('category'))
            if not parts:
                raise ValidationError("A mapping needs the bank's category.")
            if any(len(p) > self.MAX_CATEGORY_PART_CHARS for p in parts):
                raise ValidationError(
                    f"A bank category is longer than "
                    f"{self.MAX_CATEGORY_PART_CHARS} characters.")
            key = self.bank_category_key(parts)
            if len(key) > 500:
                raise ValidationError("A bank category is too long to remember.")
            sid = item.get('subject_id')
            if isinstance(sid, bool) or not isinstance(sid, int):
                raise ValidationError(
                    f"The subject for {self.bank_category_label(parts)} must be an id.")
            subject = self.fetchone(
                "SELECT name, status, exam_context FROM subject_nodes WHERE id = ?",
                (sid,))
            if subject is None or subject['status'] != 'active':
                raise ValidationError(f"There is no active subject {sid}.")
            if subject['exam_context'] != exam_name:
                raise ValidationError(
                    f"{subject['name']} is not a subject of {exam_name}.")
            planned[key] = {'category_key': key,
                            'category_label': self.bank_category_label(parts),
                            'subject_id': sid}
        written = []
        with self.transaction():
            for key, item in planned.items():
                before = self._mapping_row(source_id, exam_context_id, key)
                self.execute(
                    "INSERT INTO bank_category_subjects (question_source_id,"
                    " exam_context_id, category_key, category_label,"
                    " subject_node_id) VALUES (?, ?, ?, ?, ?)"
                    " ON CONFLICT (question_source_id, exam_context_id, category_key)"
                    " DO UPDATE SET subject_node_id = excluded.subject_node_id,"
                    " category_label = excluded.category_label,"
                    " updated_at = CURRENT_TIMESTAMP",
                    (source_id, exam_context_id, key, item['category_label'],
                     item['subject_id']))
                written.append({**item, 'before_subject_id':
                                before['subject_node_id'] if before else None})
        return written

    def remove_bank_category_subjects(self, source_id: int, exam_context_id: int,
                                      categories) -> int:
        """Forget the named categories on this bank and exam. ``categories``
        are keys or labels (either is normalised to the key). Returns how
        many were removed."""
        self._owned_bank(source_id)
        self._owned_exam_name(exam_context_id)
        keys = sorted({self.bank_category_key(c) for c in categories or []} - {""})
        removed = 0
        with self.transaction():
            for key in keys:
                removed += self.execute(
                    "DELETE FROM bank_category_subjects WHERE question_source_id = ?"
                    " AND exam_context_id = ? AND category_key = ?",
                    (source_id, exam_context_id, key)).rowcount
        return removed

    def restore_bank_category_subjects(
        self, source_id: int, exam_context_id: int,
        before: Dict[str, Optional[Dict[str, Any]]],
        written: Dict[str, Optional[int]],
    ) -> List[str]:
        """Undo: put each key back as ``before`` held it, but only where the
        row still holds what was written (``written[key]`` is the subject
        id written, or None for a removal). A key changed since is left and
        named. Returns the notes."""
        notes = []
        with self.transaction():
            for key, wrote in sorted(written.items()):
                now = self._mapping_row(source_id, exam_context_id, key)
                now_subject = now['subject_node_id'] if now else None
                if now_subject != wrote:
                    label = (now or (before or {}).get(key) or {}).get('category_label', key)
                    notes.append(
                        f"WIMI kept what it remembers for “{label}”: it was "
                        f"changed after you accepted.")
                    continue
                old = (before or {}).get(key)
                self.execute(
                    "DELETE FROM bank_category_subjects WHERE question_source_id = ?"
                    " AND exam_context_id = ? AND category_key = ?",
                    (source_id, exam_context_id, key))
                if old is not None and self.fetchone(
                        "SELECT 1 FROM subject_nodes WHERE id = ?",
                        (old['subject_node_id'],)):
                    self.execute(
                        "INSERT INTO bank_category_subjects (question_source_id,"
                        " exam_context_id, category_key, category_label,"
                        " subject_node_id) VALUES (?, ?, ?, ?, ?)",
                        (source_id, exam_context_id, key, old['category_label'],
                         old['subject_node_id']))
        return notes

    # -- the results format (m050), per (bank, exam) ---------------------
    #
    # Owner, #831 comment 14474: a bank's table may read differently on two
    # exams, so a format belongs to the (bank, exam) pair. A format confirmed
    # on another exam can be COPIED onto this one (the linking offer, and
    # Settings); the category -> subject mappings are never copied.

    @staticmethod
    def _format_from_row(row) -> Dict[str, Any]:
        import json
        try:
            columns = json.loads(row['category_columns'] or '[]')
        except ValueError:
            columns = []
        if not isinstance(columns, list):
            columns = []
        return {'result_column': row['result_column'],
                'category_columns': [str(c) for c in columns],
                'question_id_column': row['question_id_column'],
                'updated_at': row['updated_at']}

    def get_bank_result_format(self, source_id: int,
                               exam_context_id: int) -> Optional[Dict[str, Any]]:
        """The format this bank's results were last confirmed in on this
        exam, or None."""
        self._owned_bank(source_id)
        row = self.fetchone(
            "SELECT result_column, category_columns, question_id_column, updated_at"
            " FROM bank_result_formats WHERE question_source_id = ?"
            " AND exam_context_id = ?", (source_id, exam_context_id))
        return self._format_from_row(row) if row is not None else None

    def get_bank_result_formats(self, source_id: int) -> List[Dict[str, Any]]:
        """Every exam this bank has a confirmed format on, by exam name:
        ``[{exam_context_id, exam_name, format}]``."""
        self._owned_bank(source_id)
        rows = self.fetchall(
            "SELECT f.exam_context_id, ec.exam_name, f.result_column,"
            " f.category_columns, f.question_id_column, f.updated_at"
            " FROM bank_result_formats f JOIN exam_contexts ec"
            " ON ec.id = f.exam_context_id"
            " WHERE f.question_source_id = ? AND ec.user_id = ?"
            " ORDER BY ec.exam_name, f.exam_context_id", (source_id, self.user_id))
        return [{'exam_context_id': r['exam_context_id'], 'exam_name': r['exam_name'],
                 'format': self._format_from_row(r)} for r in rows]

    def normalise_bank_result_format(self, fmt: Any) -> Dict[str, Any]:
        """``fmt`` checked and tidied: ``result_column`` (required),
        ``category_columns`` (0 to 4) and ``question_id_column`` (or None).
        Raises ``ValidationError`` with a sentence."""
        if not isinstance(fmt, dict):
            raise ValidationError(
                "The results format names the result column and the category columns.")

        def column(value, label, required):
            if value is None or (isinstance(value, str) and not value.strip()):
                if required:
                    raise ValidationError(f"{label} is required.")
                return None
            if not isinstance(value, str):
                raise ValidationError(f"{label} must be a column name.")
            clean = " ".join(value.split())
            if len(clean) > self.MAX_COLUMN_CHARS:
                raise ValidationError(
                    f"{label} is longer than {self.MAX_COLUMN_CHARS} characters.")
            return clean

        result_column = column(fmt.get('result_column'),
                               "The column the result is read from", True)
        raw = fmt.get('category_columns') or []
        if isinstance(raw, str):
            raw = [raw]
        if not isinstance(raw, (list, tuple)):
            raise ValidationError("The category columns are a list of column names.")
        cats: List[str] = []
        for value in raw:
            name = column(value, "A category column", False)
            if name and name.casefold() not in {c.casefold() for c in cats}:
                cats.append(name)
        if len(cats) > self.MAX_CATEGORY_COLUMNS:
            raise ValidationError(
                f"At most {self.MAX_CATEGORY_COLUMNS} category columns can be read.")
        return {'result_column': result_column, 'category_columns': cats,
                'question_id_column': column(fmt.get('question_id_column'),
                                             "The question id column", False)}

    @staticmethod
    def bank_formats_equal(a: Optional[Dict[str, Any]],
                           b: Optional[Dict[str, Any]]) -> bool:
        """Whether two formats read the same columns (case aside)."""
        if a is None or b is None:
            return a is None and b is None

        def norm(f):
            return ((f.get('result_column') or '').casefold(),
                    tuple(c.casefold() for c in f.get('category_columns') or []),
                    (f.get('question_id_column') or '').casefold())
        return norm(a) == norm(b)

    def set_bank_result_format(self, source_id: int, exam_context_id: int,
                               fmt: Dict[str, Any]) -> Dict[str, Any]:
        """Remember the format this bank's results are read in on this exam."""
        import json
        self._owned_bank(source_id)
        self._owned_exam_name(exam_context_id)
        clean = self.normalise_bank_result_format(fmt)
        with self.transaction():
            self.execute(
                "INSERT INTO bank_result_formats (question_source_id, exam_context_id,"
                " result_column, category_columns, question_id_column)"
                " VALUES (?, ?, ?, ?, ?)"
                " ON CONFLICT (question_source_id, exam_context_id) DO UPDATE SET"
                " result_column = excluded.result_column,"
                " category_columns = excluded.category_columns,"
                " question_id_column = excluded.question_id_column,"
                " updated_at = CURRENT_TIMESTAMP",
                (source_id, exam_context_id, clean['result_column'],
                 json.dumps(clean['category_columns']), clean['question_id_column']))
        return clean

    def copy_bank_result_format(self, source_id: int, from_exam_id: int,
                                to_exam_id: int) -> Dict[str, Any]:
        """Copy the bank's format from one exam onto another (the format
        only: never a category -> subject mapping). Replaces a format the
        target already has. Raises ``ValidationError`` when the source exam
        has none."""
        if from_exam_id == to_exam_id:
            raise ValidationError("Choose another exam to copy the format to.")
        fmt = self.get_bank_result_format(source_id, from_exam_id)
        if fmt is None:
            raise ValidationError(
                f"This bank has no confirmed results format on "
                f"{self._owned_exam_name(from_exam_id)}.")
        return self.set_bank_result_format(source_id, to_exam_id, fmt)

    def forget_bank_result_format(self, source_id: int, exam_context_id: int) -> bool:
        """Forget the bank's format on this exam: its next block asks again."""
        self._owned_bank(source_id)
        with self.transaction():
            return bool(self.execute(
                "DELETE FROM bank_result_formats WHERE question_source_id = ?"
                " AND exam_context_id = ?", (source_id, exam_context_id)).rowcount)

    def restore_bank_result_format(self, source_id: int, exam_context_id: int,
                                   before: Optional[Dict[str, Any]],
                                   written: Optional[Dict[str, Any]]) -> List[str]:
        """Undo a format write, unless it was changed since. Returns notes."""
        try:
            now = self.get_bank_result_format(source_id, exam_context_id)
        except ValidationError:
            return []
        if not self.bank_formats_equal(now, written):
            return ["WIMI kept the bank's remembered results format: it was "
                    "changed after you accepted."]
        if before is None:
            self.forget_bank_result_format(source_id, exam_context_id)
        else:
            self.set_bank_result_format(source_id, exam_context_id, before)
        return []

    def get_bank_memory(self, source_id: int) -> Dict[str, Any]:
        """Everything WIMI remembers about one bank, for Settings ->
        Question banks: its results format on each exam and its mappings on
        every exam, and the exams it could be copied to."""
        bank = self._owned_bank(source_id)
        exams = [{'id': r['id'], 'exam_name': r['exam_name']} for r in self.fetchall(
            "SELECT id, exam_name FROM exam_contexts WHERE user_id = ?"
            " ORDER BY exam_name", (self.user_id,))]
        return {'question_source_id': source_id,
                'source_name': bank['source_name'],
                'formats': self.get_bank_result_formats(source_id),
                'exams': exams,
                'mappings': self.get_bank_category_subjects(source_id)}

    def bank_format_import_offer(self, source_id: int,
                                 exam_context_id: int) -> Dict[str, Any]:
        """What linking this bank to this exam may offer (#831, owner comment
        14474): the bank's confirmed formats on OTHER exams, when this exam
        has none. ``{"offer": bool, "formats": [...]}``; an empty offer when
        the exam already has a format or no other exam does."""
        self._owned_exam_name(exam_context_id)
        if self.get_bank_result_format(source_id, exam_context_id) is not None:
            return {'offer': False, 'formats': []}
        others = [f for f in self.get_bank_result_formats(source_id)
                  if f['exam_context_id'] != exam_context_id]
        return {'offer': bool(others), 'formats': others}
