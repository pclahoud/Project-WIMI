"""Questions the assistant asks the student as choices (#1193 Wave 8,
``ask_user``; owner's Q11 on #1193, comment 15857).

The panel's model calls ``ask_user`` (``mcp_tools.ask_user``) with one to
:data:`MAX_QUESTIONS` questions, each a single choice, a multiple choice or
free text; a choice question always offers *Other*, a line the student types.
The tool waits for the answers with **no time limit**, the rule
``ProposalWaits`` follows for a removal (#1117 decision 6): Stop, New,
reopening a conversation, a profile switch and closing the window end the
wait, and the tool then replies that the student did not answer.

:class:`QuestionWaits` is the handshake. The tool's worker thread calls
:meth:`QuestionWaits.request` and blocks; the panel's page draws the
questions as a carousel and sends every answer at once through
``AssistantPanelBridge.answerQuestions``, a slot only the panel's page can
reach and only on a press the page saw as the student's (``event.isTrusted``,
the ``answerBrowserConfirmation`` rule). The answers are checked here against
the questions the tool was given, never against anything the page sends
about them.

**What counts as the student's own words** (decision 14 on #984): every
answer the student gave, the options they picked as well as what they typed
(a free-text answer or an *Other* line), joins ``Conversation.student_messages``
(:func:`answer_words`), so a reflection given in an answer can go into an
entry. The owner chose this on PR #1201 (2026-12-11): a picked option counts
as the student's words, not only typed text.

This module imports neither Qt nor ``database``: the jobs thread's
conversation reads :func:`answer_words`, and the panel's Qt half owns the
:class:`QuestionWaits`.
"""
from __future__ import annotations

import json
import secrets
import threading
from typing import Any, Callable, Dict, List, Optional, Tuple

__all__ = [
    "ASK_USER_TOOL", "KINDS", "MAX_ANSWER_CHARS", "MAX_OPTION_CHARS", "MAX_OPTIONS",
    "MAX_QUESTION_CHARS", "MAX_QUESTIONS", "MIN_OPTIONS", "NOT_ANSWERED",
    "QuestionWaits", "answer_lines", "check_answers", "normalise_questions",
    "answer_words",
]

#: The tool's name, kept here so the conversation can find its replies.
ASK_USER_TOOL = "ask_user"

#: The three kinds of question.
KINDS = ("single", "multiple", "text")

MAX_QUESTIONS = 6
MIN_OPTIONS = 2
MAX_OPTIONS = 8
MAX_QUESTION_CHARS = 500
MAX_OPTION_CHARS = 200
#: The longest answer the student may type into one box.
MAX_ANSWER_CHARS = 4000

#: What the tool says when the wait ended unanswered, by reason.
NOT_ANSWERED = {
    "stopped": ("The student did not answer: they pressed Stop, started a new "
                "conversation or opened another one before answering. Do not "
                "ask again in this turn."),
    "declined": ("The student chose not to answer these questions. Carry on "
                 "without the answers, or ask in your reply if you cannot."),
    "profile_changed": ("The student did not answer: the profile open in WIMI "
                        "changed, so the questions were closed."),
    "closing": "The student did not answer: WIMI is closing.",
    "not_open": ("The student did not answer: this conversation is no longer "
                 "the one open in the panel."),
}


def _text(value: Any, what: str, most: int) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{what} must be text.")
    clean = " ".join(value.split())
    if not clean:
        raise ValueError(f"{what} is empty.")
    if len(clean) > most:
        raise ValueError(f"{what} is longer than {most} characters; shorten it.")
    return clean


def normalise_questions(questions: Any) -> List[Dict[str, Any]]:
    """The tool's ``questions`` checked and cleaned, or ``ValueError`` with
    a sentence the model can act on. Each comes back as ``{"question",
    "kind", "options"}``, ``options`` empty for a text question."""
    if not isinstance(questions, list) or not questions:
        raise ValueError("Give questions as a list of 1 to "
                         f"{MAX_QUESTIONS} questions.")
    if len(questions) > MAX_QUESTIONS:
        raise ValueError(f"Ask at most {MAX_QUESTIONS} questions at once; "
                         f"you gave {len(questions)}.")
    out: List[Dict[str, Any]] = []
    for n, raw in enumerate(questions, start=1):
        if not isinstance(raw, dict):
            raise ValueError(f"Question {n} must be an object with question, "
                             "kind and options.")
        prompt = _text(raw.get("question"), f"Question {n}'s text", MAX_QUESTION_CHARS)
        kind = str(raw.get("kind") or "").strip().lower()
        if kind not in KINDS:
            raise ValueError(f"Question {n}'s kind must be single, multiple or "
                             f"text, not {raw.get('kind')!r}.")
        options = raw.get("options") or []
        if kind == "text":
            if options:
                raise ValueError(f"Question {n} is a text question, so give it "
                                 "no options.")
            cleaned: List[str] = []
        else:
            if not isinstance(options, list) or not (MIN_OPTIONS <= len(options) <= MAX_OPTIONS):
                raise ValueError(f"Question {n} needs {MIN_OPTIONS} to {MAX_OPTIONS} "
                                 "options. WIMI adds Other itself, so do not "
                                 "add one.")
            cleaned = [_text(o, f"Question {n}'s option {i}", MAX_OPTION_CHARS)
                       for i, o in enumerate(options, start=1)]
            folded = [o.casefold() for o in cleaned]
            if len(set(folded)) != len(folded):
                raise ValueError(f"Question {n} has the same option twice.")
            if "other" in folded:
                raise ValueError(f"Question {n} has an option called Other. WIMI "
                                 "adds Other itself; leave it out.")
        out.append({"question": prompt, "kind": kind, "options": cleaned})
    return out


