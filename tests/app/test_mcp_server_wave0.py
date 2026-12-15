"""#984 Wave 0: the MCP server serves the right folder and profile and
never writes it.

Every test drives a server built by ``mcp_server.build_server`` through the
SDK's in-memory client, against a data folder seeded by WIMI's own database
API. The three-transport half (stdio, SSE, Streamable HTTP) is in
``test_mcp_server_transports.py``.
"""
from __future__ import annotations

import json
import sqlite3

import pytest

from database import MasterDatabase, UserDatabase
from mcp_server import build_server
from mcp_tools import _paging
from mcp_tools.context import ServerContext, stdio_context

from tests.app._mcp_seed import call, call_text, file_state, seed_profile

pytestmark = pytest.mark.unit


@pytest.fixture
def folder(tmp_path):
    """Two profiles: alice created first, bob second (so bob is
    ``get_all_users()[0]``, the newest), and last used = alice."""
    data = tmp_path / "data"
    master = MasterDatabase(data_dir=data, error_logger=None)
    alice = seed_profile(master, "alice", theme_name="midnight")
    bob = seed_profile(master, "bob")
    # created_at has one-second resolution; order them explicitly.
    master.execute("UPDATE users SET created_at = '2020-01-01' WHERE id = ?",
                   (alice.user_id,))
    master.conn.commit()
    master.set_setting('profiles.last_used_id', str(alice.user_id))
    assert master.get_all_users()[0].username == "bob"
    master.close()
    return {"data": data, "alice": alice, "bob": bob}


def _stdio(folder, profile=None, **kw):
    return build_server(stdio_context(folder["data"], profile, **kw))


# -- Profile choice -----------------------------------------------------------

def test_stdio_serves_the_last_used_profile_not_the_newest(folder):
    served = call(_stdio(folder), "get_current_profile")
    assert served["username"] == "alice", served
    assert served["chosen_by"] == "last_used"
    entries = call(_stdio(folder), "list_entries")
    assert {e["question_id"] for e in entries["items"]} == {
        f"alice-Q{i:04d}" for i in range(3)}


def test_profile_flag_chooses_by_username_and_by_id(folder):
    assert call(_stdio(folder, "bob"), "get_current_profile")["username"] == "bob"
    by_id = call(_stdio(folder, str(folder["bob"].user_id)), "get_current_profile")
    assert by_id["username"] == "bob" and by_id["chosen_by"] == "--profile"
    unknown = call(_stdio(folder, "carol"), "get_current_profile")
    assert unknown["code"] == "unknown_profile" and "--profile" in unknown["error"]


def test_with_no_rule_to_apply_the_server_names_the_flag(folder):
    master = MasterDatabase(data_dir=folder["data"], error_logger=None)
    master.execute("DELETE FROM app_settings WHERE setting_key = 'profiles.last_used_id'")
    master.conn.commit()
    master.close()
    reply = call(_stdio(folder), "list_exams")
    assert reply["code"] == "several_profiles", reply
    assert "--profile" in reply["error"]


def test_the_choice_does_not_touch_the_master_database(folder):
    """The stdio choice is the side-effect-free half of the launch rule: no
    purge, no last_active_at stamp."""
    before = file_state_master(folder["data"])
    call(_stdio(folder), "get_current_profile")
    call(_stdio(folder), "list_users")
    assert file_state_master(folder["data"]) == before


def file_state_master(data):
    path = data / "users.db"
    conn = sqlite3.connect(path)
    try:
        return conn.execute(
            "SELECT id, last_active_at, account_status FROM users ORDER BY id"
        ).fetchall(), path.stat().st_mtime_ns
    finally:
        conn.close()


