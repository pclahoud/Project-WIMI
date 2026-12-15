/**
 * Subject vs Exam Weight Analysis Component
 *
 * Opens with a statement about where the student's mistakes sit against
 * the exam's weights, then the quadrant analysis and recommendations.
 *
 * #146, option (d) (owner, 2026-11-17): the card used to carry a 0-100
 * "efficiency score" and a rating band. It could not report a bad result,
 * was hidden from 2026-10-05, and is retired. The statement replaces it;
 * the database layer writes it (`_weight_statement` in
 * `analytics_advanced.py`, `domains/_weight_statement.py`) and this file
 * only draws its sentences, as text. Do not bring a score back without
 * reopening #146.
 *
 * #831 Wave 3 (owner, 2026-11-17): the card has two views. **Points lost**
 * ranks subjects by the exam points the student is likely losing, from new
 * (logged) sessions only, and shows each as a band (`points_lost` in the
 * payload, `domains/_points_lost.py`). **By mistakes** is everything above,
 * unchanged, with #146's statement and the Include correct answers switch.
 * Both views come in one payload, so switching costs no reload. The choice
 * is remembered (`weight_card_view`, m049); until the student chooses, the
 * card opens on By mistakes while the exam has no new session and on Points
 * lost after. Points lost never sums its rows (#6) and never rescales a
 * weight (#64).
 */

/** Subjects drawn per quadrant before "Show all" (owner, #817). */
const QUADRANT_LIMIT = 5;

/** Gridline steps for the shared scale, smallest first (#827 follow-up). */
const BAND_AXIS_STEPS = [1, 2, 5, 10, 20, 25, 50];

/**
 * One scale for every row on the card, so a bar in Priority and a bar in
 * Low Priority can be compared by eye. Its end is the largest figure on the
 * card -- a share or a band's top -- rounded up to a step, never 100%: the
 * rows are shares of one exam that do not sum to 100 (#6, #64), and a
 * 0-100 axis would squeeze every band into its first tenth. The tree
 * editor's range bars take their end the same way (#346).
 */
function bandAxisFor(subjects) {
    const top = subjects.reduce((m, s) => Math.max(m,
        Number(s.mistake_percentage) || 0,
        Number(s.exam_weight_high ?? s.exam_weight) || 0), 0);
    if (!(top > 0)) return null;
    let step = BAND_AXIS_STEPS[BAND_AXIS_STEPS.length - 1];
    for (const candidate of BAND_AXIS_STEPS) {
        if (top / candidate <= 4) { step = candidate; break; }
    }
    const max = Math.ceil(top / step) * step;
    const ticks = [];
    for (let v = 0; v <= max + 1e-9; v += step) ticks.push(Math.round(v * 1000) / 1000);
    return {max, step, ticks};
}

/** Ranked Points lost rows drawn before "Show all" (#817's pattern). */
const POINTS_LOST_LIMIT = 5;

const VIEW_POINTS_LOST = 'points_lost';
const VIEW_BY_MISTAKES = 'by_mistakes';

/** The owner's approved sentence (#831 comment 14254). */
const POINTS_LOST_EXPLANATION = "Ranked by how many exam points you're likely losing in each " +
    "subject: your error rate there times the subject's share of the exam. Subjects with " +
    "few questions are estimated partly from your overall accuracy.";

/** Said wherever Points lost has nothing to rank yet (#831 Wave 3). */
const START_LOGGING_TEXT = 'Points lost needs your correct answers too. Start a new ' +
    'session and log every question in it, right or wrong.';

/** A figure as the card prints it: one decimal at most. */
function formatPct(value) {
    const r = Math.round((Number(value) || 0) * 10) / 10;
    return Number.isInteger(r) ? String(r) : r.toFixed(1);
}

/** A band as the blueprint states it, ``6–10%``, or ``8%`` (#64). */
function formatBand(low, high) {
    const lo = formatPct(low);
    const hi = formatPct(high);
    return lo === hi ? `${lo}%` : `${lo}–${hi}%`;
}

function plural(n, one, many) {
    return `${n} ${n === 1 ? one : many}`;
}

/** ``2026-11-02`` as a date in the student's own format. */
function formatDay(iso) {
    const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(iso || ''));
    if (!m) return '';
    return new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]))
        .toLocaleDateString(undefined, {year: 'numeric', month: 'short', day: 'numeric'});
}

