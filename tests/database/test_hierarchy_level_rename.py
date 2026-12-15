"""Renaming and adding an exam's hierarchy levels (#449).

The wizard's Subject Hierarchy step promised a rename and an added level and
did neither. Owner, 2026-11-11: build both, and **a rename renames the level
on the subjects already at it**, in the same transaction.

Level lists are per exam (``hierarchy_level_definitions.exam_context_id``);
#818 orders every dimension's pickers by that one list. So a rename follows
the exam's subjects in every dimension and never another exam's, even one
that uses the same word.
"""
import json
import tempfile
from pathlib import Path
from typing import Generator

import pytest

from database.exceptions import ValidationError
from database.user_db import UserDatabase


@pytest.fixture
def user_db() -> Generator[UserDatabase, None, None]:
    with tempfile.TemporaryDirectory() as tmp:
        db = UserDatabase(db_path=Path(tmp) / 'levels.db', user_id=1,
                          username='levels')
        yield db
        db.close()


@pytest.fixture
def exam(user_db):
    return user_db.create_exam_context(exam_name='Levels One')


@pytest.fixture
def other_exam(user_db):
    return user_db.create_exam_context(exam_name='Levels Two')


def _subject(db, exam, name, level, dimension_id=None):
    return db.create_subject_node(exam_context=exam.exam_name, name=name,
                                  level_type=level, dimension_id=dimension_id).id


def _level(db, subject_id):
    return db.fetchone('SELECT level_type FROM subject_nodes WHERE id = ?',
                       (subject_id,))['level_type']


def _names(db, exam):
    return [lvl.level_name for lvl in db.get_hierarchy_levels(exam.id)]


def _wanted(db, exam, renames=None, added=()):
    renames = renames or {}
    rows = [{'id': lvl.id, 'name': renames.get(lvl.level_name, lvl.level_name)}
            for lvl in db.get_hierarchy_levels(exam.id)]
    return rows + [{'id': None, 'name': n} for n in added]


# ---------------------------------------------------------------- rename

def test_a_rename_moves_this_exams_subjects_at_that_level(user_db, exam):
    topic = _subject(user_db, exam, 'Cardiology', 'Topic')
    system = _subject(user_db, exam, 'Cardio', 'System')

    result = user_db.sync_hierarchy_levels(
        exam.id, _wanted(user_db, exam, {'Topic': 'Chapter'}))

    assert _names(user_db, exam) == ['System', 'Subsystem', 'Chapter',
                                     'Subtopic', 'Child']
    assert _level(user_db, topic) == 'Chapter'
    assert _level(user_db, system) == 'System'
    assert result['renamed'] == [{'from': 'Topic', 'to': 'Chapter', 'subjects': 1}]


def test_another_exam_with_the_same_level_name_is_untouched(
        user_db, exam, other_exam):
    mine = _subject(user_db, exam, 'Mine', 'Topic')
    theirs = _subject(user_db, other_exam, 'Theirs', 'Topic')

    user_db.sync_hierarchy_levels(exam.id, _wanted(user_db, exam, {'Topic': 'Chapter'}))

    assert _level(user_db, mine) == 'Chapter'
    assert _level(user_db, theirs) == 'Topic'
    assert 'Topic' in _names(user_db, other_exam)


def test_a_rename_reaches_every_dimension_and_archived_subjects(user_db, exam):
    d1 = user_db.create_dimension(exam.id, 'System', 1)
    d2 = user_db.create_dimension(exam.id, 'Discipline', 2)
    a = _subject(user_db, exam, 'A', 'Topic', d1)
    b = _subject(user_db, exam, 'B', 'Topic', d2)
    gone = _subject(user_db, exam, 'Gone', 'Topic', d1)
    user_db.delete_subject_subtree(gone)

    user_db.sync_hierarchy_levels(exam.id, _wanted(user_db, exam, {'Topic': 'Chapter'}))

    assert [_level(user_db, s) for s in (a, b, gone)] == ['Chapter'] * 3


def test_swapping_two_names_swaps_their_subjects(user_db, exam):
    topic = _subject(user_db, exam, 'T', 'Topic')
    sub = _subject(user_db, exam, 'S', 'Subtopic')

    user_db.sync_hierarchy_levels(
        exam.id, _wanted(user_db, exam, {'Topic': 'Subtopic', 'Subtopic': 'Topic'}))

    assert _names(user_db, exam)[2:4] == ['Subtopic', 'Topic']
    assert _level(user_db, topic) == 'Subtopic'
    assert _level(user_db, sub) == 'Topic'


def test_a_name_is_stored_trimmed(user_db, exam):
    user_db.sync_hierarchy_levels(exam.id, _wanted(user_db, exam, {'Topic': '  Chapter  '}))
    assert _names(user_db, exam)[2] == 'Chapter'