def test_the_in_app_server_follows_a_profile_switch(folder):
    from app.bridge import DatabaseBridge
    master = MasterDatabase(data_dir=folder["data"], error_logger=None)
    alice_db = UserDatabase(folder["alice"].db_path, folder["alice"].user_id, "alice")
    bob_db = UserDatabase(folder["bob"].db_path, folder["bob"].user_id, "bob")
    bridge = DatabaseBridge(master_db=master, user_db=None)
    try:
        server = bridge._build_in_app_mcp_server()
        assert call(server, "get_current_profile")["code"] == "no_open_profile"
        bridge.set_user_database(alice_db)
        assert call(server, "get_current_profile")["username"] == "alice"
        bridge.set_user_database(bob_db)
        assert call(server, "get_current_profile")["username"] == "bob"
        assert call(server, "list_exams")["items"][0]["name"] == "bob exam"
    finally:
        alice_db.close()
        bob_db.close()
        master.close()


# -- No writes ----------------------------------------------------------------

def _every_tool_call(p):
    return [
        ("get_current_profile", {}),
        ("list_users", {}),
        ("list_exams", {}),
        ("list_sessions", {}),
        ("list_entries", {"exam_context_id": p.exam_id}),
        ("get_entry_detail", {"entry_id": p.entry_ids[0]}),
        ("get_entry_notes", {"entry_id": p.entry_ids[0]}),
        ("get_subject_tree", {"exam_context_id": p.exam_id}),
        ("search_subjects", {"exam_context_id": p.exam_id, "query": "card"}),
        ("get_analytics_overview", {}),
        ("get_subject_analytics", {"exam_context_id": p.exam_id}),
        ("get_tag_analytics", {}),
        ("get_study_streak", {}),
        ("get_dimensions", {"exam_context_id": p.exam_id}),
        ("check_dimensions_enabled", {"exam_context_id": p.exam_id}),
        ("get_preferences", {}),
        ("list_sources", {}),
        ("get_timer_rounds", {"session_id": p.session_id}),
        ("get_goals", {}),
        ("verify_mixin_decomposition", {}),
        ("get_database_stats", {}),
        # #984 Wave 1. Here with the switch off and no batch filed, so each
        # answers with its refusal (_REFUSED) and the file must not move;
        # tests/app/test_mcp_proposals.py covers them with writing on.
        ("get_proposal_status", {"batch_id": 1}),
        ("propose_test_operation", {"op": "test.create_source",
                                    "payload": {"name": "X"}}),
    ]


#: Tools whose answer in this sweep is a refusal, by code (#984 Wave 1).
_REFUSED = {"get_proposal_status": "not_found",
            "propose_test_operation": {"writes_off", "unknown_operation"}}


def test_every_tool_is_covered_by_the_no_write_sweep(folder):
    from tests.app._mcp_seed import surface_in_memory
    import asyncio
    names = asyncio.run(surface_in_memory(_stdio(folder, dev_tools=True)))["tools"]
    # Wave 2 added tools whose arguments this seed cannot satisfy; its own
    # sweep (test_mcp_server_wave2.py) names every tool against a richer
    # profile. This one still covers every Wave 0 tool.
    assert set(n for n, _ in _every_tool_call(folder["alice"])) <= set(names)


def test_no_tool_changes_the_profile_file(folder):
    alice = folder["alice"]
    server = _stdio(folder, dev_tools=True)
    before = file_state(alice.db_path)
    for name, args in _every_tool_call(alice):
        reply = call(server, name, args)
        if name in _REFUSED:
            codes = _REFUSED[name]
            assert reply.get("code") in (codes if isinstance(codes, set) else {codes}), (name, reply)
        else:
            assert not (isinstance(reply, dict) and "error" in reply), (name, reply)
        assert file_state(alice.db_path) == before, f"{name} changed the file"


def test_a_profile_behind_the_schema_is_reported_not_migrated(folder):
    alice = folder["alice"]
    conn = sqlite3.connect(alice.db_path)
    newest = conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0]
    conn.execute("DELETE FROM schema_migrations WHERE version = ?", (newest,))
    conn.commit()
    conn.close()
    before = file_state(alice.db_path)
    reply = call(_stdio(folder), "list_exams")
    assert reply["code"] == "profile_schema_behind", reply
    assert reply["missing_migrations"] == [newest]
    assert "Open WIMI" in reply["error"]
    assert file_state(alice.db_path) == before