/**
 * The Points lost scale: from 0 to the largest band top on the card, rounded
 * up to a step, the same rule as bandAxisFor, so a lost band and the band it
 * comes from share one axis.
 */
function pointsAxisFor(rows) {
    return bandAxisFor(rows.map(r => ({exam_weight_high: r.high})));
}

/** The four quadrants, in reading order. ``key`` is the payload's. */
const QUADRANTS = [
    {key: 'priority', cls: 'priority', icon: '🔴', title: 'Priority (Focus Here)'},
    {key: 'well_maintained', cls: 'well-maintained', icon: '🟢', title: 'Well-Maintained'},
    {key: 'reduce_focus', cls: 'reduce-focus', icon: '🟡', title: 'Reduce Focus'},
    {key: 'low_priority', cls: 'low-priority', icon: '⚪', title: 'Low Priority'},
];

class WeightAnalysis {
    constructor(containerId, api) {
        this.container = document.getElementById(containerId);
        this.api = api;
        this.data = null;
        /** The remembered view (#831 Wave 3); undefined until read, null
         *  when the student has not chosen. */
        this.viewPref = undefined;
        this.pointsLostExpanded = false;

        if (!this.container) {
            console.error(`Container #${containerId} not found`);
            return;
        }
    }

    /**
     * Format weight for display, showing range if low != high.
     *
     * Stage 5 — when the subject carries a ``q_typical`` field (the
     * exam has a planning baseline / ``length_kind !== 'unknown'``),
     * append the integer question count to the percentage so the user
     * sees ``11-15% • ~26 q``. Per design §7.5 dual-display copy.
     *
     * @param {object} subject - Subject object with exam_weight_low,
     *     exam_weight_high (or just exam_weight) and optional
     *     ``q_typical`` from ``api.getEffectiveQuestionCounts``.
     * @returns {string} Formatted weight string.
     */
    formatWeightDisplay(subject) {
        const low = subject.exam_weight_low ?? subject.exam_weight;
        const high = subject.exam_weight_high ?? subject.exam_weight;

        // If low and high are the same (or high is missing), show single value
        let pct;
        if (low === high || !high) {
            pct = `${low}%`;
        } else {
            pct = `${low}-${high}%`;
        }

        const q = subject.q_typical;
        if (q !== null && q !== undefined) {
            const qLabel = Number.isInteger(q) ? `~${q} q's` : `~${q.toFixed(1)} q's`;
            return `${pct} • ${qLabel}`;
        }
        return pct;
    }

    /**
     * Render an inline weight-source marker for a subject row.
     *
     * Stage 9 (WEIGHT_ALLOCATION_IMPLEMENTATION_PLAN.md §"Stage 9").
     * The marker is a small theme-aware glyph that communicates the
     * underlying ``weight_source`` at a glance. Glyphs mirror the
     * spec in the implementation plan:
     *
     *   official       — ● (filled circle)
     *   user_explicit  — ⚓ (anchor pin)
     *   user_defined   — ○ (open circle)
     *   derived        — ⊘ (dashed/circled)
     *   user_estimate  — · (small dot)
     *
     * @param {object} subject - Subject row with optional ``weight_source``
     *     and ``subject_id`` (used to scope the data-testid).
     * @returns {string} Inline HTML snippet for the marker; empty string
     *     when no source is available so the caller can drop the marker
     *     into existing layouts without producing an orphan span.
     */
    renderSourceMarker(subject) {
        if (!subject) return '';
        const source = subject.weight_source;
        if (!source) return '';

        const glyphs = {
            'official':      '●',  // ● filled circle
            'user_explicit': '⚓',  // ⚓ anchor
            'user_defined':  '○',  // ○ open circle
            'derived':       '⊘',  // ⊘ circled slash
            'user_estimate': '·',  // · middle dot
        };
        const labels = {
            'official':      'Official outline',
            'user_explicit': 'User anchored',
            'user_defined':  'User defined',
            'derived':       'System derived',
            'user_estimate': 'User estimate',
        };
        const glyph = glyphs[source] || '○';
        const label = labels[source] || source;
        const testid = `weight-source-marker-${subject.subject_id ?? 'x'}`;
        return (
            `<span class="weight-source-marker" data-source="${source}" ` +
            `data-testid="${testid}" title="Weight source: ${label}" ` +
            `aria-label="Weight source: ${label}">${glyph}</span>`
        );
    }

