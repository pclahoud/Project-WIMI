"""``get_active_timer_rounds`` is the batch form of ``get_active_timer_round``
(#980).

``getReviewSessions`` used to call ``get_active_timer_round`` once per session
(N + 1 queries). The batch method replaces that loop, so it has to give, for
every session id, exactly what the single-session method gives: the same
"active" predicate (``ended_at IS NULL``) and the same choice when a session
has more than one active round (the highest ``round_number``). The fixture
covers each shape that could tell the two apart.
"""
from datetime import date

import pytest

from database.user_db import UserDatabase


@pytest.fixture
def db(tmp_path):
    db = UserDatabase(str(tmp_path / "u.db"), user_id=1, username="t")
    exam = db.create_exam_context(exam_name="Batch Timer Exam", exam_description="")

    def session(name):
        return db.create_review_session(
            exam_context_id=exam.id, session_name=name,
            date_encountered=date.today(), total_questions=10, total_incorrect=2,
        ).id

    ids = {
        'none': session('no rounds'),
        'one_active': session('one active round'),
        'ended_then_active': session('ended then active'),
        'all_ended': session('every round ended'),
        'two_active': session('two active rounds'),
    }
    db.create_timer_round(ids['one_active'], 25)

    db.create_timer_round(ids['ended_then_active'], 10)  # ended by the next
    db.create_timer_round(ids['ended_then_active'], 20)

    r = db.create_timer_round(ids['all_ended'], 15)
    db.end_timer_round(r.id)

    # create_timer_round ends the previous round, so two active rounds on one
    # session only exist through a direct write -- the case where "which one"
    # matters. The single-session method takes the highest round_number.
    for rn, minutes in ((1, 5), (2, 7)):
        db.execute(
            "INSERT INTO session_timer_rounds "
            "(review_session_id, round_number, duration_minutes) VALUES (?, ?, ?)",
            (ids['two_active'], rn, minutes),
        )
    db.conn.commit()
    yield db, ids
    db.close()


def test_the_batch_matches_the_single_session_method_for_every_session(db):
    db, ids = db
    batch = db.get_active_timer_rounds(ids.values())
    for label, sid in ids.items():
        single = db.get_active_timer_round(sid)
        got = batch.get(sid)
        assert (got.to_dict() if got else None) == (single.to_dict() if single else None), label


def test_the_shapes_are_the_ones_the_fixture_means(db):
    """Without this the comparison above could pass on a fixture where every
    session has no active round at all."""
    db, ids = db
    batch = db.get_active_timer_rounds(ids.values())
    assert ids['none'] not in batch
    assert ids['all_ended'] not in batch
    assert batch[ids['one_active']].duration_minutes == 25
    assert batch[ids['ended_then_active']].duration_minutes == 20
    assert batch[ids['two_active']].round_number == 2
    assert batch[ids['two_active']].duration_minutes == 7


def test_it_is_one_query(db):
    db, ids = db
    statements = []
    db.conn.set_trace_callback(statements.append)
    try:
        db.get_active_timer_rounds(list(ids.values()))
    finally:
        db.conn.set_trace_callback(None)
    assert len([s for s in statements if 'session_timer_rounds' in s]) == 1


def test_an_empty_list_asks_nothing(db):
    db, _ = db
    assert db.get_active_timer_rounds([]) == {}
