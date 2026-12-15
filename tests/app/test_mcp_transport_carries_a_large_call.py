"""#1153 Wave 0's transport measurement: a 7 MB tool call arrives whole.

The plan (``docs/planning/ASSISTANT_IMAGES_PLAN.md``, *What exists today*)
read the SDK and found no request-size limit: ``sse.py`` and
``streamable_http.py`` read ``await request.body()`` with no cap, stdio reads
whole lines, and uvicorn's ``h11_max_incomplete_event_size`` covers headers
only. That decides that ``add_image_to_entry`` (Wave 3) needs no chunked
upload, only :data:`app.image_intake.CLIENT_MAX_BASE64_CHARS`. This file is
the measurement, on WIMI's own servers rather than the SDK's defaults:

* **in-app** -- started through the bridge slot, so WIMI's uvicorn config and
  route merge are what carry it, over Streamable HTTP and over SSE;
* **stdio** -- WIMI's ``build_server`` on a stdio context, in a child process
  launched the way a client launches one.

Each server gets one extra tool, ``wave0_measure``, that answers the length
and digest of the string it received. ``add_image_to_entry`` does not exist
yet (Wave 3), so the probe stands in for its ``data_base64`` argument.

The payload is 7 MiB of base64 (7,340,032 characters), above the 7,000,000
characters Wave 3 will accept, so a pass covers every call that tool can be
given with headroom.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import socket
import sys
import textwrap
from pathlib import Path

import pytest

from app.bridge import DatabaseBridge
from app.image_intake import CLIENT_MAX_BASE64_CHARS
from database import UserDatabase
from database.master_db import MasterDatabase

from tests.app._mcp_seed import seed_profile

REPO = Path(__file__).resolve().parents[2]

pytestmark = pytest.mark.unit

PAYLOAD_CHARS = 7 * 1024 * 1024


def _payload() -> str:
    raw = os.urandom(PAYLOAD_CHARS * 3 // 4)
    text = base64.b64encode(raw).decode('ascii')
    assert len(text) == PAYLOAD_CHARS
    return text


def _add_probe(mcp) -> None:
    @mcp.tool()
    def wave0_measure(data_base64: str) -> dict:
        """Test only (#1153 Wave 0): the size and digest of what arrived."""
        return {'chars': len(data_base64),
                'sha256': hashlib.sha256(data_base64.encode('ascii')).hexdigest()}


async def _measure(session, payload):
    await session.initialize()
    reply = await session.call_tool('wave0_measure', {'data_base64': payload})
    assert not reply.isError, reply
    return json.loads(reply.content[0].text)


async def _via_http(url, payload):
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client
    async with streamablehttp_client(url) as (read, write, _):
        async with ClientSession(read, write) as session:
            return await _measure(session, payload)


async def _via_sse(url, payload):
    from mcp import ClientSession
    from mcp.client.sse import sse_client
    async with sse_client(url, sse_read_timeout=120) as (read, write):
        async with ClientSession(read, write) as session:
            return await _measure(session, payload)


async def _via_stdio(command, cwd, payload):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    params = StdioServerParameters(command=command[0], args=command[1:], cwd=cwd)
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            return await _measure(session, payload)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


def _expected(payload):
    return {'chars': PAYLOAD_CHARS,
            'sha256': hashlib.sha256(payload.encode('ascii')).hexdigest()}


def test_the_payload_is_above_what_wave_3_will_accept():
    assert PAYLOAD_CHARS > CLIENT_MAX_BASE64_CHARS


def test_the_in_app_server_carries_a_7_mb_call_whole(tmp_path):
    data = tmp_path / 'data'
    master = MasterDatabase(data_dir=data, error_logger=None)
    profile = seed_profile(master, 'ivy', entries=1)
    user_db = UserDatabase(profile.db_path, profile.user_id, 'ivy',
                           device_id=master.get_device_id())
    bridge = DatabaseBridge(master_db=master, user_db=user_db)
    build = bridge._build_in_app_mcp_server

    def build_with_probe():
        mcp = build()
        _add_probe(mcp)
        return mcp
    bridge._build_in_app_mcp_server = build_with_probe

    started = json.loads(bridge.startMcpServer(json.dumps({'port': _free_port()})))
    assert started['success'], started
    payload = _payload()
    try:
        via_http = asyncio.run(_via_http(started['data']['http_url'], payload))
        via_sse = asyncio.run(_via_sse(started['data']['sse_url'], payload))
    finally:
        json.loads(bridge.stopMcpServer())
        user_db.close()
        master.close()
    assert via_http == _expected(payload)
    assert via_sse == _expected(payload)


def test_stdio_carries_a_7_mb_call_whole(tmp_path):
    data = tmp_path / 'data'
    master = MasterDatabase(data_dir=data, error_logger=None)
    seed_profile(master, 'ivy', entries=1)
    master.close()
    launcher = tmp_path / 'launch_probe_server.py'
    launcher.write_text(textwrap.dedent(f'''
        import hashlib, sys
        from pathlib import Path
        sys.path.insert(0, {str(REPO / 'src')!r})
        from console_encoding import configure_stdio
        configure_stdio()
        from mcp_server import build_server
        from mcp_tools.context import stdio_context
        mcp = build_server(stdio_context(Path({str(data)!r})))

        @mcp.tool()
        def wave0_measure(data_base64: str) -> dict:
            return {{'chars': len(data_base64),
                     'sha256': hashlib.sha256(data_base64.encode('ascii')).hexdigest()}}

        mcp.run(transport='stdio')
    '''))
    payload = _payload()
    got = asyncio.run(_via_stdio([sys.executable, str(launcher)], str(REPO),
                                 payload))
    assert got == _expected(payload)
