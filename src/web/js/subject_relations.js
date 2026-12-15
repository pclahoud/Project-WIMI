/**
 * WIMI — Related Topics panel (issue #14).
 *
 * Student-authored semantic relations between subjects, rendered as a
 * one-hop list on the subject deep dive. The decisions this file
 * implements, because each of them is a thing a later edit would
 * plausibly "fix" in the wrong direction:
 *
 * - **Decision 1: no graph. REVERSED FOR THIS PAGE by #1007 decision 6
 *   (owner, 2026-11-15).** The deep dive now draws a graph of the
 *   subject's parents, children and confirmed relations (subject_map.js)
 *   in this card, above this list. The list stays, as the graph's text
 *   equivalent, and is still the only place refuted relations appear.
 * - **Decision 2: the reason is mandatory.** Save stays disabled until
 *   a subject is chosen *and* the sentence is non-blank. There is no
 *   "add now, explain later".
 * - **Decision 4: directional, rendered from both ends.** One stored
 *   row shows as "Leads to" on the from-subject and "Caused by" on the
 *   to-subject.
 * - **Decision 5: the context selector ORDERS this panel, it never
 *   filters it.** The backend returns the same set for every context;
 *   this file simply renders the order it is given. Do not add a
 *   client-side filter on `context_parent_ids`.
 * - **Decision 6: relations may cross dimensions**, and the other end's
 *   dimension is labelled when it differs.
 * - **Editing (#1007 Wave 4b, owner 2026-11-15).** A row's Edit opens
 *   one dialog that changes the reason and the type and nothing else;
 *   the graph's relation lines open the same dialog. Direction and
 *   endpoints are Remove and link again.
 * - **Decision 11: degrade to absent, NARROWED by #1007 Wave 4 to "no
 *   neighbours".** A subject with no parent, no child and no relation
 *   renders nothing but a single quiet "Link a related topic" action — no
 *   card, no heading, no empty state. One with a parent or a child gets
 *   the card for its graph, still with no list when there are no
 *   relations.
 * - **Relation types (owner, 2026-10-03; m026).** A relation is written
 *   with one of the exam's types, read from both ends: the backend sends
 *   `relation_label` already chosen for this page (forward, reverse, or
 *   the one label of a symmetric type). An **untyped** relation sends
 *   `null` and keeps rendering "Leads to"/"Caused by" — nothing is
 *   guessed for it. The modal offers active types only; if an exam has
 *   none it falls back to the untyped pair. Editing the list is parked.
 */

const RELATION_STRENGTHS = [
    { value: 3, label: 'Certain' },
    { value: 2, label: 'Likely' },
    { value: 1, label: 'Possible' },
    { value: -1, label: 'Checked — not related' }
];

class SubjectRelationsPanel {
    /**
     * @param {Object} options
     * @param {HTMLElement} options.mount - the (unstyled, untagged)
     *     placeholder the panel renders into. It stays empty apart from
     *     the add action when there are no relations.
     * @param {number} options.subjectId
     * @param {number|null} options.examContextId - carried into the
     *     links so navigating to a related subject keeps the exam.
     */
    constructor({ mount, subjectId, examContextId, subjectMap = null }) {
        this.mount = mount;
        // #1007 Wave 4: the graph view (subject_map.js), drawn in this
        // card above the list. The panel owns the card, so it decides when
        // the graph has somewhere to go.
        this.subjectMap = subjectMap;
        this.subjectId = subjectId;
        this.examContextId = examContextId || null;
        this.subjectName = '';
        this.activeParentId = null;
        this.payload = null;
        this.modal = null;
        this._searchTimer = null;
        // The exam's active relation types, fetched when the modal opens.
        this.relationTypes = [];
        // #1117 Wave 4: relation id -> the assistant's newest mark on it.
        this.marks = new Map();
    }

    // ---------------------------------------------------------------- data

    /**
     * Load and render for the given parent context.
     *
     * `primaryParentId` reaches the backend, which reorders the list.
     * It never shortens it — see decision 5. A failure is swallowed to
     * a console warning and an absent panel: nothing else on the deep
     * dive may break because relations are empty, sparse or wrong
     * (decision 10).
     */
    async load(primaryParentId, subjectName) {
        this.activeParentId = primaryParentId === undefined
            ? this.activeParentId
            : primaryParentId;
        if (subjectName) {
            this.subjectName = subjectName;
        }
        if (!this.mount || !window.api || !api.getSubjectRelations) {
            return;
        }
        const mapLoad = this.subjectMap
            ? this.subjectMap.load(this.activeParentId) : Promise.resolve();
        try {
            this.payload = await api.getSubjectRelations({
                subjectId: this.subjectId,
                primaryParentId: this.activeParentId
            });
        } catch (err) {
            console.warn('Could not load subject relations:', err);
            this.payload = null;
        }
        await Promise.all([mapLoad, this._loadMarks()]);
        this.render();
    }

