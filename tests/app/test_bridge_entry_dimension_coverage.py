"""The entry form's dimension notice has a slot, and it is not mechanism B's (#442).

#209 deleted `validateEntryDimensions` with the rest of mechanism B and
asserts it stays gone. The notice therefore reads a slot with a new name,
`getEntryDimensionCoverage`, which takes the primary subjects on screen
rather than a saved entry. These tests call it as a plain method.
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
def temp_dir() -> Generator[Path, None, None]:
    with tempfile.TemporaryDirectory() as tmpdir:
        yield Path(tmpdir)


@pytest.fixture
def user_db(temp_dir: Path) -> Generator[UserDatabase, None, None]:
    db = UserDatabase(db_path=temp_dir / 'u.db', user_id=1, username='test_user')
    db._ensure_phase7_schema()
    yield db
    db.close()


@pytest.fixture
def master_db(temp_dir: Path) -> Generator[MasterDatabase, None, None]:
    db = MasterDatabase(data_dir=temp_dir / 'master', error_logger=None)
    yield db
    db.close()


@pytest.fixture
def bridge(user_db, master_db) -> DatabaseBridge:
    master_db.bootstrap_first_user(username='admin', display_name='Admin')
    return DatabaseBridge(master_db=master_db, user_db=user_db)


@pytest.fixture
def two_axis_exam(user_db):
    exam = user_db.create_exam_context(exam_name='Bridge 442')
    system = user_db.create_dimension(exam_id=exam.id, name='System',
                                      display_order=1, is_required=True,
                                      allow_multiple=False)
    task = user_db.create_dimension(exam_id=exam.id, name='Task',
                                    display_order=2, is_required=False,
                                    allow_multiple=True)
    cardio = user_db.create_subject_node(exam_context=exam.exam_name, name='Cardio',
                                         level_type='System', dimension_id=system)
    renal = user_db.create_subject_node(exam_context=exam.exam_name, name='Renal',
                                        level_type='System', dimension_id=system)
    diagnosis = user_db.create_subject_node(exam_context=exam.exam_name,
                                            name='Diagnosis', level_type='System',
                                            dimension_id=task)
    return exam, {'Cardio': cardio.id, 'Renal': renal.id,
                  'Diagnosis': diagnosis.id}


def _call(bridge, exam_id, ids):
    return json.loads(bridge.getEntryDimensionCoverage(exam_id, json.dumps(ids)))


def test_the_slot_names_the_missing_required_axis(bridge, two_axis_exam):
    exam, s = two_axis_exam
    payload = _call(bridge, exam.id, [s['Diagnosis']])
    assert payload['success'] is True
    assert [d['dimension_name'] for d in payload['data']['missing_dimension_details']] \
        == ['System']


def test_the_slot_reports_over_tagging(bridge, two_axis_exam):
    exam, s = two_axis_exam
    payload = _call(bridge, exam.id, [s['Cardio'], s['Renal']])
    data = payload['data']
    assert data['missing_dimension_details'] == []
    assert [(d['dimension_name'], d['count']) for d in data['over_tagged_dimensions']] \
        == [('System', 2)]


def test_the_slot_answers_complete_when_nothing_is_wrong(bridge, two_axis_exam):
    exam, s = two_axis_exam
    data = _call(bridge, exam.id, [s['Cardio'], s['Diagnosis']])['data']
    assert data['is_complete'] is True
    assert data['over_tagged_dimensions'] == []


def test_a_malformed_list_is_a_sentence_not_a_traceback(bridge, two_axis_exam):
    exam, _ = two_axis_exam
    payload = json.loads(bridge.getEntryDimensionCoverage(exam.id, '{"a": 1}'))
    assert payload['success'] is False
    assert 'list' in payload['error']


def test_no_user_database_is_reported(master_db):
    bridge = DatabaseBridge(master_db=master_db, user_db=None)
    payload = json.loads(bridge.getEntryDimensionCoverage(1, '[]'))
    assert payload['success'] is False


def test_it_is_a_new_name_and_mechanism_b_stays_gone():
    """#209's guard asserts `validateEntryDimensions` is not published; the
    notice must not have brought it back under its old name."""
    assert hasattr(DatabaseBridge, 'getEntryDimensionCoverage')
    assert not hasattr(DatabaseBridge, 'validateEntryDimensions')
