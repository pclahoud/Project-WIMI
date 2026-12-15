/**
 * The "Entered by the AI assistant" bubble (#1117, owner's decisions 2 and 3).
 *
 * An assistant's change applies at once (Wave 2), and WIMI records what it
 * touched as marks (`assistant_marks`, m057). A page reads the marks with
 * `api.getAssistantMarks(kind, ids)` and draws one of these over each marked
 * field or object. The bubble stays until the student edits what it marks;
 * the PAGE says when that happens, by calling `api.clearAssistantMarks` and
 * `AssistantMark.unmount` from its own edit handler (decision 3: a mark is
 * never cleared by looking).
 *
 * One component for every page (Wave 4 reuses it). Usage:
 *
 *     const handle = AssistantMark.mount(anchor, mark, {
 *         key: 'entry:12:reflection',  // one bubble per key on the page
 *         where: 'after',              // 'after' (default) | 'append' | 'prepend' | 'before'
 *         fieldLabel: 'the reflection',// names the Undo button for a reader
 *         confirm: { text, label },    // optional: Undo asks once, in place
 *         beforeUndo: () => null,      // optional: a sentence refuses the Undo
 *         onUndone: (result, mark) => {}, // after a successful Undo
 *         onRefused: (message, mark) => {} // after a refusal (also shown in the bubble)
 *     });
 *     handle.element; handle.remove();
 *
 *     AssistantMark.unmount(key[, root]);     // the student edited it
 *     AssistantMark.unmountAll([root[, keyPrefix]]); // the page shows something else
 *     AssistantMark.latestByField(marks);     // {field: newest mark}
 *     AssistantMark.TEXT                      // "Entered by the AI assistant"
 *
 * Wave 4's helpers, shared by the other pages:
 *
 *     await AssistantMark.fetchMarks(kind, ids)  // [] on no ids or a failed read
 *     AssistantMark.byTarget(marks)              // Map(id -> [marks])
 *     AssistantMark.newest(marks)                // the newest mark, or null
 *     await AssistantMark.edited(kind, id, field)// clear field's marks + whole-object ones
 *     AssistantMark.onApplied(kinds, (event, marks) => {}) // assistantEvent 'applied'
 *     AssistantMark.confirmFor(mark)             // {text, label} when Undo removes something
 *
 * `mark` is one row of `getAssistantMarks`: `{id, proposal_id, batch_id, op,
 * target_kind, target_id, field, created_at, can_undo, note?}`; `note` (an
 * image copied off the question bank page, #1153 Wave 5) is drawn after the
 * usual words. Undo is offered
 * only when `can_undo` is true (#174: no control that cannot work), and it
 * calls `api.undoAssistantProposal(proposal_id)`. A refusal is the store's
 * own sentence, written into the bubble's status line.
 *
 * Built from nodes only: nothing is ever interpolated into innerHTML (#548).
 * The label is visible text, not a title (#398). No capitals by CSS (#733).
 * Its stylesheet is `assistant_mark.css`; a page that loads this script must
 * link that too.
 */