    /**
     * The assistant's marks on the relations listed (#1117 Wave 4), read
     * with the list. A failed read draws no bubble.
     */
    async _loadMarks() {
        this.marks = new Map();
        if (typeof AssistantMark === 'undefined') return;
        const ids = ((this.payload && this.payload.relations) || []).map(r => r.relation_id);
        const marks = await AssistantMark.fetchMarks('relation', ids);
        AssistantMark.byTarget(marks).forEach((list, id) => {
            this.marks.set(id, AssistantMark.newest(list));
        });
        // The graph marks the same relations' lines (subject_map.js).
        if (this.subjectMap) this.subjectMap.markedRelations = new Set(this.marks.keys());
    }

    /**
     * The bubble under an assistant's relation: "Entered by the AI
     * assistant", with Undo while the relation is as it made it.
     */
    _mountMark(item, relation) {
        const mark = this.marks.get(relation.relation_id);
        if (!mark || typeof AssistantMark === 'undefined') return;
        AssistantMark.mount(item, mark, {
            key: `relation-mark-${relation.relation_id}`,
            where: 'append',
            fieldLabel: `the relation with ${relation.other_subject_name}`,
            confirm: AssistantMark.confirmFor(mark),
            onUndone: () => { this.load(); },
            onRefused: () => {}
        });
    }

    // ---------------------------------------------------------------- render

    render() {
        if (!this.mount) return;
        const relations = (this.payload && this.payload.relations) || [];
        this.mount.innerHTML = '';

        // #1007 Wave 4 narrows decision 11 to "no neighbours": a subject
        // with a parent or a child has a graph to show even with no
        // relations, so it gets the card. Only a subject with nothing at
        // all around it degrades to the one quiet action.
        // test_relation_panel_absent_when_empty.py pins both halves.
        const drawMap = !!(this.subjectMap && this.subjectMap.hasNeighbours());
        if (relations.length === 0 && !drawMap) {
            // Decision 11. No card, no heading, no empty state — one
            // unobtrusive action and otherwise nothing. Asserting the
            // *absence* of the panel is a regression test in
            // tests/wimi_test/scenarios/.
            this.mount.appendChild(this._buildAddButton(true));
            return;
        }

        const section = document.createElement('section');
        section.className = 'relations-section';
        section.setAttribute('data-testid', 'deep-dive-relations-panel');

        const card = document.createElement('div');
        card.className = 'relations-card';

        const header = document.createElement('div');
        header.className = 'relations-header';
        const title = document.createElement('h2');
        title.className = 'card-title';
        title.textContent = 'Related Topics';
        header.appendChild(title);
        header.appendChild(this._buildAddButton(false, relations.length === 0));
        card.appendChild(header);

        let mapMount = null;
        if (drawMap) {
            mapMount = document.createElement('div');
            mapMount.className = 'relations-map-mount';
            card.appendChild(mapMount);
        }

        // Decision 1 of #382: the save that landed was a CONFIRMATION of a
        // suggestion the student never saw, so the panel says so. Cleared as
        // it is drawn, because it is about the last action rather than about
        // the subject -- a note that stayed would start reading as a property
        // of the relation.
        if (this._adoptedNote) {
            const adopted = document.createElement('p');
            adopted.className = 'relations-adopted-note';
            adopted.setAttribute('data-testid', 'deep-dive-relations-adopted-note');
            adopted.textContent =
                'WIMI had already suggested this relation from an explanation '
                + 'you wrote, and was waiting for you to confirm it. Your '
                + 'words have replaced its guess.';
            card.appendChild(adopted);
            this._adoptedNote = null;
        }

        if (this.payload.fanin_over_cap) {
            const note = document.createElement('p');
            note.className = 'relations-fanin-note';
            note.setAttribute('data-testid', 'deep-dive-relations-fanin-note');
            note.textContent =
                `${this.payload.incoming_count} topics now point at this one. ` +
                `Past about ${this.payload.fanin_soft_cap} the list gets hard ` +
                `to hold in your head — worth checking whether some of them ` +
                `are really the same idea.`;
            card.appendChild(note);
        }

        if (relations.length > 0) {
            const list = document.createElement('div');
            list.className = 'relations-list';
            list.setAttribute('data-testid', 'deep-dive-relations-list');
            relations.forEach(relation => {
                const row = this._buildRow(relation);
                list.appendChild(row);
                this._mountMark(row, relation);
            });
            card.appendChild(list);
        }

        section.appendChild(card);
        this.mount.appendChild(section);
        // Drawn once the card is in the document, so it has a width.
        if (mapMount) this.subjectMap.attach(mapMount);
    }

