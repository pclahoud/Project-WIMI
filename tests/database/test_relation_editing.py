"""Editing a relation's reason and type (#1007 Wave 4b).

The owner's decision on #1007 (comment 13665): a confirmed relation's
**reason** and **type** can be edited, and nothing else. The reason stays
mandatory (#14 decision 2). Its subjects and its direction are what make it
*this* relation, so changing either is Remove and Link again.

A type change that would collide with m026's ``UNIQUE(from, to,
relation_type_id)`` or with a symmetric type's canonical order is refused with
a sentence, never an ``IntegrityError`` (#66 2.2). The collision tests below
assert the exception TYPE for that reason: an ``IntegrityError`` is not a
``ValidationError``, so a refusal that leaked one would fail here rather than
pass on a matching substring.
"""
from __future__ import annotations

import sqlite3
import tempfile
from pathlib import Path

import pytest

from database.exceptions import SubjectNodeError, ValidationError
from database.master_db import MasterDatabase
from database.user_db import UserDatabase

pytestmark = pytest.mark.database


@pytest.fixture
def user_db():
    with tempfile.TemporaryDirectory() as tmpdir:
        master = MasterDatabase(data_dir=Path(tmpdir))
        user = master.create_user(
            username='edit_user', display_name='Edit', user_types=['student'])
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


def _node(user_db, name: str, exam_name: str = 'USMLE') -> int:
    cursor = user_db.execute(
        "INSERT INTO subject_nodes (exam_context, name, level_type, parent_id, "
        "sort_order, status) VALUES (?, ?, 'Topic', NULL, 0, 'active')",
        (exam_name, name))
    user_db.conn.commit()
    return cursor.lastrowid


def _type_id(user_db, exam_id: int, label: str) -> int:
    for t in user_db.get_relation_types(exam_id, include_retired=True):
        if t['label'] == label:
            return t['id']
    raise AssertionError(f'no seeded type {label!r}')


def _row(user_db, relation_id):
    return user_db.get_subject_relation(relation_id)


def _seen_from(user_db, subject_id, other_id):
    rows = [r for r in user_db.get_subject_relations(subject_id)['relations']
            if r['other_subject_id'] == other_id]
    assert len(rows) == 1, rows
    return rows[0]


def _entry(user_db, exam_id: int) -> int:
    session = user_db.execute(
        "INSERT INTO review_sessions (user_id, exam_context_id, "
        "total_questions, total_incorrect) VALUES (1, ?, 1, 1)",
        (exam_id,)).lastrowid
    cursor = user_db.execute(
        "INSERT INTO question_entries (review_session_id, entry_order, "
        "user_answer, correct_answer) VALUES (?, 1, 'a', 'b')", (session,))
    user_db.conn.commit()
    return cursor.lastrowid


# ==================== the reason ====================

def test_the_reason_is_edited_and_read_from_both_ends(user_db, exam):
    htn, neph = _node(user_db, 'Hypertension'), _node(user_db, 'Nephrosclerosis')
    rel = user_db.create_subject_relation(
        htn, neph, 'First try.', relation_type_id=_type_id(user_db, exam, 'causes'))

    out = user_db.update_subject_relation(
        rel['id'], reason='  Afferent arteriolar sclerosis.  ')

    assert out['reason'] == 'Afferent arteriolar sclerosis.'
    assert _seen_from(user_db, htn, neph)['reason'] == 'Afferent arteriolar sclerosis.'
    assert _seen_from(user_db, neph, htn)['reason'] == 'Afferent arteriolar sclerosis.'


def test_an_edit_keeps_everything_it_was_not_asked_to_change(user_db, exam):
    """Same id, endpoints, type, strength, origin and confirmation time."""
    a, b = _node(user_db, 'A'), _node(user_db, 'B')
    rel = user_db.create_subject_relation(
        a, b, 'Old.', strength=3, relation_type_id=_type_id(user_db, exam, 'treats'))

    out = user_db.update_subject_relation(rel['id'], reason='New.')

    for key in ('id', 'from_subject_id', 'to_subject_id', 'relation_type_id',
                'strength', 'origin', 'confirmed_at', 'created_at'):
        assert out[key] == rel[key], key


@pytest.mark.parametrize('blank', ['', '   ', None])
def test_a_blank_reason_is_refused_and_nothing_changes(user_db, exam, blank):
    a, b = _node(user_db, 'A'), _node(user_db, 'B')
    rel = user_db.create_subject_relation(a, b, 'Kept.')

    with pytest.raises(ValidationError, match='needs a reason'):
        user_db.update_subject_relation(rel['id'], reason=blank)

    assert _row(user_db, rel['id'])['reason'] == 'Kept.'


