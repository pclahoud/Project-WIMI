"""One conversation with the panel's assistant.

A :class:`Conversation` lives in :class:`~app.assistant.jobs.AssistantJobs`
while it is open, and is dropped from there on a profile switch and when
the window closes. Since #1077 (owner, 2026-11-21) it is also SAVED: the
panel's Qt half (``AssistantPanelBridge``) writes :meth:`wire` into the
profile's ``assistant_conversations`` table (m051) on the GUI thread when a
turn ends, and a past conversation is reopened with :meth:`from_messages`.
That replaced the v1 rule (owner's answer 13 on #984: in memory only). This
module still touches no database and no Qt object: ``stored_id``,
``provider`` and ``model`` are plain attributes the Qt half sets.

It is also where decision 14's check reads from: the server's
``ServerContext.student_messages`` is :meth:`student_messages`, so an entry's
explanation or reflection proposed from the panel must be words the
student actually typed here.
"""
from __future__ import annotations

import copy
import json
import threading
from typing import Any, Dict, List, Optional

from app.browser_control import BROWSER_TOOL_NAMES, short_label

from .actions import ACTION_TOOLS, finished_action
from .progress import mark_step, normalise_steps, progress_from_messages, reply_for
from .questions import ASK_USER_TOOL, answer_lines, answer_words

__all__ = ["BANK_CODE_TOOL", "BANK_READ_TOOL", "BANK_IMAGES_TOOL", "BANK_IMAGE_COPY_TOOL",
           "Conversation", "bank_read_notice", "IMAGE_TOOL", "elided_image_argument"]

#: The tool that takes an image's bytes in its arguments (#1153 Wave 3).
IMAGE_TOOL = "add_image_to_entry"
#: The argument that carries them, as base64.
IMAGE_ARGUMENT = "data_base64"


def elided_image_argument(value: Any) -> Any:
    """What :meth:`Conversation.add_tool_result` keeps of an
    ``add_image_to_entry`` call's ``data_base64`` once the call has run:
    ``"[image, N bytes, sha256 <12 hex>]"``, from the decoded bytes when they
    decode, else from the text's own length. A few MB of base64 kept in the
    conversation would be sent back to the provider on every later turn and
    saved in the profile (#1077), so it travels in a ``.wimi``. Anything
    that is not a string, or is already elided, comes back unchanged."""
    import base64
    import binascii
    import hashlib
    if not isinstance(value, str) or value.startswith("[image, "):
        return value
    text = value
    if text[:5].lower() == "data:":
        text = text.partition(",")[2]
    try:
        data = base64.b64decode("".join(text.split()), validate=True)
    except (binascii.Error, ValueError):
        data = value.encode("utf-8", "replace")
    return f"[image, {len(data)} bytes, sha256 {hashlib.sha256(data).hexdigest()[:12]}]"


#: The tool whose every successful call the conversation shows (#1078).
BANK_READ_TOOL = "read_bank_page"
#: The page's code, shown the same way with its own words (#1106).
BANK_CODE_TOOL = "read_bank_page_code"
#: #1153 Wave 5: listing the page's images (a read), and copying one onto
#: an entry (a fetch made with the student's session in the pane).
BANK_IMAGES_TOOL = "bank_list_images"
BANK_IMAGE_COPY_TOOL = "add_bank_image_to_entry"


