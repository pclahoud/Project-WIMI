"""#1153 Wave 4: an image file on this computer (source 3), through the MCP
SDK's in-memory client (``docs/planning/ASSISTANT_IMAGES_PLAN.md`` section
6). Owner, 2026-12-01: "ask each time, with a trust this directory".

* a file in a trusted folder is read without asking, and a symlink inside
  that folder pointing out of it still asks;
* any other file is asked about in the panel (or, for an outside client, on
  the pane's activity bar), with no time limit; Allow reads it, Don't,
  Stop and a profile switch read nothing and write no file;
* *Allow, and trust this folder* trusts the folder named in the waiting
  prompt, and only a file read can be answered that way;
* the ask does not count as touching the pane (memory prompts, #1089);
* stdio reads a trusted file and refuses any other with the sentence;
* a path that would be refused anyway is refused before anybody is asked;
* inside a loop run that records metadata only, no image is added
  (owner, #1153 comment 15753), and nobody is asked.
"""
from __future__ import annotations

import io
import json
import os
import threading
import time
from pathlib import Path

import pytest

from app.browser_control import FILE_READ_ACTION, BrowserConfirmations
from app.outside_activity import OutsideActivity
from database import MasterDatabase, UserDatabase
from mcp_server import build_server
from mcp_tools.context import LoopRunScope, ServedProfile, ServerContext, stdio_context

from tests.app._mcp_seed import READ_PAGE, call, calls, seed_profile

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]


def png_bytes(width=30, height=20) -> bytes:
    from PIL import Image
    out = io.BytesIO()
    Image.new("RGB", (width, height), (10, 120, 200)).save(out, format="PNG")
    return out.getvalue()


@pytest.fixture
def folder(tmp_path):
    data = tmp_path / "data"
    master = MasterDatabase(data_dir=data, error_logger=None)
    profile = seed_profile(master, "noor")
    device_id = master.get_device_id()
    master.close()
    gui = UserDatabase(profile.db_path, profile.user_id, profile.username,
                       device_id=device_id)
    try:
        gui.update_device_settings(mcp_write_enabled=True, bank_page_read_enabled=True)
    finally:
        gui.close()
    pictures = tmp_path / "pictures"
    pictures.mkdir()
    (pictures / "heart.png").write_bytes(png_bytes())
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "lung.png").write_bytes(png_bytes(12, 12))
    return {"data": data, "profile": profile, "device_id": device_id,
            "pictures": pictures, "elsewhere": elsewhere,
            "media_dir": data / "media" / f"user_{profile.user_id}_{profile.username}"}


def _gui(folder):
    p = folder["profile"]
    return UserDatabase(p.db_path, p.user_id, p.username, device_id=folder["device_id"])


def _trust(folder, path):
    gui = _gui(folder)
    try:
        gui.add_trusted_image_folder(str(path))
    finally:
        gui.close()


def _trusted(folder):
    gui = _gui(folder)
    try:
        return gui.get_trusted_image_folders()
    finally:
        gui.close()


def _originals(folder):
    d = folder["media_dir"]
    return sorted(f.name for f in d.iterdir() if "_thumb" not in f.name) if d.exists() else []


class Driver:
    """The screen driver's two prompt brokers, answered by the test."""

    def __init__(self, answer=None, *, trust_ok=True):
        self.asked = []
        self.answer = answer  # None: leave it waiting
        self.confirmations = BrowserConfirmations()
        self.confirmations.notify = self._panel_event
        self.outside = OutsideActivity()
        self.outside.listener = self._bar_event
        self.trusted = []
        self.outside.trust_folder = self._trust_folder
        self.trust_ok = trust_ok

    def read_bank_page(self, timeout=None):
        """The pane's page, for a run's question that must read it first
        (#1198)."""
        return {"ok": True, "host": "bank.example", "title": "Block 3", "text": "Q1"}

    def _trust_folder(self, folder):
        self.trusted.append(folder)
        return {"ok": True} if self.trust_ok else {"ok": False, "message": "no"}

    def _panel_event(self, event):
        if event.get("kind") != "browser_confirm":
            return
        self.asked.append(dict(event, where="panel"))
        if self.answer is not None:
            self.confirmations.answer_choice(event["id"], self.answer)

    def _bar_event(self, event):
        if event.get("kind") != "browser_confirm":
            return
        self.asked.append(dict(event, where="bar"))
        if self.answer is not None:
            self.outside.answer_choice(event["client"], event["id"], self.answer)


