"""The record of an assistant loop run (#1102 Wave 0, m059).

Owner's decisions on #1102: a run is one question at a time with progress
in the database (4), its defaults are 40 questions and a 3 s pause,
remembered (5), it belongs to a review session (6), three failed questions
in a row pause it (7) and a refused removal is a skip (8).
"""
from __future__ import annotations

import pytest

from database import UserDatabase
from database.domains.assistant_loops import FAILURES_TO_PAUSE, MAX_NOTE_CHARS
from database.domains.preferences import PREFERENCE_REFUSALS
from database.exceptions import ValidationError

pytestmark = pytest.mark.unit


@pytest.fixture
def db(tmp_path):
    d = UserDatabase(tmp_path / "u.db", 1, "nora")
    yield d
    d.close()


@pytest.fixture
def session_id(db):
    exam = db.create_exam_context(exam_name="Step 1", hierarchy_levels=["System"])
    return db.create_review_session(exam.id, 40, 10).id


def _running(db, session_id, **kw):
    run = db.create_loop_run("Log each question", session_id=session_id, **kw)
    batch = db.create_assistant_batch("panel", title="Loop run")
    db.set_loop_run_batch(run["id"], batch["id"])
    return db.set_loop_run_status(run["id"], "running")


# -- the preferences (decision 5) ---------------------------------------------

def test_defaults_are_40_and_3_and_are_remembered(db):
    assert (db.get_loop_question_cap(), db.get_loop_pause_seconds()) == (40, 3)
    assert db.set_loop_question_cap(12) == 12
    assert db.set_loop_pause_seconds(7) == 7
    assert (db.get_loop_question_cap(), db.get_loop_pause_seconds()) == (12, 7)
    assert db.set_loop_question_cap(None) == 40
    assert db.set_loop_pause_seconds(None) == 3


@pytest.mark.parametrize("setter, bad", [
    ("set_loop_question_cap", 0), ("set_loop_question_cap", 201),
    ("set_loop_question_cap", "40"), ("set_loop_question_cap", True),
    ("set_loop_pause_seconds", 0), ("set_loop_pause_seconds", 31),
    ("set_loop_pause_seconds", 2.5),
])
def test_out_of_range_is_refused_never_clamped(db, setter, bad):
    with pytest.raises(ValidationError):
        getattr(db, setter)(bad)


@pytest.mark.parametrize("low, high, setter", [
    (1, 200, "set_loop_question_cap"), (1, 30, "set_loop_pause_seconds")])
def test_the_ends_of_the_range_are_allowed(db, low, high, setter):
    assert getattr(db, setter)(low) == low
    assert getattr(db, setter)(high) == high


def test_a_stored_value_no_wimi_wrote_reads_as_the_default(db):
    db.get_preferences()
    with db.transaction():
        db.execute("UPDATE user_preferences SET loop_question_cap = 999,"
                   " loop_pause_seconds = 'x'")
    assert (db.get_loop_question_cap(), db.get_loop_pause_seconds()) == (40, 3)


@pytest.mark.parametrize("field", ["loop_question_cap", "loop_pause_seconds"])
def test_the_flat_save_and_a_proposal_cannot_write_them(db, field):
    with pytest.raises(ValidationError, match=f"set_{field}"):
        db.update_preferences(**{field: 10})
    assert field in PREFERENCE_REFUSALS
    with pytest.raises(ValidationError, match="no assistant can propose it"):
        db.validate_preference_changes({field: 10})


# -- creating a run -------------------------------------------------------------

def test_a_new_run_waits_and_takes_the_remembered_numbers(db, session_id):
    db.set_loop_question_cap(25)
    run = db.create_loop_run("  Log each question  ", session_id=session_id)
    assert run["status"] == "waiting"
    assert (run["instruction"], run["collect_mode"]) == ("Log each question", "metadata")
    assert (run["question_cap"], run["pause_seconds"]) == (25, 3)
    assert (run["started_by"], run["batch_id"]) == ("panel", None)
    assert run["items_total"] == 0
    # Creating a run remembers nothing; the caller decides that.
    db.create_loop_run("x", session_id=session_id, question_cap=5, pause_seconds=9)
    assert (db.get_loop_question_cap(), db.get_loop_pause_seconds()) == (25, 3)