def bank_read_notice(name: str, content: str, is_error: bool) -> Optional[str]:
    """The line the panel draws for a successful ``read_bank_page`` (owner,
    #1078: "the chat shows each read"), or for a successful action in the
    pane (#1079 safeguard 2: "every action shown as a line in the chat"), or
    ``None`` for any other call. The host only, never the address, so a
    token in a query string never reaches the transcript. An action's line
    is the ``notice`` its tool wrote (``mcp_tools.bank_browser``). A read of
    the page's code (#1106) says so: "WIMI read the page's code at <host>",
    so it is told apart from a read of the text. Listing the page's images
    and copying one (#1153 Wave 5) say so too: "WIMI listed the images on
    the page at <host>", "WIMI copied an image from <host> to an entry"."""
    if is_error or (name not in (BANK_READ_TOOL, BANK_CODE_TOOL, BANK_IMAGES_TOOL,
                                 BANK_IMAGE_COPY_TOOL)
                    and name not in BROWSER_TOOL_NAMES):
        return None
    try:
        reply = json.loads(content)
    except (TypeError, ValueError):
        return None
    if not isinstance(reply, dict) or reply.get("error"):
        return None
    if name in BROWSER_TOOL_NAMES:
        notice = reply.get("notice")
        if not reply.get("ok") or not isinstance(notice, str) or not notice:
            return None
        return short_label(notice, 200)
    host = reply.get("host")
    if not isinstance(host, str) or not host:
        return None
    if name == BANK_CODE_TOOL:
        return f"WIMI read the page's code at {host}"
    if name == BANK_IMAGES_TOOL:
        return f"WIMI listed the images on the page at {host}"
    if name == BANK_IMAGE_COPY_TOOL:
        if reply.get("proposal_id") is None:
            return None
        return f"WIMI copied an image from {host} to an entry"
    return f"WIMI read the page at {host}"


_ROLES = ("user", "assistant", "tool")


def _reply_proposal_id(content: Optional[str]) -> Optional[int]:
    """The ``proposal_id`` a tool's reply carries, or ``None``."""
    try:
        reply = json.loads(content or "")
    except (TypeError, ValueError):
        return None
    pid = reply.get("proposal_id") if isinstance(reply, dict) else None
    if isinstance(pid, int) and not isinstance(pid, bool):
        return pid
    return None


def _answers_row(content: Optional[str], is_error: bool) -> Optional[Dict[str, Any]]:
    """The transcript row for an answered ``ask_user`` (#1193 Wave 8):
    ``{"role": "answers", "items": [{question, answer}], "text"}``, or
    ``None`` when the student did not answer (a refusal or an ended wait
    draws nothing on a reopen)."""
    if is_error:
        return None
    try:
        reply = json.loads(content or "")
    except (TypeError, ValueError):
        return None
    if not isinstance(reply, dict) or reply.get("answered") is not True:
        return None
    items = answer_lines(reply.get("answers") or [])
    return {"role": "answers", "items": items,
            "text": "\n".join(f"{i['question']} {i['answer']}" for i in items)}


#: The page reads trimmed from what is sent to the model once a newer one
#: exists (#1079); the code read joined them with #1106, and the list of the
#: page's images with #1153 Wave 5.
PAGE_READ_TOOLS = (BANK_READ_TOOL, "bank_snapshot", BANK_CODE_TOOL, BANK_IMAGES_TOOL)


def _code_offset(content: Optional[str]) -> Optional[int]:
    """The ``offset`` a code read's reply starts at, or ``None``."""
    try:
        reply = json.loads(content or "")
    except (TypeError, ValueError):
        return None
    if not isinstance(reply, dict):
        return None
    try:
        return int(reply.get("offset") or 0)
    except (TypeError, ValueError):
        return None

#: What the panel's system prompt tells the model about that trimming
#: (#1098, option (a)). The model had read a value off a modal, read the
#: page again before using it, and lost it, with nothing having said either
#: that this happens or that its own replies are never trimmed. Only the
#: panel trims (``provider_wire``), so this lives in the panel's prompt and
#: not in a tool description another MCP client would read. It is said once
#: here rather than in each marker: a longer marker, repeated per read, cost
#: about 3,300 characters over a 40-read conversation and broke #1079's
#: pinned saving (``test_tokens_saved_on_a_forty_read_conversation``).
#: It names the code read too, which joined ``PAGE_READ_TOOLS`` with #1106
#: and is trimmed by the same rule (its latest run of pieces stays whole).
TRIMMED_READS_NOTE = (
    "Only your latest page read and your latest page map stay in full, "
    "and your latest read of the page's code, every piece of it. "
    "Each earlier one is replaced by a one-line marker ending \"superseded]\" "
    "once you read the page again, and its text is no longer shown to you. "
    "So before you read the page again, write any value you "
    "still need from it (a question ID, a code, an answer, a number) in "
    "your reply, or propose it. Your own replies are never cut."
)


