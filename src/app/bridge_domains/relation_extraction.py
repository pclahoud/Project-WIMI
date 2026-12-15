"""Find related topics' bridge surface (#60), asking the assistant (#1007).

**#1007 Wave 2 (2026-11-15) swapped the producer and kept the pipeline.**
*Find related topics* asks the model the student chose in Settings ->
Assistant (``app.assistant.relations``). The slots, their contracts and
``_relations_finish``'s main-thread write are #60's; availability is two
states (``_relations_assistant_state``); a hosted provider is disclosed once
per computer (m044, ``acknowledgeRelationsDisclosure``).

**#1007 Wave 3 (2026-11-15) retired the local GLiNER2 model** and with it
``app/relation_extraction/``, the four model-download slots
(``startRelationModelDownload``, ``pollRelationModelDownload``,
``cancelRelationModelDownload``, ``discardRelationModelDownload``), the
local-model half of ``getRelationExtractionStatus``, the relations build and
``scripts/check_relations_runtime_imports.py``. The owner decided there is no
local fallback (#1007 decision 1). So the import rule that gate enforced on
this file -- every import of the feature function-level -- no longer applies;
the function-level imports of ``app.assistant`` that remain are ordinary
deferral, not a rule. The mixin and file keep their names: renaming them
would touch the bridge composition, the JS API module and every test that
names them, for no change in behaviour.

A named failure is data, not a failed response
----------------------------------------------
``api._callBridge`` throws on ``success=false`` and **discards ``data``**
(``_bridge.js``'s ``_handleResponse``). So a named failure returned as a
failed response would reach the page as a bare sentence with no ``kind``, and
the page could not tell a retryable failure from one a second press cannot
fix (#174).

* ``success=false`` means **the bridge could not do its job** -- no user
  database, malformed JSON, an unexpected exception. Nothing for the student
  to act on and nothing to branch on.
* A **named** failure of a pass is a successful response carrying
  ``error: {kind, message, retryable}`` in its data.

Silence is the resting state, not an error
------------------------------------------
Owner's decision, 2026-10-04, kept by #1007: a machine that cannot find
relations gets silence on the entry form -- no disabled button, no
"unavailable" notice. The only thing the entry form reads from
``getRelationExtractionStatus`` is ``ready``.
"""

import json
import logging
from typing import Any, Dict, List, Optional

from PyQt6.QtCore import pyqtSlot

from app.bridge_test_instrumentation import instrumented_slot
from database.exceptions import SubjectNodeError, ValidationError

from ..bridge_helpers import serialize_response

logger = logging.getLogger(__name__)