def _server(folder, driver=None, *, transport="panel", loop_run=None):
    """A server with stand-ins for the window's hops, as in
    ``test_mcp_images``: the change applied through ``apply_direct``, the
    file saved by a ``MediaManager``."""
    from app.assistant.media_release import media_op
    from app.media_manager import MediaManager
    from database.proposal_ops_media import media_dir_for, set_media_dir_resolver
    p = folder["profile"]
    served = ServedProfile(p.user_id, p.username, p.db_path, folder["device_id"],
                           "open_in_wimi")

    def apply(proposal_id, _who):
        db = _gui(folder)
        try:
            return db.apply_direct(proposal_id)
        finally:
            db.close()

    def media(action, args):
        db = _gui(folder)
        try:
            manager = MediaManager(base_path=folder["data"], user_id=p.user_id,
                                   username=p.username)
            return media_op(db, manager, action, args)
        finally:
            db.close()

    set_media_dir_resolver(media_dir_for(folder["data"]))
    return build_server(ServerContext(
        app_data_dir=folder["data"], profile_resolver=lambda: served,
        transport=transport, origin_kind="panel" if transport == "panel" else "mcp",
        dev_tools=False, apply=apply, media=media,
        screen=(lambda: driver) if driver is not None else None, loop_run=loop_run))


def _add(server, path, folder, **kw):
    return call(server, "add_image_file_to_entry",
                {"path": str(path), "entry_id": folder["profile"].entry_ids[0]}, **kw)


# -- a trusted folder is read without asking ------------------------------------

def test_a_file_in_a_trusted_folder_is_read_without_asking(folder):
    _trust(folder, folder["pictures"])
    driver = Driver(answer="deny")  # a mutant that asks is refused, never left waiting
    reply = _add(_server(folder, driver), folder["pictures"] / "heart.png", folder)
    assert reply["status"] == "applied", reply
    assert reply["asked"] is False and driver.asked == []
    assert reply["image"]["mime_type"] == "image/png"
    assert reply["path"] == os.path.realpath(folder["pictures"] / "heart.png")
    assert len(_originals(folder)) == 1
    gui = _gui(folder)
    try:
        row = gui.fetchone("SELECT payload_json FROM assistant_proposals WHERE op = 'media.add'")
        assert json.loads(row["payload_json"])["source"] == {"kind": "disk", "path": reply["path"]}
    finally:
        gui.close()


def test_a_symlink_out_of_a_trusted_folder_still_asks(folder):
    _trust(folder, folder["pictures"])
    link = folder["pictures"] / "looks_local.png"
    try:
        os.symlink(folder["elsewhere"] / "lung.png", link)
    except (OSError, NotImplementedError):
        pytest.skip("this account cannot make a symlink")
    driver = Driver(answer="deny")
    reply = _add(_server(folder, driver), link, folder)
    assert reply["code"] == "not_allowed", reply
    assert len(driver.asked) == 1
    assert driver.asked[0]["text"] == os.path.realpath(folder["elsewhere"] / "lung.png")
    assert _originals(folder) == []


# -- anything else is asked about --------------------------------------------------

def test_allow_in_the_panel_reads_it(folder):
    driver = Driver(answer="allow")
    reply = _add(_server(folder, driver), folder["elsewhere"] / "lung.png", folder)
    assert reply["status"] == "applied", reply
    assert reply["asked"] is True
    ask = driver.asked[0]
    assert ask["where"] == "panel" and ask["action"] == FILE_READ_ACTION
    assert ask["timeout_s"] is None, "a file read waits with no time limit"
    assert ask["folder"] == os.path.realpath(folder["elsewhere"])
    assert _trusted(folder) == [], "Allow alone trusts nothing"


def test_dont_reads_nothing_and_writes_no_file(folder):
    driver = Driver(answer="deny")
    reply = _add(_server(folder, driver), folder["elsewhere"] / "lung.png", folder)
    assert reply["code"] == "not_allowed", reply
    assert "did not read" in reply["error"]
    assert _originals(folder) == []


def test_an_outside_client_is_asked_on_the_bar_and_trust_comes_from_the_prompt(folder):
    driver = Driver(answer="allow_trust")
    reply = _add(_server(folder, driver, transport="in-app"),
                 folder["elsewhere"] / "lung.png", folder, client_name="Desk")
    assert reply["status"] == "applied", reply
    assert [a["where"] for a in driver.asked] == ["bar"]
    assert driver.trusted == [os.path.realpath(folder["elsewhere"])]
    assert reply["trusted_folder"] == os.path.realpath(folder["elsewhere"])
    assert any("You trusted" in line["text"] for line in driver.outside.lines())


