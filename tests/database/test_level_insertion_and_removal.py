"""Inserting and removing an exam's levels (#1159 Wave 0).

``sync_hierarchy_levels`` now accepts a new level anywhere, as long as every
existing level is still there once and in its order (decision 4: existing
levels never move). ``remove_hierarchy_level`` takes one out, moving the
subjects at it, archived ones included (decision 6). Both renumber through
``_renumber_levels``, two phases under ``UNIQUE(exam_context_id, level_order)``.
"""
import json
from pathlib import Path

import pytest

from database.exceptions import ValidationError
from database.user_db import UserDatabase

pytestmark = pytest.mark.unit


@pytest.fixture
def db(tmp_path: Path):
    database = UserDatabase(db_path=tmp_path / 'levels.db', user_id=1, username='lv')
    yield database
    database.close()


@pytest.fixture
def exam(db):
    """Default levels: System, Subsystem, Topic, Subtopic, Child."""
    return db.create_exam_context(exam_name='Level Insertion')


def _levels(db, exam):
    return db.get_hierarchy_levels(exam.id)


def _names(db, exam):
    return [l.level_name for l in _levels(db, exam)]


def _wanted(db, exam, insert_at=None, name=None):
    rows = [{'id': l.id, 'name': l.level_name} for l in _levels(db, exam)]
    if insert_at is not None:
        rows.insert(insert_at, {'id': None, 'name': name})
    return rows


def _subject(db, exam, name, level):
    return db.create_subject_node(exam_context=exam.exam_name, name=name,
                                  level_type=level).id


def _level_of(db, subject_id):
    return db.fetchone('SELECT level_type FROM subject_nodes WHERE id = ?',
                       (subject_id,))['level_type']


def _mirror(db, exam):
    return json.loads(db.fetchone(
        'SELECT default_hierarchy_levels FROM exam_contexts WHERE id = ?',
        (exam.id,))['default_hierarchy_levels'])


# ------------------------------------------------------------------ insertion

def test_a_level_inserted_at_position_two_renumbers_one_to_six(db, exam):
    """A single-statement ``level_order + 1`` shift meets the UNIQUE index."""
    before = [l.id for l in _levels(db, exam)]

    result = db.sync_hierarchy_levels(exam.id, _wanted(db, exam, 1, 'Organ'))

    levels = _levels(db, exam)
    assert [l.level_name for l in levels] == [
        'System', 'Organ', 'Subsystem', 'Topic', 'Subtopic', 'Child']
    assert [l.level_order for l in levels] == [1, 2, 3, 4, 5, 6]
    assert [l.id for l in levels if l.level_name != 'Organ'] == before
    assert result['added'] == [{'name': 'Organ', 'id': levels[1].id, 'position': 2}]


def test_insertion_rewrites_the_json_mirror(db, exam):
    db.sync_hierarchy_levels(exam.id, _wanted(db, exam, 3, 'Chapter'))
    assert _mirror(db, exam) == _names(db, exam)
    assert _mirror(db, exam)[3] == 'Chapter'


def test_an_unknown_id_is_refused(db, exam):
    wanted = _wanted(db, exam)
    wanted[2]['id'] = 999999
    with pytest.raises(ValidationError, match='Reload'):
        db.sync_hierarchy_levels(exam.id, wanted)
    assert len(_names(db, exam)) == 5


def test_a_missing_id_is_refused_even_with_a_new_level_in_its_place(db, exam):
    """Kills dropping the stale-page guard: one id swapped for a new row."""
    wanted = _wanted(db, exam)
    wanted[2] = {'id': None, 'name': 'Replacement'}
    with pytest.raises(ValidationError, match='Reload'):
        db.sync_hierarchy_levels(exam.id, wanted)
    assert _names(db, exam) == ['System', 'Subsystem', 'Topic', 'Subtopic', 'Child']


def test_ids_out_of_order_are_refused(db, exam):
    wanted = _wanted(db, exam, 0, 'Head')
    wanted[2], wanted[3] = wanted[3], wanted[2]
    with pytest.raises(ValidationError, match='Reload'):
        db.sync_hierarchy_levels(exam.id, wanted)
    assert len(_names(db, exam)) == 5