    _buildAddButton(bare, first = bare) {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'relations-add' + (bare ? ' relations-add--bare' : '');
        button.setAttribute('data-testid', 'deep-dive-relations-add');
        button.textContent = first
            ? '+ Link a related topic'
            : '+ Link another topic';
        button.addEventListener('click', () => this.openModal());
        return button;
    }

    _buildRow(relation) {
        const item = document.createElement('article');
        item.className = 'relation-item';
        item.setAttribute('data-testid', `deep-dive-relation-${relation.relation_id}`);
        item.setAttribute('data-direction', relation.direction);
        item.setAttribute('data-refuted', String(!!relation.is_refuted));
        // Exposed so a regression scenario can assert decision 5's
        // ordering by tier rather than by guessing at row positions.
        item.setAttribute('data-context-rank', String(relation.context_rank));

        const head = document.createElement('div');
        head.className = 'relation-head';

        const direction = document.createElement('span');
        direction.className = 'relation-direction';
        direction.setAttribute(
            'data-testid', `deep-dive-relation-direction-${relation.relation_id}`);
        direction.textContent = this._directionLabel(relation);
        head.appendChild(direction);

        const link = document.createElement('a');
        link.className = 'relation-subject';
        link.setAttribute(
            'data-testid', `deep-dive-relation-subject-${relation.relation_id}`);
        link.textContent = relation.other_subject_name;
        link.href = `subject_deep_dive.html?subject=${relation.other_subject_id}`
            + (this.examContextId ? `&exam=${this.examContextId}` : '');
        head.appendChild(link);

        if (relation.crosses_dimension && relation.other_dimension_name) {
            const dim = document.createElement('span');
            dim.className = 'relation-dimension';
            dim.setAttribute(
                'data-testid',
                `deep-dive-relation-dimension-${relation.relation_id}`);
            dim.textContent = relation.other_dimension_name;
            dim.title =
                `${relation.other_subject_name} sits in the `
                + `${relation.other_dimension_name} dimension.`;
            head.appendChild(dim);
        }

        const strength = document.createElement('span');
        strength.className = 'relation-strength';
        strength.setAttribute(
            'data-testid', `deep-dive-relation-strength-${relation.relation_id}`);
        strength.textContent = relation.strength_label;
        head.appendChild(strength);

        head.appendChild(this._buildEditButton(relation));
        head.appendChild(this._buildRemoveButton(relation));
        item.appendChild(head);

        const reason = document.createElement('p');
        reason.className = 'relation-reason';
        reason.setAttribute(
            'data-testid', `deep-dive-relation-reason-${relation.relation_id}`);
        reason.textContent = relation.reason;
        item.appendChild(reason);

        if (relation.other_subject_path) {
            const path = document.createElement('span');
            path.className = 'relation-path';
            path.textContent = relation.other_subject_path;
            item.appendChild(path);
            // #301: the other subject's path is filtered, so say when an
            // archived ancestor has been dropped from it. Only where
            // something was removed -- the backend sends null otherwise.
            //
            // Appended to `item` AFTER the path span rather than inside it,
            // so `.relation-path`'s own textContent stays the path. See
            // `insertAfter`'s note in archived_ancestor_note.js.
            if (typeof ArchivedAncestorNote !== 'undefined') {
                ArchivedAncestorNote.insertAfter(
                    path, relation.other_subject_path_omitted_ancestors);
            }
        }

        return item;
    }

    /**
     * Decision 4's two faces of one row.
     *
     * A refuted relation is neither: it is a note that the student
     * checked the pair and found nothing, so it says so instead of
     * asserting a direction it does not have.
     */
    _directionLabel(relation) {
        if (relation.is_refuted) {
            return 'Checked against';
        }
        if (relation.relation_label) {
            const label = relation.relation_label;
            return label.charAt(0).toUpperCase() + label.slice(1);
        }
        return relation.direction === 'outgoing' ? 'Leads to' : 'Caused by';
    }

