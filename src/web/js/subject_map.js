/**
 * WIMI — the subject deep dive's graph view (#1007 Wave 4).
 *
 * The owner's decision 6 on #1007 reverses #14's "Do not draw a graph. A
 * list." for this one view, and comment 13652 records the agreed design.
 * Every interaction below is that design; none of it is this file's
 * invention, except the two readings marked INTERPRETATION, which were
 * agreed with the coordinator and are stated in the PR.
 *
 * - **Fixed bands, not force-directed.** Parents above the subject,
 *   children below, related subjects to either side: one that only points
 *   here (every relation incoming) on the left, everything else on the
 *   right. Positions come from the data's order and the card's width, so
 *   the same subject draws the same picture on every visit. Filters hide
 *   things in place and never move what is left.
 * - **1. A node's click or Enter opens that subject's deep dive**, a page
 *   navigation like the Recent Entries rows. The graph never re-centres in
 *   place.
 * - **2. A relation line's hover or focus shows its type and reason**, and
 *   its click opens the relation edit dialog (#1007 Wave 4b), the same one
 *   the list's Edit opens. INTERPRETATION: each line carries a small
 *   focusable handle at its midpoint, which is the line's keyboard
 *   equivalent.
 * - **3. Coupled with "Show as part of"**, both ways. INTERPRETATION: a
 *   parent node's own click navigates (point 1), so the choosing is done by
 *   a "Show as part of" toggle attached to each parent node, present only
 *   when the selector is (two or more parents). Changing the selector
 *   highlights that parent's line and presses its toggle.
 * - **4. A mistake count on each node**, by the deep dive's own counting
 *   rule (#898, primary only), computed server-side by
 *   `getSubjectNeighbourhood`. Nothing here counts anything.
 * - **5. Past 8 children**, the band shows 7 and a "+N more" node, which
 *   expands the rest in place.
 * - **6. One hop by default.** A related node's expand control draws that
 *   subject's own relations further out, faded.
 * - **7. Layer filters**: parents, children, related topics, and each
 *   relation type in use.
 * - **8. A "+" on the centre node** opens the existing "Link a related
 *   topic" dialog. There is no drag-to-link.
 *
 * Accessibility: every node and control is a real `<button>` with a name
 * stating its role ("Hypertension, parent, 12 mistakes"). The graph is one
 * Tab stop; arrow keys move to the nearest control in that direction,
 * which is between bands for Up/Down and along a band for Left/Right, and
 * Home returns to the subject. Motion is limited to a fade on expand, and
 * `prefers-reduced-motion` removes it. The relations list below stays the
 * text equivalent.
 *
 * Student text (names, reasons) is only ever written with `textContent` or
 * d3's `.text()`: a profile may be one somebody else made.
 */

