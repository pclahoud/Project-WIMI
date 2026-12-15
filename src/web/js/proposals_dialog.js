/**
 * The assistant's changes in a dialog over whatever page is open (#1077
 * change 3; a history since #1117 Wave 5, the same list as the page). Owner, 2026-11-21: "Assistant changes opens a dialog over
 * whatever page is open, with the same cards, Accept, Reject and Undo. The
 * page stays for history."
 *
 * Opened by the student's own press on the panel's Assistant changes, and
 * since #1117 Wave 2 by WIMI itself when an assistant asks to remove
 * something (a removal asks first, decision 6): the bridge emits
 * `{kind: 'review_dialog'}` (with `proposal_ids` for a removal) on the main
 * bridge's assistantEvent and ai_screen.js, which every main page loads,
 * loads this file (and the cards' scripts and stylesheets) on demand and
 * calls `ProposalsDialog.open({proposalIds})`. With ids it shows just those
 * cards, each with Accept and Reject, and the tool waits for the answer. No
 * screen command can open it.
 *
 * Not every change that asks first removes something (#1240): since #1203
 * an Anki change asks first when it touches more than 50 cards, changes deck
 * options other decks share, carries card text WIMI could not check, or
 * cannot be undone. Each such card carries `ask` ({kind, title, intro}, from
 * proposal_ops.ASK_HEADINGS), and the heading is read off the cards drawn.
 *
 * The list is proposals_review.js, the same logic as the Assistant
 * changes page; the cards are proposal_cards.js, which builds nodes and
 * sends the assistant's words through rich_html.js. A calendar proposal
 * still shows "Review in Calendar" in place of Accept (#984 decision 10).
 *
 * Modal semantics are #319's pattern: role, aria-modal and the accessible
 * name on the SURFACE, written here before the dialog is in the document,
 * and the title an h2; modal_dialog.js moves focus in, traps Tab, hides the
 * page behind from assistive tech and returns focus on close. Escape, the
 * Close button and a click on the scrim close it.
 */
