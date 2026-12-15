"""Test-only REMOTE operations for #1203 Wave 1.

Wave 1 ships the machinery for an assistant's change to Anki and no change a
student can be offered (the real Anki operations come in Waves 3 to 5). These
two exist so the store, the bridge's jobs and Undo can be exercised against
``tests/_fake_ankiconnect.py``. They live under ``tests/`` and are registered
only by the tests that use them, so no WIMI process ever offers them.

* ``test.anki_suspend`` -- suspend cards, one ``suspend`` per card, sent in
  chunks (``multi_items_chunked``) so a 1,000-card change and a part-made
  one can be tested. Undone by unsuspending the cards it suspended; a crash
  is reconciled by reading whether they are suspended.
* ``test.anki_delete_notes`` -- delete notes. No inverse, so it asks first
  every time (the owner's Q1 exception).
"""
from __future__ import annotations

from database import proposal_ops
from database.exceptions import ValidationError
from database.proposal_ops import Op, RemoteSpec

__all__ = ["REMOTE_TEST_OPERATIONS", "register_remote_test_ops",
           "unregister_remote_test_ops"]


def _ids(payload, key, what):
    ids = payload.get(key)
    if (not isinstance(ids, list) or not ids
            or not all(isinstance(i, int) and not isinstance(i, bool) for i in ids)):
        raise ValidationError(f"Name at least one {what}.")
    return list(ids)


# -- test.anki_suspend --------------------------------------------------------

def _suspend_validate(db, payload):
    out = {"card_ids": _ids(payload, "card_ids", "card")}
    for key in ("observed", "anki_profile"):
        if key in payload:
            out[key] = payload[key]
    return out


def _suspend_describe(db, payload):
    n = len(payload["card_ids"])
    return {"sentence": f"Suspend {n} card{'s' if n != 1 else ''} in Anki.",
            "fields": [{"key": "card_ids", "label": "Cards",
                        "value": ", ".join(str(c) for c in payload["card_ids"]),
                        "kind": "text", "editable": False}]}


def _suspension(client, card_ids):
    states = client.are_suspended(card_ids)
    return {str(c): s for c, s in zip(card_ids, states)}


def _suspend_read(client, payload):
    return _suspension(client, payload["card_ids"])


def _suspend_apply(client, payload, _state):
    ids = payload["card_ids"]
    items = client.multi_items_chunked(
        [{"action": "suspend", "params": {"cards": [c]}} for c in ids])
    done = [c for c, item in zip(ids, items) if item.ok]
    failed = [{"card_id": c, "error": item.error}
              for c, item in zip(ids, items) if not item.ok]
    return {"suspended": done, "failed": failed, "partial": bool(failed)}


def _suspend_read_back(client, payload, result):
    return _suspension(client, payload["card_ids"])


def _suspend_inverse(client, _before, result):
    if result["suspended"]:
        client.unsuspend(result["suspended"])


def _suspend_reconcile(client, payload):
    state = _suspension(client, payload["card_ids"])
    done = [c for c in payload["card_ids"] if state.get(str(c))]
    if not done:
        return None
    failed = [{"card_id": c, "error": "not suspended"}
              for c in payload["card_ids"] if c not in done]
    return {"suspended": done, "failed": failed, "partial": bool(failed)}


# -- test.anki_delete_notes ---------------------------------------------------

def _delete_validate(db, payload):
    out = {"note_ids": _ids(payload, "note_ids", "note")}
    for key in ("observed", "anki_profile"):
        if key in payload:
            out[key] = payload[key]
    return out


def _delete_read(client, payload):
    return client.notes_info(payload["note_ids"])


def _delete_apply(client, payload, _state):
    client.delete_notes(payload["note_ids"])
    return {"deleted": payload["note_ids"]}


REMOTE_TEST_OPERATIONS = (
    Op(name="test.anki_suspend", target_kind="anki_card", title="Suspend cards",
       validate=_suspend_validate, describe=_suspend_describe, test_only=True,
       marks=lambda db, p, r: [("anki_card", c, None) for c in r["suspended"]],
       remote=RemoteSpec(read=_suspend_read, apply=_suspend_apply,
                         read_back=_suspend_read_back, inverse=_suspend_inverse,
                         reconcile=_suspend_reconcile,
                         touched_cards=lambda p, r: p["card_ids"])),
    Op(name="test.anki_delete_notes", target_kind="anki_note", title="Delete notes",
       validate=_delete_validate, test_only=True,
       describe=lambda db, p: {"sentence": f"Delete {len(p['note_ids'])} notes in Anki.",
                               "fields": []},
       marks=lambda db, p, r: [], asks_first=True, asks_why=proposal_ops.ASK_REMOVAL,
       remote=RemoteSpec(read=_delete_read, apply=_delete_apply,
                         read_back=lambda client, p, r: {"deleted": r["deleted"]})),
)


def register_remote_test_ops() -> None:
    for op in REMOTE_TEST_OPERATIONS:
        proposal_ops.register(op)


def unregister_remote_test_ops() -> None:
    for op in REMOTE_TEST_OPERATIONS:
        proposal_ops.unregister(op.name)
