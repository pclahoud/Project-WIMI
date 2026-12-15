"""The assistant's changes to cards, tags and decks in Anki (#1203 Wave 3).

Plan: ``docs/planning/ASSISTANT_ANKI_PLAN.md``, *Design 2 to 5* and *Wave 3*.
Every operation here but the last is REMOTE (``Op.remote``): it changes the
student's Anki collection through AnkiConnect, on the ``wimi-anki`` worker,
never inside a SQLite transaction (Wave 1's machinery). Their ``validate``,
``describe`` and ``marks`` read only the payload, whose ``observed`` is what
the tool read from Anki before filing.

* ``anki.suspend_cards`` / ``anki.unsuspend_cards`` -- one action per card,
  sent in chunks (owner's Q13: no cap), so a part-made change says which
  cards it made. Undo puts back only the cards this change moved.
* ``anki.move_cards`` -- ``changeDeck`` per card; Undo moves each card back
  to the deck it was in. A deck the move created stays.
* ``anki.tag_notes`` -- add and remove the student's own tags. Undo takes
  back exactly the tags this change added and puts back the ones it removed.
  WIMI's own two tags are not the assistant's to add or remove.
* ``anki.create_deck`` -- Undo deletes the deck only while it is still
  empty, with no subdeck: anything put in it since is the student's.
* ``anki.rename_deck`` -- AnkiConnect's API v1 ``decks.update`` (*Design,
  10*); Undo renames it back. The tool refuses on an add-on without v1.
* ``anki.delete_deck`` -- the deck, its subdecks and every card in them.
  Asks first every time and cannot be undone from WIMI (owner's Q1).
* ``anki.set_card_verdict`` -- a WIMI change, not a remote one (owner's
  Q14: "as ordinary WIMI changes, marked and undoable"): the student's
  verdict on one of an entry's matched cards (#784 Wave 5, m035), through
  ``AnkiMixin.anki_set_verdict``.

**Asking first above 50 (owner's Q2).** A change naming more than
:data:`ASK_FIRST_ABOVE` cards or notes asks first; the count is of the ids
the change names, after the tool resolved any search. A loop run refuses
everything that asks first (owner's Q11, "All but removals").

**The ``WIMI::assistant`` tag (owner's Q7 and R2-Q3, *Design, 4*).** A note
whose tags this change changes, and a note any of whose cards it suspends,
unsuspends or moves, is tagged ``WIMI::assistant`` after the change was made
(:func:`tag_notes_as_assistant`), only for the notes whose part of the change
went through. A deck change tags nothing. Each change's result records
``tagged`` (every note it tagged) and ``tag_owned`` (those where the tag is
the assistant's: absent before, or held only by another still-applied
assistant change, so ownership is carried forward). Undo takes the tag off a
note only if it is in ``tag_owned`` and no other applied assistant change
still lists the note in its ``tagged`` (:func:`untag_owned`). The other
applied changes' lists reach the worker as ``_wimi_tags`` in the payload
(apply) and in the result (undo), added by the bridge from
``ProposalsMixin.anki_wimi_tag_holders``; they are never stored. The two
WIMI tags are left out of every digest (``proposal_ops.remote_digest``), so
one change's tag bookkeeping never turns another stale.

The ``RemoteSpec`` callables take an ``AnkiConnectClient`` and plain data
and never touch the database; nothing here imports the app package.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional

from . import proposal_ops
from .exceptions import AnkiDataError, ValidationError
from .proposal_ops import Op, RemoteSpec, digest, remote_digest

__all__ = [
    "ANKI_OPERATIONS", "ASK_FIRST_ABOVE", "ASSISTANT_TAG", "VERDICTS",
    "register_all", "tag_notes_as_assistant", "unregister_all", "untag_owned",
]

#: The tag on every note the assistant created or changed in Anki (Q7).
ASSISTANT_TAG = "WIMI::assistant"

#: More cards or notes than this in one change asks the student first (Q2).
ASK_FIRST_ABOVE = 50

#: The verdicts a card can have for an entry (m035), and ``None`` to clear.
VERDICTS = ("confirmed", "not_for_entry")

_SUSPENDED_QUEUE = -1

#: How many ids a card's field lists before it says "and N more".
_SHOWN_IDS = 20


# -- shared helpers -------------------------------------------------------------

def _ids(payload: Dict[str, Any], key: str, what: str) -> List[int]:
    values = payload.get(key)
    if isinstance(values, (int, str)) and not isinstance(values, bool):
        values = [values]
    if not isinstance(values, list) or not values:
        raise ValidationError(f"Name at least one {what}.")
    out: List[int] = []
    for value in values:
        try:
            number = int(value)
        except (TypeError, ValueError):
            raise ValidationError(f"{value!r} is not an Anki {what} id.") from None
        if isinstance(value, bool) or number <= 0:
            raise ValidationError(f"{value!r} is not an Anki {what} id.")
        if number not in out:
            out.append(number)
    return out


def _keep_read(out: Dict[str, Any], payload: Dict[str, Any]) -> Dict[str, Any]:
    """Carry what the tool read from Anki through validation unchanged."""
    for key in ("observed", "anki_profile"):
        if key in payload:
            out[key] = payload[key]
    return out


def _plural(n: int, one: str, many: Optional[str] = None) -> str:
    return f"{n:,} {one if n == 1 else (many or one + 's')}"


def _id_text(ids: List[int]) -> str:
    shown = ", ".join(str(i) for i in ids[:_SHOWN_IDS])
    more = len(ids) - _SHOWN_IDS
    return shown + (f" and {more:,} more" if more > 0 else "")


def _deck_name(value: Any, what: str = "deck") -> str:
    """A deck name as Anki takes it: ``::`` separates subdecks, and no part
    may be blank."""
    name = str(value or "").strip()
    if not name:
        raise ValidationError(f"Give the {what}'s name.")
    if len(name) > 200:
        raise ValidationError(f"The {what}'s name is longer than 200 characters.")
    parts = [p.strip() for p in name.split("::")]
    if any(not p for p in parts):
        raise ValidationError(
            f"{name!r} is not a deck name: no part between '::' may be blank.")
    if '"' in name:
        raise ValidationError(f"{name!r} is not a deck name: it holds a double quote.")
    return "::".join(parts)


def _decks_text(decks: Iterable[str]) -> str:
    names = sorted({d for d in decks if d})
    if not names:
        return ""
    if len(names) == 1:
        return f" in {names[0]}"
    if len(names) <= 3:
        return " in " + ", ".join(names[:-1]) + f" and {names[-1]}"
    return f" in {len(names)} decks"


def _asks_above(key: str):
    def asks(_db, payload: Dict[str, Any]) -> bool:
        return len(payload.get(key) or []) > ASK_FIRST_ABOVE
    return asks


def _ask_note(n: int, what: str) -> str:
    if n > ASK_FIRST_ABOVE:
        return (f" It touches more than {ASK_FIRST_ABOVE} {what}, so WIMI asks you "
                "first.")
    return ""


# -- the WIMI::assistant tag ------------------------------------------------------

def _held(payload_or_result: Dict[str, Any], key: str) -> set:
    ctx = payload_or_result.get("_wimi_tags") if isinstance(payload_or_result, dict) else None
    if not isinstance(ctx, dict):
        return set()
    return {int(n) for n in ctx.get(key) or [] if isinstance(n, int)}


def tag_notes_as_assistant(client, note_ids: Iterable[int],
                           owned_elsewhere: Iterable[int] = ()) -> Dict[str, List[int]]:
    """Tag ``note_ids`` ``WIMI::assistant`` and say which notes the tag is
    the assistant's on: ``{"tagged", "tag_owned"}`` (*Design, 4*). A note
    that is gone is left out of both."""
    ids: List[int] = []
    for n in note_ids:
        n = int(n)
        if n not in ids:
            ids.append(n)
    if not ids:
        return {"tagged": [], "tag_owned": []}
    notes = client.notes_info(ids)
    present = [i for i, note in zip(ids, notes) if note]
    if not present:
        return {"tagged": [], "tag_owned": []}
    had = {int(note.get("noteId")) for note in notes
           if note and ASSISTANT_TAG in (note.get("tags") or [])}
    elsewhere = {int(n) for n in owned_elsewhere}
    client.add_tags(present, [ASSISTANT_TAG])
    owned = [n for n in present if n not in had or n in elsewhere]
    return {"tagged": present, "tag_owned": owned}


def untag_owned(client, result: Dict[str, Any]) -> List[int]:
    """Undo's half of the tag rule: take ``WIMI::assistant`` off each note in
    this change's ``tag_owned`` that no other applied assistant change lists
    in its ``tagged``. Returns the notes it was taken off."""
    others = _held(result, "tagged")
    drop = [int(n) for n in result.get("tag_owned") or [] if int(n) not in others]
    if not drop:
        return []
    notes = client.notes_info(drop)
    drop = [n for n, note in zip(drop, notes) if note]
    if drop:
        client.remove_tags(drop, [ASSISTANT_TAG])
    return drop


def _tagged_now(client, note_ids: Iterable[int]) -> List[int]:
    """The notes carrying the tag now, for a reconcile: tagged, but whether
    the tag is the assistant's cannot be known, so it is owned by nobody."""
    ids = list(dict.fromkeys(int(n) for n in note_ids))
    if not ids:
        return []
    return [n for n, note in zip(ids, client.notes_info(ids))
            if note and ASSISTANT_TAG in (note.get("tags") or [])]


