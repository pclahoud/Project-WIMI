"""Find related topics through the student's assistant (#1007 Wave 2).

#1007's decision R: the entry form's *Find related topics* asks the model the
student chose in Settings -> Assistant (the #984 Wave 6 provider) instead of
the local GLiNER2 model (#60). **Only the producer changes**
(``docs/planning/RELATIONS_ASSISTANT_AND_GRAPH_PLAN.md``, *swap the producer,
keep the pipeline*): the bridge's ``proposeRelationsForEntry`` starts a job,
``pollRelationProposals`` collects it, and ``_relations_finish`` validates and
writes on the Qt main thread exactly as before.

What lives here
---------------
* :func:`plain_text` -- the student's prose with the editor's markup removed,
  moved here from ``app.relation_extraction.runtime``, which #1007 Wave 3
  deleted with the rest of that package.
* :func:`build_prompt` -- the one request: the explanation, the exam's active
  subjects as ``id: name (axis)`` with their aliases, and the exam's active
  relation types.
* :data:`REPORT_TOOL` and :func:`parse_tool_calls` -- the single tool the
  model may call, and what its arguments become.
* :func:`validate_candidates` -- the code that enforces decision 2. The prompt
  *asks* for existing subjects only; this *refuses* anything else, so a model
  that ignores the prompt cannot write a relation the student could not have
  written by hand.
* :class:`AssistantRelationJobs` -- one daemon worker running one
  ``provider.stream()`` per job.

The threading contract
======================
===============  ==========================  ===================================
phase            thread                      may touch
===============  ==========================  ===================================
prepare          caller's (Qt main)          anything: the bridge reads the
                                             entry, the subjects and the types,
                                             builds the prompt and the provider
``start``        caller's (Qt main)          its arguments only
perform          worker                      the provider stream (network).
                                             **No Qt object, no database.**
``finish``       polling (Qt main)           the database
===============  ==========================  ===================================

``base_db.py`` records that nothing in this application writes from a second
thread, with the MCP proposal writer as the one guarded exception. This worker
is not a second exception: it is handed strings and a provider object, and
returns tool calls. This module imports neither Qt nor ``sqlite3`` nor
``database``; ``tests/app/test_assistant_relations.py`` reads its imports.

What is deliberately not here
-----------------------------
* **No threshold.** A language model gives no confidence that compares with
  GLiNER's, and #60 measured that GLiNER's did not separate accepted proposals
  from rejected ones. ``relation_confidence_threshold`` (m028) is not read on
  this path. Do not reintroduce one.
* **No name matching.** The model answers in subject ids from the list it was
  given; an id that is not an active subject of this exam is refused.
* **No new subjects** (decision 2). There is no field for one in the tool.
"""
from __future__ import annotations

import asyncio
import logging
import queue
import re
import threading
import time
import uuid
from concurrent.futures import Future
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import (
    Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple,
)

from .providers.base import CancelToken, Done, Failure, ToolCall

__all__ = [
    "AssistantRelationJobs", "Candidate", "REPORT_TOOL", "STATE_CANCELLED",
    "STATE_DONE", "STATE_FAILED", "STATE_RUNNING", "TOOL_NAME",
    "UNTYPED_LABEL", "build_prompt", "failure_payload", "parse_tool_calls",
    "plain_text", "validate_candidates",
]

logger = logging.getLogger(__name__)

# --------------------------------------------------------------------------
# The text the model is given
# --------------------------------------------------------------------------

#: Elements whose boundary is a line break in the plain text. Sentence
#: boundaries are what ``passage_bounds`` splits on, so losing these would
#: merge two paragraphs into one "passage" whenever the first does not end in
#: a full stop -- which student prose frequently does not.
_BLOCK_TAGS = frozenset({
    'address', 'article', 'aside', 'blockquote', 'br', 'dd', 'div', 'dl', 'dt',
    'figcaption', 'figure', 'footer', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6',
    'header', 'hr', 'li', 'main', 'nav', 'ol', 'p', 'pre', 'section', 'table',
    'tbody', 'td', 'tfoot', 'th', 'thead', 'tr', 'ul',
})

#: Elements whose text is not the student's prose.
_DROPPED_TAGS = frozenset({'script', 'style', 'head', 'title'})

_BLANK_RUN = re.compile(r'\n{3,}')
_SPACE_RUN = re.compile(r'[ \t ]+')


