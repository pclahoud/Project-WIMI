"""Bridge tests for ``getSubjectNeighbourhood`` (#1007 Wave 4).

Semantics are in ``tests/database/test_subject_neighbourhood.py``; these pin
the JSON contract, the guards, and that the parameters reach the database.
"""
import json
import tempfile
from pathlib import Path

import pytest

from app.bridge import DatabaseBridge
from database.user_db import UserDatabase


@pytest.fixture
def user_db():
    with tempfile.TemporaryDirectory() as tmp:
        db = UserDatabase(db_path=Path(tmp) / 'u.db', user_id=1, username='u')
        try:
            yield db
        finally:
            db.close()


@pytest.fixture
def bridge(user_db):
    return DatabaseBridge(master_db=None, user_db=user_db)


def _call(bridge, **params):
    return json.loads(bridge.getSubjectNeighbourhood(json.dumps(params)))


def test_it_guards_a_missing_database():
    out = json.loads(DatabaseBridge(master_db=None, user_db=None)
                     .getSubjectNeighbourhood('{"subject_id": 1}'))
    assert out['success'] is False
    assert 'No user database connected' in out['error']


def test_it_needs_a_subject(bridge):
    out = _call(bridge)
    assert out['success'] is False and 'subject_id' in out['error']


def test_an_unknown_subject_is_reported_not_raised(bridge):
    out = _call(bridge, subject_id=999_999)
    assert out['success'] is False
    assert 'Traceback' not in out['error']


def test_it_returns_the_bands_and_honours_relations_only(bridge, user_db):
    exam = user_db.create_exam_context('USMLE')
    top = user_db.create_subject_node(exam_context='USMLE', name='Top', level_type='Topic').id
    a = user_db.create_subject_node(
        exam_context='USMLE', name='A', level_type='Topic', parent_id=top).id
    b = user_db.create_subject_node(exam_context='USMLE', name='B', level_type='Topic').id
    user_db.create_subject_relation(a, b, 'Because.')

    full = _call(bridge, subject_id=a, exam_context_id=exam.id)
    assert full['success'], full
    data = full['data']
    assert [p['subject_id'] for p in data['parents']] == [top]
    assert [r['other_subject_id'] for r in data['relations']] == [b]
    assert data['subject']['mistake_count'] == 0

    hop = _call(bridge, subject_id=a, exam_context_id=exam.id, relations_only=True)
    assert hop['data']['parents'] == [] and len(hop['data']['relations']) == 1
