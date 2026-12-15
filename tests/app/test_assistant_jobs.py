"""AssistantJobs' boundaries (#984 Wave 6, T6.3).

The jobs thread may reach the database only through the MCP session, so
the jobs module -- and everything it imports from ``app.assistant`` --
imports neither Qt nor ``database`` (nor ``sqlite3``, nor the server, which
imports ``database``). Read statically, as the deleted ``test_relation_extraction_jobs``
did for its worker (#1007 Wave 3).
"""
from __future__ import annotations

import ast
import subprocess
import sys
import textwrap
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

from app.assistant.jobs import AssistantJobs, CANCELLED_MESSAGE

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[2]
PKG = REPO / "src" / "app" / "assistant"
FORBIDDEN = ("PyQt6", "database", "sqlite3", "mcp_server", "mcp_tools")


def _imports(path: Path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name, 0
        elif isinstance(node, ast.ImportFrom):
            yield node.module or "", node.level


def _closure(start: Path):
    """Every module ``start`` reaches through relative imports inside
    app.assistant, with every absolute import each of them makes."""
    seen, todo, absolute = set(), [start], {}
    while todo:
        path = todo.pop()
        if path in seen:
            continue
        seen.add(path)
        for name, level in _imports(path):
            if level == 0:
                absolute.setdefault(name, path)
                continue
            base = path.parent
            for _ in range(level - 1):
                base = base.parent
            target = base.joinpath(*name.split(".")) if name else base
            for candidate in (target.with_suffix(".py"), target / "__init__.py"):
                if candidate.exists():
                    todo.append(candidate)
    return seen, absolute


def test_the_jobs_module_imports_neither_qt_nor_database():
    modules, absolute = _closure(PKG / "jobs.py")
    assert PKG / "loop.py" in modules and PKG / "providers" / "base.py" in modules
    bad = {name: str(where.relative_to(REPO)) for name, where in absolute.items()
           if name.split(".")[0] in FORBIDDEN}
    assert not bad, bad


def test_the_qt_half_lives_elsewhere():
    """Control: the Qt adapter does import Qt, so the sweep above is reading
    real imports, and the client (which builds the server) is not reached
    from jobs."""
    adapter = dict(_imports(REPO / "src/app/bridge_domains/assistant_panel.py"))
    assert any(n.startswith("PyQt6") for n in adapter)
    modules, _ = _closure(PKG / "jobs.py")
    assert PKG / "client.py" not in modules


# -- the thread, with a stand-in session and provider (no server needed) -----

class _Hang:
    kind, model = "local", "x"

    def stream(self, messages, tools, cancel, *, system=None):
        async def gen():
            import asyncio
            await asyncio.sleep(3600)
            yield None
        return gen()


class _Session:
    async def list_tools(self):
        return type("R", (), {"tools": []})()

    async def call_tool(self, name, arguments):  # pragma: no cover
        raise AssertionError("no tool should be called")


@asynccontextmanager
async def _open(_conversation):
    yield _Session()


def test_a_cancel_reports_cancelled_even_while_waiting_for_a_first_chunk():
    events = []
    jobs = AssistantJobs(_open, events.append)
    try:
        assert jobs.send("hi", _Hang())["ok"]
        assert jobs.send("again", _Hang())["code"] == "busy"
        assert jobs.cancel() is True
        assert jobs.wait(5)
        end = [e for e in events if e["kind"] == "turn_end"][-1]
        assert end["state"] == "cancelled" and end["message"] == CANCELLED_MESSAGE
        assert not jobs.busy
        assert jobs.cancel() is False
    finally:
        jobs.shutdown()


def test_shutdown_refuses_new_turns_and_the_thread_is_a_daemon():
    jobs = AssistantJobs(_open, lambda e: None)
    jobs.send("hi", _Hang())
    thread = jobs._thread
    jobs.shutdown(timeout=1)
    assert thread.daemon
    assert jobs.send("more", _Hang())["code"] == "closed"


def test_a_hung_provider_cannot_hold_the_quit():
    """A daemon thread: the process exits with a turn still waiting."""
    script = textwrap.dedent(f"""
        import sys
        sys.path.insert(0, {str(REPO / 'src')!r}); sys.path.insert(0, {str(REPO)!r})
        from tests.app.test_assistant_jobs import _Hang, _open
        from app.assistant.jobs import AssistantJobs
        jobs = AssistantJobs(_open, lambda e: None)
        jobs.send("hi", _Hang())
        print("sent", flush=True)
    """)
    done = subprocess.run([sys.executable, "-c", script], capture_output=True,
                          text=True, timeout=30, cwd=str(REPO))
    assert done.returncode == 0, done.stderr
    assert "sent" in done.stdout


def test_the_relay_delivers_on_the_gui_thread_in_order():
    """The jobs thread emits; the page's signal fires on the GUI thread,
    queued, in order. Real Qt, in a child process (no QApplication may be
    made in the test process)."""
    child = REPO / "tests" / "app" / "_assistant_relay_child.py"
    done = subprocess.run([sys.executable, str(child)], capture_output=True,
                          text=True, timeout=60, cwd=str(REPO),
                          env={**__import__("os").environ, "QT_QPA_PLATFORM": "offscreen"})
    assert done.returncode == 0, done.stdout + done.stderr
    assert "RELAY OK" in done.stdout, done.stdout + done.stderr


# -- run_turn and a stop, without the thread ---------------------------------

class _OneReply:
    """A provider whose one reply is ``events``; ``then`` runs after them."""
    kind, model = "local", "x"

    def __init__(self, events, then=None):
        self.events, self.then = list(events), then

    def stream(self, messages, tools, cancel, *, system=None):
        async def gen():
            for event in self.events:
                yield event
            if self.then is not None:
                self.then(cancel)
        return gen()


def _turn(provider, call_tool, conversation, events, cancel):
    from app.assistant.loop import run_turn
    return run_turn(provider=provider, call_tool=call_tool,
                    conversation=conversation, tools=[], cancel=cancel,
                    emit=events.append)


def test_a_stop_that_lands_as_the_stream_ends_still_reports_cancelled():
    """The token is set from the GUI thread and the task cancel is only
    queued, so a text-only reply can end with no await between the stream's
    end and the return. run_turn must read the token there."""
    import asyncio
    from app.assistant.conversation import Conversation
    from app.assistant.loop import TurnOutcome
    from app.assistant.providers.base import CancelToken, TextDelta
    conversation, events, cancel = Conversation(), [], CancelToken()
    conversation.add_user("hi")
    provider = _OneReply([TextDelta("partial ")], then=lambda c: c.set())
    outcome = asyncio.run(_turn(provider, None, conversation, events, cancel))
    assert outcome.state == TurnOutcome.CANCELLED
    assert conversation.transcript()[-1] == {"role": "assistant", "text": "partial "}


def test_a_stop_during_a_tool_call_keeps_the_answer_the_server_gave():
    """The server may finish a call after the student presses Stop (a sync
    tool runs to the end). The turn waits a moment for it, records its real
    result and shows the proposal, instead of telling the model it never
    ran -- which would invite it to file the same change again."""
    import asyncio
    from app.assistant.conversation import Conversation
    from app.assistant.loop import CANCELLED_RESULT
    from app.assistant.providers.base import CancelToken, Done, ToolCall

    reply = '{"status": "pending", "proposal_id": 7, "batch_id": 3}'

    async def slow_tool(name, arguments):
        await asyncio.sleep(0.3)
        text = type("T", (), {"text": reply})()
        return type("R", (), {"content": [text], "isError": False})()

    async def main():
        conversation, events, cancel = Conversation(), [], CancelToken()
        conversation.add_user("note it")
        provider = _OneReply([ToolCall("c1", "propose_note", {}), Done("tool_use")])
        task = asyncio.ensure_future(_turn(provider, slow_tool, conversation,
                                           events, cancel))
        await asyncio.sleep(0.1)
        cancel.set()
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        else:  # pragma: no cover
            raise AssertionError("the turn should end cancelled")
        return conversation, events

    conversation, events = asyncio.run(main())
    results = [m for m in conversation.wire() if m["role"] == "tool"]
    assert [m["content"] for m in results] == [reply]
    finished = [e for e in events if e["kind"] == "tool_finished"]
    assert finished and finished[0]["proposal_id"] == 7


def test_a_tool_call_that_never_answers_is_not_said_never_to_have_run(monkeypatch):
    import asyncio
    from app.assistant import loop
    from app.assistant.conversation import Conversation
    from app.assistant.providers.base import CancelToken, Done, ToolCall
    monkeypatch.setattr(loop, "TOOL_SETTLE_SECONDS", 0.2)

    async def hung_tool(name, arguments):
        await asyncio.sleep(3600)

    async def main():
        conversation, events, cancel = Conversation(), [], CancelToken()
        conversation.add_user("note it")
        provider = _OneReply([ToolCall("c1", "propose_note", {}),
                              ToolCall("c2", "propose_note", {}), Done("tool_use")])
        task = asyncio.ensure_future(_turn(provider, hung_tool, conversation,
                                           events, cancel))
        await asyncio.sleep(0.1)
        cancel.set()
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        return conversation

    conversation = asyncio.run(main())
    results = {m["tool_call_id"]: m["content"] for m in conversation.wire()
               if m["role"] == "tool"}
    assert results == {"c1": loop.STOPPED_WHILE_RUNNING_RESULT,
                       "c2": loop.CANCELLED_RESULT}


# -- clearing a conversation --------------------------------------------------

def test_after_a_clear_the_new_conversation_is_not_busy_and_old_events_are_marked():
    """A clear while a turn hangs: the student's next message is accepted
    (the old turn belongs to a conversation they can no longer see), and
    ``cleared`` names the last job so the page drops the old turn's late
    ``turn_end``."""
    events = []
    jobs = AssistantJobs(_open, events.append)
    try:
        first = jobs.send("hi", _Hang())
        assert first["ok"]
        jobs.clear()
        cleared = [e for e in events if e["kind"] == "cleared"][-1]
        assert cleared["after_job"] == first["job_id"]
        second = jobs.send("hello again", _Hang())
        assert second["ok"], second
        assert second["job_id"] > cleared["after_job"]
        assert jobs.cancel() is True
        assert jobs.wait(5)
    finally:
        jobs.shutdown()


def test_no_session_is_opened_for_a_cleared_conversation_and_a_replaced_one_is_closed():
    import asyncio
    from app.assistant.conversation import Conversation
    from app.assistant.providers.base import CancelToken
    opened, closed = [], []

    @asynccontextmanager
    async def counting(conversation):
        opened.append(conversation)
        try:
            yield _Session()
        finally:
            closed.append(conversation)

    async def refused(jobs, conversation, cancel):
        try:
            await jobs._session_for(conversation, cancel)
        except asyncio.CancelledError:
            return True
        return False

    async def main():
        jobs = AssistantJobs(counting, lambda e: None)
        first = jobs.conversation
        await jobs._session_for(first, CancelToken())
        assert opened == [first]
        # A new conversation's session replaces the first one's holder, and
        # the first one's server is closed rather than left running.
        jobs._conversation = second = Conversation()
        await jobs._session_for(second, CancelToken())
        await asyncio.sleep(0.05)
        assert opened == [first, second] and closed == [first]
        # A clear lands before a turn of the old conversation takes its first
        # step: it must not open a server for a conversation that is gone.
        jobs._conversation = Conversation()
        assert await refused(jobs, second, CancelToken())
        # Nor for a turn already stopped.
        stopped = CancelToken()
        stopped.set()
        assert await refused(jobs, jobs.conversation, stopped)
        assert opened == [first, second]
        jobs._close_session(jobs._session)
        await asyncio.sleep(0.05)

    asyncio.run(main())
