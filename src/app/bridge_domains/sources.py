"""WIMI Question Source bridge operations."""
import json

from PyQt6.QtCore import pyqtSlot

from app.bridge_test_instrumentation import instrumented_slot

from ..bridge_helpers import serialize_response


class SourceBridgeMixin:
    """Bridge mixin for question source operations. Composed into DatabaseBridge."""

    @pyqtSlot(str, result=str)
    @instrumented_slot
    def createQuestionSource(self, source_data_json: str) -> str:
        """
        Create a new question source.

        Args:
            source_data_json: JSON string with source data

        Returns:
            JSON response with created source
        """
        if not self.user_db:
            return serialize_response(False, error='No user database connected')

        try:
            data = json.loads(source_data_json)

            # ``exam_ids`` lists the bank on those exams (#989). A caller that
            # still sends ``exam_context`` (an exam name) gets that exam.
            source = self.user_db.create_question_source(
                source_name=data['source_name'],
                source_type=data.get('source_type', 'other'),
                exam_context=data.get('exam_context'),
                description=data.get('description'),
                url=data.get('url'),
                total_questions=data.get('total_questions'),
                exam_ids=data.get('exam_ids'),
            )

            return serialize_response(True, data={
                'id': source.id,
                'user_id': source.user_id,
                'source_name': source.source_name,
                'source_type': source.source_type,
                'description': source.description,
                'url': source.url,
                'total_questions': source.total_questions,
                'is_active': source.is_active,
                'created_at': source.created_at,
                'exam_ids': list(source.exam_ids),
            })

        except Exception as e:
            self._log_error(
                f'Error creating question source: {e}',
                {
                    'source_data_json_len': len(source_data_json),
                    'source_data_json_preview': source_data_json[:200],
                },
            )
            return serialize_response(False, error=f'Failed to create source: {e}')

    @pyqtSlot(str, result=str)
    @instrumented_slot
    def getQuestionSources(self, exam_context: str = '') -> str:
        """
        Get question sources.

        Args:
            exam_context: Optional filter by exam NAME, resolved to its id.
                Pages use ``getQuestionSourcesForExam`` (#989); the name
                arity stays for callers that still send one.

        Returns:
            JSON response with list of sources
        """
        if not self.user_db:
            return serialize_response(False, error='No user database connected')

        try:
            sources = self.user_db.get_question_sources(
                exam_context=exam_context if exam_context else None
            )

            data = [{
                'id': s.id,
                'user_id': s.user_id,
                'source_name': s.source_name,
                'source_type': s.source_type,
                'description': s.description,
                'url': s.url,
                'total_questions': s.total_questions,
                'is_active': s.is_active,
                'created_at': s.created_at,
                'exam_ids': list(s.exam_ids),
            } for s in sources]

            return serialize_response(True, data=data)

        except Exception as e:
            self._log_error(
                f'Error getting question sources: {e}',
                {'exam_context': exam_context},
            )
            return serialize_response(False, error=f'Failed to get sources: {e}')

    @pyqtSlot(int, result=str)
    @instrumented_slot
    def getQuestionSourcesForExam(self, exam_context_id: int) -> str:
        """The banks listed on one exam (#989), each carrying ``exam_ids``.

        A separate name rather than an overload of ``getQuestionSources``:
        QWebChannel resolves overloads by argument count, and both take one.
        """
        if not self.user_db:
            return serialize_response(False, error='No user database connected')

        try:
            sources = self.user_db.get_question_sources(
                exam_context_id=exam_context_id)
            return serialize_response(True, data=[
                self._question_source_payload(s) for s in sources])
        except Exception as e:
            self._log_error(
                f'Error getting question sources for exam: {e}',
                {'exam_context_id': exam_context_id},
            )
            return serialize_response(False, error=f'Failed to get sources: {e}')

    @pyqtSlot(int, str, result=str)
    @instrumented_slot
    def setQuestionSourceExams(self, source_id: int, exam_ids_json: str) -> str:
        """Replace the exams a bank is listed on (#989). ``[]`` is allowed."""
        if not self.user_db:
            return serialize_response(False, error='No user database connected')

        try:
            exam_ids = json.loads(exam_ids_json)
            linked = self.user_db.set_question_source_exams(source_id, exam_ids)
            return serialize_response(True, data={'id': source_id,
                                                  'exam_ids': linked})
        except Exception as e:
            self._log_error(
                f'Error setting question source exams: {e}',
                {'source_id': source_id, 'exam_ids_json': exam_ids_json[:200]},
            )
            return serialize_response(False, error=f'Failed to save the exams: {e}')

    @pyqtSlot(int, int, result=str)
    @instrumented_slot
    def addQuestionSourceToExam(self, source_id: int, exam_context_id: int) -> str:
        """List an existing bank on one more exam (#989). Never copies it."""
        if not self.user_db:
            return serialize_response(False, error='No user database connected')

        try:
            linked = self.user_db.add_question_source_to_exam(
                source_id, exam_context_id)
            return serialize_response(True, data={'id': source_id,
                                                  'exam_ids': linked})
        except Exception as e:
            self._log_error(
                f'Error adding question source to exam: {e}',
                {'source_id': source_id, 'exam_context_id': exam_context_id},
            )
            return serialize_response(False, error=f'Failed to add the bank: {e}')

    @pyqtSlot(int, int, result=str)
    @instrumented_slot
    def removeQuestionSourceFromExam(self, source_id: int, exam_context_id: int) -> str:
        """Take a bank off one exam (#989). The bank and its other exams stay."""
        if not self.user_db:
            return serialize_response(False, error='No user database connected')

        try:
            linked = self.user_db.remove_question_source_from_exam(
                source_id, exam_context_id)
            return serialize_response(True, data={'id': source_id,
                                                  'exam_ids': linked})
        except Exception as e:
            self._log_error(
                f'Error removing question source from exam: {e}',
                {'source_id': source_id, 'exam_context_id': exam_context_id},
            )
            return serialize_response(False, error=f'Failed to remove the bank: {e}')

    @staticmethod
    def _question_source_payload(s) -> dict:
        return {
            'id': s.id,
            'user_id': s.user_id,
            'source_name': s.source_name,
            'source_type': s.source_type,
            'description': s.description,
            'url': s.url,
            'total_questions': s.total_questions,
            'is_active': s.is_active,
            'created_at': s.created_at,
            'exam_ids': list(s.exam_ids),
        }

    @pyqtSlot(int, str, result=str)
    @instrumented_slot
    def updateQuestionSource(self, source_id: int, updates_json: str) -> str:
        """
        Update a question source.

        Args:
            source_id: Source ID
            updates_json: JSON string with updates

        Returns:
            JSON response with updated source
        """
        if not self.user_db:
            return serialize_response(False, error='No user database connected')

        try:
            updates = json.loads(updates_json)
            source = self.user_db.update_question_source(source_id, **updates)

            return serialize_response(True, data={
                'id': source.id,
                'user_id': source.user_id,
                'source_name': source.source_name,
                'source_type': source.source_type,
                'description': source.description,
                'url': source.url,
                'total_questions': source.total_questions,
                'is_active': source.is_active,
                'created_at': source.created_at,
                'exam_ids': list(source.exam_ids),
            })

        except Exception as e:
            self._log_error(
                f'Error updating question source: {e}',
                {
                    'source_id': source_id,
                    'updates_json_len': len(updates_json),
                    'updates_json_preview': updates_json[:200],
                },
            )
            return serialize_response(False, error=f'Failed to update source: {e}')

    @pyqtSlot(int, result=str)
    @instrumented_slot
    def deleteQuestionSource(self, source_id: int) -> str:
        """
        Delete a question source (soft delete).

        Args:
            source_id: Source ID

        Returns:
            JSON response with delete result
        """
        if not self.user_db:
            return serialize_response(False, error='No user database connected')

        try:
            self.user_db.delete_question_source(source_id)
            return serialize_response(True, data={'id': source_id, 'deleted': True})

        except Exception as e:
            self._log_error(
                f'Error deleting question source: {e}',
                {'source_id': source_id},
            )
            return serialize_response(False, error=f'Failed to delete source: {e}')

    # ------------------------------------------------------------------
    # A bank's memory (#831 Wave 4): Settings -> Question banks lists what
    # WIMI remembers for each bank -- its results format and its category
    # -> subject mappings on each exam -- and corrects it here. These save
    # on their own, not through the page's flat save: the rows live in
    # bank_category_subjects and bank_result_formats, not user_preferences
    # (the Self-assessment panel's reason), so no control carries data-field.
    # ------------------------------------------------------------------

    @pyqtSlot(int, result=str)
    @instrumented_slot
    def getBankMemory(self, source_id: int) -> str:
        """The bank's remembered results format and its mappings on every exam."""
        if not self.user_db:
            return serialize_response(False, error='No user database connected')
        try:
            return serialize_response(True, data=self.user_db.get_bank_memory(source_id))
        except Exception as e:  # noqa: BLE001 - ValidationError carries the sentence
            return serialize_response(False, error=str(e))

    @pyqtSlot(int, int, str, int, result=str)
    @instrumented_slot
    def setBankCategorySubject(self, source_id: int, exam_context_id: int,
                               category_key: str, subject_id: int) -> str:
        """Point one remembered category, named by its ``category_key``, at
        another subject of that exam. By key, not label: a joined label may
        be longer than one part's limit (review of PR #1076, finding 6)."""
        if not self.user_db:
            return serialize_response(False, error='No user database connected')
        try:
            written = self.user_db.set_bank_category_subjects(
                source_id, exam_context_id,
                [{'category_key': category_key, 'subject_id': subject_id}])
            return serialize_response(True, data={'written': written})
        except Exception as e:  # noqa: BLE001
            return serialize_response(False, error=str(e))

    @pyqtSlot(int, int, str, result=str)
    @instrumented_slot
    def removeBankCategorySubject(self, source_id: int, exam_context_id: int,
                                  category: str) -> str:
        """Forget one remembered category on one exam."""
        if not self.user_db:
            return serialize_response(False, error='No user database connected')
        try:
            removed = self.user_db.remove_bank_category_subjects(
                source_id, exam_context_id, [category])
            return serialize_response(True, data={'removed': removed})
        except Exception as e:  # noqa: BLE001
            return serialize_response(False, error=str(e))

    @pyqtSlot(int, result=str)
    @instrumented_slot
    def getExamQuestionSourceIds(self, exam_context_id: int) -> str:
        """The banks on one exam, in that exam's order (link_order): what
        Edit Exam's bank list opens with."""
        if not self.user_db:
            return serialize_response(False, error='No user database connected')
        try:
            return serialize_response(True, data={
                'source_ids': self.user_db.get_exam_question_source_ids(exam_context_id)})
        except Exception as e:  # noqa: BLE001
            return serialize_response(False, error=str(e))

    @pyqtSlot(int, str, result=str)
    @instrumented_slot
    def setExamQuestionSources(self, exam_context_id: int, banks_json: str) -> str:
        """The exam wizard's bank list for a NEW exam (#831, owner
        2026-11-20), saved right after the exam is created, in one
        transaction of its own: ordered ``[{id} | {name, url}]``, each
        optionally with ``copy_format_from``. Edit Exam sends the same list
        inside ``saveExamEdit`` instead."""
        if not self.user_db:
            return serialize_response(False, error='No user database connected')
        try:
            banks = json.loads(banks_json or '[]')
            return serialize_response(True, data=self.user_db.set_exam_question_sources(
                exam_context_id, banks))
        except Exception as e:  # noqa: BLE001 - ValidationError carries the sentence
            return serialize_response(False, error=str(e))

    # The results format is per (bank, exam) (owner, #831 comment 14474).

    @pyqtSlot(int, int, result=str)
    @instrumented_slot
    def forgetBankResultFormat(self, source_id: int, exam_context_id: int) -> str:
        """Forget the bank's results format on one exam: its next block there
        asks again."""
        if not self.user_db:
            return serialize_response(False, error='No user database connected')
        try:
            return serialize_response(True, data={
                'forgotten': self.user_db.forget_bank_result_format(
                    source_id, exam_context_id)})
        except Exception as e:  # noqa: BLE001
            return serialize_response(False, error=str(e))

    @pyqtSlot(int, int, str, result=str)
    @instrumented_slot
    def setBankResultFormat(self, source_id: int, exam_context_id: int,
                            format_json: str) -> str:
        """Edit the bank's results format on one exam:
        ``{result_column, category_columns, question_id_column}``."""
        if not self.user_db:
            return serialize_response(False, error='No user database connected')
        try:
            fmt = json.loads(format_json or '{}')
            return serialize_response(True, data={
                'format': self.user_db.set_bank_result_format(
                    source_id, exam_context_id, fmt)})
        except Exception as e:  # noqa: BLE001
            return serialize_response(False, error=str(e))

    @pyqtSlot(int, int, int, result=str)
    @instrumented_slot
    def copyBankResultFormat(self, source_id: int, from_exam_id: int,
                             to_exam_id: int) -> str:
        """Copy the bank's format from one exam onto another: the format
        only, never a category -> subject mapping."""
        if not self.user_db:
            return serialize_response(False, error='No user database connected')
        try:
            return serialize_response(True, data={
                'format': self.user_db.copy_bank_result_format(
                    source_id, from_exam_id, to_exam_id)})
        except Exception as e:  # noqa: BLE001
            return serialize_response(False, error=str(e))

    @pyqtSlot(int, int, result=str)
    @instrumented_slot
    def getBankFormatImportOffer(self, source_id: int, exam_context_id: int) -> str:
        """What linking this bank to this exam may offer: its confirmed
        formats on other exams, when this exam has none."""
        if not self.user_db:
            return serialize_response(False, error='No user database connected')
        try:
            return serialize_response(True, data=self.user_db.bank_format_import_offer(
                source_id, exam_context_id))
        except Exception as e:  # noqa: BLE001
            return serialize_response(False, error=str(e))