(function () {
    'use strict';

    const CHILD_LIMIT = 8;          // past this, "+N more" (#1007 point 5)
    const NODE_H = 48;
    const GAP = 14;
    const BAND_GAP = 76;            // between a band and the subject
    const PAD = 12;

    function plural(n, one, many) {
        return `${n} ${n === 1 ? one : many}`;
    }

    function capitalise(text) {
        const t = String(text || '');
        return t.charAt(0).toUpperCase() + t.slice(1);
    }

    /** The bubble's words (assistant_mark.js), for a line an assistant drew. */
    const ASSISTANT_TEXT = 'Entered by the AI assistant';

    /** The label a relation is read with from `from`'s page, as the list does. */
    function readLabel(rel) {
        if (rel.relation_label) return rel.relation_label;
        return rel.direction === 'incoming' ? 'caused by' : 'leads to';
    }

    class SubjectMap {
        /**
         * @param {Object} options
         * @param {number} options.subjectId
         * @param {number|null} options.examContextId
         * @param {Function} options.onEditRelation - (relationId, opener)
         * @param {Function} options.onLink - (opener) opens "Link a related topic"
         * @param {Function} options.onChooseParent - (parentId|null)
         * @param {Function} [options.navigate] - (subjectId); defaults to
         *     a page navigation.
         */
        constructor(options) {
            this.subjectId = options.subjectId;
            this.examContextId = options.examContextId || null;
            this.onEditRelation = options.onEditRelation || (() => {});
            this.onLink = options.onLink || (() => {});
            this.onChooseParent = options.onChooseParent || (() => {});
            this.navigate = options.navigate || (id => {
                const exam = this.examContextId ? `&exam=${this.examContextId}` : '';
                window.location.href = `subject_deep_dive.html?subject=${id}${exam}`;
            });

            this.data = null;
            this.activeParentId = null;
            this.showAllChildren = false;
            this.expanded = new Map();      // subjectId -> relations[] (or null while loading)
            this.filters = { parents: true, children: true, related: true, types: {} };
            this.mount = null;
            this.root = null;
            this._focusKey = null;          // data-map-key of the roving stop
            this._resize = null;
            // #1117 Wave 4: relation ids an assistant made, set by the
            // relations panel; their handles say so (the list's bubble
            // carries the Undo).
            this.markedRelations = new Set();
        }

        // ------------------------------------------------------------ data

        async load(activeParentId) {
            this.activeParentId = activeParentId === undefined ? null : activeParentId;
            if (!window.api || !api.getSubjectNeighbourhood) {
                this.data = null;
                return;
            }
            try {
                this.data = await api.getSubjectNeighbourhood({
                    subjectId: this.subjectId,
                    examContextId: this.examContextId,
                    primaryParentId: this.activeParentId
                });
            } catch (err) {
                // A graph that cannot load is absent; the list still works.
                console.warn('Could not load the subject graph:', err);
                this.data = null;
            }
            // Expansions are of subjects that may no longer be related.
            if (this.data) {
                const related = new Set(this.data.relations.map(r => r.other_subject_id));
                for (const id of [...this.expanded.keys()]) {
                    if (!related.has(id)) this.expanded.delete(id);
                }
            }
        }

        /** Whether there is anything to draw (#14 decision 11, narrowed). */
        hasNeighbours() {
            const d = this.data;
            return !!d && (d.parents.length + d.children.length + d.relations.length) > 0;
        }

        // ---------------------------------------------------------- mount

        /** Draw into `mount`, which the relations card provides. */
        attach(mount) {
            if (this._resize) {
                this._resize.disconnect();
                this._resize = null;
            }
            this.mount = mount;
            if (!mount || !this.hasNeighbours()) return;
            mount.textContent = '';

            const wrap = document.createElement('div');
            wrap.className = 'subject-map';
            wrap.setAttribute('data-testid', 'deep-dive-map');

            wrap.appendChild(this._buildFilters());

            const root = document.createElement('div');
            root.className = 'subject-map-canvas';
            root.setAttribute('role', 'group');
            root.setAttribute('aria-label',
                'Graph of this subject\'s parents, children and related topics. '
                + 'Arrow keys move between them; the list below has the same '
                + 'relations as text.');
            root.setAttribute('data-testid', 'deep-dive-map-canvas');
            root.addEventListener('keydown', e => this._onKeydown(e));
            root.addEventListener('focusin', e => {
                const key = e.target && e.target.getAttribute
                    ? e.target.getAttribute('data-map-key') : null;
                if (key) this._setRoving(key);
            });
            wrap.appendChild(root);
            this.root = root;

            const tip = document.createElement('div');
            tip.className = 'subject-map-tip';
            tip.setAttribute('role', 'tooltip');
            tip.setAttribute('data-testid', 'deep-dive-map-tooltip');
            tip.id = 'subjectMapTip';
            tip.hidden = true;
            tip.addEventListener('mouseenter', () => this._keepTip());
            tip.addEventListener('mouseleave', () => this._hideTipSoon());
            root.appendChild(tip);
            this.tip = tip;

            // Announcements (an expansion with nothing to show). Never
            // hidden: writing its text is the change (#127's rule).
            const status = document.createElement('p');
            status.className = 'subject-map-status';
            status.setAttribute('role', 'status');
            status.setAttribute('data-testid', 'deep-dive-map-status');
            wrap.appendChild(status);
            this.status = status;

            mount.appendChild(wrap);
            this.draw();

            if (typeof ResizeObserver !== 'undefined') {
                let lastWidth = root.clientWidth;
                this._resize = new ResizeObserver(() => {
                    if (root.isConnected && root.clientWidth !== lastWidth) {
                        lastWidth = root.clientWidth;
                        this.draw();
                    }
                });
                this._resize.observe(root);
            }
        }

        /** Called by the deep dive when "Show as part of" changes. */
        setActiveParent(parentId) {
            this.activeParentId = parentId === undefined ? null : parentId;
            if (this.root && this.root.isConnected) this.draw();
        }

        // ---------------------------------------------------------- filters

        _buildFilters() {
            const box = document.createElement('fieldset');
            box.className = 'subject-map-filters';
            box.setAttribute('data-testid', 'deep-dive-map-filters');
            const legend = document.createElement('legend');
            legend.textContent = 'Show in the graph';
            box.appendChild(legend);

            const add = (key, text, checked, onChange) => {
                const label = document.createElement('label');
                label.className = 'subject-map-filter';
                const input = document.createElement('input');
                input.type = 'checkbox';
                input.checked = checked;
                input.setAttribute('data-testid', `deep-dive-map-filter-${key}`);
                input.addEventListener('change', () => {
                    onChange(input.checked);
                    this.draw();
                });
                label.append(input, ' ', text);
                box.appendChild(label);
            };
            const d = this.data;
            if (d.parents.length) {
                add('parents', 'Parents', this.filters.parents,
                    v => { this.filters.parents = v; });
            }
            if (d.children.length) {
                add('children', 'Children', this.filters.children,
                    v => { this.filters.children = v; });
            }
            if (d.relations.length) {
                add('related', 'Related topics', this.filters.related,
                    v => { this.filters.related = v; });
                d.relation_types.forEach(t => {
                    const key = t.relation_type_id === null ? 'none' : String(t.relation_type_id);
                    if (!(key in this.filters.types)) this.filters.types[key] = true;
                    add(`type-${key}`,
                        t.relation_type_id === null ? 'No type' : capitalise(t.label),
                        this.filters.types[key],
                        v => { this.filters.types[key] = v; });
                });
            }
            return box;
        }

        _typeShown(rel) {
            const key = rel.relation_type_id === null || rel.relation_type_id === undefined
                ? 'none' : String(rel.relation_type_id);
            return this.filters.types[key] !== false;
        }

        // ------------------------------------------------------------ layout

        /**
         * Every position, from the data, the state and the width alone.
         * Nothing reads the previous layout, which is what keeps a visit
         * identical to the last one.
         */
        _layout(width) {
            const d = this.data;
            const nodeW = Math.max(96, Math.min(150, width * 0.18 - 8));
            const perRow = Math.max(1, Math.floor((width - PAD * 2 + GAP) / (nodeW + GAP)));
            const cx = width / 2;
            // Five columns: second hop, related, the subject, related, second
            // hop. The related columns sit well clear of the subject so a
            // relation line is long enough to read and to find.
            const COLS = [0.09, 0.27, 0.5, 0.73, 0.91];
            const colX = i => width * COLS[i];

            const rowOf = (items, top) => {
                const out = [];
                items.forEach((item, i) => {
                    const row = Math.floor(i / perRow);
                    const inRow = Math.min(perRow, items.length - row * perRow);
                    const k = i - row * perRow;
                    const x = cx + (k - (inRow - 1) / 2) * (nodeW + GAP);
                    out.push({ ...item, x, y: top + row * (NODE_H + GAP) + NODE_H / 2 });
                });
                const rows = Math.ceil(items.length / perRow);
                return { nodes: out, height: rows ? rows * (NODE_H + GAP) - GAP : 0 };
            };

            // Parents. With two or more, each carries a "Show as part of"
            // toggle ABOVE it, so the line down to the subject never
            // crosses one.
            const toggles = d.parents.length >= 2 ? 28 : 0;
            const parentItems = d.parents.map(p => ({
                kind: 'parent', key: `parent-${p.subject_id}`, ...p }));
            const parents = rowOf(parentItems, PAD + toggles);
            const parentsBottom = parents.height ? PAD + toggles + parents.height : 0;

            // Related subjects, one node per other subject.
            const bySubject = new Map();
            d.relations.forEach(rel => {
                if (!bySubject.has(rel.other_subject_id)) {
                    bySubject.set(rel.other_subject_id, {
                        subject_id: rel.other_subject_id,
                        name: rel.other_subject_name,
                        mistake_count: rel.mistake_count,
                        other_dimension_name: rel.other_dimension_name,
                        relations: []
                    });
                }
                bySubject.get(rel.other_subject_id).relations.push(rel);
            });
            const left = [], right = [];
            [...bySubject.values()].forEach(node => {
                const allIncoming = node.relations.every(r => r.direction === 'incoming');
                (allIncoming ? left : right).push(node);
            });

            // Second-hop groups, laid out per side so they never overlap.
            const hopGroups = { left: [], right: [] };
            const stackHeight = n => n ? n * (NODE_H + GAP) - GAP : 0;

            // The middle region is as tall as its tallest column.
            const sideRows = Math.max(left.length, right.length, 1);
            let middleH = Math.max(NODE_H, stackHeight(sideRows));
            const hops = side => (side === 'left' ? left : right)
                .filter(n => this.expanded.has(n.subject_id))
                .map(n => ({ anchor: n, rels: this._hopRelations(n.subject_id) }));
            ['left', 'right'].forEach(side => {
                const total = hops(side).reduce((s, g) => s + Math.max(1, g.rels.length), 0);
                middleH = Math.max(middleH, stackHeight(total) + GAP);
            });

            const centreY = (parentsBottom ? parentsBottom + BAND_GAP : PAD) + middleH / 2;
            const centre = {
                kind: 'centre', key: 'centre', ...d.subject, x: cx, y: centreY
            };
            const column = (nodes, x, kind) => nodes.map((n, i) => ({
                kind, key: `related-${n.subject_id}`, ...n, x,
                y: centreY + (i - (nodes.length - 1) / 2) * (NODE_H + GAP)
            }));
            const related = [
                ...column(left, colX(1), 'related'),
                ...column(right, colX(3), 'related')
            ];
            related.forEach(n => { n.side = n.x < cx ? 'left' : 'right'; });

            // Hop nodes: each group centred on its anchor, pushed down past
            // the group above it.
            const hopNodes = [];
            ['left', 'right'].forEach(side => {
                let floor = -Infinity;
                related.filter(n => n.side === side && this.expanded.has(n.subject_id))
                    .forEach(anchor => {
                        const rels = this._hopRelations(anchor.subject_id);
                        const h = stackHeight(Math.max(1, rels.length));
                        let top = Math.max(anchor.y - h / 2, floor);
                        rels.forEach((rel, i) => {
                            hopNodes.push({
                                kind: 'hop', key: `hop-${anchor.subject_id}-${rel.relation_id}`,
                                subject_id: rel.other_subject_id,
                                name: rel.other_subject_name,
                                mistake_count: rel.mistake_count,
                                other_dimension_name: rel.other_dimension_name,
                                via: anchor, rel,
                                x: colX(side === 'left' ? 0 : 4),
                                y: top + i * (NODE_H + GAP) + NODE_H / 2
                            });
                        });
                        floor = top + h + GAP;
                    });
            });

            // Children, with "+N more" past the limit.
            let childItems = d.children.map(c => ({
                kind: 'child', key: `child-${c.subject_id}`, ...c }));
            let more = null;
            if (!this.showAllChildren && childItems.length > CHILD_LIMIT) {
                const hidden = childItems.length - (CHILD_LIMIT - 1);
                childItems = childItems.slice(0, CHILD_LIMIT - 1);
                more = { kind: 'more', key: 'more-children', hidden };
                childItems.push(more);
            }
            const childTop = centreY + middleH / 2 + BAND_GAP;
            const children = rowOf(childItems, childTop);

            const bottom = children.height
                ? childTop + children.height
                : Math.max(centreY + middleH / 2, ...hopNodes.map(n => n.y + NODE_H / 2));
            return {
                width, nodeW, height: Math.ceil(bottom + PAD),
                centre, parents: parents.nodes, related, hopNodes,
                children: children.nodes
            };
        }

        _hopRelations(subjectId) {
            const rels = this.expanded.get(subjectId) || [];
            // The subject's own relation back to the centre is already drawn.
            return rels.filter(r => r.other_subject_id !== this.subjectId);
        }

        // -------------------------------------------------------------- draw

        draw() {
            const root = this.root;
            if (!root || !this.data) return;
            const hadFocus = root.contains(document.activeElement);
            const width = Math.max(480, root.clientWidth || 960);
            const L = this._layout(width);
            this._lastLayout = L;
            const nodeW = L.nodeW;

            // Clear everything but the tooltip.
            [...root.children].forEach(el => { if (el !== this.tip) el.remove(); });
            root.style.height = `${L.height}px`;
            this._hideTip();

            const svg = d3.select(root).insert('svg', ':first-child')
                .attr('class', 'subject-map-lines')
                .attr('width', width).attr('height', L.height)
                .attr('aria-hidden', 'true');
            const defs = svg.append('defs');
            [['arrow', 'subject-map-arrow'], ['arrow-faded', 'subject-map-arrow subject-map-arrow--faded']]
                .forEach(([id, cls]) => {
                    defs.append('marker').attr('id', `subjectMap-${id}`)
                        .attr('viewBox', '0 0 10 10').attr('refX', 9).attr('refY', 5)
                        .attr('markerWidth', 7).attr('markerHeight', 7)
                        .attr('orient', 'auto-start-reverse')
                        .append('path').attr('d', 'M0,0 L10,5 L0,10 z').attr('class', cls);
                });

            const show = {
                parents: this.filters.parents,
                children: this.filters.children,
                related: this.filters.related
            };
            const controls = [];   // every focusable thing, for the arrow keys

            // ---- structural lines
            const top = n => n.y - NODE_H / 2, bottom = n => n.y + NODE_H / 2;
            if (show.parents) {
                L.parents.forEach(p => {
                    svg.append('line')
                        .attr('class', 'subject-map-line subject-map-line--parent'
                            + (p.subject_id === this.activeParentId ? ' subject-map-line--active' : ''))
                        .attr('data-testid', `deep-dive-map-parent-line-${p.subject_id}`)
                        .attr('x1', p.x).attr('y1', bottom(p))
                        .attr('x2', L.centre.x).attr('y2', top(L.centre));
                });
            }
            if (show.children && L.children.length) {
                // A trunk to a bus over the band. One row gets a drop to
                // each child; more than one row gets rails down the band's
                // sides instead, because a drop to a second-row child would
                // run through the first-row child above it and read as that
                // child's child.
                const xs = L.children.map(c => c.x);
                const ys = L.children.map(c => c.y);
                const busY = Math.min(...ys) - NODE_H / 2 - 20;
                const multiRow = Math.max(...ys) - Math.min(...ys) > 1;
                const left = Math.min(...xs) - (multiRow ? nodeW / 2 + 10 : 0);
                const right = Math.max(...xs) + (multiRow ? nodeW / 2 + 10 : 0);
                const lines = [[L.centre.x, bottom(L.centre), L.centre.x, busY],
                               [left, busY, right, busY]];
                if (multiRow) {
                    const floor = Math.max(...ys) + NODE_H / 2;
                    lines.push([left, busY, left, floor], [right, busY, right, floor],
                               [left, floor, left + 8, floor], [right, floor, right - 8, floor]);
                } else {
                    L.children.forEach(c => lines.push([c.x, busY, c.x, top(c)]));
                }
                lines.forEach(([x1, y1, x2, y2]) => {
                    svg.append('line')
                        .attr('class', 'subject-map-line subject-map-line--child')
                        .attr('x1', x1).attr('y1', y1).attr('x2', x2).attr('y2', y2);
                });
            }

            // ---- relation lines, with handles
            const handles = [];
            if (show.related) {
                L.related.forEach(node => {
                    const visible = node.relations.filter(r => this._typeShown(r));
                    node.visible = visible.length > 0;
                    visible.forEach((rel, i) => {
                        const spread = (i - (visible.length - 1) / 2) * 22;
                        const toLeft = node.x < L.centre.x;
                        const x1 = L.centre.x + (toLeft ? -nodeW / 2 : nodeW / 2);
                        const x2 = node.x + (toLeft ? nodeW / 2 : -nodeW / 2);
                        const y1 = L.centre.y, y2 = node.y;
                        const mx = (x1 + x2) / 2, my = (y1 + y2) / 2 + spread;
                        const d = `M${x1},${y1} Q${mx},${2 * my - (y1 + y2) / 2} ${x2},${y2}`;
                        const outgoing = rel.direction === 'outgoing';
                        const incoming = rel.direction === 'incoming';
                        svg.append('path')
                            .attr('class', 'subject-map-line subject-map-line--relation')
                            .attr('data-testid', `deep-dive-map-line-${rel.relation_id}`)
                            .attr('d', d)
                            .attr('marker-end', outgoing ? 'url(#subjectMap-arrow)' : null)
                            .attr('marker-start', incoming ? 'url(#subjectMap-arrow)' : null);
                        // The wide, invisible stroke a pointer can find.
                        svg.append('path')
                            .attr('class', 'subject-map-hit')
                            .attr('data-testid', `deep-dive-map-line-hit-${rel.relation_id}`)
                            .attr('d', d)
                            .on('mouseenter', () => this._showTip(rel, mx, my))
                            .on('mouseleave', () => this._hideTipSoon())
                            .on('click', () => this.onEditRelation(
                                rel.relation_id,
                                root.querySelector(`[data-testid="deep-dive-map-line-handle-${rel.relation_id}"]`)));
                        handles.push({ rel, node, x: mx, y: my });
                    });
                });
                L.hopNodes.forEach(h => {
                    h.visible = this._typeShown(h.rel) && h.via.visible !== false;
                    if (!h.visible) return;
                    const toLeft = h.x < h.via.x;
                    const x1 = h.via.x + (toLeft ? -nodeW / 2 : nodeW / 2);
                    const x2 = h.x + (toLeft ? nodeW / 2 : -nodeW / 2);
                    svg.append('line')
                        .attr('class', 'subject-map-line subject-map-line--hop')
                        .attr('x1', x1).attr('y1', h.via.y).attr('x2', x2).attr('y2', h.y)
                        .attr('marker-end', h.rel.direction === 'outgoing' ? 'url(#subjectMap-arrow-faded)' : null)
                        .attr('marker-start', h.rel.direction === 'incoming' ? 'url(#subjectMap-arrow-faded)' : null);
                });
            }

            // ---- nodes and their controls
            const place = (el, x, y, w, h) => {
                el.style.left = `${x - w / 2}px`;
                el.style.top = `${y - h / 2}px`;
                el.style.width = `${w}px`;
                el.style.height = `${h}px`;
                el.dataset.x = String(Math.round(x));
                el.dataset.y = String(Math.round(y));
            };
            const button = (key, testid, cls) => {
                const b = document.createElement('button');
                b.type = 'button';
                b.className = cls;
                b.tabIndex = -1;
                b.setAttribute('data-map-key', key);
                b.setAttribute('data-testid', testid);
                root.appendChild(b);
                controls.push(b);
                return b;
            };
            const nodeButton = (n, testid, roleText, extraCls = '', navigates = true) => {
                const b = button(n.key, testid, `subject-map-node subject-map-node--${n.kind} ${extraCls}`);
                const name = document.createElement('span');
                name.className = 'subject-map-name';
                name.textContent = n.name;
                const meta = document.createElement('span');
                meta.className = 'subject-map-meta';
                meta.textContent = plural(n.mistake_count, 'mistake', 'mistakes')
                    + (n.other_dimension_name ? ` · ${n.other_dimension_name}` : '');
                b.append(name, meta);
                b.title = n.name;
                b.setAttribute('aria-label',
                    `${n.name}, ${roleText}, ${plural(n.mistake_count, 'mistake', 'mistakes')}`
                    + (n.other_dimension_name ? `, in ${n.other_dimension_name}` : ''));
                place(b, n.x, n.y, nodeW, NODE_H);
                if (navigates) {
                    b.addEventListener('click', () => this.navigate(n.subject_id));
                }
                return b;
            };

            // Centre, and its "+".
            // The page IS this subject, so its own node opens nothing: it is
            // announced as the current page and as unavailable, rather than
            // being a button that does nothing when pressed (#174).
            const centre = nodeButton(L.centre, 'deep-dive-map-node-centre',
                'this subject', '', false);
            centre.setAttribute('aria-current', 'page');
            centre.setAttribute('aria-disabled', 'true');
            const plus = button('link', 'deep-dive-map-link', 'subject-map-link');
            // Visibly "+ Link", so it cannot be mistaken for a related
            // node's expand "+".
            plus.textContent = '+ Link';
            plus.title = 'Link a related topic';
            plus.setAttribute('aria-label', 'Link a related topic');
            place(plus, L.centre.x - nodeW / 2 + 4, L.centre.y - NODE_H / 2 - 4, 56, 24);
            plus.addEventListener('click', () => this.onLink(plus));

            if (show.parents) {
                L.parents.forEach(p => {
                    nodeButton(p, `deep-dive-map-node-parent-${p.subject_id}`, 'parent');
                    if (this.data.parents.length >= 2) {
                        const pressed = p.subject_id === this.activeParentId;
                        const t = button(`context-${p.subject_id}`,
                            `deep-dive-map-context-${p.subject_id}`, 'subject-map-context');
                        t.textContent = 'Show as part of';
                        t.setAttribute('aria-label', `Show as part of ${p.name}`);
                        t.setAttribute('aria-pressed', String(pressed));
                        const tw = Math.min(nodeW, 120);
                        place(t, p.x, p.y - NODE_H / 2 - 14, tw, 22);
                        t.addEventListener('click', () => {
                            this.onChooseParent(pressed ? null : p.subject_id, t);
                        });
                    }
                });
            }

            if (show.related) {
                L.related.forEach(n => {
                    if (!n.visible) return;
                    const labels = n.relations.map(r => readLabel(r)).join('; ');
                    nodeButton(n, `deep-dive-map-node-related-${n.subject_id}`,
                        `related: ${labels}`);
                    const open = this.expanded.has(n.subject_id);
                    const ex = button(`expand-${n.subject_id}`,
                        `deep-dive-map-expand-${n.subject_id}`, 'subject-map-expand');
                    ex.textContent = open ? '−' : '+';
                    ex.setAttribute('aria-expanded', String(open));
                    ex.setAttribute('aria-label',
                        `${open ? 'Hide' : 'Show'} ${n.name}'s related topics`);
                    ex.title = ex.getAttribute('aria-label');
                    const outer = n.x < L.centre.x ? -1 : 1;
                    place(ex, n.x + outer * (nodeW / 2), n.y - NODE_H / 2, 22, 22);
                    ex.addEventListener('click', () => this._toggleExpand(n, ex));
                });
                L.hopNodes.forEach(h => {
                    if (!h.visible) return;
                    nodeButton(h, `deep-dive-map-node-hop-${h.via.subject_id}-${h.subject_id}`,
                        `related to ${h.via.name}: ${readLabel(h.rel)}`, 'subject-map-node--faded');
                });
                handles.forEach(({ rel, node, x, y }) => {
                    const hd = button(`line-${rel.relation_id}`,
                        `deep-dive-map-line-handle-${rel.relation_id}`, 'subject-map-handle');
                    const sentence = `${capitalise(readLabel(rel))} ${node.name}`;
                    const byAssistant = this.markedRelations.has(rel.relation_id);
                    hd.setAttribute('aria-label',
                        `Edit relation: ${sentence}. Reason: ${rel.reason}`
                        + (byAssistant ? `. ${ASSISTANT_TEXT}` : ''));
                    if (byAssistant) {
                        hd.classList.add('subject-map-handle--assistant');
                        hd.setAttribute('data-assistant', 'true');
                    }
                    place(hd, x, y, 16, 16);
                    hd.addEventListener('mouseenter', () => this._showTip(rel, x, y));
                    hd.addEventListener('mouseleave', () => this._hideTipSoon());
                    hd.addEventListener('focus', () => this._showTip(rel, x, y));
                    hd.addEventListener('blur', () => this._hideTip());
                    hd.addEventListener('keydown', e => {
                        if (e.key === 'Escape' && !this.tip.hidden) {
                            e.stopPropagation();
                            this._hideTip();
                        }
                    });
                    hd.addEventListener('click', () => this.onEditRelation(rel.relation_id, hd));
                });
            }

            if (show.children) {
                L.children.forEach(c => {
                    if (c.kind === 'more') {
                        const m = button('more-children', 'deep-dive-map-more-children',
                            'subject-map-node subject-map-node--more');
                        m.textContent = `+${c.hidden} more`;
                        m.setAttribute('aria-label', `Show ${plural(c.hidden, 'more child', 'more children')}`);
                        place(m, c.x, c.y, nodeW, NODE_H);
                        m.addEventListener('click', () => {
                            this.showAllChildren = true;
                            this._focusKey = `child-${this.data.children[CHILD_LIMIT - 1].subject_id}`;
                            this.draw();
                            this._focusRoving();
                        });
                        return;
                    }
                    nodeButton(c, `deep-dive-map-node-child-${c.subject_id}`, 'child');
                });
            }

            this.controls = controls.filter(c => c.isConnected);
            if (!this.controls.some(c => c.getAttribute('data-map-key') === this._focusKey)) {
                this._focusKey = 'centre';
            }
            this._applyRoving();
            if (hadFocus) this._focusRoving();
        }

        // ---------------------------------------------------- expand (6)

        async _toggleExpand(node, control) {
            const id = node.subject_id;
            this._focusKey = `expand-${id}`;
            if (this.expanded.has(id)) {
                this.expanded.delete(id);
                this.draw();
                this._focusRoving();
                return;
            }
            let rels = [];
            try {
                const hop = await api.getSubjectNeighbourhood({
                    subjectId: id, examContextId: this.examContextId, relationsOnly: true
                });
                rels = (hop && hop.relations) || [];
            } catch (err) {
                console.warn('Could not expand the related topic:', err);
            }
            this.expanded.set(id, rels);
            this.draw();
            this._focusRoving();
            const shown = this._hopRelations(id).length;
            this.status.textContent = shown
                ? `Showing ${plural(shown, 'topic', 'topics')} related to ${node.name}.`
                : `${node.name} has no other related topics.`;
        }

        // ---------------------------------------------------------- tooltip

        _showTip(rel, x, y) {
            clearTimeout(this._tipTimer);
            const tip = this.tip;
            tip.textContent = '';
            const head = document.createElement('strong');
            head.className = 'subject-map-tip-type';
            head.textContent = `${capitalise(readLabel(rel))} ${rel.other_subject_name}`;
            const reason = document.createElement('span');
            reason.className = 'subject-map-tip-reason';
            reason.textContent = rel.reason;
            tip.append(head, reason);
            if (this.markedRelations.has(rel.relation_id)) {
                const by = document.createElement('span');
                by.className = 'subject-map-tip-assistant';
                by.setAttribute('data-testid', 'deep-dive-map-tip-assistant');
                by.textContent = ASSISTANT_TEXT;
                tip.appendChild(by);
            }
            tip.hidden = false;
            const w = this.root.clientWidth;
            const tw = Math.min(280, w - 16);
            tip.style.width = `${tw}px`;
            tip.style.left = `${Math.max(8, Math.min(w - tw - 8, x - tw / 2))}px`;
            tip.style.top = `${y + 14}px`;
        }

        _keepTip() { clearTimeout(this._tipTimer); }

        _hideTipSoon() {
            clearTimeout(this._tipTimer);
            this._tipTimer = setTimeout(() => this._hideTip(), 200);
        }

        _hideTip() {
            clearTimeout(this._tipTimer);
            if (this.tip) this.tip.hidden = true;
        }

        // -------------------------------------------------------- keyboard

        _setRoving(key) {
            this._focusKey = key;
            this._applyRoving();
        }

        _applyRoving() {
            (this.controls || []).forEach(c => {
                c.tabIndex = c.getAttribute('data-map-key') === this._focusKey ? 0 : -1;
            });
        }

        _focusRoving() {
            const el = (this.controls || []).find(
                c => c.getAttribute('data-map-key') === this._focusKey);
            if (el) el.focus();
        }

        /**
         * Spatial: the nearest control in the arrow's direction, scored by
         * distance along the axis plus twice the drift off it, so Left and
         * Right stay in a band and Up and Down cross to the next one.
         */
        _onKeydown(e) {
            const dirs = {
                ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1]
            };
            if (e.key === 'Home') {
                e.preventDefault();
                this._setRoving('centre');
                this._focusRoving();
                return;
            }
            const dir = dirs[e.key];
            if (!dir) return;
            const from = e.target;
            if (!from || !from.getAttribute || !from.getAttribute('data-map-key')) return;
            e.preventDefault();
            const fx = +from.dataset.x, fy = +from.dataset.y;
            let best = null, bestScore = Infinity;
            (this.controls || []).forEach(c => {
                if (c === from) return;
                const dx = +c.dataset.x - fx, dy = +c.dataset.y - fy;
                const along = dx * dir[0] + dy * dir[1];
                if (along <= 0) return;
                const across = Math.abs(dx * dir[1] - dy * dir[0]);
                const score = along + 2 * across;
                if (score < bestScore) { bestScore = score; best = c; }
            });
            if (best) {
                this._setRoving(best.getAttribute('data-map-key'));
                best.focus();
            }
        }
    }

    window.SubjectMap = SubjectMap;
})();