    /**
     * Two-step remove. The first click arms the button, the second
     * commits — deliberately inline rather than a `confirm()` dialog,
     * which blocks the Qt web view and cannot be driven from a test.
     */
    _buildRemoveButton(relation) {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'relation-remove';
        button.setAttribute(
            'data-testid', `deep-dive-relation-remove-${relation.relation_id}`);
        button.textContent = 'Remove';
        button.title = 'Remove this relation';
        button.addEventListener('click', async () => {
            if (button.getAttribute('data-armed') !== 'true') {
                button.setAttribute('data-armed', 'true');
                button.textContent = 'Remove?';
                return;
            }
            try {
                await api.deleteSubjectRelation(relation.relation_id);
            } catch (err) {
                console.error('Could not remove relation:', err);
            }
            await this.load();
        });
        return button;
    }

    /**
     * Edit on a row (#1007 Wave 4b). Opens the one edit dialog, which the
     * graph's relation lines open too.
     */
    _buildEditButton(relation) {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'relation-edit';
        button.setAttribute(
            'data-testid', `deep-dive-relation-edit-${relation.relation_id}`);
        button.textContent = 'Edit';
        button.title = 'Change the reason or the type of this relation';
        button.addEventListener('click', () => this.openEditModal(relation.relation_id));
        return button;
    }

    // ----------------------------------------------------------- edit modal

    /**
     * The relation edit dialog (#1007 Wave 4b, owner's decision on comment
     * 13665). The reason and the type change; the two subjects and the
     * direction do not, because a relation with a different end or the
     * other way round is a different relation, which is Remove and link
     * again. Strength is not part of this edit either.
     *
     * One dialog for both ways in: the Edit button on a row, and a click on
     * a relation line in the graph (`subject_map.js`). Both pass the
     * relation's id, which is looked up in the payload this panel already
     * holds, so the dialog cannot show a relation the list does not.
     *
     * @param {number} relationId
     * @param {HTMLElement} [opener] - where focus goes back to on close.
     *     Defaults to the element that had focus when it opened.
     * @returns {Promise<boolean>} whether a dialog opened.
     */
    async openEditModal(relationId, opener) {
        const relations = (this.payload && this.payload.relations) || [];
        const relation = relations.find(r => r.relation_id === relationId);
        if (!relation) return false;

        this.closeModal();
        this._editOpener = opener || document.activeElement;
        this.relationTypes = [];
        if (window.api && api.getRelationTypes) {
            try {
                this.relationTypes = await api.getRelationTypes({
                    subjectId: this.subjectId
                }) || [];
            } catch (err) {
                // Reason-only editing still works with no type list.
                console.warn('Could not load relation types:', err);
            }
        }

        const modal = document.createElement('div');
        modal.className = 'relation-modal';
        modal.setAttribute('data-testid', 'relation-edit-modal');
        modal.innerHTML = this._editModalMarkup();
        document.body.appendChild(modal);
        this.modal = modal;
        this._editing = relation;

        const $ = sel => modal.querySelector(`[data-testid="${sel}"]`);

        // Student text goes in as text, never as markup.
        const lede = $('relation-edit-lede');
        const strong = name => {
            const b = document.createElement('strong');
            b.textContent = name;
            return b;
        };
        lede.append(
            'Between ', strong(this.subjectName || 'this topic'), ' and ',
            strong(relation.other_subject_name), '. To change either topic, or '
            + 'which way the relation points, remove it and link the topics '
            + 'again.');

        const select = $('relation-edit-type');
        this._editTypeOptions(relation).forEach(opt => {
            const option = document.createElement('option');
            option.value = opt.value;
            option.textContent = opt.text;
            if (opt.current) option.selected = true;
            select.appendChild(option);
        });
        select.disabled = select.options.length < 2;

        const reason = $('relation-edit-reason');
        reason.value = relation.reason || '';

        const close = () => this.closeModal();
        modal.querySelector('.modal-backdrop').addEventListener('click', close);
        $('relation-edit-close').addEventListener('click', close);
        $('relation-edit-cancel').addEventListener('click', close);
        modal.addEventListener('keydown', e => {
            if (e.key === 'Escape') {
                e.preventDefault();
                close();
            }
        });
        reason.addEventListener('input', () => this._refreshEditSaveState());
        $('relation-edit-save').addEventListener('click', () => this._saveEdit());

        this._refreshEditSaveState();
        reason.focus();
        return true;
    }