def test_the_ask_does_not_count_as_touching_the_pane(folder):
    driver = Driver(answer="deny")
    _add(_server(folder, driver, transport="in-app"),
         folder["elsewhere"] / "lung.png", folder, client_name="Desk")
    assert driver.asked
    assert driver.outside._touched == set()


def test_a_folder_wimi_would_not_trust_is_not_offered(folder, monkeypatch):
    monkeypatch.setenv("HOME", str(folder["elsewhere"]))
    driver = Driver(answer="deny")
    _add(_server(folder, driver), folder["elsewhere"] / "lung.png", folder)
    assert "folder" not in driver.asked[0]


@pytest.mark.parametrize("ender", ["stop", "profile_switch"])
def test_stop_and_a_profile_switch_end_the_wait(folder, ender):
    driver = Driver(answer=None)
    box = {}
    transport = "panel" if ender == "stop" else "in-app"
    server = _server(folder, driver, transport=transport)
    worker = threading.Thread(target=lambda: box.update(reply=_add(
        server, folder["elsewhere"] / "lung.png", folder, client_name="Desk")), daemon=True)
    worker.start()
    deadline = time.monotonic() + 10
    while not driver.asked and time.monotonic() < deadline:
        time.sleep(0.02)
    assert driver.asked, "it never asked"
    if ender == "stop":
        driver.confirmations.stop()
    else:
        assert driver.outside.release_file_reads("stopped") == 1
    worker.join(10)
    assert box["reply"]["code"] == "stopped", box
    assert _originals(folder) == []


# -- refused before anybody is asked -------------------------------------------------

@pytest.mark.parametrize("make", ["relative", "missing", "not_an_image", "app_data"])
def test_a_path_refused_anyway_is_never_asked_about(folder, make):
    if make == "relative":
        path = "pictures/heart.png"
    elif make == "missing":
        path = str(folder["elsewhere"] / "gone.png")
    elif make == "not_an_image":
        secret = folder["elsewhere"] / "notes.txt"
        secret.write_text("private")
        path = str(secret)
    else:
        inside = folder["data"] / "stray.png"
        inside.write_bytes(png_bytes())
        path = str(inside)
    driver = Driver(answer="allow")
    reply = call(_server(folder, driver), "add_image_file_to_entry",
                 {"path": path, "entry_id": folder["profile"].entry_ids[0]})
    assert reply["code"].startswith("image_disk_"), reply
    assert driver.asked == []


def test_writes_off_asks_nothing(folder):
    gui = _gui(folder)
    try:
        gui.update_device_settings(mcp_write_enabled=False)
    finally:
        gui.close()
    driver = Driver(answer="allow")
    reply = _add(_server(folder, driver), folder["elsewhere"] / "lung.png", folder)
    assert reply["code"] == "writes_off"
    assert driver.asked == []


def test_a_file_that_is_not_an_image_inside_is_refused_after_the_read(folder):
    fake = folder["elsewhere"] / "fake.png"
    fake.write_bytes(b"<html>not a picture</html>")
    reply = _add(_server(folder, Driver(answer="allow")), fake, folder)
    assert reply["code"].startswith("image_"), reply
    assert _originals(folder) == []


# -- stdio ------------------------------------------------------------------------------

def test_stdio_reads_a_trusted_file_and_leaves_it_pending(folder):
    _trust(folder, folder["pictures"])
    server = build_server(stdio_context(folder["data"], dev_tools=False))
    reply = _add(server, folder["pictures"] / "heart.png", folder)
    assert reply["status"] == "pending", reply
    assert len(_originals(folder)) == 1


def test_stdio_refuses_an_untrusted_file_with_the_sentence(folder):
    server = build_server(stdio_context(folder["data"], dev_tools=False))
    reply = _add(server, folder["elsewhere"] / "lung.png", folder)
    assert reply["code"] == "not_trusted", reply
    assert "--mcp-server" in reply["error"] and "Streamable HTTP" in reply["error"]
    assert _originals(folder) == []


# -- a loop run (#1102) ----------------------------------------------------------------

