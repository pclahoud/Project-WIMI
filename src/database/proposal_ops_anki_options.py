"""The assistant's changes to deck options, scheduling and note types in Anki
(#1203 Wave 5).

Plan: ``docs/planning/ASSISTANT_ANKI_PLAN.md``, *Design 2, 5 and 10* and
*Wave 5*. Every operation here is REMOTE (``Op.remote``, Wave 1): it changes
the student's Anki collection through AnkiConnect on the ``wimi-anki``
worker, never inside a SQLite transaction. ``validate``, ``describe`` and
``marks`` read only the payload, whose ``observed`` is what the tool read
from Anki before filing. The shared helpers and the ``WIMI::assistant`` tag
rule are Wave 3's (``database.proposal_ops_anki``).

**Deck options (owner's Q3, "Everything", FSRS parameters included).**

* ``anki.set_deck_options`` -- any key of the deck's preset, by dotted path
  (``new.delays``, ``lapse.delays``, ``fsrsWeights``, ``desiredRetention``).
  WIMI writes the whole preset back with the changed keys set
  (read-modify-write), so it does not depend on whether the add-on merges or
  replaces a saved preset. Undo puts back the keys it changed, only while
  they still read as it left them.
* **A preset other decks share asks first (Q2) and the student chooses on
  the card (Q4)**: "this deck only", chosen by default, clones the preset,
  gives the deck the clone and changes the clone; "every deck using these
  options" changes the shared preset. Both are undoable: the clone route's
  Undo gives the deck its old preset back and removes the clone while no
  deck uses it.
* ``anki.set_deck_options_rescheduling`` -- a change to the preset's FSRS
  settings that also has Anki reschedule every card using it. Always asks
  first and cannot be undone from WIMI (Q3, Q1). It is a second operation,
  not a predicate on the first, because whether WIMI can undo a change is a
  property of the operation (``RemoteSpec.inverse``, which the card reads).
  **It is made through AnkiConnect's API v1** (owner, #1203 comment 16652,
  "Use the new call"): one ``deckPresets.update`` carrying the settings and
  ``rescheduleFsrs: true``. Version 6's ``saveDeckConfig`` never reschedules
  (machine B measured AnkiConnect 25.11.9.0, comment 16625; the source says
  the same at 26.12.7.0), and Anki reschedules only the presets whose FSRS
  parameters, desired retention or easy days change *in the same update*
  (``rslib/src/deckconfig/update.rs``), so a settings save followed by a
  separate reschedule call would reschedule nothing. Its settings are
  therefore named as API v1 names them (:data:`PRESET_SETTINGS`), at least
  one of them :data:`RESCHEDULING_SETTINGS`. It is refused, with a sentence,
  on an add-on without API v1 (:data:`RESCHEDULE_TOO_OLD_MESSAGE`), when FSRS
  is off (:data:`FSRS_OFF_MESSAGE`), and when Anki answers
  ``unsupportedCapability`` (``app.anki.client``'s
  ``FSRS_RESCHEDULE_UNSUPPORTED_MESSAGE``). A shared preset's "this deck
  only" still clones through version 6 first.

**Scheduling (owner's Q5, "Options A and C").** ``anki.forget_cards`` (reset
to new), ``anki.set_due_date``, ``anki.relearn_cards`` and
``anki.set_ease_factors``. Each always asks first and cannot be undone from
WIMI (Q1). Each tags the notes of the cards it changed ``WIMI::assistant``
by Wave 3's rule (R2-Q3: "rescheduled or reset"). Setting ease changes SM-2
ease only, not FSRS difficulty, and its card says so.

**Note types (owner's Q6, "Everything", removals included).**

* ``anki.edit_note_type`` -- one edit per change: add, rename or move a
  field, or set its description, font or size; replace templates or the
  styling, add, rename or move a template, find and replace in templates and
  styling. Templates and styling are code that runs in Anki's reviewer and
  are written as given (R4, accepted with Q6). An edit to templates or
  styling asks first when more than :data:`ASK_FIRST_ABOVE` notes use the
  note type (Q2). Undo is each edit's reverse; an added field is removed
  only while every note's value for it is empty, and an added template only
  while none of its cards has been reviewed.
* ``anki.create_note_type`` -- made at once and undoable where the add-on
  has API v1 (``noteTypes.deleteUnused`` while no note uses it, *Design,
  10*); ``anki.create_note_type_without_undo`` is the same change on an
  add-on without v1, which asks first and cannot be undone (Q1).
* ``anki.remove_note_type_part`` -- remove a field (its text goes from every
  note) or a template (its cards are deleted). Asks first; no undo.
* ``anki.delete_note_type`` -- API v1 only: ``deleteNotes`` of every note of
  the type, then ``noteTypes.deleteUnused``, as Anki's own *Manage Note
  Types, Delete* does. Asks first; no undo. Notes deleted but the type
  refused is recorded applied with ``partial``.

The ``RemoteSpec`` callables take an ``AnkiConnectClient`` and plain data
and never touch the database; nothing here imports the app package.
"""
from __future__ import annotations

import copy
import json
import re
from typing import Any, Dict, Iterable, List, Optional

from . import proposal_ops
from .exceptions import ValidationError
from .proposal_ops import Op, RemoteSpec, remote_digest
from .proposal_ops_anki import (
    ASK_FIRST_ABOVE, _decks_text, _deck_name, _held, _id_text, _ids, _items_done,
    _keep_read, _plural, tag_notes_as_assistant,
)

__all__ = [
    "ANKICONNECT_MINIMUM", "ANKICONNECT_UPDATE_HOW",
    "ANKI_OPTION_OPERATIONS", "EASE_RANGE", "EVERY_DECK", "FSRS_OFF_MESSAGE",
    "INTERNAL_KEYS", "NOTE_TYPE_EDITS", "PRESET_SETTINGS", "RESCHEDULE_KEY",
    "RESCHEDULE_TOO_OLD_MESSAGE", "RESCHEDULE_V1_METHODS", "RESCHEDULING_SETTINGS",
    "SETS_EASE_NOTE", "THIS_DECK",
    "can_reschedule", "flatten_options", "note_type_search", "register_all", "unregister_all",
]

#: The two answers to "which decks does this change?" on a shared preset (Q4).
THIS_DECK = "this_deck"
EVERY_DECK = "every_deck"

#: The preset key Wave 5 guessed would make Anki reschedule every card
#: (Wave 5 departure 3). **No released AnkiConnect reads it**: machine B
#: saved it on 25.11.9.0 and no card moved (#1203 comment 16625), and
#: 26.12.7.0's source has no such key (comment 16652). It is now refused in
#: a change, so WIMI never writes it into a preset; rescheduling is asked
#: for with the tool's ``reschedule`` and made through API v1.
RESCHEDULE_KEY = "reschedule"

#: API v1's names for a preset's settings (``PresetSettings`` in
#: AnkiConnect 26.12.7.0's ``API_V1.md``): what a rescheduling change names.
PRESET_SETTINGS = frozenset({
    "learnStepsMinutes", "relearnStepsMinutes", "fsrsParameters4", "fsrsParameters5",
    "fsrsParameters6", "newPerDay", "reviewsPerDay", "leechThreshold",
    "answerTimeLimitSeconds", "maximumIntervalDays", "minimumLapseIntervalDays",
    "graduatingGoodDays", "graduatingEasyDays", "initialEase", "easyMultiplier",
    "hardMultiplier", "lapseMultiplier", "intervalMultiplier", "desiredRetention",
    "historicalRetention", "newInsertOrder", "newGatherOrder", "newSortOrder",
    "reviewOrder", "newMix", "dayLearningMix", "leechAction", "questionAction",
    "answerAction", "easyDaysPercentages", "ignoreReviewsBefore", "parameterSearch",
    "questionDisplaySeconds", "answerDisplaySeconds", "disableAutoplay", "showTimer",
    "stopTimerOnAnswer", "waitForAudio", "skipQuestionOnAnswerReplay", "buryNew",
    "buryReviews", "buryDayLearning", "newPerDayMinimum",
})

#: The settings whose change makes Anki reschedule (``update.rs``: FSRS
#: parameters, desired retention, and easy days when rescheduling is asked
#: for). A rescheduling change with none of them would reschedule nothing.
RESCHEDULING_SETTINGS = frozenset({
    "desiredRetention", "fsrsParameters4", "fsrsParameters5", "fsrsParameters6",
    "easyDaysPercentages"})

#: The oldest AnkiConnect release that can reschedule cards on an options
#: change: API v1 first ships in 26.10.11.0 (#1203 comment 16652). The add-on
#: reports no release number anywhere (legacy ``version`` answers its API
#: version, 6 on every current release; ``api.describe`` gives apiMajor and
#: ankiVersion only), so WIMI checks for the methods below, never a number
#: (owner, #1203 comment 16706).
ANKICONNECT_MINIMUM = "AnkiConnect 26.10.11 or newer"

