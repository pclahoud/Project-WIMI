"""The student's own ChatGPT plan, as an engine (#1193 Wave 4).

The plan (``docs/planning/ASSISTANT_SUBSCRIPTION_ENGINES_PLAN.md``, *The
ChatGPT engine (Wave 4)*): Codex runs the turn, driven over **``codex
app-server``** (JSON-RPC on stdio), which Wave 0 found stable at the pinned
0.174 on Windows and macOS and which carries the interrupt, sign-in, model
and rate-limit calls ``exec`` lacks. One app-server process per conversation:
``initialize``, then ``thread/start`` (or ``thread/resume``), then
``turn/start`` per message and ``turn/interrupt`` for Stop.

Codex reaches tools only over a transport of its own, so WIMI serves **the
panel's own server** for the conversation on a panel-scoped endpoint
(:class:`~app.assistant.engines.panel_endpoint.PanelEndpoint`: 127.0.0.1, a
free port, a random path, a random bearer in the child's environment). Every
safeguard behind the tools comes along: a removal asks first and waits, a
risky click asks in the panel, a memory goes through the GUI thread, decision
14 reads this conversation's student messages, a loop run's refusals apply.

Codex cannot be hooked from Python, so the turn policy (#1193 Wave 1) runs
**in the server**: the endpoint's server carries this turn's
:class:`~app.assistant.engines.policy.TurnPolicy`, counting tool calls
(Q9, accepted by the owner). Past the cap a call is refused with the
sentence telling the model to stop, and WIMI interrupts the turn and reports
``step_cap``; once the repetition guard says the turn is stuck, WIMI
interrupts it and reports ``stuck``. Continue starts a new turn on the same
thread with :data:`CONTINUE_PROMPT`, added to nothing.

Locked down (Wave 0 items 4, 9 and 11; macOS item 4): ``CODEX_HOME`` is the
profile's own folder (only the sign-in in it), and what Codex would read
from it as standing instructions, the global instruction files (#1222), a
``config.toml`` and the ``skills`` folder (#1224), is removed before the
program starts and before each turn (:func:`clear_codex_home_instructions`:
no setting turns them off at 0.174); the credential store is passed
with ``-c cli_auth_credentials_store="file"`` on every call; every built-in
tool feature Wave 0 switched off is switched off (:data:`DISABLED_FEATURES`),
and Codex's own web search too (Q4); the instruction files a project would
add are kept out (``project_doc_max_bytes=0``); the thread runs read-only,
never asks for approval, in an empty folder WIMI owns; WIMI's tools are
approved (``default_tools_approval_mode``) with a tool timeout long enough
for a removal that waits for the student. And should Codex still start one
of its own tools, WIMI stops the turn and says so (:data:`OWN_TOOL_MESSAGE`).

WIMI keeps its own :class:`~app.assistant.conversation.Conversation`, built
from the app-server's items: the reply text, each WIMI tool call and its
result. Reopening (Q7, N3), a usage limit (Q6) and the one-shot job for Find
related topics (owner, #1193 comment 16166) work as on the Claude plan.

The app-server is reached only through :class:`AppServerAdapter`, so tests
and the test-mode slot hand a scripted one
(:mod:`app.assistant.engines.codex_scripted`) and nothing here ever starts a
program or contacts OpenAI without a real ``codex``. Its standard error is
never read: Wave 0 found the app-server's messages carry the account's email
and the computer's name.

The sign-in is only ever in the child's environment, and the endpoint's
bearer likewise (``EngineLaunch``'s rule); neither is logged, put in an event
or returned.

No Qt and no database.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from ..actions import describe_call, finished_action, running_action
from ..conversation import Conversation
from ..guard import STUCK_MESSAGE
from ..loop import (
    STEP_CAP_MESSAGE, STOPPED_WHILE_RUNNING_RESULT, TurnOutcome, summarise_tool_result,
)
from ..providers.base import Done, Failure, ToolCall
from .base import USAGE_LIMIT, unwrap_result
from .claude_plan import (
    CARRY_NOTE, CONTINUE_PROMPT, LATEST_PART_NOTE, _RecordingServer, carry_prompt,
    carry_size, engine_prompt,
)
from .panel_endpoint import BEARER_ENV, PanelEndpoint
from .policy import COUNT_TOOL_CALLS, STUCK_RESULT, TurnPolicy

logger = logging.getLogger(__name__)

__all__ = [
    "AppServerAdapter", "CARRY_NOTE", "CODEX_HOME_CONFIG_FILE", "CODEX_HOME_INSTRUCTION_FILES",
    "CODEX_HOME_SKILLS_DIR", "CONTINUE_PROMPT",
    "ChatGptOneShot", "ChatGptPlanEngine", "CodexSession", "DISABLED_FEATURES",
    "INSTRUCTIONS_FILE_MESSAGE", "InstructionsFileError", "KIND", "LATEST_PART_NOTE",
    "PARAGRAPH_BREAK", "RpcError", "SERVER_NAME", "TOOL_TIMEOUT_SEC",
    "TRANSCRIPT_LIMIT_CHARS", "USAGE_LIMIT_MESSAGE", "appserver_argv",
    "clear_codex_home_instructions", "process_adapter", "stop_codex_sessions",
    "thread_on_disk",
]

KIND = "chatgpt_plan"

#: The name WIMI's server has in Codex (``mcp_servers.wimi``).
SERVER_NAME = "wimi"

#: Every built-in tool feature Wave 0 switched off on Windows, with which the
#: model had no shell and no web search (item 4), and which
#: ``tests/app/test_assistant_chatgpt_plan.py`` holds against the pinned
#: program's ``features list``. ``code_mode_host`` is NOT here: Codex 0.174
#: runs MCP calls through it, and with it off every tool fails.
DISABLED_FEATURES = (
    "shell_tool", "unified_exec", "computer_use", "browser_use", "browser_use_external",
    "in_app_browser", "apps", "plugins", "remote_plugin", "image_generation", "view_image",
    "multi_agent", "goals", "sleep_tool", "tool_suggest", "hooks", "in_app_local_automation",
)

#: How long Codex waits for one of WIMI's tools. A removal waits for the
#: student's Accept with no time limit (#1117 decision 6); Wave 0 measured a
#: 600 s wait surviving under 900. A day: longer than any student leaves a
#: question open, and never the engine's reason a removal is lost.
TOOL_TIMEOUT_SEC = 86400

#: Codex refuses one input over 1,048,576 characters before anything is sent
#: (Wave 0 item 10, ``input_too_large``). WIMI's cut of a saved transcript
#: stays well under it, with room for the note and the student's message.
INPUT_LIMIT_CHARS = 1_048_576
TRANSCRIPT_LIMIT_CHARS = 900_000

#: Settings' reasoning levels (#1020) as Codex's ``effort``. "none" sends
#: nothing: Codex has no "off" WIMI has measured.
_EFFORT = {"low": "low", "medium": "medium", "high": "high"}

#: The thread items that are Codex's own tools, not WIMI's. Each is switched
#: off; one that starts anyway ends the turn (:data:`OWN_TOOL_MESSAGE`).
_OWN_TOOL_ITEMS = frozenset({
    "commandExecution", "fileChange", "webSearch", "imageView", "imageGeneration",
    "dynamicToolCall", "collabAgentToolCall", "subAgentActivity", "sleep",
})

SETTINGS = "Settings (Ctrl+, or Cmd+, on a Mac), then WIMI"

#: Between two of Codex's agent messages in one reply (#1223).
PARAGRAPH_BREAK = "\n\n"

USAGE_LIMIT_MESSAGE = (
    "Your ChatGPT plan has reached its usage limit for now, so WIMI stopped. "
    "Anything WIMI already changed stays changed. Send your message again "
    "once the limit resets.")
USAGE_RESETS = " ChatGPT says it resets at {at}."
NOT_SIGNED_IN_MESSAGE = (
    "ChatGPT says this profile is not signed in to your plan any more. In "
    + SETTINGS + ", choose how this profile signs in, then send your message again.")
COMPUTER_SIGNED_OUT_MESSAGE = (
    "ChatGPT says this computer's sign-in for your plan no longer works. In "
    + SETTINGS + ", choose how this profile signs in again, then send your message again.")
MODEL_REFUSED_LINE = "To use another model, choose one in " + SETTINGS + "."
PROMPT_TOO_LONG_MESSAGE = (
    "This conversation is now too long for ChatGPT to read in one go. Press New "
    "to start a new conversation; this one stays in Past conversations.")
ENGINE_FAILED_MESSAGE = (
    "ChatGPT's program could not answer this time{detail}. Anything WIMI already "
    "changed stays changed. Send your message again; if it keeps failing, "
    + SETTINGS + " shows the program and how this profile signs in.")
ENGINE_START_MESSAGE = (
    "WIMI could not start ChatGPT's program, Codex. " + SETTINGS + " shows the "
    "program WIMI uses and offers Download.")
OWN_TOOL_MESSAGE = (
    "ChatGPT's program tried to use one of its own tools, which WIMI keeps "
    "switched off, so WIMI stopped this turn. Anything WIMI already changed "
    "stays changed. Send your message again.")

INSTRUCTIONS_FILE_MESSAGE = (
    "WIMI found instructions or settings for ChatGPT's program in this profile's "
    "own folder and could not remove them, so it did not start ChatGPT: they "
    "would steer WIMI's assistant. Send your message again; if this keeps "
    "happening, choose how this profile signs in again in " + SETTINGS + ".")

#: The tool result recorded for a call Codex started and never answered.
NOT_ANSWERED_RESULT = (
    "The engine ended the turn before this call answered. It may have "
    "finished: check get_proposal_status before making the same change again.")

#: How long a stopped turn waits for the app-server to wind down, how long a
#: request may take, and how long closing the program may take.
WIND_DOWN_SECONDS = 10.0
REQUEST_SECONDS = 60.0
CLOSE_SECONDS = 5.0

#: A line of the app-server's output may carry a whole tool reply or a long
#: transcript; asyncio's default line limit is 64 KiB.
LINE_LIMIT = 64 * 1024 * 1024


class RpcError(Exception):
    """A JSON-RPC error answer. ``code`` and ``data`` as the app-server sent
    them; the message is the app-server's own words, never logged."""

    def __init__(self, code: Any, message: str, data: Any = None):
        super().__init__(message)
        self.code = code
        self.data = data