def _items_done(client, actions: List[dict]) -> List[Any]:
    """``multi_items_chunked`` with the actions as given; one item each."""
    return client.multi_items_chunked(actions) if actions else []


# -- card changes: suspend, unsuspend, move --------------------------------------

def _card_state(client, card_ids: List[int]) -> Dict[str, Any]:
    """Each card's note, deck and whether it is suspended; ``None`` for a
    card Anki does not have."""
    out: Dict[str, Any] = {}
    for cid, info in zip(card_ids, client.cards_info(card_ids)):
        if not info:
            out[str(cid)] = None
            continue
        out[str(cid)] = {"note": info.get("note"), "deck": info.get("deckName"),
                         "suspended": info.get("queue") == _SUSPENDED_QUEUE}
    return out


def _project(key: str):
    """A digest of one property of each card, so a change is stale only when
    what it changes moved: a suspend is not stale because a card was
    reviewed or moved deck since, and a move not because it was suspended."""
    def project(state: Any) -> str:
        if not isinstance(state, dict):
            return remote_digest(state)
        return remote_digest({cid: (None if s is None else s.get(key))
                              for cid, s in state.items()})
    return project


class _CardChange:
    """One of the three card operations, by its few differences."""

    def __init__(self, name: str, title: str, verb: str, action: str, key: str,
                 *, wanted: Any = None):
        self.name = name
        self.title = title
        self.verb = verb
        self.action = action      # the AnkiConnect action, per card
        self.key = key            # what it changes: "suspended" or "deck"
        self.wanted = wanted      # the state it moves a card to, for suspend

    # -- db callables (pure: the payload only) --

    def validate(self, _db, payload: Dict[str, Any]) -> Dict[str, Any]:
        ids = _ids(payload, "card_ids", "card")
        out: Dict[str, Any] = {"card_ids": ids}
        if self.key == "deck":
            out["deck"] = _deck_name(payload.get("deck"))
        observed = payload.get("observed")
        if isinstance(observed, dict):
            missing = [c for c in ids if not observed.get(str(c))]
            if missing:
                raise ValidationError(
                    f"Anki has no card {_id_text(missing)}. Read the cards again "
                    "with anki_find_cards and name ones that exist.")
            target = out.get("deck") if self.key == "deck" else self.wanted
            if all(observed[str(c)].get(self.key) == target for c in ids):
                raise ValidationError(self._nothing_to_do(len(ids), out.get("deck")))
        return _keep_read(out, payload)

    def _nothing_to_do(self, n: int, deck: Optional[str]) -> str:
        every = "it is" if n == 1 else f"every one of these {n:,} cards is"
        if self.key == "deck":
            return f"Nothing was changed: {every} in {deck} already."
        state = "suspended" if self.wanted else "not suspended"
        return f"Nothing was changed: {every} {state} already."

    def describe(self, _db, payload: Dict[str, Any]) -> Dict[str, Any]:
        ids = payload["card_ids"]
        observed = payload.get("observed") or {}
        decks = [s.get("deck") for s in observed.values() if isinstance(s, dict)]
        n = len(ids)
        if self.key == "deck":
            sentence = (f"Move {_plural(n, 'card')}{_decks_text(decks)} to the deck "
                        f"{payload['deck']} in Anki.")
        else:
            sentence = f"{self.verb} {_plural(n, 'card')}{_decks_text(decks)} in Anki."
        sentence += _ask_note(n, "cards")
        fields = [{"key": "card_ids", "label": "Cards", "value": _id_text(ids),
                   "kind": "text", "editable": False}]
        if self.key == "deck":
            fields.append({"key": "deck", "label": "To deck", "value": payload["deck"],
                           "kind": "text", "editable": False})
        return {"sentence": sentence, "fields": fields}

    def marks(self, _db, _payload, result) -> list:
        return [("anki_card", c, None) for c in (result or {}).get("cards") or []]

    # -- RemoteSpec callables (the worker) --

    def read(self, client, payload):
        return _card_state(client, payload["card_ids"])

    def _params(self, payload, cid):
        if self.key == "deck":
            return {"cards": [cid], "deck": payload["deck"]}
        return {"cards": [cid]}

    def apply(self, client, payload, state):
        target = payload.get("deck") if self.key == "deck" else self.wanted
        ids = [c for c in payload["card_ids"]
               if state.get(str(c)) and state[str(c)].get(self.key) != target]
        items = _items_done(client, [{"action": self.action,
                                      "params": self._params(payload, c)} for c in ids])
        done = [c for c, item in zip(ids, items) if item.ok]
        failed = [{"card_id": c, "error": item.error}
                  for c, item in zip(ids, items) if not item.ok]
        notes = [state[str(c)]["note"] for c in done if state[str(c)].get("note")]
        tags = tag_notes_as_assistant(client, notes, _held(payload, "owned"))
        result = {"cards": done, "failed": failed, "partial": bool(failed), **tags}
        if self.key == "suspended" and done:
            # What Anki reports now, so WIMI's own copy of these cards (the
            # entry page's Anki panel) shows the change (*Design, 2*).
            infos = client.cards_info(done)
            result["queues"] = {str(c): info.get("queue")
                                for c, info in zip(done, infos) if info}
        return result

    def read_back(self, client, payload, _result):
        return _card_state(client, payload["card_ids"])

    def inverse(self, client, before, result):
        before = before or {}
        cards = [c for c in result.get("cards") or [] if before.get(str(c))]
        if self.key == "deck":
            by_deck: Dict[str, List[int]] = {}
            for c in cards:
                by_deck.setdefault(before[str(c)]["deck"], []).append(c)
            for deck, ids in by_deck.items():
                client.change_deck(ids, deck)
        elif cards:
            (client.unsuspend if self.wanted else client.suspend)(cards)
        untag_owned(client, result)

    def reconcile(self, client, payload):
        observed = payload.get("observed") or {}
        now = _card_state(client, payload["card_ids"])
        target = payload.get("deck") if self.key == "deck" else self.wanted
        done = [c for c in payload["card_ids"]
                if now.get(str(c)) and now[str(c)].get(self.key) == target
                and (observed.get(str(c)) or {}).get(self.key) != target]
        if not done:
            return None
        notes = [now[str(c)]["note"] for c in done]
        return {"cards": done, "failed": [], "partial": False,
                "tagged": _tagged_now(client, notes), "tag_owned": []}

    def op(self) -> Op:
        return Op(
            name=self.name, target_kind="anki_card", title=self.title,
            validate=self.validate, describe=self.describe, marks=self.marks,
            asks_first=_asks_above("card_ids"),
            asks_why=proposal_ops.ASK_LARGE,
            remote=RemoteSpec(read=self.read, apply=self.apply, read_back=self.read_back,
                              inverse=self.inverse, reconcile=self.reconcile,
                              touched_cards=lambda p, r: list(p.get("card_ids") or []),
                              digest=_project(self.key)))