@pytest.mark.parametrize("kwargs, match", [
    ({"instruction": "  "}, "instruction"),
    ({"collect_mode": "everything"}, "collects"),
    ({"question_cap": 500}, "questions"),
    ({"pause_seconds": 0}, "pause"),
    ({"started_by": ""}, "who started"),
    ({"session_id": 9999}, "review session"),
    ({"batch_id": 9999}, "batch"),
])
def test_creating_a_run_refuses_with_a_sentence(db, session_id, kwargs, match):
    args = {"instruction": "Log", "session_id": session_id, **kwargs}
    instruction = args.pop("instruction")
    with pytest.raises(ValidationError, match=match):
        db.create_loop_run(instruction, **args)
    assert db.list_loop_runs() == []


def test_an_outside_client_names_itself(db, session_id):
    run = db.create_loop_run("Log", session_id=session_id, started_by="Claude Desktop",
                             collect_mode="with_text")
    assert (run["started_by"], run["collect_mode"]) == ("Claude Desktop", "with_text")


# -- the run's status -------------------------------------------------------------

def test_a_run_needs_its_batch_before_it_runs(db, session_id):
    run = db.create_loop_run("Log", session_id=session_id)
    with pytest.raises(ValidationError, match="batch"):
        db.set_loop_run_status(run["id"], "running")
    batch = db.create_assistant_batch("panel")
    db.set_loop_run_batch(run["id"], batch["id"])
    other = db.create_assistant_batch("panel")
    with pytest.raises(ValidationError, match="already has its batch"):
        db.set_loop_run_batch(run["id"], other["id"])
    assert db.set_loop_run_status(run["id"], "running")["status"] == "running"


def test_pause_keeps_a_reason_and_resume_clears_it(db, session_id):
    run = _running(db, session_id)
    paused = db.set_loop_run_status(run["id"], "paused", pause_reason="pane_touched")
    assert (paused["status"], paused["pause_reason"]) == ("paused", "pane_touched")
    assert [r["id"] for r in db.list_loop_runs(statuses=("paused",))] == [run["id"]]
    resumed = db.set_loop_run_status(run["id"], "running", pause_reason="ignored")
    assert (resumed["status"], resumed["pause_reason"]) == ("running", None)


@pytest.mark.parametrize("final", ["finished", "stopped"])
def test_finished_and_stopped_are_final(db, session_id, final):
    run = _running(db, session_id)
    db.set_loop_run_status(run["id"], final)
    for status in ("running", "paused", "waiting"):
        with pytest.raises(ValidationError, match=f"A {final} loop run cannot"):
            db.set_loop_run_status(run["id"], status)


def test_a_waiting_run_cannot_finish_or_pause(db, session_id):
    run = db.create_loop_run("Log", session_id=session_id)
    for status in ("paused", "finished"):
        with pytest.raises(ValidationError):
            db.set_loop_run_status(run["id"], status)
    assert db.set_loop_run_status(run["id"], "stopped",
                                  pause_reason="declined")["pause_reason"] == "declined"


def test_a_restart_finds_a_running_run_paused(db, session_id):
    running = _running(db, session_id)
    waiting = db.create_loop_run("Log", session_id=session_id)
    assert db.pause_running_loop_runs() == 1
    assert db.get_loop_run(running["id"])["status"] == "paused"
    assert db.get_loop_run(running["id"])["pause_reason"] == "closed"
    assert db.get_loop_run(waiting["id"])["status"] == "waiting"


def test_list_filters_by_session_newest_first(db, session_id):
    exam = db.create_exam_context(exam_name="Step 2", hierarchy_levels=["System"])
    other = db.create_review_session(exam.id, 10, 2).id
    a = db.create_loop_run("a", session_id=session_id)
    b = db.create_loop_run("b", session_id=session_id)
    db.create_loop_run("c", session_id=other)
    assert [r["id"] for r in db.list_loop_runs(session_id=session_id)] == [b["id"], a["id"]]
    assert len(db.list_loop_runs()) == 3
    with pytest.raises(ValidationError):
        db.list_loop_runs(statuses=("asleep",))


# -- questions --------------------------------------------------------------------

def test_items_are_numbered_and_stop_at_the_cap(db, session_id):
    run = _running(db, session_id, question_cap=2)
    first = db.add_loop_item(run["id"])
    second = db.add_loop_item(run["id"])
    assert (first["ordinal"], second["ordinal"]) == (1, 2)
    assert first["status"] == "pending" and first["started_at"]
    with pytest.raises(ValidationError, match="stops at 2"):
        db.add_loop_item(run["id"])
    assert len(db.list_loop_items(run["id"])) == 2


def test_only_a_running_run_takes_a_question(db, session_id):
    run = db.create_loop_run("Log", session_id=session_id)
    with pytest.raises(ValidationError, match="waiting loop run takes no more"):
        db.add_loop_item(run["id"])