# -- the app-server, behind one small seam ------------------------------------------

class AppServerAdapter:
    """Starts an app-server and returns a channel: ``await send(obj)``,
    ``await recv()`` (``None`` at the end) and ``await close()``. The real
    one is :func:`process_adapter`; tests and the test-mode slot use
    :class:`~app.assistant.engines.codex_scripted.ScriptedAppServer`."""

    def __init__(self, start: Callable[..., Any]):
        self._start = start

    async def start(self, argv: List[str], env: Dict[str, str], cwd: str):
        return await self._start(argv, env, cwd)


class _ProcessChannel:
    """A real ``codex app-server`` over its stdin and stdout."""

    def __init__(self, proc):
        self.proc = proc

    async def send(self, obj: Dict[str, Any]) -> None:
        stdin = self.proc.stdin
        if stdin is None or stdin.is_closing():
            raise ConnectionError("the app-server is gone")
        stdin.write((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))
        await stdin.drain()

    async def recv(self) -> Optional[Dict[str, Any]]:
        while True:
            line = await self.proc.stdout.readline()
            if not line:
                return None
            try:
                msg = json.loads(line.decode("utf-8", "replace"))
            except ValueError:
                continue  # not a protocol line; never logged (it may name the account)
            if isinstance(msg, dict):
                return msg

    async def close(self) -> None:
        proc = self.proc
        try:
            if proc.stdin is not None and not proc.stdin.is_closing():
                proc.stdin.close()
        except Exception:  # noqa: BLE001
            pass
        if proc.returncode is None:
            try:
                proc.terminate()
                await asyncio.wait_for(proc.wait(), CLOSE_SECONDS)
            except (ProcessLookupError, asyncio.TimeoutError):
                try:
                    proc.kill()
                    await asyncio.wait_for(proc.wait(), CLOSE_SECONDS)
                except (ProcessLookupError, asyncio.TimeoutError):
                    pass


def process_adapter() -> AppServerAdapter:
    """The real program, started as a child of WIMI. Its standard error is
    discarded unread (it names the account and the computer, Wave 0 item 4)."""
    async def start(argv, env, cwd):
        proc = await asyncio.create_subprocess_exec(
            *argv, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, env=env, cwd=cwd, limit=LINE_LIMIT)
        return _ProcessChannel(proc)
    return AppServerAdapter(start)


