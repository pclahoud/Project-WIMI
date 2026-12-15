/**
 * WIMI API — proposing relations from the student's own explanation (#60).
 *
 * **The proposals come from the student's assistant** (Settings → Assistant,
 * #1007 Wave 2): `ready` in the status is the assistant's answer, a failed
 * poll carries `error.message` as the sentence to show, and there is no
 * threshold. The local model, and with it the four model-download wrappers
 * this module used to carry, were retired in #1007 Wave 3 (2026-11-15).
 *
 * The companion to `relations.js`: that module writes relations the student
 * authored, this one asks the assistant what their explanation already said
 * and offers each answer for endorsement.
 *
 * Two things about these wrappers are not obvious from their names.
 *
 * **An unavailable assistant is a resolved promise, not a rejection.**
 * `api._callBridge` throws on `success=false`, and the owner's decision
 * (#380, #5179, kept by #1007) is that the entry form shows *nothing at
 * all* when relations cannot be found — no disabled button, no notice. So
 * `proposeRelationsForEntry` resolves with `{available: false, state}` and
 * a caller that has drawn a button it should not have can go quiet instead
 * of raising a toast. The same goes for `{started: false, reason}`: an
 * entry with no explanation yet is an ordinary state.
 *
 * **Poll, do not await.** The request runs on a worker and can take tens
 * of seconds; `proposeRelationsForEntry` returns a `job_id` immediately and
 * `pollRelationProposals` is what finishes. Read `error.retryable` before
 * offering a retry (#174).
 */
