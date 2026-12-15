"""The MCP server's three transports serve one surface, and the status
payload names every way in.

MCP clients disagree about transport: the original SSE pair, Streamable HTTP
(the 2025-03-26 revision), or launching the server as a process over stdio.
Settings -> MCP Server shows all three so it favours no one client. This test
starts the real server through the bridge slot, connects over SSE and over
Streamable HTTP with the reference client, and requires the two tool lists to
be identical and non-trivial. A control asserts that the SSE path is not
served by a server built from the Streamable HTTP app alone, so the route
merge in `_run_mcp_sse_server` is what the pass depends on.

#984 Wave 0 made this the transport contract later waves add to: stdio is
launched exactly as a client launches it (``run_wimi.py --mcp-server
--app-data-dir <folder>``), every transport reads a known entry from a
profile seeded in ``tmp_path``, and the tool, resource and prompt lists must
be identical on all three. The earlier version passed while the server read
the wrong folder, because it compared tool NAMES only.
"""
from __future__ import annotations

import asyncio
import json
import socket
import sys
from pathlib import Path

import pytest

from app.bridge import DatabaseBridge
from database import UserDatabase
from database.master_db import MasterDatabase

from tests.app._mcp_seed import seed_profile

REPO = Path(__file__).resolve().parents[2]

pytestmark = pytest.mark.unit


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


async def _tool_names_sse(url: str) -> list[str]:
    from mcp import ClientSession
    from mcp.client.sse import sse_client
    async with sse_client(url) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            return sorted(t.name for t in (await session.list_tools()).tools)


async def _tool_names_http(url: str) -> list[str]:
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client
    async with streamablehttp_client(url) as (read, write, _):
        async with ClientSession(read, write) as session:
            await session.initialize()
            return sorted(t.name for t in (await session.list_tools()).tools)


async def _surface(session, entry_id):
    """What a client sees: the three lists, and one known entry read back."""
    await session.initialize()
    detail = await session.call_tool("get_entry_detail", {"entry_id": entry_id})
    current = await session.call_tool("get_current_profile", {})
    users = await session.call_tool("list_users", {})
    current = json.loads(current.content[0].text)
    # #984 Wave 2: a resource read and a prompt rendered over the wire, so a
    # transport that lists them but cannot serve them fails here.
    exams = json.loads((await session.read_resource("wimi://exams"))
                       .contents[0].text)
    review = await session.get_prompt("review_my_week", {})
    return {
        'tools': sorted(t.name for t in (await session.list_tools()).tools),
        'resources': sorted(str(r.uri) for r in
                            (await session.list_resources()).resources),
        'resource_templates': sorted(
            t.uriTemplate for t in
            (await session.list_resource_templates()).resourceTemplates),
        'prompts': sorted(p.name for p in (await session.list_prompts()).prompts),
        'exams_resource': [e['name'] for e in exams['exams']],
        'review_prompt_names_list_entries':
            'list_entries' in review.messages[0].content.text,
        'entry': json.loads(detail.content[0].text)['entry']['question_id'],
        'profile': current.get('username'),
        # The folder each transport reads, and the profile list read from it:
        # a server pointed at the wrong folder fails here on its transport.
        'app_data_dir': current.get('app_data_dir'),
        'users': [(u['username'], u['served']) for u in
                  json.loads(users.content[0].text).get('items', [])],
    }


async def _surface_sse(url, entry_id):
    from mcp import ClientSession
    from mcp.client.sse import sse_client
    async with sse_client(url) as (read, write):
        async with ClientSession(read, write) as session:
            return await _surface(session, entry_id)


async def _surface_http(url, entry_id):
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client
    async with streamablehttp_client(url) as (read, write, _):
        async with ClientSession(read, write) as session:
            return await _surface(session, entry_id)


async def _surface_stdio(command, cwd, entry_id):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    params = StdioServerParameters(command=command[0], args=command[1:], cwd=cwd)
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            return await _surface(session, entry_id)