def _toml(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    return json.dumps(str(value))  # a TOML basic string


def appserver_argv(launch, *, url: Optional[str]) -> List[str]:
    """The command line for one app-server.

    From ``launch`` (Wave 2's ``EngineLaunch``) its ``-c`` overrides, which
    carry the credential store; its ``--ignore-user-config``,
    ``--ignore-rules`` and ``-m`` are ``exec``'s and the app-server refuses
    them (measured at 0.174): the user configuration is the profile's own
    ``CODEX_HOME``, which holds nothing but the sign-in (a ``config.toml``
    there is removed before each start and turn, #1224), and the model goes in
    ``thread/start``. Added here: WIMI's server, every feature in
    :data:`DISABLED_FEATURES` off, no web search and no project instruction
    files."""
    given = list((getattr(launch, "options", None) or {}).get("args") or [])
    overrides: List[str] = []
    i = 0
    while i < len(given):
        if given[i] in ("-c", "--config") and i + 1 < len(given):
            overrides.append(given[i + 1])
            i += 2
            continue
        i += 2 if given[i] in ("-m", "--model") else 1
    store = 'cli_auth_credentials_store="file"'
    if not any(o.split("=", 1)[0].strip() == "cli_auth_credentials_store" for o in overrides):
        overrides.append(store)
    overrides += [
        f"web_search={_toml('disabled')}",
        "project_doc_max_bytes=0",
        "check_for_update_on_startup=false",
    ]
    if url:
        overrides += [
            f"mcp_servers.{SERVER_NAME}.url={_toml(url)}",
            f"mcp_servers.{SERVER_NAME}.bearer_token_env_var={_toml(BEARER_ENV)}",
            f"mcp_servers.{SERVER_NAME}.default_tools_approval_mode={_toml('approve')}",
            f"mcp_servers.{SERVER_NAME}.tool_timeout_sec={TOOL_TIMEOUT_SEC}",
        ]
    argv = [str(launch.program), "app-server"]
    for override in overrides:
        argv += ["-c", override]
    for feature in DISABLED_FEATURES:
        argv += ["--disable", feature]
    return argv


#: The global instruction files Codex reads from ``CODEX_HOME`` (#1222). In
#: openai/codex at ``rust-v0.174.0``,
#: ``codex-rs/codex-home/src/instructions/mod.rs`` loads the first non-empty
#: regular file of ``AGENTS.override.md`` then ``AGENTS.md`` in
#: ``codex_home``; ``app-server/src/message_processor.rs`` always gives
#: every thread that provider (``CodexHomeUserInstructionsProvider::new(
#: config.codex_home)``), and the app-server supplies no instructions of its
#: own in its place. No configuration key turns it off:
#: ``project_doc_max_bytes`` "applies only to project files"
#: (``core/src/agents_md_manager.rs``), and ``--ignore-user-config`` /
#: ``--ignore-rules`` are ``exec``'s. The provider re-reads the folder at
#: every request boundary and a file it finds missing clears what it had, so
#: WIMI removes these files before the program starts AND before each turn.
CODEX_HOME_INSTRUCTION_FILES = ("AGENTS.override.md", "AGENTS.md")

#: The user configuration Codex reads from ``CODEX_HOME`` (#1224):
#: ``config/src/loader/local.rs:122`` (``codex_home.join(CONFIG_TOML_FILE)``),
#: which the app-server cannot be told to skip (it refuses
#: ``--ignore-user-config``). It can set ``instructions``,
#: ``developer_instructions`` and ``model_instructions_file``
#: (``config/src/config_toml.rs``), and Wave 0 item 11 saw its instructions
#: reach the model; it can as well add MCP servers, providers and profiles.
#: WIMI never writes one, and Codex writes one only when a client asks it to
#: (``config/value/write``, ``skills/config/write``, a sandbox or plugin
#: setup, a Bedrock sign-in) or to remember an approval WIMI never gives
#: (``core/src/mcp_tool_call.rs:2628``): nothing WIMI sends. Measured at 0.174
#: with no sign-in: starting the app-server and listing skills writes none.
#: So any ``config.toml`` here came from elsewhere, and goes.
CODEX_HOME_CONFIG_FILE = "config.toml"

#: The skills folder Codex reads from ``CODEX_HOME`` (#1224): the user root
#: ``$CODEX_HOME/skills`` (``ext/skills/src/host_roots.rs``, "deprecated …
#: kept for backward compatibility") and the bundled skills Codex itself
#: unpacks into ``skills/.system`` from its own program on every start
#: (``skills/src/lib.rs:80``, measured). A skill's name and description go
#: into the model's context, and its whole text when a message names it
#: (``ext/skills/src/selection.rs``), with or without
#: ``skills.include_instructions``. WIMI removes the folder whole; Codex puts
#: its own bundled skills back from the program, so only what ships in
#: ``codex`` itself is ever there for a turn.
CODEX_HOME_SKILLS_DIR = "skills"


class InstructionsFileError(Exception):
    """Something in ``CODEX_HOME`` that would steer the model and that WIMI
    could not remove."""


def _remove(path: Path) -> bool:
    """Remove ``path`` (a file, a link, or a folder, never following a
    link). ``True`` if something was there."""
    if path.is_symlink() or path.is_file():
        try:
            path.unlink()
        except FileNotFoundError:
            return False
        return True
    if path.is_dir():
        shutil.rmtree(path)  # raises when it cannot finish
        return True
    return False


def clear_codex_home_instructions(codex_home: Optional[str]) -> List[str]:
    """Remove what Codex would read from ``codex_home`` as standing
    instructions: the global instruction files (#1222), a ``config.toml``
    and the ``skills`` folder (#1224). ``codex_home`` is WIMI's own folder
    (a profile's ``assistant_engines/profiles/<uuid>/codex``, or on Windows
    the computer's ``assistant_engines/computer/<device>/codex``): the
    sign-in and Codex's own state live there, nothing of the student's, so
    nothing else is touched. Returns the names removed (logged by name only,
    never their text). Raises :class:`InstructionsFileError` when one cannot
    be removed, or when the folder is not under WIMI's ``assistant_engines``,
    where WIMI deletes nothing and starts nothing that would read it."""
    if not codex_home:
        return []
    home = Path(codex_home)
    removed: List[str] = []
    for name in CODEX_HOME_INSTRUCTION_FILES + (CODEX_HOME_CONFIG_FILE,):
        path = home / name
        if not (path.is_symlink() or path.is_file()):
            continue  # absent, or a folder: Codex reads only a file
        if "assistant_engines" not in home.parts:
            raise InstructionsFileError(name)
        try:
            if _remove(path):
                removed.append(name)
        except OSError as exc:
            logger.warning("chatgpt plan: could not remove %s: %s", name, type(exc).__name__)
            raise InstructionsFileError(name) from None
    skills = home / CODEX_HOME_SKILLS_DIR
    if skills.is_symlink() or skills.exists():
        if "assistant_engines" not in home.parts:
            raise InstructionsFileError(CODEX_HOME_SKILLS_DIR)
        try:
            if _remove(skills):
                removed.append(CODEX_HOME_SKILLS_DIR)
        except OSError as exc:
            logger.warning("chatgpt plan: could not remove %s: %s", CODEX_HOME_SKILLS_DIR,
                           type(exc).__name__)
            raise InstructionsFileError(CODEX_HOME_SKILLS_DIR) from None
    if removed:
        logger.warning("chatgpt plan: removed %s from the profile's Codex folder",
                       ", ".join(removed))
    return removed


def _codex_home(launch) -> Optional[str]:
    """The folder Codex reads as its home: the child's ``CODEX_HOME``."""
    return (getattr(launch, "env", None) or {}).get("CODEX_HOME")


def _thread_params(launch, system: Optional[str], *, ephemeral: bool = False) -> Dict[str, Any]:
    params: Dict[str, Any] = {
        "cwd": launch.cwd,
        "sandbox": "read-only",
        "approvalPolicy": "never",
        "developerInstructions": system or "",
    }
    if ephemeral:
        params["ephemeral"] = True
    model = getattr(launch, "model", None)
    if model:
        params["model"] = model  # N2: as typed
    return params


# -- every app-server this WIMI has running (#1232) ---------------------------------------

#: The app-servers this process has running, each with the event loop it
#: lives on, so *Sign this computer out* and *Sign out* can stop every one
#: using a folder before they empty it. On Windows an app-server holds its
#: SQLite files (``state_5``, ``logs_2``, ``thread_history_1``…) open, and a
#: file another process holds open cannot be deleted (#1232, measured on
#: Windows machine B).
_LIVE: Dict[int, Tuple["CodexSession", asyncio.AbstractEventLoop]] = {}
_LIVE_LOCK = threading.Lock()


def _folder_key(path: Optional[str]) -> Optional[str]:
    if not path:
        return None
    return os.path.normcase(os.path.abspath(str(path)))


def stop_codex_sessions(codex_home, *, timeout: float = 2 * CLOSE_SECONDS + 5.0) -> int:
    """Close every app-server this WIMI started with ``CODEX_HOME`` at
    ``codex_home``, and wait for each program to exit. Called from the GUI
    thread (never from a session's own loop). A turn under way on one of
    them ends as a failed turn. Returns how many were stopped."""
    key = _folder_key(codex_home)
    with _LIVE_LOCK:
        found = [(session, loop) for session, loop in _LIVE.values()
                 if key is not None and _folder_key(session.home) == key]
    stopped = 0
    for session, loop in found:
        if loop.is_closed():
            continue
        try:
            asyncio.run_coroutine_threadsafe(session.aclose(), loop).result(timeout)
        except Exception as exc:  # noqa: BLE001 - what is left is reported by the caller
            logger.warning("chatgpt plan: an app-server did not stop: %s", type(exc).__name__)
            continue
        stopped += 1
    return stopped


# -- one app-server, one conversation --------------------------------------------------

class CodexSession:
    """One app-server process and the conversation's endpoint, held for one
    conversation (or one one-shot job). Requests are answered by id; the
    app-server's notifications go to a queue the turn reads; a request from
    the app-server (an approval, a question) is always declined."""

    def __init__(self, adapter: AppServerAdapter, signature: Tuple = (),
                 codex_home: Optional[str] = None):
        self.adapter = adapter
        self.signature = signature
        self.codex_home = codex_home
        self.channel = None
        self.endpoint: Optional[PanelEndpoint] = None
        self.thread_id: Optional[str] = None
        #: The turn under way's policy, read by the endpoint's server.
        self.policy: Optional[TurnPolicy] = None
        self.seen = 0
        self.broken = False
        self._ids = 0
        self._pending: Dict[int, asyncio.Future] = {}
        self._notes: Optional[asyncio.Queue] = None
        self._reader: Optional[asyncio.Task] = None
        #: ``CODEX_HOME`` of the running program, for :func:`stop_codex_sessions`.
        self.home: Optional[str] = None

    @property
    def alive(self) -> bool:
        return (self.channel is not None and not self.broken and self._reader is not None
                and not self._reader.done())

    def current_policy(self) -> Optional[TurnPolicy]:
        return self.policy

    async def open(self, launch, *, server=None) -> None:
        """Start the endpoint (when ``server`` is given) and the app-server,
        and initialise it."""
        url = None
        if server is not None:
            self.endpoint = PanelEndpoint(server)
            await asyncio.get_running_loop().run_in_executor(None, self.endpoint.start)
            url = self.endpoint.url
        env = dict(launch.env)
        if self.endpoint is not None:
            env.update(self.endpoint.env)
        argv = appserver_argv(launch, url=url)
        clear_codex_home_instructions(_codex_home(launch))  # #1222, #1224
        self._notes = asyncio.Queue()
        self.channel = await self.adapter.start(argv, env, launch.cwd)
        self.home = _codex_home(launch) or self.codex_home
        with _LIVE_LOCK:
            _LIVE[id(self)] = (self, asyncio.get_running_loop())
        self._reader = asyncio.ensure_future(self._read())
        from app import APP_VERSION  # noqa: PLC0415 - no Qt: a plain constant
        await self.request("initialize", {
            "clientInfo": {"name": "wimi", "title": "WIMI", "version": APP_VERSION},
            "capabilities": {"experimentalApi": False}})
        await self.notify("initialized")

    async def _read(self) -> None:
        try:
            while True:
                msg = await self.channel.recv()
                if msg is None:
                    break
                if "id" in msg and "method" in msg:
                    await self._decline(msg)
                elif "id" in msg:
                    future = self._pending.pop(msg.get("id"), None)
                    if future is not None and not future.done():
                        error = msg.get("error")
                        if error:
                            future.set_exception(RpcError(
                                error.get("code"), str(error.get("message") or ""),
                                error.get("data")))
                        else:
                            future.set_result(msg.get("result") or {})
                elif "method" in msg:
                    self._notes.put_nowait(msg)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - the program went away
            logger.warning("chatgpt plan: the app-server stopped: %s", type(exc).__name__)
        finally:
            self.broken = True
            for future in self._pending.values():
                if not future.done():
                    future.set_exception(ConnectionError("the app-server is gone"))
            self._pending.clear()
            if self._notes is not None:
                self._notes.put_nowait(None)

    async def _decline(self, msg: Dict[str, Any]) -> None:
        """Codex asked WIMI something (an approval, an answer from the user).
        WIMI never approves Codex's own actions and has no one to ask."""
        method = str(msg.get("method") or "")
        if method in ("item/commandExecution/requestApproval",
                      "item/fileChange/requestApproval"):
            reply: Dict[str, Any] = {"id": msg["id"], "result": {"decision": "decline"}}
        elif method in ("execCommandApproval", "applyPatchApproval"):
            reply = {"id": msg["id"], "result": {"decision": "abort"}}
        elif method == "mcpServer/elicitation/request":
            reply = {"id": msg["id"], "result": {"action": "decline"}}
        elif method == "item/tool/requestUserInput":
            reply = {"id": msg["id"], "result": {"answers": {}}}
        else:
            reply = {"id": msg["id"], "error": {"code": -32601,
                                                "message": "WIMI does not answer this."}}
        try:
            await self.channel.send(reply)
        except Exception:  # noqa: BLE001
            self.broken = True

    async def request(self, method: str, params: Optional[Dict[str, Any]] = None, *,
                      timeout: float = REQUEST_SECONDS) -> Dict[str, Any]:
        if self.channel is None or self.broken:
            raise ConnectionError("the app-server is gone")
        self._ids += 1
        rid = self._ids
        future = asyncio.get_running_loop().create_future()
        self._pending[rid] = future
        message: Dict[str, Any] = {"id": rid, "method": method}
        if params is not None:
            message["params"] = params
        await self.channel.send(message)
        return await asyncio.wait_for(future, timeout)

    async def notify(self, method: str, params: Optional[Dict[str, Any]] = None) -> None:
        message: Dict[str, Any] = {"method": method}
        if params is not None:
            message["params"] = params
        await self.channel.send(message)

    async def next_note(self) -> Optional[Dict[str, Any]]:
        return await self._notes.get()

    async def aclose(self) -> None:
        with _LIVE_LOCK:
            _LIVE.pop(id(self), None)
        reader, channel, endpoint = self._reader, self.channel, self.endpoint
        self._reader, self.channel, self.endpoint = None, None, None
        self.broken = True
        if channel is not None:
            try:
                await channel.close()
            except Exception:  # noqa: BLE001 - closing is best effort
                pass
        if reader is not None and not reader.done():
            reader.cancel()
            try:
                await reader
            except BaseException:  # noqa: BLE001
                pass
        if endpoint is not None:
            await endpoint.aclose()


# -- reading the app-server's items ------------------------------------------------------

def _text_of_result(item: Dict[str, Any]) -> Tuple[str, bool]:
    """A ``mcpToolCall`` item's reply as text, and whether it is an error."""
    error = item.get("error") or None
    result = item.get("result") or None
    parts: List[str] = []
    if isinstance(result, dict):
        for block in result.get("content") or []:
            if isinstance(block, dict) and block.get("type") == "text":
                parts.append(str(block.get("text") or ""))
            elif isinstance(block, str):
                parts.append(block)
        if not parts and result.get("structuredContent") is not None:
            parts.append(json.dumps(result["structuredContent"], ensure_ascii=False))
    # #1264: the structured copy is FastMCP's {"result": "<text>"} wrapper.
    text = unwrap_result("\n".join(parts))
    is_error = bool(error) or item.get("status") == "failed" or bool(
        isinstance(result, dict) and result.get("isError"))
    if error and not text:
        text = str(error.get("message") or "The tool failed.")
    return text, is_error


class _Turn:
    """What one turn has seen, from the app-server's notifications."""

    def __init__(self, conversation: Conversation, emit, policy: TurnPolicy, step_cap: int):
        self.conversation = conversation
        self.emit = emit
        self.policy = policy
        self.step_cap = step_cap
        self.turn_id: Optional[str] = None
        self.replies = 0
        self.reply_open = False
        self.reply_text: List[str] = []
        #: The agent-message items that have given this reply text, in order:
        #: separate items are separate paragraphs (#1223).
        self.reply_items: List[str] = []
        self.reply_calls: List[Dict[str, Any]] = []
        self.calls: Dict[str, Tuple[str, Any]] = {}
        self.order: List[str] = []
        self.recorded: set = set()
        self.streamed: Dict[str, int] = {}
        self.recorded_anything = False
        self.done = False
        self.status: Optional[str] = None
        self.error: Optional[Dict[str, Any]] = None
        self.rate_limited = False
        self.resets_at: Optional[int] = None
        self.own_tool: Optional[str] = None
        #: Tool calls Codex made of WIMI's tools, in order (the one-shot job).
        self.wimi_calls: List[Tuple[str, Dict[str, Any]]] = []

    # -- the reply ----------------------------------------------------------------

    def _open_reply(self) -> None:
        if not self.reply_open:
            self.reply_open = True
            self.replies += 1

    def flush(self) -> None:
        if not self.reply_open:
            return
        text = PARAGRAPH_BREAK.join(self.reply_text)
        if text or self.reply_calls:
            self.conversation.add_assistant(text, list(self.reply_calls))
            self.recorded_anything = True
        self.reply_open = False
        self.reply_text = []
        self.reply_items = []
        self.reply_calls = []

    def _item_text(self, item: str) -> None:
        """Text from agent-message ``item`` is about to reach the panel: a
        new item after another one in this reply starts a new paragraph, on
        the screen as in the saved conversation (#1223: two of Codex's
        messages read "exactly.I can't")."""
        if item in self.reply_items:
            return
        if self.reply_items:
            self.emit({"kind": "text", "text": PARAGRAPH_BREAK})
        self.reply_items.append(item)

    def record(self, call_id: str, content: str, is_error: bool) -> None:
        if call_id in self.recorded or call_id not in self.calls:
            return
        self.flush()
        name, args = self.calls[call_id]
        self.recorded.add(call_id)
        self.conversation.add_tool_result(call_id, name, content, is_error)
        self.recorded_anything = True
        self.emit({"kind": "tool_finished",
                   **summarise_tool_result(name, content, is_error),
                   **finished_action(name, args, content, is_error)})

    def answer_the_rest(self, content: str) -> None:
        self.flush()
        for call_id in self.order:
            if call_id not in self.recorded:
                name, _args = self.calls[call_id]
                self.recorded.add(call_id)
                self.conversation.add_tool_result(call_id, name, content, True)

    # -- notifications ------------------------------------------------------------

    def _ours(self, params: Dict[str, Any]) -> bool:
        turn = params.get("turnId")
        return self.turn_id is None or turn is None or turn == self.turn_id

    def handle(self, note: Dict[str, Any]) -> None:
        method = note.get("method")
        params = note.get("params") or {}
        if method == "item/agentMessage/delta" and self._ours(params):
            delta = str(params.get("delta") or "")
            if delta:
                self._open_reply()
                item = str(params.get("itemId") or "")
                self._item_text(item)
                self.streamed[item] = self.streamed.get(item, 0) + len(delta)
                self.emit({"kind": "text", "text": delta})
        elif method == "item/started" and self._ours(params):
            self._started(params.get("item") or {})
        elif method == "item/completed" and self._ours(params):
            self._completed(params.get("item") or {})
        elif method == "account/rateLimits/updated":
            snapshot = params.get("rateLimits") or {}
            if snapshot.get("rateLimitReachedType"):
                self.rate_limited = True
                for window in (snapshot.get("primary"), snapshot.get("secondary")):
                    if isinstance(window, dict) and window.get("resetsAt"):
                        self.resets_at = window["resetsAt"]
                        break
        elif method == "error" and self._ours(params):
            if not params.get("willRetry"):
                self.error = params.get("error") or {}
        elif method == "turn/completed":
            turn = params.get("turn") or {}
            if self.turn_id is None or turn.get("id") == self.turn_id:
                self.status = turn.get("status")
                if turn.get("error"):
                    self.error = turn["error"]
                self.done = True
                self.flush()

    def _started(self, item: Dict[str, Any]) -> None:
        kind = item.get("type")
        if kind in _OWN_TOOL_ITEMS:
            self.own_tool = str(kind)
            return
        if kind != "mcpToolCall" or item.get("server") != SERVER_NAME:
            return
        call_id = str(item.get("id") or "")
        if call_id in self.calls:
            return
        name = str(item.get("tool") or "")
        args = item.get("arguments") or {}
        if not isinstance(args, dict):
            args = {}
        self._open_reply()
        self.reply_calls.append({"id": call_id, "name": name, "arguments": args})
        self.calls[call_id] = (name, args)
        self.order.append(call_id)
        self.wimi_calls.append((name, dict(args)))
        # A step is one tool call on this engine (Q9): this call's number.
        self.emit({"kind": "tool_started", "name": name,
                   "step": len(self.order), "step_cap": self.step_cap,
                   "doing": describe_call(name, args), **running_action(name, args)})

    def _completed(self, item: Dict[str, Any]) -> None:
        kind = item.get("type")
        if kind == "agentMessage":
            text = str(item.get("text") or "")
            item_id = str(item.get("id") or "")
            if not text:
                return
            if not self.reply_open:
                self._open_reply()
            self._item_text(item_id)
            self.reply_text.append(text)
            streamed = self.streamed.pop(item_id, 0)
            if streamed < len(text):
                self.emit({"kind": "text", "text": text[streamed:]})
        elif kind == "mcpToolCall" and item.get("server") == SERVER_NAME:
            call_id = str(item.get("id") or "")
            if call_id not in self.calls:
                self._started(item)
            content, is_error = _text_of_result(item)
            self.record(call_id, content, is_error)


def _error_words(error: Optional[Dict[str, Any]]) -> str:
    if not error:
        return ""
    words = " ".join(str(error.get(k) or "") for k in ("message", "additionalDetails"))
    words = " ".join(words.split())
    return words if len(words) <= 300 else words[:299].rstrip() + "…"


def _error_info(error: Optional[Dict[str, Any]]) -> str:
    """``codexErrorInfo`` as one word (a string, or an object's one key)."""
    info = (error or {}).get("codexErrorInfo")
    if isinstance(info, str):
        return info
    if isinstance(info, dict) and info:
        return str(next(iter(info)))
    return ""


def classify(turn: _Turn, *, cancelled: bool, computer: bool) -> TurnOutcome:
    """How a turn ended."""
    steps = turn.replies
    if cancelled:
        return TurnOutcome(TurnOutcome.CANCELLED, steps=steps)
    if turn.policy.stuck:
        return TurnOutcome(TurnOutcome.STUCK, STUCK_MESSAGE, "stuck", steps=steps)
    if turn.policy.capped:
        return TurnOutcome(TurnOutcome.STEP_CAP, STEP_CAP_MESSAGE.format(cap=turn.step_cap),
                           "step_cap", steps=turn.step_cap)
    if turn.own_tool:
        return TurnOutcome(TurnOutcome.FAILED, OWN_TOOL_MESSAGE, "engine_own_tool",
                           steps=steps)
    if turn.status == "interrupted":
        return TurnOutcome(TurnOutcome.CANCELLED, steps=steps)
    info = _error_info(turn.error)
    words = _error_words(turn.error)
    lowered = words.lower()
    failed = turn.status == "failed" or (turn.error is not None and turn.status != "completed")
    if failed and (turn.rate_limited or info in ("usageLimitExceeded", "rateLimitExceeded")
                   or "usage limit" in lowered):
        message = USAGE_LIMIT_MESSAGE
        if turn.resets_at:
            try:
                message += USAGE_RESETS.format(
                    at=time.strftime("%H:%M", time.localtime(int(turn.resets_at))))
            except (TypeError, ValueError, OverflowError, OSError):
                pass
        return TurnOutcome(TurnOutcome.FAILED, message, USAGE_LIMIT, steps=steps)
    if failed and (info == "unauthorized" or "refresh token" in lowered
                   or "401" in lowered or "not logged in" in lowered
                   or "sign in again" in lowered or "log out and sign in" in lowered):
        if computer:
            return TurnOutcome(TurnOutcome.FAILED, COMPUTER_SIGNED_OUT_MESSAGE,
                               "computer_signed_out", steps=steps)
        return TurnOutcome(TurnOutcome.FAILED, NOT_SIGNED_IN_MESSAGE, "not_signed_in",
                           steps=steps)
    if failed and (info == "modelNotFound" or "model is not supported" in lowered):
        # N2: a typed model name is passed as typed; Codex's own words say
        # what is wrong with it, and one line says where to change it.
        own = words or "ChatGPT did not accept the model."
        return TurnOutcome(TurnOutcome.FAILED, f"{own} {MODEL_REFUSED_LINE}",
                           "model_refused", steps=steps)
    if failed and (info == "contextWindowExceeded" or "input_too_large" in lowered):
        return TurnOutcome(TurnOutcome.FAILED, PROMPT_TOO_LONG_MESSAGE, "prompt_too_long",
                           steps=steps)
    if failed or turn.status not in ("completed",):
        detail = f" (ChatGPT said: {words})" if words else ""
        return TurnOutcome(TurnOutcome.FAILED, ENGINE_FAILED_MESSAGE.format(detail=detail),
                           "engine_failed", steps=steps)
    return TurnOutcome(TurnOutcome.DONE, steps=steps)


def _start_refusal(exc: RpcError, turn: _Turn) -> TurnOutcome:
    """``turn/start`` answered with an error: too long, or something else."""
    data = exc.data if isinstance(exc.data, dict) else {}
    words = str(exc)
    if (data.get("input_error_code") == "input_too_large"
            or "maximum length" in words.lower()):
        return TurnOutcome(TurnOutcome.FAILED, PROMPT_TOO_LONG_MESSAGE, "prompt_too_long")
    turn.error = {"message": words}
    turn.status = "failed"
    return classify(turn, cancelled=False, computer=False)


# -- reopening (Q7) -------------------------------------------------------------------

def thread_on_disk(codex_home: Optional[str], thread_id: str) -> bool:
    """Whether Codex keeps ``thread_id``'s record in ``codex_home``
    (``sessions/**/rollout-…-<thread>.jsonl``)."""
    if not codex_home or not thread_id or "/" in thread_id or "\\" in thread_id:
        return False
    try:
        return any(Path(codex_home).glob(f"sessions/**/*{thread_id}.jsonl"))
    except OSError:
        return False


# -- the engine -------------------------------------------------------------------------

class ChatGptPlanEngine:
    """The student's ChatGPT plan, through Codex's app-server.

    ``launch`` is Wave 2's ``EngineLaunch`` for this profile. ``server_for(
    conversation, turn_policy)`` returns the panel's low-level MCP server for
    that conversation with the policy applied around every call
    (``app.assistant.client.panel_policy_server_opener``). ``adapter`` is an
    :class:`AppServerAdapter` (default: the real program)."""

    kind = KIND
    #: Serves WIMI's tools to its own program: a loop run opens no MCP
    #: session for it, and closes the engine's state after each question.
    opens_own_server = True
    #: Named in the panel's long-conversation question.
    plan_name = "ChatGPT"

    def __init__(self, launch, *, server_for: Callable[..., Any],
                 adapter: Optional[AppServerAdapter] = None,
                 reasoning_effort: Optional[str] = None):
        self.launch = launch
        self.server_for = server_for
        self._adapter = adapter
        self.reasoning_effort = reasoning_effort

    @property
    def model(self) -> Optional[str]:
        return getattr(self.launch, "model", None)

    @property
    def computer_signin(self) -> bool:
        return getattr(self.launch, "source", None) in ("wimi", "student")

    def adapter(self) -> AppServerAdapter:
        if self._adapter is None:
            self._adapter = process_adapter()
        return self._adapter

    # -- reopening (Q7, N3) ---------------------------------------------------------

    def resumable(self, conversation: Conversation) -> Optional[str]:
        record = getattr(conversation, "engine_resume", None) or {}
        thread = record.get("session")
        if not thread:
            return None
        if (record.get("config_dir") or None) != (self.launch.config_dir or None):
            return None
        return thread if thread_on_disk(self.launch.config_dir, thread) else None

    def needs_carry_question(self, conversation: Conversation) -> bool:
        state = getattr(conversation, "engine_state", None)
        if isinstance(state, CodexSession) and state.alive and state.seen == len(conversation):
            return False
        if getattr(conversation, "engine_carry", None) or not len(conversation):
            return False
        if self.resumable(conversation):
            return False
        return carry_size(conversation) > TRANSCRIPT_LIMIT_CHARS

    # -- one turn ---------------------------------------------------------------------

    def _signature(self, system: str) -> Tuple:
        launch = self.launch
        env = tuple(sorted((k, hash(v)) for k, v in (launch.env or {}).items()))
        return (launch.program, launch.config_dir, launch.cwd, launch.model, env,
                self.reasoning_effort, hash(system))

    def _turn_params(self, thread_id: str, prompt: str) -> Dict[str, Any]:
        params: Dict[str, Any] = {"threadId": thread_id,
                                  "input": [{"type": "text", "text": prompt}]}
        effort = _EFFORT.get(self.reasoning_effort or "")
        if effort:
            params["effort"] = effort
        return params

    async def run_turn(self, conversation: Conversation, *, open_tools=None, cancel,
                       emit, system: Optional[str] = None, step_cap: int,
                       repeat_stop: Optional[int] = None) -> TurnOutcome:
        system = engine_prompt(system)
        policy = TurnPolicy(step_cap, repeat_stop, counts=COUNT_TOOL_CALLS)
        wire = conversation.wire()
        new_text = wire[-1]["text"] if wire and wire[-1].get("role") == "user" else None
        before = len(wire) - (1 if new_text is not None else 0)
        try:
            session, prompt = await self._session_for(conversation, system, wire,
                                                      new_text, before)
        except asyncio.CancelledError:
            raise
        except InstructionsFileError:
            return TurnOutcome(TurnOutcome.FAILED, INSTRUCTIONS_FILE_MESSAGE, "engine_failed")
        except Exception as exc:  # noqa: BLE001 - never the exception's text
            logger.warning("chatgpt plan: the engine did not start: %s", type(exc).__name__)
            return TurnOutcome(TurnOutcome.FAILED, ENGINE_START_MESSAGE, "engine_failed")
        turn = _Turn(conversation, emit, policy, int(step_cap))
        session.policy = policy
        cancelled = False
        try:
            if cancel.is_set():
                raise asyncio.CancelledError()
            try:
                # #1222, #1224: Codex re-reads its home at each turn, so
                # what was placed there while the program runs goes too.
                clear_codex_home_instructions(_codex_home(self.launch))
            except InstructionsFileError:
                # The running program might read it: end it, and say why.
                session.broken = True
                outcome = TurnOutcome(TurnOutcome.FAILED, INSTRUCTIONS_FILE_MESSAGE,
                                      "engine_failed")
                self._settle(conversation, session, turn, outcome.state)
                return outcome
            try:
                started = await session.request("turn/start",
                                                 self._turn_params(session.thread_id, prompt))
            except RpcError as exc:
                outcome = _start_refusal(exc, turn)
                self._settle(conversation, session, turn, outcome.state)
                return outcome
            turn.turn_id = str(((started or {}).get("turn") or {}).get("id") or "") or None
            interrupted = False
            while not turn.done:
                note = await session.next_note()
                if note is None:
                    raise ConnectionError("the app-server is gone")
                turn.handle(note)
                if turn.done:
                    break
                if not interrupted and (policy.capped or policy.stuck or turn.own_tool
                                        or cancel.is_set()):
                    # The cap, the guard, a tool of Codex's own, or Stop:
                    # the turn ends here, on the engine's side too.
                    cancelled = cancel.is_set()
                    interrupted = True
                    await self._interrupt(session, turn)
        except asyncio.CancelledError:
            await self._wind_down(session, turn)
            turn.answer_the_rest(STOPPED_WHILE_RUNNING_RESULT)
            self._settle(conversation, session, turn, TurnOutcome.CANCELLED)
            raise
        except Exception as exc:  # noqa: BLE001 - the program failed
            logger.warning("chatgpt plan: the turn failed: %s", type(exc).__name__)
            session.broken = True
            turn.answer_the_rest(NOT_ANSWERED_RESULT)
            outcome = TurnOutcome(TurnOutcome.FAILED, ENGINE_FAILED_MESSAGE.format(detail=""),
                                  "engine_failed", steps=turn.replies)
            self._settle(conversation, session, turn, outcome.state)
            return outcome
        finally:
            session.policy = None
        outcome = classify(turn, cancelled=cancelled or cancel.is_set(),
                           computer=self.computer_signin)
        if outcome.state == TurnOutcome.STUCK:
            turn.answer_the_rest(STUCK_RESULT)
        elif outcome.state == TurnOutcome.CANCELLED:
            turn.answer_the_rest(STOPPED_WHILE_RUNNING_RESULT)
        else:
            turn.answer_the_rest(NOT_ANSWERED_RESULT)
        self._settle(conversation, session, turn, outcome.state)
        return outcome

    def _settle(self, conversation: Conversation, session: CodexSession, turn: _Turn,
                state: str) -> None:
        session.seen = len(conversation)
        if state == TurnOutcome.FAILED and not turn.recorded_anything:
            # The student's message is taken back (#1105) and sent again:
            # this thread counts it as not seen, and simply sees it twice.
            wire = conversation.wire()
            if wire and wire[-1].get("role") == "user":
                session.seen -= 1
        if session.thread_id:
            conversation.engine_session = {"kind": KIND, "session": session.thread_id,
                                           "config_dir": self.launch.config_dir}

    def _limit(self, message: str) -> int:
        room = INPUT_LIMIT_CHARS - len(message) - 2_000
        return max(0, min(TRANSCRIPT_LIMIT_CHARS, room))

    async def _session_for(self, conversation: Conversation, system: str, wire,
                           new_text: Optional[str], before: int):
        """The conversation's app-server (reused, or a new one on the same,
        a resumed or a new thread) and the prompt to send it."""
        signature = self._signature(system)
        state = getattr(conversation, "engine_state", None)
        old = state if isinstance(state, CodexSession) else None
        in_step = old is not None and old.seen == before
        message = new_text if new_text is not None else CONTINUE_PROMPT
        if old is not None and old.alive and in_step and old.signature == signature:
            return old, message
        resume = None
        if old is not None and in_step and old.thread_id:
            resume = old.thread_id  # same turns, new settings or a new program
        if old is not None:
            await old.aclose()
            conversation.engine_state = None
        if resume is None and old is None and before:
            resume = self.resumable(conversation)
        conversation.engine_resume = None
        prior = wire[:before]
        session = CodexSession(self.adapter(), signature, self.launch.config_dir)
        server = self.server_for(conversation, session.current_policy)
        try:
            await session.open(self.launch, server=server)
            params = _thread_params(self.launch, system)
            thread = None
            if resume:
                try:
                    thread = await session.request("thread/resume",
                                                   {"threadId": resume, **params})
                except RpcError:
                    thread = None  # gone after all: carry on with the transcript
            if thread is None:
                resume = None
                thread = await session.request("thread/start", params)
        except BaseException:
            await session.aclose()
            raise
        session.thread_id = str(((thread or {}).get("thread") or {}).get("id") or "") or None
        if session.thread_id is None:
            await session.aclose()
            raise ConnectionError("the app-server started no thread")
        conversation.engine_state = session
        if resume or not prior:
            return session, message
        return session, carry_prompt(
            conversation.provider_wire()[:before], message,
            latest=getattr(conversation, "engine_carry", None) == "latest",
            limit=self._limit(message))

    async def _interrupt(self, session: CodexSession, turn: _Turn) -> None:
        if not turn.turn_id or not session.thread_id:
            return
        try:
            await session.request("turn/interrupt", {"threadId": session.thread_id,
                                                      "turnId": turn.turn_id},
                                   timeout=WIND_DOWN_SECONDS)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            session.broken = True

    async def _wind_down(self, session: CodexSession, turn: _Turn) -> None:
        """After a Stop: interrupt the turn and read until it completes, so
        the next turn starts clean. One that does not wind down in time is
        dropped; the next turn starts a new app-server on the same thread."""
        async def drain():
            await self._interrupt(session, turn)
            while not turn.done and not session.broken:
                note = await session.next_note()
                if note is None:
                    return
                turn.handle(note)

        task = asyncio.ensure_future(drain())
        try:
            await asyncio.wait({task}, timeout=WIND_DOWN_SECONDS)
        except BaseException:  # noqa: BLE001 - cancelled again: give up
            pass
        if not task.done():
            task.cancel()
            session.broken = True
        elif not task.cancelled() and task.exception() is not None:
            session.broken = True


# -- one question for Find related topics (#1193, owner comment 16166) -----------

class ChatGptOneShot:
    """A provider-shaped adapter that asks the ChatGPT plan ONE question with
    a set of tools, for *Find related topics*. ``stream(messages, tools,
    cancel, system)`` yields the tool calls the model made and then ``Done``,
    or a ``Failure`` whose code and sentence the button's bar shows; a usage
    limit is :data:`USAGE_LIMIT`. The tools are served by a recording server
    of the job's own, behind an endpoint of its own, so nothing the job calls
    can change anything; the thread is ephemeral."""

    kind = KIND

    def __init__(self, launch, *, adapter: Optional[AppServerAdapter] = None,
                 reasoning_effort: Optional[str] = None, max_calls: int = 2):
        self.launch = launch
        self._adapter = adapter
        self.reasoning_effort = reasoning_effort
        self.max_calls = max_calls

    @property
    def model(self) -> Optional[str]:
        return getattr(self.launch, "model", None)

    def adapter(self) -> AppServerAdapter:
        if self._adapter is None:
            self._adapter = process_adapter()
        return self._adapter

    async def stream(self, messages, tools, cancel, *, system: Optional[str] = None):
        outcome = await self._ask(messages, tools, system, cancel)
        if isinstance(outcome, Failure):
            yield outcome
            return
        for index, (name, arguments) in enumerate(outcome):
            yield ToolCall(f"call_{index + 1}", name, arguments)
        yield Done()

    async def _ask(self, messages, tools, system, cancel):
        user_text = "\n\n".join(str(m.get("text") or "") for m in messages or []
                                if m.get("role") == "user")
        recorder = _RecordingServer(list(tools or []))
        policy = TurnPolicy(self.max_calls, counts=COUNT_TOOL_CALLS)
        turn = _Turn(Conversation(), lambda _event: None, policy, self.max_calls)
        session = CodexSession(self.adapter())
        session.policy = policy
        engine = ChatGptPlanEngine(self.launch, server_for=lambda *_a: None,
                                   adapter=self.adapter(),
                                   reasoning_effort=self.reasoning_effort)
        try:
            await session.open(self.launch, server=recorder.server)
            thread = await session.request("thread/start", _thread_params(
                self.launch, system, ephemeral=True))
            session.thread_id = str(((thread or {}).get("thread") or {}).get("id") or "")
            try:
                started = await session.request(
                    "turn/start", engine._turn_params(session.thread_id, user_text))
            except RpcError as exc:
                outcome = _start_refusal(exc, turn)
                return Failure(outcome.code or "engine_failed", outcome.message or "")
            turn.turn_id = str(((started or {}).get("turn") or {}).get("id") or "") or None
            interrupted = False
            while not turn.done:
                note = await session.next_note()
                if note is None:
                    break
                turn.handle(note)
                reported = bool(recorder.calls) and turn.recorded
                if not interrupted and not turn.done and (
                        reported or turn.own_tool
                        or (cancel is not None and cancel.is_set())):
                    interrupted = True  # the report is in: nothing more is wanted
                    await engine._interrupt(session, turn)
        except asyncio.CancelledError:
            raise
        except InstructionsFileError:
            return Failure("engine_failed", INSTRUCTIONS_FILE_MESSAGE)
        except Exception as exc:  # noqa: BLE001
            logger.warning("chatgpt plan: the one-shot job failed: %s", type(exc).__name__)
            return Failure("engine_failed", ENGINE_FAILED_MESSAGE.format(detail=""))
        finally:
            await session.aclose()
        if recorder.calls:
            return recorder.calls
        if turn.own_tool:
            return Failure("engine_failed", OWN_TOOL_MESSAGE)
        outcome = classify(turn, cancelled=False,
                           computer=getattr(self.launch, "source", None) in ("wimi", "student"))
        if outcome.state == TurnOutcome.FAILED:
            return Failure(outcome.code or "engine_failed", outcome.message or "")
        return []