def superseded_line(name: str, content: Optional[str], step: int) -> str:
    """The one line an older page read becomes in the model's copy. Kept
    this short on purpose (#1098): it is repeated for every older read, so
    words added here cost on every one of them, which is the saving #1079's
    fix 4 exists for. What it means is said once, in
    :data:`TRIMMED_READS_NOTE`."""
    host = ""
    try:
        reply = json.loads(content or "")
        if isinstance(reply, dict):
            host = str(reply.get("host") or "")
    except (TypeError, ValueError):
        pass
    what = ("page map" if name == "bank_snapshot"
            else "page code read" if name == BANK_CODE_TOOL
            else "image list" if name == BANK_IMAGES_TOOL else "page read")
    where = f" of {host}" if host else ""
    return f"[{what}{where} at step {step}, superseded]"


#: #1203 Wave 4 follow-up (owner, #1203 comment 16237: "Teach panel
#: images"): the most images one batch of tool replies keeps for the model,
#: and the longest one kept (base64 characters, a little over the 5 MiB
#: ``anki_view_image`` sends). An image over either is not kept, and its
#: reply goes to the model as text, as before.
MAX_KEPT_IMAGES = 10
MAX_KEPT_IMAGE_CHARS = 7 * 1024 * 1024


def image_superseded_line(count: int, step: int) -> str:
    """What an older tool reply's images become in the model's copy, after
    its text: one short line, like an older page read's (#1079)."""
    what = "image" if count == 1 else f"{count} images"
    return f"[{what} from step {step}, no longer shown; call the tool again to see it]"


