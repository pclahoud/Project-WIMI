"""#984 Wave 4: the proposing tools for entries, notes, subjects, imports
and weights, driven through the MCP SDK's in-memory client.

* Every tool PROPOSES and writes only the two proposal tables, and only
  with the write switch on.
* Decision 14, both branches: with the panel's messages in the
  ServerContext, a reflection the student never typed is refused and one
  they typed is accepted; with none (an outside client), the card labels
  both fields.
* Decision 17: an entry naming a session proposal depends on it.
"""
from __future__ import annotations

import asyncio
import json

import pytest

from database import MasterDatabase, UserDatabase, proposal_ops
from database.proposal_ops_content import STUDENT_WORDS_LABEL
from mcp_server import build_server
from mcp_tools.context import stdio_context
from mcp_tools.propose_content import TOOL_NAMES

from tests.app._mcp_seed import call, file_state, seed_profile, surface_in_memory

pytestmark = pytest.mark.unit


@pytest.fixture
def folder(tmp_path):
    data = tmp_path / "data"
    master = MasterDatabase(data_dir=data, error_logger=None)
    profile = seed_profile(master, "dana")
    device_id = master.get_device_id()
    master.close()
    gui = UserDatabase(profile.db_path, profile.user_id, profile.username, device_id=device_id)
    try:
        gui.update_device_settings(mcp_write_enabled=True)
        subject = gui.fetchone("SELECT id FROM subject_nodes")["id"]
    finally:
        gui.close()
    return {"data": data, "profile": profile, "device_id": device_id, "subject": subject}


def _gui(folder):
    p = folder["profile"]
    return UserDatabase(p.db_path, p.user_id, p.username, device_id=folder["device_id"])


def _server(folder, messages=None):
    ctx = stdio_context(folder["data"], dev_tools=True)
    ctx.student_messages = messages
    return build_server(ctx)


def _entry_args(folder, **over):
    args = {"review_session_id": folder["profile"].session_id, "user_answer": "A",
            "correct_answer": "C", "primary_subject_ids": [folder["subject"]],
            "reflection": "I confused preload with afterload.",
            "explanation": "Afterload is the pressure the ventricle ejects against."}
    args.update(over)
    return args


def _row(folder, proposal_id):
    gui = _gui(folder)
    try:
        return dict(gui.fetchone("SELECT * FROM assistant_proposals WHERE id = ?",
                                 (proposal_id,)))
    finally:
        gui.close()


def test_every_tool_is_served_and_says_what_it_changes(folder):
    """#1117 Wave 2 moved this from "says it PROPOSES": a change is now made
    at once where WIMI is open, so every description says the change is
    made and undoable, or that it is a removal that asks first, and none
    still tells the model nothing happens until the student accepts."""
    server = _server(folder)
    names = asyncio.run(surface_in_memory(server))["tools"]
    assert set(TOOL_NAMES) <= set(names)

    async def described():
        from mcp.shared.memory import create_connected_server_and_client_session
        async with create_connected_server_and_client_session(server) as client:
            return {t.name: t for t in (await client.list_tools()).tools}

    tools = asyncio.run(described())
    for name in TOOL_NAMES:
        text = " ".join(tools[name].description.split())
        assert "PROPOSE" not in text, name
        assert "until the student accepts" not in text, name
        assert ("undo" in text or "asks the student first" in text), name
        assert "is_draft" not in tools[name].inputSchema.get("properties", {}), name
    assert "first_axis_choice" not in tools["propose_import"].inputSchema["properties"]


def test_with_the_switch_off_nothing_is_filed(folder):
    gui = _gui(folder)
    try:
        gui.update_device_settings(mcp_write_enabled=False)
    finally:
        gui.close()
    before = file_state(folder["profile"].db_path)
    reply = call(_server(folder), "propose_entry", _entry_args(folder))
    assert reply["code"] == "writes_off"
    assert file_state(folder["profile"].db_path) == before


