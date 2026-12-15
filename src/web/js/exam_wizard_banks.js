/**
 * The exam wizard's question banks (#831 Wave 4, owner 2026-11-20).
 *
 * A section of the Exam Information step, in the new-exam wizard and in
 * Edit Exam: the banks this exam is practiced with, in order (the first is
 * the exam's default in the browser pane). Banks come from the library or
 * are added new by name and optional address (an address with no scheme is
 * read as https, Settings -> Question Banks' rule). Optional: an exam with
 * no banks is valid.
 *
 * A library bank with a confirmed results format on another exam offers to
 * copy it (bank_format_offer.js's choose(): opt-in, the format only, the
 * student picks which exam's). The copy is made when the exam is saved.
 *
 * Nothing is written here. ExamWizard asks forSave() for the list:
 *   - a new exam: api.setExamQuestionSources right after it is created;
 *   - Edit Exam: inside saveExamEdit's one transaction.
 * Removing a bank takes it off this exam only (#989); the bank stays.
 *
 * Built from nodes and textContent throughout; bank names never reach
 * innerHTML.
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

    class WizardBanks {
        constructor() {
            this.library = [];      // [{id, name}]
            this.items = [];        // [{id|null, name, url, copyFrom, copyFromName}]
            this.loaded = false;
            this.examId = null;
            this.examName = () => '';
            this.newKey = 0;
        }

        $(id) { return document.getElementById(id); }

        /** Read the library (and, in Edit Exam, the exam's banks), then draw. */
        async init(examId, examNameFn) {
            this.examId = examId || null;
            if (typeof examNameFn === 'function') this.examName = examNameFn;
            const section = this.$('exam-banks');
            if (!section || !global.api || typeof global.api.getQuestionSources !== 'function') {
                return;
            }
            try {
                const all = await global.api.getQuestionSources();
                this.library = (all || []).map((s) => ({ id: s.id, name: s.source_name || '' }));
                if (this.examId) {
                    const data = await global.api.getExamQuestionSourceIds(this.examId);
                    const byId = new Map(this.library.map((b) => [b.id, b]));
                    const ids = (data && data.source_ids) || [];
                    this.items = ids.filter((id) => byId.has(id))
                        .map((id) => ({ id, name: byId.get(id).name, url: null, copyFrom: null }));
                    // A deleted (inactive) bank is not in the library list;
                    // its link is kept as it is rather than dropped unseen.
                    this.hiddenIds = ids.filter((id) => !byId.has(id));
                }
                this.loaded = true;
                const fresh = this.$('btn-exam-banks-new');
                if (fresh) fresh.disabled = false;
            } catch (e) {
                // A list that could not be read is not sent: forSave() then
                // leaves the exam's banks as they are.
                this.loaded = false;
                this.showError('Your question banks could not be loaded, so this exam’s ' +
                    'banks will be left as they are. ' + (e && e.message ? e.message : ''));
            }
            this.bind();
            this.render();
        }

        bind() {
            const add = this.$('btn-exam-banks-add');
            if (add && !add.dataset.bound) {
                add.dataset.bound = '1';
                add.addEventListener('click', () => this.addFromLibrary());
            }
            const fresh = this.$('btn-exam-banks-new');
            if (fresh && !fresh.dataset.bound) {
                fresh.dataset.bound = '1';
                fresh.addEventListener('click', () => this.addNew());
            }
        }

        showError(text) {
            const err = this.$('exam-banks-error');
            if (!err) return;
            err.textContent = text || '';
            err.classList.toggle('hidden', !text);
        }

        static normalizeUrl(value) {
            const trimmed = String(value || '').trim();
            if (!trimmed) return '';
            if (/^[a-z][a-z0-9+.-]*:\/\//i.test(trimmed)) return trimmed;
            return 'https://' + trimmed;
        }

        async addFromLibrary() {
            const pick = this.$('exam-banks-pick');
            const id = Number(pick && pick.value);
            const bank = this.library.find((b) => b.id === id);
            if (!bank) return;
            this.showError('');
            const item = { id: bank.id, name: bank.name, url: null, copyFrom: null };
            this.items.push(item);
            this.render();
            if (global.BankFormatOffer && typeof global.BankFormatOffer.choose === 'function') {
                const picked = await global.BankFormatOffer.choose(
                    bank.id, this.examId, bank.name, this.examName() || 'this exam');
                if (picked && this.items.includes(item)) {
                    item.copyFrom = picked.fromExamId;
                    item.copyFromName = picked.fromExamName;
                    this.render();
                }
            }
            const next = this.$('exam-banks-pick');
            if (next) next.focus();
        }

        addNew() {
            const nameBox = this.$('exam-banks-new-name');
            const urlBox = this.$('exam-banks-new-url');
            const name = (nameBox.value || '').split(/\s+/).filter(Boolean).join(' ');
            if (!name) {
                this.showError('Give the new bank a name.');
                nameBox.focus();
                return;
            }
            if (name.length > 100) {
                this.showError('A bank name is at most 100 characters.');
                nameBox.focus();
                return;
            }
            const taken = this.library.concat(this.items)
                .some((b) => (b.name || '').toLowerCase() === name.toLowerCase());
            if (taken) {
                this.showError('You already have a bank called ' + name +
                    '. Add it from your library instead.');
                return;
            }
            this.showError('');
            this.items.push({ id: null, key: 'new-' + (++this.newKey), name: name,
                url: WizardBanks.normalizeUrl(urlBox.value) || null, copyFrom: null });
            nameBox.value = '';
            urlBox.value = '';
            this.render();
            nameBox.focus();
        }

        remove(item) {
            this.items = this.items.filter((i) => i !== item);
            this.render();
            const pick = this.$('exam-banks-pick');
            if (pick) pick.focus();
        }

        render() {
            const list = this.$('exam-banks-list');
            const none = this.$('exam-banks-none');
            const pick = this.$('exam-banks-pick');
            if (!list) return;
            list.replaceChildren();
            this.items.forEach((item, index) => {
                const key = item.id ? String(item.id) : item.key;
                const li = el('li', { className: 'exam-banks-item',
                    'data-testid': 'wizard-exam-bank-' + key });
                const text = el('span', { className: 'exam-banks-name' }, item.name);
                li.appendChild(text);
                const notes = [];
                if (index === 0) notes.push('opens first in the browser pane');
                if (!item.id) notes.push('new' + (item.url ? ', ' + item.url : ''));
                if (item.copyFrom) {
                    notes.push('results format copied from ' + (item.copyFromName || 'another exam'));
                }
                if (notes.length) li.appendChild(el('span', { className: 'exam-banks-note' },
                    '(' + notes.join('; ') + ')'));
                const remove = el('button', { type: 'button',
                    className: 'btn btn-text-only exam-banks-remove',
                    'aria-label': 'Remove ' + item.name + ' from this exam',
                    'data-testid': 'wizard-exam-bank-remove-' + key }, 'Remove');
                remove.addEventListener('click', () => this.remove(item));
                li.appendChild(remove);
                list.appendChild(li);
            });
            if (none) none.classList.toggle('hidden', this.items.length > 0);
            if (pick) {
                const listed = new Set(this.items.filter((i) => i.id).map((i) => i.id));
                const choices = this.library.filter((b) => !listed.has(b.id));
                pick.replaceChildren();
                if (!choices.length) {
                    const o = el('option', { value: '' });
                    o.text = this.library.length ? 'Every bank in your library is listed'
                        : 'Your library has no banks yet';
                    pick.appendChild(o);
                } else {
                    choices.forEach((b) => {
                        const o = el('option', { value: b.id });
                        o.text = b.name;
                        pick.appendChild(o);
                    });
                }
                pick.disabled = !choices.length;
                const add = this.$('btn-exam-banks-add');
                if (add) add.disabled = !choices.length;
            }
        }

        /** The list to save, or null to leave the exam's banks alone. */
        forSave() {
            if (!this.loaded) return null;
            return this.items.map((i) => {
                const out = i.id ? { id: i.id } : { name: i.name, url: i.url };
                if (i.copyFrom) out.copy_format_from = i.copyFrom;
                return out;
            }).concat((this.hiddenIds || []).map((id) => ({ id })));
        }

        names() {
            return this.items.map((i) => i.name);
        }
    }

    global.WizardBanks = WizardBanks;
})(window);
