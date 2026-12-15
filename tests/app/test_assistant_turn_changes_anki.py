"""#1269: a turn's changes card in the assistant panel learns when an Anki
change's Undo finished.

An Anki change (#1203) is undone by an ``assistant_undo`` job on the one
``wimi-anki`` worker, after the slot has answered, so the slot's reply can
only say "1 Anki change is being undone." The panel's page is told when the
job settles through the same event the Assistant changes page reads, the
main bridge's ``proposals_changed``, relayed to the panel as
``turn_changes_changed`` (and nothing else of that signal). The panel's own
Undo does not relay its own announcement back, so the reply's message is not
wiped by a redraw racing it.

Against ``tests/_fake_ankiconnect.py``, never a real Anki.
"""
from __future__ import annotations

import json

import pytest

from app.anki.assistant_changes import CHANGED_SINCE_MESSAGE
from app.bridge_domains.assistant_panel import AssistantPanelBridge
from tests.app.test_assistant_anki_changes import (  # noqa: F401 - fixtures
    _accept, _file, _row, _settle, anki, bridge, ops, real_db,
)

pytestmark = pytest.mark.unit


class _Turns:
    """The open conversation's one turn, which filed ``ids``."""

    def __init__(self, ids):
        self.ids = list(ids)

    def proposal_ids(self):
        return list(self.ids)


@pytest.fixture
def panel(bridge, monkeypatch):
    p = AssistantPanelBridge(bridge)
    p.page_events = []
    p.assistantPanelEvent.connect(lambda text: p.page_events.append(json.loads(text)))
    yield p


def _one_turn(panel, monkeypatch, bridge, ids):
    turn = _Turns(ids)
    monkeypatch.setattr(panel, '_turn_ids', lambda n: (turn, 0, list(ids)))
    monkeypatch.setattr(panel, '_memory_db', lambda conversation: bridge.user_db)


def _data(raw):
    reply = json.loads(raw)
    assert reply['success'], reply
    return reply['data']


def _redraws(panel):
    return [e for e in panel.page_events if e.get('kind') == 'turn_changes_changed']


def test_undo_all_of_a_turn_tells_the_panel_when_the_anki_undo_finishes(
        panel, bridge, real_db, anki, monkeypatch):
    pid = _file(real_db)['proposal_id']
    _accept(bridge, pid)
    _one_turn(panel, monkeypatch, bridge, [pid])
    panel.page_events.clear()

    data = _data(panel.undoWholeTurn(0))
    assert data['message'] == 'Undid 0 changes. 1 Anki change is being undone.'
    assert _redraws(panel) == [], "the reply is the card's drawing; nothing races it"

    _settle(bridge)
    assert _row(real_db, pid)['status'] == 'undone'
    assert anki.cards[101]['queue'] == 2
    assert _redraws(panel), "the card is never told the Anki undo finished"
    [change] = _data(panel.getTurnChanges(0))['changes']
    assert change['status'] == 'undone' and change['status_text'] == 'Undone.'


def test_a_rows_own_undo_of_an_anki_change_is_told_too(
        panel, bridge, real_db, anki, monkeypatch):
    pid = _file(real_db)['proposal_id']
    _accept(bridge, pid)
    _one_turn(panel, monkeypatch, bridge, [pid])
    panel.page_events.clear()

    data = _data(panel.undoTurnChange(0, pid))
    assert data['message'] == 'WIMI is undoing this change in Anki.'
    assert _redraws(panel) == []
    _settle(bridge)
    assert _redraws(panel)
    [change] = _data(panel.getTurnChanges(0))['changes']
    assert change['status'] == 'undone'


def test_an_anki_undo_that_did_not_happen_is_told_with_its_reason(
        panel, bridge, real_db, anki, monkeypatch):
    pid = _file(real_db)['proposal_id']
    _accept(bridge, pid)
    _one_turn(panel, monkeypatch, bridge, [pid])
    anki.cards[101]['queue'] = 2            # unsuspended by hand in Anki
    panel.page_events.clear()

    _data(panel.undoWholeTurn(0))
    _settle(bridge)
    assert _redraws(panel)
    [change] = _data(panel.getTurnChanges(0))['changes']
    assert change['status'] == 'applied' and change['error'] == CHANGED_SINCE_MESSAGE


def test_only_proposals_changed_reaches_the_panel(panel, bridge):
    bridge.assistantEvent.emit(json.dumps({'kind': 'screen', 'route': 'settings'}))
    bridge.assistantEvent.emit(json.dumps({'kind': 'applied', 'proposal_id': 1, 'marks': []}))
    assert panel.page_events == []
    bridge.assistantEvent.emit(json.dumps({'kind': 'proposals_changed', 'pending': 0}))
    assert panel.page_events == [{'kind': 'turn_changes_changed'}]
