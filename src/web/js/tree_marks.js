/**
 * tree_marks.js -- the tree editor's "Entered by the AI assistant" bubbles
 * (#1117 Wave 4, owner's decisions 2, 3 and 6).
 *
 * An assistant's change to a subject applies at once and leaves marks
 * (`assistant_marks`): `subject` (made, renamed, moved, a published range,
 * a rebalance of its children, another name), `subject_edge` (a weight) and
 * `dimension` (an axis an import made). This file reads them with the tree
 * and draws:
 *
 * - one bubble under each marked subject's row (its newest change), and
 * - in the details panel, one bubble per marked field, beside that field;
 * - on the axis panel, one for an axis the assistant made.
 *
 * WHEN IT READS. `refresh()` is called from BOTH load paths
 * (`loadHierarchy`'s plain branch and `loadDimensionHierarchy`, which is the
 * initial load on a dimensioned exam and is reached from `loadHierarchy`'s
 * axis branch too; CLAUDE.md "Dimension code path symmetry"). `renderTree()`
 * replaces every row, so it redraws the row bubbles from what was read
 * (`drawRows()`), and `showNodeDetails()` redraws the panel's.
 *
 * WHEN A BUBBLE GOES. Only when the student edits what it marks (decision
 * 3): each write site calls `TreeMarks.edited(kind, id, field)` before it
 * reloads, which clears the store's marks and the bubble. Looking at a
 * subject clears nothing.
 *
 * UNDO calls `undoAssistantProposal`; it is refused while the page holds an
 * edit the student has not applied. After it works, every cached axis tree
 * is dropped (a weight Undo moves numbers the cache would replay) and the
 * axis mode is re-derived, because undoing an import can take an axis away.
 *
 * A NEW CHANGE (`assistantEvent` `applied` on a subject, edge, axis or
 * level) reloads the tree the same way. Since #1295 tree_editor.js listens
 * through assistant_redraw.js (`listenForAssistantChanges`): a burst is one
 * reload, and while the student has an unsaved edit or a dialog open the
 * reload waits and runs once they are done, where it used to be dropped
 * with a toast. `listen()` below is only the fallback for a page without
 * assistant_redraw.js.
 *
 * Built from nodes, through assistant_mark.js (#548). Reads TreeState, a
 * top-level const of tree_editor.js, by its bare name.
 */
