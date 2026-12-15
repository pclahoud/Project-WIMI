/**
 * This turn's changes, in the assistant panel (#1193 Wave 10, owner's Q12
 * "Both").
 *
 * When a turn that made changes ends, the conversation gets one block
 * listing them: each change's sentence, its status in words (Made, Undone,
 * You chose to keep it, ...), and what it changed, field by field, as a
 * description list read in order: the field's name, then "Before: ..." and
 * "After: ...". Nothing is said by colour alone. A change still as WIMI left
 * it has its own Undo; *Undo all of this turn* undoes every change the turn
 * made that is still applied, all or nothing, and when it refuses the block
 * says which change blocked it and why. When nothing is left to undo the
 * button is not drawn. The Assistant changes page is unchanged and is still
 * the full history.
 *
 * The data comes from the panel's own object: `getTurnChanges(turn)`
 * (`turn` counts the student's messages from 0, -1 for the latest),
 * `undoTurnChange(turn, id)` and `undoWholeTurn(turn)`. The bridge reads the
 * turn's ids off the open conversation; the page never sends a list of its
 * own. Each Undo is a native button and runs only on a press the browser
 * marks as the student's (`event.isTrusted`), the rule the panel's Allow
 * buttons follow. Every word the model or the student wrote is drawn with
 * textContent, never as markup.
 *
 * Talks to the panel page through `AssistantTurnChanges.attach(host)`
 * (`{channel, list, scrollToEnd}`), `showLatest()` at `turn_end`,
 * `placeholder(turn)` for a transcript row on a redraw or a reopen, and
 * `refreshAll()`. The page calls `refreshAll()` on the panel's
 * `turn_changes_changed` event (#1269), which the panel relays from the main
 * bridge's `proposals_changed`: so a card whose Anki change was still being
 * made or undone in Anki redraws when the `wimi-anki` worker finishes.
 */