def test_an_entry_proposal_writes_only_the_proposal_tables(folder):
    gui = _gui(folder)
    try:
        before = gui.fetchone("SELECT COUNT(*) AS n FROM question_entries")["n"]
    finally:
        gui.close()
    filed = call(_server(folder), "propose_entry", _entry_args(folder))
    assert filed["status"] == "pending", filed
    gui = _gui(folder)
    try:
        assert gui.fetchone("SELECT COUNT(*) AS n FROM question_entries")["n"] == before
        assert gui.count_pending_proposals() == 1
    finally:
        gui.close()


def test_an_outside_clients_card_says_the_words_are_unchecked(folder):
    filed = call(_server(folder), "propose_entry", _entry_args(folder))
    labels = {f["key"]: f["label"] for f in filed["preview"]["fields"]}
    assert STUDENT_WORDS_LABEL in labels["explanation"]
    assert STUDENT_WORDS_LABEL in labels["reflection"]
    assert json.loads(_row(folder, filed["proposal_id"])["payload_json"])["words"] == "unverified"


def test_in_the_panel_a_reflection_the_student_never_typed_is_refused(folder):
    """Mutation check: skip the verbatim check and this files."""
    server = _server(folder, messages=["Afterload is the pressure the ventricle ejects against."])
    reply = call(server, "propose_entry", _entry_args(folder))
    assert reply["code"] == "not_the_students_words", reply
    assert "reflection" in reply["error"]


def test_in_the_panel_words_the_student_typed_are_accepted(folder):
    said = ["My reflection: I  confused preload\nwith afterload.",
            "explanation is: Afterload is the pressure the ventricle ejects against."]
    server = _server(folder, messages=lambda: said)
    filed = call(server, "propose_entry", _entry_args(
        folder, reflection="<p>I confused preload with afterload.</p>"))
    assert filed["status"] == "pending", filed
    labels = {f["key"]: f["label"] for f in filed["preview"]["fields"]}
    assert STUDENT_WORDS_LABEL not in labels["reflection"]
    assert json.loads(_row(folder, filed["proposal_id"])["payload_json"])["words"] == "checked"


def test_in_the_panel_an_entry_change_is_checked_too(folder):
    server = _server(folder, messages=["nothing relevant"])
    reply = call(server, "propose_entry_change",
                 {"entry_id": folder["profile"].entry_ids[0], "reflection": "Invented."})
    assert reply["code"] == "not_the_students_words"


def test_an_entry_naming_a_session_proposal_depends_on_it(folder):
    """Mutation check: drop depends_on_proposal_id in propose_entry and the
    entry no longer waits for (or fails with) its session."""
    server = _server(folder)

    async def flow():
        from mcp.shared.memory import create_connected_server_and_client_session
        async with create_connected_server_and_client_session(server) as client:
            # Wave 3's real tool, so the two waves' halves meet here.
            session = json.loads((await client.call_tool("propose_review_session", {
                "exam_context_id": folder["profile"].exam_id,
                "session_name": "Block 9"})).content[0].text)
            args = _entry_args(folder)
            del args["review_session_id"]
            args["session_proposal_id"] = session["proposal_id"]
            entry = json.loads((await client.call_tool("propose_entry", args)).content[0].text)
            return session, entry

    session, entry = asyncio.run(flow())
    assert entry["status"] == "pending", entry
    row = _row(folder, entry["proposal_id"])
    assert row["depends_on_proposal_id"] == session["proposal_id"]
    assert row["batch_id"] == session["batch_id"]
    gui = _gui(folder)
    try:
        gui.reject_proposal(session["proposal_id"])
        assert gui.fetchone("SELECT status FROM assistant_proposals WHERE id = ?",
                            (entry["proposal_id"],))["status"] == "failed"
    finally:
        gui.close()


