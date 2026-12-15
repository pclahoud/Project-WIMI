"""WIMI shared serialization helpers for bridge mixins."""


class SerializerMixin:
    """Shared serialization methods. Composed into DatabaseBridge."""

    def _get_media_data_url(self, entry_id: int, file_uuid: str, thumbnail: bool = False) -> str:
        """
        Get a data URL for media (base64-encoded for direct embedding).

        Args:
            entry_id: Question entry ID
            file_uuid: File UUID
            thumbnail: Whether to get thumbnail or full image

        Returns:
            Data URL string (data:mime/type;base64,...)
        """
        if not hasattr(self, 'media_manager') or not self.media_manager:
            return ''

        try:
            if thumbnail:
                return self.media_manager.get_thumbnail_as_base64(entry_id, file_uuid) or ''
            else:
                return self.media_manager.get_file_as_base64(entry_id, file_uuid) or ''
        except Exception as e:
            self._log_error(
                f"Error getting media data URL: {e}",
                {
                    'entry_id': entry_id,
                    'file_uuid': file_uuid,
                    'thumbnail': thumbnail,
                },
            )
            return ''

    def _serialize_question_entry(self, entry) -> dict:
        """Serialize a QuestionEntry to a dictionary."""
        # Per-mapping parent-context lookup. POLYHIERARCHY_MIGRATION §3.3 /
        # §5.4: ``entry_subject_mappings.primary_parent_id`` records which
        # parent the entry rolls up through; surfacing it here lets the
        # question-entry form's "Tag context" pill round-trip on reload
        # (§7.3) without an extra bridge call per subject.
        primary_parent_contexts: dict = {}
        if entry.id is not None and getattr(self, 'user_db', None) is not None:
            try:
                rows = self.user_db.fetchall(
                    "SELECT subject_node_id, primary_parent_id "
                    "FROM entry_subject_mappings "
                    "WHERE question_entry_id = ? AND mapping_type = 'primary'",
                    (entry.id,),
                )
                primary_parent_contexts = {
                    r['subject_node_id']: r['primary_parent_id']
                    for r in rows
                }
            except Exception:
                primary_parent_contexts = {}

        return {
            'id': entry.id,
            'review_session_id': entry.review_session_id,
            'entry_order': entry.entry_order,
            'question_id': entry.question_id,
            'user_answer': entry.user_answer,
            'correct_answer': entry.correct_answer,
            'perceived_difficulty': entry.perceived_difficulty,
            'time_spent_seconds': entry.time_spent_seconds,
            'reflection': entry.reflection,
            'explanation': entry.explanation,
            'notes': entry.notes,
            'reflection_json': entry.reflection_json,
            'explanation_json': entry.explanation_json,
            'notes_json': entry.notes_json,
            'is_draft': entry.is_draft,
            'is_correct': entry.is_correct,
            # #1117: an assistant's entry, not yet gone through.
            'assistant_review': entry.assistant_review,
            'draft_missing_fields': entry.draft_missing_fields,
            'created_at': entry.created_at,
            'updated_at': entry.updated_at,
            'completed_at': entry.completed_at,
            'primary_subjects': [{
                'id': s.id,
                'name': s.name,
                'level_type': s.level_type,
                'primary_parent_id': primary_parent_contexts.get(s.id),
            } for s in (entry.primary_subjects or [])],
            'secondary_subjects': [{
                'id': s.id,
                'name': s.name,
                'level_type': s.level_type
            } for s in (entry.secondary_subjects or [])],
            'tags': [{
                'id': t.id,
                'name': t.tag_name,
                'color': t.color_hex
            } for t in (entry.tags or [])],
            'media': [{
                'id': m.id,
                'file_uuid': m.file_uuid,
                'original_filename': m.original_filename,
                'user_filename': m.user_filename,
                'caption': m.caption,
                'entry_count': self._media_entry_count(m.id),
                'mime_type': m.mime_type,
                'sort_order': m.sort_order,
                'dimension_id': m.dimension_id,
                'thumbnail_url': self._get_media_data_url(entry.id, m.file_uuid, thumbnail=True),
                'full_url': self._get_media_data_url(entry.id, m.file_uuid, thumbnail=False)
            } for m in (entry.media or [])],
            'notes_list': [
                self._serialize_entry_note(n) for n in (entry.notes_list or [])
            ]
        }

    def _serialize_entry_note(self, note) -> dict:
        """Serialize an EntryNote object to a dictionary.

        ``attachment_count`` is computed by the DB layer (number of rows
        in ``entry_note_attachments`` referencing this note) and attached
        dynamically to the EntryNote instance — see
        ``_get_entry_notes`` in ``database/domains/_base.py``. Code paths
        that build EntryNote objects without going through that helper
        (e.g. ``add_entry_note`` returning a freshly-inserted row) will
        not have it, so we default to 1 (the originating attachment).

        ``question_entry_id`` is **absent, not null, for a free note** (#848:
        a note on no entry, m036). Same convention as
        ``path_omitted_ancestors`` (#301) and the deep dive's
        ``dimension_id`` (#314): a key a page tests with ``in`` or ``??``
        rather than one it has to compare against ``null``.
        """
        data = {
            'id': note.id,
            'content_html': note.content_html,
            'content_json': note.content_json,
            'sort_order': note.sort_order,
            'linked_subject_ids': note.linked_subject_ids or [],
            'is_general': note.is_general,
            'is_migrated': note.is_migrated,
            'attachment_count': getattr(note, 'attachment_count', 1),
            'created_at': note.created_at.isoformat() if note.created_at else None,
            'updated_at': note.updated_at.isoformat() if note.updated_at else None
        }
        if note.question_entry_id is not None:
            data['question_entry_id'] = note.question_entry_id
        return data

    def _media_entry_count(self, media_id) -> int:
        """How many entries an image is on (#1031): the caption dialog says
        so, because one caption is shared by all of them. ``0`` when there
        is no database, so a count never costs the student their image."""
        db = getattr(self, 'user_db', None)
        if not db:
            return 0
        return db.count_media_entries(media_id)

    def _serialize_entry_media(self, media) -> dict:
        """Serialize an EntryMedia object to a dictionary with URLs."""
        entry_id = media.question_entry_id
        # Exam context names for this media, rendered as a badge on each
        # attachment thumbnail (``entry_detail.js`` / ``detail.css``) and as
        # a label on each image-browser card (``image_browser.js`` /
        # ``media.css``). Plural because one media row can attach to many
        # entries across exams, which is why both consumers ``join(', ')``.
        #
        # This selected ``ec.name`` until #200. ``exam_contexts`` has no
        # such column -- it is ``exam_name`` and no migration adds one --
        # so the statement raised on every call, the bare ``except
        # Exception: pass`` below swallowed it, and ``exam_names`` was
        # ALWAYS empty. Both surfaces above were therefore built, styled
        # and never once displayed, and an empty list reads as "this media
        # belongs to no exam" rather than as a failure.
        #
        # ``AS name`` is not decoration. #200 describes the fix as "one
        # character", and a one-character fix is still broken:
        # ``sqlite3.Row`` raises ``IndexError`` for a key it does not
        # carry, so renaming the column alone moves the failure into the
        # comprehension below, where the same handler swallows it and the
        # result is an empty list again -- identical symptom, obviously
        # correct diff. The alias keeps the projection and the read
        # agreeing in one place.
        exam_names = []
        if hasattr(self, 'user_db') and self.user_db:
            try:
                rows = self.user_db.fetchall("""
                    SELECT DISTINCT ec.exam_name AS name FROM entry_media_mapping emm
                    JOIN question_entries qe ON emm.question_entry_id = qe.id
                    JOIN review_sessions rs ON qe.review_session_id = rs.id
                    JOIN exam_contexts ec ON rs.exam_context_id = ec.id
                    WHERE emm.media_id = ?
                """, (media.id,))
                exam_names = [r['name'] for r in rows]
            except Exception as exc:  # noqa: BLE001
                # Still caught broadly, and still non-fatal: the badge is a
                # nicety and the image is not, so a lookup failure must not
                # cost the student their attachment (#139's reasoning).
                # But it says so now -- the silence is what let a wrong
                # column name live in a query that runs on every entry
                # open.
                #
                # WARNING, not ERROR: the payload remains useful, and
                # WARNING-and-above deduplicates within 300 s by
                # category:message, so a six-attachment entry logs once
                # rather than six times.
                logger = getattr(self, 'error_logger', None)
                if logger is not None:
                    logger.warning(
                        f'Could not look up exam names for media: {exc}',
                        context={'media_id': media.id, 'entry_id': entry_id},
                    )

        return {
            'id': media.id,
            'question_entry_id': entry_id,
            # #1153 Wave 2: this image's place on the entry being listed
            # (entry_media_mapping.id), which an assistant's add or attach
            # marks as ``("entry_media", mapping_id)``. Only
            # ``get_entry_media_list`` knows which entry is being listed, so
            # any other read (a search, one image's update) carries None.
            'mapping_id': getattr(media, 'mapping_id', None),
            'file_uuid': media.file_uuid,
            'original_filename': media.original_filename,
            'user_filename': media.user_filename,
            'caption': media.caption,
            'entry_count': self._media_entry_count(media.id),
            'mime_type': media.mime_type,
            'file_size': media.file_size_bytes,
            'sort_order': media.sort_order,
            'dimension_id': media.dimension_id,
            'linked_subject_ids': media.linked_subject_ids or [],
            'exam_names': exam_names,
            'thumbnail_url': self._get_media_data_url(entry_id, media.file_uuid, thumbnail=True),
            'full_url': self._get_media_data_url(entry_id, media.file_uuid, thumbnail=False)
        }

    def _subject_node_to_dict(self, node) -> dict:
        """
        Convert a SubjectNode to a dictionary for JSON serialization.
        Includes all weight-related fields.
        """
        return {
            'id': node.id,
            'name': node.name,
            'exam_context': node.exam_context,
            'level_type': node.level_type,
            'parent_id': node.parent_id,
            'sort_order': node.sort_order,
            'exam_weight_low': node.exam_weight_low,
            'exam_weight_high': node.exam_weight_high,
            'exam_source': node.exam_source,
            'relative_weight': node.relative_weight,
            'weight_source': node.weight_source,
            'weight_locked': node.weight_locked,
            'has_absolute_weight': node.has_absolute_weight,
            'has_weight_range': node.has_weight_range,
            'has_relative_weight': node.has_relative_weight,
            'weight_midpoint': node.weight_midpoint,
            'weight_display': node.weight_display,
            'is_official_weight': node.is_official_weight,
            'can_edit_weight': node.can_edit_weight,
            'status': node.status
        }

    def _get_subject_mistake_buckets(self, exam_context_id: int,
                                     session_kind=None,
                                     include_correct: bool = False) -> dict:
        """Mistake counts per subject, split by the parent context chosen.

        Returns ``{subject_id: {primary_parent_id_or_None: count}}``.

        The nesting is the point. A subject in a polyhierarchy is drawn
        at several positions in the tree, and ``POLYHIERARCHY_MIGRATION``
        §5.4 says an entry belongs at all of them or exactly one,
        depending on whether the student disambiguated it:

        * ``None`` bucket — never disambiguated, so it rolls up through
          every parent (OMOP non-additivity, §5.3).
        * ``parent_id`` bucket — the student chose that parent, so it
          belongs only at that position.

        This used to return ``{subject_id: count}``, which threw the
        context away before the caller could use it. The caller then
        attached the same total to every position, so one mistake on a
        subject with N parents rendered as N mistakes — worst on exactly
        the cross-cutting, high-yield topics, and attributed to branches
        the student had explicitly excluded.

        Pair with :meth:`_position_mistake_count`, which does the
        lookup; callers should not reach into the nesting themselves.

        Mistakes only unless ``include_correct`` (#831, the By Subject
        card's *Include correct answers* switch).
        """
        query = """
            SELECT esm.subject_node_id, esm.primary_parent_id,
                   COUNT(DISTINCT qe.id) as count
            FROM question_entries qe
            JOIN review_sessions rs ON qe.review_session_id = rs.id
            JOIN entry_subject_mappings esm ON qe.id = esm.question_entry_id
            WHERE rs.exam_context_id = ? AND rs.user_id = ? AND esm.mapping_type = 'primary'
              {kind}{correct}
            GROUP BY esm.subject_node_id, esm.primary_parent_id
        """
        # #998: the dashboard's Session kind filter; None filters nothing.
        kind_sql, kind_params = self.user_db.session_kind_condition(session_kind)
        query = query.replace('{kind}', f'AND {kind_sql}' if kind_sql else '')
        query = query.replace('{correct}',
                              self.user_db.correct_and(include_correct))
        rows = self.user_db.fetchall(
            query, (exam_context_id, self.user_db.user_id, *kind_params))
        buckets: dict = {}
        for row in rows:
            buckets.setdefault(row['subject_node_id'], {})[
                row['primary_parent_id']
            ] = row['count']
        return buckets

    @staticmethod
    def _position_mistake_count(buckets: dict, subject_id: int,
                                parent_id) -> int:
        """Mistakes to draw for ``subject_id`` *at this position*.

        ``parent_id`` is the parent the subject is being rendered under
        (``None`` at a root). Sums the undisambiguated bucket, which
        belongs at every position, with the bucket the student pinned to
        this particular parent.

        ``primary_parent_id`` always names a *direct* parent of the
        subject (the pill writes it from ``getEdgesForChild``), so
        comparing against the rendering position's direct parent is the
        whole test -- no ancestor walk needed.
        """
        by_parent = buckets.get(subject_id)
        if not by_parent:
            return 0
        # The undisambiguated bucket belongs at every position.
        count = by_parent.get(None, 0)
        # ...and it is keyed by None, which is also what parent_id is at a
        # root. Guard, or a root subject counts that bucket twice.
        if parent_id is not None:
            count += by_parent.get(parent_id, 0)
        return count