    /**
     * Load and render weight analysis
     * @param {number} examContextId - Exam context ID (required)
     * @param {object} scope - Optional {dimensionId, levelType} (#820):
     *     list one dimension's subjects at one level. Empty lists every
     *     weighted subject, which is what an exam without dimensions gets.
     *     Also sessionKind (#998) and includeCorrect (#831, mistakes only
     *     unless true).
     */
    async load(examContextId, scope = {}) {
        // Only the newest load may draw: two quick picker changes must not
        // let the slower, older answer land last.
        const seq = (this.loadSeq = (this.loadSeq || 0) + 1);
        const scopeKey = `${scope.dimensionId ?? ''}|${scope.levelType ?? ''}|${scope.sessionKind ?? ''}|${scope.includeCorrect === true}`;
        if (scopeKey !== this.scopeKey) this.expandedQuadrants = new Set();
        this.scopeKey = scopeKey;
        this.scope = scope;
        console.log('[WeightAnalysis] Starting load with examContextId:', examContextId);
        
        if (!examContextId) {
            console.error('[WeightAnalysis] examContextId is required');
            this.renderError('Exam context is required for weight analysis');
            return;
        }
        
        try {
            if (this.viewPref === undefined) {
                try {
                    const pref = await this.api.getWeightCardView();
                    this.viewPref = (pref && pref.view) || null;
                } catch (e) {
                    // The card still opens, on the default rule.
                    console.warn('[WeightAnalysis] Could not read the remembered view:', e);
                    this.viewPref = null;
                }
            }
            console.log('[WeightAnalysis] Calling API.getSubjectExamWeightAnalysis...');
            
            const data = await this.api.getSubjectExamWeightAnalysis({
                examContextId,
                dimensionId: scope.dimensionId ?? null,
                levelType: scope.levelType || null,
                sessionKind: scope.sessionKind || 'all',
                // #831: the card's Include correct answers switch.
                includeCorrect: scope.includeCorrect === true,
            });
            if (seq !== this.loadSeq) return;
            
            console.log('[WeightAnalysis] Data received:', data);

            if (!data || typeof data !== 'object') {
                console.error('[WeightAnalysis] Invalid data received:', data);
                this.renderError('Invalid data received from server');
                return;
            }

            if (seq !== this.loadSeq) return;
            this.data = data;
            
            console.log('[WeightAnalysis] Calling render...');
            this.render();
            console.log('[WeightAnalysis] Render complete');

        } catch (error) {
            if (seq !== this.loadSeq) return;
            console.error('[WeightAnalysis] Exception caught:', error);
            console.error('[WeightAnalysis] Error stack:', error.stack);
            this.renderError(`Failed to load analysis: ${error.message}`);
        }
    }

    /**
     * Render the complete weight analysis section
     */
    render() {
        if (!this.data || !this.data.subjects || this.data.subjects.length === 0) {
            this.markView(null);
            this.renderEmpty();
            return;
        }

        const view = this.currentView();
        this.markView(view);
        this.container.innerHTML = `
            <div class="weight-analysis-layout">
                <div class="weight-view-switch" role="radiogroup" aria-label="Weight analysis view"
                     data-testid="weight-view-switch">
                    <label class="weight-view-option">
                        <input type="radio" name="weightAnalysisView" value="${VIEW_POINTS_LOST}"
                               data-testid="weight-view-points-lost"${view === VIEW_POINTS_LOST ? ' checked' : ''}>
                        <span>Points lost</span>
                    </label>
                    <label class="weight-view-option">
                        <input type="radio" name="weightAnalysisView" value="${VIEW_BY_MISTAKES}"
                               data-testid="weight-view-by-mistakes"${view === VIEW_BY_MISTAKES ? ' checked' : ''}>
                        <span>By mistakes</span>
                    </label>
                </div>
                <div class="weight-view-body" data-testid="weight-view-body" data-view="${view}"></div>
            </div>
        `;
        this.container.querySelectorAll('input[name="weightAnalysisView"]').forEach(input => {
            input.addEventListener('change', () => {
                if (input.checked) this.chooseView(input.value);
            });
        });

        const body = this.container.querySelector('.weight-view-body');
        if (view === VIEW_POINTS_LOST) {
            this.renderPointsLost(body);
        } else {
            this.renderByMistakes();
        }
    }

