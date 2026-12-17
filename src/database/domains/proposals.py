"""The assistant's proposal store (#984 Wave 1).

Every change an AI assistant asks for waits here until the student accepts
or rejects it in WIMI (owner's decision 3 on #984). A proposal names an
operation from :mod:`database.proposal_ops`; this mixin files, lists,
rejects, applies and undoes them. It writes no domain table itself:
accepting a proposal calls the operation's ``apply``, which is an existing
public mixin method (#15, #67: never a second write path).

Where each half runs:

* **Filing** is done by the MCP server, on its own short-lived
  proposal-writer connection, whose authorizer allows INSERT into
  ``assistant_batches`` and ``assistant_proposals`` and nothing else
  (``base_db.proposal_writer_authorizer``). :meth:`prepare_proposal` only
  reads, so the server runs it on its read-only connection and opens the
  writer just for :meth:`record_proposal`.
* **Deciding** -- accept, reject, undo -- happens in the GUI, on the main
  thread, on the GUI's connection, through the bridge.

The rules, each one a test:

* **Accepting is atomic.** :meth:`apply_proposals` runs in one outer
  transaction. Inside it each proposal's fingerprint is compared again with
  the state now; a difference rolls the whole call back, marks that
  proposal ``stale`` and names it. Each apply runs in its own savepoint; if
  one raises, the whole call rolls back, that proposal becomes ``failed``
  with the error, what depends on it fails with it, and every other
  proposal is still ``pending``.
* **Undo is the student's own act and is applied directly**, in reverse
  order, in one transaction. It reverses only what has not been changed
  since it was accepted (``applied_fingerprint``) and names the rest in the
  same sentence as the count it undid (owner's answer 7, #37's shape).
* **Dependencies** (decision 17): a proposal with
  ``depends_on_proposal_id`` is accepted only once that proposal is
  applied, or in the same call after it. A proposal that can no longer be
  applied -- rejected, out of date, failed or undone -- fails every pending
  proposal that depends on it, and says which one and why, so nothing is
  left waiting on a proposal nobody can accept.
* **Nothing expires** (owner's answer 8). There is no timer.
* **An applied change leaves marks** (#1117 decisions 2 and 3): what it
  touched, from ``Op.marks``, written to ``assistant_marks`` in the same
  savepoint as the apply. A page draws "Entered by the AI assistant" over
  each until the student edits it (:meth:`clear_assistant_marks`). Undo
  deletes the marks of what it undid.
* **Direct application** (#1117): :meth:`apply_direct` accepts one proposal
  the moment it arrives, on surface ``'direct'``, except a removal
  (``Op.asks_first``), which stays pending for the student's Accept.
  :meth:`undo_assistant_proposal` undoes one change and what depends on it.
* **A change to Anki is never applied here** (#1203 Wave 1). An operation
  with ``Op.remote`` is refused by :meth:`apply_proposals` and
  :meth:`apply_direct`, because no Anki write may run inside a SQLite
  transaction on the GUI thread. Its row is the record, and four methods
  keep it: :meth:`begin_remote_apply` validates the accepted payload and
  writes the in-flight marker on the still-pending row (``result_json =
  {"in_flight": ...}``; no new status, so m042's CHECK is untouched);
  :meth:`record_remote_outcome` records what the bridge's job found;
  :meth:`record_remote_undo` records an Undo the job made or refused; and
  :meth:`in_flight_remote_proposals` lists the rows a crash left marked,
  for the profile-open reconcile. A remote change never depends on a WIMI
  change or the other way round (:meth:`record_proposal` refuses it), so
  an undo never crosses the two systems.
* **A removal is accepted where it asks** (#1117 Wave 2): surface
  ``'asked'`` accepts a proposal whose operation asks first for its
  payload, even one reviewed on a feature page (a calendar plan's removal),
  so the dialog that opens for it can take the student's Accept. It accepts
  nothing else that is reviewed elsewhere. :meth:`proposal_outcome` is what
  a tool waiting for that answer reads.
"""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional

from .. import proposal_ops
from ..anki_show import show_in_anki_query
from ..proposal_change_fields import change_fields
from ..exceptions import ProposalError, ValidationError

ORIGIN_KINDS = ('panel', 'mcp')


def _loads(text):
    return json.loads(text) if text else None


def _dumps(value):
    return json.dumps(value, sort_keys=True, default=str)


#: What a remote change in flight keeps in ``result_json`` until its job
#: answers (#1203 Wave 1).
IN_FLIGHT_KEY = 'in_flight'

#: The sentences a remote change's outcome is recorded with (#1203 Design 2).
REMOTE_CRASH_MESSAGE = ("WIMI closed while Anki was making this change. "
                        "Check it in Anki.")
REMOTE_NOT_MADE_MESSAGE = ("WIMI closed before Anki made this change, so "
                           "nothing was changed in Anki.")
ANKI_CLOSED_AT_ACCEPT = ("Anki was not open, so nothing was changed. Open "
                         "Anki, then accept it again.")


def _in_flight(row) -> Optional[Dict[str, Any]]:
    """The in-flight marker on a pending remote row, or None."""
    if row.get('status') != 'pending':
        return None
    stored = _loads(row.get('result_json'))
    if isinstance(stored, dict) and IN_FLIGHT_KEY in stored:
        return stored
    return None


def _remote_before(before) -> Any:
    """The Anki state a remote change replaced, out of ``before_json``."""
    if isinstance(before, dict) and before.get('remote'):
        return before.get('state')
    return before


def _stored_result(stored):
    """The apply result out of ``result_json``. A proposal the student
    edited stores ``{'result': ..., 'proposed_payload': ...}`` so the
    assistant's original stays on record; every reader wants the result."""
    if isinstance(stored, dict) and 'proposed_payload' in stored:
        return stored.get('result')
    return stored


class _Stale(Exception):
    def __init__(self, row):
        self.row = row


class _Failed(Exception):
    def __init__(self, row, error):
        self.row = row
        self.error = error


