/**
 * WIMI Session Setup JavaScript
 * Phase 4 - Review Session Setup Page
 */

// =========================================================================
// Helpers
// =========================================================================

/**
 * Normalize a SQLite datetime string to a valid ISO 8601 UTC string.
 * SQLite datetime('now') returns "2026-03-12 14:30:00" (space, no T, no Z).
 * JS Date requires "2026-03-12T14:30:00Z" for reliable cross-engine parsing.
 */
function toISOUTC(str) {
    if (!str) return str;
    return str.replace(' ', 'T').replace(/T(\d{2}:\d{2}:\d{2})$/, 'T$1Z');
}

// =========================================================================
// State Management
// =========================================================================

const SessionState = {
    examContextId: null,
    examContext: null,
    sources: [],          // the banks listed on this exam (#989)
    otherSources: [],     // banks on other exams, offered to add
    allSources: [],       // every bank of the profile
    allExams: [],         // for the Add Source modal's exam checkboxes
previousSessions: [],
    // #202: the page of previous sessions on screen (0-based), and which
    // Previous / Next control moved it last, so the rebuilt pager can put
    // focus back on the same one. Only the render is paged.
    sessionsPage: 0,
    sessionsPagerLastStep: null,
    // #978: the sort and filters over previous sessions. For this page visit
    // only, never saved. They choose what is DRAWN; previousSessions above
    // stays the whole list in the bridge's order (recent activity first).
    sessionsView: { sort: 'recent', status: 'all', source: 'all', kind: 'all', query: '' },
    sessionsLoaded: false,
    // "The form is still markup." Cleared by markSessionSetupReady(), which is
    // also what removes `inert` from .session-page -- one flag, one gate, so
    // the flag can never say ready while the page still refuses input (#120).
    isLoading: true,
    // Latch so markSessionSetupReady() is idempotent; it is called from the
    // init `finally` and from the pre-`try` "no exam id" return.
    isPageReady: false,
    selectedSourceId: null,
    editingSourceId: null,
    sourceSelect: null,  // CustomSelect instance for new session form
    editSourceSelect: null  // CustomSelect instance for edit session modal
};

// =========================================================================
// Toast Notification System (reused from landing.js)
// =========================================================================

// Toasts are toast.js's (#417): one implementation, announced through a live
// region that exists before the first toast. `Toast` is its window global and
// takes the same calls this file's own copy did (and session_import.js's
// `Toast.show(message, type)`, which this file's copy misread as a type).
// session.css paints the card.
WimiToast.configure({
    look: 'card',
    testid: (type) => `session-toast-${type}`
});

// =========================================================================
// Modal Management
// =========================================================================

const Modal = {
    open(modalId) {
        const modal = document.getElementById(modalId);
        if (modal) {
            modal.classList.add('active');
            document.body.style.overflow = 'hidden';
        }
    },
    
    close(modalId) {
        const modal = document.getElementById(modalId);
        if (modal) {
            modal.classList.remove('active');
            document.body.style.overflow = '';
        }
    },
    
    initCloseHandlers(modalId, onClose) {
        const modal = document.getElementById(modalId);
        if (!modal) return;
        
        // Close on backdrop click
        modal.addEventListener('click', (e) => {
            if (e.target === modal) {
                this.close(modalId);
                if (onClose) onClose();
            }
        });
        
        // ESC key handler
        document.addEventListener('keydown', (e) => {
            if (e.key === 'Escape' && modal.classList.contains('active')) {
                this.close(modalId);
                if (onClose) onClose();
            }
        });
    }
};

// =========================================================================
// Utilities
// =========================================================================

function getUrlParam(param) {
    const urlParams = new URLSearchParams(window.location.search);
    return urlParams.get(param);
}

function formatDate(dateStr) {
    if (!dateStr) return 'Unknown';
    try {
        const [y, m, d] = dateStr.slice(0, 10).split('-').map(Number);
        if (!y || !m || !d) return dateStr;
        const date = new Date(y, m - 1, d);
        return date.toLocaleDateString('en-US', {
            year: 'numeric',
            month: 'short',
            day: 'numeric'
        });
    } catch {
        return dateStr;
    }
}


/**
 * The default for #session-date: the student's own calendar day (#286).
 *
 * This was `new Date().toISOString().split('T')[0]`, i.e. the UTC date, and
 * #session-date is a required field nobody is asked to confirm -- so west of
 * Greenwich every evening session was stored, and counted, under tomorrow.
 * `LocalDate` carries why that is the storage bug and not a display one.
 */
function getTodayDateString() {
    return LocalDate.today();
}

function getSourceTypeLabel(type) {
    const labels = {
        'commercial_prep': 'Commercial Prep',
        'official_prep': 'Official Prep',
        'textbook': 'Textbook',
        'online_platform': 'Online Platform',
        'practice_tests': 'Practice Tests',
        'previous_exams': 'Previous Exams',
        'tutoring_materials': 'Tutoring Materials',
        'flashcard_system': 'Flashcard System',
        'video_course': 'Video Course',
        'study_group': 'Study Group',
        'other': 'Other'
    };
    return labels[type] || type;
}

// =========================================================================
// Previous Sessions Rendering
// =========================================================================

/** A new session (#831 Wave 2): counted from its entries, finished by hand. */
function isLoggedSession(session) {
    return !!session && session.totals_source === 'logged';
}

function sessionCompletionPercent(session) {
    // A new session has no declared count to reach (#831 Wave 2): it is done
    // when it is finished, and nothing in between is a percentage.
    if (isLoggedSession(session)) return session.session_status === 'completed' ? 100 : 0;
    // A student can log more entries than the session first declared (the
    // add-entries flow exists for exactly that), so clamp: the percentage and
    // the bar stop at 100 while the raw LOGGED count below stays honest (11/10).
    return session.total_incorrect > 0
        ? Math.min(100, Math.round((session.entries_completed / session.total_incorrect) * 100))
        : 100;
}

/**
 * The card's badge, as a key: 'completed', 'abandoned' or 'in_progress'.
 * One rule for the badge and the Status filter (#978), so a card reading
 * "Complete" can never be left out of the Complete filter. Complete is
 * session_status 'completed' OR every incorrect question logged, which is
 * why it is not a plain read of session_status.
 */
function sessionStatusKey(session) {
    if (session.session_status === 'completed' || sessionCompletionPercent(session) >= 100) {
        return 'completed';
    }
    if (session.session_status === 'abandoned') return 'abandoned';
    return 'in_progress';
}

// =========================================================================
// Session kind (#998, owner 2026-11-17)
// =========================================================================
//
// A session is Practice or a Practice exam. A session made before the kind
// existed has none (session_kind null) and says "Unspecified": nothing is
// guessed from the bank. One table for the badge, the Kind filter and the
// Edit Session select, so the three cannot name a kind differently.

const SESSION_KIND_LABELS = {
    practice: 'Practice',
    practice_exam: 'Practice exam',
    unspecified: 'Unspecified'
};

/** 'practice', 'practice_exam' or 'unspecified' (a null kind). */
function sessionKindKey(session) {
    const kind = session && session.session_kind;
    return kind === 'practice' || kind === 'practice_exam' ? kind : 'unspecified';
}

/** The kind chosen on the new-session form; Practice unless changed. */
function getChosenSessionKind() {
    const checked = document.querySelector('input[name="session-kind"]:checked');
    return checked && SESSION_KIND_LABELS[checked.value] && checked.value !== 'unspecified'
        ? checked.value : 'practice';
}

function renderSessionKindBadge(session) {
    const key = sessionKindKey(session);
    return `<span class="badge session-kind-badge session-kind-badge--${key}"`
        + ` data-testid="session-kind-badge-${session.id}" data-kind="${key}">`
        + `${SESSION_KIND_LABELS[key]}</span>`;
}

function renderPreviousSessionCard(session) {
    const completionPercent = sessionCompletionPercent(session);
    const statusKey = sessionStatusKey(session);
    const isComplete = statusKey === 'completed';

    // The three counts are INTEGER-affinity columns, and a column's affinity
    // is not enforcement: an installed profile can carry text in them that
    // passes their CHECKs (#593 checks structure, not values). Escaped as
    // text, like every other value on the card (#548).
    const count = (value) => WimiEscape.html(String(value ?? ''));
    
    // Determine status class and text based on both status field and completion percentage
    let statusClass, statusText;
    if (statusKey === 'completed') {
        statusClass = 'badge-completed';
        statusText = 'Complete';
    } else if (statusKey === 'abandoned') {
        statusClass = 'badge-abandoned';
        statusText = 'Abandoned';
    } else {
        statusClass = 'badge-in-progress';
        statusText = 'In Progress';
    }
    
    // #831 Wave 2: a new session's card counts its questions, right and wrong,
    // from its entries, and has no percentage to show.
    const logged = isLoggedSession(session);
    const right = Number(session.total_questions || 0) - Number(session.total_incorrect || 0);
    const statsBlock = logged ? `
            <div class="prev-session-stats" data-testid="session-card-logged-counts-${session.id}">
                <div class="prev-session-stat">
                    <span class="prev-session-stat-label">Questions</span>
                    <span class="prev-session-stat-value">${count(session.total_questions)}</span>
                </div>
                <div class="prev-session-stat">
                    <span class="prev-session-stat-label">Right</span>
                    <span class="prev-session-stat-value">${count(right)}</span>
                </div>
                <div class="prev-session-stat" data-tour-anchor="session-card-counted">
                    <span class="prev-session-stat-label">Wrong</span>
                    <span class="prev-session-stat-value">${count(session.total_incorrect)}</span>
                </div>
            </div>` : `
            <div class="prev-session-stats">
                <div class="prev-session-stat">
                    <span class="prev-session-stat-label">Total</span>
                    <span class="prev-session-stat-value">${count(session.total_questions)}</span>
                </div>
                <div class="prev-session-stat">
                    <span class="prev-session-stat-label">Incorrect</span>
                    <span class="prev-session-stat-value">${count(session.total_incorrect)}</span>
                </div>
                <div class="prev-session-stat" data-tour-anchor="session-card-logged">
                    <span class="prev-session-stat-label">Logged</span>
                    <span class="prev-session-stat-value">${count(session.entries_completed)}/${count(session.total_incorrect)}</span>
                </div>
            </div>

            <div class="prev-session-progress">
                <div class="progress-bar">
                    <div class="progress-fill ${isComplete ? 'complete' : ''}" style="width: ${completionPercent}%"></div>
                </div>
                <div class="progress-text">${completionPercent}% complete</div>
            </div>`;

    // Show Continue for incomplete in-progress sessions, Review for complete or abandoned
    const actionButton = session.session_status !== 'abandoned' && !isComplete
        ? `<button class="btn btn-primary btn-sm" onclick="continueSession(${session.id})" data-tour-anchor="session-card-continue">Continue</button>`
        : `<button class="btn btn-secondary btn-sm" onclick="viewSession(${session.id})" data-tour-anchor="session-card-review">Review</button>`;
    
    return `
        <div class="prev-session-card" data-session-id="${session.id}" data-testid="session-card-${session.id}">
            <div class="prev-session-header">
                <div>
                    <h4 class="prev-session-name">${WimiEscape.html(session.session_name || 'Untitled Session')}</h4>
                    <div class="prev-session-date">${formatDate(session.date_encountered)}</div>
                </div>
                <div class="prev-session-badges">
                    ${renderSessionKindBadge(session)}
                    <span class="badge ${statusClass}">${statusText}</span>
                </div>
            </div>
            
            ${statsBlock}

            <div class="prev-session-actions">
                ${actionButton}
                <button class="btn btn-secondary btn-sm" onclick="editSession(${session.id})">Edit</button>
                <button class="btn btn-secondary btn-sm" onclick="exportSessionIds(${session.id})" data-tour-anchor="session-card-export-ids">
                    Export IDs
                </button>
                <button class="btn btn-danger-outline btn-sm" data-delete-session-id="${session.id}" data-tour-anchor="session-card-delete">
                    Delete
                </button>
            </div>
        </div>
    `;
}