def _scope(folder, mode):
    gui = _gui(folder)
    try:
        run = gui.create_loop_run("Log it.", session_id=folder["profile"].session_id,
                                  collect_mode=mode)
        batch = gui.create_assistant_batch("panel", title="Run")["id"]
        gui.set_loop_run_batch(run["id"], batch)
    finally:
        gui.close()
    return LoopRunScope(run["id"], batch, folder["profile"].session_id, mode)


def test_a_metadata_run_adds_no_image_and_asks_nothing(folder):
    driver = Driver(answer="allow")
    reply = _add(_server(folder, driver, loop_run=_scope(folder, "metadata")),
                 folder["elsewhere"] / "lung.png", folder)
    assert reply["code"] == "metadata_only", reply
    assert driver.asked == [] and _originals(folder) == []


def test_a_run_that_copies_text_may_add_one(folder):
    driver = Driver(answer="allow")
    scope = _scope(folder, "with_text")
    add = ("add_image_file_to_entry", {"path": str(folder["elsewhere"] / "lung.png"),
                                       "entry_id": folder["profile"].entry_ids[0]})
    _read, reply = calls(_server(folder, driver, loop_run=scope), READ_PAGE, add)
    assert reply["status"] == "applied", reply
    assert reply["batch_id"] == scope.batch_id


def test_a_run_adds_no_image_before_the_question_reads_the_page(folder):
    """#1198: in a run, nothing is asked, read or saved until this
    question's session has read the page."""
    driver = Driver(answer="allow")
    reply = _add(_server(folder, driver, loop_run=_scope(folder, "with_text")),
                 folder["elsewhere"] / "lung.png", folder)
    assert reply["code"] == "read_first", reply
    assert "read the page first" in reply["error"]
    assert driver.asked == [] and _originals(folder) == []


def test_the_server_refuses_image_ops_in_a_metadata_run(folder):
    from database import proposal_ops
    from mcp_tools.proposals import loop_run_refusal
    proposal_ops.register_builtin_ops()
    gui = _gui(folder)
    try:
        for op in ("media.add", "media.attach"):
            prepared = {"op": op, "payload": {}}
            assert loop_run_refusal(_scope(folder, "metadata"), gui, prepared)[0] == "metadata_only"
            assert loop_run_refusal(_scope(folder, "with_text"), gui, prepared) is None
    finally:
        gui.close()


# -- the trust answer is a file read's only ------------------------------------------

def test_a_click_can_never_be_answered_with_a_trust():
    broker = BrowserConfirmations(timeout_s=5)
    events = []
    broker.notify = events.append
    box = {}
    worker = threading.Thread(target=lambda: box.update(outcome=broker.request(
        action="click", label="Submit", host="bank.example")))
    worker.start()
    deadline = time.monotonic() + 5
    while not events and time.monotonic() < deadline:
        time.sleep(0.01)
    pending = events[0]["id"]
    assert broker.answer_choice(pending, "allow_trust") is False
    assert broker.answer_choice(pending, "deny") is True
    worker.join(5)
    assert box["outcome"] == "deny"


def test_the_bar_refuses_a_trust_on_a_click_and_never_calls_trust():
    outside = OutsideActivity(timeout_s=5)
    seen, trusted = [], []
    outside.listener = seen.append
    outside.trust_folder = lambda f: trusted.append(f) or {"ok": True}
    broker = outside.confirmations_for("Desk")
    box = {}
    worker = threading.Thread(target=lambda: box.update(outcome=broker.request(
        action="click", label="Submit", host="bank.example", extra={"folder": "/tmp"})))
    worker.start()
    deadline = time.monotonic() + 5
    while not [e for e in seen if e.get("kind") == "browser_confirm"] and time.monotonic() < deadline:
        time.sleep(0.01)
    pending = [e for e in seen if e.get("kind") == "browser_confirm"][0]["id"]
    assert outside.answer_choice("Desk", pending, "allow_trust") is False
    assert trusted == []
    outside.answer("Desk", pending, False)
    worker.join(5)


def test_a_folder_that_cannot_be_trusted_still_lets_the_read_go_ahead(folder):
    driver = Driver(answer="allow_trust", trust_ok=False)
    reply = _add(_server(folder, driver, transport="in-app"),
                 folder["elsewhere"] / "lung.png", folder, client_name="Desk")
    assert reply["status"] == "applied", reply
    assert "trusted_folder" not in reply
    assert any("did not trust the folder" in line["text"] for line in driver.outside.lines())


# -- the panel's slot ---------------------------------------------------------------