def _typed(value: Any, where: str) -> Optional[str]:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{where} must be text.")
    clean = value.replace("\r\n", "\n").replace("\r", "\n").strip()
    if len(clean) > MAX_ANSWER_CHARS:
        raise ValueError(f"{where} is longer than {MAX_ANSWER_CHARS} characters.")
    return clean or None


def check_answers(questions: List[Dict[str, Any]], answers: Any) -> List[Dict[str, Any]]:
    """The page's answers checked against ``questions`` (what the tool was
    given), or ``ValueError`` with a sentence for the student. The page
    sends one answer per question, in order: ``{"choices": [index, ...],
    "other": text}`` for a choice question, ``{"text": text}`` for a text
    one. Every question must be answered. Returns what the tool replies:
    ``{"question", "kind", "chosen", "other"}`` or ``{"question", "kind",
    "text"}``, with the chosen options' own words."""
    if not isinstance(answers, list) or len(answers) != len(questions):
        raise ValueError("Answer every question, then send them together.")
    out: List[Dict[str, Any]] = []
    for n, (question, raw) in enumerate(zip(questions, answers), start=1):
        if not isinstance(raw, dict):
            raise ValueError(f"Question {n} has no answer.")
        kind = question["kind"]
        if kind == "text":
            text = _typed(raw.get("text"), f"The answer to question {n}")
            if not text:
                raise ValueError(f"Question {n} has no answer yet.")
            out.append({"question": question["question"], "kind": kind, "text": text})
            continue
        picks = raw.get("choices") or []
        if not isinstance(picks, list) or any(
                isinstance(i, bool) or not isinstance(i, int)
                or not 0 <= i < len(question["options"]) for i in picks):
            raise ValueError(f"Question {n} has a choice that is not one of its options.")
        picks = sorted(set(picks))
        other = _typed(raw.get("other"), f"Question {n}'s Other")
        if not picks and not other:
            raise ValueError(f"Question {n} has no answer yet.")
        if kind == "single" and len(picks) + (1 if other else 0) > 1:
            raise ValueError(f"Question {n} takes one answer.")
        out.append({"question": question["question"], "kind": kind,
                    "chosen": [question["options"][i] for i in picks],
                    "other": other})
    return out


def answer_lines(answers: List[Dict[str, Any]]) -> List[Dict[str, str]]:
    """``{"question", "answer"}`` per answer, as the panel draws them."""
    lines = []
    for a in answers or []:
        if not isinstance(a, dict):
            continue
        if a.get("kind") == "text":
            said = str(a.get("text") or "")
        else:
            parts = [str(c) for c in (a.get("chosen") or [])]
            if a.get("other"):
                parts.append("Other: " + str(a["other"]))
            said = ", ".join(parts)
        lines.append({"question": str(a.get("question") or ""), "answer": said})
    return lines


def answer_words(content: Any) -> List[str]:
    """The student's answers in one ``ask_user`` reply (``content`` is the
    tool's JSON text), as their own words: each option they picked, each
    *Other* line and each free-text answer, in order (owner, PR #1201: a
    picked option counts, not only typed text). ``[]`` for anything that is
    not an answered reply."""
    try:
        reply = json.loads(content) if isinstance(content, str) else content
    except (TypeError, ValueError):
        return []
    if not isinstance(reply, dict) or reply.get("answered") is not True:
        return []
    out = []
    for a in reply.get("answers") or []:
        if not isinstance(a, dict):
            continue
        for value in [*(a.get("chosen") or []), a.get("other"), a.get("text")]:
            if isinstance(value, str) and value.strip():
                out.append(value)
    return out


