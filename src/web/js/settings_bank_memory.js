/**
 * Settings -> Question Banks: what WIMI remembers about each bank (#831
 * Wave 4, owner 2026-11-19).
 *
 * When the student accepts a block of results from a bank, WIMI remembers
 * how that bank's results table reads (its results format) and which subject
 * each of the bank's categories went to, per exam. This draws a collapsed
 * "What WIMI remembers" section under each bank, read when it is opened,
 * where the student can point a category at another subject, forget a
 * category, and edit, forget or copy to another exam the bank's format on
 * each exam (owner, #831 comment 14474: the format is per (bank, exam)).
 *
 * It saves through its own bridge slots (getBankMemory,
 * setBankCategorySubject, removeBankCategorySubject, forgetBankResultFormat)
 * and no control carries data-field: the rows live in bank_category_subjects
 * and bank_result_formats, not user_preferences, so the page's flat save
 * would post unknown keys (the Self-assessment panel's reason).
 *
 * Since #1089 it also lists what the assistant remembers about the bank
 * (its "bank" memories, assistant_memories), with Edit and Delete, through
 * settings_assistant_memory.js.
 *
 * The bank's own text -- its categories and column names -- arrives from a
 * page the student selected, so everything is set with textContent,
 * option.text or attributes; nothing here touches innerHTML.
 */