class _TextExtractor(HTMLParser):
    """Collects the text of an HTML fragment, keeping block boundaries."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._parts: List[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag in _DROPPED_TAGS:
            self._skip += 1
        elif tag in _BLOCK_TAGS:
            self._parts.append('\n')

    def handle_endtag(self, tag: str) -> None:
        if tag in _DROPPED_TAGS:
            self._skip = max(0, self._skip - 1)
        elif tag in _BLOCK_TAGS:
            self._parts.append('\n')

    def handle_startendtag(self, tag: str, attrs) -> None:
        if tag in _BLOCK_TAGS:
            self._parts.append('\n')

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self._parts.append(data)

    def text(self) -> str:
        return ''.join(self._parts)


def plain_text(value: Optional[str]) -> str:
    """The student's prose, with the editor's markup removed.

    **``question_entries.explanation`` holds HTML**, not plain text:
    ``question_entry.js`` saves ``explanationEditor.getContent().html``. So
    every caller that hands an explanation to the model must come through
    here, and the reason is not tidiness -- the model is asked for character
    spans, and a span taken from ``<p>Chronic hypertension causes...</p>``
    can include the markup. A mention of ``<p>Chronic hypertension`` matches
    no subject, and :func:`passage_bounds` would cut a passage containing
    tags, which then becomes the relation's ``reason``: the one field #14
    makes mandatory, shown to the student as their own words.

    Parsed rather than regex-stripped, because ``<p>a < b</p>`` defeats
    ``re.sub(r'<[^>]+>', '', ...)`` and HTML entities (``&amp;``,
    ``&nbsp;``) have to be resolved or the model sees them as words.

    Block elements become newlines so sentence boundaries survive, runs of
    blank lines collapse to one, and a non-breaking space becomes an ordinary
    one -- ``_SENTENCE_BREAK`` keys on ``\\s``, which ``\\u00a0`` does not
    satisfy in a ``str`` pattern by default.

    Plain text in, plain text out: a value with no markup is returned with
    only its whitespace normalised, so this is safe to apply unconditionally.
    """
    if not value:
        return ''
    parser = _TextExtractor()
    try:
        parser.feed(value)
        parser.close()
        text = parser.text()
    except Exception:  # noqa: BLE001 - malformed markup must not lose the text
        # HTMLParser is lenient, but a caller must still get the student's
        # words rather than an exception from inside a status read.
        logger.warning('relations: could not parse the explanation as HTML; '
                       'using it as plain text')
        text = value
    text = text.replace(' ', ' ')
    text = _SPACE_RUN.sub(' ', text)
    text = '\n'.join(line.strip() for line in text.split('\n'))
    return _BLANK_RUN.sub('\n\n', text).strip()


# --------------------------------------------------------------------------
# The request
# --------------------------------------------------------------------------

#: The one tool. The model reports by calling it; text it writes is ignored.
TOOL_NAME = "report_relations"

#: Longest reason carried from the worker to the main thread. The database's
#: own cap (``MAX_REASON_LENGTH``) is applied by ``_validated_reason``; this
#: only stops a runaway answer being carried across.
_REASON_CARRY_MAX = 4000

REPORT_TOOL: Dict[str, Any] = {
    "name": TOOL_NAME,
    "description": (
        "Report the relations between the listed subjects that the "
        "student's explanation states. Call it exactly once. Pass an empty "
        "list when the explanation states none."),
    "input_schema": {
        "type": "object",
        "properties": {
            "relations": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "from_subject_id": {
                            "type": "integer",
                            "description": "Id of the subject the relation starts at, from the list."},
                        "to_subject_id": {
                            "type": "integer",
                            "description": "Id of the subject it points to, from the list."},
                        "relation_type_id": {
                            "type": ["integer", "null"],
                            "description": "Id of a relation type from the list, or null."},
                        "reason": {
                            "type": "string",
                            "description": ("The explanation's own claim, in one sentence, "
                                            "in the student's terms.")},
                    },
                    "required": ["from_subject_id", "to_subject_id",
                                 "relation_type_id", "reason"],
                },
            },
        },
        "required": ["relations"],
    },
}

#: Shown on a card whose type is null.
UNTYPED_LABEL = "is related to"

SYSTEM_PROMPT = (
    "You help a student who is reviewing a question they got wrong. They "
    "wrote an explanation of why the correct answer is correct. Your only "
    "job is to report which relations between subjects in their exam that "
    "explanation states.\n\n"
    "Rules:\n"
    "- Link only subjects in the subject list, and name them by their id. "
    "Never invent an id, and say nothing about subjects that are not in the "
    "list, even when the explanation mentions them.\n"
    "- Propose only what the explanation actually states. Do not add "
    "relations you know to be true but the explanation does not say.\n"
    "- Use a relation type from the type list, by its id, when one fits; "
    "otherwise use null. A type reads \"<from subject> <type> <to subject>\". "
    "For a symmetric type the order does not matter.\n"
    "- The reason is the explanation's own claim, in one sentence, in the "
    "student's terms. Do not add facts the explanation does not state.\n"
    "- A subject is never related to itself.\n"
    "- Report by calling the report_relations tool exactly once. When the "
    "explanation states no relation between listed subjects, call it with "
    "an empty list. Do not write anything else."
)


def _subject_line(subject: Mapping[str, Any], axis_names: Mapping[int, str]) -> str:
    name = " ".join(str(subject.get("name") or "").split())
    axis = axis_names.get(subject.get("dimension_id")) if axis_names else None
    line = f"{int(subject['id'])}: {name}"
    if axis:
        line += f" ({axis})"
    aliases = [" ".join(str(a).split()) for a in (subject.get("aliases") or [])
               if str(a).strip()]
    if aliases:
        line += " -- also called " + "; ".join(aliases)
    return line


def _type_line(rtype: Mapping[str, Any]) -> str:
    label = " ".join(str(rtype.get("label") or "").split())
    if rtype.get("is_symmetric"):
        return f"{int(rtype['id'])}: {label} (symmetric)"
    reverse = " ".join(str(rtype.get("reverse_label") or "").split())
    line = f"{int(rtype['id'])}: {label}"
    if reverse:
        line += f" (read the other way: {reverse})"
    return line


def build_prompt(explanation: str, subjects: Sequence[Mapping[str, Any]],
                 relation_types: Sequence[Mapping[str, Any]], *,
                 axis_names: Optional[Mapping[int, str]] = None
                 ) -> Tuple[str, str]:
    """``(system, user_text)`` for one request.

    ``explanation`` is already plain text (:func:`plain_text`). ``subjects``
    are ``get_extraction_vocabulary`` rows (``id``, ``name``,
    ``dimension_id``, ``aliases``): the exam's ACTIVE subjects in every axis
    (decision 2). ``relation_types`` are the exam's active types.
    """
    axis_names = axis_names or {}
    subject_lines = "\n".join(_subject_line(s, axis_names) for s in subjects)
    type_lines = "\n".join(_type_line(t) for t in relation_types) or "(none)"
    user = (
        "Subjects in this exam (id: name (axis)):\n"
        f"{subject_lines}\n\n"
        "Relation types (id: label):\n"
        f"{type_lines}\n\n"
        "The student's explanation:\n"
        "<<<\n"
        f"{explanation}\n"
        ">>>"
    )
    return SYSTEM_PROMPT, user


# --------------------------------------------------------------------------
# The response
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class Candidate:
    """One relation the model reported, before anything has checked it."""
    from_subject_id: int
    to_subject_id: int
    relation_type_id: Optional[int]
    reason: str

    def key(self) -> Tuple[int, int, Optional[int]]:
        return (self.from_subject_id, self.to_subject_id, self.relation_type_id)


def _as_id(value: Any) -> Optional[int]:
    """An integer id, or ``None``. A bool is not an id, and neither is
    ``1.5``; a string of digits is accepted because some local servers
    stringify integers."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def parse_tool_calls(calls: Iterable[ToolCall]) -> Tuple[List[Candidate], int]:
    """``(candidates, malformed)`` from the model's tool calls.

    Only :data:`TOOL_NAME` calls are read; a call to any other name, an item
    that is not an object, or an item whose ids are not integers counts as
    malformed and is dropped here. Everything else is a candidate and still
    has to pass :func:`validate_candidates`.
    """
    candidates: List[Candidate] = []
    malformed = 0
    for call in calls:
        if getattr(call, "name", None) != TOOL_NAME:
            malformed += 1
            continue
        items = (getattr(call, "arguments", None) or {}).get("relations")
        if not isinstance(items, list):
            malformed += 1
            continue
        for item in items:
            if not isinstance(item, dict):
                malformed += 1
                continue
            head = _as_id(item.get("from_subject_id"))
            tail = _as_id(item.get("to_subject_id"))
            raw_type = item.get("relation_type_id")
            type_id = None if raw_type is None else _as_id(raw_type)
            reason = item.get("reason")
            if head is None or tail is None or (raw_type is not None and type_id is None):
                malformed += 1
                continue
            if not isinstance(reason, str):
                reason = ""
            candidates.append(Candidate(head, tail, type_id, reason[:_REASON_CARRY_MAX]))
    return candidates, malformed