def test_an_oversized_reason_is_refused(user_db, exam):
    a, b = _node(user_db, 'A'), _node(user_db, 'B')
    rel = user_db.create_subject_relation(a, b, 'Kept.')
    with pytest.raises(ValidationError, match='characters'):
        user_db.update_subject_relation(rel['id'], reason='x' * 5000)


def test_an_unknown_relation_is_a_subject_node_error(user_db):
    with pytest.raises(SubjectNodeError):
        user_db.update_subject_relation(999_999, reason='Anything.')


# ==================== what may not be edited ====================

def test_an_unconfirmed_suggestion_is_not_editable(user_db, exam):
    """Confirming is a separate act (#60); an edit must not become a back door
    that confirms a proposal without its own path."""
    a, b = _node(user_db, 'A'), _node(user_db, 'B')
    rel = user_db.create_subject_relation(
        a, b, 'Passage.', origin='extracted', source_entry_id=_entry(user_db, exam),
        relation_type_id=_type_id(user_db, exam, 'causes'))

    with pytest.raises(ValidationError, match='suggestion'):
        user_db.update_subject_relation(rel['id'], reason='Mine now.')

    row = _row(user_db, rel['id'])
    assert row['confirmed_at'] is None
    assert row['reason'] == 'Passage.'


def test_a_relation_hidden_with_an_archived_subject_is_not_editable(user_db, exam):
    a, b = _node(user_db, 'A'), _node(user_db, 'B')
    rel = user_db.create_subject_relation(a, b, 'Kept.')
    user_db.delete_subject_subtree(b)
    assert _row(user_db, rel['id'])['hidden_batch_id'] is not None

    with pytest.raises(ValidationError, match='archived'):
        user_db.update_subject_relation(rel['id'], reason='Changed.')
    assert _row(user_db, rel['id'])['reason'] == 'Kept.'


def test_the_direction_cannot_be_edited(user_db, exam):
    a, b = _node(user_db, 'A'), _node(user_db, 'B')
    causes = _type_id(user_db, exam, 'causes')
    rel = user_db.create_subject_relation(a, b, 'A causes B.', relation_type_id=causes)

    with pytest.raises(ValidationError, match='direction cannot be edited'):
        user_db.update_subject_relation(
            rel['id'], reason='B causes A.', read_from_subject_id=b)

    row = _row(user_db, rel['id'])
    assert (row['from_subject_id'], row['to_subject_id']) == (a, b)
    assert row['reason'] == 'A causes B.'


def test_naming_the_existing_start_is_not_a_direction_change(user_db, exam):
    """The dialog may always send the page's subject; when that is the start
    already, nothing is being reversed."""
    a, b = _node(user_db, 'A'), _node(user_db, 'B')
    rel = user_db.create_subject_relation(
        a, b, 'Old.', relation_type_id=_type_id(user_db, exam, 'causes'))
    out = user_db.update_subject_relation(
        rel['id'], reason='New.', read_from_subject_id=a)
    assert out['reason'] == 'New.'


# ==================== the type ====================

def test_the_type_changes_and_reads_with_its_labels_from_both_ends(user_db, exam):
    htn, stroke = _node(user_db, 'Hypertension'), _node(user_db, 'Stroke')
    rel = user_db.create_subject_relation(
        htn, stroke, 'Lipohyalinosis.',
        relation_type_id=_type_id(user_db, exam, 'causes'))
    rf = _type_id(user_db, exam, 'risk factor for')

    out = user_db.update_subject_relation(
        rel['id'], reason='Lipohyalinosis.', relation_type_id=rf, change_type=True)

    assert out['relation_type_id'] == rf
    from_htn = _seen_from(user_db, htn, stroke)
    from_stroke = _seen_from(user_db, stroke, htn)
    assert from_htn['relation_label'] == 'risk factor for'
    assert from_htn['direction'] == 'outgoing'
    assert from_stroke['direction'] == 'incoming'
    assert from_stroke['relation_label'] != 'risk factor for'


def test_an_untyped_relation_can_be_given_a_type(user_db, exam):
    """CLAUDE.md: "Existing relations stay untyped until edited." This is
    the edit that sentence was waiting for."""
    a, b = _node(user_db, 'A'), _node(user_db, 'B')
    rel = user_db.create_subject_relation(a, b, 'Untyped.')
    assert rel['relation_type_id'] is None
    causes = _type_id(user_db, exam, 'causes')

    out = user_db.update_subject_relation(
        rel['id'], reason='Untyped.', relation_type_id=causes, change_type=True)

    assert out['relation_type_id'] == causes
    assert (out['from_subject_id'], out['to_subject_id']) == (a, b)