def test_an_item_records_how_it_ended(db, session_id):
    run = _running(db, session_id)
    item = db.add_loop_item(run["id"])
    done = db.update_loop_item(item["id"], "skipped", reason="removal_refused",
                               note="x" * (MAX_NOTE_CHARS + 50))
    assert (done["status"], done["reason"]) == ("skipped", "removal_refused")
    assert done["finished_at"] and len(done["note"]) == MAX_NOTE_CHARS
    counts = db.get_loop_run(run["id"])
    assert (counts["items_total"], counts["items_skipped"]) == (1, 1)


def test_pending_again_clears_the_end_for_resume(db, session_id):
    run = _running(db, session_id)
    item = db.add_loop_item(run["id"])
    db.update_loop_item(item["id"], "failed", reason="stuck", note="n")
    back = db.update_loop_item(item["id"], "pending", reason="r", note="n")
    assert (back["status"], back["reason"], back["note"], back["finished_at"]) == (
        "pending", None, None, None)
    with pytest.raises(ValidationError):
        db.update_loop_item(item["id"], "lost")
    with pytest.raises(ValidationError):
        db.update_loop_item(9999, "done")


def _ended(db, run_id, statuses):
    for status in statuses:
        item = db.add_loop_item(run_id)
        if status != "pending":
            db.update_loop_item(item["id"], status)


@pytest.mark.parametrize("statuses, expected", [
    ([], 0),
    (["done"], 0),
    (["failed"], 1),
    (["failed", "failed", "failed"], 3),
    (["failed", "done", "failed", "failed"], 2),
    # A skip neither counts nor ends the streak (decision 8).
    (["failed", "skipped", "failed", "skipped", "failed"], 3),
    (["skipped", "skipped", "skipped"], 0),
    # The question in progress is passed over too.
    (["failed", "failed", "pending"], 2),
])
def test_consecutive_failures_at_the_tail(db, session_id, statuses, expected):
    run = _running(db, session_id)
    _ended(db, run["id"], statuses)
    assert db.consecutive_loop_failures(run["id"]) == expected


def test_three_is_the_owners_number():
    assert FAILURES_TO_PAUSE == 3


def test_deleting_the_session_deletes_its_runs(db, session_id):
    run = _running(db, session_id)
    db.add_loop_item(run["id"])
    with db.transaction():
        db.execute("DELETE FROM review_sessions WHERE id = ?", (session_id,))
    assert db.get_loop_run(run["id"]) is None
    assert db.list_loop_items(run["id"]) == []


# -- #1102 Wave 3: the panel's and the activity bar's reads and writes --------

def test_the_collect_choice_is_set_while_waiting_and_never_after(db, session_id):
    """An outside client's run is filed before the student chooses; the
    choice is made on the activity bar at Start, and is fixed from then."""
    run = db.create_loop_run("Log each question", session_id=session_id,
                             started_by="Claude Desktop")
    assert run["collect_mode"] == "metadata"
    assert db.set_loop_run_collect_mode(run["id"], "with_text")["collect_mode"] == "with_text"
    with pytest.raises(ValidationError):
        db.set_loop_run_collect_mode(run["id"], "everything")
    batch = db.create_assistant_batch("mcp", title="Loop run")
    db.set_loop_run_batch(run["id"], batch["id"])
    db.set_loop_run_status(run["id"], "running")
    with pytest.raises(ValidationError):
        db.set_loop_run_collect_mode(run["id"], "metadata")
    assert db.get_loop_run(run["id"])["collect_mode"] == "with_text"


def test_a_batch_names_its_run(db, session_id):
    run = _running(db, session_id)
    assert db.loop_run_for_batch(run["batch_id"])["id"] == run["id"]
    other = db.create_assistant_batch("panel", title="Not a run")
    assert db.loop_run_for_batch(other["id"]) is None
    assert db.loop_run_for_batch("x") is None


def test_waiting_runs_are_stopped_and_nothing_else(db, session_id):
    waiting = db.create_loop_run("Log each question", session_id=session_id,
                                 started_by="Claude Desktop")
    running = _running(db, session_id)
    assert db.stop_waiting_loop_runs("client_gone") == 1
    assert db.get_loop_run(waiting["id"])["status"] == "stopped"
    assert db.get_loop_run(waiting["id"])["pause_reason"] == "client_gone"
    assert db.get_loop_run(running["id"])["status"] == "running"
    assert db.stop_waiting_loop_runs() == 0