#: Refusal reasons, in the order the checks run.
REFUSED_UNKNOWN_SUBJECT = "unknown_subject"
REFUSED_SELF_LOOP = "self_loop"
REFUSED_UNKNOWN_TYPE = "unknown_type"
REFUSED_BAD_REASON = "bad_reason"
REFUSED_DUPLICATE = "duplicate"
REFUSED_SUPPRESSED = "suppressed"


@dataclass
class Validation:
    """What :func:`validate_candidates` kept and refused."""
    kept: List[Candidate] = field(default_factory=list)
    suppressed: List[Candidate] = field(default_factory=list)
    refused: Dict[str, int] = field(default_factory=dict)

    def refuse(self, reason: str) -> None:
        self.refused[reason] = self.refused.get(reason, 0) + 1


def validate_candidates(
    candidates: Iterable[Candidate], *,
    subject_ids: Iterable[int],
    type_ids: Iterable[int],
    suppressed: Iterable[Tuple[int, int, Optional[int]]],
    canonical: Callable[[int, int, Optional[int]], Tuple[int, int]],
    clean_reason: Callable[[str], str],
) -> Validation:
    """Keep a candidate only if WIMI could write it (decision 2, by code).

    Checks, in order, each counted under its own reason when it fails:

    1. both ids are active subjects of this exam (``subject_ids``) -- a
       foreign id and an archived subject both fail here;
    2. the two ids differ;
    3. the type is ``None`` or one of this exam's active types;
    4. ``clean_reason`` accepts the reason (the database's own
       ``_validated_reason``: non-blank after strip, within the cap) and
       returns it stripped;
    5. after ``canonical`` (m026/m027's order for a symmetric type), the
       triple has not already been kept from this response;
    6. the triple is not in ``suppressed`` (m027 rejections for this entry,
       plus every pair that already carries a row). A suppressed candidate is
       also returned in ``suppressed`` so the bridge can name a pair waiting
       on another entry (#390).

    The kept candidates carry the canonical order and the cleaned reason.
    """
    subjects = set(int(i) for i in subject_ids)
    types = set(int(i) for i in type_ids)
    blocked = set(suppressed)
    seen = set()
    result = Validation()
    for c in candidates:
        if c.from_subject_id not in subjects or c.to_subject_id not in subjects:
            result.refuse(REFUSED_UNKNOWN_SUBJECT)
            continue
        if c.from_subject_id == c.to_subject_id:
            result.refuse(REFUSED_SELF_LOOP)
            continue
        if c.relation_type_id is not None and c.relation_type_id not in types:
            result.refuse(REFUSED_UNKNOWN_TYPE)
            continue
        try:
            reason = clean_reason(c.reason)
        except Exception:  # noqa: BLE001 - the database's refusal is a ValidationError
            result.refuse(REFUSED_BAD_REASON)
            continue
        head, tail = canonical(c.from_subject_id, c.to_subject_id, c.relation_type_id)
        kept = Candidate(head, tail, c.relation_type_id, reason)
        if kept.key() in seen:
            result.refuse(REFUSED_DUPLICATE)
            continue
        seen.add(kept.key())
        if kept.key() in blocked:
            result.refuse(REFUSED_SUPPRESSED)
            result.suppressed.append(kept)
            continue
        result.kept.append(kept)
    return result