// =========================================================================
// Previous Sessions Paging (#202, owner 2026-11-11)
// =========================================================================
//
// Ten cards a page, dots to pick a page, arrow keys to move between pages.
// SessionState.previousSessions keeps EVERY session: continueSession,
// viewSession, editSession and confirmDeleteSession look a session up there by
// id, so only the render is paged.
//
// Past MAX_PAGER_DOTS pages the dots give way to Previous / Next beside the
// "Page N of M" label. A row of more than ten 24px targets stops being
// something a student can aim at or count, and it wraps in a 20rem column;
// 100 sessions in one exam is far past the 42 measured on the owner's own
// profile, so the dots are what a student will normally see.
//
// The arrow keys are bound on the pager's group and nowhere else, so a text
// field elsewhere on the page keeps its ArrowLeft / ArrowRight.

const SESSIONS_PER_PAGE = 10;
const MAX_PAGER_DOTS = 10;

// =========================================================================
// Previous Sessions Sort and Filter (#978, owner 2026-11-11)
// =========================================================================
//
// "is there no ability to change the ordering? what about filters? if not,
// add those". Everything here works in the page over the full list the
// bridge returned; nothing is saved and nothing is asked of the database.
// visibleSessions() is what paging, the header count and the no-match
// message read. SessionState.previousSessions is never reordered or
// narrowed, because continueSession / viewSession / editSession /
// confirmDeleteSession find a session there by id.
//
// Under any order but Recent activity an edited session keeps its place:
// the edit stamps last_activity_at, which only Recent activity reads.

const SESSION_SORTS = {
    // The bridge's own order. Kept by index rather than re-derived from
    // last_activity_at, so the default can never disagree with what the
    // page showed before #978.
    'recent': null,
    'date-desc': (a, b) => compareText(b.date_encountered, a.date_encountered) || b.id - a.id,
    'date-asc': (a, b) => compareText(a.date_encountered, b.date_encountered) || a.id - b.id,
    // numeric: "Block 2" before "Block 10", as students number blocks.
    'name-asc': (a, b) => sessionDisplayName(a).localeCompare(
        sessionDisplayName(b), undefined, { sensitivity: 'base', numeric: true }) || a.id - b.id,
    // total_incorrect has INTEGER affinity, not enforcement (#593), so a
    // value that is not a number sorts as 0 rather than poisoning the sort.
    'mistakes-desc': (a, b) => (Number(b.total_incorrect) || 0) - (Number(a.total_incorrect) || 0),
};

// The source filter's two values that are not a source id.
const SOURCE_FILTER_NONE = 'none';
const SOURCE_FILTER_UNLISTED = 'unlisted';

function compareText(a, b) {
    const x = String(a ?? '');
    const y = String(b ?? '');
    return x < y ? -1 : x > y ? 1 : 0;
}

function sessionDisplayName(session) {
    return String(session.session_name || 'Untitled Session');
}

/**
 * Which Source option a session belongs to: its source id. The name comes
 * with the session row (getReviewSessions joins it, deactivated sources
 * included), so the filter does not wait on the sources list, which loads
 * in parallel and may fail (#979 review). Only a session whose source row
 * is gone entirely has no name, and those share one option.
 */
function sessionSourceName(session) {
    const own = session.source_name;
    if (own !== null && own !== undefined && String(own).trim() !== '') return String(own);
    const listed = SessionState.sources.find(src => src.id === session.question_source_id);
    return listed ? String(listed.source_name ?? '') : null;
}

function sessionSourceKey(session) {
    const id = session.question_source_id;
    if (id === null || id === undefined) return SOURCE_FILTER_NONE;
    return sessionSourceName(session) !== null ? String(id) : SOURCE_FILTER_UNLISTED;
}

function sessionsFilterIsActive() {
    const v = SessionState.sessionsView;
    return v.status !== 'all' || v.source !== 'all' || v.kind !== 'all' || v.query !== '';
}

function visibleSessions() {
    const v = SessionState.sessionsView;
    const query = v.query.toLocaleLowerCase();
    const list = SessionState.previousSessions.filter(session =>
        (v.status === 'all' || sessionStatusKey(session) === v.status)
        && (v.source === 'all' || sessionSourceKey(session) === v.source)
        && (v.kind === 'all' || sessionKindKey(session) === v.kind)
        && (query === '' || sessionDisplayName(session).toLocaleLowerCase().includes(query)));
    const compare = SESSION_SORTS[v.sort];
    // Array.prototype.sort is stable, so equal keys keep recent-activity order.
    return compare ? list.sort(compare) : list;
}

function setSelectOptions(select, options) {
    select.replaceChildren(...options.map(([value, text]) => {
        const option = document.createElement('option');
        option.value = value;
        option.textContent = text;
        return option;
    }));
}

/**
 * The Status and Source options, from the sessions this exam actually has.
 * Rebuilt on every load and when the sources arrive (the two load in
 * parallel). A choice whose option has gone (its last session deleted) falls
 * back to All rather than leaving a select showing nothing.
 */
function renderSessionsFilterOptions() {
    const statusSelect = document.getElementById('sessions-status-filter');
    const sourceSelect = document.getElementById('sessions-source-filter');
    const v = SessionState.sessionsView;
    if (statusSelect) {
        const statuses = [['all', 'All'], ['in_progress', 'In progress'], ['completed', 'Complete']];
        // Abandoned exists in the schema and nothing writes it today; offer it
        // only when a session carries it, so an empty option never appears.
        if (SessionState.previousSessions.some(s => sessionStatusKey(s) === 'abandoned')) {
            statuses.push(['abandoned', 'Abandoned']);
        }
        setSelectOptions(statusSelect, statuses);
        if (!statuses.some(([value]) => value === v.status)) v.status = 'all';
        statusSelect.value = v.status;
    }
    if (sourceSelect) {
        const used = new Set(SessionState.previousSessions.map(sessionSourceKey));
        const names = new Map();
        SessionState.previousSessions.forEach(session => {
            const key = sessionSourceKey(session);
            if (key !== SOURCE_FILTER_NONE && key !== SOURCE_FILTER_UNLISTED && !names.has(key)) {
                names.set(key, sessionSourceName(session));
            }
        });
        const named = [...names.entries()]
            .sort((a, b) => a[1].localeCompare(b[1], undefined, { sensitivity: 'base', numeric: true }));
        const options = [['all', 'All'], ...named];
        if (used.has(SOURCE_FILTER_UNLISTED)) options.push([SOURCE_FILTER_UNLISTED, 'A source no longer listed']);
        if (used.has(SOURCE_FILTER_NONE)) options.push([SOURCE_FILTER_NONE, 'No source']);
        setSelectOptions(sourceSelect, options);
        if (!options.some(([value]) => value === v.source)) v.source = 'all';
        sourceSelect.value = v.source;
    }
}

function renderSessionsCount(visibleCount) {
    const countEl = document.getElementById('previous-sessions-count');
    if (!countEl) return;
    const total = SessionState.previousSessions.length;
    countEl.textContent = sessionsFilterIsActive() && total > 0
        ? `${visibleCount} of ${total}` : String(total);
    countEl.hidden = false;
}

function announceSessionsMatch(visibleCount) {
    const status = document.getElementById('sessions-filter-status');
    if (!status) return;
    const total = SessionState.previousSessions.length;
    status.textContent = sessionsFilterIsActive()
        ? `${visibleCount} of ${total} ${total === 1 ? 'session matches' : 'sessions match'}`
        : `Showing all ${total} ${total === 1 ? 'session' : 'sessions'}`;
}

/** A control changed: back to page 1, redraw, and say how many match. */
function applySessionsView() {
    SessionState.sessionsPage = 0;
    renderPreviousSessionsPage();
    announceSessionsMatch(visibleSessions().length);
}

function clearSessionsFilters() {
    const v = SessionState.sessionsView;
    v.status = 'all';
    v.source = 'all';
    v.kind = 'all';
    v.query = '';
    const search = document.getElementById('sessions-search');
    if (search) search.value = '';
    document.getElementById('sessions-status-filter').value = 'all';
    document.getElementById('sessions-source-filter').value = 'all';
    const kindSelect = document.getElementById('sessions-kind-filter');
    if (kindSelect) kindSelect.value = 'all';
    applySessionsView();
    // The button is about to be hidden; leave focus somewhere useful.
    search?.focus();
}

const SESSIONS_SEARCH_DEBOUNCE_MS = 150;

function initializeSessionsFilters() {
    const root = document.getElementById('sessions-filters');
    if (!root || root.dataset.bound) return;
    root.dataset.bound = 'true';
    const v = SessionState.sessionsView;
    const bind = (id, key) => {
        const select = document.getElementById(id);
        select?.addEventListener('change', () => {
            v[key] = select.value;
            applySessionsView();
        });
    };
    bind('sessions-sort', 'sort');
    bind('sessions-status-filter', 'status');
    bind('sessions-source-filter', 'source');
    bind('sessions-kind-filter', 'kind');
    const search = document.getElementById('sessions-search');
    let timer = null;
    search?.addEventListener('input', () => {
        clearTimeout(timer);
        timer = setTimeout(() => {
            const query = search.value.trim();
            if (query === v.query) return;
            v.query = query;
            applySessionsView();
        }, SESSIONS_SEARCH_DEBOUNCE_MS);
    });
    document.getElementById('sessions-clear-filters')
        ?.addEventListener('click', clearSessionsFilters);
}

function sessionsPageCount() {
    return Math.max(1, Math.ceil(visibleSessions().length / SESSIONS_PER_PAGE));
}

function renderPreviousSessionsPage() {
    const container = document.getElementById('previous-sessions-container');
    if (!container) return;
    const visible = visibleSessions();
    renderSessionsCount(visible.length);
    const noMatch = document.getElementById('sessions-no-match');
    // The exam has sessions and the filters hide all of them: say so, with a
    // way out. Never the "no sessions yet" message, which would be false.
    if (noMatch) noMatch.hidden = !(visible.length === 0 && SessionState.previousSessions.length > 0);
    const pages = Math.max(1, Math.ceil(visible.length / SESSIONS_PER_PAGE));
    SessionState.sessionsPage = Math.min(Math.max(0, SessionState.sessionsPage), pages - 1);
    const start = SessionState.sessionsPage * SESSIONS_PER_PAGE;
    container.innerHTML = visible
        .slice(start, start + SESSIONS_PER_PAGE)
        .map(renderPreviousSessionCard)
        .join('');
    // A listener, not an inline handler (#548): the handler used to
    // carry the session's name as a JavaScript string inside an HTML
    // attribute, where HTML escaping is undone by the attribute
    // parser before the script reads it, so a name holding ' ran as
    // code. The id is all the button needs; the name is looked up.
    container.querySelectorAll('[data-delete-session-id]').forEach(btn => {
        btn.addEventListener('click', () => {
            confirmDeleteSession(Number(btn.dataset.deleteSessionId));
        });
    });
    renderSessionsPager();
    drawSessionMarks();
}

