/**
 * The Assistant changes page (#984 Wave 1; a history since #1117 Wave 5).
 *
 * The list's logic lives in proposals_review.js since #1077, shared with
 * the dialog the assistant panel opens over any page; this file is the
 * page's own setup.
 *
 * Draws every batch with its cards (proposal_cards.js), and redraws when the
 * bridge's assistantEvent says an assistant filed something new. A redraw
 * keeps any card whose status has not changed, so a field the student is
 * part way through editing, or a reject note half written, is never wiped by
 * a proposal arriving elsewhere on the page (#60's update() rule).
 *
 * Gated (docs/guides/PAGE_GATE.md): markProposalsReady() is the one place
 * that removes `inert`, called from a `finally` so every exit releases it.
 */
(function () {
    'use strict';

    function $(id) { return document.getElementById(id); }

    let review = null;

    function markProposalsReady() {
        const page = document.querySelector('.proposals-page');
        if (page) page.removeAttribute('inert');
        try {
            if (typeof PageGate !== 'undefined') PageGate.release('Assistant changes ready.');
        } catch (err) {
            // The voice is for assistive tech; it must never keep the page gated.
        }
    }

    async function init() {
        try {
            await api.ready();
            review = ProposalsReview.create({
                list: $('proposals-list'), empty: $('proposals-empty'),
                status: $('proposals-status'),
                headingLevel: 2,
            });
            await review.reload();
            api.onAssistantEvent(() => { review.reload(); });
            // A profile switch or a replace swaps the store under this page.
            api.onUserDatabaseLoaded(() => { review.clear(); review.reload(); });
        } finally {
            markProposalsReady();
        }
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', init);
    } else {
        init();
    }
})();
