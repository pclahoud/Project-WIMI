"""WIMI bridge: the deep dive graph's one read (#1007 Wave 4).

One slot, ``getSubjectNeighbourhood``, over
``SubjectNeighbourhoodMixin.get_subject_neighbourhood``. It is its own mixin
rather than a slot on ``relations.py`` or ``edges.py`` because the read is a
composition of both plus the deep dive's counting rule, and owned by neither.
"""
import json

from PyQt6.QtCore import pyqtSlot

from app.bridge_test_instrumentation import instrumented_slot
from database.exceptions import SubjectNodeError

from ..bridge_helpers import serialize_response


class SubjectNeighbourhoodBridgeMixin:
    """Composed into DatabaseBridge."""

    @pyqtSlot(str, result=str)
    @instrumented_slot
    def getSubjectNeighbourhood(self, params_json: str) -> str:
        """The subject, its parents, its children and its drawn relations.

        Args:
            params_json: JSON with ``subject_id`` (required) and optional
                ``exam_context_id``, ``primary_parent_id`` (scopes the centre's
                count only) and ``relations_only`` (the one-hop expansion).

        Returns:
            JSON response whose ``data`` is the payload described by
            ``SubjectNeighbourhoodMixin.get_subject_neighbourhood``.
        """
        if not self.user_db:
            return serialize_response(False, error='No user database connected')
        try:
            params = json.loads(params_json) if params_json else {}
            subject_id = params.get('subject_id')
            if not subject_id:
                return serialize_response(False, error='subject_id is required')
            exam = params.get('exam_context_id')
            parent = params.get('primary_parent_id')
            return serialize_response(True, data=self.user_db.get_subject_neighbourhood(
                int(subject_id),
                int(exam) if exam else None,
                int(parent) if parent else None,
                relations_only=bool(params.get('relations_only')),
            ))
        except SubjectNodeError as e:
            return serialize_response(False, error=str(e))
        except Exception as e:
            self._log_error(f'Error getting subject neighbourhood: {e}',
                            {'params_json': params_json})
            return serialize_response(
                False, error=f'Failed to get subject neighbourhood: {e}')