    _editModalMarkup() {
        // No interpolation: every piece of student text is set with
        // textContent after this is parsed.
        return `
            <div class="modal-backdrop"></div>
            <div class="modal-content" data-modal-surface role="dialog"
                 aria-modal="true" aria-labelledby="relation-edit-modal-title">
                <div class="modal-header">
                    <h2 id="relation-edit-modal-title">Edit relation</h2>
                    <button type="button" class="modal-close"
                            data-testid="relation-edit-close"
                            aria-label="Close">&times;</button>
                </div>
                <div class="modal-body">
                    <p class="relation-modal-lede" data-testid="relation-edit-lede"></p>

                    <div class="relation-field">
                        <label for="relationEditType">Relation</label>
                        <select id="relationEditType" data-testid="relation-edit-type"></select>
                    </div>

                    <div class="relation-field">
                        <label for="relationEditReason">
                            Why are they related?
                            <span class="relation-required">required</span>
                        </label>
                        <textarea id="relationEditReason"
                                  data-testid="relation-edit-reason"></textarea>
                        <p class="relation-hint">
                            A relation without a reason is just a bookmark, so
                            this field is required.
                        </p>
                    </div>

                    <p class="relation-error" data-testid="relation-edit-error"
                       role="alert" hidden></p>
                </div>
                <div class="modal-footer">
                    <button type="button" class="btn-secondary"
                            data-testid="relation-edit-cancel">Cancel</button>
                    <button type="button" class="btn-primary"
                            data-testid="relation-edit-save">Save changes</button>
                </div>
            </div>
        `;
    }

    /**
     * The Relation select for an edit, read from this page's subject.
     *
     * Values are `<typeId>|<direction>` as in the create modal; an untyped
     * relation's value has an empty type id. What is offered keeps the
     * direction: an outgoing relation is offered forward labels, an
     * incoming one reverse labels, and both are offered every symmetric
     * type. A **symmetric** relation has no direction to keep, so it is
     * offered both readings of every one-way type: choosing one gives it a
     * direction rather than changing one. The current type is always
     * offered, selected, even when it is retired or the relation is
     * untyped, so a reason-only edit leaves the type alone.
     */
    _editTypeOptions(relation) {
        const name = this.subjectName || 'This topic';
        const other = relation.other_subject_name;
        const say = label => `${name} ${label} ${other}`;
        const options = [];
        const seen = new Set();
        const push = (typeId, direction, text, current = false) => {
            const value = `${typeId === null ? '' : typeId}|${direction}`;
            if (seen.has(value)) return;
            seen.add(value);
            options.push({ value, text, current });
        };

        // The current reading first, so it is selected and easy to find.
        if (relation.relation_type_id === null || relation.relation_type_id === undefined) {
            push(null, relation.direction === 'incoming' ? 'incoming' : 'outgoing',
                 say(relation.direction === 'incoming' ? 'is caused by' : 'leads to')
                 + ' (no type)', true);
        } else {
            const label = relation.relation_label || relation.relation_type_label;
            push(relation.relation_type_id, relation.direction,
                 say(label) + (relation.relation_type_retired ? ' (retired)' : ''),
                 true);
        }

        this.relationTypes.forEach(type => {
            if (type.is_symmetric) {
                push(type.id, 'symmetric', say(type.label));
                return;
            }
            if (relation.direction !== 'incoming') {
                push(type.id, 'outgoing', say(type.label));
            }
            if (relation.direction !== 'outgoing') {
                push(type.id, 'incoming', say(type.reverse_label));
            }
        });
        return options;
    }

    _refreshEditSaveState() {
        if (!this.modal || !this._editing) return;
        const reason = this.modal.querySelector(
            '[data-testid="relation-edit-reason"]').value.trim();
        this.modal.querySelector('[data-testid="relation-edit-save"]')
            .disabled = reason.length === 0;
    }

