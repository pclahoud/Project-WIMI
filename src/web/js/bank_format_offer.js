/**
 * Offer a bank's confirmed results format from another exam (#831 Wave 4,
 * owner #831 comment 14474).
 *
 * A bank's results format -- which column says right or wrong, which name
 * its categories, which holds its question ids -- is remembered per (bank,
 * exam). When a bank is listed on another exam, and it already has a
 * confirmed format on some other exam while this one has none, the student
 * may copy one across instead of the first block there working it out again.
 * Opt-in: "Don't copy" is chosen when the dialog opens. Only the format is
 * copied, never which subjects the bank's categories go to (subjects are per
 * exam), and the dialog says so.
 *
 *     await BankFormatOffer.afterLink(bankId, examId, bankName, examName);
 *
 * Resolves when the student has answered: ``null`` when nothing was offered
 * or "Don't copy" was chosen, else ``{copied, fromExamId}`` or ``{copied:
 * false, error}`` for the caller to report. Never throws: an offer that cannot be read is no offer. Built
 * from nodes and textContent; the surface carries its own dialog semantics
 * so modal_dialog.js moves focus in and draws the boundary.
 */
(function (global) {
    'use strict';

    function el(tag, attrs, text) {
        const node = document.createElement(tag);
        Object.entries(attrs || {}).forEach(([key, value]) => {
            if (value === undefined || value === null || value === false) return;
            if (key === 'className') node.className = value;
            else node.setAttribute(key, value === true ? '' : String(value));
        });
        if (text !== undefined && text !== null) node.textContent = String(text);
        return node;
    }

    function formatLine(fmt) {
        let line = 'result from “' + fmt.result_column + '”';
        const cats = fmt.category_columns || [];
        line += cats.length
            ? ', categories from ' + cats.map((c) => '“' + c + '”').join(', ')
            : ', no category columns';
        if (fmt.question_id_column) line += ', ids from “' + fmt.question_id_column + '”';
        return line;
    }

    function ask(bankName, examName, formats) {
        return new Promise((resolve) => {
            const old = document.getElementById('bank-format-offer-modal');
            if (old) old.remove();
            const backdrop = el('div', { className: 'bank-format-offer-backdrop',
                id: 'bank-format-offer-modal', 'data-testid': 'bank-format-offer' });
            const modal = el('div', { className: 'bank-format-offer-dialog',
                'data-modal-surface': true,
                role: 'dialog', 'aria-modal': 'true',
                'aria-labelledby': 'bank-format-offer-title' });
            modal.appendChild(el('h2', { id: 'bank-format-offer-title' },
                'Copy a results format to ' + examName + '?'));
            modal.appendChild(el('p', null,
                'WIMI remembers how ' + bankName + '’s results table reads on ' +
                (formats.length === 1 ? 'another exam' : 'other exams') + '. Copy it to ' +
                examName + ' and its first block there is read the same way. ' +
                'Only the format is copied: the result column, the category columns and ' +
                'the question id column. Which subjects the bank’s categories go to ' +
                'is not copied; that stays per exam.'));
            const group = el('fieldset', { className: 'bank-format-offer-choices' });
            group.appendChild(el('legend', null, 'Format to use on ' + examName));
            const choices = [{ value: '', label: 'Don’t copy (the first block works it out)' }]
                .concat(formats.map((f) => ({
                    value: String(f.exam_context_id),
                    label: 'From ' + f.exam_name + ': ' + formatLine(f.format),
                })));
            choices.forEach((c, i) => {
                const id = 'bank-format-offer-' + i;
                const row = el('div', { className: 'bank-format-offer-choice' });
                const radio = el('input', { type: 'radio', name: 'bank-format-offer', id: id,
                    value: c.value, 'data-testid': 'bank-format-offer-' + (c.value || 'none') });
                radio.checked = i === 0;
                row.appendChild(radio);
                row.appendChild(el('label', { for: id }, c.label));
                group.appendChild(row);
            });
            modal.appendChild(group);
            const actions = el('div', { className: 'bank-format-offer-actions' });
            const done = el('button', { type: 'button', className: 'btn btn-primary',
                'data-testid': 'bank-format-offer-done' }, 'Done');
            actions.appendChild(done);
            modal.appendChild(actions);

            function finish(value) {
                document.removeEventListener('keydown', onKey);
                backdrop.remove();
                resolve(value);
            }
            function onKey(e) {
                if (e.key === 'Escape') finish('');
            }
            done.addEventListener('click', () => {
                const chosen = group.querySelector('input[type="radio"]:checked');
                finish(chosen ? chosen.value : '');
            });
            document.addEventListener('keydown', onKey);
            backdrop.addEventListener('click', (e) => {
                if (e.target === backdrop) finish('');
            });
            backdrop.appendChild(modal);
            document.body.appendChild(backdrop);
        });
    }

    /**
     * Ask only: the exam id the student chose to copy from, or null. For the
     * exam wizard, which copies when it saves. ``examId`` null is a new exam,
     * which has no format of its own, so every confirmed format is offered.
     */
    async function choose(bankId, examId, bankName, examName) {
        const api = global.api;
        if (!api) return null;
        let formats = [];
        try {
            if (examId) {
                const offer = await api.getBankFormatImportOffer(bankId, examId);
                formats = (offer && offer.offer && offer.formats) || [];
            } else {
                const memory = await api.getBankMemory(bankId);
                formats = (memory && memory.formats) || [];
            }
        } catch (e) {
            return null;
        }
        if (!formats.length) return null;
        const from = await ask(bankName || 'this bank', examName || 'this exam', formats);
        if (!from) return null;
        const picked = formats.find((f) => String(f.exam_context_id) === String(from));
        return { fromExamId: Number(from), fromExamName: picked ? picked.exam_name : '' };
    }

    async function afterLink(bankId, examId, bankName, examName) {
        const api = global.api;
        if (!api || typeof api.getBankFormatImportOffer !== 'function') return null;
        const picked = await choose(bankId, examId, bankName, examName);
        if (!picked) return null;
        const from = picked.fromExamId;
        // The caller says what happened, in its page's own way (not every
        // page that links this links the toast module).
        try {
            await api.copyBankResultFormat(bankId, Number(from), examId);
            return { copied: true, fromExamId: Number(from) };
        } catch (e) {
            return { copied: false, error: e.message };
        }
    }

    global.BankFormatOffer = { afterLink: afterLink, choose: choose };
})(window);
