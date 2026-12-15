"""``getReviewSessions``: the limit arity and the one-query timer read (#980).

The slot gained a third registered signature, ``(int, bool, int)``, that
passes ``limit`` to ``get_review_sessions``. The two-argument form is the
original contract and session setup depends on it returning every session
(#202, #978), so it must answer exactly as before -- these tests compare its
response byte for byte with the pre-#980 loop's, including the per-session
``active_round``, which now comes from one batch query instead of one query
per session.
"""
import json
from datetime import datetime, timedelta, date

import pytest

from app.bridge import DatabaseBridge
from app.bridge_helpers import serialize_response
from database.master_db import MasterDatabase
from database.user_db import UserDatabase


@pytest.fixture
def env(tmp_path):
    master = MasterDatabase(data_dir=tmp_path / "m", error_logger=None)
    master.bootstrap_first_user(username="admin", display_name="Admin")
    db = UserDatabase(db_path=tmp_path / "u.db", user_id=1, username="t")
    exam = db.create_exam_context(exam_name="Limit Exam", exam_description="")
    base = datetime(2026, 1, 1, 12, 0, 0)
    ids = []
    for i in range(5):
        sid = db.create_review_session(
            exam_context_id=exam.id, session_name=f"S{i}",
            date_encountered=date(2026, 1, 1 + i), total_questions=10,
            total_incorrect=3,
        ).id
        ids.append(sid)
    db.create_timer_round(ids[1], 25)
    db.create_timer_round(ids[3], 10)
    db.create_timer_round(ids[3], 30)
    # Distinct activity times, so "most recent first" has one answer.
    # updated_at moves too, or tr_review_sessions_updated_at overwrites
    # last_activity_at with CURRENT_TIMESTAMP and every session ties.
    for i, sid in enumerate(ids):
        stamp = (base + timedelta(hours=i)).isoformat(sep=' ')
        db.execute("UPDATE review_sessions SET last_activity_at = ?, updated_at = ? "
                   "WHERE id = ?", (stamp, stamp, sid))
    db.conn.commit()
    bridge = DatabaseBridge(master_db=master, user_db=db)
    yield bridge, db, exam.id, ids
    db.close()
    master.close()


def _pre_980_response(db, exam_id, include_complete):
    """The slot's body before #980, verbatim apart from ``self``, #998's
    ``session_kind`` and #831's ``totals_source``."""
    sessions = db.get_review_sessions(exam_context_id=exam_id,
                                      include_completed=include_complete)
    data = []
    for s in sessions:
        ar = db.get_active_timer_round(s.id)
        data.append({
            'id': s.id, 'user_id': s.user_id, 'exam_context_id': s.exam_context_id,
            'question_source_id': s.question_source_id, 'source_name': s.source_name,
            'session_name': s.session_name, 'date_encountered': s.date_encountered,
            'total_questions': s.total_questions, 'total_incorrect': s.total_incorrect,
            # #831 Wave 0 added where the totals come from ('typed' or
            # 'logged') to every session payload, on purpose.
            'totals_source': s.totals_source,
            'entries_completed': s.entries_completed, 'session_status': s.session_status,
            'started_at': s.started_at, 'completed_at': s.completed_at,
            'last_activity_at': s.last_activity_at,
            'session_duration_minutes': s.session_duration_minutes,
            # #998 added the session's kind to every session payload; it is
            # the one key since #980's body, added on purpose.
            'session_kind': s.session_kind,
            'total_break_seconds': s.total_break_seconds,
            'timer_paused_at': s.timer_paused_at,
            'active_round': ar.to_dict() if ar else None,
        })
    return serialize_response(True, data=data)


@pytest.mark.parametrize('include_complete', [True, False])
def test_the_two_argument_form_is_unchanged_byte_for_byte(env, include_complete):
    bridge, db, exam_id, ids = env
    got = bridge.getReviewSessions(exam_id, include_complete)
    assert got == _pre_980_response(db, exam_id, include_complete)
    data = json.loads(got)['data']
    assert len(data) == len(ids)
    # The comparison means something only if some rounds are present.
    assert sum(1 for s in data if s['active_round']) == 2


def test_the_limit_returns_the_most_recently_active(env):
    bridge, db, exam_id, ids = env
    data = json.loads(bridge.getReviewSessions(exam_id, True, 2))['data']
    assert [s['id'] for s in data] == [ids[4], ids[3]]
    assert data[1]['active_round']['duration_minutes'] == 30
    full = json.loads(bridge.getReviewSessions(exam_id, True))['data']
    assert data == full[:2]


@pytest.mark.parametrize('limit', [0, -1])
def test_a_limit_of_zero_or_less_means_all(env, limit):
    bridge, db, exam_id, ids = env
    assert bridge.getReviewSessions(exam_id, True, limit) == bridge.getReviewSessions(exam_id, True)


def test_the_timer_is_read_in_one_query(env):
    bridge, db, exam_id, ids = env
    statements = []
    db.conn.set_trace_callback(statements.append)
    try:
        bridge.getReviewSessions(exam_id, True)
    finally:
        db.conn.set_trace_callback(None)
    timer = [s for s in statements if 'session_timer_rounds' in s]
    assert len(timer) == 1, timer


def test_both_signatures_are_registered_on_the_meta_object(env):
    """QWebChannel resolves an overload by argument count, so each arity has
    to be a registered signature, not just a Python default."""
    bridge = env[0]
    meta = bridge.metaObject()
    signatures = {bytes(meta.method(i).methodSignature()).decode()
                  for i in range(meta.methodCount())}
    assert 'getReviewSessions(int,bool)' in signatures
    assert 'getReviewSessions(int,bool,int)' in signatures


def test_no_user_database_is_refused(tmp_path):
    master = MasterDatabase(data_dir=tmp_path / "m", error_logger=None)
    try:
        bridge = DatabaseBridge(master_db=master, user_db=None)
        for args in ((1, True), (1, True, 5)):
            assert json.loads(bridge.getReviewSessions(*args))['success'] is False
    finally:
        master.close()


def test_the_entry_browser_filter_sends_every_session(env):
    """``getSessionsForFilter`` capped at 50 with nothing saying so, so the
    entry browser could not filter by a student's oldest sessions. The
    dropdown now bounds what it DRAWS and searches the rest (#980), which
    only works if the slot sends the rest."""
    bridge, db, exam_id, ids = env
    for i in range(51 - len(ids)):
        db.create_review_session(
            exam_context_id=exam_id, session_name=f"Extra {i}",
            date_encountered=date(2026, 2, 1), total_questions=5, total_incorrect=1,
        )
    data = json.loads(bridge.getSessionsForFilter(exam_id))['data']
    assert len(data) == 51