# --------------------------------------------------------------------------
# Failures, as sentences for this button (#174)
# --------------------------------------------------------------------------

#: The provider layer's sentences end "send your message again", which is the
#: panel's control. These name the button that is actually on this page.
_SENTENCES = {
    "rate_limited": ("Your assistant's provider says this key has reached its "
                     "limit for now. Wait a minute, then press Find related "
                     "topics again."),
    # A reasoning model left to choose can think for minutes on this one
    # question (#1020, measured: 580 s), so pressing again is not the fix;
    # the Reasoning setting is.
    "timeout": ("WIMI's model took too long to answer, so WIMI stopped "
                "waiting. If it is a reasoning model, choose a lower Reasoning "
                "level in Settings, then WIMI, and press Find related "
                "topics again."),
    "server_error": ("WIMI's model provider had a problem on its side. "
                     "Press Find related topics again in a little while."),
    "network": ("The connection to your assistant failed part way. Press Find "
                "related topics again."),
    "malformed": ("Your assistant's answer could not be read, so nothing was "
                  "suggested. Press Find related topics again."),
    "internal": ("Something inside WIMI failed while asking your assistant, "
                 "so nothing was suggested. WIMI's log has the details."),
    # #1193 Waves 3 and 4 (owner, comment 16166): a plan's usage limit (the
    # Claude or the ChatGPT plan) is a sentence on the button's bar, like a
    # key's limit.
    "usage_limit": ("Your plan has reached its usage limit for now. "
                    "Press Find related topics again once it resets."),
}

