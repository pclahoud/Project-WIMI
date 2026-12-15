"""The student's own Claude plan, as an engine (#1193 Wave 3).

The plan (``docs/planning/ASSISTANT_SUBSCRIPTION_ENGINES_PLAN.md``, *The
Claude engine (Wave 3)*): the Claude Agent SDK runs the turn, and WIMI hands
it **the panel's own MCP server** in process (an ``sdk`` server), so every
safeguard that lives behind the tools comes along by construction: a removal
asks first and waits, a risky click asks in the panel, a memory goes through
the GUI thread, decision 14 reads this conversation's student messages, a
loop run's refusals apply. The four that lived in WIMI's own loop are rebuilt
here:

* **the step limit** is the SDK's ``max_turns``, which counts model replies
  as WIMI's own loop does (Wave 0 item 2). A turn that reaches it ends
  ``step_cap`` and the panel offers Continue;
* **the repetition guard** (:class:`~app.assistant.engines.policy.TurnPolicy`)
  runs in the ``PostToolUse`` hook: its warning note replaces the tool's reply
  (``updatedMCPToolOutput``) and a stuck turn ends with ``continue_=False``;
* **Continue** sends :data:`CONTINUE_PROMPT` on the same engine session and
  adds nothing to the conversation, so decision 14 still reads only what the
  student typed;
* **Stop** is ``interrupt()``. The panel's Stop has already released WIMI's
  own waits (a removal, a question, a click's Allow) before the turn's task is
  cancelled, which Wave 0 showed is needed: an interrupted engine does not
  cancel the tool it abandoned.

WIMI keeps its own :class:`~app.assistant.conversation.Conversation`, built
from the engine's messages: the student's message, the reply text, each tool
call (named without the ``mcp__wimi__`` prefix, stripped once, here) and its
result. That is what is saved, shown again and read by decision 14; the
engine's own session is a cache on this computer.

One client per conversation, held open by its own task on the jobs loop
(the SDK's client must be entered and left in one task), kept on
``conversation.engine_state`` and closed by ``AssistantJobs.clear`` or, for a
loop run's question, when the question ends.

Reopening (Q7, N3): a conversation the engine has no session for (reopened on
another computer or in another profile, or a session cleared away) carries on
in a new session given WIMI's saved transcript first (:func:`carry_prompt`).
When that is too long the panel asks the student before anything is sent
(:meth:`ClaudePlanEngine.needs_carry_question`): send the latest part, or
start fresh.

A usage limit (Q6) is the failure code :data:`~app.assistant.engines.base.USAGE_LIMIT`
with a sentence; a loop run pauses on it at once.

The SDK is reached only through :class:`SdkAdapter`, so tests and the
test-mode slot hand a scripted stand-in
(:mod:`app.assistant.engines.claude_scripted`) and nothing here ever starts a
program or contacts Anthropic without the real package. Messages are read by
their class names and attributes, which is all the stand-in has to match.

The sign-in token is only ever in the options' ``env``, which is never
logged, put in an event or returned (``EngineLaunch``'s rule).

No Qt and no database.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from ..actions import describe_call, finished_action, running_action
from ..conversation import TRIMMED_READS_NOTE, Conversation
from ..guard import STUCK_MESSAGE
from ..loop import (
    STEP_CAP_MESSAGE, STOPPED_WHILE_RUNNING_RESULT, TurnOutcome, summarise_tool_result,
)
from ..providers.base import Done, Failure, ToolCall
from .base import USAGE_LIMIT, unwrap_result
from .policy import STUCK_RESULT, TurnPolicy

logger = logging.getLogger(__name__)

__all__ = [
    "CARRY_NOTE", "CONTINUE_PROMPT", "ClaudeOneShot", "ClaudePlanEngine", "ClaudeSession",
    "KIND", "LATEST_PART_NOTE", "SERVER_NAME", "SdkAdapter", "TOOL_PREFIX",
    "TRANSCRIPT_LIMIT_CHARS", "USAGE_LIMIT_MESSAGE", "carry_prompt", "options_kwargs",
    "real_sdk", "recall_session", "remember_session", "strip_prefix",
]

KIND = "claude_plan"

#: The name WIMI's server has in the engine, so its tools are
#: ``mcp__wimi__<tool>`` (Wave 0 item 2: 118 tools, all so named).
SERVER_NAME = "wimi"
TOOL_PREFIX = f"mcp__{SERVER_NAME}__"

#: What Continue sends on the same engine session (the plan's *Stop,
#: Continue, and a removal waiting*). Never added to the conversation.
CONTINUE_PROMPT = "Carry on where you stopped."

SETTINGS = "Settings (Ctrl+, or Cmd+, on a Mac), then WIMI"

USAGE_LIMIT_MESSAGE = (
    "Your Claude plan has reached its usage limit for now, so WIMI stopped. "
    "Anything WIMI already changed stays changed. Send your message again "
    "once the limit resets.")
USAGE_RESETS = " Claude says it resets at {at}."
NOT_SIGNED_IN_MESSAGE = (
    "Claude says this profile is not signed in to your plan any more. In "
    + SETTINGS + ", choose how this profile signs in, then send your message again.")
COMPUTER_SIGNED_OUT_MESSAGE = (
    "Claude says this computer's sign-in for your plan no longer works. In "
    + SETTINGS + ", choose how this profile signs in again, then send your message again.")
MODEL_REFUSED_LINE = "To use another model, choose one in " + SETTINGS + "."
PROMPT_TOO_LONG_MESSAGE = (
    "This conversation is now too long for Claude to read in one go. Press New "
    "to start a new conversation; this one stays in Past conversations.")
PLAN_REFUSED_MESSAGE = (
    "Anthropic refused this request because of something about your Claude "
    "plan's billing. Check your plan on Anthropic's pages, linked from "
    + SETTINGS + ".")
ENGINE_FAILED_MESSAGE = (
    "Claude's program could not answer this time{detail}. Anything WIMI already "
    "changed stays changed. Send your message again; if it keeps failing, "
    + SETTINGS + " shows the program and how this profile signs in.")
ENGINE_START_MESSAGE = (
    "WIMI could not start Claude's program. " + SETTINGS + " shows the program "
    "WIMI uses and offers Download.")

#: The tool result recorded for a call the engine started and never
#: answered, when the turn ended for another reason than Stop.
NOT_ANSWERED_RESULT = (
    "The engine ended the turn before this call answered. It may have "
    "finished: check get_proposal_status before making the same change again.")

#: The note a new engine session is given before a reopened conversation
#: (Q7), and the one before only its newest part (N3; the wording Wave 0
#: item 10 measured on both engines).
CARRY_NOTE = (
    "[Note from WIMI: this conversation began earlier, in a session you do not "
    "have. Here it is as WIMI saved it, oldest first. Carry on from it.]")
LATEST_PART_NOTE = (
    "[Note from WIMI: this conversation was long, so only its latest part is "
    "included. Earlier turns are omitted.]")

#: Where WIMI cuts a saved transcript for Claude (N3). Wave 0 item 10:
#: Claude refuses a request above 1,000,000 tokens, before the model, and
#: found planted facts at 807,000. The transcript shares that with the
#: system prompt and WIMI's tool list, so the cut is kept well under it, as
#: characters at a conservative three per token (about 800,000 tokens).
TRANSCRIPT_LIMIT_CHARS = 2_400_000

#: How long a stopped turn waits for the engine to wind down.
WIND_DOWN_SECONDS = 10.0
#: How long closing a client waits before cancelling its task.
CLOSE_SECONDS = 10.0

#: Settings' reasoning levels (#1020) as the SDK's. "none" turns thinking
#: off; the rest are the SDK's ``effort``. None sends nothing.
_EFFORT = {"low": "low", "medium": "medium", "high": "high"}

#: Variables that would let the engine use a key instead of the plan, or a
#: token the student did not choose here. Blanked in the child's
#: environment, because the SDK merges ``env`` over WIMI's own.
_BLANKED_ENV = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN")

#: Set in the child's environment whatever the launch carries (#1222).
#: ``setting_sources=[]`` already keeps every ``CLAUDE.md`` out: the Agent
#: SDK's *Modifying system prompts* page says CLAUDE.md "is not loaded if you
#: pass an empty settingSources array", and Wave 0 item 11 measured no planted
#: ``CLAUDE.md`` reaching the model with that setting, on Windows and macOS.
#: ``CLAUDE_CODE_DISABLE_CLAUDE_MDS=1`` is the same page's switch for "every
#: CLAUDE.md file", so one in ``CLAUDE_CONFIG_DIR`` (the student's own folder,
#: on a Mac reusing its sign-in) stays out should a later Claude Code read it
#: under some other setting. Auto memory is forced off here as well as in the
#: launch: without it the memory index leaked in (Wave 0 item 11). WIMI
#: deletes nothing in that folder, which may be the student's.
_FORCED_ENV = {"CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1", "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"}


def strip_prefix(name: Any) -> str:
    """A tool's WIMI name: ``mcp__wimi__list_exams`` -> ``list_exams``."""
    name = str(name or "")
    return name[len(TOOL_PREFIX):] if name.startswith(TOOL_PREFIX) else name