#: How a student updates AnkiConnect. "Tools" and "Add-ons" are Anki's own
#: words (``qt-accel-tools``, ``qt-misc-addons``); the add-ons window's
#: update button is ``addons_check_for_updates``.
ANKICONNECT_UPDATE_HOW = (
    "in Anki, choose Tools, Add-ons, select AnkiConnect, press Check for "
    "Updates, then restart Anki")

#: An add-on without API v1 (#1203 comment 16652): nothing can reschedule.
RESCHEDULE_TOO_OLD_MESSAGE = (
    "The student's AnkiConnect cannot reschedule cards: that needs "
    f"{ANKICONNECT_MINIMUM}, which has API v1. To update it, "
    f"{ANKICONNECT_UPDATE_HOW}. Or they can change the options and "
    "reschedule in Anki's own deck options.")

#: The API v1 methods a rescheduling change calls; ``api.describe`` must
#: list each as available (``app.anki.client.V1_METHODS`` allows them).
RESCHEDULE_V1_METHODS = ("collection.get", "deckPresets.get", "deckPresets.update",
                         "operations.get")


def can_reschedule(v1_methods: Optional[Iterable[str]]) -> bool:
    """Whether an add-on whose ``api.describe`` listed ``v1_methods`` (None:
    no API v1) offers every method rescheduling calls. This is WIMI's
    minimum AnkiConnect check (#1203 comment 16706): a capability, since the
    add-on's release cannot be read."""
    if v1_methods is None:
        return False
    listed = set(v1_methods)
    return all(m in listed for m in RESCHEDULE_V1_METHODS)

#: FSRS is off for the collection: Anki reschedules with FSRS only.
FSRS_OFF_MESSAGE = (
    "FSRS is off in the student's Anki, and Anki reschedules cards on an "
    "options change only with FSRS. Turn FSRS on in Anki's deck options "
    "first, or make the change without rescheduling.")

#: Keys of a preset that are Anki's bookkeeping, not options.
INTERNAL_KEYS = frozenset({"id", "mod", "usn", "dyn"})

#: SM-2 ease in permille: Anki's own floor is 130%.
EASE_RANGE = (1300, 10_000)

#: What a set-ease card says (plan, *Design 5*).
SETS_EASE_NOTE = ("This changes SM-2 ease only, not FSRS difficulty, so it does "
                  "nothing in a deck that uses FSRS.")

_DAYS = re.compile(r"^(\d{1,5})(?:-(\d{1,5}))?(!?)$")


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(", ", ": "))


def _rounded(value: Any) -> Any:
    """``value`` with every float cut to 6 significant digits, lists and
    objects walked. Anki stores desired retention as a 32-bit float, so a
    preset read back says 0.8999999761581421 for 0.9 (machine B, #1203
    comment 16704); a card row shows 0.9."""
    if isinstance(value, float):
        return float(f"{value:.6g}")
    if isinstance(value, list):
        return [_rounded(v) for v in value]
    if isinstance(value, dict):
        return {k: _rounded(v) for k, v in value.items()}
    return value


def _shown(value: Any) -> str:
    """A value as a card row shows it (:func:`_rounded`, then JSON)."""
    return _dumps(_rounded(value))


def _sentence_cap(text: str) -> str:
    return text[:1].upper() + text[1:]


# -- deck options ------------------------------------------------------------------

def flatten_options(changes: Any, prefix: str = "") -> Dict[str, Any]:
    """``{"new": {"delays": [1, 10]}}`` as ``{"new.delays": [1, 10]}``; a key
    already dotted is kept. A list is a value, never walked into."""
    if not isinstance(changes, dict):
        raise ValidationError(
            "Give the options to change as an object, for example "
            '{"new.delays": [1, 10]} or {"new": {"delays": [1, 10]}}.')
    out: Dict[str, Any] = {}
    for key, value in changes.items():
        key = str(key).strip()
        if not key:
            raise ValidationError("An option's name is blank.")
        path = f"{prefix}.{key}" if prefix else key
        if isinstance(value, dict):
            out.update(flatten_options(value, path))
        else:
            out[path] = value
    return out


_MISSING = object()


def _get_path(config: Any, path: str) -> Any:
    node = config
    for part in path.split("."):
        if not isinstance(node, dict) or part not in node:
            return _MISSING
        node = node[part]
    return node


def _set_path(config: dict, path: str, value: Any) -> None:
    parts = path.split(".")
    node = config
    for part in parts[:-1]:
        node = node[part]
    node[parts[-1]] = copy.deepcopy(value)


def _kind(value: Any) -> str:
    if isinstance(value, bool):
        return "true or false"
    if isinstance(value, (int, float)):
        return "a number"
    if isinstance(value, str):
        return "text"
    if isinstance(value, list):
        return "a list"
    if value is None:
        return "empty"
    return "an object"


def _check_value(path: str, old: Any, new: Any) -> None:
    """A new value must be the same kind as the one Anki holds: a typo that
    turned a number into text would otherwise be saved into the preset."""
    if isinstance(new, dict):
        raise ValidationError(f"{path} is given as an object; name its keys instead.")
    if old is None:
        return
    if _kind(old) != _kind(new):
        raise ValidationError(
            f"{path} is {_kind(old)} in Anki, so it cannot be set to {_kind(new)} "
            f"({_dumps(new)}).")
    if isinstance(old, list) and old:
        want = _kind(old[0])
        bad = [v for v in new if _kind(v) != want]
        if bad:
            raise ValidationError(f"{path} holds only {_KINDS.get(want, want)}, and "
                                  f"{_dumps(bad[0])} is not {want}.")


_KINDS = {"a number": "numbers", "text": "text", "true or false": "true or false",
          "a list": "lists", "an object": "objects"}


def _decks_using(client, preset_id: Any) -> List[str]:
    """Every deck whose preset is ``preset_id``, by ``getDeckConfig`` per deck."""
    names = client.deck_names()
    out: List[str] = []
    for start in range(0, len(names), 100):
        chunk = names[start:start + 100]
        answers = client.multi([{"action": "getDeckConfig", "params": {"deck": n}}
                                for n in chunk])
        for name, other in zip(chunk, answers):
            if isinstance(other, dict) and other.get("id") == preset_id:
                out.append(name)
    return out


def _options_state(client, payload: Dict[str, Any], *, sharing: bool = True) -> Dict[str, Any]:
    """The deck's preset and the values of the keys the change sets. With
    ``sharing``, also every deck using the preset: a change filed while the
    preset was not shared is out of date once it is, and the other way. The
    read-back leaves it out, so a deck adopting WIMI's copy of the options
    since does not stop the Undo (which then keeps the copy for that deck)."""
    deck = payload["deck"]
    preset = client.deck_config(deck)
    if preset is None:
        return {"exists": False, "deck": deck}
    try:
        paths = list(flatten_options(payload.get("changes") or {}))
    except ValidationError as exc:  # a read refuses with ValueError (propose_remote)
        raise ValueError(str(exc)) from None
    values = {}
    missing = []
    for path in paths:
        value = _get_path(preset, path)
        if value is _MISSING:
            missing.append(path)
        else:
            values[path] = value
    return {"exists": True, "deck": deck, "preset_id": preset.get("id"),
            "preset_name": preset.get("name"),
            "decks_using_it": (sorted(_decks_using(client, preset.get("id")))
                               if sharing else None),
            "values": values, "missing": missing, "config": preset}


def _options_digest(state: Any) -> str:
    """The preset, the decks using it and the values of the keys this change
    sets, never the rest of the preset: a change is out of date when what it
    changes moved, not when another option did."""
    if not isinstance(state, dict) or not state.get("exists"):
        return remote_digest(state)
    return remote_digest({"preset_id": state.get("preset_id"),
                          "decks_using_it": sorted(state.get("decks_using_it") or []),
                          "values": state.get("values") or {}})


def _shared(observed: Any) -> bool:
    return isinstance(observed, dict) and len(observed.get("decks_using_it") or []) > 1


