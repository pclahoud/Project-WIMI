"""A scripted stand-in for Codex's app-server (#1193 Wave 4).

The rule of this wave: no test contacts OpenAI or runs a signed-in
``codex``. :class:`ScriptedAppServer` is an
:class:`~app.assistant.engines.chatgpt_plan.AppServerAdapter` whose channel
plays a script instead of starting a program, and behaves like the measured
app-server where WIMI depends on it (Wave 0 items 4 and 10):

* it speaks the app-server's JSON-RPC (``initialize``, ``thread/start``,
  ``thread/resume``, ``turn/start``, ``turn/interrupt``) and sends its
  notifications (``item/started``, ``item/agentMessage/delta``,
  ``item/completed``, ``account/rateLimits/updated``, ``error``,
  ``turn/completed``);
* it calls tools on **WIMI's real endpoint**, over Streamable HTTP, at the
  URL and with the bearer the command line and environment name
  (``mcp_servers.wimi.url``, ``…bearer_token_env_var``), one MCP session per
  app-server, as Codex holds one per server;
* ``turn/interrupt`` ends the turn ``interrupted``, and a tool already
  running is not cancelled (it is WIMI's, in WIMI's thread);
* a thread is kept on disk in ``CODEX_HOME/sessions/…`` unless ephemeral,
  and ``thread/resume`` of one that is not there is refused;
* an input over 1,048,576 characters is refused before anything is sent.

It also runs as a program (``python -m app.assistant.engines.codex_scripted
SCRIPT.json``), so one test drives the real process adapter end to end.

A script is a list of turns, one per ``turn/start``; a turn is a list of
replies, each a dict:

``text``        the reply's text, streamed in two deltas then completed;
``tools``       ``[[name, arguments], ...]``, called one after another;
``rate_limit``  an ``account/rateLimits/updated`` snapshot;
``error``       the turn fails with this ``TurnError`` (``message``,
                ``codexErrorInfo``);
``start_error`` ``turn/start`` itself is answered with this JSON-RPC error;
``own_tool``    an item of Codex's own (``commandExecution``…) starts;
``approval``    Codex asks WIMI to approve a command (the answer is recorded);
``hold``        wait after the text until the turn is interrupted.

No Qt and no database. Never reads a token: the bearer it sends is the one
WIMI handed it.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from .chatgpt_plan import INPUT_LIMIT_CHARS, SERVER_NAME, AppServerAdapter

__all__ = ["ScriptedAppServer", "main"]


def _override(argv: List[str], key: str) -> Optional[str]:
    """A ``-c key=value`` from the command line, its TOML string unquoted."""
    for i, arg in enumerate(argv[:-1]):
        if arg in ("-c", "--config") and argv[i + 1].startswith(key + "="):
            value = argv[i + 1][len(key) + 1:]
            try:
                return json.loads(value)
            except ValueError:
                return value
    return None


class _McpLink:
    """One MCP session on WIMI's endpoint, held by its own task."""

    def __init__(self, url: str, token: str):
        self.url, self.token = url, token
        self._calls: asyncio.Queue = asyncio.Queue()
        self._task: Optional[asyncio.Task] = None

    async def call(self, name: str, arguments: Dict[str, Any]):
        if self._task is None:
            self._task = asyncio.ensure_future(self._hold())
        future = asyncio.get_running_loop().create_future()
        await self._calls.put((name, arguments, future))
        return await future

    async def _hold(self) -> None:
        import httpx  # noqa: PLC0415
        from mcp import ClientSession  # noqa: PLC0415
        from mcp.client.streamable_http import streamable_http_client  # noqa: PLC0415
        try:
            # No read limit: a removal waits for the student with none (as
            # Codex is told, ``tool_timeout_sec``).
            async with httpx.AsyncClient(
                    headers={"Authorization": f"Bearer {self.token}"},
                    timeout=httpx.Timeout(30.0, read=None)) as http, \
                    streamable_http_client(self.url, http_client=http) as (r, w, _):
                async with ClientSession(r, w) as session:
                    await session.initialize()
                    while True:
                        item = await self._calls.get()
                        if item is None:
                            return
                        name, arguments, future = item
                        try:
                            result = await session.call_tool(name, arguments)
                            if not future.done():
                                future.set_result(result)
                        except Exception as exc:  # noqa: BLE001
                            if not future.done():
                                future.set_exception(exc)
        except BaseException as exc:  # noqa: BLE001
            while not self._calls.empty():
                item = self._calls.get_nowait()
                if item is not None and not item[2].done():
                    item[2].set_exception(exc if isinstance(exc, Exception)
                                          else RuntimeError("closed"))

    async def close(self) -> None:
        task = self._task
        if task is not None and not task.done():
            await self._calls.put(None)
            try:
                await asyncio.wait_for(task, 5)
            except BaseException:  # noqa: BLE001
                task.cancel()