# -- the SDK, behind one small seam ---------------------------------------------

class SdkAdapter:
    """What the engine needs from ``claude_agent_sdk``: build options, a hook
    matcher and a client. The real one is :func:`real_sdk`; tests and the
    test-mode slot use :class:`~app.assistant.engines.claude_scripted.ScriptedSdk`."""

    def __init__(self, options: Callable[..., Any], hook_matcher: Callable[..., Any],
                 client: Callable[[Any], Any]):
        self._options = options
        self._hook_matcher = hook_matcher
        self._client = client

    def options(self, **kwargs) -> Any:
        return self._options(**kwargs)

    def hook_matcher(self, matcher: Optional[str] = None, hooks=(), timeout=None) -> Any:
        kwargs: Dict[str, Any] = {"matcher": matcher, "hooks": list(hooks)}
        if timeout is not None:
            kwargs["timeout"] = timeout
        return self._hook_matcher(**kwargs)

    def client(self, options) -> Any:
        return self._client(options)


def real_sdk() -> SdkAdapter:
    """The Claude Agent SDK itself. Raises ``ImportError`` when it is not
    installed (the engine turns that into a sentence)."""
    import claude_agent_sdk as sdk  # noqa: PLC0415 - only when a plan turn runs
    return SdkAdapter(sdk.ClaudeAgentOptions, sdk.HookMatcher, sdk.ClaudeSDKClient)


def options_kwargs(launch, *, server, system: Optional[str], step_cap: int,
                   hooks: Optional[Dict[str, Any]] = None,
                   reasoning_effort: Optional[str] = None,
                   resume: Optional[str] = None) -> Dict[str, Any]:
    """The ``ClaudeAgentOptions`` fields for one engine session.

    From ``launch`` (Wave 2's ``EngineLaunch``): the program, the folder it
    runs in, the environment (the sign-in), the model, ``tools=[]`` (no
    built-in tool, so no ``WebSearch`` or ``WebFetch``: Q4),
    ``setting_sources=[]`` and ``strict_mcp_config`` (none of the student's
    own Claude Code settings, memories or servers). Added here: WIMI's server
    as the only one, only its tools allowed and nothing ever asked in a
    terminal nobody sees, the step limit as ``max_turns``, the panel's
    prompt, streamed text, the hooks, and the reasoning level."""
    kwargs: Dict[str, Any] = dict(launch.options)
    env = dict(launch.env)
    for name in _BLANKED_ENV:
        env.setdefault(name, "")
    env.update(_FORCED_ENV)
    kwargs.update(
        env=env,
        tools=[],
        setting_sources=[],
        strict_mcp_config=True,
        mcp_servers={SERVER_NAME: {"type": "sdk", "name": SERVER_NAME, "instance": server}},
        allowed_tools=[f"mcp__{SERVER_NAME}"],
        permission_mode="dontAsk",
        max_turns=max(1, int(step_cap)),
        system_prompt=system or "",
        include_partial_messages=True,
    )
    if hooks:
        kwargs["hooks"] = hooks
    if resume:
        kwargs["resume"] = resume
    effort = _EFFORT.get(reasoning_effort or "")
    if effort:
        kwargs["effort"] = effort
    elif reasoning_effort == "none":
        kwargs["thinking"] = {"type": "disabled"}
    return kwargs


