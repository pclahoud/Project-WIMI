"""#984 Wave 5: the screen bridge slots.

Without a driver (a bridge with no window) the screen slots answer the
stable "screen control not available". With one, a page's answer reaches
the waiting command and an arrival is taken once.

#1117 Wave 3 retired the form-review slots (``getProposalPrefill``,
``recordProposalSavedInForm``, ``prepareProposalReview``) with the prefill
path they served; the last test keeps them retired, and keeps the page
scripts off them.
"""
from __future__ import annotations

import json

import pytest

from app.bridge import DatabaseBridge
from app.screen_driver import NOT_AVAILABLE, ScreenChannel
from database import UserDatabase, proposal_ops

pytestmark = pytest.mark.unit


class ChannelDriver:
    """The driver's bridge-facing surface over a real ScreenChannel."""

    def __init__(self, bridge):
        self.channel = ScreenChannel(post=lambda t: None, emit=lambda t: None,
                                     open_user_id=lambda: bridge.user_db.user_id)

    def resolve(self, command_id, result):
        return self.channel.resolve(command_id, result)

    def issue_token(self, arrival, user_id):
        return self.channel.issue_token(arrival, user_id)

    def take_token(self, token):
        return self.channel.take_token(token)


@pytest.fixture
def db(tmp_path):
    proposal_ops.register_builtin_ops()
    database = UserDatabase(tmp_path / "p.db", 1, "pat")
    yield database
    database.close()


def _data(text):
    return json.loads(text)


def test_without_a_driver_the_screen_slots_say_so(db):
    bridge = DatabaseBridge(user_db=db)
    for reply in (bridge.reportScreenResult('{"command_id": "x"}'),
                  bridge.takeScreenArrival("t")):
        assert _data(reply) == {"success": False, "error": NOT_AVAILABLE}


def test_an_arrival_is_taken_once(db):
    bridge = DatabaseBridge(user_db=db)
    bridge._screen_driver = ChannelDriver(bridge)
    token = bridge._screen_driver.issue_token({"prefill": {"proposal_id": 5}}, db.user_id)
    assert _data(bridge.takeScreenArrival(token))["data"] == {"prefill": {"proposal_id": 5}}
    again = _data(bridge.takeScreenArrival(token))
    assert again["success"] is False and "expired" in again["error"]


def test_a_page_answer_reaches_nothing_when_nothing_waits(db):
    bridge = DatabaseBridge(user_db=db)
    bridge._screen_driver = ChannelDriver(bridge)
    reply = _data(bridge.reportScreenResult(json.dumps({"command_id": "none", "ok": True})))
    assert reply == {"success": True, "data": {"waiting": False}}


RETIRED_SLOTS = ("getProposalPrefill", "recordProposalSavedInForm", "prepareProposalReview")


def test_the_form_review_slots_are_retired(db):
    """An assistant's entry or note is made at once (#1117 Wave 2), so no
    page fills a form from a pending proposal any more. The slots went with
    their only callers; nothing in the pages or the JS API names them."""
    from pathlib import Path
    bridge = DatabaseBridge(user_db=db)
    for name in RETIRED_SLOTS:
        assert not hasattr(bridge, name), name
    root = Path(__file__).resolve().parents[2] / "src" / "web" / "js"
    for path in root.rglob("*.js"):
        if "lib" in path.relative_to(root).parts:
            continue
        text = path.read_text(encoding="utf-8")
        for name in RETIRED_SLOTS + ("openForProposal",):
            assert name not in text, (path.name, name)