def test_the_mcp_connection_refuses_writes_the_gui_connection_makes(folder):
    alice = folder["alice"]
    gui = UserDatabase(alice.db_path, alice.user_id, "alice")
    mcp = UserDatabase(alice.db_path, alice.user_id, "alice", read_only=True)
    sql = "INSERT INTO user_goals (user_id, goal_type, target_value) VALUES (?, 'weekly_entries', 5)"
    try:
        with pytest.raises(Exception, match="not authorized"):
            mcp.execute(sql, (alice.user_id,))
        for denied in ("UPDATE exam_contexts SET exam_name = 'x'",
                       "DELETE FROM question_entries",
                       "CREATE TABLE IF NOT EXISTS exam_contexts (id INTEGER)",
                       "DROP TABLE question_entries",
                       "ANALYZE",
                       "PRAGMA user_version = 7"):
            with pytest.raises(Exception, match="not authorized"):
                mcp.execute(denied)
        # Reads and temp tables still work.
        assert mcp.fetchone("SELECT COUNT(*) AS n FROM question_entries")["n"] == 3
        mcp.execute("CREATE TEMP TABLE scratch (x)")
        mcp.execute("INSERT INTO scratch VALUES (1)")
        mcp.fetchall("PRAGMA table_info(question_entries)")
        # The GUI's own connection, on the same file, is unaffected.
        gui.execute(sql, (alice.user_id,))
        gui.conn.commit()
    finally:
        mcp.close()
        gui.close()


# -- #132 ---------------------------------------------------------------------

def test_preferences_report_the_theme_that_is_set(folder):
    prefs = call(_stdio(folder), "get_preferences")
    assert prefs["theme_name"] == "midnight", prefs
    assert prefs["stored"] is True
    assert "theme" not in prefs, "the #132 key that never existed is back"


def test_preferences_without_a_row_report_defaults_without_writing(folder):
    alice = folder["alice"]
    conn = sqlite3.connect(alice.db_path)
    conn.execute("DELETE FROM user_preferences")
    conn.commit()
    conn.close()
    before = file_state(alice.db_path)
    prefs = call(_stdio(folder), "get_preferences")
    assert prefs["stored"] is False and prefs["theme_name"] == "default"
    assert file_state(alice.db_path) == before


# -- Envelope -----------------------------------------------------------------

def test_five_hundred_entries_page_correctly_under_the_cap(tmp_path):
    data = tmp_path / "data"
    master = MasterDatabase(data_dir=data, error_logger=None)
    seed_profile(master, "dana", entries=500)
    master.close()
    server = build_server(stdio_context(data))

    first = call(server, "list_entries", {"limit": 1000})
    assert first["limit"] == _paging.MAX_LIMIT
    assert len(first["items"]) == _paging.MAX_LIMIT
    assert first["total"] == 500 and first["next_offset"] == 100

    seen, offset = [], 0
    while offset is not None:
        page = call(server, "list_entries", {"limit": 30, "offset": offset})
        assert page["offset"] == offset and len(page["items"]) <= 30
        seen += [e["question_id"] for e in page["items"]]
        offset = page["next_offset"]
    assert len(seen) == 500 and len(set(seen)) == 500

    odd = call(server, "list_entries", {"limit": 7, "offset": 45})
    assert [e["question_id"] for e in odd["items"]] == seen[45:52]
    assert call(server, "list_entries")["limit"] == _paging.DEFAULT_LIMIT


def test_the_envelope_keeps_a_reply_under_the_size_cap_by_dropping_items():
    items = [{"i": i, "text": "x" * 1500} for i in range(60)]
    env = _paging.page_of(items, limit=60)
    assert len(json.dumps(env)) <= _paging.MAX_REPLY_BYTES
    assert env["truncated"] is True
    assert 0 < len(env["items"]) < 60
    assert env["next_offset"] == len(env["items"])
    assert [x["i"] for x in env["items"]] == list(range(len(env["items"])))