class Conversation:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._messages: List[Dict[str, Any]] = []
        #: The images the latest batch of tool replies returned (#1203 Wave
        #: 4 follow-up), by ``tool_call_id``: ``[{"mime_type", "data"}]``.
        #: In memory only: never in :meth:`wire`, so never saved (#1077) and
        #: never in a ``.wimi``. Dropped when a later batch returns images.
        self._images: Dict[str, List[Dict[str, str]]] = {}
        #: The assistant message whose calls returned the kept images.
        self._image_owner: Optional[Dict[str, Any]] = None
        #: Every tool call that returned an image in this session, and how
        #: many: no bytes, only so an older reply can say its image is gone.
        self._imaged_calls: Dict[str, int] = {}
        #: The review session the entry form was on when the student last
        #: pressed Send (#831 Wave 4), copied on the GUI thread; the jobs
        #: thread reads only this copy, never a Qt object.
        self._open_session: Optional[int] = None
        #: What the assistant remembers (#1089), as the GUI thread read it
        #: at the last Send: the system prompt's block, and the open
        #: exam's and the pane's bank's ``(id, name)`` that ``remember``
        #: uses when it names none. Plain values; the jobs thread reads
        #: only these copies.
        self._memory_note = ""
        self._memory_exam: Optional[tuple] = None
        self._memory_bank: Optional[tuple] = None
        #: The system prompt's block naming the changes the student has
        #: undone (#1128), as the GUI thread read it at the last Send.
        self._undone_note = ""
        #: The ``assistant_conversations`` row this is saved in, or None
        #: until its first turn ends (#1077). Set on the GUI thread only.
        self.stored_id: Optional[int] = None
        #: The provider and model the panel's settings named at the last
        #: Send, recorded with the conversation (#1077). Never a key.
        self.provider: Optional[str] = None
        self.model: Optional[str] = None
        #: Set when the student deletes this conversation while it is
        #: open: its late turn_end must not save it back.
        self.discarded = False
        #: The loop run this conversation is one question of (#1102 Wave
        #: 1), as a plain dict ``{run_id, batch_id, session_id,
        #: collect_mode}``, or None for the panel's own conversation. Set by
        #: ``app.assistant.loop_runs`` before the question's session opens;
        #: the session's context reads it (``mcp_tools.context.LoopRunScope``).
        self.loop_scope: Optional[Dict[str, Any]] = None
        #: The steps of a long job and each one's state (#1193 Wave 9,
        #: ``app.assistant.progress``), or None. Changed by the progress
        #: tools under the lock; rebuilt from their replies on a reopen.
        self._progress: Optional[Dict[str, Any]] = None
        #: What a plan engine keeps open for this conversation (#1193 Wave 3:
        #: the Claude engine's client and its session), or None. Opened and
        #: closed on the jobs loop; never saved. ``AssistantJobs.clear``
        #: closes it (``engines.release_engine_state``).
        self.engine_state: Any = None
        #: The engine session this conversation last ran under, as the engine
        #: reported it (``{"kind", "session", "config_dir"}``), for the GUI
        #: thread to remember beside the profile's engine folder after a save,
        #: so a reopen on this computer can resume it (Q7). Never saved in
        #: the profile.
        self.engine_session: Optional[Dict[str, Any]] = None
        #: Set on a reopened conversation from that record: the engine session
        #: to resume, if it is still in this profile's engine folder.
        self.engine_resume: Optional[Dict[str, Any]] = None
        #: The student's answer when a reopened conversation is too long to
        #: hand a new engine session whole (N3): ``"latest"`` sends its
        #: newest part. Asked once per reopening, never remembered.
        self.engine_carry: Optional[str] = None

    @classmethod
    def from_messages(cls, messages: List[Dict[str, Any]]) -> "Conversation":
        """A conversation rebuilt from what :meth:`wire` gave when it was
        saved (#1077). Anything that is not one of the three message shapes
        is left out rather than handed to a provider."""
        conv = cls()
        for m in messages or []:
            if not isinstance(m, dict) or m.get("role") not in _ROLES:
                continue
            if m["role"] == "user" and isinstance(m.get("text"), str):
                conv._messages.append({"role": "user", "text": m["text"]})
            elif m["role"] == "assistant":
                conv._messages.append({
                    "role": "assistant", "text": str(m.get("text") or ""),
                    "tool_calls": [c for c in (m.get("tool_calls") or [])
                                   if isinstance(c, dict)]})
            elif m["role"] == "tool":
                conv._messages.append({
                    "role": "tool", "tool_call_id": str(m.get("tool_call_id") or ""),
                    "name": str(m.get("name") or ""),
                    "content": str(m.get("content") or ""),
                    "is_error": bool(m.get("is_error"))})
        # #1193 Wave 9: every progress reply carries the whole list, so the
        # last one that succeeded is the list the conversation ended with.
        conv._progress = progress_from_messages(conv._messages)
        return conv

    # -- the steps of a long job (#1193 Wave 9) --------------------------------

    def set_progress(self, title: Any, steps: Any) -> Dict[str, Any]:
        """Replace the list (``set_progress_steps``). Returns the tool's
        reply; ``ValueError`` with a sentence for a bad list, which changes
        nothing."""
        plan = normalise_steps(title, steps)
        with self._lock:
            self._progress = plan
            return reply_for(plan)

    def mark_progress_step(self, step: Any, state: Any) -> Dict[str, Any]:
        """Set one step started or done (``mark_progress_step``). Returns the
        tool's reply; ``ValueError`` with a sentence changes nothing."""
        with self._lock:
            plan = mark_step(self._progress, step, state)
            self._progress = plan
            return reply_for(plan, changed=step)

    def progress(self) -> Optional[Dict[str, Any]]:
        """A copy of the list, or None while there is none."""
        with self._lock:
            return copy.deepcopy(self._progress)

    def set_open_session(self, session_id: Optional[int]) -> None:
        with self._lock:
            self._open_session = session_id if isinstance(session_id, int) else None

    def open_session(self) -> Optional[int]:
        with self._lock:
            return self._open_session

    def set_memory_context(self, note: str, exam: Optional[tuple] = None,
                           bank: Optional[tuple] = None) -> None:
        """Set on the GUI thread at Send (#1089)."""
        with self._lock:
            self._memory_note = note or ""
            self._memory_exam = tuple(exam) if exam else None
            self._memory_bank = tuple(bank) if bank else None

    def memory_note(self) -> str:
        with self._lock:
            return self._memory_note

    def memory_context(self) -> dict:
        """``{"exam": (id, name) | None, "bank": (id, name) | None}``."""
        with self._lock:
            return {"exam": self._memory_exam, "bank": self._memory_bank}

    def set_undone_note(self, note: str) -> None:
        """Set on the GUI thread at Send and Continue (#1128)."""
        with self._lock:
            self._undone_note = note or ""

    def undone_note(self) -> str:
        with self._lock:
            return self._undone_note

    def proposal_ids(self) -> List[int]:
        """The proposals this conversation filed, oldest first (#1128): the
        ``proposal_id`` of each tool reply that carried one. A refused call
        carries none, so it is not counted."""
        ids: List[int] = []
        with self._lock:
            for m in self._messages:
                if m["role"] != "tool" or m.get("is_error"):
                    continue
                pid = _reply_proposal_id(m.get("content"))
                if pid is not None and pid not in ids:
                    ids.append(pid)
        return ids

    def turn_proposal_ids(self) -> List[List[int]]:
        """The proposals each turn filed (#1193 Wave 10), one list per
        student message, oldest turn first and each list in the order the
        turn filed them: the ``proposal_id`` of each tool reply between that
        message and the next. A Continue adds no student message, so it
        carries the same turn on and its changes join that turn's list. Read
        from the messages themselves, so a reopened conversation (#1077,
        m051) offers the same lists with nothing extra saved. A refused call
        carries no id and is not counted."""
        turns: List[List[int]] = []
        with self._lock:
            for m in self._messages:
                if m["role"] == "user":
                    turns.append([])
                    continue
                if m["role"] != "tool" or m.get("is_error") or not turns:
                    continue
                pid = _reply_proposal_id(m.get("content"))
                if pid is not None and pid not in turns[-1]:
                    turns[-1].append(pid)
        return turns

    def add_user(self, text: str) -> Dict[str, Any]:
        """Append the student's message. Returns the message itself, which
        :meth:`discard_unanswered` takes back if its turn fails first."""
        message = {"role": "user", "text": text}
        with self._lock:
            self._messages.append(message)
        return message

    def discard_unanswered(self, message: Dict[str, Any]) -> bool:
        """Take back a student message whose turn failed before the
        assistant said or did anything (#1105): ``True`` if ``message`` (the
        object :meth:`add_user` returned) was still the last message and is
        now gone. Anything after it -- text, a tool call, a tool result --
        means the model answered, and the message stays. Without this a
        resend after, say, a missing key reached the model twice in a row,
        and was saved that way."""
        with self._lock:
            if self._messages and self._messages[-1] is message:
                self._messages.pop()
                return True
        return False

    def add_assistant(self, text: str, tool_calls: Optional[List[Dict[str, Any]]] = None) -> None:
        if not text and not tool_calls:
            return
        with self._lock:
            self._messages.append({"role": "assistant", "text": text or "",
                                   "tool_calls": list(tool_calls or [])})

    def add_tool_result(self, call_id: str, name: str, content: str,
                        is_error: bool = False,
                        images: Optional[List[Dict[str, str]]] = None) -> None:
        """Append a tool's reply. ``images`` (#1203 Wave 4 follow-up) are the
        image blocks it returned, ``{"mime_type", "data"}``; they are kept in
        memory for :meth:`provider_wire` only, never in :meth:`wire`."""
        with self._lock:
            if name == IMAGE_TOOL:
                self._elide_image_call(call_id)
            self._messages.append({"role": "tool", "tool_call_id": call_id,
                                   "name": name, "content": content,
                                   "is_error": bool(is_error)})
            if images and not is_error:
                self._keep_images(call_id, images)

    def _keep_images(self, call_id: str, images: List[Dict[str, str]]) -> None:
        """Keep ``images`` as the latest batch's (called under the lock). A
        reply answering a newer assistant message starts a new batch, and
        the older batch's bytes are let go."""
        owner = next((m for m in reversed(self._messages) if m["role"] == "assistant"),
                     None)
        if owner is not self._image_owner:
            self._images = {}
            self._image_owner = owner
        already = sum(len(v) for v in self._images.values())
        kept: List[Dict[str, str]] = []
        for image in images:
            data = image.get("data") if isinstance(image, dict) else None
            mime = image.get("mime_type") if isinstance(image, dict) else None
            if (not isinstance(data, str) or not data or not isinstance(mime, str)
                    or len(data) > MAX_KEPT_IMAGE_CHARS
                    or already + len(kept) >= MAX_KEPT_IMAGES):
                continue
            kept.append({"mime_type": mime, "data": data})
        self._imaged_calls[call_id] = self._imaged_calls.get(call_id, 0) + len(images)
        if kept:
            self._images[call_id] = kept

    def has_images(self) -> bool:
        """Whether tool replies' images are kept for the model now."""
        with self._lock:
            return bool(self._images)

    def _elide_image_call(self, call_id: str) -> None:
        """Replace the image bytes in the ``add_image_to_entry`` call
        ``call_id`` with one line (:func:`elided_image_argument`), now that
        it has run. Called under the lock."""
        for m in reversed(self._messages):
            if m["role"] != "assistant":
                continue
            for call in m.get("tool_calls") or []:
                if call.get("id") == call_id and isinstance(call.get("arguments"), dict) \
                        and IMAGE_ARGUMENT in call["arguments"]:
                    call["arguments"] = dict(call["arguments"])
                    call["arguments"][IMAGE_ARGUMENT] = elided_image_argument(
                        call["arguments"][IMAGE_ARGUMENT])
                    return

    def wire(self) -> List[Dict[str, Any]]:
        """A copy the provider adapters translate; never the live list."""
        with self._lock:
            return copy.deepcopy(self._messages)

    def provider_wire(self) -> List[Dict[str, Any]]:
        """What is sent to the model: :meth:`_trimmed_wire` (older page reads
        cut to a line, #1079), plus the images tool replies returned (#1203
        Wave 4 follow-up, owner on #1203 comment 16237). The same principle
        as the page reads: only the LATEST batch's images (the replies to one
        assistant message) go whole, as that reply's ``images``, for the
        adapter to send as image blocks; an older reply that returned images
        keeps its text and gains :func:`image_superseded_line`, so a long
        conversation does not send every image again. Images are never in
        :meth:`wire` or what is saved: a reopened conversation has none,
        and its image replies go as their text."""
        with self._lock:
            images = {k: [dict(i) for i in v] for k, v in self._images.items()}
            imaged = dict(self._imaged_calls)
        messages = self._trimmed_wire()
        if not imaged:
            return messages
        step = 0
        for m in messages:
            if m.get("role") == "assistant":
                step += 1
            elif m.get("role") == "tool" and not m.get("is_error"):
                call_id = m.get("tool_call_id")
                if call_id in images:
                    m["images"] = images[call_id]
                elif call_id in imaged:
                    line = image_superseded_line(imaged[call_id], step)
                    text = m.get("content") or ""
                    m["content"] = text + "\n" + line if text else line
        return messages

    def _trimmed_wire(self) -> List[Dict[str, Any]]:
        """What is sent to the model (#1079, owner's choice 4, comment
        14666): :meth:`wire`, except that only the LATEST page read
        (``read_bank_page``) and the latest page map (``bank_snapshot``) stay
        whole; each older one is replaced by one line,
        "[page read of <host> at step N, superseded]" (:func:`superseded_line`),
        where N counts the assistant's replies in the conversation. The
        model is told this happens (:data:`TRIMMED_READS_NOTE`, #1098), so it
        writes down a value before reading again; its replies are never cut. A page read is long and,
        once the page has moved on, describes a page that is no longer
        there. The conversation itself, and what is saved (#1077), keep every
        read in full; only this copy is trimmed.

        A read of the page's code (#1106) comes in parts, so the latest
        code read is the latest RUN of them: every code read from the last
        one that started at ``offset`` 0. The model paging through a long
        page keeps each part it has read; a fresh read from the start
        supersedes the earlier run."""
        messages = self.wire()
        latest: Dict[str, int] = {}
        code_run_start: Optional[int] = None
        for i, m in enumerate(messages):
            if m.get("role") == "tool" and m.get("name") in PAGE_READ_TOOLS \
                    and not m.get("is_error"):
                latest[m["name"]] = i
                if m["name"] == BANK_CODE_TOOL and _code_offset(m.get("content")) == 0:
                    code_run_start = i

        def kept(name: str, i: int) -> bool:
            if name == BANK_CODE_TOOL:
                start = code_run_start if code_run_start is not None \
                    else latest.get(name)
                return start is not None and i >= start
            return latest.get(name) == i

        step = 0
        for i, m in enumerate(messages):
            if m.get("role") == "assistant":
                step += 1
            elif (m.get("role") == "tool" and m.get("name") in PAGE_READ_TOOLS
                  and not m.get("is_error") and not kept(m["name"], i)):
                m["content"] = superseded_line(m["name"], m.get("content"), step)
        return messages

    def student_messages(self) -> List[str]:
        """What the student wrote here, in order: each message they sent,
        and (#1193 Wave 8) their answers to ``ask_user`` questions, the
        options they picked as well as what they typed (owner, PR #1201), so
        a reflection given in an answer passes decision 14's own-words check
        (:func:`app.assistant.questions.answer_words`)."""
        with self._lock:
            out: List[str] = []
            for m in self._messages:
                if m["role"] == "user":
                    out.append(m["text"])
                elif (m["role"] == "tool" and m.get("name") == ASK_USER_TOOL
                      and not m.get("is_error")):
                    out.extend(answer_words(m.get("content")))
            return out

    def touched_bank_page(self) -> bool:
        """Whether the assistant has called a tool that reads or controls the
        question bank page (``read_bank_page``, ``read_bank_page_code``
        since #1106, or any ``bank_*`` tool, the
        page map ``bank_snapshot`` included) since the student's last
        message (#1089, owner 2026-11-21: a memory saved then waits for the
        student's OK). Since the last MESSAGE rather than since the last
        turn: a Continue carries the same turn on, so a read before it still
        counts. Any call counts, answered or refused: what matters is that
        page text may have reached the model."""
        page_tools = set(BROWSER_TOOL_NAMES) | {BANK_READ_TOOL, BANK_CODE_TOOL,
                                                BANK_IMAGES_TOOL, BANK_IMAGE_COPY_TOOL}
        with self._lock:
            for m in reversed(self._messages):
                if m["role"] == "user":
                    return False
                if m["role"] == "assistant":
                    for call in m.get("tool_calls") or []:
                        if isinstance(call, dict) and call.get("name") in page_tools:
                            return True
                elif m["role"] == "tool" and m.get("name") in page_tools:
                    return True
        return False

    def transcript(self) -> List[Dict[str, str]]:
        """What the panel draws again after its page reloads: the student's
        messages and the assistant's text, in order, and a row for each
        action in the question bank pane, its read included (#1078, #1079:
        ``{"role": "action", "action": {verb, target, state, result}, "text"}``,
        from :func:`app.assistant.actions.finished_action`, so a reopened
        conversation draws its actions as the live turn did)."""
        with self._lock:
            out = []
            calls: Dict[str, Any] = {}
            # #1193 Wave 10: a turn that filed changes ends with a row the
            # page fills from ``getTurnChanges`` (what each changed, and Undo).
            turn = -1
            turn_changed = False

            def end_turn():
                if turn_changed:
                    out.append({"role": "changes", "turn": turn, "text": ""})

            for m in self._messages:
                if m["role"] == "assistant":
                    for call in m.get("tool_calls") or []:
                        if isinstance(call, dict):
                            calls[call.get("id")] = call.get("arguments")
                if m["role"] == "user":
                    end_turn()
                    turn += 1
                    turn_changed = False
                    out.append({"role": "student", "text": m["text"]})
                    continue
                if (m["role"] == "tool" and turn >= 0 and not m.get("is_error")
                        and _reply_proposal_id(m.get("content")) is not None):
                    turn_changed = True
                if m["role"] == "assistant" and m.get("text"):
                    out.append({"role": "assistant", "text": m["text"]})
                elif m["role"] == "tool" and m.get("name") in ACTION_TOOLS:
                    # #1079: an action in the question bank pane, drawn as
                    # its row (the same pieces the live turn drew).
                    row = finished_action(m.get("name"), calls.get(m.get("tool_call_id")),
                                          m.get("content"), m.get("is_error", False))
                    action = row["action"]
                    out.append({"role": "action", "action": action,
                                "text": " ".join(p for p in (
                                    action["verb"], action["target"], action["result"]) if p)})
                elif m["role"] == "tool" and m.get("name") == ASK_USER_TOOL:
                    # #1193 Wave 8: the student's answers, drawn as theirs.
                    row = _answers_row(m.get("content"), m.get("is_error", False))
                    if row:
                        out.append(row)
                elif m["role"] == "tool":
                    notice = bank_read_notice(m.get("name"), m.get("content"),
                                              m.get("is_error", False))
                    if notice:
                        out.append({"role": "tool", "text": notice})
            end_turn()
            return out

    def __len__(self) -> int:
        with self._lock:
            return len(self._messages)
