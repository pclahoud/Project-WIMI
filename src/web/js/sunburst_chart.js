/**
 * WIMI Sunburst Chart Component
 * D3.js-based hierarchical visualization for subject mistake distribution
 * Phase 6 - Analytics Dashboard Enhancement
 *
 * Labels (2026-11-28, owner's screenshot of an unreadable dark-theme chart).
 * A label is drawn only when the subject's WHOLE name fits inside its own
 * arc, on one line or wrapped onto two, set straight along the arc's
 * tangent and always upright. Anything that does not fit gets no label,
 * never a cut-down one: "Sjögren synd…" names nothing. Every arc, labelled
 * or not, is reachable by name: pointing at it or tabbing to it fills the
 * readout under the chart with its full path and count, and each arc
 * carries that text as its accessible name.
 *
 * The rule that made the old labels escape: a label was set RADIALLY and cut
 * to a length chosen from the arc's ANGLE, while the room a radial label has
 * is the ring's THICKNESS. A wide root arc therefore got a 45-character label
 * in a 50px ring, and it ran across the centre and out past the outer ring.
 * Fitting is now a geometric test on the label's own box (see _fits), so a
 * label cannot leave its arc whatever the names, the depth or the size preset.
 */

// Label type. Chart text is outside #308's floor pass (CHART_MODULES in
// tests/test_text_size_floor.py); 12px is that floor anyway.
const SUNBURST_LABEL_PX = 12;
const SUNBURST_LINE_HEIGHT = 1.15;
// A name may wrap onto at most this many lines.
const SUNBURST_MAX_LINES = 3;
// Clear space between a label and its arc's edges, in px.
const SUNBURST_LABEL_INSET = 3;
// Rings drawn at once; deeper subjects are reached by zooming.
const SUNBURST_MAX_DEPTH = 3;

class SunburstChart {
    constructor(containerId, options = {}) {
        this.containerId = containerId;
        this.container = document.getElementById(containerId);

        // Default options
        this.options = {
            width: options.width || 340,
            height: options.height || 340,
            innerRadiusRatio: options.innerRadiusRatio || 0.35,
            colors: options.colors || [
                '#ef4444', // Red
                '#f59e0b', // Orange
                '#10b981', // Green
                '#0ea5e9', // Blue
                '#8b5cf6', // Purple
                '#ec4899', // Pink
                '#14b8a6', // Teal
                '#f97316', // Orange bright
                '#6366f1', // Indigo
                '#84cc16'  // Lime
            ],
            onSegmentClick: options.onSegmentClick || null,
            onSegmentHover: options.onSegmentHover || null,
            centerLabelId: options.centerLabelId || 'totalEntriesCenter',
            centerTextId: options.centerTextId || 'centerSubjectName',
            breadcrumbId: options.breadcrumbId || 'sunburstBreadcrumb',
            readoutId: options.readoutId || 'sunburstReadout'
        };

        this.svg = null;
        this.root = null;
        this.currentRoot = null;
        this.drawnRoot = null;
        this.arc = null;
        this.colorScale = null;
        this.totalMistakes = 0;
        // Number of distinct entries behind the whole chart, when the
        // payload carries one. The arcs are per-parent rollups and a
        // shared subject counts under each of its parents, so their sum
        // is larger than this by design (issue #6) — the centre says how
        // many entries there are, not how many arc-slots they occupy.
        // Null means "the payload didn't say", and the centre falls back
        // to the summed value the chart draws.
        this.distinctTotal = null;
        // The arc that last had keyboard focus, so a zoom can put focus
        // back into the chart rather than dropping it to <body>.
        this._refocusAfterDraw = false;

        this._init();
    }

