"""#1117 Wave 2: an assistant's change applies the moment it arrives, and a
removal asks first.

``mcp_tools.proposals.propose`` records the change as before, then hands
its id to the server's ``apply`` hop, which makes it on the GUI thread
through the window's own ``UserDatabase`` (``ProposalsMixin.apply_direct``).
The proposal writer is never widened. A removal (``Op.asks_first``) is not
made: the proposals dialog opens by itself and the tool waits for the
student's answer with no time limit; Stop and a profile switch end the wait
and the change stays pending. stdio has no window, so its changes stay
pending.

No Qt event loop runs here. The GUI thread is :class:`Gui`, a queue drained
on the main thread while the tool runs on a worker -- exactly what the
panel's queued signal (``AssistantPanelBridge._post_to_gui``) and the screen
driver's ``call_on_gui`` do in the app.
"""
from __future__ import annotations

import json
import queue
import threading
import time
from types import SimpleNamespace

import pytest

from database import MasterDatabase, UserDatabase
from database.proposal_test_ops import register_test_ops, unregister_test_ops
from mcp_server import build_server
from mcp_tools.context import stdio_context
from tests.app._mcp_seed import call, seed_profile

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def test_ops():
    register_test_ops()
    yield
    unregister_test_ops()


class Gui:
    """WIMI's GUI thread: a queue drained on the main thread."""

    def __init__(self):
        self.q = queue.Queue()

    def post(self, fn):
        self.q.put(fn)

    def drain_once(self, wait=0.02):
        try:
            fn = self.q.get(timeout=wait)
        except queue.Empty:
            return False
        fn()
        return True

    def drain_until(self, done, seconds=20.0):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if done():
                while self.drain_once(0):
                    pass
                return True
            self.drain_once()
        return False


def on_worker(fn):
    box = {}

    def work():
        try:
            box["value"] = fn()
        except Exception as exc:  # noqa: BLE001
            box["error"] = exc
    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    return thread, box


class Window:
    """A DatabaseBridge with one profile open, a screen driver whose GUI hop
    is :class:`Gui`, and the in-app server's context."""

    def __init__(self, tmp_path, *, writes=True):
        from app.bridge import DatabaseBridge
        from app.outside_activity import OutsideActivity
        from app.screen_driver import ScreenChannel
        self.data = tmp_path / "data"
        self.master = MasterDatabase(data_dir=self.data, error_logger=None)
        self.profile = seed_profile(self.master, "wren")
        self.db = UserDatabase(self.profile.db_path, self.profile.user_id, "wren",
                               device_id=self.master.get_device_id())
        if writes:
            self.db.update_device_settings(mcp_write_enabled=True)
        self.bridge = DatabaseBridge(master_db=self.master, user_db=self.db)
        self.gui = Gui()
        self.outside = OutsideActivity()
        self.bridge._screen_driver = SimpleNamespace(
            channel=ScreenChannel(post=lambda t: None, emit=lambda t: None,
                                  open_user_id=lambda: self.db.user_id,
                                  post_call=self.gui.post),
            outside=self.outside)
        # The dialog the removal opens, and the pages' announcements.
        self.dialogs = []
        self.bridge._open_removal_dialog = self.dialogs.append
        self.events = []
        self.bridge.assistantEvent.connect(lambda text: self.events.append(json.loads(text)))

    def server(self):
        return self.bridge._build_in_app_mcp_server()

    def call(self, name, args, *, client="Claude Desktop"):
        """One tool call from an outside client, on a worker, while the GUI
        thread runs here."""
        server = self.server()
        thread, box = on_worker(lambda: call(server, name, args, client_name=client))
        assert self.gui.drain_until(lambda: not thread.is_alive()), "the tool never answered"
        if "error" in box:
            raise box["error"]
        return box["value"]

    def subject_id(self):
        return self.db.fetchone("SELECT id FROM subject_nodes ORDER BY id LIMIT 1")["id"]

    def proposals(self):
        return self.db.fetchall("SELECT * FROM assistant_proposals ORDER BY id")

    def close(self):
        self.db.close()
        self.master.close()


