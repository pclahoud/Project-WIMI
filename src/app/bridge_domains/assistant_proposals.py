"""Bridge surface for the assistant's proposals (#984 Wave 1).

Thin slots over ``database/domains/proposals.py``: the review page lists
batches, accepts (with the fields the student edited), rejects with an
optional note, accepts the rest of a batch and undoes a batch. Applying
happens HERE, on the GUI's main thread and the GUI's connection -- the MCP
server only ever inserts a proposal row.

A refusal is ``success=false`` carrying the store's sentence, never a
success with a quiet complaint (#240).

The page learns that something changed through ``assistantEvent``, a bridge
signal emitted by :class:`app.assistant_notifier.AssistantNotifier`.

**A change in Anki is never applied here** (#1203 Wave 1). Every Accept path
-- the asks-first dialog and the list's Accept (``acceptProposals``), and
*Accept the rest of this batch* -- splits the ids: the WIMI changes are
accepted in one transaction as before, and the Anki changes are started
after it commits, each as an ``assistant_apply`` job
(``AnkiBridgeMixin.start_assistant_anki_apply``). Undo does the same with
``assistant_undo`` jobs. The reply's ``anki`` key says which were started
and which were refused; how each one ended shows on its card.
"""
import json

from PyQt6.QtCore import pyqtSlot

from app.bridge_test_instrumentation import instrumented_slot
from database.exceptions import ProposalError

from ..bridge_helpers import serialize_response