SUSPEND = _CardChange("anki.suspend_cards", "Suspend cards in Anki", "Suspend",
                      "suspend", "suspended", wanted=True)
UNSUSPEND = _CardChange("anki.unsuspend_cards", "Unsuspend cards in Anki", "Unsuspend",
                        "unsuspend", "suspended", wanted=False)
MOVE = _CardChange("anki.move_cards", "Move cards to another deck in Anki", "Move",
                   "changeDeck", "deck")


# -- tags ------------------------------------------------------------------------------

def _tag_list(value: Any, what: str) -> List[str]:
    if value in (None, "", []):
        return []
    if isinstance(value, str):
        value = value.split()
    if not isinstance(value, list):
        raise ValidationError(f"Give the tags to {what} as a list.")
    out: List[str] = []
    for tag in value:
        text = str(tag or "").strip()
        if not text:
            continue
        if any(ch.isspace() for ch in text):
            raise ValidationError(f"{text!r} is not one tag: Anki tags hold no spaces.")
        if len(text) > 100:
            raise ValidationError(f"The tag {text[:40]!r}... is longer than 100 characters.")
        if text.lower() in {t.lower() for t in proposal_ops.WIMI_ANKI_TAGS}:
            raise ValidationError(
                f"{text} is WIMI's own tag: WIMI puts it on and takes it off "
                "itself, so it is not a tag to " + what + ".")
        if text.lower() not in {t.lower() for t in out}:
            out.append(text)
    return out