(function (global) {
    'use strict';

    let backdrop = null;
    let review = null;
    let unsubscribe = null;
    let previousFocus = null;
    let only = null;        // a Set of proposal ids, or null for the whole list
    let parts = null;
    let asks = [];          // the `ask` of each card drawn while asking (#1240)

    // Before the cards arrive, or when they ask for different reasons.
    const ASKING = {
        title: 'The assistant asks before making a change',
        intro: 'Nothing changes unless you accept it. The assistant waits for your answer.',
    };
    const ASKING_SEVERAL = {
        title: 'The assistant asks before making these changes',
        intro: ASKING.intro,
    };

    function el(tag, className, text) {
        const node = document.createElement(tag);
        if (className) node.className = className;
        if (text !== undefined) node.textContent = text;
        return node;
    }

    function pagePrefix() {
        return window.location.pathname.indexOf('/wizards/') !== -1 ? '../' : '';
    }

    function build() {
        const scrim = document.createElement('div');
        scrim.className = 'proposals-dialog-backdrop';
        scrim.dataset.testid = 'proposals-dialog';
        const surface = el('div', 'proposals-dialog');
        surface.setAttribute('data-modal-surface', '');
        surface.setAttribute('role', 'dialog');
        surface.setAttribute('aria-modal', 'true');
        surface.setAttribute('aria-labelledby', 'proposals-dialog-title');

        const header = el('div', 'proposals-dialog-header');
        const title = el('h2', 'proposals-dialog-title', 'Assistant changes');
        title.id = 'proposals-dialog-title';
        const close = el('button', 'btn btn-secondary btn-sm', 'Close');
        close.type = 'button';
        close.dataset.testid = 'proposals-dialog-close';
        close.addEventListener('click', closeDialog);
        header.append(title, close);

        const intro = el('p', 'proposals-dialog-intro');
        const introText = el('span', 'proposals-dialog-intro-text');
        introText.dataset.testid = 'proposals-dialog-intro-text';
        intro.append(introText, document.createTextNode(' '));
        const all = el('a', 'proposals-dialog-all', 'Open the Assistant changes page');
        all.href = pagePrefix() + 'assistant_proposals.html';
        all.dataset.testid = 'proposals-dialog-all';
        intro.appendChild(all);

        const status = el('p', 'proposals-status');
        status.setAttribute('role', 'status');
        status.setAttribute('aria-live', 'polite');
        const empty = el('p', 'proposals-dialog-empty', 'The assistant has not changed anything yet.');
        empty.hidden = true;
        const list = el('div', 'proposals-list proposals-dialog-list');
        list.dataset.testid = 'proposals-dialog-list';

        const body = el('div', 'proposals-dialog-body');
        body.append(status, empty, list);
        surface.append(header, intro, body);
        scrim.appendChild(surface);

        scrim.addEventListener('mousedown', (e) => {
            if (e.target === scrim) closeDialog();
        });
        surface.addEventListener('keydown', (e) => {
            if (e.key === 'Escape') {
                e.stopPropagation();
                closeDialog();
            }
        });
        return { scrim, surface, list, empty, status, close, introText, title };
    }

    // What the dialog says it asks about: the one reason every card drawn
    // shares, else a neutral heading (#1240).
    function askHeading() {
        if (!asks.length) return ASKING;
        const kinds = new Set(asks.map((a) => a.kind));
        if (kinds.size > 1) return ASKING_SEVERAL;
        const ask = asks[0];
        return (ask.title && ask.intro) ? ask : ASKING;
    }

    function noteAsks(batches) {
        asks = [];
        (batches || []).forEach((batch) => (batch.proposals || []).forEach((p) => {
            if (p && p.ask && typeof p.ask === 'object') asks.push(p.ask);
        }));
        describeMode();
    }

    // The two things the dialog can be: the student's own look at the list,
    // or WIMI asking first about a change (#1117 Wave 2), which since #1203
    // need not be a removal (#1240).
    function describeMode() {
        if (!parts) return;
        if (only) {
            const heading = askHeading();
            parts.title.textContent = heading.title;
            parts.introText.textContent = heading.intro;
        } else {
            parts.title.textContent = 'Assistant changes';
            parts.introText.textContent = 'What the assistant changed, newest first,'
                + ' with an Undo on each change. A removal waits at the top for your'
                + ' answer, and so does a change from a server with no WIMI window.';
        }
    }

    function idSet(ids) {
        if (!Array.isArray(ids) || !ids.length) return null;
        return new Set(ids.map(Number));
    }

    async function open(options) {
        const ids = idSet(options && options.proposalIds);
        if (backdrop) {
            // Already open: a removal adds its card to those asked about; the
            // student's own Assistant changes shows the whole list again.
            if (ids && only) ids.forEach((id) => only.add(id));
            else only = ids;
            describeMode();
            await review.reload();
            return true;
        }
        previousFocus = document.activeElement;
        only = ids;
        parts = build();
        backdrop = parts.scrim;
        describeMode();
        review = global.ProposalsReview.create({
            list: parts.list, empty: parts.empty, status: parts.status,
            // Under the dialog's h2 title (#1117 Wave 5).
            headingLevel: 3, idSuffix: 'dialog',
            only: function () { return only; },
            onDrawn: function (batches) { if (only) noteAsks(batches); },
        });
        document.body.appendChild(backdrop);
        parts.close.focus();
        await review.reload();
        if (global.api && typeof global.api.onAssistantEvent === 'function') {
            try {
                const stop = await global.api.onAssistantEvent((event) => {
                    if (event && event.kind === 'proposals_changed' && review) review.reload();
                });
                if (backdrop) unsubscribe = stop; else stop();
            } catch (err) {
                // The dialog still works; it just will not redraw on its own.
            }
        }
        return true;
    }

    function closeDialog() {
        if (!backdrop) return;
        if (typeof unsubscribe === 'function') {
            try { unsubscribe(); } catch (err) { /* already gone */ }
        }
        unsubscribe = null;
        backdrop.remove();
        backdrop = null;
        review = null;
        parts = null;
        only = null;
        asks = [];
        if (previousFocus && previousFocus.isConnected && typeof previousFocus.focus === 'function') {
            try { previousFocus.focus(); } catch (err) { /* focus is a courtesy */ }
        }
        previousFocus = null;
    }

    global.ProposalsDialog = {
        open: open,
        close: closeDialog,
        isOpen: function () { return !!backdrop; },
        // The changes it is asking about, or null for the whole list.
        asking: function () { return only ? Array.from(only) : null; },
    };
})(window);
