"""A fake AnkiConnect for the suite (#784, widened by #1203 Wave 0).

A real HTTP server on ``127.0.0.1`` and an ephemeral port, speaking
AnkiConnect's version-6 envelope and, at ``/api/v1``, the API v1 methods
WIMI uses (three since #1203 Wave 0; ``collection.get``, ``deckPresets.get``,
``deckPresets.update`` and ``operations.get`` since #1203 comment 16652).
It exists so every layer -- the client, the jobs, the bridge, and scenarios driving a spawned WIMI -- can be tested with no Anki
installed and no network, and so a test can make Anki slow, absent, old,
wrong or refusing on purpose. **No test may talk to a real AnkiConnect**;
this is the only Anki the suite knows.

The collection is plain data the test writes into, and every action reads
and changes that same data, so a test can make a change through the client
and read it back through the client:

``searches``        card search string -> card ids (``findCards``,
                    ``guiBrowse``), so a test asserts the *exact* search
``note_searches``   note search string -> note ids (``findNotes``)
``cards``           card id -> its ``cardsInfo`` dict (``add_card``)
``notes``           note id -> ``{noteId, modelName, tags, fields, cards,
                    mod}``; ``fields`` maps a name to ``{value, order}``
                    (``add_note``)
``decks``           deck name -> deck id
``deck_presets``    deck name -> preset id (several decks may share one)
``presets``         preset id -> the ``getDeckConfig`` dict, FSRS keys in it
``models``          note type name -> ``{id, name, fields, descriptions,
                    fonts, sizes, templates, css, isCloze}``; ``templates``
                    is an ordered list of ``[name, {Front, Back}]``
``media``           filename -> bytes
``reviews``         card id -> ``getReviewsOfCards`` rows
``profile``         the loaded Anki profile's name

``requests`` records every legacy request received, in order, inner
``multi`` actions included; ``v1_requests`` the API v1 ones; ``reschedules``
each ``deckPresets.update`` that asked for ``rescheduleFsrs`` and was made,
as ``{preset_id, settings}``.

API v1 deck presets (#1203 comment 16652): a preset's v1 ``settings`` are
read from and written to the same ``presets`` dicts through
``V1_SETTING_KEYS`` (v1 name -> version 6 dotted key), so a change made
through one API reads back through the other, as in Anki.
``deckPresets.update`` answers an operation handle and ``operations.get``
its record; ``operation_polls_running`` makes the first N polls answer
``running``.

Knobs, each a failure a test can ask for:

``delay_s``          sleep before every answer (slow Anki)
``delays``           action -> seconds, for one action only
``fail_actions``     action -> the error text AnkiConnect returns for it
``fail_if``          ``(action, params) -> error text or None``, for one item
                     of a ``multi`` (``multi`` is not atomic: later items run)
``missing_actions``  actions this add-on "does not have": answered
                     ``unsupported action`` and left out of ``apiReflect``
``v1``               ``False`` makes ``/api/v1`` answer as an add-on without
                     v1 does (its legacy API answering a body with no
                     ``action``); ``v1_absent_reply`` replaces that body and
                     ``v1_http_status`` answers an HTTP status instead
``fsrs``             whether FSRS is on (``collection.get``'s
                     ``scheduler``); True by default
``fsrs_reschedule``  ``False`` makes a ``rescheduleFsrs`` update fail as an
                     Anki without ``fsrs_reschedule`` does: the operation
                     ends ``failed`` with ``unsupportedCapability``
``closed``           drop every connection without answering (Anki closing
                     mid-conversation); ``stop()`` is Anki not running
``raw_response``     the whole legacy body, bytes of the test's choosing
                     (malformed JSON, a wrong envelope)

The fake refuses what WIMI must never send -- ``sync``, ``storeMediaFile``
with a ``url`` or ``path`` -- with an error, so a slip shows up in a test as
well as in ``requests``.

Usage::

    with FakeAnkiConnect() as anki:
        anki.searches['tag:q::1'] = [101]
        client = AnkiConnectClient(anki.port)
"""

from __future__ import annotations

import base64
import copy
import fnmatch
import hashlib
import http.server
import json
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Set

API_VERSION = 6

V1_PATH = '/api/v1'

#: What every legacy action the fake answers is called, for ``apiReflect``.
_UNSUPPORTED = 'unsupported action'

DEFAULT_DECK_ID = 1
DEFAULT_PRESET_ID = 1


def _default_preset(preset_id: int, name: str) -> dict:
    """A preset with the keys the plan's deck options need, FSRS included."""
    return {
        'id': preset_id, 'name': name, 'mod': 0, 'usn': 0, 'maxTaken': 60,
        'autoplay': True, 'timer': 0, 'replayq': True, 'dyn': False,
        'new': {'delays': [1.0, 10.0], 'ints': [1, 4, 0], 'initialFactor': 2500,
                'order': 1, 'perDay': 20, 'bury': False},
        'lapse': {'delays': [10.0], 'mult': 0.0, 'minInt': 1, 'leechFails': 8,
                  'leechAction': 1},
        'rev': {'perDay': 200, 'ease4': 1.3, 'maxIvl': 36500, 'hardFactor': 1.2,
                'bury': False},
        'fsrsWeights': [], 'fsrsParams6': [], 'desiredRetention': 0.9,
        'easyDaysPercentages': [1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0],
    }


#: API v1 preset setting -> the version 6 key the fake keeps it under.
V1_SETTING_KEYS = {
    'learnStepsMinutes': 'new.delays', 'relearnStepsMinutes': 'lapse.delays',
    'newPerDay': 'new.perDay', 'reviewsPerDay': 'rev.perDay',
    'maximumIntervalDays': 'rev.maxIvl', 'leechThreshold': 'lapse.leechFails',
    'answerTimeLimitSeconds': 'maxTaken', 'fsrsParameters6': 'fsrsParams6',
    'desiredRetention': 'desiredRetention', 'easyDaysPercentages': 'easyDaysPercentages',
}