def test_one_oversized_item_still_comes_back():
    # Oversized by structure, not by one text: a long text is cut to 2,000
    # characters before the page is measured (#999's review), so a single
    # 50,000-character field no longer makes an item oversized.
    big = {"parts": ["x" * 1_500 for _ in range(30)]}
    env = _paging.page_of([big, {"text": "y"}])
    assert len(env["items"]) == 1 and env["next_offset"] == 1


def test_an_entry_detail_cuts_its_long_text(folder):
    alice = folder["alice"]
    db = UserDatabase(alice.db_path, alice.user_id, "alice")
    try:
        db.execute("UPDATE question_entries SET explanation = ? WHERE id = ?",
                   ("w" * 5000, alice.entry_ids[0]))
        db.conn.commit()
    finally:
        db.close()
    detail = call(_stdio(folder), "get_entry_detail",
                  {"entry_id": alice.entry_ids[0]})["entry"]
    assert len(detail["explanation"]) == _paging.MAX_TEXT_CHARS
    assert detail["full_length"]["explanation"] == 5000


def test_long_text_is_cut_and_says_how_long_it_was():
    item = _paging.cut_text({"a": "z" * 2500, "b": "short", "c": 3}, "a", "b", "c")
    assert len(item["a"]) == _paging.MAX_TEXT_CHARS
    assert item["full_length"] == {"a": 2500}
    assert item["b"] == "short"


# -- Sources (#989 junction) ---------------------------------------------------

def test_list_sources_reads_the_exam_junction(folder):
    alice = folder["alice"]
    db = UserDatabase(alice.db_path, alice.user_id, "alice")
    try:
        bank = db.create_question_source("UWorld", exam_ids=[alice.exam_id])
        db.create_question_source("Loose bank")
    finally:
        db.close()
    every = call(_stdio(folder), "list_sources")
    assert {s["name"] for s in every["items"]} == {"UWorld", "Loose bank"}
    on_exam = call(_stdio(folder), "list_sources", {"exam_context": alice.exam_name})
    assert [s["id"] for s in on_exam["items"]] == [bank.id]
    assert on_exam["items"][0]["exam_ids"] == [alice.exam_id]


# -- Developer tools (answer 10) ------------------------------------------------

def test_developer_tools_exist_only_where_test_mode_is_allowed(folder, monkeypatch):
    from tests.app._mcp_seed import surface_in_memory
    import asyncio
    import sys
    dev = {"verify_mixin_decomposition", "get_database_stats"}
    on = asyncio.run(surface_in_memory(_stdio(folder)))["tools"]
    assert dev <= set(on), "a checkout must keep the developer tools"
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.delattr(sys, "_wimi_test_build", raising=False)
    off = asyncio.run(surface_in_memory(_stdio(folder)))["tools"]
    assert not dev & set(off), "a release build must not offer them"
    monkeypatch.setattr(sys, "_wimi_test_build", True, raising=False)
    test_build = asyncio.run(surface_in_memory(_stdio(folder)))["tools"]
    assert dev <= set(test_build)


# -- Data folder and command line ----------------------------------------------

def test_one_helper_decides_the_folder_for_every_flag(tmp_path):
    from app.data_folder import resolve_app_data_dir
    assert resolve_app_data_dir(root=tmp_path) == tmp_path / "app_data"
    assert resolve_app_data_dir(test_mode=True, root=tmp_path) == tmp_path / "app_data_test"
    assert resolve_app_data_dir("x", test_mode=True, root=tmp_path) == (tmp_path / "x").resolve()
    assert resolve_app_data_dir(str(tmp_path / "abs")) == tmp_path / "abs"


