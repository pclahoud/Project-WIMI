"""The assistant's operation registry (#984 Wave 1).

Every change an AI assistant asks for is a proposal (owner's decision 3 on
#984), and every proposal names an OPERATION registered here. An operation
says, for one kind of change:

``validate(db, payload) -> payload``
    The domain's own public validation, returning the normalised payload.
    Raises ``ValidationError`` with a sentence. Called when the proposal is
    filed and again when it is accepted, with the payload the student
    accepted (the card's fields are editable).
``describe(db, payload) -> {"sentence", "fields"}``
    What the review card shows: one sentence, and the fields, each
    ``{"key", "label", "value", "kind", "editable"}``. ``kind`` is
    ``text``, ``number`` or ``rich`` (rendered through ``rich_html.js``).
``fingerprint(db, payload) -> str``
    A digest of exactly the state the operation reads or changes, taken
    when it is filed and compared again when it is accepted. A difference
    means the student (or anything else) changed that state in between, and
    the proposal turns ``stale`` rather than overwriting it.
``capture(db, payload) -> json``
    What accepting is about to change, kept as ``before_json``.
``apply(db, payload, dependency_result) -> json``
    **An existing public mixin method, and nothing else** (#15, #67: never
    a second write path). ``dependency_result`` is the ``result_json`` of
    the proposal this one depends on (decision 17), or ``None``.
``applied_state(db, payload, result) -> str``
    A digest of what accepting produced, taken right after apply and stored
    as ``applied_fingerprint``. Undo compares it with the state at undo
    time and leaves alone anything edited since (owner's answer 7).
``inverse(db, before, result)``
    Undo, again through an existing public method.
``marks(db, payload, result) -> [(target_kind, target_id, field)]``
    What applying touched, for the "Entered by the AI assistant" bubble
    (#1117 decisions 2 and 3). ``field`` names one field (on an entry, each
    field the assistant filled), or is ``None`` for the whole object.
    Written to ``assistant_marks`` in the same transaction as the apply.
    Required, like ``inverse``: an operation that cannot say what it touched
    would change something with no bubble over it.

And one attribute:

``asks_first``
    ``True`` for an operation whose apply deletes, archives, cancels or
    unlinks something (#1117 decision 6: a removal asks first), or a
    callable ``(db, payload) -> bool`` when that depends on the payload.
    Such a proposal is never applied directly (:meth:`ProposalsMixin.apply_direct`
    refuses it); it waits for the student's Accept.
``asks_why``
    Why it asks first (#1240), one of :data:`ASK_HEADINGS`' kinds or a
    callable ``(db, payload) -> kind``. It names the heading and the intro
    of the dialog WIMI opens over the page. ``None`` means a removal, which
    is what every WIMI operation that asks first is; a remote operation that
    may ask first has to say why, because since #1203 some of them remove
    nothing (more than 50 cards, a shared preset, card text WIMI could not
    check, a change WIMI cannot undo).

And one optional field, for a change made OUTSIDE WIMI (#1203 Wave 1):

``remote``
    A :class:`RemoteSpec`: the operation changes the student's Anki
    collection through AnkiConnect, so it cannot run inside a SQLite
    transaction on the GUI thread. Its ``validate``, ``describe`` and
    ``marks`` stay ``db`` callables, but pure: they read only the payload,
    whose ``observed`` key holds what the tool read from Anki before filing.
    The fingerprint is ``RemoteSpec.digest(observed)``, taken by
    :meth:`ProposalsMixin.prepare_proposal`, so filing still needs no Anki
    call. ``capture``, ``apply``, ``applied_state`` and ``inverse`` are not
    used and may be left out; the real work is the spec's, run on the
    ``wimi-anki`` worker by the bridge's ``assistant_apply`` /
    ``assistant_undo`` / ``assistant_reconcile`` jobs.
    :meth:`ProposalsMixin.apply_proposals` and
    :meth:`ProposalsMixin.apply_direct` refuse such an operation.

This is a plain module rather than a mixin, so mixins still never import
each other: ``ProposalsMixin`` looks operations up here by name.

The student-facing operations live in one module per wave
(:mod:`database.proposal_ops_plans` for Wave 3's calendar, goals,
sessions, exams, banks, preferences and error types;
:mod:`database.proposal_ops_content` for Wave 4's entries, notes,
subjects, imports and weights), each exposing
``register_all()``. :func:`register_builtin_ops` is the ONE place they are
registered, called where the GUI process and the MCP server start. The test
operations in :mod:`database.proposal_test_ops` are registered only by
tests and by a ``--test-mode`` process. The allowlist test keeps out
anything touching the two parked decisions, #831 and #146
(tests/database/test_proposals.py names the words it bans).
"""
from __future__ import annotations