def _has(tags: Iterable[str], tag: str) -> Optional[str]:
    """The note's own spelling of ``tag`` (Anki compares tags ignoring
    case), or ``None``."""
    for t in tags or []:
        if str(t).lower() == tag.lower():
            return str(t)
    return None


def _tags_validate(_db, payload):
    ids = _ids(payload, "note_ids", "note")
    add = _tag_list(payload.get("add"), "add")
    remove = _tag_list(payload.get("remove"), "remove")
    if not add and not remove:
        raise ValidationError("Give at least one tag to add or remove.")
    both = [t for t in add if _has(remove, t)]
    if both:
        raise ValidationError(f"{both[0]} is both added and removed; give it once.")
    out = {"note_ids": ids, "add": add, "remove": remove}
    observed = payload.get("observed")
    if isinstance(observed, dict):
        missing = [n for n in ids if not observed.get(str(n))]
        if missing:
            raise ValidationError(
                f"Anki has no note {_id_text(missing)}. Read the notes again with "
                "anki_find_notes and name ones that exist.")
        if not any(_note_tag_work(observed[str(n)].get("tags") or [], add, remove)
                   for n in ids):
            raise ValidationError(
                "Nothing was changed: these notes already have every tag to add "
                "and none of the tags to remove.")
    return _keep_read(out, payload)