    async _saveEdit() {
        if (!this.modal || !this._editing) return;
        const modal = this.modal;
        const relation = this._editing;
        const $ = sel => modal.querySelector(`[data-testid="${sel}"]`);
        const error = $('relation-edit-error');
        const save = $('relation-edit-save');
        const reason = $('relation-edit-reason').value.trim();
        if (!reason) {
            error.textContent =
                'Write a line on how the two topics are related. That '
                + 'sentence is the whole point of recording this.';
            error.hidden = false;
            return;
        }

        const [rawType, direction] = ($('relation-edit-type').value || '|').split('|');
        const typeId = rawType ? parseInt(rawType, 10) : null;
        const currentType = relation.relation_type_id === undefined
            ? null : relation.relation_type_id;
        const params = { relationId: relation.relation_id, reason };
        if (typeId !== currentType) {
            params.relationTypeId = typeId;
            if (direction === 'outgoing') {
                params.readFromSubjectId = this.subjectId;
            } else if (direction === 'incoming') {
                params.readFromSubjectId = relation.other_subject_id;
            }
        }

        save.disabled = true;
        error.hidden = true;
        try {
            await api.updateSubjectRelation(params);
        } catch (err) {
            error.textContent = (err && err.message) || String(err);
            error.hidden = false;
            save.disabled = false;
            return;
        }
        // The student wrote this relation's reason or type themselves
        // (#1117 decision 3): the assistant's bubble on it goes.
        if (typeof AssistantMark !== 'undefined') {
            await AssistantMark.edited('relation', relation.relation_id, null);
        }
        const opener = this._editOpener;
        const openerId = opener && opener.getAttribute
            ? opener.getAttribute('data-testid') : null;
        this.closeModal();
        await this.load();
        // The reload redrew the row (and the graph redraws its lines), so
        // the opener focused on close is gone: find its replacement.
        if (opener && !opener.isConnected && openerId) {
            const again = document.querySelector(`[data-testid="${openerId}"]`);
            if (again) again.focus();
        }
    }

    // ---------------------------------------------------------------- modal

    async openModal() {
        this.closeModal();
        // Fetched per opening rather than once per page: the list is short
        // and a type retired elsewhere must not still be offered here.
        this.relationTypes = [];
        if (window.api && api.getRelationTypes) {
            try {
                this.relationTypes = await api.getRelationTypes({
                    subjectId: this.subjectId
                }) || [];
            } catch (err) {
                // Degrade to the untyped pair rather than refusing to open.
                console.warn('Could not load relation types:', err);
            }
        }
        const modal = document.createElement('div');
        modal.className = 'relation-modal';
        modal.setAttribute('data-testid', 'relation-modal');
        modal.innerHTML = this._modalMarkup();
        document.body.appendChild(modal);
        this.modal = modal;
        this._chosen = null;

        const $ = sel => modal.querySelector(`[data-testid="${sel}"]`);
        modal.querySelector('.modal-backdrop')
            .addEventListener('click', () => this.closeModal());
        $('relation-modal-close').addEventListener('click', () => this.closeModal());
        $('relation-cancel').addEventListener('click', () => this.closeModal());
        $('relation-direction').addEventListener('change', () => {
            this._refreshDirectionCopy();
            // The candidate list is direction-aware, so a change
            // invalidates both the choice and the results behind it.
            this._chosen = null;
            $('relation-chosen').hidden = true;
            $('relation-fanin-warning').hidden = true;
            this._refreshSaveState();
            this._runSearch($('relation-search').value);
        });
        $('relation-reason').addEventListener('input', () => this._refreshSaveState());
        $('relation-search').addEventListener('input', e => {
            this._chosen = null;
            $('relation-chosen').hidden = true;
            $('relation-fanin-warning').hidden = true;
            this._refreshSaveState();
            this._queueSearch(e.target.value);
        });
        $('relation-save').addEventListener('click', () => this._save());

        this._refreshDirectionCopy();
        this._refreshSaveState();
        $('relation-search').focus();
    }

    closeModal() {
        if (this.modal && this.modal.parentNode) {
            this.modal.parentNode.removeChild(this.modal);
        }
        this.modal = null;
        if (this._editing) {
            this._editing = null;
            const opener = this._editOpener;
            this._editOpener = null;
            // Back to whatever opened the edit, if it is still on the page.
            // An opener a save's reload replaces is found again there.
            if (opener && opener.isConnected && typeof opener.focus === 'function') {
                opener.focus();
            }
        }
        if (this._searchTimer) {
            clearTimeout(this._searchTimer);
            this._searchTimer = null;
        }
    }