def test_the_exams_own_copy_of_the_list_follows(user_db, exam):
    user_db.sync_hierarchy_levels(
        exam.id, _wanted(user_db, exam, {'Topic': 'Chapter'}, added=['Detail']))
    stored = user_db.fetchone(
        'SELECT default_hierarchy_levels FROM exam_contexts WHERE id = ?',
        (exam.id,))['default_hierarchy_levels']
    assert json.loads(stored) == ['System', 'Subsystem', 'Chapter', 'Subtopic',
                                  'Child', 'Detail']


@pytest.mark.parametrize('new_name', ['Subtopic', 'subtopic', ' SUBTOPIC '])
def test_a_rename_onto_another_levels_name_is_refused_and_nothing_changes(
        user_db, exam, new_name):
    topic = _subject(user_db, exam, 'T', 'Topic')

    with pytest.raises(ValidationError) as exc:
        user_db.sync_hierarchy_levels(exam.id, _wanted(user_db, exam, {'Topic': new_name}))

    assert 'already called "Subtopic"' in str(exc.value)
    assert _names(user_db, exam) == ['System', 'Subsystem', 'Topic', 'Subtopic', 'Child']
    assert _level(user_db, topic) == 'Topic'


@pytest.mark.parametrize('new_name', ['Domain', 'domain'])
def test_a_rename_onto_a_name_subjects_already_carry_is_refused(
        user_db, exam, new_name):
    """An imported outline can leave subjects at a level the list lacks (#82).

    Renaming a listed level onto that name would merge the two groups for
    good: one UPDATE moves the renamed level's subjects in beside them, and
    nothing can tell them apart afterwards (#449 review).
    """
    imported = _subject(user_db, exam, 'Imported', 'Domain')
    topic = _subject(user_db, exam, 'T', 'Topic')

    with pytest.raises(ValidationError) as exc:
        user_db.sync_hierarchy_levels(exam.id, _wanted(user_db, exam, {'Topic': new_name}))

    assert 'would merge them' in str(exc.value)
    assert _names(user_db, exam)[2] == 'Topic'
    assert _level(user_db, topic) == 'Topic'
    assert _level(user_db, imported) == 'Domain'


def test_a_stored_name_on_another_exam_does_not_block_a_rename(
        user_db, exam, other_exam):
    _subject(user_db, other_exam, 'Theirs', 'Domain')
    topic = _subject(user_db, exam, 'T', 'Topic')

    user_db.sync_hierarchy_levels(exam.id, _wanted(user_db, exam, {'Topic': 'Domain'}))

    assert _level(user_db, topic) == 'Domain'


@pytest.mark.parametrize('blank', ['', '   ', None])
def test_a_blank_name_is_refused(user_db, exam, blank):
    with pytest.raises(ValidationError, match='Level 3 needs a name'):
        user_db.sync_hierarchy_levels(exam.id, _wanted(user_db, exam, {'Topic': blank}))
    assert _names(user_db, exam)[2] == 'Topic'


def test_a_name_longer_than_a_stored_level_is_refused(user_db, exam):
    with pytest.raises(ValidationError, match='at most 50'):
        user_db.sync_hierarchy_levels(exam.id, _wanted(user_db, exam, {'Topic': 'x' * 51}))


def test_removing_a_level_is_refused(user_db, exam):
    with pytest.raises(ValidationError, match="can't be removed"):
        user_db.sync_hierarchy_levels(exam.id, _wanted(user_db, exam)[:-1])
    assert len(_names(user_db, exam)) == 5


def test_reordering_is_refused(user_db, exam):
    wanted = _wanted(user_db, exam)
    wanted[0], wanted[1] = wanted[1], wanted[0]
    with pytest.raises(ValidationError, match='Reload'):
        user_db.sync_hierarchy_levels(exam.id, wanted)


def test_update_hierarchy_level_is_the_same_rename(user_db, exam):
    topic = _subject(user_db, exam, 'T', 'Topic')
    level = user_db.get_hierarchy_levels(exam.id)[2]

    user_db.update_hierarchy_level(level.id, level_name='Chapter')

    assert _level(user_db, topic) == 'Chapter'
    with pytest.raises(ValidationError):
        user_db.update_hierarchy_level(level.id, level_name='System')
    assert _level(user_db, topic) == 'Chapter'


# ---------------------------------------------------------------- add