@pytest.mark.parametrize("argv, expected", [
    (["--mcp-server"], "app_data"),
    (["--mcp-server", "--test-mode"], "app_data_test"),
    (["--mcp-server", "--app-data-dir", "elsewhere"], "elsewhere"),
])
def test_the_stdio_server_gets_the_folder_the_flags_name(monkeypatch, argv, expected):
    """``--mcp-server`` used to be dispatched before any flag was read, and
    the server fixed its folder at import: test mode and --app-data-dir were
    ignored on stdio."""
    import mcp_server
    from app import cli, main
    seen = {}
    monkeypatch.setattr(mcp_server, "run",
                        lambda app_data_dir, profile=None: seen.update(
                            dir=app_data_dir, profile=profile))
    main._run_mcp_server(cli.parse_cli_args(argv + ["--profile", "zed"]))
    assert seen["dir"].name == expected
    assert seen["profile"] == "zed"


def test_profile_is_refused_without_the_mcp_server():
    from app import cli
    with pytest.raises(SystemExit):
        cli.parse_cli_args(["--profile", "alice"])


def test_test_mode_on_stdio_opens_no_debugger_port():
    from app import cli
    args = cli.parse_cli_args(["--mcp-server", "--test-mode"])
    assert args.debug_port is None


def test_choosing_a_profile_writes_nothing(folder):
    """The launch rule's choice is side-effect free; purging and
    last_active_at stay in resolve_startup_profile."""
    from app.profile_choice import choose_startup_profile
    before = file_state_master(folder["data"])
    master = MasterDatabase(data_dir=folder["data"], read_only=True)
    try:
        choice = choose_startup_profile(master)
    finally:
        master.close()
    assert (choice.user.username, choice.reason) == ("alice", "last_used")
    assert file_state_master(folder["data"]) == before


# -- Review fixes (PR #997) ------------------------------------------------------

def _raw_state(path):
    """Bytes and mtime, read WITHOUT opening SQLite: ``file_state``'s own
    connection would checkpoint a leftover WAL on close and hide the bug."""
    import hashlib
    from pathlib import Path
    path = Path(path)
    return hashlib.sha256(path.read_bytes()).hexdigest(), path.stat().st_mtime_ns


def test_the_size_cap_is_measured_on_the_reply_a_client_receives(tmp_path):
    """The cap was measured on compact JSON while replies went out indented,
    so a page the envelope called 38 KB arrived at 65 KB."""
    data = tmp_path / "data"
    master = MasterDatabase(data_dir=data, error_logger=None)
    p = seed_profile(master, "tree", entries=1)
    master.close()
    db = UserDatabase(p.db_path, p.user_id, "tree")
    try:
        with db.transaction():
            for r in range(40):
                root = db.create_subject_node(
                    exam_context=p.exam_name, name=f"Root system {r:02d}",
                    level_type="System")
                for c in range(20):
                    db.create_subject_node(
                        exam_context=p.exam_name, parent_id=root.id,
                        name=f"Child topic {r:02d}-{c:02d}", level_type="Topic")
    finally:
        db.close()
    text = call_text(build_server(stdio_context(data)), "get_subject_tree",
                     {"exam_context_id": p.exam_id, "limit": 100})
    reply = json.loads(text)
    assert reply["truncated"] is True, "the fixture must reach the cap"
    assert len(text.encode("utf-8")) <= _paging.MAX_REPLY_BYTES


def test_the_envelope_measures_the_same_string_tools_send():
    items = [{"i": i, "children": [{"n": j, "w": None} for j in range(30)]}
             for i in range(100)]
    env = _paging.page_of(items, limit=100)
    assert env["truncated"] is True
    assert len(_paging.dump(env).encode("utf-8")) <= _paging.MAX_REPLY_BYTES