class RelationExtractionBridgeMixin:
    """Bridge mixin for relation extraction. Composed into DatabaseBridge."""

    # ==================================================================
    # Helpers (not slots)
    # ==================================================================

    # -- the assistant that answers (#1007 Wave 2) ------------------------

    #: A test hands the bridge a fake provider through this: a callable
    #: ``(kind, model, api_key, endpoint) -> provider``. ``None`` means
    #: ``app.assistant.providers.make_provider``.
    _relations_provider_factory = None

    def _relations_assistant_state(self) -> Dict[str, Any]:
        """Whether *Find related topics* can ask the student's assistant.

        **Two states** (#1007, decision 1): ready, or not set up. Ready means
        ``device_settings.assistant_provider`` is set, a model is named, and
        the provider either needs no key or the credential store holds one
        for this profile -- the same test the assistant panel's
        ``_setup_problem`` makes, so the panel and this button cannot
        disagree about whether the assistant is set up. Anything else is not
        set up, and the entry form draws nothing (#174).

        ``disclosure_needed`` is true when the provider is hosted and the
        student has not pressed Continue on this computer (decision 4, m044).
        """
        from app.assistant.providers import needs_key
        state: Dict[str, Any] = {
            'ready': False, 'provider': None, 'hosted': False,
            'provider_name': None, 'disclosure_needed': False,
        }
        db = self.user_db
        if db is None:
            return state
        try:
            settings = db.get_all_settings() or {}
        except Exception as e:  # noqa: BLE001 - a settings read must not break the form
            self._log_error(f'relations: could not read the assistant settings: {e}')
            return state
        kind = settings.get('assistant_provider')
        model = settings.get('assistant_model')
        if kind in ('claude_plan', 'chatgpt_plan'):
            # #1193 Waves 3 and 4 (owner, comment 16166: "Yes, through the
            # engine"): the plan answers as a one-shot engine job. Ready when
            # the panel's own check says the plan can run (program and
            # sign-in), and hosted: the explanation goes to Anthropic or
            # OpenAI, so the disclosure is asked first, as for a key.
            checker = getattr(self, 'engine_setup_problem', None)
            try:
                problem = checker(kind) if callable(checker) else 'not_installed'
            except Exception as e:  # noqa: BLE001 - a check must not break the form
                self._log_error(f'relations: the plan check failed: {type(e).__name__}')
                return state
            if problem is not None:
                return state
            claude = kind == 'claude_plan'
            state.update(provider=kind, hosted=True, ready=True,
                         provider_name='Anthropic' if claude else 'OpenAI',
                         under='on your Claude plan' if claude else 'on your ChatGPT plan',
                         disclosure_needed=not settings.get('relations_disclosure_seen'))
            return state
        if not kind or not model:
            return state
        hosted = needs_key(kind)
        state.update(provider=kind, hosted=hosted,
                     provider_name=self._relations_provider_name(
                         kind, settings.get('assistant_endpoint')))
        if hosted:
            try:
                store = self._assistant_keystore()
                if not (store.available() and store.has(db.get_profile_uuid(), kind)):
                    return state
            except Exception as e:  # noqa: BLE001
                self._log_error(f'relations: the credential store failed: {type(e).__name__}')
                return state
        state['ready'] = True
        state['disclosure_needed'] = bool(
            hosted and not settings.get('relations_disclosure_seen'))
        return state

    @staticmethod
    def _relations_provider_name(kind: Optional[str], endpoint: Optional[str]) -> str:
        """The provider as the disclosure names it."""
        from urllib.parse import urlsplit
        if kind == 'anthropic':
            return 'Anthropic'
        if kind == 'openai':
            host = ''
            if endpoint:
                try:
                    host = urlsplit(endpoint).hostname or ''
                except ValueError:
                    host = ''
            if not host or host == 'api.openai.com':
                return 'OpenAI'
            return f'the service at {host}'
        return 'the model on this computer'

    def _relations_provider(self):
        """Build the provider from this computer's settings and key, on the
        main thread. The worker is handed the object, never the database."""
        from app.assistant.providers import make_provider
        db = self.user_db
        settings = db.get_all_settings()
        kind = settings['assistant_provider']
        model = settings['assistant_model']
        endpoint = settings.get('assistant_endpoint')
        reasoning = settings.get('assistant_reasoning_effort')
        if kind == 'claude_plan':
            # #1193 Wave 3: one question to the Claude plan, the report tool
            # served by a recording server of its own (never WIMI's).
            from app.assistant.engines.claude_plan import ClaudeOneShot
            getter = getattr(self, 'claude_engine_sdk', None)
            return ClaudeOneShot(self.engine_launch(kind),
                                 sdk=getter() if callable(getter) else None,
                                 reasoning_effort=reasoning)
        if kind == 'chatgpt_plan':
            # #1193 Wave 4: the same, on the ChatGPT plan: Codex is handed a
            # recording server of the job's own, on an endpoint of its own.
            from app.assistant.engines.chatgpt_plan import ChatGptOneShot
            getter = getattr(self, 'codex_engine_adapter', None)
            return ChatGptOneShot(self.engine_launch(kind),
                                  adapter=getter() if callable(getter) else None,
                                  reasoning_effort=reasoning)
        key = self._assistant_keystore().get(db.get_profile_uuid(), kind)
        if self._relations_provider_factory is not None:
            # A test's fake: the four-argument contract it was written to.
            return self._relations_provider_factory(kind, model, key, endpoint)
        # The panel's reasoning level (#1020): one setting, both surfaces.
        return make_provider(kind, model, api_key=key, endpoint=endpoint,
                             reasoning_effort=reasoning)

    def _relations_jobs(self):
        """The assistant job runner, built on first use.

        A plain attribute so a test can inject one, as the browser pane's
        controller is.
        """
        jobs = getattr(self, '_relations_jobs_obj', None)
        if jobs is None:
            from app.assistant.relations import AssistantRelationJobs
            jobs = AssistantRelationJobs()
            self._relations_jobs_obj = jobs
        return jobs

    def shutdown_relation_extraction(self) -> None:
        """Stop the workers. Safe to call more than once, and never raises.

        Not wired into ``MainWindow`` -- neither folder sync's executor nor
        speech-to-text's is, and the process exiting is what stops them. It
        exists so a host that wants an orderly teardown has one call to make,
        and so a test can reclaim the threads.
        """
        jobs = getattr(self, '_relations_jobs_obj', None)
        if jobs is not None:
            try:
                jobs.shutdown()
            except Exception as e:  # noqa: BLE001 - teardown must not raise
                logger.warning('relations: extraction shutdown failed: %s', e)
            self._relations_jobs_obj = None

    # ==================================================================
    # Status
    # ==================================================================

    @pyqtSlot(result=str)
    @instrumented_slot
    def getRelationExtractionStatus(self) -> str:
        """Whether *Find related topics* can run.

        ``ready`` is the assistant's answer and the entry form reads nothing
        else: ``true`` when the assistant is set up
        (:meth:`_relations_assistant_state`), ``false`` otherwise, and the
        form draws nothing when it is false (#1007 decision 1, #174). The same
        facts are under ``assistant``.

        Since #1007 Wave 3 this carries nothing about a local model: the
        ``state``, ``local_model_ready``, ``actionable``, ``missing``,
        ``model``, ``licence`` and ``download`` fields went with it.
        """
        try:
            assistant = self._relations_assistant_state()
        except Exception as e:
            self._log_error(f'getRelationExtractionStatus failed: {e}')
            return serialize_response(
                False, error=f'Failed to read relation extraction status: {e}')
        return serialize_response(True, data={
            'ready': assistant['ready'],
            'assistant': assistant,
        })

    @pyqtSlot(result=str)
    @instrumented_slot
    def acknowledgeRelationsDisclosure(self) -> str:
        """The student pressed Continue on the hosted-provider disclosure
        (#1007 decision 4). Remembered on this computer (m044), so the next
        press sends without asking."""
        if not self.user_db:
            return serialize_response(False, error='No user database connected')
        try:
            self.user_db.update_device_settings(relations_disclosure_seen=1)
        except Exception as e:  # noqa: BLE001
            self._log_error(f'acknowledgeRelationsDisclosure failed: {e}')
            return serialize_response(
                False, error='WIMI could not remember that on this computer.')
        return serialize_response(True, data={'seen': True})

    # ==================================================================
    # Proposing relations from an entry's explanation
    # ==================================================================

    @pyqtSlot(str, result=str)
    @instrumented_slot
    def proposeRelationsForEntry(self, params_json: str) -> str:
        """Ask the student's assistant what their explanation relates.

        **Started by a press, never automatically** (owner's decision, #380,
        unchanged by #1007): with a hosted provider a press is a request the
        student pays for under their own key.

        Since #1007 Wave 2 the producer is the assistant: one
        ``provider.stream()`` with the ``report_relations`` tool, on a worker
        that is handed strings and a provider object and touches no database
        (``app.assistant.relations``). Everything the request needs is read
        HERE, on the main thread.

        Args:
            params_json: JSON with ``entry_id`` (required) and an optional
                opaque ``token``, echoed on every poll and never interpreted:
                the page decides staleness (#59's §3.5).

        Returns:
            JSON response whose ``data`` carries ``{available, state}`` and,
            when a pass started, ``{job_id, token, entry_id, subject_count,
            type_count}``.

            **An assistant that is not set up is a success carrying
            ``available: false``**, so a page with a stale button goes quiet
            rather than raising a toast (#174).

            ``started: false`` with a ``reason`` is also a success:
            ``no_explanation``, ``no_relation_types`` and ``no_subjects`` are
            ordinary states, and ``disclosure_needed`` (with
            ``provider_name``) means a hosted provider has not been disclosed
            on this computer yet (decision 4): nothing is sent until
            ``acknowledgeRelationsDisclosure``.
        """
        if not self.user_db:
            return serialize_response(False, error='No user database connected')

        from app.assistant.relations import build_prompt, plain_text

        try:
            params = json.loads(params_json) if params_json else {}
            entry_id = params.get('entry_id')
            if not entry_id:
                return serialize_response(False, error='entry_id is required')
            entry_id = int(entry_id)
            token = params.get('token')

            assistant = self._relations_assistant_state()
            if not assistant['ready']:
                return serialize_response(True, data={
                    'available': False, 'state': 'not_set_up',
                    'started': False, 'reason': 'not_set_up'})

            source = self.user_db.get_extraction_source(entry_id)
            text = plain_text(source['explanation'])
            if not text:
                return serialize_response(True, data={
                    'available': True, 'state': 'ready', 'started': False,
                    'reason': 'no_explanation', 'token': token})

            types = self.user_db.get_relation_types(source['exam_id'])
            if not types:
                # An exam whose list is empty or entirely retired.
                return serialize_response(True, data={
                    'available': True, 'state': 'ready', 'started': False,
                    'reason': 'no_relation_types', 'token': token})

            subjects = self.user_db.get_extraction_vocabulary(source['exam_context'])
            if len(subjects) < 2:
                # A relation joins two subjects; one cannot relate to itself.
                return serialize_response(True, data={
                    'available': True, 'state': 'ready', 'started': False,
                    'reason': 'no_subjects', 'token': token})

            # Decision 4: nothing leaves the computer for a hosted provider
            # until the student has read where it goes. Checked AFTER the
            # ordinary not-started states, so the question is asked only
            # when a press would really send something.
            if assistant['disclosure_needed']:
                return serialize_response(True, data={
                    'available': True, 'state': 'ready', 'started': False,
                    'reason': 'disclosure_needed', 'token': token,
                    'provider_name': assistant['provider_name'],
                    'under': assistant.get('under')})

            system, user_text = build_prompt(
                text, subjects, types,
                axis_names=self.user_db._dimension_names())
            provider = self._relations_provider()

            jobs = self._relations_jobs()
            job_id = jobs.start(
                provider, system, user_text,
                context={'entry_id': entry_id, 'token': token},
                finish=self._relations_finish(
                    entry_id=entry_id,
                    exam_context=source['exam_context'],
                    exam_id=source['exam_id'],
                ),
                hosted=assistant['hosted'],
            )
            # Drop the *previous* job, not this one: a page polls once more
            # after it sees a result, and forgetting earlier would turn that
            # into ``unknown_job``. ``forget`` leaves an uncollected job alone.
            previous = getattr(self, '_relations_last_job', None)
            if previous is not None and previous != job_id:
                jobs.forget(previous)
            self._relations_last_job = job_id
        except SubjectNodeError as e:
            return serialize_response(False, error=str(e))
        except ValueError as e:
            # A non-numeric id or invalid JSON (``JSONDecodeError`` is a
            # ``ValueError``): a malformed request, not a failure.
            self._log_error(f'proposeRelationsForEntry refused: {e}',
                            {'params_json': params_json})
            return serialize_response(False, error=f'Cannot find relations: {e}')
        except Exception as e:
            self._log_error(f'proposeRelationsForEntry failed: {e}',
                            {'params_json': params_json})
            return serialize_response(
                False, error=f'Failed to start finding relations: {e}')

        return serialize_response(True, data={
            'available': True,
            'state': 'ready',
            'started': True,
            'job_id': job_id,
            'token': token,
            'entry_id': entry_id,
            'subject_count': len(subjects),
            'type_count': len(types),
        })

    def _relations_finish(self, *, entry_id, exam_context, exam_id):
        """The callable the job runner's ``poll`` runs on the polling thread.

        **This is the one place this feature touches the database**, and it
        is safe only because ``poll`` runs it inline on the thread that
        called it, which is the Qt main thread (``base_db.py``).

        It validates every candidate the model reported BEFORE writing it
        (#1007 decision 2 is enforced here, by code, not by the prompt), and
        then writes what survives as **unconfirmed** relations (#5494):
        ``origin='extracted'``, the model's sentence as the reason,
        ``confirmed_at`` NULL, invisible until the student endorses it.

        Unchanged from #60, in one transaction: the entry's own previous
        proposals are discarded first (#382), the suppression set is read
        AFTER the discard, #382's adoption still applies to a hand-written
        relation later, and #390's pending-elsewhere note is built from the
        suppressed pairs.
        """
        from app.assistant.relations import (
            UNTYPED_LABEL, parse_tool_calls, validate_candidates,
        )

        def finish(calls) -> Dict[str, Any]:
            db = self.user_db
            if db is None:
                # The profile was switched while the pass ran.
                return {'proposals': [], 'refused': {}, 'counts': {},
                        'pending_elsewhere': [], 'reason': 'profile_closed'}

            candidates, malformed = parse_tool_calls(calls)
            written: List[Dict[str, Any]] = []
            write_refused = 0

            with db.transaction():
                discarded = db.discard_unconfirmed_proposals_for_entry(entry_id)

                # AFTER the discard and inside the transaction: this entry's
                # previous proposals would otherwise suppress everything they
                # had proposed, and a relation written while the pass ran has
                # to be in it or m026 refuses that insert.
                rejected = db.rejected_pairs_for_entry(entry_id)
                suppressed = rejected | db.existing_relation_pairs(exam_context)

                # Re-read here rather than trusting what the prompt was built
                # from: a subject archived or a type retired while the model
                # thought must not be written.
                subjects = {int(s['id']): s for s in
                            db.get_extraction_vocabulary(exam_context)}
                types = {int(t['id']): t for t in db.get_relation_types(exam_id)}

                report = validate_candidates(
                    candidates,
                    subject_ids=subjects,
                    type_ids=types,
                    suppressed=suppressed,
                    canonical=db._canonical_rejection_pair,
                    clean_reason=db._validated_reason,
                )

                for candidate in report.kept:
                    try:
                        relation = db.create_subject_relation(
                            candidate.from_subject_id,
                            candidate.to_subject_id,
                            candidate.reason,
                            origin='extracted',
                            source_entry_id=entry_id,
                            relation_type_id=candidate.relation_type_id,
                        )
                    except (ValidationError, SubjectNodeError) as exc:
                        # One proposal must not lose the rest; #95's savepoint
                        # discards only this insert.
                        logger.info('relations: a proposal was refused at '
                                    'write: %s', exc)
                        write_refused += 1
                        continue
                    rtype = types.get(candidate.relation_type_id) or {}
                    written.append({
                        'relation_id': relation['id'],
                        'from_subject_id': relation['from_subject_id'],
                        'to_subject_id': relation['to_subject_id'],
                        'from_subject_name': subjects[relation['from_subject_id']]['name'],
                        'to_subject_name': subjects[relation['to_subject_id']]['name'],
                        'relation_type_id': candidate.relation_type_id,
                        'label': rtype.get('label') or UNTYPED_LABEL,
                        'passage': relation['reason'],
                    })

                pending_elsewhere = self._relations_pending_elsewhere(
                    db, report.suppressed, rejected, exam_context, entry_id,
                    subjects, types)

            refused = dict(report.refused)
            if malformed:
                refused['malformed'] = malformed
            if write_refused:
                refused['write_refused'] = write_refused
            logger.info('relations: entry %s -> %d candidates, %d written, '
                        'refused %s, %d previous discarded', entry_id,
                        len(candidates) + malformed, len(written), refused,
                        discarded)
            return {
                'proposals': written,
                'refused': refused,
                'pending_elsewhere': pending_elsewhere,
                'counts': {'candidates': len(candidates) + malformed,
                           'written': len(written),
                           'refused': sum(refused.values()),
                           'previous_discarded': discarded},
            }

        return finish

    @staticmethod
    def _relations_pending_elsewhere(db, suppressed, rejected, exam_context,
                                     entry_id, subjects, types):
        """The suppressed pairs worth a note on the card (#390), one per pair.

        A pair is suppressed for one of four reasons, and the owner's decision
        is a note for exactly one of them: **an unanswered proposal waiting on
        another entry**. The other three say nothing:

        * a **rejection** -- the student's own decision, and re-surfacing it
          would undo the point of making it. Checked first, because the union
          the validator saw cannot say which source suppressed a pair;
        * a **confirmed** relation, already on the deep-dive panel;
        * a **hidden** one, whose subject was archived.

        The last two never reach this list because
        ``pending_proposals_elsewhere`` filters them in SQL. ``suppressed``
        is already canonical (:func:`validate_candidates`).
        """
        from app.assistant.relations import UNTYPED_LABEL

        if not suppressed:
            return []
        pending = db.pending_proposals_elsewhere(exam_context, entry_id)
        notes, seen = [], set()
        for candidate in suppressed:
            key = candidate.key()
            if key in rejected or key in seen or key not in pending:
                continue
            head = subjects.get(candidate.from_subject_id)
            tail = subjects.get(candidate.to_subject_id)
            if not (head and tail):
                continue
            seen.add(key)
            rtype = types.get(candidate.relation_type_id) or {}
            notes.append({
                'from_subject_name': head['name'],
                'to_subject_name': tail['name'],
                'label': rtype.get('label') or UNTYPED_LABEL,
                'relation_type_id': candidate.relation_type_id,
                **pending[key],
            })
        return notes

    @pyqtSlot(str, result=str)
    @instrumented_slot
    def pollRelationProposals(self, job_id: str) -> str:
        """Where a pass has got to, writing its proposals when it lands.

        The finish phase runs **inside this call, on this thread** -- see
        ``_relations_finish``.

        Returns:
            JSON response with ``{job_id, state, context, entry_id, token}``
            plus, when done, ``proposals``, ``refused`` (counts by reason,
            never drawn), ``pending_elsewhere`` and ``counts``; when failed,
            ``{error: {kind, message, retryable}, code, message}``, where
            ``message`` is a sentence for the student (#174) and ``retryable``
            says whether a second press can help; and ``state: 'cancelled'``
            when the student stopped it.
        """
        # The existing runner, never a fresh one: a stray poll of an id
        # nobody issued has no job to report on.
        jobs = getattr(self, '_relations_jobs_obj', None)
        if jobs is None:
            report = {'state': 'failed', 'context': {},
                      'error': {'kind': 'unknown_job',
                                'message': 'WIMI lost track of that search.',
                                'retryable': True}}
        else:
            try:
                report = jobs.poll(str(job_id))
            except Exception as e:
                self._log_error(f'pollRelationProposals failed: {e}',
                                {'job_id': job_id})
                return serialize_response(
                    False, error=f'Failed to poll relation extraction: {e}')

        state = report.get('state')
        context = dict(report.get('context') or {})
        data: Dict[str, Any] = {
            'job_id': str(job_id),
            'state': state,
            'context': context,
            'entry_id': context.get('entry_id'),
            'token': context.get('token'),
        }
        if state == 'done':
            data.update(report.get('result') or {})
        elif state == 'failed':
            error = report.get('error') or {}
            data['error'] = error
            data['code'] = error.get('kind')
            data['message'] = error.get('message')
        return serialize_response(True, data=data)

    @pyqtSlot(str, result=str)
    @instrumented_slot
    def cancelRelationExtraction(self, job_id: str) -> str:
        """Ask a pass to stop. A queued one never starts; a running one stops
        at its next chunk, or at once if it is waiting for one.

        Returns:
            JSON response with ``{cancelled}``: whether there was anything to
            stop. A finished pass is left alone, because its result exists.
        """
        jobs = getattr(self, '_relations_jobs_obj', None)
        if jobs is None:
            return serialize_response(True, data={'cancelled': False})
        try:
            return serialize_response(
                True, data={'cancelled': bool(jobs.cancel(str(job_id)))})
        except Exception as e:
            self._log_error(f'cancelRelationExtraction failed: {e}',
                            {'job_id': job_id})
            return serialize_response(
                False, error=f'Failed to cancel relation extraction: {e}')

    # ==================================================================
    # Accepting and rejecting a proposal
    # ==================================================================

    @pyqtSlot(str, result=str)
    @instrumented_slot
    def acceptRelationProposal(self, params_json: str) -> str:
        """Endorse a proposed relation, which is what makes it visible (#5494).

        Args:
            params_json: JSON with ``relation_id`` (required), optional
                ``reason`` (the edited passage) and, when the student retyped
                it, ``relation_type_id`` **with** ``change_type: true``.
                ``change_type`` exists because ``null`` is a legitimate value
                for that column -- it means untyped -- so without the flag
                this slot could not tell "leave the type alone" from "make it
                untyped", and one of those silently retypes a relation the
                student did not retype. Optional ``from_subject_id`` and
                ``to_subject_id`` move an end (or, swapped, reverse the
                relation); an absent or null one keeps that end.

        Returns:
            JSON response with the confirmed row, or ``success=false``
            carrying the sentence it was refused with. A blank reason and a
            retype onto an occupied pair are both normal user states and both
            arrive that way, because the student is looking at the field.
        """
        if not self.user_db:
            return serialize_response(False, error='No user database connected')
        try:
            params = json.loads(params_json) if params_json else {}
            relation_id = params.get('relation_id')
            if not relation_id:
                return serialize_response(False, error='relation_id is required')
            type_id = params.get('relation_type_id')
            return serialize_response(True, data=self.user_db.confirm_subject_relation(
                int(relation_id),
                reason=params.get('reason'),
                relation_type_id=int(type_id) if type_id is not None else None,
                change_type=bool(params.get('change_type')),
                from_subject_id=(int(params['from_subject_id'])
                                 if params.get('from_subject_id') else None),
                to_subject_id=(int(params['to_subject_id'])
                               if params.get('to_subject_id') else None),
            ))
        except (ValidationError, SubjectNodeError) as e:
            return serialize_response(False, error=str(e))
        except Exception as e:
            self._log_error(f'acceptRelationProposal failed: {e}',
                            {'params_json': params_json})
            return serialize_response(
                False, error=f'Failed to confirm relation: {e}')

    @pyqtSlot(str, result=str)
    @instrumented_slot
    def rejectRelationProposal(self, params_json: str) -> str:
        """Record a rejection by **kind** and remove the unconfirmed row (m027).

        The kind decides the scope, and there is no default: ``misread``
        suppresses the pair for *this entry only*, because it is a statement
        about one piece of text; ``not_related`` suppresses it everywhere,
        because it is a claim about the two subjects. #60's adjudication found
        **25 of 45 rejections meant "you misread my sentence"**, which is why
        #14's ``strength = -1`` sentinel was the wrong mechanism: it would
        have globally suppressed 25 true pairs.

        Args:
            params_json: JSON with ``relation_id`` (the unconfirmed row) or
                the pair as ``from_subject_id``/``to_subject_id``, plus
                ``kind`` (required) and optional ``relation_type_id`` and
                ``passage``.

        **The rejection and the deletion are one transaction.** If the
        rejection were recorded and the delete failed, the pair would stay
        suppressed *and* keep an invisible row occupying m026's ``UNIQUE`` --
        so the student could neither be proposed it again nor write it by
        hand. That is precisely the trap #4883 §6.2 identified in the sentinel
        approach, reached by a different route.

        Returns:
            JSON response with ``{rejection, deleted}``, or ``success=false``
            carrying the refusal -- an unknown kind, a self-loop, or a
            ``misread`` with no entry, each of which is a sentence rather than
            a constraint failure three frames down.
        """
        if not self.user_db:
            return serialize_response(False, error='No user database connected')
        try:
            params = json.loads(params_json) if params_json else {}
            kind = params.get('kind')
            if not kind:
                return serialize_response(
                    False,
                    error=('kind is required: "misread" if the extractor read '
                           'the sentence wrongly, "not_related" if the two '
                           'subjects are not related. They are scoped '
                           'differently, so there is no safe default.'))

            relation_id = params.get('relation_id')
            from_id = params.get('from_subject_id')
            to_id = params.get('to_subject_id')
            type_id = params.get('relation_type_id')
            source_entry_id = params.get('source_entry_id')
            passage = params.get('passage')

            row = None
            if relation_id:
                row = self.user_db.get_subject_relation(int(relation_id))
                if row is None:
                    return serialize_response(
                        False, error=f'Relation {relation_id} not found')
                # **A confirmed or hand-written relation is not a proposal**,
                # and without this that is a destructive surprise: this slot
                # deletes the row it is given, so rejecting an id that
                # happened to name the student's own visible relation would
                # delete it *and* suppress the pair for good. Only an
                # unconfirmed extraction is a proposal; anything else is
                # removed deliberately, through deleteSubjectRelation.
                if row['origin'] != 'extracted' or row['confirmed_at'] is not None:
                    return serialize_response(
                        False,
                        error=('That relation is not a proposal: it has been '
                               'confirmed or was written by hand. Remove it '
                               'from the relations panel instead.'))
                from_id = row['from_subject_id']
                to_id = row['to_subject_id']
                if type_id is None:
                    type_id = row['relation_type_id']
                if source_entry_id is None:
                    source_entry_id = row['source_entry_id']
                if passage is None:
                    passage = row['reason']
            if not from_id or not to_id:
                return serialize_response(
                    False,
                    error='relation_id, or both from_subject_id and '
                          'to_subject_id, are required')

            with self.user_db.transaction():
                rejection = self.user_db.record_relation_rejection(
                    int(from_id), int(to_id),
                    kind=str(kind),
                    relation_type_id=int(type_id) if type_id is not None else None,
                    source_entry_id=(int(source_entry_id)
                                     if source_entry_id is not None else None),
                    passage=passage,
                )
                deleted = False
                if row is not None:
                    deleted = self.user_db.delete_subject_relation(int(relation_id))
            return serialize_response(
                True, data={'rejection': rejection, 'deleted': bool(deleted)})
        except (ValidationError, SubjectNodeError) as e:
            return serialize_response(False, error=str(e))
        except Exception as e:
            self._log_error(f'rejectRelationProposal failed: {e}',
                            {'params_json': params_json})
            return serialize_response(
                False, error=f'Failed to record the rejection: {e}')