class FakeAnkiConnect:
    def __init__(self) -> None:
        # -- the collection
        self.searches: Dict[str, List[int]] = {}
        self.note_searches: Dict[str, List[int]] = {}
        self.cards: Dict[int, dict] = {}
        self.notes: Dict[int, dict] = {}
        self.decks: Dict[str, int] = {'Default': DEFAULT_DECK_ID}
        self.deck_presets: Dict[str, int] = {'Default': DEFAULT_PRESET_ID}
        self.presets: Dict[int, dict] = {
            DEFAULT_PRESET_ID: _default_preset(DEFAULT_PRESET_ID, 'Default')}
        self.models: Dict[str, dict] = {}
        self.media: Dict[str, bytes] = {}
        self.reviews: Dict[int, List[dict]] = {}
        self.profile: Optional[str] = 'User 1'
        self.reviewed_today: int = 0
        self.reviewed_by_day: List[list] = []
        self.stats_html: str = '<center>Statistics</center>'
        self.today: int = 0
        # -- what was asked
        self.requests: List[dict] = []
        self.v1_requests: List[dict] = []
        # -- knobs
        self.delay_s: float = 0.0
        self.delays: Dict[str, float] = {}
        self.fail_actions: Dict[str, str] = {}
        self.fail_if: Optional[Callable[[str, dict], Optional[str]]] = None
        self.missing_actions: Set[str] = set()
        self.raw_response: Optional[bytes] = None
        self.closed: bool = False
        self.v1: bool = True
        self.v1_absent_reply: Optional[bytes] = None
        self.v1_http_status: Optional[int] = None
        self.fsrs: bool = True
        self.fsrs_reschedule: bool = True
        self.reschedules: List[dict] = []
        self.operations: Dict[str, dict] = {}
        self.operation_polls_running: int = 0
        self.version: int = API_VERSION
        self._next = 1_700_000_000_000
        self._lock = threading.RLock()
        self._httpd: Optional[http.server.ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None
        self.add_model('Basic', ['Front', 'Back'],
                       [['Card 1', {'Front': '{{Front}}',
                                    'Back': '{{FrontSide}}<hr id=answer>{{Back}}'}]])

    # ---------------------------------------------------------------- lifecycle

    @property
    def port(self) -> int:
        assert self._httpd is not None, 'start the fake first'
        return self._httpd.server_address[1]

    def start(self) -> 'FakeAnkiConnect':
        fake = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def do_POST(self):  # noqa: N802 - stdlib naming
                length = int(self.headers.get('Content-Length') or 0)
                body = self.rfile.read(length)
                if fake.closed:
                    # Anki went away mid-conversation: no answer at all.
                    self.close_connection = True
                    return
                path = self.path.split('?', 1)[0].rstrip('/')
                if path == V1_PATH:
                    status, reply = fake._answer_v1(body)
                else:
                    status, reply = 200, fake._answer(body)
                self.send_response(status)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(reply)))
                self.end_headers()
                try:
                    self.wfile.write(reply)
                except (BrokenPipeError, ConnectionResetError):
                    pass  # the client timed out and went away

            def log_message(self, *args):
                pass

        class Server(http.server.ThreadingHTTPServer):
            daemon_threads = True
            allow_reuse_address = True

        self._httpd = Server(('127.0.0.1', 0), Handler)
        # A short poll interval: ``shutdown`` waits up to one interval, and
        # the default 0.5 s made every test using the fake half a second slower.
        self._thread = threading.Thread(target=self._httpd.serve_forever,
                                        kwargs={'poll_interval': 0.05}, daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
        if self._thread is not None:
            self._thread.join(timeout=5)
        self._httpd = None
        self._thread = None

    def __enter__(self) -> 'FakeAnkiConnect':
        return self.start()

    def __exit__(self, *exc) -> None:
        self.stop()

    # -------------------------------------------------------------- collection

    def _new_id(self) -> int:
        self._next += 1
        return self._next

    def add_card(self, card_id: int, *, note_id: int, queue: int = 0, **fields: Any) -> dict:
        """A ``cardsInfo``-shaped card with sensible defaults; returns it."""
        card = {
            'cardId': card_id, 'note': note_id, 'deckName': 'Default',
            'modelName': 'Basic', 'interval': 0, 'due': 0, 'reps': 0,
            'lapses': 0, 'queue': queue, 'type': 0, 'ord': 0,
            'fields': {}, 'question': '', 'answer': '',
        }
        card.update(fields)
        self.cards[card_id] = card
        return card

    def add_deck(self, name: str, *, preset_id: int = DEFAULT_PRESET_ID) -> int:
        """A deck and, as Anki makes them, its parents (``A::B`` makes ``A``)."""
        if '::' in name:
            self.add_deck(name.rsplit('::', 1)[0])
        if name not in self.decks:
            self.decks[name] = self._new_id()
        self.deck_presets.setdefault(name, preset_id)
        return self.decks[name]

    def add_preset(self, name: str, **changes: Any) -> int:
        preset_id = self._new_id()
        preset = _default_preset(preset_id, name)
        preset.update(changes)
        self.presets[preset_id] = preset
        return preset_id

    def add_model(self, name: str, fields: List[str], templates: List[list], *,
                  css: str = '.card { font-family: arial; }', is_cloze: bool = False) -> dict:
        model = {
            'id': self._new_id(), 'name': name, 'fields': list(fields),
            'descriptions': ['' for _ in fields], 'fonts': ['Arial' for _ in fields],
            'sizes': [20 for _ in fields],
            'templates': [[t[0], dict(t[1])] for t in templates],
            'css': css, 'isCloze': is_cloze,
        }
        self.models[name] = model
        return model

    def add_note(self, fields: Dict[str, str], *, model: str = 'Basic',
                 deck: str = 'Default', tags: Optional[List[str]] = None,
                 note_id: Optional[int] = None, **card_fields: Any) -> int:
        """A note with one card per template of its note type; its id."""
        self.add_deck(deck)
        m = self.models[model]
        nid = note_id if note_id is not None else self._new_id()
        note = {
            'noteId': nid, 'modelName': model, 'tags': list(tags or []),
            'fields': {name: {'value': fields.get(name, ''), 'order': i}
                       for i, name in enumerate(m['fields'])},
            'cards': [], 'mod': int(time.time()), 'profile': self.profile,
        }
        self.notes[nid] = note
        for ord_, _template in enumerate(m['templates'][:1] if m['isCloze'] else m['templates']):
            cid = self._new_id()
            values = {'deckName': deck, 'modelName': model, 'ord': ord_, 'factor': 0,
                      'mod': int(time.time())}
            values.update(card_fields)
            self.add_card(cid, note_id=nid, **values)
            note['cards'].append(cid)
        return nid

    def actions(self) -> List[str]:
        with self._lock:
            return [r.get('action') for r in self.requests]

    # ------------------------------------------------------------------ server

    def _answer(self, body: bytes) -> bytes:
        if self.delay_s:
            time.sleep(self.delay_s)
        if self.raw_response is not None:
            return self.raw_response
        try:
            request = json.loads(body.decode('utf-8'))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return self._envelope(None, 'request was not JSON')
        if isinstance(request, dict):
            delay = self.delays.get(request.get('action'))
            if delay:
                time.sleep(delay)
        return json.dumps(self._dispatch(request)).encode('utf-8')

    def _dispatch(self, request: dict) -> dict:
        with self._lock:
            self.requests.append(request)
            action = request.get('action')
            if request.get('version') != API_VERSION:
                # Real AnkiConnect answers older versions in an older shape;
                # WIMI must never send one, so the fake makes it an error.
                return {'result': None, 'error': f'fake speaks only version {API_VERSION}'}
            if action in self.fail_actions:
                return {'result': None, 'error': self.fail_actions[action]}
            params = request.get('params') or {}
            if self.fail_if is not None:
                text = self.fail_if(action, params)
                if text:
                    return {'result': None, 'error': text}
            handler = getattr(self, f'_do_{action}', None)
            if handler is None or action in self.missing_actions:
                return {'result': None, 'error': _UNSUPPORTED}
            try:
                return {'result': handler(params), 'error': None}
            except Exception as exc:  # noqa: BLE001 - surfaced as AnkiConnect would
                return {'result': None, 'error': str(exc)}

    @staticmethod
    def _envelope(result: Any, error: Optional[str]) -> bytes:
        return json.dumps({'result': result, 'error': error}).encode('utf-8')

    # ---------------------------------------------------------- misc / probe

    def supported_actions(self) -> List[str]:
        names = sorted(n[4:] for n in dir(self) if n.startswith('_do_'))
        return [n for n in names if n not in self.missing_actions]

    def _do_version(self, params):
        return self.version

    def _do_apiReflect(self, params):  # noqa: N802 - AnkiConnect naming
        scopes = params.get('scopes') or []
        if 'actions' not in scopes:
            return {'scopes': []}
        have = self.supported_actions()
        wanted = params.get('actions')
        if wanted is not None:
            have = [a for a in wanted if a in have]
        return {'scopes': ['actions'], 'actions': have}

    def _do_getActiveProfile(self, params):  # noqa: N802
        return self.profile

    def _do_multi(self, params):
        return [self._dispatch(inner) for inner in params['actions']]

    def _do_sync(self, params):
        raise RuntimeError('the fake refuses sync: WIMI must never send it')

    # ----------------------------------------------------------------- cards

    def _card(self, card_id: int) -> dict:
        if card_id not in self.cards:
            raise RuntimeError(f'card was not found: {card_id}')
        return self.cards[card_id]

    def _card_view(self, card: dict) -> dict:
        """The stored card, with its note's current fields when the note is known."""
        note = self.notes.get(card.get('note'))
        if note is None:
            return card
        view = dict(card)
        view['fields'] = copy.deepcopy(note['fields'])
        view['modelName'] = note['modelName']
        return view

    def _do_findCards(self, params):  # noqa: N802
        return list(self.searches.get(params['query'], []))

    def _do_cardsInfo(self, params):  # noqa: N802
        return [self._card_view(self.cards[c]) if c in self.cards else {}
                for c in params['cards']]

    def _do_cardsToNotes(self, params):  # noqa: N802
        out = []
        for c in params['cards']:
            if c in self.cards and self.cards[c]['note'] not in out:
                out.append(self.cards[c]['note'])
        return out

    def _do_cardsModTime(self, params):  # noqa: N802
        return [{'cardId': c, 'mod': self.cards[c].get('mod', 0)} if c in self.cards else {}
                for c in params['cards']]

    def _do_areSuspended(self, params):  # noqa: N802
        return [None if c not in self.cards else self.cards[c]['queue'] == -1
                for c in params['cards']]

    def _do_areDue(self, params):  # noqa: N802
        return [self._card(c)['queue'] in (1, 2, 3) and self._card(c).get('due', 0) <= self.today
                for c in params['cards']]

    def _do_getIntervals(self, params):  # noqa: N802
        return [self._card(c).get('interval', 0) for c in params['cards']]

    def _do_getEaseFactors(self, params):  # noqa: N802
        return [self.cards[c].get('factor', 0) if c in self.cards else None
                for c in params['cards']]

    def _do_setEaseFactors(self, params):  # noqa: N802
        out = []
        for c, factor in zip(params['cards'], params['easeFactors']):
            if c in self.cards:
                self.cards[c]['factor'] = factor
                out.append(True)
            else:
                out.append(False)
        return out

    def _do_getReviewsOfCards(self, params):  # noqa: N802
        return {str(c): list(self.reviews.get(c, [])) for c in params['cards']}

    def _do_suspend(self, params):
        changed = False
        for card_id in params['cards']:
            if card_id in self.cards and self.cards[card_id]['queue'] != -1:
                self.cards[card_id]['queue'] = -1
                changed = True
        return changed  # true when any card changed, as the add-on answers

    def _do_unsuspend(self, params):
        # Anki restores the queue from the card's type (relearning goes back
        # to learning), not to 0 -- the #800 review's note 3.
        for card_id in params['cards']:
            if card_id in self.cards:
                card_type = self.cards[card_id].get('type', 0)
                self.cards[card_id]['queue'] = 1 if card_type == 3 else card_type
        return True

    def _do_changeDeck(self, params):  # noqa: N802
        self.add_deck(params['deck'])
        for c in params['cards']:
            if c in self.cards:
                self.cards[c]['deckName'] = params['deck']
        return None

    def _do_forgetCards(self, params):  # noqa: N802
        for c in params['cards']:
            if c in self.cards:
                self.cards[c].update(type=0, queue=0, interval=0, due=0, reps=0,
                                     lapses=0, factor=0)
        return None

    def _do_relearnCards(self, params):  # noqa: N802
        for c in params['cards']:
            card = self._card(c)
            if card.get('type') != 2 or card.get('queue') != 2:
                raise RuntimeError(f'card {c} is not a review card that can be relearned')
        for c in params['cards']:
            card = self.cards[c]
            card.update(type=3, queue=1, lapses=card.get('lapses', 0) + 1)
            self.reviews.setdefault(c, []).append(
                {'id': self._new_id(), 'usn': -1, 'ease': 1, 'ivl': -600,
                 'lastIvl': card.get('interval', 0), 'factor': card.get('factor', 0),
                 'time': 0, 'type': 1})
        return None

    def _do_setDueDate(self, params):  # noqa: N802
        days = str(params['days']).rstrip('!').split('-')[0]
        due = self.today + int(days)
        for c in params['cards']:
            if c in self.cards:
                self.cards[c].update(type=2, queue=2, due=due)
        return True

    # ----------------------------------------------------------------- notes

    def _note(self, note_id: int) -> dict:
        if note_id not in self.notes:
            raise RuntimeError(f'note was not found: {note_id}')
        return self.notes[note_id]

    def _do_findNotes(self, params):  # noqa: N802
        return list(self.note_searches.get(params.get('query', ''), []))

    def _do_notesInfo(self, params):  # noqa: N802
        ids = params.get('notes')
        if ids is None:
            ids = self.note_searches.get(params.get('query', ''), [])
        return [copy.deepcopy(self.notes[n]) if n in self.notes else {} for n in ids]

    def _do_notesModTime(self, params):  # noqa: N802
        return [{'noteId': n, 'mod': self.notes[n]['mod']} if n in self.notes else {}
                for n in params['notes']]

    def _do_getNoteTags(self, params):  # noqa: N802
        return list(self._note(params['note'])['tags'])

    def _do_getTags(self, params):  # noqa: N802
        return sorted({t for n in self.notes.values() for t in n['tags']})

    def _check_new_note(self, note: dict) -> Optional[str]:
        """Anki's refusal for a note it would not add, or ``None``."""
        model = self.models.get(note.get('modelName'))
        if model is None:
            return f'model was not found: {note.get("modelName")}'
        if note.get('deckName') not in self.decks:
            return f'deck was not found: {note.get("deckName")}'
        fields = note.get('fields') or {}
        for name in fields:
            if name not in model['fields']:
                return f'field was not found: {name}'
        first = model['fields'][0]
        if not str(fields.get(first, '')).strip():
            return 'cannot create note because it is empty'
        allow = (note.get('options') or {}).get('allowDuplicate')
        if not allow:
            for existing in self.notes.values():
                if (existing['modelName'] == model['name']
                        and existing['fields'][first]['value'] == fields.get(first)):
                    return 'cannot create note because it is a duplicate'
        return None

    def _do_canAddNotes(self, params):  # noqa: N802
        return [self._check_new_note(n) is None for n in params['notes']]

    def _do_canAddNotesWithErrorDetail(self, params):  # noqa: N802
        out = []
        for n in params['notes']:
            error = self._check_new_note(n)
            out.append({'canAdd': True} if error is None else {'canAdd': False, 'error': error})
        return out

    def _do_addNote(self, params):  # noqa: N802
        note = params['note']
        error = self._check_new_note(note)
        if error:
            raise RuntimeError(error)
        return self.add_note(note['fields'], model=note['modelName'],
                             deck=note['deckName'], tags=note.get('tags'))

    def _do_addNotes(self, params):  # noqa: N802
        # The add-on read for #1203 checks every note first and adds none if
        # one fails: the batch is atomic, unlike ``multi``.
        errors = [self._check_new_note(n) for n in params['notes']]
        failed = [e for e in errors if e]
        if failed:
            raise RuntimeError(failed[0])
        return [self._do_addNote({'note': n}) for n in params['notes']]

    def _set_fields(self, note: dict, fields: Dict[str, str]) -> None:
        for name in fields:
            if name not in note['fields']:
                raise RuntimeError(f'field was not found: {name}')
        for name, value in fields.items():
            note['fields'][name]['value'] = value
        note['mod'] = int(time.time())

    def _do_updateNoteFields(self, params):  # noqa: N802
        note = self._note(params['note']['id'])
        self._set_fields(note, params['note'].get('fields') or {})
        return None

    def _do_updateNote(self, params):  # noqa: N802
        spec = params['note']
        note = self._note(spec['id'])
        if 'fields' in spec:
            self._set_fields(note, spec['fields'])
        if 'tags' in spec:
            note['tags'] = list(spec['tags'])
        return None

    def _do_addTags(self, params):  # noqa: N802
        for n in params['notes']:
            note = self._note(n)
            for tag in params['tags'].split():
                if tag not in note['tags']:
                    note['tags'].append(tag)
        return None

    def _do_removeTags(self, params):  # noqa: N802
        drop = set(params['tags'].split())
        for n in params['notes']:
            note = self._note(n)
            note['tags'] = [t for t in note['tags'] if t not in drop]
        return None

    def _do_updateNoteTags(self, params):  # noqa: N802
        self._note(params['note'])['tags'] = list(params['tags'])
        return None

    def _do_deleteNotes(self, params):  # noqa: N802
        for n in params['notes']:
            note = self.notes.pop(n, None)
            if note is not None:
                for c in note['cards']:
                    self.cards.pop(c, None)
                    self.reviews.pop(c, None)
        return None

    # ----------------------------------------------------------------- decks

    def _do_deckNames(self, params):  # noqa: N802
        return sorted(self.decks)

    def _do_deckNamesAndIds(self, params):  # noqa: N802
        return dict(self.decks)

    def _do_getDecks(self, params):  # noqa: N802
        out: Dict[str, List[int]] = {}
        for c in params['cards']:
            out.setdefault(self._card(c)['deckName'], []).append(c)
        return out

    def _do_getDeckStats(self, params):  # noqa: N802
        out = {}
        for name in params['decks']:
            deck_id = self.add_deck(name)
            cards = [c for c in self.cards.values() if c['deckName'] == name]
            out[str(deck_id)] = {
                'deck_id': deck_id, 'name': name,
                'new_count': sum(1 for c in cards if c['queue'] == 0),
                'learn_count': sum(1 for c in cards if c['queue'] in (1, 3)),
                'review_count': sum(1 for c in cards if c['queue'] == 2),
                'total_in_deck': len(cards),
            }
        return out

    def _do_deckNameFromId(self, params):  # noqa: N802
        for name, deck_id in self.decks.items():
            if deck_id == params['deckId']:
                return name
        raise RuntimeError(f'deck was not found: {params["deckId"]}')

    def _do_getDeckConfig(self, params):  # noqa: N802
        if params['deck'] not in self.decks:
            return False
        return copy.deepcopy(self.presets[self.deck_presets.get(params['deck'],
                                                                DEFAULT_PRESET_ID)])

    def _do_saveDeckConfig(self, params):  # noqa: N802
        config = params['config']
        preset = self.presets.get(config.get('id'))
        if preset is None:
            return False

        def merge(into: dict, changes: dict) -> None:
            for key, value in changes.items():
                if isinstance(value, dict) and isinstance(into.get(key), dict):
                    merge(into[key], value)
                else:
                    into[key] = copy.deepcopy(value)

        merge(preset, config)
        return True

    def _do_setDeckConfigId(self, params):  # noqa: N802
        if params['configId'] not in self.presets:
            return False
        if any(d not in self.decks for d in params['decks']):
            return False
        for d in params['decks']:
            self.deck_presets[d] = params['configId']
        return True

    def _do_cloneDeckConfigId(self, params):  # noqa: N802
        source = self.presets.get(params.get('cloneFrom', DEFAULT_PRESET_ID))
        if source is None:
            return False
        preset_id = self._new_id()
        clone = copy.deepcopy(source)
        clone.update(id=preset_id, name=params['name'])
        self.presets[preset_id] = clone
        return preset_id

    def _do_removeDeckConfigId(self, params):  # noqa: N802
        preset_id = params['configId']
        if preset_id == DEFAULT_PRESET_ID or preset_id not in self.presets:
            return False
        del self.presets[preset_id]
        for deck, used in list(self.deck_presets.items()):
            if used == preset_id:
                self.deck_presets[deck] = DEFAULT_PRESET_ID
        return True

    def _do_createDeck(self, params):  # noqa: N802
        return self.add_deck(params['deck'])

    def _do_deleteDecks(self, params):  # noqa: N802
        if params.get('cardsToo') is not True:
            raise RuntimeError(
                'Since Anki 2.1.28 it is not possible to delete decks without '
                'deleting cards as well')
        for name in params['decks']:
            doomed = [d for d in self.decks if d == name or d.startswith(name + '::')]
            for deck in doomed:
                self.decks.pop(deck, None)
                self.deck_presets.pop(deck, None)
                for cid in [c for c, card in self.cards.items() if card['deckName'] == deck]:
                    card = self.cards.pop(cid)
                    self.reviews.pop(cid, None)
                    note = self.notes.get(card['note'])
                    if note is not None:
                        note['cards'] = [x for x in note['cards'] if x != cid]
                        if not note['cards']:
                            del self.notes[note['noteId']]
        return None

    # ------------------------------------------------------------ note types

    def _model(self, name: str) -> dict:
        if name not in self.models:
            raise RuntimeError(f'model was not found: {name}')
        return self.models[name]

    def _legacy_model(self, m: dict) -> dict:
        return {
            'id': m['id'], 'name': m['name'], 'type': 1 if m['isCloze'] else 0,
            'css': m['css'],
            'flds': [{'name': f, 'ord': i, 'description': m['descriptions'][i],
                      'font': m['fonts'][i], 'size': m['sizes'][i]}
                     for i, f in enumerate(m['fields'])],
            'tmpls': [{'name': t[0], 'ord': i, 'qfmt': t[1]['Front'], 'afmt': t[1]['Back']}
                      for i, t in enumerate(m['templates'])],
        }

    def _do_modelNames(self, params):  # noqa: N802
        return sorted(self.models)

    def _do_modelNamesAndIds(self, params):  # noqa: N802
        return {name: m['id'] for name, m in self.models.items()}

    def _do_findModelsByName(self, params):  # noqa: N802
        return [self._legacy_model(self._model(n)) for n in params['modelNames']]

    def _do_findModelsById(self, params):  # noqa: N802
        by_id = {m['id']: m for m in self.models.values()}
        out = []
        for model_id in params['modelIds']:
            if model_id not in by_id:
                raise RuntimeError(f'model was not found: {model_id}')
            out.append(self._legacy_model(by_id[model_id]))
        return out

    def _do_modelFieldNames(self, params):  # noqa: N802
        return list(self._model(params['modelName'])['fields'])

    def _do_modelFieldDescriptions(self, params):  # noqa: N802
        return list(self._model(params['modelName'])['descriptions'])

    def _do_modelFieldsOnTemplates(self, params):  # noqa: N802
        m = self._model(params['modelName'])
        out = {}
        for name, sides in m['templates']:
            out[name] = [[f for f in m['fields'] if '{{%s}}' % f in sides[side]]
                         for side in ('Front', 'Back')]
        return out

    def _do_modelTemplates(self, params):  # noqa: N802
        return {name: dict(sides) for name, sides in self._model(params['modelName'])['templates']}

    def _do_modelStyling(self, params):  # noqa: N802
        return {'css': self._model(params['modelName'])['css']}

    def _do_createModel(self, params):  # noqa: N802
        name = params['modelName']
        if name in self.models:
            raise RuntimeError(f'Model name already exists: {name}')
        fields = params['inOrderFields']
        if len({f.lower() for f in fields}) != len(fields):
            raise RuntimeError('field names must be unique')
        templates = [[t.get('Name') or f'Card {i + 1}', {'Front': t['Front'], 'Back': t['Back']}]
                     for i, t in enumerate(params['cardTemplates'])]
        m = self.add_model(name, fields, templates, is_cloze=bool(params.get('isCloze')),
                           **({'css': params['css']} if 'css' in params else {}))
        return self._legacy_model(m)

    def _do_updateModelTemplates(self, params):  # noqa: N802
        m = self._model(params['model']['name'])
        known = dict((t[0], t[1]) for t in m['templates'])
        for name, sides in params['model']['templates'].items():
            if name not in known:
                raise RuntimeError(f'template was not found: {name}')
            for side, value in sides.items():
                if value:
                    known[name][side] = value
        return None

    def _do_updateModelStyling(self, params):  # noqa: N802
        self._model(params['model']['name'])['css'] = params['model']['css']
        return None

    def _do_findAndReplaceInModels(self, params):  # noqa: N802
        m = self._model(params['modelName'])
        find, replace = params['findText'], params['replaceText']
        changed = False
        for _name, sides in m['templates']:
            for side, flag in (('Front', params.get('front', True)),
                               ('Back', params.get('back', True))):
                if flag and find in sides[side]:
                    sides[side] = sides[side].replace(find, replace)
                    changed = True
        if params.get('css', True) and find in m['css']:
            m['css'] = m['css'].replace(find, replace)
            changed = True
        return 1 if changed else 0

    def _template_index(self, m: dict, name: str) -> int:
        for i, t in enumerate(m['templates']):
            if t[0] == name:
                return i
        raise RuntimeError(f'template was not found: {name}')

    def _do_modelTemplateRename(self, params):  # noqa: N802
        m = self._model(params['modelName'])
        if any(t[0] == params['newTemplateName'] for t in m['templates']):
            raise RuntimeError(f'template already exists: {params["newTemplateName"]}')
        m['templates'][self._template_index(m, params['oldTemplateName'])][0] = \
            params['newTemplateName']
        return None

    def _do_modelTemplateReposition(self, params):  # noqa: N802
        m = self._model(params['modelName'])
        t = m['templates'].pop(self._template_index(m, params['templateName']))
        m['templates'].insert(min(params['index'], len(m['templates'])), t)
        return None

    def _do_modelTemplateAdd(self, params):  # noqa: N802
        m = self._model(params['modelName'])
        t = params['template']
        if any(x[0].lower() == t['Name'].lower() for x in m['templates']):
            raise RuntimeError(f'template already exists: {t["Name"]}')
        m['templates'].append([t['Name'], {'Front': t['Front'], 'Back': t['Back']}])
        return None

    def _do_modelTemplateRemove(self, params):  # noqa: N802
        m = self._model(params['modelName'])
        index = self._template_index(m, params['templateName'])
        if len(m['templates']) == 1:
            raise RuntimeError('a note type needs at least one template')
        m['templates'].pop(index)
        for cid in [c for c, card in self.cards.items()
                    if card.get('modelName') == m['name'] and card.get('ord') == index]:
            card = self.cards.pop(cid)
            note = self.notes.get(card['note'])
            if note is not None:
                note['cards'] = [x for x in note['cards'] if x != cid]
        return None

    def _field_index(self, m: dict, name: str) -> int:
        if name not in m['fields']:
            raise RuntimeError(f'field was not found: {name}')
        return m['fields'].index(name)

    def _notes_of(self, m: dict) -> List[dict]:
        return [n for n in self.notes.values() if n['modelName'] == m['name']]

    def _reorder_note_fields(self, m: dict) -> None:
        for note in self._notes_of(m):
            note['fields'] = {f: {'value': note['fields'].get(f, {}).get('value', ''), 'order': i}
                              for i, f in enumerate(m['fields'])}

    def _do_modelFieldRename(self, params):  # noqa: N802
        m = self._model(params['modelName'])
        old, new = params['oldFieldName'], params['newFieldName']
        index = self._field_index(m, old)
        if new in m['fields'] and new != old:
            raise RuntimeError(f'field already exists: {new}')
        m['fields'][index] = new
        for note in self._notes_of(m):
            note['fields'][new] = note['fields'].pop(old)
        self._reorder_note_fields(m)
        return None

    def _do_modelFieldReposition(self, params):  # noqa: N802
        m = self._model(params['modelName'])
        index = self._field_index(m, params['fieldName'])
        for key in ('fields', 'descriptions', 'fonts', 'sizes'):
            value = m[key].pop(index)
            m[key].insert(min(params['index'], len(m[key])), value)
        self._reorder_note_fields(m)
        return None

    def _do_modelFieldAdd(self, params):  # noqa: N802
        m = self._model(params['modelName'])
        name = params['fieldName']
        if name in m['fields']:
            return None
        index = params.get('index', len(m['fields']))
        for key, value in (('fields', name), ('descriptions', ''), ('fonts', 'Arial'),
                           ('sizes', 20)):
            m[key].insert(min(index, len(m[key])), value)
        self._reorder_note_fields(m)
        return None

    def _do_modelFieldRemove(self, params):  # noqa: N802
        m = self._model(params['modelName'])
        index = self._field_index(m, params['fieldName'])
        for key in ('fields', 'descriptions', 'fonts', 'sizes'):
            m[key].pop(index)
        for note in self._notes_of(m):
            note['fields'].pop(params['fieldName'], None)
        self._reorder_note_fields(m)
        return None

    def _do_modelFieldSetFont(self, params):  # noqa: N802
        m = self._model(params['modelName'])
        m['fonts'][self._field_index(m, params['fieldName'])] = params['font']
        return None

    def _do_modelFieldSetFontSize(self, params):  # noqa: N802
        m = self._model(params['modelName'])
        m['sizes'][self._field_index(m, params['fieldName'])] = params['fontSize']
        return None

    def _do_modelFieldSetDescription(self, params):  # noqa: N802
        m = self._model(params['modelName'])
        m['descriptions'][self._field_index(m, params['fieldName'])] = params['description']
        return True

    # ----------------------------------------------------------------- media

    def _do_getMediaFilesNames(self, params):  # noqa: N802
        pattern = params.get('pattern', '*')
        return sorted(n for n in self.media if fnmatch.fnmatchcase(n, pattern))

    def _do_retrieveMediaFile(self, params):  # noqa: N802
        data = self.media.get(params['filename'])
        return False if data is None else base64.b64encode(data).decode('ascii')

    def _do_storeMediaFile(self, params):  # noqa: N802
        if 'url' in params or 'path' in params:
            raise RuntimeError('the fake refuses url and path: WIMI sends bytes only')
        name = params['filename']
        data = base64.b64decode(params['data'])
        existing = self.media.get(name)
        if existing is not None and existing != data and not params.get('deleteExisting'):
            stem, dot, ext = name.rpartition('.')
            digest = hashlib.sha1(data).hexdigest()[:8]
            name = f'{stem}-{digest}.{ext}' if dot else f'{name}-{digest}'
        self.media[name] = data
        return name

    def _do_deleteMediaFile(self, params):  # noqa: N802
        self.media.pop(params['filename'], None)
        return None

    # ------------------------------------------------------------ statistics

    def _do_getNumCardsReviewedToday(self, params):  # noqa: N802
        return self.reviewed_today

    def _do_getNumCardsReviewedByDay(self, params):  # noqa: N802
        return [list(row) for row in self.reviewed_by_day]

    def _do_getCollectionStatsHTML(self, params):  # noqa: N802
        return self.stats_html

    def _deck_review_rows(self, deck: str) -> List[list]:
        rows = []
        for cid, reviews in self.reviews.items():
            card = self.cards.get(cid)
            if card is None or card['deckName'] != deck:
                continue
            for r in reviews:
                rows.append([r['id'], cid, r.get('usn', -1), r.get('ease', 3), r.get('ivl', 0),
                             r.get('lastIvl', 0), r.get('factor', 0), r.get('time', 0),
                             r.get('type', 1)])
        return sorted(rows)

    def _do_cardReviews(self, params):  # noqa: N802
        return [r for r in self._deck_review_rows(params['deck']) if r[0] > params['startID']]

    def _do_getLatestReviewID(self, params):  # noqa: N802
        rows = self._deck_review_rows(params['deck'])
        return rows[-1][0] if rows else 0

    # ------------------------------------------------------------------ gui

    def _do_guiBrowse(self, params):  # noqa: N802
        return list(self.searches.get(params.get('query', ''), []))

    def _do_guiSelectNote(self, params):  # noqa: N802
        return params['note'] in self.cards

    def _do_guiEditNote(self, params):  # noqa: N802
        self._note(params['note'])
        return None

    # --------------------------------------------------------------- API v1

    def _answer_v1(self, body: bytes):
        """``(status, body)`` for ``/api/v1``."""
        if self.delay_s:
            time.sleep(self.delay_s)
        try:
            request = json.loads(body.decode('utf-8'))
        except (UnicodeDecodeError, json.JSONDecodeError):
            request = None
        with self._lock:
            self.v1_requests.append(request)
        if self.v1_http_status is not None:
            return self.v1_http_status, b''
        if not self.v1:
            # An add-on without v1 serves every path as its legacy API; a body
            # with no ``action`` is an unsupported action there.
            return 200, (self.v1_absent_reply if self.v1_absent_reply is not None
                         else self._envelope(None, _UNSUPPORTED))
        if not isinstance(request, dict) or request.get('jsonrpc') != '2.0':
            return 200, self._rpc(None, error=(-32600, 'Invalid request', 'invalidRequest'))
        request_id = request.get('id')
        method = request.get('method')
        delay = self.delays.get(method)
        if delay:
            time.sleep(delay)
        if method in self.fail_actions:
            return 200, self._rpc(request_id,
                                  error=(1009, self.fail_actions[method], 'invalidState'))
        handler = {
            'api.describe': self._v1_describe,
            'noteTypes.deleteUnused': self._v1_delete_unused,
            'decks.update': self._v1_decks_update,
            'collection.get': self._v1_collection_get,
            'deckPresets.get': self._v1_preset_get,
            'deckPresets.update': self._v1_preset_update,
            'operations.get': self._v1_operation_get,
        }.get(method)
        if handler is None or method in self.missing_actions:
            return 200, self._rpc(request_id, error=(-32601, 'Method not found', 'methodNotFound'))
        try:
            with self._lock:
                result = handler(request.get('params') or {})
        except LookupError as exc:
            return 200, self._rpc(request_id, error=(1001, str(exc), 'notFound'))
        return 200, self._rpc(request_id, result=result)

    @staticmethod
    def _rpc(request_id, *, result=None, error=None) -> bytes:
        reply: Dict[str, Any] = {'jsonrpc': '2.0', 'id': request_id}
        if error is not None:
            code, message, kind = error
            reply['error'] = {'code': code, 'message': message, 'data': {'type': kind}}
        else:
            reply['result'] = result
        return json.dumps(reply).encode('utf-8')

    def _v1_describe(self, params):
        methods = [m for m in ('api.describe', 'noteTypes.deleteUnused', 'decks.update',
                               'collection.get', 'deckPresets.get', 'deckPresets.update',
                               'operations.get')
                   if m not in self.missing_actions]
        return {'apiMajor': 1, 'ankiVersion': '25.02', 'schema': {},
                'methods': [{'name': m} for m in methods], 'limits': {}}

    def _v1_delete_unused(self, params):
        items = []
        for index, ref in enumerate(params['noteTypes']):
            name = ref.get('name')
            if name is None:
                by_id = {str(m['id']): n for n, m in self.models.items()}
                name = by_id.get(str(ref.get('id')))
            if name not in self.models:
                items.append({'index': index, 'error': {
                    'code': 1001, 'message': 'Note type not found.', 'data': {'type': 'notFound'}}})
            elif self._notes_of(self.models[name]):
                items.append({'index': index, 'error': {
                    'code': 1008, 'message': 'Note type is in use.', 'data': {'type': 'conflict'}}})
            else:
                del self.models[name]
                items.append({'index': index, 'result': {'ok': True}})
        return {'items': items}

    def _v1_decks_update(self, params):
        old = params['deck'].get('name')
        new = params['name']
        if old not in self.decks:
            raise LookupError('Deck not found.')
        for deck in [d for d in self.decks if d == old or d.startswith(old + '::')]:
            renamed = new + deck[len(old):]
            self.decks[renamed] = self.decks.pop(deck)
            if deck in self.deck_presets:
                self.deck_presets[renamed] = self.deck_presets.pop(deck)
            for card in self.cards.values():
                if card['deckName'] == deck:
                    card['deckName'] = renamed
        preset = self.deck_presets.get(new)
        return {'id': str(self.decks[new]), 'name': new, 'kind': 'normal',
                'presetId': None if preset is None else str(preset)}

    # -- API v1 deck presets (#1203 comment 16652)

    def _v1_collection_get(self, params):
        return {'profile': self.profile or 'User 1', 'session': 's1',
                'scheduler': 'fsrs' if self.fsrs else 'sm2'}

    def _v1_preset(self, ref: dict) -> dict:
        for preset in self.presets.values():
            if str(preset['id']) == str(ref.get('id')) or preset['name'] == ref.get('name'):
                return preset
        raise LookupError('Preset not found.')

    @staticmethod
    def _legacy_get(preset: dict, path: str):
        node = preset
        for part in path.split('.'):
            if not isinstance(node, dict) or part not in node:
                return None
            node = node[part]
        return node

    def _v1_settings(self, preset: dict) -> dict:
        out = {}
        for name, path in V1_SETTING_KEYS.items():
            value = self._legacy_get(preset, path)
            if value is not None:
                out[name] = copy.deepcopy(value)
        return out

    def _v1_preset_get(self, params):
        preset = self._v1_preset(params['preset'])
        return {'id': str(preset['id']), 'name': preset['name'],
                'settings': self._v1_settings(preset), 'modifiedAt': 0}

    def _v1_preset_update(self, params):
        preset = self._v1_preset(params['preset'])
        settings = params.get('settings') or {}
        reschedule = bool(params.get('rescheduleFsrs', False))
        key = f'op{len(self.operations) + 1}'
        record = {'operationId': key, 'method': 'deckPresets.update', 'session': None,
                  'createdAt': 0, 'updatedAt': 0, 'cancellable': False, 'progress': None}
        if reschedule and not self.fsrs_reschedule:
            record.update(state='failed', error={
                'code': 1006, 'message': 'This Anki release cannot reschedule cards with FSRS.',
                'data': {'type': 'unsupportedCapability'}})
        elif any(name not in V1_SETTING_KEYS for name in settings):
            bad = next(n for n in settings if n not in V1_SETTING_KEYS)
            record.update(state='failed', error={
                'code': 1006, 'message': f'This Anki release has no preset setting {bad}.',
                'data': {'type': 'unsupportedCapability'}})
        else:
            for name, value in settings.items():
                parts = V1_SETTING_KEYS[name].split('.')
                node = preset
                for part in parts[:-1]:
                    node = node[part]
                node[parts[-1]] = copy.deepcopy(value)
            if reschedule:
                self.reschedules.append({'preset_id': preset['id'],
                                         'settings': copy.deepcopy(settings)})
            record.update(state='succeeded', result={
                'id': str(preset['id']), 'name': preset['name'],
                'settings': self._v1_settings(preset), 'modifiedAt': 0})
        record['_polls_running'] = self.operation_polls_running
        self.operations[key] = record
        return {'operationId': key, 'method': 'deckPresets.update', 'session': None}

    def _v1_operation_get(self, params):
        record = self.operations.get(params['operationId'])
        if record is None:
            raise LookupError('Operation not found.')
        if record['_polls_running'] > 0:
            record['_polls_running'] -= 1
            return {k: v for k, v in record.items()
                    if k not in ('_polls_running', 'result', 'error', 'state')} | {
                        'state': 'running'}
        return {k: v for k, v in record.items() if k != '_polls_running'}