def test_the_panel_slot_trusts_the_prompts_folder_not_the_pages(tmp_path):
    from app.bridge_domains.assistant_panel import AssistantPanelBridge
    wanted = tmp_path / "wanted"
    wanted.mkdir()

    class Bridge:
        user_db = None
        _screen_driver = type("D", (), {})()
        trusted = []

        def _trust_image_folder(self, folder):
            self.trusted.append(folder)
            return {"ok": True}

    bridge = Bridge()
    broker = BrowserConfirmations()
    bridge._screen_driver.confirmations = broker
    panel = AssistantPanelBridge(bridge)
    events = []
    broker.notify = events.append
    box = {}
    worker = threading.Thread(target=lambda: box.update(outcome=broker.request(
        action=FILE_READ_ACTION, label="a.png", host="", text=str(wanted / "a.png"),
        wait_forever=True, extra={"folder": str(wanted)})))
    worker.start()
    deadline = time.monotonic() + 5
    while not events and time.monotonic() < deadline:
        time.sleep(0.01)
    pending = events[0]["id"]
    assert not json.loads(panel.answerFileReadConfirmation(pending, "trust_everything"))["success"]
    reply = json.loads(panel.answerFileReadConfirmation(pending, "allow_trust"))
    assert reply["success"] and reply["data"]["trusted_folder"] == str(wanted)
    worker.join(5)
    assert box["outcome"] == "allow_trust"
    assert bridge.trusted == [str(wanted)]


def test_the_panel_slot_will_not_answer_a_click(tmp_path):
    from app.bridge_domains.assistant_panel import AssistantPanelBridge

    class Bridge:
        user_db = None
        _screen_driver = type("D", (), {})()

    bridge = Bridge()
    broker = BrowserConfirmations(timeout_s=5)
    bridge._screen_driver.confirmations = broker
    panel = AssistantPanelBridge(bridge)
    events = []
    broker.notify = events.append
    box = {}
    worker = threading.Thread(target=lambda: box.update(outcome=broker.request(
        action="click", label="Submit", host="bank.example")))
    worker.start()
    deadline = time.monotonic() + 5
    while not events and time.monotonic() < deadline:
        time.sleep(0.01)
    pending = events[0]["id"]
    assert not json.loads(panel.answerFileReadConfirmation(pending, "allow"))["success"]
    broker.answer(pending, False)
    worker.join(5)
    assert box["outcome"] == "deny"


# -- only the student's press trusts a folder ----------------------------------------

def test_no_tool_and_no_page_can_trust_a_folder():
    src = ROOT / "src"
    tools = sorted((src / "mcp_tools").glob("*.py"))
    for path in tools:
        code = path.read_text(encoding="utf-8")
        # Calls, not names: a docstring may say what refuses a folder.
        for banned in ("add_trusted_image_folder(", "_trust_image_folder(", "answer_choice(",
                       "answerFileReadConfirmation", "remove_trusted_image_folder(",
                       "trust_folder("):
            assert banned not in code, (path.name, banned)
    writers = sorted(p.name for p in (src / "app").rglob("*.py")
                     if "add_trusted_image_folder(" in p.read_text(encoding="utf-8"))
    assert writers == ["assistant_settings.py"], writers
    js = (src / "web" / "js" / "assistant.js").read_text(encoding="utf-8")
    body = js[js.index("async function answerFileRead"):]
    body = body[:body.index("\n    }\n")]
    assert body.index("isTrusted") < body.index("answerFileReadConfirmation")
    assert "ev.folder" not in body, "the page never sends a folder back"


def test_the_settings_slots_list_and_remove(tmp_path):
    from app.bridge import DatabaseBridge
    db = UserDatabase(tmp_path / "u.db", 1, "u", device_id="dev-a")
    keep = tmp_path / "keep"
    keep.mkdir()
    try:
        bridge = DatabaseBridge(master_db=None, user_db=db)
        assert bridge._trust_image_folder(str(keep))["ok"]
        listed = json.loads(bridge.getTrustedImageFolders())["data"]["folders"]
        assert listed == [os.path.realpath(keep)]
        refused = bridge._trust_image_folder(os.path.expanduser("~"))
        assert refused["ok"] is False and "home folder" in refused["message"]
        gone = json.loads(bridge.removeTrustedImageFolder(listed[0]))["data"]["folders"]
        assert gone == [] and db.get_trusted_image_folders() == []
    finally:
        db.close()