def engine_prompt(system: Optional[str]) -> str:
    """The panel's prompt as the engine is given it: without the sentence
    telling the model that older page reads come back as one line. That is
    true of WIMI's own loop and not of an engine that keeps its own context
    (R6, accepted by the owner in Q8), so it is not said here."""
    text = system or ""
    if TRIMMED_READS_NOTE:
        text = text.replace(" " + TRIMMED_READS_NOTE, "").replace(TRIMMED_READS_NOTE, "")
    return text


# -- reading the engine's messages ------------------------------------------------

def _kind(obj: Any) -> str:
    return type(obj).__name__


def text_of(value: Any) -> str:
    """A tool's reply as text, whatever shape the engine hands it in: a
    string, a list of content blocks, or a result with ``content``. FastMCP's
    ``{"result": ...}`` wrapper is taken off (#1264, ``unwrap_result``)."""
    return unwrap_result(_text_of(value))


def _text_of(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        if "content" in value:
            return _text_of(value["content"])
        if value.get("type") == "text":
            return str(value.get("text") or "")
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, (list, tuple)):
        parts = []
        for item in value:
            if isinstance(item, dict):
                if item.get("type") == "text" or "text" in item:
                    parts.append(str(item.get("text") or ""))
            elif isinstance(item, str):
                parts.append(item)
            else:
                text = getattr(item, "text", None)
                if text is not None:
                    parts.append(str(text))
        return "\n".join(parts)
    text = getattr(value, "text", None)
    return str(text) if text is not None else str(value)


def replace_text(value: Any, text: str) -> Any:
    """``value`` with its text replaced, in the same shape, for
    ``updatedMCPToolOutput``. Any block that is not text (an image an
    ``anki_view_image`` returned, #1203 Wave 4 follow-up) is kept after it,
    so the repetition guard's note does not take the image from the model."""
    def is_text(b: Any) -> bool:
        if isinstance(b, str):
            return True
        if isinstance(b, dict):
            return b.get("type") == "text" or ("text" in b and "type" not in b)
        return getattr(b, "text", None) is not None

    def keep(blocks: Any) -> list:
        others = [b for b in (blocks if isinstance(blocks, (list, tuple)) else [])
                  if not is_text(b)]
        return [{"type": "text", "text": text}] + others
    if isinstance(value, str):
        return text
    if isinstance(value, dict) and "content" in value:
        out = dict(value)
        out["content"] = keep(value["content"])
        return out
    return keep(value)


# -- the conversation's own record, from the engine's messages ---------------------