// =========================================================================
// The assistant's bubbles (#1117 Wave 4)
// =========================================================================
//
// A session an assistant made or changed (sessions.*), and a question bank
// it made or changed (sources.*), carry "Entered by the AI assistant" on
// their card or row until the student edits them here. assistant_mark.js
// draws them; a failed read draws none.

function sessionMarkOptions(mark, label, onUndone) {
    return {
        fieldLabel: label,
        confirm: AssistantMark.confirmFor(mark),
        onUndone: async (result) => {
            Toast.success('Undone', (result && result.message) || 'The assistant\'s change was undone.');
            await onUndone();
        },
        onRefused: (message) => Toast.warning('Not undone', message)
    };
}

async function drawSessionMarks() {
    const container = document.getElementById('previous-sessions-container');
    if (!container || typeof AssistantMark === 'undefined') return;
    const ids = Array.from(container.querySelectorAll('.prev-session-card[data-session-id]'))
        .map(card => Number(card.dataset.sessionId));
    const token = (SessionState.sessionMarksToken = (SessionState.sessionMarksToken || 0) + 1);
    const marks = await AssistantMark.fetchMarks('review_session', ids);
    if (token !== SessionState.sessionMarksToken) return;
    AssistantMark.unmountAll(container, 'session-card-mark-');
    AssistantMark.byTarget(marks).forEach((list, sessionId) => {
        const mark = AssistantMark.newest(list);
        const header = container.querySelector(
            `.prev-session-card[data-session-id="${sessionId}"] .prev-session-header`);
        if (!mark || !header) return;
        const opts = sessionMarkOptions(mark, 'this session', () => loadPreviousSessions());
        opts.key = `session-card-mark-${sessionId}`;
        opts.where = 'after';
        AssistantMark.mount(header, mark, opts);
    });
}

async function drawSourceMarks() {
    const container = document.getElementById('sources-list');
    if (!container || typeof AssistantMark === 'undefined') return;
    const token = (SessionState.sourceMarksToken = (SessionState.sourceMarksToken || 0) + 1);
    const marks = await AssistantMark.fetchMarks('question_source',
        (SessionState.sources || []).map(s => s.id));
    if (token !== SessionState.sourceMarksToken) return;
    AssistantMark.unmountAll(container, 'source-item-mark-');
    AssistantMark.byTarget(marks).forEach((list, sourceId) => {
        // Where its categories go is shown in Settings, not here.
        const mark = AssistantMark.newest(list.filter(m => m.field !== 'category_subjects'));
        const item = container.querySelector(`.source-item[data-source-id="${sourceId}"]`);
        if (!mark || !item) return;
        const opts = sessionMarkOptions(mark, 'this question bank', async () => {
            await loadQuestionSources();
            loadSourcesForModal();
        });
        opts.key = `source-item-mark-${sourceId}`;
        opts.where = 'after';
        AssistantMark.mount(item, mark, opts);
    });
}

/** The fields an edit changed, from what was shown to what was saved. */
function changedFields(before, updates) {
    return Object.keys(updates).filter(k => {
        const was = before[k] === undefined || before[k] === null ? '' : String(before[k]);
        const now = updates[k] === undefined || updates[k] === null ? '' : String(updates[k]);
        return was !== now;
    });
}

/** The student saved an edit: the marks on what it changed go (decision 3). */
async function assistantFieldsEdited(kind, id, fields) {
    if (typeof AssistantMark === 'undefined') return;
    for (const field of fields) await AssistantMark.edited(kind, id, field);
}

/** An assistant's change to a session or a bank shown here: draw it. */
function listenForAssistantSessionChanges() {
    if (typeof AssistantMark === 'undefined') return;
    AssistantMark.onApplied(['review_session', 'question_source'], (event, marks) => {
        // An open edit dialog is the student's; the list redraws behind it.
        if (marks.some(m => m.target_kind === 'review_session')) loadPreviousSessions();
        if (marks.some(m => m.target_kind === 'question_source')) {
            const editing = document.getElementById('edit-source-modal');
            if (editing && editing.classList.contains('active')) return;
            loadQuestionSources().then(() => {
                const manage = document.getElementById('manage-sources-modal');
                if (manage && manage.classList.contains('active')) loadSourcesForModal();
            });
        }
    });
}

function pagerButton(className, text, pageIndex, testid) {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = className;
    btn.dataset.page = String(pageIndex);
    btn.setAttribute('data-testid', testid);
    if (text) btn.textContent = text;
    return btn;
}

function renderSessionsPager() {
    const pager = document.getElementById('sessions-pager');
    const group = document.getElementById('sessions-pager-dots');
    const label = document.getElementById('sessions-pager-label');
    if (!pager || !group || !label) return;
    const pages = sessionsPageCount();
    const current = SessionState.sessionsPage;
    // Was focus in the pager? Rebuilding it destroys the focused button, so
    // the intent is carried across and put back on the new current control.
    const hadFocus = group.contains(document.activeElement);

    group.replaceChildren();
    if (pages <= 1) {
        pager.hidden = true;
        label.textContent = '';
        return;
    }
    pager.hidden = false;
    label.textContent = `Page ${current + 1} of ${pages}`;

    let focusTarget = null;
    if (pages <= MAX_PAGER_DOTS) {
        for (let i = 0; i < pages; i++) {
            const dot = pagerButton('sessions-pager-dot', '', i, `sessions-pager-dot-${i + 1}`);
            dot.setAttribute('aria-label', `Page ${i + 1} of ${pages}`);
            if (i === current) {
                dot.setAttribute('aria-current', 'page');
                dot.tabIndex = 0;
                focusTarget = dot;
            } else {
                dot.tabIndex = -1;
            }
            group.appendChild(dot);
        }
    } else {
        // aria-disabled rather than disabled: a disabled button cannot keep
        // focus, and arriving at the last page must not drop it to <body>.
        const prev = pagerButton('btn btn-secondary btn-sm sessions-pager-step', '‹',
            current - 1, 'sessions-pager-prev');
        prev.dataset.step = 'prev';
        prev.setAttribute('aria-label', 'Previous page');
        prev.setAttribute('aria-disabled', String(current === 0));
        const next = pagerButton('btn btn-secondary btn-sm sessions-pager-step', '›',
            current + 1, 'sessions-pager-next');
        next.dataset.step = 'next';
        next.setAttribute('aria-label', 'Next page');
        next.setAttribute('aria-disabled', String(current === pages - 1));
        group.append(prev, next);
        focusTarget = SessionState.sessionsPagerLastStep === 'prev' ? prev : next;
    }
    if (hadFocus && focusTarget) focusTarget.focus();
}

function goToSessionsPage(pageIndex, stepName) {
    const pages = sessionsPageCount();
    const target = Math.min(Math.max(0, pageIndex), pages - 1);
    SessionState.sessionsPagerLastStep = stepName || null;
    if (target === SessionState.sessionsPage) return;
    SessionState.sessionsPage = target;
    renderPreviousSessionsPage();
}

function initializeSessionsPager() {
    const group = document.getElementById('sessions-pager-dots');
    if (!group || group.dataset.bound) return;
    group.dataset.bound = 'true';
    group.addEventListener('click', (event) => {
        const btn = event.target.closest('button[data-page]');
        if (!btn || btn.getAttribute('aria-disabled') === 'true') return;
        const step = btn.dataset.step || null;
        goToSessionsPage(Number(btn.dataset.page), step);
        // A click leaves focus on the pager's current control, so the arrow
        // keys work straight after a click.
        const focusTarget = group.querySelector('[aria-current="page"]')
            || (step && group.querySelector(`[data-step="${step}"]`));
        if (focusTarget) focusTarget.focus();
    });
    group.addEventListener('keydown', (event) => {
        const last = sessionsPageCount() - 1;
        const current = SessionState.sessionsPage;
        let target = null;
        let step = null;
        if (event.key === 'ArrowLeft') { target = current - 1; step = 'prev'; }
        else if (event.key === 'ArrowRight') { target = current + 1; step = 'next'; }
        else if (event.key === 'Home') { target = 0; step = 'prev'; }
        else if (event.key === 'End') { target = last; step = 'next'; }
        if (target === null) return;
        event.preventDefault();
        goToSessionsPage(target, step);
    });
}

/**
 * ``followSessionId``: after an edit, open the page that now holds that
 * session. ``updateReviewSession`` moves ``last_activity_at`` and the list is
 * newest-activity first, so an edited session jumps to page 1; keeping the
 * old page would leave it off screen with no sign of where it went (#202
 * review). Without it the page is kept and clamped, which is right after a
 * delete.
 */
async function loadPreviousSessions({ followSessionId = null } = {}) {
    const container = document.getElementById('previous-sessions-container');
    const loadingEl = document.getElementById('sessions-loading');
    const emptyEl = document.getElementById('sessions-empty');
    const countEl = document.getElementById('previous-sessions-count');
    const pager = document.getElementById('sessions-pager');
    const filters = document.getElementById('sessions-filters');
    const noMatch = document.getElementById('sessions-no-match');
    initializeSessionsPager();
    initializeSessionsFilters();

    try {
        const sessions = await api.getReviewSessions(SessionState.examContextId, true);
        SessionState.previousSessions = sessions || [];

        if (loadingEl) loadingEl.classList.add('hidden');

        SessionState.sessionsLoaded = true;
        renderSessionsFilterOptions();

        if (SessionState.previousSessions.length === 0) {
            container.innerHTML = '';
            if (pager) pager.hidden = true;
            if (filters) filters.hidden = true;
            if (noMatch) noMatch.hidden = true;
            renderSessionsCount(0);
            emptyEl?.classList.remove('hidden');
        } else {
            emptyEl?.classList.add('hidden');
            if (filters) filters.hidden = false;
            // The page is kept across a reload (a delete or an edit) and
            // clamped, so deleting the last card on the last page lands on
            // the page before it rather than on an empty one.
            // Found in the list AS DRAWN (#978): under Name or Date an edited
            // session has not moved, so this lands on the page it was on. A
            // session the filters now hide keeps the current page.
            if (followSessionId != null) {
                const at = visibleSessions()
                    .findIndex(s => s.id === followSessionId);
                if (at >= 0) SessionState.sessionsPage = Math.floor(at / SESSIONS_PER_PAGE);
            }
            renderPreviousSessionsPage();
        }
    } catch (error) {
        console.error('Error loading previous sessions:', error);
        if (loadingEl) loadingEl.classList.add('hidden');
        if (countEl) countEl.hidden = true;
        if (pager) pager.hidden = true;
        if (filters) filters.hidden = true;
        if (noMatch) noMatch.hidden = true;
        container.innerHTML = `<div class="sessions-empty"><p>Failed to load sessions</p></div>`;
    }
}

// =========================================================================
// Question Sources Management
// =========================================================================