class _DeckOptions:
    """``anki.set_deck_options``; :class:`_ReschedulingOptions` is its twin."""

    rescheduling = False

    def __init__(self, name: str, title: str):
        self.name = name
        self.title = title

    def validate(self, _db, payload: Dict[str, Any]) -> Dict[str, Any]:
        deck = _deck_name(payload.get("deck"))
        changes = flatten_options(payload.get("changes"))
        if not changes:
            raise ValidationError("Name at least one option to change.")
        for path in changes:
            if path.split(".")[0] in INTERNAL_KEYS:
                raise ValidationError(f"{path} is Anki's own bookkeeping, not an option.")
            if any(not part for part in path.split(".")):
                raise ValidationError(f"{path!r} is not an option's name.")
        scope = payload.get("scope") or THIS_DECK
        if scope not in (THIS_DECK, EVERY_DECK):
            raise ValidationError(
                f"Which decks it changes is {THIS_DECK!r} (only this deck) or "
                f"{EVERY_DECK!r} (every deck using these options).")
        if RESCHEDULE_KEY in changes:
            raise ValidationError(
                f"{RESCHEDULE_KEY} is not a deck option Anki reads. To reschedule "
                "every card, ask for the change with reschedule set to true: it is "
                "its own change, made through AnkiConnect's API v1, and it asks "
                "the student first.")
        self._check_names(changes)
        out = {"deck": deck, "changes": changes, "scope": scope}
        observed = payload.get("observed")
        if isinstance(observed, dict):
            if not observed.get("exists"):
                raise ValidationError(f"Anki has no deck called {deck}.")
            if observed.get("missing"):
                raise ValidationError(
                    f"The deck's options have no {observed['missing'][0]}. Read "
                    "them with anki_get_deck_options and use the names there.")
            values = observed.get("values") or {}
            for path, new in changes.items():
                _check_value(path, values.get(path), new)
            self._check_observed(observed)
            if all(values.get(p) == v for p, v in changes.items()):
                raise ValidationError(
                    "Nothing was changed: the options hold these values already.")
        return _keep_read(out, payload)

    def _check_names(self, changes: Dict[str, Any]) -> None:
        """The plain change names version 6's keys; nothing to check here."""

    def _check_observed(self, observed: Dict[str, Any]) -> None:
        """What was read, beyond the values (the rescheduling twin's FSRS)."""

    def asks_first(self, _db, payload: Dict[str, Any]) -> bool:
        return self.rescheduling or _shared(payload.get("observed"))

    def describe(self, _db, payload: Dict[str, Any]) -> Dict[str, Any]:
        observed = payload.get("observed") or {}
        deck = payload["deck"]
        preset = observed.get("preset_name") or "its options"
        values = observed.get("values") or {}
        n = len(payload["changes"])
        sentence = (f"Change {_plural(n, 'option')} of the deck options "
                    f"{preset!r} that {deck} uses in Anki.")
        fields = [{"key": f"option:{path}", "label": path,
                   "value": f"{_shown(values.get(path))} → {_shown(new)}",
                   "kind": "text", "editable": False}
                  for path, new in payload["changes"].items()]
        if _shared(observed):
            others = [d for d in observed.get("decks_using_it") or [] if d != deck]
            sentence += (f" These options are shared with {_plural(len(others), 'other deck')}"
                         f"{_decks_text(others)}, so WIMI asks you first and you "
                         "choose which decks it changes.")
            fields.append({
                "key": "scope", "label": "Which decks does this change?",
                "value": payload.get("scope") or THIS_DECK, "kind": "choice",
                "editable": True, "options": [
                    {"value": THIS_DECK, "label": (
                        f"Only {deck}: it gets its own copy of these options")},
                    {"value": EVERY_DECK, "label": (
                        f"Every deck using these options "
                        f"({len(observed.get('decks_using_it') or [])} decks)")}]})
            fields.append({"key": "decks_using_it", "label": "Decks using these options",
                           "value": ", ".join(observed.get("decks_using_it") or []),
                           "kind": "text", "editable": False})
        if self.rescheduling:
            sentence += (" Anki then reschedules every card that uses these "
                         "options with FSRS, which WIMI cannot undo.")
        return {"sentence": sentence, "fields": fields}

    def marks(self, _db, payload, result) -> list:
        preset = (result or {}).get("preset_id")
        if not isinstance(preset, int) or isinstance(preset, bool):
            return []
        return [("anki_preset", preset, path) for path in payload.get("changes") or {}]

    # -- the worker --

    def read(self, client, payload):
        return _options_state(client, payload)

    def apply(self, client, payload, state):
        deck = payload["deck"]
        changes = payload["changes"]
        source = state["preset_id"]
        clone = None
        if _shared(state) and (payload.get("scope") or THIS_DECK) == THIS_DECK:
            name = f"{state.get('preset_name') or 'Options'} ({deck})"
            clone = client.clone_deck_config_id(name, source)
            if clone is None:
                raise ValueError("Anki could not copy the deck's options.")
            if not client.set_deck_config_id([deck], clone):
                client.remove_deck_config_id(clone)
                raise ValueError(f"Anki would not give {deck} its own copy of the options.")
            config = client.deck_config(deck)
            if not isinstance(config, dict) or config.get("id") != clone:
                raise ValueError(f"Anki did not give {deck} its own copy of the options.")
        else:
            config = state["config"]
        written = copy.deepcopy(config)
        for path, value in changes.items():
            _set_path(written, path, value)
        if not client.save_deck_config(written):
            if clone is not None:  # leave the deck as it was
                client.set_deck_config_id([deck], source)
                client.remove_deck_config_id(clone)
            raise ValueError("Anki refused to save the deck options.")
        decks = [deck] if clone is not None else list(state.get("decks_using_it") or [deck])
        return {"deck": deck, "preset_id": clone if clone is not None else source,
                "cloned_from": source if clone is not None else None,
                "changed": dict(changes),
                "previous": {p: (state.get("values") or {}).get(p) for p in changes},
                "decks": decks}

    def read_back(self, client, payload, _result):
        return _options_state(client, payload, sharing=False)

    def inverse(self, client, _before, result):
        deck = result["deck"]
        if result.get("cloned_from") is not None:
            if not client.set_deck_config_id([deck], result["cloned_from"]):
                raise ValueError(f"Anki would not give {deck} its old options back.")
            if not _decks_using(client, result["preset_id"]):
                client.remove_deck_config_id(result["preset_id"])
            return
        config = client.deck_config(deck)
        if not isinstance(config, dict) or config.get("id") != result["preset_id"]:
            raise ValueError(f"{deck} uses other options now, so WIMI leaves them.")
        written = copy.deepcopy(config)
        for path, value in (result.get("previous") or {}).items():
            _set_path(written, path, value)
        if not client.save_deck_config(written):
            raise ValueError("Anki refused to save the deck options.")

    def reconcile(self, client, payload):
        observed = payload.get("observed") or {}
        now = _options_state(client, payload)
        if not now.get("exists"):
            return None
        changes = payload["changes"]
        if any((now.get("values") or {}).get(p) != v for p, v in changes.items()):
            return None
        cloned = now.get("preset_id") != observed.get("preset_id")
        return {"deck": payload["deck"], "preset_id": now.get("preset_id"),
                "cloned_from": observed.get("preset_id") if cloned else None,
                "changed": dict(changes),
                "previous": {p: (observed.get("values") or {}).get(p) for p in changes},
                "decks": [payload["deck"]] if cloned
                else list(observed.get("decks_using_it") or [])}

    def op(self) -> Op:
        return Op(
            name=self.name, target_kind="anki_preset", title=self.title,
            validate=self.validate, describe=self.describe, marks=self.marks,
            asks_first=self.asks_first, asks_why=proposal_ops.ASK_SHARED_PRESET,
            remote=RemoteSpec(read=self.read, apply=self.apply, read_back=self.read_back,
                              inverse=self.inverse, reconcile=self.reconcile,
                              digest=_options_digest))


def _reschedule_state(client, payload: Dict[str, Any], *, sharing: bool = True,
                      check: bool = True) -> Dict[str, Any]:
    """:func:`_options_state` for a rescheduling change: the preset's id,
    name and sharing from version 6, its settings from API v1's
    ``deckPresets.get`` (the names the change uses), and whether FSRS is on.
    With ``check``, refuses (``ValueError``, which a filing answers as a
    refusal and an apply as failed before anything is sent) an add-on
    without the API v1 methods it needs, and FSRS off."""
    if check:
        listed = client.v1_methods()
        if listed is None:
            raise ValueError(RESCHEDULE_TOO_OLD_MESSAGE)
        absent = [m for m in RESCHEDULE_V1_METHODS if m not in listed]
        if absent:
            raise ValueError(
                "The student's AnkiConnect has API v1 but does not offer "
                f"{', '.join(absent)}, which rescheduling needs. Updating "
                f"AnkiConnect may add it: {ANKICONNECT_UPDATE_HOW}.")
    deck = payload["deck"]
    legacy = client.deck_config(deck)
    if legacy is None:
        return {"exists": False, "deck": deck}
    scheduler = client.collection_scheduler()
    if check and scheduler != "fsrs":
        raise ValueError(FSRS_OFF_MESSAGE)
    settings = client.deck_preset(legacy.get("id"))["settings"]
    names = [str(k) for k in (payload.get("changes") or {})]
    values = {n: settings[n] for n in names if n in settings}
    return {"exists": True, "deck": deck, "preset_id": legacy.get("id"),
            "preset_name": legacy.get("name"),
            "decks_using_it": (sorted(_decks_using(client, legacy.get("id")))
                               if sharing else None),
            "values": values, "missing": [n for n in names if n not in settings],
            "scheduler": scheduler, "available": sorted(settings)}


def _reschedule_digest(state: Any) -> str:
    """:func:`_options_digest` plus whether FSRS is on: a reschedule filed
    with FSRS on is out of date once it is off."""
    if not isinstance(state, dict) or not state.get("exists"):
        return remote_digest(state)
    return remote_digest({"preset_id": state.get("preset_id"),
                          "decks_using_it": sorted(state.get("decks_using_it") or []),
                          "values": state.get("values") or {},
                          "scheduler": state.get("scheduler")})