def _note_tag_work(tags: List[str], add: List[str], remove: List[str]):
    """``(tags to add, tags to remove)`` for one note, in its own spelling."""
    to_add = [t for t in add if not _has(tags, t)]
    to_remove = [found for t in remove if (found := _has(tags, t))]
    return (to_add, to_remove) if (to_add or to_remove) else None


def _tags_describe(_db, payload):
    n = len(payload["note_ids"])
    parts = []
    if payload.get("add"):
        parts.append("add " + ", ".join(payload["add"]))
    if payload.get("remove"):
        parts.append("remove " + ", ".join(payload["remove"]))
    sentence = (f"{' and '.join(parts)[:1].upper()}{' and '.join(parts)[1:]} on "
                f"{_plural(n, 'note')} in Anki.") + _ask_note(n, "notes")
    return {"sentence": sentence, "fields": [
        {"key": "note_ids", "label": "Notes", "value": _id_text(payload["note_ids"]),
         "kind": "text", "editable": False},
        {"key": "add", "label": "Tags to add", "value": " ".join(payload.get("add") or []),
         "kind": "text", "editable": False},
        {"key": "remove", "label": "Tags to remove",
         "value": " ".join(payload.get("remove") or []), "kind": "text", "editable": False}]}


def _note_tags(client, note_ids: List[int]) -> Dict[str, Any]:
    return {str(n): ({"tags": list(note.get("tags") or [])} if note else None)
            for n, note in zip(note_ids, client.notes_info(note_ids))}


def _tags_read(client, payload):
    return _note_tags(client, payload["note_ids"])


def _tags_apply(client, payload, state):
    work = {}
    for n in payload["note_ids"]:
        if state.get(str(n)):
            found = _note_tag_work(state[str(n)]["tags"], payload["add"], payload["remove"])
            if found:
                work[n] = found
    actions, owners = [], []
    for n, (to_add, to_remove) in work.items():
        if to_add:
            actions.append({"action": "addTags",
                            "params": {"notes": [n], "tags": " ".join(to_add)}})
            owners.append(n)
        if to_remove:
            actions.append({"action": "removeTags",
                            "params": {"notes": [n], "tags": " ".join(to_remove)}})
            owners.append(n)
    items = _items_done(client, actions)
    bad = {n for n, item in zip(owners, items) if not item.ok}
    errors = {n: item.error for n, item in zip(owners, items) if not item.ok}
    added, removed, done = {}, {}, []
    for n, (to_add, to_remove) in work.items():
        if n in bad:
            continue
        done.append(n)
        if to_add:
            added[str(n)] = to_add
        if to_remove:
            removed[str(n)] = to_remove
    # A note half made (its add went through, its remove did not) is listed
    # as failed and is undone by hand: name it.
    failed = [{"note_id": n, "error": errors[n]} for n in work if n in bad]
    tags = tag_notes_as_assistant(client, done, _held(payload, "owned"))
    return {"notes": done, "added": added, "removed": removed, "failed": failed,
            "partial": bool(failed), **tags}