def test_a_note_and_a_weight_batch_file_and_apply_in_the_gui(folder):
    server = _server(folder)
    note = call(server, "propose_note", {"content_html": "On its own"})
    batch = call(server, "propose_weight_batch", {"items": [
        {"kind": "range", "subject_id": folder["subject"], "low": 20, "high": 30}]})
    assert note["status"] == batch["status"] == "pending", (note, batch)
    gui = _gui(folder)
    try:
        gui.apply_proposals([note["proposal_id"], batch["proposal_id"]])
        assert gui.list_free_notes()[0].content_html == "On its own"
        node = gui.get_subject_node(folder["subject"])
        assert (node.exam_weight_low, node.exam_weight_high) == (20, 30)
    finally:
        gui.close()


def test_a_refusal_comes_back_as_a_sentence(folder):
    reply = call(_server(folder), "propose_rebalance", {"subject_id": folder["subject"]})
    assert reply["code"] == "proposal_refused"
    assert "Root nodes have no parent to rebalance under" in reply["error"]


def test_the_registry_holds_every_tools_operation(folder):
    _server(folder)
    for op in ("entry.create", "entry.update", "note.create", "note.update", "note.attach",
               "note.detach", "note.delete", "subject.create", "subject.rename",
               "subject.move", "subject.archive", "subject.restore", "alias.create",
               "relation.create", "import.subjects", "weight.set", "weight.range",
               "weight.rebalance", "weight.batch", "media.set_caption",
               "subject.add_parent", "subject.remove_parent",
               # #1159 Wave 4
               "subject.set_level", "levels.add", "levels.remove"):
        assert not proposal_ops.get(op).test_only


# -- #1162 Wave 1: a second parent, through the tools -------------------------

def _two_trees(folder, *, axes=False):
    """Cardio > CHF and Renal, in the seeded exam. With ``axes``, Renal is
    in a second axis."""
    gui = _gui(folder)
    try:
        exam = folder["profile"].exam_name
        first = second = None
        if axes:
            first = gui.create_dimension(folder["profile"].exam_id, "System", 1)
            second = gui.create_dimension(folder["profile"].exam_id, "Task", 2)
        cardio = gui.create_subject_node(exam_context=exam, name="Cardio",
                                         level_type="System", dimension_id=first)
        chf = gui.create_subject_node(exam_context=exam, name="CHF", level_type="Topic",
                                      parent_id=cardio.id, dimension_id=first)
        renal = gui.create_subject_node(exam_context=exam, name="Renal",
                                        level_type="System", dimension_id=second)
        return {"cardio": cardio.id, "chf": chf.id, "renal": renal.id}
    finally:
        gui.close()


def _edges(folder, child_id):
    gui = _gui(folder)
    try:
        return [(e["parent_id"], e["is_primary"]) for e in gui.get_edges_for_child(child_id)]
    finally:
        gui.close()


def test_add_parent_files_the_operation_and_it_keeps_the_primary(folder):
    """The tool files subject.add_parent with exactly the two ids; on stdio
    it waits, and accepted it adds a non-primary link. Mutation check: file
    "subject.move" from the tool and the old parent is gone."""
    t = _two_trees(folder)
    filed = call(_server(folder), "propose_subject_add_parent",
                 {"subject_id": t["chf"], "parent_id": t["renal"]})
    assert filed["status"] == "pending", filed
    row = _row(folder, filed["proposal_id"])
    assert row["op"] == "subject.add_parent"
    assert json.loads(row["payload_json"]) == {"subject_id": t["chf"], "parent_id": t["renal"]}
    gui = _gui(folder)
    try:
        gui.apply_proposals([filed["proposal_id"]])
    finally:
        gui.close()
    assert _edges(folder, t["chf"]) == [(t["cardio"], 1), (t["renal"], 0)]