    /** The view to draw: the student's choice, else By mistakes until the
     *  exam has a new (logged) session and Points lost after (#831). */
    currentView() {
        if (this.viewPref === VIEW_POINTS_LOST || this.viewPref === VIEW_BY_MISTAKES) {
            return this.viewPref;
        }
        const basis = this.data && this.data.points_lost && this.data.points_lost.basis;
        return basis && basis.logged_sessions_on_exam > 0 ? VIEW_POINTS_LOST : VIEW_BY_MISTAKES;
    }

    /**
     * Name the view on the section, so its stylesheet can hide the Include
     * correct answers switch under Points lost, which always counts both
     * (#289, #174: no control over nothing). An attribute rather than the
     * switch's own `hidden`, because the dashboard may mount the switch
     * after this draws.
     */
    markView(view) {
        const section = this.container && this.container.closest('.weight-analysis-section');
        if (!section) return;
        if (view) section.dataset.weightView = view;
        else delete section.dataset.weightView;
    }

    /** Switch views and remember the choice. A failed save keeps the view
     *  for this visit; the next visit opens on the last saved one. */
    async chooseView(view) {
        if (view !== VIEW_POINTS_LOST && view !== VIEW_BY_MISTAKES) return;
        this.viewPref = view;
        this.render();
        const again = this.container.querySelector(`input[name="weightAnalysisView"][value="${view}"]`);
        if (again) again.focus();
        try {
            await this.api.setWeightCardView(view);
        } catch (e) {
            console.warn('[WeightAnalysis] Could not remember the view:', e);
        }
    }

    /** By mistakes: #146's statement, the quadrants and recommendations. */
    renderByMistakes() {
        const body = this.container.querySelector('.weight-view-body');
        const basis = this.data.points_lost && this.data.points_lost.basis;
        const hint = basis && !(basis.logged_sessions_on_exam > 0)
            ? `<p class="weight-view-hint" data-testid="weight-start-logging"></p>` : '';
        body.innerHTML = `
                ${hint}
                <div class="weight-statement" data-testid="weight-statement"></div>

                <!-- Main Content Grid -->
                <div class="weight-content-grid">
                    <div class="quadrant-panel">
                        <h3 class="subsection-title" data-tour-anchor="analytics-weight-quadrant">Quadrant Analysis</h3>
                        <div id="quadrantAnalysis"></div>
                    </div>
                    <div class="recommendations-panel">
                        <h3 class="subsection-title" data-tour-anchor="analytics-weight-recommendations">Top Recommendations</h3>
                        <div id="recommendations"></div>
                    </div>
                </div>
        `;
        const hintEl = body.querySelector('.weight-view-hint');
        if (hintEl) hintEl.textContent = START_LOGGING_TEXT;

        this.renderStatement();
        this.renderQuadrantAnalysis();
        this.renderRecommendations();
    }

    /**
     * Points lost (#831 Wave 3): the explanation, the basis line, the ranked
     * list and "Biggest unknowns". With nothing logged in a new session
     * there is nothing to rank, and the view says how to start instead.
     */
    renderPointsLost(body) {
        const pl = this.data.points_lost || {};
        const basis = pl.basis || {};
        const explanation = document.createElement('p');
        explanation.className = 'points-lost-explanation';
        explanation.dataset.testid = 'points-lost-explanation';
        explanation.textContent = POINTS_LOST_EXPLANATION;

        if (!(basis.questions > 0)) {
            const empty = document.createElement('div');
            empty.className = 'empty-state points-lost-empty';
            empty.dataset.testid = 'points-lost-empty';
            const p = document.createElement('p');
            p.textContent = START_LOGGING_TEXT;
            empty.appendChild(p);
            body.replaceChildren(explanation, empty);
            return;
        }

        const basisLine = document.createElement('p');
        basisLine.className = 'points-lost-basis';
        basisLine.dataset.testid = 'points-lost-basis';
        const since = formatDay(basis.since);
        basisLine.textContent =
            `Based on ${plural(basis.questions, 'question', 'questions')} you logged in ` +
            `${plural(basis.sessions, 'new session', 'new sessions')}` +
            (since ? ` since ${since}` : '') +
            `; ${basis.correct} of ${basis.questions} right overall. ` +
            'Older sessions, which recorded only mistakes, are not counted.';

        const grid = document.createElement('div');
        grid.className = 'weight-content-grid';
        grid.innerHTML = `
                    <div class="quadrant-panel points-lost-panel">
                        <h3 class="subsection-title" data-tour-anchor="analytics-points-lost-list">Likely points lost, most first</h3>
                        <div class="points-lost-list" data-testid="points-lost-list"></div>
                    </div>
                    <div class="recommendations-panel">
                        <h3 class="subsection-title" data-tour-anchor="analytics-points-lost-unknowns">Biggest unknowns</h3>
                        <div class="points-lost-unknowns" data-testid="points-lost-unknowns"></div>
                    </div>`;
        body.replaceChildren(explanation, basisLine, grid);
        this.renderPointsLostList(grid.querySelector('.points-lost-list'));
        this.renderBiggestUnknowns(grid.querySelector('.points-lost-unknowns'));
    }