def _tags_inverse(client, _before, result):
    actions = []
    for n, tags in (result.get("added") or {}).items():
        actions.append({"action": "removeTags", "params": {"notes": [int(n)],
                                                            "tags": " ".join(tags)}})
    for n, tags in (result.get("removed") or {}).items():
        actions.append({"action": "addTags", "params": {"notes": [int(n)],
                                                         "tags": " ".join(tags)}})
    items = _items_done(client, actions)
    bad = [item.error for item in items if not item.ok]
    untag_owned(client, result)
    if bad:
        raise ValueError(f"Anki refused part of putting the tags back: {bad[0]}")


TAG_NOTES = Op(
    name="anki.tag_notes", target_kind="anki_note", title="Change tags in Anki",
    validate=_tags_validate, describe=_tags_describe,
    marks=lambda db, p, r: [("anki_note", n, "tags") for n in (r or {}).get("notes") or []],
    asks_first=_asks_above("note_ids"), asks_why=proposal_ops.ASK_LARGE,
    remote=RemoteSpec(read=_tags_read, apply=_tags_apply,
                      read_back=lambda client, p, r: _note_tags(client, p["note_ids"]),
                      inverse=_tags_inverse))


# -- decks -------------------------------------------------------------------------

def _deck_exists(names: Iterable[str], deck: str) -> Optional[str]:
    """The collection's own spelling of ``deck`` (Anki compares deck names
    ignoring case), or ``None``."""
    for name in names:
        if name.lower() == deck.lower():
            return name
    return None


def _subdecks(names: Iterable[str], deck: str) -> List[str]:
    head = deck.lower() + "::"
    return sorted(n for n in names if n.lower().startswith(head))


def _deck_contents(client, deck: str) -> Dict[str, Any]:
    """Whether ``deck`` exists and, if it does, its subdecks and how many
    cards it and they hold. ``getDeckStats`` is asked only of decks that
    exist, because Anki creates a deck it is asked about."""
    names = client.deck_names()
    spelled = _deck_exists(names, deck)
    if spelled is None:
        return {"exists": False}
    subs = _subdecks(names, spelled)
    stats = client.deck_stats([spelled, *subs])
    cards = sum(int(s.get("total_in_deck") or 0) for s in stats.values())
    return {"exists": True, "deck": spelled, "subdecks": subs, "cards": cards}


def _create_validate(_db, payload):
    out = {"deck": _deck_name(payload.get("deck"))}
    observed = payload.get("observed")
    if isinstance(observed, dict) and observed.get("exists"):
        raise ValidationError(f"Anki already has a deck called {observed.get('deck')}.")
    return _keep_read(out, payload)


def _create_apply(client, payload, _state):
    return {"deck": payload["deck"], "deck_id": client.create_deck(payload["deck"])}


def _create_inverse(client, _before, result):
    now = _deck_contents(client, result["deck"])
    if not now.get("exists"):
        return
    if now.get("cards") or now.get("subdecks"):
        raise ValueError(f"the deck {now['deck']} has cards or subdecks in it now, so "
                         "WIMI does not delete it.")
    client.delete_decks([now["deck"]])


def _create_reconcile(client, payload):
    names = client.deck_names_and_ids()
    spelled = _deck_exists(names, payload["deck"])
    if spelled is None:
        return None
    return {"deck": spelled, "deck_id": names[spelled]}


CREATE_DECK = Op(
    name="anki.create_deck", target_kind="anki_deck", title="Create a deck in Anki",
    validate=_create_validate,
    describe=lambda db, p: {"sentence": f"Create the deck {p['deck']} in Anki.",
                            "fields": [{"key": "deck", "label": "Deck", "value": p["deck"],
                                        "kind": "text", "editable": False}]},
    marks=lambda db, p, r: [("anki_deck", int(r["deck_id"]), None)]
    if isinstance((r or {}).get("deck_id"), int) else [],
    remote=RemoteSpec(read=lambda client, p: _deck_contents(client, p["deck"]),
                      apply=_create_apply,
                      read_back=lambda client, p, r: _deck_contents(client, p["deck"]),
                      inverse=_create_inverse, reconcile=_create_reconcile))


