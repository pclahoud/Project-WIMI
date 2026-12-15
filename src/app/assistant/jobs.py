"""The assistant panel's work, off the Qt main thread (#984 Wave 6, design item 5).

Modelled on ``app.relation_extraction.jobs.RelationJobs`` (deleted with the
local relations model in #1007 Wave 3; the lesson below outlives it): one **daemon**
thread, here running one asyncio loop, so a provider that never answers
cannot hold the process open at quit (``RelationJobs``' measured lesson:
``concurrent.futures`` joins its threads at exit whatever ``shutdown``
asked for).

===============  =======================  ====================================
phase            thread                   may touch
===============  =======================  ====================================
``send``         caller's (Qt main)       its arguments: the text, and an
                                          engine (#1193 Wave 1) built by the
                                          caller
turn             the jobs loop            the engine (a provider stream over
                                          the network, for ``ApiEngine``) and
                                          the MCP session. **No Qt object and
                                          no database connection of its own.**
``emit``         the jobs loop            hands plain dicts to the callable
                                          the Qt adapter supplied, which
                                          queues them to the main thread
===============  =======================  ====================================

The turn reaches the database only through the in-memory MCP session, so
only through the MCP server's own connections: the read-only reader and
the short-lived proposal writer, whose authorizer allows INSERT into the
two proposal tables and nothing else (``base_db.proposal_writer_authorizer``).
The GUI's ``UserDatabase`` is never handed to this module.

This module imports neither Qt nor ``database``;
``tests/app/test_assistant_jobs.py`` reads its imports to keep it that way.
The Qt half is ``app.bridge_domains.assistant_panel``.

Cancelling
----------
:meth:`AssistantJobs.cancel` sets the turn's :class:`CancelToken`, which the
provider stream checks at every chunk and the loop checks between tool
calls, AND cancels the turn's task, which interrupts a read that is waiting
for a chunk that has not come. The turn ends ``cancelled``. Proposals the
assistant already filed stay filed: they are rows in the store, waiting for
the student like any other.

One session per conversation
----------------------------
The MCP session is opened on the first turn and kept until the
conversation is cleared, so one conversation's proposals share the
server's implicit batch. :meth:`clear` (profile switch, window close, the
panel's own Clear) cancels any turn, closes the session and starts an empty
conversation.
"""
from __future__ import annotations

import asyncio
import itertools
import logging
import threading
from contextlib import AbstractAsyncContextManager
from typing import Any, Callable, Dict, Optional, Union

from .conversation import Conversation
from .engines import as_engine, release_engine_state
from .loop import DEFAULT_STEP_CAP, TurnOutcome, tools_for_provider
from .providers.base import CancelToken

__all__ = ["AssistantJobs", "BUSY_MESSAGE", "CANCELLED_MESSAGE",
           "INTERNAL_FAILURE_MESSAGE", "THREAD_NAME"]

logger = logging.getLogger(__name__)

THREAD_NAME = "wimi-assistant"

BUSY_MESSAGE = ("WIMI is still answering your last message. Wait for "
                "it, or press Stop.")
CANCELLED_MESSAGE = ("Stopped. Anything WIMI had already changed stays "
                     "changed, and you can undo it on the Assistant changes page.")
INTERNAL_FAILURE_MESSAGE = (
    "WIMI stopped because something inside the app failed while it was "
    "working. Anything it had already changed stays changed, and you can "
    "undo it on the Assistant changes page. WIMI's log has the details.")

OpenSession = Callable[[Conversation], AbstractAsyncContextManager]
Emit = Callable[[Dict[str, Any]], None]


class _Session:
    """The MCP session held open by its own task for one conversation."""

    def __init__(self, conversation: Conversation):
        self.conversation = conversation
        self.ready: Optional[asyncio.Future] = None
        self.closing: Optional[asyncio.Event] = None
        self.task: Optional[asyncio.Task] = None