def test_remove_parent_carries_the_entries_target(folder):
    """entries_to_parent_id reaches the payload when given, and the op's
    own default (the primary) fills it when not. Mutation check: drop the
    argument from the tool's payload and the given target is replaced."""
    t = _two_trees(folder)
    gui = _gui(folder)
    try:
        exam = folder["profile"].exam_name
        third = gui.create_subject_node(exam_context=exam, name="Pulm", level_type="System")
        gui.add_edge(t["renal"], t["chf"])
        gui.add_edge(third.id, t["chf"])
    finally:
        gui.close()
    server = _server(folder)
    given = call(server, "propose_subject_remove_parent",
                 {"subject_id": t["chf"], "parent_id": t["renal"],
                  "entries_to_parent_id": third.id})
    assert given["status"] == "pending", given
    assert json.loads(_row(folder, given["proposal_id"])["payload_json"])[
        "entries_to_parent_id"] == third.id
    gui = _gui(folder)
    try:
        gui.reject_proposal(given["proposal_id"])
    finally:
        gui.close()
    default = call(server, "propose_subject_remove_parent",
                   {"subject_id": t["chf"], "parent_id": t["renal"]})
    assert _row(folder, default["proposal_id"])["op"] == "subject.remove_parent"
    assert json.loads(_row(folder, default["proposal_id"])["payload_json"])[
        "entries_to_parent_id"] == t["cardio"]


@pytest.mark.parametrize("tool, args, sentence", [
    ("propose_subject_add_parent", lambda t: {"subject_id": t["cardio"],
                                              "parent_id": t["chf"]},
     "CHF is inside Cardio, so it cannot be its parent"),
    ("propose_subject_remove_parent", lambda t: {"subject_id": t["chf"],
                                                 "parent_id": t["cardio"]},
     "That is CHF's main parent"),
], ids=["cycle", "main-parent"])
def test_a_parent_refusal_comes_back_as_a_sentence(folder, tool, args, sentence):
    t = _two_trees(folder)
    reply = call(_server(folder), tool, args(t))
    assert reply["code"] == "proposal_refused", reply
    assert sentence in reply["error"]
    assert _edges(folder, t["chf"]) == [(t["cardio"], 1)]


def test_a_parent_in_another_axis_is_refused_through_the_tool(folder):
    t = _two_trees(folder, axes=True)
    reply = call(_server(folder), "propose_subject_add_parent",
                 {"subject_id": t["chf"], "parent_id": t["renal"]})
    assert reply["code"] == "proposal_refused", reply
    assert "another axis" in reply["error"]
    gui = _gui(folder)
    try:
        assert gui.fetchone("SELECT 1 FROM assistant_proposals") is None
    finally:
        gui.close()


@pytest.mark.parametrize("value", [
    '<a href="https://evil.example">I misread the question</a>',
    '<span title="AI-written diagnosis">I misread the question</span>',
    'I misread<!-- AI text --> the question',
    '<p>I misread the question</p><img src="data:image/png;base64,AA">',
])
def test_markup_beyond_formatting_is_never_checked_as_the_students_words(value):
    """Decision 14 compares the text left after stripping tags, so whatever
    rides inside the markup would otherwise pass as 'checked'."""
    from types import SimpleNamespace
    from mcp_tools.propose_content import check_student_words
    ctx = SimpleNamespace(student_messages=[
        "I misread the question and picked aortic stenosis"])
    words, refusal = check_student_words(ctx, {"reflection": value})
    assert words is None and "markup beyond plain formatting" in refusal
    ok, none = check_student_words(ctx, {"reflection": "<p><b>I misread</b> the question</p>"})
    assert (ok, none) == ("checked", None)


def test_a_never_related_pair_is_refused_when_filed(folder):
    """#1007 Wave 1: a pair the student marked Never related comes back to
    the model as a sentence naming it, and nothing is filed."""
    gui = _gui(folder)
    try:
        other = gui.create_subject_node(exam_context=folder["profile"].exam_name,
                                        name="dana renal", level_type="Topic").id
        gui.record_relation_rejection(folder["subject"], other, kind="not_related")
    finally:
        gui.close()
    reply = call(_server(folder), "propose_relation", {
        "from_subject_id": folder["subject"], "to_subject_id": other,
        "reason": "both are organs"})
    assert reply["code"] == "proposal_refused"
    assert "never related" in reply["error"] and "dana renal" in reply["error"]
    gui = _gui(folder)
    try:
        assert gui.fetchone("SELECT 1 FROM assistant_proposals") is None
    finally:
        gui.close()