def _rename_state(client, payload) -> Dict[str, Any]:
    names = client.deck_names()
    return {"exists": _deck_exists(names, payload["deck"]) is not None,
            "new_exists": _deck_exists(names, payload["new_name"]) is not None}


def _rename_validate(_db, payload):
    out = {"deck": _deck_name(payload.get("deck")),
           "new_name": _deck_name(payload.get("new_name"), "new deck")}
    if out["deck"] == out["new_name"]:
        raise ValidationError("The new name is the deck's name already.")
    observed = payload.get("observed")
    if isinstance(observed, dict):
        if not observed.get("exists"):
            raise ValidationError(f"Anki has no deck called {out['deck']}.")
        if observed.get("new_exists"):
            raise ValidationError(f"Anki already has a deck called {out['new_name']}.")
    return _keep_read(out, payload)


def _rename_apply(client, payload, _state):
    made = client.rename_deck(payload["deck"], payload["new_name"])
    deck_id = made.get("id")
    try:
        deck_id = int(deck_id)
    except (TypeError, ValueError):
        deck_id = None
    return {"deck": payload["deck"], "new_name": made.get("name") or payload["new_name"],
            "deck_id": deck_id}


def _rename_reconcile(client, payload):
    names = client.deck_names_and_ids()
    old = _deck_exists(names, payload["deck"])
    new = _deck_exists(names, payload["new_name"])
    if old is not None or new is None:
        return None
    return {"deck": payload["deck"], "new_name": new, "deck_id": names[new]}


RENAME_DECK = Op(
    name="anki.rename_deck", target_kind="anki_deck", title="Rename a deck in Anki",
    validate=_rename_validate,
    describe=lambda db, p: {
        "sentence": f"Rename the deck {p['deck']} to {p['new_name']} in Anki "
                    "(its subdecks move with it).",
        "fields": [{"key": "deck", "label": "Deck", "value": p["deck"], "kind": "text",
                    "editable": False},
                   {"key": "new_name", "label": "New name", "value": p["new_name"],
                    "kind": "text", "editable": False}]},
    marks=lambda db, p, r: [("anki_deck", int(r["deck_id"]), "name")]
    if isinstance((r or {}).get("deck_id"), int) else [],
    remote=RemoteSpec(read=_rename_state, apply=_rename_apply,
                      read_back=lambda client, p, r: _rename_state(client, p),
                      inverse=lambda client, before, r: client.rename_deck(
                          r["new_name"], r["deck"]),
                      reconcile=_rename_reconcile))


def _delete_validate(_db, payload):
    out = {"deck": _deck_name(payload.get("deck"))}
    observed = payload.get("observed")
    if isinstance(observed, dict) and not observed.get("exists"):
        raise ValidationError(f"Anki has no deck called {out['deck']}.")
    if isinstance(observed, dict) and observed.get("deck") == "Default":
        raise ValidationError("Anki keeps its Default deck; it cannot be deleted.")
    return _keep_read(out, payload)


def _delete_describe(_db, payload):
    observed = payload.get("observed") or {}
    deck = observed.get("deck") or payload["deck"]
    cards = int(observed.get("cards") or 0)
    subs = observed.get("subdecks") or []
    sentence = f"Delete the deck {deck} in Anki"
    if subs:
        sentence += f" with its {_plural(len(subs), 'subdeck')}"
    sentence += (f", and every card in it ({_plural(cards, 'card')}) with its review "
                 "history." if cards else ". It holds no cards.")
    fields = [{"key": "deck", "label": "Deck", "value": deck, "kind": "text",
               "editable": False},
              {"key": "cards", "label": "Cards deleted with it", "value": f"{cards:,}",
               "kind": "number", "editable": False}]
    if subs:
        fields.append({"key": "subdecks", "label": "Subdecks deleted with it",
                       "value": ", ".join(subs), "kind": "text", "editable": False})
    return {"sentence": sentence, "fields": fields}


def _delete_apply(client, payload, state):
    deck = state.get("deck") or payload["deck"]
    client.delete_decks([deck])
    return {"deck": deck, "cards": state.get("cards") or 0,
            "subdecks": state.get("subdecks") or []}


def _delete_reconcile(client, payload):
    if _deck_exists(client.deck_names(), payload["deck"]) is not None:
        return None
    observed = payload.get("observed") or {}
    return {"deck": observed.get("deck") or payload["deck"],
            "cards": observed.get("cards") or 0, "subdecks": observed.get("subdecks") or []}


