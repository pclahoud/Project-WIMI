"""The assistant panel's own channel object (#984 Wave 6, design items 5 and 8).

The panel is a second ``QWebEngineView`` with its own ``QWebChannel``, and
this ``QObject`` is the one thing registered on it (as ``assistant``). It is
NOT a ``DatabaseBridge`` mixin and the panel's page never sees the main
bridge: the panel cannot reach a database slot, and the main bridge's
``assistantEvent`` (screen commands) never reaches the panel's page, so the
panel can never be the page a screen command lands on.

It is the Qt half of :class:`app.assistant.jobs.AssistantJobs`. The jobs
thread hands every event to :meth:`_from_jobs`, which emits the private
``_relay`` signal; ``_relay`` is connected with ``QueuedConnection`` to
:meth:`_deliver` on this object's (main) thread, which emits the public
``assistantPanelEvent`` the page listens to. So a token reaches the page on
the GUI thread, in order, whatever thread produced it.

Everything the panel needs from the window is read from the main bridge at
call time -- the open profile, its settings, the key store, the MCP
server's ProfileGate and the screen driver -- never captured, because a
profile switch swaps the database. A switch clears the open conversation,
and so does closing the window.

Past conversations (#1077, owner 2026-11-21) are saved HERE, on the GUI
thread, never by the jobs thread: when a turn's ``turn_end`` reaches
:meth:`_deliver`, the conversation that turn belonged to is written into
the profile it began in (``assistant_conversations``, m051), and only
while that is still the profile open. The panel lists, reopens and deletes
them through :meth:`listConversations`, :meth:`openConversation` and
:meth:`deleteConversation`.

The panel's "Proposing is off" notice carries its own switch (#1077):
:meth:`setWriteEnabled` writes ``device_settings.mcp_write_enabled``
through ``update_settings``, the path Settings -> MCP Server takes. It is a
slot on THIS object, which only the panel's own page can reach: no MCP
tool and no screen command can call it.

Controlling the question bank pane (#1079, owner 2026-11-21) adds three
things here, all on this object for the same reason:

* the message bar's "Control the bank page" switch, :meth:`setBrowserControlEnabled`,
  writing ``device_settings.browser_control_enabled`` (m053), the field
  Settings, Assistant writes;
* the student's answer to a click that looks irreversible,
  :meth:`answerBrowserConfirmation`, the ONLY caller of
  :meth:`app.browser_control.BrowserConfirmations.answer`. The tool waiting
  for it is on the server's side; the request reaches the page as a
  ``browser_confirm`` event through :meth:`_from_jobs`'s queued relay;
* Stop: :meth:`cancel` also stops the confirmations, which ends a waiting
  confirmation, the pane's action under way and every action still to come
  in that turn. A new conversation, a reopened one, a profile switch and the
  window closing stop them too.

The assistant's memory (#1089, owner 2026-11-21) is read and written HERE,
on the GUI thread, through the window's own ``UserDatabase``:

* at Send (and Continue), :meth:`_snapshot_memories` reads the general
  memories, the open exam's (the entry form's session's exam) and the
  pane's bank's (the active bank on the same site as the pane's page, else
  the session's bank), builds the system prompt's block
  (:func:`app.assistant.memory.memory_note`) and copies it onto the
  conversation, which the jobs thread reads (``system_for``);
* the panel's ``remember`` / ``update_memory`` / ``forget_memory`` tools
  (``mcp_tools.assistant_memory``) run on the jobs thread and call
  :meth:`_memory_hop`'s callable, which posts the write to this thread by a
  queued signal and waits for the answer. The write goes into the profile
  the conversation began in, and is refused when another one is open.

Dictation in the message box (#1092, owner 2026-11-22: "Put it in the box",
"One at a time, say why", "Offer the download there") is the entry form's
speech to text, reached through slots HERE that delegate to the one
``SttBridgeMixin`` on the main bridge: one recorder, one transcription
queue, one model download and one microphone lock across both views. The
panel always holds the microphone as :data:`PANEL_MICROPHONE`, whatever its
page sends, and ``microphoneChanged`` relays the main bridge's signal of the
same name so the panel's button greys out while the entry form records, and
says which field has it. The transcript is inserted by the page at the
caret and never sent.

A run over a session (#1102 Wave 3) is started, paused and resumed HERE,
through :class:`app.loop_run_panel.LoopRunPanel`: the run dialog's
:meth:`startLoopRun`, the run strip's :meth:`pauseLoopRun`,
:meth:`resumeLoopRun` and :meth:`endLoopRun`, and :meth:`getLoopRunState`.
The run is driven on this panel's jobs thread (Wave 1's driver); a profile
opening pauses a run a close left running, so Resume is offered after a
restart, and the pane's touch watcher (Wave 2) pauses the run going now.
An outside client's run is offered on the pane's activity bar, through the
same object (``ScreenDriver.outside.loop_runs``).

Questions as choices (#1193 Wave 8, ``ask_user``) are answered HERE too:
the model's questions reach the page as an ``ask_user`` event through
:meth:`_from_jobs`'s queued relay, and :meth:`answerQuestions` is the one
way back, all the answers at once, on the student's own press. The tool
waits with no time limit; Stop, New, a reopen, a profile switch and the
window closing end the wait (:meth:`_stop_browser`), unanswered.

The steps of a long job (#1193 Wave 9, ``set_progress_steps`` and
``mark_progress_step``) are kept on the conversation and drawn here: each
change reaches the page as a ``progress`` event through the same relay, and
:meth:`getPanelState` and :meth:`openConversation` carry the list for a
redraw and a reopen. Nothing on the page answers them, so there is no slot.

A turn's changes (#1193 Wave 10, owner's Q12 "Both") are listed at its end
in the conversation: the page asks :meth:`getTurnChanges` for one turn's
changes, each with what it changed field by field, and offers each one's own
Undo (:meth:`undoTurnChange`, ``undo_assistant_proposal``) and *Undo all of
this turn* (:meth:`undoWholeTurn`, ``undo_assistant_turn``, all or nothing).
The turn's ids are read off the open conversation
(``Conversation.turn_proposal_ids``), never taken from the page, so the page
can undo only what this conversation made, and only in the profile it began
in. After an undo the image files the undone changes no longer need are
swept (``_release_assistant_media``, #1153) and the open pages are told
through the main bridge's ``assistantEvent``
(:func:`app.assistant_notifier.announce_undone`).

Chosen over widening the proposal writer's authorizer: a memory is saved at
once, not proposed, so it needs UPDATE and DELETE as well as INSERT, and
the proposal writer is the connection outside clients use too. Hopping keeps
the authorizer two tables wide and keeps "nothing writes from a second
thread" true for this feature.
"""
from __future__ import annotations

import json
import logging
import weakref
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from PyQt6.QtCore import QObject, Qt, pyqtSignal, pyqtSlot

from app.bridge_test_instrumentation import instrumented_slot

from ..bridge_helpers import serialize_response

__all__ = ["AssistantPanelBridge", "PROFILE_CHANGED_MESSAGE", "SETUP_MESSAGES"]

logger = logging.getLogger(__name__)

#: How to reach Settings, named by its shortcut rather than its menu: on
#: macOS Qt moves "Settings..." out of the File menu into the application
#: menu (its text heuristic gives it PreferencesRole), so "File, then
#: Settings" would point a Mac student at nothing (#174). The shortcut is
#: MainWindow's ``QKeySequence('Ctrl+,')``, which Qt shows as Cmd+, on a Mac.
SETTINGS_SHORTCUT = "Ctrl+, or Cmd+, on a Mac"

#: Why the panel cannot send yet, and what to do. Every sentence names a
#: real control (#174).
SETUP_MESSAGES = {
    'no_profile': "No profile is open. Choose a profile first.",
    'no_provider': ("Choose a model first: open Settings ("
                    + SETTINGS_SHORTCUT + "), then WIMI."),
    'no_key': ("This provider needs your key. Add it in Settings ("
               + SETTINGS_SHORTCUT + "), then WIMI."),
    # The student's own Claude or ChatGPT plan (#1193 Wave 2). The panel
    # draws "Open Settings, WIMI" under each of these (PLAN_SETUP_CODES).
    'not_installed': ("Your plan needs its program on this computer first. In "
                      "Settings (" + SETTINGS_SHORTCUT + "), then WIMI, press "
                      "Download, or Use the one on this computer."),
    'version_unsupported': ("The copy of the program WIMI was told to use is a "
                            "version it does not work with. Settings ("
                            + SETTINGS_SHORTCUT + "), then WIMI, shows its version "
                            "and offers Download."),
    'not_signed_in': ("Sign in to your plan first: in Settings ("
                      + SETTINGS_SHORTCUT + "), then WIMI, choose how this "
                      "profile signs in."),
    'computer_signed_out': ("This computer's sign-in for your plan was signed out. "
                            "In Settings (" + SETTINGS_SHORTCUT + "), then WIMI, "
                            "choose how this profile signs in again."),
}

#: The setup codes whose message the panel follows with a press that opens
#: Settings, WIMI, at the plan section (#1193 Wave 2).
PLAN_SETUP_CODES = ('not_installed', 'version_unsupported', 'not_signed_in',
                    'computer_signed_out')


#: The plans' names for the panel's model line (#1223).
PLAN_LINE_NAMES = {'claude_plan': 'Claude', 'chatgpt_plan': 'ChatGPT'}


def anki_changes_on(db) -> bool:
    """Whether an assistant can change the student's Anki on this computer
    (#1258): m062's change switch, and the read switch it needs (#1203).
    ``mcp_write_enabled`` is not consulted: it does not gate Anki (#1203
    Q8), which is why the "Changing things is off" notice names the
    exception while this is true (owner, #1258 comment 17055)."""
    return bool(db.is_assistant_anki_read_enabled()
                and db.is_assistant_anki_change_enabled())


def model_line(provider: Any, model: Any) -> str:
    """The line under the panel's status naming the model in use
    (``#assistant-model``). A chosen model reads as it always has, e.g.
    "claude-opus-5-5 (hosted)". A plan left on the engine's default stores
    no model (Settings' *The engine's default*), and the line said nothing
    there (#1223); it now names the default. Empty when no model applies."""
    model = str(model or '').strip()
    if model:
        return model + (' (on this computer)' if provider == 'local' else ' (hosted)')
    plan = PLAN_LINE_NAMES.get(provider)
    if plan:
        return plan + "'s default model (hosted)"
    return ''