@pytest.mark.parametrize("route", ["setconfig", "mode_ro"])
def test_a_leftover_wal_is_not_checkpointed_into_the_profile(folder, monkeypatch, route):
    """A WAL left by a writer that exited without closing (a crash, or the
    harness's SIGTERM) used to be checkpointed into the profile file when the
    read-only connection closed: bytes and mtime changed, the WAL vanished."""
    import subprocess
    import sys
    from pathlib import Path
    from database import base_db
    if route == "mode_ro":
        monkeypatch.setattr(base_db, "_CAN_SKIP_CHECKPOINT_ON_CLOSE", False)
    elif not base_db._CAN_SKIP_CHECKPOINT_ON_CLOSE:
        pytest.skip("this Python has no Connection.setconfig")
    alice = folder["alice"]
    writer = (
        "import sqlite3, os\n"
        f"c = sqlite3.connect({str(alice.db_path)!r})\n"
        "c.execute('PRAGMA wal_autocheckpoint = 0')\n"
        "c.execute(\"UPDATE question_entries SET question_id = question_id || '-w'\")\n"
        "c.commit()\n"
        "os._exit(0)\n"
    )
    subprocess.run([sys.executable, "-c", writer], check=True)
    wal = Path(str(alice.db_path) + "-wal")
    assert wal.exists() and wal.stat().st_size > 0, "control: frames left behind"
    before = _raw_state(alice.db_path)

    entries = call(_stdio(folder), "list_entries")
    assert all(e["question_id"].endswith("-w") for e in entries["items"]), \
        "the read must see the WAL's committed rows"
    assert _raw_state(alice.db_path) == before
    assert wal.exists() and wal.stat().st_size > 0


def test_list_users_shows_only_the_served_profile(folder):
    """Answer 1(a): an outside client sees only the served profile."""
    text = call_text(_stdio(folder), "list_users")
    reply = json.loads(text)
    assert [(u["username"], u["served"]) for u in reply["items"]] == [("alice", True)]
    assert reply["items"][0]["display_name"] == "Alice"
    assert reply["total"] == 1
    assert "bob" not in text.lower()


def test_an_entry_with_many_long_notes_stays_under_the_cap(folder):
    alice = folder["alice"]
    db = UserDatabase(alice.db_path, alice.user_id, "alice")
    try:
        for i in range(30):
            db.add_entry_note(alice.entry_ids[0],
                              content_html=f"<p>{i}</p>" + "n" * 1900)
    finally:
        db.close()
    text = call_text(_stdio(folder), "get_entry_detail",
                     {"entry_id": alice.entry_ids[0]})
    assert len(text.encode("utf-8")) <= _paging.MAX_REPLY_BYTES
    entry = json.loads(text)["entry"]
    omitted = entry["omitted"]["notes_list"]
    assert omitted["total"] == 30 and omitted["see"] == "get_entry_notes"
    assert omitted["shown"] == len(entry["notes_list"]) < 30
    # Notes are dropped from the end: the first ones are kept in order.
    assert [n["content_html"][:4] for n in entry["notes_list"][:2]] == ["<p>0", "<p>1"]


def test_search_total_counts_every_match_past_one_thousand(tmp_path):
    data = tmp_path / "data"
    master = MasterDatabase(data_dir=data, error_logger=None)
    p = seed_profile(master, "sam", entries=1)
    master.close()
    db = UserDatabase(p.db_path, p.user_id, "sam")
    try:
        with db.transaction():
            root = db.create_subject_node(exam_context=p.exam_name,
                                          name="Zeta root", level_type="System")
            for i in range(1030):
                db.create_subject_node(exam_context=p.exam_name,
                                       parent_id=root.id,
                                       name=f"Match {i:04d}", level_type="Topic")
    finally:
        db.close()
    server = build_server(stdio_context(data))
    first = call(server, "search_subjects",
                 {"exam_context_id": p.exam_id, "query": "Match", "limit": 5})
    assert first["total"] == 1030
    last = call(server, "search_subjects",
                {"exam_context_id": p.exam_id, "query": "Match",
                 "limit": 100, "offset": 1000})
    assert len(last["items"]) == 30 and last["next_offset"] is None
    assert last["items"][-1]["name"] == "Match 1029"