def test_an_added_level_goes_on_the_end_with_the_name_typed(user_db, exam):
    result = user_db.sync_hierarchy_levels(
        exam.id, _wanted(user_db, exam, added=['Detail', 'Fact']))

    levels = user_db.get_hierarchy_levels(exam.id)
    assert [l.level_name for l in levels][-2:] == ['Detail', 'Fact']
    assert [l.level_order for l in levels] == [1, 2, 3, 4, 5, 6, 7]
    assert all(l.is_custom_level for l in levels[5:])
    # Nothing shows a display template, so a new level gets none (#449).
    assert all(l.display_name_template is None for l in levels[5:])
    # #1159: each added level reports its id and 1-based place in the list.
    assert [(a['name'], a['position']) for a in result['added']] == [('Detail', 6), ('Fact', 7)]
    assert [a['id'] for a in result['added']] == [l.id for l in levels[5:]]


def test_an_added_level_cannot_repeat_a_name(user_db, exam):
    with pytest.raises(ValidationError, match='already called "Topic"'):
        user_db.sync_hierarchy_levels(exam.id, _wanted(user_db, exam, added=['topic']))
    assert len(_names(user_db, exam)) == 5


def test_add_custom_hierarchy_level_has_no_daughter_of_default(user_db, exam):
    level = user_db.add_custom_hierarchy_level(exam.id, level_name='Detail')
    assert level.display_name_template is None
    with pytest.raises(ValidationError):
        user_db.add_custom_hierarchy_level(exam.id, level_name='detail')


def test_an_added_level_orders_the_pickers(user_db, exam):
    """#818: the exam's own list orders the level pickers, added levels included."""
    dim = user_db.create_dimension(exam.id, 'System', 1)
    root = _subject(user_db, exam, 'Root', 'Fact', dim)
    child = user_db.create_subject_node(exam_context=exam.exam_name, name='Kid',
                                        level_type='Detail', parent_id=root,
                                        dimension_id=dim).id
    assert child
    user_db.sync_hierarchy_levels(exam.id, _wanted(user_db, exam, added=['Detail', 'Fact']))

    levels = user_db.get_hierarchy_levels_for_dimension(exam.id, dim)['levels']
    # Listed order: Detail (6) before Fact (7), though Fact sits shallower.
    assert [l['level_type'] for l in levels] == ['Detail', 'Fact']


# ---------------------------------------------------------------- the edit save

def test_the_exam_edit_saves_levels_in_its_transaction(user_db, exam):
    topic = _subject(user_db, exam, 'T', 'Topic')

    result = user_db.save_exam_edit(
        exam.id, {'exam_name': 'Levels Renamed'},
        levels=_wanted(user_db, exam, {'Topic': 'Chapter'}, added=['Detail']))

    assert [a['name'] for a in result['levels']['added']] == ['Detail']
    assert _level(user_db, topic) == 'Chapter'
    # The exam rename ran first in the same save; the level rename still
    # found the subjects, now filed under the new exam name.
    assert user_db.fetchone('SELECT exam_context FROM subject_nodes WHERE id = ?',
                            (topic,))['exam_context'] == 'Levels Renamed'


def test_a_failing_part_of_the_edit_rolls_the_rename_back(user_db, exam):
    topic = _subject(user_db, exam, 'T', 'Topic')

    with pytest.raises(ValidationError, match='Nothing was saved'):
        user_db.save_exam_edit(
            exam.id, {}, length={'kind': 'fixed', 'typical': -3},
            levels=_wanted(user_db, exam, {'Topic': 'Chapter'}))

    assert _level(user_db, topic) == 'Topic'
    assert _names(user_db, exam)[2] == 'Topic'


def test_a_refused_level_saves_nothing_else(user_db, exam):
    with pytest.raises(ValidationError, match="Nothing was saved. The exam's level names"):
        user_db.save_exam_edit(
            exam.id, {'exam_description': 'changed'},
            levels=_wanted(user_db, exam, {'Topic': 'System'}))
    assert user_db.get_exam_context_config(exam.id).exam_description != 'changed'


def test_levels_none_leaves_them_alone(user_db, exam):
    user_db.save_exam_edit(exam.id, {'exam_description': 'x'}, levels=None)
    assert _names(user_db, exam) == ['System', 'Subsystem', 'Topic', 'Subtopic', 'Child']


# ---------------------------------------------------------------- create

@pytest.mark.parametrize('levels, message', [
    (['System', ' ', 'Topic'], 'Level 2 needs a name'),
    (['System', 'system'], 'already called "System"'),
])
def test_create_refuses_a_bad_level_list(user_db, levels, message):
    with pytest.raises(ValidationError, match=message):
        user_db.create_exam_context(exam_name='Bad Levels', hierarchy_levels=levels)
    assert user_db.get_exam_context_by_name('Bad Levels') is None


def test_create_stores_typed_names_trimmed(user_db):
    exam = user_db.create_exam_context(exam_name='Typed',
                                       hierarchy_levels=['Unit ', ' Lesson', 'Idea'])
    assert _names(user_db, exam) == ['Unit', 'Lesson', 'Idea']