class _Turn:
    """What one turn has seen: the reply being assembled, the calls and their
    results, and how the turn is going."""

    def __init__(self, conversation: Conversation, emit, policy: TurnPolicy, step_cap: int):
        self.conversation = conversation
        self.emit = emit
        self.policy = policy
        self.step_cap = step_cap
        self.replies = 0
        self.reply_id: Any = None
        self.reply_open = False
        self.reply_text: List[str] = []
        self.reply_calls: List[Dict[str, Any]] = []
        self.calls: Dict[str, Tuple[str, Any]] = {}
        self.order: List[str] = []
        self.recorded: set = set()
        self.started: set = set()
        #: tool_use_id -> (content, is_error), as the hooks saw them.
        self.hooked: Dict[str, Tuple[str, bool]] = {}
        self.streamed_chars = 0
        self.recorded_anything = False
        self.result = None
        self.rate_limited = False
        self.resets_at: Optional[int] = None
        self.assistant_error: Optional[str] = None
        self.session_id: Optional[str] = None

    # -- the reply ------------------------------------------------------------

    def _start_reply(self, reply_id: Any) -> None:
        self.flush()
        self.reply_open = True
        self.reply_id = reply_id
        self.replies += 1

    def flush(self) -> None:
        if not self.reply_open:
            return
        text = "".join(self.reply_text)
        if text or self.reply_calls:
            self.conversation.add_assistant(text, list(self.reply_calls))
            self.recorded_anything = True
        self.reply_open = False
        self.reply_id = None
        self.reply_text = []
        self.reply_calls = []

    def on_stream(self, msg) -> None:
        if getattr(msg, "parent_tool_use_id", None):
            return
        event = getattr(msg, "event", None) or {}
        if event.get("type") == "content_block_delta":
            delta = event.get("delta") or {}
            if delta.get("type") == "text_delta" and delta.get("text"):
                self.streamed_chars += len(delta["text"])
                self.emit({"kind": "text", "text": delta["text"]})

    def on_assistant(self, msg) -> None:
        if getattr(msg, "parent_tool_use_id", None):
            return
        error = getattr(msg, "error", None)
        if error:
            self.assistant_error = str(error)
        message_id = getattr(msg, "message_id", None)
        if not self.reply_open or (message_id is not None and message_id != self.reply_id):
            self._start_reply(message_id)
        for block in getattr(msg, "content", None) or []:
            kind = _kind(block)
            if kind == "TextBlock":
                text = str(getattr(block, "text", "") or "")
                if not text:
                    continue
                self.reply_text.append(text)
                # Streamed already, delta by delta: shown once, not twice.
                if self.streamed_chars >= len(text):
                    self.streamed_chars -= len(text)
                else:
                    self.emit({"kind": "text", "text": text[self.streamed_chars:]})
                    self.streamed_chars = 0
            elif kind == "ToolUseBlock":
                call_id = str(getattr(block, "id", ""))
                name = strip_prefix(getattr(block, "name", ""))
                args = getattr(block, "input", None) or {}
                self.reply_calls.append({"id": call_id, "name": name, "arguments": args})
                if call_id not in self.calls:
                    self.calls[call_id] = (name, args)
                    self.order.append(call_id)

    def on_user(self, msg) -> None:
        content = getattr(msg, "content", None)
        if not isinstance(content, list):
            return
        for block in content:
            if _kind(block) != "ToolResultBlock":
                continue
            call_id = str(getattr(block, "tool_use_id", ""))
            hooked = self.hooked.get(call_id)
            if hooked is not None:
                text, is_error = hooked
            else:
                text = text_of(getattr(block, "content", None))
                is_error = bool(getattr(block, "is_error", False))
            self.record(call_id, text, is_error)

    def record(self, call_id: str, content: str, is_error: bool) -> None:
        if call_id in self.recorded or call_id not in self.calls:
            return
        # A result belongs after the reply that asked for it.
        self.flush()
        name, args = self.calls[call_id]
        self.recorded.add(call_id)
        self.conversation.add_tool_result(call_id, name, content, is_error)
        self.recorded_anything = True
        self.emit({"kind": "tool_finished",
                   **summarise_tool_result(name, content, is_error),
                   **finished_action(name, args, content, is_error)})

    def answer_the_rest(self, content: str) -> None:
        """Every call without a result gets ``content``: both wire formats
        need one for every call."""
        self.flush()
        for call_id in self.order:
            if call_id not in self.recorded:
                name, _args = self.calls[call_id]
                self.recorded.add(call_id)
                self.conversation.add_tool_result(call_id, name, content, True)

    def on_rate_limit(self, msg) -> None:
        info = getattr(msg, "rate_limit_info", None)
        if info is not None and getattr(info, "status", None) == "rejected":
            self.rate_limited = True
            self.resets_at = getattr(info, "resets_at", None)

    def handle(self, msg) -> bool:
        """Take one message; ``True`` on the turn's result."""
        kind = _kind(msg)
        if kind == "StreamEvent":
            self.on_stream(msg)
        elif kind == "AssistantMessage":
            self.on_assistant(msg)
        elif kind == "UserMessage":
            self.on_user(msg)
        elif kind == "RateLimitEvent":
            self.on_rate_limit(msg)
        elif kind == "SystemMessage" or isinstance(getattr(msg, "data", None), dict):
            data = getattr(msg, "data", None) or {}
            if data.get("session_id"):
                self.session_id = str(data["session_id"])
        if kind == "ResultMessage":
            self.result = msg
            if getattr(msg, "session_id", None):
                self.session_id = str(msg.session_id)
            self.flush()
            return True
        return False


def _cut(text: Any, limit: int = 300) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _engine_words(result) -> str:
    errors = getattr(result, "errors", None) or []
    words = getattr(result, "result", None) or " ".join(str(e) for e in errors)
    return _cut(words)


def classify(turn: _Turn, *, cancelled: bool, computer: bool) -> TurnOutcome:
    """How a turn ended, from its result (and what came before it)."""
    result = turn.result
    steps = turn.replies
    reason = getattr(result, "terminal_reason", None) if result is not None else None
    subtype = getattr(result, "subtype", None) if result is not None else None
    if cancelled or reason in ("aborted_streaming", "aborted_tools"):
        return TurnOutcome(TurnOutcome.CANCELLED, steps=steps)
    if turn.policy.stuck:
        return TurnOutcome(TurnOutcome.STUCK, STUCK_MESSAGE, "stuck", steps=steps)
    if reason == "max_turns" or subtype == "error_max_turns":
        return TurnOutcome(TurnOutcome.STEP_CAP, STEP_CAP_MESSAGE.format(cap=turn.step_cap),
                           "step_cap", steps=turn.step_cap)
    status = getattr(result, "api_error_status", None) if result is not None else None
    is_error = bool(getattr(result, "is_error", False)) if result is not None else True
    words = _engine_words(result) if result is not None else ""
    lowered = words.lower()
    if turn.rate_limited or status == 429 or turn.assistant_error == "rate_limit":
        message = USAGE_LIMIT_MESSAGE
        if turn.resets_at:
            try:
                message += USAGE_RESETS.format(
                    at=time.strftime("%H:%M", time.localtime(int(turn.resets_at))))
            except (TypeError, ValueError, OverflowError, OSError):
                pass
        return TurnOutcome(TurnOutcome.FAILED, message, USAGE_LIMIT, steps=steps)
    if (status in (401, 403) or turn.assistant_error == "authentication_failed"
            or "not logged in" in lowered or "failed to authenticate" in lowered):
        if computer:
            return TurnOutcome(TurnOutcome.FAILED, COMPUTER_SIGNED_OUT_MESSAGE,
                               "computer_signed_out", steps=steps)
        return TurnOutcome(TurnOutcome.FAILED, NOT_SIGNED_IN_MESSAGE, "not_signed_in",
                           steps=steps)
    if turn.assistant_error == "billing_error":
        return TurnOutcome(TurnOutcome.FAILED, PLAN_REFUSED_MESSAGE, "plan_refused",
                           steps=steps)
    if reason == "prompt_too_long" or "prompt is too long" in lowered:
        return TurnOutcome(TurnOutcome.FAILED, PROMPT_TOO_LONG_MESSAGE, "prompt_too_long",
                           steps=steps)
    if status == 404:
        # N2: a typed model name is passed as typed; the engine's own words
        # say what is wrong with it, and one line says where to change it.
        own = words or "Claude did not accept the model."
        return TurnOutcome(TurnOutcome.FAILED, f"{own} {MODEL_REFUSED_LINE}",
                           "model_refused", steps=steps)
    if result is None or is_error or subtype not in (None, "success"):
        detail = f" (Claude said: {words})" if words else ""
        return TurnOutcome(TurnOutcome.FAILED, ENGINE_FAILED_MESSAGE.format(detail=detail),
                           "engine_failed", steps=steps)
    return TurnOutcome(TurnOutcome.DONE, steps=steps)


