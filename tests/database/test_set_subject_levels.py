"""The one write path for a subject's level (#1159 Wave 0).

``HierarchyMixin.set_subject_levels``: a target must be a listed level of the
subject's own exam and is stored in the list's spelling; the whole batch is
written or none of it. ``require_listed=False`` and ``include_archived=True``
exist for an undo only. ``updateSubjectNode``'s level path goes through it.
"""
import json
from pathlib import Path

import pytest

from app.bridge import DatabaseBridge
from database.exceptions import ValidationError
from database.master_db import MasterDatabase
from database.user_db import UserDatabase

pytestmark = pytest.mark.unit


@pytest.fixture
def db(tmp_path: Path):
    database = UserDatabase(db_path=tmp_path / 'set.db', user_id=1, username='set')
    yield database
    database.close()


@pytest.fixture
def exam(db):
    return db.create_exam_context(exam_name='Set Levels')


def _subject(db, exam, name, level='Topic'):
    return db.create_subject_node(exam_context=exam.exam_name, name=name,
                                  level_type=level).id


def _level_of(db, subject_id):
    return db.fetchone('SELECT level_type FROM subject_nodes WHERE id = ?',
                       (subject_id,))['level_type']


def test_a_listed_level_is_written(db, exam):
    a = _subject(db, exam, 'A')
    result = db.set_subject_levels([{'subject_id': a, 'level_type': 'Subtopic'}])
    assert _level_of(db, a) == 'Subtopic'
    assert result['changed'] == [{'subject_id': a, 'from': 'Topic', 'to': 'Subtopic'}]


def test_an_unlisted_level_is_refused(db, exam):
    a = _subject(db, exam, 'A')
    with pytest.raises(ValidationError, match='not a level in the list'):
        db.set_subject_levels([(a, 'Domain')])
    assert _level_of(db, a) == 'Topic'


def test_the_lists_spelling_is_stored(db, exam):
    a = _subject(db, exam, 'A', 'topic')
    result = db.set_subject_levels([(a, '  TOPIC ')])
    assert _level_of(db, a) == 'Topic'
    assert result['changed'] == [{'subject_id': a, 'from': 'topic', 'to': 'Topic'}]


def test_a_level_the_subject_already_has_changes_nothing(db, exam):
    a = _subject(db, exam, 'A')
    assert db.set_subject_levels([(a, 'topic')])['changed'] == []


def test_the_batch_is_all_or_nothing(db, exam):
    a = _subject(db, exam, 'A')
    b = _subject(db, exam, 'B')
    with pytest.raises(ValidationError):
        db.set_subject_levels([(a, 'Subtopic'), (b, 'Nowhere')])
    assert (_level_of(db, a), _level_of(db, b)) == ('Topic', 'Topic')


def test_a_subject_named_twice_is_refused(db, exam):
    a = _subject(db, exam, 'A')
    with pytest.raises(ValidationError, match='twice'):
        db.set_subject_levels([(a, 'Subtopic'), (a, 'Child')])


def test_an_archived_subject_is_skipped_unless_an_undo_asks(db, exam):
    a = _subject(db, exam, 'A')
    db.execute("UPDATE subject_nodes SET status = 'archived' WHERE id = ?", (a,))
    db.conn.commit()

    assert db.set_subject_levels([(a, 'Subtopic')])['changed'] == []
    assert _level_of(db, a) == 'Topic'

    db.set_subject_levels([(a, 'Subtopic')], include_archived=True)
    assert _level_of(db, a) == 'Subtopic'


def test_an_undo_may_put_back_an_unlisted_level(db, exam):
    a = _subject(db, exam, 'A')
    db.set_subject_levels([(a, 'Gone Level')], require_listed=False)
    assert _level_of(db, a) == 'Gone Level'


def test_each_subject_is_checked_against_its_own_exams_list(db, exam):
    other = db.create_exam_context(exam_name='Set Levels Two')
    level = db.get_hierarchy_levels(other.id)[2]
    db.update_hierarchy_level(level.id, level_name='Chapter')
    mine = _subject(db, exam, 'Mine')
    theirs = _subject(db, other, 'Theirs', 'Chapter')

    with pytest.raises(ValidationError):
        db.set_subject_levels([(mine, 'Chapter')])
    db.set_subject_levels([(theirs, 'Subtopic')])
    assert _level_of(db, theirs) == 'Subtopic'


# ----------------------------------------------------- updateSubjectNode

@pytest.fixture
def bridge(db, tmp_path):
    master = MasterDatabase(data_dir=tmp_path / 'master', error_logger=None)
    master.bootstrap_first_user(username='admin', display_name='Admin')
    yield DatabaseBridge(master_db=master, user_db=db)
    master.close()


def test_update_subject_node_writes_a_level_through_the_one_path(bridge, db, exam):
    a = _subject(db, exam, 'A')
    payload = json.loads(bridge.updateSubjectNode(a, json.dumps({'level_type': 'subtopic'})))
    assert payload['success'] is True, payload
    assert payload['data']['level_type'] == 'Subtopic'
    assert _level_of(db, a) == 'Subtopic'


def test_update_subject_node_refuses_an_unlisted_level_and_writes_nothing(bridge, db, exam):
    a = _subject(db, exam, 'A')
    payload = json.loads(bridge.updateSubjectNode(
        a, json.dumps({'name': 'Renamed', 'level_type': 'Domain'})))
    assert payload['success'] is False
    assert 'not a level' in payload['error']
    assert _level_of(db, a) == 'Topic'
    assert db.get_subject_node(a).name == 'A'
