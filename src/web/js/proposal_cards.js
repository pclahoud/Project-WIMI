/**
 * Change cards (#984 Wave 1) -- one card per change an assistant made or
 * asks to make.
 *
 * Shared by the Assistant changes page (assistant_proposals.html; the file
 * keeps its #984 name) and by feature pages that mount a waiting change
 * inline (the Calendar). Exposes
 * window.ProposalCards = { renderBatch, renderCard, collectEdits, refreshState }.
 *
 * #1117 Wave 5: the page is a history. A card that is no longer pending
 * says what happened to it and when (historyLine), carries no Accept or
 * Reject, and an applied one has its own Undo while the change is still as
 * the assistant left it (`can_undo`, #174); otherwise it says why not.
 * Heading levels come from the host (`handlers.batchLevel`, default 2; a
 * card is one level below), so a page that heads its sections can nest.
 *
 * Three rules, each one decision on #984 or an earlier issue:
 *
 * 1. **Nothing is accepted that the student cannot see** (#60). Every field
 *    the proposal sets is drawn on the card, Accept and Reject are separate
 *    buttons, and Accept sends the fields as they are on the card -- the
 *    editable ones as the student left them.
 * 2. **The assistant's words never reach innerHTML.** Its reason, and any
 *    field of kind "rich", go through the rich-text sanitiser loaded before
 *    this file (rich_html.js); everything else is textContent or an input's
 *    value. The page builds nodes, never markup strings.
 * 3. **A reject note is optional and goes back to the assistant** through
 *    get_proposal_status.
 * 4. **A proposal reviewed on another page is not accepted here** (#984
 *    decision 10). A card whose proposal carries `review_in` ({label, href},
 *    the Calendar's) shows a link there in place of Accept, and its fields
 *    are not editable here; a page that IS that surface passes
 *    `handlers.reviewHere` and gets the ordinary card.
 * 5. **A change made in Anki shows its job** (#1203 Wave 6). Accept and
 *    Undo start a job on WIMI's Anki worker, so the card says when one is
 *    under way and offers neither press again until it answers; what the
 *    job said (Anki not open, changed in Anki since) stays on the card,
 *    which is otherwise left as it was. A change WIMI cannot undo carries
 *    the owner's Q1 sentence above Accept and no Undo. *Show in Anki*
 *    (`handlers.onShowInAnki`) opens Anki's browser at what it touched.
 */