(function () {
    'use strict';

    const S = {
        subject: new Map(),     // subject id -> [marks] (its own and its edges')
        dimension: new Map(),   // dimension id -> [marks]
        token: 0
    };

    /** Where each subject field's bubble goes in the details panel. */
    function weightTitle() {
        const host = document.getElementById('weight-editor-container');
        const section = host && host.closest('.details-section');
        return section ? section.querySelector('.details-section-title') : null;
    }
    function sectionTitleOf(id) {
        const node = document.getElementById(id);
        const section = node && node.closest('.details-section');
        return section ? section.querySelector('.details-section-title') : null;
    }
    const DETAIL_FIELDS = [
        ['', () => document.getElementById('detail-subtitle'), 'this subject', 'after'],
        ['name', () => {
            const input = document.getElementById('edit-name');
            return input ? input.closest('.form-group') : null;
        }, 'the name', 'append'],
        ['level_type', () => {
            const select = document.getElementById('edit-level');
            return select ? select.closest('.form-group') : null;
        }, 'the level', 'append'],
        ['parent', () => sectionTitleOf('parents-list'), 'the parents', 'after'],
        ['relative_weight', weightTitle, 'the weight', 'after'],
        ['exam_weight', weightTitle, 'the published range', 'after'],
        ['children_weights', () => sectionTitleOf('children-list'), 'the children\'s weights', 'after'],
        ['aliases', () => document.getElementById('aliases-preview'), 'the other names', 'after']
    ];

    function available() {
        return typeof AssistantMark !== 'undefined' && typeof TreeState !== 'undefined';
    }

    /** Is there something on the page the student has typed and not applied? */
    function unsavedEdit() {
        if (typeof TreeState === 'undefined') return false;
        if (TreeState.editingNodeId !== null && TreeState.editingNodeId !== undefined) return true;
        const modal = document.getElementById('node-modal');
        if (modal && modal.classList.contains('active')) return true;
        if (typeof WeightEditorState !== 'undefined' && WeightEditorState.isPreviewMode) return true;
        const name = document.getElementById('edit-name');
        const node = TreeState.selectedNodeId ? TreeState.flatNodes.get(TreeState.selectedNodeId) : null;
        if (name && node && document.activeElement === name && name.value.trim() !== node.name) return true;
        return false;
    }

    const UNSAVED = 'Apply or cancel your own change first. Undo puts back only what the assistant changed, and only while nobody has changed it since.';

    function marksOf(nodeId) {
        return S.subject.get(Number(nodeId)) || [];
    }

    async function refresh() {
        if (!available()) return;
        const token = ++S.token;
        const subjectIds = Array.from(TreeState.flatNodes.keys());
        const edgeIds = [];
        TreeState.edgeToChild.forEach((child, edge) => {
            if (TreeState.flatNodes.has(child)) edgeIds.push(edge);
        });
        const dimensionIds = (TreeState.dimensions || []).map(d => d.id);
        const [subjects, edges, dimensions] = await Promise.all([
            AssistantMark.fetchMarks('subject', subjectIds),
            AssistantMark.fetchMarks('subject_edge', edgeIds),
            AssistantMark.fetchMarks('dimension', dimensionIds)
        ]);
        if (token !== S.token) return;
        const bySubject = AssistantMark.byTarget(subjects);
        edges.forEach(m => {
            const child = TreeState.edgeToChild.get(Number(m.target_id));
            if (child === undefined) return;
            if (!bySubject.has(child)) bySubject.set(child, []);
            bySubject.get(child).push(m);
        });
        S.subject = bySubject;
        S.dimension = AssistantMark.byTarget(dimensions);
        drawRows();
        drawDetails();
        drawDimension();
    }

    function mountOptions(mark, label) {
        return {
            fieldLabel: label,
            confirm: AssistantMark.confirmFor(mark),
            beforeUndo: () => (unsavedEdit() ? UNSAVED : null),
            onUndone: (result) => afterUndo(result),
            onRefused: (message) => {
                if (typeof Toast !== 'undefined') Toast.warning('Not undone', message);
            }
        };
    }

    /** The row of a subject's own appearance, not an "also here" one. */
    function rowOf(nodeId) {
        const rows = document.querySelectorAll(`#tree-container .tree-node[data-id="${Number(nodeId)}"]`);
        for (const row of rows) {
            const content = row.querySelector(':scope > .tree-node-content');
            if (content && !content.querySelector('.tree-node-alias-chip')) return row;
        }
        return null;
    }

    function drawRows() {
        if (!available()) return;
        const container = document.getElementById('tree-container');
        if (!container) return;
        AssistantMark.unmountAll(container, 'tree-row-');
        S.subject.forEach((marks, nodeId) => {
            const mark = AssistantMark.newest(marks);
            const row = rowOf(nodeId);
            const content = row && row.querySelector(':scope > .tree-node-content');
            if (!mark || !content) return;
            const node = TreeState.flatNodes.get(nodeId);
            const opts = mountOptions(mark, node ? node.name : 'this subject');
            opts.key = `tree-row-${nodeId}`;
            opts.where = 'after';
            AssistantMark.mount(content, mark, opts);
        });
    }

    function drawDetails() {
        if (!available()) return;
        const panel = document.getElementById('details-content');
        if (!panel) return;
        AssistantMark.unmountAll(panel, 'tree-detail-');
        const nodeId = TreeState.selectedNodeId;
        if (!nodeId || panel.classList.contains('hidden')) return;
        const latest = AssistantMark.latestByField(marksOf(nodeId));
        for (const [field, anchorOf, label, where] of DETAIL_FIELDS) {
            const mark = latest[field];
            if (!mark) continue;
            const anchor = anchorOf();
            if (!anchor) continue;
            const opts = mountOptions(mark, label);
            opts.key = `tree-detail-${field || 'whole'}`;
            opts.where = where;
            AssistantMark.mount(anchor, mark, opts);
        }
    }

    function drawDimension() {
        if (!available()) return;
        const info = document.getElementById('dimension-info');
        if (!info) return;
        AssistantMark.unmountAll(info, 'tree-dimension-');
        const id = TreeState.currentDimensionId;
        const mark = id ? AssistantMark.newest(S.dimension.get(Number(id)) || []) : null;
        if (!mark) return;
        const opts = mountOptions(mark, 'this axis');
        opts.key = `tree-dimension-${id}`;
        opts.where = 'append';
        AssistantMark.mount(info, mark, opts);
    }

    /**
     * The student edited `field` of a subject (or of an edge): clear its
     * marks, in the store and on the page. Resolves once the store has it,
     * so a reload that follows reads the marks without it.
     */
    async function edited(kind, id, field) {
        if (!available()) return;
        let nodeId = Number(id);
        if (kind === 'subject_edge') nodeId = TreeState.edgeToChild.get(Number(id));
        const keep = [];
        marksOf(nodeId).forEach(m => {
            const gone = m.target_kind === kind && Number(m.target_id) === Number(id)
                && (field === null || field === undefined || m.field === field || m.field === null);
            if (!gone) keep.push(m);
        });
        if (nodeId !== undefined) {
            if (keep.length) S.subject.set(nodeId, keep); else S.subject.delete(nodeId);
        }
        await AssistantMark.edited(kind, id, field);
        drawRows();
        drawDetails();
    }

    async function reloadEverything() {
        // #1295: one reload for an Undo and for a new change, which also
        // keeps the student's search (tree_editor.js).
        if (typeof reloadTreeKeepingView === 'function') {
            await reloadTreeKeepingView();
            return;
        }
        // An Undo or a new change can move weights on any axis, and undoing
        // an import can take an axis away: drop every cached tree, then let
        // the one mode function pick the load path (#899).
        const keepId = TreeState.selectedNodeId;
        // #1159 Wave 4: an assistant may add or remove levels, which the
        // Level field and Add Child read from this list.
        if (typeof loadHierarchyLevels === 'function') {
            try { await loadHierarchyLevels(); } catch (err) {
                console.warn('Could not read the levels again:', err);
            }
        }
        TreeState.dimensionHierarchies = {};
        if (typeof invalidateDimensionCache === 'function' && TreeState.currentDimensionId) {
            invalidateDimensionCache(TreeState.currentDimensionId);
        }
        if (typeof refreshDimensionModeAfterWrite === 'function') {
            await refreshDimensionModeAfterWrite({ preferDimensionId: TreeState.currentDimensionId });
        }
        if (keepId && TreeState.flatNodes.has(keepId)) {
            TreeState.selectedNodeId = keepId;
            if (typeof renderTree === 'function') renderTree();
            if (typeof showNodeDetails === 'function') showNodeDetails(keepId);
        }
    }

    async function afterUndo(result) {
        if (typeof Toast !== 'undefined') {
            Toast.success('Undone', (result && result.message) || 'The assistant\'s change was undone.');
        }
        await reloadEverything();
    }

    function listen() {
        if (typeof AssistantMark === 'undefined') return;
        AssistantMark.onApplied(['subject', 'subject_edge', 'dimension', 'hierarchy_level'], () => {
            if (!TreeState.isPageReady) return;
            if (unsavedEdit()) {
                if (typeof Toast !== 'undefined') {
                    Toast.info('The assistant changed your subjects',
                        'Your unsaved change is kept. Apply it, then reload to see the assistant\'s.');
                }
                return;
            }
            reloadEverything().catch(err => console.warn('Could not show the assistant\'s change:', err));
        });
    }

    window.TreeMarks = {
        refresh: refresh,
        drawRows: drawRows,
        drawDetails: drawDetails,
        drawDimension: drawDimension,
        edited: edited,
        unsavedEdit: unsavedEdit,
        listen: listen,
        // For scenarios: what was read.
        marksFor: (nodeId) => marksOf(nodeId).slice()
    };
})();