import contextvars
import hashlib
import json
from dataclasses import dataclass
from typing import Any, Callable, Dict, Optional, Tuple, Union

__all__ = [
    "ASK_HEADINGS", "ASK_IRREVERSIBLE", "ASK_LARGE", "ASK_REMOVAL", "ASK_SHARED_PRESET",
    "ASK_UNCHECKED_TEXT", "IRREVERSIBLE_TEXT", "ask_heading", "Op", "RemoteSpec", "UnknownOperation", "WIMI_ANKI_TAGS",
    "digest", "get", "is_anki_op", "is_remote", "names", "op_asks_first", "op_asks_why", "register",
    "register_builtin_ops", "remote_digest", "unregister",
]


class UnknownOperation(LookupError):
    """No operation is registered under that name."""


#: What the card of a change WIMI cannot undo says above Accept (#1203,
#: owner's Q1: "Allow, ask first").
IRREVERSIBLE_TEXT = "This cannot be undone from WIMI."

#: Why a change asks first (#1240): the kinds an ``Op.asks_why`` may name.
ASK_REMOVAL = "removal"
ASK_IRREVERSIBLE = "irreversible"
ASK_LARGE = "large"
ASK_SHARED_PRESET = "shared_preset"
ASK_UNCHECKED_TEXT = "unchecked_text"

_WAITS = " The assistant waits for your answer."

#: The heading and intro of the dialog WIMI opens over the page for a change
#: that asks first, by kind (#1240). The dialog reads them off the card, so
#: this is the one place the words live.
ASK_HEADINGS: Dict[str, Dict[str, str]] = {
    ASK_REMOVAL: {
        "title": "The assistant asks to remove this",
        "intro": "Nothing is removed unless you accept it." + _WAITS,
    },
    ASK_IRREVERSIBLE: {
        "title": "The assistant asks to make a change WIMI cannot undo",
        "intro": "Nothing changes unless you accept it, and once it is made it "
                 "cannot be undone from WIMI." + _WAITS,
    },
    ASK_LARGE: {
        "title": "The assistant asks to make a large change",
        "intro": "It changes many notes or cards at once, so WIMI asks you first. "
                 "Nothing changes unless you accept it." + _WAITS,
    },
    ASK_SHARED_PRESET: {
        "title": "The assistant asks to change options other decks share",
        "intro": "Other decks use these deck options too, so the change reaches "
                 "them as well. Nothing changes unless you accept it." + _WAITS,
    },
    ASK_UNCHECKED_TEXT: {
        "title": "The assistant asks to add card text WIMI could not check",
        "intro": "The text comes from an app whose conversation WIMI cannot see, "
                 "so it waits for you to read it. Nothing reaches Anki unless you "
                 "accept it." + _WAITS,
    },
}


def ask_heading(kind: str) -> Dict[str, str]:
    """The dialog's ``{kind, title, intro}`` for a change asking first for
    ``kind``; an unknown kind reads as a removal."""
    if kind not in ASK_HEADINGS:
        kind = ASK_REMOVAL
    return {"kind": kind, **ASK_HEADINGS[kind]}


#: The tags WIMI writes on the student's Anki notes (#1203 Q7, R2-Q2). They
#: are left out of every remote digest, so one change's tag bookkeeping (or
#: its Undo) never turns another change on the same note stale.
WIMI_ANKI_TAGS = ("WIMI::assistant", "WIMI::copied-from-bank")