    _init() {
        // Clear existing content
        this.container.innerHTML = '';

        const { width, height } = this.options;
        const radius = Math.min(width, height) / 2;
        this.radius = radius;
        this.holeRadius = radius * this.options.innerRadiusRatio;

        // Create SVG. The type is the page's own (--font-family, through
        // inheritance): a fixed "sans-serif" here set the chart's labels in a
        // different face from the centre readout drawn over it.
        this.svg = d3.select(`#${this.containerId}`)
            .append('svg')
            .attr('class', 'sunburst-svg')
            .attr('width', width)
            .attr('height', height)
            .attr('viewBox', [-width / 2, -height / 2, width, height])
            .attr('role', 'group')
            .attr('aria-label', 'Subjects by entries. Use the arrow keys to move between segments '
                + 'and Enter to zoom into one.');

        // The centre readout sits in the hole; it may be no wider than the
        // hole allows, or it would spill onto the first ring.
        const centre = this.container.parentElement
            && this.container.parentElement.querySelector('.sunburst-center-label');
        if (centre) {
            centre.style.setProperty('--sunburst-hole-diameter', `${Math.round(this.holeRadius * 2)}px`);
        }

        // Create arc generator. Ring radii come from the DRAWN depth, so the
        // first ring starts at the hole's edge and the third ends at the
        // chart's radius however deep the subject tree is (_ringRadii).
        this.arc = d3.arc()
            .startAngle(d => d.x0)
            .endAngle(d => d.x1)
            .padAngle(d => Math.min((d.x1 - d.x0) / 2, 0.005))
            .padRadius(this.holeRadius)
            .innerRadius(d => this._ringRadii(d)[0])
            .outerRadius(d => this._ringRadii(d)[1]);

        // Create color scale
        this.colorScale = d3.scaleOrdinal(this.options.colors);
    }

    /**
     * [inner, outer] radius of the ring a node is drawn in.
     *
     * d3.partition spreads the whole tree's height across the radius, so a
     * subject tree five levels deep put the third ring at 4/6 of it and left
     * a third of the chart empty, and the root's own (undrawn) slot made the
     * hole bigger than innerRadiusRatio said. The rings drawn are what share
     * the radius now.
     */
    _ringRadii(d) {
        const rings = Math.max(1, Math.min(this._drawnHeight || 1, SUNBURST_MAX_DEPTH));
        const width = (this.radius - this.holeRadius) / rings;
        const inner = this.holeRadius + (d.depth - 1) * width;
        return [inner, inner + width - 1];
    }

    /**
     * Render the sunburst chart with hierarchical data
     * @param {Object} data - Hierarchical data with name, value, and children properties
     */
    render(data) {
        if (!data || !data.children || data.children.length === 0) {
            this._renderEmptyState();
            return;
        }

        // Compute total mistakes
        this.totalMistakes = data.value || 0;
        this.distinctTotal = Number.isFinite(data.distinct_entries)
            ? data.distinct_entries
            : null;

        this.root = this._layout(data);
        this.currentRoot = this.root;
        this._draw(this.root);

        // Update center label
        this._updateCenterLabel(this.root);

        // Update breadcrumb
        this._updateBreadcrumb(this.root);
    }

    _layout(data) {
        const root = d3.hierarchy(data)
            .sum(d => {
                // For leaf nodes, use the direct_mistakes value
                // For parent nodes, the value is calculated by d3.hierarchy.sum()
                if (!d.children || d.children.length === 0) {
                    return d.direct_mistakes || d.value || 0;
                }
                return d.direct_mistakes || 0;
            })
            .sort((a, b) => b.value - a.value);
        d3.partition().size([2 * Math.PI, 1])(root);
        return root;
    }

    /**
     * Draw the arcs and labels for `root` (the whole chart, or a zoomed-in
     * subject). One path for both, so a zoomed view cannot drift from the
     * first one -- it used to be a copy of it.
     */
    _draw(root) {
        this.svg.selectAll('*').remove();
        this.drawnRoot = root;
        this._drawnHeight = root.height;

        const nodes = root.descendants()
            .filter(d => d.depth <= SUNBURST_MAX_DEPTH && d.depth > 0);
        this._drawnNodes = nodes;

        const arcs = this.svg.append('g')
            .attr('class', 'sunburst-arcs')
            .selectAll('path')
            .data(nodes)
            .join('path')
            .attr('class', 'sunburst-arc')
            .attr('data-testid', d => `analytics-sunburst-arc-${d.data.id}`)
            .attr('fill', d => this._getColor(d))
            .attr('fill-opacity', d => this._getOpacity(d))
            .attr('d', this.arc)
            .attr('role', 'button')
            .attr('aria-label', d => this._describe(d))
            .attr('tabindex', (d, i) => (i === 0 ? 0 : -1))
            .on('click', (event, d) => this._handleClick(event, d))
            .on('mouseenter', (event, d) => this._handleMouseEnter(event, d))
            .on('mouseleave', (event, d) => this._handleMouseLeave(event, d))
            .on('focus', (event, d) => this._activate(event.currentTarget, d))
            .on('blur', (event, d) => this._deactivate(event.currentTarget, d))
            .on('keydown', (event, d) => this._handleKeydown(event, d));
        this._arcSelection = arcs;

        this._addLabels(nodes);

        if (this._refocusAfterDraw) {
            this._refocusAfterDraw = false;
            const first = arcs.node();
            if (first) first.focus();
        }
    }

