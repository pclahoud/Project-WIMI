"""The worker half of an assistant's change to Anki (#1203 Wave 1).

An operation with ``Op.remote`` (``database.proposal_ops.RemoteSpec``)
changes the student's Anki collection, so it cannot be applied inside a
SQLite transaction on the GUI thread (#1203 *Design, 2*). The bridge's three
durable jobs (``AnkiBridgeMixin``: ``assistant_apply``, ``assistant_undo``,
``assistant_reconcile``) run the functions here on the ``wimi-anki`` worker.

Like ``client.py``, this module imports neither Qt nor ``sqlite3`` nor
``database``: every function takes the operation's spec, a client and plain
data, and answers plain data, an *outcome* the job's finish records on the
GUI thread (``ProposalsMixin.record_remote_outcome`` /
``record_remote_undo``). How a digest is compared (the stored version of
#1170) is handed in as ``matches(stored, state) -> bool``, so nothing here
reaches the database package.

Outcomes of :func:`run_apply` and :func:`run_reconcile`:

``applied``   ``result``, ``before``, ``after_digest``, ``anki_profile``
``stale``     what it was made against changed in Anki; nothing written
``failed``    Anki refused (its own words, prefixed with what WIMI was
              doing), or the change cannot be known to have happened
``not_sent``  Anki was not open; nothing was sent

Outcomes of :func:`run_undo`: ``undone``; ``changed`` (the student changed
it in Anki since, so it is left, the #1117 sentence); ``refused`` (another
Anki profile, Anki closed, or the change's own inverse refused).
"""

from __future__ import annotations

from typing import Any, Callable, Dict, Optional

from .errors import AnkiError, AnkiErrorKind

__all__ = [
    "ANKI_CLOSED_MESSAGE", "CHANGED_SINCE_MESSAGE", "CRASH_MESSAGE",
    "STOPPED_MID_CHANGE_MESSAGE", "run_apply", "run_reconcile", "run_undo",
]

#: Anki did not answer when the change was to be made.
ANKI_CLOSED_MESSAGE = ("Anki was not open, so nothing was changed. Open Anki, "
                       "then accept it again.")

#: Anki stopped answering after WIMI had started sending the change.
STOPPED_MID_CHANGE_MESSAGE = ("Anki stopped answering while WIMI was making "
                              "this change. Check it in Anki.")

#: The profile-open reconcile could not find out (#1203 Design 2).
CRASH_MESSAGE = "WIMI closed while Anki was making this change. Check it in Anki."

#: The reconcile found the change was never made.
NOT_MADE_MESSAGE = ("WIMI closed before Anki made this change, so nothing was "
                    "changed in Anki.")

#: Undo found the change changed since (#1117's sentence, for Anki).
CHANGED_SINCE_MESSAGE = ("Nothing was undone: you changed this in Anki after "
                         "the assistant did. WIMI leaves it as it is.")

#: Undo found Anki closed.
UNDO_ANKI_CLOSED_MESSAGE = ("Nothing was undone: Anki is not open. Open Anki, "
                            "then press Undo again.")

Matches = Callable[[Optional[str], Any], bool]


def _active_profile(client) -> Optional[str]:
    """The loaded Anki profile's name, or None when the add-on cannot say."""
    try:
        return client.active_profile()
    except AnkiError as exc:
        if exc.kind is AnkiErrorKind.UNAVAILABLE:
            raise
        return None


def _refused_text(title: str, exc: AnkiError) -> str:
    detail = exc.detail or exc.kind.value
    return f"Anki refused it while WIMI was making this change ({title}): {detail}"