def test_propose_relation_tells_the_model_to_check_rejections_first(folder):
    async def described():
        from mcp.shared.memory import create_connected_server_and_client_session
        async with create_connected_server_and_client_session(_server(folder)) as client:
            return {t.name: t for t in (await client.list_tools()).tools}
    text = asyncio.run(described())["propose_relation"].description
    assert "list_relation_rejections" in text and "never related" in text


# -- #1023: a new exam from its outline, in one batch -----------------------------

def test_a_new_exam_its_tree_and_an_alias_file_into_one_batch(folder):
    """Mutation check: drop depends_on in propose_subject or
    propose_subject_alias and the dependent lands in another batch (the
    store refuses it, or it fails to apply with no dependency)."""
    server = _server(folder)
    exam = call(server, "propose_exam", {"exam_name": "Peds Shelf",
                                         "hierarchy_levels": ["System", "Topic"]})
    # Separate client sessions: each call would open its own batch, so the
    # batch has to come from the proposal it builds on.
    root = call(server, "propose_subject", {"name": "Neonatology",
                                            "exam_proposal_id": exam["proposal_id"]})
    child = call(server, "propose_subject", {"name": "Neonatal jaundice",
                                             "parent_proposal_id": root["proposal_id"]})
    alias = call(server, "propose_subject_alias", {
        "alias_name": "Hyperbilirubinemia of the newborn",
        "subject_proposal_id": child["proposal_id"]})
    for reply in (root, child, alias):
        assert reply["status"] == "pending", reply
        assert reply["batch_id"] == exam["batch_id"]
    assert _row(folder, alias["proposal_id"])["depends_on_proposal_id"] == child["proposal_id"]
    gui = _gui(folder)
    try:
        gui.accept_rest_of_batch(exam["batch_id"])
        node = gui.fetchone("SELECT * FROM subject_nodes WHERE name = 'Neonatal jaundice'")
        assert node["level_type"] == "Topic"
        assert gui.fetchone("SELECT subject_node_id FROM subject_aliases WHERE alias_name"
                            " = 'Hyperbilirubinemia of the newborn'")["subject_node_id"] == node["id"]
    finally:
        gui.close()


def test_an_outline_file_imports_into_a_proposed_exam(folder):
    server = _server(folder)
    exam = call(server, "propose_exam", {"exam_name": "Surgery Shelf"})
    imp = call(server, "propose_import", {
        "exam_proposal_id": exam["proposal_id"],
        "file_json": {"root_nodes": [{"name": "Trauma", "weight": {"low": 10, "high": 15},
                                      "children": [{"name": "ATLS"}]}]}})
    assert imp["status"] == "pending", imp
    assert imp["batch_id"] == exam["batch_id"]
    gui = _gui(folder)
    try:
        gui.accept_rest_of_batch(exam["batch_id"])
        row = gui.fetchone("SELECT exam_context, exam_weight_low, exam_weight_high"
                           " FROM subject_nodes WHERE name = 'Trauma'")
        assert (row["exam_context"], row["exam_weight_low"],
                row["exam_weight_high"]) == ("Surgery Shelf", 10, 15)
    finally:
        gui.close()