    /** Path, name and count: what the readout and a screen reader say. */
    _describe(d) {
        const n = d.value || 0;
        return `${this._getAncestorPath(d)}: ${n} ${n === 1 ? 'entry' : 'entries'}`;
    }

    _getColor(d) {
        // Get root-level ancestor for consistent coloring
        let ancestor = d;
        while (ancestor.depth > 1) ancestor = ancestor.parent;

        // Use the ancestor's data index for color
        if (ancestor.parent && ancestor.parent.children) {
            const index = ancestor.parent.children.indexOf(ancestor);
            return this.colorScale(index);
        }
        return this.colorScale(0);
    }

    _getOpacity(d) {
        // Darker for nodes closer to root, lighter for deeper nodes
        const baseOpacity = 0.9;
        const depthFactor = 0.15;
        return Math.max(0.4, baseOpacity - (d.depth - 1) * depthFactor);
    }

    // ------------------------------------------------------------------
    // Labels
    // ------------------------------------------------------------------

    _addLabels(nodes) {
        const group = this.svg.append('g')
            .attr('class', 'sunburst-labels')
            .attr('pointer-events', 'none')
            .attr('aria-hidden', 'true')
            .attr('text-anchor', 'middle');

        // A throwaway text node in the real font, so fitting measures what
        // will be painted rather than guessing at characters per radian.
        const probe = group.append('text').attr('font-size', SUNBURST_LABEL_PX);
        const measure = (s, weight) => {
            probe.attr('font-weight', weight).text(s);
            return probe.node().getComputedTextLength();
        };

        const ink = this._inkPicker();
        const placed = [];
        nodes.forEach(d => {
            const weight = d.depth === 1 ? 600 : 400;
            const lines = this._fitLabel(d, d.data.name || '', s => measure(s, weight));
            if (lines) placed.push({ d, lines, weight });
        });
        probe.remove();

        const lineHeight = SUNBURST_LABEL_PX * SUNBURST_LINE_HEIGHT;
        group.selectAll('text')
            .data(placed)
            .join('text')
            .attr('class', 'sunburst-label')
            .attr('data-testid', p => `analytics-sunburst-label-${p.d.data.id}`)
            .attr('font-size', SUNBURST_LABEL_PX)
            .attr('font-weight', p => p.weight)
            .attr('fill', p => ink(p.d))
            .attr('transform', p => {
                const [inner, outer] = this._ringRadii(p.d);
                const mid = (p.d.x0 + p.d.x1) / 2;
                const deg = mid * 180 / Math.PI;
                // Tangent to the arc, and never upside down.
                const flip = this._isLowerHalf(mid) ? ' rotate(180)' : '';
                return `rotate(${deg}) translate(0, ${-(inner + outer) / 2})${flip}`;
            })
            .each(function (p) {
                const text = d3.select(this);
                const top = -((p.lines.length - 1) * lineHeight) / 2;
                p.lines.forEach((line, i) => {
                    text.append('tspan')
                        .attr('x', 0)
                        .attr('y', top + i * lineHeight)
                        .attr('dominant-baseline', 'central')
                        .text(line.text);
                });
            });
    }

    _isLowerHalf(angle) {
        return angle > Math.PI / 2 && angle < 3 * Math.PI / 2;
    }