class AssistantJobs:
    """One conversation at a time, one turn at a time.

    ``open_session(conversation)`` is an async context manager yielding a
    connected ``mcp.ClientSession`` (``app.assistant.client`` builds it
    from the real server). ``emit`` receives every event as a plain dict,
    on the jobs thread. ``system`` is the system prompt, or a callable
    returning it.
    """

    def __init__(self, open_session: OpenSession, emit: Emit, *,
                 system: Union[str, Callable[[], str], None] = None,
                 system_for: Optional[Callable[[Conversation], str]] = None,
                 step_cap: int = DEFAULT_STEP_CAP):
        self._open_session = open_session
        self._emit = emit
        self._system = system
        #: The system prompt for one conversation (#1089: it carries that
        #: conversation's memories, copied on the GUI thread at Send).
        #: Takes precedence over ``system``.
        self._system_for = system_for
        self.step_cap = step_cap
        self._lock = threading.Lock()
        self._conversation = Conversation()
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None
        self._session: Optional[_Session] = None
        self._tools = None
        self._task: Optional[asyncio.Task] = None
        #: Set when the current turn has emitted its ``turn_end``. The
        #: concurrent future reads "done" the moment it is cancelled, before
        #: the task has wound down, so ``busy`` reads this instead.
        self._turn_done = threading.Event()
        self._turn_done.set()
        self._cancel: Optional[CancelToken] = None
        self._job_ids = itertools.count(1)
        self._job_id: Optional[int] = None
        self._last_job_id = 0
        self._closed = False

    # -- the thread ---------------------------------------------------------

    def _ensure_loop(self) -> asyncio.AbstractEventLoop:
        if self._loop is None:
            loop = asyncio.new_event_loop()
            started = threading.Event()

            def run():
                asyncio.set_event_loop(loop)
                loop.call_soon(started.set)
                loop.run_forever()

            self._thread = threading.Thread(target=run, name=THREAD_NAME, daemon=True)
            self._thread.start()
            started.wait(5)
            self._loop = loop
        return self._loop

    # -- what the panel reads ----------------------------------------------

    @property
    def busy(self) -> bool:
        return not self._turn_done.is_set()

    def student_messages(self):
        return self._conversation.student_messages()

    def transcript(self):
        return self._conversation.transcript()

    @property
    def conversation(self) -> Conversation:
        return self._conversation

    # -- what the panel does ------------------------------------------------

    def send(self, text: str, engine, *, step_cap: Optional[int] = None,
             repeat_stop: Optional[int] = None) -> Dict[str, Any]:
        """Start a turn. Refuses while one is running, and after shutdown.

        ``engine`` runs the turn (#1193 Wave 1,
        :class:`app.assistant.engines.Engine`); a bare provider is wrapped
        in :class:`app.assistant.engines.ApiEngine`.

        ``step_cap`` is this turn's limit (#1095: the student's Settings,
        Assistant value, read by the panel on the GUI thread when the turn
        starts, so a change applies from the next message); ``None`` uses
        :attr:`step_cap`. ``repeat_stop`` is when the repetition guard ends
        the turn, read the same way (``None`` its default, ``0`` never)."""
        text = (text or "").strip()
        if not text:
            return {"ok": False, "code": "empty",
                    "message": "Type a message for WIMI first."}
        return self._begin(text, engine, step_cap, repeat_stop)

    def continue_turn(self, engine, *, step_cap: Optional[int] = None,
                      repeat_stop: Optional[int] = None) -> Dict[str, Any]:
        """Carry on after a turn that used its steps (#1079, owner: "change
        the steps 50 with a continue button"): another turn of up to
        ``step_cap`` model replies (this turn's limit, else :attr:`step_cap`)
        on the SAME conversation, adding no
        student message, so the model picks up from the transcript as it
        stands, tool results included. Refuses while a turn runs, on an
        empty conversation, and after shutdown. Whether a Continue is due is
        the panel's to know; this only refuses what cannot run."""
        if not len(self._conversation):
            return {"ok": False, "code": "empty",
                    "message": "There is nothing for WIMI to carry on with."}
        return self._begin(None, engine, step_cap, repeat_stop)

    def _begin(self, text: Optional[str], engine,
               step_cap: Optional[int] = None,
               repeat_stop: Optional[int] = None) -> Dict[str, Any]:
        cap = self.step_cap if step_cap is None else int(step_cap)
        engine = as_engine(engine)
        with self._lock:
            if self._closed:
                return {"ok": False, "code": "closed",
                        "message": "WIMI's panel is closing."}
            if not self._turn_done.is_set():
                return {"ok": False, "code": "busy", "message": BUSY_MESSAGE}
            job_id = next(self._job_ids)
            self._last_job_id = job_id
            conversation = self._conversation
            message = conversation.add_user(text) if text is not None else None
            cancel = CancelToken()
            loop = self._ensure_loop()
            self._cancel, self._job_id = cancel, job_id
            self._turn_done = done = threading.Event()
            loop.call_soon_threadsafe(self._start, job_id, engine,
                                      conversation, cancel, done, cap, repeat_stop,
                                      message)
        return {"ok": True, "job_id": job_id}

    def run_loop(self, driver) -> Dict[str, Any]:
        """Run a loop run (#1102 Wave 1) on this thread's loop:
        ``driver.run(cancel, emit)`` (``app.assistant.loop_runs.LoopRunDriver``),
        each of whose questions is its own turn on its own conversation and
        MCP session, never the panel's. While it runs the panel is busy, so a
        Send is refused with :data:`BUSY_MESSAGE`; :meth:`cancel` (Stop) and
        :meth:`clear` (New, a profile switch, closing) stop it, and the
        driver pauses the run. Its events carry this job's id."""
        with self._lock:
            if self._closed:
                return {"ok": False, "code": "closed",
                        "message": "WIMI's panel is closing."}
            if not self._turn_done.is_set():
                return {"ok": False, "code": "busy", "message": BUSY_MESSAGE}
            job_id = next(self._job_ids)
            self._last_job_id = job_id
            cancel = CancelToken()
            loop = self._ensure_loop()
            self._cancel, self._job_id = cancel, job_id
            self._turn_done = done = threading.Event()
            loop.call_soon_threadsafe(self._start_loop, job_id, driver, cancel, done)
        return {"ok": True, "job_id": job_id}

    def _start_loop(self, job_id: int, driver, cancel: CancelToken,
                    done: threading.Event) -> None:
        def emit(event: Dict[str, Any]) -> None:
            self._emit({**event, "job_id": job_id})

        async def go():
            try:
                await driver.run(cancel, emit)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - reported, never raised into Qt
                logger.error("assistant loop run failed: %s", type(exc).__name__)
                emit({"kind": "loop_run_ended", "run_id": getattr(driver, "run_id", None),
                      "status": "interrupted", "reason": "internal",
                      "message": INTERNAL_FAILURE_MESSAGE})

        task = asyncio.ensure_future(go())
        task.add_done_callback(lambda _t: done.set())
        with self._lock:
            self._task = task

    def cancel(self) -> bool:
        """Stop the running turn, if any; ``True`` if there was one."""
        with self._lock:
            cancel, loop = self._cancel, self._loop
        if self._turn_done.is_set():
            return False
        if cancel is not None:
            cancel.set()
        if loop is not None:
            loop.call_soon_threadsafe(self._cancel_task)
        return True

    def clear(self, conversation: Optional[Conversation] = None) -> None:
        """Forget the conversation: cancel, close the session, start empty
        -- or, given ``conversation``, start on that one instead (a past
        conversation the student reopened, #1077). Either way the old
        conversation's session is closed and a new one opens on its first
        turn.

        The new conversation is not busy, even while the cancelled turn is
        still winding down on the loop: that turn belongs to a conversation
        the student can no longer see, so refusing their next message
        because of it would name a message and a Stop button that are both
        gone. ``cleared`` carries ``after_job``, the last job id issued, so
        the page drops the old turn's late events (its ``turn_end``
        arrives after ``cleared``)."""
        self.cancel()
        with self._lock:
            session, self._session = self._session, None
            old = self._conversation
            self._conversation = conversation if conversation is not None else Conversation()
            self._tools = None
            self._cancel, self._job_id = None, None
            fresh = threading.Event()
            fresh.set()
            self._turn_done = fresh
            after_job = self._last_job_id
            loop = self._loop
        if session is not None and loop is not None:
            loop.call_soon_threadsafe(self._close_session, session)
        # #1193 Wave 3: what a plan engine kept open for the old conversation
        # (the Claude engine's client) is closed on the loop it lives on.
        if (old is not self._conversation and getattr(old, "engine_state", None) is not None
                and loop is not None):
            loop.call_soon_threadsafe(self._release_engine, old)
        self._emit({"kind": "cleared", "after_job": after_job})

    def shutdown(self, timeout: float = 2.0) -> None:
        """Clear and stop the loop. The thread is a daemon, so a provider
        that never answers cannot hold the quit even past ``timeout``."""
        with self._lock:
            self._closed = True
        self.clear()
        loop, thread = self._loop, self._thread
        if loop is None:
            return

        async def drain():
            tasks = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
            for task in tasks:
                task.cancel()
            if tasks:
                await asyncio.wait(tasks, timeout=min(timeout, 1.0))

        def stop_after_drain():
            asyncio.ensure_future(drain()).add_done_callback(lambda _f: loop.stop())

        loop.call_soon_threadsafe(stop_after_drain)
        if thread is not None:
            thread.join(timeout)
            if not thread.is_alive():
                loop.close()

    def wait(self, timeout: Optional[float] = None) -> bool:
        """Block until the current turn ends (tests); ``True`` if it did."""
        return self._turn_done.wait(timeout)

    # -- on the jobs loop ---------------------------------------------------

    def _system_prompt(self, conversation: Optional[Conversation] = None) -> Optional[str]:
        if self._system_for is not None and conversation is not None:
            return self._system_for(conversation)
        source = self._system
        return source() if callable(source) else source

    async def _hold(self, holder: _Session) -> None:
        try:
            async with self._open_session(holder.conversation) as session:
                holder.ready.set_result(session)
                await holder.closing.wait()
        except BaseException as exc:  # noqa: BLE001
            if not holder.ready.done():
                holder.ready.set_exception(
                    exc if isinstance(exc, Exception) else RuntimeError(repr(exc)))
            elif not isinstance(exc, asyncio.CancelledError):
                logger.warning("assistant session ended with %s", type(exc).__name__)

    def _release_engine(self, conversation: Conversation) -> None:
        asyncio.ensure_future(release_engine_state(conversation))

    def _close_session(self, holder: _Session) -> None:
        if holder.closing is not None:
            holder.closing.set()

    async def _session_for(self, conversation: Conversation, cancel: CancelToken):
        with self._lock:
            if conversation is not self._conversation or cancel.is_set():
                # Cleared (or stopped) before this turn's first step: opening
                # a session now would hold a server for a conversation that
                # is gone, until the window closes.
                raise asyncio.CancelledError()
            holder = self._session
            if holder is None or holder.conversation is not conversation:
                if holder is not None:
                    self._close_session(holder)
                holder = _Session(conversation)
                holder.ready = asyncio.get_running_loop().create_future()
                holder.closing = asyncio.Event()
                holder.task = asyncio.ensure_future(self._hold(holder))
                self._session = holder
                self._tools = None
        return await asyncio.shield(holder.ready)

    def _start(self, job_id: int, engine, conversation: Conversation,
               cancel: CancelToken, done: threading.Event,
               step_cap: Optional[int] = None,
               repeat_stop: Optional[int] = None,
               message: Optional[Dict[str, Any]] = None) -> None:
        """On the loop: start the turn's task. ``done`` is set when the task
        ends however it ends, even cancelled before its first step, when no
        ``try`` inside it has run."""
        cap = self.step_cap if step_cap is None else step_cap
        task = asyncio.ensure_future(self._run(job_id, engine, conversation, cancel, cap,
                                               repeat_stop, message))

        def finished(t: asyncio.Task) -> None:
            if t.cancelled():
                self._emit({"kind": "turn_end", "job_id": job_id,
                            "state": TurnOutcome.CANCELLED,
                            "message": CANCELLED_MESSAGE, "code": None, "steps": 0})
            done.set()

        task.add_done_callback(finished)
        with self._lock:
            self._task = task

    def _cancel_task(self) -> None:
        """On the loop, after ``_start`` (callbacks run in order)."""
        task = self._task
        if task is not None and not task.done():
            task.cancel()

    async def _run(self, job_id: int, engine, conversation: Conversation,
                   cancel: CancelToken, step_cap: Optional[int] = None,
                   repeat_stop: Optional[int] = None,
                   message: Optional[Dict[str, Any]] = None) -> None:
        cap = self.step_cap if step_cap is None else step_cap
        self._emit({"kind": "turn_started", "job_id": job_id})
        outcome: TurnOutcome

        async def open_tools():
            # The conversation's held session (opened on its first turn) and
            # its tool list, listed once per session.
            session = await self._session_for(conversation, cancel)
            if self._tools is None:
                self._tools = tools_for_provider(await session.list_tools())
            return session.call_tool, self._tools

        try:
            outcome = await engine.run_turn(
                conversation, open_tools=open_tools, cancel=cancel,
                emit=lambda ev: self._emit({**ev, "job_id": job_id}),
                system=self._system_prompt(conversation), step_cap=cap,
                repeat_stop=repeat_stop)
        except asyncio.CancelledError:
            outcome = TurnOutcome(TurnOutcome.CANCELLED)
        except Exception as exc:  # noqa: BLE001 - reported, never raised into Qt
            logger.error("assistant turn failed: %s", type(exc).__name__)
            outcome = TurnOutcome(TurnOutcome.FAILED, INTERNAL_FAILURE_MESSAGE,
                                  "internal")
        if outcome.state == TurnOutcome.CANCELLED:
            outcome.message = CANCELLED_MESSAGE
        end = {"kind": "turn_end", "job_id": job_id, "state": outcome.state,
               "message": outcome.message, "code": outcome.code,
               "steps": outcome.steps, "step_cap": cap}
        # #1105: a send that failed before WIMI answered (no key, a refused
        # sign-in, no network) is taken back out of the conversation, so a
        # resend reaches the model once and is saved once. ``unsent`` hands
        # the text back to the panel, which drops the message it drew and
        # puts the words back in the message box. Only a FAILED turn and
        # only this turn's own message: a Stop is the student's choice and
        # keeps it, a Continue added none, and a failure after any reply
        # keeps it because the model did answer.
        if (outcome.state == TurnOutcome.FAILED and message is not None
                and conversation.discard_unanswered(message)):
            end["unsent"] = message["text"]
        self._emit(end)
