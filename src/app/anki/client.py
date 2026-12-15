"""A database-free client for the student's own AnkiConnect (#784 Wave 1).

This module is the **whole** of what runs on the Anki worker thread
(``jobs.py``), so it imports nothing from Qt and nothing from ``database`` --
``tests/app/test_anki_jobs.py`` asserts that statically, as the speech jobs'
tests do for theirs. Everything else about talking to Anki lives here so that
the rules below are stated once.

Four rules, each a decision rather than a default
-------------------------------------------------

1. **Loopback only, and by address.** The host is ``127.0.0.1`` and is not a
   parameter (owner, #784 decision 4). It is the address and not the name
   ``localhost`` because on macOS ``localhost`` may resolve to ``::1`` first,
   and AnkiConnect listens on IPv4 by default -- a connection refused there is
   indistinguishable from "Anki is closed".
2. **No proxy, ever.** The opener is built with ``ProxyHandler({})``. A bare
   ``urlopen`` honours ``HTTP_PROXY`` from the environment, and with no
   ``NO_PROXY`` entry for the address it sends the request -- the student's
   search terms and card ids -- to the proxy instead of to this machine.
   That is the no-network rule (#433) broken by an environment variable the
   student may not know is set. ``test_an_environment_proxy_is_ignored``
   carries the control that shows a default opener does exactly that.
3. **Bounded reads.** Every response is read with a ceiling and refused as
   ``TOO_LARGE`` past it, before the remainder is read. The owner chose to
   cache every field without a cap (#784 decision 3); that is a storage
   decision, and a ceiling on one HTTP response is a different one, there so a
   misbehaving listener on the port cannot exhaust memory.
4. **The question id cannot change the search.** ``build_search`` escapes
   Anki's search metacharacters in the id and refuses an id containing
   whitespace, which Anki's syntax cannot express inside an unquoted term. The
   plugin substituted the id raw, so an id containing a space, a quote or
   ``OR`` changed which cards matched.
5. **Some requests are never sent** (#1203). ``sync`` (owner, #1203 Q15:
   "never sync"), ``storeMediaFile`` with a ``url`` or ``path``, and a
   nested ``multi`` are refused by ``check_allowed`` before anything goes on
   the wire, in ``invoke`` and inside ``multi`` alike. ``storeMediaFile``'s
   ``url`` and ``path`` make Anki fetch from the network or read any file on
   disk, which would bypass the image intake (#1153).
   ``tests/app/test_anki_client_actions.py`` sweeps the source for them too.
   A note's ``audio``/``video``/``picture`` attachments are **allowed**, url
   and path included, and pass through unchanged (owner on PR #1210, "Drop
   it"): only ``storeMediaFile``'s sources are refused.

#1203 Wave 0 widened the eight actions #784 used to the inventory in
``docs/planning/ASSISTANT_ANKI_PLAN.md``, plus ``apiReflect``,
``getActiveProfile``, a per-slot ``multi`` (``multi_items``) and a minimal
API v1 path for three methods (``V1_METHODS``). The #784 methods are
unchanged. #1203 comment 16652 (owner, "Use the new call") added four more,
all for rescheduling cards with FSRS on a deck-options change, which version
6's ``saveDeckConfig`` never does: ``collection.get``, ``deckPresets.get``,
``deckPresets.update`` and ``operations.get``.

Nothing here knows what a WIMI entry, exam or question bank is. The caller
decides what to ask for; this module says what Anki answered.
"""

from __future__ import annotations

import base64
import binascii
import json
import socket
import urllib.error
import urllib.request
from typing import Any, Callable, Dict, Iterable, List, NamedTuple, Optional, Sequence

from .errors import AnkiError, AnkiErrorKind

#: AnkiConnect's API version this client speaks. Every request carries it,
#: including each action inside ``multi`` -- an inner action without one is
#: treated by AnkiConnect as version 4, whose response shape differs (the
#: plugin's unused ``_anki_multi`` had exactly that latent bug).
API_VERSION = 6

#: Fixed by decision; see rule 1.
HOST = '127.0.0.1'

#: AnkiConnect's own default port.
DEFAULT_PORT = 8765

#: Seconds for the ``version`` ping, which answers instantly when Anki is
#: open. Kept short so a Settings page asking "is Anki there?" says no quickly.
PING_TIMEOUT_S = 2.0

#: Seconds for every other request. ``getReviewsOfCards`` over many cards is
#: the slowest call the feature makes.
REQUEST_TIMEOUT_S = 10.0

#: Rule 3's ceiling on any one response body, in bytes.
MAX_RESPONSE_BYTES = 64 * 1024 * 1024

#: How many items one ``multi`` request of a large change carries (#1203
#: Design 2, owner's Q13 "No limit"): a change of any size is sent in
#: requests of at most this many, so no one answer nears
#: ``MAX_RESPONSE_BYTES``.
CHUNK_ITEMS = 100

#: The placeholder a search template must contain.
QID_PLACEHOLDER = '{{qid}}'

#: Characters Anki's search syntax treats specially, each escaped with a
#: backslash so the id matches literally. Backslash first, so the escapes
#: added for the others are not themselves escaped.
_SEARCH_METACHARACTERS = ('\\', '"', '*', '_', ':', '(', ')')

#: ``transport(url, body, timeout, max_bytes) -> response bytes``.
Transport = Callable[[str, bytes, float, int], bytes]

#: Where AnkiConnect's API v1 (JSON-RPC 2.0) listens, beside the legacy API.
V1_PATH = '/api/v1'

#: The only API v1 methods this client may call (#1203 *Design, 10*):
#: whether v1 is there, deleting an unused note type, and renaming a deck,
#: which version 6 cannot do; and, since #1203 comment 16652, the four a
#: deck-options change that reschedules every card with FSRS needs
#: (``collection.get`` for whether FSRS is on, ``deckPresets.get`` and
#: ``deckPresets.update`` with ``rescheduleFsrs``, and ``operations.get``,
#: because ``deckPresets.update`` answers with an operation to wait for).
#: Nothing else uses v1.
V1_METHODS = frozenset({'api.describe', 'noteTypes.deleteUnused', 'decks.update',
                        'collection.get', 'deckPresets.get', 'deckPresets.update',
                        'operations.get'})

#: What WIMI says when Anki answers ``unsupportedCapability`` to a reschedule
#: (AnkiConnect 26.10.11.0+ on an Anki whose deck-options update has no
#: ``fsrs_reschedule``: *"This Anki release cannot reschedule cards with
#: FSRS."*). Anki refuses before it changes anything.
FSRS_RESCHEDULE_UNSUPPORTED_MESSAGE = (
    "This version of Anki cannot reschedule cards with FSRS, so nothing was "
    "changed. Updating Anki would let it.")

#: How long a ``deckPresets.update`` operation is waited for, and how often
#: ``operations.get`` is asked (a reschedule of a large collection is slow).
OPERATION_WAIT_S = 300.0
OPERATION_POLL_S = 0.25

#: HTTP statuses that mean "there is no API v1 here" rather than a failure.
_V1_ABSENT_STATUSES = frozenset({404, 405, 501})

#: Rule 5: actions this client never sends, whoever asks (#1203 *Design*).
#: ``sync`` because the owner said never (Q15): a full sync makes Anki ask the
#: student for a direction and every other request waits, then fails.
FORBIDDEN_ACTIONS = frozenset({'sync'})

#: Rule 5: ``storeMediaFile`` keys that make Anki fetch or read the bytes
#: itself -- ``url`` from the network, ``path`` from any file on disk. Both
#: would bypass the image intake (#1153), so only ``data`` is ever sent.
FORBIDDEN_MEDIA_SOURCES = frozenset({'url', 'path'})

#: The note-level attachments ``addNote``, ``addNotes`` and
#: ``updateNoteFields`` accept. Each may carry a ``url`` or ``path``; they
#: are **not** refused (owner on PR #1210: "Drop it") and are passed through
#: as given.
NOTE_ATTACHMENTS = ('audio', 'video', 'picture')