#: A reopened conversation too long to hand a new engine session whole
#: (#1193 N3). The panel offers the two answers under it.
LONG_CONVERSATION_MESSAGE = (
    "This conversation is too long to give {plan} in full. Send the latest "
    "part, with a note that earlier turns are left out, or start fresh? "
    "Either way this conversation stays in Past conversations.")


#: A tool call refused because the profile changed under the conversation.
PROFILE_CHANGED_MESSAGE = (
    "The profile open in WIMI changed while this conversation was going on, "
    "so WIMI did nothing here. Start a new conversation in the "
    "profile that is open now.")


#: Who the panel is when it holds the microphone (#1092). The label is what
#: the entry form's button names while the panel is recording.
PANEL_MICROPHONE = {"holder": "panel:message", "label": "WIMI message box"}

#: Whose removal waits are the panel's (#1117 Wave 2), as against an
#: outside client's, which are keyed by the client's name.
PANEL_OWNER = "panel"

#: The panel's speech slots when the main bridge has none (a test double).
NO_SPEECH_MESSAGE = "Speech to text is not available in this window."

#: Opening a past conversation while the assistant is answering (#1077).
BUSY_OPEN_MESSAGE = ("WIMI is still answering. Wait for it, or press "
                     "Stop, then open the conversation.")

#: Longest selection taken from the question-bank pane (#1024). A page's
#: whole text can be very long; the model needs the question, not the site.
MAX_QUOTE_CHARS = 20_000

QUOTE_CUT_NOTE = "(The selection was longer; WIMI kept the first {n:,} characters.)"


def quote_selection(text: str) -> str:
    """The pane's selected text as it goes into the message box (#1024): a
    Markdown block quote, cut to :data:`MAX_QUOTE_CHARS`, then an empty line
    for the student's question. Empty when nothing but whitespace was
    selected."""
    clean = (text or "").replace("\r\n", "\n").replace("\r", "\n").replace("\u2029", "\n")
    clean = clean.strip()
    if not clean:
        return ""
    cut = len(clean) > MAX_QUOTE_CHARS
    if cut:
        clean = clean[:MAX_QUOTE_CHARS].rstrip()
    lines = ["> " + line if line.strip() else ">" for line in clean.split("\n")]
    if cut:
        lines += [">", "> " + QUOTE_CUT_NOTE.format(n=MAX_QUOTE_CHARS)]
    return "\n".join(lines) + "\n\n"