    _modalMarkup() {
        const name = WimiEscape.html(this.subjectName || 'this topic');
        const options = RELATION_STRENGTHS.map(s =>
            `<option value="${s.value}"${s.value === 2 ? ' selected' : ''}>`
            + `${WimiEscape.html(s.label)}</option>`
        ).join('');
        return `
            <div class="modal-backdrop"></div>
            <div class="modal-content" data-modal-surface role="dialog"
                 aria-modal="true" aria-labelledby="relation-modal-title">
                <div class="modal-header">
                    <h2 id="relation-modal-title">Link a related topic</h2>
                    <button type="button" class="modal-close"
                            data-testid="relation-modal-close"
                            aria-label="Close">&times;</button>
                </div>
                <div class="modal-body">
                    <p class="relation-modal-lede">
                        Relations are yours to write. Say how
                        <strong>${name}</strong> connects to another topic in
                        your own words — writing it is the part that sticks.
                    </p>

                    <div class="relation-field">
                        <label for="relationDirection">Relation</label>
                        <select id="relationDirection" data-testid="relation-direction">
                            ${this._relationOptions(name)}
                        </select>
                    </div>

                    <div class="relation-field">
                        <label for="relationSearch">The other topic</label>
                        <input type="text" id="relationSearch"
                               data-testid="relation-search"
                               autocomplete="off"
                               placeholder="Search this exam's subjects&hellip;">
                        <div class="relation-results"
                             data-testid="relation-results" hidden></div>
                        <div class="relation-chosen"
                             data-testid="relation-chosen" hidden></div>
                        <p class="relation-warning"
                           data-testid="relation-fanin-warning" hidden></p>
                        <p class="relation-hint">
                            Any subject in this exam, including one in another
                            dimension.
                        </p>
                    </div>

                    <div class="relation-field">
                        <label for="relationReason">
                            Why are they related?
                            <span class="relation-required">required</span>
                        </label>
                        <textarea id="relationReason" data-testid="relation-reason"
                                  placeholder="e.g. Chronic hypertension scleroses the afferent arteriole, which is how it ends up as a renal lesion."></textarea>
                        <p class="relation-hint" data-testid="relation-reason-hint">
                            One sentence is plenty. A relation without a reason
                            is just a bookmark, so this field is required.
                        </p>
                    </div>

                    <div class="relation-field">
                        <label for="relationStrength">How sure are you?</label>
                        <select id="relationStrength" data-testid="relation-strength">
                            ${options}
                        </select>
                        <p class="relation-hint">
                            "Checked — not related" is worth recording: it is a
                            conclusion you reached, and it stops you re-checking
                            the same pair.
                        </p>
                    </div>

                    <p class="relation-error" data-testid="relation-error" hidden></p>
                </div>
                <div class="modal-footer">
                    <button type="button" class="btn-secondary"
                            data-testid="relation-cancel">Cancel</button>
                    <button type="button" class="btn-primary"
                            data-testid="relation-save" disabled>Save relation</button>
                </div>
            </div>
        `;
    }

    /**
     * The Relation select's options: each active type from this subject's
     * side, forward then reverse, and a symmetric type once. Values are
     * `<typeId>|<direction>`; an untyped choice has an empty type id and
     * is offered only when the exam has no active types.
     */
    _relationOptions(escapedName) {
        const option = (typeId, direction, label) =>
            `<option value="${typeId}|${direction}">${escapedName} `
            + `${WimiEscape.html(label)}&hellip;</option>`;
        if (!this.relationTypes.length) {
            return option('', 'outgoing', 'leads to')
                + option('', 'incoming', 'is caused by');
        }
        return this.relationTypes.map(type => type.is_symmetric
            ? option(type.id, 'symmetric', type.label)
            : option(type.id, 'outgoing', type.label)
              + option(type.id, 'incoming', type.reverse_label)
        ).join('');
    }

    /** `{typeId: number|null, direction}` for the current Relation choice. */
    _currentChoice() {
        const raw = this.modal.querySelector(
            '[data-testid="relation-direction"]').value || '|outgoing';
        const [typeId, direction] = raw.split('|');
        return { typeId: typeId ? parseInt(typeId, 10) : null, direction };
    }

    _refreshDirectionCopy() {
        if (!this.modal) return;
        const { direction } = this._currentChoice();
        const hint = this.modal.querySelector(
            '[data-testid="relation-reason-hint"]');
        // The relation's own words are in the select above; the hint asks
        // for the mechanism, which is what the type cannot say.
        const lead = direction === 'symmetric'
            ? 'One sentence on what the two topics share, or how to tell them apart.'
            : 'One sentence on how the two topics are connected.';
        hint.textContent = `${lead} A relation without a reason is just a `
            + 'bookmark, so this field is required.';
    }

    /**
     * Decision 2, at the control that enforces it: no subject or no
     * sentence means no save. Both halves, every time the user types.
     */
    _refreshSaveState() {
        if (!this.modal) return;
        const reason = this.modal.querySelector(
            '[data-testid="relation-reason"]').value.trim();
        const save = this.modal.querySelector('[data-testid="relation-save"]');
        save.disabled = !(this._chosen && reason.length > 0);
    }