def test_a_profile_ahead_of_this_build_is_refused_unchanged(folder):
    from database.migrations.user import MIGRATIONS
    alice = folder["alice"]
    ahead = max(m.version for m in MIGRATIONS) + 1
    conn = sqlite3.connect(alice.db_path)
    conn.execute("INSERT INTO schema_migrations (version, name, checksum) "
                 "VALUES (?, 'from the future', 'x')", (ahead,))
    conn.commit()
    conn.close()
    before = file_state(alice.db_path)
    reply = call(_stdio(folder), "list_exams")
    assert reply["code"] == "profile_schema_ahead", reply
    assert reply["unknown_migrations"] == [ahead]
    assert file_state(alice.db_path) == before


def test_a_reserved_gap_stamp_is_not_read_as_ahead(folder):
    """Older dev builds stamped v8 and v11-14 into real databases; those
    profiles are current and must be served."""
    from database.migrations.user import MIGRATIONS
    alice = folder["alice"]
    assert 8 not in {m.version for m in MIGRATIONS}
    conn = sqlite3.connect(alice.db_path)
    conn.execute("INSERT INTO schema_migrations (version, name, checksum) "
                 "VALUES (8, 'reserved', 'x')")
    conn.commit()
    conn.close()
    reply = call(_stdio(folder), "list_exams")
    assert reply["items"][0]["name"] == "alice exam", reply


def test_a_stdio_failure_is_not_kept(tmp_path):
    """The student opens WIMI and creates the profile; the client that was
    already running then finds it without a restart."""
    data = tmp_path / "data"
    MasterDatabase(data_dir=data, error_logger=None).close()
    server = build_server(stdio_context(data))
    assert call(server, "get_current_profile")["code"] == "no_profiles"
    master = MasterDatabase(data_dir=data, error_logger=None)
    seed_profile(master, "late")
    master.close()
    assert call(server, "get_current_profile")["username"] == "late"
    assert call(server, "list_exams")["items"][0]["name"] == "late exam"


def test_replacing_the_open_profile_pauses_the_in_app_server(folder):
    """keep_remote closes and replaces the open profile. A server call that
    still held the file would make os.replace fail on Windows, so the
    replace pauses the server: calls in flight finish, new ones are told to
    wait."""
    from app.bridge import DatabaseBridge
    master = MasterDatabase(data_dir=folder["data"], error_logger=None)
    alice = folder["alice"]
    alice_db = UserDatabase(alice.db_path, alice.user_id, "alice")
    bridge = DatabaseBridge(master_db=master, user_db=alice_db)
    try:
        server = bridge._build_in_app_mcp_server()
        assert call(server, "list_exams")["items"][0]["name"] == "alice exam"
        with bridge._released_profile(alice.user_id):
            assert bridge.user_db is None
            reply = call(server, "list_exams")
            assert reply["code"] == "profile_being_replaced", reply
        assert call(server, "list_exams")["items"][0]["name"] == "alice exam"
    finally:
        if bridge.user_db is not None:
            bridge.user_db.close()
        master.close()


def test_the_gate_waits_for_a_call_in_flight():
    import threading
    import time
    from mcp_tools.context import ProfileGate, ProfileUnavailable
    gate = ProfileGate()
    entered, release = threading.Event(), threading.Event()
    order = []

    def in_flight():
        with gate.call():
            entered.set()
            release.wait(5)
            order.append("call closed")

    t = threading.Thread(target=in_flight)
    t.start()
    assert entered.wait(5)
    threading.Timer(0.2, release.set).start()
    with gate.paused(timeout=5) as drained:
        order.append("replace")
        assert drained
        with pytest.raises(ProfileUnavailable) as exc:
            with gate.call():
                pass
        assert exc.value.code == "profile_being_replaced"
    t.join(5)
    assert order == ["call closed", "replace"]
    with gate.call():
        pass
