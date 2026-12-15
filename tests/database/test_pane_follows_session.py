"""The browser pane follows the open session's exam (#991).

Owner, 2026-11-12: option 1, filter -- with a session open the pane shows only
the banks linked to that session's exam, and every bank with none; the exam's
default bank is the first bank set on it; launching the pane opens the
session's own bank.

These tests cover the database half (``get_pane_sources(session_id)``, the
order of a bank on an exam) and the pure landing rule
(``session_landing_source``). The controller and the bridge slot are covered in
``tests/app/test_bridge_browser_pane.py``.

Run with: pytest tests/database/test_pane_follows_session.py --no-cov -v
"""
import pytest

from app.browser_pane import session_landing_source
from database.user_db import UserDatabase


@pytest.fixture
def db(tmp_path):
    db = UserDatabase(str(tmp_path / "pane991.db"), user_id=1,
                      username="pane991")
    yield db
    db.close()


@pytest.fixture
def two_exams(db):
    step1 = db.create_exam_context(exam_name="Step 1").id
    step2 = db.create_exam_context(exam_name="Step 2 CK").id
    uw = db.create_question_source(
        source_name="UWorld", url="https://uworld.example",
        exam_ids=[step1, step2]).id
    amboss = db.create_question_source(
        source_name="Amboss", url="https://amboss.example",
        exam_ids=[step1]).id
    nbme = db.create_question_source(
        source_name="NBME", url="https://nbme.example",
        exam_ids=[step2]).id
    loose = db.create_question_source(
        source_name="Loose", url="https://loose.example", exam_ids=[]).id
    return db, {"step1": step1, "step2": step2}, {
        "uw": uw, "amboss": amboss, "nbme": nbme, "loose": loose}


def _session(db, exam_id, source_id=None):
    return db.create_review_session(
        exam_context_id=exam_id, total_questions=10, total_incorrect=2,
        question_source_id=source_id).id


def _ids(rows):
    return sorted(r["id"] for r in rows)


def _order(db, exam_id):
    return [r["question_source_id"] for r in db.fetchall(
        "SELECT question_source_id FROM question_source_exams"
        " WHERE exam_context_id = ? ORDER BY link_order", (exam_id,))]


# ------------------------------------------------------------ the filter


def test_no_session_shows_every_bank(two_exams):
    db, _, banks = two_exams
    rows = db.get_pane_sources()
    assert _ids(rows) == sorted(banks.values())
    assert all(r["link_order"] is None for r in rows)
    assert not any(r["is_session_source"] for r in rows)


def test_a_session_shows_only_its_exams_banks(two_exams):
    db, exams, banks = two_exams
    session = _session(db, exams["step1"], banks["uw"])
    assert _ids(db.get_pane_sources(session)) == sorted(
        [banks["uw"], banks["amboss"]])
    other = _session(db, exams["step2"], banks["nbme"])
    assert _ids(db.get_pane_sources(other)) == sorted(
        [banks["uw"], banks["nbme"]])


def test_a_bank_on_no_exam_is_offered_to_no_session(two_exams):
    db, exams, banks = two_exams
    session = _session(db, exams["step1"])
    assert banks["loose"] not in _ids(db.get_pane_sources(session))


def test_the_sessions_own_bank_stays_after_it_leaves_the_exam(two_exams):
    db, exams, banks = two_exams
    session = _session(db, exams["step1"], banks["amboss"])
    db.remove_question_source_from_exam(banks["amboss"], exams["step1"])
    rows = {r["id"]: r for r in db.get_pane_sources(session)}
    assert set(rows) == {banks["uw"], banks["amboss"]}
    assert rows[banks["amboss"]]["is_session_source"] is True
    assert rows[banks["amboss"]]["link_order"] is None


def test_an_unknown_session_shows_every_bank(two_exams):
    db, _, banks = two_exams
    assert _ids(db.get_pane_sources(987654)) == sorted(banks.values())


def test_another_profiles_session_is_not_read(two_exams):
    db, exams, banks = two_exams
    session = _session(db, exams["step1"])
    db.execute("UPDATE review_sessions SET user_id = 999 WHERE id = ?",
               (session,))
    assert _ids(db.get_pane_sources(session)) == sorted(banks.values())


def test_a_bank_without_an_address_still_gets_no_button(two_exams):
    db, exams, banks = two_exams
    db.update_question_source(banks["amboss"], url="  ")
    session = _session(db, exams["step1"])
    assert _ids(db.get_pane_sources(session)) == [banks["uw"]]


# ------------------------------------------------------- order on an exam


def test_links_are_numbered_in_the_order_they_are_set(two_exams):
    db, exams, banks = two_exams
    assert _order(db, exams["step1"]) == [banks["uw"], banks["amboss"]]
    db.add_question_source_to_exam(banks["nbme"], exams["step1"])
    assert _order(db, exams["step1"]) == [
        banks["uw"], banks["amboss"], banks["nbme"]]


def test_resaving_a_banks_exams_keeps_its_place(two_exams):
    """Settings re-saves a bank's whole exam list on every click; a kept exam
    must not send the bank to the back, or the default would move."""
    db, exams, banks = two_exams
    db.set_question_source_exams(banks["uw"], [exams["step2"], exams["step1"]])
    assert _order(db, exams["step1"]) == [banks["uw"], banks["amboss"]]
    db.set_question_source_exams(banks["uw"], [exams["step2"]])
    db.set_question_source_exams(banks["uw"], [exams["step2"], exams["step1"]])
    assert _order(db, exams["step1"]) == [banks["amboss"], banks["uw"]]


def test_adding_a_bank_already_on_the_exam_keeps_its_place(two_exams):
    db, exams, banks = two_exams
    db.add_question_source_to_exam(banks["uw"], exams["step1"])
    assert _order(db, exams["step1"]) == [banks["uw"], banks["amboss"]]


# ------------------------------------------------------- where it lands


def test_the_session_bank_is_where_it_lands(two_exams):
    db, exams, banks = two_exams
    session = _session(db, exams["step1"], banks["amboss"])
    assert session_landing_source(db.get_pane_sources(session))["id"] == (
        banks["amboss"])


def test_with_no_session_bank_it_lands_on_the_first_bank_set(two_exams):
    db, exams, banks = two_exams
    session = _session(db, exams["step1"])
    db.touch_pane_source(banks["amboss"])  # recency must not decide
    assert session_landing_source(db.get_pane_sources(session))["id"] == (
        banks["uw"])


def test_a_session_bank_without_an_address_falls_to_the_first_bank(two_exams):
    db, exams, banks = two_exams
    bare = db.create_question_source(
        source_name="Paper book", exam_ids=[exams["step1"]]).id
    session = _session(db, exams["step1"], bare)
    assert session_landing_source(db.get_pane_sources(session))["id"] == (
        banks["uw"])


def test_no_session_means_the_setting_decides(two_exams):
    db, _, _ = two_exams
    assert session_landing_source(db.get_pane_sources()) is None


def test_the_landing_rule_on_plain_rows():
    rows = [
        {"id": 3, "url": "https://c", "link_order": 2},
        {"id": 9, "url": "", "link_order": 1, "is_session_source": True},
        {"id": 5, "url": "https://e", "link_order": 3},
    ]
    assert session_landing_source(rows)["id"] == 3
    rows[2]["is_session_source"] = True
    assert session_landing_source(rows)["id"] == 5
    assert session_landing_source([]) is None
    assert session_landing_source([{"id": 1, "url": "https://a",
                                    "link_order": None}]) is None