class AssistantPanelBridge(QObject):
    #: Every event of the conversation, as JSON, on the GUI thread.
    assistantPanelEvent = pyqtSignal(str)
    #: From the jobs thread to :meth:`_deliver`, queued.
    _relay = pyqtSignal(str)
    #: A callable to run on the GUI thread (#1089's memory writes), queued.
    _gui_call = pyqtSignal(object)
    #: The main bridge's ``microphoneChanged``, relayed to this page (#1092).
    microphoneChanged = pyqtSignal(str)

    #: How long a memory tool waits for the GUI thread.
    MEMORY_TIMEOUT_S = 10.0

    def __init__(self, main_bridge, parent: Optional[QObject] = None, *,
                 transport_factory: Optional[Callable[[], Any]] = None,
                 step_cap: Optional[int] = None):
        super().__init__(parent)
        self._bridge = main_bridge
        self._jobs = None
        #: Tests hand the providers an ``httpx.MockTransport`` through this.
        self._transport_factory = transport_factory
        self._step_cap = step_cap
        self._controller = None
        #: conversation -> (user_id, db_path) of the profile it began in.
        self._pins = weakref.WeakKeyDictionary()
        #: Text the student sent from the question-bank pane (#1024), waiting
        #: for the panel's page to take it. Taken once.
        self._pending_quote: Optional[str] = None
        #: job id -> the conversation that turn belongs to, so its
        #: turn_end saves THAT conversation even after a New conversation
        #: or a reopen replaced it in the panel (#1077).
        self._job_conversations: Dict[int, Any] = {}
        #: The conversation whose last turn used its steps, while Continue
        #: may carry it on (#1079); None otherwise.
        self._continue_for = None
        self._relay.connect(self._deliver, Qt.ConnectionType.QueuedConnection)
        self._gui_call.connect(self._run_gui_call, Qt.ConnectionType.QueuedConnection)
        #: How a memory write reaches the GUI thread (#1089). Tests, which
        #: run no Qt event loop, replace it with a queue they drain on the
        #: main thread, as they hand ``turn_end`` to ``_deliver``.
        self._post_to_gui: Callable[[Callable[[], None]], None] = self._gui_call.emit
        loaded = getattr(main_bridge, 'userDatabaseLoaded', None)
        if loaded is not None:
            loaded.connect(self._on_profile_loaded)
        microphone = getattr(main_bridge, 'microphoneChanged', None)
        if microphone is not None:
            microphone.connect(self.microphoneChanged.emit)
        #: True while this object's own Undo slot runs (#1269): its reply
        #: already carries the turn's list, so the change it announces is
        #: not relayed back as a redraw that would wipe that reply's message.
        self._undoing_here = False
        # #1269: a turn's changes card learns that an Anki change finished
        # (the ``wimi-anki`` worker's ``assistant_undo`` job, settled on the
        # GUI thread) the way the Assistant changes page does: the main
        # bridge's ``proposals_changed``. Only that kind is relayed, as
        # ``turn_changes_changed``; screen commands never reach this page.
        main_event = getattr(main_bridge, 'assistantEvent', None)
        if main_event is not None:
            main_event.connect(self._on_main_assistant_event)
        #: Loop runs (#1102 Wave 3). A profile already open at start is
        #: settled here: a run the last close left running comes back paused.
        from app.loop_run_panel import LoopRunPanel
        self._loops = LoopRunPanel(self)
        self._loops.attach()
        self._loops.settle()
        #: Questions the model asked with ``ask_user`` (#1193 Wave 8), waiting
        #: for the student's answers. Events go through :meth:`_from_jobs`,
        #: read at call time so a test's stand-in sees them too.
        from app.assistant.questions import QuestionWaits
        self._questions = QuestionWaits()
        self._questions.notify = lambda event: self._from_jobs(event)

    def _on_main_assistant_event(self, text: str) -> None:
        """The main bridge's ``assistantEvent``: on ``proposals_changed``
        (a change was made, undone or settled anywhere, an Anki job's finish
        included), tell the panel's page to read its turns' changes again.
        Nothing else of that signal reaches the panel."""
        if self._undoing_here or '"proposals_changed"' not in str(text or ''):
            return
        try:
            event = json.loads(text)
        except ValueError:
            return
        if isinstance(event, dict) and event.get('kind') == 'proposals_changed':
            self.assistantPanelEvent.emit(json.dumps({'kind': 'turn_changes_changed'}))

    # -- the jobs ------------------------------------------------------------

    def _pinned_resolver(self, conversation):
        """The served profile, but only while it is still the profile this
        conversation began in. ``selectProfile`` assigns the new database
        before it emits ``userDatabaseLoaded`` (and so before the clear), so
        a tool call starting in that window would otherwise be answered
        from -- or file a proposal into -- the profile just opened, with ids
        the model took from the old one."""
        from mcp_tools.context import ProfileUnavailable
        bridge = self._bridge
        pinned = self._pin_of(conversation)

        def resolve():
            served = bridge._mcp_served_profile()
            if pinned is not None and (served.user_id, Path(served.db_path)) != pinned:
                raise ProfileUnavailable('profile_changed', PROFILE_CHANGED_MESSAGE)
            return served
        return resolve

    def _pin_of(self, conversation):
        """The ``(user_id, db_path)`` a conversation is pinned to: the one
        :meth:`_pin` recorded at Send, or, for a loop run's question (#1102
        Wave 1), the ``profile`` its run scope carries, which the GUI thread
        copied when the run started. The run's conversations are made on the
        jobs thread, so they are never written into ``_pins``."""
        pinned = self._pins.get(conversation)
        if pinned is None:
            scope = getattr(conversation, 'loop_scope', None)
            profile = scope.get('profile') if isinstance(scope, dict) else None
            if profile:
                pinned = (int(profile[0]), Path(profile[1]))
        return pinned

    def _pin(self, conversation) -> None:
        """On the GUI thread, at send: remember the profile a conversation
        belongs to, the first time it sends."""
        db = getattr(self._bridge, 'user_db', None)
        if db is not None and conversation not in self._pins:
            self._pins[conversation] = (db.user_id, Path(db.db_path))

    def _panel_context_for(self, conversation):
        """The panel's server context for one conversation: the same for
        every engine, so every safeguard behind the tools comes along."""
        from app.assistant.client import panel_context
        bridge = self._bridge
        return panel_context(
            app_data_dir=Path(bridge._mcp_app_data_dir() or '.'),
            profile_resolver=self._pinned_resolver(conversation),
            gate=bridge._mcp_profile_gate(),
            screen=lambda: getattr(bridge, '_screen_driver', None),
            student_messages=conversation.student_messages,
            open_session=conversation.open_session,
            # In a loop run (#1102) the hop queues a memory instead of
            # asking (:meth:`_memory_in_run`).
            memory=self._memory_hop(conversation),
            apply=self._apply_hop(conversation),
            loop_run=getattr(conversation, 'loop_scope', None),
            # #1153 Wave 3: an image the model sends is stored by the
            # window's own MediaManager, on this thread.
            media=self._media_hop(conversation),
            # #1193 Wave 8: questions to the student, answered in this panel.
            ask_user=self._ask_hop(conversation),
            # #1193 Wave 9: a long job's steps, drawn in this panel.
            progress=self._progress_hop(conversation),
            # #1203 Wave 1: Anki reads on the window's one Anki worker.
            anki=self._anki_hop(),
        )

    def _open_session_for(self, conversation):
        from app.assistant.client import build_panel_server, open_panel_session
        return open_panel_session(build_panel_server(self._panel_context_for(conversation)))

    def _policy_server_for(self, conversation, turn_policy):
        """The conversation's server with a turn policy applied around every
        tool call, for the ChatGPT engine (#1193 Wave 4), which serves it to
        Codex over the panel-scoped HTTP endpoint."""
        from app.assistant.client import panel_policy_server_opener
        return panel_policy_server_opener(self._panel_context_for)(conversation, turn_policy)

    def _server_for(self, conversation):
        """The conversation's server itself, for the Claude engine (#1193
        Wave 3), which serves it to its own program in process."""
        from app.assistant.client import panel_server_opener
        return panel_server_opener(self._panel_context_for)(conversation)

    def _anki_hop(self):
        hop = getattr(self._bridge, '_assistant_anki_hop', None)
        return hop() if callable(hop) else None

    @property
    def jobs(self):
        if self._jobs is None:
            from app.assistant.client import panel_system_prompt
            from app.assistant.jobs import AssistantJobs
            kwargs = {}
            if self._step_cap is not None:
                kwargs['step_cap'] = self._step_cap
            self._jobs = AssistantJobs(
                self._open_session_for, self._from_jobs, system=panel_system_prompt,
                system_for=lambda conv: panel_system_prompt(
                    memories=conv.memory_note(), undone=conv.undone_note()),
                **kwargs)
        return self._jobs

    def _from_jobs(self, event: Dict[str, Any]) -> None:
        """On the jobs thread: queue the event to the GUI thread."""
        try:
            self._relay.emit(json.dumps(event))
        except RuntimeError:
            pass  # this object is being destroyed at quit

    def _deliver(self, text: str) -> None:
        self.assistantPanelEvent.emit(text)
        if '"loop_' in text:
            try:
                event = json.loads(text)
            except ValueError:
                event = None
            progress = self._loops.on_event(event) if isinstance(event, dict) else None
            if progress is not None:
                self.assistantPanelEvent.emit(json.dumps(progress))
        if '"turn_end"' in text:
            try:
                event = json.loads(text)
            except ValueError:
                return
            if event.get("kind") == "turn_end":
                conversation = self._job_conversations.get(event.get("job_id"))
                if (event.get("state") == "step_cap" and conversation is not None
                        and self._jobs is not None and conversation is self._jobs.conversation):
                    self._continue_for = conversation
                self._save_after_turn(event.get("job_id"))

    # -- past conversations (#1077) -----------------------------------------

    def _save_after_turn(self, job_id) -> None:
        """On the GUI thread: write the conversation a finished turn belongs
        to into the profile it began in. Never into another profile: after a
        switch the pin no longer matches and the turn is not saved."""
        conversation = self._job_conversations.pop(job_id, None)
        if conversation is None or conversation.discarded:
            return
        db = getattr(self._bridge, 'user_db', None)
        pinned = self._pin_of(conversation)
        if db is None or pinned is None or (db.user_id, Path(db.db_path)) != pinned:
            return
        if not conversation.student_messages():
            # A first send that failed was taken back (#1105): there is
            # nothing to save yet, and the store would refuse it.
            return
        try:
            conversation.stored_id = db.save_assistant_conversation(
                conversation.stored_id, messages=conversation.wire(),
                provider=conversation.provider, model=conversation.model)
        except Exception as exc:  # noqa: BLE001 - a failed save never breaks the panel
            logger.warning("assistant conversation not saved: %s", type(exc).__name__)
            return
        session = getattr(conversation, 'engine_session', None)
        if session and conversation.stored_id is not None:
            # #1193 Q7: which engine session (a Claude session, a Codex
            # thread) this conversation ran under, kept beside this profile's
            # engine folder (never in a .wimi), so a reopen on this computer
            # resumes it.
            engine = 'codex' if session.get('kind') == 'chatgpt_plan' else 'claude'
            folder = self._engine_folder(db, engine)
            if folder is not None:
                from app.assistant.engines.claude_plan import remember_session
                remember_session(folder, conversation.stored_id, session)
        self.assistantPanelEvent.emit(json.dumps(
            {"kind": "conversations_changed", "open_id": conversation.stored_id}))

    def _on_profile_loaded(self, _user_id) -> None:
        self._continue_for = None
        self._questions.stop("profile_changed")
        self._stop_browser()
        # #1117: an outside client's memory prompt has no time limit and is
        # about the profile that was open; end it, unanswered (the memory
        # stays waiting there and is asked again when it next opens).
        driver = getattr(self._bridge, '_screen_driver', None)
        outside = getattr(driver, 'outside', None)
        if outside is not None:
            outside.release_memory_prompts("stopped")
            # #1153 Wave 4: and every client's wait to read an image file,
            # which has no time limit either.
            outside.release_file_reads("stopped")
        # #1117 Wave 2: and every client's wait on a removal, which is about
        # the profile that was open (the removal stays pending there).
        waits = self._removal_waits()
        if waits is not None:
            waits.release("profile_changed")
        if self._jobs is not None:
            self._jobs.clear()
        # #1102 Wave 3: the run that was going belonged to the profile that
        # closed; the one that opened may hold a run a close left running.
        self._loops.attach()
        self._loops.settle()
        # The profile that opened may hold memories still waiting for an
        # answer; the page lists them (the 'cleared' event redraws too, but
        # only when a conversation was there to clear).
        self.assistantPanelEvent.emit(json.dumps({"kind": "pending_memories_changed"}))

    # -- the pane's control (#1079) ------------------------------------------

    def _confirmations(self):
        """The screen driver's confirmations, with this panel as the one
        that is asked. ``None`` when there is no window driver."""
        driver = getattr(self._bridge, '_screen_driver', None)
        confirmations = getattr(driver, 'confirmations', None)
        if confirmations is not None and confirmations.notify is None:
            confirmations.notify = self._from_jobs
        return confirmations

    def _stop_browser(self) -> None:
        """Stop, New, reopening a conversation, a profile switch and the
        window closing: the pane's confirmations stop, and so does every
        wait for the student's answer on a removal the panel asked for
        (#1117 Wave 2). Those removals stay pending in the review list."""
        confirmations = self._confirmations()
        if confirmations is not None:
            confirmations.stop()
        waits = self._removal_waits()
        if waits is not None:
            waits.release("stopped", owner=PANEL_OWNER)
        # #1193 Wave 8: and every question the model is waiting on.
        self._questions.stop()

    def _removal_waits(self):
        getter = getattr(self._bridge, '_proposal_waits', None)
        return getter() if callable(getter) else None

    # -- the assistant's changes (#1117 Wave 2) -------------------------------

    def _apply_hop(self, conversation) -> Callable[[int, dict], dict]:
        """The callable :func:`mcp_tools.proposals.propose` calls once it has
        recorded a change, on a worker thread: apply it on this (GUI) thread
        through the window's own ``UserDatabase``, in the profile the
        conversation began in, or for a removal open the proposals dialog and
        wait for the student's answer with no time limit
        (:func:`app.assistant.direct_changes.apply_now`). Stop, New,
        reopening a conversation, a profile switch and the window closing end
        that wait (:meth:`_stop_browser`); the removal stays pending."""
        from app.assistant.direct_changes import apply_now

        def on_gui(work, timeout):
            def run():
                db = self._memory_db(conversation)
                if db is None:
                    return {"ok": False, "code": "profile_changed",
                            "message": PROFILE_CHANGED_MESSAGE}
                return work(db)
            return self._on_gui(run, "change", timeout, failure={
                "ok": False, "code": "apply_failed",
                "message": "WIMI could not make the change just now; WIMI's "
                           "log may say why."})

        def hop(proposal_id: int, _who: dict) -> dict:
            waits = self._removal_waits()
            if waits is None:
                from app.assistant.direct_changes import ProposalWaits
                waits = ProposalWaits()
            return apply_now(
                proposal_id, on_gui=on_gui, waits=waits, owner=PANEL_OWNER,
                open_dialog=self._open_removal_dialog,
                announce=self._announce_applied,
                # #1203 Wave 1: a change in Anki is made by the bridge's job.
                start_remote=self._start_remote_hop(),
                settle=getattr(self._bridge, '_anki_settle', None))
        return hop

    def _start_remote_hop(self):
        start = getattr(self._bridge, 'start_assistant_anki_apply', None)
        if not callable(start):
            return None
        return lambda db, pid: start(pid, surface='direct', db=db)

    # -- questions to the student (#1193 Wave 8) ------------------------------

    def _ask_hop(self, conversation) -> Callable[[list], dict]:
        """The callable ``ask_user`` calls on a worker thread: draw the
        questions in this panel and wait for the student's answers with no
        time limit (:class:`app.assistant.questions.QuestionWaits`). A loop
        run's question never asks (the tool refuses first, owner's Q11), and
        a conversation that is no longer the panel's open one is not asked
        for: its answers would land in a turn nobody can see."""
        from mcp_tools.proposals import ASK_USER_IN_RUN_CODE, ASK_USER_IN_RUN_MESSAGE

        def hop(questions: list) -> dict:
            if getattr(conversation, 'loop_scope', None):
                return {"error": ASK_USER_IN_RUN_MESSAGE, "code": ASK_USER_IN_RUN_CODE}
            jobs = self._jobs
            if jobs is None or jobs.conversation is not conversation:
                from app.assistant.questions import NOT_ANSWERED
                return {"answered": False, "reason": "not_open",
                        "message": NOT_ANSWERED["not_open"]}
            return self._questions.request(questions)
        return hop

    # -- the steps of a long job (#1193 Wave 9) ------------------------------

    def _progress_hop(self, conversation) -> Callable[[str, dict], dict]:
        """The callable the progress tools call, on the server's thread: change
        the list ``conversation`` holds (under its own lock) and, while it is
        the panel's open conversation, send the page a ``progress`` event to
        redraw it. Nothing waits and nothing touches Qt here; the event goes
        through :meth:`_from_jobs`'s queued relay. A run's question never
        reaches this (the tools are not registered there), and refuses if it
        does."""
        from mcp_tools.progress import IN_RUN_MESSAGE

        def hop(action: str, args: dict) -> dict:
            if getattr(conversation, 'loop_scope', None):
                return {"error": IN_RUN_MESSAGE, "code": "unattended_run"}
            try:
                if action == "set":
                    reply = conversation.set_progress(args.get("title"), args.get("steps"))
                else:
                    reply = conversation.mark_progress_step(args.get("step"), args.get("state"))
            except ValueError as exc:
                return {"error": "Nothing was changed. " + str(exc), "code": "bad_steps"}
            jobs = self._jobs
            if jobs is not None and jobs.conversation is conversation:
                self._from_jobs({"kind": "progress", "plan": reply["plan"],
                                 "changed": reply.get("changed")})
            return reply
        return hop

    #: How long an image save waits for this (GUI) thread.
    MEDIA_TIMEOUT_S = 30.0

    def _media_hop(self, conversation) -> Callable[[str, dict], dict]:
        """The callable the image tools call (#1153 Wave 3), on a worker of
        the jobs thread: save an image the model sent, or remove one no
        change needs, on this (GUI) thread with the window's own
        ``MediaManager`` (:func:`app.assistant.media_release.media_op`), in
        the profile the conversation began in. No database row is written
        here; the change itself goes through :meth:`_apply_hop`."""
        from app.assistant.media_release import media_op

        def hop(action: str, args: dict) -> dict:
            def run():
                db = self._memory_db(conversation)
                manager = getattr(self._bridge, 'media_manager', None)
                if db is None or manager is None or getattr(manager, 'user_id', None) != db.user_id:
                    return {"ok": False, "code": "profile_changed",
                            "message": PROFILE_CHANGED_MESSAGE}
                return media_op(db, manager, action, args)
            return self._on_gui(run, "image", self.MEDIA_TIMEOUT_S, failure={
                "ok": False, "code": "media_failed",
                "message": "WIMI could not store the image just now; WIMI's "
                           "log may say why."})
        return hop

    def _open_removal_dialog(self, proposal_id: int) -> None:
        opener = getattr(self._bridge, '_open_removal_dialog', None)
        if callable(opener):
            opener(proposal_id)

    def _announce_applied(self, db, outcome: Dict[str, Any]) -> None:
        announce = getattr(self._bridge, '_announce_applied', None)
        if callable(announce):
            announce(db, outcome)

    def offer_quote(self, selected_text: str) -> bool:
        """The student chose *Send selection to WIMI* in the pane
        (#1024). Keep the quote for the page and tell it; a page that is not
        loaded yet takes it when it starts. Never sends anything to the
        model: the student adds their question and presses Send."""
        quote = quote_selection(selected_text)
        if not quote:
            return False
        self._pending_quote = quote
        self.assistantPanelEvent.emit(json.dumps({"kind": "quote"}))
        return True

    def release_microphone(self) -> bool:
        """The panel's page is loading again or going away (#1092): a
        recording it held is discarded and the microphone freed."""
        release = getattr(self._bridge, 'release_microphone_for_view', None)
        if release is None:
            return False
        try:
            return bool(release('panel'))
        except Exception as exc:  # noqa: BLE001
            logger.warning("assistant panel microphone release: %s", type(exc).__name__)
            return False

    def shutdown(self) -> None:
        """Window close: drop the conversation and stop the jobs thread."""
        self._continue_for = None
        self._loops.close()
        self._questions.stop("closing")
        self._stop_browser()
        self.release_microphone()
        if self._jobs is not None:
            self._jobs.shutdown()

    # -- the assistant's memory (#1089) -------------------------------------

    def _run_gui_call(self, fn) -> None:
        fn()

    def _on_gui(self, work: Callable[[], Dict[str, Any]], what: str,
                timeout: Optional[float] = None, *,
                failure: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Run ``work`` on this (GUI) thread and wait for its answer; called
        on the jobs thread (or, for a change tool, a worker of it). Work the
        GUI reaches after the wait gave up is not run, so a write is never
        done late. ``failure`` is the answer when ``work`` raises; a memory
        write's by default."""
        import threading
        from PyQt6.QtCore import QThread
        if QThread.currentThread() is self.thread():
            return {"ok": False, "code": "wrong_thread",
                    "message": "A write was asked for from WIMI's window thread."}
        done = threading.Event()
        box: Dict[str, Any] = {}
        waiting = [True]

        def run() -> None:
            if not waiting[0]:
                return  # the tool stopped waiting: do not write late
            try:
                box["result"] = work()
            except Exception as exc:  # noqa: BLE001 - the tool must get an answer
                logger.warning("assistant %s: %s", what, type(exc).__name__)
                box["result"] = dict(failure) if failure is not None else {
                    "ok": False, "code": "memory_failed",
                    "message": "WIMI could not change its memory. "
                               "WIMI's log may say why."}
            done.set()

        try:
            self._post_to_gui(run)
        except RuntimeError:
            return {"ok": False, "code": "closing", "message": "The assistant panel is closing."}
        if not done.wait(self.MEMORY_TIMEOUT_S if timeout is None else timeout):
            waiting[0] = False
            return {"ok": False, "code": "not_ready",
                    "message": "WIMI's window did not answer in time. Try again in a moment."}
        return box["result"]

    def _memory_hop(self, conversation) -> Callable[[str, dict], dict]:
        """The callable the memory tools call, on the jobs thread.

        A memory saved or edited after the assistant read or controlled the
        question bank page since the student's last message
        (:meth:`Conversation.touched_bank_page`) waits for the student's OK
        (#1089, owner 2026-11-21: "Ask me for those"): it is checked on the
        GUI thread first, so the student is never asked about one that would
        be refused, then the panel shows an Allow / Don't row through #1079's
        :class:`app.browser_control.BrowserConfirmations` -- only a press the
        page marks as the student's own answers it.

        **Since #1117 Wave 0 (owner decision 7) it waits with no time
        limit, and the memory is written first, as waiting.** The rules are
        checked and the memory (or the edit) is written pending on the GUI
        thread, into the pinned profile; Allow makes it active and Don't
        deletes it. Stop, New, reopening a conversation, a profile switch and
        closing the window end the wait unanswered: the memory stays
        waiting, the tool's reply says so
        (:func:`app.assistant.memory_ops.waiting`), and the panel lists it
        with Allow and Don't, now and whenever that profile next opens, as
        Settings does. Every other memory, and every forget, is written at
        once."""
        def hop(op: str, args: dict) -> dict:
            args = dict(args or {})
            if getattr(conversation, 'loop_scope', None):
                return self._memory_in_run(conversation, op, args)
            if op in ("remember", "update") and conversation.touched_bank_page():
                staged = self._on_gui(
                    lambda: self._memory_op(conversation, op, args, stage=True), op)
                if not staged.get("ok"):
                    return staged
                if not staged.get("duplicate"):
                    outcome = self._ask_to_remember(staged, op)
                    if outcome in ("allow", "deny"):
                        return self._on_gui(lambda: self._resolve_memory(
                            conversation, staged, outcome == "allow"), op)
                    self._from_jobs({"kind": "pending_memories_changed"})
                    from app.assistant.memory_ops import waiting
                    return waiting(op)
            return self._on_gui(lambda: self._memory_op(conversation, op, args), op)
        return hop

    def _memory_in_run(self, conversation, op: str, args: Dict[str, Any]) -> Dict[str, Any]:
        """A memory tool inside a loop run (#1102, owner: "Queue them for
        later"). A save or an edit is written WAITING (m056) and the run
        carries on: nobody is asked inside the run, and the student allows
        or refuses it afterwards where waiting memories are listed (the
        panel and Settings). A forget is queued the same way (owner: "Queue
        it too", m060): the memory stays in use until the student allows
        forgetting it."""
        if op not in ("remember", "update", "forget"):
            return self._on_gui(lambda: self._memory_op(conversation, op, args), op)
        staged = self._on_gui(
            lambda: self._memory_op(conversation, op, args, stage=True), op)
        if not staged.get("ok") or staged.get("duplicate"):
            if staged.get("ok"):
                return self._on_gui(lambda: self._memory_op(conversation, op, args), op)
            return staged
        self._from_jobs({"kind": "pending_memories_changed"})
        from app.assistant.memory_ops import queued_in_run
        return queued_in_run(op)

    def _ask_to_remember(self, staged: Dict[str, Any], op: str = "remember") -> str:
        """On the jobs thread: the Allow / Don't row, and its outcome. It
        waits until the student answers or the wait is ended (#1117)."""
        confirmations = self._confirmations()
        if confirmations is None:
            return "no_panel"
        return confirmations.request(
            action="remember", label=staged.get("text") or "",
            host=staged.get("where") or "", text=staged.get("text") or "",
            wait_forever=True,
            extra={"memory_id": staged.get("memory_id"), "memory_kind": op})

    def _resolve_memory(self, conversation, staged: Dict[str, Any],
                        allow: bool) -> Dict[str, Any]:
        """On the GUI thread: the student's answer to the row, applied to
        the memory it is about, in the pinned profile."""
        from app.assistant.memory_ops import resolve_memory
        db = self._memory_db(conversation)
        if db is None:
            return {"ok": False, "code": "profile_changed", "message": PROFILE_CHANGED_MESSAGE}
        return resolve_memory(db, staged.get("memory_id"), allow,
                              expect_text=staged.get("text"))

    def _pending_memories(self) -> list:
        """On the GUI thread: the open profile's memories waiting for an
        answer, as the panel draws them, less any the panel is asking about
        right now (that row is already on the page)."""
        from app.assistant.memory_ops import pending_item
        db = getattr(self._bridge, 'user_db', None)
        if db is None:
            return []
        confirmations = self._confirmations()
        live = {p.get("memory_id") for p in (
            confirmations.pending() if confirmations is not None else [])}
        driver = getattr(self._bridge, '_screen_driver', None)
        outside = getattr(driver, 'outside', None)
        if outside is not None:
            live |= {p.get("memory_id") for p in outside.pending()}
        try:
            rows = db.list_pending_assistant_memories()
        except Exception as exc:  # noqa: BLE001 - the panel still draws
            logger.warning("assistant pending memories: %s", type(exc).__name__)
            return []
        return [pending_item(r) for r in rows if r.get("id") not in live]

    def _memory_db(self, conversation):
        """The window's database, but only while it is the profile this
        conversation began in."""
        db = getattr(self._bridge, 'user_db', None)
        pinned = self._pin_of(conversation)
        if db is None or pinned is None or (db.user_id, Path(db.db_path)) != pinned:
            return None
        return db

    def _memory_op(self, conversation, op: str, args: Dict[str, Any], *,
                   check_only: bool = False, stage: bool = False) -> Dict[str, Any]:
        """On the GUI thread: one memory tool's write, or with
        ``check_only`` its rules alone (``{ok, text, where, duplicate}``),
        or with ``stage`` the write as waiting for the student (#1117).
        The rules are :func:`app.assistant.memory_ops.apply_memory_op`'s,
        which the in-app server's outside hop shares (#1104)."""
        from app.assistant.memory_ops import apply_memory_op
        db = self._memory_db(conversation)
        if db is None:
            return {"ok": False, "code": "profile_changed", "message": PROFILE_CHANGED_MESSAGE}
        return apply_memory_op(db, op, args, context=conversation.memory_context(),
                               conversation_id=conversation.stored_id,
                               check_only=check_only, stage=stage)

    def _snapshot_memories(self, conversation) -> None:
        """On the GUI thread, at Send and Continue: the open exam, the
        pane's bank and their memories, copied onto the conversation. A
        failure leaves the conversation with no memories, never a failed
        Send."""
        from app.assistant.memory import memory_note
        db = getattr(self._bridge, 'user_db', None)
        if db is None:
            conversation.set_memory_context("")
            return
        try:
            from app.assistant.memory_ops import pane_memory_context
            exam, bank = pane_memory_context(db, self._pane_url(),
                                             conversation.open_session())
            memories = db.assistant_memories_for(exam_id=exam[0] if exam else None,
                                                 bank_id=bank[0] if bank else None)
            note, shown = memory_note(memories, exam=exam, bank=bank)
            conversation.set_memory_context(note, exam, bank)
            if shown:
                db.touch_assistant_memories(shown)
        except Exception as exc:  # noqa: BLE001 - memories never stop a Send
            logger.warning("assistant memories not read: %s", type(exc).__name__)
            conversation.set_memory_context("")

    def _snapshot_undone(self, conversation) -> None:
        """On the GUI thread, at Send and Continue (#1128): which of this
        conversation's changes the student has undone, copied onto it as
        the system prompt's block. A failure leaves no block, never a
        failed Send."""
        from app.assistant.undone import undone_note
        db = getattr(self._bridge, 'user_db', None)
        ids = conversation.proposal_ids()
        if db is None or not ids:
            conversation.set_undone_note("")
            return
        try:
            conversation.set_undone_note(undone_note(db.undone_proposal_names(ids)))
        except Exception as exc:  # noqa: BLE001 - this never stops a Send
            logger.warning("undone changes not read: %s", type(exc).__name__)
            conversation.set_undone_note("")

    def _pane_url(self) -> str:
        getter = getattr(self._bridge, '_get_browser_pane_controller', None)
        try:
            controller = getter() if callable(getter) else None
            status = controller.get_status() if controller is not None else None
        except Exception:  # noqa: BLE001 - no pane is no bank
            return ""
        return str((status or {}).get('url') or '')

    # -- building the provider ----------------------------------------------

    def _entry_form_session(self):
        """On the GUI thread, at Send: the review session the entry form is
        on (#831 Wave 4), from the question-bank pane's controller, which
        the entry form tells (``setBrowserPaneSession``) and every page load
        clears. Copied onto the conversation, so the jobs thread never
        touches a Qt object. ``None`` when no entry form is open."""
        getter = getattr(self._bridge, '_get_browser_pane_controller', None)
        try:
            controller = getter() if callable(getter) else None
        except Exception:  # noqa: BLE001 - no pane is no session
            controller = None
        value = getattr(controller, 'session_id', None)
        return value if isinstance(value, int) and not isinstance(value, bool) else None

    def _setup_problem(self):
        """``(code, sentence)`` when the panel cannot send, else ``None``."""
        from app.assistant.keystore import NO_STORE_MESSAGE
        from app.assistant.providers import needs_key
        db = getattr(self._bridge, 'user_db', None)
        if db is None:
            return 'no_profile', SETUP_MESSAGES['no_profile']
        settings = db.get_all_settings()
        kind = settings.get('assistant_provider')
        if kind in ('claude_plan', 'chatgpt_plan'):
            # The student's own plan (#1193 Wave 2): the program, then the
            # sign-in. The model may be the engine's default (none stored).
            code = None
            checker = getattr(self._bridge, 'engine_setup_problem', None)
            try:
                code = checker(kind) if callable(checker) else 'not_installed'
            except Exception as exc:  # noqa: BLE001 - never stops the panel drawing
                logger.warning("plan setup check: %s", type(exc).__name__)
                code = 'not_installed'
            if code is None:
                return None  # #1193 Waves 3 and 4: the plan's engine runs the turn
            return code, SETUP_MESSAGES.get(code, SETUP_MESSAGES['not_installed'])
        if not kind or not settings.get('assistant_model'):
            return 'no_provider', SETUP_MESSAGES['no_provider']
        if needs_key(kind):
            store = self._bridge._assistant_keystore()
            if not store.available():
                return 'no_credential_store', NO_STORE_MESSAGE
            if not store.has(db.get_profile_uuid(), kind):
                return 'no_key', SETUP_MESSAGES['no_key']
        return None

    def _step_limit(self) -> Optional[int]:
        """On the GUI thread, when a turn starts: how many steps it may take
        (#1095). A ``step_cap`` handed to the constructor (tests) wins;
        otherwise the profile's Settings, Assistant value, which is the
        default of 50 until the student changes it. The jobs thread imports
        no database, so the number travels with the turn, as the provider
        does; a change applies from the next message."""
        if self._step_cap is not None:
            return self._step_cap
        db = getattr(self._bridge, 'user_db', None)
        if db is None:
            return None
        try:
            return db.get_assistant_step_limit()
        except Exception as exc:  # noqa: BLE001 - the default is always safe
            logger.warning("assistant step limit: %s", type(exc).__name__)
            return None

    def _repeat_stop(self) -> Optional[int]:
        """On the GUI thread, when a turn starts: when the repetition guard
        ends it (#1095). The profile's Settings, Assistant value: the
        default of 5 until changed, ``0`` for never. Read like the step limit."""
        db = getattr(self._bridge, 'user_db', None)
        if db is None:
            return None
        try:
            return db.get_assistant_repeat_stop()
        except Exception as exc:  # noqa: BLE001 - the default is always safe
            logger.warning("assistant repeat stop: %s", type(exc).__name__)
            return None

    def _provider(self):
        from app.assistant.providers import make_provider
        db = self._bridge.user_db
        settings = db.get_all_settings()
        kind = settings['assistant_provider']
        key = self._bridge._assistant_keystore().get(db.get_profile_uuid(), kind)
        transport = self._transport_factory() if self._transport_factory else None
        return make_provider(kind, settings['assistant_model'], api_key=key,
                             endpoint=settings.get('assistant_endpoint'),
                             transport=transport,
                             reasoning_effort=settings.get('assistant_reasoning_effort'))

    def _engine(self):
        """The engine for this turn (#1193 Wave 1), built on the GUI thread
        at Send, Continue or a loop run's Start, where the provider was. The
        three API-key settings run WIMI's own loop over :meth:`_provider`;
        the Claude plan (Wave 3) runs in Claude's own program, handed this
        panel's server (:meth:`_server_for`) and this profile's sign-in
        (``engine_launch``, which raises ``SignInError`` with a sentence)."""
        from app.assistant.engines import ApiEngine
        settings = self._bridge.user_db.get_all_settings()
        if settings.get('assistant_provider') == 'chatgpt_plan':
            # #1193 Wave 4: Codex's app-server runs the turn, reaching this
            # panel's server over a panel-scoped endpoint of its own.
            from app.assistant.engines.chatgpt_plan import ChatGptPlanEngine
            launch = self._bridge.engine_launch('chatgpt_plan')
            getter = getattr(self._bridge, 'codex_engine_adapter', None)
            return ChatGptPlanEngine(
                launch, server_for=self._policy_server_for,
                adapter=getter() if callable(getter) else None,
                reasoning_effort=settings.get('assistant_reasoning_effort'))
        if settings.get('assistant_provider') == 'claude_plan':
            from app.assistant.engines.claude_plan import ClaudePlanEngine
            launch = self._bridge.engine_launch('claude_plan')
            getter = getattr(self._bridge, 'claude_engine_sdk', None)
            return ClaudePlanEngine(
                launch, server_for=self._server_for,
                sdk=getter() if callable(getter) else None,
                reasoning_effort=settings.get('assistant_reasoning_effort'))
        return ApiEngine(self._provider())

    @staticmethod
    def _engine_refusal(exc) -> str:
        """The sentence for an engine that could not be built: a sign-in's
        own (``SignInError`` names the control), else the generic one."""
        from app.assistant.engine_signin import SignInError
        if isinstance(exc, SignInError) and str(exc):
            return str(exc)
        return SETUP_MESSAGES['no_provider']

    def _engine_folder(self, db, engine: str = 'claude'):
        """This profile's engine folder (device-local), where the engine
        sessions of its saved conversations are remembered (Q7): Claude's,
        or (#1193 Wave 4) Codex's."""
        from app.assistant.engine_signin import profile_dir
        data = getattr(self._bridge, '_engines_data_dir', None)
        root = data() if callable(data) else None
        if root is None:
            return None
        try:
            return profile_dir(root, db.get_profile_uuid(), engine)
        except Exception:  # noqa: BLE001 - no folder is no record
            return None

    # -- slots ---------------------------------------------------------------

    @pyqtSlot(result=str)
    @instrumented_slot
    def getPanelState(self) -> str:
        """What the panel draws: whether it can send and, if not, why; the
        model in use; whether proposing is on; the conversation so far."""
        db = getattr(self._bridge, 'user_db', None)
        problem = self._setup_problem()
        data: Dict[str, Any] = {
            'ready': problem is None,
            'problem_code': problem[0] if problem else None,
            'problem': problem[1] if problem else None,
            # #1193 Wave 2: a plan's setup message is followed by a press
            # that opens Settings, WIMI, at the plan section.
            'problem_opens_settings': bool(problem and problem[0] in PLAN_SETUP_CODES),
            'busy': self._jobs.busy if self._jobs is not None else False,
            'transcript': self._jobs.transcript() if self._jobs is not None else [],
            'conversation_id': (self._jobs.conversation.stored_id
                                if self._jobs is not None else None),
            'provider': None, 'model': None, 'model_line': '', 'write_enabled': False,
            # #1258: whether an assistant can change Anki (both m062
            # switches), which "Let assistants make changes" does not gate.
            'anki_changes_on': False,
            'browser_control_enabled': False,
            'preferences': None,
        }
        confirmations = self._confirmations()
        data['confirmations'] = confirmations.pending() if confirmations is not None else []
        data['questions'] = self._questions.pending()
        # #1193 Wave 9: the steps of a long job, for a redraw.
        data['progress'] = (self._jobs.conversation.progress()
                            if self._jobs is not None else None)
        data['pending_memories'] = self._pending_memories()
        data['can_continue'] = self._can_continue()
        data['step_limit'] = self._step_limit()
        if db is not None:
            try:
                settings = db.get_all_settings()
                data['provider'] = settings.get('assistant_provider')
                data['model'] = settings.get('assistant_model')
                data['model_line'] = model_line(data['provider'], data['model'])
                data['write_enabled'] = db.is_mcp_write_enabled()
                data['anki_changes_on'] = anki_changes_on(db)
                data['browser_control_enabled'] = db.is_browser_control_enabled()
                data['preferences'] = {k: settings.get(k) for k in (
                    'theme_name', 'primary_color_hex', 'secondary_color_hex',
                    'font_family', 'font_size_scale')}
            except Exception as exc:  # noqa: BLE001
                logger.warning("assistant panel state: %s", type(exc).__name__)
        return serialize_response(True, data=data)

    @pyqtSlot(str, result=str)
    @instrumented_slot
    def send(self, text: str) -> str:
        """Send the student's message. The reply arrives as events."""
        problem = self._setup_problem()
        if problem is not None:
            return serialize_response(False, error=problem[1], data={'code': problem[0]})
        try:
            engine = self._engine()
        except Exception as exc:  # noqa: BLE001
            logger.warning("assistant engine: %s", type(exc).__name__)
            return serialize_response(False, error=self._engine_refusal(exc))
        conversation = self.jobs.conversation
        asks = getattr(engine, 'needs_carry_question', None)
        if not self.jobs.busy and callable(asks) and asks(conversation):
            # N3 (owner: "Ask the student"): a reopened conversation too long
            # to hand a new engine session whole. Nothing is sent yet.
            return serialize_response(False, error=LONG_CONVERSATION_MESSAGE.format(
                plan=getattr(engine, 'plan_name', None) or 'Claude'),
                                      data={'code': 'long_conversation'})
        self._pin(conversation)
        conversation.set_open_session(self._entry_form_session())
        if not self.jobs.busy:
            self._snapshot_memories(conversation)
            self._snapshot_undone(conversation)
            self._continue_for = None  # a new message replaces Continue
        settings = self._bridge.user_db.get_all_settings()
        conversation.provider = settings.get('assistant_provider')
        conversation.model = settings.get('assistant_model')
        confirmations = self._confirmations()
        if confirmations is not None and not self.jobs.busy:
            confirmations.begin_turn()  # a Stop holds until the next message
        if not self.jobs.busy:
            self._questions.begin_turn()
        started = self.jobs.send(text, engine, step_cap=self._step_limit(),
                                 repeat_stop=self._repeat_stop())
        if not started.get('ok'):
            return serialize_response(False, error=started['message'],
                                      data={'code': started['code']})
        self._job_conversations[started['job_id']] = conversation
        return serialize_response(True, data={'job_id': started['job_id']})

    def _can_continue(self) -> bool:
        return (self._jobs is not None and self._continue_for is not None
                and self._continue_for is self._jobs.conversation
                and not self._jobs.busy)

    @pyqtSlot(result=str)
    @instrumented_slot
    def continueTurn(self) -> str:
        """Carry on after a turn that used its steps (#1079, owner:
        "change the steps 50 with a continue button"; #1095 made the number
        the student's, and Continue grants one more batch of it): the same
        conversation, with the same tools, and NO new student message, so
        decision 14's own-words check reads exactly what the student typed.
        Only while the last turn ended at the cap and nothing has replaced
        that conversation since (New, a reopen, a profile switch or a sent
        message all take Continue away)."""
        if not self._can_continue():
            return serialize_response(False, error=(
                "There is nothing to continue. Send a message instead."),
                data={'code': 'nothing_to_continue'})
        problem = self._setup_problem()
        if problem is not None:
            return serialize_response(False, error=problem[1], data={'code': problem[0]})
        try:
            engine = self._engine()
        except Exception as exc:  # noqa: BLE001
            logger.warning("assistant engine: %s", type(exc).__name__)
            return serialize_response(False, error=self._engine_refusal(exc))
        conversation = self._continue_for
        self._pin(conversation)
        conversation.set_open_session(self._entry_form_session())
        self._snapshot_memories(conversation)
        self._snapshot_undone(conversation)
        confirmations = self._confirmations()
        if confirmations is not None:
            confirmations.begin_turn()
        self._questions.begin_turn()
        started = self.jobs.continue_turn(engine, step_cap=self._step_limit(),
                                          repeat_stop=self._repeat_stop())
        if not started.get('ok'):
            return serialize_response(False, error=started['message'],
                                      data={'code': started['code']})
        self._continue_for = None
        self._job_conversations[started['job_id']] = conversation
        return serialize_response(True, data={'job_id': started['job_id']})

    @pyqtSlot(result=str)
    @instrumented_slot
    def takeQuote(self) -> str:
        """The text sent from the question-bank pane, once (#1024)."""
        quote, self._pending_quote = self._pending_quote, None
        return serialize_response(True, data={'text': quote})

    @pyqtSlot(result=str)
    @instrumented_slot
    def cancel(self) -> str:
        """Stop the assistant's current answer. What it already proposed stays.
        In the question bank pane (#1079): a click waiting for the student's
        answer does not happen, the action under way ends, and nothing more
        is done there this turn."""
        self._stop_browser()
        stopped = self._jobs.cancel() if self._jobs is not None else False
        return serialize_response(True, data={'stopped': stopped})

    @pyqtSlot(result=str)
    @instrumented_slot
    def clearConversation(self) -> str:
        """Start a new conversation. Proposals already filed stay filed."""
        self._continue_for = None
        self._stop_browser()
        if self._jobs is not None:
            self._jobs.clear()
        return serialize_response(True, data={'cleared': True})

    @pyqtSlot(str, result=str)
    @instrumented_slot
    def chooseLongConversation(self, choice: str) -> str:
        """The student's answer when a reopened conversation is too long to
        hand the engine whole (#1193 N3, owner: "Ask the student"). Asked once
        per reopening, never remembered. ``latest``: the next message goes
        with the conversation's newest part. ``fresh``: a new conversation;
        the old one stays in Past conversations. The page sends the message
        again after either."""
        if choice == 'latest':
            if self._jobs is None:
                return serialize_response(False, error="There is no conversation open.")
            self._jobs.conversation.engine_carry = 'latest'
            return serialize_response(True, data={'choice': 'latest'})
        if choice == 'fresh':
            self._continue_for = None
            self._stop_browser()
            if self._jobs is not None:
                self._jobs.clear()
            return serialize_response(True, data={'choice': 'fresh'})
        return serialize_response(False, error="Choose Send the latest part or Start fresh.")

    @pyqtSlot(result=str)
    @instrumented_slot
    def listConversations(self) -> str:
        """The profile's past conversations, newest first (#1077)."""
        db = getattr(self._bridge, 'user_db', None)
        if db is None:
            return serialize_response(True, data={'conversations': [], 'open_id': None})
        open_id = self._jobs.conversation.stored_id if self._jobs is not None else None
        return serialize_response(True, data={
            'conversations': db.list_assistant_conversations(), 'open_id': open_id})

    @pyqtSlot(int, result=str)
    @instrumented_slot
    def openConversation(self, conversation_id: int) -> str:
        """Reopen a past conversation: its messages go into a fresh
        conversation, which the assistant continues from (#1077). The one
        open now is already saved; it stays in the list."""
        from app.assistant.conversation import Conversation
        db = getattr(self._bridge, 'user_db', None)
        if db is None:
            return serialize_response(False, error=SETUP_MESSAGES['no_profile'])
        if self._jobs is not None and self._jobs.busy:
            return serialize_response(False, error=BUSY_OPEN_MESSAGE, data={'code': 'busy'})
        row = db.get_assistant_conversation(int(conversation_id))
        if row is None:
            return serialize_response(False, error="That conversation is no longer in this profile.")
        conversation = Conversation.from_messages(row['messages'])
        conversation.stored_id = row['id']
        conversation.provider, conversation.model = row.get('provider'), row.get('model')
        # #1193 Q7: resume its engine session if it is still here, for the
        # plan that will answer next (Wave 4: Codex's folder on the ChatGPT plan).
        chosen = (db.get_all_settings() or {}).get('assistant_provider')
        folder = self._engine_folder(db, 'codex' if chosen == 'chatgpt_plan' else 'claude')
        if folder is not None:
            from app.assistant.engines.claude_plan import recall_session
            conversation.engine_resume = recall_session(folder, row['id'])
        self._pins[conversation] = (db.user_id, Path(db.db_path))
        self._continue_for = None
        self._stop_browser()
        self.jobs.clear(conversation)
        return serialize_response(True, data={
            'conversation_id': row['id'], 'title': row['title'],
            'transcript': conversation.transcript(),
            # #1193 Wave 9: the list it ended with, drawn again.
            'progress': conversation.progress()})

    @pyqtSlot(int, result=str)
    @instrumented_slot
    def deleteConversation(self, conversation_id: int) -> str:
        """Delete a past conversation for good. If it is the one open, the
        panel starts a new one. Proposals it filed stay filed."""
        db = getattr(self._bridge, 'user_db', None)
        if db is None:
            return serialize_response(False, error=SETUP_MESSAGES['no_profile'])
        conversation_id = int(conversation_id)
        was_open = (self._jobs is not None
                    and self._jobs.conversation.stored_id == conversation_id)
        for conv in list(self._job_conversations.values()) + (
                [self._jobs.conversation] if self._jobs is not None else []):
            if conv.stored_id == conversation_id:
                conv.discarded = True
        if was_open:
            self._jobs.clear()
        deleted = db.delete_assistant_conversation(conversation_id)
        from app.assistant.engines.claude_plan import forget_session
        for engine in ('claude', 'codex'):
            folder = self._engine_folder(db, engine)
            if folder is not None:
                forget_session(folder, conversation_id)
        return serialize_response(True, data={'deleted': deleted, 'was_open': was_open})

    def switches_changed(self) -> None:
        """On the GUI thread: a switch the panel's notices read changed
        somewhere else (#1258: an Anki switch in Settings, Assistant), so
        the page re-reads its state."""
        self.assistantPanelEvent.emit(json.dumps({'kind': 'switches_changed'}))

    @pyqtSlot(bool, result=str)
    @instrumented_slot
    def setWriteEnabled(self, enabled: bool) -> str:
        """The notice's own switch (#1077): the student's press on
        "Let assistants make changes", written where Settings -> MCP
        Server writes it. Only the panel's page can call this."""
        db = getattr(self._bridge, 'user_db', None)
        if db is None:
            return serialize_response(False, error=SETUP_MESSAGES['no_profile'])
        try:
            db.update_settings(mcp_write_enabled=bool(enabled))
        except Exception as exc:  # noqa: BLE001
            logger.warning("assistant write switch: %s", type(exc).__name__)
            return serialize_response(False, error="WIMI could not save that setting.")
        return serialize_response(True, data={'write_enabled': db.is_mcp_write_enabled(),
                                              'anki_changes_on': anki_changes_on(db)})

    @pyqtSlot(bool, result=str)
    @instrumented_slot
    def setBrowserControlEnabled(self, enabled: bool) -> str:
        """The message bar's "Control the bank page" switch (#1079, owner
        2026-11-21: "this switch should also be in the message bar for quick
        toggling"): the student's press, written where Settings, Assistant
        writes it, for this computer only (m053). Only the panel's page can
        call this; no MCP tool or screen command reaches it."""
        db = getattr(self._bridge, 'user_db', None)
        if db is None:
            return serialize_response(False, error=SETUP_MESSAGES['no_profile'])
        try:
            db.update_device_settings(browser_control_enabled=1 if enabled else 0)
        except Exception as exc:  # noqa: BLE001
            logger.warning("assistant browser switch: %s", type(exc).__name__)
            return serialize_response(False, error="WIMI could not save that setting.")
        return serialize_response(True, data={
            'browser_control_enabled': db.is_browser_control_enabled()})

    @pyqtSlot(str, bool, result=str)
    @instrumented_slot
    def answerBrowserConfirmation(self, confirmation_id: str, allow: bool) -> str:
        """The student's Allow or Don't on a click that looks irreversible
        (#1079 safeguard 4). Only the panel's page can call this, and only a
        press the page saw as the student's (``event.isTrusted``) sends it."""
        confirmations = self._confirmations()
        if confirmations is None:
            return serialize_response(False, error="There is nothing waiting for an answer.")
        decided = confirmations.answer(str(confirmation_id), bool(allow))
        if not decided:
            return serialize_response(False, error=(
                "That question is no longer waiting: it timed out, or Stop ended it."))
        return serialize_response(True, data={'allowed': bool(allow)})

    @pyqtSlot(str, str, result=str)
    @instrumented_slot
    def answerQuestions(self, question_id: str, answers_json: str) -> str:
        """The student's answers to the questions the model asked with
        ``ask_user`` (#1193 Wave 8), all at once: ``{"answers": [...]}``, one
        per question in order, or ``{"declined": true}`` for *Don't answer*.
        Only the panel's page can call this, and only on a press the page saw
        as the student's (``event.isTrusted``), the rule
        :meth:`answerBrowserConfirmation` follows. The answers are checked
        against the questions the tool was given; a refusal says what to fix
        and leaves the questions waiting."""
        try:
            body = json.loads(answers_json or '{}')
            if not isinstance(body, dict):
                raise ValueError('not an object')
        except (TypeError, ValueError):
            return serialize_response(False, error="WIMI could not read your answers.")
        if body.get('declined') is True:
            if not self._questions.decline(str(question_id)):
                return serialize_response(False, error=(
                    "These questions are no longer waiting: Stop ended them."))
            return serialize_response(True, data={'outcome': 'declined'})
        ok, problem = self._questions.answer(str(question_id), body.get('answers'))
        if not ok:
            return serialize_response(False, error=problem)
        return serialize_response(True, data={'outcome': 'answered'})

    # -- a turn's changes (#1193 Wave 10) ------------------------------------

    def _turn_ids(self, turn: int):
        """``(conversation, turn index, ids)`` for turn ``turn`` of the open
        conversation (``-1``: the latest), or ``None`` when there is no such
        turn."""
        if self._jobs is None:
            return None
        conversation = self._jobs.conversation
        turns = conversation.turn_proposal_ids()
        if not turns:
            return None
        index = len(turns) - 1 if int(turn) < 0 else int(turn)
        if index >= len(turns):
            return None
        return conversation, index, turns[index]

    def _turn_reply(self, db, index: int, ids, **extra) -> str:
        data = db.turn_changes(ids)
        data['turn'] = index
        data.update(extra)
        return serialize_response(True, data=data)

    @pyqtSlot(int, result=str)
    @instrumented_slot
    def getTurnChanges(self, turn: int) -> str:
        """One turn's changes (``turn`` counts the student's messages from
        0; ``-1`` is the latest turn): ``{turn, changes: [...], undoable:
        [ids]}``, where each change carries its sentence, its status in
        words, ``can_undo`` and its ``fields`` (``label``, ``before``,
        ``after``). An empty list when the turn made none."""
        found = self._turn_ids(turn)
        if found is None:
            return serialize_response(True, data={'turn': turn, 'changes': [], 'undoable': []})
        conversation, index, ids = found
        if not ids:
            return serialize_response(True, data={'turn': index, 'changes': [], 'undoable': []})
        db = self._memory_db(conversation)
        if db is None:
            return serialize_response(False, error=PROFILE_CHANGED_MESSAGE)
        try:
            return self._turn_reply(db, index, ids)
        except Exception as exc:  # noqa: BLE001 - reported to the page
            logger.warning("turn changes: %s", type(exc).__name__)
            return serialize_response(False, error="WIMI could not read this turn's changes.")

    def _undo_from_panel(self, turn: int, undo, wanted=None) -> str:
        """Run ``undo(db, ids)`` for turn ``turn``, then sweep the image
        files and tell the open pages. A refusal is the store's sentence,
        with the turn's list as it still stands."""
        from database.exceptions import ProposalError
        found = self._turn_ids(turn)
        if found is None:
            return serialize_response(False, error="That turn is not in this conversation.")
        conversation, index, ids = found
        if wanted is not None and wanted not in ids:
            return serialize_response(False, error="That change is not in this turn.")
        db = self._memory_db(conversation)
        if db is None:
            return serialize_response(False, error=PROFILE_CHANGED_MESSAGE)
        try:
            # Read before the undo deletes them: what each of this
            # conversation's changes marked (a dependent from a later turn
            # is undone with what it depends on).
            marks = db.assistant_marks_of(conversation.proposal_ids())
            self._undoing_here = True
            try:
                out = undo(db, ids)
            finally:
                self._undoing_here = False
        except ProposalError as exc:
            return self._turn_reply(db, index, ids, outcome='refused', message=str(exc))
        except Exception as exc:  # noqa: BLE001 - reported to the page
            logger.warning("turn undo: %s", type(exc).__name__)
            return serialize_response(False, error="WIMI could not undo that just now.")
        undone = list(out.get('undone') or [])
        release = getattr(self._bridge, '_release_assistant_media', None)
        if callable(release):
            release(db, undone)
        from app.assistant_notifier import announce_undone
        self._undoing_here = True
        try:
            announce_undone(self._bridge, db, undone, marks)
        finally:
            self._undoing_here = False
        return self._turn_reply(db, index, ids, outcome='undone',
                                message=out.get('message'), undone_ids=undone)

    @pyqtSlot(int, int, result=str)
    @instrumented_slot
    def undoTurnChange(self, turn: int, proposal_id: int) -> str:
        """One change's own Undo in a turn's list: ``undo_assistant_proposal``,
        with what depends on it, all or nothing. Only the panel's page can
        call this, and only on a press it saw as the student's
        (``event.isTrusted``). The reply is the turn's list again, with
        ``outcome`` (``undone`` or ``refused``) and ``message``."""
        pid = int(proposal_id)
        # #1203: an Anki change's Undo is a job (the bridge's own helper).
        one = getattr(self._bridge, '_undo_one_change', None)
        return self._undo_from_panel(
            turn, (lambda db, _ids: one(db, pid)) if callable(one)
            else (lambda db, _ids: db.undo_assistant_proposal(pid)), wanted=pid)

    @pyqtSlot(int, result=str)
    @instrumented_slot
    def undoWholeTurn(self, turn: int) -> str:
        """*Undo all of this turn*: ``undo_assistant_turn``, every change
        the turn made that is still applied, all or nothing; a refusal names
        the change that blocked it. Only on the student's own press, from
        the panel's page."""
        turn_undo = getattr(self._bridge, '_undo_turn_changes', None)
        return self._undo_from_panel(
            turn, (lambda db, ids: turn_undo(db, ids)) if callable(turn_undo)
            else (lambda db, ids: db.undo_assistant_turn(ids)))

    @pyqtSlot(str, str, result=str)
    @instrumented_slot
    def answerFileReadConfirmation(self, confirmation_id: str, choice: str) -> str:
        """The student's answer to an assistant asking to read an image file
        on this computer (#1153 Wave 4): ``allow``, ``deny`` or
        ``allow_trust`` (*Allow, and trust this folder*). Only the panel's
        page calls this, and only on a press the page saw as the student's
        (``event.isTrusted``). For a trust the folder is the one in the
        waiting prompt, never anything the page sends, and it is written
        here, on the GUI thread, before the read goes ahead; a folder WIMI
        will not trust still lets the read the student allowed go ahead,
        and the reply says why."""
        from app.browser_control import FILE_READ_ACTION
        confirmations = self._confirmations()
        if confirmations is None:
            return serialize_response(False, error="There is nothing waiting for an answer.")
        choice = str(choice or '')
        if choice not in ('allow', 'deny', 'allow_trust'):
            return serialize_response(False, error="That is not an answer WIMI knows.")
        pending_id = str(confirmation_id)
        info = confirmations.info_of(pending_id)
        if info is None:
            return serialize_response(False, error=(
                "That question is no longer waiting: Stop ended it."))
        if info.get('action') != FILE_READ_ACTION:
            return serialize_response(False, error="That question is not about a file.")
        trusted, note = None, None
        if choice == 'allow_trust':
            folder = info.get('folder')
            result = (self._bridge._trust_image_folder(str(folder)) if folder
                      else {"ok": False, "message": "WIMI does not offer to trust that folder."})
            if result.get('ok'):
                trusted = folder
            else:
                choice, note = 'allow', result.get('message')
        if not confirmations.answer_choice(pending_id, choice):
            return serialize_response(False, error=(
                "That question is no longer waiting: Stop ended it."))
        return serialize_response(True, data={
            'outcome': choice, 'trusted_folder': trusted, 'not_trusted': note})

    # -- runs over a session (#1102 Wave 3) ----------------------------------

    @staticmethod
    def _loop_reply(result: Dict[str, Any]) -> str:
        if result.get('ok'):
            return serialize_response(True, data={k: v for k, v in result.items() if k != 'ok'})
        return serialize_response(False, error=result.get('message'),
                                  data={'code': result.get('code')})

    @pyqtSlot(result=str)
    @instrumented_slot
    def getLoopRunState(self) -> str:
        """The run dialog's fields (the remembered cap and pause, the entry
        form's session, whether browser control is on) and the runs going or
        paused, each with its progress line."""
        return serialize_response(True, data=self._loops.state())

    @pyqtSlot(str, result=str)
    @instrumented_slot
    def startLoopRun(self, params_json: str) -> str:
        """The run dialog's Start: ``{instruction, question_cap,
        pause_seconds, collect_mode}``. Refused with a sentence while
        browser control is off, with no session open, or while WIMI is
        answering. Only the panel's page can call this."""
        try:
            params = json.loads(params_json or '{}')
            if not isinstance(params, dict):
                raise ValueError('not an object')
        except (TypeError, ValueError):
            return serialize_response(False, error="WIMI could not read the run's settings.")
        return self._loop_reply(self._loops.start_new(params))

    @pyqtSlot(result=str)
    @instrumented_slot
    def pauseLoopRun(self) -> str:
        """Stop the run going now; it pauses, and Resume carries it on."""
        return self._loop_reply(self._loops.pause())

    @pyqtSlot(int, result=str)
    @instrumented_slot
    def resumeLoopRun(self, run_id: int) -> str:
        """Resume a paused run, also after a restart. Refused like Start."""
        return self._loop_reply(self._loops.resume(int(run_id)))

    @pyqtSlot(int, result=str)
    @instrumented_slot
    def endLoopRun(self, run_id: int) -> str:
        """End a paused run for good. Its changes stay, with their Undo."""
        return self._loop_reply(self._loops.end(int(run_id)))

    @pyqtSlot(result=str)
    @instrumented_slot
    def getPendingMemories(self) -> str:
        """The open profile's memories still waiting for the student's
        answer (#1117), less the one the panel is asking about now."""
        return serialize_response(True, data={'pending_memories': self._pending_memories()})

    @pyqtSlot(int, bool, result=str)
    @instrumented_slot
    def answerPendingMemory(self, memory_id: int, allow: bool) -> str:
        """The student's Allow or Don't on a memory that waited past its
        prompt (#1117): one listed when the profile opened, or after Stop.
        Only the panel's page can call this, and only a press the page saw
        as the student's (``event.isTrusted``) sends it. The same answer
        Settings gives (``answerAssistantMemory``)."""
        answer = getattr(self._bridge, '_answer_pending_memory', None)
        if answer is None:
            return serialize_response(False, error=SETUP_MESSAGES['no_profile'])
        result = answer(int(memory_id), bool(allow))
        if not result.get('ok') and result.get('code') != 'not_allowed':
            return serialize_response(False, error=result.get('message'))
        return serialize_response(True, data={'allowed': bool(allow),
                                              'memory': result.get('memory')})

    # -- dictation in the message box (#1092) --------------------------------
    #
    # Each slot hands the call to the main bridge's SttBridgeMixin. The
    # recording, start and cancel slots go through its internal bodies with
    # the panel as the holder and 'panel' as the view; a holder the page
    # sends is ignored, so the panel cannot pass for the entry form.

    def _speech(self, name: str):
        method = getattr(self._bridge, name, None)
        if method is None:
            return None
        return method

    @pyqtSlot(result=str)
    @instrumented_slot
    def getSttStatus(self) -> str:
        """The entry form's speech status, the same three states (#59)."""
        method = self._speech('getSttStatus')
        if method is None:
            return serialize_response(False, error=NO_SPEECH_MESSAGE)
        return method()

    @pyqtSlot(str, result=str)
    @pyqtSlot(str, str, result=str)
    @instrumented_slot
    def startRecording(self, device_id: str, _holder_json: str = '') -> str:
        """Open the microphone for the message box. Refused, as data with
        ``busy: true``, while the entry form holds it."""
        method = self._speech('_stt_start_recording')
        if method is None:
            return serialize_response(False, error=NO_SPEECH_MESSAGE)
        return method(device_id, dict(PANEL_MICROPHONE, view='panel'))

    @pyqtSlot(result=str)
    @instrumented_slot
    def getRecordingLevel(self) -> str:
        method = self._speech('getRecordingLevel')
        if method is None:
            return serialize_response(False, error=NO_SPEECH_MESSAGE)
        return method()

    @pyqtSlot(str, result=str)
    @instrumented_slot
    def stopRecording(self, context_json: str) -> str:
        """Stop the panel's own recording and queue its transcription. A
        recording the entry form is making is not the panel's to stop."""
        method = self._speech('_stt_stop_recording')
        if method is None:
            return serialize_response(False, error=NO_SPEECH_MESSAGE)
        try:
            raw = json.loads(context_json) if context_json else {}
            if not isinstance(raw, dict):
                raise ValueError('context must be a JSON object')
        except (json.JSONDecodeError, TypeError, ValueError) as exc:
            return serialize_response(False, error=f'Invalid recording context: {exc}')
        raw.pop('holder', None)
        return method(raw, dict(PANEL_MICROPHONE, view='panel'))

    @pyqtSlot(result=str)
    @pyqtSlot(str, result=str)
    @instrumented_slot
    def cancelRecording(self, _holder_json: str = '') -> str:
        """Discard the panel's own recording; never the entry form's."""
        method = self._speech('_stt_cancel_recording')
        if method is None:
            return serialize_response(False, error=NO_SPEECH_MESSAGE)
        return method(dict(PANEL_MICROPHONE, view='panel'))

    @pyqtSlot(str, result=str)
    @instrumented_slot
    def pollTranscription(self, job_id: str) -> str:
        method = self._speech('pollTranscription')
        if method is None:
            return serialize_response(False, error=NO_SPEECH_MESSAGE)
        return method(str(job_id))

    @pyqtSlot(str, result=str)
    @instrumented_slot
    def startModelDownload(self, size: str) -> str:
        """The one-time model download, offered by the panel's first press
        (owner's decision 3). Joins a download already running."""
        method = self._speech('startModelDownload')
        if method is None:
            return serialize_response(False, error=NO_SPEECH_MESSAGE)
        return method(str(size or ''))

    @pyqtSlot(str, result=str)
    @instrumented_slot
    def pollModelDownload(self, job_id: str) -> str:
        method = self._speech('pollModelDownload')
        if method is None:
            return serialize_response(False, error=NO_SPEECH_MESSAGE)
        return method(str(job_id))

    @pyqtSlot(str, result=str)
    @instrumented_slot
    def cancelModelDownload(self, job_id: str) -> str:
        method = self._speech('cancelModelDownload')
        if method is None:
            return serialize_response(False, error=NO_SPEECH_MESSAGE)
        return method(str(job_id))

    @pyqtSlot(result=str)
    @instrumented_slot
    def closePanel(self) -> str:
        """Hide the panel (the conversation is kept)."""
        controller = self._controller
        if controller is None:
            return serialize_response(False, error="assistant panel not available")
        return serialize_response(True, data=controller.close_panel())

    @pyqtSlot(result=str)
    @instrumented_slot
    def openPlanSetting(self) -> str:
        """Show Settings, the WIMI panel, at the plan section, in the main
        view (#1193 Wave 2): the press under a plan's setup message. A
        student's press, through the window's own navigation."""
        controller = self._controller
        if controller is None:
            return serialize_response(False, error="assistant panel not available")
        return serialize_response(True, data=controller.open_plan_setting())

    @pyqtSlot(result=str)
    @instrumented_slot
    def openStepLimitSetting(self) -> str:
        """Show Settings, the WIMI panel, at the step-limit field, in the
        main view (#1095): the link in the notice a turn that reached its
        limit ends with. A student's press, through the window's own
        navigation."""
        controller = self._controller
        if controller is None:
            return serialize_response(False, error="assistant panel not available")
        return serialize_response(True, data=controller.open_step_limit_setting())

    @pyqtSlot(result=str)
    @instrumented_slot
    def openReviewList(self) -> str:
        """Show the Assistant changes page in the main view, through the
        window's own navigation (a student's press, not an assistant's)."""
        controller = self._controller
        if controller is None:
            return serialize_response(False, error="assistant panel not available")
        return serialize_response(True, data=controller.open_review_list())
