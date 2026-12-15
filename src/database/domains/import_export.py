"""WIMI Import/Export database operations."""

from datetime import date
from typing import Any, Dict, List, Optional


class ImportExportMixin:
    """Mixin for import/export operations. Composed into UserDatabase."""

    # ==================== Session import (#1107) ====================

    def import_session_questions(
        self,
        exam_context_id: int,
        questions: List[Dict[str, Any]],
        field_mappings: List[Dict[str, Any]],
        *,
        question_source_id: Optional[int] = None,
        session_name: Optional[str] = None,
        date_encountered: Any = None,
        session_duration_minutes: Any = None,
        session_kind: Optional[str] = None,
        all_or_nothing: bool = False,
        assistant_review: bool = False,
    ) -> Dict[str, Any]:
        """Make ONE new review session holding one entry per question.

        The single writer of the session import (#1107): Session Setup's
        *Import Session* wizard (through ``executeSessionImport``) and an
        accepted ``import.session`` proposal both call it, so the two can
        never import the same file differently. The file format is
        ``docs/examples/session_import_format.md``.

        * The session is always new, on ``exam_context_id``, and is a
          ``logged`` session counted from its entries (#831 Wave 2): a
          question that fails to import leaves no typed slot behind.
        * Each question is flattened (``answer_choices``, ``anki_cards``)
          and mapped by ``field_mappings`` onto an entry. Every entry is a
          question the student got wrong (``is_correct`` false, #831) and
          carries no subject and no error type, so each is a draft until the
          student finishes it (#12, #462).
        * With ``all_or_nothing`` false (the wizard), a question that cannot
          be saved is reported in ``errors`` and the rest are imported. With
          it true (a proposal), the first such question raises
          ``ValidationError`` and nothing is imported.

        ``assistant_review`` (#1117) is true when an assistant's
        ``import.session`` proposal is the caller: every entry is then a
        draft for the student to go through, whatever it contains.

        Images are not handled here: they are files beside the JSON, and
        the media store is the application's. The wizard's bridge slot
        attaches them afterwards using ``entries``.

        Returns ``{session, entries: [(question_index, entry)], errors,
        total_questions}``.
        """
        from ..exceptions import ValidationError
        from ..session_import import (
            apply_field_mappings, flatten_question_fields, normalise_duration,
        )

        if not questions:
            raise ValidationError("No questions found in JSON file")
        if isinstance(date_encountered, str):
            date_encountered = date.fromisoformat(date_encountered) if date_encountered else None
        duration = normalise_duration(session_duration_minutes)

        entries: List[tuple] = []
        errors: List[str] = []
        with self.transaction():
            session = self.create_review_session(
                exam_context_id=exam_context_id,
                question_source_id=question_source_id,
                session_name=session_name,
                date_encountered=date_encountered,
                # #831 Wave 2 (owner): an imported session is a new one,
                # counted from its entries.
                total_questions=None,
                total_incorrect=None,
                totals_source='logged',
                session_duration_minutes=duration,
                # #998: the kind chosen in the import panel; absent is
                # unspecified.
                session_kind=session_kind,
            )
            for idx, question in enumerate(questions):
                try:
                    with self.transaction():
                        if not isinstance(question, dict):
                            raise ValidationError("a question must be an object")
                        entry_data = apply_field_mappings(
                            flatten_question_fields(question), field_mappings)
                        entry = self.create_question_entry(
                            review_session_id=session.id,
                            user_answer=entry_data.get('user_answer', ''),
                            correct_answer=entry_data.get('correct_answer', ''),
                            question_id=entry_data.get('question_id'),
                            perceived_difficulty=entry_data.get('perceived_difficulty'),
                            time_spent_seconds=entry_data.get('time_spent_seconds'),
                            reflection=entry_data.get('reflection'),
                            explanation=entry_data.get('explanation'),
                            notes=entry_data.get('notes'),
                            # #831: every imported row is a question the
                            # student got wrong (the scraper imports mistakes).
                            is_correct=False,
                            assistant_review=assistant_review,
                        )
                    entries.append((idx, entry))
                except Exception as entry_e:  # noqa: BLE001 - reported per question
                    if all_or_nothing:
                        raise ValidationError(
                            f"Question {idx + 1}: {entry_e}") from entry_e
                    errors.append(f'Question {idx+1}: {entry_e}')
        return {
            'session': session,
            'entries': entries,
            'errors': errors,
            'total_questions': len(questions),
        }

    def get_saved_delimiters(self) -> List[dict]:
        """Get all saved delimiters ordered by sort_order."""
        rows = self.fetchall(
            "SELECT * FROM saved_delimiters ORDER BY sort_order, id"
        )
        return [dict(row) for row in rows]

    def create_saved_delimiter(self, name: str, value: str, hotkey: str = None) -> dict:
        """
        Create a new saved delimiter.

        Args:
            name: Display name for the delimiter
            value: The delimiter string value
            hotkey: Optional hotkey trigger string

        Returns:
            Created delimiter as dict
        """
        row = self.fetchone(
            "SELECT COALESCE(MAX(sort_order), -1) + 1 as next_order FROM saved_delimiters"
        )
        next_order = row['next_order'] if row else 0

        with self.transaction():
            self.execute("""
                INSERT INTO saved_delimiters (name, value, hotkey, sort_order)
                VALUES (?, ?, ?, ?)
            """, (name, value, hotkey, next_order))

        delimiter_id = self.fetchone("SELECT last_insert_rowid() as id")['id']
        result = self.fetchone("SELECT * FROM saved_delimiters WHERE id = ?", (delimiter_id,))
        return dict(result)

    def delete_saved_delimiter(self, delimiter_id: int) -> bool:
        """
        Delete a saved delimiter.

        Args:
            delimiter_id: Delimiter ID

        Returns:
            True if deleted
        """
        with self.transaction():
            self.execute("DELETE FROM saved_delimiters WHERE id = ?", (delimiter_id,))
        return True

    # ==================== Import Mapping Profiles ====================

    def get_import_mapping_profiles(self) -> List[dict]:
        """Get all import mapping profiles ordered by name."""
        rows = self.fetchall(
            "SELECT * FROM import_mapping_profiles ORDER BY profile_name"
        )
        return [dict(row) for row in rows]

    def create_import_mapping_profile(self, profile_name: str, source_type: str, field_mappings: str) -> dict:
        """
        Create a new import mapping profile.

        Args:
            profile_name: Display name for the profile
            source_type: Source type identifier (e.g., 'amboss', 'uworld', 'custom')
            field_mappings: JSON string of field mappings

        Returns:
            Created profile as dict
        """
        with self.transaction():
            self.execute("""
                INSERT INTO import_mapping_profiles (profile_name, source_type, field_mappings)
                VALUES (?, ?, ?)
            """, (profile_name, source_type, field_mappings))

        profile_id = self.fetchone("SELECT last_insert_rowid() as id")['id']
        result = self.fetchone("SELECT * FROM import_mapping_profiles WHERE id = ?", (profile_id,))
        return dict(result)

    def update_import_mapping_profile(self, profile_id: int, profile_name: str = None,
                                       source_type: str = None, field_mappings: str = None) -> dict:
        """
        Update an import mapping profile.

        Args:
            profile_id: Profile ID
            profile_name: New profile name (optional)
            source_type: New source type (optional)
            field_mappings: New field mappings JSON (optional)

        Returns:
            Updated profile as dict
        """
        updates = []
        params = []
        if profile_name is not None:
            updates.append("profile_name = ?")
            params.append(profile_name)
        if source_type is not None:
            updates.append("source_type = ?")
            params.append(source_type)
        if field_mappings is not None:
            updates.append("field_mappings = ?")
            params.append(field_mappings)

        if not updates:
            result = self.fetchone("SELECT * FROM import_mapping_profiles WHERE id = ?", (profile_id,))
            return dict(result) if result else None

        updates.append("updated_at = CURRENT_TIMESTAMP")
        params.append(profile_id)

        with self.transaction():
            self.execute(
                f"UPDATE import_mapping_profiles SET {', '.join(updates)} WHERE id = ?",
                tuple(params)
            )

        result = self.fetchone("SELECT * FROM import_mapping_profiles WHERE id = ?", (profile_id,))
        return dict(result) if result else None

    def delete_import_mapping_profile(self, profile_id: int) -> bool:
        """
        Delete an import mapping profile.

        Args:
            profile_id: Profile ID

        Returns:
            True if deleted
        """
        with self.transaction():
            self.execute("DELETE FROM import_mapping_profiles WHERE id = ?", (profile_id,))
        return True