    _queueSearch(query) {
        if (this._searchTimer) clearTimeout(this._searchTimer);
        this._searchTimer = setTimeout(() => this._runSearch(query), 200);
    }

    async _runSearch(query) {
        if (!this.modal) return;
        const box = this.modal.querySelector('[data-testid="relation-results"]');
        const term = (query || '').trim();
        if (term.length < 2) {
            box.hidden = true;
            box.innerHTML = '';
            return;
        }
        let results = [];
        try {
            const choice = this._currentChoice();
            results = await api.searchRelatableSubjects({
                subjectId: this.subjectId,
                query: term,
                limit: 8,
                // Direction-aware so a subject already related the other
                // way is still offered — closing a cycle from the second
                // subject's page is legitimate content (decision 7) — and
                // type-aware, so *A causes B* does not hide B when the
                // student is writing *A confused with B*.
                direction: choice.direction,
                relationTypeId: choice.typeId
            });
        } catch (err) {
            console.warn('Relation subject search failed:', err);
        }
        if (!this.modal) return;
        box.innerHTML = '';
        if (!results || results.length === 0) {
            box.hidden = true;
            return;
        }
        results.forEach(result => {
            const button = document.createElement('button');
            button.type = 'button';
            button.className = 'relation-result';
            button.setAttribute('data-testid', `relation-result-${result.id}`);
            button.innerHTML =
                `${WimiEscape.html(result.name)}`
                + (result.crosses_dimension && result.dimension_name
                    ? ` <span class="relation-dimension">`
                      + `${WimiEscape.html(result.dimension_name)}</span>`
                    : '')
                + `<span class="relation-result-path">`
                + `${WimiEscape.html(result.path || '')}</span>`;
            button.addEventListener('click', () => this._choose(result));
            box.appendChild(button);
        });
        box.hidden = false;
    }

    _choose(result) {
        if (!this.modal) return;
        this._chosen = result;
        const box = this.modal.querySelector('[data-testid="relation-results"]');
        box.hidden = true;
        box.innerHTML = '';
        this.modal.querySelector('[data-testid="relation-search"]').value =
            result.name;

        const chosen = this.modal.querySelector('[data-testid="relation-chosen"]');
        chosen.textContent = result.path || result.name;
        chosen.hidden = false;

        // The soft fan-in cap, said before the relation is written
        // rather than after. Advisory only — the save button is
        // untouched by it.
        const warning = this.modal.querySelector(
            '[data-testid="relation-fanin-warning"]');
        if (result.fanin_over_cap) {
            warning.textContent =
                `${result.name} already has ${result.incoming_count} topics `
                + `pointing at it. That is about where a list stops being `
                + `readable — still fine to add, just worth a look first.`;
            warning.hidden = false;
        } else {
            warning.hidden = true;
        }
        this._refreshSaveState();
    }

    async _save() {
        if (!this.modal || !this._chosen) return;
        const modal = this.modal;
        const reason = modal.querySelector(
            '[data-testid="relation-reason"]').value.trim();
        const { typeId, direction } = this._currentChoice();
        const strength = parseInt(
            modal.querySelector('[data-testid="relation-strength"]').value, 10);
        const error = modal.querySelector('[data-testid="relation-error"]');
        const save = modal.querySelector('[data-testid="relation-save"]');

        // Belt and braces for decision 2: the button is disabled without
        // a sentence, but a paste-then-delete race must not slip past.
        if (!reason) {
            error.textContent =
                'Write a line on how the two topics are related — that '
                + 'sentence is the whole point of recording this.';
            error.hidden = false;
            return;
        }

        save.disabled = true;
        error.hidden = true;
        try {
            // A symmetric type has no direction; the backend stores it in
            // canonical order whichever way round it is sent.
            const outgoing = direction !== 'incoming';
            const saved = await api.createSubjectRelation({
                fromSubjectId: outgoing ? this.subjectId : this._chosen.id,
                toSubjectId: outgoing ? this._chosen.id : this.subjectId,
                reason,
                strength,
                relationTypeId: typeId
            });
            // Not a new relation: an unconfirmed proposal for this exact
            // pair and type was confirmed with the student's sentence
            // instead (#382). `render` says so after the reload below.
            this._adoptedNote = !!(saved && saved.adopted_proposal);
        } catch (err) {
            // The database layer writes these messages for the student;
            // show them rather than a generic failure.
            error.textContent = (err && err.message) || String(err);
            error.hidden = false;
            save.disabled = false;
            return;
        }
        this.closeModal();
        await this.load();
    }
}


window.SubjectRelationsPanel = SubjectRelationsPanel;
