"""Removing a saved level in the exam wizard (#1159 Wave 3).

Owner, #1159 comment 15411, answer 2: **"Yes, same question."** The
wizard's Subject Hierarchy step gets Remove on saved levels too, and when
subjects use the level it asks which listed level they move to. The save
removes each through ``remove_hierarchy_level`` in the same transaction as
``sync_hierarchy_levels``: no marks, no undo (the student's own action).
"""
from pathlib import Path

import pytest

from database.exceptions import ValidationError
from database.user_db import UserDatabase

pytestmark = pytest.mark.unit


@pytest.fixture
def db(tmp_path: Path):
    database = UserDatabase(db_path=tmp_path / 'wizard.db', user_id=1, username='wz')
    yield database
    database.close()


@pytest.fixture
def exam(db):
    """Default levels: System, Subsystem, Topic, Subtopic, Child."""
    return db.create_exam_context(exam_name='Wizard Levels')


def _ids(db, exam):
    return {l.level_name: l.id for l in db.get_hierarchy_levels(exam.id)}


def _names(db, exam):
    return [l.level_name for l in db.get_hierarchy_levels(exam.id)]


def _subject(db, exam, name, level):
    return db.create_subject_node(exam_context=exam.exam_name, name=name,
                                  level_type=level).id


def _level(db, sid):
    return db.fetchone('SELECT level_type FROM subject_nodes WHERE id = ?',
                       (sid,))['level_type']


def _without(db, exam, *names, renames=None):
    renames = renames or {}
    return [{'id': l.id, 'name': renames.get(l.level_name, l.level_name)}
            for l in db.get_hierarchy_levels(exam.id) if l.level_name not in names]


def test_removal_moves_subjects_archived_ones_included(db, exam):
    live = _subject(db, exam, 'Live', 'Subtopic')
    gone = _subject(db, exam, 'Gone', 'Subtopic')
    db.delete_subject_subtree(gone)
    ids = _ids(db, exam)

    result = db.save_exam_edit(
        exam.id, {}, levels=_without(db, exam, 'Subtopic'),
        remove_levels=[{'id': ids['Subtopic'], 'move_to_id': ids['Topic']}])

    assert _names(db, exam) == ['System', 'Subsystem', 'Topic', 'Child']
    assert [l.level_order for l in db.get_hierarchy_levels(exam.id)] == [1, 2, 3, 4]
    assert _level(db, live) == 'Topic'
    assert _level(db, gone) == 'Topic'
    assert result['removed_levels'] == [
        {'name': 'Subtopic', 'move_to': 'Topic', 'moved': 2}]


def test_a_level_in_use_is_refused_without_a_target(db, exam):
    sid = _subject(db, exam, 'S', 'Subtopic')
    ids = _ids(db, exam)
    with pytest.raises(ValidationError, match='Nothing was saved.*Choose which level'):
        db.save_exam_edit(
            exam.id, {'exam_description': 'changed'},
            levels=_without(db, exam, 'Subtopic'),
            remove_levels=[{'id': ids['Subtopic'], 'move_to_id': None}])
    assert _names(db, exam) == ['System', 'Subsystem', 'Topic', 'Subtopic', 'Child']
    assert _level(db, sid) == 'Subtopic'
    assert db.get_exam_context_config(exam.id).exam_description != 'changed'


def test_an_unused_level_needs_no_target(db, exam):
    ids = _ids(db, exam)
    db.save_exam_edit(exam.id, {}, levels=_without(db, exam, 'Child'),
                      remove_levels=[{'id': ids['Child']}])
    assert _names(db, exam) == ['System', 'Subsystem', 'Topic', 'Subtopic']


def test_the_only_level_cannot_be_removed(db):
    only = db.create_exam_context(exam_name='One Level', hierarchy_levels=['Topic'])
    ids = _ids(db, only)
    with pytest.raises(ValidationError, match='at least one level'):
        db.save_exam_edit(only.id, {}, levels=[],
                          remove_levels=[{'id': ids['Topic']}])
    assert _names(db, only) == ['Topic']


def test_a_target_being_removed_too_is_refused(db, exam):
    _subject(db, exam, 'S', 'Subtopic')
    ids = _ids(db, exam)
    with pytest.raises(ValidationError, match='being removed too'):
        db.save_exam_edit(
            exam.id, {}, levels=_without(db, exam, 'Subtopic', 'Topic'),
            remove_levels=[{'id': ids['Subtopic'], 'move_to_id': ids['Topic']},
                           {'id': ids['Topic'], 'move_to_id': ids['System']}])
    assert len(_names(db, exam)) == 5


def test_removal_then_a_rename_of_the_target_carries_the_subjects(db, exam):
    """The move lands on the target's current name; the rename moves it on."""
    sid = _subject(db, exam, 'S', 'Subtopic')
    ids = _ids(db, exam)
    db.save_exam_edit(
        exam.id, {}, levels=_without(db, exam, 'Subtopic', renames={'Topic': 'Chapter'}),
        remove_levels=[{'id': ids['Subtopic'], 'move_to_id': ids['Topic']}])
    assert _names(db, exam) == ['System', 'Subsystem', 'Chapter', 'Child']
    assert _level(db, sid) == 'Chapter'


def test_a_stale_id_is_refused(db, exam):
    with pytest.raises(ValidationError, match='Reload'):
        db.save_exam_edit(exam.id, {}, remove_levels=[{'id': 999999}])


def test_the_level_counts_include_archived_subjects(db, exam):
    _subject(db, exam, 'A', 'Topic')
    gone = _subject(db, exam, 'B', 'Topic')
    db.delete_subject_subtree(gone)
    assert db.count_subjects_by_level(exam.id) == {'Topic': 2}