# -- the saved transcript, for a new engine session (Q7, N3) ------------------------

def _transcript_lines(messages: List[Dict[str, Any]]) -> List[Tuple[int, str]]:
    """``(index_of_turn_start_or_-1, line)`` per message, oldest first."""
    out: List[Tuple[int, str]] = []
    for m in messages:
        role = m.get("role")
        if role == "user":
            out.append((1, f"Student: {m.get('text', '')}"))
        elif role == "assistant":
            parts = []
            if m.get("text"):
                parts.append(f"WIMI: {m['text']}")
            for call in m.get("tool_calls") or []:
                args = json.dumps(call.get("arguments") or {}, ensure_ascii=False)
                parts.append(f"WIMI called {call.get('name')} with {args}")
            if parts:
                out.append((0, "\n".join(parts)))
        elif role == "tool":
            flag = " (an error)" if m.get("is_error") else ""
            out.append((0, f"Result of {m.get('name')}{flag}: {m.get('content', '')}"))
    return out


def transcript_text(messages: List[Dict[str, Any]], *,
                    limit: Optional[int] = None) -> Tuple[str, bool]:
    """WIMI's saved transcript as text, and whether it was cut. With
    ``limit``, only the newest messages that fit, starting at one of the
    student's messages where one fits (a whole turn), else at any message."""
    lines = _transcript_lines(messages)
    whole = "\n\n".join(line for _start, line in lines)
    if limit is None or len(whole) <= limit:
        return whole, False
    kept: List[Tuple[int, str]] = []
    size = 0
    for start, line in reversed(lines):
        if size + len(line) + 2 > limit:
            break
        kept.append((start, line))
        size += len(line) + 2
    kept.reverse()
    turn_starts = [i for i, (start, _line) in enumerate(kept) if start == 1]
    if turn_starts:
        kept = kept[turn_starts[0]:]
    return "\n\n".join(line for _start, line in kept), True


def carry_size(conversation: Conversation) -> int:
    return len(transcript_text(conversation.provider_wire())[0])


def carry_prompt(prior: List[Dict[str, Any]], message: str, *, latest: bool,
                 limit: Optional[int] = None) -> str:
    """What a new engine session is sent for a reopened conversation: WIMI's
    transcript (older page reads as one line, as ``provider_wire`` builds it),
    then the student's message. With ``latest`` (or when it would not fit
    anyway) only its newest part, under :data:`LATEST_PART_NOTE`."""
    if limit is None:
        limit = TRANSCRIPT_LIMIT_CHARS
    text, cut = transcript_text(prior, limit=limit)
    note = LATEST_PART_NOTE if cut else CARRY_NOTE
    return f"{note}\n\n<transcript>\n{text}\n</transcript>\n\n{message}"


# -- where a session is remembered on this computer (Q7) ---------------------------

SESSIONS_FILE = "conversations.json"


