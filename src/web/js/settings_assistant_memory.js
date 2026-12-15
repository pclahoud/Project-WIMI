/**
 * What the assistant remembers (#1089, owner 2026-11-21).
 *
 * The assistant saves short notes for itself, per question bank, per exam
 * and in general, in the profile (assistant_memories, m054). This module
 * draws them as a list the student can edit and delete, and is mounted in
 * two places: Settings -> Assistant ("What the assistant remembers", every
 * memory, grouped by scope) and each bank's "What WIMI remembers about this
 * bank" in Settings -> Question Banks (that bank's memories only).
 *
 * Each list also has "Add a memory" (owner, 2026-11-21: "yes" to adding by
 * hand): in Settings -> Assistant for general, a chosen exam or a chosen
 * bank; under a bank, for that bank. The same rules apply as to the
 * assistant's own (500 characters, 20 per scope, no key, password or token).
 *
 * A memory the assistant asked for that the student has not answered yet
 * (#1117, m056) is listed too, marked "Waiting for your answer", with
 * Allow and Don't (answerAssistantMemory); it is not in use until allowed.
 *
 * It saves through its own slots (getAssistantMemories, addAssistantMemory,
 * updateAssistantMemory, answerAssistantMemory, deleteAssistantMemory), never the page's flat
 * save: the rows are not preferences. A memory's text was written by a
 * model, so everything is set with textContent; nothing here touches
 * innerHTML.
 */
