/**
 * The assistant's calendar proposals, drawn in the Calendar (#984 Wave 3).
 *
 * Owner's decision 10 on #984: anything an assistant creates or changes in
 * the calendar is accepted in WIMI's Calendar.
 *
 * #1117: an assistant's calendar change is now made at once, so the only
 * proposals left here are PENDING ones (getCalendarRange reads
 * pending_proposal_cards): a removal, which asks first, and a change the
 * command-line server (stdio, no window) filed. getCalendarRange carries
 * `proposals`, each a review card (proposal_cards.js's shape) with
 * `ghosts`: one {date, role, series} per day in view it touches. A weekly
 * series is drawn on every occurrence in view and its card writes the rule
 * out. Roles: `new` (a plan it would add), `change` (a plan it would
 * change, on its day), `from` / `to` (a plan it would move: drawn on both
 * days), `removed` (a plan it would take away).
 *
 * Exposes window.CalendarProposals = { roleText, ghostChip, renderDayCards }.
 *
 * A redraw KEEPS a card that is still pending (#60's update() rule, as the
 * review list does): the Calendar redraws whenever an assistant files
 * anything, and rebuilding the card would wipe a field the student is part
 * way through editing.
 * The chip and the cards are DOM nodes; the assistant's words reach the page
 * only through textContent and, for its reason, rich_html.js inside
 * ProposalCards (#589). Accepting here passes surface 'calendar', the one
 * place the bridge accepts a calendar proposal.
 */
(function (global) {
    'use strict';

    var ROLE_TAG = {
        new: 'Proposed',
        change: 'Proposed change',
        from: 'Proposed move from here',
        to: 'Proposed move to here',
        removed: 'Asks to remove',
    };

    var ROLE_LINE = {
        new: 'An assistant proposes planning this session on this day.',
        change: 'An assistant proposes changing this plan.',
        from: 'An assistant proposes moving this plan away from this day.',
        to: 'An assistant proposes moving a plan to this day.',
        removed: 'An assistant asks to remove this plan from this day. Nothing is removed until you accept.',
    };

    function text(tag, content, className) {
        var n = document.createElement(tag);
        if (className) n.className = className;
        if (content !== undefined && content !== null) n.textContent = content;
        return n;
    }

    function roleText(role) {
        return ROLE_TAG[role] || 'Proposed';
    }

    /** A ghost chip for one day of one proposal. `label` is the exam name. */
    function ghostChip(entry, label, onClick) {
        var btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'cal-event cal-ghost';
        btn.setAttribute('data-kind', 'proposal');
        btn.setAttribute('data-role', entry.ghost.role);
        btn.setAttribute('data-proposal-id', String(entry.proposal.id));
        btn.setAttribute('data-date', entry.ghost.date);
        btn.appendChild(text('span', roleText(entry.ghost.role), 'cal-event-tag'));
        if (entry.ghost.series) btn.appendChild(text('span', 'weekly', 'cal-event-tag cal-event-series'));
        var plan = entry.proposal.plan || {};
        btn.appendChild(text('span', label + (plan.title ? ': ' + plan.title : ''), 'cal-event-label'));
        if (plan.planned_start_time) btn.appendChild(text('span', plan.planned_start_time, 'cal-event-time'));
        btn.addEventListener('click', function (evt) {
            evt.stopPropagation();
            onClick(entry.ghost.date);
        });
        return btn;
    }

    /**
     * The day panel's proposal cards: one per proposal touching the day,
     * each the shared card with Accept and Reject, under a line saying what
     * the chip on this day means. `handlers.onAccept(proposal, edits)` and
     * `handlers.onReject(proposal, note)` do the work.
     */
    var kept = new Map();   // proposal id -> card node, as last drawn

    function renderDayCards(list, entries, handlers) {
        var seen = new Set();
        var drawn = new Map();
        entries.forEach(function (entry) {
            if (seen.has(entry.proposal.id)) return;
            seen.add(entry.proposal.id);
            var li = document.createElement('li');
            li.className = 'cal-day-item cal-day-proposal';
            li.setAttribute('data-proposal-id', String(entry.proposal.id));
            li.appendChild(text('p', ROLE_LINE[entry.ghost.role] || ROLE_LINE.new, 'cal-day-proposal-role'));
            if (entry.proposal.rule_text) {
                li.appendChild(text('p', 'Repeats: ' + entry.proposal.rule_text, 'cal-day-proposal-rule'));
            }
            var old = kept.get(entry.proposal.id);
            if (old && old.dataset.status === entry.proposal.status) {
                li.appendChild(old);
                drawn.set(entry.proposal.id, old);
                list.appendChild(li);
                return;
            }
            var card = global.ProposalCards.renderCard(entry.proposal, {
                reviewHere: true,
                onAccept: function (proposal, edits, cardNode) {
                    var changed = cardNode.dataset.dirty === '1';
                    var payload = {};
                    if (changed) payload[proposal.id] = edits;
                    return handlers.onAccept(proposal, payload);
                },
                onReject: function (proposal, note) {
                    return handlers.onReject(proposal, note);
                },
            });
            li.appendChild(card);
            drawn.set(entry.proposal.id, card);
            list.appendChild(li);
        });
        kept = drawn;
    }

    global.CalendarProposals = { roleText: roleText, ghostChip: ghostChip,
                                 renderDayCards: renderDayCards };
})(window);