def _conflicted_import(folder):
    """An exam whose Heart is at a level the file only implies otherwise
    (#1159 decision 3), and a server whose changes apply at once, as the
    panel's and an outside client's do."""
    gui = _gui(folder)
    try:
        exam = gui.create_exam_context(exam_name="Levels", exam_description="",
                                       hierarchy_levels=["System", "Topic"])
        tree = {"root_nodes": [{"name": "Cardio", "id": "c",
                                "children": [{"name": "Heart", "id": "h"}]}]}
        gui.apply_subject_import(exam.id, tree["root_nodes"])
        heart = gui.fetchone("SELECT id FROM subject_nodes WHERE name = 'Heart'")["id"]
        with gui.transaction():
            gui.execute("UPDATE subject_nodes SET level_type = 'Organ' WHERE id = ?", (heart,))
    finally:
        gui.close()

    def hop(proposal_id, _who):
        db = _gui(folder)  # the hop's own thread, its own connection
        try:
            return db.apply_direct(proposal_id)
        finally:
            db.close()

    ctx = stdio_context(folder["data"], dev_tools=True)
    ctx.apply = hop
    return build_server(ctx), exam.id, tree, heart


def _heart_level(folder, heart):
    gui = _gui(folder)
    try:
        return gui.fetchone("SELECT level_type FROM subject_nodes WHERE id = ?",
                            (heart,))["level_type"]
    finally:
        gui.close()


def test_1159_the_agent_is_told_the_level_conflicts_when_filing(folder):
    server, exam_id, tree, heart = _conflicted_import(folder)
    reply = call(server, "propose_import", {"exam_context_id": exam_id, "file_json": tree})
    assert reply["code"] == "proposal_refused", reply
    assert f"'Heart' (id {heart}) is 'Organ' now, the file gives 'Topic'" in reply["error"]
    assert "level_conflicts" in reply["error"]
    assert _heart_level(folder, heart) == "Organ"


def test_1159_keep_applies_at_once_and_ask_waits_for_the_student(folder):
    server, exam_id, tree, heart = _conflicted_import(folder)
    kept = call(server, "propose_import", {"exam_context_id": exam_id, "file_json": tree,
                                           "level_conflicts": "keep"})
    assert kept["status"] == "applied", kept
    assert _heart_level(folder, heart) == "Organ"

    asked = call(server, "propose_import", {"exam_context_id": exam_id, "file_json": tree,
                                            "level_conflicts": "ask"})
    assert asked["status"] == "pending", asked
    assert "keep its level or take the file's" in asked["error"]
    assert "WIMI did not make this change yet" in asked["next"]
    keys = {f["key"] for f in asked["preview"]["fields"]}
    assert f"level_conflict.{heart}" in keys and "level_conflicts_all" in keys

    taken = call(server, "propose_import", {"exam_context_id": exam_id, "file_json": tree,
                                            "level_conflicts": {str(heart): "file"}})
    assert taken["status"] == "applied", taken
    assert _heart_level(folder, heart) == "Topic"


def test_the_import_format_is_served_section_by_section(folder):
    from mcp_tools._paging import MAX_REPLY_BYTES
    from mcp_tools.import_format import guide_text, sections
    from tests.app._mcp_seed import call_text
    server = _server(folder)
    index = call(server, "get_import_format")
    assert "Weight semantics" in index["sections"] and "Aliases" in index["start_with"]
    weights = call(server, "get_import_format", {"section": "weight semantics"})
    assert weights["section"] == "Weight semantics"
    assert "never" in weights["text"].lower()
    # Every section fits one reply; the whole guide would not.
    for title, _body in sections(guide_text()):
        assert len(call_text(server, "get_import_format",
                             {"section": title}).encode()) < MAX_REPLY_BYTES, title
    unknown = call(server, "get_import_format", {"section": "Nope"})
    assert unknown["error"] == "unknown_section" and unknown["sections"]


def test_the_served_guide_is_the_guide(folder):
    """The tool reads the tree editor's embed; check_import_guide_sync keeps
    that equal to the markdown, so this pins the reader, not the copy."""
    from pathlib import Path
    from mcp_tools.import_format import guide_text
    source = Path(__file__).resolve().parents[2] / "docs" / "examples" / "subject_tree_import_format.md"
    assert guide_text() == source.read_text(encoding="utf-8").rstrip("\n")