@pytest.fixture
def window(tmp_path):
    w = Window(tmp_path)
    yield w
    w.close()


def _sources(db):
    return db.fetchone("SELECT COUNT(*) AS n FROM question_sources")["n"]


# -- the outside path applies ---------------------------------------------------

def test_an_outside_clients_change_is_made_at_once_and_marked(window):
    before = _sources(window.db)
    reply = window.call("propose_test_operation",
                        {"op": "test.create_source", "payload": {"name": "Amboss"}})
    assert reply["status"] == "applied", reply
    source_id = reply["result"]["source_id"]
    assert _sources(window.db) == before + 1
    assert reply["marks"] == [{"target_kind": "question_source",
                               "target_id": source_id, "field": None}]
    assert "never by filing it again" in reply["next"]
    [row] = window.proposals()
    assert row["status"] == "applied" and row["id"] == reply["proposal_id"]
    # The pages hear it (Waves 3 and 4 redraw from this), then the badge.
    kinds = [e["kind"] for e in window.events]
    assert kinds == ["applied", "proposals_changed"], window.events
    assert window.events[0] == {"kind": "applied", "proposal_id": row["id"],
                                "marks": reply["marks"]}
    assert window.events[1]["pending"] == 0
    assert window.dialogs == []


def test_a_real_change_tool_makes_the_change(window):
    """Through a student-facing tool, not only the test operation."""
    reply = window.call("propose_note", {"content_html": "<p>Preload.</p>"})
    assert reply["status"] == "applied", reply
    note = window.db.fetchone("SELECT content_html FROM entry_notes")
    assert note["content_html"] == "<p>Preload.</p>"


def test_a_stale_change_writes_nothing(window, monkeypatch):
    """Something moves between the row being recorded and the GUI thread
    making it: the fingerprint check refuses it and nothing is written."""
    made = window.db.create_question_source("Bank", url="https://a.example")
    from database.domains.proposals import ProposalsMixin
    real = ProposalsMixin.apply_direct

    def edited_first(db, proposal_id):
        db.update_question_source(made.id, url="https://student.example")
        return real(db, proposal_id)
    monkeypatch.setattr(ProposalsMixin, "apply_direct", edited_first)
    reply = window.call("propose_test_operation", {
        "op": "test.set_source_url",
        "payload": {"source_id": made.id, "url": "https://ai.example"}})
    assert reply["status"] == "stale", reply
    assert "Nothing was changed" in reply["next"]
    url = window.db.fetchone("SELECT url FROM question_sources WHERE id = ?", (made.id,))["url"]
    assert url == "https://student.example"
    assert window.proposals()[0]["status"] == "stale"
    assert not [e for e in window.events if e["kind"] == "applied"]


def test_with_the_switch_off_an_outside_client_changes_nothing(tmp_path):
    from mcp_tools.proposals import WRITE_SWITCH_LABEL
    w = Window(tmp_path, writes=False)
    try:
        before = _sources(w.db)
        reply = w.call("propose_test_operation",
                       {"op": "test.create_source", "payload": {"name": "Amboss"}})
        assert reply["code"] == "writes_off", reply
        assert WRITE_SWITCH_LABEL in reply["error"]
        assert w.proposals() == [] and _sources(w.db) == before
    finally:
        w.close()


def test_one_session_puts_every_tool_modules_changes_in_one_batch(window):
    """propose_content kept its own batch map until #1117 Wave 2, so a
    conversation's note and its goal landed in two batches and batch undo
    covered half of it. Mutation check: give propose_content a fresh
    _SessionBatches() again and the two batch ids differ."""
    import asyncio
    from mcp.shared.memory import create_connected_server_and_client_session
    server = window.server()

    async def two_calls():
        async with create_connected_server_and_client_session(server) as client:
            a = await client.call_tool("propose_note", {"content_html": "<p>One.</p>"})
            b = await client.call_tool("propose_weekly_goal", {"target": 20})
            return json.loads(a.content[0].text), json.loads(b.content[0].text)
    thread, box = on_worker(lambda: asyncio.run(two_calls()))
    assert window.gui.drain_until(lambda: not thread.is_alive())
    note, goal = box["value"]
    assert note["status"] == goal["status"] == "applied", (note, goal)
    assert note["batch_id"] == goal["batch_id"]