(function (global) {
    'use strict';

    const subjectsByExam = new Map();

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

    function subjectsFor(examId) {
        if (!subjectsByExam.has(examId)) {
            const load = (async () => {
                const all = (await global.api.getAllSubjectsForExam(examId)) || [];
                const seen = new Set();
                return all.filter((s) => !seen.has(s.id) && seen.add(s.id)).map((s) => ({
                    id: s.id,
                    path: String(s.path || s.name || '').split(' > ').join(' › '),
                }));
            })();
            load.catch(() => subjectsByExam.delete(examId));
            subjectsByExam.set(examId, load);
        }
        return subjectsByExam.get(examId);
    }

    function formatSentence(fmt) {
        let text = 'Results are read from the column “' + fmt.result_column + '”';
        const cats = fmt.category_columns || [];
        text += cats.length
            ? '; categories from ' + cats.map((c) => '“' + c + '”').join(', ')
            : '; no category columns';
        if (fmt.question_id_column) {
            text += '; question ids from “' + fmt.question_id_column + '”';
        }
        return text + '.';
    }

    // The results format is per (bank, exam) (#831, owner comment 14474):
    // one line per exam with a confirmed format, each with Edit, Forget and
    // Copy to another exam (the format only; a category's subject is never
    // copied, because subjects are per exam).
    function formatEditor(bank, entry, status, reload) {
        const fmt = entry.format;
        const form = el('div', { className: 'qbank-memory-format-edit', hidden: true });
        const fields = [
            ['Result column', 'result', fmt.result_column || ''],
            ['Category columns, separated by commas', 'categories',
                (fmt.category_columns || []).join(', ')],
            ['Question id column (if any)', 'qid', fmt.question_id_column || ''],
        ];
        const inputs = {};
        fields.forEach(([label, key, value]) => {
            const id = 'qbank-format-' + bank.id + '-' + entry.exam_context_id + '-' + key;
            const row = el('div', { className: 'qbank-memory-format-row' });
            row.appendChild(el('label', { for: id }, label));
            const input = el('input', { id: id, type: 'text',
                dataset: { testid: 'settings-qbank-format-' + key + '-' + bank.id + '-' +
                    entry.exam_context_id } });
            input.value = value;
            inputs[key] = input;
            row.appendChild(input);
            form.appendChild(row);
        });
        const save = el('button', { type: 'button', className: 'btn btn-primary btn-sm',
            dataset: { testid: 'settings-qbank-format-save-' + bank.id + '-' + entry.exam_context_id } },
            'Save format');
        save.addEventListener('click', async () => {
            try {
                await global.api.setBankResultFormat(bank.id, entry.exam_context_id, {
                    result_column: inputs.result.value.trim(),
                    category_columns: inputs.categories.value.split(',')
                        .map((c) => c.trim()).filter(Boolean),
                    question_id_column: inputs.qid.value.trim() || null,
                });
                status.textContent = 'Saved the format for ' + entry.exam_name + '.';
                await reload();
            } catch (err) {
                status.textContent = 'Not saved: ' + err.message;
            }
        });
        form.appendChild(save);
        return form;
    }

    function drawFormat(body, bank, memory, status, reload) {
        const section = el('div', { className: 'qbank-memory-format',
            dataset: { testid: 'settings-qbank-format-' + bank.id } });
        section.appendChild(el('h4', null, 'Results format, per exam'));
        const formats = memory.formats || [];
        if (!formats.length) {
            section.appendChild(el('p', { className: 'field-description' },
                'None yet. On the next block of results from this bank on an exam, the ' +
                'assistant works out how its table reads, and WIMI remembers it once ' +
                'you save one of that block\u2019s entries.'));
            body.appendChild(section);
            return;
        }
        formats.forEach((entry) => {
            const key = bank.id + '-' + entry.exam_context_id;
            const item = el('div', { className: 'qbank-memory-format-item',
                dataset: { testid: 'settings-qbank-format-item-' + key } });
            item.appendChild(el('p', null, entry.exam_name + ': ' + formatSentence(entry.format)));
            const actions = el('div', { className: 'qbank-memory-format-actions' });
            const editor = formatEditor(bank, entry, status, reload);
            const edit = el('button', { type: 'button', className: 'btn btn-secondary btn-sm',
                'aria-expanded': 'false',
                dataset: { testid: 'settings-qbank-format-edit-' + key } }, 'Edit');
            edit.addEventListener('click', () => {
                editor.hidden = !editor.hidden;
                edit.setAttribute('aria-expanded', editor.hidden ? 'false' : 'true');
            });
            const forget = el('button', { type: 'button', className: 'btn btn-secondary btn-sm',
                'aria-label': 'Forget the format on ' + entry.exam_name,
                dataset: { testid: 'settings-qbank-format-forget-' + key } }, 'Forget');
            forget.addEventListener('click', async () => {
                try {
                    await global.api.forgetBankResultFormat(bank.id, entry.exam_context_id);
                    status.textContent = 'Forgotten. The next block from ' + bank.name + ' on ' +
                        entry.exam_name + ' is read afresh, and remembered once you save one of its entries.';
                    await reload();
                } catch (err) {
                    status.textContent = 'Not forgotten: ' + err.message;
                }
            });
            actions.appendChild(edit);
            actions.appendChild(forget);
            const targets = (memory.exams || []).filter((e) => e.id !== entry.exam_context_id);
            if (targets.length) {
                const selectId = 'qbank-format-copy-' + key;
                actions.appendChild(el('label', { for: selectId }, 'Copy to'));
                const select = el('select', { id: selectId,
                    dataset: { testid: 'settings-qbank-format-copy-to-' + key } });
                targets.forEach((e) => {
                    const o = el('option', { value: e.id });
                    const has = formats.some((f) => f.exam_context_id === e.id);
                    o.text = e.exam_name + (has ? ' (replaces its format)' : '');
                    select.appendChild(o);
                });
                actions.appendChild(select);
                const copy = el('button', { type: 'button', className: 'btn btn-secondary btn-sm',
                    dataset: { testid: 'settings-qbank-format-copy-' + key } }, 'Copy');
                copy.addEventListener('click', async () => {
                    const to = Number(select.value);
                    const name = select.options[select.selectedIndex].text;
                    try {
                        await global.api.copyBankResultFormat(bank.id, entry.exam_context_id, to);
                        status.textContent = 'Copied the format to ' + name.replace(
                            ' (replaces its format)', '') + '. The subjects its categories go ' +
                            'to were not copied.';
                        await reload();
                    } catch (err) {
                        status.textContent = 'Not copied: ' + err.message;
                    }
                });
                actions.appendChild(copy);
            }
            item.appendChild(actions);
            item.appendChild(editor);
            section.appendChild(item);
        });
        body.appendChild(section);
    }

    function drawMappings(body, bank, memory, status, reload) {
        // #1117 Wave 4: the student's own change to where a category goes
        // clears the assistant's bubble on it (settings.js listens).
        const categoryEdited = () => {
            try {
                global.dispatchEvent(new CustomEvent('wimi:bank-categories-edited',
                    { detail: { bankId: bank.id } }));
            } catch (err) { /* the bubble stays; nothing else depends on it */ }
        };
        const section = el('div', { className: 'qbank-memory-mappings' });
        section.appendChild(el('h4', null, 'Categories and the subjects they go to'));
        const mappings = memory.mappings || [];
        if (!mappings.length) {
            section.appendChild(el('p', { className: 'field-description' },
                'None yet. When you accept a block of results, WIMI remembers the ' +
                'subject you chose for each of the bank’s categories.'));
            body.appendChild(section);
            return;
        }
        const byExam = new Map();
        mappings.forEach((m) => {
            if (!byExam.has(m.exam_context_id)) byExam.set(m.exam_context_id, { name: m.exam_name, rows: [] });
            byExam.get(m.exam_context_id).rows.push(m);
        });
        byExam.forEach((group, examId) => {
            const table = el('table', { className: 'qbank-memory-table',
                dataset: { testid: 'settings-qbank-mappings-' + bank.id + '-' + examId } });
            table.appendChild(el('caption', null, group.name));
            const head = el('tr');
            ['Bank’s category', 'Subject', 'Forget'].forEach((h) =>
                head.appendChild(el('th', { scope: 'col' }, h)));
            const thead = el('thead');
            thead.appendChild(head);
            table.appendChild(thead);
            const tbody = el('tbody');
            group.rows.forEach((m) => {
                const tr = el('tr', { dataset: { categoryKey: m.category_key } });
                tr.appendChild(el('th', { scope: 'row' }, m.category_label));
                const cell = el('td');
                const select = el('select', { className: 'qbank-memory-subject',
                    'aria-label': 'Subject for “' + m.category_label + '” on ' + group.name });
                const first = el('option', { value: '' }, m.stale
                    ? 'Choose a subject (' + (m.subject_name || 'the old one') + ' is archived)'
                    : 'Choose a subject');
                select.appendChild(first);
                if (!m.stale && m.subject_id) {
                    const o = el('option', { value: m.subject_id });
                    o.text = m.subject_path || m.subject_name || String(m.subject_id);
                    select.appendChild(o);
                    select.value = String(m.subject_id);
                }
                subjectsFor(examId).then((subjects) => {
                    const keep = select.value;
                    select.replaceChildren(first);
                    subjects.forEach((s) => {
                        const o = el('option', { value: s.id });
                        o.text = s.path;
                        select.appendChild(o);
                    });
                    select.value = keep;
                }).catch(() => { /* the current subject stays listed */ });
                select.addEventListener('change', async () => {
                    if (!select.value) return;
                    try {
                        await global.api.setBankCategorySubject(bank.id, examId, m.category_key,
                            Number(select.value));
                        categoryEdited();
                        status.textContent = '“' + m.category_label + '” now goes to ' +
                            select.options[select.selectedIndex].text + '.';
                    } catch (err) {
                        status.textContent = 'Not changed: ' + err.message;
                        await reload();
                    }
                });
                cell.appendChild(select);
                tr.appendChild(cell);
                const actions = el('td');
                const forget = el('button', { type: 'button', className: 'btn btn-secondary btn-sm',
                    'aria-label': 'Forget “' + m.category_label + '” on ' + group.name },
                    'Forget');
                forget.addEventListener('click', async () => {
                    try {
                        await global.api.removeBankCategorySubject(bank.id, examId, m.category_key);
                        categoryEdited();
                        status.textContent = 'Forgotten: “' + m.category_label + '”.';
                        await reload();
                    } catch (err) {
                        status.textContent = 'Not forgotten: ' + err.message;
                    }
                });
                actions.appendChild(forget);
                tr.appendChild(actions);
                tbody.appendChild(tr);
            });
            table.appendChild(tbody);
            section.appendChild(table);
        });
        body.appendChild(section);
    }

    // #1089: the assistant's own notes about this bank.
    function drawAssistantMemories(body, bank) {
        if (!global.SettingsAssistantMemory) return;
        const section = el('section', { className: 'qbank-memory-assistant',
            dataset: { testid: 'settings-qbank-assistant-memories-' + bank.id } });
        section.appendChild(el('h4', null, 'What the assistant remembers'));
        const box = el('div');
        section.appendChild(box);
        body.appendChild(section);
        global.SettingsAssistantMemory.mount(box, {
            filter: { scope: 'bank', bank_id: bank.id },
            idPrefix: 'qbank-' + bank.id + '-assistant-memory',
            add: { scope: 'bank', bank_id: bank.id },
            emptyText: 'The assistant has not remembered anything about this bank yet.'
        });
    }

    function mount(item, bank) {
        if (!global.api || typeof global.api.getBankMemory !== 'function') return null;
        const details = el('details', { className: 'qbank-memory',
            dataset: { testid: 'settings-qbank-memory-' + bank.id } });
        details.appendChild(el('summary', null, 'What WIMI remembers about this bank'));
        const status = el('p', { className: 'qbank-memory-status', role: 'status',
            'aria-live': 'polite', dataset: { testid: 'settings-qbank-memory-status-' + bank.id } });
        const body = el('div', { className: 'qbank-memory-body' });
        details.appendChild(body);
        details.appendChild(status);

        async function reload() {
            let memory;
            try {
                memory = await global.api.getBankMemory(bank.id);
            } catch (err) {
                body.replaceChildren(el('p', null,
                    'WIMI could not read what it remembers about this bank: ' + err.message));
                return;
            }
            body.replaceChildren();
            drawFormat(body, bank, memory, status, reload);
            drawMappings(body, bank, memory, status, reload);
            drawAssistantMemories(body, bank);
        }

        let loaded = false;
        details.addEventListener('toggle', () => {
            if (details.open && !loaded) {
                loaded = true;
                reload();
            }
        });
        item.appendChild(details);
        return details;
    }

    global.SettingsBankMemory = { mount: mount };
})(window);