class AssistantProposalsBridgeMixin:
    """Bridge mixin for the proposal review list. Composed into DatabaseBridge."""

    def _proposals_db(self):
        return self.user_db  # read at call time: a profile switch swaps it

    def _proposal_call(self, fn):
        db = self._proposals_db()
        if db is None:
            return serialize_response(False, error='No profile is open.')
        try:
            return serialize_response(True, data=fn(db))
        except ProposalError as exc:
            return serialize_response(False, error=str(exc))
        except Exception as exc:  # noqa: BLE001 - reported to the page
            self._log_error(f'assistant proposals: {exc}')
            return serialize_response(False, error=f'WIMI could not do that: {exc}')

    def _decided(self, fn):
        """A decision by the student (accept, reject): run it, then wake any
        tool waiting for their answer on a removal (#1117 Wave 2), which
        re-reads its proposal at once rather than at its next poll."""
        try:
            return self._proposal_call(fn)
        finally:
            wake = getattr(self, '_wake_proposal_waits', None)
            if callable(wake):
                wake()

    def _split_remote(self, db, ids):
        """``(wimi ids, anki ids)``, in the order given. An id with no row
        goes with the WIMI ids, whose call names it."""
        wimi, remote = [], []
        for pid in ids:
            try:
                (remote if db.proposal_is_remote(int(pid)) else wimi).append(pid)
            except Exception:  # noqa: BLE001 - refused by the store with a sentence
                wimi.append(pid)
        return wimi, remote

    def _start_anki(self, method, *args, **kwargs):
        start = getattr(self, method, None)
        if not callable(start):
            return {'started': [], 'refused': []}
        return start(*args, **kwargs)

    def _undo_one_change(self, db, proposal_id: int):
        """One change's Undo, wherever it is pressed: a WIMI change through
        ``undo_assistant_proposal``; an Anki change by starting its
        ``assistant_undo`` job (#1203), whose outcome shows on its card."""
        if db.proposal_is_remote(int(proposal_id)):
            self._start_anki('start_assistant_anki_undo', int(proposal_id), db=db)
            return {'undone': [], 'skipped': [], 'notes': [], 'queued': [int(proposal_id)],
                    'message': 'WIMI is undoing this change in Anki.'}
        return db.undo_assistant_proposal(proposal_id)

    def _undo_turn_changes(self, db, proposal_ids):
        """*Undo all of this turn*: the WIMI changes all or nothing, then the
        Anki ones as jobs (#1203)."""
        out = db.undo_assistant_turn(proposal_ids)
        anki = self._start_anki('start_assistant_anki_undos', out.get('remote') or [], db=db)
        if anki['started']:
            n = len(anki['started'])
            out['message'] += (f" {n} Anki change{'s are' if n != 1 else ' is'} "
                               f"being undone.")
        out['anki'] = anki
        return out

    def _announce_undone(self, db, out, marks) -> None:
        """Tell the open pages what an undo took back (#1275), through the
        same event the panel's turn undo sends (``announce_undone``, #1193
        Wave 10): an undo from this page or from the dialog over another
        page must redraw that page as an applied change does. ``marks`` was
        read before the undo deleted them. Never raises."""
        undone = list((out or {}).get('undone') or [])
        if not undone:
            return
        try:
            from app.assistant_notifier import announce_undone
            announce_undone(self, db, undone, marks or {})
        except Exception as exc:  # noqa: BLE001 - telling never fails the undo
            self._log_error(f'assistant undo: pages not told: {exc}')

    def _announce_accepted(self, db, out) -> None:
        """Tell the open pages what an Accept applied (#1290), through the
        event a change made at once sends (``announce_accepted``, #1117
        Wave 2): an Accept on the Assistant changes page or in its dialog
        over another page must redraw that page, as #1275 made an Undo
        there do. What waits for that Accept is a change nobody else will
        announce (a stdio leftover, a removal whose tool stopped waiting).
        A tool still waiting on its removal announces it too; the pages
        redraw once for the two (``AssistantRedraw`` coalesces a burst).
        Never raises."""
        applied = list((out or {}).get('applied') or [])
        if not applied:
            return
        try:
            from app.assistant_notifier import announce_accepted
            announce_accepted(self, db, applied)
        except Exception as exc:  # noqa: BLE001 - telling never fails the accept
            self._log_error(f'assistant accept: pages not told: {exc}')

    def _release_assistant_media(self, db, proposal_ids) -> None:
        """Remove the image files the given proposals no longer need
        (#1153), after their transaction has committed. Never raises."""
        if db is None:
            return
        try:
            from app.assistant.media_release import release_assistant_media_files
            release_assistant_media_files(
                db, getattr(self, 'media_manager', None), proposal_ids)
        except Exception as exc:  # noqa: BLE001 - a sweep never fails a decision
            self._log_error(f'assistant image files: {exc}')

    @pyqtSlot(result=str)
    @instrumented_slot
    def getAssistantProposals(self) -> str:
        """Every batch, newest first, with its proposals as cards, and the
        number still waiting."""
        settle = getattr(self, '_anki_settle', None)
        if callable(settle):
            settle()  # #1203: an Anki change that finished is shown finished
        return self._proposal_call(lambda db: {
            'batches': self._with_anki_undoing(db, self._with_image_previews(
                self._with_loop_runs(db, db.list_assistant_batches()))),
            'pending': db.count_pending_proposals(),
        })

    def _anki_undo_running(self, db, proposal_id: int) -> bool:
        running = getattr(self, 'anki_assistant_undo_running', None)
        return bool(callable(running) and running(db, int(proposal_id)))

    def _with_anki_undoing(self, db, batches):
        """An applied Anki change whose Undo is under way carries
        ``undoing: true`` (#1203 Wave 6), so its card shows the Undo in
        progress rather than a second Undo button. Known only to this
        process (the job is on this bridge's worker), so the store's card
        cannot say it."""
        for batch in batches:
            for proposal in batch.get('proposals') or []:
                if proposal.get('remote') and proposal.get('status') == 'applied':
                    proposal['undoing'] = self._anki_undo_running(db, proposal['id'])
        return batches

    def _with_image_previews(self, batches):
        """An image card shows the picture (#1153 Wave 2). The store's
        card names the file (``kind: 'image'``, ``file_uuid``) and never
        carries bytes, so an MCP preview stays small; the page's copy gets
        ``thumbnail_url``, the same data URL the entry form's grid uses (an
        SVG has no thumbnail and is sent whole, at most 1 MB by the intake's
        cap). A file that is not here (a stdio add from another computer)
        gives an empty string, and the card says so."""
        for batch in batches:
            for proposal in batch.get('proposals') or []:
                for fld in proposal.get('fields') or []:
                    if fld.get('kind') != 'image':
                        continue
                    uuid = fld.get('file_uuid')
                    fld['thumbnail_url'] = (
                        self._get_media_data_url(0, uuid, thumbnail=True)
                        if uuid else '')
        return batches

    @staticmethod
    def _with_loop_runs(db, batches):
        """A run over a session's batch (#1102 Wave 3) carries the run: its
        questions, failures and skips, and where it stopped, so the page
        shows the run as one card whose Undo undoes the whole run."""
        from app.loop_run_panel import progress_line
        for batch in batches:
            run = db.loop_run_for_batch(batch['id'])
            if run is not None:
                batch['loop_run'] = {
                    'id': run['id'], 'status': run['status'],
                    'questions': run['items_total'], 'done': run['items_done'],
                    'failed': run['items_failed'], 'skipped': run['items_skipped'],
                    'question_cap': run['question_cap'],
                    'collect_mode': run['collect_mode'],
                    'progress': progress_line(run),
                }
        return batches

    @pyqtSlot(result=str)
    @instrumented_slot
    def getPendingProposalCount(self) -> str:
        """``pending``: proposals waiting; ``batches``: how many batches the
        profile has, so the dashboard shows its link only once there is
        something to review or undo."""
        return self._proposal_call(lambda db: {
            'pending': db.count_pending_proposals(),
            'batches': db.count_assistant_batches(),
        })

    @pyqtSlot(str, result=str)
    @instrumented_slot
    def acceptProposals(self, params_json: str) -> str:
        """``{"ids": [...], "edits": {id: {field: value}}, "surface": page}``.
        All or none. ``surface`` names the page accepting them (default the
        review list); a calendar proposal is accepted only from the Calendar
        (#984 decision 10), except a removal, which ``'asked'`` accepts
        wherever its card is shown (#1117 Wave 2)."""
        params = json.loads(params_json or '{}')
        ids = params.get('ids') or []
        edits = params.get('edits') or {}
        surface = str(params.get('surface') or 'review')

        def accept(db):
            wimi, remote = self._split_remote(db, ids)
            out = (db.apply_proposals(wimi, edits, surface=surface)
                   if wimi else {'applied': []})
            # #1203: the Anki changes start after the WIMI ones committed.
            anki = self._start_anki('start_assistant_anki_applies', remote,
                                    edits, surface, db=db)
            if remote and not wimi and not anki['started']:
                raise ProposalError(anki['refused'][0]['error'],
                                    [r['id'] for r in anki['refused']])
            out['anki'] = anki
            # #1290: the page under the dialog redraws, as after a change.
            self._announce_accepted(db, out)
            return out
        try:
            return self._decided(accept)
        finally:
            # #1153: an image add that went stale or failed instead.
            self._release_assistant_media(self._proposals_db(), ids)

    @pyqtSlot(str, result=str)
    @instrumented_slot
    def rejectProposal(self, params_json: str) -> str:
        """``{"id": N, "note": "optional", "scope": null | "not_related"}``.

        ``scope`` is offered on a relation card only (#1007 Wave 1):
        ``not_related`` records the pair as Never related in m027, in the
        same transaction as the reject."""
        params = json.loads(params_json or '{}')
        proposal_id = int(params.get('id'))

        def reject(db):
            out = db.reject_proposal(proposal_id, params.get('note'),
                                     scope=params.get('scope') or None)
            # #1153: a rejected image add, and an add failed because what it
            # was built on was rejected, no longer needs its file.
            self._release_assistant_media(db, [proposal_id, *out.get('failed', [])])
            return out
        return self._decided(reject)

    @pyqtSlot(int, result=str)
    @instrumented_slot
    def acceptRestOfBatch(self, batch_id: int) -> str:
        try:
            def accept(db):
                out = db.accept_rest_of_batch(batch_id)
                out['anki'] = self._start_anki('start_assistant_anki_applies',
                                               out.get('remote') or [], db=db)
                self._announce_accepted(db, out)  # #1290
                return out
            return self._decided(accept)
        finally:
            db = self._proposals_db()
            if db is not None:
                from app.assistant.media_release import proposal_ids_of_batch
                try:
                    ids = proposal_ids_of_batch(db, batch_id)
                except Exception:  # noqa: BLE001 - no such batch: nothing to release
                    ids = []
                self._release_assistant_media(db, ids)

    @pyqtSlot(int, result=str)
    @instrumented_slot
    def undoAssistantBatch(self, batch_id: int) -> str:
        def undo(db):
            marks = db.assistant_marks_by_proposal()
            out = db.undo_assistant_batch(batch_id)
            self._release_assistant_media(db, out.get('undone', []))
            self._announce_undone(db, out, marks)
            # #1203 Design 3: the batch's Anki changes, newest first, as jobs.
            anki = self._start_anki('start_assistant_anki_undos',
                                    out.get('remote') or [], db=db)
            if anki['started']:
                n = len(anki['started'])
                out['message'] += (f" {n} Anki change{'s are' if n != 1 else ' is'} "
                                   f"being undone.")
            out['anki'] = anki
            return out
        return self._proposal_call(undo)

    # ------------------------------------------------------------------
    # #1117 Wave 1: marks, per-change undo, and the student's review of an
    # assistant's entry. Waves 3 and 4 draw the bubbles from these.
    # ------------------------------------------------------------------

    @pyqtSlot(str, result=str)
    @instrumented_slot
    def getAssistantMarks(self, params_json: str) -> str:
        """``{"target_kind": "entry", "target_ids": [N, ...]}``: the active
        "Entered by the AI assistant" marks on those targets, each with
        ``can_undo``."""
        params = json.loads(params_json or '{}')
        return self._proposal_call(lambda db: {'marks': db.get_assistant_marks(
            str(params.get('target_kind') or ''), params.get('target_ids') or [])})

    @pyqtSlot(str, result=str)
    @instrumented_slot
    def clearAssistantMarks(self, params_json: str) -> str:
        """``{"target_kind", "target_id", "field": null | name}``: the
        student edited it, so its bubble goes (#1117 decision 3). A null
        ``field`` clears every mark on the target. ``include_whole: true``
        also clears the target's whole-object marks with ``field``'s (Wave
        4: renaming a subject the assistant made)."""
        params = json.loads(params_json or '{}')
        return self._proposal_call(lambda db: {'cleared': db.clear_assistant_marks(
            str(params.get('target_kind') or ''), int(params.get('target_id')),
            params.get('field') or None,
            include_whole=bool(params.get('include_whole')))})

    @pyqtSlot(int, result=str)
    @instrumented_slot
    def undoAssistantProposal(self, proposal_id: int) -> str:
        """Undo one change and what depends on it, all or nothing."""
        def undo(db):
            marks = db.assistant_marks_by_proposal()
            out = self._undo_one_change(db, proposal_id)
            # #1153: what the undo took back may include an image add,
            # directly or as a dependent of an entry it built on.
            self._release_assistant_media(db, out.get('undone', []))
            # #1275: the page under the dialog redraws, as after a change.
            self._announce_undone(db, out, marks)
            return out
        return self._proposal_call(undo)

    @pyqtSlot(int, result=str)
    @instrumented_slot
    def getAssistantChangeState(self, proposal_id: int) -> str:
        """Where one change stands now (#1203 Wave 6): ``{id, status,
        error, remote, in_flight, undoing}``. What the entry page's bubble
        reads after its Undo of an Anki change started, until the job has
        answered: ``undoing`` false and ``status`` ``undone``, or still
        ``applied`` with the job's sentence in ``error`` (Anki not open,
        changed in Anki since)."""
        settle = getattr(self, '_anki_settle', None)
        if callable(settle):
            settle()  # a finished Undo is shown finished

        def state(db):
            pid = int(proposal_id)
            out = db.proposal_outcome(pid)
            remote = db.proposal_is_remote(pid)
            return {'id': pid, 'status': out['status'], 'error': out.get('error'),
                    'remote': 'anki' if remote else None,
                    'in_flight': bool(out.get('in_flight')),
                    'undoing': remote and self._anki_undo_running(db, pid)}
        return self._proposal_call(state)

    @pyqtSlot(int, result=str)
    @instrumented_slot
    def showAssistantChangeInAnki(self, proposal_id: int) -> str:
        """*Show in Anki* on an Anki change's card (#1203 Wave 6, owner's
        Q15: "May open Anki's browser or editor at a note; never sync"):
        start the job that opens Anki's browser at what the change touched.
        Returns ``{job_id}``; the page polls it with ``pollAnkiJob``, whose
        failure says Anki is not open. The search comes from the row, never
        from the page."""
        def show(db):
            start = getattr(self, 'start_assistant_show_in_anki', None)
            if not callable(start):
                raise ProposalError('Anki is not available in this WIMI.')
            return {'job_id': start(int(proposal_id), db=db)}
        return self._proposal_call(show)

    @pyqtSlot(int, result=str)
    @instrumented_slot
    def finishAssistantReview(self, entry_id: int) -> str:
        """The student's own Save on an entry an assistant made: it stops
        being a draft unless it is missing something (#1117 decision 4)."""
        def finish(db):
            entry = db.finish_assistant_review(entry_id)
            return {'entry_id': entry.id, 'is_draft': entry.is_draft,
                    'assistant_review': entry.assistant_review}
        return self._proposal_call(finish)

    @pyqtSlot(str, result=str)
    @instrumented_slot
    def getAssistantReviewCount(self, params_json: str) -> str:
        """``{"exam_context_id": N | null}``: how many entries an assistant
        made are waiting for the student, and the first of them (#1117 Wave
        3): ``{count, first: {entry_id, review_session_id} | null}``."""
        params = json.loads(params_json or '{}')
        exam = params.get('exam_context_id')
        return self._proposal_call(lambda db: db.count_assistant_review_entries(
            int(exam) if exam is not None else None))