@pytest.fixture
def seeded(tmp_path):
    """A data folder with one profile, open in the GUI as the window would
    hold it."""
    data = tmp_path / "data"
    master = MasterDatabase(data_dir=data, error_logger=None)
    profile = seed_profile(master, "erin")
    user_db = UserDatabase(profile.db_path, profile.user_id, "erin",
                           device_id=master.get_device_id())
    bridge = DatabaseBridge(master_db=master, user_db=user_db)
    port = _free_port()
    started = json.loads(bridge.startMcpServer(json.dumps({'port': port})))
    assert started['success'], started
    try:
        yield bridge, started['data'], profile, data
    finally:
        json.loads(bridge.stopMcpServer())
        user_db.close()
        master.close()


def test_all_three_transports_serve_one_surface_from_the_open_profile(seeded):
    bridge, data, profile, folder = seeded
    entry_id = profile.entry_ids[1]
    via_sse = asyncio.run(_surface_sse(data['sse_url'], entry_id))
    via_http = asyncio.run(_surface_http(data['http_url'], entry_id))
    # Stdio is launched with the very command Settings shows the student.
    command = data['stdio_command']
    assert command[command.index('--app-data-dir') + 1] == str(folder)
    via_stdio = asyncio.run(_surface_stdio(command, data['stdio_cwd'], entry_id))

    assert via_http['entry'] == 'erin-Q0001', via_http
    assert via_http['profile'] == 'erin'
    assert via_http['users'] == [('erin', True)]
    assert via_http['app_data_dir'] == str(folder)
    assert via_sse == via_http
    # #1104: SSE and Streamable HTTP are the server WIMI runs, so they also
    # list the pane and memory-writing tools; stdio has no window and lists
    # exactly the rest. Every other part of the surface is the same.
    from mcp_tools.assistant_memory import TOOL_NAMES as MEMORY_WRITES
    from mcp_tools.bank_browser import TOOL_NAMES as CONTROL_TOOLS
    from mcp_tools.bank_page import TOOL_NAMES as READ_TOOLS
    # #1102 Wave 3: a run over a session is started on the pane's bar.
    from mcp_tools.loop_runs import TOOL_NAMES as LOOP_RUN_TOOLS
    # #1153 Wave 5: the question bank page's images.
    from mcp_tools.images import PANE_TOOL_NAMES as BANK_IMAGE_TOOLS
    windowed = set(READ_TOOLS + CONTROL_TOOLS + MEMORY_WRITES + LOOP_RUN_TOOLS
                   + BANK_IMAGE_TOOLS)
    # #1203 Wave 3 (owner's Q15): showing a note in Anki's window needs a
    # student at WIMI, so stdio does not list it.
    windowed.add('anki_show_in_anki')
    assert windowed <= set(via_sse['tools'])
    assert not windowed & set(via_stdio['tools'])
    assert via_stdio['tools'] == [t for t in via_sse['tools'] if t not in windowed]
    # #1162 Wave 1: the parent tools are change tools, not window tools,
    # so every transport lists them (stdio's changes wait in the list).
    for listing in (via_sse, via_http, via_stdio):
        assert {'propose_subject_add_parent',
                'propose_subject_remove_parent'} <= set(listing['tools'])
        # #1159 Wave 4: the level tools need no window either.
        assert {'propose_subject_levels', 'propose_levels_add',
                'propose_level_remove'} <= set(listing['tools'])
        # #1153 Wave 3: the image tools need no window either.
        from mcp_tools.images import TOOL_NAMES as IMAGE_TOOLS
        assert set(IMAGE_TOOLS) <= set(listing['tools'])
    assert {k: v for k, v in via_stdio.items() if k != 'tools'} == {
        k: v for k, v in via_sse.items() if k != 'tools'}
    assert len(via_sse['tools']) >= 45, via_sse['tools']
    # #984 Wave 2: the lists are not merely equal but populated.
    assert via_sse['resources'] == ['wimi://exams', 'wimi://profile']
    assert via_sse['resource_templates'] == [
        'wimi://exam/{exam_id}/error-types', 'wimi://exam/{exam_id}/subjects']
    assert via_sse['prompts'] == [
        'explain_a_weak_subject', 'plan_next_week', 'review_my_week']
    assert via_sse['exams_resource'] == ['erin exam']
    assert via_sse['review_prompt_names_list_entries'] is True