def _read_sessions(folder: Path) -> Dict[str, Any]:
    try:
        data = json.loads((Path(folder) / SESSIONS_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def remember_session(folder, stored_id: int, session: Dict[str, Any]) -> None:
    """Record, beside this profile's engine folder (device-local, never in a
    ``.wimi``), which engine session a saved conversation last ran under.
    Best effort: a reopen without it carries on with the transcript."""
    try:
        folder = Path(folder)
        folder.mkdir(parents=True, exist_ok=True)
        data = _read_sessions(folder)
        data[str(int(stored_id))] = {"session": str(session.get("session")),
                                     "config_dir": session.get("config_dir")}
        tmp = folder / (SESSIONS_FILE + ".tmp")
        tmp.write_text(json.dumps(data, sort_keys=True), encoding="utf-8")
        tmp.replace(folder / SESSIONS_FILE)
    except (OSError, TypeError, ValueError) as exc:
        logger.warning("claude plan: session not remembered: %s", type(exc).__name__)


def forget_session(folder, stored_id: int) -> None:
    try:
        folder = Path(folder)
        data = _read_sessions(folder)
        if data.pop(str(int(stored_id)), None) is not None:
            (folder / SESSIONS_FILE).write_text(json.dumps(data, sort_keys=True),
                                                encoding="utf-8")
    except (OSError, TypeError, ValueError):
        pass


def recall_session(folder, stored_id: int) -> Optional[Dict[str, Any]]:
    entry = _read_sessions(Path(folder)).get(str(int(stored_id)))
    if isinstance(entry, dict) and entry.get("session"):
        return {"session": str(entry["session"]), "config_dir": entry.get("config_dir")}
    return None


def _config_root(config_dir: Optional[str]) -> Path:
    return Path(config_dir) if config_dir else Path.home() / ".claude"


def session_on_disk(config_dir: Optional[str], session_id: str) -> bool:
    """Whether the engine's transcript of ``session_id`` is in that config
    folder (``projects/<cwd>/<session>.jsonl``, Wave 0 item 2)."""
    if not session_id or "/" in session_id or "\\" in session_id:
        return False
    try:
        return any(_config_root(config_dir).glob(f"projects/*/{session_id}.jsonl"))
    except OSError:
        return False


# -- one engine session, held open by its own task ----------------------------------

class ClaudeSession:
    """One ``ClaudeSDKClient`` for one conversation, entered and left in its
    own task on the jobs loop (the SDK's client may not cross tasks)."""

    def __init__(self, sdk: SdkAdapter, signature: Tuple, config_dir: Optional[str]):
        self.sdk = sdk
        self.signature = signature
        self.config_dir = config_dir
        self.client = None
        self.session_id: Optional[str] = None
        #: The conversation's length after the last turn this session saw.
        self.seen = 0
        self.broken = False
        #: The turn under way, read by the hooks.
        self.turn: Optional[_Turn] = None
        self._ready: Optional[asyncio.Future] = None
        self._closing: Optional[asyncio.Event] = None
        self._task: Optional[asyncio.Task] = None

    @property
    def alive(self) -> bool:
        return (self.client is not None and not self.broken and self._task is not None
                and not self._task.done())

    async def open(self, options) -> None:
        loop = asyncio.get_running_loop()
        self._ready = loop.create_future()
        self._closing = asyncio.Event()
        self._task = asyncio.ensure_future(self._hold(options))
        await asyncio.shield(self._ready)

    async def _hold(self, options) -> None:
        try:
            client = self.sdk.client(options)
            async with client:
                self.client = client
                if not self._ready.done():
                    self._ready.set_result(client)
                await self._closing.wait()
        except BaseException as exc:  # noqa: BLE001
            if self._ready is not None and not self._ready.done():
                self._ready.set_exception(
                    exc if isinstance(exc, Exception) else RuntimeError(type(exc).__name__))
            elif not isinstance(exc, asyncio.CancelledError):
                logger.warning("claude plan: the session ended with %s", type(exc).__name__)
        finally:
            self.client = None

    async def aclose(self) -> None:
        if self._closing is not None:
            self._closing.set()
        task = self._task
        if task is None or task.done():
            return
        done, _pending = await asyncio.wait({task}, timeout=CLOSE_SECONDS)
        if not done:
            task.cancel()

    # -- hooks (the SDK calls them while the turn's tools run) --------------------

    async def pre_tool(self, data, tool_use_id=None, _context=None):
        name = str((data or {}).get("tool_name") or "")
        if not name.startswith(TOOL_PREFIX):
            return {"hookSpecificOutput": {
                "hookEventName": "PreToolUse", "permissionDecision": "deny",
                "permissionDecisionReason": "Only WIMI's own tools are available here."}}
        short = strip_prefix(name)
        args = (data or {}).get("tool_input") or {}
        turn = self.turn
        if turn is not None:
            refusal = turn.policy.before_tool(short, args)
            if refusal is not None:
                return {"hookSpecificOutput": {
                    "hookEventName": "PreToolUse", "permissionDecision": "deny",
                    "permissionDecisionReason": refusal}}
            call_id = str(tool_use_id or (data or {}).get("tool_use_id") or "")
            if call_id not in turn.started:
                turn.started.add(call_id)
                turn.emit({"kind": "tool_started", "name": short,
                           "step": max(1, turn.replies), "step_cap": turn.step_cap,
                           "doing": describe_call(short, args),
                           **running_action(short, args)})
        return {"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                       "permissionDecision": "allow"}}

    async def post_tool(self, data, tool_use_id=None, _context=None):
        data = data or {}
        name = str(data.get("tool_name") or "")
        if not name.startswith(TOOL_PREFIX) or self.turn is None:
            return {}
        turn = self.turn
        short = strip_prefix(name)
        args = data.get("tool_input") or {}
        response = data.get("tool_response")
        content = text_of(response)
        is_error = bool(isinstance(response, dict) and response.get("isError"))
        checked, stuck = turn.policy.after_tool(short, args, content)
        call_id = str(tool_use_id or data.get("tool_use_id") or "")
        turn.hooked[call_id] = (checked, is_error)
        out: Dict[str, Any] = {}
        if checked != content:
            out["hookSpecificOutput"] = {"hookEventName": "PostToolUse",
                                         "updatedMCPToolOutput": replace_text(response, checked)}
        if stuck:
            out["continue_"] = False
            out["stopReason"] = STUCK_MESSAGE
        return out

    async def post_tool_failure(self, data, tool_use_id=None, _context=None):
        data = data or {}
        name = str(data.get("tool_name") or "")
        if not name.startswith(TOOL_PREFIX) or self.turn is None:
            return {}
        turn = self.turn
        short = strip_prefix(name)
        content = str(data.get("error") or "The tool failed.")
        checked, stuck = turn.policy.after_tool(short, data.get("tool_input") or {}, content)
        turn.hooked[str(tool_use_id or data.get("tool_use_id") or "")] = (checked, True)
        if stuck:
            return {"continue_": False, "stopReason": STUCK_MESSAGE}
        return {}

    def hooks(self) -> Dict[str, Any]:
        return {
            "PreToolUse": [self.sdk.hook_matcher(None, [self.pre_tool])],
            "PostToolUse": [self.sdk.hook_matcher(None, [self.post_tool])],
            "PostToolUseFailure": [self.sdk.hook_matcher(None, [self.post_tool_failure])],
        }


# -- the engine ----------------------------------------------------------------------

class ClaudePlanEngine:
    """The student's Claude plan, through the Claude Agent SDK.

    ``launch`` is Wave 2's ``EngineLaunch`` for this profile (program, env
    with the sign-in, config folder, model). ``server_for(conversation)``
    returns the panel's MCP server for that conversation (a low-level
    ``mcp.server.Server``; ``app.assistant.client.panel_server_opener``).
    ``sdk`` is an :class:`SdkAdapter` (default: the real SDK)."""

    kind = KIND
    #: The engine serves WIMI's tools to its own program, in process: a loop
    #: run does not open an MCP session for it.
    opens_own_server = True
    #: Named in the panel's long-conversation question (N3).
    plan_name = "Claude"

    def __init__(self, launch, *, server_for: Callable[[Conversation], Any],
                 sdk: Optional[SdkAdapter] = None,
                 reasoning_effort: Optional[str] = None):
        self.launch = launch
        self.server_for = server_for
        self._sdk = sdk
        self.reasoning_effort = reasoning_effort

    @property
    def model(self) -> Optional[str]:
        return getattr(self.launch, "model", None)

    @property
    def computer_signin(self) -> bool:
        return getattr(self.launch, "source", None) in ("wimi", "student")

    def sdk(self) -> SdkAdapter:
        if self._sdk is None:
            self._sdk = real_sdk()
        return self._sdk

    # -- reopening (Q7, N3) ---------------------------------------------------------

    def resumable(self, conversation: Conversation) -> Optional[str]:
        """The engine session to resume for a reopened conversation, when it
        is on this computer, in this profile's engine folder."""
        record = getattr(conversation, "engine_resume", None) or {}
        session = record.get("session")
        if not session:
            return None
        if (record.get("config_dir") or None) != (self.launch.config_dir or None):
            return None
        return session if session_on_disk(self.launch.config_dir, session) else None

    def needs_carry_question(self, conversation: Conversation) -> bool:
        """Whether the student must be asked before the next message (N3):
        the conversation has turns this engine has no session for, it cannot
        be resumed here, no answer was given yet, and its transcript is too
        long to send whole."""
        state = getattr(conversation, "engine_state", None)
        if isinstance(state, ClaudeSession) and state.alive and state.seen == len(conversation):
            return False
        if getattr(conversation, "engine_carry", None) or not len(conversation):
            return False
        if self.resumable(conversation):
            return False
        return carry_size(conversation) > TRANSCRIPT_LIMIT_CHARS

    # -- one turn ---------------------------------------------------------------------

    def _signature(self, system: str, step_cap: int) -> Tuple:
        launch = self.launch
        env = tuple(sorted((k, hash(v)) for k, v in (launch.env or {}).items()))
        return (launch.program, launch.config_dir, launch.cwd, launch.model, env,
                self.reasoning_effort, int(step_cap), hash(system))

    async def run_turn(self, conversation: Conversation, *, open_tools=None, cancel,
                       emit, system: Optional[str] = None, step_cap: int,
                       repeat_stop: Optional[int] = None) -> TurnOutcome:
        system = engine_prompt(system)
        policy = TurnPolicy(step_cap, repeat_stop)
        wire = conversation.wire()
        new_text = wire[-1]["text"] if wire and wire[-1].get("role") == "user" else None
        before = len(wire) - (1 if new_text is not None else 0)
        try:
            session, prompt = await self._session_for(conversation, system, step_cap,
                                                      wire, new_text, before)
        except asyncio.CancelledError:
            raise
        except ImportError:
            return TurnOutcome(TurnOutcome.FAILED, ENGINE_START_MESSAGE, "engine_failed")
        except Exception as exc:  # noqa: BLE001 - never the exception's text: it may name the env
            logger.warning("claude plan: the engine did not start: %s", type(exc).__name__)
            return TurnOutcome(TurnOutcome.FAILED, ENGINE_START_MESSAGE, "engine_failed")
        turn = _Turn(conversation, emit, policy, int(step_cap))
        session.turn = turn
        cancelled = False
        try:
            if cancel.is_set():
                raise asyncio.CancelledError()
            await session.client.query(prompt)
            async for message in session.client.receive_response():
                if turn.handle(message):
                    break
                if cancel.is_set() and not cancelled:
                    cancelled = True
                    await self._interrupt(session)
        except asyncio.CancelledError:
            await self._wind_down(session, turn)
            turn.answer_the_rest(STOPPED_WHILE_RUNNING_RESULT)
            self._settle(conversation, session, turn, TurnOutcome.CANCELLED)
            raise
        except Exception as exc:  # noqa: BLE001 - the engine's process failed
            logger.warning("claude plan: the turn failed: %s", type(exc).__name__)
            session.broken = True
            turn.answer_the_rest(NOT_ANSWERED_RESULT)
            outcome = TurnOutcome(TurnOutcome.FAILED, ENGINE_FAILED_MESSAGE.format(detail=""),
                                  "engine_failed", steps=turn.replies)
            self._settle(conversation, session, turn, outcome.state)
            return outcome
        finally:
            session.turn = None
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

    def _settle(self, conversation: Conversation, session: ClaudeSession, turn: _Turn,
                state: str) -> None:
        if turn.session_id:
            session.session_id = turn.session_id
        session.seen = len(conversation)
        if (state == TurnOutcome.FAILED and not turn.recorded_anything):
            # The student's message is taken back (#1105) and sent again:
            # this session counts it as not seen, and simply sees it twice.
            wire = conversation.wire()
            if wire and wire[-1].get("role") == "user":
                session.seen -= 1
        if session.session_id:
            conversation.engine_session = {"kind": KIND, "session": session.session_id,
                                           "config_dir": self.launch.config_dir}

    async def _session_for(self, conversation: Conversation, system: str, step_cap: int,
                           wire, new_text: Optional[str], before: int):
        """The conversation's engine session (reused, resumed or new) and the
        prompt to send it."""
        signature = self._signature(system, step_cap)
        state = getattr(conversation, "engine_state", None)
        old = state if isinstance(state, ClaudeSession) else None
        in_step = old is not None and old.seen == before
        if old is not None and old.alive and in_step and old.signature == signature:
            return old, new_text if new_text is not None else CONTINUE_PROMPT
        resume = None
        if old is not None and in_step and old.session_id:
            resume = old.session_id  # same turns, new settings: the same session
        if old is not None:
            await old.aclose()
            conversation.engine_state = None
        if resume is None and old is None and before:
            # A reopened conversation (Q7): its engine session, if it is
            # still here. Used once; after that the conversation's own
            # session is the one to carry on.
            resume = self.resumable(conversation)
        conversation.engine_resume = None
        prior = wire[:before]
        message = new_text if new_text is not None else CONTINUE_PROMPT
        if resume or not prior:
            prompt = message
        else:
            prompt = carry_prompt(conversation.provider_wire()[:before], message,
                                  latest=getattr(conversation, "engine_carry", None) == "latest")
        session = ClaudeSession(self.sdk(), signature, self.launch.config_dir)
        server = self.server_for(conversation)
        options = self.sdk().options(**options_kwargs(
            self.launch, server=server, system=system, step_cap=step_cap,
            hooks=session.hooks(), reasoning_effort=self.reasoning_effort, resume=resume))
        await session.open(options)
        if resume:
            session.session_id = resume
        conversation.engine_state = session
        return session, prompt

    async def _interrupt(self, session: ClaudeSession) -> None:
        client = session.client
        if client is None:
            return
        try:
            await asyncio.wait_for(client.interrupt(), WIND_DOWN_SECONDS)
        except BaseException as exc:  # noqa: BLE001
            if isinstance(exc, asyncio.CancelledError):
                raise
            session.broken = True

    async def _wind_down(self, session: ClaudeSession, turn: _Turn) -> None:
        """After a Stop: interrupt the engine and read what it still sends
        until its result, so the next turn starts clean. A session that does
        not wind down in time is dropped, and the next turn opens a new one
        (resuming the same engine session)."""
        async def drain():
            client = session.client
            if client is None:
                return
            try:
                await asyncio.wait_for(client.interrupt(), WIND_DOWN_SECONDS)
            except Exception:  # noqa: BLE001
                session.broken = True
                return
            async for message in client.receive_response():
                if turn.handle(message):
                    return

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

class _RecordingServer:
    """A low-level MCP server offering only the given tools, each of which
    records its arguments and answers "Recorded." -- the one-shot job's own
    server, never WIMI's: nothing it calls can change anything."""

    def __init__(self, tools: List[Dict[str, Any]]):
        from mcp import types  # noqa: PLC0415
        from mcp.server.lowlevel import Server  # noqa: PLC0415
        self.calls: List[Tuple[str, Dict[str, Any]]] = []
        server = Server(SERVER_NAME)
        listed = [types.Tool(name=t["name"], description=t.get("description") or "",
                             inputSchema=t.get("input_schema") or {"type": "object"})
                  for t in tools]
        names = {t["name"] for t in tools}

        @server.list_tools()
        async def _list():
            return listed

        @server.call_tool(validate_input=False)
        async def _call(name, arguments):
            if name not in names:
                return [types.TextContent(type="text", text="There is no such tool.")]
            self.calls.append((name, dict(arguments or {})))
            return [types.TextContent(type="text", text="Recorded.")]

        self.server = server


class ClaudeOneShot:
    """A provider-shaped adapter that asks the Claude plan ONE question with a
    set of tools, for *Find related topics* (owner, #1193 comment 16166:
    "Yes, through the engine"). ``stream(messages, tools, cancel, system)``
    yields the tool calls the model made and then ``Done``, or a ``Failure``
    whose code and sentence the button's bar shows; a usage limit is
    :data:`USAGE_LIMIT`. The tools are served by a recording server of their
    own, so the job's id-only calls, validation and cards are unchanged."""

    kind = KIND

    def __init__(self, launch, *, sdk: Optional[SdkAdapter] = None,
                 reasoning_effort: Optional[str] = None, max_turns: int = 2):
        self.launch = launch
        self._sdk = sdk
        self.reasoning_effort = reasoning_effort
        self.max_turns = max_turns

    @property
    def model(self) -> Optional[str]:
        return getattr(self.launch, "model", None)

    def sdk(self) -> SdkAdapter:
        if self._sdk is None:
            self._sdk = real_sdk()
        return self._sdk

    async def stream(self, messages, tools, cancel, *, system: Optional[str] = None):
        outcome = await self._ask(messages, tools, system)
        if isinstance(outcome, Failure):
            yield outcome
            return
        for index, (name, arguments) in enumerate(outcome):
            yield ToolCall(f"call_{index + 1}", name, arguments)
        yield Done()

    async def _ask(self, messages, tools, system):
        user_text = "\n\n".join(str(m.get("text") or "") for m in messages or []
                                if m.get("role") == "user")
        recorder = _RecordingServer(list(tools or []))
        conversation = Conversation()
        policy = TurnPolicy(self.max_turns)
        turn = _Turn(conversation, lambda _event: None, policy, self.max_turns)
        holder = ClaudeSession(self.sdk(), (), self.launch.config_dir)
        holder.turn = turn

        async def stop_after_report(data, tool_use_id=None, context=None):
            await holder.post_tool(data, tool_use_id, context)
            return {"continue_": False, "stopReason": "Recorded."}

        sdk = holder.sdk
        hooks = {
            "PreToolUse": [sdk.hook_matcher(None, [holder.pre_tool])],
            "PostToolUse": [sdk.hook_matcher(None, [stop_after_report])],
        }
        try:
            options = sdk.options(**options_kwargs(
                self.launch, server=recorder.server, system=system,
                step_cap=self.max_turns, hooks=hooks, reasoning_effort=self.reasoning_effort))
            async with sdk.client(options) as client:
                await client.query(user_text)
                async for message in client.receive_response():
                    if turn.handle(message):
                        break
        except asyncio.CancelledError:
            raise
        except ImportError:
            return Failure("engine_failed", ENGINE_START_MESSAGE)
        except Exception as exc:  # noqa: BLE001
            logger.warning("claude plan: the one-shot job failed: %s", type(exc).__name__)
            return Failure("engine_failed", ENGINE_FAILED_MESSAGE.format(detail=""))
        if recorder.calls:
            return recorder.calls
        outcome = classify(turn, cancelled=False,
                           computer=getattr(self.launch, "source", None) in ("wimi", "student"))
        if outcome.state == TurnOutcome.FAILED:
            return Failure(outcome.code or "engine_failed", outcome.message or "")
        return []