class _ReschedulingOptions(_DeckOptions):
    """``anki.set_deck_options_rescheduling`` (#1203 comment 16652): one API
    v1 ``deckPresets.update`` with the settings and ``rescheduleFsrs``.
    Asks first, cannot be undone (``inverse=None``, the narrow ``register``
    exception), and never writes :data:`RESCHEDULE_KEY`."""

    rescheduling = True

    def _check_names(self, changes: Dict[str, Any]) -> None:
        for name in changes:
            if name not in PRESET_SETTINGS:
                raise ValidationError(
                    f"{name} is not one of AnkiConnect's API v1 deck preset settings. "
                    "A change that reschedules names its settings as API v1 does, "
                    "for example desiredRetention or fsrsParameters6 "
                    "(anki_get_deck_options lists them as settings_v1).")
        if not RESCHEDULING_SETTINGS & set(changes):
            raise ValidationError(
                "Anki reschedules cards only when the change moves desired "
                "retention, the FSRS parameters or easy days ("
                + ", ".join(sorted(RESCHEDULING_SETTINGS))
                + "), so this change would reschedule nothing. Make it without "
                "rescheduling instead.")

    def _check_observed(self, observed: Dict[str, Any]) -> None:
        if observed.get("scheduler") != "fsrs":
            raise ValidationError(FSRS_OFF_MESSAGE)

    def read(self, client, payload):
        return _reschedule_state(client, payload)

    def read_back(self, client, payload, _result):
        return _reschedule_state(client, payload, sharing=False, check=False)

    def apply(self, client, payload, state):
        deck = payload["deck"]
        changes = payload["changes"]
        source = state["preset_id"]
        clone = None
        if _shared(state) and (payload.get("scope") or THIS_DECK) == THIS_DECK:
            name = f"{state.get('preset_name') or 'Options'} ({deck})"
            clone = client.clone_deck_config_id(name, source)
            if clone is None:
                raise ValueError("Anki could not copy the deck's options.")
            if not client.set_deck_config_id([deck], clone):
                client.remove_deck_config_id(clone)
                raise ValueError(f"Anki would not give {deck} its own copy of the options.")
        try:
            client.update_deck_preset(clone if clone is not None else source,
                                      dict(changes), reschedule_fsrs=True)
        except Exception:
            if clone is not None:  # leave the deck as it was
                client.set_deck_config_id([deck], source)
                client.remove_deck_config_id(clone)
            raise
        decks = [deck] if clone is not None else list(state.get("decks_using_it") or [deck])
        return {"deck": deck, "preset_id": clone if clone is not None else source,
                "cloned_from": source if clone is not None else None,
                "changed": dict(changes), "rescheduled": True,
                "previous": {p: (state.get("values") or {}).get(p) for p in changes},
                "decks": decks}

    def reconcile(self, client, payload):
        observed = payload.get("observed") or {}
        now = _reschedule_state(client, payload, check=False)
        if not now.get("exists"):
            return None
        changes = payload["changes"]
        if any((now.get("values") or {}).get(p) != v for p, v in changes.items()):
            return None
        cloned = now.get("preset_id") != observed.get("preset_id")
        return {"deck": payload["deck"], "preset_id": now.get("preset_id"),
                "cloned_from": observed.get("preset_id") if cloned else None,
                "changed": dict(changes), "rescheduled": True,
                "previous": {p: (observed.get("values") or {}).get(p) for p in changes},
                "decks": [payload["deck"]] if cloned
                else list(observed.get("decks_using_it") or [])}

    def op(self) -> Op:
        return Op(
            name=self.name, target_kind="anki_preset", title=self.title,
            validate=self.validate, describe=self.describe, marks=self.marks,
            asks_first=True, asks_why=proposal_ops.ASK_IRREVERSIBLE,
            remote=RemoteSpec(read=self.read, apply=self.apply, read_back=self.read_back,
                              inverse=None, reconcile=self.reconcile,
                              digest=_reschedule_digest))


SET_OPTIONS = _DeckOptions("anki.set_deck_options", "Change deck options in Anki")
SET_OPTIONS_RESCHEDULING = _ReschedulingOptions(
    "anki.set_deck_options_rescheduling",
    "Change deck options and reschedule every card in Anki")


# -- scheduling ----------------------------------------------------------------------

_SCHEDULE_KEYS = ("type", "queue", "due", "interval", "factor", "reps", "lapses")