# -- stdio stays pending ----------------------------------------------------------

def test_stdio_has_no_window_so_the_change_waits_in_the_list(window):
    before = _sources(window.db)
    server = build_server(stdio_context(window.data, dev_tools=True))
    reply = call(server, "propose_test_operation",
                 {"op": "test.create_source", "payload": {"name": "Amboss"}})
    assert reply["status"] == "pending", reply
    assert "Assistant changes page" in reply["next"]  # renamed in #1117 Wave 5
    assert _sources(window.db) == before
    assert window.proposals()[0]["status"] == "pending"


# -- a removal asks first and waits -----------------------------------------------

def _start_removal(window, client="Claude Desktop"):
    server = window.server()
    node = window.subject_id()
    thread, box = on_worker(lambda: call(
        server, "propose_test_operation",
        {"op": "test.archive_subject", "payload": {"node_id": node}},
        client_name=client))
    assert window.gui.drain_until(lambda: bool(window.dialogs)), "no dialog opened"
    return thread, box, node


def _keep_gui(window, thread, seconds):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline and thread.is_alive():
        window.gui.drain_once()


def test_a_removal_opens_the_dialog_and_waits_with_no_time_limit(window, monkeypatch):
    """It waits far past every hop timeout (shrunk here so the test is
    quick): only the student's answer, Stop or a profile switch end it."""
    from app.assistant import direct_changes
    monkeypatch.setattr(direct_changes, "CHECK_TIMEOUT_S", 0.2)
    window.bridge._proposal_waits().poll_s = 0.02
    thread, box, node = _start_removal(window)
    [row] = window.proposals()
    assert window.dialogs == [row["id"]]
    _keep_gui(window, thread, 1.5)
    assert thread.is_alive(), box
    assert window.bridge._proposal_waits().waiting() == [row["id"]]
    assert window.db.fetchone("SELECT status FROM subject_nodes WHERE id = ?",
                              (node,))["status"] == "active"
    # The student accepts it in the dialog.
    accepted = json.loads(window.bridge.acceptProposals(json.dumps(
        {"ids": [row["id"]], "surface": "asked"})))
    assert accepted["success"], accepted
    window.gui.drain_until(lambda: not thread.is_alive())
    reply = box["value"]
    assert reply["status"] == "applied" and reply["asked_first"] is True, reply
    assert window.db.fetchone("SELECT status FROM subject_nodes WHERE id = ?",
                              (node,))["status"] != "active"
    assert window.bridge._proposal_waits().waiting() == []


def test_a_rejected_removal_returns_the_students_note(window):
    thread, box, node = _start_removal(window)
    [row] = window.proposals()
    rejected = json.loads(window.bridge.rejectProposal(json.dumps(
        {"id": row["id"], "note": "Keep it, I still study it."})))
    assert rejected["success"], rejected
    window.gui.drain_until(lambda: not thread.is_alive())
    reply = box["value"]
    assert reply["status"] == "rejected", reply
    assert reply["note"] == "Keep it, I still study it."
    assert window.db.fetchone("SELECT status FROM subject_nodes WHERE id = ?",
                              (node,))["status"] == "active"


def test_the_clients_stop_ends_the_wait_and_the_removal_stays_pending(window):
    thread, box, node = _start_removal(window, client="Claude Desktop")
    _keep_gui(window, thread, 0.3)
    assert thread.is_alive()
    from app.outside_activity import client_label
    window.outside.stop(client_label("Claude Desktop"))
    window.gui.drain_until(lambda: not thread.is_alive())
    reply = box["value"]
    assert reply["status"] == "pending" and reply["asked_first"] is True, reply
    assert "Assistant changes page" in reply["next"]  # renamed in #1117 Wave 5
    assert window.proposals()[0]["status"] == "pending"


