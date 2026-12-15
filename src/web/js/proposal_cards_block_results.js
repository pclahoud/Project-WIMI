/**
 * Proposal card kinds for a question bank's block results (#831 Wave 4).
 * Loaded after proposal_cards.js, which looks kinds up on
 * window.ProposalCardKinds when it draws a field.
 *
 * "block_results": the block as ONE table the student checks and accepts
 * once (owner, #831). One row per question: the bank's result (a select, so
 * a misread can be put right), the bank's category, a subject select, and
 * what WIMI will do with it (add an entry, or skip). A row WIMI matched to
 * an entry already in the session says which entry and how it was matched,
 * and is skipped unless the student chooses Add anyway. Subjects are read
 * once per exam with api.getAllSubjectsForExam, grouped by top-level
 * subject and labelled with their path.
 *
 * "block_format": how WIMI read the bank's table (owner 2026-11-19: on a
 * bank's first block the assistant works out the format itself). The
 * result column, the category columns and the question id column. Nothing
 * waits on it (owner 2026-11-25, #1117): the block goes straight into the
 * session as drafts, and WIMI remembers the format for the bank once the
 * student saves one of the block's entries.
 *
 * Every string from the bank or the assistant goes in through textContent,
 * option.text or an input's value; nothing here touches innerHTML.
 */
