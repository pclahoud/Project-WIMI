"""#831 Wave 4: the panel tells its server which session the entry form is on.

At Send, on the GUI thread, the panel copies the question-bank pane
controller's ``session_id`` (set by the entry form, cleared by every page
load) onto the conversation; the panel's ServerContext reads that copy, so
``prepare_block_results`` can say where a block goes without asking, and the
jobs thread never touches a Qt object.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.assistant.conversation import Conversation
from app.bridge_domains.assistant_panel import AssistantPanelBridge

pytestmark = pytest.mark.unit


class _Main:
    user_db = None

    def __init__(self, controller=None):
        self._controller = controller

    def _get_browser_pane_controller(self):
        return self._controller


def test_the_conversation_keeps_a_copy():
    c = Conversation()
    assert c.open_session() is None
    c.set_open_session(812)
    assert c.open_session() == 812
    c.set_open_session("812")  # never anything but an id
    assert c.open_session() is None


def test_the_entry_forms_session_is_read_from_the_pane_controller():
    bridge = AssistantPanelBridge(_Main(SimpleNamespace(session_id=812)))
    assert bridge._entry_form_session() == 812
    assert AssistantPanelBridge(_Main(SimpleNamespace(session_id=None)))._entry_form_session() is None
    assert AssistantPanelBridge(_Main(None))._entry_form_session() is None


def test_the_panels_server_context_reads_the_conversations_copy(monkeypatch):
    seen = {}

    def fake_build(ctx):
        seen["ctx"] = ctx
        return object()

    import app.assistant.client as client
    monkeypatch.setattr(client, "build_panel_server", fake_build)
    monkeypatch.setattr(client, "open_panel_session", lambda server: server)

    class Main(_Main):
        def _mcp_app_data_dir(self):
            return "."

        def _mcp_profile_gate(self):
            return None

    bridge = AssistantPanelBridge(Main(SimpleNamespace(session_id=5)))
    conversation = Conversation()
    conversation.set_open_session(bridge._entry_form_session())
    bridge._open_session_for(conversation)
    from mcp_tools.context import open_session_of
    assert open_session_of(seen["ctx"]) == 5
    conversation.set_open_session(None)
    assert open_session_of(seen["ctx"]) is None