def test_a_profile_switch_ends_the_wait(window):
    """The panel's profile-loaded handler releases every wait; the change
    stays pending in the profile it was made for."""
    from app.bridge_domains.assistant_panel import AssistantPanelBridge
    panel = AssistantPanelBridge(window.bridge)
    thread, box, node = _start_removal(window)
    _keep_gui(window, thread, 0.3)
    assert thread.is_alive()
    panel._on_profile_loaded(window.db.user_id)
    window.gui.drain_until(lambda: not thread.is_alive())
    assert box["value"]["status"] == "pending", box
    assert window.proposals()[0]["status"] == "pending"


# -- the panel path ---------------------------------------------------------------

@pytest.fixture
def panel_world(tmp_path):
    from tests.app.test_assistant_panel import World
    w = World(tmp_path)
    w.use_local()
    w.gui = Gui()
    w.panel._post_to_gui = w.gui.post
    w.dialogs = []
    w.bridge._open_removal_dialog = w.dialogs.append
    yield w
    w.close()


def _run_turn(w, text, *, until=None):
    reply = json.loads(w.panel.send(text))
    assert reply["success"], reply
    done = until or (lambda: w.panel.jobs.wait(0))
    assert w.gui.drain_until(done, 30), "the turn never ended"


def test_the_panels_change_is_made_at_once(panel_world):
    from tests.app._assistant_fakes import openai_text_reply, openai_tool_reply
    w = panel_world
    w.script.replies += [
        openai_tool_reply("c1", "propose_note", {"content_html": "<p>Afterload.</p>"}),
        openai_text_reply("I added the note."),
    ]
    _run_turn(w, "Note afterload please.")
    assert [(p["op"], p["status"]) for p in w.proposals()] == [("note.create", "applied")]
    assert w.user_db.fetchone("SELECT content_html FROM entry_notes")["content_html"] \
        == "<p>Afterload.</p>"
    finished = [e for e in w.events if e["kind"] == "tool_finished"][0]
    assert finished["status"] == "applied", finished
    marks = w.user_db.fetchall("SELECT target_kind FROM assistant_marks")
    assert [m["target_kind"] for m in marks] == ["note"]


def test_the_panels_stop_ends_a_removal_wait(panel_world):
    from tests.app._assistant_fakes import openai_text_reply, openai_tool_reply
    w = panel_world
    node = w.user_db.fetchone("SELECT id FROM subject_nodes ORDER BY id LIMIT 1")["id"]
    w.script.replies += [
        openai_tool_reply("c1", "propose_test_operation",
                          {"op": "test.archive_subject", "payload": {"node_id": node}}),
        openai_text_reply("Stopped."),
    ]
    reply = json.loads(w.panel.send("Archive it."))
    assert reply["success"], reply
    assert w.gui.drain_until(lambda: bool(w.dialogs)), "no dialog opened"
    waits = w.bridge._proposal_waits()
    assert w.gui.drain_until(lambda: bool(waits.waiting()))
    w.panel.cancel()
    assert w.gui.drain_until(lambda: w.panel.jobs.wait(0), 30)
    assert waits.waiting() == []
    assert [p["status"] for p in w.proposals()] == ["pending"]
    assert w.user_db.fetchone("SELECT status FROM subject_nodes WHERE id = ?",
                              (node,))["status"] == "active"


# -- the store: a removal is accepted where it asks ---------------------------------