class HttpStatusError(AnkiError):
    """An HTTP error status from the port: ``PROTOCOL`` with the status kept.

    The legacy API never answers with one, so for it this is simply
    ``PROTOCOL``; the API v1 path reads ``status`` to tell "no v1 here" from a
    real failure.
    """

    def __init__(self, status: int, detail: str = '') -> None:
        super().__init__(AnkiErrorKind.PROTOCOL, detail)
        self.status = status


class MultiItem(NamedTuple):
    """One slot of a ``multi`` answer (``AnkiConnectClient.multi_items``)."""

    action: str
    ok: bool
    result: Any
    error: Optional[str]


def check_allowed(action: str, params: Optional[dict]) -> None:
    """Refuse a request rule 5 forbids, with ``ValueError``, before it is sent.

    Applied by ``invoke`` and to every inner action of ``multi``, so neither a
    typed wrapper nor a hand-built request can send one.
    """
    if action in FORBIDDEN_ACTIONS:
        raise ValueError(f'WIMI never sends {action!r} to Anki')
    if action == 'multi':
        for inner in (params or {}).get('actions') or []:
            if not isinstance(inner, dict):
                raise ValueError('a multi action is an object')
            if inner.get('action') == 'multi':
                raise ValueError('WIMI does not nest multi')
            check_allowed(inner.get('action'), inner.get('params'))
        return
    params = params or {}
    if action == 'storeMediaFile':
        sources = FORBIDDEN_MEDIA_SOURCES.intersection(params)
        if sources:
            raise ValueError(
                'storeMediaFile is sent bytes only, never '
                + ' or '.join(sorted(sources)))


# ----------------------------------------------------------------- searching

def escape_search_term(value: str) -> str:
    """``value`` as a literal inside one Anki search term.

    Raises ``AnkiError(INVALID_SEARCH)`` for an empty value or one containing
    whitespace: outside quotes a space ends the term, and the term is the
    template's, so quoting the id alone would not keep it inside the term the
    template wrote (``tag:#A::{{qid}}`` with ``"1 2"`` substituted is
    ``tag:#A::"1 2"``, which Anki reads as two terms).
    """
    text = (value or '').strip()
    if not text:
        raise AnkiError(AnkiErrorKind.INVALID_SEARCH, 'the question id is empty')
    if any(ch.isspace() for ch in text):
        raise AnkiError(
            AnkiErrorKind.INVALID_SEARCH,
            f'the question id {text!r} contains a space, which an Anki search '
            'term cannot hold',
        )
    for ch in _SEARCH_METACHARACTERS:
        text = text.replace(ch, '\\' + ch)
    # A leading '-' negates a term; escaped, it is a literal hyphen.
    if text.startswith('-'):
        text = '\\' + text
    return text


def validate_template(template: str) -> str:
    """The template, stripped, or ``AnkiError(INVALID_SEARCH)`` with a reason.

    A template without the placeholder would find the same cards for every
    question in the bank -- a search that is valid to Anki and wrong for every
    entry it is attached to -- so it is refused rather than accepted.
    """
    text = (template or '').strip()
    if not text:
        raise AnkiError(AnkiErrorKind.INVALID_SEARCH, 'the search template is empty')
    if QID_PLACEHOLDER not in text:
        raise AnkiError(
            AnkiErrorKind.INVALID_SEARCH,
            f'the search template has no {QID_PLACEHOLDER}, so it would find '
            'the same cards for every question',
        )
    return text


def build_search(template: str, question_id: str) -> str:
    """``template`` with every ``{{qid}}`` replaced by the escaped id."""
    return validate_template(template).replace(
        QID_PLACEHOLDER, escape_search_term(question_id)
    )


# ----------------------------------------------------------------- transport