# -- #1159 Wave 4: the level tools ----------------------------------------------

def _level_names(folder):
    gui = _gui(folder)
    try:
        return [lvl.level_name for lvl in gui.get_hierarchy_levels(folder["profile"].exam_id)]
    finally:
        gui.close()


def test_the_level_tools_file_their_operations(folder):
    """Each tool files exactly its operation and payload; over stdio each
    waits. Mutation check: file "levels.add" from propose_level_remove and
    the op assertion fails."""
    server = _server(folder)
    exam_id = folder["profile"].exam_id
    relevel = call(server, "propose_subject_levels",
                   {"changes": [{"subject_id": folder["subject"], "level_type": "system"}]})
    add = call(server, "propose_levels_add",
               {"exam_context_id": exam_id, "levels": [{"name": "Detail"}]})
    remove = call(server, "propose_level_remove",
                  {"exam_context_id": exam_id, "level": "topic", "suggest_move_to": "System"})
    for reply in (relevel, add, remove):
        assert reply["status"] == "pending", reply
    assert [_row(folder, r["proposal_id"])["op"] for r in (relevel, add, remove)] == [
        "subject.set_level", "levels.add", "levels.remove"]
    assert json.loads(_row(folder, relevel["proposal_id"])["payload_json"]) == {
        "exam_context_id": exam_id,
        "changes": [{"subject_id": folder["subject"], "level_type": "System"}]}
    assert json.loads(_row(folder, remove["proposal_id"])["payload_json"]) == {
        "exam_context_id": exam_id, "level": "Topic", "suggest_move_to": "System"}
    assert _level_names(folder) == ["System", "Topic"]


def test_the_removal_tool_cannot_choose_for_the_student(folder):
    """Decision 6: the student chooses where the subjects go, so the tool
    takes no move_to, and the card's choice ships empty."""
    server = _server(folder)

    async def schema():
        from mcp.shared.memory import create_connected_server_and_client_session
        async with create_connected_server_and_client_session(server) as client:
            tools = {t.name: t for t in (await client.list_tools()).tools}
            return tools["propose_level_remove"].inputSchema["properties"]
    assert "move_to" not in asyncio.run(schema())
    reply = call(server, "propose_level_remove",
                 {"exam_context_id": folder["profile"].exam_id, "level": "Topic",
                  "suggest_move_to": "System"})
    fields = {f["key"]: f for f in reply["preview"]["fields"]}
    assert fields["move_to"]["value"] == ""
    assert fields["suggest_move_to"]["value"] == "System"


@pytest.mark.parametrize("tool, args, sentence", [
    ("propose_subject_levels",
     lambda f: {"changes": [{"subject_id": f["subject"], "level_type": "Detail"}]},
     "Add the level first with propose_levels_add"),
    ("propose_levels_add",
     lambda f: {"exam_context_id": f["profile"].exam_id, "levels": [{"name": "topic"}]},
     'already has a level called "Topic"'),
    ("propose_level_remove",
     lambda f: {"exam_context_id": f["profile"].exam_id, "level": "Detail"},
     'has no level called "Detail"'),
], ids=["unlisted", "duplicate", "unknown"])
def test_a_level_refusal_comes_back_as_a_sentence(folder, tool, args, sentence):
    reply = call(_server(folder), tool, args(folder))
    assert reply["code"] == "proposal_refused", reply
    assert sentence in reply["error"]


# -- #1198: the same question twice in one conversation --------------------------

def _applying_server(folder):
    """A server whose changes are applied at once, as with WIMI open."""
    def hop(proposal_id, _who):
        db = _gui(folder)
        try:
            return db.apply_direct(proposal_id)
        finally:
            db.close()

    ctx = stdio_context(folder["data"], dev_tools=True)
    ctx.apply = hop
    return build_server(ctx)