class _Ask:
    __slots__ = ("id", "questions", "event", "result")

    def __init__(self, questions: List[Dict[str, Any]]):
        self.id = secrets.token_hex(12)
        self.questions = questions
        self.event = threading.Event()
        self.result: Optional[Dict[str, Any]] = None


class QuestionWaits:
    """Every ``ask_user`` call waiting for the student's answers.

    Thread-safe: :meth:`request` blocks on the tool's worker thread;
    :meth:`answer`, :meth:`decline`, :meth:`stop` and :meth:`begin_turn` are
    called on the GUI thread by the panel's own object. ``notify`` (set by
    the panel) gets ``{"kind": "ask_user", ...}`` when questions are asked
    and ``{"kind": "ask_user_closed", ...}`` when they close, from any
    thread; the panel queues them to the GUI thread.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._pending: Dict[str, _Ask] = {}
        self._stopped = False
        self.notify: Optional[Callable[[Dict[str, Any]], None]] = None

    # -- the panel's side (GUI thread) ----------------------------------------

    def begin_turn(self) -> None:
        """The student sent a message or pressed Continue: asking is allowed
        again after a Stop."""
        with self._lock:
            self._stopped = False

    def stop(self, reason: str = "stopped") -> int:
        """Stop, New, a reopen, a profile switch or the window closing: every
        waiting call ends unanswered, and none is asked again until the
        next turn begins. Returns how many it ended."""
        with self._lock:
            self._stopped = True
            items = list(self._pending.values())
        return sum(1 for item in items
                   if self._finish(item, self._unanswered(reason)))

    def answer(self, ask_id: str, answers: Any) -> Tuple[bool, Optional[str]]:
        """The student's answers, all at once. ``(True, None)`` when they
        decided a call that was still waiting; ``(False, sentence)`` when
        they did not check, or nothing is waiting under ``ask_id``."""
        with self._lock:
            item = self._pending.get(str(ask_id))
        if item is None:
            return False, "These questions are no longer waiting: Stop ended them."
        try:
            checked = check_answers(item.questions, answers)
        except ValueError as exc:
            return False, str(exc)
        done = self._finish(item, {"answered": True, "answers": checked,
                                   "note": ("These are the student's answers, in "
                                            "their own words.")})
        return (True, None) if done else (
            False, "These questions are no longer waiting: Stop ended them.")

    def decline(self, ask_id: str) -> bool:
        """The student's *Don't answer*."""
        with self._lock:
            item = self._pending.get(str(ask_id))
        return item is not None and self._finish(item, self._unanswered("declined"))

    def pending(self) -> List[Dict[str, Any]]:
        """The questions still waiting, for a panel page that reloads."""
        with self._lock:
            return [{"id": a.id, "questions": a.questions} for a in self._pending.values()]

    # -- the tool's side (worker thread) --------------------------------------

    def request(self, questions: List[Dict[str, Any]]) -> Dict[str, Any]:
        """Ask and wait, with no time limit. ``questions`` are already
        checked (:func:`normalise_questions`). Returns the tool's reply:
        ``{"answered": True, "answers": [...]}``, or ``{"answered": False,
        "reason", "message"}``; or, when nothing could be asked, a refusal
        ``{"error", "code"}``."""
        notify = self.notify
        with self._lock:
            if self._stopped:
                return self._unanswered("stopped")
            if notify is None:
                return {"error": "WIMI's panel is not there to ask in.", "code": "no_panel"}
            if self._pending:
                return {"error": ("Questions are already waiting for the student. Wait "
                                  "for those answers before asking more."),
                        "code": "already_asking"}
            item = _Ask(questions)
            self._pending[item.id] = item
        try:
            notify({"kind": "ask_user", "id": item.id, "questions": questions})
        except Exception:  # noqa: BLE001 - no panel to ask is a refusal
            self._finish(item, {"error": "WIMI's panel is not there to ask in.",
                                "code": "no_panel"})
        item.event.wait()
        return dict(item.result or self._unanswered("stopped"))

    @staticmethod
    def _unanswered(reason: str) -> Dict[str, Any]:
        return {"answered": False, "reason": reason,
                "message": NOT_ANSWERED.get(reason, NOT_ANSWERED["stopped"])}

    def _finish(self, item: _Ask, result: Dict[str, Any]) -> bool:
        with self._lock:
            if item.result is not None:
                return False
            item.result = result
            self._pending.pop(item.id, None)
        item.event.set()
        notify = self.notify
        if notify is not None:
            event: Dict[str, Any] = {"kind": "ask_user_closed", "id": item.id}
            if result.get("answered"):
                event.update(outcome="answered", answers=answer_lines(result["answers"]))
            else:
                event["outcome"] = result.get("reason") or result.get("code") or "stopped"
            try:
                notify(event)
            except Exception:  # noqa: BLE001
                pass
        return True
