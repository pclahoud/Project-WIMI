/**
 * WIMI API — Review Session Operations
 */
(function(api) {
    'use strict';

    api.createReviewSession = async function(sessionData) {
        return api._callBridge('createReviewSession', JSON.stringify(sessionData));
    };

    /**
     * Review sessions for an exam, most recently active first.
     *
     * options.limit (#980) caps the list. Without it the two-argument slot is
     * called and every session comes back, which is what session setup needs:
     * its lookup, sort and filter run over the whole list. The slot has two
     * arities, resolved by argument count, so the limit is only sent when
     * one is asked for.
     */
    api.getReviewSessions = async function(examContextId, includeComplete, options) {
        if (includeComplete === undefined) includeComplete = true;
        const limit = options && options.limit;
        if (Number.isInteger(limit) && limit > 0) {
            return api._callBridge('getReviewSessions', examContextId, includeComplete, limit);
        }
        return api._callBridge('getReviewSessions', examContextId, includeComplete);
    };

    api.getReviewSession = async function(sessionId) {
        return api._callBridge('getReviewSession', sessionId);
    };

    api.updateReviewSession = async function(sessionId, updates) {
        return api._callBridge('updateReviewSession', sessionId, JSON.stringify(updates));
    };

    /** Finish session (#831 Wave 2): completes a new session; refused while
     *  a draft remains (#714) and on an older, typed session. */
    api.finishReviewSession = async function(sessionId) {
        return api._callBridge('finishReviewSession', sessionId);
    };

    api.pauseSessionTimer = async function(sessionId) {
        return api._callBridge('pauseSessionTimer', sessionId);
    };

    api.unpauseSessionTimer = async function(sessionId) {
        return api._callBridge('unpauseSessionTimer', sessionId);
    };

    api.deleteReviewSession = async function(sessionId) {
        return api._callBridge('deleteReviewSession', sessionId);
    };

})(window._wimiApi);