async function loadQuestionSources() {
    try {
        // #989: the banks listed on this exam, by id, and every other bank of
        // the profile, which "Add from your other exams" offers.
        const [sources, all] = await Promise.all([
            api.getQuestionSourcesForExam(SessionState.examContextId),
            api.getQuestionSources()
        ]);
        SessionState.sources = sources || [];
        const onExam = new Set(SessionState.sources.map(s => s.id));
        SessionState.allSources = all || [];
        // Only banks listed on ANOTHER exam: a bank on no exam is relisted
        // from Settings -> Question Banks, which is what its label promises.
        SessionState.otherSources = SessionState.allSources.filter(
            s => !onExam.has(s.id) && (s.exam_ids || []).length > 0);
        const otherBtn = document.getElementById('btn-source-other-exams');
        if (otherBtn) otherBtn.hidden = SessionState.otherSources.length === 0;

        // Build options array for custom select
        const options = SessionState.sources.map(source => ({
            value: String(source.id),
            label: source.source_name
        }));
        
        // Initialize or update custom select
        if (!SessionState.sourceSelect) {
            const container = document.getElementById('source-select-container');
            SessionState.sourceSelect = new CustomSelect(container, {
                id: 'session-source',
                placeholder: 'Select a source...',
                options: options,
                value: SessionState.selectedSourceId ? String(SessionState.selectedSourceId) : '',
                onChange: (value) => {
                    SessionState.selectedSourceId = value ? parseInt(value) : null;
                    validateForm();
                }
            });
        } else {
            // Update existing select with new options
            SessionState.sourceSelect.setOptions(options);
            
            // Restore selection if valid
            if (SessionState.selectedSourceId) {
                SessionState.sourceSelect.setValue(String(SessionState.selectedSourceId));
            }
        }

        // The sources and the sessions load in parallel; whichever finishes
        // second gives the Source filter its names (#978).
        if (SessionState.sessionsLoaded) {
            renderSessionsFilterOptions();
            if (SessionState.previousSessions.length > 0) renderPreviousSessionsPage();
        }

        validateForm();
    } catch (error) {
        console.error('Error loading question sources:', error);
        Toast.error('Failed to load sources', error.message);
    }
}

function renderSourceItem(source) {
    return `
        <div class="source-item" data-source-id="${source.id}" data-testid="source-item-${source.id}">
            <div class="source-info">
                <div class="source-name">${WimiEscape.html(source.source_name)}</div>
                <div class="source-type">${getSourceTypeLabel(source.source_type)}</div>
            </div>
            <div class="source-actions">
                <button class="btn btn-secondary btn-icon-sm" onclick="editSource(${source.id})" title="Edit">
                    ✏️
                </button>
            </div>
        </div>
    `;
}

async function loadSourcesForModal() {
    const container = document.getElementById('sources-list');
    
    try {
        // Sources should already be loaded
        if (SessionState.sources.length === 0) {
            container.innerHTML = `
                <div class="sources-empty">
                    <div class="sources-empty-icon">📚</div>
                    <p>No question sources yet.<br>Add one to get started!</p>
                </div>
            `;
        } else {
            container.innerHTML = SessionState.sources.map(renderSourceItem).join('');
            drawSourceMarks();
        }
    } catch (error) {
        console.error('Error loading sources for modal:', error);
        container.innerHTML = `<div class="sources-empty"><p>Failed to load sources</p></div>`;
    }
}

// =========================================================================
// Add Source Modal
// =========================================================================

async function openAddSourceModal() {
    // Clear form
    document.getElementById('new-source-name').value = '';
    document.getElementById('new-source-type').value = 'commercial_prep';
    document.getElementById('new-source-description').value = '';
    document.getElementById('new-source-url').value = '';
    await renderNewSourceExams();

    Modal.open('add-source-modal');
    document.getElementById('new-source-name').focus();
}

/**
 * The Add Source modal's exam checkboxes (#989, the owner's own request:
 * "should have the ability to define the source link and the exams"). This
 * exam is checked. Built from nodes, so an exam's name is never markup.
 */
async function renderNewSourceExams() {
    const list = document.getElementById('new-source-exam-list');
    if (!list) return;
    if (!SessionState.allExams.length) {
        try {
            SessionState.allExams = (await api.getAllExamContexts(false)) || [];
        } catch (e) {
            console.error('Could not load the exams:', e);
            SessionState.allExams = [];
        }
    }
    const exams = SessionState.allExams.length
        ? SessionState.allExams
        : [{ id: SessionState.examContextId, exam_name: SessionState.examContext?.exam_name || '' }];
    list.replaceChildren();
    exams.forEach(exam => {
        const label = document.createElement('label');
        label.className = 'source-exam-choice';
        const input = document.createElement('input');
        input.type = 'checkbox';
        input.value = String(exam.id);
        input.checked = exam.id === SessionState.examContextId;
        input.setAttribute('data-testid', 'session-new-source-exam-' + exam.id);
        const text = document.createElement('span');
        text.textContent = exam.exam_name || '';
        label.appendChild(input);
        label.appendChild(text);
        list.appendChild(label);
    });
}

/**
 * Trim an address and give it a scheme, as Settings -> Question Banks does,
 * so a bare "uworld.com" still opens in the browser pane.
 */