    renderPointsLostList(container) {
        const pl = this.data.points_lost || {};
        const rows = pl.rows || [];
        const unranked = pl.unranked || [];
        const axis = pointsAxisFor(rows);
        const axisStyle = axis
            ? ` style="--axis-step: ${((axis.step / axis.max) * 100).toFixed(3)}%"` : '';
        const open = this.pointsLostExpanded;
        const shown = open ? rows : rows.slice(0, POINTS_LOST_LIMIT);

        let html = `<div class="quadrant-list"${axisStyle}><ol class="quadrant-subjects points-lost-rows">`;
        shown.forEach(row => { html += this.renderPointsLostRow(row, axis); });
        html += '</ol>';
        if (rows.length > POINTS_LOST_LIMIT) {
            html += `<button type="button" class="btn btn-secondary btn-sm points-lost-more"
                             data-testid="points-lost-more" aria-expanded="${open}">${
                        open ? `Show top ${POINTS_LOST_LIMIT}` : `Show all ${rows.length}`}</button>`;
        }
        if (axis) html += this.renderBandScale(axis);
        html += '</div>';
        if (unranked.length) {
            html += `<details class="points-lost-unranked" data-testid="points-lost-unranked">
                        <summary>No published weight (${unranked.length})</summary>
                        <p class="points-lost-note">Practiced subjects with no weight on the exam's outline, so
                           there is nothing to rank them by.</p>
                        <ul class="points-lost-unranked-list">${unranked.map(u => `
                            <li data-testid="points-lost-unranked-${Number(u.subject_id)}"><span class="subject-name">${
                                WimiEscape.html(u.name)}</span> <span class="points-lost-count">${
                                Number(u.correct)} of ${Number(u.attempts)} right</span></li>`).join('')}
                        </ul>
                     </details>`;
        }
        container.innerHTML = html;

        const more = container.querySelector('button.points-lost-more');
        if (more) {
            more.addEventListener('click', () => {
                this.pointsLostExpanded = !this.pointsLostExpanded;
                this.renderPointsLostList(container);
                const again = container.querySelector('button.points-lost-more');
                if (again) again.focus();
            });
        }
    }

    /**
     * One ranked subject: its name, how many it got right or its label, a
     * bar with the subject's band and the share of it likely lost on the
     * card's shared scale, and both in words. The bar is decoration; the
     * words say everything it does.
     */
    renderPointsLostRow(row, axis) {
        const sid = Number(row.subject_id);
        const low = Number(row.low) || 0;
        const high = Number(row.high) || 0;
        const lostLow = Number(row.lost_low) || 0;
        const lostHigh = Number(row.lost_high) || 0;
        let count;
        if (row.status === 'not_practiced') {
            count = '<span class="points-lost-label" data-label="not_practiced">Not yet practiced</span>';
        } else {
            count = `${Number(row.correct)} of ${Number(row.attempts)} right`;
            if (row.status === 'few_questions') {
                count += ' <span class="points-lost-label" data-label="few_questions">Few questions</span>';
            }
        }
        let note = '';
        if (row.status === 'not_practiced') {
            note = '<p class="points-lost-note">Estimated from your overall accuracy.</p>';
        } else if (row.status === 'few_questions') {
            note = '<p class="points-lost-note">Estimated partly from your overall accuracy.</p>';
        }
        let bar = '';
        if (axis) {
            const pct = v => Math.min(100, (v / axis.max) * 100).toFixed(3);
            bar = `
                        <div class="band-track" aria-hidden="true">
                            <span class="band-mark points-lost-worth${low === high ? ' is-point' : ''}"
                                  style="--band-left: ${pct(low)}%; --band-width: ${(pct(high) - pct(low)).toFixed(3)}%"></span>
                            <span class="lost-mark${lostLow === lostHigh ? ' is-point' : ''}"
                                  style="--band-left: ${pct(lostLow)}%; --band-width: ${(pct(lostHigh) - pct(lostLow)).toFixed(3)}%"></span>
                        </div>`;
        }
        return `
                    <li class="band-row points-lost-row" data-testid="points-lost-row-${sid}"
                        data-status="${WimiEscape.html(String(row.status))}">
                        <div class="band-row-head">
                            <span class="band-row-name"><span class="subject-name">${WimiEscape.html(row.name)}</span>${this.renderSourceMarker(row)}</span>
                            <span class="band-row-count">${count}</span>
                        </div>${bar}
                        <div class="subject-stats">
                            <span class="points-lost-stat"><span class="lost-swatch" aria-hidden="true"></span>Likely losing ${formatBand(lostLow, lostHigh)} of the exam</span>
                            <span class="band-stat-exam"><span class="band-swatch" aria-hidden="true"></span>worth ${formatBand(low, high)}</span>
                        </div>${note}
                    </li>
                `;
    }

