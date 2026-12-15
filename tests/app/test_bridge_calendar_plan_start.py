"""Starting a planned session takes what the student chose on Session setup
(#1045), an exam-less plan keeps the exam it was started with (#1046), and a
planned question count has the dialog's ceiling and a student's wording
(#1057 item 3).

Plain-method bridge tests, no QApplication, as tests/app/test_bridge_*.py do;
they go through the ``startPlannedSession`` slot the page calls, so the
payload keys and the database method are tested together.
"""
from __future__ import annotations

import json

import pytest

from app.bridge import DatabaseBridge
from database.exceptions import PlannedSessionError
from database.master_db import MasterDatabase
from database.user_db import UserDatabase

DAY = '2026-10-14'


@pytest.fixture
def bridge(tmp_path):
    master = MasterDatabase(data_dir=tmp_path / "data", error_logger=None)
    user = master.create_user(username="planner", display_name="Planner")
    db = UserDatabase(db_path=master.ensure_user_database(user.id),
                      user_id=user.id, username=user.username)
    b = DatabaseBridge(master_db=master, user_db=db)
    yield b
    db.close()
    master.close()


@pytest.fixture
def exam(bridge):
    return bridge.user_db.create_exam_context(exam_name="Step X")


@pytest.fixture
def bank(bridge, exam):
    return bridge.user_db.create_question_source(source_name="UWorld", exam_context=exam.exam_name)


def _ok(response: str):
    payload = json.loads(response)
    assert payload['success'] is True, payload
    return payload.get('data')


def _err(response: str) -> str:
    payload = json.loads(response)
    assert payload['success'] is False, payload
    return payload['error']


def _plan(bridge, **fields):
    return _ok(bridge.createPlannedSession(json.dumps({'planned_date': DAY, **fields})))


def _start(bridge, plan_id, **extra):
    body = {'total_questions': 20, 'total_incorrect': 4, **extra}
    return bridge.startPlannedSession(plan_id, json.dumps(body))


def _session_row(bridge, session_id):
    return bridge.user_db.fetchone(
        "SELECT question_source_id, session_duration_minutes, exam_context_id "
        "FROM review_sessions WHERE id = ?", (session_id,))


# ---------------------------------------------------------------- #1045


@pytest.mark.unit
def test_the_bank_and_length_chosen_on_the_form_reach_the_session(bridge, exam, bank):
    """The issue's own reproduction: a plan with bank *Any* and no length,
    started with UWorld and 45 minutes, made a session with neither."""
    plan = _plan(bridge, exam_context_id=exam.id, title='Overdue plan')
    out = _ok(_start(bridge, plan['id'], exam_context_id=exam.id,
                     question_source_id=bank.id, session_duration_minutes=45))
    row = _session_row(bridge, out['review_session']['id'])
    assert row['question_source_id'] == bank.id
    assert row['session_duration_minutes'] == 45
    assert out['planned']['status'] == 'started'


@pytest.mark.unit
def test_no_time_limit_on_the_form_overrides_the_plans_length(bridge, exam, bank):
    """``null`` is a choice (No limit), not "not said"."""
    plan = _plan(bridge, exam_context_id=exam.id, question_source_id=bank.id,
                 planned_duration_minutes=30)
    out = _ok(_start(bridge, plan['id'], question_source_id=bank.id,
                     session_duration_minutes=None))
    assert _session_row(bridge, out['review_session']['id'])['session_duration_minutes'] is None


@pytest.mark.unit
def test_a_caller_that_omits_them_still_gets_the_plans_values(bridge, exam, bank):
    """The old payload shape keeps working: the slot's signature did not change."""
    plan = _plan(bridge, exam_context_id=exam.id, question_source_id=bank.id,
                 planned_duration_minutes=30)
    out = _ok(_start(bridge, plan['id']))
    row = _session_row(bridge, out['review_session']['id'])
    assert row['question_source_id'] == bank.id
    assert row['session_duration_minutes'] == 30


@pytest.mark.unit
def test_a_chosen_bank_not_on_the_exam_is_refused_and_nothing_is_written(bridge, exam):
    other = bridge.user_db.create_exam_context(exam_name="Other")
    elsewhere = bridge.user_db.create_question_source(source_name="Elsewhere",
                                                      exam_context=other.exam_name)
    plan = _plan(bridge, exam_context_id=exam.id)
    before = bridge.user_db.fetchone("SELECT COUNT(*) AS n FROM review_sessions")['n']
    message = _err(_start(bridge, plan['id'], question_source_id=elsewhere.id))
    assert 'not listed on this exam' in message
    assert bridge.user_db.fetchone("SELECT COUNT(*) AS n FROM review_sessions")['n'] == before
    assert bridge.user_db.get_planned_session(plan['id'])['status'] == 'planned'


@pytest.mark.unit
def test_a_bad_length_from_the_form_is_a_sentence(bridge, exam):
    plan = _plan(bridge, exam_context_id=exam.id)
    message = _err(_start(bridge, plan['id'], session_duration_minutes=5000))
    assert 'minutes between 1 and 1440' in message
    assert 'session_duration_minutes' not in message


# ---------------------------------------------------------------- #1046


@pytest.mark.unit
def test_an_exam_less_plan_starts_under_the_exam_chosen_and_keeps_it(bridge, exam, bank):
    plan = _plan(bridge, title='No exam yet')
    assert plan['exam_context_id'] is None
    out = _ok(_start(bridge, plan['id'], exam_context_id=exam.id,
                     question_source_id=bank.id, session_duration_minutes=None))
    assert _session_row(bridge, out['review_session']['id'])['exam_context_id'] == exam.id
    assert out['planned']['exam_context_id'] == exam.id


@pytest.mark.unit
def test_an_exam_less_plan_without_an_exam_is_still_refused(bridge):
    plan = _plan(bridge)
    assert 'no exam' in _err(_start(bridge, plan['id']))


# ---------------------------------------------------------------- #1057 item 3


@pytest.mark.unit
@pytest.mark.parametrize('questions', [0, 1001, 5000])
def test_a_question_count_outside_the_dialogs_range_is_refused_in_words(bridge, questions):
    message = _err(bridge.createPlannedSession(json.dumps(
        {'planned_date': DAY, 'planned_questions': questions})))
    assert message == 'The number of questions must be a whole number between 1 and 1000.'


@pytest.mark.unit
def test_the_dialogs_own_maximum_is_accepted(bridge):
    assert _plan(bridge, planned_questions=1000)['planned_questions'] == 1000


@pytest.mark.unit
def test_editing_a_plan_has_the_same_ceiling(bridge):
    plan = _plan(bridge, planned_questions=40)
    message = _err(bridge.updatePlannedSession(plan['id'], json.dumps({'planned_questions': 5000})))
    assert 'planned_questions' not in message and 'between 1 and 1000' in message


@pytest.mark.unit
def test_no_planned_session_error_names_a_column(bridge):
    """Every length and count message is in the student's words."""
    db = bridge.user_db
    cases = [
        lambda: db.create_planned_session(DAY, planned_duration_minutes=0),
        lambda: db.create_planned_session(DAY, planned_questions=5000),
        lambda: db.create_session_template('T', default_questions=5000),
        lambda: db.create_session_template('T', default_duration_minutes=0),
    ]
    for case in cases:
        with pytest.raises(PlannedSessionError) as exc:
            case()
        text = str(exc.value)
        assert '_' not in text, text
