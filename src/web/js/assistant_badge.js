/**
 * The dashboard's link to the assistant's proposals (#984 Wave 1), and,
 * since #1117 Wave 3, its link to the entries an assistant made that the
 * student has not yet gone through ("12 entries from the assistant to
 * review", into the entry browser's filter). Hidden while there are none.
 *
 * Hidden until the profile has any batch (so a student who never connects
 * an assistant never sees it), then shown with the number waiting. Kept up
 * to date by the bridge signal assistantEvent, which fires when an
 * assistant files a proposal on another connection.
 */
(function () {
    'use strict';

    function paint(info) {
        const link = document.getElementById('proposalsLink');
        const badge = document.getElementById('proposalsBadge');
        if (!link || !badge || !info) return;
        const pending = Number(info.pending) || 0;
        link.hidden = !(info.batches > 0 || pending > 0);
        badge.hidden = pending === 0;
        badge.textContent = pending ? String(pending) : '';
        link.setAttribute('aria-label', pending
            ? 'Assistant changes, ' + pending + ' waiting'
            : 'Assistant changes');
    }

    function paintReview(info) {
        const link = document.getElementById('reviewLink');
        const text = document.getElementById('reviewLinkText');
        if (!link || !text || !info) return;
        const count = Number(info.count) || 0;
        link.hidden = count === 0;
        text.textContent = count === 1
            ? '1 entry from the assistant to review'
            : count + ' entries from the assistant to review';
    }

    async function refresh() {
        try {
            paint(await api.getPendingProposalCount());
        } catch (err) {
            // A failed read paints nothing; the link stays as it was.
        }
        try {
            paintReview(await api.getAssistantReviewCount(null));
        } catch (err) {
            // The same: a failed read leaves the link as it was.
        }
    }

    async function init() {
        try {
            await api.ready();
        } catch (err) {
            return;
        }
        await refresh();
        api.onAssistantEvent((event) => {
            if (event && (event.kind === 'proposals_changed' || event.kind === 'applied')) refresh();
        });
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', init);
    } else {
        init();
    }
})();