#: Codes a second press can fix without the student changing anything.
#: ``internal`` is not one: the same failure is likely to repeat.
_RETRYABLE = frozenset({"rate_limited", "timeout", "server_error", "network",
                        "unreachable", "malformed", "usage_limit", "engine_failed"})


def failure_payload(failure: Failure, *, hosted: bool) -> Dict[str, Any]:
    """``{kind, message, retryable}`` for a failed pass."""
    code = failure.code or "malformed"
    message = _SENTENCES.get(code)
    if message is None and code == "unreachable" and hosted:
        message = ("WIMI could not reach your assistant's provider. Check this "
                   "computer's internet connection, then press Find related "
                   "topics again.")
    if message is None:
        # auth, forbidden, not_found, bad_request, a local server that is not
        # running: the provider layer's sentence names Settings, which is
        # where each of those is fixed.
        message = failure.message or _SENTENCES["malformed"]
    return {"kind": code, "message": message, "retryable": code in _RETRYABLE}


# --------------------------------------------------------------------------
# The job runner
# --------------------------------------------------------------------------

STATE_RUNNING = "running"
STATE_DONE = "done"
STATE_FAILED = "failed"
STATE_CANCELLED = "cancelled"

THREAD_NAME = "wimi-relations-assistant"

#: A pass longer than this is stopped and reported as a timeout. Under the
#: page's own poll ceiling (``relation_proposals.js``: MAX_POLLS x POLL_MS,
#: 160 s), so the page hears the bridge's answer rather than giving up first.
CEILING_S = 150.0


class _Cancelled(Exception):
    pass


@dataclass
class _Job:
    provider: Any
    system: str
    user_text: str
    context: dict
    finish: Callable[[List[ToolCall]], Any]
    hosted: bool
    cancel: CancelToken = field(default_factory=CancelToken)
    future: Future = field(default_factory=Future)
    loop: Optional[asyncio.AbstractEventLoop] = None
    task: Optional[asyncio.Task] = None
    collected: bool = False
    state: str = STATE_RUNNING
    result: Any = None
    error: Optional[dict] = None