class ProposalsMixin:
    """Files, lists and decides assistant proposals. See the module."""

    # ------------------------------------------------------------------
    # Filing (the MCP server's half; INSERT only)
    # ------------------------------------------------------------------

    def create_assistant_batch(self, origin_kind: str = 'mcp',
                               origin_client: Optional[str] = None,
                               title: Optional[str] = None) -> Dict[str, Any]:
        """A new batch. ``origin_client`` is what the client SAID it was."""
        if origin_kind not in ORIGIN_KINDS:
            raise ProposalError(f"Unknown origin {origin_kind!r}.")
        uid = uuid.uuid4().hex
        with self.transaction():
            batch_id = self.execute(
                "INSERT INTO assistant_batches (uid, origin_kind,"
                " origin_client, title) VALUES (?, ?, ?, ?)",
                (uid, origin_kind, origin_client, title)).lastrowid
        return self.get_assistant_batch(batch_id)

    def get_assistant_batch(self, batch_id: int) -> Optional[Dict[str, Any]]:
        row = self.fetchone("SELECT * FROM assistant_batches WHERE id = ?",
                            (batch_id,))
        return dict(row) if row else None

    def prepare_proposal(self, op_name: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        """Validate ``payload`` for ``op_name`` and take its fingerprint.

        Reads only, so the MCP server runs it on its read-only connection.
        Raises ``ProposalError`` with the operation's own sentence.
        """
        try:
            op = proposal_ops.get(op_name)
        except proposal_ops.UnknownOperation as exc:
            raise ProposalError(str(exc)) from None
        if not isinstance(payload, dict):
            raise ProposalError("The proposal's details must be an object.")
        try:
            normalised = op.validate(self, payload)
        except ValidationError as exc:
            raise ProposalError(str(exc)) from None
        target_id = normalised.get(op.target_key) if op.target_key else None
        if op.remote is not None:
            # #1203: what the tool read from Anki before filing. Its digest
            # is the fingerprint the apply job compares with Anki now.
            if not isinstance(normalised, dict) or 'observed' not in normalised:
                raise ProposalError(
                    "Nothing was changed: WIMI has to read this from Anki "
                    "before it can change it.")
            fingerprint = op.remote.digest(normalised['observed'])
        else:
            fingerprint = op.fingerprint(self, normalised)
        return {
            'op': op.name,
            'payload': normalised,
            # Stored with its digest version (#1170).
            'fingerprint': proposal_ops.stamp(fingerprint),
            'target_kind': op.target_kind,
            'target_id': target_id,
            'preview': op.describe(self, normalised),
        }

    def record_proposal(self, batch_id: int, prepared: Dict[str, Any], *,
                        rationale: Optional[str] = None,
                        depends_on_proposal_id: Optional[int] = None) -> int:
        """Insert a prepared proposal into ``batch_id``; returns its id."""
        batch = self.get_assistant_batch(batch_id)
        if batch is None:
            raise ProposalError(f"There is no batch {batch_id}.")
        if batch['undone_at']:
            raise ProposalError(
                f"Batch {batch_id} has been undone; start a new one.")
        if depends_on_proposal_id is not None:
            dep = self.fetchone(
                "SELECT id, batch_id, status, op FROM assistant_proposals"
                " WHERE id = ?", (depends_on_proposal_id,))
            if dep is None or dep['batch_id'] != batch_id:
                raise ProposalError(
                    f"Proposal {depends_on_proposal_id} is not in batch "
                    f"{batch_id}; a proposal can only depend on one in its "
                    f"own batch.")
            if dep['status'] in ('rejected', 'failed', 'stale', 'undone'):
                raise ProposalError(
                    f"Proposal {depends_on_proposal_id} is {dep['status']}, "
                    f"so nothing can depend on it.")
            # #1203 Design 3: no dependency crosses WIMI and Anki, so an
            # undo never has to span the two systems.
            if self._is_remote_op(dep['op']) != self._is_remote_op(prepared['op']):
                raise ProposalError(
                    "A change in Anki and a change in WIMI cannot depend on "
                    "each other; file them separately.")
        with self.transaction():
            return self.execute(
                "INSERT INTO assistant_proposals (batch_id, op, target_kind,"
                " target_id, payload_json, rationale, fingerprint,"
                " depends_on_proposal_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (batch_id, prepared['op'], prepared['target_kind'],
                 prepared['target_id'], _dumps(prepared['payload']),
                 rationale, prepared['fingerprint'],
                 depends_on_proposal_id)).lastrowid

    def create_proposal(self, op_name: str, payload: Dict[str, Any], *,
                        batch_id: Optional[int] = None,
                        rationale: Optional[str] = None,
                        depends_on_proposal_id: Optional[int] = None,
                        origin_kind: str = 'mcp',
                        origin_client: Optional[str] = None) -> Dict[str, Any]:
        """Prepare and record in one call, on one connection."""
        prepared = self.prepare_proposal(op_name, payload)
        if batch_id is None:
            batch_id = self.create_assistant_batch(origin_kind, origin_client)['id']
        proposal_id = self.record_proposal(
            batch_id, prepared, rationale=rationale,
            depends_on_proposal_id=depends_on_proposal_id)
        return {'batch_id': batch_id, 'proposal_id': proposal_id,
                'preview': prepared['preview']}

    # ------------------------------------------------------------------
    # Reading
    # ------------------------------------------------------------------

    def count_pending_proposals(self) -> int:
        row = self.fetchone(
            "SELECT COUNT(*) AS n FROM assistant_proposals WHERE status = 'pending'")
        return row['n'] if row else 0

    def count_assistant_batches(self) -> int:
        row = self.fetchone("SELECT COUNT(*) AS n FROM assistant_batches")
        return row['n'] if row else 0

    def _proposal_rows(self, where: str, params: Iterable = ()) -> List[Dict[str, Any]]:
        return [dict(r) for r in self.fetchall(
            f"SELECT * FROM assistant_proposals WHERE {where} ORDER BY id",
            tuple(params))]

    def _proposal_row(self, proposal_id: int) -> Dict[str, Any]:
        rows = self._proposal_rows("id = ?", (proposal_id,))
        if not rows:
            raise ProposalError(f"There is no proposal {proposal_id}.")
        return rows[0]

    def _describe(self, row: Dict[str, Any]) -> Dict[str, Any]:
        """The card's sentence and fields, read against the state NOW.

        A proposal whose operation this WIMI does not know (a test
        operation in a normal run, or one from a newer WIMI) still shows,
        and can still be rejected, but cannot be accepted.
        """
        try:
            op = proposal_ops.get(row['op'])
        except proposal_ops.UnknownOperation:
            return {'known': False, 'title': row['op'],
                    'sentence': "This version of WIMI does not know this kind "
                                "of change, so it can only be rejected.",
                    'fields': []}
        try:
            described = op.describe(self, _loads(row['payload_json']) or {})
        except Exception:  # the target may be gone since; say so plainly
            # target_gone: nothing can draw or apply it now, so the card
            # offers Reject only, never a link to a page that will not show
            # it (#174, #984 review of PR #1002).
            described = {'sentence': f"{op.title} (what it changed is no "
                                     f"longer there), so it can only be "
                                     f"rejected.", 'fields': [],
                         'target_gone': True}
        try:
            asks_first = proposal_ops.op_asks_first(
                op, self, _loads(row['payload_json']) or {})
        except Exception:  # noqa: BLE001 - a card still draws
            asks_first = False
        # asks_first (#1117 Wave 2): a removal, which the student accepts
        # wherever its card is shown (surface 'asked'), the Calendar's too.
        card = {'known': True, 'title': op.title, 'asks_first': asks_first,
                'review_surface': op.review_surface, **described}
        if asks_first:
            # #1240: what the dialog over the page says it asks about. Not
            # every change that asks first removes something.
            try:
                why = proposal_ops.op_asks_why(
                    op, self, _loads(row['payload_json']) or {})
            except Exception:  # noqa: BLE001 - a card still draws
                why = proposal_ops.ASK_REMOVAL
            card['ask'] = proposal_ops.ask_heading(why)
        if op.remote is not None:
            # #1203: a change made in Anki. One WIMI cannot undo says so
            # above Accept (owner's Q1); one in flight is being made now.
            card['remote'] = 'anki'
            card['irreversible'] = op.remote.inverse is None
            if card['irreversible']:
                card['warning'] = proposal_ops.IRREVERSIBLE_TEXT
            card['in_flight'] = _in_flight(row) is not None
            # #1203 Wave 6: whether Anki still has something of it to show
            # (Q15). The page draws *Show in Anki* only then (#174); the
            # bridge builds the search again from the row when it is pressed.
            card['show_in_anki'] = show_in_anki_query(
                row['op'], row['status'], _loads(row['payload_json']),
                _stored_result(_loads(row['result_json']))) is not None
        return card

    def _name(self, row: Dict[str, Any]) -> str:
        sentence = self._describe(row).get('sentence') or row['op']
        return f"proposal {row['id']} ({sentence.rstrip('.')})"

    def undone_proposal_names(self, proposal_ids: Iterable[int]) -> List[str]:
        """The name of each of ``proposal_ids`` the student has undone, in
        the order given (#1128: what the panel tells the model). An id with
        no row, or one not undone, is left out."""
        wanted = [int(i) for i in proposal_ids]
        if not wanted:
            return []
        marks = ",".join("?" * len(wanted))
        rows = {r['id']: r for r in self._proposal_rows(
            f"id IN ({marks}) AND status = 'undone'", wanted)}
        return [self._name(rows[i]) for i in wanted if i in rows]

    def _card(self, row: Dict[str, Any], by_id: Dict[int, Dict[str, Any]]) -> Dict[str, Any]:
        card = self._describe(row)
        dep = by_id.get(row['depends_on_proposal_id'])
        if dep is None and row['depends_on_proposal_id'] is not None:
            rows = self._proposal_rows("id = ?", (row['depends_on_proposal_id'],))
            dep = rows[0] if rows else None
        depends_on = None
        if dep is not None:
            dep_card = self._describe(dep)
            depends_on = {'id': dep['id'], 'status': dep['status'],
                          'title': dep_card.get('title'),
                          'sentence': dep_card.get('sentence')}
        return {
            'id': row['id'],
            'batch_id': row['batch_id'],
            'op': row['op'],
            'status': row['status'],
            'rationale': row['rationale'],
            'reject_note': row['reject_note'],
            'error': row['error'],
            'depends_on_proposal_id': row['depends_on_proposal_id'],
            'depends_on': depends_on,
            'created_at': row['created_at'],
            'decided_at': row['decided_at'],
            # #1117 Wave 5: the history list says when each change was
            # made or undone, and offers a change's own Undo only while it
            # is still as the assistant left it (#174).
            'applied_at': row.get('applied_at'),
            'undone_at': row.get('undone_at'),
            'can_undo': row['status'] == 'applied' and self._can_undo(row['id']),
            'payload': _loads(row['payload_json']),
            **card,
        }

    def pending_proposal_cards(self, op_names: Iterable[str]) -> List[Dict[str, Any]]:
        """Every PENDING proposal of the named operations, as review cards,
        oldest first: what a feature page that reviews its own proposals
        (the Calendar, #984 decision 10) draws."""
        names = sorted(set(op_names))
        if not names:
            return []
        marks = ",".join("?" * len(names))
        rows = self._proposal_rows(
            f"status = 'pending' AND op IN ({marks})", names)
        by_id = {r['id']: r for r in rows}
        return [self._card(r, by_id) for r in rows]

    def list_assistant_batches(self, include_finished: bool = True) -> List[Dict[str, Any]]:
        """Every batch, newest first, each with its proposals as cards."""
        batches = []
        for b in self.fetchall("SELECT * FROM assistant_batches ORDER BY id DESC"):
            batch = dict(b)
            proposals = []
            rows = self._proposal_rows("batch_id = ?", (batch['id'],))
            by_id = {r['id']: r for r in rows}
            for row in rows:
                proposals.append(self._card(row, by_id))
            counts: Dict[str, int] = {}
            for p in proposals:
                counts[p['status']] = counts.get(p['status'], 0) + 1
            batch['proposals'] = proposals
            batch['counts'] = counts
            batch['can_undo'] = counts.get('applied', 0) > 0
            if not include_finished and not counts.get('pending') and not batch['can_undo']:
                continue
            batches.append(batch)
        return batches

    def get_proposal_status(self, batch_id: int) -> Dict[str, Any]:
        """What happened to a batch, for the assistant that filed it."""
        batch = self.get_assistant_batch(batch_id)
        if batch is None:
            raise ProposalError(f"There is no batch {batch_id}.")
        return {
            'batch_id': batch['id'],
            'title': batch['title'],
            'undone_at': batch['undone_at'],
            'proposals': [{
                'id': r['id'], 'op': r['op'], 'status': r['status'],
                'reject_note': r['reject_note'], 'error': r['error'],
                'result': _stored_result(_loads(r['result_json'])),
                'depends_on_proposal_id': r['depends_on_proposal_id'],
            } for r in self._proposal_rows("batch_id = ?", (batch_id,))],
        }

    # ------------------------------------------------------------------
    # Rejecting
    # ------------------------------------------------------------------

    #: Reject scopes a card may offer, by operation (#1007 Wave 1). A
    #: relation proposal from the panel or an MCP client has no source
    #: entry, so m027's per-entry ``misread`` does not apply; only the
    #: global ``not_related`` does.
    REJECT_SCOPES = {'relation.create': ('not_related',)}

    def reject_proposal(self, proposal_id: int, note: Optional[str] = None,
                        scope: Optional[str] = None) -> Dict[str, Any]:
        """Reject a pending proposal, with the student's optional note, and
        fail every pending proposal that depends on it.

        ``scope='not_related'`` on a ``relation.create`` proposal also
        records the pair as *Never related* in m027, in the same
        transaction, through ``record_relation_rejection`` (so the pair is
        canonicalised exactly as m027 keys it). ``None`` records nothing.
        """
        row = self._proposal_row(proposal_id)
        if row['status'] != 'pending':
            raise ProposalError(
                f"Proposal {proposal_id} is already {row['status']}.",
                [proposal_id])
        if scope is not None and scope not in self.REJECT_SCOPES.get(row['op'], ()):
            raise ProposalError(
                f"{self._name(row).capitalize()} cannot be rejected as "
                f"{scope!r}; it can only be rejected.", [proposal_id])
        note = (note or '').strip() or None
        rejection_id = None
        with self.transaction():
            self.execute(
                "UPDATE assistant_proposals SET status = 'rejected',"
                " reject_note = ?, decided_at = CURRENT_TIMESTAMP WHERE id = ?",
                (note, proposal_id))
            if scope == 'not_related':
                payload = _loads(row['payload_json']) or {}
                pair = (int(payload['from_subject_id']), int(payload['to_subject_id']))
                type_id = payload.get('relation_type_id')
                if not self.is_relation_rejected(*pair, relation_type_id=type_id):
                    try:
                        made = self.record_relation_rejection(
                            *pair, kind='not_related', relation_type_id=type_id)
                    except ValidationError as exc:
                        raise ProposalError(str(exc), [proposal_id]) from None
                    rejection_id = made['id']
            failed = self._fail_dependents(row, 'was rejected')
        return {'rejected': proposal_id, 'failed': failed,
                'never_related': scope == 'not_related',
                'rejection_id': rejection_id}

    def _fail_dependents(self, row: Dict[str, Any], why: str) -> List[int]:
        """Fail every pending proposal that depends, directly or through
        another, on ``row``, which can no longer be applied because it
        ``why`` ("was rejected", "is out of date", ...). Call inside a
        transaction. Returns the ids failed, in the order reached."""
        message = f"It depends on {self._name(row)}, which {why}."
        failed = []
        frontier = [row['id']]
        while frontier:
            parent = frontier.pop()
            for dep in self._proposal_rows(
                    "depends_on_proposal_id = ? AND status = 'pending'",
                    (parent,)):
                self.execute(
                    "UPDATE assistant_proposals SET status = 'failed',"
                    " error = ?, decided_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (message, dep['id']))
                failed.append(dep['id'])
                frontier.append(dep['id'])
        return failed

    def _mark_stale(self, row: Dict[str, Any]) -> List[int]:
        """Mark ``row`` stale and fail what depends on it, in one go."""
        with self.transaction():
            self.execute(
                "UPDATE assistant_proposals SET status = 'stale',"
                " decided_at = CURRENT_TIMESTAMP WHERE id = ?", (row['id'],))
            return self._fail_dependents(row, 'is out of date')

    # ------------------------------------------------------------------
    # Accepting
    # ------------------------------------------------------------------

    def _order_for_apply(self, rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Dependencies first. A dependency outside ``rows`` must already be
        applied, or the call is refused naming it."""
        by_id = {r['id']: r for r in rows}
        ordered, seen = [], set()

        def visit(row, trail=()):
            if row['id'] in seen:
                return
            if row['id'] in trail:
                raise ProposalError("These proposals depend on each other in a loop.",
                                    [row['id']])
            dep_id = row['depends_on_proposal_id']
            if dep_id is not None:
                if dep_id in by_id:
                    visit(by_id[dep_id], trail + (row['id'],))
                else:
                    dep = self._proposal_row(dep_id)
                    if dep['status'] not in ('applied', 'pending'):
                        # Cascades fail these as they happen; this covers a
                        # row from before that, and never points the student
                        # at a proposal that cannot be accepted (#174).
                        raise ProposalError(
                            f"{self._name(row).capitalize()} cannot be accepted: "
                            f"it depends on {self._name(dep)}, which is "
                            f"{dep['status']}. Reject it instead.", [row['id']])
                    if dep['status'] != 'applied':
                        raise ProposalError(
                            f"Accept {self._name(dep)} first: "
                            f"{self._name(row)} depends on it.", [row['id']])
            seen.add(row['id'])
            ordered.append(row)

        for row in rows:
            visit(row)
        return ordered

    def apply_proposals(self, proposal_ids: Iterable[int],
                        edits: Optional[Dict[int, Dict[str, Any]]] = None,
                        surface: str = 'review') -> Dict[str, Any]:
        """Accept ``proposal_ids`` atomically. ``edits`` maps a proposal id
        to the fields the student changed on its card; only fields the card
        offers as editable are taken, and the result is validated again.

        ``surface`` is the page accepting them. An operation reviewed on a
        feature page (``Op.review_surface``, the Calendar's under decision
        10) is refused anywhere else, with a sentence naming the page.

        Raises ``ProposalError`` naming the proposal when one is no longer
        pending, is stale, fails to validate or fails to apply; in every
        case nothing is applied.
        """
        edits = {int(k): v for k, v in (edits or {}).items()}
        rows = [self._proposal_row(int(pid)) for pid in proposal_ids]
        if not rows:
            raise ProposalError("No proposals were chosen.")
        for row in rows:
            if row['status'] != 'pending':
                raise ProposalError(
                    f"{self._name(row).capitalize()} is already {row['status']}.",
                    [row['id']])
        ordered = self._order_for_apply(rows)

        # Resolve each operation and the payload the student accepted,
        # validated, before anything is written.
        plans = []
        for row in ordered:
            try:
                op = proposal_ops.get(row['op'])
            except proposal_ops.UnknownOperation:
                raise ProposalError(
                    f"This version of WIMI cannot apply {self._name(row)}; "
                    f"it can only be rejected.", [row['id']]) from None
            if op.remote is not None:
                # #1203: an Anki write never runs inside this transaction on
                # the GUI thread; the bridge's job makes it.
                raise ProposalError(
                    f"{self._name(row).capitalize()} is a change in Anki, which "
                    f"WIMI makes through Anki, not here.", [row['id']])
            # 'direct' (#1117) is WIMI accepting a change the moment it
            # arrives, which is not the review list; it may apply a change
            # reviewed on a feature page, the Calendar's included.
            # 'asked' (#1117 Wave 2) is the student's Accept on a removal
            # that asked first, in the dialog that opened for it or in the
            # review list. A removal asks wherever it is shown, the
            # Calendar's included, and its card names what it removes.
            # 'asked' accepts no other change that is reviewed elsewhere.
            asked = surface == 'asked' and proposal_ops.op_asks_first(
                op, self, _loads(row['payload_json']) or {})
            if (op.review_surface and not asked
                    and surface not in (op.review_surface, 'direct')):
                name = self._name(row)
                if self._describe(row).get('target_gone'):
                    raise ProposalError(
                        f"{name[:1].upper() + name[1:]} cannot be accepted "
                        f"anywhere now; it can only be rejected.", [row['id']])
                raise ProposalError(
                    f"{name[:1].upper() + name[1:]} is accepted in the "
                    f"{op.review_surface.capitalize()}, where you can see it "
                    f"in place. Open the {op.review_surface.capitalize()} to "
                    f"accept it.", [row['id']])
            proposed = _loads(row['payload_json']) or {}
            accepted = dict(proposed)
            if row['id'] in edits:
                editable = {f['key'] for f in op.describe(self, proposed).get('fields', [])
                            if f.get('editable')}
                for key, value in (edits[row['id']] or {}).items():
                    if key in editable:
                        accepted[key] = value
                try:
                    accepted = op.validate(self, accepted)
                except ValidationError as exc:
                    raise ProposalError(
                        f"{self._name(row).capitalize()}: {exc}", [row['id']]) from None
            if op.ready is not None:
                # What the student still has to do on the card; refused
                # before anything is written, so the proposal stays pending.
                try:
                    op.ready(self, accepted)
                except ValidationError as exc:
                    raise ProposalError(
                        f"{self._name(row).capitalize()}: {exc}", [row['id']]) from None
            plans.append((row, op, proposed, accepted))

        results: Dict[int, Any] = {}
        try:
            with self.transaction():
                for row, op, proposed, accepted in plans:
                    # The second fingerprint check: the state the proposal
                    # was filed against must still be the state now.
                    # Compared the way it was taken (#1170).
                    if not proposal_ops.state_matches(
                            row['fingerprint'], lambda: op.fingerprint(self, proposed)):
                        raise _Stale(row)
                    dep_id = row['depends_on_proposal_id']
                    dependency = None
                    if dep_id is not None:
                        dependency = results.get(dep_id)
                        if dependency is None:
                            dependency = _stored_result(_loads(
                                self._proposal_row(dep_id)['result_json']))
                    before = op.capture(self, accepted)
                    try:
                        with self.transaction():
                            result = op.apply(self, accepted, dependency)
                            state = proposal_ops.stamp(
                                op.applied_state(self, accepted, result))
                            self._write_marks(row['id'], op.marks(self, accepted, result))
                    except Exception as exc:  # noqa: BLE001 - reported, rolled back
                        raise _Failed(row, exc) from exc
                    results[row['id']] = result
                    stored = result
                    if accepted != proposed:
                        stored = {'result': result, 'proposed_payload': proposed}
                    self.execute(
                        "UPDATE assistant_proposals SET status = 'applied',"
                        " payload_json = ?, before_json = ?, result_json = ?,"
                        " applied_fingerprint = ?, error = NULL,"
                        " decided_at = CURRENT_TIMESTAMP,"
                        " applied_at = CURRENT_TIMESTAMP WHERE id = ?",
                        (_dumps(accepted), _dumps(before), _dumps(stored),
                         state, row['id']))
        except _Stale as stale:
            self._mark_stale(stale.row)
            raise ProposalError(
                f"Nothing was changed: {self._name(stale.row)} was made "
                f"against something that has changed since, so it is now "
                f"out of date.", [stale.row['id']]) from None
        except _Failed as failed:
            with self.transaction():
                self.execute(
                    "UPDATE assistant_proposals SET status = 'failed',"
                    " error = ?, decided_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (str(failed.error), failed.row['id']))
                self._fail_dependents(failed.row, 'could not be applied')
            raise ProposalError(
                f"Nothing was changed: {self._name(failed.row)} could not be "
                f"applied ({failed.error}).", [failed.row['id']]) from None
        return {'applied': [row['id'] for row, *_ in plans]}

    def accept_rest_of_batch(self, batch_id: int, surface: str = 'review') -> Dict[str, Any]:
        """Accept every pending proposal in a batch, in dependency order.

        A proposal accepted on another page (``Op.review_surface``, the
        Calendar's) is left pending and listed under ``elsewhere`` with the
        page, and so is anything waiting on it.

        Out-of-date proposals are marked ``stale``, named, and left out, and
        whatever depends on one fails with it. That includes a proposal that
        only goes out of date part way through, because an earlier one in
        the same batch changed what it was proposed against: the call is
        retried without it rather than refused whole. A proposal this WIMI
        cannot apply is left pending, and so is anything waiting on it. The
        rest are applied together; a proposal that FAILS still refuses the
        whole call, as it does on its own. One whose card still asks the
        student something (``Op.ready`` refuses) waits too.
        """
        if self.get_assistant_batch(batch_id) is None:
            raise ProposalError(f"There is no batch {batch_id}.")
        started = self._proposal_rows(
            "batch_id = ? AND status = 'pending'", (batch_id,))
        if not started:
            raise ProposalError("Nothing in this batch is waiting.")
        stale: List[Dict[str, Any]] = []
        applied: List[int] = []
        elsewhere_ids: Dict[int, str] = {}
        remote_ids: List[int] = []
        while True:
            pending = self._proposal_rows(
                "batch_id = ? AND status = 'pending'", (batch_id,))
            pending_ids = {r['id'] for r in pending}
            left_out, newly_stale = set(), []
            for row in pending:
                try:
                    op = proposal_ops.get(row['op'])
                except proposal_ops.UnknownOperation:
                    left_out.add(row['id'])
                    continue
                if op.review_surface and op.review_surface != surface:
                    left_out.add(row['id'])
                    elsewhere_ids[row['id']] = op.review_surface
                    continue
                if op.remote is not None:
                    # #1203: made in Anki by the bridge's job, after the WIMI
                    # rows commit. One already in flight is left alone.
                    left_out.add(row['id'])
                    if _in_flight(row) is None and row['id'] not in remote_ids:
                        remote_ids.append(row['id'])
                    continue
                payload = _loads(row['payload_json']) or {}
                if not proposal_ops.state_matches(
                        row['fingerprint'], lambda: op.fingerprint(self, payload)):
                    newly_stale.append(row)
                    continue
                if op.ready is not None:
                    # Something the student still has to answer on the card
                    # (an import's first-axis question): accept-the-rest
                    # sends no card edits, so it waits, with its dependents,
                    # rather than refusing the whole batch.
                    try:
                        op.ready(self, payload)
                    except ValidationError:
                        left_out.add(row['id'])
            if newly_stale:
                for row in newly_stale:
                    self._mark_stale(row)
                stale.extend(newly_stale)
                continue  # the cascade changed what is pending
            for row in pending:
                dep_id = row['depends_on_proposal_id']
                if (dep_id is not None and dep_id not in pending_ids
                        and self._proposal_row(dep_id)['status'] != 'applied'):
                    left_out.add(row['id'])
            changed = True
            while changed:  # anything depending on a left-out proposal waits too
                changed = False
                for row in pending:
                    if (row['id'] not in left_out
                            and row['depends_on_proposal_id'] in left_out):
                        left_out.add(row['id'])
                        changed = True
            chosen = [r['id'] for r in pending if r['id'] not in left_out]
            if not chosen:
                break
            try:
                applied = self.apply_proposals(chosen, surface=surface)['applied']
                break
            except ProposalError as exc:
                ids = exc.proposal_ids
                if len(ids) == 1:
                    row = self._proposal_row(ids[0])
                    if row['status'] == 'stale':
                        stale.append(row)
                        continue
                raise
        stale_ids = {r['id'] for r in stale}
        now = {r['id']: r for r in self._proposal_rows(
            "batch_id = ?", (batch_id,))}
        # An Anki change still waiting on another not yet made waits too:
        # each job checks its dependency when it starts.

        def startable(pid):
            row = now.get(pid)
            if row is None or row['status'] != 'pending':
                return False
            dep_id = row['depends_on_proposal_id']
            return dep_id is None or (
                self._proposal_row(dep_id)['status'] == 'applied')
        remote_ids = [pid for pid in remote_ids if startable(pid)]
        failed = [now[r['id']] for r in started
                  if r['id'] not in stale_ids and now[r['id']]['status'] == 'failed']
        waiting = [now[r['id']] for r in started
                   if now[r['id']]['status'] == 'pending'
                   and r['id'] not in elsewhere_ids
                   and r['id'] not in remote_ids]
        elsewhere = [{'id': r['id'], 'name': self._name(now[r['id']]),
                      'surface': elsewhere_ids[r['id']]} for r in started
                     if r['id'] in elsewhere_ids and now[r['id']]['status'] == 'pending']
        return {
            'applied': applied,
            'stale': [{'id': r['id'], 'name': self._name(r)} for r in stale],
            'failed': [{'id': r['id'], 'name': self._name(r), 'error': r['error']}
                       for r in failed],
            'waiting': [{'id': r['id'], 'name': self._name(r)} for r in waiting],
            'elsewhere': elsewhere,
            # #1203: the Anki changes the caller starts once this returns.
            'remote': remote_ids,
        }

    # ------------------------------------------------------------------
    # Undo
    # ------------------------------------------------------------------

    def undo_assistant_batch(self, batch_id: int) -> Dict[str, Any]:
        """Undo every applied proposal in a batch, newest first, in one
        transaction. Anything changed since it was accepted is left alone
        and named; a refusal is a ``ProposalError`` with a sentence."""
        if self.get_assistant_batch(batch_id) is None:
            raise ProposalError(f"There is no batch {batch_id}.")
        applied = self._proposal_rows(
            "batch_id = ? AND status = 'applied'", (batch_id,))
        applied.sort(key=lambda r: (r['applied_at'] or '', r['id']), reverse=True)
        if not applied:
            raise ProposalError(
                "Nothing in this batch has been accepted, so there is "
                "nothing to undo.")
        undone, skipped, notes = [], [], []
        # #1203 Design 3: the batch's Anki changes are undone by jobs after
        # the WIMI part commits, newest first; one WIMI cannot undo is left.
        remote: List[int] = []
        wimi_rows = []
        for row in applied:
            spec = self._remote_spec(row['op'])
            if spec is None:
                wimi_rows.append(row)
            elif spec.inverse is None:
                skipped.append({'id': row['id'], 'name': self._name(row),
                                'reason': 'cannot be undone from WIMI'})
            else:
                remote.append(row['id'])
        with self.transaction():
            for row in wimi_rows:
                outcome = self._undo_row(row)
                if outcome['undone']:
                    undone.append(row['id'])
                    notes.extend(outcome['notes'])
                else:
                    skipped.append({'id': row['id'], 'name': self._name(row),
                                    'reason': outcome['reason']})
            if not undone and not remote:
                raise ProposalError(
                    "Nothing was undone: every change in this batch was "
                    "changed again after it was accepted ("
                    + "; ".join(s['name'] for s in skipped) + ").",
                    [s['id'] for s in skipped])
            self.execute(
                "UPDATE assistant_batches SET undone_at = CURRENT_TIMESTAMP"
                " WHERE id = ?", (batch_id,))
        message = f"Undid {len(undone)} change{'s' if len(undone) != 1 else ''}"
        message += " in WIMI." if remote else "."
        if skipped:
            message += (
                f" {len(skipped)} {'was' if len(skipped) == 1 else 'were'} left "
                f"as {'it is' if len(skipped) == 1 else 'they are'}, because "
                f"{'it was' if len(skipped) == 1 else 'they were'} changed after "
                f"being accepted: " + "; ".join(s['name'] for s in skipped) + ".")
        if notes:
            message += " " + " ".join(notes)
        return {'undone': undone, 'skipped': skipped, 'notes': notes,
                'message': message, 'remote': remote}

    def _undo_row(self, row: Dict[str, Any]) -> Dict[str, Any]:
        """Undo one applied proposal, inside the caller's transaction, if it
        is still exactly as accepting left it (owner's answer 7). Returns
        ``{'undone': True, 'notes': [...]}`` or ``{'undone': False,
        'reason': ...}``. Its marks go with it; pending dependents fail."""
        try:
            op = proposal_ops.get(row['op'])
        except proposal_ops.UnknownOperation:
            return {'undone': False, 'reason': 'unknown operation'}
        if op.remote is not None:
            return {'undone': False, 'reason': 'a change in Anki, undone through Anki'}
        payload = _loads(row['payload_json']) or {}
        result = _stored_result(_loads(row['result_json']))
        if not proposal_ops.state_matches(
                row['applied_fingerprint'],
                lambda: op.applied_state(self, payload, result)):
            return {'undone': False, 'reason': 'changed since it was accepted'}
        notes: List[str] = []
        with self.transaction():
            outcome = op.inverse(self, _loads(row['before_json']), result)
        # An inverse may say what it could not put back exactly (a note
        # whose entry is gone, #984 Wave 4); said with the count.
        if isinstance(outcome, dict):
            notes.extend(str(n) for n in outcome.get('notes') or [])
        self.execute(
            "UPDATE assistant_proposals SET status = 'undone',"
            " undone_at = CURRENT_TIMESTAMP WHERE id = ?", (row['id'],))
        self.execute("DELETE FROM assistant_marks WHERE proposal_id = ?", (row['id'],))
        self._fail_dependents(row, 'was undone')
        return {'undone': True, 'notes': notes}

    def undo_assistant_proposal(self, proposal_id: int) -> Dict[str, Any]:
        """Undo ONE applied change, the bubble's Undo (#1117), in one
        transaction: first every applied change that depends on it
        (``depends_on_proposal_id``, deepest first, newest first among
        siblings), then the change itself. Each is undone only if it is
        still as accepting left it -- ``undo_assistant_batch``'s rule.

        **All or nothing.** A dependent that cannot be undone (changed
        since) keeps what it depends on, so the change asked for cannot be
        undone either; then nothing is undone, and the refusal names what
        was kept and why. The change's own state is judged only after its
        dependents are undone, because a session's state counts the
        entries in it. Refused, changing nothing, when the change is not
        applied. Returns ``{'undone', 'skipped', 'notes', 'message'}``;
        ``skipped`` is empty on success, kept for the batch shape.
        """
        row = self._proposal_row(proposal_id)
        if row['status'] != 'applied':
            name = self._name(row)
            raise ProposalError(
                f"{name[:1].upper() + name[1:]} is {row['status']}, so there is "
                f"nothing to undo.", [proposal_id])
        if self._remote_spec(row['op']) is not None:
            # #1203: the bridge's assistant_undo job undoes it, in Anki.
            name = self._name(row)
            raise ProposalError(
                f"{name[:1].upper() + name[1:]} is a change in Anki, which WIMI "
                f"undoes through Anki.", [proposal_id])

        # Dependents before what they depend on; among siblings, newest first.
        order: List[Dict[str, Any]] = []
        seen: set = set()

        def collect(r):
            if r['id'] in seen:
                return
            seen.add(r['id'])
            children = self._proposal_rows(
                "depends_on_proposal_id = ? AND status = 'applied'", (r['id'],))
            children.sort(key=lambda c: (c['applied_at'] or '', c['id']), reverse=True)
            for child in children:
                collect(child)
            order.append(r)

        collect(row)
        undone: List[int] = []
        notes: List[str] = []
        with self.transaction():
            for r in order:
                outcome = self._undo_row(r)
                if not outcome['undone']:
                    kept = self._name(r)
                    if r['id'] == proposal_id:
                        why = f"{kept} {outcome['reason']}"
                        if outcome['reason'] == 'changed since it was accepted':
                            why = f"{kept} was changed after it was made"
                    else:
                        why = (f"{kept}, which depends on it, "
                               + ("was changed after it was made"
                                  if outcome['reason'] == 'changed since it was accepted'
                                  else f"cannot be undone ({outcome['reason']})"))
                    # Raising rolls back every dependent undone above.
                    raise ProposalError(
                        f"Nothing was undone: {why}, so WIMI leaves it as it is.",
                        [r['id']])
                undone.append(r['id'])
                notes.extend(outcome['notes'])
        message = f"Undid {len(undone)} change{'s' if len(undone) != 1 else ''}."
        if notes:
            message += " " + " ".join(notes)
        return {'undone': undone, 'skipped': [], 'notes': notes, 'message': message}

    # ------------------------------------------------------------------
    # One turn's changes (#1193 Wave 10)
    # ------------------------------------------------------------------

    #: What each status says on a turn's change, in the panel.
    TURN_STATUS_TEXT = {
        'applied': "Made.",
        'pending': "Waiting for your answer on the Assistant changes page.",
        'rejected': "You chose not to, so nothing was changed.",
        'stale': "Not made: what it was based on had changed.",
        'failed': "Not made: WIMI could not make it.",
        'undone': "Undone.",
    }

    def turn_changes(self, proposal_ids: Iterable[int]) -> Dict[str, Any]:
        """The changes one turn of the assistant panel filed (#1193 Wave
        10), in the order given (the order the turn filed them), each with
        what it changed field by field
        (:func:`database.proposal_change_fields.change_fields`), its status
        in words, and whether its own Undo is offered (``can_undo``, the
        marks' rule). A removal says what the student chose.

        ``undoable`` names the changes *Undo all of this turn* would undo:
        every one still applied. Undone and pending ones are left out, and
        when none is left the button is not drawn. An id with no row (a
        profile that never had it) is left out."""
        wanted: List[int] = []
        for value in proposal_ids or []:
            if isinstance(value, bool):
                continue
            try:
                pid = int(value)
            except (TypeError, ValueError):
                continue
            if pid not in wanted:
                wanted.append(pid)
        if not wanted:
            return {'changes': [], 'undoable': []}
        marks = ",".join("?" * len(wanted))
        rows = {r['id']: r for r in self._proposal_rows(f"id IN ({marks})", wanted)}
        changes: List[Dict[str, Any]] = []
        for pid in wanted:
            row = rows.get(pid)
            if row is None:
                continue
            card = self._describe(row)
            asked = bool(card.get('asks_first'))
            status = row['status']
            text = self.TURN_STATUS_TEXT.get(status, status)
            if asked and status == 'applied':
                text = "You allowed this removal."
            elif asked and status == 'rejected':
                text = "You chose to keep it, so nothing was removed."
            elif asked and status == 'pending':
                text = "This removal waits for your answer on the Assistant changes page."
            if status == 'undone' and asked:
                text = "You allowed this removal, then undid it."
            fields = change_fields(self, row)
            changes.append({
                'id': pid,
                'title': card.get('title'),
                'sentence': card.get('sentence'),
                'status': status,
                'status_text': text,
                'asked_first': asked,
                'reject_note': row['reject_note'] if status == 'rejected' else None,
                # An applied change with an error is an Undo that did not
                # happen: an Anki change WIMI could not put back (#1269).
                'error': row['error'] if status in ('failed', 'stale', 'applied') else None,
                'can_undo': status == 'applied' and self._can_undo(pid),
                'remote': card.get('remote'),
                'new': fields['new'],
                'fields': fields['fields'],
            })
        return {'changes': changes,
                'undoable': [c['id'] for c in changes if c['status'] == 'applied']}

    def undo_assistant_turn(self, proposal_ids: Iterable[int]) -> Dict[str, Any]:
        """*Undo all of this turn* (#1193 Wave 10, owner's Q12 "Both"):
        undo every change in ``proposal_ids`` that is still applied, newest
        first, each through :meth:`undo_assistant_proposal` (so with what
        depends on it, under the fingerprint rule), inside ONE outer
        transaction. The inner blocks are savepoints, so the whole set
        commits or none of it does.

        **All or nothing.** If any change refuses -- it was changed since it
        was made, or something that depends on it (from this turn or a
        later one) was -- nothing is undone and the ``ProposalError`` names
        that change and why. This is deliberately not
        :meth:`undo_assistant_batch`, which skips what it cannot undo and
        undoes the rest; and a panel batch is a whole conversation, not a
        turn. Undone and pending changes are left out; refused when none is
        left. Returns ``{'undone', 'skipped', 'notes', 'message'}``."""
        wanted = []
        for value in proposal_ids or []:
            try:
                wanted.append(int(value))
            except (TypeError, ValueError):
                continue
        if not wanted:
            raise ProposalError("This turn made no changes, so there is nothing to undo.")
        marks = ",".join("?" * len(wanted))
        applied = self._proposal_rows(
            f"id IN ({marks}) AND status = 'applied'", wanted)
        if not applied:
            raise ProposalError(
                "Nothing from this turn is left to undo: its changes are undone "
                "already, or were never made.")
        applied.sort(key=lambda r: (r['applied_at'] or '', r['id']), reverse=True)
        # #1203: the turn's Anki changes are undone by jobs after the WIMI
        # part commits (the caller starts them); one WIMI cannot undo stays.
        remote = [r['id'] for r in applied
                  if (spec := self._remote_spec(r['op'])) is not None
                  and spec.inverse is not None]
        applied = [r for r in applied if self._remote_spec(r['op']) is None]
        undone: List[int] = []
        notes: List[str] = []
        with self.transaction():
            for row in applied:
                # Undoing a newer change may have undone this one with it,
                # or this one's dependent with it; only what is still applied.
                if self._proposal_row(row['id'])['status'] != 'applied':
                    continue
                try:
                    out = self.undo_assistant_proposal(row['id'])
                except ProposalError as exc:
                    reason = str(exc)
                    prefix = "Nothing was undone: "
                    if reason.startswith(prefix):
                        reason = reason[len(prefix):]
                    # Raising here rolls back every change undone above.
                    raise ProposalError(
                        f"Nothing from this turn was undone: {reason}",
                        exc.proposal_ids or [row['id']]) from None
                for pid in out['undone']:
                    if pid not in undone:
                        undone.append(pid)
                notes.extend(out['notes'])
        message = f"Undid {len(undone)} change{'s' if len(undone) != 1 else ''}."
        if notes:
            message += " " + " ".join(notes)
        return {'undone': undone, 'skipped': [], 'notes': notes, 'message': message,
                'remote': remote}

    def assistant_marks_of(self, proposal_ids: Iterable[int]) -> Dict[int, List[Dict[str, Any]]]:
        """The marks each proposal left (``{target_kind, target_id,
        field}``), read BEFORE an undo deletes them, so the pages that drew
        them can be told to redraw (#1193 Wave 10)."""
        wanted = [int(i) for i in proposal_ids or []]
        out: Dict[int, List[Dict[str, Any]]] = {i: [] for i in wanted}
        if not wanted:
            return out
        marks = ",".join("?" * len(wanted))
        for r in self.fetchall(
                "SELECT proposal_id, target_kind, target_id, field FROM assistant_marks"
                f" WHERE proposal_id IN ({marks}) ORDER BY id", tuple(wanted)):
            out[r['proposal_id']].append({'target_kind': r['target_kind'],
                                          'target_id': r['target_id'],
                                          'field': r['field']})
        return out

    def assistant_marks_by_proposal(self) -> Dict[int, List[Dict[str, Any]]]:
        """Every mark there is, by proposal (``{target_kind, target_id,
        field}``). Read BEFORE an undo from the Assistant changes page or
        its dialog (#1275): which changes an undo takes with it (its
        dependents, from any batch) is known only afterwards, when their
        marks are already deleted. Marks exist only on applied changes, so
        this is what any undo could take."""
        out: Dict[int, List[Dict[str, Any]]] = {}
        for r in self.fetchall(
                "SELECT proposal_id, target_kind, target_id, field FROM assistant_marks"
                " ORDER BY id"):
            out.setdefault(r['proposal_id'], []).append(
                {'target_kind': r['target_kind'], 'target_id': r['target_id'],
                 'field': r['field']})
        return out

    # ------------------------------------------------------------------
    # Direct application and marks (#1117 Wave 1)
    # ------------------------------------------------------------------

    def proposal_asks_first(self, proposal_id: int) -> bool:
        """Whether this proposal is a removal that asks first (#1117
        decision 6). One this WIMI does not know asks too: nothing applies
        it without the student."""
        row = self._proposal_row(proposal_id)
        try:
            op = proposal_ops.get(row['op'])
        except proposal_ops.UnknownOperation:
            return True
        return proposal_ops.op_asks_first(op, self, _loads(row['payload_json']) or {})

    def apply_direct(self, proposal_id: int) -> Dict[str, Any]:
        """Apply one pending proposal the moment it arrives (#1117), on the
        GUI's connection, through :meth:`apply_proposals` with surface
        ``'direct'``. Raises only when the proposal is not pending; for
        every outcome it returns ``{'status', 'result', 'marks', 'error'}``:

        * ``applied``: done; ``result`` is the apply's, ``marks`` what it
          touched.
        * ``asks_first``: a removal; nothing was done and it stays pending
          for the student's Accept.
        * ``stale``: what it was made against has changed; nothing written.
        * ``failed``: the apply raised; nothing written.
        * ``pending``: refused before anything was written and still
          waiting -- its card asks the student something (``Op.ready``), or
          it depends on a change not yet applied.
        """
        row = self._proposal_row(proposal_id)
        if row['status'] != 'pending':
            raise ProposalError(
                f"{self._name(row).capitalize()} is already {row['status']}.",
                [proposal_id])
        if self._remote_spec(row['op']) is not None:
            # #1203: ``app.assistant.direct_changes.apply_now`` routes an
            # Anki change to the bridge's job before it gets here.
            raise ProposalError(
                f"{self._name(row).capitalize()} is a change in Anki, which "
                f"WIMI makes through Anki, not here.", [proposal_id])
        if self.proposal_asks_first(proposal_id):
            return {'status': 'asks_first', 'result': None, 'marks': [], 'error': None}
        try:
            self.apply_proposals([proposal_id], surface='direct')
        except ProposalError as exc:
            now = self._proposal_row(proposal_id)['status']
            status = now if now in ('stale', 'failed') else 'pending'
            return {'status': status, 'result': None, 'marks': [], 'error': str(exc)}
        now = self._proposal_row(proposal_id)
        marks = [dict(r) for r in self.fetchall(
            "SELECT target_kind, target_id, field FROM assistant_marks"
            " WHERE proposal_id = ? ORDER BY id", (proposal_id,))]
        return {'status': 'applied',
                'result': _stored_result(_loads(now['result_json'])),
                'marks': marks, 'error': None}

    def proposal_outcome(self, proposal_id: int) -> Dict[str, Any]:
        """Where one proposal stands now, in :meth:`apply_direct`'s shape
        plus the student's ``reject_note``: what a tool waiting for the
        student's answer on a removal reads (#1117 Wave 2)."""
        row = self._proposal_row(proposal_id)
        out: Dict[str, Any] = {'status': row['status'], 'result': None,
                               'marks': [], 'error': row['error'],
                               'reject_note': row['reject_note']}
        if self._remote_spec(row['op']) is not None:
            # #1203: still being made in Anki, so a tool keeps waiting.
            out['in_flight'] = _in_flight(row) is not None
        if row['status'] == 'applied':
            out['result'] = _stored_result(_loads(row['result_json']))
            out['marks'] = [dict(r) for r in self.fetchall(
                "SELECT target_kind, target_id, field FROM assistant_marks"
                " WHERE proposal_id = ? ORDER BY id", (proposal_id,))]
        return out

    def write_block_memory_on_save(self, entry_id: int,
                                   review_session_id: int) -> Optional[int]:
        """The student saved ``entry_id`` (#1117, owner 2026-11-25, "Once I
        Save one"): if an applied block of results made it and what that
        block would remember for its bank still waits, write it now, in the
        caller's transaction, and record it on the proposal so it is never
        written twice and the block's Undo restores it. Returns the
        proposal's id when something was waiting, else None."""
        from ..proposal_ops_block_results import BLOCK_RESULTS_OP, write_pending_memory
        rows = self.fetchall(
            "SELECT id, before_json, result_json FROM assistant_proposals"
            " WHERE op = ? AND status = 'applied' AND target_id = ?"
            " ORDER BY id", (BLOCK_RESULTS_OP, int(review_session_id)))
        for row in rows:
            stored = _loads(row['result_json'])
            result = _stored_result(stored)
            if not isinstance(result, dict) or not result.get('pending_memory'):
                continue
            if int(entry_id) not in {e.get('entry_id') for e in result.get('entries') or []}:
                continue
            with self.transaction():
                updated, marks = write_pending_memory(
                    self, _loads(row['before_json']), result, int(entry_id))
                if updated is None:
                    return None
                if isinstance(stored, dict) and 'proposed_payload' in stored:
                    stored = {**stored, 'result': updated}
                else:
                    stored = updated
                self.execute(
                    "UPDATE assistant_proposals SET result_json = ? WHERE id = ?",
                    (_dumps(stored), row['id']))
                self._write_marks(row['id'], marks)
            return row['id']
        return None

    def _write_marks(self, proposal_id: int, marks) -> None:
        """Write ``Op.marks``' answer for ``proposal_id``. Call inside the
        apply's transaction. A repeated (kind, id, field) is written once."""
        seen = set()
        for kind, target_id, field in marks or []:
            key = (str(kind), int(target_id), None if field is None else str(field))
            if key in seen:
                continue
            seen.add(key)
            self.execute(
                "INSERT INTO assistant_marks (proposal_id, target_kind, target_id,"
                " field) VALUES (?, ?, ?, ?)", (proposal_id, *key))

    def get_assistant_marks(self, target_kind: str,
                            target_ids: Iterable[int]) -> List[Dict[str, Any]]:
        """The active marks on ``target_ids`` of ``target_kind``: not
        cleared, on a change still applied. Each is ``{id, proposal_id,
        batch_id, op, target_kind, target_id, field, created_at,
        can_undo}``; ``can_undo`` says whether that change is still exactly
        as the assistant left it, so a bubble offers Undo only when it can
        work (#174). ``op`` lets a page say what Undo does: on the entry
        form, undoing ``entry.create`` removes the whole entry (Wave 3).
        A mark on an image copied off the question bank page also carries
        ``note``, ``COPIED_WORDS_LABEL`` (#1153 Wave 5, comment 15782)."""
        if isinstance(target_ids, int):
            target_ids = [target_ids]
        ids = sorted({int(i) for i in target_ids})
        if not ids:
            return []
        marks = ",".join("?" * len(ids))
        rows = [dict(r) for r in self.fetchall(
            f"SELECT m.id, m.proposal_id, p.batch_id, p.op, m.target_kind, m.target_id,"
            f" m.field, m.created_at, p.payload_json FROM assistant_marks m"
            f" JOIN assistant_proposals p ON p.id = m.proposal_id"
            f" WHERE m.target_kind = ? AND m.target_id IN ({marks})"
            f" AND m.cleared_at IS NULL AND p.status = 'applied'"
            f" ORDER BY m.target_id, m.id", (target_kind, *ids))]
        undoable: Dict[int, bool] = {}
        for mark in rows:
            # #1153 Wave 5 (owner, comment 15782): an image copied off the
            # question bank page says so on its bubble, under the usual words.
            payload_json = mark.pop('payload_json', None)
            if mark['op'] == 'media.add' and mark['target_kind'] == 'entry_media':
                from ..proposal_ops_media import COPIED_WORDS_LABEL, copied_from_bank
                if copied_from_bank(_loads(payload_json) or {}):
                    mark['note'] = COPIED_WORDS_LABEL
            pid = mark['proposal_id']
            if pid not in undoable:
                undoable[pid] = self._can_undo(pid)
            mark['can_undo'] = undoable[pid]
        return rows

    def _can_undo(self, proposal_id: int) -> bool:
        row = self._proposal_row(proposal_id)
        if row['status'] != 'applied':
            return False
        try:
            op = proposal_ops.get(row['op'])
        except proposal_ops.UnknownOperation:
            return False
        if op.remote is not None:
            # #1203 Design 3: whether Anki still holds what the change left
            # needs Anki, so it is not known here (None): the page offers
            # Undo, which checks as it goes and never promises (#174). A
            # change WIMI cannot undo offers none.
            return False if op.remote.inverse is None else None
        payload = _loads(row['payload_json']) or {}
        result = _stored_result(_loads(row['result_json']))
        try:
            return proposal_ops.state_matches(
                row['applied_fingerprint'],
                lambda: op.applied_state(self, payload, result))
        except Exception:  # noqa: BLE001 - its target is gone: no Undo to offer
            return False

    def clear_assistant_marks(self, target_kind: str, target_id: int,
                              field: Optional[str] = None, *,
                              include_whole: bool = False) -> int:
        """The student edited it (#1117 decision 3): clear the marks on
        ``field`` of one target, or every mark on it when ``field`` is
        None. Returns how many were cleared.

        ``include_whole`` (#1117 Wave 4) also clears the target's
        whole-object marks (``field`` NULL) along with ``field``'s: a
        subject the assistant made carries one mark with no field, and the
        student renaming it has edited what that mark is about. Another
        field's mark is left alone."""
        sql = ("UPDATE assistant_marks SET cleared_at = CURRENT_TIMESTAMP"
               " WHERE target_kind = ? AND target_id = ? AND cleared_at IS NULL")
        params: List[Any] = [target_kind, int(target_id)]
        if field is not None:
            sql += " AND (field = ? OR field IS NULL)" if include_whole else " AND field = ?"
            params.append(field)
        with self.transaction():
            return self.execute(sql, tuple(params)).rowcount

    # ------------------------------------------------------------------
    # Changes made in Anki (#1203 Wave 1)
    # ------------------------------------------------------------------
    #
    # The bridge's ``assistant_apply``, ``assistant_undo`` and
    # ``assistant_reconcile`` jobs (``AnkiBridgeMixin``) make the change on
    # the ``wimi-anki`` worker, which never touches this database; these
    # methods are their start and finish halves, on the GUI thread.

    @staticmethod
    def _remote_spec(op_name: str):
        """The operation's ``RemoteSpec``, or None for a WIMI change or one
        this WIMI does not know."""
        try:
            return proposal_ops.get(op_name).remote
        except proposal_ops.UnknownOperation:
            return None

    def _is_remote_op(self, op_name: str) -> bool:
        return self._remote_spec(op_name) is not None

    def proposal_is_remote(self, proposal_id: int) -> bool:
        """Whether this proposal is a change in Anki (#1203)."""
        return self._is_remote_op(self._proposal_row(proposal_id)['op'])

    def begin_remote_apply(self, proposal_id: int,
                           edits: Optional[Dict[str, Any]] = None,
                           surface: str = 'review') -> Dict[str, Any]:
        """Accept one pending Anki change: validate the payload the student
        accepted (``edits``, as :meth:`apply_proposals` takes them), run its
        ``ready`` hook, check its dependency is made, and write the
        in-flight marker on the row, which stays ``pending`` until the job
        answers. Returns what the job needs: ``{id, op, payload, proposed,
        fingerprint}``. Refuses, writing nothing, with a ``ProposalError``.

        ``surface='direct'`` is WIMI making it the moment it arrives
        (#1117), which a change that asks first never is."""
        row = self._proposal_row(proposal_id)
        name = self._name(row)
        name = name[:1].upper() + name[1:]
        if row['status'] != 'pending':
            raise ProposalError(f"{name} is already {row['status']}.", [proposal_id])
        try:
            op = proposal_ops.get(row['op'])
        except proposal_ops.UnknownOperation:
            raise ProposalError(
                f"This version of WIMI cannot apply {self._name(row)}; it can "
                f"only be rejected.", [proposal_id]) from None
        if op.remote is None:
            raise ProposalError(f"{name} is not a change in Anki.", [proposal_id])
        if _in_flight(row) is not None:
            raise ProposalError(f"{name} is being made in Anki already.", [proposal_id])
        proposed = _loads(row['payload_json']) or {}
        accepted = dict(proposed)
        if edits:
            editable = {f['key'] for f in op.describe(self, proposed).get('fields', [])
                        if f.get('editable')}
            for key, value in edits.items():
                if key in editable and key != 'observed':
                    accepted[key] = value
            try:
                accepted = op.validate(self, accepted)
            except ValidationError as exc:
                raise ProposalError(f"{name}: {exc}", [proposal_id]) from None
            # What was read from Anki is never the student's to edit.
            accepted['observed'] = proposed.get('observed')
        if surface == 'direct' and proposal_ops.op_asks_first(op, self, accepted):
            raise ProposalError(f"{name} asks the student first.", [proposal_id])
        if op.ready is not None:
            try:
                op.ready(self, accepted)
            except ValidationError as exc:
                raise ProposalError(f"{name}: {exc}", [proposal_id]) from None
        dep_id = row['depends_on_proposal_id']
        if dep_id is not None:
            dep = self._proposal_row(dep_id)
            if dep['status'] != 'applied':
                raise ProposalError(
                    f"Accept {self._name(dep)} first: {self._name(row)} depends "
                    f"on it.", [proposal_id])
        marker = {IN_FLIGHT_KEY: datetime.now(timezone.utc).isoformat(),
                  'accepted': accepted, 'surface': surface}
        with self.transaction():
            self.execute(
                "UPDATE assistant_proposals SET result_json = ?, error = NULL"
                " WHERE id = ? AND status = 'pending'",
                (_dumps(marker), proposal_id))
        return {'id': proposal_id, 'op': op.name, 'payload': accepted,
                'proposed': proposed, 'fingerprint': row['fingerprint']}

    def anki_show_query(self, proposal_id: int) -> str:
        """The Anki search *Show in Anki* opens for one change (#1203 Wave 6,
        owner's Q15), built from the row as it is now. Refuses, with a
        sentence, a change with nothing left in Anki to show."""
        row = self._proposal_row(proposal_id)
        query = show_in_anki_query(
            row['op'], row['status'], _loads(row['payload_json']),
            _stored_result(_loads(row['result_json'])))
        if query is None:
            name = self._name(row)
            raise ProposalError(
                f"{name[:1].upper() + name[1:]} has nothing in Anki to show.",
                [proposal_id])
        return query

    def in_flight_remote_proposals(self) -> List[Dict[str, Any]]:
        """Every pending Anki change with an in-flight marker, oldest first:
        what a crash (or a profile switch) left between a job's start and
        its finish. ``{id, op, payload}``, ``payload`` being the accepted
        one."""
        out = []
        for row in self._proposal_rows(
                "status = 'pending' AND result_json LIKE ?", ('%"in_flight"%',)):
            marker = _in_flight(row)
            if marker is None:
                continue
            out.append({'id': row['id'], 'op': row['op'],
                        'payload': marker.get('accepted')
                        or _loads(row['payload_json']) or {}})
        return out

    def record_remote_outcome(self, proposal_id: int,
                              outcome: Dict[str, Any]) -> Dict[str, Any]:
        """Record what an ``assistant_apply`` or ``assistant_reconcile`` job
        found, in one transaction. ``outcome['kind']`` is:

        * ``applied``: ``result``, ``before`` (the Anki state it replaced),
          ``after_digest`` (of the read-back, stored stamped as
          ``applied_fingerprint``) and ``anki_profile``; the marks are
          written from ``Op.marks``.
        * ``stale`` / ``failed``: with ``error``; what depends on it fails.
        * ``not_sent``: Anki was not open, so nothing was changed. The
          marker goes and the change stays pending, saying so.

        A row no longer in flight (settled already) is left alone:
        ``{'recorded': False}``."""
        row = self._proposal_row(proposal_id)
        marker = _in_flight(row)
        if marker is None:
            return {'recorded': False, 'status': row['status']}
        kind = outcome.get('kind')
        proposed = _loads(row['payload_json']) or {}
        accepted = marker.get('accepted') or proposed
        marks: List[Dict[str, Any]] = []
        result = None
        with self.transaction():
            if kind == 'applied':
                op = proposal_ops.get(row['op'])
                result = outcome.get('result')
                stored = result
                if accepted != proposed:
                    stored = {'result': result, 'proposed_payload': proposed}
                before = {'remote': True, 'state': outcome.get('before'),
                          'anki_profile': outcome.get('anki_profile')}
                self.execute(
                    "UPDATE assistant_proposals SET status = 'applied',"
                    " payload_json = ?, before_json = ?, result_json = ?,"
                    " applied_fingerprint = ?, error = NULL,"
                    " decided_at = CURRENT_TIMESTAMP,"
                    " applied_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (_dumps(accepted), _dumps(before), _dumps(stored),
                     proposal_ops.stamp(outcome['after_digest']), proposal_id))
                self._write_marks(proposal_id, op.marks(self, accepted, result))
                marks = [dict(r) for r in self.fetchall(
                    "SELECT target_kind, target_id, field FROM assistant_marks"
                    " WHERE proposal_id = ? ORDER BY id", (proposal_id,))]
                status = 'applied'
            elif kind in ('stale', 'failed'):
                self.execute(
                    "UPDATE assistant_proposals SET status = ?,"
                    " result_json = NULL, error = ?,"
                    " decided_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (kind, outcome.get('error'), proposal_id))
                self._fail_dependents(
                    row, 'is out of date' if kind == 'stale' else 'could not be applied')
                status = kind
            elif kind == 'not_sent':
                self.execute(
                    "UPDATE assistant_proposals SET result_json = NULL, error = ?"
                    " WHERE id = ?",
                    (outcome.get('error') or ANKI_CLOSED_AT_ACCEPT, proposal_id))
                status = 'pending'
            else:
                raise ProposalError(f"Unknown outcome {kind!r}.", [proposal_id])
        return {'recorded': True, 'status': status, 'result': result,
                'marks': marks, 'error': outcome.get('error')}

    def remote_undo_plan(self, proposal_id: int) -> Dict[str, Any]:
        """What an ``assistant_undo`` job needs for one applied Anki change:
        ``{id, op, payload, before, result, applied_fingerprint,
        anki_profile}``. Refuses, with a sentence, a change that is not
        applied, one WIMI cannot undo, and one an applied change still
        depends on."""
        row = self._proposal_row(proposal_id)
        name = self._name(row)
        name = name[:1].upper() + name[1:]
        spec = self._remote_spec(row['op'])
        if spec is None:
            raise ProposalError(f"{name} is not a change in Anki.", [proposal_id])
        if row['status'] != 'applied':
            raise ProposalError(
                f"{name} is {row['status']}, so there is nothing to undo.",
                [proposal_id])
        if spec.inverse is None:
            raise ProposalError(
                f"{name}: {proposal_ops.IRREVERSIBLE_TEXT}", [proposal_id])
        children = self._proposal_rows(
            "depends_on_proposal_id = ? AND status = 'applied'", (proposal_id,))
        if children:
            raise ProposalError(
                f"Nothing was undone: {self._name(children[0])} depends on it. "
                f"Undo that first.", [children[0]['id']])
        before = _loads(row['before_json'])
        return {'id': proposal_id, 'op': row['op'],
                'payload': _loads(row['payload_json']) or {},
                'before': _remote_before(before),
                'result': _stored_result(_loads(row['result_json'])),
                'applied_fingerprint': row['applied_fingerprint'],
                'anki_profile': (before.get('anki_profile')
                                 if isinstance(before, dict) else None),
                # #1203 Design 4: the tag rule needs the other changes.
                'wimi_tags': self.anki_wimi_tag_holders(proposal_id)}

    def anki_wimi_tag_holders(self, exclude_id: Optional[int] = None) -> Dict[str, List[int]]:
        """The Anki notes the OTHER applied assistant changes hold the
        ``WIMI::assistant`` tag on (#1203 Design 4, owner's Q7 and R2-Q3):
        ``tagged``, every note one of them tagged, and ``owned``, every note
        one of them owns the tag on. A new change carries ``owned`` forward,
        and an Undo takes the tag off only a note no other change lists in
        ``tagged``. Read on the GUI thread and handed to the worker as plain
        data; never stored."""
        tagged: set = set()
        owned: set = set()
        # #1203 Wave 4 (R2-Q2): ``WIMI::copied-from-bank`` keeps its own two
        # lists, by the same rule.
        copied_tagged: set = set()
        copied_owned: set = set()
        for row in self._proposal_rows("status = 'applied' AND op LIKE 'anki.%'"):
            if exclude_id is not None and row['id'] == exclude_id:
                continue
            result = _stored_result(_loads(row['result_json']))
            if not isinstance(result, dict):
                continue
            for key, into in (('tagged', tagged), ('tag_owned', owned),
                              ('copied_tagged', copied_tagged),
                              ('copied_tag_owned', copied_owned)):
                for note in result.get(key) or []:
                    if isinstance(note, int) and not isinstance(note, bool):
                        into.add(note)
        return {'tagged': sorted(tagged), 'owned': sorted(owned),
                'copied_tagged': sorted(copied_tagged),
                'copied_owned': sorted(copied_owned)}

    def record_remote_undo(self, proposal_id: int,
                           outcome: Dict[str, Any]) -> Dict[str, Any]:
        """Record what an ``assistant_undo`` job found. ``outcome['kind']``:

        * ``undone``: the change is ``undone``, its marks go, and a pending
          change depending on it fails.
        * ``changed``: the student changed it in Anki since, so nothing was
          undone; its marks are cleared (the check found the change no
          longer the assistant's, Design 4) and the card says why.
        * ``refused``: nothing was undone for another reason (another Anki
          profile, Anki closed); the card says why and the marks stay.

        Returns ``{'recorded', 'status', 'error'}``; a change no longer
        applied is left alone."""
        row = self._proposal_row(proposal_id)
        if row['status'] != 'applied':
            return {'recorded': False, 'status': row['status'], 'error': None}
        kind = outcome.get('kind')
        error = outcome.get('error')
        with self.transaction():
            if kind == 'undone':
                self.execute(
                    "UPDATE assistant_proposals SET status = 'undone', error = NULL,"
                    " undone_at = CURRENT_TIMESTAMP WHERE id = ?", (proposal_id,))
                self.execute("DELETE FROM assistant_marks WHERE proposal_id = ?",
                             (proposal_id,))
                self._fail_dependents(row, 'was undone')
                status = 'undone'
            elif kind in ('changed', 'refused'):
                self.execute("UPDATE assistant_proposals SET error = ? WHERE id = ?",
                             (error, proposal_id))
                if kind == 'changed':
                    self.execute(
                        "UPDATE assistant_marks SET cleared_at = CURRENT_TIMESTAMP"
                        " WHERE proposal_id = ? AND cleared_at IS NULL", (proposal_id,))
                status = 'applied'
            else:
                raise ProposalError(f"Unknown outcome {kind!r}.", [proposal_id])
        return {'recorded': True, 'status': status, 'error': error}
