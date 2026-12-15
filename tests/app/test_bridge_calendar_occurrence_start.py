"""Starting an occurrence of a weekly series writes nothing until the session
is really created (#1058, owner 2026-11-17: *"Remove it."*).

The calendar's Start used to materialise the occurrence's row before Session
setup opened, so a student who backed out left a row behind. Now Session
setup reads the occurrence through ``getPlannedOccurrence`` (no write) and
``startPlannedSession(series_id, {occurrence_date})`` materialises it inside
the start's own transaction, so a start that is refused or fails also leaves
nothing. A row that already existed (Skip, Edit) is kept as it was.

Plain-method bridge tests, no QApplication, as tests/app/test_bridge_*.py do.
"""
from __future__ import annotations

import json

import pytest

from app.bridge import DatabaseBridge
from database.master_db import MasterDatabase
from database.user_db import UserDatabase

START = '2026-10-14'           # a Wednesday; the series falls on Wednesdays
LATER = '2026-10-28'           # an occurrence two weeks on
NOT_ON_RULE = '2026-10-29'     # a Thursday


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


def _ok(response: str):
    payload = json.loads(response)
    assert payload['success'] is True, payload
    return payload.get('data')


def _err(response: str) -> str:
    payload = json.loads(response)
    assert payload['success'] is False, payload
    return payload['error']


def _series(bridge, **fields):
    return _ok(bridge.createPlannedSession(json.dumps({
        'planned_date': START, 'recurrence_rule': 'FREQ=WEEKLY', 'title': 'Weekly block',
        'planned_questions': 40, 'planned_duration_minutes': 60, **fields})))


def _rows(bridge) -> int:
    return bridge.user_db.fetchone("SELECT COUNT(*) AS n FROM planned_sessions")["n"]


def _start_payload(**extra):
    return json.dumps({'total_questions': 40, 'total_incorrect': 6, **extra})


@pytest.mark.unit
def test_reading_an_occurrence_writes_nothing_and_carries_the_series_values(bridge, exam):
    series = _series(bridge, exam_context_id=exam.id)
    before = _rows(bridge)
    occ = _ok(bridge.getPlannedOccurrence(series['id'], LATER))
    assert _rows(bridge) == before, "reading an occurrence created a row"
    assert occ['id'] is None and occ['series_id'] == series['id']
    assert occ['planned_date'] == LATER and occ['status'] == 'planned'
    assert occ['exam_context_id'] == exam.id
    assert occ['title'] == 'Weekly block'
    assert occ['planned_questions'] == 40 and occ['planned_duration_minutes'] == 60


@pytest.mark.unit
def test_reading_an_occurrence_that_has_a_row_returns_that_row(bridge, exam):
    series = _series(bridge, exam_context_id=exam.id)
    child = bridge.user_db.materialise_occurrence(series['id'], LATER)
    bridge.user_db.update_planned_session(child['id'], title='Edited block')
    occ = _ok(bridge.getPlannedOccurrence(series['id'], LATER))
    assert occ['id'] == child['id'] and occ['title'] == 'Edited block'


@pytest.mark.unit
def test_a_date_the_series_does_not_fall_on_is_refused(bridge, exam):
    series = _series(bridge, exam_context_id=exam.id)
    before = _rows(bridge)
    assert 'not a day this series falls on' in _err(
        bridge.getPlannedOccurrence(series['id'], NOT_ON_RULE))
    assert _rows(bridge) == before


@pytest.mark.unit
def test_a_one_off_plan_is_not_a_series(bridge, exam):
    plan = _ok(bridge.createPlannedSession(json.dumps(
        {'planned_date': START, 'exam_context_id': exam.id})))
    assert 'not a series' in _err(bridge.getPlannedOccurrence(plan['id'], START))


@pytest.mark.unit
def test_starting_an_occurrence_by_series_and_date_makes_one_linked_row(bridge, exam):
    series = _series(bridge, exam_context_id=exam.id)
    before = _rows(bridge)
    out = _ok(bridge.startPlannedSession(series['id'], _start_payload(
        occurrence_date=LATER, date_encountered='2026-10-20')))
    assert _rows(bridge) == before + 1, "starting an occurrence should add exactly its own row"
    planned = out['planned']
    assert planned['series_id'] == series['id'] and planned['planned_date'] == LATER
    assert planned['status'] == 'started'
    assert planned['review_session_id'] == out['review_session']['id']
    # The series row itself is untouched: still planned, still the series.
    assert bridge.user_db.get_planned_session(series['id'])['status'] == 'planned'


@pytest.mark.unit
def test_a_refused_occurrence_start_leaves_no_row(bridge):
    """The series has no exam and the start names none, so it is refused.

    Negative control for the single transaction: before #1058 the
    occurrence was materialised (and committed) before the refusal, and this
    count went up by one."""
    series = _series(bridge)                     # exam-less
    before = _rows(bridge)
    assert 'no exam' in _err(bridge.startPlannedSession(
        series['id'], _start_payload(occurrence_date=LATER)))
    assert _rows(bridge) == before, "a refused start left an occurrence row behind"


@pytest.mark.unit
def test_a_start_that_fails_part_way_leaves_no_row(bridge, exam):
    """A failure inside create_review_session rolls the occurrence back too."""
    series = _series(bridge, exam_context_id=exam.id)
    before = _rows(bridge)

    def boom(**_kwargs):
        raise RuntimeError("disk full")

    bridge.user_db.create_review_session = boom
    _err(bridge.startPlannedSession(series['id'], _start_payload(occurrence_date=LATER)))
    assert _rows(bridge) == before, "a failed start left an occurrence row behind"


@pytest.mark.unit
def test_an_occurrence_row_made_earlier_is_started_not_duplicated(bridge, exam):
    series = _series(bridge, exam_context_id=exam.id)
    child = bridge.user_db.materialise_occurrence(series['id'], LATER)
    before = _rows(bridge)
    out = _ok(bridge.startPlannedSession(series['id'], _start_payload(occurrence_date=LATER)))
    assert _rows(bridge) == before
    assert out['planned']['id'] == child['id'] and out['planned']['status'] == 'started'


@pytest.mark.unit
def test_a_refused_start_keeps_a_row_made_earlier(bridge, exam):
    """Skip made the row; a start on it is refused and the row is kept as is."""
    series = _series(bridge, exam_context_id=exam.id)
    child = bridge.user_db.materialise_occurrence(series['id'], LATER)
    bridge.user_db.set_planned_session_status(child['id'], 'skipped')
    before = _rows(bridge)
    assert 'skipped' in _err(bridge.startPlannedSession(
        series['id'], _start_payload(occurrence_date=LATER)))
    assert _rows(bridge) == before
    assert bridge.user_db.get_planned_session(child['id'])['status'] == 'skipped'