    /**
     * The lines to draw for `d`, or null when the whole name will not fit.
     * One line first, then the most even split at spaces onto two lines,
     * then three; the first line count that fits wins.
     */
    _fitLabel(d, name, measure) {
        if (!name) return null;
        const words = name.split(' ');
        const widths = new Map();
        const line = text => {
            if (!widths.has(text)) widths.set(text, measure(text));
            return { text, width: widths.get(text) };
        };
        const splits = count => {
            // Every way to cut `words` into `count` non-empty runs.
            const out = [];
            const walk = (start, left, acc) => {
                if (left === 1) {
                    out.push([...acc, words.slice(start).join(' ')]);
                    return;
                }
                for (let i = start + 1; i <= words.length - left + 1; i++) {
                    walk(i, left - 1, [...acc, words.slice(start, i).join(' ')]);
                }
            };
            walk(0, count, []);
            return out;
        };
        for (let count = 1; count <= Math.min(SUNBURST_MAX_LINES, words.length); count++) {
            let best = null;
            for (const texts of splits(count)) {
                const lines = texts.map(line);
                const widest = Math.max(...lines.map(l => l.width));
                if ((!best || widest < best.widest) && this._fits(d, lines)) {
                    best = { lines, widest };
                }
            }
            if (best) return best.lines;
        }
        return null;
    }
    
    /**
     * Does a block of `lines`, set straight along the tangent at the arc's
     * middle angle, lie wholly inside the arc with SUNBURST_LABEL_INSET to
     * spare? The block is treated as one box as wide as its widest line --
     * the box a reader sees as the label, and the one the regression
     * scenario measures. For a box of half-width h whose near and far edges
     * sit at radii rNear and rFar:
     *   - its nearest point to the centre is rNear, so rNear >= inner;
     *   - its farthest are the far corners, at hypot(rFar, h) <= outer;
     *   - it reaches furthest round the arc at the NEAR corners, an angle
     *     of atan(h / rNear) either side of the middle.
     */
    _fits(d, lines) {
        const [inner, outer] = this._ringRadii(d);
        const inset = SUNBURST_LABEL_INSET;
        const blockHeight = lines.length * SUNBURST_LABEL_PX * SUNBURST_LINE_HEIGHT;
        const half = Math.max(...lines.map(l => l.width)) / 2;
        const rNear = (inner + outer) / 2 - blockHeight / 2;
        const rFar = rNear + blockHeight;
        const halfAngle = (d.x1 - d.x0) / 2;
        if (rNear < inner + inset) return false;
        if (Math.hypot(rFar, half) > outer - inset) return false;
        return Math.atan2(half, rNear) <= halfAngle - inset / rNear;
    }
    