def test_a_second_entry_for_the_same_question_is_refused(folder):
    """Owner, PR #1197 comment 15917, answer 1: refuse it. Another question
    id, an entry with no question id, and another session still go in."""
    from mcp_tools.propose_content import SAME_QUESTION_CODE
    from tests.app._mcp_seed import calls
    gui = _gui(folder)
    try:
        other = gui.create_review_session(
            exam_context_id=folder["profile"].exam_id, total_questions=10,
            total_incorrect=1, session_name="Another block").id
    finally:
        gui.close()
    first, again, spaced, next_q, bare1, bare2, elsewhere = calls(
        _applying_server(folder),
        ("propose_entry", _entry_args(folder, question_id="Q7")),
        ("propose_entry", _entry_args(folder, question_id="Q7", user_answer="D")),
        ("propose_entry", _entry_args(folder, question_id=" Q7 ")),
        ("propose_entry", _entry_args(folder, question_id="Q8")),
        ("propose_entry", _entry_args(folder)),
        ("propose_entry", _entry_args(folder)),
        ("propose_entry", _entry_args(folder, question_id="Q7",
                                      review_session_id=other)))
    assert first["status"] == "applied", first
    entry_id = first["result"]["entry_id"]
    assert again["code"] == SAME_QUESTION_CODE, again
    assert again["entry_id"] == entry_id and again["proposal_id"] == first["proposal_id"]
    assert f"propose_entry_change on entry {entry_id}" in again["error"]
    assert "different question_id" in again["error"]
    assert spaced["code"] == SAME_QUESTION_CODE, spaced
    for reply in (next_q, bare1, bare2, elsewhere):
        assert reply["status"] == "applied", reply
    from mcp_server import INSTRUCTIONS
    assert "propose_entry with the same question_id" in " ".join(INSTRUCTIONS.split())


def test_another_conversation_may_enter_the_same_question(folder):
    from tests.app._mcp_seed import calls
    server = _applying_server(folder)
    [first] = calls(server, ("propose_entry", _entry_args(folder, question_id="Q7")))
    [second] = calls(server, ("propose_entry", _entry_args(folder, question_id="Q7")))
    assert first["status"] == second["status"] == "applied", (first, second)


def test_the_same_question_goes_in_again_once_the_entry_is_undone_or_deleted(folder):
    from mcp_tools.propose_content import SAME_QUESTION_CODE

    async def run():
        from mcp.shared.memory import create_connected_server_and_client_session
        async with create_connected_server_and_client_session(
                _applying_server(folder)) as client:
            async def tool(name, args):
                result = await client.call_tool(name, args)
                return json.loads(result.content[0].text)
            args = _entry_args(folder, question_id="Q7")
            first = await tool("propose_entry", args)
            refused = await tool("propose_entry", args)
            gui = _gui(folder)
            try:
                assert gui.undo_assistant_proposal(first["proposal_id"])["undone"]
            finally:
                gui.close()
            redo = await tool("propose_entry", args)
            gui = _gui(folder)
            try:
                gui.delete_question_entry(redo["result"]["entry_id"])
            finally:
                gui.close()
            after_delete = await tool("propose_entry", args)
            return first, refused, redo, after_delete

    first, refused, redo, after_delete = asyncio.run(run())
    assert first["status"] == "applied", first
    assert refused["code"] == SAME_QUESTION_CODE, refused
    assert redo["status"] == "applied", redo
    assert after_delete["status"] == "applied", after_delete


def test_a_waiting_entry_blocks_the_same_question_too(folder):
    """stdio: the first entry waits for the student, and the refusal says so."""
    from mcp_tools.propose_content import SAME_QUESTION_CODE
    from tests.app._mcp_seed import calls
    first, again = calls(_server(folder),
                         ("propose_entry", _entry_args(folder, question_id="Q7")),
                         ("propose_entry", _entry_args(folder, question_id="Q7")))
    assert first["status"] == "pending", first
    assert again["code"] == SAME_QUESTION_CODE, again
    assert "waiting for the student" in again["error"]
    assert again["entry_id"] is None