    /**
     * "Biggest unknowns" (owner, #831, after comment 14378): the heaviest
     * subjects with too few questions to judge, not yet practiced or with
     * few questions, by weight band, as where to practice next. The
     * database layer chooses them (``biggest_unknowns``); this only draws
     * them. They repeat nothing from the ranked list's order, and a subject
     * with no published weight is never among them.
     */
    renderBiggestUnknowns(container) {
        const pl = this.data.points_lost || {};
        const picks = pl.unknowns || [];
        const few = Number(pl.few_below) || 5;
        const lead = document.createElement('p');
        lead.className = 'points-lost-note';
        if (!picks.length) {
            const empty = document.createElement('p');
            empty.className = 'empty-message';
            empty.dataset.testid = 'points-lost-unknowns-empty';
            empty.textContent = `Every weighted subject here has at least ${few} ` +
                'questions logged, enough for the list to judge it.';
            container.replaceChildren(empty);
            return;
        }
        lead.textContent = `The heaviest subjects with under ${few} questions logged, ` +
            'too few to judge. Practice these next.';
        const list = document.createElement('ol');
        list.className = 'recommendations-list';
        list.innerHTML = picks.map(r => {
            const n = Number(r.attempts) || 0;
            const message = r.status === 'not_practiced'
                ? `Not yet practiced, worth ${formatBand(r.low, r.high)} of the exam`
                : `Only ${plural(n, 'question', 'questions')} (${Number(r.correct) || 0} right), ` +
                  `worth ${formatBand(r.low, r.high)} of the exam`;
            return `
                <li class="recommendation-item increase" data-testid="points-lost-unknown-${Number(r.subject_id)}"
                    data-status="${r.status === 'not_practiced' ? 'not_practiced' : 'few_questions'}">
                    <span class="rec-icon" aria-hidden="true">↑</span>
                    <div class="rec-content">
                        <div class="rec-subject">${WimiEscape.html(r.name)}</div>
                        <div class="rec-message">${message}</div>
                    </div>
                </li>`;
        }).join('');
        container.replaceChildren(lead, list);
    }

    /**
     * Where the mistakes sit against the exam's weights (#146, option d).
     *
     * One paragraph per sentence the database layer wrote, set as text and
     * never as markup, because sentences carry subject names the student
     * typed. A payload without a statement removes the container rather
     * than leaving an empty box in the grid (#60's empty-boxes mistake).
     */
    renderStatement() {
        const box = this.container.querySelector('.weight-statement');
        if (!box) return;
        const statement = this.data && this.data.weight_statement;
        const sentences = (statement && Array.isArray(statement.sentences))
            ? statement.sentences.filter(s => typeof s === 'string' && s) : [];
        if (!sentences.length) {
            box.remove();
            return;
        }
        if (statement.kind) box.dataset.kind = statement.kind;
        box.replaceChildren(...sentences.map(text => {
            const p = document.createElement('p');
            p.className = 'weight-statement-sentence';
            p.textContent = text;
            return p;
        }));
    }