def _schedule_state(client, card_ids: List[int]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for cid, info in zip(card_ids, client.cards_info(card_ids)):
        if not info:
            out[str(cid)] = None
            continue
        state = {k: info.get(k) for k in _SCHEDULE_KEYS}
        state.update(note=info.get("note"), deck=info.get("deckName"))
        out[str(cid)] = state
    return out


def _schedule_digest(state: Any) -> str:
    """Each card's scheduling, never its deck or note: a scheduling change is
    out of date when the card was reviewed or rescheduled since."""
    if not isinstance(state, dict):
        return remote_digest(state)
    return remote_digest({cid: (None if s is None else {k: s.get(k) for k in _SCHEDULE_KEYS})
                          for cid, s in state.items()})


def _days(value: Any) -> str:
    text = str(value if value is not None else "").strip()
    match = _DAYS.match(text)
    if not match:
        raise ValidationError(
            "Give the due date as Anki's Set due date does: a number of days "
            "from today (0 is today), a range such as 3-7, and ! at the end to "
            "set the interval to it too.")
    low = int(match.group(1))
    high = int(match.group(2)) if match.group(2) else low
    if high < low:
        raise ValidationError(f"{text} is not a range: the first number is the larger.")
    if high > 36_500:
        raise ValidationError("A due date more than 100 years away is not one to set.")
    return text


def _days_words(days: str) -> str:
    match = _DAYS.match(days)
    low, high = match.group(1), match.group(2)
    if high:
        when = f"between {low} and {high} days from today"
    elif low == "0":
        when = "today"
    else:
        when = f"{_plural(int(low), 'day')} from today"
    return when + (", with the interval set to match" if match.group(3) else "")


def _ease(value: Any) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ValidationError(f"{value!r} is not an ease.") from None
    if isinstance(value, bool) or not EASE_RANGE[0] <= number <= EASE_RANGE[1]:
        raise ValidationError(
            f"Ease is in permille, from {EASE_RANGE[0]} (Anki's floor, 130%) to "
            f"{EASE_RANGE[1]}; {value!r} is not.")
    return number


class _Schedule:
    """One of the four scheduling operations, by its few differences."""

    def __init__(self, name: str, title: str, action: str, *, extra: Optional[str] = None,
                 review_only: bool = False):
        self.name = name
        self.title = title
        self.action = action          # the AnkiConnect action, one card per item
        self.extra = extra            # "days" or "ease", or None
        self.review_only = review_only

    def validate(self, _db, payload: Dict[str, Any]) -> Dict[str, Any]:
        ids = _ids(payload, "card_ids", "card")
        out: Dict[str, Any] = {"card_ids": ids}
        if self.extra == "days":
            out["days"] = _days(payload.get("days"))
        elif self.extra == "ease":
            out["ease"] = _ease(payload.get("ease"))
        observed = payload.get("observed")
        if isinstance(observed, dict):
            missing = [c for c in ids if not observed.get(str(c))]
            if missing:
                raise ValidationError(
                    f"Anki has no card {_id_text(missing)}. Read the cards again "
                    "with anki_find_cards and name ones that exist.")
            if self.review_only:
                not_review = [c for c in ids if observed[str(c)].get("type") != 2]
                if not_review:
                    raise ValidationError(
                        f"Only a card in review can be sent to relearning, and card "
                        f"{_id_text(not_review)} is not in review.")
            if self.extra == "ease" and all(
                    observed[str(c)].get("factor") == out["ease"] for c in ids):
                raise ValidationError(
                    "Nothing was changed: every one of these cards has that ease already.")
        return _keep_read(out, payload)

    def describe(self, _db, payload: Dict[str, Any]) -> Dict[str, Any]:
        ids = payload["card_ids"]
        observed = payload.get("observed") or {}
        where = _decks_text(s.get("deck") for s in observed.values() if isinstance(s, dict))
        cards = _plural(len(ids), "card")
        fields = [{"key": "card_ids", "label": "Cards", "value": _id_text(ids),
                   "kind": "text", "editable": False}]
        if self.name == "anki.forget_cards":
            sentence = (f"Reset {cards}{where} to new in Anki: they lose their "
                        "intervals and come up as new cards.")
        elif self.name == "anki.set_due_date":
            sentence = f"Make {cards}{where} due {_days_words(payload['days'])} in Anki."
            fields.append({"key": "days", "label": "Due in (days)", "value": payload["days"],
                           "kind": "text", "editable": False})
        elif self.name == "anki.relearn_cards":
            sentence = (f"Send {cards}{where} back to relearning in Anki. Anki records "
                        "a failed review on each.")
        else:
            sentence = (f"Set the ease of {cards}{where} to {payload['ease'] / 10:g}% in "
                        f"Anki. {SETS_EASE_NOTE}")
            fields.append({"key": "ease", "label": "Ease (permille)",
                           "value": str(payload["ease"]), "kind": "number",
                           "editable": False})
        sentence += " Each card's note is tagged WIMI::assistant."
        return {"sentence": sentence, "fields": fields}

    def marks(self, _db, _payload, result) -> list:
        return [("anki_card", c, None) for c in (result or {}).get("cards") or []]

    def read(self, client, payload):
        return _schedule_state(client, payload["card_ids"])

    def _params(self, payload, cid) -> dict:
        if self.extra == "days":
            return {"cards": [cid], "days": payload["days"]}
        if self.extra == "ease":
            return {"cards": [cid], "easeFactors": [payload["ease"]]}
        return {"cards": [cid]}

    def apply(self, client, payload, state):
        ids = [c for c in payload["card_ids"] if state.get(str(c))]
        items = _items_done(client, [{"action": self.action,
                                      "params": self._params(payload, c)} for c in ids])
        done, failed = [], []
        for c, item in zip(ids, items):
            refused = item.ok and (item.result is False or item.result == [False])
            if item.ok and not refused:
                done.append(c)
            else:
                failed.append({"card_id": c, "error": item.error or "Anki did not change it"})
        notes = [state[str(c)]["note"] for c in done if state[str(c)].get("note")]
        tags = tag_notes_as_assistant(client, notes, _held(payload, "owned"))
        return {"cards": done, "failed": failed, "partial": bool(failed), **tags}

    def read_back(self, client, payload, _result):
        return _schedule_state(client, payload["card_ids"])

    def op(self) -> Op:
        return Op(
            name=self.name, target_kind="anki_card", title=self.title,
            validate=self.validate, describe=self.describe, marks=self.marks,
            asks_first=True, asks_why=proposal_ops.ASK_IRREVERSIBLE,
            remote=RemoteSpec(read=self.read, apply=self.apply, read_back=self.read_back,
                              touched_cards=lambda p, r: list(p.get("card_ids") or []),
                              digest=_schedule_digest))


FORGET = _Schedule("anki.forget_cards", "Reset cards to new in Anki", "forgetCards")
SET_DUE = _Schedule("anki.set_due_date", "Set cards' due date in Anki", "setDueDate",
                    extra="days")
RELEARN = _Schedule("anki.relearn_cards", "Send cards to relearning in Anki",
                    "relearnCards", review_only=True)
SET_EASE = _Schedule("anki.set_ease_factors", "Set cards' ease in Anki", "setEaseFactors",
                     extra="ease")


# -- note types ----------------------------------------------------------------------

def note_type_search(name: str) -> str:
    """An Anki search for every note of the note type ``name``, quoted so a
    name with spaces stays one term, its search characters escaped."""
    text = str(name)
    for ch in ("\\", '"', "*", "_", ":"):
        text = text.replace(ch, "\\" + ch)
    return f'"note:{text}"'


def _type_name(value: Any, what: str = "note type") -> str:
    name = str(value or "").strip()
    if not name:
        raise ValidationError(f"Give the {what}'s name.")
    if len(name) > 200:
        raise ValidationError(f"The {what}'s name is longer than 200 characters.")
    return name


def _part_name(value: Any, what: str) -> str:
    name = str(value or "").strip()
    if not name:
        raise ValidationError(f"Give the {what}'s name.")
    if len(name) > 200:
        raise ValidationError(f"The {what}'s name is longer than 200 characters.")
    if any(ch in name for ch in ":{}\""):
        raise ValidationError(f"{name!r} cannot be a {what}'s name: it holds : {{ }} or \".")
    return name


def _index(value: Any, what: str) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ValidationError(f"{value!r} is not a position.") from None
    if isinstance(value, bool) or number < 0:
        raise ValidationError(f"The {what}'s position counts from 0; {value!r} is not one.")
    return number


def _code(value: Any, what: str, *, allow_empty: bool = True) -> str:
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise ValidationError(f"Give the {what} as text.")
    if not allow_empty and not value.strip():
        raise ValidationError(f"The {what} is empty.")
    if len(value) > 100_000:
        raise ValidationError(f"The {what} is longer than 100,000 characters.")
    return value


def _structure(client, name: str, *, count_notes: bool = True) -> Dict[str, Any]:
    """A note type as WIMI compares it: its fields (with description, font
    and size), templates and styling, and how many notes use it."""
    if name not in client.model_names():
        return {"exists": False, "note_type": name}
    model = client.find_models_by_name([name])[0]
    state = {
        "exists": True, "note_type": name, "id": model.get("id"),
        "is_cloze": model.get("type") == 1,
        "fields": [{"name": f.get("name"), "description": f.get("description", ""),
                    "font": f.get("font"), "size": f.get("size")}
                   for f in sorted(model.get("flds") or [], key=lambda f: f.get("ord", 0))],
        "templates": [{"name": t.get("name"), "front": t.get("qfmt", ""),
                       "back": t.get("afmt", "")}
                      for t in sorted(model.get("tmpls") or [], key=lambda t: t.get("ord", 0))],
        "css": model.get("css", ""),
    }
    if count_notes:
        state["notes"] = len(client.find_notes(note_type_search(name)))
    return state


def _field_names(state: Dict[str, Any]) -> List[str]:
    return [f["name"] for f in state.get("fields") or []]


def _template_names(state: Dict[str, Any]) -> List[str]:
    return [t["name"] for t in state.get("templates") or []]


def _has_name(names: Iterable[str], name: str) -> Optional[str]:
    for n in names:
        if n.lower() == name.lower():
            return n
    return None


#: The edits ``anki.edit_note_type`` makes, by the part of the note type
#: each changes (what its digest compares).
FIELD_EDITS = ("add_field", "rename_field", "reposition_field", "field_description",
               "field_font", "field_font_size")
TEMPLATE_EDITS = ("set_templates", "set_styling", "add_template", "rename_template",
                  "reposition_template", "find_replace")
NOTE_TYPE_EDITS = FIELD_EDITS + TEMPLATE_EDITS


def _type_digest(state: Any) -> str:
    """The note type's structure, never how many notes use it: a student
    adding a note does not make a change to the type out of date. An edit
    compares only the part it changes (``group``)."""
    if not isinstance(state, dict) or not state.get("exists"):
        return remote_digest(state)
    group = state.get("group")
    keys = {"fields": ("id", "fields"), "templates": ("id", "templates", "css")}.get(
        group, ("id", "fields", "templates", "css"))
    return remote_digest({k: state.get(k) for k in keys})


def _edit_args(edit: str, payload: Dict[str, Any], observed: Optional[dict]) -> Dict[str, Any]:
    """The arguments one edit needs, checked against ``observed`` when the
    tool has read the note type."""
    fields = _field_names(observed) if observed else None
    templates = _template_names(observed) if observed else None
    out: Dict[str, Any] = {}

    def field_exists(key="field"):
        name = _part_name(payload.get(key), "field")
        if fields is not None:
            found = _has_name(fields, name)
            if found is None:
                raise ValidationError(f"The note type has no field {name}.")
            name = found
        out[key] = name
        return name

    def template_exists(key="template"):
        name = _part_name(payload.get(key), "template")
        if templates is not None:
            found = _has_name(templates, name)
            if found is None:
                raise ValidationError(f"The note type has no template {name}.")
            name = found
        out[key] = name
        return name

    def new_name(names, what):
        name = _part_name(payload.get("new_name"), what)
        if names is not None and _has_name(names, name) is not None:
            raise ValidationError(f"The note type already has a {what} called {name}.")
        out["new_name"] = name

    def position(names, what):
        index = _index(payload.get("index"), what)
        if names is not None and index >= len(names):
            raise ValidationError(
                f"The note type has {_plural(len(names), what)}, so the last position "
                f"is {len(names) - 1}.")
        out["index"] = index

    if edit == "add_field":
        name = _part_name(payload.get("field"), "field")
        if fields is not None and _has_name(fields, name) is not None:
            raise ValidationError(f"The note type already has a field called {name}.")
        out["field"] = name
        if payload.get("index") is not None:
            index = _index(payload.get("index"), "field")
            if fields is not None and index > len(fields):
                raise ValidationError(f"The position is past the end ({len(fields)}).")
            out["index"] = index
    elif edit == "rename_field":
        field_exists()
        new_name(fields, "field")
    elif edit == "reposition_field":
        name = field_exists()
        position(fields, "field")
        if fields is not None and fields.index(name) == out["index"]:
            raise ValidationError(f"Nothing was changed: {name} is in that position already.")
    elif edit == "field_description":
        field_exists()
        out["description"] = _code(payload.get("description"), "description")
        if len(out["description"]) > 2_000:
            raise ValidationError("The description is longer than 2,000 characters.")
    elif edit == "field_font":
        field_exists()
        font = str(payload.get("font") or "").strip()
        if not font or len(font) > 100:
            raise ValidationError("Give the font's name.")
        out["font"] = font
    elif edit == "field_font_size":
        field_exists()
        try:
            size = int(payload.get("size"))
        except (TypeError, ValueError):
            raise ValidationError("Give the font size as a number.") from None
        if isinstance(payload.get("size"), bool) or not 6 <= size <= 200:
            raise ValidationError("A font size is from 6 to 200.")
        out["size"] = size
    elif edit == "set_templates":
        given = payload.get("templates")
        if not isinstance(given, dict) or not given:
            raise ValidationError(
                'Give the templates to change as {"Card 1": {"Front": "...", '
                '"Back": "..."}}.')
        checked: Dict[str, Dict[str, str]] = {}
        for name, sides in given.items():
            name = _part_name(name, "template")
            if templates is not None:
                found = _has_name(templates, name)
                if found is None:
                    raise ValidationError(f"The note type has no template {name}.")
                name = found
            if not isinstance(sides, dict) or not sides or any(
                    side not in ("Front", "Back") for side in sides):
                raise ValidationError(f"Give {name}'s Front, Back or both.")
            checked[name] = {side: _code(text, f"{name}'s {side}", allow_empty=False)
                             for side, text in sides.items()}
        out["templates"] = checked
    elif edit == "set_styling":
        out["css"] = _code(payload.get("css"), "styling")
    elif edit == "add_template":
        name = _part_name(payload.get("template"), "template")
        if templates is not None and _has_name(templates, name) is not None:
            raise ValidationError(f"The note type already has a template called {name}.")
        out["template"] = name
        out["front"] = _code(payload.get("front"), "front", allow_empty=False)
        out["back"] = _code(payload.get("back"), "back", allow_empty=False)
    elif edit == "rename_template":
        template_exists()
        new_name(templates, "template")
    elif edit == "reposition_template":
        name = template_exists()
        position(templates, "template")
        if templates is not None and templates.index(name) == out["index"]:
            raise ValidationError(f"Nothing was changed: {name} is in that position already.")
    elif edit == "find_replace":
        out["find"] = _code(payload.get("find"), "text to find", allow_empty=False)
        out["replace"] = _code(payload.get("replace"), "replacement")
        for key in ("in_front", "in_back", "in_css"):
            out[key] = bool(payload.get(key, True))
        if not (out["in_front"] or out["in_back"] or out["in_css"]):
            raise ValidationError("Say where to find it: the fronts, the backs or the styling.")
        if observed:
            hay = []
            if out["in_front"]:
                hay += [t["front"] for t in observed.get("templates") or []]
            if out["in_back"]:
                hay += [t["back"] for t in observed.get("templates") or []]
            if out["in_css"]:
                hay.append(observed.get("css") or "")
            if not any(out["find"] in h for h in hay):
                raise ValidationError(
                    "Nothing was changed: the templates and styling do not hold that text.")
    else:
        raise ValidationError(
            "The edit is one of " + ", ".join(NOTE_TYPE_EDITS) + ".")
    if observed and edit == "field_description":
        current = next(f for f in observed["fields"] if f["name"] == out["field"])
        if (current.get("description") or "") == out["description"]:
            raise ValidationError("Nothing was changed: the field has that description already.")
    if observed and edit == "set_styling" and observed.get("css") == out["css"]:
        raise ValidationError("Nothing was changed: the note type has that styling already.")
    return out


def _edit_validate(_db, payload: Dict[str, Any]) -> Dict[str, Any]:
    name = _type_name(payload.get("note_type"))
    edit = str(payload.get("edit") or "").strip()
    if edit not in NOTE_TYPE_EDITS:
        raise ValidationError("The edit is one of " + ", ".join(NOTE_TYPE_EDITS) + ".")
    observed = payload.get("observed")
    if isinstance(observed, dict) and not observed.get("exists"):
        raise ValidationError(f"Anki has no note type called {name}.")
    out = {"note_type": name, "edit": edit,
           **_edit_args(edit, payload, observed if isinstance(observed, dict) else None)}
    return _keep_read(out, payload)


def _edit_asks_first(_db, payload: Dict[str, Any]) -> bool:
    observed = payload.get("observed") or {}
    return (payload.get("edit") in TEMPLATE_EDITS
            and int(observed.get("notes") or 0) > ASK_FIRST_ABOVE)


_EDIT_WORDS = {
    "add_field": lambda p: f"add the field {p['field']}"
    + (f" at position {p['index']}" if p.get("index") is not None else ""),
    "rename_field": lambda p: f"rename the field {p['field']} to {p['new_name']}",
    "reposition_field": lambda p: f"move the field {p['field']} to position {p['index']}",
    "field_description": lambda p: f"set the description of the field {p['field']}",
    "field_font": lambda p: f"set the field {p['field']}'s editing font to {p['font']}",
    "field_font_size": lambda p: f"set the field {p['field']}'s editing font size to {p['size']}",
    "set_templates": lambda p: "change the template"
    + ("s " if len(p["templates"]) > 1 else " ") + ", ".join(p["templates"]),
    "set_styling": lambda p: "change the styling",
    "add_template": lambda p: f"add the card template {p['template']}",
    "rename_template": lambda p: f"rename the template {p['template']} to {p['new_name']}",
    "reposition_template": lambda p: (f"move the template {p['template']} to position "
                                      f"{p['index']}"),
    "find_replace": lambda p: f"replace {p['find'][:40]!r} with {p['replace'][:40]!r} "
                              "in its templates and styling",
}


def _edit_describe(_db, payload: Dict[str, Any]) -> Dict[str, Any]:
    edit = payload["edit"]
    observed = payload.get("observed") or {}
    sentence = _sentence_cap(_EDIT_WORDS[edit](payload)) + \
        f" in the note type {payload['note_type']} in Anki."
    notes = int(observed.get("notes") or 0)
    if edit in TEMPLATE_EDITS:
        sentence += (" Templates and styling are code that runs in Anki's reviewer; "
                     f"this changes how all {_plural(notes, 'note')} of this type show.")
        if notes > ASK_FIRST_ABOVE:
            sentence += (f" More than {ASK_FIRST_ABOVE} notes use it, so WIMI asks "
                         "you first.")
    if edit == "add_template":
        sentence += " Anki makes a new card from it for each note that fills it."
    fields = [{"key": "note_type", "label": "Note type", "value": payload["note_type"],
               "kind": "text", "editable": False}]
    for key, label in (("description", "Description"), ("css", "Styling"),
                       ("front", "Front template"), ("back", "Back template"),
                       ("find", "Find"), ("replace", "Replace with")):
        if key in payload:
            fields.append({"key": key, "label": label, "value": payload[key],
                           "kind": "text", "editable": False})
    for name, sides in (payload.get("templates") or {}).items():
        for side, text in sides.items():
            fields.append({"key": f"template:{name}:{side}", "label": f"{name} ({side})",
                           "value": text, "kind": "text", "editable": False})
    return {"sentence": sentence, "fields": fields}


def _edit_marks(_db, payload, result) -> list:
    model = (result or {}).get("id")
    if not isinstance(model, int) or isinstance(model, bool):
        return []
    return [("anki_model", model, payload.get("edit"))]


def _edit_read(client, payload):
    state = _structure(client, payload["note_type"])
    state["group"] = "fields" if payload.get("edit") in FIELD_EDITS else "templates"
    return state


def _edit_apply(client, payload, state):
    name, edit = state["note_type"], payload["edit"]
    if edit == "add_field":
        client.model_field_add(name, payload["field"], payload.get("index"))
    elif edit == "rename_field":
        client.model_field_rename(name, payload["field"], payload["new_name"])
    elif edit == "reposition_field":
        client.model_field_reposition(name, payload["field"], payload["index"])
    elif edit == "field_description":
        if not client.model_field_set_description(name, payload["field"],
                                                  payload["description"]):
            raise ValueError("this Anki cannot store field descriptions.")
    elif edit == "field_font":
        client.model_field_set_font(name, payload["field"], payload["font"])
    elif edit == "field_font_size":
        client.model_field_set_font_size(name, payload["field"], payload["size"])
    elif edit == "set_templates":
        client.update_model_templates(name, payload["templates"])
    elif edit == "set_styling":
        client.update_model_styling(name, payload["css"])
    elif edit == "add_template":
        client.model_template_add(name, {"Name": payload["template"],
                                         "Front": payload["front"], "Back": payload["back"]})
    elif edit == "rename_template":
        client.model_template_rename(name, payload["template"], payload["new_name"])
    elif edit == "reposition_template":
        client.model_template_reposition(name, payload["template"], payload["index"])
    elif edit == "find_replace":
        client.find_and_replace_in_models(name, payload["find"], payload["replace"],
                                          front=payload["in_front"], back=payload["in_back"],
                                          css=payload["in_css"])
    return {"note_type": name, "id": state.get("id"), "edit": edit}


def _notes_of_type(client, name: str) -> List[dict]:
    ids = client.find_notes(note_type_search(name))
    out: List[dict] = []
    for start in range(0, len(ids), 100):
        out.extend(n for n in client.notes_info(ids[start:start + 100]) if n)
    return out


def _edit_inverse(client, before, result):
    """Each edit's reverse, from what the note type was before (``before``,
    the apply job's fresh read)."""
    before = before or {}
    name, edit = result["note_type"], result["edit"]
    payload = result.get("_payload") or {}
    fields = before.get("fields") or []
    templates = before.get("templates") or []
    if edit == "add_field":
        field = payload["field"]
        for note in _notes_of_type(client, name):
            value = ((note.get("fields") or {}).get(field) or {}).get("value") or ""
            if value.strip():
                raise ValueError(f"note {note.get('noteId')} has text in the field "
                                 f"{field} now, so WIMI does not remove it.")
        client.model_field_remove(name, field)
    elif edit == "rename_field":
        client.model_field_rename(name, payload["new_name"], payload["field"])
    elif edit == "reposition_field":
        old = [f["name"] for f in fields].index(payload["field"])
        client.model_field_reposition(name, payload["field"], old)
    elif edit in ("field_description", "field_font", "field_font_size"):
        current = next(f for f in fields if f["name"] == payload["field"])
        if edit == "field_description":
            client.model_field_set_description(name, payload["field"],
                                               current.get("description") or "")
        elif edit == "field_font":
            client.model_field_set_font(name, payload["field"], current.get("font"))
        else:
            client.model_field_set_font_size(name, payload["field"], current.get("size"))
    elif edit == "set_templates":
        old = {t["name"]: {"Front": t["front"], "Back": t["back"]} for t in templates}
        client.update_model_templates(name, {t: old[t] for t in payload["templates"]})
    elif edit == "set_styling":
        client.update_model_styling(name, before.get("css") or "")
    elif edit == "add_template":
        _refuse_reviewed_template(client, name, payload["template"])
        client.model_template_remove(name, payload["template"])
    elif edit == "rename_template":
        client.model_template_rename(name, payload["new_name"], payload["template"])
    elif edit == "reposition_template":
        old = [t["name"] for t in templates].index(payload["template"])
        client.model_template_reposition(name, payload["template"], old)
    elif edit == "find_replace":
        client.update_model_templates(name, {t["name"]: {"Front": t["front"],
                                                         "Back": t["back"]}
                                             for t in templates})
        client.update_model_styling(name, before.get("css") or "")


def _refuse_reviewed_template(client, name: str, template: str) -> None:
    """An added template's Undo deletes its cards; never one the student has
    reviewed (plan, *Design 3*: a review is the student's work)."""
    now = _structure(client, name, count_notes=False)
    names = _template_names(now)
    if template not in names:
        return
    ord_ = names.index(template)
    cards = [c for note in _notes_of_type(client, name) for c in note.get("cards") or []]
    for start in range(0, len(cards), 100):
        for info in client.cards_info(cards[start:start + 100]):
            if info and info.get("ord") == ord_ and int(info.get("reps") or 0) > 0:
                raise ValueError(f"a card made from the template {template} has been "
                                 "reviewed, so WIMI does not delete it.")


def _edit_apply_keeping_payload(client, payload, state):
    result = _edit_apply(client, payload, state)
    # The inverse gets the result, not the payload: keep what it needs.
    result["_payload"] = {k: v for k, v in payload.items()
                          if k not in ("observed", "anki_profile", "_wimi_tags")}
    return result


EDIT_NOTE_TYPE = Op(
    name="anki.edit_note_type", target_kind="anki_model", title="Change a note type in Anki",
    validate=_edit_validate, describe=_edit_describe, marks=_edit_marks,
    asks_first=_edit_asks_first, asks_why=proposal_ops.ASK_LARGE,
    remote=RemoteSpec(read=_edit_read, apply=_edit_apply_keeping_payload,
                      read_back=lambda client, p, r: _edit_read(client, p),
                      inverse=_edit_inverse, digest=_type_digest))


# -- creating a note type --------------------------------------------------------------

def _templates_arg(value: Any) -> List[Dict[str, str]]:
    if not isinstance(value, list) or not value:
        raise ValidationError(
            'Give at least one card template: [{"name": "Card 1", "front": '
            '"{{Front}}", "back": "{{FrontSide}}<hr id=answer>{{Back}}"}].')
    out: List[Dict[str, str]] = []
    for item in value:
        if not isinstance(item, dict):
            raise ValidationError("Each card template is an object with name, front and back.")
        name = _part_name(item.get("name") or item.get("Name") or f"Card {len(out) + 1}",
                          "template")
        if _has_name([t["name"] for t in out], name):
            raise ValidationError(f"Two templates are called {name}.")
        out.append({"name": name,
                    "front": _code(item.get("front", item.get("Front")), f"{name}'s front",
                                   allow_empty=False),
                    "back": _code(item.get("back", item.get("Back")), f"{name}'s back",
                                  allow_empty=False)})
    return out


def _create_validate(_db, payload: Dict[str, Any]) -> Dict[str, Any]:
    name = _type_name(payload.get("note_type"))
    given = payload.get("fields")
    if not isinstance(given, list) or not given:
        raise ValidationError("Give the note type's fields, in order.")
    fields: List[str] = []
    for f in given:
        f = _part_name(f, "field")
        if _has_name(fields, f):
            raise ValidationError(f"Two fields are called {f}.")
        fields.append(f)
    out = {"note_type": name, "fields": fields, "templates": _templates_arg(payload.get("templates")),
           "is_cloze": bool(payload.get("is_cloze"))}
    if payload.get("css") is not None:
        out["css"] = _code(payload.get("css"), "styling")
    observed = payload.get("observed")
    if isinstance(observed, dict) and observed.get("exists"):
        raise ValidationError(f"Anki already has a note type called {name}.")
    return _keep_read(out, payload)


def _create_describe(_db, payload: Dict[str, Any]) -> Dict[str, Any]:
    sentence = (f"Create the note type {payload['note_type']} in Anki, with "
                f"{_plural(len(payload['fields']), 'field')} and "
                f"{_plural(len(payload['templates']), 'card template')}.")
    fields = [{"key": "fields", "label": "Fields", "value": ", ".join(payload["fields"]),
               "kind": "text", "editable": False}]
    for t in payload["templates"]:
        fields.append({"key": f"template:{t['name']}:Front", "label": f"{t['name']} (Front)",
                       "value": t["front"], "kind": "text", "editable": False})
        fields.append({"key": f"template:{t['name']}:Back", "label": f"{t['name']} (Back)",
                       "value": t["back"], "kind": "text", "editable": False})
    if "css" in payload:
        fields.append({"key": "css", "label": "Styling", "value": payload["css"],
                       "kind": "text", "editable": False})
    return {"sentence": sentence, "fields": fields}


def _create_read(client, payload):
    return {"exists": _has_name(client.model_names(), payload["note_type"]) is not None}


def _create_apply(client, payload, _state):
    made = client.create_model(
        payload["note_type"], payload["fields"],
        [{"Name": t["name"], "Front": t["front"], "Back": t["back"]}
         for t in payload["templates"]],
        css=payload.get("css"), is_cloze=payload.get("is_cloze", False))
    model_id = made.get("id")
    return {"note_type": payload["note_type"],
            "id": model_id if isinstance(model_id, int) and not isinstance(model_id, bool)
            else None}


def _create_read_back(client, payload, _result):
    return _structure(client, payload["note_type"], count_notes=False)


def _create_inverse(client, _before, result):
    """Delete the note type only while no note uses it (``noteTypes.deleteUnused``,
    API v1, *Design 10*)."""
    from_anki = client.delete_unused_note_types([result["note_type"]])
    error = from_anki[0].get("error") if from_anki else None
    if error:
        message = error.get("message") if isinstance(error, dict) else str(error)
        raise ValueError(f"Anki kept the note type {result['note_type']}: {message} "
                         "(a note uses it now).")


def _create_reconcile(client, payload):
    names = client.model_names_and_ids()
    found = _has_name(names, payload["note_type"])
    if found is None:
        return None
    return {"note_type": found, "id": names[found]}


def _create_marks(_db, _payload, result) -> list:
    model = (result or {}).get("id")
    if not isinstance(model, int) or isinstance(model, bool):
        return []
    return [("anki_model", model, None)]


CREATE_NOTE_TYPE = Op(
    name="anki.create_note_type", target_kind="anki_model", title="Create a note type in Anki",
    validate=_create_validate, describe=_create_describe, marks=_create_marks,
    remote=RemoteSpec(read=_create_read, apply=_create_apply, read_back=_create_read_back,
                      inverse=_create_inverse, reconcile=_create_reconcile,
                      digest=_type_digest))

CREATE_NOTE_TYPE_WITHOUT_UNDO = Op(
    name="anki.create_note_type_without_undo", target_kind="anki_model",
    title="Create a note type in Anki (cannot be undone)",
    validate=_create_validate,
    describe=lambda db, p: dict(_create_describe(db, p), sentence=(
        _create_describe(db, p)["sentence"] + " This AnkiConnect cannot delete a note "
        "type, so WIMI asks you first.")),
    marks=_create_marks, asks_first=True, asks_why=proposal_ops.ASK_IRREVERSIBLE,
    remote=RemoteSpec(read=_create_read, apply=_create_apply, read_back=_create_read_back,
                      reconcile=_create_reconcile, digest=_type_digest))


# -- removing a field or a template -------------------------------------------------------

PARTS = ("field", "template")


def _remove_validate(_db, payload: Dict[str, Any]) -> Dict[str, Any]:
    name = _type_name(payload.get("note_type"))
    part = str(payload.get("part") or "").strip()
    if part not in PARTS:
        raise ValidationError("Say which part to remove: 'field' or 'template'.")
    what = _part_name(payload.get("name"), part)
    out = {"note_type": name, "part": part, "name": what}
    observed = payload.get("observed")
    if isinstance(observed, dict):
        if not observed.get("exists"):
            raise ValidationError(f"Anki has no note type called {name}.")
        names = _field_names(observed) if part == "field" else _template_names(observed)
        found = _has_name(names, what)
        if found is None:
            raise ValidationError(f"The note type has no {part} {what}.")
        if len(names) == 1:
            raise ValidationError(f"A note type keeps at least one {part}, and {found} is "
                                  "its only one.")
        out["name"] = found
    return _keep_read(out, payload)


def _remove_describe(_db, payload: Dict[str, Any]) -> Dict[str, Any]:
    observed = payload.get("observed") or {}
    notes = int(observed.get("notes") or 0)
    if payload["part"] == "field":
        sentence = (f"Remove the field {payload['name']} from the note type "
                    f"{payload['note_type']} in Anki: its text goes from every note "
                    f"of this type ({_plural(notes, 'note')}).")
    else:
        sentence = (f"Remove the card template {payload['name']} from the note type "
                    f"{payload['note_type']} in Anki: the cards made from it are deleted "
                    f"with their review history (up to one for each of its "
                    f"{_plural(notes, 'note')}).")
    return {"sentence": sentence, "fields": [
        {"key": "note_type", "label": "Note type", "value": payload["note_type"],
         "kind": "text", "editable": False},
        {"key": "name", "label": _sentence_cap(payload["part"]), "value": payload["name"],
         "kind": "text", "editable": False},
        {"key": "notes", "label": "Notes of this type", "value": f"{notes:,}",
         "kind": "number", "editable": False}]}


def _remove_read(client, payload):
    state = _structure(client, payload["note_type"])
    state["group"] = "fields" if payload.get("part") == "field" else "templates"
    return state


def _remove_apply(client, payload, state):
    if payload["part"] == "field":
        client.model_field_remove(state["note_type"], payload["name"])
    else:
        client.model_template_remove(state["note_type"], payload["name"])
    return {"note_type": state["note_type"], "id": state.get("id"),
            "part": payload["part"], "name": payload["name"]}


def _remove_reconcile(client, payload):
    now = _structure(client, payload["note_type"], count_notes=False)
    if not now.get("exists"):
        return None
    names = _field_names(now) if payload["part"] == "field" else _template_names(now)
    if _has_name(names, payload["name"]) is not None:
        return None
    return {"note_type": payload["note_type"], "id": now.get("id"),
            "part": payload["part"], "name": payload["name"]}


REMOVE_NOTE_TYPE_PART = Op(
    name="anki.remove_note_type_part", target_kind="anki_model",
    title="Remove a field or template from a note type in Anki",
    validate=_remove_validate, describe=_remove_describe,
    marks=lambda db, p, r: [], asks_first=True, asks_why=proposal_ops.ASK_REMOVAL,
    remote=RemoteSpec(read=_remove_read, apply=_remove_apply,
                      read_back=lambda client, p, r: _remove_read(client, p),
                      reconcile=_remove_reconcile, digest=_type_digest))


# -- deleting a note type (API v1, Design 10) ------------------------------------------------

def _delete_validate(_db, payload: Dict[str, Any]) -> Dict[str, Any]:
    name = _type_name(payload.get("note_type"))
    observed = payload.get("observed")
    if isinstance(observed, dict) and not observed.get("exists"):
        raise ValidationError(f"Anki has no note type called {name}.")
    return _keep_read({"note_type": name}, payload)


def _delete_describe(_db, payload: Dict[str, Any]) -> Dict[str, Any]:
    observed = payload.get("observed") or {}
    notes = int(observed.get("notes") or 0)
    if notes:
        sentence = (f"Delete the note type {payload['note_type']} in Anki, with its "
                    f"{_plural(notes, 'note')}, their cards and their review history. "
                    "This is what Anki's own Manage Note Types, Delete does.")
    else:
        sentence = (f"Delete the note type {payload['note_type']} in Anki. No note "
                    "uses it.")
    return {"sentence": sentence, "fields": [
        {"key": "note_type", "label": "Note type", "value": payload["note_type"],
         "kind": "text", "editable": False},
        {"key": "notes", "label": "Notes deleted with it", "value": f"{notes:,}",
         "kind": "number", "editable": False}]}


def _delete_read(client, payload):
    state = _structure(client, payload["note_type"])
    state.pop("group", None)
    return state


def _delete_digest(state: Any) -> str:
    """The note type and how many notes go with it: the card named that
    count, so a note added since makes the change out of date."""
    if not isinstance(state, dict) or not state.get("exists"):
        return remote_digest({"exists": False})
    return remote_digest({"id": state.get("id"), "notes": state.get("notes")})


def _delete_apply(client, payload, state):
    name = state["note_type"]
    ids = client.find_notes(note_type_search(name))
    items = _items_done(client, [{"action": "deleteNotes", "params": {"notes": ids[i:i + 100]}}
                                 for i in range(0, len(ids), 100)])
    failed = [item.error for item in items if not item.ok]
    deleted_notes = sum(len(ids[i * 100:(i + 1) * 100])
                        for i, item in enumerate(items) if item.ok)
    result: Dict[str, Any] = {"note_type": name, "notes_deleted": deleted_notes,
                              "deleted": False, "failed": [], "partial": False}
    if failed:
        result.update(failed=[{"error": e} for e in failed], partial=bool(deleted_notes))
        if not deleted_notes:
            raise ValueError(f"Anki refused to delete the notes: {failed[0]}")
        return result
    try:
        outcome = client.delete_unused_note_types([name])
    except Exception as exc:  # noqa: BLE001 - the notes are gone: say what is left
        detail = getattr(exc, "detail", None) or str(exc)
        if not deleted_notes:
            raise
        result.update(partial=True, failed=[{"error": f"the note type was not deleted: "
                                                       f"{detail}"}])
        return result
    error = outcome[0].get("error") if outcome else {"message": "no answer"}
    if error:
        message = error.get("message") if isinstance(error, dict) else str(error)
        result.update(partial=True, failed=[{"error": f"the note type was kept: {message}"}])
        if not deleted_notes:
            raise ValueError(f"Anki kept the note type: {message}")
        return result
    result["deleted"] = True
    return result


def _delete_reconcile(client, payload):
    if _has_name(client.model_names(), payload["note_type"]) is not None:
        return None
    observed = payload.get("observed") or {}
    return {"note_type": payload["note_type"], "notes_deleted": observed.get("notes") or 0,
            "deleted": True, "failed": [], "partial": False}


DELETE_NOTE_TYPE = Op(
    name="anki.delete_note_type", target_kind="anki_model", title="Delete a note type in Anki",
    validate=_delete_validate, describe=_delete_describe,
    marks=lambda db, p, r: [], asks_first=True, asks_why=proposal_ops.ASK_REMOVAL,
    remote=RemoteSpec(read=_delete_read, apply=_delete_apply,
                      read_back=lambda client, p, r: {
                          "exists": _has_name(client.model_names(), p["note_type"]) is not None},
                      reconcile=_delete_reconcile, digest=_delete_digest))


ANKI_OPTION_OPERATIONS = (
    SET_OPTIONS.op(), SET_OPTIONS_RESCHEDULING.op(),
    FORGET.op(), SET_DUE.op(), RELEARN.op(), SET_EASE.op(),
    EDIT_NOTE_TYPE, CREATE_NOTE_TYPE, CREATE_NOTE_TYPE_WITHOUT_UNDO,
    REMOVE_NOTE_TYPE_PART, DELETE_NOTE_TYPE,
)


def register_all() -> None:
    """Register Wave 5's Anki operations. Idempotent."""
    for op in ANKI_OPTION_OPERATIONS:
        proposal_ops.register(op)


def unregister_all() -> None:
    for op in ANKI_OPTION_OPERATIONS:
        proposal_ops.unregister(op.name)
