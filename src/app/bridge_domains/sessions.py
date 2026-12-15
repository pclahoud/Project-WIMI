"""WIMI Review Session bridge operations."""
import json
from datetime import date

from PyQt6.QtCore import pyqtSlot

from app.bridge_test_instrumentation import instrumented_slot

from ..bridge_helpers import serialize_response


def _serialize_review_session(s) -> dict:
    """One serialisation of a ``ReviewSession`` for every session slot (#831).

    The four slots below each wrote their own dict, so a new field reached
    some and not others. ``total_questions`` / ``total_incorrect`` are the
    session's totals as they are: a ``logged`` session's are counted from its
    entries when read (``totals_source`` says which kind it is).
    """
    return {
        'id': s.id,
        'user_id': s.user_id,
        'exam_context_id': s.exam_context_id,
        'question_source_id': s.question_source_id,
        'session_name': s.session_name,
        'date_encountered': s.date_encountered,
        'total_questions': s.total_questions,
        'total_incorrect': s.total_incorrect,
        'totals_source': s.totals_source,
        'entries_completed': s.entries_completed,
        'session_status': s.session_status,
        'started_at': s.started_at,
        'completed_at': s.completed_at,
        'last_activity_at': s.last_activity_at,
        'session_duration_minutes': s.session_duration_minutes,
        'session_kind': s.session_kind,
        'total_break_seconds': s.total_break_seconds,
        'timer_paused_at': s.timer_paused_at,
    }