(function (global) {
    'use strict';

    function localTime(utc) {
        if (!utc) return '';
        // Stored by SQLite as a UTC instant, 'YYYY-MM-DD HH:MM:SS'.
        const when = new Date(String(utc).replace(' ', 'T') + 'Z');
        return isNaN(when.getTime()) ? String(utc) : when.toLocaleString();
    }

    function onWhen(utc) {
        const when = localTime(utc);
        return when ? ' on ' + when : '';
    }

    // What happened to a change that is no longer waiting, and when.
    function historyLine(proposal) {
        switch (proposal.status) {
        case 'applied':
            return 'Applied' + onWhen(proposal.applied_at || proposal.decided_at) + '.';
        case 'undone':
            return 'Applied, then undone' + onWhen(proposal.undone_at) + '.';
        case 'rejected':
            return 'Rejected' + onWhen(proposal.decided_at) + '.';
        case 'stale':
            return 'Not applied' + onWhen(proposal.decided_at) +
                ': what it was based on had changed since.';
        case 'failed':
            return 'Could not be applied' + onWhen(proposal.decided_at) + '.';
        default:
            return proposal.status;
        }
    }

    function headingLevel(handlers, offset) {
        const base = Number(handlers && handlers.batchLevel) || 2;
        return 'h' + Math.min(6, base + offset);
    }

    function el(tag, attrs, text) {
        const node = document.createElement(tag);
        Object.entries(attrs || {}).forEach(([key, value]) => {
            if (value === undefined || value === null || value === false) return;
            if (key === 'className') node.className = value;
            else if (key === 'dataset') Object.assign(node.dataset, value);
            else node.setAttribute(key, value === true ? '' : String(value));
        });
        if (text !== undefined && text !== null) node.textContent = String(text);
        return node;
    }

    function richNode(html) {
        // The sanitiser builds a fresh tree from an inert parse (#589).
        const holder = el('div', { className: 'proposal-rich' });
        holder.appendChild(global.WimiRichHtml.sanitize(String(html || '')));
        return holder;
    }

    // Field kinds beyond text, number and rich are registered by their own
    // module on window.ProposalCardKinds[kind] = { input, value } (#984
    // Wave 4: proposal_cards_content.js adds "choice"). A kind nobody
    // registered falls back to text, so a card never fails to draw.
    // Two optional members (#831 Wave 4, the block-results table):
    //   block: true    -- drawn as a full-width <section> headed by an <h4>
    //                     between the card's field lists, because a <label
    //                     for> cannot name a table or a group of controls;
    //   collect(input) -- the field's edited value, read by collectEdits in
    //                     place of input.value.
    function extraKind(field) {
        const kinds = global.ProposalCardKinds || {};
        return Object.prototype.hasOwnProperty.call(kinds, field.kind) ? kinds[field.kind] : null;
    }

    function fieldValue(field) {
        const extra = extraKind(field);
        if (extra && extra.value) return extra.value(field);
        if (field.value === null || field.value === undefined || field.value === '') {
            return el('span', { className: 'proposal-field-empty' }, '(none)');
        }
        if (field.kind === 'rich') return richNode(field.value);
        return document.createTextNode(String(field.value));
    }

    function fieldInput(proposal, field) {
        const id = 'proposal-' + proposal.id + '-' + field.key;
        let input;
        const extra = extraKind(field);
        if (extra && extra.input) {
            input = extra.input(field, id);
            input.dataset.fieldKey = field.key;
            input.dataset.fieldKind = field.kind;
            return input;
        }
        if (field.kind === 'rich') {
            input = el('textarea', { id: id, rows: 4 });
        } else {
            input = el('input', { id: id, type: field.kind === 'number' ? 'number' : 'text' });
        }
        input.value = field.value === null || field.value === undefined ? '' : String(field.value);
        input.dataset.fieldKey = field.key;
        input.dataset.fieldKind = field.kind || 'text';
        return input;
    }

    // Keyed on the operation's review_surface, not on describe()'s
    // review_in: a calendar proposal whose plan is gone has no review_in,
    // and must still not be accepted here (#984 review of PR #1002).
    // A removal (#1117 Wave 2: asks_first) is the exception: it asks
    // wherever its card is shown, the dialog that opened for it included,
    // and is accepted with surface 'asked'.
    function reviewedElsewhere(proposal, handlers) {
        return !!(proposal.review_surface && !proposal.asks_first &&
                  !(handlers && handlers.reviewHere));
    }

    /** Whether this card offers Accept on this page. */
    function acceptableHere(proposal, handlers) {
        return proposal.known !== false && !proposal.target_gone &&
            !reviewedElsewhere(proposal, handlers);
    }

    function blockSection(proposal, card, field, editing, handlers) {
        const headingId = 'proposal-' + proposal.id + '-' + field.key + '-heading';
        const section = el('section', { className: 'proposal-block-field',
            'aria-labelledby': headingId, dataset: { blockKey: field.key } });
        section.appendChild(el(headingLevel(handlers, 2),
            { id: headingId, className: 'proposal-block-title' }, field.label));
        if (editing && field.editable) {
            const input = fieldInput(proposal, field);
            input.setAttribute('aria-labelledby', headingId);
            input.addEventListener('input', () => { card.dataset.dirty = '1'; });
            input.addEventListener('change', () => { card.dataset.dirty = '1'; });
            section.appendChild(input);
        } else {
            section.appendChild(fieldValue(field));
        }
        return section;
    }

    function renderFields(proposal, card, handlers) {
        const fields = proposal.fields || [];
        if (!fields.length) return null;
        const editing = proposal.status === 'pending' && acceptableHere(proposal, handlers);
        const holder = el('div', { className: 'proposal-fields-holder' });
        let list = null;
        fields.forEach((field) => {
            const extra = extraKind(field);
            if (extra && extra.block) {
                holder.appendChild(blockSection(proposal, card, field, editing, handlers));
                list = null;
                return;
            }
            if (!list) {
                list = el('dl', { className: 'proposal-fields' });
                holder.appendChild(list);
            }
            const dt = el('dt');
            const dd = el('dd');
            if (editing && field.editable) {
                const input = fieldInput(proposal, field);
                input.addEventListener('input', () => { card.dataset.dirty = '1'; });
                dt.appendChild(el('label', { for: input.id }, field.label));
                dd.appendChild(input);
            } else {
                dt.textContent = field.label;
                dd.appendChild(fieldValue(field));
            }
            list.appendChild(dt);
            list.appendChild(dd);
        });
        return holder;
    }

    function stateLine(proposal) {
        if (proposal.status === 'pending') {
            // Only while the dependency is itself waiting, and named by what
            // it does: cards show no ids, so "proposal 3" would point nowhere
            // (#174). One that can no longer be accepted fails this card
            // with it on the server, so no line here sends the student to it.
            const dep = proposal.depends_on;
            if (dep && dep.status === 'pending') {
                return el('p', { className: 'proposal-state', dataset: { state: 'waits' } },
                    'Accept this after the change it depends on: ' +
                    (dep.sentence || dep.title || 'another proposal in this batch.'));
            }
            return null;
        }
        const line = el('p', { className: 'proposal-state', dataset: { state: proposal.status } },
            historyLine(proposal));
        if (proposal.status === 'rejected' && proposal.reject_note) {
            line.appendChild(document.createTextNode(' Your note: ' + proposal.reject_note));
        }
        if ((proposal.status === 'failed' || proposal.status === 'stale') && proposal.error) {
            line.appendChild(document.createTextNode(' ' + proposal.error));
        }
        return line;
    }

    // ------------------------------------------------------------------
    // A change made in Anki (#1203 Wave 6). The store's card says
    // `remote: 'anki'`, `irreversible` (with `warning`, the owner's Q1
    // sentence), `in_flight` (being made now) and `show_in_anki`; the
    // bridge adds `undoing` while its Undo job runs. Accept and Undo start a
    // job on WIMI's Anki worker, so a card says when one is under way
    // instead of offering the press again, and the job's own sentence
    // (Anki not open, changed in Anki since) stays on the card as it was.
    // ------------------------------------------------------------------

    function isRemote(proposal) {
        return proposal.remote === 'anki';
    }

    /** Everything about an Anki card that changes without its status
     *  changing; a kept card is redrawn when it moves (proposals_review.js). */
    function remoteState(proposal) {
        if (!isRemote(proposal)) return '';
        return [proposal.in_flight ? 'f' : '', proposal.undoing ? 'u' : '',
                proposal.error || ''].join('|');
    }

    /** A job under way: a busy line a screen reader hears once. */
    function progressLine(text, state) {
        const line = el('p', { className: 'proposal-progress', role: 'status',
            dataset: { state: state, testid: 'proposal-progress' } });
        const spinner = el('span', { className: 'proposal-progress-spinner', 'aria-hidden': 'true' });
        line.appendChild(spinner);
        line.appendChild(document.createTextNode(text));
        return line;
    }

    function remoteLines(proposal) {
        const out = [];
        if (!isRemote(proposal)) return out;
        if (proposal.status === 'pending' && proposal.in_flight) {
            out.push(progressLine('WIMI is making this change in Anki now.', 'in-flight'));
        } else if (proposal.status === 'applied' && proposal.undoing) {
            out.push(progressLine('WIMI is undoing this change in Anki now.', 'undoing'));
        } else if ((proposal.status === 'pending' || proposal.status === 'applied') &&
                   proposal.error) {
            // pending: Anki was not open at Accept, so nothing was made.
            // applied: an Undo that could not be made; the change stands.
            out.push(el('p', { className: 'proposal-remote-error',
                dataset: { state: proposal.status === 'pending' ? 'not-sent' : 'undo-refused',
                           testid: 'proposal-remote-error' } }, proposal.error));
        }
        if (proposal.irreversible && proposal.warning &&
                (proposal.status === 'pending' || proposal.status === 'applied')) {
            out.push(el('p', { className: 'proposal-warning',
                dataset: { testid: 'proposal-irreversible' } }, proposal.warning));
        }
        return out;
    }

    function showInAnkiButton(proposal, handlers) {
        if (!isRemote(proposal) || !proposal.show_in_anki ||
                !(handlers && handlers.onShowInAnki)) return null;
        const button = el('button', { type: 'button', className: 'btn btn-secondary',
            dataset: { action: 'show-in-anki' } }, 'Show in Anki');
        button.addEventListener('click', () => handlers.onShowInAnki(proposal, button));
        return button;
    }

    /** The fields the student changed on a card, as {key: value}. */
    function collectEdits(card) {
        const edits = {};
        card.querySelectorAll('[data-field-key]').forEach((input) => {
            const kinds = global.ProposalCardKinds || {};
            const kind = Object.prototype.hasOwnProperty.call(kinds, input.dataset.fieldKind)
                ? kinds[input.dataset.fieldKind] : null;
            if (kind && typeof kind.collect === 'function') {
                edits[input.dataset.fieldKey] = kind.collect(input);
                return;
            }
            let value = input.value;
            if (input.dataset.fieldKind === 'number') {
                value = value === '' ? null : Number(value);
            }
            edits[input.dataset.fieldKey] = value;
        });
        return edits;
    }

    function renderRejectForm(proposal, card, handlers) {
        const form = el('div', { className: 'proposal-reject-form', hidden: true });
        const noteId = 'proposal-' + proposal.id + '-reject-note';
        form.appendChild(el('label', { for: noteId }, 'A note for the assistant (optional)'));
        const note = el('textarea', { id: noteId, rows: 2 });
        note.addEventListener('input', () => { card.dataset.dirty = '1'; });
        form.appendChild(note);
        const row = el('div', { className: 'proposal-actions' });
        const scopes = proposal.reject_scopes || [];
        if (scopes.indexOf('not_related') !== -1) {
            // #1007 Wave 1: a relation card offers the scope. Two equally
            // weighted choices with no default, sharing ONE class so one rule
            // owns their colour, size and weight (#398); the scope is in the
            // label and in visible text, never in a title. "Not in this entry"
            // is not offered: an assistant's proposal has no source entry.
            form.appendChild(el('p', { className: 'proposal-reject-hint' },
                'Reject turns down this proposal only. Never related also stops ' +
                'this pair being proposed again, with this type.'));
            const plain = el('button', { type: 'button', className: 'btn btn-secondary proposal-reject-choice',
                dataset: { action: 'confirm-reject' } }, 'Reject');
            const never = el('button', { type: 'button', className: 'btn btn-secondary proposal-reject-choice',
                dataset: { action: 'reject-never-related' } }, 'Never related');
            plain.addEventListener('click',
                () => handlers.onReject(proposal, note.value, card, null));
            never.addEventListener('click',
                () => handlers.onReject(proposal, note.value, card, 'not_related'));
            row.appendChild(plain);
            row.appendChild(never);
        } else {
            const confirm = el('button', { type: 'button', className: 'btn btn-secondary',
                dataset: { action: 'confirm-reject' } }, 'Reject this proposal');
            confirm.addEventListener('click', () => handlers.onReject(proposal, note.value, card));
            row.appendChild(confirm);
        }
        const cancel = el('button', { type: 'button', className: 'btn btn-secondary',
            dataset: { action: 'cancel-reject' } }, 'Cancel');
        row.appendChild(cancel);
        form.appendChild(row);
        return { form: form, cancel: cancel, note: note };
    }

    function renderCard(proposal, handlers) {
        const card = el('article', {
            className: 'proposal-card',
            // '-heading', not '-title': a field's input is 'proposal-N-<key>',
            // and a plan's title field is key 'title' (#984 Wave 3), so the
            // heading took the input's id and the label pointed at the h3.
            'aria-labelledby': 'proposal-' + proposal.id + '-heading',
            dataset: { proposalId: proposal.id, status: proposal.status,
                       canUndo: proposal.can_undo ? '1' : '0',
                       remoteState: remoteState(proposal),
                       testid: 'proposal-card-' + proposal.id },
        });
        if (isRemote(proposal)) card.dataset.remote = 'anki';
        card.appendChild(el(headingLevel(handlers, 1),
            { id: 'proposal-' + proposal.id + '-heading', className: 'proposal-card-title' },
            proposal.title || proposal.op));
        card.appendChild(el('p', { className: 'proposal-sentence' }, proposal.sentence || ''));
        if (proposal.rationale) {
            const reason = el('div', { className: 'proposal-rationale' });
            reason.appendChild(el('span', { className: 'proposal-rationale-label' },
                "The assistant's reason"));
            reason.appendChild(richNode(proposal.rationale));
            card.appendChild(reason);
        }
        const fields = renderFields(proposal, card, handlers);
        if (fields) card.appendChild(fields);
        const state = stateLine(proposal);
        if (state) card.appendChild(state);
        remoteLines(proposal).forEach((line) => card.appendChild(line));
        const show = showInAnkiButton(proposal, handlers);

        if (isRemote(proposal) && proposal.status !== 'pending') {
            // #1203 Wave 6. Whether Anki still holds what the change left
            // needs Anki, so `can_undo` is null and Undo checks as it goes
            // (#174: it never promises). An irreversible change has its
            // warning above and no Undo; one being undone has its progress.
            const actions = el('div', { className: 'proposal-actions' });
            if (proposal.status === 'applied' && handlers && handlers.onUndoOne &&
                    !proposal.irreversible && !proposal.undoing && proposal.can_undo !== false) {
                const undo = el('button', { type: 'button', className: 'btn btn-secondary',
                    dataset: { action: 'undo-change' } }, 'Undo this change');
                undo.addEventListener('click', () => handlers.onUndoOne(proposal, card));
                actions.appendChild(undo);
            }
            if (show) actions.appendChild(show);
            if (actions.childNodes.length) card.appendChild(actions);
        } else if (proposal.status === 'applied' && handlers && handlers.onUndoOne) {
            // #1117 Wave 5: each change has its own Undo, offered only while
            // it can work (#174); otherwise the card says why not.
            if (proposal.can_undo) {
                const actions = el('div', { className: 'proposal-actions' });
                const undo = el('button', { type: 'button', className: 'btn btn-secondary',
                    dataset: { action: 'undo-change' } }, 'Undo this change');
                undo.addEventListener('click', () => handlers.onUndoOne(proposal, card));
                actions.appendChild(undo);
                card.appendChild(actions);
            } else {
                card.appendChild(el('p', { className: 'proposal-no-undo' },
                    'This was changed again after the assistant made it, or what it ' +
                    'changed is gone, so it cannot be undone here.'));
            }
        }

        if (proposal.status === 'pending' && isRemote(proposal) && proposal.in_flight) {
            // Being made in Anki now: nothing to accept or reject until the
            // job answers, and the card says so above.
            if (show) {
                const actions = el('div', { className: 'proposal-actions' });
                actions.appendChild(show);
                card.appendChild(actions);
            }
        } else if (proposal.status === 'pending') {
            const actions = el('div', { className: 'proposal-actions' });
            if (proposal.known !== false && !proposal.target_gone &&
                    reviewedElsewhere(proposal, handlers) && proposal.review_in) {
                // Decision 10: accepted where it is drawn, never from here.
                card.appendChild(el('p', { className: 'proposal-elsewhere' },
                    'You accept this in the Calendar, where it is drawn on its day.'));
                actions.appendChild(el('a', { className: 'btn btn-primary',
                    href: proposal.review_in.href,
                    dataset: { action: 'review-elsewhere' } }, proposal.review_in.label));
            } else if (acceptableHere(proposal, handlers)) {
                const accept = el('button', { type: 'button', className: 'btn btn-primary',
                    dataset: { action: 'accept' } }, 'Accept');
                accept.addEventListener('click',
                    () => handlers.onAccept(proposal, collectEdits(card), card));
                actions.appendChild(accept);
            }
            const reject = el('button', { type: 'button', className: 'btn btn-secondary',
                dataset: { action: 'reject' } }, 'Reject');
            actions.appendChild(reject);
            if (show) actions.appendChild(show);
            card.appendChild(actions);
            const rejectForm = renderRejectForm(proposal, card, handlers);
            card.appendChild(rejectForm.form);
            reject.addEventListener('click', () => {
                rejectForm.form.hidden = false;
                rejectForm.note.focus();
            });
            rejectForm.cancel.addEventListener('click', () => {
                rejectForm.form.hidden = true;
                reject.focus();
            });
        }
        return card;
    }

    /**
     * Redraw only a kept card's state line. The review page keeps a card
     * whose status has not changed, so an edit in progress survives a
     * redraw; what it depends on may still have moved (accepted, say).
     */
    function refreshState(card, proposal) {
        const old = card.querySelector(':scope > .proposal-state');
        const fresh = stateLine(proposal);
        if (old && fresh) old.replaceWith(fresh);
        else if (old) old.remove();
        else if (fresh) {
            const before = card.querySelector(':scope > .proposal-actions');
            card.insertBefore(fresh, before);
        }
    }

    /**
     * One batch. `part` (#1117 Wave 5) is 'waiting' when this is the batch's
     * pending changes, drawn above the history: a batch with changes in
     * both parts is drawn twice, so the waiting copy's ids carry a suffix.
     */
    function renderBatch(batch, handlers, part) {
        const suffix = part === 'waiting' ? '-waiting' : '';
        const section = el('section', {
            className: 'proposal-batch',
            'aria-labelledby': 'batch-' + batch.id + suffix + '-title',
            dataset: { batchId: batch.id, part: part || 'all',
                       testid: 'proposal-batch-' + batch.id + suffix },
        });
        const header = el('div', { className: 'proposal-batch-header' });
        const heading = el('div');
        heading.appendChild(el(headingLevel(handlers, 0),
            { id: 'batch-' + batch.id + suffix + '-title', className: 'proposal-batch-title' },
            batch.title || ('Batch ' + batch.id)));
        let meta = batch.origin_kind === 'panel' ? 'From the assistant panel' : 'From an MCP client';
        if (batch.origin_client) meta += ' that called itself ' + batch.origin_client;
        meta += ', ' + localTime(batch.created_at);
        if (batch.undone_at) meta += '. Undone ' + localTime(batch.undone_at);
        heading.appendChild(el('p', { className: 'proposal-batch-meta' }, meta + '.'));
        // #1102 Wave 3: a run over a session is one batch; say so, with its
        // questions and failures, and that the batch's Undo is the run's.
        const run = batch.loop_run;
        if (run) {
            let line = 'A run over a session: ' + run.progress;
            if (run.collect_mode === 'with_text') line += ' You let it copy question text.';
            if (batch.can_undo) line += ' Undo this batch undoes everything the run changed.';
            heading.appendChild(el('p', { className: 'proposal-batch-meta proposal-batch-run',
                dataset: { testid: 'proposal-batch-run' } }, line));
        }
        header.appendChild(heading);

        const actions = el('div', { className: 'proposal-batch-actions' });
        const pending = (batch.proposals || []).filter((p) => p.status === 'pending' &&
            !(isRemote(p) && p.in_flight) && acceptableHere(p, handlers));
        if (pending.length > 1) {
            const rest = el('button', { type: 'button', className: 'btn btn-secondary',
                dataset: { action: 'accept-rest' } }, 'Accept the rest of this batch');
            rest.addEventListener('click', () => handlers.onAcceptRest(batch, section));
            actions.appendChild(rest);
        }
        if (batch.can_undo) {
            const undo = el('button', { type: 'button', className: 'btn btn-secondary',
                dataset: { action: 'undo-batch' } }, 'Undo this batch');
            undo.addEventListener('click', () => handlers.onUndo(batch, section));
            actions.appendChild(undo);
        }
        header.appendChild(actions);
        section.appendChild(header);

        const cards = el('div', { className: 'proposal-batch-cards' });
        (batch.proposals || []).forEach((p) => {
            const reuse = handlers.reuseCard && handlers.reuseCard(p);
            cards.appendChild(reuse || renderCard(p, handlers));
        });
        section.appendChild(cards);
        return section;
    }

    global.ProposalCards = { renderBatch: renderBatch, renderCard: renderCard,
                             collectEdits: collectEdits, refreshState: refreshState,
                             remoteState: remoteState };
})(window);