class _Channel:
    """One scripted app-server: what WIMI sends is handled at once, what it
    answers goes to a queue :meth:`recv` reads."""

    def __init__(self, owner: "ScriptedAppServer", argv: List[str], env: Dict[str, str],
                 cwd: str):
        self.owner = owner
        self.argv, self.env, self.cwd = list(argv), dict(env), cwd
        self.out: asyncio.Queue = asyncio.Queue()
        self.closed = False
        self.home = Path(env.get("CODEX_HOME") or cwd)
        url = _override(argv, f"mcp_servers.{SERVER_NAME}.url")
        bearer_env = _override(argv, f"mcp_servers.{SERVER_NAME}.bearer_token_env_var")
        token = env.get(str(bearer_env or ""), "")
        self.link = _McpLink(url, token) if url else None
        self.threads: Dict[str, Dict[str, Any]] = {}
        self.interrupted = asyncio.Event()
        self.play: Optional[asyncio.Task] = None
        self._ids = 0
        self._answers: Dict[Any, asyncio.Future] = {}

    # -- the channel WIMI talks to ------------------------------------------------

    async def send(self, msg: Dict[str, Any]) -> None:
        if self.closed:
            raise ConnectionError("closed")
        if "method" not in msg:  # WIMI's answer to a request of ours
            future = self._answers.pop(msg.get("id"), None)
            if future is not None and not future.done():
                future.set_result(msg)
            return
        method, params = msg["method"], msg.get("params") or {}
        self.owner.requests.append((method, params))
        if "id" not in msg:
            return  # a notification (initialized)
        try:
            result = await self._answer(method, params)
        except _Refused as exc:
            await self.out.put({"id": msg["id"], "error": exc.error})
            return
        await self.out.put({"id": msg["id"], "result": result})

    async def recv(self) -> Optional[Dict[str, Any]]:
        msg = await self.out.get()
        return msg

    async def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        self.interrupted.set()
        if self.play is not None and not self.play.done():
            self.play.cancel()
        if self.link is not None:
            await self.link.close()
        await self.out.put(None)

    # -- requests ---------------------------------------------------------------

    async def _answer(self, method: str, params: Dict[str, Any]) -> Dict[str, Any]:
        if method == "initialize":
            return {"userAgent": "scripted-codex/0.174.0"}
        if method == "thread/start":
            thread = str(uuid.uuid4())
            self.threads[thread] = params
            if not params.get("ephemeral"):
                self._keep(thread)
            return {"thread": {"id": thread}, "model": params.get("model") or "gpt-6-luna"}
        if method == "thread/resume":
            thread = str(params.get("threadId") or "")
            if not list(self.home.glob(f"sessions/**/*{thread}.jsonl")):
                raise _Refused({"code": -32600, "message": f"no rollout found for {thread}"})
            self.threads[thread] = params
            self.owner.resumed.append(thread)
            return {"thread": {"id": thread}, "model": params.get("model") or "gpt-6-luna"}
        if method == "turn/start":
            text = "".join(str(i.get("text") or "") for i in params.get("input") or [])
            if len(text) > INPUT_LIMIT_CHARS:
                raise _Refused({"code": -32602, "message": (
                    f"Input exceeds the maximum length of {INPUT_LIMIT_CHARS} characters"),
                    "data": {"input_error_code": "input_too_large",
                             "max_chars": INPUT_LIMIT_CHARS}})
            self.owner.turns.append({"prompt": text, **{k: v for k, v in params.items()
                                                       if k != "input"}})
            # Codex 0.174 reads a global instructions file from its home at
            # each request boundary (#1222): record what this turn would read.
            self.owner.instructions.append(self._global_instructions())
            replies = self.owner.script.pop(0) if self.owner.script else [{"text": "OK."}]
            if replies and replies[0].get("start_error"):
                raise _Refused(replies[0]["start_error"])
            turn = str(uuid.uuid4())
            self.interrupted = asyncio.Event()
            self.play = asyncio.ensure_future(self._play(str(params.get("threadId")), turn,
                                                         replies))
            return {"turn": {"id": turn, "status": "inProgress", "items": []}}
        if method == "turn/interrupt":
            self.owner.interrupts += 1
            self.interrupted.set()
            return {}
        raise _Refused({"code": -32601, "message": f"unknown method {method}"})

    def _global_instructions(self) -> Optional[str]:
        """What Codex 0.174 would take from ``CODEX_HOME`` as standing
        instructions, joined, or None when nothing would: the first non-empty
        regular file of ``AGENTS.override.md`` then ``AGENTS.md``
        (``codex-rs/codex-home/src/instructions/mod.rs``, #1222), a
        ``config.toml`` (its ``instructions``, ``developer_instructions`` and
        ``model_instructions_file``, and everything else in it, #1224), and
        every skill under ``skills/`` (``ext/skills/src/host_roots.rs``,
        #1224)."""
        found: List[str] = []
        for name in ("AGENTS.override.md", "AGENTS.md"):
            path = self.home / name
            if path.is_file():
                text = path.read_text(encoding="utf-8", errors="replace").strip()
                if text:
                    found.append(text)
                    break
        config = self.home / "config.toml"
        if config.is_file():
            text = config.read_text(encoding="utf-8", errors="replace").strip()
            if text:
                found.append(f"config.toml: {text}")
        skills = self.home / "skills"
        if skills.is_dir():
            for skill in sorted(skills.rglob("SKILL.md")):
                text = skill.read_text(encoding="utf-8", errors="replace").strip()
                found.append(f"skill {skill.relative_to(skills).as_posix()}: {text}")
        return "\n\n".join(found) or None

    def _keep(self, thread: str) -> None:
        folder = self.home / "sessions" / "2026" / "12" / "11"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"rollout-2026-12-11T00-00-00-{thread}.jsonl").write_text("{}\n")

    # -- a turn ------------------------------------------------------------------

    async def _note(self, method: str, params: Dict[str, Any]) -> None:
        await self.out.put({"method": method, "params": params})

    async def _settle(self) -> None:
        """Let WIMI read what was sent and answer it (an interrupt) before
        the next step, as a real program's next step comes later."""
        for _ in range(200):
            if self.out.empty():
                break
            await asyncio.sleep(0.005)
        for _ in range(10):
            await asyncio.sleep(0)

    async def _play(self, thread: str, turn: str, replies: List[Dict[str, Any]]) -> None:
        base = {"threadId": thread, "turnId": turn}
        status, error = "completed", None
        await self._note("turn/started", {**base, "turn": {"id": turn, "status": "inProgress",
                                                         "items": []}})
        try:
            for reply in replies:
                if self.interrupted.is_set():
                    break
                if reply.get("rate_limit") is not None:
                    await self._note("account/rateLimits/updated",
                                     {"rateLimits": reply["rate_limit"]})
                text = reply.get("text")
                if text:
                    item = str(uuid.uuid4())
                    await self._note("item/started", {**base, "startedAtMs": 0, "item": {
                        "type": "agentMessage", "id": item, "text": ""}})
                    half = len(text) // 2
                    for part in (text[:half], text[half:]):
                        if part:
                            await self._note("item/agentMessage/delta",
                                             {**base, "itemId": item, "delta": part})
                    await self._note("item/completed", {**base, "completedAtMs": 0, "item": {
                        "type": "agentMessage", "id": item, "text": text}})
                if reply.get("own_tool"):
                    await self._note("item/started", {**base, "startedAtMs": 0, "item": {
                        "type": reply["own_tool"], "id": str(uuid.uuid4())}})
                    await self.interrupted.wait()
                    break
                if reply.get("approval"):
                    self.owner.approvals.append(await self._ask(
                        "item/commandExecution/requestApproval",
                        {**base, "itemId": str(uuid.uuid4()), "command": "whoami"}))
                for name, arguments in reply.get("tools") or []:
                    if self.interrupted.is_set():
                        break
                    await self._tool(base, name, arguments)
                    await self._settle()
                if reply.get("hold"):
                    await self.interrupted.wait()
                if reply.get("error"):
                    status, error = "failed", dict(reply["error"])
                    await self._note("error", {**base, "error": error, "willRetry": False})
                    break
        except asyncio.CancelledError:
            return
        if self.interrupted.is_set() and status == "completed":
            status = "interrupted"
        turn_obj: Dict[str, Any] = {"id": turn, "status": status, "items": []}
        if error:
            turn_obj["error"] = error
        await self._note("turn/completed", {"threadId": thread, "turn": turn_obj})

    async def _ask(self, method: str, params: Dict[str, Any]) -> Dict[str, Any]:
        self._ids += 1
        rid = f"srv-{self._ids}"
        future = asyncio.get_running_loop().create_future()
        self._answers[rid] = future
        await self.out.put({"id": rid, "method": method, "params": params})
        return await asyncio.wait_for(future, 10)

    async def _tool(self, base: Dict[str, Any], name: str, arguments: Dict[str, Any]) -> None:
        item = str(uuid.uuid4())
        started = {"type": "mcpToolCall", "id": item, "server": SERVER_NAME, "tool": name,
                   "arguments": arguments, "status": "inProgress"}
        await self._note("item/started", {**base, "startedAtMs": 0, "item": started})
        if self.link is None:
            result, failed = {"content": [{"type": "text", "text": "no server"}]}, True
        else:
            call = asyncio.ensure_future(self.link.call(name, arguments))
            stop = asyncio.ensure_future(self.interrupted.wait())
            done, _pending = await asyncio.wait({call, stop},
                                                return_when=asyncio.FIRST_COMPLETED)
            if call not in done:
                stop.cancel()
                return  # abandoned: the tool runs on in WIMI's thread
            stop.cancel()
            try:
                answer = call.result()
                content = [{"type": "text", "text": getattr(c, "text", "")}
                           for c in answer.content or []]
                result, failed = {"content": content}, bool(answer.isError)
            except Exception as exc:  # noqa: BLE001
                result, failed = None, True
                content = [{"type": "text", "text": f"tool call failed: {type(exc).__name__}: {exc}"}]
                result = {"content": content}
        text = "\n".join(c.get("text", "") for c in result["content"])
        self.owner.tool_calls.append((name, arguments, text, failed))
        done_item = {**started, "status": "failed" if failed else "completed", "result": result}
        await self._note("item/completed", {**base, "completedAtMs": 0, "item": done_item})