class SessionBridgeMixin:
    """Bridge mixin for review session operations. Composed into DatabaseBridge."""

    @pyqtSlot(str, result=str)
    @instrumented_slot
    def createReviewSession(self, session_data_json: str) -> str:
        """
        Create a new review session.

        Args:
            session_data_json: JSON string with session data

        Returns:
            JSON response with created session
        """
        if not self.user_db:
            return serialize_response(False, error='No user database connected')

        try:
            data = json.loads(session_data_json)

            date_encountered = None
            if data.get('date_encountered'):
                date_encountered = date.fromisoformat(data['date_encountered'])

            duration = data.get('session_duration_minutes')
            if duration is not None:
                duration = int(duration) if duration else None
                if duration == 0:
                    duration = None

            # #831 Wave 2: Session setup asks for no totals, so a session
            # created without them is a NEW one, counted from its entries
            # ('logged'). A caller that still sends both makes the older,
            # mistake-only kind ('typed'), which keeps every test seed and
            # plugin that passes totals on the path it was written for.
            logged = (data.get('total_questions') is None
                      and data.get('total_incorrect') is None)
            session = self.user_db.create_review_session(
                exam_context_id=data['exam_context_id'],
                question_source_id=data.get('question_source_id'),
                session_name=data.get('session_name'),
                date_encountered=date_encountered,
                total_questions=data.get('total_questions'),
                total_incorrect=data.get('total_incorrect'),
                totals_source='logged' if logged else 'typed',
                session_duration_minutes=duration,
                # #998: 'practice', 'practice_exam', or absent/null for
                # unspecified. The page always sends one.
                session_kind=data.get('session_kind'),
            )

            return serialize_response(True, data=_serialize_review_session(session))

        except Exception as e:
            self._log_error(
                f'Error creating review session: {e}',
                {
                    'session_data_json_len': len(session_data_json),
                    'session_data_json_preview': session_data_json[:200],
                },
            )
            return serialize_response(False, error=f'Failed to create session: {e}')

    @pyqtSlot(int, bool, result=str)
    @pyqtSlot(int, bool, int, result=str)
    @instrumented_slot
    def getReviewSessions(
        self,
        exam_context_id: int,
        include_complete: bool = True,
        limit: int = 0,
    ) -> str:
        """
        Get review sessions for an exam context.

        Two registered signatures on purpose, the ``deleteSubjectNode``
        pattern: QWebChannel resolves an overload by argument count.
        ``getReviewSessions(int, bool)`` is the original contract and still
        returns every session; session setup relies on that, because its
        lookup, sort and filter run over the whole list (#202, #978).
        ``getReviewSessions(int, bool, int)`` passes ``limit`` through to
        ``get_review_sessions`` (#980), the most recently active first.
        A limit of 0 or less means no limit, which is the DB method's own
        reading of a falsy limit.

        Args:
            exam_context_id: Exam context ID
            include_complete: Whether to include completed sessions
            limit: Maximum number of sessions; 0 or less for all

        Returns:
            JSON response with list of sessions
        """
        if not self.user_db:
            return serialize_response(False, error='No user database connected')

        try:
            sessions = self.user_db.get_review_sessions(
                exam_context_id=exam_context_id,
                include_completed=include_complete,
                limit=limit if limit and limit > 0 else None,
            )

            # One query for every session's active round, not one per
            # session (#980).
            active_rounds = self.user_db.get_active_timer_rounds(
                [s.id for s in sessions]
            )

            data = []
            for s in sessions:
                ar = active_rounds.get(s.id)
                item = {}
                for key, value in _serialize_review_session(s).items():
                    item[key] = value
                    if key == 'question_source_id':
                        # The joined name, active or not, so the page's
                        # Source filter can name a source deactivated
                        # since (#978). Kept in its place: #980 pins this
                        # payload byte for byte.
                        item['source_name'] = s.source_name
                item['active_round'] = ar.to_dict() if ar else None
                data.append(item)

            return serialize_response(True, data=data)

        except Exception as e:
            self._log_error(
                f'Error getting review sessions: {e}',
                {
                    'exam_context_id': exam_context_id,
                    'include_complete': include_complete,
                    'limit': limit,
                },
            )
            return serialize_response(False, error=f'Failed to get sessions: {e}')

    @pyqtSlot(int, result=str)
    @instrumented_slot
    def getReviewSession(self, session_id: int) -> str:
        """
        Get a review session by ID.

        Args:
            session_id: Session ID

        Returns:
            JSON response with session data
        """
        if not self.user_db:
            return serialize_response(False, error='No user database connected')

        try:
            session = self.user_db.get_review_session(session_id)

            if not session:
                return serialize_response(False, error='Session not found')

            active_round = self.user_db.get_active_timer_round(session.id)
            return serialize_response(True, data={
                **_serialize_review_session(session),
                'active_round': active_round.to_dict() if active_round else None
            })

        except Exception as e:
            self._log_error(
                f'Error getting review session: {e}',
                {'session_id': session_id},
            )
            return serialize_response(False, error=f'Failed to get session: {e}')

    @pyqtSlot(int, str, result=str)
    @instrumented_slot
    def updateReviewSession(self, session_id: int, updates_json: str) -> str:
        """
        Update a review session.

        Args:
            session_id: Session ID
            updates_json: JSON string with updates

        Returns:
            JSON response with updated session
        """
        if not self.user_db:
            return serialize_response(False, error='No user database connected')

        try:
            updates = json.loads(updates_json)
            session = self.user_db.update_review_session(session_id, **updates)

            return serialize_response(True, data=_serialize_review_session(session))

        except Exception as e:
            self._log_error(
                f'Error updating review session: {e}',
                {
                    'session_id': session_id,
                    'updates_json_len': len(updates_json),
                    'updates_json_preview': updates_json[:200],
                },
            )
            return serialize_response(False, error=f'Failed to update session: {e}')

    @pyqtSlot(int, result=str)
    @instrumented_slot
    def finishReviewSession(self, session_id: int) -> str:
        """*Finish session* on a new (``logged``) session (#831 Wave 2).

        Refused with a sentence while a draft remains (#714) and on an older
        (``typed``) session, which completes itself when its typed count of
        mistakes is logged.
        """
        if not self.user_db:
            return serialize_response(False, error='No user database connected')

        try:
            session = self.user_db.finish_review_session(session_id)
            return serialize_response(True, data=_serialize_review_session(session))
        except Exception as e:
            self._log_error(
                f'Error finishing review session: {e}',
                {'session_id': session_id},
            )
            return serialize_response(False, error=str(e))

    @pyqtSlot(int, result=str)
    @instrumented_slot
    def deleteReviewSession(self, session_id: int) -> str:
        """
        Delete a review session and all its entries.

        Args:
            session_id: Session ID

        Returns:
            JSON response with delete result
        """
        if not self.user_db:
            return serialize_response(False, error='No user database connected')

        try:
            self.user_db.delete_review_session(session_id)
            return serialize_response(True, data={'id': session_id, 'deleted': True})

        except Exception as e:
            self._log_error(
                f'Error deleting review session: {e}',
                {'session_id': session_id},
            )
            return serialize_response(False, error=f'Failed to delete session: {e}')

    @pyqtSlot(int, result=str)
    @instrumented_slot
    def pauseSessionTimer(self, session_id: int) -> str:
        """Pause the session timer (set timer_paused_at)."""
        if not self.user_db:
            return serialize_response(False, error='No user database connected')
        try:
            session = self.user_db.pause_session_timer(session_id)
            if not session:
                return serialize_response(False, error='Session not found')
            return serialize_response(True, data={
                'total_break_seconds': session.total_break_seconds,
                'timer_paused_at': session.timer_paused_at
            })
        except Exception as e:
            self._log_error(
                f'Error pausing session timer: {e}',
                {'session_id': session_id},
            )
            return serialize_response(False, error=f'Failed to pause timer: {e}')

    @pyqtSlot(int, result=str)
    @instrumented_slot
    def unpauseSessionTimer(self, session_id: int) -> str:
        """Unpause the session timer (accumulate break seconds, clear timer_paused_at)."""
        if not self.user_db:
            return serialize_response(False, error='No user database connected')
        try:
            session = self.user_db.unpause_session_timer(session_id)
            if not session:
                return serialize_response(False, error='Session not found')
            return serialize_response(True, data={
                'total_break_seconds': session.total_break_seconds,
                'timer_paused_at': session.timer_paused_at
            })
        except Exception as e:
            self._log_error(
                f'Error unpausing session timer: {e}',
                {'session_id': session_id},
            )
            return serialize_response(False, error=f'Failed to unpause timer: {e}')