def test_leaving_the_type_alone_is_distinguishable_from_clearing_it(user_db, exam):
    a, b = _node(user_db, 'A'), _node(user_db, 'B')
    causes = _type_id(user_db, exam, 'causes')
    rel = user_db.create_subject_relation(a, b, 'X.', relation_type_id=causes)

    kept = user_db.update_subject_relation(rel['id'], reason='Y.', relation_type_id=None)
    assert kept['relation_type_id'] == causes

    cleared = user_db.update_subject_relation(
        rel['id'], reason='Y.', relation_type_id=None, change_type=True)
    assert cleared['relation_type_id'] is None


def test_a_retired_type_cannot_be_chosen(user_db, exam):
    a, b = _node(user_db, 'A'), _node(user_db, 'B')
    rel = user_db.create_subject_relation(a, b, 'X.')
    treats = _type_id(user_db, exam, 'treats')
    user_db.retire_relation_type(treats)

    with pytest.raises(ValidationError, match='retired'):
        user_db.update_subject_relation(
            rel['id'], reason='X.', relation_type_id=treats, change_type=True)
    assert _row(user_db, rel['id'])['relation_type_id'] is None


def test_a_relation_on_a_retired_type_can_still_have_its_reason_edited(user_db, exam):
    """Retiring a type takes it out of the picker; it must not freeze every
    sentence already written with it."""
    a, b = _node(user_db, 'A'), _node(user_db, 'B')
    treats = _type_id(user_db, exam, 'treats')
    rel = user_db.create_subject_relation(a, b, 'Old.', relation_type_id=treats)
    user_db.retire_relation_type(treats)

    out = user_db.update_subject_relation(rel['id'], reason='New.')
    assert out['reason'] == 'New.'
    assert out['relation_type_id'] == treats


def test_a_type_from_another_exam_is_refused(user_db, exam):
    other_exam = user_db.create_exam_context('COMLEX').id
    a, b = _node(user_db, 'A'), _node(user_db, 'B')
    rel = user_db.create_subject_relation(a, b, 'X.')
    with pytest.raises(ValidationError, match="another exam"):
        user_db.update_subject_relation(
            rel['id'], reason='X.',
            relation_type_id=_type_id(user_db, other_exam, 'causes'),
            change_type=True)


# ==================== symmetric types and canonical order ====================

def test_a_move_to_a_symmetric_type_stores_canonical_order(user_db, exam):
    """Written from the larger id, so the stored row starts at the larger id:
    the case m026's trigger would refuse if the edit did not swap."""
    first, second = _node(user_db, 'Measles'), _node(user_db, 'Rubella')
    assert first < second
    rel = user_db.create_subject_relation(
        second, first, 'Both maculopapular.',
        relation_type_id=_type_id(user_db, exam, 'causes'))
    assert rel['from_subject_id'] == second
    confused = _type_id(user_db, exam, 'confused with')

    out = user_db.update_subject_relation(
        rel['id'], reason='Both maculopapular.',
        relation_type_id=confused, change_type=True)

    assert (out['from_subject_id'], out['to_subject_id']) == (first, second)
    assert _seen_from(user_db, first, second)['direction'] == 'symmetric'
    assert _seen_from(user_db, second, first)['direction'] == 'symmetric'


def test_a_move_from_a_symmetric_type_needs_its_start(user_db, exam):
    first, second = _node(user_db, 'Measles'), _node(user_db, 'Rubella')
    confused = _type_id(user_db, exam, 'confused with')
    rel = user_db.create_subject_relation(first, second, 'Rash.', relation_type_id=confused)
    causes = _type_id(user_db, exam, 'causes')

    with pytest.raises(ValidationError, match='starts from'):
        user_db.update_subject_relation(
            rel['id'], reason='Rash.', relation_type_id=causes, change_type=True)
    assert _row(user_db, rel['id'])['relation_type_id'] == confused


def test_a_move_from_a_symmetric_type_reads_from_the_start_given(user_db, exam):
    """The larger id as the start: the stored order leaves canonical order,
    which is legal now that the type is one-way."""
    first, second = _node(user_db, 'Measles'), _node(user_db, 'Rubella')
    confused = _type_id(user_db, exam, 'confused with')
    rel = user_db.create_subject_relation(first, second, 'Rash.', relation_type_id=confused)
    causes = _type_id(user_db, exam, 'causes')

    out = user_db.update_subject_relation(
        rel['id'], reason='Rash.', relation_type_id=causes, change_type=True,
        read_from_subject_id=second)

    assert (out['from_subject_id'], out['to_subject_id']) == (second, first)
    assert _seen_from(user_db, second, first)['direction'] == 'outgoing'
    assert _seen_from(user_db, first, second)['direction'] == 'incoming'


