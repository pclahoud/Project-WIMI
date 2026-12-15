"""#984 Wave 3, decision 10: the Calendar accepts a calendar proposal and
the review list cannot, through the same acceptProposals slot; and the
range read the Calendar draws from carries the proposal's ghosts."""
from __future__ import annotations

import json
from datetime import date

import pytest

from app.bridge import DatabaseBridge
from database import UserDatabase, proposal_ops

pytestmark = pytest.mark.unit


@pytest.fixture
def gui(tmp_path):
    proposal_ops.register_builtin_ops()
    db = UserDatabase(tmp_path / "g.db", 1, "gus")
    yield db
    db.close()


def _reply(text):
    return json.loads(text)


def test_accept_needs_the_calendar_surface(gui):
    exam = gui.create_exam_context("Step 1")
    filed = gui.create_proposal("plans.create_planned_session", {
        "planned_date": date.today().isoformat(), "exam_context_id": exam.id})
    bridge = DatabaseBridge(master_db=None, user_db=gui)
    pid = filed["proposal_id"]

    refused = _reply(bridge.acceptProposals(json.dumps({"ids": [pid]})))
    assert refused["success"] is False
    assert "accepted in the Calendar" in refused["error"]

    rng = _reply(bridge.getCalendarRange(date.today().isoformat(), date.today().isoformat(), "{}"))
    assert [p["id"] for p in rng["data"]["proposals"]] == [pid]

    ok = _reply(bridge.acceptProposals(json.dumps({"ids": [pid], "surface": "calendar"})))
    assert ok["success"] is True, ok
    assert gui.fetchone("SELECT COUNT(*) AS n FROM planned_sessions")["n"] == 1