(function (global) {
    'use strict';

    const RESULTS = [['correct', 'Right'], ['incorrect', 'Wrong'], ['omitted', 'Omitted']];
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

    function plural(n, one, many) {
        return n + ' ' + (n === 1 ? one : (many || one + 's'));
    }

    /** The exam's subjects, once per exam: [{id, path, root}], each id once. */
    function subjectsFor(examId) {
        if (!subjectsByExam.has(examId)) {
            const load = (async () => {
                const all = (await global.api.getAllSubjectsForExam(examId)) || [];
                const seen = new Set();
                const out = [];
                all.forEach((s) => {
                    if (seen.has(s.id)) return;
                    seen.add(s.id);
                    const path = String(s.path || s.name || '').split(' > ').join(' › ');
                    out.push({ id: s.id, path: path, root: path.split(' › ')[0] });
                });
                return out;
            })();
            load.catch(() => subjectsByExam.delete(examId));
            subjectsByExam.set(examId, load);
        }
        return subjectsByExam.get(examId);
    }

    function fillSubjects(select, subjects, chosen) {
        const keep = chosen === null || chosen === undefined ? '' : String(chosen);
        select.replaceChildren(el('option', { value: '' }, 'Choose a subject'));
        const groups = new Map();
        subjects.forEach((s) => {
            if (!groups.has(s.root)) {
                const group = el('optgroup');
                group.label = s.root;
                groups.set(s.root, group);
                select.appendChild(group);
            }
            const option = el('option', { value: s.id });
            option.text = s.path;
            groups.get(s.root).appendChild(option);
        });
        select.value = keep;
        if (select.value !== keep) select.value = '';
    }

    function actionOptions(row) {
        if (row.match_kind === 'already_logged') {
            return [['skip', 'Already logged: skip'], ['log', 'Add anyway']];
        }
        if (row.match_kind === 'conflict') {
            return [['skip', 'Logged the other way: skip'], ['log', 'Add anyway']];
        }
        return [['log', 'Add an entry'], ['skip', 'Skip']];
    }

    function rowName(row) {
        return 'question ' + row.position + (row.category_label ? ' (' + row.category_label + ')' : '');
    }

    function questionCell(row) {
        const th = el('th', { scope: 'row' });
        th.appendChild(el('span', { className: 'block-q-number' }, String(row.position)));
        if (row.bank_qid) th.appendChild(el('span', { className: 'block-q-id' }, row.bank_qid));
        return th;
    }

    function matchNote(row) {
        if (!row.match_label) return null;
        return el('p', { className: 'block-match', dataset: { kind: row.match_kind } },
            'Matched ' + row.match_label + '.');
    }

    function mappedNote(row) {
        if (row.mapped_by === 'remembered') return 'Remembered for this bank';
        if (row.mapped_by === 'assistant') return "The assistant's suggestion";
        return null;
    }

    // ---------------------------------------------------------- the table

    function tableShell(value, testid) {
        const counts = value.counts || {};
        const table = el('table', { className: 'block-results-table', dataset: { testid: testid } });
        table.appendChild(el('caption', null,
            plural(counts.rows || 0, 'question') + ': ' + (counts.new_correct || 0) +
            ' right and ' + (counts.new_incorrect || 0) + ' wrong to add, ' +
            (counts.skipped || 0) + ' skipped.'));
        const head = el('thead');
        const tr = el('tr');
        ['Question', "Bank's result", "Bank's category", 'Subject', 'WIMI will'].forEach((h) =>
            tr.appendChild(el('th', { scope: 'col' }, h)));
        head.appendChild(tr);
        table.appendChild(head);
        return table;
    }

    function scrollBox(table) {
        // Focusable and named, so the table scrolls from the keyboard.
        const box = el('div', { className: 'block-results-scroll', tabindex: '0',
            role: 'region', 'aria-label': "The block's questions" });
        box.appendChild(table);
        return box;
    }

    function input(field) {
        const value = field.value || {};
        const rows = value.rows || [];
        const holder = el('div', { className: 'block-results', dataset: { testid: 'block-results' } });
        const status = el('p', { className: 'block-results-status', role: 'status',
            'aria-live': 'polite', dataset: { testid: 'block-results-needing' } });
        holder.appendChild(status);
        const table = tableShell(value, 'block-results-table');
        const body = el('tbody');
        const subjectSelects = [];

        function refreshStatus() {
            let needing = 0;
            body.querySelectorAll('tr').forEach((tr) => {
                if (tr.querySelector('.block-action').value === 'log' &&
                        !tr.querySelector('.block-subject').value) needing += 1;
            });
            // A subject is not required (owner 2026-11-21, #831): a question
            // added without one is saved as a draft to finish later.
            status.textContent = needing
                ? plural(needing, 'question') + ' to add ' + (needing === 1 ? 'has' : 'have') +
                  ' no subject. ' + (needing === 1 ? 'It is' : 'They are') +
                  ' saved as ' + (needing === 1 ? 'a draft' : 'drafts') +
                  ' you can finish later, or choose a subject now.'
                : 'Every question to add has a subject.';
        }

        rows.forEach((row) => {
            const tr = el('tr', { dataset: { rowKey: row.key, testid: 'block-row-' + row.key } });
            tr.appendChild(questionCell(row));

            const resultCell = el('td');
            const result = el('select', { className: 'block-result',
                'aria-label': 'Result for ' + rowName(row) });
            RESULTS.forEach(([v, t]) => {
                const o = el('option', { value: v });
                o.text = t;
                result.appendChild(o);
            });
            result.value = row.result;
            resultCell.appendChild(result);
            if (row.result_by === 'student') {
                resultCell.appendChild(el('span', { className: 'block-note' }, 'Changed by you'));
            }
            tr.appendChild(resultCell);

            tr.appendChild(el('td', { className: 'block-category' }, row.category_label || '(none)'));

            const subjectCell = el('td');
            const subject = el('select', { className: 'block-subject',
                'aria-label': 'Subject for ' + rowName(row),
                dataset: { category: row.category_label || '' } });
            const placeholder = el('option', { value: '' }, 'Choose a subject');
            subject.appendChild(placeholder);
            if (row.subject_id) {
                const current = el('option', { value: row.subject_id });
                current.text = row.subject_label || ('Subject ' + row.subject_id);
                subject.appendChild(current);
                subject.value = String(row.subject_id);
            }
            subject.dataset.initial = row.subject_id ? String(row.subject_id) : '';
            subjectCell.appendChild(subject);
            subjectSelects.push(subject);
            const how = mappedNote(row);
            if (how) subjectCell.appendChild(el('span', { className: 'block-note' }, how));
            const sameCategory = rows.filter((r) => r.category_label && r.category_label === row.category_label);
            if (sameCategory.length > 1) {
                const all = el('button', { type: 'button', className: 'btn btn-secondary btn-sm block-use-for-all' },
                    'Use for all ' + sameCategory.length + ' “' + row.category_label + '” rows');
                all.addEventListener('click', () => {
                    body.querySelectorAll('.block-subject').forEach((other) => {
                        if (other.dataset.category === row.category_label && other !== subject) {
                            if (!Array.from(other.options).some((o) => o.value === subject.value)) {
                                const o = el('option', { value: subject.value });
                                o.text = subject.options[subject.selectedIndex].text;
                                other.appendChild(o);
                            }
                            other.value = subject.value;
                        }
                    });
                    holder.dispatchEvent(new Event('input', { bubbles: true }));
                    refreshStatus();
                });
                subjectCell.appendChild(all);
            }
            tr.appendChild(subjectCell);

            const actionCell = el('td');
            const action = el('select', { className: 'block-action',
                'aria-label': 'What WIMI will do with ' + rowName(row) });
            actionOptions(row).forEach(([v, t]) => {
                const o = el('option', { value: v });
                o.text = t;
                action.appendChild(o);
            });
            action.value = row.action;
            actionCell.appendChild(action);
            const note = matchNote(row);
            if (note) actionCell.appendChild(note);
            tr.appendChild(actionCell);

            [subject, action, result].forEach((s) => s.addEventListener('change', refreshStatus));
            body.appendChild(tr);
        });
        table.appendChild(body);
        holder.appendChild(scrollBox(table));
        refreshStatus();

        // The full list only while the card is editable, read once per exam
        // (it keeps every past card in the list small).
        if (value.exam_context_id && global.api && global.api.getAllSubjectsForExam) {
            subjectsFor(value.exam_context_id).then((subjects) => {
                subjectSelects.forEach((select) => {
                    const chosen = select.value;
                    fillSubjects(select, subjects, chosen || select.dataset.initial);
                });
                refreshStatus();
            }).catch(() => {
                status.textContent = 'WIMI could not load this exam’s subjects. ' +
                    'Reload the page to choose them.';
            });
        }
        return holder;
    }

    function collect(holder) {
        const out = {};
        holder.querySelectorAll('tbody tr[data-row-key]').forEach((tr) => {
            const subject = tr.querySelector('.block-subject').value;
            out[tr.dataset.rowKey] = {
                subject_id: subject ? Number(subject) : null,
                action: tr.querySelector('.block-action').value,
                result: tr.querySelector('.block-result').value,
            };
        });
        return out;
    }

    function value(field) {
        // Read-only: the table as it was, text only.
        const v = field.value || {};
        const table = tableShell(v, 'block-results-table-read');
        const body = el('tbody');
        const labels = { correct: 'Right', incorrect: 'Wrong', omitted: 'Omitted' };
        (v.rows || []).forEach((row) => {
            const tr = el('tr');
            tr.appendChild(questionCell(row));
            tr.appendChild(el('td', null, labels[row.result] || row.result));
            tr.appendChild(el('td', null, row.category_label || '(none)'));
            tr.appendChild(el('td', null, row.subject_label || '(none)'));
            const act = el('td', null, row.action === 'log' ? 'Add an entry' : 'Skip');
            const note = matchNote(row);
            if (note) act.appendChild(note);
            tr.appendChild(act);
            body.appendChild(tr);
        });
        table.appendChild(body);
        return scrollBox(table);
    }

    // --------------------------------------------------------- the format

    function formatIntro(v) {
        const bank = v.bank || 'this bank';
        const exam = v.exam ? ' on ' + v.exam : '';
        if (v.status === 'changed') {
            return 'WIMI remembers ' + bank + '\u2019s results' + exam + ' as: ' +
                (v.remembered_line || '') + ' This block was read differently. WIMI ' +
                'will remember the new reading once you save one of these entries.';
        }
        if (v.status === 'no_bank') {
            return 'This session has no question bank, so WIMI cannot remember this ' +
                'reading and will ask again on the next block. To have it remembered, ' +
                'set the session\u2019s bank in Session Setup.';
        }
        return 'This is the first block from ' + bank + exam + ' WIMI has seen. ' +
            'The assistant worked out how to read it. WIMI will remember this ' +
            'reading once you save one of these entries.';
    }

    function textInput(holder, labelText, value, cls, testid) {
        const id = 'block-format-' + cls + '-' + Math.random().toString(36).slice(2);
        const row = el('div', { className: 'block-format-row' });
        row.appendChild(el('label', { for: id }, labelText));
        const box = el('input', { id: id, type: 'text', className: 'block-format-' + cls,
            dataset: { testid: testid } });
        box.value = value || '';
        row.appendChild(box);
        holder.appendChild(row);
        return box;
    }

    function formatInput(field) {
        const v = field.value || {};
        const holder = el('div', { className: 'block-format', dataset: { testid: 'block-format' } });
        holder.appendChild(el('p', { className: 'block-format-intro' }, formatIntro(v)));
        holder.appendChild(el('p', { className: 'block-format-line',
            dataset: { testid: 'block-format-line' } }, 'WIMI read: ' + (v.line || '')));
        textInput(holder, 'Result column', v.result_column, 'result', 'block-format-result');
        textInput(holder, 'Category columns, separated by commas',
            (v.category_columns || []).join(', '), 'categories', 'block-format-categories');
        textInput(holder, 'Question id column (if any)', v.question_id_column, 'qid',
            'block-format-qid');
        return holder;
    }

    function formatCollect(holder) {
        const cats = holder.querySelector('.block-format-categories').value
            .split(',').map((c) => c.trim()).filter(Boolean);
        const qid = holder.querySelector('.block-format-qid').value.trim();
        return {
            result_column: holder.querySelector('.block-format-result').value.trim(),
            category_columns: cats,
            question_id_column: qid || null,
        };
    }

    function formatValue(field) {
        const v = field.value || {};
        return el('p', { className: 'block-format-line' }, 'WIMI read: ' + (v.line || ''));
    }

    global.ProposalCardKinds = Object.assign(global.ProposalCardKinds || {}, {
        block_results: { block: true, input: input, value: value, collect: collect },
        block_format: { block: true, input: formatInput, value: formatValue, collect: formatCollect },
    });
})(window);
