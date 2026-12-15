"""Bridge: the exam wizard's level rename and add travel in ``saveExamEdit`` (#449).

The wizard's edit save is one call and one transaction (#874). The levels
ride in it as ``levels: [{id, name}]``, so a rename and the subjects that
follow it are saved with the rest of the edit or not at all, and a refusal
comes back as ``success=false`` with a sentence (#240), never an
``IntegrityError``.
"""
import json
import tempfile
from pathlib import Path
from typing import Generator

import pytest

from app.bridge import DatabaseBridge
from database.master_db import MasterDatabase
from database.user_db import UserDatabase


@pytest.fixture
def dbs() -> Generator[tuple, None, None]:
    with tempfile.TemporaryDirectory() as tmp:
        user_db = UserDatabase(db_path=Path(tmp) / 'u.db', user_id=1, username='u')
        master_db = MasterDatabase(data_dir=Path(tmp) / 'm', error_logger=None)
        master_db.bootstrap_first_user(username='admin', display_name='Admin')
        yield user_db, DatabaseBridge(master_db=master_db, user_db=user_db)
        user_db.close()
        master_db.close()


def _levels(bridge, exam_id):
    response = json.loads(bridge.getHierarchyLevels(exam_id))
    assert response['success'], response
    return response['data']


def _save(bridge, exam_id, levels, settings=None):
    return json.loads(bridge.saveExamEdit(exam_id, json.dumps({
        'settings': settings or {}, 'length': None, 'dimensions': None,
        'levels': levels})))


def test_save_exam_edit_renames_and_adds(dbs):
    user_db, bridge = dbs
    exam = user_db.create_exam_context(exam_name='Bridge Levels')
    subject = user_db.create_subject_node(exam_context='Bridge Levels',
                                          name='Heart', level_type='Topic').id
    levels = [{'id': l['id'], 'name': 'Chapter' if l['level_name'] == 'Topic'
               else l['level_name']} for l in _levels(bridge, exam.id)]
    levels.append({'id': None, 'name': 'Detail'})

    response = _save(bridge, exam.id, levels)

    assert response['success'] is True, response
    listed = _levels(bridge, exam.id)
    # #1159: an added level reports its id and its 1-based place in the list.
    assert response['data']['levels'] == {
        'renamed': [{'from': 'Topic', 'to': 'Chapter', 'subjects': 1}],
        'added': [{'name': 'Detail', 'id': listed[-1]['id'], 'position': 6}]}
    assert [l['level_name'] for l in listed] == [
        'System', 'Subsystem', 'Chapter', 'Subtopic', 'Child', 'Detail']
    assert user_db.fetchone('SELECT level_type FROM subject_nodes WHERE id = ?',
                            (subject,))['level_type'] == 'Chapter'
    # getExamContext's own copy of the list, which the wizard also reads.
    exam_data = json.loads(bridge.getExamContext(exam.id))['data']
    assert exam_data['hierarchy_levels'][2] == 'Chapter'


def test_a_collision_is_a_sentence_and_saves_nothing(dbs):
    user_db, bridge = dbs
    exam = user_db.create_exam_context(exam_name='Bridge Clash')
    levels = [{'id': l['id'], 'name': 'System' if l['level_name'] == 'Topic'
               else l['level_name']} for l in _levels(bridge, exam.id)]

    response = _save(bridge, exam.id, levels, {'exam_description': 'changed'})

    assert response['success'] is False
    assert response['error'].startswith('Nothing was saved.')
    assert 'already called "System"' in response['error']
    assert 'IntegrityError' not in response['error']
    assert user_db.get_exam_context_config(exam.id).exam_description != 'changed'
    assert [l['level_name'] for l in _levels(bridge, exam.id)][2] == 'Topic'


def test_no_levels_key_leaves_them_alone(dbs):
    user_db, bridge = dbs
    exam = user_db.create_exam_context(exam_name='Bridge Alone')
    response = json.loads(bridge.saveExamEdit(exam.id, json.dumps(
        {'settings': {'exam_description': 'x'}})))
    assert response['success'] is True, response
    assert response['data']['levels'] is None
    assert len(_levels(bridge, exam.id)) == 5


def test_create_refuses_a_blank_level_with_a_sentence(dbs):
    _, bridge = dbs
    response = json.loads(bridge.createExamContext(
        'Bridge Blank', '', '', '', json.dumps(['System', '  ']), ''))
    assert response['success'] is False
    assert response['error'] == 'Level 2 needs a name.'