    /**
     * Render quadrant analysis with categorized subjects.
     *
     * Each quadrant shows its QUADRANT_LIMIT subjects with the largest gap
     * between mistake share and exam weight, and a toggle for the rest
     * (owner, #817). Before that every subject of every quadrant was drawn:
     * dozens of screens on a full published blueprint, where almost every
     * subject has no entries and still lands in a quadrant.
     */
    renderQuadrantAnalysis() {
        const container = document.getElementById('quadrantAnalysis');
        if (!container) return;

        const quadrants = this.data.quadrant_analysis;
        if (!this.expandedQuadrants) this.expandedQuadrants = new Set();
        // From every subject, not the rows on screen, so "Show all" does
        // not rescale the bars already drawn.
        const axis = bandAxisFor(this.data.subjects || []);
        const axisStyle = axis
            ? ` style="--axis-step: ${((axis.step / axis.max) * 100).toFixed(3)}%"` : '';

        let html = `<div class="quadrant-list"${axisStyle}>`;
        QUADRANTS.forEach(q => {
            const subjects = (quadrants[q.key] || []).slice()
                .sort((a, b) => Math.abs(b.difference || 0) - Math.abs(a.difference || 0));
            if (!subjects.length) return;
            const open = this.expandedQuadrants.has(q.key);
            const shown = open ? subjects : subjects.slice(0, QUADRANT_LIMIT);
            html += `
                <div class="quadrant-section ${q.cls}">
                    <div class="quadrant-header">
                        <span class="quadrant-icon">${q.icon}</span>
                        <span class="quadrant-title">${q.title}</span>
                        <span class="quadrant-count">${subjects.length}</span>
                    </div>
                    <ul class="quadrant-subjects">
            `;
            shown.forEach(subject => { html += this.renderBandRow(subject, axis); });
            html += '</ul>';
            if (subjects.length > QUADRANT_LIMIT) {
                html += `<button type="button" class="btn btn-secondary btn-sm quadrant-more"
                                 data-quadrant="${q.key}" aria-expanded="${open}">${
                            open ? `Show top ${QUADRANT_LIMIT}` : `Show all ${subjects.length}`}</button>`;
            }
            html += '</div>';
        });
        if (axis) html += this.renderBandScale(axis);
        html += '</div>';
        container.innerHTML = html;

        if (!container.dataset.quadrantToggle) {
            container.dataset.quadrantToggle = 'wired';
            container.addEventListener('click', (event) => {
                const button = event.target.closest('button.quadrant-more');
                if (!button) return;
                const key = button.dataset.quadrant;
                if (this.expandedQuadrants.has(key)) this.expandedQuadrants.delete(key);
                else this.expandedQuadrants.add(key);
                this.renderQuadrantAnalysis();
                const again = container.querySelector(`button.quadrant-more[data-quadrant="${key}"]`);
                if (again) again.focus();
            });
        }
    }

    /**
     * One subject: its name and count, then a bar on the card's shared scale
     * with the exam's band shaded and the student's share as a dot, then the
     * two figures in words (#827 follow-up, owner's choice of three layouts).
     *
     * The words sit in two fixed places under the bar, not under the marks:
     * a share inside or beside its band would put the two labels on top of
     * each other. Each carries the swatch of its mark, which is the link
     * between the words and the bar. The weight-source glyph sits by the
     * name: beside the figures, official's filled circle read as a second
     * share dot. The bar is decoration for a sighted
     * reader; everything it says is also in the text.
     */
    renderBandRow(subject, axis) {
        const count = subject.mistake_count ?? 0;
        const low = Number(subject.exam_weight_low ?? subject.exam_weight) || 0;
        const high = Number(subject.exam_weight_high ?? subject.exam_weight) || 0;
        const share = Number(subject.mistake_percentage) || 0;
        let bar = '';
        if (axis) {
            const pct = v => Math.min(100, (v / axis.max) * 100).toFixed(3);
            const point = low === high;
            bar = `
                        <div class="band-track" aria-hidden="true">
                            <span class="band-mark${point ? ' is-point' : ''}"
                                  style="--band-left: ${pct(low)}%; --band-width: ${(pct(high) - pct(low)).toFixed(3)}%"></span>
                            <span class="share-mark" style="--share: ${pct(share)}%"></span>
                        </div>`;
        }
        return `
                    <li class="band-row">
                        <div class="band-row-head">
                            <span class="band-row-name"><span class="subject-name">${WimiEscape.html(subject.subject_name)}</span>${this.renderSourceMarker(subject)}</span>
                            <span class="band-row-count">${count} ${count === 1 ? 'mistake' : 'mistakes'}</span>
                        </div>${bar}
                        <div class="subject-stats">
                            <span class="band-stat-exam"><span class="band-swatch" aria-hidden="true"></span>${this.formatWeightDisplay(subject)} of the exam</span>
                            <span class="band-stat-share"><span class="share-swatch" aria-hidden="true"></span>${subject.mistake_percentage}% of your mistakes</span>
                        </div>
                    </li>
                `;
    }