(function (global) {
    'use strict';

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

    function savedOn(memory) {
        const stamp = String(memory.updated_at || memory.created_at || '');
        const day = stamp.slice(0, 10);
        return day ? 'Saved ' + day : '';
    }

    // One memory: its text, when it was saved, and Edit / Delete. Delete
    // asks once, in place (no browser dialog).
    function item(memory, opts, status, reload) {
        const li = el('li', { className: 'assistant-memory',
            dataset: { testid: 'assistant-memory', memoryId: memory.id } });
        const text = el('p', { className: 'assistant-memory-text',
            dataset: { testid: 'assistant-memory-text' } }, memory.text);
        const meta = el('p', { className: 'assistant-memory-meta' }, savedOn(memory));
        const actions = el('div', { className: 'assistant-memory-actions' });
        const edit = el('button', { type: 'button', className: 'btn btn-secondary btn-sm',
            dataset: { testid: 'assistant-memory-edit' } }, 'Edit');
        const del = el('button', { type: 'button', className: 'btn btn-secondary btn-sm',
            dataset: { testid: 'assistant-memory-delete' } }, 'Delete');
        actions.append(edit, del);

        const form = el('div', { className: 'assistant-memory-edit', hidden: true });
        const fieldId = (opts.idPrefix || 'assistant-memory') + '-text-' + memory.id;
        form.appendChild(el('label', { for: fieldId }, 'Memory'));
        const area = el('textarea', { id: fieldId, rows: 3, maxlength: opts.maxChars || 500,
            dataset: { testid: 'assistant-memory-field' } });
        area.value = memory.text;
        const save = el('button', { type: 'button', className: 'btn btn-primary btn-sm',
            dataset: { testid: 'assistant-memory-save' } }, 'Save');
        const cancel = el('button', { type: 'button', className: 'btn btn-secondary btn-sm' }, 'Cancel');
        const formActions = el('div', { className: 'assistant-memory-actions' });
        formActions.append(save, cancel);
        form.append(area, formActions);

        const confirmBox = el('div', { className: 'assistant-memory-confirm', hidden: true });
        confirmBox.appendChild(el('span', null, 'Delete this memory? The assistant will not see it again.'));
        const yes = el('button', { type: 'button', className: 'btn btn-danger btn-sm',
            dataset: { testid: 'assistant-memory-delete-confirm' } }, 'Delete for good');
        const no = el('button', { type: 'button', className: 'btn btn-secondary btn-sm' }, 'Keep it');
        confirmBox.append(yes, no);

        edit.addEventListener('click', () => {
            form.hidden = false;
            confirmBox.hidden = true;
            actions.hidden = true;
            area.focus();
        });
        cancel.addEventListener('click', () => {
            area.value = memory.text;
            form.hidden = true;
            actions.hidden = false;
            edit.focus();
        });
        save.addEventListener('click', async () => {
            save.disabled = true;
            try {
                await global.api.updateAssistantMemory(memory.id, area.value);
                status.textContent = 'Memory saved.';
                await reload();
            } catch (err) {
                status.textContent = 'Not saved: ' + err.message;
                save.disabled = false;
            }
        });
        del.addEventListener('click', () => {
            confirmBox.hidden = false;
            actions.hidden = true;
            yes.focus();
        });
        no.addEventListener('click', () => {
            confirmBox.hidden = true;
            actions.hidden = false;
            del.focus();
        });
        yes.addEventListener('click', async () => {
            yes.disabled = true;
            try {
                await global.api.deleteAssistantMemory(memory.id);
                status.textContent = 'Memory deleted.';
                await reload();
            } catch (err) {
                status.textContent = 'Not deleted: ' + err.message;
                yes.disabled = false;
            }
        });
        li.append(text, meta);
        const waiting = waitingBox(memory, status, reload);
        if (waiting) {
            li.dataset.waiting = memory.status === 'pending' ? 'remember'
                : (memory.pending_forget ? 'forget' : 'update');
            meta.textContent = 'Waiting for your answer';
            li.appendChild(waiting);
        }
        li.append(actions, form, confirmBox);
        return li;
    }

    // #1117 (owner decision 7): a memory the assistant asked for that the
    // student has not answered yet, new or an edit, with Allow and Don't.
    // Only a press the browser marks as the student's own counts, as in
    // the panel.
    function waitingBox(memory, status, reload) {
        const isNew = memory.status === 'pending';
        // #1102 (owner: "Queue it too"): forgetting asked for inside a run.
        const isForget = !isNew && !!memory.pending_forget;
        if (!isNew && !isForget
            && (memory.pending_text === null || memory.pending_text === undefined)) return null;
        const box = el('div', { className: 'assistant-memory-confirm',
            dataset: { testid: 'assistant-memory-waiting' } });
        if (isForget) {
            box.appendChild(el('span', null, 'Forget: ' + (memory.text || '')));
            box.appendChild(el('span', null, ' WIMI asked during a run to forget this memory and is '
                + 'waiting for your answer. It stays in use until you allow it.'));
        } else box.appendChild(el('span', null, isNew
            ? 'WIMI asked to remember this and is waiting for your answer. It is not in use yet. Allow it?'
            : 'WIMI asked to change this memory to “' + memory.pending_text
              + '” and is waiting for your answer. Allow the change?'));
        const allow = el('button', { type: 'button', className: 'btn btn-primary btn-sm',
            dataset: { testid: 'assistant-memory-allow' } }, 'Allow');
        const deny = el('button', { type: 'button', className: 'btn btn-secondary btn-sm',
            dataset: { testid: 'assistant-memory-deny' } }, 'Don’t');
        box.append(allow, deny);
        async function answer(event, yes) {
            if (!event.isTrusted) return;
            allow.disabled = deny.disabled = true;
            try {
                await global.api.answerAssistantMemory(memory.id, yes);
                status.textContent = isForget
                    ? (yes ? 'Memory forgotten.' : 'Memory kept.')
                    : yes
                    ? (isNew ? 'Memory saved.' : 'Memory changed.')
                    : (isNew ? 'Memory not saved.' : 'Change not made.');
                await reload();
            } catch (err) {
                status.textContent = 'Not answered: ' + err.message;
                allow.disabled = deny.disabled = false;
            }
        }
        allow.addEventListener('click', (e) => answer(e, true));
        deny.addEventListener('click', (e) => answer(e, false));
        return box;
    }

    function groupsOf(memories) {
        // General, then each exam, then each bank, in the order the bridge
        // sent them (general first, then by name).
        const groups = [];
        const byKey = new Map();
        memories.forEach((m) => {
            let key, title;
            if (m.scope === 'bank') {
                key = 'bank:' + m.question_source_id;
                title = 'For the question bank ' + (m.bank_name || ('#' + m.question_source_id));
            } else if (m.scope === 'exam') {
                key = 'exam:' + m.exam_context_id;
                title = 'For the exam ' + (m.exam_name || ('#' + m.exam_context_id));
            } else {
                key = 'general';
                title = 'In general';
            }
            if (!byKey.has(key)) {
                const g = { key: key, title: title, scope: m.scope, rows: [] };
                byKey.set(key, g);
                groups.push(g);
            }
            byKey.get(key).rows.push(m);
        });
        return groups;
    }

    // "Add a memory". opts.add is { scope: 'any' } (general, an exam or a
    // bank, chosen here) or { scope: 'bank', bank_id } (that bank only).
    function addForm(opts, status, reload) {
        const prefix = opts.idPrefix || 'assistant-memory';
        const box = el('div', { className: 'assistant-memory-add',
            dataset: { testid: prefix + '-add' } });
        const open = el('button', { type: 'button', className: 'btn btn-secondary btn-sm',
            dataset: { testid: prefix + '-add-open' } }, 'Add a memory');
        const form = el('div', { className: 'assistant-memory-edit', hidden: true });
        let scope = null, exam = null, bank = null;
        if (opts.add.scope === 'any') {
            const scopeId = prefix + '-add-scope';
            form.appendChild(el('label', { for: scopeId }, 'Kept for'));
            scope = el('select', { id: scopeId, dataset: { testid: prefix + '-add-scope' } });
            [['general', 'Everything (in general)'], ['exam', 'One exam'],
             ['bank', 'One question bank']].forEach(([v, t]) => scope.appendChild(el('option', { value: v }, t)));
            exam = el('select', { 'aria-label': 'Exam', hidden: true,
                dataset: { testid: prefix + '-add-exam' } });
            bank = el('select', { 'aria-label': 'Question bank', hidden: true,
                dataset: { testid: prefix + '-add-bank' } });
            scope.addEventListener('change', () => {
                exam.hidden = scope.value !== 'exam';
                bank.hidden = scope.value !== 'bank';
            });
            form.append(scope, exam, bank);
        }
        const fieldId = prefix + '-add-text';
        form.appendChild(el('label', { for: fieldId }, 'Memory'));
        const area = el('textarea', { id: fieldId, rows: 3, maxlength: 500,
            dataset: { testid: prefix + '-add-text' } });
        const save = el('button', { type: 'button', className: 'btn btn-primary btn-sm',
            dataset: { testid: prefix + '-add-save' } }, 'Add');
        const cancel = el('button', { type: 'button', className: 'btn btn-secondary btn-sm' }, 'Cancel');
        const actions = el('div', { className: 'assistant-memory-actions' });
        actions.append(save, cancel);
        form.append(area, actions);
        box.append(open, form);

        open.addEventListener('click', () => {
            form.hidden = false;
            open.hidden = true;
            (scope || area).focus();
        });
        cancel.addEventListener('click', () => {
            area.value = '';
            form.hidden = true;
            open.hidden = false;
            open.focus();
        });
        save.addEventListener('click', async () => {
            const memory = { text: area.value };
            if (opts.add.scope === 'bank') {
                memory.scope = 'bank';
                memory.bank_id = Number(opts.add.bank_id);
            } else {
                memory.scope = scope.value;
                if (scope.value === 'exam') memory.exam_id = Number(exam.value);
                if (scope.value === 'bank') memory.bank_id = Number(bank.value);
            }
            save.disabled = true;
            try {
                await global.api.addAssistantMemory(memory);
                status.textContent = 'Memory added.';
                area.value = '';
                form.hidden = true;
                open.hidden = false;
                await reload();
            } catch (err) {
                status.textContent = 'Not added: ' + err.message;
            }
            save.disabled = false;
        });

        // The exam and bank lists, refreshed with the memories.
        function fill(data) {
            if (!exam) return;
            [[exam, (data && data.exams) || []], [bank, (data && data.banks) || []]].forEach(([sel, rows]) => {
                const keep = sel.value;
                sel.replaceChildren();
                rows.forEach((r) => {
                    const o = el('option', { value: r.id });
                    o.text = r.name;
                    sel.appendChild(o);
                });
                if (keep) sel.value = keep;
            });
            const none = !((data && data.exams) || []).length;
            scope.querySelector('option[value="exam"]').disabled = none;
            scope.querySelector('option[value="bank"]').disabled = !((data && data.banks) || []).length;
        }
        return { box: box, fill: fill };
    }

    /**
     * Draw the memories into `container` and return `{ reload }`.
     * opts: filter (passed to getAssistantMemories), grouped (headings per
     * scope), emptyText, idPrefix, headingLevel ('h3' or 'h4'), add (see
     * addForm; leave out for no Add).
     */
    function mount(container, opts) {
        opts = opts || {};
        if (!global.api || typeof global.api.getAssistantMemories !== 'function') return null;
        const status = el('p', { className: 'assistant-memory-status', role: 'status',
            'aria-live': 'polite', dataset: { testid: (opts.idPrefix || 'assistant-memory') + '-status' } });
        const body = el('div', { className: 'assistant-memory-body' });
        container.replaceChildren(body, status);
        let adder = null;
        if (opts.add) {
            adder = addForm(opts, status, () => reload());
            container.insertBefore(adder.box, status);
        }

        async function reload() {
            let data;
            try {
                data = await global.api.getAssistantMemories(opts.filter || {});
            } catch (err) {
                body.replaceChildren(el('p', { className: 'field-description' },
                    'WIMI could not read what the assistant remembers: ' + err.message));
                return;
            }
            if (adder) adder.fill(data);
            const memories = (data && data.memories) || [];
            opts.maxChars = (data && data.max_text_chars) || 500;
            body.replaceChildren();
            if (!memories.length) {
                body.appendChild(el('p', { className: 'field-description',
                    dataset: { testid: (opts.idPrefix || 'assistant-memory') + '-empty' } },
                    opts.emptyText || 'The assistant has not remembered anything yet.'));
                return;
            }
            const groups = opts.grouped ? groupsOf(memories)
                : [{ key: 'all', title: null, rows: memories }];
            groups.forEach((g) => {
                const section = el('section', { className: 'assistant-memory-group',
                    dataset: { testid: 'assistant-memory-group', scope: g.scope || '' } });
                if (g.title) section.appendChild(el(opts.headingLevel || 'h4', null, g.title));
                const list = el('ul', { className: 'assistant-memory-list' });
                g.rows.forEach((m) => list.appendChild(item(m, opts, status, reload)));
                section.appendChild(list);
                body.appendChild(section);
            });
        }

        reload();
        return { reload: reload };
    }

    global.SettingsAssistantMemory = { mount: mount };
})(window);