(function(api) {
    'use strict';

    /**
     * Whether Find related topics can run: the assistant is set up.
     *
     * @returns {Promise<{ready: boolean,
     *   assistant: {ready: boolean, provider: (string|null),
     *     hosted: boolean, provider_name: (string|null),
     *     disclosure_needed: boolean}}>}
     */
    api.getRelationExtractionStatus = async function() {
        return api._callBridge('getRelationExtractionStatus');
    };

    /**
     * Ask the assistant what this entry's explanation relates.
     *
     * Started by a press, never automatically (owner's decision, #380): with
     * a hosted provider a press is a request the student pays for under
     * their own key.
     *
     * `token` is opaque and comes back on every poll, unmodified. The
     * **caller** decides whether proposals are stale, and it can only do
     * that if what it sent comes back — pass a value that identifies the
     * entry and the attempt.
     *
     * @param {{entryId: number, token?: *}} params
     * @returns {Promise<{available: boolean, state: string,
     *   started: boolean, reason?: string, token?: *, job_id?: string,
     *   entry_id?: number, labels?: Array<string>,
     *   vocabulary_terms?: number}>}
     *   `available: false` means the assistant is not set up — render
     *   nothing. `reason: 'disclosure_needed'` (with `provider_name`) means
     *   nothing was sent: ask, then `acknowledgeRelationsDisclosure`. `started: false` with a `reason` of `no_explanation`,
     *   `no_relation_types` or `no_subjects` is an ordinary state, not an
     *   error: none of the three is worth a model pass.
     */
    api.proposeRelationsForEntry = async function(params) {
        params = params || {};
        return api._callBridge('proposeRelationsForEntry', JSON.stringify({
            entry_id: params.entryId,
            token: params.token === undefined ? null : params.token
        }));
    };

    /**
     * Where a pass has got to, and its proposals once it lands.
     *
     * Each proposal is **already written** as an unconfirmed relation
     * (#5494): `origin='extracted'`, the assistant's sentence as its reason,
     * `confirmed_at` null, and invisible on the deep dive until the student
     * endorses it with `acceptRelationProposal`. So `relation_id` is a real
     * row, not a placeholder.
     *
     * @param {string} jobId
     * @returns {Promise<{job_id: string,
     *   state: ('running'|'done'|'cancelled'|'failed'),
     *   entry_id: (number|null), token: *,
     *   proposals?: Array<Object>, refused?: Object,
     *   pending_elsewhere?: Array<Object>, counts?: Object,
     *   error?: {kind: string, message: string, retryable: boolean}}>}
     *   `refused` counts candidates the bridge would not write, by reason;
     *   it is never drawn. `error.message` is the sentence to show, and a
     *   retry is offered only when `error.retryable` is true (#174).
     */
    api.pollRelationProposals = async function(jobId) {
        return api._callBridge('pollRelationProposals', jobId);
    };

    /**
     * Ask a pass to stop. A queued one never starts; a running one stops.
     *
     * @param {string} jobId
     * @returns {Promise<{cancelled: boolean}>} whether there was anything to
     *   stop. A finished pass is left alone — its result exists, and
     *   discarding it would throw away work the student waited for.
     */
    api.cancelRelationExtraction = async function(jobId) {
        return api._callBridge('cancelRelationExtraction', jobId);
    };

    /**
     * The student pressed Continue on the hosted-provider disclosure.
     *
     * #1007 decision 4: the first press of *Find related topics* with a
     * hosted provider says where the explanation goes before anything is
     * sent. `proposeRelationsForEntry` answers `{started: false, reason:
     * 'disclosure_needed', provider_name}` until this is called once on this
     * computer (remembered per device, m044).
     *
     * @returns {Promise<{seen: boolean}>}
     */
    api.acknowledgeRelationsDisclosure = async function() {
        return api._callBridge('acknowledgeRelationsDisclosure');
    };

    /**
     * Endorse a proposal, which is what makes the relation visible.
     *
     * The reason arrives prefilled with the passage and is editable; a blank
     * one is refused, because #14's decision 2 makes the sentence mandatory
     * and there is no explain-later state.
     *
     * Pass `changeType: true` to set the type, **including** setting it to
     * null for an untyped relation. Without the flag this call cannot tell
     * "leave the type alone" from "make it untyped", and one of those
     * silently retypes a relation the student did not retype. Retyping is
     * worth having: of 31 rejections in #60's adjudication, 11 were *right
     * pair, wrong type*, which is fixed by choosing the right one rather
     * than rejecting a true pair.
     *
     * `fromSubjectId` / `toSubjectId` move an end of the proposal, and
     * passing them swapped reverses it. Omit either to keep that end.
     *
     * @param {{relationId: number, reason?: string,
     *          relationTypeId?: (number|null),
     *          changeType?: boolean,
     *          fromSubjectId?: number, toSubjectId?: number}} params
     * @returns {Promise<Object>} the confirmed row. Rejects with the database
     *   layer's own sentence when refused — a blank reason, a retired type,
     *   or a retype onto a pair that already carries that type. Show it.
     */
    api.acceptRelationProposal = async function(params) {
        params = params || {};
        return api._callBridge('acceptRelationProposal', JSON.stringify({
            relation_id: params.relationId,
            reason: params.reason === undefined ? null : params.reason,
            relation_type_id: params.relationTypeId === undefined
                ? null : params.relationTypeId,
            change_type: !!params.changeType,
            from_subject_id: params.fromSubjectId || null,
            to_subject_id: params.toSubjectId || null
        }));
    };

    /**
     * Reject a proposal, recording **which kind** of rejection it was.
     *
     * `kind` is required and has no default, because the kind decides the
     * scope and guessing is how the mechanism this replaces behaved:
     *
     * - `'misread'` — the extractor read this sentence wrongly. Suppressed
     *   for **this entry only**; the same pair may extract perfectly from a
     *   different explanation tomorrow. This was **25 of 45** rejections in
     *   #60's adjudication, which is why it is the common case rather than
     *   the exception.
     * - `'not_related'` — the two subjects are not related at all.
     *   Suppressed **everywhere**, because it is a claim about the subjects
     *   rather than about one piece of text.
     *
     * Also removes the unconfirmed row, in one transaction with the
     * rejection: leaving it would keep the pair both suppressed and
     * unwritable by hand.
     *
     * A pair may be rejected with no proposal in front of the student — pass
     * `fromSubjectId` and `toSubjectId` instead of `relationId`. A
     * `'misread'` then needs `sourceEntryId`, since it is a statement about
     * a particular text.
     *
     * @param {{kind: ('misread'|'not_related'), relationId?: number,
     *          fromSubjectId?: number, toSubjectId?: number,
     *          relationTypeId?: (number|null), sourceEntryId?: number,
     *          passage?: string}} params
     * @returns {Promise<{rejection: Object, deleted: boolean}>}
     */
    api.rejectRelationProposal = async function(params) {
        params = params || {};
        return api._callBridge('rejectRelationProposal', JSON.stringify({
            kind: params.kind,
            relation_id: params.relationId || null,
            from_subject_id: params.fromSubjectId || null,
            to_subject_id: params.toSubjectId || null,
            relation_type_id: params.relationTypeId === undefined
                ? null : params.relationTypeId,
            source_entry_id: params.sourceEntryId || null,
            passage: params.passage === undefined ? null : params.passage
        }));
    };

})(window._wimiApi);