    /**
     * Label ink per arc: whichever of the theme's two text inks reads better
     * on the arc as painted (its fill at its opacity over the card). The fill
     * palette is bright and some of it is pale, so one fixed white could not
     * serve every arc (#325: the amber fill carries white at 2.15:1).
     */
    _inkPicker() {
        const css = getComputedStyle(document.documentElement);
        const tokens = ['--text-primary', '--text-inverse']
            .map(t => d3.color(css.getPropertyValue(t).trim()))
            .filter(Boolean);
        const surface = this._surfaceColor();
        const luminance = c => {
            const ch = v => {
                v /= 255;
                return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4);
            };
            const rgb = d3.rgb(c);
            return 0.2126 * ch(rgb.r) + 0.7152 * ch(rgb.g) + 0.0722 * ch(rgb.b);
        };
        const contrast = (a, b) => {
            const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
            return (hi + 0.05) / (lo + 0.05);
        };
        return d => {
            if (!tokens.length) return 'currentColor';
            const fill = d3.rgb(this._getColor(d));
            const alpha = this._getOpacity(d);
            const painted = d3.rgb(
                fill.r * alpha + surface.r * (1 - alpha),
                fill.g * alpha + surface.g * (1 - alpha),
                fill.b * alpha + surface.b * (1 - alpha)
            );
            const best = tokens.reduce((a, b) => (contrast(b, painted) > contrast(a, painted) ? b : a));
            return best.formatHex();
        };
    }

    _surfaceColor() {
        for (let el = this.container; el && el.nodeType === 1; el = el.parentElement) {
            const c = d3.color(getComputedStyle(el).backgroundColor);
            if (c && c.opacity > 0) return d3.rgb(c);
        }
        const css = getComputedStyle(document.documentElement);
        return d3.rgb(d3.color(css.getPropertyValue('--bg-primary').trim()) || 'white');
    }

    // ------------------------------------------------------------------
    // Interaction
    // ------------------------------------------------------------------

    _handleClick(event, d) {
        event.stopPropagation();
        this._open(d);
    }

    _open(d) {
        // If clicking on a node with children, zoom into it
        if (d.children && d.children.length > 0) {
            this._zoomTo(d);
        }

        // Call external click handler if provided
        if (this.options.onSegmentClick && d.data.id) {
            this.options.onSegmentClick(d.data);
        }
    }

    _zoomTo(node) {
        this.currentRoot = node;

        // Create new partition centered on the clicked node
        const newRoot = this._layout(node.data);
        this._draw(newRoot);
        this._updateCenterLabel(newRoot);
        this._updateBreadcrumb(node);
    }

    _handleKeydown(event, d) {
        const peers = this._drawnNodes;
        let target = null;
        switch (event.key) {
            case 'ArrowRight':
            case 'ArrowLeft': {
                const ring = peers.filter(n => n.depth === d.depth).sort((a, b) => a.x0 - b.x0);
                const i = ring.indexOf(d);
                const step = event.key === 'ArrowRight' ? 1 : -1;
                target = ring[(i + step + ring.length) % ring.length];
                break;
            }
            case 'ArrowUp':
                // Outward, to the largest child in the next ring.
                target = (d.children || []).find(c => peers.includes(c)) || null;
                break;
            case 'ArrowDown':
                target = d.depth > 1 ? d.parent : null;
                break;
            case 'Home':
                target = peers[0];
                break;
            case 'Enter':
            case ' ':
                event.preventDefault();
                this._refocusAfterDraw = !!(d.children && d.children.length);
                this._open(d);
                return;
            case 'Escape':
                if (this.currentRoot !== this.root) {
                    event.preventDefault();
                    this._refocusAfterDraw = true;
                    this.resetView();
                }
                return;
            default:
                return;
        }
        event.preventDefault();
        if (!target || target === d) return;
        const from = event.currentTarget;
        const to = this._arcSelection.filter(n => n === target).node();
        if (!to) return;
        from.setAttribute('tabindex', '-1');
        to.setAttribute('tabindex', '0');
        to.focus();
    }

    _activate(el, d) {
        el.classList.add('is-active');
        d3.select(el).attr('fill-opacity', 1);
        this._updateCenterLabel(d);
        this._updateReadout(d);
        if (this.options.onSegmentHover) {
            this.options.onSegmentHover(d.data, true);
        }
    }

    _deactivate(el, d) {
        // A pointer leaving an arc that still has keyboard focus keeps it lit.
        if (document.activeElement === el && el.matches(':focus-visible')) return;
        el.classList.remove('is-active');
        d3.select(el).attr('fill-opacity', this._getOpacity(d));
        this._updateCenterLabel(this.currentRoot);
        this._updateReadout(null);
        if (this.options.onSegmentHover) {
            this.options.onSegmentHover(d.data, false);
        }
    }

    _handleMouseEnter(event, d) {
        this._activate(event.currentTarget, d);
    }

    _handleMouseLeave(event, d) {
        this._deactivate(event.currentTarget, d);
    }

    /**
     * The line under the chart: the full path and count of the arc being
     * pointed at or focused, which is how an unlabelled arc is read.
     */
    _updateReadout(d) {
        const readout = document.getElementById(this.options.readoutId);
        if (!readout) return;
        readout.textContent = '';
        if (!d) {
            readout.classList.remove('is-showing');
            readout.textContent = 'Point at or tab to a segment to see its subject.';
            return;
        }
        readout.classList.add('is-showing');
        const path = this._trail(d).slice(0, -1);
        if (path.length) {
            const trail = document.createElement('span');
            trail.className = 'sunburst-readout-path';
            trail.textContent = `${path.join(' › ')} › `;
            readout.appendChild(trail);
        }
        const name = document.createElement('strong');
        name.className = 'sunburst-readout-name';
        name.textContent = d.data.name;
        readout.appendChild(name);
        const n = d.value || 0;
        const count = document.createElement('span');
        count.className = 'sunburst-readout-count';
        count.textContent = `${n} ${n === 1 ? 'entry' : 'entries'}`;
        readout.appendChild(count);
    }

    _updateCenterLabel(node) {
        const centerNumber = document.getElementById(this.options.centerLabelId);
        const centerText = document.getElementById(this.options.centerTextId);

        if (centerNumber) {
            centerNumber.textContent = this._centerValueFor(node);
        }

        if (centerText) {
            const name = node.data ? node.data.name : 'Total';
            centerText.textContent = name === this.root?.data?.name ? 'Total' : name;
        }
    }

    /**
     * The number to print in the centre for `node`.
     *
     * Only the whole chart's root gets the distinct entry count: it is
     * the one place the centre means "all of this data", and the one
     * place it is read side by side with the "Total Entries" card. A
     * hovered arc, or a subject the user has zoomed into, still shows
     * its own rollup — that IS the number that arc draws.
     */
    _centerValueFor(node) {
        if (!node) return 0;
        const isWholeChartRoot = this.root &&
            (node === this.root || node.data === this.root.data);
        if (isWholeChartRoot && this.distinctTotal !== null) {
            return this.distinctTotal;
        }
        return node.value || 0;
    }

    _updateBreadcrumb(node) {
        const breadcrumb = document.getElementById(this.options.breadcrumbId);
        if (!breadcrumb) return;

        // Build path from root to current node
        const path = [];
        let current = node;
        while (current) {
            path.unshift(current);
            current = current.parent;
        }

        // Clear existing breadcrumb
        breadcrumb.innerHTML = '';
        this._updateReadout(null);

        // If at root, show nothing
        if (path.length <= 1) {
            return;
        }

        // Create breadcrumb elements
        path.forEach((n, i) => {
            if (i > 0) {
                const separator = document.createElement('span');
                separator.className = 'breadcrumb-separator';
                separator.textContent = ' › ';
                breadcrumb.appendChild(separator);
            }

            // Earlier levels are buttons, so the way back out of a zoom
            // works from the keyboard too.
            const isLink = i < path.length - 1;
            const item = document.createElement(isLink ? 'button' : 'span');
            item.className = 'breadcrumb-item';
            item.textContent = n.data.name;

            if (isLink) {
                item.type = 'button';
                item.classList.add('clickable');
                item.addEventListener('click', () => {
                    if (i === 0) {
                        this.resetView();
                    } else {
                        this._zoomTo(path[i]);
                    }
                });
            }

            breadcrumb.appendChild(item);
        });
    }

    /**
     * Subject names from the top of the chart down to `d`. The whole chart's
     * own root is the exam (or dimension), not a subject, so it is left out;
     * a zoomed-in view's root IS a subject and stays in.
     */
    _trail(d) {
        const names = [];
        for (let n = d; n; n = n.parent) {
            const isChartRoot = !n.parent && this.root && n.data === this.root.data;
            if (!isChartRoot) names.unshift(n.data.name);
        }
        return names;
    }

    _getAncestorPath(d) {
        return this._trail(d).join(' › ');
    }
    
    _renderEmptyState() {
        this.distinctTotal = null;
        const _cs = getComputedStyle(document.documentElement);
        const { width, height } = this.options;
        const radius = Math.min(width, height) / 2;
        const innerRadius = radius * this.options.innerRadiusRatio;

        // Clear existing content
        this.svg.selectAll('*').remove();

        // Draw empty ring
        const emptyArc = d3.arc()
            .innerRadius(innerRadius)
            .outerRadius(radius - 10)
            .startAngle(0)
            .endAngle(2 * Math.PI);

        this.svg.append('path')
            .attr('d', emptyArc)
            .attr('fill', _cs.getPropertyValue('--bg-tertiary').trim());

        // Add "No data" text
        this.svg.append('text')
            .attr('text-anchor', 'middle')
            .attr('dy', '0.35em')
            .attr('fill', _cs.getPropertyValue('--text-muted').trim())
            .attr('font-size', '14px')
            .text('No data yet');

        // Update center label
        const centerNumber = document.getElementById(this.options.centerLabelId);
        const centerText = document.getElementById(this.options.centerTextId);

        if (centerNumber) centerNumber.textContent = '0';
        if (centerText) centerText.textContent = 'Total';

        // Clear breadcrumb
        const breadcrumb = document.getElementById(this.options.breadcrumbId);
        if (breadcrumb) breadcrumb.innerHTML = '';
        const readout = document.getElementById(this.options.readoutId);
        if (readout) {
            readout.classList.remove('is-showing');
            readout.textContent = '';
        }
    }

    /**
     * Reset view to root level
     */
    resetView() {
        if (this.root) {
            this.render(this.root.data);
        }
    }

    /**
     * Resize the chart
     * @param {number} width - New width
     * @param {number} height - New height
     */
    resize(width, height) {
        this.options.width = width;
        this.options.height = height;
        this._init();
        if (this.root) {
            this.render(this.root.data);
        }
    }
}

// Export for use in other modules
window.SunburstChart = SunburstChart;