DELETE_DECK = Op(
    name="anki.delete_deck", target_kind="anki_deck", title="Delete a deck in Anki",
    asks_why=proposal_ops.ASK_REMOVAL,
    validate=_delete_validate, describe=_delete_describe,
    marks=lambda db, p, r: [], asks_first=True,
    remote=RemoteSpec(read=lambda client, p: _deck_contents(client, p["deck"]),
                      apply=_delete_apply,
                      read_back=lambda client, p, r: {
                          "exists": _deck_exists(client.deck_names(), p["deck"]) is not None},
                      reconcile=_delete_reconcile))


# -- the verdict on an entry's card (a WIMI change, Q14) -----------------------------

def _verdict_value(payload) -> Optional[str]:
    verdict = payload.get("verdict")
    if verdict in (None, "", "none", "clear"):
        return None
    if verdict not in VERDICTS:
        raise ValidationError(
            "The verdict is 'confirmed' (the card is for this mistake), "
            "'not_for_entry' (set aside for this entry) or 'none' (clear it).")
    return verdict


def _verdict_now(db, entry_id: int, card_id: int) -> Optional[str]:
    try:
        return db.anki_get_verdicts(entry_id).get(card_id)
    except AnkiDataError as exc:
        raise ValidationError(str(exc)) from None


def _verdict_validate(db, payload):
    entry_id = _ids(payload, "entry_id", "entry")[0]
    card_id = _ids(payload, "card_id", "card")[0]
    verdict = _verdict_value(payload)
    try:
        cards = db.anki_entry_card_ids(entry_id)
    except AnkiDataError as exc:
        raise ValidationError(str(exc)) from None
    if card_id not in cards:
        raise ValidationError(
            f"Card {card_id} is not one of entry {entry_id}'s matched cards. Read "
            "them with anki_entry_cards.")
    if _verdict_now(db, entry_id, card_id) == verdict:
        raise ValidationError("Nothing was changed: the card has that verdict already.")
    return {"entry_id": entry_id, "card_id": card_id, "verdict": verdict}


_VERDICT_WORDS = {
    "confirmed": "is for this mistake (shown first)",
    "not_for_entry": "is not for this mistake (set aside for this entry)",
    None: "has no verdict (cleared)",
}


def _verdict_apply(db, payload, _dep):
    db.anki_set_verdict(payload["entry_id"], payload["card_id"], payload["verdict"])
    return {"entry_id": payload["entry_id"], "card_id": payload["card_id"],
            "verdict": payload["verdict"]}


def _verdict_state(db, payload, _result=None) -> str:
    return digest("anki.verdict", payload["entry_id"], payload["card_id"],
                  _verdict_now(db, payload["entry_id"], payload["card_id"]))


SET_VERDICT = Op(
    name="anki.set_card_verdict", target_kind="anki_verdict",
    title="Say whether an Anki card is for a mistake",
    target_key="entry_id",
    validate=_verdict_validate,
    describe=lambda db, p: {
        "sentence": f"Say that Anki card {p['card_id']} {_VERDICT_WORDS[p['verdict']]} "
                    f"on entry {p['entry_id']}.",
        "fields": [{"key": "verdict", "label": "Verdict",
                    "value": p["verdict"] or "none", "kind": "text", "editable": False}]},
    fingerprint=lambda db, p: _verdict_state(db, p),
    capture=lambda db, p: {"verdict": _verdict_now(db, p["entry_id"], p["card_id"])},
    apply=_verdict_apply,
    applied_state=_verdict_state,
    inverse=lambda db, before, r: db.anki_set_verdict(
        r["entry_id"], r["card_id"], (before or {}).get("verdict")),
    marks=lambda db, p, r: [("anki_verdict", p["entry_id"], str(p["card_id"]))])


ANKI_OPERATIONS = (SUSPEND.op(), UNSUSPEND.op(), MOVE.op(), TAG_NOTES, CREATE_DECK,
                   RENAME_DECK, DELETE_DECK, SET_VERDICT)


def register_all() -> None:
    """Register Wave 3's Anki operations. Idempotent."""
    for op in ANKI_OPERATIONS:
        proposal_ops.register(op)


def unregister_all() -> None:
    for op in ANKI_OPERATIONS:
        proposal_ops.unregister(op.name)
