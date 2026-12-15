/**
 * WIMI API — the assistant's proposals (#984 Wave 1).
 *
 * Every refusal (out of date, already decided, could not be applied, nothing
 * to undo) is a sentence from the store; `_callBridge` throws it, so show
 * `error.message` as it is.
 *
 * `onAssistantEvent(callback)` connects to the bridge SIGNAL `assistantEvent`
 * in this page's own JS world: the callback gets the parsed payload,
 * `{kind: 'proposals_changed', pending: N}`, whenever an assistant files a
 * proposal on another connection. It returns a function that disconnects.
 */
(function(api) {
    'use strict';

    api.getAssistantProposals = async function() {
        return api._callBridge('getAssistantProposals');
    };

    api.getPendingProposalCount = async function() {
        return api._callBridge('getPendingProposalCount');
    };

    // ids: [proposalId, ...]; edits: {proposalId: {field: value}}.
    // surface: the page accepting them, 'review' unless given. A calendar
    // proposal is accepted only with 'calendar' (#984 decision 10).
    api.acceptProposals = async function(ids, edits, surface) {
        return api._callBridge('acceptProposals',
            JSON.stringify({ ids: ids || [], edits: edits || {},
                             surface: surface || 'review' }));
    };

    // scope: null for a plain reject, or 'not_related' on a relation card,
    // which also records the pair as Never related (#1007 Wave 1).
    api.rejectProposal = async function(id, note, scope) {
        return api._callBridge('rejectProposal',
            JSON.stringify({ id: id, note: note || null, scope: scope || null }));
    };

    api.acceptRestOfBatch = async function(batchId) {
        return api._callBridge('acceptRestOfBatch', batchId);
    };

    api.undoAssistantBatch = async function(batchId) {
        return api._callBridge('undoAssistantBatch', batchId);
    };

    // #1117 Wave 1: the "Entered by the AI assistant" marks. Returns
    // {marks: [{id, proposal_id, batch_id, target_kind, target_id, field,
    // created_at, can_undo}]}, active marks only.
    api.getAssistantMarks = async function(targetKind, targetIds) {
        return api._callBridge('getAssistantMarks',
            JSON.stringify({ target_kind: targetKind, target_ids: targetIds || [] }));
    };

    // The student edited it (decision 3). field: one field, or null for
    // every mark on the target. includeWhole (Wave 4): also clear the
    // target's whole-object marks (field null) with that field's.
    // Returns {cleared: N}.
    api.clearAssistantMarks = async function(targetKind, targetId, field, includeWhole) {
        return api._callBridge('clearAssistantMarks',
            JSON.stringify({ target_kind: targetKind, target_id: targetId,
                             field: field || null,
                             include_whole: !!includeWhole }));
    };

    // One change and what depends on it, all or nothing; a refusal is the
    // store's sentence. Returns {undone, skipped, notes, message}.
    api.undoAssistantProposal = async function(proposalId) {
        return api._callBridge('undoAssistantProposal', proposalId);
    };

    // #1203 Wave 6: where one change stands now, {id, status, error, remote,
    // in_flight, undoing}. An Undo of an Anki change is a job; this is what
    // a page reads until it has answered.
    api.getAssistantChangeState = async function(proposalId) {
        return api._callBridge('getAssistantChangeState', proposalId);
    };

    // #1203 Wave 6 (owner's Q15): open Anki's browser at what one Anki
    // change touched, and wait for Anki's answer. Rejects with an Error
    // whose `kind` is the Anki error kind ('unavailable' when Anki is not
    // open), as runAnkiJob does.
    api.showAssistantChangeInAnki = async function(proposalId) {
        var started = await api._callBridge('showAssistantChangeInAnki', proposalId);
        for (;;) {
            var report = await api.pollAnkiJob(started.job_id);
            if (report.state === 'done') return report.result;
            if (report.state === 'failed') {
                var err = report.error || {};
                var e = new Error(err.detail || err.kind || 'Anki did not answer');
                e.kind = err.kind;
                throw e;
            }
            await new Promise(function(resolve) { setTimeout(resolve, 250); });
        }
    };

    // The student's own Save on an entry an assistant made (Wave 3): Save &
    // Next or Save as Draft on the entry form, never an autosave.
    // Returns {entry_id, is_draft, assistant_review}.
    api.finishAssistantReview = async function(entryId) {
        return api._callBridge('finishAssistantReview', entryId);
    };

    // How many entries an assistant made that the student has not yet gone
    // through (#1117 Wave 3), on one exam or (examContextId null) on every
    // exam: {count, first: {entry_id, review_session_id} | null}, the first
    // in the order the assistant made them.
    api.getAssistantReviewCount = async function(examContextId) {
        return api._callBridge('getAssistantReviewCount',
            JSON.stringify({ exam_context_id: examContextId ?? null }));
    };

    // The bridge SIGNAL userDatabaseLoaded: a profile was attached (a switch,
    // or a replace of the open profile), so whatever a page drew from the
    // old one is stale (#984 Wave 6: the review list re-reads on it).
    api.onUserDatabaseLoaded = async function(callback) {
        await api.ready();
        var signal = api._bridge && api._bridge.userDatabaseLoaded;
        if (!signal || typeof signal.connect !== 'function') {
            return function() {};
        }
        var handler = function(userId) { callback(userId); };
        signal.connect(handler);
        return function() { signal.disconnect(handler); };
    };

    api.onAssistantEvent = async function(callback) {
        await api.ready();
        var signal = api._bridge && api._bridge.assistantEvent;
        if (!signal || typeof signal.connect !== 'function') {
            return function() {};
        }
        var handler = function(message) {
            var payload = null;
            try { payload = JSON.parse(message); } catch (e) { payload = null; }
            if (payload) { callback(payload); }
        };
        signal.connect(handler);
        return function() { signal.disconnect(handler); };
    };

})(window._wimiApi);