function normalizeSourceUrl(value) {
    const trimmed = String(value || '').trim();
    if (!trimmed) return '';
    if (/^[a-z][a-z0-9+.-]*:\/\//i.test(trimmed)) return trimmed;
    return 'https://' + trimmed;
}

async function saveNewSource() {
    const name = document.getElementById('new-source-name').value.trim();
    const type = document.getElementById('new-source-type').value;
    const description = document.getElementById('new-source-description').value.trim();
    const url = normalizeSourceUrl(document.getElementById('new-source-url').value);
    const examIds = Array.from(
        document.querySelectorAll('#new-source-exam-list input[type="checkbox"]:checked')
    ).map(cb => Number(cb.value));

    if (!name) {
        Toast.error('Name Required', 'Please enter a source name.');
        return;
    }

    const saveBtn = document.getElementById('add-source-save');
    saveBtn.disabled = true;
    saveBtn.innerHTML = '<span class="spinner spinner-sm"></span> Saving...';
    
    try {
        const source = await api.createQuestionSource({
            source_name: name,
            source_type: type,
            description: description || null,
            url: url || null,
            exam_ids: examIds
        });

        Modal.close('add-source-modal');
        Toast.success('Source Added', `"${name}" has been added.`);

        // Reload sources and select the new one, if it is on this exam.
        await loadQuestionSources();
        if (SessionState.sources.some(s => s.id === source.id)) {
            if (SessionState.sourceSelect) {
                SessionState.sourceSelect.setValue(String(source.id), true);
            }
            SessionState.selectedSourceId = source.id;
        }
        validateForm();
        
        // If manage modal is open, refresh it
        if (document.getElementById('manage-sources-modal').classList.contains('active')) {
            loadSourcesForModal();
        }
        
    } catch (error) {
        console.error('Error adding source:', error);
        Toast.error('Failed to Add', error.message);
    } finally {
        saveBtn.disabled = false;
        saveBtn.textContent = 'Add Source';
    }
}

// =========================================================================
// Add from your other exams (#989)
// =========================================================================

function openOtherExamSourcesModal() {
    const list = document.getElementById('other-exam-sources-list');
    list.replaceChildren();
    SessionState.otherSources.forEach(source => {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'source-item source-item-pick';
        btn.setAttribute('data-testid', 'session-source-other-' + source.id);
        const info = document.createElement('div');
        info.className = 'source-info';
        const nameEl = document.createElement('div');
        nameEl.className = 'source-name';
        nameEl.textContent = source.source_name || '';
        const typeEl = document.createElement('div');
        typeEl.className = 'source-type';
        typeEl.textContent = getSourceTypeLabel(source.source_type);
        info.appendChild(nameEl);
        info.appendChild(typeEl);
        btn.appendChild(info);
        btn.addEventListener('click', () => addSourceFromOtherExam(source));
        list.appendChild(btn);
    });
    Modal.open('other-exam-sources-modal');
    list.querySelector('button')?.focus();
}

async function addSourceFromOtherExam(source) {
    try {
        await api.addQuestionSourceToExam(source.id, SessionState.examContextId);
    } catch (error) {
        console.error('Error adding a bank to this exam:', error);
        Toast.error('Failed to Add', error.message);
        return;
    }
    Modal.close('other-exam-sources-modal');
    Toast.success('Source Added', `"${source.source_name}" is now listed on this exam.`);
    // #831 Wave 4 (owner, comment 14474): a results format the bank already
    // has on another exam may be copied here (the format only).
    if (typeof BankFormatOffer !== 'undefined') {
        const copied = await BankFormatOffer.afterLink(source.id, SessionState.examContextId,
            source.source_name, SessionState.examContext?.exam_name || '');
        if (copied && copied.copied) {
            Toast.success('Format copied', 'The results format was copied to this exam.');
        } else if (copied) {
            Toast.error('Not copied', copied.error);
        }
    }
    await loadQuestionSources();
    if (SessionState.sourceSelect) {
        SessionState.sourceSelect.setValue(String(source.id), true);
    }
    SessionState.selectedSourceId = source.id;
    validateForm();
}

// =========================================================================
// Edit Source Modal
// =========================================================================

function editSource(sourceId) {
    const source = SessionState.sources.find(s => s.id === sourceId);
    if (!source) return;
    
    SessionState.editingSourceId = sourceId;
    
    document.getElementById('edit-source-id').value = sourceId;
    document.getElementById('edit-source-name').value = source.source_name;
    document.getElementById('edit-source-type').value = source.source_type || 'other';
    document.getElementById('edit-source-description').value = source.description || '';
    
    Modal.close('manage-sources-modal');
    Modal.open('edit-source-modal');
}

async function saveEditedSource() {
    const sourceId = parseInt(document.getElementById('edit-source-id').value);
    const name = document.getElementById('edit-source-name').value.trim();
    const type = document.getElementById('edit-source-type').value;
    const description = document.getElementById('edit-source-description').value.trim();
    
    if (!name) {
        Toast.error('Name Required', 'Please enter a source name.');
        return;
    }
    
    const saveBtn = document.getElementById('edit-source-save');
    saveBtn.disabled = true;
    saveBtn.innerHTML = '<span class="spinner spinner-sm"></span> Saving...';
    
    try {
        const updates = {
            source_name: name,
            source_type: type,
            description: description || null
        };
        await api.updateQuestionSource(sourceId, updates);
        const before = SessionState.sources.find(s => s.id === sourceId) || {};
        await assistantFieldsEdited('question_source', sourceId, changedFields(before, updates));
        
        Modal.close('edit-source-modal');
        Toast.success('Source Updated', `"${name}" has been updated.`);
        
        // Reload sources
        await loadQuestionSources();
        
        // Re-open manage modal
        Modal.open('manage-sources-modal');
        loadSourcesForModal();
        
    } catch (error) {
        console.error('Error updating source:', error);
        Toast.error('Failed to Update', error.message);
    } finally {
        saveBtn.disabled = false;
        saveBtn.textContent = 'Save Changes';
    }
}

// =========================================================================
// Remove Source From This Exam (#989)
// =========================================================================
//
// The owner's decision (2026-11-12, #989): Manage Sources only takes a bank
// off this exam. The bank stays on its other exams and in Settings -> Question
// Banks, which is where a bank is deleted everywhere (the #888 split).

async function confirmDeleteSource() {
    const sourceId = parseInt(document.getElementById('edit-source-id').value);
    const source = SessionState.sources.find(s => s.id === sourceId);
    if (!source) return;

    if (!SessionState.allExams.length) {
        try {
            SessionState.allExams = (await api.getAllExamContexts(false)) || [];
        } catch (e) {
            console.error('Could not load the exams:', e);
        }
    }
    const nameOf = new Map(SessionState.allExams.map(e => [e.id, e.exam_name || '']));
    const others = (source.exam_ids || [])
        .filter(id => id !== SessionState.examContextId)
        .map(id => nameOf.get(id))
        .filter(Boolean);

    document.getElementById('delete-source-name').textContent = source.source_name;
    document.getElementById('delete-source-exam').textContent =
        SessionState.examContext?.exam_name || 'this exam';
    document.getElementById('delete-source-elsewhere').textContent = others.length
        ? 'It stays on ' + others.join(', ') + ', and in Settings, Question Banks.'
        : 'It is on no other exam. It stays in Settings, Question Banks, where you can list it on an exam again.';

    Modal.close('edit-source-modal');
    Modal.open('delete-source-modal');
}

async function deleteSource() {
    const sourceId = parseInt(document.getElementById('edit-source-id').value);

    const confirmBtn = document.getElementById('delete-source-confirm');
    confirmBtn.disabled = true;
    confirmBtn.innerHTML = '<span class="spinner spinner-sm"></span> Removing...';

    try {
        await api.removeQuestionSourceFromExam(sourceId, SessionState.examContextId);

        Modal.close('delete-source-modal');
        Toast.success('Source Removed', 'It is no longer offered for this exam.');

        // Clear selection if deleted source was selected
        if (SessionState.selectedSourceId === sourceId) {
            SessionState.selectedSourceId = null;
            if (SessionState.sourceSelect) {
                SessionState.sourceSelect.setValue('');
            }
        }
        
        // Reload sources
        await loadQuestionSources();
        
        // Re-open manage modal
        Modal.open('manage-sources-modal');
        loadSourcesForModal();
        
    } catch (error) {
        console.error('Error removing source from this exam:', error);
        Toast.error('Failed to Remove', error.message);
    } finally {
        confirmBtn.disabled = false;
        confirmBtn.textContent = 'Remove from this exam';
    }
}

// =========================================================================
// Form Validation
// =========================================================================

function validateForm() {
    const source = SessionState.sourceSelect ? SessionState.sourceSelect.getValue() : '';
    const date = document.getElementById('session-date').value;

    // No counts to check (#831 Wave 2): a new session is counted from its
    // entries, so a source and a day are all it needs.
    const isValid = source && date;
    const startBtn = document.getElementById('btn-start-session');

    let errorMessage = '';

    const errorContainer = document.getElementById('form-error');
    const errorMessageEl = document.getElementById('form-error-message');
    
    if (errorMessage) {
        errorMessageEl.textContent = errorMessage;
        errorContainer.classList.remove('hidden');
        startBtn.disabled = true;
    } else {
        errorContainer.classList.add('hidden');
        startBtn.disabled = !isValid;
    }
    
    return isValid && !errorMessage;
}

// =========================================================================
// Session Duration
// =========================================================================

async function initializeSessionDuration() {
    const presetSelect = document.getElementById('session-duration-preset');
    const customInput = document.getElementById('session-duration-custom');
    if (!presetSelect || !customInput) return;

    // Toggle custom input visibility
    presetSelect.addEventListener('change', () => {
        customInput.style.display = presetSelect.value === 'custom' ? 'inline-block' : 'none';
        if (presetSelect.value !== 'custom') {
            customInput.value = '';
        }
    });

    // Pre-fill from user preferences
    try {
        const prefs = await api.getUserPreferences();
        const defaultMinutes = prefs.default_session_duration_minutes;
        if (defaultMinutes) {
            const presetValues = Array.from(presetSelect.options).map(o => o.value);
            if (presetValues.includes(String(defaultMinutes))) {
                presetSelect.value = String(defaultMinutes);
            } else {
                presetSelect.value = 'custom';
                customInput.style.display = 'inline-block';
                customInput.value = defaultMinutes;
            }
        }
    } catch (e) {
        console.warn('Could not load user preferences for session duration:', e);
    }
}

function getSessionDurationMinutes() {
    const presetSelect = document.getElementById('session-duration-preset');
    if (!presetSelect) return null;

    if (presetSelect.value === '0') return null;
    if (presetSelect.value === 'custom') {
        const customInput = document.getElementById('session-duration-custom');
        const val = customInput ? parseInt(customInput.value) : null;
        return (val && val > 0) ? val : null;
    }
    return parseInt(presetSelect.value) || null;
}

// =========================================================================
// Session Actions
// =========================================================================

async function startSession() {
    if (!validateForm()) return;
    
    const source = SessionState.sourceSelect ? SessionState.sourceSelect.getValue() : '';
    const date = document.getElementById('session-date').value;
    const sessionName = document.getElementById('session-name').value.trim();
    const sessionKind = getChosenSessionKind();
    
    // Generate session name if not provided
    const selectedSource = SessionState.sources.find(s => s.id == source);
    const generatedName = sessionName || `${selectedSource?.source_name || 'Practice'} - ${formatDate(date)}`;
    
    const startBtn = document.getElementById('btn-start-session');
    startBtn.disabled = true;
    startBtn.innerHTML = '<span class="spinner spinner-sm"></span> Creating...';
    
    try {
        let session;
        if (SessionState.plannedSession) {
            // The plan becomes this session inside one bridge transaction (#778).
            // An occurrence with no row of its own is started by its series
            // and date, and gets its row in that same transaction (#1058).
            const plan = SessionState.plannedSession;
            const isGenerated = plan.id === null || plan.id === undefined;
            const started = await api.startPlannedSession(isGenerated ? plan.series_id : plan.id, {
                ...(isGenerated ? { occurrence_date: plan.planned_date } : {}),
                // #831 Wave 2: no totals, so the session is a new one,
                // counted from its entries.
                date_encountered: date,
                session_name: generatedName,
                exam_context_id: SessionState.examContextId,
                // #1045: what the student chose here, not the plan's values
                // (the form was prefilled from them, so an untouched form
                // still gives the plan's bank and length).
                question_source_id: source ? parseInt(source) : null,
                session_duration_minutes: getSessionDurationMinutes(),
                // #998: a plan has no kind; the form's choice is the kind.
                session_kind: sessionKind
            });
            session = started.review_session;
        } else {
            session = await api.createReviewSession({
                exam_context_id: SessionState.examContextId,
                question_source_id: parseInt(source),
                session_name: generatedName,
                date_encountered: date,
                // #831 Wave 2: no totals, so the session is a new one,
                // counted from its entries.
                session_duration_minutes: getSessionDurationMinutes(),
                session_kind: sessionKind
            });
        }
        if (window.eventBus) eventBus.emit('session:created', { id: session.id });

        Toast.success('Session Created', 'Redirecting to question entry...');
        
        // Navigate to question entry page
        setTimeout(() => {
            window.location.href = `question_entry.html?session_id=${session.id}`;
        }, 500);
        
    } catch (error) {
        console.error('Error creating session:', error);
        Toast.error('Failed to Create', error.message);
        startBtn.disabled = false;
        startBtn.textContent = 'Start Session';
    }
}

function continueSession(sessionId) {
    window.location.href = `question_entry.html?session_id=${sessionId}`;
}

function viewSession(sessionId) {
    // For now, also go to question entry (will add view mode later)
    window.location.href = `question_entry.html?session_id=${sessionId}&mode=view`;
}

// =========================================================================
// Delete Session
// =========================================================================

let deleteSessionId = null;

function confirmDeleteSession(sessionId, sessionName) {
    if (sessionName === undefined) {
        const session = SessionState.previousSessions.find(s => s.id === sessionId);
        sessionName = (session && session.session_name) || 'Untitled Session';
    }
    deleteSessionId = sessionId;
    document.getElementById('delete-session-name').textContent = sessionName;
    Modal.open('delete-session-modal');
}

async function deleteSession() {
    if (!deleteSessionId) return;
    
    const confirmBtn = document.getElementById('delete-session-confirm');
    confirmBtn.disabled = true;
    confirmBtn.innerHTML = '<span class="spinner spinner-sm"></span> Deleting...';
    
    try {
        await api.deleteReviewSession(deleteSessionId);
        if (window.eventBus) eventBus.emit('session:deleted', { id: deleteSessionId });

        Modal.close('delete-session-modal');
        Toast.success('Session Deleted', 'The review session has been removed.');
        
        // Reload sessions list
        await loadPreviousSessions();
        
    } catch (error) {
        console.error('Error deleting session:', error);
        Toast.error('Failed to Delete', error.message);
    } finally {
        confirmBtn.disabled = false;
        confirmBtn.textContent = 'Delete Session';
        deleteSessionId = null;
    }
}

// =========================================================================
// Edit Session Modal
// =========================================================================

/**
 * The Edit Session modal's Kind select (#998). An unspecified session
 * shows "Unspecified" and keeps it unless the student picks a kind; a
 * session that has a kind offers only the two kinds, so saving the form
 * never clears a kind the student chose.
 */
function fillEditSessionKind(session) {
    const select = document.getElementById('edit-session-kind');
    if (!select) return;
    const key = sessionKindKey(session);
    const options = [['practice', SESSION_KIND_LABELS.practice],
                     ['practice_exam', SESSION_KIND_LABELS.practice_exam]];
    if (key === 'unspecified') options.unshift(['unspecified', SESSION_KIND_LABELS.unspecified]);
    setSelectOptions(select, options);
    select.value = key;
}

function editSession(sessionId) {
    const session = SessionState.previousSessions.find(s => s.id === sessionId);
    if (!session) return;

    document.getElementById('edit-session-id').value = sessionId;
    document.getElementById('edit-session-name').value = session.session_name || '';
    document.getElementById('edit-session-date').value = session.date_encountered || '';
    document.getElementById('edit-session-total-questions').value = session.total_questions || '';
    document.getElementById('edit-session-total-incorrect').value = session.total_incorrect;
    fillEditSessionKind(session);

    // Clear any previous error
    document.getElementById('edit-session-error').style.display = 'none';

    // #831 Wave 2: a new session's counts are read-only (decision 5); an
    // older one's typed totals stay editable.
    const logged = isLoggedSession(session);
    document.getElementById('edit-session-typed-totals').hidden = logged;
    const countsEl = document.getElementById('edit-session-logged-counts');
    countsEl.hidden = !logged;
    countsEl.textContent = logged ? loggedCountsSentence(session) : '';
    const hint = document.getElementById('edit-session-min-hint');
    hint.textContent = '';
    EditSessionState.sessionId = sessionId;
    EditSessionState.entries = [];

    // Build source dropdown from already-loaded sources. A session whose bank
    // has since been taken off this exam (#989) still shows its own bank.
    const options = SessionState.sources.map(source => ({
        value: String(source.id),
        label: source.source_name
    }));
    const own = session.question_source_id;
    if (own && !SessionState.sources.some(s => s.id === own)) {
        const elsewhere = SessionState.allSources.find(s => s.id === own);
        if (elsewhere) options.push({ value: String(own), label: elsewhere.source_name });
    }

    // Clear previous instance if exists
    if (SessionState.editSourceSelect) {
        SessionState.editSourceSelect = null;
    }

    const container = document.getElementById('edit-source-select-container');
    container.innerHTML = '';
    SessionState.editSourceSelect = new CustomSelect(container, {
        id: 'edit-session-source',
        placeholder: 'Select a source...',
        options: options,
        value: session.question_source_id ? String(session.question_source_id) : ''
    });

    // Load and render timer round history
    loadRoundHistory(sessionId);

    Modal.open('edit-session-modal');

    // The list exists on screen only once it has loaded, so the tour
    // rebuilds after it to reach its step (#682). Behind a typeof check and
    // a try, as on load.
    loadEditSessionEntries(sessionId).finally(() => {
        try {
            if (typeof WimiTour !== 'undefined') WimiTour.start('session-setup');
        } catch (e) {
            console.error('Tour failed to start:', e);
        }
    });
}

// =========================================================================
// Edit Session: the entries list (#831 Wave 2)
// =========================================================================
//
// One way to delete an entry, for both kinds of session: from this list,
// one row at a time, after a confirm in the row (decision 5: no action
// deletes entries by changing a number). It replaces the old picker, which
// opened when Questions Incorrect went below the logged count and deleted
// the checked entries before saving the session.

const EditSessionState = { sessionId: null, entries: [] };

/** "12 questions · 9 right · 3 wrong (counted from entries)". */
function loggedCountsSentence(session) {
    const total = Number(session.total_questions || 0);
    const wrong = Number(session.total_incorrect || 0);
    return `${total} question${total === 1 ? '' : 's'} \u00b7 ${total - wrong} right `
        + `\u00b7 ${wrong} wrong (counted from entries)`;
}

async function loadEditSessionEntries(sessionId, { focusIndex = null } = {}) {
    const block = document.getElementById('edit-session-entries');
    const list = document.getElementById('edit-session-entry-list');
    if (!block || !list) return;
    let entries = [];
    try {
        entries = (await api.getSessionEntries(sessionId)) || [];
    } catch (error) {
        console.error('Error loading entries:', error);
        list.replaceChildren(textItem('Could not load the entries.'));
        block.hidden = false;
        return;
    }
    // The modal may have been closed, or opened on another session, while
    // the list loaded.
    if (EditSessionState.sessionId !== sessionId) return;
    EditSessionState.entries = entries;
    entries.sort((a, b) => (a.entry_order || 0) - (b.entry_order || 0));
    list.replaceChildren(...entries.map(renderEditSessionEntryRow));
    block.hidden = entries.length === 0;
    // The tour's step names deleting from this list, so the list carries its
    // anchor only while it has rows. Removed again on close: the modal is
    // hidden by visibility, which leaves its contents a box the tour would
    // count as rendered.
    if (entries.length > 0) list.setAttribute('data-tour-anchor', 'session-edit-entries');
    else list.removeAttribute('data-tour-anchor');

    const session = SessionState.previousSessions.find(s => s.id === sessionId);
    const hint = document.getElementById('edit-session-min-hint');
    if (hint) {
        hint.textContent = session && !isLoggedSession(session) && entries.length > 0
            ? `${entries.length} entr${entries.length === 1 ? 'y' : 'ies'} logged; `
              + 'to go lower, delete entries from the list below'
            : '';
    }
    if (focusIndex !== null) {
        const buttons = list.querySelectorAll('.edit-entry-delete');
        const target = buttons[Math.min(focusIndex, buttons.length - 1)]
            || document.getElementById('edit-session-cancel');
        target?.focus();
    }
}

function textItem(text) {
    const li = document.createElement('li');
    li.className = 'entry-picker-item';
    li.textContent = text;
    return li;
}

/** One row, from nodes: every value is the student's or an installed file's (#548). */
function renderEditSessionEntryRow(entry) {
    const li = document.createElement('li');
    li.className = 'entry-picker-item';
    li.dataset.entryId = String(entry.id);
    li.setAttribute('data-testid', `session-edit-entry-${entry.id}`);

    const mark = document.createElement('span');
    mark.className = 'edit-entry-result ' + (entry.is_correct ? 'is-correct' : 'is-wrong');
    mark.textContent = entry.is_correct ? '\u2713 Right' : '\u2717 Wrong';

    const details = document.createElement('div');
    details.className = 'entry-picker-details';
    const qid = document.createElement('div');
    qid.className = 'entry-picker-question-id';
    qid.textContent = entry.question_id || 'No ID';
    details.appendChild(qid);
    // The serializer's field is primary_subjects (entry.subjects never
    // existed, so this line never rendered before #831 Wave 2).
    const subjects = (entry.primary_subjects || []).map(x => x.name).filter(Boolean).join(', ');
    if (subjects) {
        const line = document.createElement('div');
        line.className = 'entry-picker-subjects';
        line.textContent = subjects;
        details.appendChild(line);
    }
    // The legacy notes column holds rich-text HTML, so it is reduced to plain
    // text BEFORE truncating (#34), through the same inert parse the entry
    // browser cards use, and set as text.
    const notes = window.WimiTextPreview
        ? window.WimiTextPreview.htmlToPreviewText(entry.notes_preview || entry.notes || '') : '';
    if (notes) {
        const line = document.createElement('div');
        line.className = 'entry-picker-notes';
        line.textContent = notes.substring(0, 80);
        details.appendChild(line);
    }

    li.append(mark, details);
    if (entry.is_draft) {
        const badge = document.createElement('span');
        badge.className = 'badge badge-in-progress';
        badge.textContent = 'Draft';
        li.appendChild(badge);
        // What it lacks, so the draft Finish session refuses on can be found
        // and fixed from here (2026-11-27).
        const reason = window.WimiDraftReason ? WimiDraftReason.needs(entry) : '';
        if (reason) {
            const line = document.createElement('div');
            line.className = 'entry-picker-draft-reason';
            line.setAttribute('data-testid', `session-edit-entry-draft-reason-${entry.id}`);
            line.textContent = reason.charAt(0).toUpperCase() + reason.slice(1);
            details.appendChild(line);
        }
    }
    li.appendChild(editEntryActions(entry));
    return li;
}

function editEntryActions(entry) {
    const wrap = document.createElement('div');
    wrap.className = 'edit-entry-actions';
    const del = document.createElement('button');
    del.type = 'button';
    del.className = 'btn btn-danger-outline btn-sm edit-entry-delete';
    del.textContent = 'Delete';
    del.setAttribute('aria-label', `Delete entry ${entry.question_id || 'with no ID'}`);
    del.setAttribute('data-testid', `session-edit-entry-delete-${entry.id}`);
    del.addEventListener('click', () => askToDeleteEntry(entry, wrap));
    wrap.appendChild(del);
    return wrap;
}

/** The confirm, in the row: one question, Delete or Cancel. */
function askToDeleteEntry(entry, wrap) {
    const question = document.createElement('span');
    question.className = 'edit-entry-question';
    question.textContent = 'Delete this entry?';
    const yes = document.createElement('button');
    yes.type = 'button';
    yes.className = 'btn btn-danger btn-sm';
    yes.textContent = 'Delete';
    yes.setAttribute('data-testid', `session-edit-entry-confirm-${entry.id}`);
    const no = document.createElement('button');
    no.type = 'button';
    no.className = 'btn btn-secondary btn-sm';
    no.textContent = 'Cancel';
    no.setAttribute('data-testid', `session-edit-entry-cancel-${entry.id}`);
    no.addEventListener('click', () => {
        const fresh = editEntryActions(entry);
        wrap.replaceWith(fresh);
        fresh.querySelector('button')?.focus();
    });
    yes.addEventListener('click', () => deleteEntryFromList(entry, yes));
    wrap.replaceChildren(question, yes, no);
    no.focus();
}

async function deleteEntryFromList(entry, button) {
    const sessionId = EditSessionState.sessionId;
    const index = EditSessionState.entries.findIndex(e => e.id === entry.id);
    button.disabled = true;
    try {
        await api.deleteQuestionEntry(entry.id);
    } catch (error) {
        button.disabled = false;
        Toast.error('Not deleted', error.message || 'Could not delete the entry.');
        return;
    }
    if (window.eventBus) eventBus.emit('entry:deleted', { id: entry.id });
    // The counts and the card move with the list.
    await loadPreviousSessions({ followSessionId: sessionId });
    const session = SessionState.previousSessions.find(s => s.id === sessionId);
    if (session && isLoggedSession(session)) {
        document.getElementById('edit-session-logged-counts').textContent =
            loggedCountsSentence(session);
    }
    // Focus: the next row's Delete, else the previous row's, else Cancel.
    await loadEditSessionEntries(sessionId, { focusIndex: Math.max(0, index) });
    Toast.success('Entry deleted', 'The entry has been removed from this session.');
}

async function loadRoundHistory(sessionId) {
    const section = document.getElementById('round-history-section');
    const list = document.getElementById('round-history-list');
    if (!section || !list) return;

    try {
        const rounds = await api.getTimerRounds(sessionId);
        if (!rounds || rounds.length === 0) {
            section.style.display = 'none';
            return;
        }
        section.style.display = 'block';
        renderRoundHistory(rounds);
    } catch (err) {
        console.error('Failed to load round history:', err);
        section.style.display = 'none';
    }
}

/**
 * Format total seconds as mm:ss string.
 * @param {number} totalSeconds
 * @returns {string} e.g. "12:45"
 */
function formatMmSs(totalSeconds) {
    if (totalSeconds == null || isNaN(totalSeconds)) return '';
    const sec = Math.round(totalSeconds);
    const m = Math.floor(sec / 60);
    const s = sec % 60;
    return `${m}:${String(s).padStart(2, '0')}`;
}

/**
 * Parse a mm:ss (or plain number of minutes) string into total seconds.
 * Accepts: "12:45", "12", "0:30"
 * @param {string} str
 * @returns {number|null} total seconds, or null if invalid
 */
function parseMmSs(str) {
    if (!str || !str.trim()) return null;
    const trimmed = str.trim();

    // mm:ss format
    const match = trimmed.match(/^(\d+):([0-5]?\d)$/);
    if (match) {
        return parseInt(match[1], 10) * 60 + parseInt(match[2], 10);
    }

    // Plain number — treat as minutes
    const num = parseInt(trimmed, 10);
    if (!isNaN(num) && num >= 0 && String(num) === trimmed) {
        return num * 60;
    }

    return null;
}

function renderRoundHistory(rounds) {
    const list = document.getElementById('round-history-list');
    if (!list) return;
    list.innerHTML = '';

    rounds.forEach(round => {
        const breakSec = round.total_break_seconds || 0;
        const breakStr = breakSec > 0 ? `${Math.round(breakSec / 60)}m break` : '';
        const startStr = round.started_at ? new Date(toISOUTC(round.started_at)).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : '';
        const endStr = round.ended_at ? new Date(toISOUTC(round.ended_at)).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : 'active';

        const durationMmSs = formatMmSs(round.duration_minutes * 60);
        const studiedMmSs = round.actual_studied_seconds != null ? formatMmSs(round.actual_studied_seconds) : '';

        const item = document.createElement('div');
        item.className = 'round-history-item';
        item.dataset.roundId = round.id;
        item.setAttribute('data-testid', `session-round-${round.id}`);
        item.innerHTML = `
            <span class="round-label">R${round.round_number}</span>
            <div class="round-field">
                <label class="round-field-label">Duration</label>
                <input type="text" class="round-duration-input round-mmss-input" value="${durationMmSs}" data-round-id="${round.id}" data-testid="session-round-${round.id}-duration" placeholder="mm:ss" title="Planned duration (mm:ss)" />
            </div>
            <div class="round-field">
                <label class="round-field-label">Studied</label>
                <input type="text" class="round-actual-studied-input round-mmss-input" value="${studiedMmSs}" data-round-id="${round.id}" data-testid="session-round-${round.id}-studied" placeholder="mm:ss" title="Actual time studied (mm:ss)" />
            </div>
            <span class="round-meta">${startStr}–${endStr}${breakStr ? ' | ' + breakStr : ''}</span>
            <span class="round-actions">
                <button onclick="saveRoundEdits(${round.id})" data-testid="session-round-${round.id}-save" title="Save">Save</button>
                <button onclick="deleteRound(${round.id})" data-testid="session-round-${round.id}-delete" title="Delete">Del</button>
            </span>
        `;
        list.appendChild(item);
    });
}

async function saveRoundEdits(roundId) {
    const durInput = document.querySelector(`.round-duration-input[data-round-id="${roundId}"]`);
    const studiedInput = document.querySelector(`.round-actual-studied-input[data-round-id="${roundId}"]`);
    if (!durInput) return;

    const durSeconds = parseMmSs(durInput.value);
    if (durSeconds == null || durSeconds < 60) {
        alert('Duration must be at least 1:00 (mm:ss).');
        return;
    }
    // Convert to minutes, rounding up so partial minutes are preserved
    const durMinutes = Math.ceil(durSeconds / 60);

    const updates = { duration_minutes: durMinutes };

    if (studiedInput && studiedInput.value.trim() !== '') {
        const studiedSeconds = parseMmSs(studiedInput.value);
        if (studiedSeconds == null || studiedSeconds < 0) {
            alert('Studied time must be a valid mm:ss value.');
            return;
        }
        updates.actual_studied_seconds = studiedSeconds;
    }

    try {
        await api.updateTimerRound(roundId, updates);
        const sessionId = parseInt(document.getElementById('edit-session-id').value, 10);
        if (sessionId) loadRoundHistory(sessionId);
    } catch (err) {
        console.error('Failed to update round:', err);
        alert('Failed to update round.');
    }
}

async function deleteRound(roundId) {
    if (!confirm('Delete this timer round?')) return;
    try {
        await api.deleteTimerRound(roundId);
        // Remove the row from the list
        const item = document.querySelector(`.round-history-item[data-round-id="${roundId}"]`);
        if (item) item.remove();
        // Hide section if no rounds remain
        const list = document.getElementById('round-history-list');
        if (list && list.children.length === 0) {
            document.getElementById('round-history-section').style.display = 'none';
        }
    } catch (err) {
        console.error('Failed to delete round:', err);
        alert('Failed to delete round.');
    }
}

async function saveEditedSession() {
    const sessionId = parseInt(document.getElementById('edit-session-id').value);
    if (!sessionId) return;

    const newName = document.getElementById('edit-session-name').value.trim();
    const newDate = document.getElementById('edit-session-date').value;
    const newTotalQuestions = parseInt(document.getElementById('edit-session-total-questions').value);
    const newTotalIncorrect = parseInt(document.getElementById('edit-session-total-incorrect').value);
    const newSourceId = SessionState.editSourceSelect
        ? parseInt(SessionState.editSourceSelect.getValue())
        : null;

    const errorEl = document.getElementById('edit-session-error');
    const errorText = document.getElementById('edit-session-error-text');
    const refuse = (sentence) => {
        errorText.textContent = sentence;
        errorEl.style.display = 'flex';
    };

    // Find current session to check entries_completed
    const session = SessionState.previousSessions.find(s => s.id === sessionId);
    if (!session) return;
    const logged = isLoggedSession(session);

    let effectiveIncorrect = null;
    if (!logged) {
        // 0 incorrect is a real session (the DB allows it): it used to be
        // refused here with no message, so it could not be edited at all.
        if (isNaN(newTotalQuestions) || newTotalQuestions < 1) {
            refuse('Total Questions is a whole number of at least 1.');
            return;
        }
        if (isNaN(newTotalIncorrect) || newTotalIncorrect < 0) {
            refuse('Questions Incorrect is a whole number, 0 or more.');
            return;
        }
        // Auto-cap: total_incorrect cannot exceed total_questions
        effectiveIncorrect = Math.min(newTotalIncorrect, newTotalQuestions);
        if (effectiveIncorrect !== newTotalIncorrect) {
            document.getElementById('edit-session-total-incorrect').value = effectiveIncorrect;
        }
        // #831 Wave 2 (decision 5): lowering never deletes anything.
        const loggedEntries = Math.max(EditSessionState.entries.length,
                                        Number(session.entries_completed) || 0);
        if (effectiveIncorrect < loggedEntries) {
            refuse(`${loggedEntries} entr${loggedEntries === 1 ? 'y is' : 'ies are'} logged. `
                + 'Delete entries from the list below to go lower.');
            return;
        }
    }

    // Normal save
    errorEl.style.display = 'none';

    try {
        const updates = {};
        if (newName) updates.session_name = newName;
        if (newDate) updates.date_encountered = newDate;
        // A new session's counts are its entries' (decision 5), never sent.
        if (!logged) {
            updates.total_questions = newTotalQuestions;
            updates.total_incorrect = effectiveIncorrect;
        }
        if (newSourceId && !isNaN(newSourceId)) updates.question_source_id = newSourceId;
        // #998: sent only when the student picked a kind other than the
        // session's own, so an unspecified session stays unspecified unless
        // a kind is chosen here.
        const kindSelect = document.getElementById('edit-session-kind');
        const newKind = kindSelect ? kindSelect.value : null;
        if ((newKind === 'practice' || newKind === 'practice_exam')
                && newKind !== session.session_kind) {
            updates.session_kind = newKind;
        }

        // Status transitions, for an older session only: a new one is
        // completed by Finish session and nothing else.
        if (!logged && effectiveIncorrect <= session.entries_completed
                && session.session_status !== 'completed') {
            updates.session_status = 'completed';
        } else if (!logged && effectiveIncorrect > session.entries_completed
                && session.session_status === 'completed') {
            updates.session_status = 'in_progress';
            updates.completed_at = null;
        }

        await api.updateReviewSession(sessionId, updates);
        await assistantFieldsEdited('review_session', sessionId, changedFields(session, updates));
        closeEditSessionModal();
        await loadPreviousSessions({ followSessionId: sessionId });
        Toast.success('Session Updated', 'Session details have been saved.');
    } catch (error) {
        console.error('Error updating session:', error);
        Toast.error('Error', 'Failed to update session: ' + error.message);
    }
}

function closeEditSessionModal() {
    if (SessionState.editSourceSelect) {
        SessionState.editSourceSelect = null;
    }
    const container = document.getElementById('edit-source-select-container');
    if (container) container.innerHTML = '';
    EditSessionState.sessionId = null;
    EditSessionState.entries = [];
    const entriesBlock = document.getElementById('edit-session-entries');
    if (entriesBlock) entriesBlock.hidden = true;
    document.getElementById('edit-session-entry-list')?.removeAttribute('data-tour-anchor');
    Modal.close('edit-session-modal');
    // A tip left open on that field would ring a closed modal, so rebuild:
    // its target no longer resolves and it is dropped (#682).
    try {
        if (typeof WimiTour !== 'undefined' && WimiTour.isOpen()) WimiTour.start('session-setup');
    } catch (e) {
        console.error('Tour failed to start:', e);
    }
}

// =========================================================================
// Initialization
// =========================================================================

/**
 * Hand the form to the student: clear `inert`, drop isLoading, and say so.
 *
 * Until this runs, .session-page ships `inert`, so a click has nowhere to land
 * and a keystroke cannot be typed -- which is the point (#120). Two separate
 * things were being lost in that window:
 *
 * 1. The form got stuck. `input` / `change` handlers are bound by
 *    initializeFormValidation() at the very end of the chain, so a keystroke
 *    before that never ran validateForm() and #btn-start-session stayed
 *    disabled on a visibly complete form. Nothing said so.
 * 2. Three fields were reverted. The chain assigns #session-date today's date
 *    unconditionally, and initializeSessionDuration() assigns the preset and
 *    custom-minutes inputs from the stored preference after its own await. A
 *    back-dated session or a chosen duration was simply overwritten.
 *
 * SessionState.isLoading moves here because one gate must own the flag and the
 * attribute together, or the flag can claim ready while the page still refuses
 * input (#114's rule). It was declared `true` and never cleared or read by
 * anything, so this is the first thing that makes it mean something.
 */
function markSessionSetupReady() {
    if (SessionState.isPageReady) return;
    SessionState.isPageReady = true;
    SessionState.isLoading = false;

    const page = document.querySelector('.session-page');
    if (page) page.removeAttribute('inert');

    // Say so (#127). `inert` removes .session-page from the accessibility tree
    // as well as refusing its input, so until this moment a screen reader has
    // been reading an empty document. .page-gate is the sibling element that
    // is not gated, and changing its text is what gets announced; a gate too
    // brief to be worth announcing clears it instead.
    //
    // AFTER removeAttribute, inside a try, behind a typeof check, and its
    // return value deliberately ignored. Nothing added for assistive tech --
    // a forgotten <script> tag included -- may be able to leave the page
    // gated. See src/web/js/page_gate.js.
    try {
        if (typeof PageGate !== 'undefined') PageGate.release('Session form ready.');
    } catch (err) {
        console.warn('PageGate.release failed; the form is released anyway:', err);
    }
}

// =========================================================================
// Planned session prefill (#778)
// =========================================================================

/**
 * The URL query that names the plan this page was opened for: `planned_id=`
 * for a plan row, or `series_id=&occurrence_date=` for an occurrence of a
 * weekly series that has no row of its own (#1058). '' when there is none.
 */
function plannedSessionQuery() {
    const plannedId = getUrlParam('planned_id');
    if (plannedId) return 'planned_id=' + encodeURIComponent(plannedId);
    const seriesId = getUrlParam('series_id');
    const day = getUrlParam('occurrence_date');
    if (seriesId && day) {
        return 'series_id=' + encodeURIComponent(seriesId)
            + '&occurrence_date=' + encodeURIComponent(day);
    }
    return '';
}

/**
 * Read the plan named by ?planned_id= (or by ?series_id=&occurrence_date=,
 * read without writing anything, #1058) and keep it on SessionState. A plan
 * that cannot be read is reported and the form behaves as it always did.
 */
async function loadPlannedSessionPrefill() {
    const plannedId = getUrlParam('planned_id');
    const seriesId = getUrlParam('series_id');
    const occurrenceDate = getUrlParam('occurrence_date');
    SessionState.plannedSession = null;
    if (!plannedId && !(seriesId && occurrenceDate)) return;
    try {
        const plan = plannedId
            ? await api.getPlannedSession(parseInt(plannedId))
            : await api.getPlannedOccurrence(parseInt(seriesId), occurrenceDate);
        if (plan && plan.status === 'planned') {
            SessionState.plannedSession = plan;
            SessionState.selectedSourceId = plan.question_source_id || null;
        } else if (plan) {
            Toast.warning('That planned session is ' + plan.status + '; starting a fresh session instead.');
        }
    } catch (error) {
        console.warn('Could not load the planned session:', error);
        Toast.warning('That planned session could not be read; starting a fresh session instead.');
    }
}

/**
 * Prefill the form from the plan once the controls exist: date, question
 * count, name and duration. The source is restored by loadQuestionSources
 * through SessionState.selectedSourceId.
 *
 * The date (#1058, owner 2026-11-17): a plan dated after today starts
 * TODAY, because starting means doing it now and a session dated next week
 * would be missing from today's streak and heatmap. A past plan, or today's,
 * keeps its own date (#778 decision 4). Both are local days (#286).
 */
function plannedSessionStartDate(plan, today) {
    if (!plan.planned_date) return today;
    return plan.planned_date > today ? today : plan.planned_date;
}

function applyPlannedSessionToForm() {
    const plan = SessionState.plannedSession;
    if (!plan) return;
    const dateInput = document.getElementById('session-date');
    if (dateInput) dateInput.value = plannedSessionStartDate(plan, getTodayDateString());
    // A plan's question count is a reminder; a new session counts its own.
    const planned = document.getElementById('session-planned-questions');
    if (planned) {
        planned.hidden = !plan.planned_questions;
        planned.textContent = plan.planned_questions
            ? `Planned: ${plan.planned_questions} question${Number(plan.planned_questions) === 1 ? '' : 's'}` : '';
    }
    const nameInput = document.getElementById('session-name');
    if (nameInput && plan.title && !nameInput.value) nameInput.value = plan.title;
    const presetSelect = document.getElementById('session-duration-preset');
    const customInput = document.getElementById('session-duration-custom');
    if (presetSelect && plan.planned_duration_minutes) {
        const minutes = String(plan.planned_duration_minutes);
        const presetValues = Array.from(presetSelect.options).map(o => o.value);
        if (presetValues.includes(minutes)) {
            presetSelect.value = minutes;
            if (customInput) customInput.style.display = 'none';
        } else {
            presetSelect.value = 'custom';
            if (customInput) { customInput.style.display = 'inline-block'; customInput.value = minutes; }
        }
    }
    const badge = document.getElementById('exam-badge');
    if (badge) badge.textContent = 'Planned session';
    validateForm();
}

/**
 * A plan with no exam arrived (#1046). Turn the read-only Exam Context field
 * into a picker of the profile's exams; choosing one reloads this page with
 * that exam, so the rest of the form initialises exactly as it does for a
 * plan that had one. The started session takes that exam, and
 * start_planned_session writes it onto the plan row too.
 */
async function askForPlannedSessionExam(plannedQuery) {
    const choice = document.getElementById('session-exam-choice');
    const readOnly = document.getElementById('session-exam');
    const help = document.getElementById('session-exam-help');
    const title = document.getElementById('exam-name');
    try {
        await api.ready();
        const exams = await api.getAllExamContexts(true);
        title.textContent = 'Choose an exam';
        const badge = document.getElementById('exam-badge');
        if (badge) badge.textContent = 'Planned session';
        if (!exams || !exams.length) {
            if (help) help.textContent = 'This plan has no exam, and you have no exams yet. Add one from the dashboard, then start the plan again.';
            return;
        }
        const placeholder = document.createElement('option');
        placeholder.value = '';
        placeholder.textContent = 'Choose an exam';
        choice.appendChild(placeholder);
        exams.forEach(ex => {
            const o = document.createElement('option');
            o.value = String(ex.id);
            o.textContent = ex.exam_name;
            choice.appendChild(o);
        });
        choice.addEventListener('change', () => {
            if (!choice.value) return;
            window.location.href = 'session_setup.html?' + plannedQuery
                + '&exam_id=' + encodeURIComponent(choice.value);
        });
        if (readOnly) readOnly.hidden = true;
        choice.hidden = false;
        if (help) help.textContent = 'This plan has no exam. Choose the exam this session is for, and the rest of the form fills in.';
    } catch (error) {
        console.error('Could not list exams for the plan:', error);
        Toast.error('Could not list your exams', error.message);
    } finally {
        markSessionSetupReady();
        if (choice && !choice.hidden) choice.focus();
    }
}

async function initializeSessionSetup() {
    console.log('🚀 Initializing session setup page...');
    
    // Get exam context ID from URL
    const examId = getUrlParam('exam_id');
    if (!examId && plannedSessionQuery()) {
        // #1046: a plan with no exam. Chapter 34 promises the student is asked
        // for one when they start it, so ask rather than redirect.
        await askForPlannedSessionExam(plannedSessionQuery());
        return;
    }
    if (!examId) {
        // Outside the try below, so the finally does not cover it. Release the
        // form anyway: the page is about to redirect, and leaving it `inert`
        // would freeze the last frame the student sees (#120, #114's rule).
        markSessionSetupReady();
        Toast.error('Missing Exam', 'No exam selected. Redirecting...');
        setTimeout(() => {
            window.location.href = 'index.html';
        }, 1500);
        return;
    }
    
    SessionState.examContextId = parseInt(examId);
    let initialized = false;
    
    try {
        await api.ready();
        
        // Load exam context
        SessionState.examContext = await api.getExamContext(SessionState.examContextId);
        
        // Update header
        document.getElementById('exam-name').textContent = SessionState.examContext.exam_name;
        document.getElementById('session-exam').value = SessionState.examContext.exam_name;
        
        // Set default date to today
        document.getElementById('session-date').value = getTodayDateString();

        // #778: arriving from the calendar with ?planned_id= prefills the form
        // from the plan, and Start then goes through startPlannedSession so the
        // plan and the session are linked and one session appears, not two.
        await loadPlannedSessionPrefill();
        
        // Load data
        await Promise.all([
            loadQuestionSources(),
            loadPreviousSessions()
        ]);
        listenForAssistantSessionChanges();   // #1117 Wave 4

        // Pre-fill session duration from user preferences
        await initializeSessionDuration();
        applyPlannedSessionToForm();

        // Initialize modal handlers
        initializeModalHandlers();

        // Initialize form validation
        initializeFormValidation();
        
        console.log('✅ Session setup page initialized');
        initialized = true;
        
    } catch (error) {
        console.error('Error initializing session setup:', error);
        Toast.error('Initialization Failed', error.message);
    } finally {
        // In a `finally`, and that is the load-bearing part: this page stays
        // put when its init fails -- it reports a toast and does not redirect
        // -- so a release reached only from the happy path would leave a
        // permanently dead form on screen. A permanently gated page is a far
        // worse bug than the one this gate fixes (#114's own rule).
        markSessionSetupReady();

        // The first-run tour (#430). AFTER the release: until then the form
        // is `inert`, so a tour drawn over it could be neither reached nor
        // read. Both loaders have resolved by now, so every target is painted.
        // Not on a failed init, where the page is a toast over a half-filled
        // form. Behind a typeof check and a try, and after the release rather
        // than before it, so a broken tour can never leave the page gated.
        if (initialized) {
            try {
                if (typeof WimiTour !== 'undefined') WimiTour.start('session-setup');
            } catch (e) {
                console.error('Tour failed to start:', e);
            }
        }
    }
}

function initializeModalHandlers() {
    // Add Source Modal
    Modal.initCloseHandlers('add-source-modal');
    document.getElementById('btn-add-source')?.addEventListener('click', openAddSourceModal);
    document.getElementById('add-source-cancel')?.addEventListener('click', () => Modal.close('add-source-modal'));
    document.getElementById('add-source-save')?.addEventListener('click', saveNewSource);

    // Add from your other exams (#989)
    Modal.initCloseHandlers('other-exam-sources-modal');
    document.getElementById('btn-source-other-exams')?.addEventListener('click', openOtherExamSourcesModal);
    document.getElementById('other-exam-sources-close')?.addEventListener('click', () => Modal.close('other-exam-sources-modal'));

    // Enter key to save
    document.getElementById('new-source-name')?.addEventListener('keydown', (e) => {
        if (e.key === 'Enter') saveNewSource();
    });
    
    // Manage Sources Modal
    Modal.initCloseHandlers('manage-sources-modal');
    document.getElementById('btn-manage-sources')?.addEventListener('click', () => {
        loadSourcesForModal();
        Modal.open('manage-sources-modal');
    });
    document.getElementById('manage-sources-close')?.addEventListener('click', () => Modal.close('manage-sources-modal'));
    document.getElementById('manage-sources-add')?.addEventListener('click', () => {
        Modal.close('manage-sources-modal');
        openAddSourceModal();
    });
    
    // Edit Source Modal
    Modal.initCloseHandlers('edit-source-modal', () => {
        // Re-open manage modal when edit is closed
        Modal.open('manage-sources-modal');
    });
    document.getElementById('edit-source-cancel')?.addEventListener('click', () => {
        Modal.close('edit-source-modal');
        Modal.open('manage-sources-modal');
    });
    document.getElementById('edit-source-save')?.addEventListener('click', saveEditedSource);
    document.getElementById('edit-source-delete')?.addEventListener('click', confirmDeleteSource);
    
    // Delete Source Modal
    Modal.initCloseHandlers('delete-source-modal', () => {
        Modal.open('edit-source-modal');
    });
    document.getElementById('delete-source-cancel')?.addEventListener('click', () => {
        Modal.close('delete-source-modal');
        Modal.open('edit-source-modal');
    });
    document.getElementById('delete-source-confirm')?.addEventListener('click', deleteSource);
    
    // Delete Session Modal
    Modal.initCloseHandlers('delete-session-modal');
    document.getElementById('delete-session-cancel')?.addEventListener('click', () => {
        Modal.close('delete-session-modal');
        deleteSessionId = null;
    });
    document.getElementById('delete-session-confirm')?.addEventListener('click', deleteSession);

    // Edit Session Modal
    Modal.initCloseHandlers('edit-session-modal', closeEditSessionModal);
    document.getElementById('edit-session-save')?.addEventListener('click', saveEditedSession);
    document.getElementById('edit-session-cancel')?.addEventListener('click', closeEditSessionModal);

}

function initializeFormValidation() {
    // Date and other inputs
    document.getElementById('session-date')?.addEventListener('change', validateForm);
    
    // Start session button
    document.getElementById('btn-start-session')?.addEventListener('click', startSession);
}

// =========================================================================
// Export Session Question IDs
// =========================================================================

async function exportSessionIds(sessionId) {
    try {
        const entries = await api.getSessionEntries(sessionId) || [];
        // #831 (owner, comment 14474): the export dialog carries a switch,
        // Mistakes only / All questions, shown every time and starting on
        // Mistakes only.
        const collect = (list) => {
            const ids = [];
            let skippedCount = 0;
            list.forEach(entry => {
                if (entry.question_id) ids.push(String(entry.question_id));
                else skippedCount++;
            });
            return { ids, skippedCount };
        };
        const scopes = {
            mistakes: collect(entries.filter(entry => !entry.is_correct)),
            all: collect(entries),
        };
        if (scopes.all.ids.length === 0) {
            Toast.warning('No Question IDs', 'None of the entries in this session have a question ID.');
            return;
        }
        await ExportQuestionIdsDialog.show(null, { scopes });
    } catch (error) {
        console.error('Error exporting session IDs:', error);
        Toast.error('Export Failed', error.message);
    }
}

// =========================================================================
// Expose Global Functions
// =========================================================================

window.continueSession = continueSession;
window.viewSession = viewSession;
window.confirmDeleteSession = confirmDeleteSession;
window.editSession = editSession;
window.editSource = editSource;
window.exportSessionIds = exportSessionIds;

// =========================================================================
// Run Initialization
// =========================================================================

document.addEventListener('DOMContentLoaded', initializeSessionSetup);