class AssistantRelationJobs:
    """One daemon worker, one job at a time, and no Qt or database in it.

    A daemon thread, for ``RelationJobs``' measured reason: ``concurrent.
    futures`` joins its workers at interpreter exit, so a provider that never
    answers would hold the quit. Each job runs on its own asyncio loop, so a
    cancel can interrupt a read waiting for a chunk that has not come.
    """

    def __init__(self, *, ceiling_s: float = CEILING_S) -> None:
        self.ceiling_s = ceiling_s
        self._queue: "queue.Queue[Any]" = queue.Queue()
        self._jobs: Dict[str, _Job] = {}
        self._lock = threading.Lock()
        self._closed = False
        self._thread = threading.Thread(target=self._run, name=THREAD_NAME,
                                        daemon=True)
        self._thread.start()

    # -- the caller's thread -----------------------------------------------

    def start(self, provider, system: str, user_text: str, *,
              context: Optional[dict] = None,
              finish: Optional[Callable[[List[ToolCall]], Any]] = None,
              hosted: bool = False) -> str:
        """Queue one request and return its id at once."""
        if self._closed:
            raise RuntimeError("relation jobs are shut down")
        job_id = uuid.uuid4().hex
        job = _Job(provider=provider, system=system, user_text=user_text,
                   context=dict(context or {}),
                   finish=finish or (lambda calls: calls), hosted=hosted)
        with self._lock:
            self._jobs[job_id] = job
        self._queue.put(job)
        logger.info("relations: asked the assistant (job %s, %d characters)",
                    job_id, len(user_text))
        return job_id

    def poll(self, job_id: str) -> Dict[str, Any]:
        """Where the job has got to. ``finish`` runs HERE, on the polling
        thread, once; later polls give the same answer until :meth:`forget`."""
        with self._lock:
            job = self._jobs.get(job_id)
        if job is None:
            return {"state": STATE_FAILED, "context": {},
                    "error": {"kind": "unknown_job",
                              "message": "WIMI lost track of that search.",
                              "retryable": True}}
        if not job.collected:
            if not job.future.done():
                return {"state": STATE_RUNNING, "context": dict(job.context)}
            job.collected = True
            self._collect(job)
        return self._report(job)

    def _collect(self, job: _Job) -> None:
        if job.future.cancelled():
            job.state = STATE_CANCELLED
            return
        exc = job.future.exception()
        if isinstance(exc, _Cancelled):
            job.state = STATE_CANCELLED
            return
        if exc is not None:
            logger.error("relations: the assistant pass failed: %s",
                         type(exc).__name__)
            job.state = STATE_FAILED
            job.error = failure_payload(Failure("internal", ""), hosted=job.hosted)
            return
        outcome = job.future.result()
        if isinstance(outcome, Failure):
            job.state = STATE_FAILED
            job.error = failure_payload(outcome, hosted=job.hosted)
            return
        try:
            job.result = job.finish(outcome)
        except Exception as e:  # noqa: BLE001 - never escapes into a slot
            logger.error("relations: writing the proposals failed: %s", e)
            job.state = STATE_FAILED
            job.error = failure_payload(Failure("internal", ""), hosted=job.hosted)
            return
        job.state = STATE_DONE

    @staticmethod
    def _report(job: _Job) -> Dict[str, Any]:
        report: Dict[str, Any] = {"state": job.state, "context": dict(job.context)}
        if job.state == STATE_DONE:
            report["result"] = job.result
        elif job.state == STATE_FAILED:
            report["error"] = dict(job.error or {})
        return report

    def cancel(self, job_id: str) -> bool:
        """Stop a queued or running job. ``False`` when there was nothing to
        stop (unknown, or already finished)."""
        with self._lock:
            job = self._jobs.get(job_id)
        if job is None or job.future.done():
            return False
        job.cancel.set()
        if job.future.cancel():  # still queued
            return True
        loop, task = job.loop, job.task
        if loop is not None and task is not None:
            try:
                loop.call_soon_threadsafe(task.cancel)
            except RuntimeError:
                pass  # the loop closed between the two reads
        return True

    def forget(self, job_id: str) -> None:
        """Drop a collected job. An uncollected one is left alone, so a
        result still on its way cannot be lost."""
        with self._lock:
            job = self._jobs.get(job_id)
            if job is not None and job.collected:
                del self._jobs[job_id]

    def shutdown(self) -> None:
        """Stop accepting work and cancel everything. Never waits."""
        self._closed = True
        with self._lock:
            ids = list(self._jobs)
        for job_id in ids:
            self.cancel(job_id)
        self._queue.put(None)

    # -- the worker ----------------------------------------------------------

    def _run(self) -> None:
        while True:
            job = self._queue.get()
            if job is None:
                return
            if not job.future.set_running_or_notify_cancel():
                continue  # cancelled while queued
            try:
                outcome = self._perform(job)
            except BaseException as exc:  # noqa: BLE001 - handed to the future
                job.future.set_exception(exc)
            else:
                job.future.set_result(outcome)

    def _perform(self, job: _Job):
        """The provider stream and nothing else. Reads the job's strings,
        provider and cancel token; never ``context`` or ``finish``."""
        loop = asyncio.new_event_loop()
        try:
            job.loop = loop
            task = loop.create_task(self._collect_calls(job))
            job.task = task
            if job.cancel.is_set():
                task.cancel()
            try:
                return loop.run_until_complete(task)
            except asyncio.CancelledError:
                raise _Cancelled() from None
        finally:
            job.task = None
            job.loop = None
            loop.close()

    async def _collect_calls(self, job: _Job):
        async def drain():
            calls: List[ToolCall] = []
            async for event in job.provider.stream(
                    [{"role": "user", "text": job.user_text}], [REPORT_TOOL],
                    job.cancel, system=job.system):
                if isinstance(event, ToolCall):
                    calls.append(event)
                elif isinstance(event, Failure):
                    return event
                elif isinstance(event, Done):
                    break
                # TextDelta: ignored. The answer is the tool call.
            return calls

        started = time.monotonic()
        try:
            outcome = await asyncio.wait_for(drain(), timeout=self.ceiling_s)
        except asyncio.TimeoutError:
            logger.warning("relations: the assistant gave no answer in %.0f s",
                           time.monotonic() - started)
            return Failure("timeout", "")
        if job.cancel.is_set():
            raise _Cancelled()
        return outcome
