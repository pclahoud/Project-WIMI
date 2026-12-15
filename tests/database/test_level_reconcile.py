"""Tidy levels (#1159 Wave 3): ``plan_level_reconcile`` / ``apply_level_reconcile``.

Owner, #1159 comment 15380: an exam whose subjects carry levels its list
does not have gets those levels added, and "a way to re-level the subjects
already created is also needed (about 25 on exam 6)". The plan is
``docs/planning/OUTLINE_LEVELS_PLAN.md`` section 6.

The fixture is the plan's own: list ``System, Category, Condition, Topic,
Detail``; subjects stored at ``Subcategory``, ``Subtopic``, ``Task``,
``Task Statement`` and ``Competency``, with repeats under them.
"""
from pathlib import Path

import pytest

from database.exceptions import ValidationError
from database.user_db import UserDatabase

pytestmark = pytest.mark.unit

LIST = ['System', 'Category', 'Condition', 'Topic', 'Detail']


@pytest.fixture
def db(tmp_path: Path):
    database = UserDatabase(db_path=tmp_path / 'reconcile.db', user_id=1, username='rc')
    yield database
    database.close()


@pytest.fixture
def exam(db):
    return db.create_exam_context(exam_name='Tidy', hierarchy_levels=list(LIST))


def _node(db, exam, name, level, parent=None, sort=1, dimension=None):
    node = db.create_subject_node(exam_context=exam.exam_name, name=name,
                                  level_type=level, sort_order=sort,
                                  dimension_id=dimension)
    if parent is not None:
        db.add_edge(parent, node.id, is_primary=True)
    return node.id


def _level(db, sid):
    return db.fetchone('SELECT level_type FROM subject_nodes WHERE id = ?',
                       (sid,))['level_type']


def _names(db, exam):
    return [l.level_name for l in db.get_hierarchy_levels(exam.id)]


def _rows(plan):
    return {c['subject_id']: c for c in plan['candidates']}


@pytest.fixture
def tree(db, exam):
    """Exam 6's shape: unlisted levels, and repeats beneath them."""
    ids = {}
    ids['cardio'] = _node(db, exam, 'Cardio', 'System')
    ids['heart'] = _node(db, exam, 'Heart', 'Category', ids['cardio'])
    ids['valves'] = _node(db, exam, 'Valves', 'Subcategory', ids['heart'])
    ids['valves2'] = _node(db, exam, 'Valve disease', 'Subcategory', ids['valves'])
    ids['ms'] = _node(db, exam, 'Mitral stenosis', 'Condition', ids['valves2'])
    ids['murmur'] = _node(db, exam, 'Murmur', 'Topic', ids['ms'])
    ids['timing'] = _node(db, exam, 'Timing', 'Subtopic', ids['murmur'])
    ids['timing2'] = _node(db, exam, 'Diastolic', 'Subtopic', ids['timing'])
    ids['tasks'] = _node(db, exam, 'Tasks', 'Task')
    ids['dx'] = _node(db, exam, 'Diagnosis', 'Task Statement', ids['tasks'])
    ids['comp'] = _node(db, exam, 'Reasoning', 'Competency', ids['dx'])
    return ids


def test_unlisted_levels_are_counted_and_placed(db, exam, tree):
    plan = db.plan_level_reconcile(exam.id)
    assert plan['listed'] == LIST
    assert plan['unlisted_count'] == 7
    assert {u['name'] for u in plan['unlisted']} == {
        'Subcategory', 'Subtopic', 'Task', 'Task Statement', 'Competency'}
    order = plan['order']
    assert [n for n in order if n in LIST] == LIST
    assert order.index('Subcategory') == order.index('Category') + 1
    assert order.index('Subtopic') == order.index('Topic') + 1
    assert order.index('Task') < order.index('Task Statement') < order.index('Competency')
    assert plan['movable'] == [n for n in order if n not in LIST]


def test_three_chained_repeats_are_fixed_top_down(db, exam):
    """Each child is judged against its parent's PROPOSED level.

    Judged against the parent's stored ``Topic`` every link of the chain
    would be offered ``Detail``; top-down it is Detail, then nothing (the
    bottom of the list), so only one repeat is a row. With a longer list
    the chain steps on, which the second exam shows.
    """
    root = _node(db, exam, 'Root', 'Condition')
    a = _node(db, exam, 'A', 'Topic', root)
    b = _node(db, exam, 'B', 'Topic', a)
    c = _node(db, exam, 'C', 'Topic', b)
    rows = _rows(db.plan_level_reconcile(exam.id))
    assert rows[b]['kind'] == 'repeat' and rows[b]['suggestion'] == 'Detail'
    assert c not in rows, 'Detail is the bottom: the repeat stays the last resort'

    other = db.create_exam_context(
        exam_name='Chain', hierarchy_levels=['A1', 'B1', 'C1', 'D1'])
    r = _node(db, other, 'r', 'A1')
    x = _node(db, other, 'x', 'A1', r)
    y = _node(db, other, 'y', 'A1', x)
    z = _node(db, other, 'z', 'A1', y)
    rows = _rows(db.plan_level_reconcile(other.id))
    assert [rows[s]['suggestion'] for s in (x, y, z)] == ['B1', 'C1', 'D1']
    assert all(rows[s]['kind'] == 'repeat' and rows[s]['checked'] for s in (x, y, z))


