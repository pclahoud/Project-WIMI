"""The entry form's subject list names each subject's active axis (#1131).

The form ranks the Primary search by which axes the entry still needs and
labels each row with its axis. Both read ``dimension_id`` and
``dimension_name`` off ``get_all_subjects_with_aliases_for_exam`` and off the
``getAllSubjectsForExam`` fallback, so both lists must carry them, and an
archived axis must not be named.
"""
from __future__ import annotations

import json
import pathlib
import sys
import tempfile

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).parent.parent.parent / 'src'))

from database import MasterDatabase, UserDatabase  # noqa: E402


@pytest.fixture
def user_db():
    with tempfile.TemporaryDirectory() as tmpdir:
        master = MasterDatabase(data_dir=pathlib.Path(tmpdir))
        user = master.create_user(username='axis_list', display_name='Probe',
                                  user_types=['student'])
        db = UserDatabase(db_path=master.ensure_user_database(user.id),
                          user_id=user.id, username='axis_list')
        yield db
        db.close()
        master.close()


def _seed(db):
    exam = db.create_exam_context(exam_name='Issue 1131')
    system = db.create_dimension(exam_id=exam.id, name='System', display_order=1)
    task = db.create_dimension(exam_id=exam.id, name='Task', display_order=2)
    ids = {}
    for name, dim in (('Cardiology', system), ('Diagnosis', task), ('Loose', None)):
        ids[name] = db.create_subject_node(
            exam_context=exam.exam_name, name=name, level_type='System',
            sort_order=1, dimension_id=dim).id
    return exam, system, task, ids


def _by_name(rows):
    return {r['name']: r for r in rows}


def test_each_row_names_its_axis(user_db):
    exam, system, task, _ids = _seed(user_db)
    rows = _by_name(user_db.get_all_subjects_with_aliases_for_exam(exam.exam_name))
    assert (rows['Cardiology']['dimension_id'], rows['Cardiology']['dimension_name']) == (system, 'System')
    assert (rows['Diagnosis']['dimension_id'], rows['Diagnosis']['dimension_name']) == (task, 'Task')
    assert rows['Loose']['dimension_id'] is None and rows['Loose']['dimension_name'] is None


def test_an_archived_axis_is_not_named(user_db):
    exam, system, _task, ids = _seed(user_db)
    # Archiving cascades to the axis's subjects; put one back by hand so a
    # live subject still names the archived axis, which is the read to guard.
    user_db.archive_dimension(system)
    user_db.conn.execute(
        "UPDATE subject_nodes SET status = 'active', deleted_batch_id = NULL WHERE id = ?",
        (ids['Cardiology'],))
    user_db.conn.commit()
    names = user_db.get_subject_dimension_names(exam.exam_name)
    assert ids['Cardiology'] not in names, names


def test_the_fallback_slot_carries_the_same_fields(user_db):
    from app.bridge import DatabaseBridge
    exam, system, _task, _ids = _seed(user_db)
    bridge = DatabaseBridge(master_db=None, user_db=user_db)
    payload = json.loads(bridge.getAllSubjectsForExam(exam.id))
    assert payload['success'], payload
    rows = _by_name(payload['data'])
    assert rows['Cardiology']['dimension_id'] == system
    assert rows['Cardiology']['dimension_name'] == 'System'
    assert rows['Loose']['dimension_name'] is None