def test_an_id_given_twice_is_refused(db, exam):
    wanted = _wanted(db, exam)
    wanted.append(dict(wanted[-1]))
    with pytest.raises(ValidationError, match='Reload'):
        db.sync_hierarchy_levels(exam.id, wanted)


def test_insertion_and_rename_in_one_save(db, exam):
    topic = _subject(db, exam, 'T', 'Topic')
    wanted = _wanted(db, exam, 2, 'Organ')
    wanted[3]['name'] = 'Chapter'          # Topic, now after Organ

    result = db.sync_hierarchy_levels(exam.id, wanted)

    assert _names(db, exam) == ['System', 'Subsystem', 'Organ', 'Chapter',
                                'Subtopic', 'Child']
    assert _level_of(db, topic) == 'Chapter'
    assert result['renamed'] == [{'from': 'Topic', 'to': 'Chapter', 'subjects': 1}]


# ------------------------------------------------------------------ removal

def test_removal_moves_its_subjects_archived_ones_included(db, exam):
    active = _subject(db, exam, 'Active', 'Subtopic')
    archived = _subject(db, exam, 'Archived', 'Subtopic')
    other = _subject(db, exam, 'Other', 'Topic')
    db.execute("UPDATE subject_nodes SET status = 'archived' WHERE id = ?", (archived,))
    db.conn.commit()
    level = _levels(db, exam)[3]

    result = db.remove_hierarchy_level(level.id, ' topic ')

    assert _level_of(db, active) == 'Topic'
    assert _level_of(db, archived) == 'Topic'
    assert _level_of(db, other) == 'Topic'
    assert result['moved_ids'] == [active, archived]
    assert result['move_to'] == 'Topic'
    assert result['position'] == 4
    assert result['level']['name'] == 'Subtopic'


def test_removal_closes_the_order_up_and_rewrites_the_mirror(db, exam):
    db.remove_hierarchy_level(_levels(db, exam)[1].id)

    levels = _levels(db, exam)
    assert [l.level_name for l in levels] == ['System', 'Topic', 'Subtopic', 'Child']
    assert [l.level_order for l in levels] == [1, 2, 3, 4]
    assert _mirror(db, exam) == ['System', 'Topic', 'Subtopic', 'Child']


def test_the_only_level_cannot_be_removed(db, exam):
    for level in _levels(db, exam)[1:]:
        db.remove_hierarchy_level(level.id)
    only = _levels(db, exam)[0]
    with pytest.raises(ValidationError, match='only level'):
        db.remove_hierarchy_level(only.id)
    assert _names(db, exam) == ['System']


def test_a_level_in_use_needs_somewhere_to_move_its_subjects(db, exam):
    _subject(db, exam, 'S', 'Subtopic')
    level = _levels(db, exam)[3]
    with pytest.raises(ValidationError, match='Choose which level'):
        db.remove_hierarchy_level(level.id)
    assert 'Subtopic' in _names(db, exam)


def test_the_level_being_removed_is_not_somewhere_to_move(db, exam):
    _subject(db, exam, 'S', 'Subtopic')
    level = _levels(db, exam)[3]
    with pytest.raises(ValidationError, match='being removed'):
        db.remove_hierarchy_level(level.id, 'SUBTOPIC')
    with pytest.raises(ValidationError, match='not a level'):
        db.remove_hierarchy_level(level.id, 'Nowhere')
    assert 'Subtopic' in _names(db, exam)


def test_removal_reaches_only_this_exams_subjects(db, exam):
    other_exam = db.create_exam_context(exam_name='Level Insertion Two')
    theirs = _subject(db, other_exam, 'Theirs', 'Subtopic')

    db.remove_hierarchy_level(_levels(db, exam)[3].id, 'Topic')

    assert _level_of(db, theirs) == 'Subtopic'
    assert 'Subtopic' in _names(db, other_exam)


def test_an_inserted_level_can_be_removed_again(db, exam):
    result = db.sync_hierarchy_levels(exam.id, _wanted(db, exam, 2, 'Organ'))
    db.remove_hierarchy_level(result['added'][0]['id'])
    assert _names(db, exam) == ['System', 'Subsystem', 'Topic', 'Subtopic', 'Child']
    assert [l.level_order for l in _levels(db, exam)] == [1, 2, 3, 4, 5]