def run_apply(spec, client, payload: Dict[str, Any], fingerprint: Optional[str], *,
              matches: Matches, title: str = "a change") -> Dict[str, Any]:
    """Re-read what the change was made against, compare it with
    ``fingerprint``, and only if it is unchanged make it and read it back.
    Never raises an ``AnkiError``; every way it can end is an outcome."""
    started = False
    try:
        active = _active_profile(client)
        wanted = payload.get("anki_profile")
        if wanted and active and wanted != active:
            return {"kind": "stale", "error": (
                f"Nothing was changed: this change was made for the Anki profile "
                f"{wanted!r}, and Anki has {active!r} open now.")}
        state = spec.read(client, payload)
        if not matches(fingerprint, state):
            return {"kind": "stale", "error": (
                "Nothing was changed: what this change was made against has "
                "changed in Anki since, so it is now out of date.")}
        started = True
        result = spec.apply(client, payload, state)
        after = spec.read_back(client, payload, result)
        return {"kind": "applied", "before": state, "result": result,
                "after_digest": spec.digest(after), "anki_profile": active}
    except AnkiError as exc:
        if exc.kind is AnkiErrorKind.UNAVAILABLE:
            if not started:
                return {"kind": "not_sent", "error": ANKI_CLOSED_MESSAGE}
            return {"kind": "failed", "error": STOPPED_MID_CHANGE_MESSAGE}
        return {"kind": "failed", "error": _refused_text(title, exc)}
    except Exception as exc:  # noqa: BLE001 - the job must answer, or the row stays in flight
        return {"kind": "failed", "error": (
            f"WIMI could not make this change ({title}): {exc}"
            + (" Check it in Anki." if started else ""))}


def run_reconcile(spec, client, payload: Dict[str, Any]) -> Dict[str, Any]:
    """After WIMI closed between a change's start and its finish: did Anki
    make it? ``applied`` (the read-back's digest, ``before`` being what the
    tool observed) if it did, ``failed`` with a sentence if it did not or
    cannot be known. Never raises an ``AnkiError``."""
    if spec.reconcile is None:
        return {"kind": "failed", "error": CRASH_MESSAGE}
    try:
        active = _active_profile(client)
        result = spec.reconcile(client, payload)
        if result is None:
            return {"kind": "failed", "error": NOT_MADE_MESSAGE}
        after = spec.read_back(client, payload, result)
        return {"kind": "applied", "before": payload.get("observed"),
                "result": result, "after_digest": spec.digest(after),
                "anki_profile": active}
    except Exception:  # noqa: BLE001 - an AnkiError or a spec's own failure
        return {"kind": "failed", "error": CRASH_MESSAGE}


def run_undo(spec, client, plan: Dict[str, Any], *, matches: Matches) -> Dict[str, Any]:
    """Undo one applied change, if Anki still holds exactly what it left.
    ``plan`` is ``ProposalsMixin.remote_undo_plan``'s answer. Never raises
    an ``AnkiError``."""
    try:
        active = _active_profile(client)
        made_in = plan.get("anki_profile")
        if made_in and active and made_in != active:
            return {"kind": "refused", "error": (
                f"Nothing was undone: this change was made in the Anki profile "
                f"{made_in!r}, and Anki has {active!r} open now. Open "
                f"{made_in!r} in Anki, then press Undo again.")}
        now = spec.read_back(client, plan["payload"], plan["result"])
        if not matches(plan.get("applied_fingerprint"), now):
            return {"kind": "changed", "error": CHANGED_SINCE_MESSAGE}
        result = plan["result"]
        if isinstance(result, dict) and plan.get("wimi_tags") is not None:
            # #1203 Design 4: which notes other applied changes still hold
            # WIMI's tag on, so this Undo leaves the tag where it is theirs.
            result = dict(result, _wimi_tags=plan["wimi_tags"])
        spec.inverse(client, plan.get("before"), result)
        return {"kind": "undone"}
    except AnkiError as exc:
        if exc.kind is AnkiErrorKind.UNAVAILABLE:
            return {"kind": "refused", "error": UNDO_ANKI_CLOSED_MESSAGE}
        return {"kind": "refused", "error": (
            f"Nothing was undone: Anki refused it ({exc.detail or exc.kind.value}).")}
    except ValueError as exc:
        # An inverse refusing on purpose, with its own sentence (an added
        # note whose cards the student has reviewed since is not deleted).
        return {"kind": "refused", "error": f"Nothing was undone: {exc}"}