def test_asked_accepts_a_removal_reviewed_in_the_calendar_and_nothing_else(window):
    """A calendar plan is accepted in the Calendar (#984 decision 10), but a
    removal asks wherever it is shown (#1117 Wave 2), so the dialog may
    accept plans.remove_planned_session with surface 'asked'. 'asked' does
    not open the Calendar's rule to a plan's creation."""
    from database.exceptions import ProposalError
    from datetime import date, timedelta
    day = (date.today() + timedelta(days=3)).isoformat()
    created = window.db.create_proposal("plans.create_planned_session", {
        "planned_date": day, "exam_context_id": window.profile.exam_id})
    with pytest.raises(ProposalError):
        window.db.apply_proposals([created["proposal_id"]], surface="asked")
    window.db.apply_proposals([created["proposal_id"]], surface="calendar")
    planned = window.db.fetchone("SELECT id FROM planned_sessions")["id"]
    removal = window.db.create_proposal("plans.remove_planned_session",
                                        {"planned_id": planned})
    with pytest.raises(ProposalError):
        window.db.apply_proposals([removal["proposal_id"]], surface="review")
    window.db.apply_proposals([removal["proposal_id"]], surface="asked")
    assert window.db.fetchone("SELECT COUNT(*) AS n FROM planned_sessions")["n"] == 0


# -- #1162 Wave 1: a second parent on every transport -------------------------------

def _two_parents(window):
    """Cardio > CHF, and Renal beside it, in the seeded exam."""
    exam = window.profile.exam_name
    cardio = window.db.create_subject_node(exam_context=exam, name="Cardio",
                                           level_type="System")
    chf = window.db.create_subject_node(exam_context=exam, name="CHF", level_type="Topic",
                                        parent_id=cardio.id)
    renal = window.db.create_subject_node(exam_context=exam, name="Renal",
                                          level_type="System")
    return cardio.id, chf.id, renal.id


def _parent_edge(db, parent_id, child_id):
    return db.fetchone("SELECT * FROM subject_edges WHERE parent_id = ? AND child_id = ?",
                       (parent_id, child_id))


def test_an_outside_client_adds_a_parent_at_once_and_marked(window):
    """No dialog: nothing is removed. The new link is not primary and has
    no weight, and its marks are the Parents section and the link."""
    cardio, chf, renal = _two_parents(window)
    reply = window.call("propose_subject_add_parent", {"subject_id": chf, "parent_id": renal})
    assert reply["status"] == "applied", reply
    assert window.dialogs == []
    edge = _parent_edge(window.db, renal, chf)
    assert (edge["is_primary"], edge["relative_weight"]) == (0, None)
    assert _parent_edge(window.db, cardio, chf)["is_primary"] == 1
    assert reply["marks"] == [
        {"target_kind": "subject", "target_id": chf, "field": "parent"},
        {"target_kind": "subject_edge", "target_id": edge["id"], "field": None}]


def test_an_outside_clients_parent_removal_asks_and_waits(window):
    """The dialog opens with just this card, nothing is removed while it
    waits, and the student's Accept there (surface 'asked') removes it.
    Mutation check: make subject.remove_parent asks_first=False and the
    link is gone before any dialog."""
    cardio, chf, renal = _two_parents(window)
    window.db.add_edge(renal, chf)
    server = window.server()
    thread, box = on_worker(lambda: call(
        server, "propose_subject_remove_parent", {"subject_id": chf, "parent_id": renal},
        client_name="Claude Desktop"))
    assert window.gui.drain_until(lambda: bool(window.dialogs)), "no dialog opened"
    [row] = window.proposals()
    assert window.dialogs == [row["id"]]
    _keep_gui(window, thread, 0.3)
    assert thread.is_alive(), box
    assert _parent_edge(window.db, renal, chf) is not None
    accepted = json.loads(window.bridge.acceptProposals(json.dumps(
        {"ids": [row["id"]], "surface": "asked"})))
    assert accepted["success"], accepted
    window.gui.drain_until(lambda: not thread.is_alive())
    reply = box["value"]
    assert reply["status"] == "applied" and reply["asked_first"] is True, reply
    assert _parent_edge(window.db, renal, chf) is None
    assert _parent_edge(window.db, cardio, chf)["is_primary"] == 1