def _without_wimi_tags(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _without_wimi_tags(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_without_wimi_tags(v) for v in value
                if not (isinstance(v, str) and v in WIMI_ANKI_TAGS)]
    if isinstance(value, str):
        # Anki's notesInfo answers tags as a list; a space-separated string
        # (``updateNoteTags``' form) is cleaned the same way.
        parts = value.split(" ")
        if len(parts) > 1 and any(p in WIMI_ANKI_TAGS for p in parts):
            return " ".join(p for p in parts if p not in WIMI_ANKI_TAGS)
    return value


def remote_digest(state: Any) -> str:
    """The digest of a state read from Anki, with WIMI's own tags left out
    wherever they appear (#1203 Design 4)."""
    return digest("anki", _without_wimi_tags(state))


@dataclass(frozen=True)
class RemoteSpec:
    """How a change to the student's Anki is made (#1203 Design 2). Every
    callable takes an ``AnkiConnectClient`` and runs on the ``wimi-anki``
    worker; none may touch the database.

    ``read(client, payload) -> state``
        Exactly what the change reads or changes, read now. The tool puts
        it in the payload as ``observed`` when it files; the apply job reads
        it again and compares digests, so a change made against something
        changed since in Anki turns ``stale`` and writes nothing.
    ``apply(client, payload, state) -> result``
        The AnkiConnect writes. A bulk change sends them in chunks
        (``AnkiConnectClient.multi_items_chunked``) and, because ``multi`` is
        not atomic, may answer ``{"partial": True, "failed": [...]}``.
    ``read_back(client, payload, result) -> state``
        The touched things, read again after the write. Its digest is the
        ``applied_fingerprint`` Undo compares.
    ``inverse(client, before, result)``
        Undo's writes. ``None`` only for an operation that asks first every
        time (``Op.asks_first is True``): the owner allowed changes WIMI
        cannot undo, asking first (Q1), and their card says
        :data:`IRREVERSIBLE_TEXT`.
    ``reconcile(client, payload) -> result or None``
        After WIMI closed mid-change: did it happen? The result if it did,
        ``None`` if it did not. Absent: such a change is recorded ``failed``
        with a sentence telling the student to check it in Anki.
    ``touched_cards(payload, result) -> [card id]``
        Optional: cards whose cached copy in WIMI's Anki panel is now out of
        date; the bridge forgets the matches holding them, so the next open
        refetches.
    ``digest(state) -> str``
        :func:`remote_digest` unless an operation needs its own.
    """
    read: Callable[[Any, dict], Any]
    apply: Callable[[Any, dict, Any], Any]
    read_back: Callable[[Any, dict, Any], Any]
    inverse: Optional[Callable[[Any, Any, Any], Any]] = None
    reconcile: Optional[Callable[[Any, dict], Any]] = None
    touched_cards: Optional[Callable[[dict, Any], list]] = None
    digest: Callable[[Any], str] = remote_digest


@dataclass(frozen=True)
class Op:
    name: str
    #: What kind of thing the operation acts on, for the card and for
    #: ``assistant_proposals.target_kind``.
    target_kind: str
    #: A short label for the card's heading, in the student's words.
    title: str
    validate: Callable[[Any, dict], dict]
    describe: Callable[[Any, dict], dict]
    fingerprint: Optional[Callable[[Any, dict], str]] = None
    # The four below are required of every WIMI operation (:func:`register`)
    # and unused by a remote one, which may leave them out.
    capture: Optional[Callable[[Any, dict], Any]] = None
    apply: Optional[Callable[[Any, dict, Optional[dict]], Any]] = None
    applied_state: Optional[Callable[[Any, dict, Any], str]] = None
    inverse: Optional[Callable[[Any, Any, Any], Any]] = None
    #: The payload key naming an existing row, if the operation has one.
    target_key: Optional[str] = None
    #: True for the operations that exist only so tests can exercise the
    #: store. Never registered in a release process.
    test_only: bool = False
    #: Where the student accepts this operation, when it is not the review
    #: list. ``'calendar'``: decision 10 on #984 -- anything the AI creates
    #: or changes in the calendar is accepted in WIMI's Calendar, so the
    #: review list links there and does not accept it itself.
    review_surface: Optional[str] = None
    #: Optional ``ready(db, payload)``, run when the student accepts and
    #: before anything is written: raises ``ValidationError`` saying what
    #: the student still has to do on the card (#984 Wave 4: answer the
    #: first-axis question on an import). Unlike a failure inside
    #: ``apply``, a refusal here leaves the proposal pending.
    ready: Optional[Callable[[Any, dict], None]] = None
    #: ``marks(db, payload, result)``: see the module. Required by
    #: :func:`register`; a default only because dataclass fields with
    #: defaults must follow those without.
    marks: Optional[Callable[[Any, dict, Any], list]] = None
    #: A removal asks first (#1117 decision 6): ``True``, ``False``, or a
    #: callable ``(db, payload) -> bool``. See the module.
    asks_first: Union[bool, Callable[[Any, dict], bool]] = False
    #: Why it asks first (#1240): a kind of :data:`ASK_HEADINGS`, a callable
    #: ``(db, payload) -> kind``, or ``None`` for a removal. See the module.
    asks_why: Union[None, str, Callable[[Any, dict], str]] = None
    #: A change made in Anki, not in WIMI (#1203 Wave 1). See the module.
    remote: Optional[RemoteSpec] = None


_REQUIRED = ("validate", "describe", "fingerprint", "capture", "apply",
             "applied_state", "inverse", "marks")

#: What a remote operation still needs as ``db`` callables: the card and the
#: marks. Its fingerprint is the spec's digest of ``observed``.
_REQUIRED_REMOTE = ("validate", "describe", "marks")

_REQUIRED_SPEC = ("read", "apply", "read_back")

_REGISTRY: Dict[str, Op] = {}


def register(op: Op) -> Op:
    """Add ``op``. Refuses one missing any callable -- above all an
    ``inverse``: an operation that cannot be undone may not be proposed,
    because decision 12 promises a way to undo what the AI added.

    The one exception is the owner's (#1203 Q1): a REMOTE operation may have
    no ``RemoteSpec.inverse``, and only when it asks first every time
    (``asks_first is True``, not a predicate that may say no). A WIMI
    operation never may."""
    if op.remote is not None:
        if not isinstance(op.remote, RemoteSpec):
            raise ValueError(f"Operation {op.name!r}: remote is a RemoteSpec.")
        for attr in _REQUIRED_REMOTE:
            if not callable(getattr(op, attr, None)):
                raise ValueError(
                    f"Operation {op.name!r} has no {attr}; a remote operation "
                    f"needs all of {', '.join(_REQUIRED_REMOTE)}.")
        for attr in _REQUIRED_SPEC:
            if not callable(getattr(op.remote, attr, None)):
                raise ValueError(
                    f"Operation {op.name!r}: its RemoteSpec has no {attr}.")
        if op.remote.inverse is None and op.asks_first is not True:
            raise ValueError(
                f"Operation {op.name!r} has no inverse; a change WIMI cannot "
                f"undo must ask the student first every time (asks_first=True).")
        if op.review_surface is not None:
            raise ValueError(
                f"Operation {op.name!r}: a remote operation is accepted where "
                f"its card is shown, never on a feature page.")
    else:
        for attr in _REQUIRED:
            if not callable(getattr(op, attr, None)):
                raise ValueError(
                    f"Operation {op.name!r} has no {attr}; every operation needs "
                    f"all of {', '.join(_REQUIRED)}.")
    if not (isinstance(op.asks_first, bool) or callable(op.asks_first)):
        raise ValueError(
            f"Operation {op.name!r}: asks_first is True, False or a callable.")
    if isinstance(op.asks_why, str):
        if op.asks_why not in ASK_HEADINGS:
            raise ValueError(
                f"Operation {op.name!r}: asks_why is one of "
                f"{', '.join(sorted(ASK_HEADINGS))}.")
    elif op.asks_why is not None and not callable(op.asks_why):
        raise ValueError(
            f"Operation {op.name!r}: asks_why is a kind, a callable or None.")
    if op.remote is not None and op.asks_first is not False and op.asks_why is None:
        # #1240: since #1203 a change made in Anki may ask first for a
        # reason that removes nothing, so it says which.
        raise ValueError(
            f"Operation {op.name!r} may ask first; a remote operation says why "
            f"(asks_why).")
    existing = _REGISTRY.get(op.name)
    if existing is not None and existing is not op:
        raise ValueError(f"An operation called {op.name!r} is already registered.")
    _REGISTRY[op.name] = op
    return op


def unregister(name: str) -> None:
    _REGISTRY.pop(name, None)


def get(name: str) -> Op:
    try:
        return _REGISTRY[name]
    except KeyError:
        raise UnknownOperation(
            f"WIMI has no operation called {name!r}.") from None


def names() -> Tuple[str, ...]:
    return tuple(sorted(_REGISTRY))


def is_remote(op: Op) -> bool:
    """Whether ``op`` changes Anki rather than WIMI (#1203)."""
    return op.remote is not None


def is_anki_op(op: Op) -> bool:
    """Whether ``op`` is one of the assistant's Anki tools' changes, gated by
    the student's two Anki switches rather than "Let assistants make
    changes" (#1203, owner's Q8: "No existing switch"): every remote op, and
    the WIMI op an Anki tool files (``anki.set_card_verdict``, owner's Q14),
    whose names start ``anki.``."""
    return op.remote is not None or op.name.startswith("anki.")


def op_asks_first(op: Op, db: Any, payload: dict) -> bool:
    """Whether ``op`` with ``payload`` is a removal that asks first."""
    if callable(op.asks_first):
        return bool(op.asks_first(db, payload))
    return bool(op.asks_first)


def op_asks_why(op: Op, db: Any, payload: dict) -> str:
    """Why ``op`` with ``payload`` asks first (#1240): a kind of
    :data:`ASK_HEADINGS`. A removal unless the operation says otherwise."""
    why = op.asks_why
    if callable(why):
        why = why(db, payload)
    return why if why in ASK_HEADINGS else ASK_REMOVAL


def digest(*parts: Any) -> str:
    """A stable SHA-256 of ``parts``, for fingerprints."""
    text = json.dumps(parts, sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# -- digest versions (#1170) ---------------------------------------------------
#
# ``fingerprint`` and ``applied_fingerprint`` are stored in
# ``assistant_proposals`` and compared later with a digest taken then. When
# what a digest reads has to change, a stored one must still be compared
# the way it was taken, or every change already made would lose its Undo
# (and every pending one would go stale) the day WIMI is updated.
#
# So a stored digest carries its version: ``v2:<sha>``, while a bare
# ``<sha>`` is version 1, everything stored before #1170. Comparison
# recomputes under the stored version (:func:`state_matches`), and an
# operation whose digest changed between versions asks
# :func:`digest_version` which form to take. Version 2: the subject
# operations' ``_node_state`` digests each edge's VALUES, where version 1
# digested its column names (``tuple()`` over a dict).

#: The version every new stored digest is taken under.
DIGEST_VERSION = 2

_reading_version: "contextvars.ContextVar[int]" = contextvars.ContextVar(
    "proposal_digest_version", default=DIGEST_VERSION)


def digest_version() -> int:
    """The digest version being taken now: :data:`DIGEST_VERSION`, except
    inside :func:`state_matches` comparing an older stored digest."""
    return _reading_version.get()


def stamp(raw: str) -> str:
    """``raw``, taken under :data:`DIGEST_VERSION`, as it is stored."""
    return f"v{DIGEST_VERSION}:{raw}"


def stored_version(stored: Optional[str]) -> Tuple[int, Optional[str]]:
    """``(version, raw digest)`` of a stored digest; a bare one is version 1."""
    if stored is None:
        return DIGEST_VERSION, None
    head, sep, rest = stored.partition(":")
    if sep and head.startswith("v") and head[1:].isdigit():
        return int(head[1:]), rest
    return 1, stored


def state_matches(stored: Optional[str], compute: Callable[[], str]) -> bool:
    """Whether ``compute()``, taken under ``stored``'s version, equals it.
    A missing stored digest matches nothing."""
    version, raw = stored_version(stored)
    if raw is None:
        return False
    token = _reading_version.set(version)
    try:
        return compute() == raw
    finally:
        _reading_version.reset(token)


def register_builtin_ops() -> None:
    """Register every student-facing operation. Idempotent, so each process
    entry point may call it (``app.main.main`` and
    ``mcp_server.build_server``). One line per module (#984 Waves 3 and 4)."""
    from . import proposal_ops_anki, proposal_ops_content, proposal_ops_plans
    proposal_ops_plans.register_all()  # Wave 3: calendar, goals, sessions, settings
    proposal_ops_content.register_all()  # Wave 4: entries, notes, subjects, weights
    proposal_ops_anki.register_all()  # #1203 Wave 3: Anki cards, tags and decks
    from . import proposal_ops_anki_options
    proposal_ops_anki_options.register_all()  # #1203 Wave 5: deck options, scheduling, note types
    from . import proposal_ops_anki_notes
    proposal_ops_anki_notes.register_all()  # #1203 Wave 4: Anki notes, text, images, media