def _urllib_transport(url: str, body: bytes, timeout: float, max_bytes: int) -> bytes:
    """The real transport: one POST, no proxy, a bounded read."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    request = urllib.request.Request(
        url, data=body, method='POST',
        headers={'Content-Type': 'application/json'},
    )
    try:
        with opener.open(request, timeout=timeout) as response:
            data = response.read(max_bytes + 1)
    except urllib.error.HTTPError as exc:
        raise HttpStatusError(exc.code, f'HTTP {exc.code} from {url}') from exc
    except urllib.error.URLError as exc:
        raise AnkiError(AnkiErrorKind.UNAVAILABLE, str(exc.reason)) from exc
    except (socket.timeout, TimeoutError) as exc:
        raise AnkiError(AnkiErrorKind.UNAVAILABLE, f'timed out after {timeout} s') from exc
    except OSError as exc:  # reset mid-read, refused after accept
        raise AnkiError(AnkiErrorKind.UNAVAILABLE, str(exc)) from exc
    if len(data) > max_bytes:
        raise AnkiError(
            AnkiErrorKind.TOO_LARGE,
            f'the response exceeded {max_bytes} bytes',
        )
    return data


# -------------------------------------------------------------------- client

class AnkiConnectClient:
    """One conversation partner: AnkiConnect on this machine's ``port``.

    Stateless apart from its configuration, so a job may build one per run.
    ``transport`` is injectable so unit tests need no socket; the suite's
    integration tests use the real one against ``tests/_fake_ankiconnect.py``.
    """

    def __init__(
        self,
        port: int = DEFAULT_PORT,
        *,
        transport: Optional[Transport] = None,
        timeout: float = REQUEST_TIMEOUT_S,
        max_response_bytes: int = MAX_RESPONSE_BYTES,
    ) -> None:
        if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
            raise ValueError(f'port must be an integer from 1 to 65535, not {port!r}')
        self.port = port
        self.timeout = timeout
        self.max_response_bytes = max_response_bytes
        self._transport: Transport = transport or _urllib_transport
        self._v1_request_id = 0

    @property
    def url(self) -> str:
        return f'http://{HOST}:{self.port}'

    # ------------------------------------------------------------ the wire

    def invoke(self, action: str, params: Optional[dict] = None, *,
               timeout: Optional[float] = None) -> Any:
        """Call one action and return its ``result``, or raise ``AnkiError``.

        A request rule 5 forbids is refused with ``ValueError`` and not sent.
        """
        check_allowed(action, params)
        payload: Dict[str, Any] = {'action': action, 'version': API_VERSION}
        if params is not None:
            payload['params'] = params
        raw = self._transport(
            self.url,
            json.dumps(payload).encode('utf-8'),
            self.timeout if timeout is None else timeout,
            self.max_response_bytes,
        )
        return _unwrap(_decode(raw), action)

    def multi(self, actions: Sequence[dict]) -> List[Any]:
        """Run several actions in one request; one result per action, in order.

        Each element of ``actions`` is ``{'action': ..., 'params': {...}}``.
        An inner failure raises ``ACTION_FAILED`` naming the action, rather
        than returning a list in which one element is silently an error.
        """
        inner = [_inner_action(item) for item in actions]
        results = self.invoke('multi', {'actions': inner})
        if not isinstance(results, list) or len(results) != len(inner):
            raise AnkiError(
                AnkiErrorKind.PROTOCOL,
                f'multi returned {type(results).__name__} for {len(inner)} actions',
            )
        return [_unwrap(result, entry['action']) for result, entry in zip(results, inner)]

    # ------------------------------------------------------------ actions

    def version(self) -> int:
        """AnkiConnect's API version: the ping. Short timeout (``PING_TIMEOUT_S``)."""
        result = self.invoke('version', timeout=min(self.timeout, PING_TIMEOUT_S))
        if isinstance(result, bool) or not isinstance(result, int):
            raise AnkiError(AnkiErrorKind.PROTOCOL, f'version was {result!r}')
        return result

    def find_cards(self, query: str) -> List[int]:
        return _int_list(self.invoke('findCards', {'query': query}), 'findCards')

    def cards_info(self, card_ids: Iterable[int]) -> List[dict]:
        ids = _ids(card_ids)
        if not ids:
            return []
        result = self.invoke('cardsInfo', {'cards': ids})
        if not isinstance(result, list) or not all(isinstance(c, dict) for c in result):
            raise AnkiError(AnkiErrorKind.PROTOCOL, 'cardsInfo did not return a list of cards')
        return result

    def reviews_of_cards(self, card_ids: Iterable[int]) -> Dict[int, List[dict]]:
        """Every review of each card, keyed by card id (``getReviewsOfCards``).

        AnkiConnect keys its answer by the card id as a **string**; this turns
        the keys back into ints so a caller cannot look up ``1234`` and miss
        ``"1234"``. A card with no reviews maps to an empty list.
        """
        ids = _ids(card_ids)
        if not ids:
            return {}
        result = self.invoke('getReviewsOfCards', {'cards': ids})
        if not isinstance(result, dict):
            raise AnkiError(AnkiErrorKind.PROTOCOL, 'getReviewsOfCards did not return an object')
        out: Dict[int, List[dict]] = {card_id: [] for card_id in ids}
        for key, reviews in result.items():
            try:
                card_id = int(key)
            except (TypeError, ValueError):
                raise AnkiError(AnkiErrorKind.PROTOCOL, f'review key {key!r} is not a card id')
            if not isinstance(reviews, list):
                raise AnkiError(AnkiErrorKind.PROTOCOL, f'reviews for {key} are not a list')
            out[card_id] = reviews
        return out

    def retrieve_media_file(self, filename: str) -> Optional[bytes]:
        """The bytes of one file from Anki's media folder, or ``None`` if absent.

        AnkiConnect answers ``false`` for a file it does not have; that is a
        fact about the collection, not a failure, so it is ``None`` here.
        """
        result = self.invoke('retrieveMediaFile', {'filename': filename})
        if result is False or result is None:
            return None
        if not isinstance(result, str):
            raise AnkiError(AnkiErrorKind.PROTOCOL, 'retrieveMediaFile did not return base64')
        try:
            return base64.b64decode(result, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise AnkiError(AnkiErrorKind.PROTOCOL, 'retrieveMediaFile returned invalid base64') from exc

    def suspend(self, card_ids: Iterable[int]) -> None:
        self._suspension('suspend', card_ids)

    def unsuspend(self, card_ids: Iterable[int]) -> None:
        self._suspension('unsuspend', card_ids)

    def _suspension(self, action: str, card_ids: Iterable[int]) -> None:
        ids = _ids(card_ids)
        if not ids:
            # The plugin built ``IN ()`` from an empty list; refuse instead.
            raise ValueError(f'{action} needs at least one card id')
        self.invoke(action, {'cards': ids})

    # ======================================================================
    # #1203 Wave 0: the actions the assistant's Anki tools will need.
    #
    # The wrappers below are thin on purpose: each sends one action with its
    # parameters checked and parses the answer into the shape its docstring
    # names, raising ``PROTOCOL`` when Anki's answer is not that shape. None
    # of them decides *whether* a change should be made; that is the
    # proposal store's business (#1203 Waves 1 and 3-5). A read given an
    # empty id list sends nothing and answers empty; a change given one is
    # refused with ``ValueError``, as ``suspend`` always was.
    # ======================================================================

    # ---------------------------------------------------------- capability

    def api_reflect(self, actions: Optional[Iterable[str]] = None) -> List[str]:
        """The actions this AnkiConnect has (``apiReflect``, scope ``actions``).

        With ``actions`` given, the answer is the subset of those the add-on
        has; without it, every action. An add-on that does not support the
        ``actions`` scope answers ``{"scopes": []}``, which is an empty list
        here.
        """
        params: Dict[str, Any] = {'scopes': ['actions']}
        if actions is not None:
            params['actions'] = _str_list_arg(actions, 'action names')
        result = _dict(self.invoke('apiReflect', params), 'apiReflect')
        names = result.get('actions')
        if names is None:
            return []
        return _str_list(names, 'apiReflect')

    def missing_actions(self, actions: Iterable[str]) -> List[str]:
        """Those of ``actions`` this AnkiConnect does not have, in the order given."""
        wanted = _str_list_arg(actions, 'action names')
        if not wanted:
            return []
        have = set(self.api_reflect(wanted))
        return [name for name in wanted if name not in have]

    def require_actions(self, actions: Iterable[str]) -> None:
        """Raise ``ACTION_MISSING`` naming each of ``actions`` the add-on lacks."""
        missing = self.missing_actions(actions)
        if missing:
            raise AnkiError(
                AnkiErrorKind.ACTION_MISSING,
                'this AnkiConnect does not have ' + ', '.join(missing),
            )

    def active_profile(self) -> Optional[str]:
        """The name of the Anki profile that is loaded, or ``None``."""
        result = self.invoke('getActiveProfile')
        if result is None:
            return None
        return _str(result, 'getActiveProfile')

    def multi_items(self, actions: Sequence[dict]) -> List['MultiItem']:
        """``multi`` with one ``MultiItem`` per action, failures included.

        AnkiConnect's ``multi`` is **not atomic**: an item's error sits in its
        own slot and later items still run. ``multi`` above raises on the
        first failed item, which suits a read; a change has to know which
        items were made, so this answers every slot. A slot that is not an
        envelope at all is still ``PROTOCOL`` for the whole call, because then
        nothing in the answer can be trusted.
        """
        inner = [_inner_action(item) for item in actions]
        if not inner:
            return []
        results = self.invoke('multi', {'actions': inner})
        if not isinstance(results, list) or len(results) != len(inner):
            raise AnkiError(
                AnkiErrorKind.PROTOCOL,
                f'multi returned {type(results).__name__} for {len(inner)} actions',
            )
        items = []
        for envelope, entry in zip(results, inner):
            if (not isinstance(envelope, dict) or 'result' not in envelope
                    or 'error' not in envelope):
                raise AnkiError(
                    AnkiErrorKind.PROTOCOL,
                    f'multi: the answer for {entry["action"]} is not an envelope',
                )
            error = envelope['error']
            items.append(MultiItem(
                entry['action'], error is None,
                envelope['result'] if error is None else None,
                None if error is None else str(error),
            ))
        return items

    def multi_items_chunked(self, actions: Sequence[dict],
                            size: int = CHUNK_ITEMS) -> List['MultiItem']:
        """``multi_items`` for a change of any size (#1203, owner's Q13): one
        request per ``size`` actions, in order, one ``MultiItem`` per action.

        A request that fails as a whole after an earlier one went through
        does not raise, because the earlier items were made and a change
        has to say so: every item of it and of the requests after it is a
        failed slot carrying why. If the FIRST request fails, nothing was
        made and the error is raised as it is.
        """
        if isinstance(size, bool) or not isinstance(size, int) or size < 1:
            raise ValueError('chunk size must be a positive integer')
        items: List[MultiItem] = []
        actions = list(actions)
        for start in range(0, len(actions), size):
            chunk = actions[start:start + size]
            try:
                items.extend(self.multi_items(chunk))
            except AnkiError as exc:
                if start == 0:
                    raise
                why = f'not made: {exc.detail or exc.kind.value}'
                for entry in actions[start:]:
                    items.append(MultiItem(_inner_action(entry)['action'], False,
                                           None, why))
                break
        return items

    # --------------------------------------------------------------- notes

    def find_notes(self, query: str) -> List[int]:
        return _int_list(self.invoke('findNotes', {'query': _str_arg(query, 'query')}),
                         'findNotes')

    def notes_info(self, note_ids: Iterable[int]) -> List[dict]:
        """One ``notesInfo`` record per id, in order; a missing note is ``{}``."""
        ids = _ids(note_ids, 'note')
        if not ids:
            return []
        return _dict_list(self.invoke('notesInfo', {'notes': ids}), 'notesInfo', len(ids))

    def notes_mod_time(self, note_ids: Iterable[int]) -> List[dict]:
        ids = _ids(note_ids, 'note')
        if not ids:
            return []
        return _dict_list(self.invoke('notesModTime', {'notes': ids}), 'notesModTime', len(ids))

    def note_tags(self, note_id: int) -> List[str]:
        return _str_list(self.invoke('getNoteTags', {'note': _id(note_id, 'note')}),
                         'getNoteTags')

    def tags(self) -> List[str]:
        return _str_list(self.invoke('getTags'), 'getTags')

    def can_add_notes(self, notes: Sequence[dict]) -> List[dict]:
        """``[{'canAdd': bool, 'error': str or None}]``, one per note.

        Uses ``canAddNotesWithErrorDetail`` so a refusal carries Anki's own
        reason. An add-on without it gets ``canAddNotes``, whose booleans are
        turned into the same shape with no reason.
        """
        checked = [_note_arg(note) for note in notes]
        if not checked:
            return []
        try:
            result = self.invoke('canAddNotesWithErrorDetail', {'notes': checked})
        except AnkiError as exc:
            if exc.kind is not AnkiErrorKind.ACTION_FAILED or 'unsupported action' not in exc.detail:
                raise
            flags = _bool_list(self.invoke('canAddNotes', {'notes': checked}),
                               'canAddNotes', len(checked))
            return [{'canAdd': flag, 'error': None} for flag in flags]
        rows = _dict_list(result, 'canAddNotesWithErrorDetail', len(checked))
        out = []
        for row in rows:
            if not isinstance(row.get('canAdd'), bool):
                raise AnkiError(AnkiErrorKind.PROTOCOL,
                                'canAddNotesWithErrorDetail: canAdd is not a boolean')
            error = row.get('error')
            out.append({'canAdd': row['canAdd'],
                        'error': None if error is None else str(error)})
        return out

    def add_note(self, note: dict) -> int:
        """Add one note; its new id. ``note`` is ``{deckName, modelName, fields, tags}``."""
        return _int(self.invoke('addNote', {'note': _note_arg(note)}), 'addNote')

    def add_notes(self, notes: Sequence[dict]) -> List[Optional[int]]:
        """Add several notes; one id per note, in order.

        The add-on read for #1203 refuses the whole batch when any note fails
        its check; an older one puts ``null`` in a failed slot, which is kept
        as ``None`` rather than guessed at.
        """
        checked = [_note_arg(note) for note in notes]
        if not checked:
            raise ValueError('addNotes needs at least one note')
        result = self.invoke('addNotes', {'notes': checked})
        if not isinstance(result, list) or len(result) != len(checked) or not all(
            x is None or (isinstance(x, int) and not isinstance(x, bool)) for x in result
        ):
            raise AnkiError(AnkiErrorKind.PROTOCOL, 'addNotes did not return one id per note')
        return result

    def update_note_fields(self, note_id: int, fields: Dict[str, str], *,
                           audio: Optional[list] = None, video: Optional[list] = None,
                           picture: Optional[list] = None) -> None:
        """Set fields; ``audio``/``video``/``picture`` attachments pass through as given."""
        note: Dict[str, Any] = {'id': _id(note_id, 'note'), 'fields': _fields_arg(fields)}
        note.update(_attachments_arg({'audio': audio, 'video': video, 'picture': picture}))
        self.invoke('updateNoteFields', {'note': note})

    def update_note(self, note_id: int, *, fields: Optional[Dict[str, str]] = None,
                    tags: Optional[Iterable[str]] = None) -> None:
        """Fields and/or tags of one note in one action. ``tags`` replaces them all."""
        note: Dict[str, Any] = {'id': _id(note_id, 'note')}
        if fields is not None:
            note['fields'] = _fields_arg(fields)
        if tags is not None:
            note['tags'] = _tag_names(tags)
        if len(note) == 1:
            raise ValueError('updateNote needs fields or tags')
        self.invoke('updateNote', {'note': note})

    def add_tags(self, note_ids: Iterable[int], tags: Iterable[str]) -> None:
        self._tag_change('addTags', note_ids, tags)

    def remove_tags(self, note_ids: Iterable[int], tags: Iterable[str]) -> None:
        self._tag_change('removeTags', note_ids, tags)

    def _tag_change(self, action: str, note_ids: Iterable[int], tags: Iterable[str]) -> None:
        ids = _ids(note_ids, 'note')
        if not ids:
            raise ValueError(f'{action} needs at least one note id')
        names = _tag_names(tags)
        if not names:
            raise ValueError(f'{action} needs at least one tag')
        # AnkiConnect takes these tags as one space-separated string.
        self.invoke(action, {'notes': ids, 'tags': ' '.join(names)})

    def update_note_tags(self, note_id: int, tags: Iterable[str]) -> None:
        """Replace one note's tags with ``tags``."""
        self.invoke('updateNoteTags', {'note': _id(note_id, 'note'),
                                       'tags': _tag_names(tags)})

    def delete_notes(self, note_ids: Iterable[int]) -> None:
        """Delete notes, **with all their cards and review history**."""
        ids = _ids(note_ids, 'note')
        if not ids:
            raise ValueError('deleteNotes needs at least one note id')
        self.invoke('deleteNotes', {'notes': ids})

    # --------------------------------------------------------------- cards

    def cards_to_notes(self, card_ids: Iterable[int]) -> List[int]:
        ids = _ids(card_ids)
        if not ids:
            return []
        return _int_list(self.invoke('cardsToNotes', {'cards': ids}), 'cardsToNotes')

    def cards_mod_time(self, card_ids: Iterable[int]) -> List[dict]:
        ids = _ids(card_ids)
        if not ids:
            return []
        return _dict_list(self.invoke('cardsModTime', {'cards': ids}), 'cardsModTime', len(ids))

    def are_suspended(self, card_ids: Iterable[int]) -> List[Optional[bool]]:
        """One flag per card; ``None`` for a card Anki does not have."""
        ids = _ids(card_ids)
        if not ids:
            return []
        return _bool_list(self.invoke('areSuspended', {'cards': ids}), 'areSuspended',
                          len(ids), allow_none=True)

    def are_due(self, card_ids: Iterable[int]) -> List[bool]:
        ids = _ids(card_ids)
        if not ids:
            return []
        return _bool_list(self.invoke('areDue', {'cards': ids}), 'areDue', len(ids))

    def intervals(self, card_ids: Iterable[int]) -> List[int]:
        """Each card's interval: negative is seconds, positive is days."""
        ids = _ids(card_ids)
        if not ids:
            return []
        result = _int_list(self.invoke('getIntervals', {'cards': ids}), 'getIntervals')
        if len(result) != len(ids):
            raise AnkiError(AnkiErrorKind.PROTOCOL, 'getIntervals did not return one per card')
        return result

    def ease_factors(self, card_ids: Iterable[int]) -> List[Optional[int]]:
        """SM-2 ease per card, in permille; ``None`` for a missing card."""
        ids = _ids(card_ids)
        if not ids:
            return []
        result = self.invoke('getEaseFactors', {'cards': ids})
        if not isinstance(result, list) or len(result) != len(ids) or not all(
            x is None or (isinstance(x, int) and not isinstance(x, bool)) for x in result
        ):
            raise AnkiError(AnkiErrorKind.PROTOCOL, 'getEaseFactors did not return one per card')
        return result

    def set_ease_factors(self, card_ids: Iterable[int], factors: Iterable[int]) -> List[bool]:
        """Set SM-2 ease (not FSRS difficulty); one success flag per card. Not undoable."""
        ids = _ids(card_ids)
        values = _ids(factors, 'ease factor')
        if not ids:
            raise ValueError('setEaseFactors needs at least one card id')
        if len(values) != len(ids):
            raise ValueError('setEaseFactors needs one ease factor per card')
        return _bool_list(self.invoke('setEaseFactors', {'cards': ids, 'easeFactors': values}),
                          'setEaseFactors', len(ids))

    def change_deck(self, card_ids: Iterable[int], deck: str) -> None:
        """Move cards to ``deck``, which Anki creates if it does not exist."""
        ids = _ids(card_ids)
        if not ids:
            raise ValueError('changeDeck needs at least one card id')
        self.invoke('changeDeck', {'cards': ids, 'deck': _str_arg(deck, 'deck')})

    def forget_cards(self, card_ids: Iterable[int]) -> None:
        """Reset cards to new. Not undoable."""
        self._card_change('forgetCards', card_ids)

    def relearn_cards(self, card_ids: Iterable[int]) -> None:
        """Send cards to relearning by recording real failed reviews. Not undoable."""
        self._card_change('relearnCards', card_ids)

    def _card_change(self, action: str, card_ids: Iterable[int]) -> None:
        ids = _ids(card_ids)
        if not ids:
            raise ValueError(f'{action} needs at least one card id')
        self.invoke(action, {'cards': ids})

    def set_due_date(self, card_ids: Iterable[int], days: str) -> bool:
        """Anki's *Set due date*; ``days`` in its syntax (``"0"``, ``"3-7"``, ``"1!"``)."""
        ids = _ids(card_ids)
        if not ids:
            raise ValueError('setDueDate needs at least one card id')
        return _bool(self.invoke('setDueDate', {'cards': ids, 'days': _str_arg(days, 'days')}),
                     'setDueDate')

    # --------------------------------------------------------------- decks

    def deck_names(self) -> List[str]:
        return _str_list(self.invoke('deckNames'), 'deckNames')

    def deck_names_and_ids(self) -> Dict[str, int]:
        return _name_to_id(self.invoke('deckNamesAndIds'), 'deckNamesAndIds')

    def decks_of_cards(self, card_ids: Iterable[int]) -> Dict[str, List[int]]:
        """``getDecks``: deck name to those of the given cards in it."""
        ids = _ids(card_ids)
        if not ids:
            return {}
        result = _dict(self.invoke('getDecks', {'cards': ids}), 'getDecks')
        return {name: _int_list(cards, 'getDecks') for name, cards in result.items()}

    def deck_stats(self, decks: Iterable[str]) -> Dict[int, dict]:
        """``getDeckStats`` keyed by deck id. Anki creates a deck it does not know."""
        names = _str_list_arg(decks, 'deck names')
        if not names:
            return {}
        result = _dict(self.invoke('getDeckStats', {'decks': names}), 'getDeckStats')
        return {_key_id(key, 'getDeckStats'): _dict(stats, 'getDeckStats')
                for key, stats in result.items()}

    def deck_name_from_id(self, deck_id: int) -> str:
        return _str(self.invoke('deckNameFromId', {'deckId': _id(deck_id, 'deck')}),
                    'deckNameFromId')

    def deck_config(self, deck: str) -> Optional[dict]:
        """The preset ``deck`` uses (steps, limits, FSRS ...), or ``None``."""
        result = self.invoke('getDeckConfig', {'deck': _str_arg(deck, 'deck')})
        if result is False or result is None:
            return None
        return _dict(result, 'getDeckConfig')

    def save_deck_config(self, config: dict) -> bool:
        """Write a preset. ``config`` must carry its ``id``; omitted keys are kept."""
        if not isinstance(config, dict):
            raise ValueError('a deck config is an object')
        _id(config.get('id'), 'preset')
        return _bool(self.invoke('saveDeckConfig', {'config': config}), 'saveDeckConfig')

    def set_deck_config_id(self, decks: Iterable[str], config_id: int) -> bool:
        names = _str_list_arg(decks, 'deck names')
        if not names:
            raise ValueError('setDeckConfigId needs at least one deck')
        return _bool(self.invoke('setDeckConfigId', {
            'decks': names, 'configId': _id(config_id, 'preset')}), 'setDeckConfigId')

    def clone_deck_config_id(self, name: str, clone_from: int) -> Optional[int]:
        """A new preset copied from ``clone_from``; its id, or ``None`` if the source is gone."""
        result = self.invoke('cloneDeckConfigId', {
            'name': _str_arg(name, 'name'), 'cloneFrom': _id(clone_from, 'preset')})
        if result is False:
            return None
        return _int(result, 'cloneDeckConfigId')

    def remove_deck_config_id(self, config_id: int) -> bool:
        return _bool(self.invoke('removeDeckConfigId', {'configId': _id(config_id, 'preset')}),
                     'removeDeckConfigId')

    def create_deck(self, deck: str) -> int:
        """The deck's id; an existing deck of that name is returned, not replaced."""
        return _int(self.invoke('createDeck', {'deck': _str_arg(deck, 'deck')}), 'createDeck')

    def delete_decks(self, decks: Iterable[str]) -> None:
        """Delete decks **and every card in them**. Not undoable.

        ``cardsToo`` is always sent ``true``: the add-on read for #1203
        refuses a delete without it, and Anki cannot delete a deck and keep
        its cards.
        """
        names = _str_list_arg(decks, 'deck names')
        if not names:
            raise ValueError('deleteDecks needs at least one deck')
        self.invoke('deleteDecks', {'decks': names, 'cardsToo': True})

    # ---------------------------------------------------------- note types

    def model_names(self) -> List[str]:
        return _str_list(self.invoke('modelNames'), 'modelNames')

    def model_names_and_ids(self) -> Dict[str, int]:
        return _name_to_id(self.invoke('modelNamesAndIds'), 'modelNamesAndIds')

    def find_models_by_name(self, names: Iterable[str]) -> List[dict]:
        wanted = _str_list_arg(names, 'note type names')
        if not wanted:
            return []
        return _dict_list(self.invoke('findModelsByName', {'modelNames': wanted}),
                          'findModelsByName', len(wanted))

    def find_models_by_id(self, model_ids: Iterable[int]) -> List[dict]:
        ids = _ids(model_ids, 'note type')
        if not ids:
            return []
        return _dict_list(self.invoke('findModelsById', {'modelIds': ids}),
                          'findModelsById', len(ids))

    def model_field_names(self, model: str) -> List[str]:
        return _str_list(self.invoke('modelFieldNames', {'modelName': _str_arg(model, 'model')}),
                         'modelFieldNames')

    def model_field_descriptions(self, model: str) -> List[str]:
        return _str_list(self.invoke('modelFieldDescriptions',
                                     {'modelName': _str_arg(model, 'model')}),
                         'modelFieldDescriptions')

    def model_fields_on_templates(self, model: str) -> Dict[str, List[List[str]]]:
        """Template name to ``[question-side fields, answer-side fields]``."""
        result = _dict(self.invoke('modelFieldsOnTemplates',
                                   {'modelName': _str_arg(model, 'model')}),
                       'modelFieldsOnTemplates')
        out = {}
        for name, sides in result.items():
            if not isinstance(sides, list) or len(sides) != 2:
                raise AnkiError(AnkiErrorKind.PROTOCOL,
                                'modelFieldsOnTemplates: a template is not two sides')
            out[name] = [_str_list(side, 'modelFieldsOnTemplates') for side in sides]
        return out

    def model_templates(self, model: str) -> Dict[str, Dict[str, str]]:
        """Template name to ``{'Front': html, 'Back': html}``. Code, not text."""
        result = _dict(self.invoke('modelTemplates', {'modelName': _str_arg(model, 'model')}),
                       'modelTemplates')
        out = {}
        for name, sides in result.items():
            sides = _dict(sides, 'modelTemplates')
            out[name] = {side: _str(value, 'modelTemplates') for side, value in sides.items()}
        return out

    def model_styling(self, model: str) -> str:
        result = _dict(self.invoke('modelStyling', {'modelName': _str_arg(model, 'model')}),
                       'modelStyling')
        return _str(result.get('css'), 'modelStyling')

    def create_model(self, name: str, fields: Iterable[str], templates: Sequence[dict], *,
                     css: Optional[str] = None, is_cloze: bool = False) -> dict:
        """Create a note type; Anki's record of it.

        ``templates`` is ``[{'Name': ..., 'Front': ..., 'Back': ...}]``. Not
        undoable through version 6 (#1203 *Design, 10*).
        """
        field_names = _str_list_arg(fields, 'field names')
        if not field_names:
            raise ValueError('a note type needs at least one field')
        checked = [_template_arg(t) for t in templates]
        if not checked:
            raise ValueError('a note type needs at least one card template')
        params: Dict[str, Any] = {
            'modelName': _str_arg(name, 'name'), 'inOrderFields': field_names,
            'cardTemplates': checked, 'isCloze': bool(is_cloze),
        }
        if css is not None:
            params['css'] = _str_arg(css, 'css', allow_empty=True)
        return _dict(self.invoke('createModel', params), 'createModel')

    def update_model_templates(self, model: str,
                               templates: Dict[str, Dict[str, str]]) -> None:
        """Replace sides of named templates; templates not named are kept."""
        if not isinstance(templates, dict) or not templates:
            raise ValueError('updateModelTemplates needs at least one template')
        checked = {}
        for name, sides in templates.items():
            if not isinstance(sides, dict) or not sides:
                raise ValueError('a template is an object of sides')
            checked[_str_arg(name, 'template name')] = {
                _str_arg(k, 'side'): _str_arg(v, 'template', allow_empty=True)
                for k, v in sides.items()}
        self.invoke('updateModelTemplates', {'model': {
            'name': _str_arg(model, 'model'), 'templates': checked}})

    def update_model_styling(self, model: str, css: str) -> None:
        self.invoke('updateModelStyling', {'model': {
            'name': _str_arg(model, 'model'), 'css': _str_arg(css, 'css', allow_empty=True)}})

    def find_and_replace_in_models(self, model: str, find: str, replace: str, *,
                                   front: bool = True, back: bool = True,
                                   css: bool = True) -> int:
        """How many note types changed."""
        return _int(self.invoke('findAndReplaceInModels', {
            'modelName': _str_arg(model, 'model'), 'findText': _str_arg(find, 'find'),
            'replaceText': _str_arg(replace, 'replace', allow_empty=True),
            'front': bool(front), 'back': bool(back), 'css': bool(css),
        }), 'findAndReplaceInModels')

    def model_template_rename(self, model: str, old: str, new: str) -> None:
        self.invoke('modelTemplateRename', {
            'modelName': _str_arg(model, 'model'),
            'oldTemplateName': _str_arg(old, 'template'),
            'newTemplateName': _str_arg(new, 'template')})

    def model_template_reposition(self, model: str, template: str, index: int) -> None:
        self.invoke('modelTemplateReposition', {
            'modelName': _str_arg(model, 'model'),
            'templateName': _str_arg(template, 'template'), 'index': _index(index)})

    def model_template_add(self, model: str, template: dict) -> None:
        self.invoke('modelTemplateAdd', {
            'modelName': _str_arg(model, 'model'), 'template': _template_arg(template)})

    def model_template_remove(self, model: str, template: str) -> None:
        """Remove a template, **deleting every card made from it**. Not undoable."""
        self.invoke('modelTemplateRemove', {
            'modelName': _str_arg(model, 'model'),
            'templateName': _str_arg(template, 'template')})

    def model_field_rename(self, model: str, old: str, new: str) -> None:
        self.invoke('modelFieldRename', {
            'modelName': _str_arg(model, 'model'), 'oldFieldName': _str_arg(old, 'field'),
            'newFieldName': _str_arg(new, 'field')})

    def model_field_reposition(self, model: str, field: str, index: int) -> None:
        self.invoke('modelFieldReposition', {
            'modelName': _str_arg(model, 'model'), 'fieldName': _str_arg(field, 'field'),
            'index': _index(index)})

    def model_field_add(self, model: str, field: str, index: Optional[int] = None) -> None:
        params: Dict[str, Any] = {'modelName': _str_arg(model, 'model'),
                                  'fieldName': _str_arg(field, 'field')}
        if index is not None:
            params['index'] = _index(index)
        self.invoke('modelFieldAdd', params)

    def model_field_remove(self, model: str, field: str) -> None:
        """Remove a field, **dropping its text from every note**. Not undoable."""
        self.invoke('modelFieldRemove', {
            'modelName': _str_arg(model, 'model'), 'fieldName': _str_arg(field, 'field')})

    def model_field_set_font(self, model: str, field: str, font: str) -> None:
        self.invoke('modelFieldSetFont', {
            'modelName': _str_arg(model, 'model'), 'fieldName': _str_arg(field, 'field'),
            'font': _str_arg(font, 'font')})

    def model_field_set_font_size(self, model: str, field: str, size: int) -> None:
        self.invoke('modelFieldSetFontSize', {
            'modelName': _str_arg(model, 'model'), 'fieldName': _str_arg(field, 'field'),
            'fontSize': _id(size, 'font size')})

    def model_field_set_description(self, model: str, field: str, description: str) -> bool:
        """``False`` when this Anki cannot store field descriptions."""
        return _bool(self.invoke('modelFieldSetDescription', {
            'modelName': _str_arg(model, 'model'), 'fieldName': _str_arg(field, 'field'),
            'description': _str_arg(description, 'description', allow_empty=True)}),
            'modelFieldSetDescription')

    # --------------------------------------------------------------- media

    def media_file_names(self, pattern: str = '*') -> List[str]:
        return _str_list(self.invoke('getMediaFilesNames',
                                     {'pattern': _str_arg(pattern, 'pattern')}),
                         'getMediaFilesNames')

    def store_media_file(self, filename: str, data: bytes) -> str:
        """Store bytes in Anki's media folder; the name Anki stored them under.

        **Bytes only.** ``storeMediaFile`` also takes a ``url`` (Anki fetches
        it from the network) and a ``path`` (Anki reads any file on disk);
        both would bypass the image intake (#1153), so this wrapper has no
        way to send either and ``invoke`` refuses them (#1203 *Design, 6*).
        ``deleteExisting`` is always ``false``: a name already holding other
        bytes is never overwritten, and Anki answers with the name it chose.
        """
        if not isinstance(data, (bytes, bytearray)):
            raise ValueError('media data is bytes')
        result = self.invoke('storeMediaFile', {
            'filename': _str_arg(filename, 'filename'),
            'data': base64.b64encode(bytes(data)).decode('ascii'),
            'deleteExisting': False,
        })
        return _str(result, 'storeMediaFile')

    def delete_media_file(self, filename: str) -> None:
        """Delete one file from Anki's media folder. Not undoable."""
        self.invoke('deleteMediaFile', {'filename': _str_arg(filename, 'filename')})

    # ---------------------------------------------------------- statistics

    def num_cards_reviewed_today(self) -> int:
        return _int(self.invoke('getNumCardsReviewedToday'), 'getNumCardsReviewedToday')

    def num_cards_reviewed_by_day(self) -> List[List[Any]]:
        """``[[day, count], ...]``, newest first."""
        result = self.invoke('getNumCardsReviewedByDay')
        if not isinstance(result, list) or not all(
            isinstance(row, list) and len(row) == 2 and isinstance(row[0], str)
            and isinstance(row[1], int) and not isinstance(row[1], bool)
            for row in result
        ):
            raise AnkiError(AnkiErrorKind.PROTOCOL,
                            'getNumCardsReviewedByDay did not return [day, count] rows')
        return result

    def collection_stats_html(self, whole_collection: bool = True) -> str:
        """Anki's statistics report as HTML. Untrusted: convert before showing."""
        return _str(self.invoke('getCollectionStatsHTML',
                                {'wholeCollection': bool(whole_collection)}),
                    'getCollectionStatsHTML')

    def card_reviews(self, deck: str, start_id: int = 0) -> List[List[Any]]:
        """Reviews in ``deck`` after ``start_id``, as Anki's nine-number rows."""
        result = self.invoke('cardReviews', {'deck': _str_arg(deck, 'deck'),
                                             'startID': _index(start_id)})
        if not isinstance(result, list) or not all(isinstance(row, list) for row in result):
            raise AnkiError(AnkiErrorKind.PROTOCOL, 'cardReviews did not return rows')
        return result

    def latest_review_id(self, deck: str) -> int:
        return _int(self.invoke('getLatestReviewID', {'deck': _str_arg(deck, 'deck')}),
                    'getLatestReviewID')

    # ------------------------------------------------ Anki's own window (Q15)

    def gui_browse(self, query: str) -> List[int]:
        """Open Anki's browser on ``query``; the card ids it shows."""
        return _int_list(self.invoke('guiBrowse', {'query': _str_arg(query, 'query')}),
                         'guiBrowse')

    def gui_select_note(self, card_id: int) -> bool:
        """Select a card in an open browser (AnkiConnect calls the id ``note``)."""
        return _bool(self.invoke('guiSelectNote', {'note': _id(card_id, 'card')}),
                     'guiSelectNote')

    def gui_edit_note(self, note_id: int) -> None:
        self.invoke('guiEditNote', {'note': _id(note_id, 'note')})

    # ---------------------------------------------- API v1 (#1203 Design, 10)

    def invoke_v1(self, method: str, params: Optional[dict] = None, *,
                  timeout: Optional[float] = None) -> Any:
        """Call one AnkiConnect API v1 method (JSON-RPC 2.0 at ``/api/v1``).

        Only the methods in ``V1_METHODS`` may be called: the plan uses v1
        for nothing else (*API v1: three methods, and nothing else*). The
        loopback, no-proxy and bounded-read rules apply, through the same
        transport.

        An add-on without v1 is ``ACTION_MISSING``: an old one answers any
        path as its legacy API (a ``result``/``error`` envelope, or a bare
        ``null`` for a request carrying no version), and anything may answer
        404 or 405. ``-32601`` (unknown method) and ``unsupportedCapability``
        are ``ACTION_MISSING`` too; any other JSON-RPC error is
        ``ACTION_FAILED`` with Anki's message.
        """
        if method not in V1_METHODS:
            raise ValueError(f'{method!r} is not one of the API v1 methods WIMI uses')
        self._v1_request_id += 1
        request_id = self._v1_request_id
        payload: Dict[str, Any] = {'jsonrpc': '2.0', 'id': request_id, 'method': method}
        if params:
            payload['params'] = params
        try:
            raw = self._transport(
                self.url + V1_PATH,
                json.dumps(payload).encode('utf-8'),
                self.timeout if timeout is None else timeout,
                self.max_response_bytes,
            )
        except HttpStatusError as exc:
            if exc.status in _V1_ABSENT_STATUSES:
                raise AnkiError(
                    AnkiErrorKind.ACTION_MISSING,
                    f'{method}: this AnkiConnect has no API v1 (HTTP {exc.status})',
                ) from exc
            raise
        envelope = _decode(raw)
        if not isinstance(envelope, dict) or envelope.get('jsonrpc') != '2.0':
            raise AnkiError(AnkiErrorKind.ACTION_MISSING,
                            f'{method}: this AnkiConnect has no API v1')
        if envelope.get('id') != request_id:
            raise AnkiError(AnkiErrorKind.PROTOCOL,
                            f'{method}: the answer is for another request')
        error = envelope.get('error')
        if error is not None:
            if not isinstance(error, dict):
                raise AnkiError(AnkiErrorKind.PROTOCOL, f'{method}: the error is not an object')
            data = error.get('data') if isinstance(error.get('data'), dict) else {}
            message = str(error.get('message') or 'error')
            if error.get('code') == -32601 or data.get('type') == 'unsupportedCapability':
                raise AnkiError(AnkiErrorKind.ACTION_MISSING, f'{method}: {message}')
            raise AnkiError(AnkiErrorKind.ACTION_FAILED, f'{method}: {message}')
        if 'result' not in envelope:
            raise AnkiError(AnkiErrorKind.PROTOCOL, f'{method}: the answer has no result')
        return envelope['result']

    def api_describe(self) -> dict:
        """API v1's description of itself; ``ACTION_MISSING`` without v1."""
        result = _dict(self.invoke_v1('api.describe'), 'api.describe')
        if not isinstance(result.get('methods'), list):
            raise AnkiError(AnkiErrorKind.PROTOCOL, 'api.describe has no list of methods')
        return result

    def has_api_v1(self) -> bool:
        """Whether this AnkiConnect speaks API v1. Anki closed still raises."""
        try:
            self.api_describe()
        except AnkiError as exc:
            if exc.kind is AnkiErrorKind.ACTION_MISSING:
                return False
            raise
        return True

    def v1_methods(self) -> Optional[frozenset]:
        """The API v1 methods ``api.describe`` lists as available, or None
        when this AnkiConnect has no API v1. A method listed with
        ``available: false`` (its ``reason`` says why) is left out. Anki
        closed still raises."""
        try:
            result = self.api_describe()
        except AnkiError as exc:
            if exc.kind is AnkiErrorKind.ACTION_MISSING:
                return None
            raise
        names = set()
        for item in result['methods']:
            if (isinstance(item, dict) and isinstance(item.get('name'), str)
                    and item.get('available', True) is not False):
                names.add(item['name'])
        return frozenset(names)

    def collection_scheduler(self) -> str:
        """``collection.get``'s ``scheduler``: ``'fsrs'`` when FSRS is on for
        the collection (Anki's ``fsrs`` setting is collection-wide), else
        ``'sm2'``."""
        result = _dict(self.invoke_v1('collection.get'), 'collection.get')
        return _str(result.get('scheduler'), 'collection.get')

    def deck_preset(self, preset_id: int) -> dict:
        """``deckPresets.get``: ``{id, name, settings, modifiedAt}``, its
        ``settings`` in API v1's names (``desiredRetention``,
        ``fsrsParameters6``, ``learnStepsMinutes`` ...), never version 6's."""
        result = _dict(self.invoke_v1('deckPresets.get', {
            'preset': {'id': str(_id(preset_id, 'preset'))}}), 'deckPresets.get')
        if not isinstance(result.get('settings'), dict):
            raise AnkiError(AnkiErrorKind.PROTOCOL, 'deckPresets.get has no settings')
        return result

    def update_deck_preset(self, preset_id: int, settings: Dict[str, Any], *,
                           reschedule_fsrs: bool,
                           wait_s: Optional[float] = None,
                           poll_s: Optional[float] = None,
                           sleep: Optional[Callable[[float], None]] = None) -> dict:
        """``deckPresets.update``: change ``settings`` (API v1 names) of one
        preset in a single update, with ``rescheduleFsrs``, and wait for the
        operation it answers with. Answers the preset as Anki left it.

        Anki's deck-options update reschedules only the cards of presets whose
        FSRS parameters, desired retention or (with the flag) easy days
        change in that same update, so the settings and the flag go in one
        call (#1203 comment 16652). ``unsupportedCapability`` (an Anki that
        cannot reschedule with FSRS), at the call or in the operation, is
        ``ACTION_MISSING`` with :data:`FSRS_RESCHEDULE_UNSUPPORTED_MESSAGE`.
        """
        import time as _time
        if not isinstance(settings, dict) or not settings:
            raise ValueError('deckPresets.update needs at least one setting')
        params = {'preset': {'id': str(_id(preset_id, 'preset'))},
                  'settings': settings, 'rescheduleFsrs': bool(reschedule_fsrs)}
        try:
            handle = _dict(self.invoke_v1('deckPresets.update', params), 'deckPresets.update')
        except AnkiError as exc:
            if exc.kind is AnkiErrorKind.ACTION_MISSING and reschedule_fsrs:
                raise AnkiError(AnkiErrorKind.ACTION_MISSING,
                                FSRS_RESCHEDULE_UNSUPPORTED_MESSAGE) from exc
            raise
        operation = _str(handle.get('operationId'), 'deckPresets.update')
        wait = OPERATION_WAIT_S if wait_s is None else wait_s
        poll = OPERATION_POLL_S if poll_s is None else poll_s
        pause = _time.sleep if sleep is None else sleep
        deadline = _time.monotonic() + wait
        while True:
            record = _dict(self.invoke_v1('operations.get', {'operationId': operation}),
                           'operations.get')
            state = record.get('state')
            if state == 'succeeded':
                return _dict(record.get('result'), 'deckPresets.update')
            if state in ('failed', 'cancelled'):
                error = record.get('error') if isinstance(record.get('error'), dict) else {}
                data = error.get('data') if isinstance(error.get('data'), dict) else {}
                if data.get('type') == 'unsupportedCapability':
                    raise AnkiError(AnkiErrorKind.ACTION_MISSING,
                                    FSRS_RESCHEDULE_UNSUPPORTED_MESSAGE)
                raise AnkiError(AnkiErrorKind.ACTION_FAILED,
                                f"deckPresets.update: {error.get('message') or state}")
            if state not in ('queued', 'running', 'waitingForUser'):
                raise AnkiError(AnkiErrorKind.PROTOCOL,
                                f'operations.get: unknown state {state!r}')
            if _time.monotonic() >= deadline:
                raise AnkiError(AnkiErrorKind.ACTION_FAILED, (
                    f'deckPresets.update was still running after {int(wait)} s; '
                    'check the deck options in Anki'))
            pause(poll)

    def delete_unused_note_types(self, names: Iterable[str]) -> List[dict]:
        """``noteTypes.deleteUnused``: one ``{index, result}`` or ``{index, error}`` per name.

        Anki deletes a note type only while no note uses it; one in use comes
        back as an item ``error``, not an exception, so a caller sees which
        were deleted. Not undoable.
        """
        wanted = _str_list_arg(names, 'note type names')
        if not wanted:
            raise ValueError('noteTypes.deleteUnused needs at least one note type')
        result = _dict(self.invoke_v1('noteTypes.deleteUnused',
                                      {'noteTypes': [{'name': n} for n in wanted]}),
                       'noteTypes.deleteUnused')
        items = _dict_list(result.get('items'), 'noteTypes.deleteUnused', len(wanted))
        for item in items:
            index = item.get('index')
            if (isinstance(index, bool) or not isinstance(index, int)
                    or ('result' not in item and 'error' not in item)):
                raise AnkiError(AnkiErrorKind.PROTOCOL,
                                'noteTypes.deleteUnused: an item has no index and outcome')
        return items

    def rename_deck(self, deck: str, new_name: str) -> dict:
        """``decks.update``: rename a deck (and its subdecks); Anki's record of it."""
        result = _dict(self.invoke_v1('decks.update', {
            'deck': {'name': _str_arg(deck, 'deck')}, 'name': _str_arg(new_name, 'name')}),
            'decks.update')
        _str(result.get('name'), 'decks.update')
        return result


# ------------------------------------------------------------------ helpers

def _decode(raw: bytes) -> Any:
    try:
        return json.loads(raw.decode('utf-8'))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise AnkiError(AnkiErrorKind.PROTOCOL, 'the response was not JSON') from exc


def _unwrap(envelope: Any, action: str) -> Any:
    """``result`` from a version-6 envelope, or the ``error`` raised."""
    if not isinstance(envelope, dict) or 'result' not in envelope or 'error' not in envelope:
        raise AnkiError(
            AnkiErrorKind.PROTOCOL,
            f'{action}: the response is not an AnkiConnect version {API_VERSION} envelope',
        )
    if envelope['error'] is not None:
        raise AnkiError(AnkiErrorKind.ACTION_FAILED, f'{action}: {envelope["error"]}')
    return envelope['result']


def _inner_action(item: dict) -> dict:
    """One ``multi`` item with its version, checked against rule 5."""
    if not isinstance(item, dict) or not isinstance(item.get('action'), str):
        raise ValueError('a multi item is {"action": ..., "params": {...}}')
    entry = {'action': item['action'], 'version': API_VERSION}
    if item.get('params') is not None:
        entry['params'] = item['params']
    check_allowed(entry['action'], entry.get('params'))
    return entry


def _ids(card_ids: Iterable[int], what: str = 'card') -> List[int]:
    if isinstance(card_ids, (str, bytes, dict)):
        raise ValueError(f'{what} ids are a list of integers, not {card_ids!r}')
    ids = []
    for card_id in card_ids:
        if isinstance(card_id, bool) or not isinstance(card_id, int):
            raise ValueError(f'{what} ids are integers, not {card_id!r}')
        ids.append(card_id)
    return ids


def _id(value: Any, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f'a {what} id is an integer, not {value!r}')
    return value


def _index(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f'an index is a whole number from 0, not {value!r}')
    return value


def _str_arg(value: Any, what: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise ValueError(f'{what} is text, not {value!r}')
    if not allow_empty and not value.strip():
        raise ValueError(f'{what} is empty')
    return value


def _str_list_arg(values: Iterable[str], what: str) -> List[str]:
    if isinstance(values, (str, bytes)):
        raise ValueError(f'{what} are a list, not one string')
    return [_str_arg(v, what) for v in values]


def _tag_names(tags: Iterable[str]) -> List[str]:
    """Tags as a list; a tag cannot hold a space, which Anki reads as two."""
    names = _str_list_arg(tags, 'tags')
    for name in names:
        if any(ch.isspace() for ch in name):
            raise ValueError(f'the tag {name!r} contains a space')
    return names


def _fields_arg(fields: Any) -> Dict[str, str]:
    if not isinstance(fields, dict) or not fields:
        raise ValueError('fields are an object of field name to text')
    return {_str_arg(k, 'field name'): _str_arg(v, 'field value', allow_empty=True)
            for k, v in fields.items()}


def _note_arg(note: Any) -> dict:
    """A note for ``addNote``/``canAddNotes``: deck, note type, fields, tags.

    ``options`` and the ``audio``/``video``/``picture`` attachments pass
    through as given, ``url`` and ``path`` included (owner on PR #1210).
    """
    if not isinstance(note, dict):
        raise ValueError('a note is an object')
    out: Dict[str, Any] = {
        'deckName': _str_arg(note.get('deckName'), 'deckName'),
        'modelName': _str_arg(note.get('modelName'), 'modelName'),
        'fields': _fields_arg(note.get('fields')),
        'tags': _tag_names(note.get('tags') or []),
    }
    if note.get('options') is not None:
        if not isinstance(note['options'], dict):
            raise ValueError('note options are an object')
        out['options'] = note['options']
    out.update(_attachments_arg(note))
    return out


def _attachments_arg(source: dict) -> Dict[str, Any]:
    """The ``audio``/``video``/``picture`` lists in ``source``, unchanged."""
    out: Dict[str, Any] = {}
    for key in NOTE_ATTACHMENTS:
        value = source.get(key)
        if value is None:
            continue
        if not isinstance(value, list) or not all(isinstance(x, dict) for x in value):
            raise ValueError(f'{key} is a list of attachment objects')
        out[key] = value
    return out


def _template_arg(template: Any) -> dict:
    if not isinstance(template, dict):
        raise ValueError('a card template is an object')
    out = {'Front': _str_arg(template.get('Front'), 'Front'),
           'Back': _str_arg(template.get('Back'), 'Back', allow_empty=True)}
    if template.get('Name') is not None:
        out['Name'] = _str_arg(template['Name'], 'Name')
    return out


def _dict(result: Any, action: str) -> dict:
    if not isinstance(result, dict):
        raise AnkiError(AnkiErrorKind.PROTOCOL, f'{action} did not return an object')
    return result


def _dict_list(result: Any, action: str, expected: Optional[int] = None) -> List[dict]:
    if not isinstance(result, list) or not all(isinstance(x, dict) for x in result):
        raise AnkiError(AnkiErrorKind.PROTOCOL, f'{action} did not return a list of objects')
    if expected is not None and len(result) != expected:
        raise AnkiError(AnkiErrorKind.PROTOCOL,
                        f'{action} returned {len(result)} answers for {expected}')
    return result


def _str(result: Any, action: str) -> str:
    if not isinstance(result, str):
        raise AnkiError(AnkiErrorKind.PROTOCOL, f'{action} did not return text')
    return result


def _str_list(result: Any, action: str) -> List[str]:
    if not isinstance(result, list) or not all(isinstance(x, str) for x in result):
        raise AnkiError(AnkiErrorKind.PROTOCOL, f'{action} did not return a list of text')
    return result


def _int(result: Any, action: str) -> int:
    if isinstance(result, bool) or not isinstance(result, int):
        raise AnkiError(AnkiErrorKind.PROTOCOL, f'{action} did not return a number')
    return result


def _bool(result: Any, action: str) -> bool:
    if not isinstance(result, bool):
        raise AnkiError(AnkiErrorKind.PROTOCOL, f'{action} did not return true or false')
    return result


def _bool_list(result: Any, action: str, expected: int, *,
               allow_none: bool = False) -> list:
    if not isinstance(result, list) or len(result) != expected or not all(
        isinstance(x, bool) or (allow_none and x is None) for x in result
    ):
        raise AnkiError(AnkiErrorKind.PROTOCOL,
                        f'{action} did not return one true or false per item')
    return result


def _key_id(key: Any, action: str) -> int:
    try:
        return int(key)
    except (TypeError, ValueError):
        raise AnkiError(AnkiErrorKind.PROTOCOL, f'{action}: {key!r} is not an id') from None


def _name_to_id(result: Any, action: str) -> Dict[str, int]:
    result = _dict(result, action)
    for value in result.values():
        _int(value, action)
    return result


def _int_list(result: Any, action: str) -> List[int]:
    if not isinstance(result, list) or not all(
        isinstance(x, int) and not isinstance(x, bool) for x in result
    ):
        raise AnkiError(AnkiErrorKind.PROTOCOL, f'{action} did not return a list of ids')
    return result