def test_repeats_under_new_levels_step_into_the_inserted_level(db, exam, tree):
    rows = _rows(db.plan_level_reconcile(exam.id))
    assert rows[tree['valves2']]['suggestion'] == 'Condition'
    assert rows[tree['timing2']]['suggestion'] == 'Detail'
    assert rows[tree['valves2']]['current'] == 'Subcategory'


def test_odd_one_out_rows_are_unchecked_and_spelling_rows_checked(db, exam):
    parent = _node(db, exam, 'P', 'Condition')
    _node(db, exam, 'one', 'Topic', parent, sort=1)
    _node(db, exam, 'two', 'Topic', parent, sort=2)
    odd = _node(db, exam, 'three', 'Detail', parent, sort=3)
    lower = _node(db, exam, 'four', 'topic', parent, sort=4)
    rows = _rows(db.plan_level_reconcile(exam.id))
    assert rows[odd]['kind'] == 'odd_one_out'
    assert rows[odd]['suggestion'] == 'Topic' and rows[odd]['checked'] is False
    assert rows[lower]['kind'] == 'spelling'
    assert rows[lower]['suggestion'] == 'Topic' and rows[lower]['checked'] is True


def test_the_primary_parent_is_used(db, exam):
    """Judged under the primary parent; the row says it has another."""
    cond = _node(db, exam, 'Cond', 'Condition')
    topic = _node(db, exam, 'Top', 'Topic')
    child = _node(db, exam, 'Shared', 'Topic')
    db.add_edge(cond, child, is_primary=False)
    db.add_edge(topic, child, is_primary=True)
    rows = _rows(db.plan_level_reconcile(exam.id))
    assert rows[child]['parent_id'] == topic
    assert rows[child]['suggestion'] == 'Detail'
    assert rows[child]['other_parents'] == 1


def test_an_order_override_is_honoured(db, exam, tree):
    plan = db.plan_level_reconcile(exam.id)
    order = [n for n in plan['order'] if n != 'Subcategory']
    order.insert(order.index('Detail') + 1, 'Subcategory')
    moved = db.plan_level_reconcile(exam.id, order)
    assert moved['order'] == order
    assert moved['digest'] != plan['digest']


def test_moving_an_existing_level_is_refused(db, exam, tree):
    order = db.plan_level_reconcile(exam.id)['order']
    order.remove('Topic')
    order.insert(0, 'Topic')
    with pytest.raises(ValidationError, match="existing levels"):
        db.plan_level_reconcile(exam.id, order)


def test_a_name_no_subject_uses_cannot_be_added(db, exam, tree):
    order = db.plan_level_reconcile(exam.id)['order'] + ['Invented']
    with pytest.raises(ValidationError, match='Invented'):
        db.plan_level_reconcile(exam.id, order)


def test_apply_adds_the_levels_and_relevels_the_checked(db, exam, tree):
    plan = db.plan_level_reconcile(exam.id)
    checked = [c['subject_id'] for c in plan['candidates'] if c['checked']]
    result = db.apply_level_reconcile(exam.id, None, checked, plan['digest'])
    assert _names(db, exam) == plan['order']
    assert _level(db, tree['valves2']) == 'Condition'
    assert _level(db, tree['timing2']) == 'Detail'
    assert {c['subject_id'] for c in result['changed']} == set(checked)
    assert len(result['added']) == 5
    assert db.plan_level_reconcile(exam.id)['unlisted_count'] == 0


def test_an_unchecked_row_is_left_alone(db, exam, tree):
    plan = db.plan_level_reconcile(exam.id)
    db.apply_level_reconcile(exam.id, None, [], plan['digest'])
    assert _level(db, tree['valves2']) == 'Subcategory'
    assert _names(db, exam) == plan['order']


def test_a_moved_digest_is_refused_with_nothing_written(db, exam, tree):
    plan = db.plan_level_reconcile(exam.id)
    _node(db, exam, 'Late', 'Subtopic', tree['timing2'])
    with pytest.raises(ValidationError, match='changed since'):
        db.apply_level_reconcile(
            exam.id, None, [c['subject_id'] for c in plan['candidates']],
            plan['digest'])
    assert _names(db, exam) == LIST
    assert _level(db, tree['valves2']) == 'Subcategory'


def test_a_subject_not_offered_is_refused(db, exam, tree):
    plan = db.plan_level_reconcile(exam.id)
    with pytest.raises(ValidationError, match='not one Tidy levels offered'):
        db.apply_level_reconcile(exam.id, None, [tree['cardio']], plan['digest'])
    assert _names(db, exam) == LIST


def test_the_apply_is_atomic(db, exam, tree, monkeypatch):
    plan = db.plan_level_reconcile(exam.id)

    def boom(*args, **kwargs):
        raise RuntimeError('fails after the list was written')

    monkeypatch.setattr(db, 'set_subject_levels', boom)
    with pytest.raises(RuntimeError):
        db.apply_level_reconcile(
            exam.id, None, [c['subject_id'] for c in plan['candidates']],
            plan['digest'])
    assert _names(db, exam) == LIST


def test_archived_subjects_are_not_read(db, exam, tree):
    db.delete_subject_subtree(tree['tasks'])
    plan = db.plan_level_reconcile(exam.id)
    assert {u['name'] for u in plan['unlisted']} == {'Subcategory', 'Subtopic'}