def test_stdio_reads_only_the_folder_it_is_given(tmp_path):
    """Two folders, two profiles: --app-data-dir picks which is read, and a
    folder with no WIMI data is an error naming that folder, never a silent
    fall back to the real app_data/."""
    a, b = tmp_path / "a", tmp_path / "b"
    for folder, name in ((a, "fern"), (b, "gale")):
        master = MasterDatabase(data_dir=folder, error_logger=None)
        seed_profile(master, name)
        master.close()

    async def current(folder):
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client
        params = StdioServerParameters(
            command=sys.executable,
            args=[str(REPO / 'run_wimi.py'), '--mcp-server',
                  '--app-data-dir', str(folder)],
            cwd=str(REPO))
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                result = await session.call_tool("get_current_profile", {})
                return json.loads(result.content[0].text)

    assert asyncio.run(current(a))['username'] == 'fern'
    assert asyncio.run(current(b))['username'] == 'gale'
    empty = asyncio.run(current(tmp_path / "empty"))
    assert empty['code'] == 'no_data_folder'
    assert str(tmp_path / "empty") in empty['error']
    assert not (tmp_path / "empty").exists(), "a read must not create the folder"


@pytest.fixture
def running_server(tmp_path):
    master = MasterDatabase(data_dir=tmp_path / "data", error_logger=None)
    bridge = DatabaseBridge(master_db=master, user_db=None)
    port = _free_port()
    started = json.loads(bridge.startMcpServer(json.dumps({'port': port})))
    assert started['success'], started
    try:
        yield bridge, started['data']
    finally:
        json.loads(bridge.stopMcpServer())
        master.close()


def test_the_status_payload_names_every_way_in(running_server):
    bridge, data = running_server
    port = data['port']
    assert data['sse_url'] == f'http://127.0.0.1:{port}/sse' == data['url']
    assert data['http_url'] == f'http://127.0.0.1:{port}/mcp'
    assert data['stdio_command'][0] == sys.executable
    assert '--mcp-server' in data['stdio_command']
    assert data['stdio_cwd']
    status = json.loads(bridge.getMcpServerStatus())['data']
    assert status['running'] is True
    for key in ('url', 'sse_url', 'http_url', 'stdio_command', 'stdio_cwd'):
        assert status[key] == data[key], key


def test_both_transports_serve_the_same_tools(running_server):
    _, data = running_server
    via_sse = asyncio.run(_tool_names_sse(data['sse_url']))
    via_http = asyncio.run(_tool_names_http(data['http_url']))
    assert via_sse == via_http
    assert len(via_sse) >= 45, via_sse
    assert 'list_entries' in via_sse and 'get_analytics_overview' in via_sse
    assert 'get_assessment_answers' in via_sse and 'list_error_types' in via_sse


def test_the_server_can_be_stopped_and_started_again_in_one_process(tmp_path):
    """FastMCP's Streamable HTTP session manager runs once per instance, so a
    second start in one process failed with "can only be called once per
    instance" while the bridge reused a module singleton; each start now
    builds its own instance (#984 Wave 0). Save, Reset and a port change all
    restart the server, so this is the common path, not a corner."""
    master = MasterDatabase(data_dir=tmp_path / "data", error_logger=None)
    bridge = DatabaseBridge(master_db=master, user_db=None)
    try:
        for attempt in range(2):
            port = _free_port()
            started = json.loads(bridge.startMcpServer(json.dumps({'port': port})))
            assert started['success'], (attempt, started)
            assert asyncio.run(_tool_names_http(started['data']['http_url']))
            assert json.loads(bridge.stopMcpServer())['data']['running'] is False
    finally:
        json.loads(bridge.stopMcpServer())
        master.close()


def test_the_streamable_http_app_alone_does_not_serve_sse():
    """Control: the SSE route is only there because the server adds it.
    Without the route merge, the pass above would be impossible, so this
    pins that the merge is doing the work rather than FastMCP's default."""
    from mcp_server import build_server
    from mcp_tools.context import stdio_context
    app = build_server(stdio_context(Path('.'))).streamable_http_app()
    paths = {getattr(r, 'path', None) for r in app.router.routes}
    assert '/sse' not in paths and '/mcp' in paths, paths