    /** The shared scale, once, under the last group (#827 follow-up). */
    renderBandScale(axis) {
        const ticks = axis.ticks.map((t, i) => {
            const cls = i === 0 ? ' is-first' : (i === axis.ticks.length - 1 ? ' is-last' : '');
            return `<span class="band-tick${cls}" style="left: ${((t / axis.max) * 100).toFixed(3)}%">${t}%</span>`;
        }).join('');
        return `
                <div class="band-scale" aria-hidden="true">${ticks}</div>`;
    }

    /**
     * Render recommendations based on quadrant analysis
     */
    renderRecommendations() {
        const container = document.getElementById('recommendations');
        if (!container) return;

        const recommendations = this.generateRecommendations();

        if (recommendations.length === 0) {
            container.innerHTML = '<p class="empty-message">No specific recommendations at this time.</p>';
            return;
        }

        let html = '<ol class="recommendations-list">';

        recommendations.forEach(rec => {
            html += `
                <li class="recommendation-item ${rec.type}">
                    <span class="rec-icon">${rec.icon}</span>
                    <div class="rec-content">
                        <div class="rec-subject">${WimiEscape.html(rec.subject)}</div>
                        <div class="rec-message">${rec.message}</div>
                    </div>
                </li>
            `;
        });

        html += '</ol>';
        container.innerHTML = html;
    }

    /**
     * Generate prioritized recommendations from quadrant data
     */
    generateRecommendations() {
        const recommendations = [];
        const quadrants = this.data.quadrant_analysis;

        // Priority subjects (increase focus)
        if (quadrants.priority) {
            quadrants.priority.slice(0, 3).forEach(subject => {
                recommendations.push({
                    type: 'increase',
                    icon: '↑',
                    subject: subject.subject_name,
                    message: `High exam weight (${this.formatWeightDisplay(subject)}), many mistakes (${subject.mistake_percentage}%) - increase focus`
                });
            });
        }

        // Reduce focus subjects
        if (quadrants.reduce_focus) {
            quadrants.reduce_focus.slice(0, 2).forEach(subject => {
                recommendations.push({
                    type: 'decrease',
                    icon: '↓',
                    subject: subject.subject_name,
                    message: `Low exam weight (${this.formatWeightDisplay(subject)}) - consider reducing time`
                });
            });
        }

        // Well-maintained (encourage)
        if (quadrants.well_maintained && quadrants.well_maintained.length > 0) {
            const best = quadrants.well_maintained[0];
            recommendations.push({
                type: 'maintain',
                icon: '✓',
                subject: best.subject_name,
                message: `Well-balanced - maintain current study level`
            });
        }

        // Limit to top 5 recommendations
        return recommendations.slice(0, 5);
    }

    /**
     * Render empty state
     */
    renderEmpty() {
        if (this.scope && this.scope.levelType) {
            this.renderPrompt(
                'No subject at this level has an exam weight.',
                'Choose another level, or add weights in the tree editor.');
            return;
        }
        this.container.innerHTML = `
            <div class="empty-state">
                <p>No weight analysis data available.</p>
                <p class="empty-hint">This analysis requires subjects with exam weights and logged mistakes.</p>
            </div>
        `;
    }

    /**
     * Say what to do instead of drawing (#820). Text only, never markup.
     */
    renderPrompt(message, hint) {
        this.data = null;
        const box = document.createElement('div');
        box.className = 'empty-state';
        const p = document.createElement('p');
        p.textContent = message;
        box.appendChild(p);
        if (hint) {
            const h = document.createElement('p');
            h.className = 'empty-hint';
            h.textContent = hint;
            box.appendChild(h);
        }
        this.container.replaceChildren(box);
    }

    /**
     * Render error state
     * @param {string} message - Error message
     */
    renderError(message) {
        this.container.innerHTML = `
            <div class="error-state">
                <p>Error loading weight analysis</p>
                <p class="error-detail">${WimiEscape.html(message)}</p>
            </div>
        `;
    }

    /**
     * Clear the component
     */
    clear() {
        if (this.container) {
            this.container.innerHTML = '';
        }
        this.data = null;
    }
}