class _Refused(Exception):
    def __init__(self, error: Dict[str, Any]):
        super().__init__(error.get("message"))
        self.error = error


class ScriptedAppServer(AppServerAdapter):
    """Plays ``script`` (see the module's docstring) for every app-server
    WIMI starts. Records what WIMI sent: :attr:`started` (``argv``, ``env``,
    ``cwd``), :attr:`requests`, :attr:`turns`, :attr:`tool_calls`."""

    def __init__(self, script: Optional[List[List[Dict[str, Any]]]] = None):
        super().__init__(self._open)
        self.script = list(script or [])
        self.started: List[Dict[str, Any]] = []
        self.requests: List[Any] = []
        self.turns: List[Dict[str, Any]] = []
        self.tool_calls: List[Any] = []
        self.channels: List[_Channel] = []
        self.resumed: List[str] = []
        self.approvals: List[Dict[str, Any]] = []
        #: Per turn, what Codex would have read from its home as standing
        #: instructions (#1222, #1224; see ``_Channel._global_instructions``).
        self.instructions: List[Optional[str]] = []
        self.interrupts = 0

    async def _open(self, argv, env, cwd):
        self.started.append({"argv": list(argv), "env": dict(env), "cwd": cwd})
        channel = _Channel(self, argv, env, cwd)
        self.channels.append(channel)
        return channel


# -- as a program ---------------------------------------------------------------------

async def _serve(script_path: str, argv: List[str]) -> None:
    script = json.loads(Path(script_path).read_text(encoding="utf-8"))
    owner = ScriptedAppServer(script)
    channel = await owner.start(argv, dict(os.environ), os.getcwd())
    loop = asyncio.get_running_loop()
    reader = asyncio.StreamReader(limit=64 * 1024 * 1024)
    await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), sys.stdin)

    async def pump_out():
        while True:
            msg = await channel.recv()
            if msg is None:
                return
            sys.stdout.write(json.dumps(msg) + "\n")
            sys.stdout.flush()

    out = asyncio.ensure_future(pump_out())
    while True:
        line = await reader.readline()
        if not line:
            break
        try:
            await channel.send(json.loads(line))
        except ValueError:
            continue
    await channel.close()
    await out


def main(args: Optional[List[str]] = None) -> int:
    args = list(sys.argv[1:] if args is None else args)
    if not args:
        print("usage: codex_scripted SCRIPT.json [codex arguments]", file=sys.stderr)
        return 2
    asyncio.run(_serve(args[0], args[1:]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