def test_a_start_that_is_neither_subject_is_refused(user_db, exam):
    first, second, third = (_node(user_db, n) for n in ('A', 'B', 'C'))
    confused = _type_id(user_db, exam, 'confused with')
    rel = user_db.create_subject_relation(first, second, 'X.', relation_type_id=confused)
    with pytest.raises(ValidationError, match='starts from'):
        user_db.update_subject_relation(
            rel['id'], reason='X.', relation_type_id=_type_id(user_db, exam, 'causes'),
            change_type=True, read_from_subject_id=third)


# ==================== collisions are sentences ====================

def test_retyping_onto_a_confirmed_relation_is_a_sentence(user_db, exam):
    htn, stroke = _node(user_db, 'Hypertension'), _node(user_db, 'Stroke')
    causes = _type_id(user_db, exam, 'causes')
    rf = _type_id(user_db, exam, 'risk factor for')
    user_db.create_subject_relation(htn, stroke, 'One.', relation_type_id=causes)
    second = user_db.create_subject_relation(htn, stroke, 'Two.', relation_type_id=rf)

    with pytest.raises(ValidationError) as caught:
        user_db.update_subject_relation(
            second['id'], reason='Two.', relation_type_id=causes, change_type=True)

    assert not isinstance(caught.value, sqlite3.IntegrityError)
    assert '"causes"' in str(caught.value)
    assert 'edit that relation' in str(caught.value)
    assert _row(user_db, second['id'])['relation_type_id'] == rf


def test_moving_to_symmetric_onto_the_reverse_spelling_is_a_sentence(user_db, exam):
    """A~B exists. Retyping B->A (stored from the larger id) to the same
    symmetric type canonicalises onto A~B's exact row: the collision only
    exists AFTER the swap, so a check made before it would miss it and the
    UNIQUE index would raise instead."""
    first, second = _node(user_db, 'Measles'), _node(user_db, 'Rubella')
    confused = _type_id(user_db, exam, 'confused with')
    user_db.create_subject_relation(first, second, 'Rash.', relation_type_id=confused)
    reverse = user_db.create_subject_relation(
        second, first, 'One-way.', relation_type_id=_type_id(user_db, exam, 'causes'))

    with pytest.raises(ValidationError, match='confused with'):
        user_db.update_subject_relation(
            reverse['id'], reason='One-way.', relation_type_id=confused,
            change_type=True)
    row = _row(user_db, reverse['id'])
    assert (row['from_subject_id'], row['to_subject_id']) == (second, first)


def test_retyping_onto_an_unconfirmed_suggestion_says_so(user_db, exam):
    """The student cannot see the row in the way, so the sentence names it."""
    a, b = _node(user_db, 'A'), _node(user_db, 'B')
    causes = _type_id(user_db, exam, 'causes')
    user_db.create_subject_relation(
        a, b, 'Passage.', origin='extracted', source_entry_id=_entry(user_db, exam),
        relation_type_id=causes)
    mine = user_db.create_subject_relation(
        a, b, 'Mine.', relation_type_id=_type_id(user_db, exam, 'treats'))

    with pytest.raises(ValidationError, match='suggested'):
        user_db.update_subject_relation(
            mine['id'], reason='Mine.', relation_type_id=causes, change_type=True)


def test_clearing_the_type_onto_an_untyped_relation_is_a_sentence(user_db, exam):
    """The untyped pair has its own partial UNIQUE index (m026)."""
    a, b = _node(user_db, 'A'), _node(user_db, 'B')
    user_db.create_subject_relation(a, b, 'Untyped.')
    typed = user_db.create_subject_relation(
        a, b, 'Typed.', relation_type_id=_type_id(user_db, exam, 'causes'))

    with pytest.raises(ValidationError, match='no type'):
        user_db.update_subject_relation(
            typed['id'], reason='Typed.', relation_type_id=None, change_type=True)


def test_an_edit_runs_in_a_transaction(user_db, exam):
    """Called inside a caller's transaction, it commits nothing itself."""
    a, b = _node(user_db, 'A'), _node(user_db, 'B')
    rel = user_db.create_subject_relation(a, b, 'Before.')

    class Boom(Exception):
        pass

    with pytest.raises(Boom):
        with user_db.transaction():
            user_db.update_subject_relation(rel['id'], reason='During.')
            raise Boom()

    assert _row(user_db, rel['id'])['reason'] == 'Before.'