(function () {
    'use strict';

    let host = null;
    let titleSeq = 0;

    function el(tag, className, text) {
        const node = document.createElement(tag);
        if (className) node.className = className;
        if (text != null) node.textContent = text;
        return node;
    }

    function parse(raw) {
        try { return JSON.parse(raw); } catch (e) { return { success: false, error: 'The panel could not read its answer.' }; }
    }

    function blockFor(turn) {
        return host && host.list
            ? host.list.querySelector('li.assistant-turn-changes[data-turn="' + Number(turn) + '"]')
            : null;
    }

    function fieldList(change) {
        const list = el('dl', 'assistant-turn-change-fields');
        list.dataset.testid = 'assistant-turn-change-fields';
        for (const f of change.fields || []) {
            const name = el('dt', 'assistant-turn-change-field', String(f.label || ''));
            const value = el('dd', 'assistant-turn-change-value');
            if (f.before == null) {
                value.append(el('span', 'assistant-turn-change-after', String(f.after || '')));
            } else {
                const before = el('span', 'assistant-turn-change-before');
                before.dataset.testid = 'assistant-turn-change-before';
                before.append(el('span', 'assistant-turn-change-word', 'Before: '),
                    document.createTextNode(f.before ? String(f.before) : 'nothing'));
                const after = el('span', 'assistant-turn-change-after');
                after.dataset.testid = 'assistant-turn-change-after';
                after.append(el('span', 'assistant-turn-change-word', 'After: '),
                    document.createTextNode(f.after ? String(f.after) : 'nothing'));
                value.append(before, after);
            }
            list.append(name, value);
        }
        return list;
    }

    function changeRow(turn, change, block) {
        const row = el('li', 'assistant-turn-change');
        row.dataset.status = String(change.status || '');
        row.dataset.proposalId = String(change.id);
        row.dataset.testid = 'assistant-turn-change';
        const sentenceId = 'assistant-turn-change-' + change.id;
        const sentence = el('p', 'assistant-turn-change-sentence',
            String(change.sentence || change.title || 'A change'));
        sentence.id = sentenceId;
        const status = el('p', 'assistant-turn-change-status', String(change.status_text || ''));
        status.dataset.testid = 'assistant-turn-change-status';
        row.append(sentence, status);
        if (change.reject_note) {
            row.append(el('p', 'assistant-turn-change-note', 'Your note: ' + String(change.reject_note)));
        }
        if (change.error) {
            // #1269: an Anki change's Undo that did not happen leaves the
            // change applied with Anki's or WIMI's reason.
            const note = el('p', 'assistant-turn-change-note',
                (change.status === 'applied' ? 'The undo did not happen: ' : '') + String(change.error));
            note.dataset.testid = 'assistant-turn-change-error';
            row.append(note);
        }
        if (change.new && (change.fields || []).length) {
            row.append(el('p', 'assistant-turn-change-new', 'This was new, so there was nothing before it.'));
        }
        if ((change.fields || []).length) row.append(fieldList(change));
        if (change.can_undo) {
            const undo = el('button', 'btn btn-secondary btn-sm assistant-turn-change-undo', 'Undo this change');
            undo.type = 'button';
            undo.dataset.testid = 'assistant-turn-change-undo';
            undo.setAttribute('aria-describedby', sentenceId);
            undo.addEventListener('click', (event) => {
                if (!event.isTrusted) return;
                run(block, turn, () => host.channel.undoTurnChange(Number(turn), Number(change.id)));
            });
            row.append(undo);
        }
        return row;
    }

    function fill(block, data, message) {
        const turn = data.turn;
        block.dataset.turn = String(turn);
        block.textContent = '';
        const section = el('section', 'assistant-turn-changes-section');
        const titleId = 'assistant-turn-changes-title-' + (++titleSeq);
        section.setAttribute('aria-labelledby', titleId);
        const head = el('div', 'assistant-turn-changes-head');
        const changes = data.changes || [];
        const title = el('h2', 'assistant-turn-changes-title',
            changes.length === 1 ? 'The change this turn made' : 'The ' + changes.length + ' changes this turn made');
        title.id = titleId;
        head.append(title);
        if ((data.undoable || []).length) {
            const all = el('button', 'btn btn-secondary btn-sm assistant-turn-undo-all', 'Undo all of this turn');
            all.type = 'button';
            all.dataset.testid = 'assistant-turn-undo-all';
            all.addEventListener('click', (event) => {
                if (!event.isTrusted) return;
                run(block, turn, () => host.channel.undoWholeTurn(Number(turn)));
            });
            head.append(all);
        }
        section.append(head);
        const list = el('ul', 'assistant-turn-change-list');
        changes.forEach((change) => list.append(changeRow(turn, change, block)));
        section.append(list);
        const said = el('p', 'assistant-turn-changes-message', message || '');
        said.dataset.testid = 'assistant-turn-changes-message';
        said.setAttribute('role', 'status');
        said.setAttribute('aria-live', 'polite');
        said.tabIndex = -1;
        if (!message) said.hidden = true;
        section.append(said);
        block.append(section);
    }

    function makeBlock(turn) {
        const li = el('li', 'assistant-item assistant-turn-changes');
        li.dataset.turn = String(turn);
        li.dataset.testid = 'assistant-turn-changes';
        return li;
    }

    async function load(block, turn) {
        const reply = parse(await host.channel.getTurnChanges(Number(turn)));
        if (!reply.success) {
            block.textContent = '';
            block.append(el('p', 'assistant-turn-changes-message', reply.error || 'WIMI could not read this turn\'s changes.'));
            return null;
        }
        const data = reply.data || {};
        if (!(data.changes || []).length) {
            block.remove();
            return null;
        }
        fill(block, data, '');
        return data;
    }

    async function run(block, turn, call) {
        for (const button of block.querySelectorAll('button')) button.disabled = true;
        let reply;
        try {
            reply = parse(await call());
        } catch (err) {
            reply = { success: false, error: 'WIMI could not undo that just now.' };
        }
        if (!reply.success) {
            for (const button of block.querySelectorAll('button')) button.disabled = false;
            const said = block.querySelector('.assistant-turn-changes-message');
            if (said) {
                said.hidden = false;
                said.textContent = reply.error || 'WIMI could not undo that just now.';
                said.focus({ preventScroll: true });
            }
            return;
        }
        const data = reply.data || {};
        fill(block, data, data.message || '');
        // The pressed button is gone; keep the keyboard in this block.
        const said = block.querySelector('.assistant-turn-changes-message');
        if (said) said.focus({ preventScroll: true });
        // An undo may also have undone a later turn's change that depended
        // on one of these: draw the other turns again.
        refreshAll(block);
    }

    /** At `turn_end`: the latest turn's block, at the end of the
     *  conversation. A Continue carries the same turn on, so its earlier
     *  block is replaced rather than repeated. */
    async function showLatest() {
        if (!host) return;
        const reply = parse(await host.channel.getTurnChanges(-1));
        const data = reply.success ? (reply.data || {}) : null;
        if (!data || !(data.changes || []).length) return;
        const old = blockFor(data.turn);
        if (old) old.remove();
        const block = makeBlock(data.turn);
        host.list.appendChild(block);
        fill(block, data, '');
        if (host.scrollToEnd) host.scrollToEnd();
        refreshAll(block);
    }

    /** A transcript row (`role: 'changes'`) on a redraw or a reopen. */
    function placeholder(turn) {
        if (!host) return;
        const block = makeBlock(turn);
        host.list.appendChild(block);
        load(block, turn);
    }

    /** Draw every block again (but `except`), from the store's state now. */
    function refreshAll(except) {
        if (!host || !host.list) return;
        for (const block of host.list.querySelectorAll('li.assistant-turn-changes')) {
            if (block === except) continue;
            load(block, Number(block.dataset.turn));
        }
    }

    window.AssistantTurnChanges = {
        attach: function (value) { host = value; },
        showLatest: showLatest,
        placeholder: placeholder,
        refreshAll: refreshAll,
    };
})();
