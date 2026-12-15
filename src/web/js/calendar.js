/**
 * Calendar page controller (#778 Wave 2).
 *
 * One month or week grid of real sessions (by the day they were studied) and
 * planned ones (by the day they are for), coloured by exam. Every day shown
 * or chosen is a LOCAL calendar day built with LocalDate (#286); nothing here
 * parses 'YYYY-MM-DD' with new Date() or formats with toISOString().
 *
 * Built with DOM nodes, not innerHTML: exam names, titles and notes are
 * student text (tests/test_web_escaping.py). Render is a pure function of
 * window.CalendarState; a range change loads once through getCalendarRange.
 *
 * Decisions encoded (owner 2026-10-12, #778): weeks start Monday and the
 * default view comes from calendar_default_view (8); an exam's chosen colour
 * paints its chips, falling back to four theme series slots (9); templates
 * fill the plan dialog (10); entry points live elsewhere (12); exam dates are
 * drawn as markers (13). Starting a plan hands session setup
 * `?exam_id=&planned_id=`, which prefills and links the new session back;
 * an occurrence with no row of its own goes as `?series_id=&occurrence_date=`
 * and gets its row only when the session is created (#1058).
 *
 * An assistant's calendar proposals are reviewed HERE (#984 decision 10):
 * getCalendarRange carries `proposals`, drawn as ghost chips on every day
 * they touch (calendar_proposals.js), with Accept and Reject in the day
 * panel. The page redraws when the bridge's assistantEvent says one
 * arrived. `?date=YYYY-MM-DD` opens on that day, which is where the review
 * list's "Review in Calendar" link sends the student.
 *
 * Ships `inert` and releases the gate on every exit of init(), with a 15 s
 * fail-open (docs/guides/PAGE_GATE.md).
 */

/* On window on purpose: a top-level const is unreachable from a scenario's
 * eval_js (CLAUDE.md, Testing). */
window.CalendarState = {
    view: 'week',             // 'month' | 'week'
    showWeekends: true,
    anchor: null,             // YYYY-MM-DD, local; the day the view is built around
    rangeStart: null,
    rangeEnd: null,
    exams: [],                // ACTIVE exams [{id, exam_name, color_hex, series}]: legend, plan dialog
    allExams: [],             // every exam, suspended ones included: labels, colours, the filter (#1054)
    examFilter: null,         // exam id or null
    rangeRequest: 0,          // only the newest range load draws (#1055, #799's pattern)
    planned: [],              // from getCalendarRange
    sessions: [],
    examDates: [],
    proposals: [],            // pending assistant proposals (#984 decision 10)
    planMarks: new Map(),     // planned id -> the assistant's newest mark (#1117 Wave 4)
    sessionMarks: new Map(),  // review session id -> the assistant's newest mark
    byDay: new Map(),         // 'YYYY-MM-DD' -> {planned: [], sessions: [], examDates: []}
    templates: [],
    banks: [],                // the banks listed on the dialog's exam (#989)
    otherBanks: [],           // banks on other exams, "from your other exams"
selectedDay: null,
    focusedDay: null,
    isLoading: true,
    refocusAfterReload: false,
    error: null,
    editing: null,            // plan being edited in the dialog, or null
    removing: null,           // plan the Remove dialog is about, or null
    removingSeries: null,     // {seriesId, mode, plan} for the series dialog (#1003), or null
};

