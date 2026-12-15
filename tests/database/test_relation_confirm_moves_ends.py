"""Confirming a proposal with different ends: swapped or replaced subjects.

The entry form's card lets the student reverse a suggestion (*asthma causes
viral infections* read backwards) or point one end at a different subject,
then add it. ``confirm_subject_relation`` takes the new ends as
``from_subject_id`` / ``to_subject_id``. These tests pin what it writes and
the refusals it gives as sentences, the same ones a relation written by hand
gets, plus one of its own: both ends stay in the proposal's exam.
"""
from __future__ import annotations

import tempfile
from pathlib import Path

import pytest

from database.exceptions import SubjectNodeError, ValidationError
from database.master_db import MasterDatabase
from database.user_db import UserDatabase

pytestmark = pytest.mark.database


# The same fixtures as test_relation_confirmation.py.
@pytest.fixture
def user_db():
    with tempfile.TemporaryDirectory() as tmpdir:
        master = MasterDatabase(data_dir=Path(tmpdir))
        user = master.create_user(
            username='confirm_user', display_name='Confirm',
            user_types=['student'])
        db = UserDatabase(
            db_path=master.ensure_user_database(user.id),
            user_id=user.id, username=user.username)
        try:
            yield db
        finally:
            db.close()
            master.close()


@pytest.fixture
def exam(user_db):
    return user_db.create_exam_context('USMLE').id


def _node(user_db, name: str, status: str = 'active') -> int:
    cursor = user_db.execute(
        "INSERT INTO subject_nodes (exam_context, name, level_type, parent_id, "
        "sort_order, status) VALUES ('USMLE', ?, 'Topic', NULL, 0, ?)",
        (name, status))
    user_db.conn.commit()
    return cursor.lastrowid


def _type_id(user_db, exam_id: int, label: str) -> int:
    for t in user_db.get_relation_types(exam_id, include_retired=True):
        if t['label'] == label:
            return t['id']
    raise AssertionError(f'no seeded type {label!r}')


def _entry(user_db, exam_id: int, order: int = 1) -> int:
    session = user_db.execute(
        "INSERT INTO review_sessions (user_id, exam_context_id, "
        "total_questions, total_incorrect) VALUES (1, ?, 1, 1)",
        (exam_id,)).lastrowid
    cursor = user_db.execute(
        "INSERT INTO question_entries (review_session_id, entry_order, "
        "user_answer, correct_answer) VALUES (?, ?, 'a', 'b')",
        (session, order))
    user_db.conn.commit()
    return cursor.lastrowid


def _extracted(user_db, exam_id, from_id, to_id, *, label='causes',
               passage='Chronic hypertension causes nephrosclerosis.'):
    return user_db.create_subject_relation(
        from_id, to_id, passage,
        origin='extracted',
        source_entry_id=_entry(user_db, exam_id),
        relation_type_id=_type_id(user_db, exam_id, label),
    )


def _ends(user_db, relation_id):
    row = user_db.get_subject_relation(relation_id)
    return row['from_subject_id'], row['to_subject_id']


def test_swapping_the_ends_reverses_the_relation(user_db, exam):
    asthma = _node(user_db, 'Asthma')
    viral = _node(user_db, 'Viral infections')
    proposal = _extracted(user_db, exam, asthma, viral)

    row = user_db.confirm_subject_relation(
        proposal['id'], from_subject_id=viral, to_subject_id=asthma)

    assert (row['from_subject_id'], row['to_subject_id']) == (viral, asthma)
    assert row['confirmed_at'] is not None
    assert row['relation_type_id'] == proposal['relation_type_id']


def test_one_end_can_be_replaced_and_the_other_kept(user_db, exam):
    asthma = _node(user_db, 'Asthma')
    viral = _node(user_db, 'Viral infections')
    allergens = _node(user_db, 'Allergens')
    proposal = _extracted(user_db, exam, viral, asthma)

    user_db.confirm_subject_relation(proposal['id'], from_subject_id=allergens)

    assert _ends(user_db, proposal['id']) == (allergens, asthma)