(function () {
    'use strict';

    const TEXT = 'Entered by the AI assistant';
    const UNDO = 'Undo';

    function el(tag, className, text) {
        const node = document.createElement(tag);
        if (className) node.className = className;
        if (text !== undefined && text !== null) node.textContent = String(text);
        return node;
    }

    function cssKey(key) {
        return (window.CSS && typeof window.CSS.escape === 'function')
            ? window.CSS.escape(String(key)) : String(key).replace(/["\\]/g, '\\$&');
    }

    function find(key, root) {
        return (root || document).querySelector(
            '.assistant-mark[data-mark-key="' + cssKey(key) + '"]');
    }

    function unmount(key, root) {
        const node = find(key, root);
        if (node) node.remove();
        return !!node;
    }

    /**
     * Remove every bubble under `root`, or (`prefix` given) only those whose
     * key starts with it, so two surfaces sharing a container (the entry
     * form's fields and its image captions) do not wipe each other's.
     */
    function unmountAll(root, prefix) {
        let nodes = Array.prototype.slice.call(
            (root || document).querySelectorAll('.assistant-mark'));
        if (prefix) {
            nodes = nodes.filter(function (n) {
                return String(n.dataset.markKey || '').indexOf(prefix) === 0;
            });
        }
        nodes.forEach(function (n) { n.remove(); });
        return nodes.length;
    }

    // ------------------------------------------------------------------
    // Shared helpers for the pages (#1117 Wave 4)
    // ------------------------------------------------------------------

    /**
     * The active marks on `ids` of `kind`, or [] when there is nothing to
     * ask about or the read fails: no bubble is better than a wrong one.
     */
    async function fetchMarks(kind, ids) {
        const list = [];
        (ids || []).forEach(function (id) {
            const n = Number(id);
            if (Number.isInteger(n) && list.indexOf(n) < 0) list.push(n);
        });
        if (!list.length || !window.api || typeof window.api.getAssistantMarks !== 'function') {
            return [];
        }
        try {
            const data = await window.api.getAssistantMarks(kind, list);
            return (data && data.marks) || [];
        } catch (err) {
            console.warn('Could not read the assistant\'s marks:', err);
            return [];
        }
    }

    /** Marks grouped by target: Map(target_id -> [mark, ...]). */
    function byTarget(marks) {
        const out = new Map();
        (marks || []).forEach(function (m) {
            const id = Number(m.target_id);
            if (!out.has(id)) out.set(id, []);
            out.get(id).push(m);
        });
        return out;
    }

    /** The newest of some marks (by id, which only grows), or null. */
    function newest(marks) {
        let best = null;
        (marks || []).forEach(function (m) {
            if (!best || Number(m.id) > Number(best.id)) best = m;
        });
        return best;
    }

    /**
     * The student edited `field` of one target (decision 3): its marks are
     * cleared in the store, with the target's whole-object marks, since
     * editing a subject the assistant made is editing what that mark is
     * about. `field` null clears every mark on the target. Never throws;
     * resolves to how many were cleared (0 on a failed write).
     */
    async function edited(kind, id, field) {
        const n = Number(id);
        if (!Number.isInteger(n) || !window.api
                || typeof window.api.clearAssistantMarks !== 'function') return 0;
        try {
            const out = await window.api.clearAssistantMarks(
                kind, n, field === undefined ? null : field, true);
            return (out && out.cleared) || 0;
        } catch (err) {
            console.warn('Could not clear the assistant\'s mark:', err);
            return 0;
        }
    }

    /**
     * Call `callback(event, marks)` whenever an assistant's change applies
     * (`assistantEvent` `applied`) and it marked a target of one of
     * `kinds`; `marks` are only those. Returns a promise of the
     * unsubscribe function.
     */
    function onApplied(kinds, callback) {
        const wanted = new Set(kinds || []);
        if (!window.api || typeof window.api.onAssistantEvent !== 'function') {
            return Promise.resolve(function () {});
        }
        return window.api.onAssistantEvent(function (event) {
            if (!event || event.kind !== 'applied') return;
            const marks = (event.marks || []).filter(function (m) {
                return wanted.has(m.target_kind);
            });
            if (!marks.length) return;
            try {
                callback(event, marks);
            } catch (err) {
                console.warn('Could not show the assistant\'s change:', err);
            }
        });
    }

    /**
     * What Undo does for an operation that MADE something: it removes it,
     * so the bubble asks once first. Null for an operation whose Undo puts
     * back an earlier value.
     */
    const CONFIRM_BY_OP = {
        'subject.create': ['Undo removes this subject, which the assistant made.', 'Remove the subject'],
        'import.subjects': ['Undo takes back the whole import: every subject and axis it added or changed.', 'Take back the import'],
        'subject.restore': ['Undo archives again what the assistant restored.', 'Archive it again'],
        'alias.create': ['Undo removes the other name the assistant added.', 'Remove the name'],
        'relation.create': ['Undo removes this relation, which the assistant made.', 'Remove the relation'],
        'note.create': ['Undo deletes this note, which the assistant wrote.', 'Delete the note'],
        'plans.create_planned_session': ['Undo removes this plan, which the assistant made.', 'Remove the plan'],
        'sessions.create_review_session': ['Undo removes this session, which the assistant made.', 'Remove the session'],
        'exams.create_exam': ['Undo removes this exam, which the assistant made.', 'Remove the exam'],
        'sources.create_question_source': ['Undo removes this question bank, which the assistant added.', 'Remove the bank'],
        'error_types.create_error_type': ['Undo removes this error type, which the assistant made.', 'Remove the error type'],
        'error_types.create_group': ['Undo removes this group, which the assistant made.', 'Remove the group'],
        'weight.batch': ['Undo puts back every weight in that batch, not only this one.', 'Undo them all'],
        // #1159 Wave 4: levels the assistant added to an exam's list.
        'levels.add': ['Undo removes every level the assistant added in that change.', 'Remove the levels'],
        // #1153 Wave 2: an image the assistant added or put on this entry.
        'media.add': ['Undo takes this image off the entry and deletes it, unless another entry uses it.', 'Take the image off'],
        'media.attach': ['Undo takes this image off this entry. It stays on its other entries.', 'Take it off this entry'],
        // #1203 Wave 6: a note the assistant added to Anki. Its Undo
        // deletes it there, and refuses once one of its cards was reviewed.
        'anki.add_notes': ['Undo deletes this note from Anki, which the assistant added.', 'Delete the note']
    };

    function confirmFor(mark) {
        const pair = mark && CONFIRM_BY_OP[mark.op];
        return pair ? { text: pair[0], label: pair[1] } : null;
    }

    /** The newest mark on each field (by id, which only grows). */
    function latestByField(marks) {
        const out = {};
        (marks || []).forEach(function (m) {
            const field = m.field === null || m.field === undefined ? '' : String(m.field);
            if (!out[field] || Number(m.id) > Number(out[field].id)) out[field] = m;
        });
        return out;
    }

    /** How long a bubble waits for an Anki Undo's job before it gives up
     *  saying so (the job itself carries on; its card says how it ended). */
    const ANKI_UNDO_WAIT_MS = 90000;

    /**
     * Poll one change until its Anki Undo has answered (#1203 Wave 6):
     * `{status, error, ...}` from `getAssistantChangeState` once `undoing`
     * is false, or null when the wait ran out or the read failed.
     */
    async function waitForAnkiUndo(proposalId) {
        if (!window.api || typeof window.api.getAssistantChangeState !== 'function') return null;
        const end = Date.now() + ANKI_UNDO_WAIT_MS;
        while (Date.now() < end) {
            let state;
            try {
                state = await window.api.getAssistantChangeState(proposalId);
            } catch (err) {
                return null;
            }
            if (state && !state.undoing) return state;
            await new Promise(function (resolve) { setTimeout(resolve, 250); });
        }
        return null;
    }

    function place(anchor, node, where) {
        switch (where) {
            case 'append': anchor.appendChild(node); break;
            case 'prepend': anchor.insertBefore(node, anchor.firstChild); break;
            case 'before': anchor.insertAdjacentElement('beforebegin', node); break;
            default: anchor.insertAdjacentElement('afterend', node);
        }
    }

    function mount(anchor, mark, options) {
        const opts = options || {};
        if (!anchor || !mark) return null;
        const key = opts.key || ('mark-' + mark.id);
        unmount(key);

        const bubble = el('div', 'assistant-mark');
        bubble.dataset.markKey = key;
        bubble.dataset.testid = 'assistant-mark';
        bubble.dataset.proposalId = String(mark.proposal_id);
        if (mark.field !== null && mark.field !== undefined) {
            // data-mark-field, never data-field: Settings' flat save reads every
            // [data-field] on the page, and a bubble must post nothing (#1117 Wave 4).
            bubble.dataset.markField = String(mark.field);
        }
        const icon = el('span', 'assistant-mark-icon', '\u2726');
        icon.setAttribute('aria-hidden', 'true');
        const text = el('span', 'assistant-mark-text', TEXT);
        text.id = 'assistant-mark-text-' + mark.id + '-' + Math.random().toString(36).slice(2, 8);
        const status = el('span', 'assistant-mark-status');
        status.setAttribute('role', 'status');
        status.dataset.testid = 'assistant-mark-status';
        bubble.append(icon, text);
        if (mark.note) {
            // #1153 Wave 5 (owner, #1153 comment 15782): an image copied off
            // the question bank page says so, after the usual words.
            const note = el('span', 'assistant-mark-note', String(mark.note));
            note.dataset.testid = 'assistant-mark-note';
            bubble.appendChild(note);
        }

        let undo = null;
        let keep = null;
        let armed = false;
        // #1203 Wave 6: a mark on a change made in Anki has `can_undo: null`,
        // because whether Anki still holds what the change left needs Anki.
        // Undo is offered and checks as it goes (#174: it never promises);
        // false (a WIMI change edited since, an irreversible Anki change)
        // still offers none.
        if (mark.can_undo || mark.can_undo === null) {
            undo = el('button', 'assistant-mark-undo', UNDO);
            undo.type = 'button';
            undo.dataset.testid = 'assistant-mark-undo';
            // The visible word starts the name (WCAG 2.5.3, label in name).
            undo.setAttribute('aria-label', opts.fieldLabel
                ? UNDO + ' what the assistant entered in ' + opts.fieldLabel
                : UNDO + ' what the assistant entered');
            bubble.appendChild(undo);
            if (opts.confirm) {
                keep = el('button', 'assistant-mark-undo assistant-mark-keep', 'Keep it');
                keep.type = 'button';
                keep.hidden = true;
                keep.dataset.testid = 'assistant-mark-keep';
                bubble.appendChild(keep);
                keep.addEventListener('click', function () {
                    armed = false;
                    keep.hidden = true;
                    undo.textContent = UNDO;
                    status.textContent = '';
                });
            }
            undo.addEventListener('click', async function () {
                if (undo.disabled) return;
                const refusal = typeof opts.beforeUndo === 'function' ? opts.beforeUndo(mark) : null;
                if (refusal) {
                    status.textContent = String(refusal);
                    if (typeof opts.onRefused === 'function') opts.onRefused(String(refusal), mark);
                    return;
                }
                if (opts.confirm && !armed) {
                    armed = true;
                    status.textContent = String(opts.confirm.text || '');
                    undo.textContent = String(opts.confirm.label || UNDO);
                    if (keep) keep.hidden = false;
                    return;
                }
                undo.disabled = true;
                status.textContent = 'Undoing\u2026';
                let result;
                try {
                    result = await window.api.undoAssistantProposal(mark.proposal_id);
                } catch (err) {
                    const message = (err && err.message) ? err.message : String(err);
                    undo.disabled = false;
                    armed = false;
                    if (keep) keep.hidden = true;
                    undo.textContent = UNDO;
                    status.textContent = message;
                    if (typeof opts.onRefused === 'function') opts.onRefused(message, mark);
                    return;
                }
                const queued = (result && result.queued) || [];
                if (queued.indexOf(Number(mark.proposal_id)) !== -1) {
                    // #1203 Wave 6: an Anki change's Undo is a job on WIMI's
                    // Anki worker. Say so, then wait for its answer here.
                    status.textContent = (result && result.message) ||
                        'WIMI is undoing this change in Anki.';
                    const ended = await waitForAnkiUndo(mark.proposal_id);
                    if (!ended || ended.status !== 'undone') {
                        const message = (ended && ended.error) ||
                            'WIMI could not tell whether Anki undid it. Check the Assistant changes page.';
                        undo.disabled = false;
                        armed = false;
                        if (keep) keep.hidden = true;
                        undo.textContent = UNDO;
                        status.textContent = message;
                        if (typeof opts.onRefused === 'function') opts.onRefused(message, mark);
                        return;
                    }
                    status.textContent = 'Undone in Anki.';
                    if (typeof opts.onUndone === 'function') opts.onUndone(result, mark);
                    return;
                }
                status.textContent = (result && result.message) || 'Undone.';
                if (typeof opts.onUndone === 'function') opts.onUndone(result, mark);
            });
        }
        bubble.appendChild(status);
        place(anchor, bubble, opts.where);
        return {
            element: bubble,
            key: key,
            remove: function () { bubble.remove(); }
        };
    }

    window.AssistantMark = {
        TEXT: TEXT,
        mount: mount,
        unmount: unmount,
        unmountAll: unmountAll,
        latestByField: latestByField,
        find: find,
        fetchMarks: fetchMarks,
        byTarget: byTarget,
        newest: newest,
        edited: edited,
        onApplied: onApplied,
        confirmFor: confirmFor
    };
})();