def test_over_stdio_both_parent_changes_wait_in_the_list(window):
    cardio, chf, renal = _two_parents(window)
    pulm = window.db.create_subject_node(exam_context=window.profile.exam_name,
                                         name="Pulm", level_type="System")
    window.db.add_edge(pulm.id, chf)
    server = build_server(stdio_context(window.data, dev_tools=True))
    added = call(server, "propose_subject_add_parent", {"subject_id": chf, "parent_id": renal})
    removed = call(server, "propose_subject_remove_parent",
                   {"subject_id": chf, "parent_id": pulm.id})
    assert added["status"] == removed["status"] == "pending", (added, removed)
    assert _parent_edge(window.db, renal, chf) is None
    assert _parent_edge(window.db, pulm.id, chf) is not None
    assert [p["status"] for p in window.proposals()] == ["pending", "pending"]
    assert window.dialogs == []


# -- #1159 Wave 4: levels on every transport -------------------------------------

def _names(window):
    return [lvl.level_name for lvl in window.db.get_hierarchy_levels(window.profile.exam_id)]


def test_an_outside_client_adds_a_level_and_relevels_at_once(window):
    exam_id = window.profile.exam_id
    added = window.call("propose_levels_add", {"exam_context_id": exam_id,
                                               "levels": [{"name": "Category",
                                                           "after": "System"}]})
    assert added["status"] == "applied", added
    assert _names(window) == ["System", "Category", "Topic"]
    sid = window.subject_id()
    relevel = window.call("propose_subject_levels",
                          {"changes": [{"subject_id": sid, "level_type": "Category"}]})
    assert relevel["status"] == "applied", relevel
    assert relevel["marks"] == [{"target_kind": "subject", "target_id": sid,
                                 "field": "level_type"}]
    assert window.dialogs == []


def test_an_outside_clients_level_removal_asks_and_the_student_chooses(window):
    """The dialog opens, nothing changes while it waits, an Accept with no
    choice is refused and leaves it waiting, and the Accept carrying the
    student's choice removes it. Mutation check: make levels.remove
    asks_first=False and no dialog opens."""
    exam_id = window.profile.exam_id
    sid = window.subject_id()
    server = window.server()
    thread, box = on_worker(lambda: call(
        server, "propose_level_remove", {"exam_context_id": exam_id, "level": "Topic"},
        client_name="Claude Desktop"))
    assert window.gui.drain_until(lambda: bool(window.dialogs)), "no dialog opened"
    [row] = window.proposals()
    _keep_gui(window, thread, 0.3)
    assert thread.is_alive(), box
    assert _names(window) == ["System", "Topic"]
    refused = json.loads(window.bridge.acceptProposals(json.dumps(
        {"ids": [row["id"]], "surface": "asked"})))
    assert not refused["success"] and "Choose which level" in refused["error"], refused
    accepted = json.loads(window.bridge.acceptProposals(json.dumps(
        {"ids": [row["id"]], "surface": "asked",
         "edits": {str(row["id"]): {"move_to": "System"}}})))
    assert accepted["success"], accepted
    window.gui.drain_until(lambda: not thread.is_alive())
    assert box["value"]["status"] == "applied", box
    assert _names(window) == ["System"]
    level = window.db.fetchone("SELECT level_type FROM subject_nodes WHERE id = ?", (sid,))
    assert level["level_type"] == "System"


def test_over_stdio_the_level_changes_wait_in_the_list(window):
    server = build_server(stdio_context(window.data, dev_tools=True))
    exam_id = window.profile.exam_id
    replies = [
        call(server, "propose_levels_add", {"exam_context_id": exam_id,
                                            "levels": [{"name": "Detail"}]}),
        call(server, "propose_level_remove", {"exam_context_id": exam_id, "level": "Topic"}),
        call(server, "propose_subject_levels",
             {"changes": [{"subject_id": window.subject_id(), "level_type": "System"}]}),
    ]
    assert [r["status"] for r in replies] == ["pending"] * 3, replies
    assert _names(window) == ["System", "Topic"]
    assert window.dialogs == []