(function () {
    'use strict';

    var state = window.CalendarState;
    var GATE_FAIL_OPEN_MS = 15000;
    var MAX_CHIPS_PER_DAY = 3;
    var SERIES_SLOTS = 4;
    var gateReleased = false;
    var el = {};

    function $(id) { return document.getElementById(id); }

    // ------------------------------------------------------------- gate

    function markCalendarReady(message) {
        if (gateReleased) return;
        gateReleased = true;
        state.isLoading = false;
        var page = document.querySelector('.calendar-page');
        if (page) page.removeAttribute('inert');
        try {
            if (typeof PageGate !== 'undefined') PageGate.release(message || 'Calendar ready.');
        } catch (err) {
            console.warn('PageGate.release failed; the page is released anyway:', err);
        }
    }

    // ------------------------------------------------------------- dates

    function addDays(iso, n) {
        var d = LocalDate.parse(iso);
        d.setDate(d.getDate() + n);
        return LocalDate.toISODate(d);
    }

    function mondayOf(iso) {
        var d = LocalDate.parse(iso);
        var back = (d.getDay() + 6) % 7;          // Monday = 0
        d.setDate(d.getDate() - back);
        return LocalDate.toISODate(d);
    }

    function monthStart(iso) {
        var d = LocalDate.parse(iso);
        return LocalDate.toISODate(new Date(d.getFullYear(), d.getMonth(), 1));
    }

    function monthEnd(iso) {
        var d = LocalDate.parse(iso);
        return LocalDate.toISODate(new Date(d.getFullYear(), d.getMonth() + 1, 0));
    }

    function shiftMonth(iso, n) {
        var d = LocalDate.parse(iso);
        return LocalDate.toISODate(new Date(d.getFullYear(), d.getMonth() + n, Math.min(d.getDate(), 28)));
    }

    var MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July',
        'August', 'September', 'October', 'November', 'December'];
    var WEEKDAYS_LONG = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'];

    function longDate(iso) {
        var d = LocalDate.parse(iso);
        return WEEKDAYS_LONG[(d.getDay() + 6) % 7] + ', ' + d.getDate() + ' ' + MONTHS[d.getMonth()] + ' ' + d.getFullYear();
    }

    function shortDate(iso) {
        var d = LocalDate.parse(iso);
        return d.getDate() + ' ' + MONTHS[d.getMonth()].slice(0, 3);
    }

    /** The grid's first and last visible day, and the days to request. */
    function computeRange() {
        if (state.view === 'month') {
            var first = monthStart(state.anchor);
            var last = monthEnd(state.anchor);
            var gridStart = mondayOf(first);
            var gridEnd = addDays(mondayOf(last), 6);
            return { gridStart: gridStart, gridEnd: gridEnd, first: first, last: last };
        }
        var ws = mondayOf(state.anchor);
        return { gridStart: ws, gridEnd: addDays(ws, 6), first: ws, last: addDays(ws, 6) };
    }

    // ------------------------------------------------------------- colour

    function hexLuminance(hex) {
        if (typeof _wimiLuminance === 'function') return _wimiLuminance(hex);
        var parts = [hex.slice(1, 3), hex.slice(3, 5), hex.slice(5, 7)].map(function (h) {
            var s = parseInt(h, 16) / 255;
            return s <= 0.03928 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4);
        });
        return 0.2126 * parts[0] + 0.7152 * parts[1] + 0.0722 * parts[2];
    }

    // The two mix ratios are the ones themes.js uses for --color-primary-bg
    // (#322): toward white on a light theme, toward black on a dark one.
    // Named constants and a helper that returns only them, because
    // tests/test_web_derived_colour.py resolves every ratio handed to the
    // mixer statically and refuses an expression it cannot tell from a
    // channel offset.
    function chipBgRatio() {
        // Declared inside the helper on purpose: the guard resolves a
        // helper's return values against constants in its OWN body.
        var CHIP_BG_LIGHT = 0.85;
        var CHIP_BG_DARK = -0.68;
        return pageIsDark() ? CHIP_BG_DARK : CHIP_BG_LIGHT;
    }

    function mixChannels(hex, r) {
        var channels = [hex.slice(1, 3), hex.slice(3, 5), hex.slice(5, 7)].map(function (h) {
            var c = parseInt(h, 16);
            return Math.round(r >= 0 ? c + (255 - c) * r : c * (1 + r));
        });
        return '#' + channels.map(function (c) { return c.toString(16).padStart(2, '0'); }).join('');
    }

    function mixTowardTheme(hex) {
        if (typeof _wimiMixColor === 'function') return _wimiMixColor(hex, chipBgRatio());
        return mixChannels(hex, chipBgRatio());
    }

    /** Is the current theme dark? Read off the painted page background. */
    function pageIsDark() {
        var bg = getComputedStyle(document.body).backgroundColor || '';
        var m = /rgba?\((\d+),\s*(\d+),\s*(\d+)/.exec(bg);
        if (!m) return false;
        var hex = '#' + [m[1], m[2], m[3]].map(function (v) { return Number(v).toString(16).padStart(2, '0'); }).join('');
        return hexLuminance(hex) < 0.18;
    }

    /**
     * The chip's three colours from the exam's chosen colour: the border is
     * the colour itself, the fill is the colour mixed toward the page's own
     * background by luminance direction (#322's rule: light themes mix toward
     * white, dark ones toward black), and the text is black or white by the
     * fill's luminance. Written as custom properties so calendar.css paints
     * them; the student's hex never reaches a stylesheet literal.
     */
    function chipColours(hex) {
        var bg = mixTowardTheme(hex);
        var text = hexLuminance(bg) > 0.4 ? '#111111' : '#ffffff';
        return { bg: bg, border: hex, text: text };
    }

    function applyChipColour(node, exam) {
        if (exam && exam.color_hex && /^#[0-9a-f]{6}$/i.test(exam.color_hex)) {
            var c = chipColours(exam.color_hex.toLowerCase());
            node.style.setProperty('--cal-chip-bg', c.bg);
            node.style.setProperty('--cal-chip-border', c.border);
            node.style.setProperty('--cal-chip-text', c.text);
            node.setAttribute('data-coloured', 'exam');
        } else if (exam) {
            node.setAttribute('data-series', String(exam.series));
        } else {
            node.setAttribute('data-series', '0');
        }
    }

    // ------------------------------------------------------------- data

    // Labels and colours read EVERY exam, suspended ones included (#1054):
    // getCalendarRange returns a suspended exam's plans and sessions, and
    // looking them up among the active exams alone drew them as "No exam"
    // in grey.
    function examById(id) {
        var list = state.allExams.length ? state.allExams : state.exams;
        for (var i = 0; i < list.length; i++) if (list[i].id === id) return list[i];
        return null;
    }

    function examName(id) {
        var ex = examById(id);
        return ex ? ex.exam_name : 'No exam';
    }

    /** True for a plan dated before today that is still only planned (#1051). */
    function isOverdue(p) {
        return p.status === 'planned' && p.planned_date < LocalDate.today();
    }

    function indexByDay() {
        var map = new Map();
        function bucket(day) {
            if (!map.has(day)) map.set(day, { planned: [], sessions: [], examDates: [], ghosts: [] });
            return map.get(day);
        }
        // The day each started plan is drawn on, keyed by its session.
        var planDayBySession = new Map();
        state.planned.forEach(function (p) {
            bucket(p.planned_date).planned.push(p);
            if (p.review_session_id !== null && p.review_session_id !== undefined) {
                planDayBySession.set(p.review_session_id, p.planned_date);
            }
        });
        state.sessions.forEach(function (s) {
            var day = String(s.date_encountered).slice(0, 10);
            // A session that came from a plan is drawn once, from the plan's
            // chip -- but only when it was studied ON the planned day. Dated
            // anywhere else, it is drawn on its own day, the day analytics,
            // the streak and the heatmap count (#1053, #286); the plan's chip
            // still marks its own day as started. A plan outside the range
            // is not in planDayBySession, so its session is drawn too.
            var linked = s.planned_session_id !== null && s.planned_session_id !== undefined;
            if (!linked || planDayBySession.get(s.id) !== day) bucket(day).sessions.push(s);
        });
        state.examDates.forEach(function (e) { bucket(String(e.exam_date).slice(0, 10)).examDates.push(e); });
        state.proposals.forEach(function (p) {
            (p.ghosts || []).forEach(function (g) { bucket(g.date).ghosts.push({ proposal: p, ghost: g }); });
        });
        state.byDay = map;
    }

    async function loadExams() {
        // Every exam, suspended ones too (#1054). The plan dialog offers
        // ACTIVE exams only: a suspended exam takes no new plans. The Exam
        // filter lists every exam, a suspended one labelled so, because its
        // existing plans can still be viewed (owner, 2026-11-17: "Filter
        // only."). Its items keep their name and colour, and the legend names
        // it, marked suspended, while it has something in view.
        // Active exams keep the series slot they had (counted over the
        // active list, in the same order), so no chip changes colour.
        var exams = await api.getAllExamContexts(false);
        var active = 0, suspended = 0;
        var rows = exams || [];
        var activeCount = rows.filter(function (ex) { return ex.is_active !== false; }).length;
        state.allExams = rows.map(function (ex) {
            var isActive = ex.is_active !== false;
            var slot = isActive ? active++ : activeCount + suspended++;
            return { id: ex.id, exam_name: ex.exam_name, color_hex: ex.color_hex || null,
                     exam_date: ex.exam_date || null, is_active: isActive,
                     series: (slot % SERIES_SLOTS) + 1 };
        });
        state.exams = state.allExams.filter(function (ex) { return ex.is_active; });
    }

    async function loadRange() {
        var r = computeRange();
        // #1055: only the newest load may draw. An older range answering
        // after a newer one (Prev pressed twice quickly, an assistant's
        // reload racing a key) would otherwise overwrite the newer data.
        var ticket = ++state.rangeRequest;
        var params = state.examFilter ? { exam_context_id: state.examFilter } : {};
        var data = await api.getCalendarRange(r.gridStart, r.gridEnd, params);
        if (ticket !== state.rangeRequest) return false;
        var marks = await loadMarks(data.planned || [], data.sessions || []);
        if (ticket !== state.rangeRequest) return false;
        state.planMarks = marks.plans;
        state.sessionMarks = marks.sessions;
        state.rangeStart = r.gridStart;
        state.rangeEnd = r.gridEnd;
        state.planned = data.planned || [];
        state.sessions = data.sessions || [];
        state.examDates = data.exam_dates || [];
        state.proposals = data.proposals || [];
        indexByDay();
        return true;
    }

    // ------------------------------------------------- assistant marks

    /**
     * The assistant's marks on what the range shows (#1117 Wave 4): a plan
     * it made or changed, a session it made or changed. Read with the
     * range; a failed read draws no bubble.
     */
    async function loadMarks(planned, sessions) {
        var out = { plans: new Map(), sessions: new Map() };
        if (typeof AssistantMark === 'undefined') return out;
        var planIds = planned.filter(function (p) { return p.id !== null && p.id !== undefined; })
            .map(function (p) { return p.id; });
        var sessionIds = sessions.map(function (s) { return s.id; });
        var read = await Promise.all([
            AssistantMark.fetchMarks('planned_session', planIds),
            AssistantMark.fetchMarks('review_session', sessionIds)
        ]);
        AssistantMark.byTarget(read[0]).forEach(function (list, id) { out.plans.set(id, AssistantMark.newest(list)); });
        AssistantMark.byTarget(read[1]).forEach(function (list, id) { out.sessions.set(id, AssistantMark.newest(list)); });
        return out;
    }

    function markOf(item, kind) {
        if (item.id === null || item.id === undefined) return null;
        var map = kind === 'planned' ? state.planMarks : state.sessionMarks;
        return (map && map.get(Number(item.id))) || null;
    }

    /** The bubble after a day panel row's chip, with Undo where it can work. */
    function mountMark(head, item, kind) {
        var mark = markOf(item, kind);
        if (!mark || typeof AssistantMark === 'undefined') return;
        AssistantMark.mount(head, mark, {
            key: (kind === 'planned' ? 'cal-plan-mark-' : 'cal-session-mark-') + item.id,
            where: 'after',
            fieldLabel: kind === 'planned' ? 'this plan' : 'this session',
            confirm: AssistantMark.confirmFor(mark),
            onUndone: function () { reload(); },
            onRefused: function () {}
        });
    }

    /**
     * The student saved the plan dialog (#1117 decision 3): every field they
     * changed loses the assistant's mark, and a field they left alone keeps
     * it. Resolves once the store has it.
     */
    async function planEdited(planId, before, payload) {
        if (typeof AssistantMark === 'undefined' || planId === null || planId === undefined) return;
        var changed = Object.keys(payload).filter(function (k) {
            var was = before[k] === undefined ? null : before[k];
            var now = payload[k] === undefined ? null : payload[k];
            return String(was) !== String(now);
        });
        for (var i = 0; i < changed.length; i++) {
            await AssistantMark.edited('planned_session', planId, changed[i]);
        }
    }

    async function loadTemplates() {
        try {
            state.templates = await api.getSessionTemplates({});
        } catch (err) {
            console.warn('Templates could not be loaded:', err);
            state.templates = [];
        }
    }

    async function loadBanks(examId) {
        if (!examId) { state.banks = []; state.otherBanks = []; return; }
        try {
            // #989: the banks listed on this exam by id, and the profile's
            // other banks, which the select offers under their own heading.
            var both = await Promise.all([
                api.getQuestionSourcesForExam(examId),
                api.getQuestionSources()
            ]);
            state.banks = both[0] || [];
            var on = new Set(state.banks.map(function (b) { return b.id; }));
            // Banks listed on another exam; one on no exam is relisted from Settings.
            state.otherBanks = (both[1] || []).filter(function (b) {
                return !on.has(b.id) && (b.exam_ids || []).length > 0;
            });
        } catch (err) {
            console.warn('Question banks could not be loaded:', err);
            state.banks = [];
            state.otherBanks = [];
        }
    }

    // ------------------------------------------------------------- render

    function text(tag, content, className) {
        var n = document.createElement(tag);
        if (className) n.className = className;
        if (content !== undefined && content !== null) n.textContent = content;
        return n;
    }

    function clear(node) { while (node.firstChild) node.removeChild(node.firstChild); }

    function renderRange() {
        var r = computeRange();
        var a = LocalDate.parse(state.anchor);
        if (state.view === 'month') {
            el.range.textContent = MONTHS[a.getMonth()] + ' ' + a.getFullYear();
        } else {
            el.range.textContent = 'Week of ' + shortDate(r.first) + ' to ' + shortDate(r.last) + ' ' + LocalDate.parse(r.last).getFullYear();
        }
        var monthRadio = $('cal-view-month'), weekRadio = $('cal-view-week');
        if (monthRadio) monthRadio.checked = state.view === 'month';
        if (weekRadio) weekRadio.checked = state.view === 'week';
    }

    function chipFor(item, kind) {
        var btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'cal-event';
        btn.setAttribute('data-kind', kind);
        var exam = examById(item.exam_context_id);
        applyChipColour(btn, exam);
        // A session row carries its exam's name from the join, so it is
        // labelled even if the exam list could not name it (#1054).
        var label = exam ? exam.exam_name : (item.exam_name || 'No exam');
        if (kind === 'planned') {
            btn.appendChild(text('span', 'Planned', 'cal-event-tag'));
            if (item.series_id !== null && item.series_id !== undefined) {
                btn.appendChild(text('span', 'weekly', 'cal-event-tag cal-event-series'));
            }
            // Overdue in words, so it is never colour alone and is part of
            // the chip's accessible name (#1051, #778 decision 3).
            if (isOverdue(item)) {
                btn.appendChild(text('span', 'overdue', 'cal-event-tag cal-event-overdue'));
                btn.setAttribute('data-overdue', 'true');
            }
            if (item.status === 'started') btn.appendChild(text('span', 'started', 'cal-event-tag'));
            if (item.status === 'skipped') btn.appendChild(text('span', 'skipped', 'cal-event-tag'));
            if (item.status === 'cancelled') btn.appendChild(text('span', 'canceled', 'cal-event-tag'));
            // Said in words on the chip, so it is part of its name (#1117).
            if (markOf(item, 'planned')) btn.appendChild(text('span', 'by the assistant', 'cal-event-tag cal-event-assistant'));
            btn.appendChild(text('span', label + (item.title ? ': ' + item.title : ''), 'cal-event-label'));
            if (item.planned_start_time) btn.appendChild(text('span', item.planned_start_time, 'cal-event-time'));
            btn.setAttribute('data-planned-id', item.id === null ? '' : String(item.id));
            if (item.series_id !== null && item.series_id !== undefined) btn.setAttribute('data-series-id', String(item.series_id));
        } else {
            if (markOf(item, 'past')) btn.appendChild(text('span', 'by the assistant', 'cal-event-tag cal-event-assistant'));
            btn.appendChild(text('span', label + (item.session_name ? ': ' + item.session_name : ''), 'cal-event-label'));
            // #831 Wave 2 (owner): a new session with nothing logged says so;
            // its counted totals show from the first entry on.
            var nothingYet = item.totals_source === 'logged' && Number(item.total_questions) === 0;
            btn.appendChild(text('span', nothingYet ? 'Nothing logged yet'
                : item.total_incorrect + ' of ' + item.total_questions + ' missed', 'cal-event-time'));
            btn.setAttribute('data-session-id', String(item.id));
        }
        btn.setAttribute('data-date', kind === 'planned' ? item.planned_date : String(item.date_encountered).slice(0, 10));
        btn.addEventListener('click', function (evt) {
            evt.stopPropagation();
            selectDay(btn.getAttribute('data-date'), true);
        });
        return btn;
    }

    function ghostChipFor(entry) {
        var exam = examById(entry.proposal.exam_context_id);
        var chip = CalendarProposals.ghostChip(entry, exam ? exam.exam_name : 'No exam', function (day) {
            selectDay(day, true);
        });
        applyChipColour(chip, exam);
        return chip;
    }

    async function acceptProposal(proposal, edits) {
        try {
            await api.acceptProposals([proposal.id], edits, 'calendar');
            showStatus('Accepted: ' + (proposal.sentence || proposal.title));
        } catch (err) {
            showError('The proposal was not accepted: ' + (err && err.message ? err.message : err));
        }
        await reload();
        keepFocusInDayPanel();
    }

    async function rejectProposal(proposal, note) {
        try {
            await api.rejectProposal(proposal.id, note);
            showStatus('Rejected: ' + (proposal.sentence || proposal.title));
        } catch (err) {
            showError('The proposal was not rejected: ' + (err && err.message ? err.message : err));
        }
        await reload();
        keepFocusInDayPanel();
    }

    /**
     * After Accept or Reject the card that held focus is gone, so focus fell
     * to <body> (#1056 item 3). Give it to the day's heading, the place the
     * decision was made, unless something already holds it.
     */
    function keepFocusInDayPanel() {
        var active = document.activeElement;
        var loose = !active || active === document.body || !document.contains(active);
        if (loose && !el.dayPanel.hidden) el.dayHeading.focus();
    }

    /**
     * What a day's cell draws as chips: proposals first, so a waiting
     * decision is never the chip hidden behind "+N more", then plans, then
     * sessions. A CANCELLED plan is not drawn (#1049): it is a removed
     * occurrence, and the day panel still lists it as cancelled.
     */
    function gridItems(bucket) {
        if (!bucket) return [];
        return bucket.ghosts.map(function (g) { return { kind: 'proposal', item: g }; })
            .concat(bucket.planned.filter(function (p) { return p.status !== 'cancelled'; })
                .map(function (p) { return { kind: 'planned', item: p }; }))
            .concat(bucket.sessions.map(function (s) { return { kind: 'past', item: s }; }));
    }

    function weekdayIndex(day) { return (LocalDate.parse(day).getDay() + 6) % 7; }   // Monday = 0

    /**
     * The nearest day that has a visible cell (#1056 item 1). With weekends
     * hidden, a Saturday or Sunday has a `hidden` cell, and focusing it does
     * nothing: a grid whose only Tab stop is hidden cannot be reached at
     * all. Week view moves to that week's Friday; month view stays inside
     * the month (August 2026 starts on a Saturday: its 1st and 2nd go to
     * Monday the 3rd). Identity whenever weekends are shown, so the arrow
     * and page keys of #1025 are untouched there.
     */
    function visibleDay(day) {
        if (state.showWeekends) return day;
        var wd = weekdayIndex(day);
        if (wd < 5) return day;
        var friday = addDays(day, -(wd - 4));
        var monday = addDays(day, 7 - wd);
        if (state.view === 'month' && friday.slice(0, 7) !== day.slice(0, 7)) return monday;
        return friday;
    }

    // Reads the button pressed, not a variable: renderGrid's `var more` is
    // one binding for the whole loop, so a closure over it named the LAST
    // day's button and "+N more" opened the wrong day.
    function onDayButtonClick(evt) {
        evt.stopPropagation();
        selectDay(evt.currentTarget.getAttribute('data-date'), true);
    }

    /** A cell's accessible name, counting only what is really there (#1056 item 5). */
    function cellLabel(day, bucket, weekendCount) {
        var parts = [longDate(day)];
        if (bucket) {
            bucket.examDates.forEach(function (e) { parts.push('exam day for ' + e.exam_name); });
            var planned = bucket.planned.filter(function (p) { return p.status !== 'cancelled'; });
            var n = planned.length + bucket.sessions.length;
            if (n) parts.push(n + (n === 1 ? ' item' : ' items'));
            var overdue = planned.filter(isOverdue).length;
            if (overdue) parts.push(overdue + ' overdue');
            if (bucket.ghosts.length) parts.push(bucket.ghosts.length + ' proposed by an assistant');
        }
        if (weekendCount) parts.push(weekendCount + ' on the weekend');
        return parts.join(', ');
    }

    function renderGrid() {
        var r = computeRange();
        clear(el.gridBody);
        var today = LocalDate.today();
        var day = r.gridStart;
        var focusTarget = state.focusedDay && state.focusedDay >= r.gridStart && state.focusedDay <= r.gridEnd
            ? state.focusedDay : (today >= r.gridStart && today <= r.gridEnd ? today : r.first);
        focusTarget = visibleDay(focusTarget);
        state.focusedDay = focusTarget;
        var columns = state.showWeekends ? 7 : 5;
        document.querySelectorAll('.cal-grid th.cal-weekend').forEach(function (th) { th.hidden = !state.showWeekends; });
        while (day <= r.gridEnd) {
            var tr = document.createElement('tr');
            tr.setAttribute('role', 'row');
            for (var i = 0; i < 7; i++) {
                var td = document.createElement('td');
                td.setAttribute('role', 'gridcell');
                td.setAttribute('data-date', day);
                td.tabIndex = day === focusTarget ? 0 : -1;
                td.setAttribute('aria-selected', state.selectedDay === day ? 'true' : 'false');
                if (day === today) td.classList.add('cal-today');
                if (state.view === 'month' && (day < r.first || day > r.last)) td.classList.add('cal-outside');
                if (i >= 5) { td.classList.add('cal-weekend'); if (!state.showWeekends) td.hidden = true; }
                var d = LocalDate.parse(day);
                var num = text('span', String(d.getDate()), 'cal-day-number');
                td.appendChild(num);
                var bucket = state.byDay.get(day);
                if (bucket) {
                    bucket.examDates.forEach(function (e) {
                        var marker = text('span', 'Exam: ' + e.exam_name, 'cal-exam-date');
                        applyChipColour(marker, examById(e.exam_context_id));
                        td.appendChild(marker);
                    });
                    var list = document.createElement('ul');
                    list.className = 'cal-events';
                    var items = gridItems(bucket);
                    items.slice(0, MAX_CHIPS_PER_DAY).forEach(function (x) {
                        var li = document.createElement('li');
                        li.appendChild(x.kind === 'proposal' ? ghostChipFor(x.item) : chipFor(x.item, x.kind));
                        list.appendChild(li);
                    });
                    if (items.length) td.appendChild(list);
                    if (items.length > MAX_CHIPS_PER_DAY) {
                        var more = document.createElement('button');
                        more.type = 'button';
                        more.className = 'cal-more';
                        more.textContent = '+' + (items.length - MAX_CHIPS_PER_DAY) + ' more';
                        more.setAttribute('data-date', day);
                        more.addEventListener('click', onDayButtonClick);
                        td.appendChild(more);
                    }
                }
                var weekendCount = 0;
                if (!state.showWeekends && i === 4) {
                    // Hidden weekends would otherwise hide their plans with no
                    // trace (#1056 item 1): Friday says how many, and its
                    // button opens the first weekend day that has any.
                    var sat = addDays(day, 1), sun = addDays(day, 2);
                    var satCount = gridItems(state.byDay.get(sat)).length;
                    weekendCount = satCount + gridItems(state.byDay.get(sun)).length;
                    if (weekendCount) {
                        var wk = document.createElement('button');
                        wk.type = 'button';
                        wk.className = 'cal-more cal-weekend-more';
                        wk.textContent = weekendCount + ' on the weekend';
                        wk.setAttribute('data-date', satCount ? sat : sun);
                        wk.addEventListener('click', onDayButtonClick);
                        td.appendChild(wk);
                    }
                }
                td.setAttribute('aria-label', cellLabel(day, bucket, weekendCount));
                td.addEventListener('click', onCellClick);
                td.addEventListener('keydown', onCellKeydown);
                tr.appendChild(td);
                day = addDays(day, 1);
            }
            el.gridBody.appendChild(tr);
        }
        el.grid.setAttribute('aria-colcount', String(columns));
    }

    function renderLegend() {
        clear(el.legendList);
        // A suspended exam is named only while something of it is in view,
        // and says it is suspended (#1054).
        var inView = new Set();
        state.planned.forEach(function (p) { if (p.status !== 'cancelled') inView.add(p.exam_context_id); });
        state.sessions.forEach(function (s) { inView.add(s.exam_context_id); });
        var shown = state.allExams.length ? state.allExams.filter(function (ex) {
            return ex.is_active || inView.has(ex.id);
        }) : state.exams;
        if (!shown.length) { el.legendEmpty.classList.remove('hidden'); return; }
        el.legendEmpty.classList.add('hidden');
        shown.forEach(function (ex) {
            var li = document.createElement('li');
            var swatch = text('span', '', 'cal-swatch');
            swatch.setAttribute('aria-hidden', 'true');
            applyChipColour(swatch, ex);
            li.appendChild(swatch);
            li.appendChild(text('span', ex.is_active === false ? ex.exam_name + ' (suspended)' : ex.exam_name));
            el.legendList.appendChild(li);
        });
    }

    function renderExamFilter() {
        var current = state.examFilter;
        clear(el.examFilter);
        el.examFilter.appendChild(text('option', 'All exams')).value = '';
        // Suspended exams are listed too, to view their plans (#1054).
        (state.allExams.length ? state.allExams : state.exams).forEach(function (ex) {
            var o = text('option', ex.is_active === false ? ex.exam_name + ' (suspended)' : ex.exam_name);
            o.value = String(ex.id);
            el.examFilter.appendChild(o);
        });
        el.examFilter.value = current ? String(current) : '';
    }

    function actionButton(label, className, handler) {
        var b = document.createElement('button');
        b.type = 'button';
        b.className = 'btn btn-sm ' + (className || 'btn-secondary');
        b.textContent = label;
        b.addEventListener('click', handler);
        return b;
    }

    function renderDayPanel() {
        if (!state.selectedDay) { el.dayPanel.hidden = true; return; }
        el.dayPanel.hidden = false;
        el.dayHeading.textContent = longDate(state.selectedDay);
        // A kept proposal card is moved into a new <li> below, and detaching
        // it blurs whatever the student was typing into. Remember the focus
        // (and caret) before the list is cleared, and give it back once the
        // card is attached again (#984 review of PR #1002).
        var active = document.activeElement;
        var keptFocus = null;
        if (active && active !== document.body && el.dayList.contains(active)) {
            keptFocus = { node: active, start: null, end: null };
            try {
                keptFocus.start = active.selectionStart;
                keptFocus.end = active.selectionEnd;
            } catch (err) { /* not a text control */ }
        }
        clear(el.dayList);
        var bucket = state.byDay.get(state.selectedDay) || { planned: [], sessions: [], examDates: [], ghosts: [] };
        bucket.examDates.forEach(function (e) {
            var li = document.createElement('li');
            li.className = 'cal-day-item cal-day-exam-date';
            li.appendChild(text('strong', 'Exam day: ' + e.exam_name));
            el.dayList.appendChild(li);
        });
        CalendarProposals.renderDayCards(el.dayList, bucket.ghosts,
            { onAccept: acceptProposal, onReject: rejectProposal });
        bucket.planned.forEach(function (p) {
            var li = document.createElement('li');
            li.className = 'cal-day-item';
            li.setAttribute('data-planned-id', p.id === null ? '' : String(p.id));
            var head = text('div', '', 'cal-day-item-head');
            var chip = chipFor(p, 'planned');
            chip.disabled = true;
            head.appendChild(chip);
            li.appendChild(head);
            mountMark(head, p, 'planned');
            var meta = [];
            if (p.planned_start_time) meta.push('at ' + p.planned_start_time);
            if (p.planned_duration_minutes) meta.push(p.planned_duration_minutes + ' min');
            if (p.planned_questions) meta.push(p.planned_questions + ' questions');
            // The stored value is 'cancelled' (m033's CHECK); the page says it
            // in American English (#1070).
            if (p.status !== 'planned') meta.push(p.status === 'cancelled' ? 'canceled' : p.status);
            if (isOverdue(p)) meta.push('overdue: planned for ' + shortDate(p.planned_date) + ' and not started');
            if (meta.length) li.appendChild(text('p', meta.join(' · '), 'cal-day-meta'));
            if (p.notes) li.appendChild(text('p', p.notes, 'cal-day-notes'));
            var actions = text('div', '', 'cal-day-actions');
            if (p.status === 'planned') {
                actions.appendChild(actionButton('Start', 'btn-primary', function () { startPlan(p); }));
                actions.appendChild(actionButton('Edit', null, function (evt) {
                    // Cancel and Escape give focus back to this button (#1056 item 3).
                    dialogInvoker = evt.currentTarget;
                    openPlanDialog(p);
                }));
                actions.appendChild(actionButton('Skip', null, function () { markPlan(p, 'skipped'); }));
            } else if (p.status === 'started' && p.review_session_id) {
                var open = document.createElement('a');
                open.className = 'btn btn-sm btn-secondary';
                open.href = 'question_entry.html?session_id=' + encodeURIComponent(p.review_session_id);
                open.textContent = 'Open session';
                actions.appendChild(open);
            } else if (p.status === 'skipped' || p.status === 'cancelled') {
                actions.appendChild(actionButton('Plan again', null, function () { markPlan(p, 'planned'); }));
            }
            // A cancelled occurrence IS a removed one (#1049): Remove would
            // only cancel it again and change nothing, so it is not offered.
            // Plan again above is the way back. A cancelled one-off plan can
            // still be deleted outright.
            var occurrence = p.series_id !== null && p.series_id !== undefined;
            var removedOccurrence = p.status === 'cancelled' && occurrence;
            // An occurrence with no row of its own is removed like one with a
            // row: confirmRemove materialises it, then cancels that date
            // (#1043). A started occurrence is history, so it has no Remove
            // for its date; the series' own control below still reaches it.
            var removable = occurrence ? (!removedOccurrence && p.status !== 'started') : p.id !== null;
            if (removable) {
                var removeButton = actionButton('Remove', 'btn-danger-text', function (evt) {
                    removeInvoker = evt.currentTarget;
                    openRemoveDialog(p);
                });
                removeButton.setAttribute('data-action', 'remove');
                actions.appendChild(removeButton);
            }
            // The whole series, reachable from every one of its occurrences
            // (#1043), asking each time what to do with it (#1003).
            if (occurrence) {
                var seriesButton = actionButton('Remove series', 'btn-danger-text', function (evt) {
                    seriesInvoker = evt.currentTarget;
                    openSeriesDialog(p);
                });
                seriesButton.setAttribute('data-action', 'remove-series');
                actions.appendChild(seriesButton);
            }
            li.appendChild(actions);
            el.dayList.appendChild(li);
        });
        bucket.sessions.forEach(function (s) {
            var li = document.createElement('li');
            li.className = 'cal-day-item';
            var head = text('div', '', 'cal-day-item-head');
            var chip = chipFor(s, 'past');
            chip.disabled = true;
            head.appendChild(chip);
            li.appendChild(head);
            mountMark(head, s, 'past');
            var actions = text('div', '', 'cal-day-actions');
            var open = document.createElement('a');
            open.className = 'btn btn-sm btn-secondary';
            open.href = 'question_entry.html?session_id=' + encodeURIComponent(s.id);
            open.textContent = 'Open session';
            actions.appendChild(open);
            li.appendChild(actions);
            el.dayList.appendChild(li);
        });
        var empty = !bucket.planned.length && !bucket.sessions.length && !bucket.examDates.length &&
            !bucket.ghosts.length;
        el.dayEmpty.classList.toggle('hidden', !empty);
        if (keptFocus && keptFocus.node.isConnected) {
            keptFocus.node.focus();
            if (keptFocus.start !== null && keptFocus.start !== undefined) {
                try { keptFocus.node.setSelectionRange(keptFocus.start, keptFocus.end); }
                catch (err) { /* not a text control */ }
            }
        }
    }

    function render() {
        renderRange();
        renderGrid();
        renderLegend();
        renderDayPanel();
    }

    function showStatus(message) {
        el.status.textContent = message;
        el.status.classList.remove('hidden');
    }

    function showError(message) {
        state.error = message;
        el.errorText.textContent = message;
        el.error.classList.remove('hidden');
    }

    // ------------------------------------------------------------- interaction

    function selectDay(day, focusPanel) {
        state.selectedDay = day;
        state.focusedDay = day;
        renderGrid();
        renderDayPanel();
        if (focusPanel) el.dayHeading.focus();
    }

    function onCellClick(evt) {
        var td = evt.currentTarget;
        selectDay(td.getAttribute('data-date'), true);
    }

    function focusDay(day) {
        // PageUp/PageDown keep the day of the month and can name a hidden
        // weekend cell, which focus() silently ignores (#1056 item 1).
        day = visibleDay(day);
        var r = computeRange();
        if (day < r.gridStart || day > r.gridEnd) {
            // Crossing the grid's edge reloads the range. renderGrid()
            // destroys the cell that held focus, so by the time reload()
            // looks, document.activeElement is <body> and its TD check would
            // leave the keyboard user nowhere (measured: ArrowLeft from a
            // Monday in week view). Remember the intent instead.
            state.anchor = day;
            state.focusedDay = day;
            state.refocusAfterReload = true;
            reload();
            return;
        }
        state.focusedDay = day;
        renderGrid();
        var cell = el.gridBody.querySelector('td[data-date="' + day + '"]');
        if (cell) cell.focus();
    }

    function onCellKeydown(evt) {
        var day = evt.currentTarget.getAttribute('data-date');
        var step = state.showWeekends ? 1 : null;
        switch (evt.key) {
            case 'ArrowRight': evt.preventDefault(); focusDay(nextVisible(day, 1)); break;
            case 'ArrowLeft': evt.preventDefault(); focusDay(nextVisible(day, -1)); break;
            case 'ArrowDown': evt.preventDefault(); focusDay(addDays(day, 7)); break;
            case 'ArrowUp': evt.preventDefault(); focusDay(addDays(day, -7)); break;
            case 'Home': evt.preventDefault(); focusDay(mondayOf(day)); break;
            case 'End': evt.preventDefault(); focusDay(addDays(mondayOf(day), state.showWeekends ? 6 : 4)); break;
            case 'PageDown': evt.preventDefault(); focusDay(state.view === 'month' ? shiftMonth(day, 1) : addDays(day, 7)); break;
            case 'PageUp': evt.preventDefault(); focusDay(state.view === 'month' ? shiftMonth(day, -1) : addDays(day, -7)); break;
            case 'Enter': case ' ': evt.preventDefault(); selectDay(day, true); break;
            default: void step;
        }
    }

    function nextVisible(day, dir) {
        var candidate = addDays(day, dir);
        if (!state.showWeekends) {
            var wd = (LocalDate.parse(candidate).getDay() + 6) % 7;
            if (wd >= 5) candidate = addDays(candidate, dir > 0 ? (7 - wd) : -(wd - 4));
        }
        return candidate;
    }

    async function reload() {
        try {
            // Read BEFORE render(): renderGrid() destroys the cell that held
            // focus, so a check afterwards always sees <body>. An assistant
            // filing a proposal reloads at any moment (assistantEvent), and
            // a keyboard user must keep their place (#984 review of PR #1002,
            // the #778 Wave 4 trap).
            var active = document.activeElement;
            var inGrid = !!(active && el.gridBody.contains(active));
            var focusTd = inGrid ? (active.tagName === 'TD' ? active : active.closest('td')) : null;
            // #1025: a key that crossed the grid's edge (focusDay) has
            // already set the day it wants and reloads with focus STILL on
            // the cell it left, because nothing has been redrawn yet. Reading
            // that cell here overwrote the intent with the old day, which is
            // outside the new range, so renderGrid() fell back to the range's
            // first cell (ArrowLeft from a Monday landed on the Monday
            // before). The cell is only the answer when no intent is pending:
            // an assistant's reload, or a proposal chip being re-found.
            if (!state.refocusAfterReload && focusTd && focusTd.getAttribute('data-date')) {
                state.focusedDay = focusTd.getAttribute('data-date');
            }
            var chipKey = inGrid && active.tagName !== 'TD' && active.getAttribute('data-proposal-id')
                ? { id: active.getAttribute('data-proposal-id'), date: active.getAttribute('data-date') }
                : null;
            // A newer load superseded this one (#1055): it draws, and it owns
            // refocusAfterReload, so this one leaves both alone.
            if (!(await loadRange())) return;
            render();
            var cell = el.gridBody.querySelector('td[data-date="' + state.focusedDay + '"]');
            var chip = chipKey ? el.gridBody.querySelector('[data-proposal-id="' + chipKey.id +
                '"][data-date="' + chipKey.date + '"]') : null;
            if (chip) chip.focus();
            else if (cell && (inGrid || state.refocusAfterReload)) cell.focus();
            state.refocusAfterReload = false;
        } catch (err) {
            showError('The calendar could not load this range: ' + (err && err.message ? err.message : err));
        }
    }

    function goPrev() {
        state.anchor = state.view === 'month' ? shiftMonth(state.anchor, -1) : addDays(state.anchor, -7);
        state.focusedDay = null;
        reload().then(function () { el.range.focus(); });
    }

    function goNext() {
        state.anchor = state.view === 'month' ? shiftMonth(state.anchor, 1) : addDays(state.anchor, 7);
        state.focusedDay = null;
        reload().then(function () { el.range.focus(); });
    }

    function goToday() {
        state.anchor = LocalDate.today();
        state.focusedDay = state.anchor;
        reload();
    }

    function onViewChange(evt) {
        state.view = evt.target.value === 'month' ? 'month' : 'week';
        reload();
    }

    function onFilterChange() {
        var v = el.examFilter.value;
        state.examFilter = v ? Number(v) : null;
        reload();
    }

    // ------------------------------------------------------------- plan dialog

    var planEls = {};
    // The control that opened each dialog, given focus back when it closes
    // without changing anything (#1056 item 3). Null means the toolbar's
    // "Plan a session" (plan dialog) or the day heading (remove dialog).
    var dialogInvoker = null;
    var removeInvoker = null;
    var seriesInvoker = null;

    function bindPlanDialog() {
        planEls.backdrop = $('cal-plan-modal');
        planEls.form = $('cal-plan-form');
        planEls.template = $('cal-plan-template');
        planEls.exam = $('cal-plan-exam');
        planEls.bank = $('cal-plan-bank');
        planEls.date = $('cal-plan-date');
        planEls.time = $('cal-plan-time');
        planEls.duration = $('cal-plan-duration');
        planEls.questions = $('cal-plan-questions');
        planEls.title = $('cal-plan-title-input');
        planEls.notes = $('cal-plan-notes');
        planEls.repeat = $('cal-plan-repeat');
        planEls.repeatFields = $('cal-repeat-fields');
        planEls.repeatEnd = $('cal-repeat-end');
        planEls.untilLabel = $('cal-repeat-until-label');
        planEls.until = $('cal-repeat-until');
        planEls.countLabel = $('cal-repeat-count-label');
        planEls.count = $('cal-repeat-count');
        planEls.error = $('cal-plan-error');
        planEls.cancel = $('cal-plan-cancel');
        planEls.titleHeading = $('cal-plan-title');
        planEls.dateHint = $('cal-plan-date-hint');

        planEls.cancel.addEventListener('click', closePlanDialog);
        planEls.form.addEventListener('submit', onPlanSubmit);
        planEls.repeat.addEventListener('change', function () {
            planEls.repeatFields.classList.toggle('hidden', !planEls.repeat.checked);
        });
        planEls.repeatEnd.addEventListener('change', function () {
            planEls.untilLabel.classList.toggle('hidden', planEls.repeatEnd.value !== 'until');
            planEls.countLabel.classList.toggle('hidden', planEls.repeatEnd.value !== 'count');
        });
        planEls.exam.addEventListener('change', function () {
            fillBanks(planEls.exam.value ? Number(planEls.exam.value) : null, null);
        });
        var saveTplBox = $('cal-plan-save-template');
        if (saveTplBox) {
            saveTplBox.addEventListener('change', function () {
                $('cal-plan-template-name-label').classList.toggle('hidden', !saveTplBox.checked);
                if (saveTplBox.checked) $('cal-plan-template-name').focus();
            });
        }
        planEls.template.addEventListener('change', applyChosenTemplate);
        planEls.backdrop.addEventListener('keydown', function (evt) {
            if (evt.key === 'Escape') { evt.preventDefault(); closePlanDialog(); }
        });
    }

    // A template fills the form when it is chosen, every field it covers,
    // including the ones it leaves empty; choosing None puts those fields back
    // to a fresh dialog's. Save then sends exactly what the form shows, and
    // the database never fills a field the dialog named (#1047). The title is
    // replaced only when it is empty or is the previous template's name, so a
    // title the student typed survives a change of template.
    function applyChosenTemplate() {
        var t = state.templates.filter(function (x) { return String(x.id) === planEls.template.value; })[0] || null;
        var previous = state.dialogTemplate;
        state.dialogTemplate = t;
        var examId = t ? (t.exam_context_id || null) : (state.examFilter || null);
        planEls.exam.value = examId ? String(examId) : '';
        if (planEls.exam.value !== (examId ? String(examId) : '')) planEls.exam.value = '';
        fillBanks(planEls.exam.value ? Number(planEls.exam.value) : null, t ? (t.question_source_id || null) : null);
        planEls.time.value = t && t.default_start_time ? t.default_start_time : '';
        setDuration(t ? t.default_duration_minutes : null);
        planEls.questions.value = t && t.default_questions ? String(t.default_questions) : '';
        var title = planEls.title.value.trim();
        if (!title || (previous && title === previous.name)) planEls.title.value = t ? t.name : '';
    }

    // The duration control is a list of presets, and a plan (an assistant's,
    // or a template's) may carry any length. Offer that length as its own
    // option rather than showing Untimed and saving NULL over it (#1050).
    function setDuration(minutes) {
        planEls.duration.querySelectorAll('option[data-custom]').forEach(function (o) { o.remove(); });
        var value = minutes ? String(minutes) : '';
        if (value && !Array.prototype.some.call(planEls.duration.options, function (o) { return o.value === value; })) {
            var o = text('option', value + ' minutes');
            o.value = value;
            o.setAttribute('data-custom', '');
            var after = Array.prototype.filter.call(planEls.duration.options, function (x) {
                return x.value && Number(x.value) > Number(value);
            })[0];
            planEls.duration.insertBefore(o, after || null);
        }
        planEls.duration.value = value;
    }

    function isOccurrence(plan) {
        return !!plan && plan.series_id !== null && plan.series_id !== undefined;
    }

    function fillSelect(select, firstLabel, rows, value, labelOf) {
        clear(select);
        var first = text('option', firstLabel);
        first.value = '';
        select.appendChild(first);
        rows.forEach(function (r) {
            var o = text('option', labelOf(r));
            o.value = String(r.id);
            select.appendChild(o);
        });
        select.value = value ? String(value) : '';
        if (select.value !== (value ? String(value) : '')) select.value = '';
    }

    async function fillBanks(examId, bankId) {
        await loadBanks(examId);
        fillSelect(planEls.bank, 'Any', state.banks, null, function (b) { return b.source_name; });
        if (state.otherBanks.length) {
            // Choosing one of these lists it on the exam when the plan is
            // saved (addQuestionSourceToExam); the bank is never copied.
            var group = document.createElement('optgroup');
            group.label = 'From your other exams';
            state.otherBanks.forEach(function (b) {
                var o = text('option', b.source_name);
                o.value = String(b.id);
                group.appendChild(o);
            });
            planEls.bank.appendChild(group);
        }
        planEls.bank.value = bankId ? String(bankId) : '';
        if (planEls.bank.value !== (bankId ? String(bankId) : '')) planEls.bank.value = '';
        planEls.bank.disabled = !examId;
    }

    // A bank picked from "From your other exams" is listed on the plan's exam
    // first, so the plan (and a template saved from it) passes the fit check.
    async function listChosenBankOnExam(payload) {
        if (!payload.question_source_id || !payload.exam_context_id) return;
        var other = state.otherBanks.some(function (b) { return b.id === payload.question_source_id; });
        if (!other) return;
        await api.addQuestionSourceToExam(payload.question_source_id, payload.exam_context_id);
        // #831 Wave 4 (owner, comment 14474): the bank may copy a results
        // format it already has on another exam (the format only).
        if (typeof BankFormatOffer !== 'undefined') {
            var bank = state.otherBanks.find(function (b) { return b.id === payload.question_source_id; });
            var exam = state.allExams.find(function (e) { return e.id === payload.exam_context_id; });
            // Said on the page like the other pages say it (review of PR
            // #1076, finding 9); the plan is saved either way.
            var copied = await BankFormatOffer.afterLink(payload.question_source_id,
                payload.exam_context_id, bank ? bank.source_name : '',
                exam ? exam.exam_name : '');
            if (copied) {
                showStatus(copied.copied
                    ? 'Copied the results format to ' + (exam ? exam.exam_name : 'that exam') + '.'
                    : 'The results format was not copied: ' + copied.error);
            }
        }
    }

    function openPlanDialog(plan) {
        state.editing = plan || null;
        planEls.titleHeading.textContent = plan ? 'Edit plan' : 'Plan a session';
        planEls.error.classList.add('hidden');
        fillSelect(planEls.template, 'None', state.templates, null, function (t) { return t.name; });
        planEls.template.closest('.form-group').classList.toggle('hidden', !state.templates.length || !!plan);
        var saveGroup = $('cal-plan-save-template-group');
        if (saveGroup) {
            saveGroup.classList.toggle('hidden', !!plan);
            $('cal-plan-save-template').checked = false;
            $('cal-plan-template-name').value = '';
            $('cal-plan-template-name-label').classList.add('hidden');
        }
        fillSelect(planEls.exam, 'No exam', state.exams, plan ? plan.exam_context_id : state.examFilter, function (e) { return e.exam_name; });
        state.dialogTemplate = null;
        planEls.date.value = plan ? plan.planned_date : (state.selectedDay || LocalDate.today());
        // An occurrence of a weekly series stays on its own day: the page
        // finds its row by series and day, so a moved one is drawn nowhere
        // (#1044). Read-only rather than disabled, so the field still takes
        // focus and its reason is read with it.
        var fixedDay = isOccurrence(plan);
        planEls.date.readOnly = fixedDay;
        planEls.dateHint.classList.toggle('hidden', !fixedDay);
        if (fixedDay) planEls.date.setAttribute('aria-describedby', 'cal-plan-date-hint');
        else planEls.date.removeAttribute('aria-describedby');
        planEls.time.value = plan && plan.planned_start_time ? plan.planned_start_time : '';
        setDuration(plan ? plan.planned_duration_minutes : null);
        planEls.questions.value = plan && plan.planned_questions ? String(plan.planned_questions) : '';
        planEls.title.value = plan && plan.title ? plan.title : '';
        planEls.notes.value = plan && plan.notes ? plan.notes : '';
        planEls.repeat.checked = false;
        planEls.repeatFields.classList.add('hidden');
        planEls.repeat.closest('.form-group').classList.toggle('hidden', !!plan);
        planEls.repeatFields.querySelectorAll('input[type="checkbox"]').forEach(function (c) { c.checked = false; });
        planEls.repeatEnd.value = 'never';
        planEls.untilLabel.classList.add('hidden');
        planEls.countLabel.classList.add('hidden');
        planEls.until.value = '';
        planEls.count.value = '';
        // A new plan starts on the filtered exam only if the exam list
        // offers it: a suspended exam's filter starts it on No exam (#1054).
        fillBanks(plan ? plan.exam_context_id : (planEls.exam.value ? Number(planEls.exam.value) : null),
                  plan ? plan.question_source_id : null);
        planEls.backdrop.hidden = false;
        planEls.backdrop.classList.add('active');
        planEls.date.focus();
    }

    function closePlanDialog() {
        planEls.backdrop.classList.remove('active');
        planEls.backdrop.hidden = true;
        state.editing = null;
        var back = dialogInvoker;
        dialogInvoker = null;
        if (back && back.isConnected && back.offsetParent !== null) back.focus();
        else el.planButton.focus();
    }

    function buildRrule() {
        if (!planEls.repeat.checked) return null;
        var days = Array.prototype.map.call(planEls.repeatFields.querySelectorAll('input[type="checkbox"]:checked'), function (c) { return c.value; });
        var rule = 'FREQ=WEEKLY';
        if (days.length) rule += ';BYDAY=' + days.join(',');
        if (planEls.repeatEnd.value === 'until' && planEls.until.value) rule += ';UNTIL=' + planEls.until.value.replace(/-/g, '');
        if (planEls.repeatEnd.value === 'count' && planEls.count.value) rule += ';COUNT=' + parseInt(planEls.count.value, 10);
        return rule;
    }

    // A series that ends before it starts, or after no sessions, falls on no
    // day; refuse it here with a sentence, as the database does (#1048).
    function repeatEndProblem() {
        if (!planEls.repeat.checked) return null;
        if (planEls.repeatEnd.value === 'until') {
            if (!planEls.until.value) return 'Choose the date the series ends, or set Ends to Never.';
            if (planEls.until.value < planEls.date.value) {
                return 'The series cannot end before it starts. Choose an end date on or after ' + longDate(planEls.date.value) + '.';
            }
        }
        if (planEls.repeatEnd.value === 'count') {
            var n = Number(planEls.count.value);
            if (!planEls.count.value || !Number.isInteger(n) || n < 1 || n > 520) {
                return 'A series ends after 1 to 520 sessions. Enter how many.';
            }
        }
        return null;
    }

    async function onPlanSubmit(evt) {
        evt.preventDefault();
        planEls.error.classList.add('hidden');
        if (!planEls.date.value) {
            planEls.error.textContent = 'Choose a date.';
            planEls.error.classList.remove('hidden');
            return;
        }
        var payload = {
            planned_date: planEls.date.value,
            exam_context_id: planEls.exam.value ? Number(planEls.exam.value) : null,
            question_source_id: planEls.bank.value ? Number(planEls.bank.value) : null,
            planned_start_time: planEls.time.value || null,
            planned_duration_minutes: planEls.duration.value ? Number(planEls.duration.value) : null,
            planned_questions: planEls.questions.value ? Number(planEls.questions.value) : null,
            title: planEls.title.value.trim() || null,
            notes: planEls.notes.value.trim() || null,
        };
        var ruleProblem = state.editing ? null : repeatEndProblem();
        if (ruleProblem) {
            planEls.error.textContent = ruleProblem;
            planEls.error.classList.remove('hidden');
            return;
        }
        try {
            await listChosenBankOnExam(payload);
            if (state.editing) {
                // An occurrence with no row of its own (id null) gets one
                // first, as Skip and Start do, and only that date changes
                // (#1043).
                var editId = await materialisedId(state.editing);
                await api.updatePlannedSession(editId, payload);
                await planEdited(editId, state.editing, payload);
            } else {
                payload.recurrence_rule = buildRrule();
                if (planEls.template.value) payload.template_id = Number(planEls.template.value);
                var saveTpl = $('cal-plan-save-template');
                if (saveTpl && saveTpl.checked) {
                    var tplName = $('cal-plan-template-name').value.trim();
                    if (!tplName) {
                        planEls.error.textContent = 'Give the template a name, or uncheck "save as a template".';
                        planEls.error.classList.remove('hidden');
                        return;
                    }
                    await api.createSessionTemplate({
                        name: tplName,
                        exam_context_id: payload.exam_context_id,
                        question_source_id: payload.question_source_id,
                        default_start_time: payload.planned_start_time,
                        default_duration_minutes: payload.planned_duration_minutes,
                        default_questions: payload.planned_questions,
                    });
                    await loadTemplates();
                }
                await api.createPlannedSession(payload);
            }
            state.selectedDay = payload.planned_date;
            // A plan saved for a day outside the grid moves the view there,
            // so the student sees what they just made (#1057 item 4).
            var shown = computeRange();
            if (payload.planned_date < shown.gridStart || payload.planned_date > shown.gridEnd) {
                state.anchor = payload.planned_date;
                state.focusedDay = payload.planned_date;
            }
            closePlanDialog();
            await reload();
            el.dayHeading.focus();
        } catch (err) {
            planEls.error.textContent = err && err.message ? err.message : String(err);
            planEls.error.classList.remove('hidden');
        }
    }

    // ------------------------------------------------------------- actions

    async function materialisedId(plan) {
        if (plan.id !== null && plan.id !== undefined) return plan.id;
        var child = await api.materialiseOccurrence(plan.series_id, plan.planned_date);
        return child.id;
    }

    // #1058: Start writes nothing. An occurrence with no row of its own is
    // named by its series and date, and startPlannedSession gives it a row
    // only when Session setup really creates the session, so a student who
    // backs out of Session setup leaves no trace.
    function startPlan(plan) {
        var url;
        if (plan.id !== null && plan.id !== undefined) {
            url = 'session_setup.html?planned_id=' + encodeURIComponent(plan.id);
        } else {
            url = 'session_setup.html?series_id=' + encodeURIComponent(plan.series_id)
                + '&occurrence_date=' + encodeURIComponent(plan.planned_date);
        }
        if (plan.exam_context_id) url += '&exam_id=' + encodeURIComponent(plan.exam_context_id);
        window.location.href = url;
    }

    async function markPlan(plan, status) {
        try {
            var id = await materialisedId(plan);
            await api.setPlannedSessionStatus(id, status);
            await reload();
            el.dayHeading.focus();
        } catch (err) {
            showError('The plan could not be updated: ' + (err && err.message ? err.message : err));
        }
    }

    var removeEls = {};

    function bindRemoveDialog() {
        removeEls.backdrop = $('cal-remove-modal');
        removeEls.text = $('cal-remove-text');
        removeEls.cancel = $('cal-remove-cancel');
        removeEls.confirm = $('cal-remove-confirm');
        removeEls.cancel.addEventListener('click', closeRemoveDialog);
        removeEls.confirm.addEventListener('click', confirmRemove);
        removeEls.backdrop.addEventListener('keydown', function (evt) {
            if (evt.key === 'Escape') { evt.preventDefault(); closeRemoveDialog(); }
        });
        bindDialogFocusGuards();
    }

    /**
     * #1056 item 2. A click on the backdrop, or on plain text inside a
     * dialog, moved focus to <body>: the dialog stayed open, and Escape --
     * listened for on the backdrop -- no longer reached it. So a press that
     * lands on nothing focusable keeps focus where it was (a dialog that
     * holds typed fields is not closed by a stray click), and Escape is
     * also heard at the document while either dialog is open.
     */
    function bindDialogFocusGuards() {
        var CONTROLS = 'input, select, textarea, button, a[href], label, [tabindex]';
        [planEls.backdrop, removeEls.backdrop, seriesEls.backdrop].forEach(function (backdrop) {
            backdrop.addEventListener('mousedown', function (evt) {
                var t = evt.target;
                if (!(t && t.closest && t.closest(CONTROLS))) evt.preventDefault();
            });
        });
        document.addEventListener('keydown', function (evt) {
            if (evt.key !== 'Escape' || evt.defaultPrevented) return;
            if (!seriesEls.backdrop.hidden) { evt.preventDefault(); closeSeriesDialog(); }
            else if (!removeEls.backdrop.hidden) { evt.preventDefault(); closeRemoveDialog(); }
            else if (!planEls.backdrop.hidden) { evt.preventDefault(); closePlanDialog(); }
        });
    }

    function openRemoveDialog(plan) {
        state.removing = plan;
        var series = plan.series_id !== null && plan.series_id !== undefined;
        removeEls.text.textContent = series
            ? 'This removes only ' + longDate(plan.planned_date) + ' from your calendar. The weekly ' +
              'series continues; Remove series ends or deletes the whole series.'
            : (plan.is_series
                ? 'This removes the whole weekly series and every occurrence of it.'
                : 'The plan is removed from your calendar. A session you already started stays in your history.');
        removeEls.backdrop.hidden = false;
        removeEls.backdrop.classList.add('active');
        // The non-destructive choice takes default focus (#1056 item 4):
        // Enter on a dialog that just opened must not remove anything.
        removeEls.cancel.focus();
    }

    function closeRemoveDialog() {
        removeEls.backdrop.classList.remove('active');
        removeEls.backdrop.hidden = true;
        state.removing = null;
        var back = removeInvoker;
        removeInvoker = null;
        if (back && back.isConnected && back.offsetParent !== null) back.focus();
        else el.dayHeading.focus();
    }

    async function confirmRemove() {
        var plan = state.removing;
        if (!plan) return;
        try {
            if (plan.series_id !== null && plan.series_id !== undefined) {
                // An occurrence: cancelling it is the per-date removal; the series stays.
                var id = await materialisedId(plan);
                await api.setPlannedSessionStatus(id, 'cancelled');
            } else {
                await api.deletePlannedSession(plan.id);
            }
            // The Remove button goes with the plan: focus the day instead.
            removeInvoker = null;
            closeRemoveDialog();
            await reload();
        } catch (err) {
            closeRemoveDialog();
            showError('The plan could not be removed: ' + (err && err.message ? err.message : err));
        }
    }

    // ------------------------------------------------------------- series dialog

    /*
     * Removing a whole weekly series asks each time (#1003, owner
     * 2026-11-17). planSeriesRemoval says what "End the series here" would
     * do -- plan_series_removal's rule, the one the assistant's removal
     * applies too -- so the dialog can name the dates:
     *   - 'end'    something was started: two choices, End (default) or
     *              Delete it entirely;
     *   - 'delete' nothing started: both choices would remove it, so the
     *              dialog says so and offers one Remove;
     *   - 'all'    every occurrence was started (a bounded series): there
     *              is nothing to end, so only Delete it entirely is offered.
     * Logged review sessions survive every path.
     */
    var seriesEls = {};

    function bindSeriesDialog() {
        seriesEls.backdrop = $('cal-series-modal');
        seriesEls.text = $('cal-series-text');
        seriesEls.choices = $('cal-series-choices');
        seriesEls.end = $('cal-series-end');
        seriesEls.del = $('cal-series-delete');
        seriesEls.endText = $('cal-series-end-text');
        seriesEls.deleteText = $('cal-series-delete-text');
        seriesEls.cancel = $('cal-series-cancel');
        seriesEls.confirm = $('cal-series-confirm');
        seriesEls.cancel.addEventListener('click', closeSeriesDialog);
        seriesEls.confirm.addEventListener('click', confirmSeriesRemove);
        seriesEls.end.addEventListener('change', syncSeriesConfirm);
        seriesEls.del.addEventListener('change', syncSeriesConfirm);
        seriesEls.backdrop.addEventListener('keydown', function (evt) {
            if (evt.key === 'Escape') { evt.preventDefault(); closeSeriesDialog(); }
        });
    }

    function startedPhrase(n) {
        return n === 1 ? 'the one you started' : 'the ' + n + ' you started';
    }

    function seriesChoice() {
        var mode = state.removingSeries && state.removingSeries.mode;
        if (mode === 'end') return seriesEls.del.checked ? 'delete' : 'end';
        return mode === 'all' ? 'delete' : 'end';
    }

    function syncSeriesConfirm() {
        if (!state.removingSeries) return;
        var mode = state.removingSeries.mode;
        if (mode === 'delete') seriesEls.confirm.textContent = 'Remove series';
        else seriesEls.confirm.textContent = seriesChoice() === 'delete' ? 'Delete series' : 'End series';
    }

    async function openSeriesDialog(occurrence) {
        var seriesId = occurrence.series_id;
        var plan = null;
        var mode;
        var failure = null;
        try {
            plan = await api.planSeriesRemoval(seriesId);
            mode = plan.action === 'end' ? 'end' : 'delete';
        } catch (err) {
            failure = err && err.message ? err.message : String(err);
            // plan_series_removal's one refusal of a real series: every
            // occurrence was started. Anything else is an error, not a choice.
            if (failure.indexOf('already been started') === -1) {
                seriesInvoker = null;
                showError('The series could not be read: ' + failure);
                return;
            }
            mode = 'all';
        }
        state.removingSeries = { seriesId: seriesId, mode: mode, plan: plan };
        if (mode === 'end') {
            var n = plan.started.length;
            seriesEls.text.textContent = 'You have started ' + (n === 1 ? 'one occurrence' : n + ' occurrences') +
                ' of this series. Choose what happens to the rest.';
            seriesEls.endText.textContent = 'Ends the series after ' + longDate(plan.until) + '; ' +
                startedPhrase(n) + (n === 1 ? ' stays' : ' stay') + ' on your calendar, and nothing from ' +
                longDate(plan.first_removed) + ' on is planned.';
            seriesEls.deleteText.textContent = 'Removes the series and every occurrence of it, ' +
                startedPhrase(n) + ' included. The sessions you logged stay in your history.';
            seriesEls.end.checked = true;
            seriesEls.del.checked = false;
            seriesEls.choices.classList.remove('hidden');
        } else if (mode === 'delete') {
            seriesEls.text.textContent = 'Nothing in this series has been started, so ending it and ' +
                'deleting it are the same: the series and every date it falls on are removed from ' +
                'your calendar.';
            seriesEls.choices.classList.add('hidden');
        } else {
            seriesEls.text.textContent = 'Every occurrence of this series has been started, so there ' +
                'is nothing left to end. Deleting it removes the series and every occurrence from ' +
                'your calendar; the sessions you logged stay in your history.';
            seriesEls.choices.classList.add('hidden');
        }
        syncSeriesConfirm();
        seriesEls.backdrop.hidden = false;
        seriesEls.backdrop.classList.add('active');
        // The non-destructive choice takes default focus, as in the Remove
        // dialog (#1056 item 4): Enter on a dialog that just opened changes nothing.
        seriesEls.cancel.focus();
    }

    function closeSeriesDialog() {
        seriesEls.backdrop.classList.remove('active');
        seriesEls.backdrop.hidden = true;
        state.removingSeries = null;
        var back = seriesInvoker;
        seriesInvoker = null;
        if (back && back.isConnected && back.offsetParent !== null) back.focus();
        else el.dayHeading.focus();
    }

    async function confirmSeriesRemove() {
        var pending = state.removingSeries;
        if (!pending) return;
        var choice = seriesChoice();
        try {
            if (choice === 'delete') await api.deletePlannedSession(pending.seriesId);
            else await api.endPlannedSeries(pending.seriesId);
            // The button that opened the dialog may be gone with the series.
            seriesInvoker = null;
            closeSeriesDialog();
            await reload();
            el.dayHeading.focus();
        } catch (err) {
            closeSeriesDialog();
            showError('The series could not be removed: ' + (err && err.message ? err.message : err));
        }
    }

    async function exportIcs() {
        try {
            var picked = await api.openCalendarExportDialog({ default_filename: 'wimi-calendar.ics' });
            if (!picked || !picked.file_path) return;   // cancelled
            var params = { dest_path: picked.file_path };
            if (state.examFilter) params.exam_context_id = state.examFilter;
            var out = await api.exportCalendarIcs(params);
            showStatus('Exported ' + out.event_count + (out.event_count === 1 ? ' event' : ' events') + ' to ' + out.file_path);
        } catch (err) {
            showError('The export failed: ' + (err && err.message ? err.message : err));
        }
    }

    // ------------------------------------------------------------- init

    function bindElements() {
        el.range = $('cal-range');
        el.grid = $('cal-grid');
        el.gridBody = $('cal-grid-body');
        el.dayPanel = $('cal-day-panel');
        el.dayHeading = $('cal-day-heading');
        el.dayList = $('cal-day-list');
        el.dayEmpty = $('cal-day-empty');
        el.legendList = $('cal-legend-list');
        el.legendEmpty = $('cal-legend-empty');
        el.examFilter = $('cal-exam-filter');
        el.planButton = $('cal-plan');
        el.exportButton = $('cal-export');
        el.status = $('cal-status');
        el.error = $('cal-error');
        el.errorText = $('cal-error-text');
    }

    async function init() {
        bindElements();
        bindPlanDialog();
        bindSeriesDialog();
        bindRemoveDialog();
        var failOpen = setTimeout(function () {
            if (!gateReleased) {
                showError('The calendar did not load. You can go back to the dashboard and try again.');
                markCalendarReady('Calendar could not load.');
            }
        }, GATE_FAIL_OPEN_MS);
        try {
            state.anchor = LocalDate.today();
            // "Review in Calendar" from the proposals page opens on the day.
            var asked = new URLSearchParams(window.location.search).get('date');
            // A day that does not exist (2026-02-30) parses by rolling over,
            // so it must also format back to itself, or the page falls back
            // to today (#1056 item 6).
            if (asked && /^\d{4}-\d{2}-\d{2}$/.test(asked) && !isNaN(LocalDate.parse(asked).getTime()) &&
                    LocalDate.toISODate(LocalDate.parse(asked)) === asked) {
                state.anchor = asked;
                state.selectedDay = asked;
                state.focusedDay = asked;
            }
            try {
                var prefs = await api.getUserPreferences();
                state.view = prefs && prefs.calendar_default_view === 'month' ? 'month' : 'week';
                state.showWeekends = !(prefs && prefs.show_weekend_in_calendar === false);
            } catch (err) {
                console.warn('Preferences could not be read; using the week view:', err);
            }
            await loadExams();
            renderExamFilter();
            await loadTemplates();
            await loadRange();

            $('cal-prev').addEventListener('click', goPrev);
            $('cal-next').addEventListener('click', goNext);
            $('cal-today').addEventListener('click', goToday);
            $('cal-view-month').addEventListener('change', onViewChange);
            $('cal-view-week').addEventListener('change', onViewChange);
            el.examFilter.addEventListener('change', onFilterChange);
            el.planButton.addEventListener('click', function () { openPlanDialog(null); });
            el.exportButton.addEventListener('click', exportIcs);

            render();
            clearTimeout(failOpen);
            markCalendarReady('Calendar ready.');
            // An assistant filing a proposal on another connection redraws
            // the range, so its ghost appears without a reload (#984).
            try {
                if (api.onAssistantEvent) api.onAssistantEvent(function () { reload(); });
            } catch (err) {
                console.warn("The assistant's waiting changes will appear on the next reload:", err);
            }
            // The first-run tour (#430), after the grid is drawn because every
            // anchor on this page is in the markup or drawn by render(). Behind
            // a typeof check and a try, so a broken tour cannot break the page.
            try {
                if (typeof WimiTour !== 'undefined') WimiTour.start('calendar');
            } catch (err) {
                console.error('Tour failed to start:', err);
            }
        } catch (err) {
            clearTimeout(failOpen);
            showError('The calendar could not load: ' + (err && err.message ? err.message : err));
            markCalendarReady('Calendar could not load.');
        }
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', init);
    } else {
        init();
    }
})();