def test_moving_and_retyping_together(user_db, exam):
    asthma = _node(user_db, 'Asthma')
    viral = _node(user_db, 'Viral infections')
    risk = _type_id(user_db, exam, 'risk factor for')
    proposal = _extracted(user_db, exam, asthma, viral)

    row = user_db.confirm_subject_relation(
        proposal['id'], from_subject_id=viral, to_subject_id=asthma,
        relation_type_id=risk, change_type=True, reason='Colds set it off.')

    assert (row['from_subject_id'], row['to_subject_id'],
            row['relation_type_id'], row['reason']) == (
        viral, asthma, risk, 'Colds set it off.')


def test_the_same_ends_change_nothing(user_db, exam):
    """Passing the ends it already has is not a move (the card always may)."""
    a = _node(user_db, 'A')
    b = _node(user_db, 'B')
    proposal = _extracted(user_db, exam, a, b)
    user_db.confirm_subject_relation(proposal['id'])
    first = user_db.get_subject_relation(proposal['id'])['confirmed_at']

    row = user_db.confirm_subject_relation(
        proposal['id'], from_subject_id=a, to_subject_id=b)

    assert row['confirmed_at'] == first


def test_a_self_loop_is_a_sentence(user_db, exam):
    a = _node(user_db, 'A')
    b = _node(user_db, 'B')
    proposal = _extracted(user_db, exam, a, b)

    with pytest.raises(ValidationError, match='cannot be related to itself'):
        user_db.confirm_subject_relation(proposal['id'], to_subject_id=a)
    assert user_db.get_subject_relation(proposal['id'])['confirmed_at'] is None


def test_an_archived_end_is_refused(user_db, exam):
    a = _node(user_db, 'A')
    b = _node(user_db, 'B')
    gone = _node(user_db, 'Gone', status='archived')
    proposal = _extracted(user_db, exam, a, b)

    with pytest.raises(SubjectNodeError, match='archived'):
        user_db.confirm_subject_relation(proposal['id'], to_subject_id=gone)
    assert _ends(user_db, proposal['id']) == (a, b)


def test_an_end_in_another_exam_is_refused(user_db, exam):
    a = _node(user_db, 'A')
    b = _node(user_db, 'B')
    user_db.create_exam_context('Other exam')
    elsewhere = user_db.execute(
        "INSERT INTO subject_nodes (exam_context, name, level_type, parent_id, "
        "sort_order, status) VALUES ('Other exam', 'Elsewhere', 'Topic', NULL, "
        "0, 'active')").lastrowid
    user_db.conn.commit()
    proposal = _extracted(user_db, exam, a, b)

    with pytest.raises(ValidationError, match='another exam'):
        user_db.confirm_subject_relation(
            proposal['id'], to_subject_id=elsewhere)


def test_moving_onto_an_existing_relation_is_a_sentence(user_db, exam):
    a = _node(user_db, 'A')
    b = _node(user_db, 'B')
    c = _node(user_db, 'C')
    causes = _type_id(user_db, exam, 'causes')
    user_db.create_subject_relation(c, b, 'Written by hand.',
                                    relation_type_id=causes)
    proposal = _extracted(user_db, exam, a, b)

    with pytest.raises(ValidationError, match='already carry a relation'):
        user_db.confirm_subject_relation(proposal['id'], from_subject_id=c)


def test_a_symmetric_relation_moved_is_stored_in_canonical_order(user_db, exam):
    a = _node(user_db, 'A')
    b = _node(user_db, 'B')
    c = _node(user_db, 'C')
    proposal = _extracted(user_db, exam, a, b, label='confused with')

    # c has the highest id, so (c, a) is the non-canonical spelling.
    row = user_db.confirm_subject_relation(
        proposal['id'], from_subject_id=c, to_subject_id=a)

    assert (row['from_subject_id'], row['to_subject_id']) == (a, c)
