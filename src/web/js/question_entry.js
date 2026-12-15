/**
 * WIMI Question Entry JavaScript
 * Phase 4 Stage 3 - Question Entry Form Logic
 */

// =========================================================================
// State Management
// =========================================================================

const EntryState = {
    sessionId: null,
    session: null,
    // #879: true once this visit has shown the Session Complete dialog, or
    // when the session was already complete as the form opened.
    completionShown: false,
    examContext: null,
    currentEntryIndex: 0,
    entries: [],
    currentEntry: null,
    isDirty: false,
    // validateForm's last answer, read by updateDraftIndicator.
    formComplete: false,
    // "The form is still markup." Cleared by markEntryFormReady(), which is
    // also what removes `inert` from .entry-page -- one flag, one gate, so the
    // flag can never say ready while the page still refuses input (#114).
    isLoading: true,
    // Latch so markEntryFormReady() is idempotent; it is called from more than
    // one place and polls itself while the editors mount.
    isFormReady: false,
    isNavigating: false, // Mutex to prevent auto-save during navigation
    // #1117 Wave 3: the "Entered by the AI assistant" marks on the entry on
    // screen (getAssistantMarks rows), and a counter so a read that lands
    // after the form moved to another entry is dropped.
    assistantMarks: [],
    assistantMarksToken: 0,
    // #831 Wave 2: the save in progress, as a promise. saveEntryAsDraft()
    // waits for it before it reads currentEntry, so an autosave tick and a
    // Save (or Got it right) can never both see "no entry yet" and both
    // create one.
    saveInFlight: null,
    // Got it right pressed and not finished yet; a second press is ignored.
    gotItRightBusy: false,
    autoSaveTimer: null,
    autoSaveInterval: 30000, // 30 seconds
    lastSaveTime: null,
    // Incremented by every markDirty(). `saveEntryAsDraft` snapshots it beside
    // its form snapshot and only calls markClean() if it has not moved, so an
    // edit made while a save is in flight is not reported as saved (#267).
    editGeneration: 0,

    // Rich text editors
    explanationEditor: null,
    reflectionEditor: null,
    // Multi-note editors: Array of { id, tempId, editor: RichEditor, linkedSubjectIds: [] }
    noteEditors: [],
    noteIdCounter: 0,
    // The two microphone controllers, one per writing field (#59). They own
    // the single-recording lock between them; see dictation.js.
    dictation: [],

    // Form data
    formData: {
        questionId: '',
        userAnswer: '',
        correctAnswer: '',
        perceivedDifficulty: null,
        timeSpent: null,
        timeUnit: 'minutes',
        primarySubjects: [],
        secondarySubjects: [],
        tags: [],
        reflection: '',
        explanation: '',
        notes: '',
        // Rich text JSON data (for round-trip editing)
        reflection_json: null,
        explanation_json: null,
        notes_json: null,
        media: [],
        notesList: [],
        // Per-primary-subject parent-context choice — see
        // POLYHIERARCHY_MIGRATION.md §7.3 (Tag context pill).
        // Map of { subjectId: parentNodeId } for subjects whose user-
        // chosen tag-context differs from the canonical primary edge.
        // Persisted via api.setPrimaryParentForEntry after each save.
        primaryParentChoices: {}
    },

    // Cache: subjectId -> array of parent-edge dicts (from
    // api.getEdgesForChild). Drives the Tag context pill render
    // without re-hitting the bridge on every chip rerender.
    subjectParentEdges: {},
    // Track which subjects had their parent edges synced to DB this
    // session so we don't write the same value repeatedly.
    primaryParentSynced: {},

    // Available data for selection
    tagHierarchy: [],
    subjects: [],
    // #856. Whether the exam has an active axis, read ONCE at load through
    // api.examUsesDimensions -- the same derived flag the tree editor and
    // session setup use -- rather than inferred from the subject list, so
    // the form cannot disagree with the tree editor about the same exam.
    // On a dimensioned exam Quick Add requires a parent and offers no Root
    // (owner, 2026-11-04); a parentless subject there would land in no axis,
    // which is the state the "Subjects not in any axis" panel (#605) repairs.
    examUsesDimensions: false,
    // #1131. Whether each active axis of the exam takes more than one primary
    // subject, keyed by dimension id, read once at load with the flag above.
    // The Primary search sinks an axis that is already full.
    dimensionAllowsMultiple: {},
    // Which subject row Quick Add was opened for, and therefore which row the
    // new or chosen subject is selected into (#694, absorbed by #856). It used
    // to be 'primary' unconditionally.
    quickAddTarget: 'primary',
    // The duplicate guard's "Create anyway" answer (#856). It holds until the
    // name changes or the dialog closes, so a save the PARENT rule then
    // refuses on an exam with axes does not re-ask the question the student
    // has just answered. Without it, pick-a-parent-then-Save re-fired the
    // guard every time and only a second "Create anyway" went through.
    quickAddGuardAccepted: false,

    // UI state
    imageSuggestionsDismissed: false,

    // Timer state
    timerIntervalId: null,
    timerExpired: false,
    timerPaused: false,
    activeRound: null,
    breakActive: false,
    breakEndTime: null,
    // #504: a break taken mid-round stops the round's clock, and the break's
    // end starts it again -- but only if this break was what stopped it.
    breakMidRound: false,
    breakPausedRound: false,
    userPreferences: null
};

// =========================================================================
// Toast Notification System
// =========================================================================

// Toasts are toast.js's (#417): one implementation, announced through a live
// region that exists before the first toast. `Toast` is its window global and
// takes the same calls this file's own copy did. session.css paints the card.
// The footer lift is hung on the container's creation rather than on page
// init, so it is in place for any toast, including one raised by an init
// that failed part-way.
WimiToast.configure({ look: 'card', onContainer: () => trackFooterClearance() });

/**
 * Keep toasts clear of the sticky footer (#932).
 *
 * Toasts are fixed to the bottom right, which is where the footer's Save &
 * Next sits. The success toast that every Save & Next raises covered that
 * button for its whole 4 s life, so a second prompt press landed on the
 * toast. session.css lifts `.toast-container` by `--entry-footer-clearance`;
 * this publishes the footer's measured height under that name and keeps it
 * current through a ResizeObserver, because the footer's height is not a
 * constant (it stacks under the narrow media query, and its buttons relabel).
 * The footer is sticky at `bottom: 0`, so its own height is exactly the band
 * at the bottom of the viewport it occupies.
 */
function trackFooterClearance() {
    const footer = document.querySelector('.entry-footer');
    if (!footer) return;
    const publish = () => {
        document.documentElement.style.setProperty(
            '--entry-footer-clearance', `${footer.getBoundingClientRect().height}px`);
    };
    publish();
    if (window.ResizeObserver) new ResizeObserver(publish).observe(footer);
}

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
    }
};

// =========================================================================
// Utility Functions
// =========================================================================

function getUrlParam(param) {
    const urlParams = new URLSearchParams(window.location.search);
    return urlParams.get(param);
}

function formatDate(dateStr) {
    if (!dateStr) return 'Unknown';
    try {
        const date = new Date(dateStr);
        return date.toLocaleDateString('en-US', { year: 'numeric', month: 'short', day: 'numeric' });
    } catch {
        return dateStr;
    }
}



/**
 * Set the pause button's glyph, tooltip and accessible name together.
 *
 * One function because the three must agree and an `aria-label` **wins over
 * a `title`**: adding a label for #306 without routing every update through
 * here would have left a screen reader saying "Pause timer" on a button that
 * resumes -- a worse bug than the glyph-as-name it fixes. The sites that set
 * these were already two of three in sync (the round-end reset put the pause
 * glyph back and left the tooltip reading "Resume timer"), so centralising
 * is also the smaller change.
 *
 * @param {'pause'|'resume'} mode what pressing the button will now do.
 */
function setTimerPauseAffordance(mode) {
    const pauseBtn = document.getElementById('btn-timer-pause');
    const iconEl = document.getElementById('timer-pause-icon');
    const resuming = mode === 'resume';
    const label = resuming ? 'Resume timer' : 'Pause timer';
    if (iconEl) iconEl.innerHTML = resuming ? '&#x25B6;' : '&#x23F8;';
    if (pauseBtn) {
        pauseBtn.title = label;
        pauseBtn.setAttribute('aria-label', label);
    }
}

function debounce(func, wait) {
    let timeout;
    return function executedFunction(...args) {
        const later = () => {
            clearTimeout(timeout);
            func(...args);
        };
        clearTimeout(timeout);
        timeout = setTimeout(later, wait);
    };
}

// =========================================================================
// Difficulty Rating
// =========================================================================

function initDifficultyRating() {
    const container = document.getElementById('difficulty-rating');
    const hiddenInput = document.getElementById('perceived-difficulty');
    
    if (!container) return;
    
    container.querySelectorAll('.difficulty-dot').forEach(dot => {
        dot.addEventListener('click', () => {
            const value = parseInt(dot.dataset.value);
            
            // Toggle selection
            if (hiddenInput.value === String(value)) {
                hiddenInput.value = '';
                dot.classList.remove('selected');
            } else {
                container.querySelectorAll('.difficulty-dot').forEach(d => d.classList.remove('selected'));
                dot.classList.add('selected');
                hiddenInput.value = value;
            }
            
            EntryState.formData.perceivedDifficulty = hiddenInput.value ? parseInt(hiddenInput.value) : null;
            markDirty();
            assistantFieldEdited('perceived_difficulty');
        });
    });
}

function setDifficultyRating(value) {
    const container = document.getElementById('difficulty-rating');
    const hiddenInput = document.getElementById('perceived-difficulty');
    
    if (!container) return;
    
    container.querySelectorAll('.difficulty-dot').forEach(dot => {
        if (parseInt(dot.dataset.value) === value) {
            dot.classList.add('selected');
        } else {
            dot.classList.remove('selected');
        }
    });
    
    hiddenInput.value = value || '';
}

// =========================================================================
// Subject Search & Selection (Phase 4 Stage 4 - Fuse.js Integration)
// =========================================================================

// Store keyboard controllers for cleanup
const keyboardControllers = {
    primarySubject: null,
    secondarySubject: null,
    tags: null
};

/**
 * Load all subjects for the exam and initialize fuzzy search index
 * Uses enhanced method with aliases for better searchability
 */
async function loadAllSubjectsForFuzzySearch() {
    if (!EntryState.session) return;

    try {
        console.log('📚 Loading all subjects for fuzzy search...');

        // Try to load with aliases first for enhanced search
        let subjects;
        try {
            subjects = await api.getAllSubjectsWithAliasesForExam(EntryState.session.exam_context_id);
            console.log('✅ Loaded subjects with alias support');
        } catch (aliasError) {
            // Fall back to basic method without aliases
            console.warn('⚠️ Alias-enhanced load failed, using basic method');
            subjects = await api.getAllSubjectsForExam(EntryState.session.exam_context_id);
        }

        EntryState.subjects = subjects || [];

        // Initialize fuzzy search index (will detect if aliases are present)
        if (typeof fuzzySearch !== 'undefined') {
            fuzzySearch.initSubjectIndex(subjects);
        } else {
            console.warn('⚠️ FuzzySearch not available, falling back to API search');
        }
    } catch (error) {
        console.error('Error loading subjects for fuzzy search:', error);
        // Fall back to API search if loading fails
    }
}

/**
 * Read once whether the exam has an active axis (#856). The same derived flag
 * the tree editor and session setup read, so the form agrees with them. A
 * failed read logs and leaves the plain-exam rule in force; the subject list
 * is deliberately not consulted as a substitute.
 */
async function loadExamUsesDimensions() {
    EntryState.examUsesDimensions = false;
    EntryState.dimensionAllowsMultiple = {};
    const examContextId = EntryState.session?.exam_context_id;
    if (!examContextId) return;
    try {
        const result = await api.examUsesDimensions(examContextId);
        EntryState.examUsesDimensions = !!(result && result.uses_dimensions);
        if (EntryState.examUsesDimensions) {
            const dimensions = await api.getDimensions(examContextId);
            for (const d of dimensions || []) {
                EntryState.dimensionAllowsMultiple[d.id] = !!d.allow_multiple;
            }
        }
    } catch (error) {
        console.warn('Could not read whether the exam uses axes; Quick Add keeps the plain-exam rule:', error);
    }
}

// =========================================================================
// Missing-dimension notice (#442)
//
// Owner, 2026-11-11: a non-blocking notice on the entry form. An entry that
// leaves a Required dimension empty can still be saved, and the form says
// which dimension it is missing; it also names a dimension that has
// "Allow multiple selections" off and carries more than one subject, which
// is what the tree editor's and the wizard's badges promise. Drafts show it
// too (owner, 2026-11-11). Nothing here may gate a save (#209): no save
// path reads EntryState.dimensionCoverage.
//
// It reads the PRIMARY subjects only (#13) through getEntryDimensionCoverage,
// which shares one rule with validate_entry_dimensions_complete, so the
// notice and a saved entry's check cannot disagree.
//
// The visible notice is drawn from nodes (names are stored text) and carries
// no role; #dimension-notice-announcer, outside the gated container, speaks
// a change once. It is never toasted.
// =========================================================================

let dimensionNoticeGeneration = 0;
let dimensionNoticeLastSpoken = '';
// Set by populateFormWithEntry just before it draws a saved entry's primary
// chips, and taken by the next refresh: arriving on an entry is not a
// change the student made, so its notice paints without being spoken
// (#442 review). EntryState.isLoading covers only the first load.
let dimensionNoticeArriving = false;

/** "A", "A and B", "A, B and C". */
function joinDimensionNames(names) {
    if (names.length <= 1) return names.join('');
    return names.slice(0, -1).join(', ') + ' and ' + names[names.length - 1];
}

/**
 * The notice's sentences for a coverage report, or [] when there is
 * nothing to say. Pure, so the copy can be read without a bridge.
 */
function dimensionNoticeSentences(report) {
    if (!report) return [];
    const sentences = [];
    const missing = (report.missing_dimension_details || [])
        .map(d => d.dimension_name);
    if (missing.length === 1) {
        sentences.push(`No subject yet from ${missing[0]}, a required dimension.`);
    } else if (missing.length > 1) {
        sentences.push(`No subject yet from ${joinDimensionNames(missing)}, which are required dimensions.`);
    }
    (report.over_tagged_dimensions || []).forEach(d => {
        sentences.push(`${d.dimension_name} expects one subject; this entry has ${d.count}.`);
    });
    if (sentences.length) {
        sentences.push('This is a reminder only: the entry still saves.');
    }
    return sentences;
}

/**
 * Draw the notice. ``allClear`` is true only when a coverage report came
 * back complete; every other empty paint (no subjects, a reset form, a
 * failed read) clears the announcer without speaking, because "every
 * required dimension now has a subject" would be false there (#442
 * review). ``quiet`` paints without speaking at all.
 */
function paintDimensionNotice(sentences, { allClear = false, quiet = false } = {}) {
    const notice = document.getElementById('dimension-notice');
    if (!notice) return;
    notice.replaceChildren(...sentences.map(text => {
        const p = document.createElement('p');
        p.textContent = text;
        return p;
    }));
    notice.hidden = sentences.length === 0;

    // Speak a change once, and only once the student has the form: the
    // notice an entry opens with is part of the page, not news.
    const announcer = document.getElementById('dimension-notice-announcer');
    if (!announcer) return;
    const spoken = sentences.join(' ');
    if (spoken === dimensionNoticeLastSpoken) return;
    const wasShowing = dimensionNoticeLastSpoken !== '';
    dimensionNoticeLastSpoken = spoken;
    if (EntryState.isLoading || quiet) {
        announcer.textContent = '';
        return;
    }
    if (spoken) {
        announcer.textContent = spoken;
    } else if (wasShowing && allClear) {
        announcer.textContent = 'Every required dimension now has a subject.';
    } else {
        announcer.textContent = '';
    }
}

/**
 * Recompute the notice from the primary subjects on screen. Called whenever
 * the primary chips are redrawn and once the exam's axes are known. A
 * generation counter keeps a slow answer from painting over a newer one.
 */
async function refreshDimensionNotice() {
    const generation = ++dimensionNoticeGeneration;
    const quiet = dimensionNoticeArriving;
    dimensionNoticeArriving = false;
    const examContextId = EntryState.session?.exam_context_id;
    if (!EntryState.examUsesDimensions || !examContextId) {
        EntryState.dimensionCoverage = null;
        paintDimensionNotice([], { quiet });
        return;
    }
    const ids = (EntryState.formData.primarySubjects || []).map(s => s.id);
    if (ids.length === 0) {
        // A blank entry is missing every axis, and the form already marks
        // Primary Subject(s) as required; listing the axes on an untouched
        // form would be noise, not news. The notice starts with the first
        // primary subject.
        EntryState.dimensionCoverage = null;
        paintDimensionNotice([], { quiet });
        return;
    }
    try {
        const report = await api.getEntryDimensionCoverage(examContextId, ids);
        if (generation !== dimensionNoticeGeneration) return;
        EntryState.dimensionCoverage = report || null;
        const sentences = dimensionNoticeSentences(report);
        paintDimensionNotice(sentences, {
            quiet,
            allClear: !!report && !!report.is_complete && sentences.length === 0,
        });
    } catch (error) {
        if (generation !== dimensionNoticeGeneration) return;
        // A failed read says nothing rather than something false.
        console.warn('Could not check the entry against the exam\'s dimensions:', error);
        EntryState.dimensionCoverage = null;
        paintDimensionNotice([], { quiet });
    }
}

// =========================================================================
// Ranking the subject search by what the entry still needs (#1131)
// =========================================================================
//
// On an exam with axes one large axis used to fill all ten rows: the list was
// cut to ten straight from the fuzzy index, which knows nothing of axes, and
// kept the subjects already on the entry. Owner 2026-11-26 (#1131): in the
// PRIMARY box, axes with no primary subject yet come first, axes that have one
// and take more come next, and a full axis (one primary subject, allow_multiple
// off) is SUNK, never hidden; the Secondary box keeps the index's order. Both
// boxes drop subjects already on the entry, and every row names its axis.

/** How many candidates the index is asked for before ranking and cutting. */
const SUBJECT_SEARCH_CANDIDATES = 50;
/** How many rows the dropdown shows. */
const SUBJECT_SEARCH_ROWS = 10;

/**
 * Pure ranking step, exposed for tests as window.WimiSubjectRanking.rank.
 *
 * results                     the index's results, best first
 * options.excludeIds          subject ids already on the entry (either row)
 * options.orderByNeed         true for the Primary box on an exam with axes
 * options.primaryDimensionIds axis ids of the entry's primary subjects
 * options.allowsMultiple      map of axis id -> allow_multiple
 * options.limit               rows to keep
 *
 * Within a group the index's order is kept (a stable sort by group). A
 * subject in no axis, or whose axis is unknown, ranks with the axes still
 * needed: nothing about it says it is full.
 */
function rankSubjectResults(results, options = {}) {
    const exclude = new Set((options.excludeIds || []).map(Number));
    const limit = options.limit || SUBJECT_SEARCH_ROWS;
    const kept = (results || []).filter(r => r && !exclude.has(Number(r.id)));
    if (!options.orderByNeed) return kept.slice(0, limit);
    const covered = new Set((options.primaryDimensionIds || [])
        .filter(id => id != null).map(Number));
    const allows = options.allowsMultiple || {};
    const group = (r) => {
        const dim = r.dimension_id;
        if (dim == null || !covered.has(Number(dim))) return 0;
        return allows[dim] ? 1 : 2;
    };
    return kept
        .map((r, i) => [r, i])
        .sort((a, b) => group(a[0]) - group(b[0]) || a[1] - b[1])
        .map(pair => pair[0])
        .slice(0, limit);
}

window.WimiSubjectRanking = { rank: rankSubjectResults };

/** The axis of a subject id, from the form's full subject list. */
function subjectDimensionFor(id) {
    const s = (EntryState.subjects || []).find(x => Number(x.id) === Number(id));
    return s
        ? { dimension_id: s.dimension_id ?? null, dimension_name: s.dimension_name ?? null }
        : { dimension_id: null, dimension_name: null };
}

/**
 * Rank one box's results from the entry's chips as they are now, not from
 * the asynchronous coverage report, which lags a pick by a bridge call.
 * API-fallback rows carry no axis, so it is filled in from the full list.
 */
function rankSubjectResultsForBox(results, type) {
    const fd = EntryState.formData;
    const primary = fd.primarySubjects || [];
    const withDims = (results || []).map(r => (r && r.dimension_id === undefined)
        ? { ...r, ...subjectDimensionFor(r.id) } : r);
    return rankSubjectResults(withDims, {
        excludeIds: [...primary, ...(fd.secondarySubjects || [])].map(s => s.id),
        orderByNeed: type === 'primary' && EntryState.examUsesDimensions,
        primaryDimensionIds: primary.map(s => subjectDimensionFor(s.id).dimension_id),
        allowsMultiple: EntryState.dimensionAllowsMultiple,
        limit: SUBJECT_SEARCH_ROWS,
    });
}

/**
 * Close a field's open list once the field has scrolled under the sticky
 * header (#1133).
 *
 * The subject lists, the error-type list and its palette sit at z-index 120
 * so that they draw over the sticky header and footer (z-index 100) when
 * they open near either one. The cost is that a list still open while the
 * page scrolls travels up with its field and paints over the header. Each
 * list hangs from a zero-height `.fact-dropdown-anchor` directly under its
 * field, so the list's top is the anchor's top: while the anchor is below
 * the header's bottom edge nothing can overlap the header, and once it is
 * above, the field itself is out of sight and the list is closed.
 *
 * The lists also carry `overscroll-behavior: contain` (entry.css), so a
 * wheel turn over a list that has reached its end no longer scrolls the
 * page. This guard covers every other way the page moves: a wheel outside
 * the list, the scrollbar, the keyboard.
 */
function initDropdownScrollGuard() {
    const header = document.querySelector('.entry-header');
    if (!header) return;
    const closeCovered = () => {
        const headerBottom = header.getBoundingClientRect().bottom;
        document.querySelectorAll('.fact-dropdown-anchor').forEach((anchor) => {
            if (anchor.getBoundingClientRect().top >= headerBottom) return;
            anchor.querySelectorAll('.subject-dropdown.visible, .tag-dropdown.visible')
                .forEach((list) => list.classList.remove('visible'));
            anchor.querySelectorAll('.tag-palette:not([hidden])')
                .forEach((palette) => { palette.hidden = true; });
        });
    };
    // Capture, so a scroll of any scrolling ancestor is seen, not only the
    // document's own; a list's own scroll moves no anchor and closes nothing.
    window.addEventListener('scroll', closeCovered, { capture: true, passive: true });
}

function initSubjectSearch() {
    // Initialize primary subject search with keyboard nav
    initSubjectSearchField('primary-subject-search', 'primary-subject-dropdown', 'primary-subjects-chips', 'primary');
    keyboardControllers.primarySubject = attachDropdownKeyboard('primary-subject-search', 'primary-subject-dropdown', {
        itemSelector: '.subject-option'
    });
    
    // Initialize secondary subject search with keyboard nav
    initSubjectSearchField('secondary-subject-search', 'secondary-subject-dropdown', 'secondary-subjects-chips', 'secondary');
    keyboardControllers.secondarySubject = attachDropdownKeyboard('secondary-subject-search', 'secondary-subject-dropdown', {
        itemSelector: '.subject-option'
    });
}

function initSubjectSearchField(inputId, dropdownId, chipsId, type) {
    const input = document.getElementById(inputId);
    const dropdown = document.getElementById(dropdownId);
    const chipsContainer = document.getElementById(chipsId);
    
    if (!input || !dropdown) return;
    
    // Store current query for highlighting
    let currentQuery = '';
    
    const searchSubjects = (query) => {
        currentQuery = query;
        
        if (!query || query.length < 2) {
            dropdown.classList.remove('visible');
            return;
        }
        
        // Use fuzzy search if available, otherwise fall back to API
        if (typeof fuzzySearch !== 'undefined' && fuzzySearch.isReady()) {
            const results = fuzzySearch.searchSubjects(query, SUBJECT_SEARCH_CANDIDATES);
            renderSubjectDropdown(dropdown, rankSubjectResultsForBox(results, type), type, query);
        } else {
            // Fallback to API search (debounced)
            searchSubjectsViaAPI(query, dropdown, type);
        }
    };
    
    // Debounced API fallback
    const searchSubjectsViaAPI = debounce(async (query, dropdown, type) => {
        try {
            const results = await api.searchSubjects(
                EntryState.session.exam_context_id, query, SUBJECT_SEARCH_CANDIDATES);
            renderSubjectDropdown(dropdown, rankSubjectResultsForBox(results, type), type, query);
        } catch (error) {
            console.error('Error searching subjects:', error);
        }
    }, 300);
    
    input.addEventListener('input', (e) => {
        searchSubjects(e.target.value);
    });
    
    input.addEventListener('focus', () => {
        if (input.value.length >= 2) {
            searchSubjects(input.value);
        }
    });

    // The creation row and the empty state's button (#856). One delegated
    // listener reading a data- attribute rather than an onclick carrying the
    // typed query: the query is student text and must never be interpolated
    // into a handler attribute (#578/#579). The keyboard controller's Enter
    // calls .click() on the highlighted row, so arrow-and-Enter arrives here
    // too.
    dropdown.addEventListener('click', (e) => {
        const createRow = e.target.closest('.subject-create-option');
        if (!createRow || !dropdown.contains(createRow)) return;
        e.preventDefault();
        openQuickAddSubject(type, createRow.dataset.query || input.value.trim());
    });

    // Close dropdown on outside click
    document.addEventListener('click', (e) => {
        if (!input.contains(e.target) && !dropdown.contains(e.target)) {
            dropdown.classList.remove('visible');
        }
    });
}

/**
 * Case-insensitive, whitespace-trimmed comparison key for a subject name.
 */
function normalizeSubjectName(name) {
    return String(name || '').trim().toLowerCase().replace(/\s+/g, ' ');
}

/**
 * The looser key the duplicate guard uses for a NEAR-exact match: letters and
 * digits only, so "Pneumo-thorax", "pneumothorax " and "Pneumothorax" agree.
 */
function looseSubjectName(name) {
    return normalizeSubjectName(name).replace(/[^a-z0-9]+/g, '');
}

/**
 * Does any active subject of the exam carry exactly this name (case-
 * insensitive)? Decides whether a result list gets a creation row (#856):
 * the whole list is consulted rather than the ten results drawn, because the
 * full list is the one that cannot be wrong.
 */
function subjectNameExists(name) {
    const wanted = normalizeSubjectName(name);
    if (!wanted) return false;
    return (EntryState.subjects || []).some(s => normalizeSubjectName(s.name) === wanted);
}

/**
 * Levenshtein distance capped at `limit + 1`, enough to ask "within one edit".
 */
function editDistanceWithin(a, b, limit) {
    if (Math.abs(a.length - b.length) > limit) return false;
    let previous = Array.from({ length: b.length + 1 }, (_, i) => i);
    for (let i = 1; i <= a.length; i++) {
        const current = [i];
        let rowMin = i;
        for (let j = 1; j <= b.length; j++) {
            const cost = a[i - 1] === b[j - 1] ? 0 : 1;
            current[j] = Math.min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + cost);
            if (current[j] < rowMin) rowMin = current[j];
        }
        if (rowMin > limit) return false;
        previous = current;
    }
    return previous[b.length] <= limit;
}

/**
 * Existing subjects whose name is an exact or near-exact match for `name`,
 * ONE entry per subject (#856's duplicate guard).
 *
 * Near-exact is deliberately not the fuzzy index: Fuse ranks "Tension
 * pneumothorax" as a perfect match for "pneumothorax" (a substring), and a
 * guard that fired on that would name a different subject as "already
 * existing". It is the loose key (punctuation, case and spacing ignored), or
 * one edit away from it for a name of five characters or more.
 *
 * The subject list carries a multi-parent subject once per parent, so the
 * matches are keyed by id and each keeps every path it was found at: one
 * subject reached through two parents is one subject, not two duplicates.
 */
function findExistingSubjectsNamed(name) {
    const wanted = normalizeSubjectName(name);
    const loose = looseSubjectName(name);
    if (!wanted) return [];
    const byId = new Map();
    for (const subject of EntryState.subjects || []) {
        if (subject == null || subject.id == null) continue;
        const candidateLoose = looseSubjectName(subject.name);
        const exact = normalizeSubjectName(subject.name) === wanted;
        const near = candidateLoose === loose
            || (loose.length >= 5 && editDistanceWithin(candidateLoose, loose, 1));
        if (!exact && !near) continue;
        const path = subject.path || subject.name;
        const match = byId.get(subject.id);
        if (match) {
            if (!match.paths.includes(path)) match.paths.push(path);
        } else {
            byId.set(subject.id, { id: subject.id, name: subject.name, path, paths: [path], exact });
        }
    }
    return Array.from(byId.values());
}

/**
 * "under Respiratory › Disorders of the pleura", or "at the top level" for a
 * root, for each path the subject appears at.
 */
function describeSubjectLocation(match) {
    const places = match.paths.map(path => {
        const segments = String(path).split(' > ').map(s => s.trim()).filter(Boolean);
        return segments.length > 1
            ? 'under ' + segments.slice(0, -1).join(' › ')
            : 'at the top level';
    });
    return places.join(' and ');
}

/**
 * The creation row (#856): "Add 'X' as a new subject…". Rendered as the last
 * row of a non-empty list and as the button of the empty state. Both carry
 * .subject-option, which is the keyboard controller's itemSelector, so the
 * arrow keys reach them and Enter clicks them. The query travels in a data-
 * attribute, escaped, never in a handler.
 */
function renderSubjectCreateOption(type, query, asButton) {
    const tag = asButton ? 'button' : 'div';
    const typeAttr = asButton ? ' type="button"' : '';
    const text = `Add '${WimiEscape.html(query)}' as a new subject` + (asButton ? '' : '…');
    return `<${tag}${typeAttr} class="subject-option subject-create-option"
             role="option"
             id="subject-option-${type}-create"
             aria-selected="false"
             data-type="${type}"
             data-query="${WimiEscape.attr(query)}"
             data-testid="entry-form-subject-create-${type}">
            <span class="subject-create-option-icon" aria-hidden="true">+</span>
            <span class="subject-create-option-text">${text}</span>
        </${tag}>`;
}

/**
 * Render subject dropdown with fuzzy search results
 * Includes match highlighting, best match indicator, and alias match display
 */
function renderSubjectDropdown(dropdown, results, type, query = '') {
    // Check if user has dismissed keyboard hint
    const hintDismissed = localStorage.getItem('wimi_keyboard_hint_dismissed') === 'true';

    // #856. The query is the student's text: escaped in text and attribute
    // positions and never placed in a handler.
    const trimmedQuery = String(query || '').trim();
    const offerCreation = trimmedQuery.length > 0 && !subjectNameExists(trimmedQuery);

    if (!results || results.length === 0) {
        const examName = EntryState.examContext?.exam_name
            || EntryState.session?.exam_name || 'this exam';
        dropdown.innerHTML = `
            <div class="dropdown-empty subject-dropdown-empty-state"
                 data-testid="entry-form-subject-empty-${type}">
                <span class="dropdown-empty-icon" aria-hidden="true">🔍</span>
                <span class="dropdown-empty-text"
                      data-testid="entry-form-subject-empty-text-${type}">No subject in ${WimiEscape.html(examName)} matches '${WimiEscape.html(trimmedQuery)}' by name or alias.</span>
                ${offerCreation ? renderSubjectCreateOption(type, trimmedQuery, true) : ''}
            </div>
        `;
    } else {
        const highlightFn = typeof fuzzySearch !== 'undefined'
            ? (text) => fuzzySearch.highlightMatches(text, query)
            : (text) => WimiEscape.html(text);

        dropdown.innerHTML = `
            <div class="dropdown-results" role="listbox">
                ${results.map((subject, index) => {
                    const isBestMatch = subject.isBestMatch || (index === 0 && subject.score < 0.3);

                    // Check if match came from an alias
                    const matchedAlias = subject.matchedAlias || null;
                    const aliasHtml = matchedAlias
                        ? `<span class="alias-match"><span class="alias-label">matched:</span> ${WimiEscape.html(matchedAlias)}</span>`
                        : '';
                    // #1131: the row names its axis, so a student looking
                    // for the second axis can tell the two apart.
                    const dimensionHtml = subject.dimension_name
                        ? `<span class="subject-option-dimension" data-testid="entry-form-subject-dimension">${WimiEscape.html(subject.dimension_name)}</span>`
                        : '';

                    return `
                        <div class="subject-option ${isBestMatch ? 'best-match' : ''}"
                             role="option"
                             id="subject-option-${type}-${index}"
                             data-id="${subject.id}"
                             data-name="${WimiEscape.html(subject.name)}"
                             data-path="${WimiEscape.html(subject.path)}"
                             data-index="${index}"
                             data-testid="entry-form-subject-option-${type}-${subject.id}"
                             aria-selected="false"
                             onclick="selectSubject(${subject.id}, this.dataset.name, this.dataset.path, '${type}')">
                            ${isBestMatch ? '<span class="best-match-icon" title="Best match">🎯</span>' : ''}
                            <div class="subject-option-content">
                                <div class="subject-option-name">${highlightFn(subject.name)}</div>
                                <div class="subject-option-path"><span class="subject-option-path-text">${WimiEscape.html(subject.path)}</span>${aliasHtml}${dimensionHtml}</div>
                            </div>
                        </div>
                    `;
                }).join('')}
                ${offerCreation ? renderSubjectCreateOption(type, trimmedQuery, false) : ''}
            </div>
            ${!hintDismissed ? `
                <div class="dropdown-hint" id="keyboard-hint-${type}">
                    <span>💡 ↑↓ navigate • Enter select • Esc close</span>
                    <button type="button" class="dropdown-hint-dismiss" onclick="dismissKeyboardHint(event)" title="Dismiss">×</button>
                </div>
            ` : ''}
        `;
    }
    dropdown.classList.add('visible');
}

/**
 * Dismiss the keyboard hint permanently
 */
function dismissKeyboardHint(event) {
    event.stopPropagation();
    localStorage.setItem('wimi_keyboard_hint_dismissed', 'true');
    
    // Remove all keyboard hints from the page
    document.querySelectorAll('.dropdown-hint').forEach(hint => {
        hint.remove();
    });
}

function selectSubject(id, name, path, type) {
    const subjects = type === 'primary' ? EntryState.formData.primarySubjects : EntryState.formData.secondarySubjects;
    const otherSubjects = type === 'primary' ? EntryState.formData.secondarySubjects : EntryState.formData.primarySubjects;
    const otherLabel = type === 'primary' ? 'secondary' : 'primary';
    const chipsId = type === 'primary' ? 'primary-subjects-chips' : 'secondary-subjects-chips';
    const inputId = type === 'primary' ? 'primary-subject-search' : 'secondary-subject-search';
    const dropdownId = type === 'primary' ? 'primary-subject-dropdown' : 'secondary-subject-dropdown';

    // Check if already selected
    if (subjects.some(s => s.id === id)) {
        Toast.info('Already Selected', 'This subject is already added.');
        return;
    }

    // The DB unique index on entry_subject_mappings(question_entry_id,
    // subject_node_id) is mapping_type-agnostic, so the same subject
    // cannot be both primary and secondary on the same entry. Reject
    // here with a clear message instead of letting save fail with an
    // opaque IntegrityError.
    if (otherSubjects.some(s => s.id === id)) {
        Toast.warning(
            'Already a ' + otherLabel + ' subject',
            'Remove "' + name + '" from ' + otherLabel + ' subjects first.'
        );
        return;
    }

    // Add to state
    subjects.push({ id, name, path });
    assistantFieldEdited(type === 'primary' ? 'primary_subject_ids' : 'secondary_subject_ids');

    // Render chip
    renderSubjectChips(chipsId, subjects, type);

    // Clear input, hide dropdown, and refocus search input
    const searchInput = document.getElementById(inputId);
    searchInput.value = '';
    document.getElementById(dropdownId).classList.remove('visible');
    searchInput.focus();

    markDirty();
    validateForm();

    // Update MediaUpload and note subjects with current entry subjects
    syncMediaUploadSubjects();
    syncNoteSubjects();

    // For primary subjects, check for associated images
    if (type === 'primary') {
        checkSubjectImages(id, name);
        scheduleRefreshAttachCandidates();
    }
}

/**
 * Add a subject chip programmatically (used by auto-fill)
 */
function addSubjectChip(type, subject) {
    const subjects = type === 'primary' ? EntryState.formData.primarySubjects : EntryState.formData.secondarySubjects;
    const otherSubjects = type === 'primary' ? EntryState.formData.secondarySubjects : EntryState.formData.primarySubjects;
    const chipsId = type === 'primary' ? 'primary-subjects-chips' : 'secondary-subjects-chips';

    // Check if already selected (same list OR other list — the entry's
    // subject mappings are unique by (entry, subject), see selectSubject).
    if (subjects.some(s => s.id === subject.id) || otherSubjects.some(s => s.id === subject.id)) {
        return;
    }

    // Add to state
    subjects.push({
        id: subject.id,
        name: subject.name,
        path: subject.path || subject.name
    });
    assistantFieldEdited(type === 'primary' ? 'primary_subject_ids' : 'secondary_subject_ids');

    // Render chip
    renderSubjectChips(chipsId, subjects, type);

    // Update MediaUpload and note subjects with current entry subjects
    syncMediaUploadSubjects();
    syncNoteSubjects();

    if (type === 'primary') {
        scheduleRefreshAttachCandidates();
    }
}

/**
 * Check for images associated with a subject and offer auto-population
 */
async function checkSubjectImages(subjectId, subjectName) {
    if (!EntryState.session?.exam_context_id) return;

    // Don't prompt if entry already has images
    if (EntryState.formData.media.length > 0) return;

    // Check if user has dismissed image suggestions this session
    if (EntryState.imageSuggestionsDismissed) return;

    try {
        // Look up the subject's dimension_id for filtering
        const subject = EntryState.subjects?.find(s => s.id === subjectId);
        const dimensionId = subject?.dimension_id || 0;

        const images = await api.getMediaBySubject(subjectId, 5, dimensionId);

        if (images && images.length > 0) {
            showImageAutoPopulationPrompt(images, subjectName);
        }
    } catch (error) {
        console.error('Error checking subject images:', error);
    }
}

/**
 * Show prompt to auto-populate images from subject
 */
function showImageAutoPopulationPrompt(images, subjectName) {
    // Remove any existing prompt
    hideImageAutoPopulationPrompt();

    const prompt = document.createElement('div');
    prompt.id = 'image-autopopulate-prompt';
    prompt.className = 'autofill-prompt';
    prompt.dataset.testid = 'entry-form-image-autopopulate-prompt';
    prompt.innerHTML = `
        <div class="autofill-prompt-content">
            <div class="autofill-prompt-icon">🖼️</div>
            <div class="autofill-prompt-text">
                <strong>Related images found</strong>
                <span>${images.length} image${images.length !== 1 ? 's' : ''} previously used with "${WimiEscape.html(subjectName)}"</span>
            </div>
            <div class="autofill-prompt-actions">
                <button type="button" class="btn btn-sm btn-primary" id="btn-image-autopopulate-accept" data-testid="entry-form-image-autopopulate-accept-button">
                    Add Images
                </button>
                <button type="button" class="btn btn-sm btn-ghost" id="btn-image-autopopulate-dismiss" data-testid="entry-form-image-autopopulate-dismiss-button">
                    Dismiss
                </button>
                <button type="button" class="btn btn-sm btn-ghost" id="btn-image-autopopulate-stop" title="Don't show image suggestions for this session" data-testid="entry-form-image-autopopulate-stop-button">
                    Don't Ask Again
                </button>
            </div>
        </div>
    `;

    // Insert in the media upload section.
    //
    // This used to look up #section-media-content, falling back to
    // .closest('.entry-section-content'). The id never existed anywhere in
    // the markup — the real one is section-notes-content — so the fallback
    // was the branch that actually ran, and it resolved against an
    // accordion wrapper that no longer survives. #entry-media-block is a
    // stable hook on the media form-group itself.
    const mediaSection = document.getElementById('entry-media-block');
    if (mediaSection) {
        mediaSection.insertBefore(prompt, mediaSection.firstChild);
    }

    // Event listeners
    document.getElementById('btn-image-autopopulate-accept')?.addEventListener('click', () => {
        applyImageAutoPopulation(images);
        hideImageAutoPopulationPrompt();
    });

    document.getElementById('btn-image-autopopulate-dismiss')?.addEventListener('click', () => {
        hideImageAutoPopulationPrompt();
    });

    document.getElementById('btn-image-autopopulate-stop')?.addEventListener('click', () => {
        EntryState.imageSuggestionsDismissed = true;
        hideImageAutoPopulationPrompt();
        Toast.info('Image Suggestions Disabled', 'Image suggestions won\'t appear for the rest of this session');
    });
}

/**
 * Hide image auto-population prompt
 */
function hideImageAutoPopulationPrompt() {
    const existing = document.getElementById('image-autopopulate-prompt');
    if (existing) {
        existing.remove();
    }
}

/**
 * Apply auto-populated images
 */
function applyImageAutoPopulation(images) {
    if (!EntryState.mediaUpload) return;

    let addedCount = 0;
    images.forEach(image => {
        if (!EntryState.formData.media.some(m => m.id === image.id)) {
            EntryState.formData.media.push(image);
            addedCount++;
        }
    });

    if (addedCount > 0) {
        // Reload media display
        if (EntryState.mediaUpload.mediaItems) {
            EntryState.mediaUpload.mediaItems = [...EntryState.formData.media];
            EntryState.mediaUpload.renderThumbnails();
        }
        markDirty();
        Toast.success('Images Added', `Added ${addedCount} related image${addedCount !== 1 ? 's' : ''}`);
    }
}

function removeSubject(id, type) {
    // Check if any images have this subject linked
    const linkedImages = getImagesLinkedToSubject(id);
    if (linkedImages.length > 0) {
        // Show confirmation warning
        const imageNames = linkedImages.map(img => img.user_filename || 'Unnamed image').join(', ');
        const confirmRemove = confirm(
            `Warning: ${linkedImages.length} image(s) are linked to this subject:\n${imageNames}\n\n` +
            `Removing this subject will NOT automatically unlink the images, but they may become orphaned ` +
            `if this was their only subject.\n\nContinue removing this subject?`
        );
        if (!confirmRemove) {
            return;
        }
    }

    const subjects = type === 'primary' ? EntryState.formData.primarySubjects : EntryState.formData.secondarySubjects;
    const chipsId = type === 'primary' ? 'primary-subjects-chips' : 'secondary-subjects-chips';

    const index = subjects.findIndex(s => s.id === id);
    if (index > -1) {
        subjects.splice(index, 1);
        assistantFieldEdited(type === 'primary' ? 'primary_subject_ids' : 'secondary_subject_ids');
    }

    // Tag context pill housekeeping (§7.3): when a primary subject
    // chip is removed, drop any per-subject parent-context choice so
    // we don't leak stale state into the next save.
    if (type === 'primary') {
        delete EntryState.formData.primaryParentChoices[id];
        delete EntryState.primaryParentSynced[id];
    }

    renderSubjectChips(chipsId, subjects, type);
    markDirty();
    validateForm();

    // Refocus the subject search input
    const inputId = type === 'primary' ? 'primary-subject-search' : 'secondary-subject-search';
    document.getElementById(inputId)?.focus();

    // Update MediaUpload and note subjects with current entry subjects
    syncMediaUploadSubjects();
    syncNoteSubjects();

    if (type === 'primary') {
        scheduleRefreshAttachCandidates();
    }
}

/**
 * Get images that have a specific subject in their linked_subject_ids
 */
function getImagesLinkedToSubject(subjectId) {
    const media = EntryState.formData.media || [];
    return media.filter(img => {
        const linkedIds = img.linked_subject_ids || [];
        return linkedIds.includes(subjectId);
    });
}

// =========================================================================
// Attach-Existing — header buttons + picker modal
// =========================================================================
// Replaces the old "Reuse from other entries" section-rendered surface
// with two small per-section header buttons (one next to the Notes
// label, one next to the Media label). Each button is disabled when
// no candidates exist for the entry's primary subjects, and enabled
// (with a parenthesised count) when there are. Click → opens a picker
// modal that lets the user multi-select and confirm.
//
// Candidates are polled (debounced 250ms) on the same 5 events that
// the legacy renderer subscribed to: primary subject add (typeahead
// + programmatic), primary subject remove, populate-from-entry, and
// reset-for-new-entry. Plus once after each picker-confirm to refresh
// the now-smaller candidate set.

const ATTACH_FETCH_LIMIT = 50;
const ATTACH_PREVIEW_CHARS = 200;
const ATTACH_KINDS = ['notes', 'media'];

const _attachCandidates = { notes: [], media: [] };
let _attachCandidatesTimer = null;

let _attachExistingKind = null;
const _attachExistingSelected = new Set();
let _attachExistingHandlersWired = false;

function _attachStripHtml(html) {
    // WimiTextPreview parses into an inert DOMParser document (#548). The
    // old version assigned the note to a detached <div>'s innerHTML, and a
    // detached element still belongs to this live document, so an
    // <img onerror> in a stored note ran when the picker listed it.
    return WimiTextPreview.htmlToPreviewText(html);
}

function _attachTruncate(str, max) {
    if (!str) return '';
    if (str.length <= max) return str;
    return str.slice(0, max - 1).trimEnd() + '…';
}

function _attachResolveDimensionId() {
    const subjects = EntryState.formData.primarySubjects || [];
    for (const s of subjects) {
        const full = EntryState.subjects?.find(x => x.id === s.id);
        if (full?.dimension_id) return full.dimension_id;
    }
    return 0;
}

function _attachDisableBoth(reason) {
    for (const kind of ATTACH_KINDS) {
        const btn = document.getElementById(`btn-attach-existing-${kind}`);
        const countSpan = document.getElementById(`btn-attach-existing-${kind}-count`);
        if (!btn) continue;
        btn.disabled = true;
        btn.title = reason;
        if (countSpan) { countSpan.hidden = true; countSpan.textContent = ''; }
        _attachCandidates[kind] = [];
    }
}

function updateAttachButtonState(kind) {
    const btn = document.getElementById(`btn-attach-existing-${kind}`);
    const countSpan = document.getElementById(`btn-attach-existing-${kind}-count`);
    if (!btn) return;
    const n = (_attachCandidates[kind] || []).length;
    const noun = kind === 'notes' ? 'note' : 'image';
    if (n === 0) {
        btn.disabled = true;
        btn.title = `No matching ${noun}s found for this entry's subjects yet`;
        if (countSpan) { countSpan.hidden = true; countSpan.textContent = ''; }
    } else {
        btn.disabled = false;
        btn.title = `${n} matching ${noun}${n === 1 ? '' : 's'} available to attach`;
        if (countSpan) { countSpan.hidden = false; countSpan.textContent = `(${n})`; }
    }
}

async function refreshAttachCandidates() {
    const subjects = EntryState.formData.primarySubjects || [];
    const primarySubjectIds = subjects.map(s => s.id).filter(Boolean);

    if (primarySubjectIds.length === 0) {
        _attachDisableBoth('No primary subjects yet — tag one to see matches');
        return;
    }
    if (!window.api) {
        _attachDisableBoth('API not ready');
        return;
    }

    try {
        await api.ready();
        const dimensionId = _attachResolveDimensionId();
        const excludeEntryId = EntryState.currentEntry?.id || 0;

        const [notes, media] = await Promise.all([
            api.getNotesBySubjects(primarySubjectIds, excludeEntryId, ATTACH_FETCH_LIMIT),
            api.getMediaBySubjects(primarySubjectIds, excludeEntryId, ATTACH_FETCH_LIMIT, dimensionId)
        ]);

        const noteList = Array.isArray(notes) ? notes : [];
        const mediaList = Array.isArray(media) ? media : [];

        // Filter out items already attached to this entry. Use noteEditors
        // for in-flight id tracking (collectFormData hasn't necessarily run).
        const attachedNoteIds = new Set((EntryState.formData.notesList || [])
            .map(n => n.id).filter(Boolean));
        for (const ne of EntryState.noteEditors || []) {
            if (ne.id) attachedNoteIds.add(ne.id);
        }
        const attachedMediaIds = new Set((EntryState.formData.media || [])
            .map(m => m.id).filter(Boolean));

        _attachCandidates.notes = noteList.filter(n => !attachedNoteIds.has(n.id));
        _attachCandidates.media = mediaList.filter(m => !attachedMediaIds.has(m.id));

        updateAttachButtonState('notes');
        updateAttachButtonState('media');
    } catch (err) {
        console.error('[attach-existing] candidate refresh failed:', err);
        _attachDisableBoth("Couldn't load candidates");
    }
}

function scheduleRefreshAttachCandidates() {
    clearTimeout(_attachCandidatesTimer);
    _attachCandidatesTimer = setTimeout(() => {
        refreshAttachCandidates().catch(err => {
            console.error('[attach-existing] refresh failed:', err);
        });
    }, 250);
}

async function refreshAfterAttach(kind, entryId) {
    if (!entryId) return;
    if (kind === 'notes') {
        try {
            const fresh = await api.getEntryNotes(entryId);
            const freshNotes = Array.isArray(fresh) ? fresh : [];

            const existingById = new Map(
                EntryState.noteEditors.filter(ne => ne.id).map(ne => [ne.id, ne])
            );
            for (const note of freshNotes) {
                if (existingById.has(note.id)) {
                    existingById.get(note.id).attachmentCount =
                        typeof note.attachment_count === 'number' ? note.attachment_count : 1;
                } else {
                    addNoteCard(note);
                }
            }
            EntryState.formData.notesList = freshNotes;
        } catch (err) {
            console.error('[attach-existing] failed to refresh notes:', err);
        }
    } else if (kind === 'media') {
        try {
            if (EntryState.mediaUpload?.loadMedia) {
                await EntryState.mediaUpload.loadMedia(entryId);
                EntryState.formData.media = [...(EntryState.mediaUpload.mediaItems || [])];
            } else {
                const fresh = await api.getQuestionMedia(entryId);
                EntryState.formData.media = Array.isArray(fresh) ? fresh : [];
            }
        } catch (err) {
            console.error('[attach-existing] failed to refresh media:', err);
        }
    }
    syncMediaUploadSubjects();
    syncNoteSubjects();
}

function _attachBuildNoteRow(note) {
    const id = note.id;
    const row = document.createElement('label');
    row.className = 'attach-existing-row';
    row.dataset.kind = 'notes';
    row.dataset.itemId = String(id);
    row.dataset.testid = `attach-existing-item-notes-${id}`;
    row.setAttribute('role', 'listitem');

    const cb = document.createElement('input');
    cb.type = 'checkbox';
    cb.className = 'attach-existing-checkbox';
    cb.value = String(id);
    cb.dataset.testid = `attach-existing-checkbox-notes-${id}`;
    cb.addEventListener('change', () => {
        if (cb.checked) _attachExistingSelected.add(id);
        else _attachExistingSelected.delete(id);
        updateAttachExistingConfirmButton();
    });
    row.appendChild(cb);

    const body = document.createElement('div');
    body.className = 'attach-existing-body';

    const preview = document.createElement('div');
    preview.className = 'attach-existing-preview';
    const text = note.content_html ? _attachStripHtml(note.content_html) : '';
    preview.textContent = _attachTruncate(text, ATTACH_PREVIEW_CHARS) || '(empty note)';
    body.appendChild(preview);

    const meta = document.createElement('div');
    meta.className = 'attach-existing-meta';
    // Three labels (#848 Wave 2a). A note on no entry (m036) arrives with no
    // `question_entry_id` key at all -- absent, not null. `attachment_count`
    // is attached by get_notes_by_subjects since Wave 2a, so a count of 0 is
    // the honest "not on any entry" and a count of 2 or more names the number
    // whatever the origin; only a note on exactly its own entry names it.
    const onEntry = ('question_entry_id' in note) || ('entry_id' in note);
    const entryId = note.question_entry_id || note.entry_id;
    const count = typeof note.attachment_count === 'number' ? note.attachment_count : null;
    let label;
    if (count === 0 || (!onEntry && count === null)) {
        label = 'not on any entry';
    } else if (count !== null && count >= 2) {
        label = `on ${count} entries`;
    } else if (onEntry) {
        label = entryId ? `from entry #${entryId}` : 'from another entry';
    } else {
        label = 'on 1 entry';
    }
    meta.textContent = label;
    body.appendChild(meta);

    row.appendChild(body);
    return row;
}

function _attachBuildMediaRow(media) {
    const id = media.id;
    const row = document.createElement('label');
    row.className = 'attach-existing-row attach-existing-row-media';
    row.dataset.kind = 'media';
    row.dataset.itemId = String(id);
    row.dataset.testid = `attach-existing-item-media-${id}`;
    row.setAttribute('role', 'listitem');

    const cb = document.createElement('input');
    cb.type = 'checkbox';
    cb.className = 'attach-existing-checkbox';
    cb.value = String(id);
    cb.dataset.testid = `attach-existing-checkbox-media-${id}`;
    cb.addEventListener('change', () => {
        if (cb.checked) _attachExistingSelected.add(id);
        else _attachExistingSelected.delete(id);
        updateAttachExistingConfirmButton();
    });
    row.appendChild(cb);

    const thumbUrl = media.thumbnail_url || media.full_url || '';
    if (thumbUrl) {
        const img = document.createElement('img');
        img.className = 'attach-existing-thumb';
        img.src = thumbUrl;
        // #1031: the caption is the alt text, else the file name.
        img.alt = WimiMediaCaption.altText(media, 'image');
        img.loading = 'lazy';
        row.appendChild(img);
    } else {
        const placeholder = document.createElement('div');
        placeholder.className = 'attach-existing-thumb-placeholder';
        // #1031: an image whose file is missing is still described by its
        // caption (or name).
        placeholder.setAttribute('role', 'img');
        placeholder.setAttribute('aria-label', WimiMediaCaption.altText(media, 'image'));
        placeholder.textContent = '🖼';
        row.appendChild(placeholder);
    }

    const body = document.createElement('div');
    body.className = 'attach-existing-body';

    const label = document.createElement('div');
    label.className = 'attach-existing-preview';
    const name = media.user_filename || media.original_filename || `media #${id}`;
    label.textContent = name;
    label.title = name;
    body.appendChild(label);

    // #1031: the image's caption, as text, under its name.
    const captionLine = WimiMediaCaption.captionElement(media, {
        tag: 'div',
        className: 'attach-existing-caption',
        testid: `attach-existing-item-media-${id}-caption`,
    });
    if (captionLine) body.appendChild(captionLine);

    const meta = document.createElement('div');
    meta.className = 'attach-existing-meta';
    const entryId = media.question_entry_id || media.entry_id;
    meta.textContent = entryId ? `from entry #${entryId}` : 'from another entry';
    body.appendChild(meta);

    row.appendChild(body);
    return row;
}

function renderAttachExistingList(kind, items) {
    const listEl = document.getElementById('attach-existing-list');
    const emptyEl = document.getElementById('attach-existing-empty');
    if (!listEl || !emptyEl) return;
    listEl.innerHTML = '';
    if (!items || items.length === 0) {
        emptyEl.hidden = false;
        return;
    }
    emptyEl.hidden = true;
    for (const item of items) {
        const row = kind === 'notes'
            ? _attachBuildNoteRow(item)
            : _attachBuildMediaRow(item);
        listEl.appendChild(row);
    }
}

function updateAttachExistingConfirmButton() {
    const btn = document.getElementById('btn-attach-existing-confirm');
    if (!btn) return;
    const n = _attachExistingSelected.size;
    btn.disabled = n === 0;
    btn.textContent = n > 0 ? `Attach selected (${n})` : 'Attach selected';
}

function openAttachExistingPicker(kind) {
    if (!ATTACH_KINDS.includes(kind)) return;
    _attachExistingKind = kind;
    _attachExistingSelected.clear();

    const items = _attachCandidates[kind] || [];
    const titleEl = document.getElementById('attach-existing-modal-title');
    const subEl = document.getElementById('attach-existing-modal-sub');
    if (titleEl) {
        titleEl.textContent = kind === 'notes' ? 'Attach existing notes' : 'Attach existing images';
    }
    if (subEl) {
        const noun = kind === 'notes' ? 'note' : 'image';
        subEl.textContent = items.length === 0
            ? `No matching ${noun}s available — items already attached to this entry are excluded.`
            : `${items.length} ${noun}${items.length === 1 ? '' : 's'} matching this entry's subjects.`;
    }

    renderAttachExistingList(kind, items);
    updateAttachExistingConfirmButton();
    _wireAttachExistingHandlers();
    Modal.open('attach-existing-modal');

    // Focus management: first checkbox if any, otherwise the cancel button.
    requestAnimationFrame(() => {
        const firstBox = document.querySelector('#attach-existing-list .attach-existing-checkbox');
        if (firstBox) {
            firstBox.focus();
        } else {
            document.getElementById('btn-attach-existing-cancel')?.focus();
        }
    });
}

function cancelAttachExistingPicker() {
    Modal.close('attach-existing-modal');
    _attachExistingKind = null;
    _attachExistingSelected.clear();
    const listEl = document.getElementById('attach-existing-list');
    if (listEl) listEl.innerHTML = '';
    updateAttachExistingConfirmButton();
}

async function confirmAttachExistingSelected() {
    const kind = _attachExistingKind;
    if (!kind) return;
    const ids = [..._attachExistingSelected];
    if (!ids.length) return;

    // Autosave-then-attach: materialise an entry id if needed.
    if (!EntryState.currentEntry?.id) {
        try {
            await saveEntryAsDraft(true);
        } catch (err) {
            console.error('[attach-existing] autosave before attach failed:', err);
            Toast.error('Save Failed', 'Could not save the draft before attaching.');
            return;
        }
        if (!EntryState.currentEntry?.id) {
            Toast.error('Save Failed', 'Entry id was not assigned after save.');
            return;
        }
    }
    const entryId = EntryState.currentEntry.id;

    const failures = [];
    for (const id of ids) {
        try {
            if (kind === 'notes') {
                await api.attachExistingNoteToEntry(id, entryId);
            } else {
                await api.attachExistingMediaToEntry(id, entryId);
            }
        } catch (err) {
            console.error('[attach-existing] attach failed for id', id, err);
            failures.push({ id, error: err.message || String(err) });
        }
    }

    Modal.close('attach-existing-modal');
    _attachExistingKind = null;
    _attachExistingSelected.clear();

    const successCount = ids.length - failures.length;
    if (successCount > 0) {
        const noun = kind === 'notes' ? 'note' : 'image';
        Toast.success(
            'Attached',
            `${successCount} ${noun}${successCount === 1 ? '' : 's'} attached to this entry.`
        );
    }
    if (failures.length) {
        Toast.error(
            'Attach Failed',
            `${failures.length} item${failures.length === 1 ? '' : 's'} could not be attached.`
        );
    }

    await refreshAfterAttach(kind, entryId);
    // Re-poll to refresh both header button states (now fewer candidates).
    scheduleRefreshAttachCandidates();
}

function _wireAttachExistingHandlers() {
    if (_attachExistingHandlersWired) return;
    const confirmBtn = document.getElementById('btn-attach-existing-confirm');
    const cancelBtn = document.getElementById('btn-attach-existing-cancel');
    const backdrop = document.getElementById('attach-existing-modal');
    if (!confirmBtn || !cancelBtn || !backdrop) return;

    confirmBtn.addEventListener('click', () => {
        confirmAttachExistingSelected().catch(err => {
            console.error('[attach-existing] confirm failed:', err);
        });
    });
    cancelBtn.addEventListener('click', cancelAttachExistingPicker);

    // Backdrop click → cancel (but not clicks inside the modal itself).
    backdrop.addEventListener('click', (ev) => {
        if (ev.target === backdrop) cancelAttachExistingPicker();
    });

    // Escape → cancel when modal is open.
    document.addEventListener('keydown', (ev) => {
        if (ev.key !== 'Escape') return;
        if (!backdrop.classList.contains('active')) return;
        cancelAttachExistingPicker();
    });

    _attachExistingHandlersWired = true;
}

/**
 * Sync current entry subjects to MediaUpload component
 * Called when subjects are added or removed
 */
function syncMediaUploadSubjects() {
    if (!EntryState.mediaUpload) return;

    // Combine primary and secondary subjects
    const allSubjects = [
        ...EntryState.formData.primarySubjects,
        ...EntryState.formData.secondarySubjects
    ];

    EntryState.mediaUpload.setEntrySubjects(allSubjects);
}

function renderSubjectChips(containerId, subjects, type) {
    const container = document.getElementById(containerId);
    if (!container) return;

    container.innerHTML = subjects.map(subject => {
        const chipMarkup = `
            <div class="chip ${type}" data-testid="entry-form-subject-${type}-chip-${subject.id}">
                <span>${WimiEscape.html(subject.name)}</span>
                <button type="button" class="chip-remove" onclick="removeSubject(${subject.id}, '${type}')" title="Remove" aria-label="Remove subject ${WimiEscape.attr(subject.name)}">×</button>
            </div>
        `;
        // Tag context pill: only on primary subjects with ≥2 parents.
        // The pill markup is rendered as a placeholder slot; the actual
        // pill is mounted by renderTagContextPill once the parent-edges
        // fetch resolves. POLYHIERARCHY_MIGRATION §7.3.
        if (type !== 'primary') {
            return `<div class="chip-with-context">${chipMarkup}</div>`;
        }
        return `
            <div class="chip-with-context" data-subject-id="${subject.id}">
                ${chipMarkup}
                <div class="tag-context-pill-slot" data-subject-id="${subject.id}"></div>
            </div>
        `;
    }).join('');

    // For primary subjects, hydrate the tag-context pill from cache
    // (or fire off the fetch and re-render). Secondary subjects skip
    // this entirely — per §7.3 the pill is a primary-tag concept.
    if (type === 'primary') {
        subjects.forEach(subject => {
            mountTagContextPill(subject.id);
        });
        // The notice follows the primary chips (#442).
        refreshDimensionNotice();
    }
}

// =========================================================================
// Tag Context Pill — POLYHIERARCHY_MIGRATION §7.3
// Renders below each primary subject chip when the leaf has ≥2 parent
// edges. Lets the user disambiguate which parent context the entry
// rolls up through. Persisted via api.setPrimaryParentForEntry on save.
// =========================================================================

/**
 * Fetch and cache the parent edges for a subject. Returns the cached
 * array immediately if available; otherwise fires off the request and
 * triggers a re-mount when it resolves. Returns null on the first call
 * for a given subject (caller should expect a delayed render).
 */
async function ensureSubjectParentEdges(subjectId) {
    if (EntryState.subjectParentEdges[subjectId]) {
        return EntryState.subjectParentEdges[subjectId];
    }
    try {
        const edges = await api.getEdgesForChild(subjectId);
        EntryState.subjectParentEdges[subjectId] = Array.isArray(edges) ? edges : [];
        return EntryState.subjectParentEdges[subjectId];
    } catch (err) {
        console.warn('[tag-context-pill] getEdgesForChild failed for', subjectId, err);
        EntryState.subjectParentEdges[subjectId] = [];
        return EntryState.subjectParentEdges[subjectId];
    }
}

/**
 * Render the pill markup into the placeholder slot for a subject.
 * Triggers an async parent-edges fetch if not yet cached.
 */
function mountTagContextPill(subjectId) {
    const slot = document.querySelector(
        `.tag-context-pill-slot[data-subject-id="${subjectId}"]`
    );
    if (!slot) return;

    const cached = EntryState.subjectParentEdges[subjectId];
    if (cached === undefined) {
        // Fire the fetch; re-mount when it resolves.
        ensureSubjectParentEdges(subjectId).then(() => mountTagContextPill(subjectId));
        return;
    }

    // Single-parent (or orphan) subject — pill is not applicable.
    if (!cached || cached.length < 2) {
        slot.innerHTML = '';
        return;
    }

    // Determine the active parent — user's explicit choice if set,
    // otherwise the canonical primary edge (first row, per
    // getEdgesForChild ordering "is_primary DESC, parent_id ASC").
    const explicitChoice = EntryState.formData.primaryParentChoices[subjectId];
    const activeParentId = explicitChoice ?? cached[0].parent_id;
    const activeEdge = cached.find(e => e.parent_id === activeParentId) || cached[0];
    const isExplicit = explicitChoice !== undefined && explicitChoice !== null;

    // Named by its own two spans, so its name is what it shows ("Tag context:
    // Cardiology") rather than its `title`, which the tour would otherwise
    // read first (#430). The caret is decoration.
    slot.innerHTML = `
        <button type="button"
                class="tag-context-pill"
                data-subject-id="${subjectId}"
                data-explicit="${isExplicit}"
                data-testid="entry-form-tag-context-pill-${subjectId}" data-tour-anchor="entry-form-tag-context"
                title="Click to change tag context"
                aria-labelledby="tag-context-label-${subjectId} tag-context-value-${subjectId}"
                onclick="openTagContextMenu(${subjectId}, event)">
            <span class="tag-context-pill-label" id="tag-context-label-${subjectId}">Tag context:</span>
            <span class="tag-context-pill-value" id="tag-context-value-${subjectId}">${WimiEscape.html(activeEdge.parent_name)}</span>
            <span class="tag-context-pill-caret" aria-hidden="true">▾</span>
        </button>
    `;
    startEntryTour();
}

/**
 * Toggle the parent-picker menu for a subject's pill. Closes any other
 * open menu first so only one is visible at a time.
 */
function openTagContextMenu(subjectId, event) {
    if (event) {
        event.stopPropagation();
    }
    // Toggle: if this subject's menu is already open, close and bail.
    const existingMenu = document.querySelector(
        `.tag-context-menu[data-subject-id="${subjectId}"]`
    );
    closeAllTagContextMenus();
    if (existingMenu) return;

    const slot = document.querySelector(
        `.tag-context-pill-slot[data-subject-id="${subjectId}"]`
    );
    if (!slot) return;

    const edges = EntryState.subjectParentEdges[subjectId] || [];
    if (edges.length < 2) return;

    const explicitChoice = EntryState.formData.primaryParentChoices[subjectId];
    const activeParentId = explicitChoice ?? edges[0].parent_id;

    const items = edges.map(edge => {
        const checked = edge.parent_id === activeParentId;
        const primaryBadge = edge.is_primary
            ? '<span class="tag-context-menu-item-check" aria-hidden="true">✓</span>'
            : '<span class="tag-context-menu-item-check" aria-hidden="true">✓</span>';
        return `
            <button type="button"
                    class="tag-context-menu-item"
                    role="menuitemradio"
                    aria-checked="${checked}"
                    data-testid="entry-form-tag-context-option-${subjectId}-${edge.parent_id}"
                    onclick="selectTagContext(${subjectId}, ${edge.parent_id}, event)">
                <span>${WimiEscape.html(edge.parent_name)}${edge.is_primary ? ' <span style="opacity:0.6;font-weight:400;">(default)</span>' : ''}</span>
                ${primaryBadge}
            </button>
        `;
    }).join('');

    const menu = document.createElement('div');
    menu.className = 'tag-context-menu';
    menu.setAttribute('role', 'menu');
    menu.dataset.subjectId = String(subjectId);
    menu.dataset.testid = `entry-form-tag-context-menu-${subjectId}`;
    menu.innerHTML = items;
    slot.appendChild(menu);

    const pill = slot.querySelector('.tag-context-pill');
    if (pill) pill.classList.add('open');

    // Outside click closes the menu. One-shot listener.
    setTimeout(() => {
        document.addEventListener('click', closeAllTagContextMenus, { once: true });
    }, 0);
}

function closeAllTagContextMenus() {
    document.querySelectorAll('.tag-context-menu').forEach(m => m.remove());
    document.querySelectorAll('.tag-context-pill.open').forEach(p => {
        p.classList.remove('open');
    });
}

/**
 * Apply a parent-context choice for a subject.
 *
 * Policy: every multi-parent subject on an entry gets a non-NULL
 * primary_parent_id. The pill's default is the canonical primary
 * (first edge from get_edges_for_child); picking it explicitly is
 * still a real write, not a "no choice" sentinel. This makes
 * disambiguation the norm and lets the deep-dive selector behave as
 * a genuine filter rather than a no-op.
 */
function selectTagContext(subjectId, parentId, event) {
    if (event) event.stopPropagation();
    EntryState.formData.primaryParentChoices[subjectId] = parentId;
    delete EntryState.primaryParentSynced[subjectId];

    closeAllTagContextMenus();
    mountTagContextPill(subjectId);
    markDirty();
}

/**
 * Push the per-subject parent-context choices to the DB. Called by the
 * existing save path once an entry_id is known. Idempotent — only fires
 * writes when the cached "last synced" value differs from the current
 * choice, so re-saves with no pill changes do not hammer the bridge.
 *
 * Multi-parent subjects always get a non-NULL write (canonical primary
 * if the user didn't touch the pill). Single-parent subjects are
 * skipped — NULL is unambiguous there.
 */
async function syncTagContextChoices(entryId) {
    if (!entryId) return;
    const subjects = EntryState.formData.primarySubjects;
    for (const subject of subjects) {
        // Single-parent subjects don't render a pill and don't need
        // disambiguation; leave their primary_parent_id at NULL.
        const edges = await ensureSubjectParentEdges(subject.id);
        if (!edges || edges.length < 2) continue;

        const explicit = EntryState.formData.primaryParentChoices[subject.id];
        const desired = explicit !== undefined
            ? explicit
            : edges[0].parent_id;  // canonical primary default
        // Skip the round-trip when this entry already carries the
        // value we would write. This is ONLY safe because
        // update_question_entry preserves primary_parent_id across its
        // delete-and-reinsert of the mapping rows -- see
        // entries.py::update_question_entry. It used to drop the column,
        // which turned this memo into silent data loss: the row was
        // reset to NULL server-side while the memo still said "already
        // synced", so nothing rewrote it from the second save onward.
        // If that preservation is ever removed, remove this skip too.
        const lastSynced = EntryState.primaryParentSynced[subject.id];
        if (lastSynced === desired) continue;
        try {
            await api.setPrimaryParentForEntry(entryId, subject.id, desired);
            EntryState.primaryParentSynced[subject.id] = desired;
        } catch (err) {
            console.error(
                '[tag-context-pill] setPrimaryParentForEntry failed',
                { entryId, subjectId: subject.id, desired },
                err,
            );
        }
    }
}

// =========================================================================
// Quick Add Subject (Inline Hierarchy Management)
// =========================================================================

/**
 * Initialize quick add subject controls
 */
function initQuickAddSubject() {
    const modal = document.getElementById('quick-add-subject-modal');
    const closeBtn = document.getElementById('quick-add-close');
    const cancelBtn = document.getElementById('quick-add-cancel');
    const saveBtn = document.getElementById('quick-add-save');
    const nameInput = document.getElementById('quick-add-name');
    const guard = document.getElementById('quick-add-guard');

    if (!modal) return;

    // Initialize parent search field
    initQuickAddParentSearch();

    // There is no "+ Add New Subject" button any more (#856, owner
    // 2026-11-04: "each drop down will have its own"). The dialog opens from
    // the creation row at the bottom of either subject dropdown and from the
    // empty state's button, through openQuickAddSubject(type, query).

    closeBtn?.addEventListener('click', closeQuickAddModal);
    cancelBtn?.addEventListener('click', closeQuickAddModal);

    saveBtn?.addEventListener('click', () => handleQuickAddSave());

    // Enter key in name input triggers save
    nameInput?.addEventListener('keydown', (e) => {
        if (e.key === 'Enter') {
            e.preventDefault();
            handleQuickAddSave();
        }
    });

    // A changed name invalidates a guard shown for the old one, and the
    // "Create anyway" answer given to it.
    nameInput?.addEventListener('input', resetQuickAddDuplicateGuard);

    // The guard's two answers (#856, owner: both offered). Delegated, reading
    // the subject id off a data- attribute, so no student text sits in a
    // handler attribute.
    guard?.addEventListener('click', (e) => {
        const selectBtn = e.target.closest('.quick-add-guard-select');
        if (selectBtn) {
            e.preventDefault();
            const match = (EntryState.quickAddGuardMatches || [])
                .find(m => String(m.id) === selectBtn.dataset.subjectId);
            if (match) {
                const target = EntryState.quickAddTarget;
                closeQuickAddModal();
                selectSubject(match.id, match.name, match.path || match.name, target);
            }
            return;
        }
        if (e.target.closest('#quick-add-guard-create')) {
            e.preventDefault();
            handleQuickAddSave({ skipGuard: true });
        }
    });

    // Show/hide alias type selector when aliases are entered
    const aliasInput = document.getElementById('quick-add-aliases');
    const aliasTypeGroup = document.getElementById('quick-add-alias-type-group');
    if (aliasInput && aliasTypeGroup) {
        aliasInput.addEventListener('input', () => {
            aliasTypeGroup.style.display = aliasInput.value.trim() ? 'block' : 'none';
        });
    }
}

/**
 * Initialize the parent subject search field with fuzzy search
 */
function initQuickAddParentSearch() {
    const input = document.getElementById('quick-add-parent-search');
    const dropdown = document.getElementById('quick-add-parent-dropdown');
    const hiddenInput = document.getElementById('quick-add-parent');

    if (!input || !dropdown) return;

    const searchParents = (rawQuery) => {
        const query = String(rawQuery || '').trim();
        if (!EntryState.subjects || EntryState.subjects.length === 0) {
            // Whatever was typed, the true sentence is that the exam has no
            // subjects yet; "no subject matches 'X'" would describe a search
            // that had nothing to search.
            renderParentDropdown(dropdown, [], '');
            return;
        }

        let results;
        if (query.length < 2) {
            // No query, or one character: the whole list sorted by path. The
            // fuzzy index returns nothing for a query under two characters
            // (fuzzy_search.js searchSubjects), so handing it one came back
            // empty and, on an exam with axes where no Root row fills the
            // box, was reported as "no subject matches 'R'" while Respiratory
            // existed. The empty-state sentence may only follow a search that
            // actually ran (#856 review).
            results = [...EntryState.subjects].sort((a, b) => {
                const pathA = a.path || a.name;
                const pathB = b.path || b.name;
                return pathA.localeCompare(pathB);
            });
        } else if (typeof fuzzySearch !== 'undefined' && fuzzySearch.isReady()) {
            // Use fuzzy search
            results = fuzzySearch.searchSubjects(query, 15);
        } else {
            // Simple filter fallback
            const lowerQuery = query.toLowerCase();
            results = EntryState.subjects.filter(s =>
                s.name.toLowerCase().includes(lowerQuery) ||
                (s.path && s.path.toLowerCase().includes(lowerQuery))
            );
        }

        renderParentDropdown(dropdown, results, query);
    };

    input.addEventListener('input', (e) => {
        searchParents(e.target.value);
    });

    input.addEventListener('focus', () => {
        searchParents(input.value);
    });

    // A click on the field reopens the list when it is closed. The field
    // can be focused with its list shut: a refused parentless save (#856)
    // focuses it from inside the Save button's click, and the outside-click
    // listener below then runs on that same click and closes the list it
    // just opened. A second click on an already-focused input dispatches no
    // focus event, so without this the list would come back only on typing.
    input.addEventListener('click', () => {
        if (!dropdown.classList.contains('visible')) {
            searchParents(input.value);
        }
    });

    // Close dropdown on outside click
    document.addEventListener('click', (e) => {
        if (!input.contains(e.target) && !dropdown.contains(e.target)) {
            dropdown.classList.remove('visible');
        }
    });

    // Attach keyboard navigation
    keyboardControllers.quickAddParent = attachDropdownKeyboard('quick-add-parent-search', 'quick-add-parent-dropdown', {
        itemSelector: '.subject-option'
    });
}

/**
 * Render parent subject dropdown
 */
function renderParentDropdown(dropdown, results, query = '') {
    const highlightFn = typeof fuzzySearch !== 'undefined'
        ? (text) => fuzzySearch.highlightMatches(text, query)
        : (text) => WimiEscape.html(text);

    // "Root (Top Level)" is pinned at the top on a PLAIN exam only (#856,
    // owner 2026-11-04). On an exam with axes a new subject must have a
    // parent, because createSubjectNode derives the axis from the parent and
    // from nothing else: a root created here would be in no axis.
    let optionsHtml = EntryState.examUsesDimensions ? '' : `
        <div class="subject-option root-option"
             role="option"
             data-id=""
             data-name="Root (Top Level)"
             data-path=""
             onclick="selectQuickAddParent('', 'Root (Top Level)')">
            <span class="root-icon">📍</span>
            <div class="subject-option-content">
                <div class="subject-option-name">Root (Top Level)</div>
                <div class="subject-option-path">No parent - top-level subject</div>
            </div>
        </div>
    `;

    if (results && results.length > 0) {
        optionsHtml += results.map((subject, index) => `
            <div class="subject-option"
                 role="option"
                 data-id="${subject.id}"
                 data-name="${WimiEscape.html(subject.name)}"
                 data-path="${WimiEscape.html(subject.path || '')}"
                 onclick="selectQuickAddParent(${subject.id}, this.dataset.name)">
                <div class="subject-option-content">
                    <div class="subject-option-name">${highlightFn(subject.name)}</div>
                    <div class="subject-option-path">${WimiEscape.html(subject.path || '')}</div>
                </div>
            </div>
        `).join('');
    }

    if (!optionsHtml) {
        // Only reachable on an exam with axes, where Root is not offered:
        // on a plain exam the Root row always fills the box. An empty
        // role="listbox" is a bordered strip a few pixels tall with nothing
        // in it and nothing announced, so the box says what it found,
        // the way the subject boxes' empty state does.
        const trimmedQuery = String(query || '').trim();
        const examName = EntryState.examContext?.exam_name
            || EntryState.session?.exam_name || 'this exam';
        const text = trimmedQuery
            ? `No subject in ${WimiEscape.html(examName)} matches '${WimiEscape.html(trimmedQuery)}' by name or alias.`
            : `${WimiEscape.html(examName)} has no subjects yet. The first subjects of an axis are made in the tree editor.`;
        dropdown.innerHTML = `
            <div class="dropdown-empty" role="status"
                 data-testid="entry-form-quick-add-parent-empty">
                <span class="dropdown-empty-icon" aria-hidden="true">🔍</span>
                <span class="dropdown-empty-text"
                      data-testid="entry-form-quick-add-parent-empty-text">${text}</span>
            </div>
        `;
        dropdown.classList.add('visible');
        return;
    }

    dropdown.innerHTML = `<div class="dropdown-results" role="listbox">${optionsHtml}</div>`;
    dropdown.classList.add('visible');
}

/**
 * Select a parent from the dropdown
 */
function selectQuickAddParent(id, name) {
    const input = document.getElementById('quick-add-parent-search');
    const hiddenInput = document.getElementById('quick-add-parent');
    const dropdown = document.getElementById('quick-add-parent-dropdown');

    if (input) input.value = name;
    if (hiddenInput) hiddenInput.value = id;
    if (dropdown) dropdown.classList.remove('visible');
    hideQuickAddParentError();
}

/**
 * Reset parent search to default state
 */
function resetQuickAddParentSearch() {
    const input = document.getElementById('quick-add-parent-search');
    const hiddenInput = document.getElementById('quick-add-parent');
    const dropdown = document.getElementById('quick-add-parent-dropdown');

    if (input) input.value = '';
    if (hiddenInput) hiddenInput.value = '';
    if (dropdown) dropdown.classList.remove('visible');
}

/**
 * Open Quick Add for one subject row, with the name prefilled (#856).
 *
 * `type` is the row the student was typing in; the created or chosen subject
 * is selected into that row and no other. `prefillName` is the raw query:
 * what was typed, editable and focused, so a truncated or misspelt query
 * costs one correction and prefilling nothing would cost retyping every time.
 */
function openQuickAddSubject(type, prefillName = '') {
    const modal = document.getElementById('quick-add-subject-modal');
    if (!modal) return;
    EntryState.quickAddTarget = type === 'secondary' ? 'secondary' : 'primary';
    modal.dataset.target = EntryState.quickAddTarget;

    resetQuickAddParentSearch();
    resetQuickAddDuplicateGuard();
    hideQuickAddParentError();
    applyQuickAddParentRule();

    const nameInput = document.getElementById('quick-add-name');
    if (nameInput) nameInput.value = prefillName || '';

    const rowDropdown = document.getElementById(`${EntryState.quickAddTarget}-subject-dropdown`);
    if (rowDropdown) rowDropdown.classList.remove('visible');

    Modal.open('quick-add-subject-modal');
    if (nameInput) {
        nameInput.focus();
        const end = nameInput.value.length;
        try { nameInput.setSelectionRange(end, end); } catch (err) { /* not a text input */ }
    }
}

/**
 * Say in the dialog which rule the parent field is under (#856). On an exam
 * with axes the parent is required and the field says so; on a plain exam it
 * may be left empty for Root. Read off EntryState.examUsesDimensions, which
 * is loaded once at page start.
 */
function applyQuickAddParentRule() {
    const required = !!EntryState.examUsesDimensions;
    const modal = document.getElementById('quick-add-subject-modal');
    const marker = document.getElementById('quick-add-parent-required');
    const help = document.getElementById('quick-add-parent-help');
    const input = document.getElementById('quick-add-parent-search');

    if (modal) modal.dataset.parentRequired = required ? 'true' : 'false';
    if (marker) marker.hidden = !required;
    if (input) {
        input.placeholder = required
            ? 'Search for the parent subject...'
            : 'Search or leave empty for Root...';
        input.setAttribute('aria-required', required ? 'true' : 'false');
    }
    if (help) {
        help.textContent = required
            ? 'This exam has axes, so a new subject needs a parent: it joins the parent\'s axis.'
            : 'Leave empty to create a top-level subject.';
    }
}

function showQuickAddParentError(message) {
    const error = document.getElementById('quick-add-parent-error');
    if (!error) return;
    error.textContent = message;
    error.hidden = false;
}

function hideQuickAddParentError() {
    const error = document.getElementById('quick-add-parent-error');
    if (!error) return;
    error.textContent = '';
    error.hidden = true;
}

/**
 * The duplicate guard (#856). Built from nodes, not markup: the names and
 * paths are student text. Each existing subject gets its own sentence and
 * its own "Select it instead"; one "Create anyway" closes the box, because
 * the backend refuses a duplicate only under the same parent in the same axis
 * (#246) and a same name elsewhere is legal data -- this is a prompt, never a
 * refusal.
 */
function showQuickAddDuplicateGuard(matches) {
    const guard = document.getElementById('quick-add-guard');
    if (!guard) return;
    EntryState.quickAddGuardMatches = matches;
    guard.replaceChildren();

    for (const match of matches) {
        const row = document.createElement('div');
        row.className = 'quick-add-guard-row';
        row.dataset.subjectId = String(match.id);
        row.setAttribute('data-testid', 'entry-form-quick-add-guard-match');

        const sentence = document.createElement('p');
        sentence.className = 'quick-add-guard-sentence';
        sentence.textContent = `A subject named '${match.name}' already exists `
            + describeSubjectLocation(match) + '. Select it instead?';
        row.appendChild(sentence);

        const selectBtn = document.createElement('button');
        selectBtn.type = 'button';
        selectBtn.className = 'btn btn-sm btn-secondary quick-add-guard-select';
        selectBtn.dataset.subjectId = String(match.id);
        selectBtn.setAttribute('data-testid', 'entry-form-quick-add-guard-select');
        selectBtn.textContent = 'Select it instead';
        row.appendChild(selectBtn);

        guard.appendChild(row);
    }

    const note = document.createElement('p');
    note.className = 'quick-add-guard-note';
    note.textContent = 'If this question belongs under a different parent, give the '
        + 'existing subject a second parent in the tree editor rather than creating another.';
    guard.appendChild(note);

    const actions = document.createElement('div');
    actions.className = 'quick-add-guard-actions';
    const createBtn = document.createElement('button');
    createBtn.type = 'button';
    createBtn.id = 'quick-add-guard-create';
    createBtn.className = 'btn btn-sm btn-ghost';
    createBtn.setAttribute('data-testid', 'entry-form-quick-add-guard-create');
    createBtn.textContent = 'Create anyway';
    actions.appendChild(createBtn);
    guard.appendChild(actions);

    guard.hidden = false;
}

function hideQuickAddDuplicateGuard() {
    const guard = document.getElementById('quick-add-guard');
    if (!guard) return;
    EntryState.quickAddGuardMatches = [];
    guard.hidden = true;
    guard.replaceChildren();
}

/**
 * Hide the guard AND forget its "Create anyway" answer. For a new name, a
 * fresh dialog and a closed one; `hideQuickAddDuplicateGuard` alone is for
 * taking the box off the screen while the answer still stands.
 */
function resetQuickAddDuplicateGuard() {
    EntryState.quickAddGuardAccepted = false;
    hideQuickAddDuplicateGuard();
}

/**
 * Close the quick add modal
 */
function closeQuickAddModal() {
    const modal = document.getElementById('quick-add-subject-modal');
    if (modal) {
        Modal.close('quick-add-subject-modal');
        document.getElementById('quick-add-name').value = '';
        const aliasField = document.getElementById('quick-add-aliases');
        if (aliasField) aliasField.value = '';
        const aliasTypeGroup = document.getElementById('quick-add-alias-type-group');
        if (aliasTypeGroup) aliasTypeGroup.style.display = 'none';
        const aliasTypeSelect = document.getElementById('quick-add-alias-type');
        if (aliasTypeSelect) aliasTypeSelect.value = 'alternate_name';
        resetQuickAddParentSearch();
        resetQuickAddDuplicateGuard();
        hideQuickAddParentError();
    }
}

/**
 * Handle quick add save button.
 *
 * Order (#856): a name; the duplicate guard, unless the student has already
 * answered it with "Create anyway" (`skipGuard` on that press, and
 * `EntryState.quickAddGuardAccepted` on every save after it until the name
 * changes); the parent, required on an exam with axes; then the create. The
 * guard comes before the parent rule because when the answer is "select the
 * existing one" the parent was never the question -- and the answer is
 * remembered because on an exam with axes the parent rule can refuse the
 * very save "Create anyway" started, after which the student picks a parent
 * and presses Save again. That save must not re-ask.
 */
async function handleQuickAddSave(options = {}) {
    const skipGuard = !!(options && options.skipGuard);
    if (skipGuard) {
        EntryState.quickAddGuardAccepted = true;
        // The box has been answered; take it off the screen so a parent
        // error shown next is not read underneath a question already settled.
        hideQuickAddDuplicateGuard();
    }
    const nameInput = document.getElementById('quick-add-name');
    const parentSelect = document.getElementById('quick-add-parent');
    const parentInput = document.getElementById('quick-add-parent-search');
    const saveBtn = document.getElementById('quick-add-save');

    const name = nameInput?.value.trim();
    const parentId = parentSelect?.value ? parseInt(parentSelect.value) : null;

    if (!name) {
        Toast.error('Required', 'Please enter a subject name');
        nameInput?.focus();
        return;
    }

    if (!EntryState.session?.exam_context_id) {
        Toast.error('Error', 'No exam context available');
        return;
    }

    if (!skipGuard && !EntryState.quickAddGuardAccepted) {
        const existing = findExistingSubjectsNamed(name);
        if (existing.length > 0) {
            showQuickAddDuplicateGuard(existing);
            return;
        }
    }

    if (EntryState.examUsesDimensions && !parentId) {
        showQuickAddParentError('This exam has axes, so a new subject needs a parent '
            + 'to be placed in one. Choose a parent subject.');
        parentInput?.focus();
        return;
    }

    // Disable button while saving
    if (saveBtn) saveBtn.disabled = true;

    try {
        const nodeData = {
            exam_context_id: EntryState.session.exam_context_id,
            name: name,
            parent_id: parentId
        };

        const newSubject = await api.createSubjectNode(nodeData);

        if (newSubject && newSubject.id) {
            // Create aliases if provided
            const aliasInput = document.getElementById('quick-add-aliases');
            const aliasTypeSelect = document.getElementById('quick-add-alias-type');
            const aliasText = aliasInput?.value.trim();
            if (aliasText) {
                const aliasNames = aliasText.split(',').map(a => a.trim()).filter(a => a);
                const aliasType = aliasTypeSelect?.value || 'alternate_name';
                for (const aliasName of aliasNames) {
                    try {
                        await api.createSubjectAlias({
                            subject_node_id: newSubject.id,
                            exam_context: EntryState.examContext?.exam_name || EntryState.session.exam_name,
                            alias_name: aliasName,
                            alias_type: aliasType
                        });
                    } catch (aliasErr) {
                        console.warn('Failed to create alias:', aliasName, aliasErr);
                    }
                }
            }

            // Build full path for the new subject
            let subjectPath = newSubject.name;
            if (parentId) {
                const parent = EntryState.subjects.find(s => s.id === parentId);
                if (parent && parent.path) {
                    subjectPath = parent.path + ' > ' + newSubject.name;
                }
            }
            newSubject.path = subjectPath;

            // Attach aliases string for fuzzy search (if any were created)
            if (aliasText) {
                newSubject.aliasesString = aliasText;
            }

            // Add to subjects list and refresh fuzzy search index
            EntryState.subjects.push(newSubject);
            if (typeof fuzzySearch !== 'undefined' && fuzzySearch.refreshSubjects) {
                fuzzySearch.refreshSubjects(EntryState.subjects);
            }

            // Select the new subject into the row the dialog was opened for
            // (#694): primary from the Primary box, secondary from the
            // Secondary box. It used to be primary whichever row asked.
            const target = EntryState.quickAddTarget === 'secondary' ? 'secondary' : 'primary';
            closeQuickAddModal();
            selectSubject(newSubject.id, newSubject.name, newSubject.path || newSubject.name, target);
            Toast.success('Subject Created', `"${name}" added as a ${target} subject`);
        } else {
            Toast.error('Error', 'Failed to create subject');
        }
    } catch (error) {
        console.error('Error creating subject:', error);
        Toast.error('Error', error.message || 'Failed to create subject');
    } finally {
        if (saveBtn) saveBtn.disabled = false;
    }
}

// =========================================================================
// Tag Picker (Phase 4 Stage 4 - Fuzzy Search Enhancement)
// =========================================================================

async function loadTagHierarchy() {
    if (!EntryState.session) return;
    
    try {
        const examContext = EntryState.examContext?.exam_name || EntryState.session.exam_name;
        console.log('🏷️ Loading tag hierarchy for:', examContext);
        let hierarchy = await api.getTagHierarchy(examContext);
        console.log('📋 Tag hierarchy received:', hierarchy);
        
        // If no tags exist, try to seed defaults first
        if (!hierarchy || hierarchy.length === 0) {
            console.log('🌱 No tags found, attempting to seed defaults...');
            try {
                await api.seedDefaultTags(examContext);
                hierarchy = await api.getTagHierarchy(examContext);
                console.log('📋 Tag hierarchy after seeding:', hierarchy);
            } catch (seedErr) {
                console.warn('⚠️ Seeding failed:', seedErr);
            }
        }
        
        EntryState.tagHierarchy = hierarchy || [];
        
        // Initialize tag fuzzy search index
        if (typeof fuzzySearch !== 'undefined') {
            console.log('🔄 Initializing fuzzy search tag index...');
            fuzzySearch.initTagIndex(EntryState.tagHierarchy);
            console.log('✅ Tag index ready, tags:', fuzzySearch.tags?.length || 0);
        }
        
        renderTagHierarchy();
        // Re-render chips so tooltips pick up descriptions when the form was
        // hydrated (edit mode) before the hierarchy finished loading
        renderTagChips();
    } catch (error) {
        console.error('Error loading tag hierarchy:', error);
        EntryState.tagHierarchy = [];
        renderTagHierarchy();
    }
}

/**
 * Initialize tag search with fuzzy matching and keyboard navigation
 */
function initTagSearch() {
    const input = document.getElementById('tag-search');
    const dropdown = document.getElementById('tag-dropdown');
    
    if (!input || !dropdown) return;
    
    const searchTags = (query) => {
        if (!query || query.length < 2) {
            dropdown.classList.remove('visible');
            return;
        }
        
        console.log('🔍 Searching tags for:', query);
        
        // Use fuzzy search if available and tag index is ready
        if (typeof fuzzySearch !== 'undefined' && fuzzySearch.tagIndex) {
            console.log('✅ Using Fuse.js tag search');
            const results = fuzzySearch.searchTags(query, 10);
            console.log('📋 Fuzzy results:', results);
            renderTagDropdown(dropdown, results, query);
        } else {
            // Fallback to simple filter on flattened tags
            console.log('⚠️ Falling back to simple filter');
            const allTags = [];
            EntryState.tagHierarchy.forEach(group => {
                (group.children || []).forEach(tag => {
                    allTags.push({
                        id: tag.id,
                        name: tag.name,
                        groupName: group.name,
                        color: tag.color || group.color,
                        description: tag.description || ''
                    });
                });
            });
            console.log('📋 All flattened tags:', allTags);
            const filtered = allTags.filter(t => 
                t.name.toLowerCase().includes(query.toLowerCase()) ||
                t.groupName.toLowerCase().includes(query.toLowerCase())
            ).slice(0, 10);
            console.log('📋 Filtered results:', filtered);
            renderTagDropdown(dropdown, filtered, query);
        }
    };
    
    // The error-type palette: the same 16 buttons that used to sit
    // permanently under this field. They ARE the selection control --
    // toggleTag() writes straight to formData -- so they belong to the
    // field, shown while it has focus and nothing has been typed. Once
    // there is a query the search dropdown takes the space instead.
    const palette = document.getElementById('tag-palette');
    const showPalette = (show) => {
        if (palette) palette.hidden = !show;
    };

    input.addEventListener('input', (e) => {
        searchTags(e.target.value);
        showPalette(e.target.value.length === 0);
    });

    input.addEventListener('focus', () => {
        if (input.value.length >= 2) {
            searchTags(input.value);
        }
        showPalette(input.value.length === 0);
    });

    // Close dropdown and palette on outside click
    document.addEventListener('click', (e) => {
        if (!input.contains(e.target) &&
            !dropdown.contains(e.target) &&
            !(palette && palette.contains(e.target))) {
            dropdown.classList.remove('visible');
            showPalette(false);
        }
    });
    
    // Attach keyboard navigation
    keyboardControllers.tags = attachDropdownKeyboard('tag-search', 'tag-dropdown', {
        itemSelector: '.tag-option'
    });
}

/**
 * Render tag dropdown with fuzzy search results
 * Includes inline tag creation option when no exact match
 */
function renderTagDropdown(dropdown, results, query = '') {
    const hintDismissed = localStorage.getItem('wimi_keyboard_hint_dismissed') === 'true';
    
    // Check if we have an exact match
    const trimmedQuery = query.trim();
    const hasExactMatch = results.some(t => 
        t.name.toLowerCase() === trimmedQuery.toLowerCase()
    );
    
    // Get tag groups for the create option
    const tagGroups = EntryState.tagHierarchy || [];
    
    if (!results || results.length === 0) {
        // No results - show create option only
        dropdown.innerHTML = `
            <div class="dropdown-empty">
                <span class="dropdown-empty-icon">🏷️</span>
                <span>No tags found for "${WimiEscape.html(query)}"</span>
            </div>
            ${trimmedQuery.length >= 2 ? renderCreateTagOption(trimmedQuery, tagGroups) : ''}
            ${!hintDismissed ? `
                <div class="dropdown-hint">
                    <span>💡 ↑↓ navigate • Enter select • Esc close</span>
                    <button type="button" class="dropdown-hint-dismiss" onclick="dismissKeyboardHint(event)" title="Dismiss">×</button>
                </div>
            ` : ''}
        `;
    } else {
        const highlightFn = typeof fuzzySearch !== 'undefined' 
            ? (text) => fuzzySearch.highlightMatches(text, query)
            : (text) => WimiEscape.html(text);
        
        dropdown.innerHTML = `
            <div class="dropdown-results" role="listbox">
                ${results.map((tag, index) => {
                    const isBestMatch = tag.isBestMatch || (index === 0 && tag.score < 0.3);
                    const isSelected = isTagSelected(tag.id);
                    return `
                        <div class="tag-option ${isBestMatch ? 'best-match' : ''} ${isSelected ? 'already-selected' : ''}"
                             role="option"
                             id="tag-option-${index}"
                             ${tag.description ? `title="${WimiEscape.html(tag.description)}"` : ''}
                             data-id="${tag.id}"
                             data-name="${WimiEscape.html(tag.name)}"
                             data-color="${WimiEscape.attr(tag.color || '#6B7280')}"
                             data-index="${index}"
                             data-testid="entry-form-tags-option-${tag.id}"
                             aria-selected="${isSelected}"
                             onclick="selectTagFromDropdown(${tag.id}, this.dataset.name, this.dataset.color)">
                            ${isBestMatch ? '<span class="best-match-icon" title="Best match">🎯</span>' : ''}
                            <span class="tag-option-color" style="background: ${WimiEscape.attr(tag.color || '#6B7280')}"></span>
                            <div class="tag-option-content">
                                <div class="tag-option-name">${highlightFn(tag.name)}</div>
                                ${tag.groupName ? `<div class="tag-option-group">${WimiEscape.html(tag.groupName)}</div>` : ''}
                            </div>
                            ${isSelected ? '<span class="tag-option-check">✓</span>' : ''}
                        </div>
                    `;
                }).join('')}
            </div>
            ${!hasExactMatch && trimmedQuery.length >= 2 ? renderCreateTagOption(trimmedQuery, tagGroups) : ''}
            ${!hintDismissed ? `
                <div class="dropdown-hint">
                    <span>💡 ↑↓ navigate • Enter select • Esc close</span>
                    <button type="button" class="dropdown-hint-dismiss" onclick="dismissKeyboardHint(event)" title="Dismiss">×</button>
                </div>
            ` : ''}
        `;
    }
    dropdown.classList.add('visible');
}

/**
 * Render the "Create new tag" option with group selection
 */
function renderCreateTagOption(tagName, tagGroups) {
    if (!tagGroups || tagGroups.length === 0) {
        return '';
    }
    
    // Auto-suggest the first group as default
    const defaultGroupId = tagGroups[0]?.id || '';
    
    return `
        <div class="dropdown-create-section">
            <div class="dropdown-create-header">
                <span class="dropdown-create-icon">➕</span>
                <span>Create "<strong>${WimiEscape.html(tagName)}</strong>"</span>
            </div>
            <div class="dropdown-create-groups">
                ${tagGroups.map((group, index) => `
                    <label class="create-group-option ${index === 0 ? 'selected' : ''}" data-group-id="${group.id}">
                        <input type="radio" name="create-tag-group" value="${group.id}" 
                               ${index === 0 ? 'checked' : ''}
                               onchange="updateSelectedCreateGroup(${group.id})">
                        <span class="create-group-color" style="background: ${WimiEscape.attr(group.color || '#6B7280')}"></span>
                        <span class="create-group-name">${WimiEscape.html(group.name)}</span>
                    </label>
                `).join('')}
            </div>
            <input type="text" class="form-input dropdown-create-definition"
                   id="create-tag-definition"
                   placeholder="Definition (optional) — shown as a tooltip"
                   autocomplete="off"
                   data-testid="entry-form-create-tag-definition-input">
            <button type="button" class="btn btn-sm btn-primary dropdown-create-btn"
                    data-tag-name="${WimiEscape.attr(tagName)}"
                    onclick="createTagInline(this.dataset.tagName)">
                Create Tag
            </button>
        </div>
    `;
}

/**
 * Update the visual selection state of create group options
 */
function updateSelectedCreateGroup(groupId) {
    document.querySelectorAll('.create-group-option').forEach(opt => {
        opt.classList.toggle('selected', parseInt(opt.dataset.groupId) === groupId);
    });
}

/**
 * Create a new tag inline and add it to the selection
 */
async function createTagInline(tagName) {
    const selectedRadio = document.querySelector('input[name="create-tag-group"]:checked');
    if (!selectedRadio) {
        Toast.warning('Select a Group', 'Please select a group for the new tag.');
        return;
    }
    
    const groupId = parseInt(selectedRadio.value);
    const group = EntryState.tagHierarchy.find(g => g.id === groupId);
    
    if (!group) {
        Toast.error('Invalid Group', 'Could not find the selected group.');
        return;
    }
    
    const createBtn = document.querySelector('.dropdown-create-btn');
    if (createBtn) {
        createBtn.disabled = true;
        createBtn.innerHTML = '<span class="spinner spinner-sm"></span> Creating...';
    }
    
    try {
        const examContext = EntryState.examContext?.exam_name || '';
        const definitionInput = document.querySelector('[data-testid="entry-form-create-tag-definition-input"]');
        const definition = definitionInput ? definitionInput.value.trim() : '';
        const newTag = await api.createTagInGroup(examContext, tagName, groupId, definition);
        const newDescription = newTag.description || '';

        // Add the new tag to our local hierarchy
        if (group.children) {
            group.children.push({
                id: newTag.id,
                name: tagName,
                color: newTag.color || group.color,
                is_group: false,
                description: newDescription || null,
                usage_count: 0
            });
        }

        // Refresh the fuzzy search index
        if (typeof fuzzySearch !== 'undefined') {
            fuzzySearch.initTagIndex(EntryState.tagHierarchy);
        }

        // Add the tag to the current selection
        assistantFieldEdited('tag_ids');
        EntryState.formData.tags.push({
            id: newTag.id,
            name: tagName,
            color: newTag.color || group.color || '#6B7280',
            description: newDescription
        });
        
        // Update UI
        renderTagHierarchy();
        renderTagChips();
        markDirty();
        
        // Close dropdown and clear input
        const dropdown = document.getElementById('tag-dropdown');
        const input = document.getElementById('tag-search');
        if (dropdown) dropdown.classList.remove('visible');
        if (input) input.value = '';
        
        Toast.success('Tag Created', `"${tagName}" added to ${group.name}`);
        
    } catch (error) {
        console.error('Error creating tag:', error);
        Toast.error('Creation Failed', error.message || 'Could not create the tag.');
    } finally {
        if (createBtn) {
            createBtn.disabled = false;
            createBtn.textContent = 'Create Tag';
        }
    }
}

/**
 * Select a tag from the dropdown
 */
function selectTagFromDropdown(id, name, color) {
    const dropdown = document.getElementById('tag-dropdown');
    const input = document.getElementById('tag-search');
    
    // Check if already selected - if so, remove it
    if (isTagSelected(id)) {
        removeTag(id);
    } else {
        // Add the tag
        EntryState.formData.tags.push({ id, name, color, description: getTagDescriptionById(id) });
        assistantFieldEdited('tag_ids');
        renderTagHierarchy();
        renderTagChips();
        markDirty();
    }
    
    // Clear input and hide dropdown
    if (input) input.value = '';
    if (dropdown) dropdown.classList.remove('visible');
}

/**
 * Find a tag or group node in the loaded hierarchy by id
 * @returns {{node: object, isGroup: boolean, group: object|null}|null}
 */
function findTagNodeById(tagId) {
    for (const group of (EntryState.tagHierarchy || [])) {
        if (group.id === tagId) {
            return { node: group, isGroup: true, group: null };
        }
        for (const child of (group.children || [])) {
            if (child.id === tagId) {
                return { node: child, isGroup: false, group };
            }
        }
    }
    return null;
}

/**
 * Look up a tag's description (definition) from the loaded hierarchy
 */
function getTagDescriptionById(tagId) {
    const found = findTagNodeById(tagId);
    return (found && found.node.description) || '';
}

function renderTagHierarchy() {
    const container = document.getElementById('tag-hierarchy');
    if (!container) return;

    if (!EntryState.tagHierarchy || EntryState.tagHierarchy.length === 0) {
        container.innerHTML = '<p class="form-help">No tags available. Tags will be created when you first use them.</p>';
        return;
    }

    container.innerHTML = EntryState.tagHierarchy.map(group => `
        <div class="tag-group">
            <div class="tag-group-header" ${group.description ? `title="${WimiEscape.html(group.description)}"` : ''}>
                <span class="tag-group-color" style="background: ${WimiEscape.attr(group.color || '#6B7280')}"></span>
                <span>${WimiEscape.html(group.name)}</span>
            </div>
            <div class="tag-group-items">
                ${(group.children || []).map(tag => `
                    <button type="button" class="tag-item ${isTagSelected(tag.id) ? 'selected' : ''}"
                            ${tag.description ? `title="${WimiEscape.html(tag.description)}"` : ''}
                            data-tag-id="${tag.id}" data-name="${WimiEscape.attr(tag.name)}"
                            data-color="${WimiEscape.attr(tag.color || group.color)}"
                            onclick="toggleTag(${tag.id}, this.dataset.name, this.dataset.color)">
                        ${WimiEscape.html(tag.name)}
                    </button>
                `).join('')}
            </div>
        </div>
    `).join('');
}

function isTagSelected(tagId) {
    return EntryState.formData.tags.some(t => t.id === tagId);
}

function toggleTag(id, name, color) {
    const index = EntryState.formData.tags.findIndex(t => t.id === id);
    
    if (index > -1) {
        // Remove tag
        EntryState.formData.tags.splice(index, 1);
    } else {
        // Add tag
        EntryState.formData.tags.push({ id, name, color, description: getTagDescriptionById(id) });
    }
    
    assistantFieldEdited('tag_ids');
    renderTagHierarchy();
    renderTagChips();
    markDirty();
}

function renderTagChips() {
    const container = document.getElementById('tags-chips');
    if (!container) return;
    
    container.innerHTML = EntryState.formData.tags.map(tag => {
        const description = tag.description || getTagDescriptionById(tag.id);
        return `
        <div class="chip tag" style="border-left: 3px solid ${WimiEscape.attr(tag.color || '#6B7280')}" ${description ? `title="${WimiEscape.html(description)}"` : ''} data-testid="entry-form-tags-chip-${tag.id}">
            <span>${WimiEscape.html(tag.name)}</span>
            <button type="button" class="chip-remove" onclick="removeTag(${tag.id})" title="Remove" aria-label="Remove error type ${WimiEscape.attr(tag.name)}">×</button>
        </div>
    `;
    }).join('');
}

function removeTag(id) {
    const index = EntryState.formData.tags.findIndex(t => t.id === id);
    if (index > -1) {
        EntryState.formData.tags.splice(index, 1);
        assistantFieldEdited('tag_ids');
    }

    renderTagHierarchy();
    renderTagChips();
    markDirty();
}

// =========================================================================
// Error Type Management (Manage modal: definitions, remove, add, delete)
//
// #888: error types are one library per profile, and each exam lists the
// ones it offers. getTagHierarchy reads THIS exam's list. So the modal has:
//   - Remove from this exam: the everyday action. Deletes the list row only;
//     entries keep the type and analytics still count it.
//   - Delete for good: shown only when no other exam lists the type
//     (other_exam_count === 0, decision 4b). Removes it from the library and
//     so from every entry carrying it, in every exam (entry_count_all).
//   - Add from your other exams: library types this exam does not offer.
// Everything below is built from DOM nodes with textContent, and every
// action reads its id from a data- attribute (#578: no name ever goes into
// an onclick string).
// =========================================================================

// Original definition text per tag id, captured at render time for dirty checks
let manageTagOriginals = {};

// Tag pending confirmation: { id, name, isGroup, mode: 'remove' | 'delete', ... }
let pendingDeleteTag = null;

function currentTagExamName() {
    return EntryState.examContext?.exam_name || EntryState.session?.exam_name || '';
}

function manageEl(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
}

function manageButton(className, text, testid, action, tagId) {
    const button = manageEl('button', className, text);
    button.type = 'button';
    button.setAttribute('data-testid', testid);
    button.dataset.manageAction = action;
    button.dataset.tagId = String(tagId);
    return button;
}

function manageSwatch(className, color) {
    const swatch = manageEl('span', className);
    swatch.style.background = color || '#6B7280';
    return swatch;
}

function manageUsageLabel(count) {
    return `${count} ${count === 1 ? 'entry' : 'entries'}`;
}

/**
 * Open the "Manage error types" modal with fresh live usage counts
 */
async function openManageTagsModal() {
    initManageTagsModal();
    await loadTagHierarchy();
    renderManageTagsModal();
    Modal.open('manage-tags-modal');
    await refreshManageTagsAddSection();
}

function closeManageTagsModal() {
    Modal.close('manage-tags-modal');
}

/**
 * The buttons a listed type or group carries: Remove from this exam always,
 * and Delete for good only when no other exam lists it (#888 4b).
 */
function manageTagActions(node, isGroup) {
    const actions = manageEl('span', 'manage-tag-actions');
    // #1142: rename a type or a group. One library row, so the new name
    // shows on every exam and entry; the editor says how many first.
    const rename = manageButton('btn btn-sm btn-ghost manage-tag-rename', 'Rename',
                                `manage-tag-rename-${node.id}`, 'rename', node.id);
    rename.setAttribute('aria-label', `Rename "${node.name}"`);
    actions.appendChild(rename);
    actions.appendChild(manageButton(
        'btn btn-sm btn-ghost manage-tag-remove', 'Remove from this exam',
        `manage-tag-remove-${node.id}`, 'remove', node.id));

    const others = node.other_exam_count || 0;
    if (others > 0) {
        actions.appendChild(manageEl(
            'span', 'manage-tag-shared',
            `Also on ${others} other ${others === 1 ? 'exam' : 'exams'}`));
        actions.lastChild.setAttribute('data-testid', `manage-tag-shared-${node.id}`);
        return actions;
    }

    const del = manageButton('manage-tag-delete', '🗑️',
                             `manage-tag-delete-${node.id}`, 'delete', node.id);
    del.setAttribute('aria-label', `Delete "${node.name}" for good`);
    if (isGroup && (node.library_child_count || 0) > 0) {
        del.disabled = true;
        del.title = 'Delete its types for good first';
    } else {
        del.title = 'Delete for good';
    }
    actions.appendChild(del);
    return actions;
}

/**
 * Render the manage modal body from EntryState.tagHierarchy
 */
function renderManageTagsModal() {
    const container = document.getElementById('manage-tags-list');
    if (!container) return;

    manageTagOriginals = {};
    container.replaceChildren();

    const hierarchy = EntryState.tagHierarchy || [];
    if (hierarchy.length === 0) {
        container.appendChild(manageEl('p', 'form-help',
            'This exam offers no error types yet. The defaults are offered again the next time the picker loads.'));
        return;
    }

    for (const group of hierarchy) {
        const groupEl = manageEl('div', 'manage-tag-group');
        const header = manageEl('div', 'manage-tag-group-header');
        if (group.description) header.title = group.description;
        header.appendChild(manageSwatch('tag-group-color', group.color));
        header.appendChild(manageEl('span', 'manage-tag-group-name', group.name));
        const usage = manageEl('span', 'manage-tag-usage', manageUsageLabel(group.usage_count || 0));
        usage.setAttribute('data-testid', `manage-tag-usage-${group.id}`);
        header.appendChild(usage);
        header.appendChild(manageTagActions(group, true));
        groupEl.appendChild(header);

        const rows = manageEl('div', 'manage-tag-rows');
        for (const tag of (group.children || [])) {
            manageTagOriginals[tag.id] = tag.description || '';
            const row = manageEl('div', 'manage-tag-row');
            row.dataset.tagId = String(tag.id);

            const main = manageEl('div', 'manage-tag-row-main');
            main.appendChild(manageSwatch('tag-option-color', tag.color || group.color));
            main.appendChild(manageEl('span', 'manage-tag-name', tag.name));
            const tagUsage = manageEl('span', 'manage-tag-usage', manageUsageLabel(tag.usage_count || 0));
            tagUsage.setAttribute('data-testid', `manage-tag-usage-${tag.id}`);
            main.appendChild(tagUsage);
            main.appendChild(manageTagActions(tag, false));
            row.appendChild(main);

            const def = manageEl('div', 'manage-tag-def');
            const textarea = manageEl('textarea', 'manage-tag-def-input');
            textarea.rows = 2;
            textarea.placeholder = 'Definition (optional), shown as a tooltip in the picker. Shared by every exam that offers this type.';
            textarea.setAttribute('data-testid', `manage-tag-def-${tag.id}`);
            textarea.value = tag.description || '';
            textarea.dataset.tagId = String(tag.id);
            textarea.addEventListener('input', () => onTagDefinitionInput(tag.id));
            def.appendChild(textarea);
            const save = manageButton('btn btn-sm btn-primary manage-tag-save', 'Save',
                                      `manage-tag-save-${tag.id}`, 'save', tag.id);
            save.hidden = true;
            def.appendChild(save);
            row.appendChild(def);

            rows.appendChild(row);
        }
        groupEl.appendChild(rows);
        container.appendChild(groupEl);
    }
    drawManageTagMarks();
}

/**
 * The assistant's bubbles in Manage error types (#1117 Wave 4): one under
 * each type or group an assistant made or listed on this exam, until the
 * student edits it here. Read every time the list is drawn.
 */
async function drawManageTagMarks() {
    const container = document.getElementById('manage-tags-list');
    if (!container || typeof AssistantMark === 'undefined') return;
    const ids = [];
    for (const group of (EntryState.tagHierarchy || [])) {
        ids.push(group.id);
        for (const tag of (group.children || [])) ids.push(tag.id);
    }
    const token = (EntryState.manageTagMarksToken = (EntryState.manageTagMarksToken || 0) + 1);
    const marks = await AssistantMark.fetchMarks('error_type', ids);
    if (token !== EntryState.manageTagMarksToken) return;
    AssistantMark.unmountAll(container, 'manage-tag-mark-');
    AssistantMark.byTarget(marks).forEach((list, tagId) => {
        const mark = AssistantMark.newest(list);
        const usage = container.querySelector(`[data-testid="manage-tag-usage-${tagId}"]`);
        const anchor = usage && (usage.closest('.manage-tag-row-main') || usage.closest('.manage-tag-group-header'));
        if (!mark || !anchor) return;
        const found = findTagNodeById(tagId);
        AssistantMark.mount(anchor, mark, {
            key: `manage-tag-mark-${tagId}`,
            where: 'after',
            fieldLabel: found ? `"${found.node.name}"` : 'this error type',
            confirm: AssistantMark.confirmFor(mark),
            onUndone: async () => {
                Toast.success('Undone', 'The assistant\'s change was undone.');
                await refreshAfterTagChange();
            },
            onRefused: (message) => Toast.warning('Not undone', message)
        });
    });
}

/** The student changed error type `tagId` here: its bubble goes. */
async function manageTagEdited(tagId) {
    if (typeof AssistantMark === 'undefined') return;
    AssistantMark.unmount(`manage-tag-mark-${tagId}`);
    await AssistantMark.edited('error_type', tagId, null);
}

/**
 * Fill "Add from your other exams" with the library types this exam does
 * not offer. Hidden when there are none.
 */
async function refreshManageTagsAddSection() {
    const section = document.getElementById('manage-tags-add');
    const list = document.getElementById('manage-tags-add-list');
    if (!section || !list) return;

    let tree = [];
    try {
        tree = (await api.getTagsNotOnExam(currentTagExamName())) || [];
    } catch (error) {
        console.error('Error loading error types from other exams:', error);
        tree = [];
    }

    list.replaceChildren();
    section.hidden = tree.length === 0;

    const meta = (node) => {
        const exams = node.exam_count || 0;
        const where = exams === 0 ? 'On no exam'
            : `On ${exams} other ${exams === 1 ? 'exam' : 'exams'}`;
        return `${where} · ${manageUsageLabel(node.entry_count_all || 0)}`;
    };

    const typeRow = (node, fallbackColor) => {
        const row = manageEl('div', 'manage-tag-add-row');
        row.appendChild(manageSwatch('tag-option-color', node.color || fallbackColor));
        row.appendChild(manageEl('span', 'manage-tag-name', node.name));
        row.appendChild(manageEl('span', 'manage-tag-add-meta', meta(node)));
        row.appendChild(manageButton('btn btn-sm btn-secondary manage-tag-add',
                                     'Add', `manage-tag-add-${node.id}`, 'add', node.id));
        return row;
    };

    for (const node of tree) {
        if (!node.is_group) {
            list.appendChild(typeRow(node, null));
            continue;
        }
        const groupEl = manageEl('div', 'manage-tag-add-group');
        const header = manageEl('div', 'manage-tag-add-group-header');
        header.appendChild(manageSwatch('tag-group-color', node.color));
        header.appendChild(manageEl('span', 'manage-tag-group-name', node.name));
        if (!node.listed) {
            header.appendChild(manageButton('btn btn-sm btn-ghost manage-tag-add',
                                            'Add the whole group',
                                            `manage-tag-add-${node.id}`, 'add', node.id));
        }
        groupEl.appendChild(header);
        for (const child of (node.children || [])) {
            groupEl.appendChild(typeRow(child, node.color));
        }
        list.appendChild(groupEl);
    }
}

/**
 * One delegated listener for every action in the modal, so no id or name is
 * ever written into an attribute as code.
 */
function onManageTagsClick(event) {
    const button = event.target.closest('[data-manage-action]');
    if (!button || button.disabled) return;
    const tagId = parseInt(button.dataset.tagId, 10);
    if (!Number.isFinite(tagId)) return;
    switch (button.dataset.manageAction) {
        case 'remove': confirmRemoveTagFromExam(tagId); break;
        case 'delete': confirmDeleteTag(tagId); break;
        case 'save': saveTagDefinition(tagId); break;
        case 'add': addTagFromOtherExam(tagId); break;
        case 'rename': openTagRename(tagId, button); break;
    }
}

function initManageTagsModal() {
    const modal = document.getElementById('manage-tags-modal');
    if (modal && !modal.dataset.manageWired) {
        modal.dataset.manageWired = '1';
        modal.addEventListener('click', onManageTagsClick);
        // #1117 Wave 4: an assistant made or listed an error type while the
        // modal is open. Redraw it, unless a definition is being typed.
        if (typeof AssistantMark !== 'undefined') {
            AssistantMark.onApplied(['error_type'], () => {
                if (!modal.classList.contains('active')) return;
                const typing = Array.from(modal.querySelectorAll('.manage-tag-save'))
                    .some(btn => !btn.hidden);
                if (typing) return;
                refreshAfterTagChange().catch(err => console.warn('Could not redraw the error types:', err));
            });
        }
    }
}

/**
 * Show/hide the Save button when a definition textarea diverges from its saved value
 */
function onTagDefinitionInput(tagId) {
    const textarea = document.querySelector(`[data-testid="manage-tag-def-${tagId}"]`);
    const saveBtn = document.querySelector(`[data-testid="manage-tag-save-${tagId}"]`);
    if (!textarea || !saveBtn) return;
    const original = manageTagOriginals[tagId] || '';
    saveBtn.hidden = textarea.value.trim() === original.trim();
}

/**
 * Persist a tag definition and refresh every surface that shows it
 */
async function saveTagDefinition(tagId) {
    const textarea = document.querySelector(`[data-testid="manage-tag-def-${tagId}"]`);
    if (!textarea) return;
    const saveBtn = document.querySelector(`[data-testid="manage-tag-save-${tagId}"]`);
    const value = textarea.value.trim();

    if (saveBtn) saveBtn.disabled = true;

    try {
        const result = await api.updateTagDescription(tagId, value);
        const newDescription = (result && result.description) || '';
        await manageTagEdited(tagId);

        // Update the in-memory hierarchy node
        const found = findTagNodeById(tagId);
        if (found) {
            found.node.description = newDescription || null;
        }

        // Sync any selected chip carrying this tag
        let chipsChanged = false;
        EntryState.formData.tags.forEach(t => {
            if (t.id === tagId) {
                t.description = newDescription;
                chipsChanged = true;
            }
        });

        // Reindex fuzzy search (flattened records carry description) and re-render
        if (typeof fuzzySearch !== 'undefined') {
            fuzzySearch.initTagIndex(EntryState.tagHierarchy);
        }
        renderTagHierarchy();
        if (chipsChanged) renderTagChips();

        // Reset dirty state in the modal row
        manageTagOriginals[tagId] = newDescription;
        textarea.value = newDescription;
        if (saveBtn) saveBtn.hidden = true;

        const tagName = found ? found.node.name : 'error type';
        Toast.success('Definition Saved', `Updated "${tagName}"`);
    } catch (error) {
        console.error('Error saving tag definition:', error);
        Toast.error('Save Failed', error.message || 'Could not save the definition.');
    } finally {
        if (saveBtn) saveBtn.disabled = false;
    }
}

// =========================================================================
// Renaming a type or a group (#1142)
// =========================================================================

/** The most characters a name may have; the domain refuses past it too. */
const TAG_NAME_MAX = 60;

/**
 * Turn a type's or a group's name into a text box, in place. Enter or Save
 * renames; Escape or Cancel puts the name back. A line under the box says
 * where the new name will show (every exam that lists it, every entry that
 * carries it), read before anything changes, and a refusal (a blank name,
 * a name already taken in the same place) is said there too.
 */
function openTagRename(tagId, button) {
    const found = findTagNodeById(tagId);
    const holder = button.closest('.manage-tag-row-main, .manage-tag-group-header');
    if (!found || !holder || holder.querySelector('.manage-tag-rename-form')) return;
    const isGroup = holder.classList.contains('manage-tag-group-header');
    const nameEl = holder.querySelector(isGroup ? '.manage-tag-group-name' : '.manage-tag-name');
    const actions = holder.querySelector('.manage-tag-actions');
    const usage = holder.querySelector('.manage-tag-usage');
    const oldName = found.node.name;

    const form = manageEl('div', 'manage-tag-rename-form');
    form.setAttribute('role', 'group');
    form.setAttribute('aria-label', `Rename "${oldName}"`);
    const input = manageEl('input', 'manage-tag-rename-input');
    input.type = 'text';
    input.value = oldName;
    input.maxLength = TAG_NAME_MAX;
    input.setAttribute('aria-label', isGroup ? 'Group name' : 'Error type name');
    input.setAttribute('data-testid', `manage-tag-rename-input-${tagId}`);
    const save = manageEl('button', 'btn btn-sm btn-primary manage-tag-rename-save', 'Save name');
    save.type = 'button';
    save.setAttribute('data-testid', `manage-tag-rename-save-${tagId}`);
    const cancel = manageEl('button', 'btn btn-sm btn-ghost manage-tag-rename-cancel', 'Cancel');
    cancel.type = 'button';
    cancel.setAttribute('data-testid', `manage-tag-rename-cancel-${tagId}`);
    const note = manageEl('p', 'manage-tag-rename-note');
    note.id = `manage-tag-rename-note-${tagId}`;
    note.setAttribute('data-testid', `manage-tag-rename-note-${tagId}`);
    note.setAttribute('aria-live', 'polite');
    input.setAttribute('aria-describedby', note.id);
    form.append(input, save, cancel, note);

    nameEl.hidden = true;
    if (actions) actions.hidden = true;
    if (usage) usage.hidden = true;
    nameEl.after(form);
    input.focus();
    input.select();

    const close = (focusRename) => {
        form.remove();
        nameEl.hidden = false;
        if (actions) actions.hidden = false;
        if (usage) usage.hidden = false;
        if (focusRename) holder.querySelector('.manage-tag-rename')?.focus();
    };

    let impact = '';
    api.getTagRenameImpact(tagId).then((r) => {
        const exams = (r && r.exam_count) || 0;
        const entries = (r && r.entry_count) || 0;
        impact = `The new name shows on ${exams} ${exams === 1 ? 'exam' : 'exams'}`
            + ` and ${manageUsageLabel(entries)}`
            + (isGroup ? ' with a type in this group.' : '.');
        if (!note.classList.contains('is-error')) note.textContent = impact;
    }).catch(() => {});

    const submit = async () => {
        const name = input.value.trim();
        if (name === oldName) { close(true); return; }
        save.disabled = true;
        try {
            const result = await api.renameTag(tagId, name);
            const newName = (result && result.name) || name;
            await manageTagEdited(tagId);
            let chipsChanged = false;
            (EntryState.formData.tags || []).forEach((t) => {
                if (t.id === tagId) { t.name = newName; chipsChanged = true; }
            });
            await refreshAfterTagChange();
            if (chipsChanged) renderTagChips();
            Toast.success('Renamed', `"${oldName}" is now "${newName}".`);
            document.querySelector(`[data-testid="manage-tag-rename-${tagId}"]`)?.focus();
        } catch (error) {
            note.classList.add('is-error');
            note.textContent = (error && error.message) || 'WIMI could not rename it.';
            save.disabled = false;
            input.focus();
        }
    };

    save.addEventListener('click', submit);
    cancel.addEventListener('click', () => close(true));
    input.addEventListener('input', () => {
        if (note.classList.contains('is-error')) {
            note.classList.remove('is-error');
            note.textContent = impact;
        }
    });
    input.addEventListener('keydown', (e) => {
        if (e.key === 'Enter') { e.preventDefault(); submit(); }
        else if (e.key === 'Escape') {
            // The modal closes on Escape; here it only cancels the rename.
            e.preventDefault();
            e.stopPropagation();
            close(true);
        }
    });
}

/**
 * Fill and open the confirmation modal for one of the two destructive-ish
 * actions. Remove is styled as the ordinary action; Delete for good as the
 * dangerous one.
 */
function openTagConfirmModal({ title, question, detail, confirmLabel, danger }) {
    const iconEl = document.getElementById('delete-tag-modal-icon');
    if (iconEl) iconEl.hidden = !danger;
    const titleEl = document.getElementById('delete-tag-modal-title');
    if (titleEl) titleEl.textContent = title;
    const nameEl = document.getElementById('delete-tag-modal-name');
    if (nameEl) nameEl.textContent = question;
    const usageEl = document.getElementById('delete-tag-modal-usage');
    if (usageEl) usageEl.textContent = detail;
    const confirmBtn = document.getElementById('delete-tag-confirm');
    if (confirmBtn) {
        confirmBtn.textContent = confirmLabel;
        confirmBtn.classList.toggle('btn-danger', danger);
        confirmBtn.classList.toggle('btn-primary', !danger);
    }
    Modal.open('delete-tag-modal');
}

/**
 * Remove from this exam: the everyday action. Entries keep the type.
 */
function confirmRemoveTagFromExam(tagId) {
    const found = findTagNodeById(tagId);
    if (!found) return;
    const count = found.node.usage_count || 0;
    pendingDeleteTag = { id: tagId, name: found.node.name, isGroup: found.isGroup, mode: 'remove' };

    const keeps = count > 0
        ? `${manageUsageLabel(count)} on this exam ${count === 1 ? 'carries it and keeps' : 'carry it and keep'} it, and analytics still count it.`
        : 'No entry on this exam carries it.';
    openTagConfirmModal({
        title: 'Remove from this exam?',
        question: found.isGroup
            ? `Stop offering the group "${found.node.name}" and its types on this exam?`
            : `Stop offering "${found.node.name}" on this exam?`,
        detail: `${keeps} It stays in your other exams, and you can add it back from "Add from your other exams".`,
        confirmLabel: 'Remove from this exam',
        danger: false,
    });
}

/**
 * Delete for good: only reachable when no other exam lists the type (4b).
 */
function confirmDeleteTag(tagId) {
    const found = findTagNodeById(tagId);
    if (!found) return;

    const count = found.node.entry_count_all || 0;
    pendingDeleteTag = {
        id: tagId,
        name: found.node.name,
        isGroup: found.isGroup,
        usageCount: count,
        mode: 'delete'
    };

    openTagConfirmModal({
        title: 'Delete for good?',
        question: found.isGroup
            ? `Delete the group "${found.node.name}" for good?`
            : `Delete "${found.node.name}" for good?`,
        detail: count > 0
            ? `This removes it from ${manageUsageLabel(count)} in every exam, and from analytics. This cannot be undone.`
            : 'No entry in any exam carries it. This cannot be undone.',
        confirmLabel: 'Delete for good',
        danger: true,
    });
}

/**
 * Close the delete confirmation, keeping the manage modal's scroll lock intact
 */
function closeDeleteTagModal() {
    Modal.close('delete-tag-modal');
    const manageModal = document.getElementById('manage-tags-modal');
    if (manageModal && manageModal.classList.contains('active')) {
        document.body.style.overflow = 'hidden';
    }
}

function cancelDeleteTag() {
    pendingDeleteTag = null;
    closeDeleteTagModal();
}

async function refreshAfterTagChange() {
    // The picker and the modal both redraw from getTagHierarchy.
    await loadTagHierarchy();
    renderManageTagsModal();
    await refreshManageTagsAddSection();
}

/**
 * Carry out the pending Remove from this exam, or Delete for good
 */
async function executeDeleteTag() {
    if (!pendingDeleteTag) return;
    const { id, name, isGroup, mode } = pendingDeleteTag;

    const confirmBtn = document.getElementById('delete-tag-confirm');
    if (confirmBtn) confirmBtn.disabled = true;

    try {
        if (mode === 'remove') {
            const result = await api.removeTagFromExam(currentTagExamName(), id);
            const kept = (result && result.entries_keeping) || 0;
            Toast.success('Removed from This Exam',
                `"${name}" is no longer offered here; ${manageUsageLabel(kept)} keep it.`);
        } else {
            const result = await api.deleteTag(id, currentTagExamName());
            const affected = (result && result.affected_entries) || 0;
            if (isGroup) {
                Toast.success('Group Deleted', `Deleted "${name}" for good`);
            } else {
                Toast.success('Error Type Deleted',
                    `Deleted "${name}" for good (untagged ${manageUsageLabel(affected)})`);
            }
            // Prune from the current selection: the type no longer exists
            const index = EntryState.formData.tags.findIndex(t => t.id === id);
            if (index > -1) {
                EntryState.formData.tags.splice(index, 1);
                renderTagChips();
                markDirty();
            }
        }

        pendingDeleteTag = null;
        closeDeleteTagModal();
        await refreshAfterTagChange();
    } catch (error) {
        // e.g. stale UI: another exam started offering it, or a group gained
        // a type. The bridge returns a sentence; show it.
        console.error('Error changing tag:', error);
        Toast.error(mode === 'remove' ? 'Remove Failed' : 'Delete Failed',
                    error.message || 'Could not change this error type.');
        pendingDeleteTag = null;
        closeDeleteTagModal();
        await refreshAfterTagChange();
    } finally {
        if (confirmBtn) confirmBtn.disabled = false;
    }
}

/**
 * Add from your other exams: offer a library type (or group) on this exam
 */
async function addTagFromOtherExam(tagId) {
    try {
        const result = await api.addTagToExam(currentTagExamName(), tagId);
        await manageTagEdited(tagId);
        Toast.success('Error Type Added',
            `"${(result && result.name) || 'Error type'}" is now offered on this exam`);
    } catch (error) {
        console.error('Error adding tag to exam:', error);
        Toast.error('Add Failed', error.message || 'Could not add this error type.');
    }
    await refreshAfterTagChange();
}

// =========================================================================
// Form Data Collection & Validation
// =========================================================================

function collectFormData() {
    EntryState.formData.questionId = document.getElementById('question-id')?.value || '';
    EntryState.formData.userAnswer = document.getElementById('user-answer')?.value || '';
    EntryState.formData.correctAnswer = document.getElementById('correct-answer')?.value || '';
    EntryState.formData.perceivedDifficulty = document.getElementById('perceived-difficulty')?.value
        ? parseInt(document.getElementById('perceived-difficulty').value) : null;

    const timeSpent = document.getElementById('time-spent')?.value;
    const timeUnit = document.getElementById('time-unit')?.value || 'minutes';
    EntryState.formData.timeUnit = timeUnit;

    if (timeSpent) {
        const seconds = timeUnit === 'minutes' ? parseInt(timeSpent) * 60 : parseInt(timeSpent);
        EntryState.formData.timeSpent = seconds;
    } else {
        EntryState.formData.timeSpent = null;
    }

    // Collect rich text content from editors
    if (EntryState.reflectionEditor) {
        const reflectionContent = EntryState.reflectionEditor.getContent();
        EntryState.formData.reflection = reflectionContent?.html || '';
        EntryState.formData.reflection_json = reflectionContent?.delta ? JSON.stringify(reflectionContent.delta) : null;
        console.log('[COLLECT] Reflection - html length:', EntryState.formData.reflection?.length, 'json:', EntryState.formData.reflection_json ? 'present' : 'null');
    }

    if (EntryState.explanationEditor) {
        const explanationContent = EntryState.explanationEditor.getContent();
        EntryState.formData.explanation = explanationContent?.html || '';
        EntryState.formData.explanation_json = explanationContent?.delta ? JSON.stringify(explanationContent.delta) : null;
        console.log('[COLLECT] Explanation - html length:', EntryState.formData.explanation?.length, 'json:', EntryState.formData.explanation_json ? 'present' : 'null');
        if (EntryState.formData.explanation_json) {
            console.log('[COLLECT] Explanation JSON preview:', EntryState.formData.explanation_json.substring(0, 200));
        }
    }

    // Collect from multi-note editors
    EntryState.formData.notesList = EntryState.noteEditors.map(ne => {
        const content = ne.editor ? ne.editor.getContent() : null;
        return {
            id: ne.id || null,
            tempId: ne.tempId,
            content_html: content?.html || '',
            content_json: content?.delta ? JSON.stringify(content.delta) : null,
            linked_subject_ids: ne.linkedSubjectIds || [],
            attachment_count: typeof ne.attachmentCount === 'number' ? ne.attachmentCount : 1
        };
    });
    // Keep legacy notes field empty for new entries (migrated notes live in notesList)
    EntryState.formData.notes = '';
    EntryState.formData.notes_json = null;

    // #831 Wave 2: right or wrong comes from the Result radio, and only in a
    // new session; an older one records only mistakes.
    EntryState.formData.isCorrect = isCorrectResult();

    return EntryState.formData;
}

function validateForm() {
    const data = collectFormData();

    const hasUserAnswer = data.userAnswer.trim().length > 0;
    const hasCorrectAnswer = data.correctAnswer.trim().length > 0;
    const hasPrimarySubject = data.primarySubjects.length > 0;

    // Check rich text editors for content (they use isEmpty() method)
    const hasReflection = EntryState.reflectionEditor
        ? !EntryState.reflectionEditor.isEmpty()
        : data.reflection.trim().length > 0;
    const hasExplanation = EntryState.explanationEditor
        ? !EntryState.explanationEditor.isEmpty()
        : data.explanation.trim().length > 0;

    // Check if any images have unassigned subjects
    const hasUnassignedImages = EntryState.mediaUpload?.hasUnassignedMedia() || false;
    const allImagesHaveSubjects = !hasUnassignedImages;

    // #831 Wave 2: a correct answer is complete once it has a subject (the
    // owner's rule, and missing_required_fields' on the backend); the five
    // mistake fields are optional for it.
    const isComplete = data.isCorrect
        ? hasPrimarySubject && allImagesHaveSubjects
        : hasUserAnswer && hasCorrectAnswer && hasPrimarySubject && hasReflection && hasExplanation && allImagesHaveSubjects;

    // Determine if this is the last entry. A new session has none: its open
    // slot is always there, so Save & Next always moves on.
    const totalEntries = getEntrySlotCount();
    const currentIndex = EntryState.currentEntryIndex;
    const isLastEntry = !isLoggedSession()
        && totalEntries > 0 && currentIndex >= totalEntries - 1;
    
    // Update save button state
    const saveBtn = document.getElementById('btn-save-next');
    if (saveBtn) {
        saveBtn.disabled = !isComplete;
        if (!isComplete) {
            // Provide specific message for unassigned images
            if (hasUnassignedImages) {
                saveBtn.textContent = 'Assign subjects to images';
            } else {
                saveBtn.textContent = 'Complete required fields';
            }
            saveBtn.classList.remove('btn-complete');
        } else if (isLastEntry) {
            saveBtn.textContent = 'Complete Review ✓';
            saveBtn.classList.add('btn-complete');
        } else {
            saveBtn.textContent = 'Save & Next →';
            saveBtn.classList.remove('btn-complete');
        }
    }
    
    EntryState.formComplete = isComplete;
    updateDraftIndicator();
    
    // Update section indicators
    updateSectionIndicators();

    updateGotItRightButton();

    return isComplete;
}

/**
 * The footer's Draft badge. Shown only for an entry that exists or is being
 * written (2026-11-27): an untouched empty slot has nothing saved, so it is
 * not a draft, and the badge there sent a student hunting for a draft that was
 * really entry 39.
 */
function updateDraftIndicator() {
    const draftIndicator = document.getElementById('draft-indicator');
    if (!draftIndicator) return;
    const started = !!(EntryState.currentEntry && EntryState.currentEntry.id) || EntryState.isDirty;
    draftIndicator.classList.toggle('hidden', !!EntryState.formComplete || !started);
}

/**
 * Mark one field's wrapper as filled or still-required.
 *
 * Resolves the wrapper rather than taking it, so this keeps working as
 * the layout moves from .form-group to .fact-row. A field with neither
 * class is simply untouched.
 */
function markFieldState(elementId, hasContent) {
    const el = document.getElementById(elementId);
    // .fact-line first: the answers share one .fact-row, so marking at row
    // level would flag the pair as both filled and missing. .write-block is
    // the two editors' own wrapper -- without it closest() returns null for
    // the page's two most important required fields and the mark is computed
    // and then written nowhere (#40). The editors are a different shape from
    // a fact row, so entry.css gives that wrapper its own cue.
    const row = el && el.closest('.fact-line, .fact-row, .write-block, .form-group');
    if (!row) return;
    row.classList.toggle('field-has-content', hasContent);
    row.classList.toggle('field-has-error', !hasContent);
}

/**
 * Show which required fields are still empty.
 *
 * This used to toggle has-content/has-error on the six accordion
 * sections, which surfaced as a colour on the A-F letter chips. With the
 * sections gone the signal moves to the fields themselves, which is
 * strictly more useful: it names the field rather than the group it used
 * to live in. Nothing else replaces it -- #draft-indicator and the save
 * button say that SOMETHING is missing, never what.
 */
function updateSectionIndicators() {
    const data = EntryState.formData;

    if (data.isCorrect) {
        // #831 Wave 2: only the subject is required of a correct answer, so
        // only the subject row is marked; the others are left unmarked.
        markFieldState('primary-subjects-chips', data.primarySubjects.length > 0);
        for (const id of ['user-answer', 'correct-answer', 'reflection-editor', 'explanation-editor']) {
            const row = document.getElementById(id)?.closest('.fact-line, .fact-row, .write-block, .form-group');
            if (row) row.classList.remove('field-has-content', 'field-has-error');
        }
        return;
    }

    markFieldState('user-answer', Boolean(data.userAnswer));
    markFieldState('correct-answer', Boolean(data.correctAnswer));
    markFieldState('primary-subjects-chips', data.primarySubjects.length > 0);

    // The editors report emptiness themselves; the raw string is only a
    // fallback for the window before TinyMCE has initialised.
    markFieldState('reflection-editor', EntryState.reflectionEditor
        ? !EntryState.reflectionEditor.isEmpty()
        : data.reflection.trim().length > 0);
    markFieldState('explanation-editor', EntryState.explanationEditor
        ? !EntryState.explanationEditor.isEmpty()
        : data.explanation.trim().length > 0);
}

// =========================================================================
// Dirty State & Auto-Save
// =========================================================================

function markDirty() {
    EntryState.isDirty = true;
    // Every edit gets a number. A save that starts before this one and
    // finishes after it must not claim the form is clean -- see the guard at
    // the end of saveEntryAsDraft() (#267). Bumping it here rather than in the
    // input handlers is deliberate: markDirty() is the single funnel all 24
    // edit sites already go through, so a new one cannot forget.
    EntryState.editGeneration += 1;
    updateAutoSaveIndicator('unsaved');
    updateDraftIndicator();
    // Only start pointing at empty required fields once the student has
    // actually touched the entry. Flagging them on a blank new entry
    // would mark every required field the moment the page loads.
    document.getElementById('entry-form')?.classList.add('show-missing');
    // #60's button becomes pressable once there is an explanation to read,
    // and markDirty() is the funnel every edit already goes through. This
    // re-parks the BUTTON only -- the proposal cards hold a textarea the
    // student may be part way through, and rebuilding them on a keystroke
    // would discard that edit silently.
    EntryState.relationProposals?.update();
}

function markClean() {
    EntryState.isDirty = false;
    EntryState.lastSaveTime = new Date();
    updateAutoSaveIndicator('saved');
}

function updateAutoSaveIndicator(state) {
    const indicator = document.getElementById('auto-save-indicator');
    if (!indicator) return;

    indicator.classList.remove('saving', 'saved');

    let text;
    switch (state) {
        case 'saving':
            indicator.classList.add('saving');
            text = 'Saving...';
            break;
        case 'saved': {
            indicator.classList.add('saved');
            const time = new Date().toLocaleTimeString('en-US', { hour: 'numeric', minute: '2-digit' });
            text = `Saved at ${time}`;
            break;
        }
        default:
            text = 'Unsaved changes';
    }
    // The indicator is a polite live region (#1029): in the compact header
    // its words are not painted, so a change to them is how a reader learns
    // the status. markDirty() calls this on every keystroke, so the text is
    // written only when it differs -- rewriting the same words would be
    // spoken again. The title and the More menu's line are the same words
    // for a pointer and for sight.
    const textEl = indicator.querySelector('.auto-save-text');
    if (textEl && textEl.textContent !== text) textEl.textContent = text;
    indicator.title = text;
    const menuLine = document.getElementById('entry-more-status');
    if (menuLine && menuLine.textContent !== text) menuLine.textContent = text;
}

function startAutoSave() {
    if (EntryState.autoSaveTimer) {
        clearInterval(EntryState.autoSaveTimer);
    }
    
    EntryState.autoSaveTimer = setInterval(async () => {
        // An entry the assistant made autosaves like the student's own
        // typing (#1117 decision 5); only the student's Save finishes its
        // review, so a form left unsaved stays a draft.
        if (EntryState.isDirty && !EntryState.isLoading && !EntryState.isNavigating) {
            await saveEntryAsDraft(true);
        }
    }, EntryState.autoSaveInterval);
}

function stopAutoSave() {
    if (EntryState.autoSaveTimer) {
        clearInterval(EntryState.autoSaveTimer);
        EntryState.autoSaveTimer = null;
    }
}

// =========================================================================
// Save Operations
// =========================================================================

/**
 * Write the form to the database as a draft.
 *
 * **What is saved is the form as it was when this function was entered**, not
 * as it is when the write lands. `collectFormData()` below is a snapshot, and
 * everything after it runs at least one bridge round trip later -- four of
 * them on the create path, since `syncEntryNotes` and `syncTagContextChoices`
 * follow the write.
 *
 * How often that window is hit in real use is **not known**. The 3-in-14
 * figure attached to #267 came from automated runs of
 * `test_a_dictated_answer_survives_the_autosave` with the autosave interval
 * shortened to 1200 ms under offscreen + --disable-gpu; the shipped interval
 * is 30000 ms, so the real rate is certainly far lower. What those runs
 * measured directly is a NULL column 10 s after the insert; that it is
 * *permanent* follows from the reasoning below rather than from the poll.
 *
 * So the generation captured here is load-bearing (#267). Before it existed,
 * `markClean()` ran unconditionally at the end, which meant an edit typed
 * inside that window was:
 *
 *   - not in `entryData`, so it was never written;
 *   - erased from `isDirty`, so the next autosave tick had nothing to do;
 *   - announced as "Saved at 14:32" by the indicator; and
 *   - invisible to the `beforeunload` guard, so closing the page warned about
 *     nothing and the text was gone for good.
 *
 * Leaving the form dirty is the whole fix: the next tick saves the newer
 * text, and until it does every surface that reads `isDirty` tells the truth.
 * On a path with no next tick -- navigating away -- see `saveBeforeLeaving`.
 */
async function saveEntryAsDraft(silent = false, { studentSave = false } = {}) {
    // #831 Wave 2: one save at a time. Before this guard an autosave tick and
    // a Save & Next that both started with currentEntry === null both called
    // createQuestionEntry, and the session gained a duplicate. Waiting here,
    // BEFORE anything reads currentEntry, means the second save sees the
    // entry the first one made and updates it.
    let waited = false;
    while (EntryState.saveInFlight) {
        waited = true;
        try { await EntryState.saveInFlight; } catch (e) { /* reported by its own caller */ }
    }
    // A silent save that WAITED and finds nothing left to write stops: the
    // save it waited for wrote the form, which may since have moved to a new
    // slot, and saving that clean, empty form would create an entry nobody
    // asked for. Only after a wait. The student's own Save still finishes
    // the review of an assistant's entry the save it waited for wrote
    // (#1117 Wave 3), because that entry is the one on screen.
    if (waited && silent && !EntryState.isDirty) {
        if (studentSave) await finishAssistantReviewOfCurrentEntry();
        return null;
    }
    const run = saveEntryAsDraftNow(silent, studentSave);
    EntryState.saveInFlight = run;
    try {
        return await run;
    } finally {
        if (EntryState.saveInFlight === run) EntryState.saveInFlight = null;
    }
}

/**
 * `studentSave` is true for the student's own press -- Save & Next, Save as
 * Draft, Got it right -- and false for the autosave and the save on leaving.
 * Only a student save finishes the review of an entry an assistant made
 * (#1117 decision 4): an autosave writes their typing and leaves the entry a
 * draft to go through (decision 5).
 */
async function saveEntryAsDraftNow(silent, studentSave = false) {
    const data = collectFormData();
    // Snapshot the form and the edit counter in the same synchronous block.
    // Anything the student types from here on is not in `data`.
    const savedGeneration = EntryState.editGeneration;

    if (!silent) {
        updateAutoSaveIndicator('saving');
    }
    
    try {
        const entryData = {
            review_session_id: EntryState.sessionId,
            question_id: data.questionId || null,
            user_answer: data.userAnswer || '',
            correct_answer: data.correctAnswer || '',
            perceived_difficulty: data.perceivedDifficulty,
            time_spent_seconds: data.timeSpent,
            reflection: data.reflection || null,
            explanation: data.explanation || null,
            notes: data.notes || null,
            // Rich text JSON for round-trip editing
            reflection_json: data.reflection_json || null,
            explanation_json: data.explanation_json || null,
            notes_json: data.notes_json || null,
            primary_subject_ids: data.primarySubjects.map(s => s.id),
            secondary_subject_ids: data.secondarySubjects.map(s => s.id),
            tag_ids: data.tags.map(t => t.id),
            // #831 Wave 2. Sent only in a new session, where the Result
            // control exists; is_draft stays derived by the backend (#462).
            ...(isLoggedSession() ? { is_correct: !!data.isCorrect } : {})
        };
        
        let result;
        if (EntryState.currentEntry && EntryState.currentEntry.id) {
            // Update existing entry
            result = await api.updateQuestionEntry(EntryState.currentEntry.id, entryData);
            if (window.eventBus) eventBus.emit('entry:saved', { id: EntryState.currentEntry.id, action: 'update' });
        } else {
            // Create new entry
            result = await api.createQuestionEntry(entryData);
            EntryState.currentEntry = result;
            if (window.eventBus) eventBus.emit('entry:saved', { id: result.id, action: 'create' });

            // Update media upload with new entry ID
            if (EntryState.mediaUpload && result.id) {
                EntryState.mediaUpload.setEntryId(result.id);
            }
        }

        // Sync entry notes to database
        const entryId = EntryState.currentEntry?.id || result?.id;
        if (entryId) {
            await syncEntryNotes(entryId);
            // Push per-subject parent-context choices for any
            // multi-parent primary subjects (Tag context pill, §7.3).
            // Runs after primary_subject_ids land via the create/update
            // call above so the entry_subject_mappings rows exist.
            await syncTagContextChoices(entryId);
            // #1117 Wave 3: the student's own Save of an entry the
            // assistant made ends its review. Never an autosave.
            if (studentSave) await finishAssistantReviewOfCurrentEntry();
        }

        if (EntryState.editGeneration === savedGeneration) {
            markClean();
        } else {
            // The student edited the form while this write was in flight. The
            // write itself succeeded, so the save time is real -- but the form
            // is NOT clean, and saying so is what #267 was. Leave `isDirty`
            // set so the next tick writes the newer text, and leave the
            // indicator reading "Unsaved changes" rather than a time that
            // describes a version the student can no longer see.
            EntryState.lastSaveTime = new Date();
            updateAutoSaveIndicator('unsaved');
        }

        if (!silent) {
            Toast.success('Draft Saved', 'Your entry has been saved as a draft.');
        }
        
        // Reload entries to update navigation
        await loadSessionEntries();
        renderEntryNavigation(false);
        // A saved change to a field the assistant filled means its Undo can
        // no longer work (the store compares the entry with what the
        // assistant left); re-read the marks so no bubble offers it (#174).
        if (EntryState.assistantMarks.length) refreshAssistantMarks();

        return result;
    } catch (error) {
        console.error('Error saving draft:', error);
        if (!silent) {
            Toast.error('Save Failed', error.message || 'Could not save the draft.');
        }
        throw error;
    }
}

async function saveEntryAndNext() {
    const data = collectFormData();

    // Validate required fields
    if (!validateForm()) {
        // Check if specifically images need subjects
        if (EntryState.mediaUpload?.hasUnassignedMedia()) {
            const unassigned = EntryState.mediaUpload.getUnassignedMedia();
            Toast.warning('Images Need Subjects', `${unassigned.length} image(s) need subject assignments. Click "Edit Subjects" on the image thumbnail.`);
        } else {
            Toast.warning('Incomplete Entry', 'Please fill in all required fields.');
        }
        return;
    }
    
    const saveBtn = document.getElementById('btn-save-next');
    const totalEntries = getEntrySlotCount();
    const currentIndex = EntryState.currentEntryIndex;
    const isLastEntry = currentIndex >= totalEntries - 1;
    
    if (saveBtn) {
        saveBtn.disabled = true;
        saveBtn.innerHTML = '<span class="spinner spinner-sm"></span> Saving...';
    }
    
    try {
        await saveEntryAsDraft(true, { studentSave: true });

        // Reload session to get updated completion status
        await loadSessionEntries();

        if (isLoggedSession()) {
            // #831 Wave 2: a new session never completes here. Its open slot
            // is always there, so this always moves on; Finish session is
            // the only way it completes.
            Toast.success('Entry Saved', 'Moving to next entry...');
            await navigateToNextEntry();
            return;
        }
        
        // Count completed entries (non-draft entries)
        const completedCount = EntryState.entries.filter(e => !e.is_draft).length;
        // A session is Complete only when no slot is unfinished (#714): a
        // draft is a mistake still to finish (#12), and the last slot is not
        // the end of the work while an earlier one is a draft.
        const unfinished = firstUnfinishedSlot(totalEntries);

        if (unfinished === -1 && EntryState.completionShown) {
            // #879: already complete, or already celebrated in this visit.
            // Save and move on; opening the dialog on every press trapped a
            // student reviewing a finished session, with Done as the only
            // way out.
            if (isLastEntry) {
                Toast.success('Entry Saved', 'This is the last entry of the session.');
            } else {
                Toast.success('Entry Saved', 'Moving to next entry...');
                await navigateToNextEntry();
            }
        } else if (unfinished === -1) {
            EntryState.completionShown = true;
            // Update session status to completed
            try {
                await api.updateReviewSession(EntryState.sessionId, {
                    session_status: 'completed',
                    entries_completed: completedCount
                });
            } catch (updateError) {
                console.warn('Could not update session status:', updateError);
            }
            
            Toast.success('Session Complete!', 'All entries have been saved.');
            showSessionComplete();
        } else if (isLastEntry) {
            // A draft again: finishing it is a new completion worth showing.
            EntryState.completionShown = false;
            const left = unfinishedSlotCount(totalEntries);
            Toast.info('Entries still to finish',
                `${left} entr${left === 1 ? 'y is' : 'ies are'} not finished yet. `
                + 'Opening the first one.');
            await navigateToEntry(unfinished);
        } else {
            EntryState.completionShown = false;
            Toast.success('Entry Saved', 'Moving to next entry...');
            // Move to next entry
            await navigateToNextEntry();
        }
        
    } catch (error) {
        console.error('Error saving entry:', error);
        Toast.error('Save Failed', error.message || 'Could not save the entry.');
    } finally {
        if (saveBtn) {
            saveBtn.disabled = false;
            validateForm(); // This will set the correct button text
        }
    }
}

// =========================================================================
// Entry Navigation
// =========================================================================

async function loadSessionEntries() {
    try {
        const entries = await api.getSessionEntries(EntryState.sessionId);
        EntryState.entries = entries || [];
    } catch (error) {
        console.error('Error loading session entries:', error);
        EntryState.entries = [];
    }
}

/**
 * Number of entry slots the header, the pager and the Save & Next bounds all
 * share. The session's declared incorrect count is only an estimate; a student
 * who logs one more mistake than first counted must still see and reach that
 * entry, so widen the count to cover every entry that exists. Entries are keyed
 * by entry_order (MAX+1 on insert, never renumbered), so use the highest order
 * rather than the array length or a stray high slot becomes unreachable.
 */
function getEntrySlotCount() {
    if (isLoggedSession()) {
        // #831 Wave 2: every logged entry, plus the open slot after them,
        // which is always there. No declared count to reach.
        return (EntryState.entries || []).length + 1;
    }
    const declared = EntryState.session?.total_incorrect || 0;
    const highestOrder = (EntryState.entries || []).reduce(
        (max, e) => Math.max(max, e.entry_order || 0), 0);
    return Math.max(declared, highestOrder);
}

function renderEntryNavigation(shouldScroll = true) {
    const dotsContainer = document.getElementById('entry-dots');
    const prevBtn = document.getElementById('btn-prev-entry');
    const nextBtn = document.getElementById('btn-next-entry');
    const counter = document.getElementById('entry-counter');
    const saveNextBtn = document.getElementById('btn-save-next');
    
    if (!dotsContainer) return;
    
    const totalEntries = getEntrySlotCount();
    const currentIndex = EntryState.currentEntryIndex;
    const isLastEntry = totalEntries > 0 && currentIndex >= totalEntries - 1;
    
    // Update counter
    if (counter) {
        if (isLoggedSession()) {
            renderLoggedCounter(counter, currentIndex);
        } else {
            counter.textContent = `Entry ${currentIndex + 1} of ${totalEntries}`;
        }
    }

    // Update navigation buttons
    if (prevBtn) {
        prevBtn.disabled = currentIndex <= 0;
    }
    if (nextBtn) {
        nextBtn.disabled = isLoggedSession() ? currentIndex >= totalEntries - 1 : isLastEntry;
    }
    
    // Update Save & Next button text for last entry (only if button is enabled)
    // Note: validateForm() handles the disabled state and text when form is invalid
    if (saveNextBtn && !saveNextBtn.disabled) {
        if (isLastEntry && !isLoggedSession()) {
            saveNextBtn.textContent = 'Complete Review ✓';
            saveNextBtn.classList.add('btn-complete');
        } else {
            saveNextBtn.textContent = 'Save & Next →';
            saveNextBtn.classList.remove('btn-complete');
        }
    }
    
    // Render all dots (scrollable container handles overflow)
    let dots = [];

    for (let i = 0; i < totalEntries; i++) {
        const entry = entryAtSlot(i);
        let dotClass = 'entry-dot';

        if (i === currentIndex) {
            dotClass += ' current';
        } else if (entry) {
            // #831 Wave 2: a correct answer is a ring with a check, so the
            // state is not told by colour alone. Filled green stays a
            // finished mistake and amber a draft.
            dotClass += entry.is_correct ? ' correct' : (entry.is_draft ? ' draft' : ' complete');
            // A correct draft (no primary subject) keeps its check and turns
            // amber, so it no longer looks finished (2026-11-27).
            if (entry.is_correct && entry.is_draft) dotClass += ' draft';
        }
        if (i === currentIndex && entry && entry.is_correct) dotClass += ' correct';

        // #304/#306: a real <button>, not a <div onclick>. The div was
        // unreachable by keyboard (31 of 31 dots on the audited session) and
        // 12x12 px, half the 24x24 WCAG 2.2 AA target. The button carries
        // the 24 px hit area and the name; the coloured dot stays a 12 px
        // <span> keeping the `entry-dot` class, so neither the look nor the
        // existing `.entry-dot.current` lookups change.
        const isCurrent = i === currentIndex;
        // #1030: one Tab stop. The current dot is the row's stop and the
        // arrow keys move between the rest (handleEntryDotsKey).
        dots.push(
            `<button type="button" class="entry-dot-btn" data-index="${i}"`
            + ` data-testid="entry-form-nav-dot-${i}"`
            + ` onclick="navigateToEntry(${i})"`
            + ` tabindex="${isCurrent ? 0 : -1}"`
            + (isCurrent ? ' aria-current="true"' : '')
            + ` aria-label="Go to entry ${i + 1} of ${totalEntries}${entryDotState(entry)}"`
            + ` title="Entry ${i + 1}">`
            + `<span class="${dotClass}" aria-hidden="true"></span>`
            + `</button>`);
    }

    // The rebuild below destroys the focused button. A student moving with
    // the arrow keys (or who pressed a dot) must not be dropped to <body>,
    // so the intent is read before and the current dot focused after.
    const refocus = EntryState.refocusDotAfterRender
        || dotsContainer.contains(document.activeElement);
    EntryState.refocusDotAfterRender = false;

    dotsContainer.innerHTML = dots.join('');

    if (refocus) {
        const current = dotsContainer.querySelector('[aria-current="true"]');
        if (current) current.focus({ preventScroll: true });
    }

    // Scroll current dot into view if container is scrollable
    if (shouldScroll) {
        const currentDot = dotsContainer.querySelector('.entry-dot.current');
        if (currentDot) {
            currentDot.scrollIntoView({ behavior: 'smooth', block: 'nearest', inline: 'center' });
        }
    }
}

/**
 * Save on the way out, and answer whether the form is safe to leave (#267).
 *
 * `saveEntryAsDraft` leaves `isDirty` set when an edit landed inside its await
 * window. On the autosave path the next tick picks that up; on a *leaving*
 * path there is no next tick — `isNavigating` suppresses it, and the form is
 * about to be replaced or the page unloaded — so the caller has to ask.
 *
 * **Dictation is what makes this reachable without the student typing.** A
 * transcript inserts itself asynchronously and calls `markDirty()` on its own
 * (see `dictation.js`), so it can land after Next was clicked and "save"
 * chosen in the modal, with the student's hands nowhere near the keyboard.
 * That is the same failure as #267 and was found by reading this path rather
 * than by hitting it.
 *
 * One retry, not a loop: the window is a save wide, so a second consecutive
 * overtake is not something a person or a transcript can produce on purpose,
 * and an unbounded loop is a worse failure than the one it would be chasing.
 * Still dirty after that and the answer is simply no — the caller stays put,
 * which loses nothing.
 */
async function saveBeforeLeaving() {
    await saveEntryAsDraft();
    if (EntryState.isDirty) {
        await saveEntryAsDraft();
    }
    return !EntryState.isDirty;
}

async function navigateToEntry(index) {
    EntryState.isNavigating = true;
    try {
        if (EntryState.isDirty) {
            const shouldSave = await showUnsavedChangesModal();
            if (shouldSave === 'cancel') return;
            if (shouldSave === 'save') {
                // Not a bare save: leaving replaces the form, and anything
                // that arrived while the save was in flight would go with it.
                if (!await saveBeforeLeaving()) {
                    Toast.warning('Still Unsaved',
                        'A change arrived while saving. You are still on this '
                        + 'entry — try again in a moment.');
                    return;
                }
            }
        }

        EntryState.currentEntryIndex = index;

        // The entry in this slot, if any (entryAtSlot: by entry_order in an
        // older session, by position in a new one).
        const existingEntry = entryAtSlot(index);

        if (existingEntry) {
            await loadExistingEntry(existingEntry.id);
        } else {
            resetFormForNewEntry();
        }

        renderEntryNavigation();
        markClean();
    } finally {
        EntryState.isNavigating = false;
    }
}

/**
 * The first slot whose entry is a draft or does not exist yet, or -1 when
 * every slot holds a finished entry (#714). The same "first unfinished"
 * reading Continue uses on load. entry_order is 1-indexed.
 */
function firstUnfinishedSlot(totalEntries) {
    for (let i = 0; i < totalEntries; i++) {
        const entry = entryAtSlot(i);
        // A new session's open slot is not unfinished work: it is where the
        // next question goes (#831 Wave 2). Only its drafts are.
        if (!entry && isLoggedSession()) continue;
        if (!entry || entry.is_draft) return i;
    }
    return -1;
}

function unfinishedSlotCount(totalEntries) {
    let n = 0;
    for (let i = 0; i < totalEntries; i++) {
        const entry = entryAtSlot(i);
        if (!entry && isLoggedSession()) continue;
        if (!entry || entry.is_draft) n += 1;
    }
    return n;
}

async function navigateToNextEntry() {
    const nextIndex = EntryState.currentEntryIndex + 1;
    const totalEntries = getEntrySlotCount();
    
    if (nextIndex < totalEntries) {
        await navigateToEntry(nextIndex);
    }
    // Note: Session completion is now handled in saveEntryAndNext()
    // This function is only called for navigation, not completion
}

async function navigateToPrevEntry() {
    const prevIndex = EntryState.currentEntryIndex - 1;
    if (prevIndex >= 0) {
        await navigateToEntry(prevIndex);
    }
}

// =========================================================================
// Form Population
// =========================================================================

async function loadExistingEntry(entryId) {
    try {
        const entry = await api.getQuestionEntry(entryId);
        console.log('[LOAD] Entry loaded from API:', {
            id: entry.id,
            has_reflection: !!entry.reflection,
            has_reflection_json: !!entry.reflection_json,
            has_explanation: !!entry.explanation,
            has_explanation_json: !!entry.explanation_json,
            has_notes: !!entry.notes,
            has_notes_json: !!entry.notes_json
        });
        if (entry.explanation_json) {
            console.log('[LOAD] explanation_json preview:', entry.explanation_json.substring(0, 200));
        }
        EntryState.currentEntry = entry;

        populateFormWithEntry(entry);
        // The assistant's bubbles on this entry (#1117 Wave 3). Not awaited:
        // the form is usable before they are drawn.
        refreshAssistantMarks();

        // Reload media for this entry (MediaUpload component persists across navigations)
        if (EntryState.mediaUpload) {
            await EntryState.mediaUpload.loadMedia(entry.id);
        }
    } catch (error) {
        console.error('Error loading entry:', error);
        Toast.error('Load Failed', 'Could not load the entry.');
    }
}

function populateFormWithEntry(entry) {
    if (!entry) {
        console.error('populateFormWithEntry called with null/undefined entry');
        return;
    }
    // Another entry's bubbles are not this one's; loadExistingEntry() draws
    // this entry's once it is on screen (#1117 Wave 3).
    clearAssistantMarksFromForm();
    
    // Basic fields
    document.getElementById('question-id').value = entry.question_id || '';
    document.getElementById('user-answer').value = entry.user_answer || '';
    document.getElementById('correct-answer').value = entry.correct_answer || '';
    // Programmatic .value fires no input event, so the answer fields would
    // load collapsed to one line regardless of how long the answer is.
    autoGrowTextarea(document.getElementById('user-answer'));
    autoGrowTextarea(document.getElementById('correct-answer'));
    
    // Difficulty
    setDifficultyRating(entry.perceived_difficulty);
    
    // Time spent
    if (entry.time_spent_seconds) {
        const minutes = Math.floor(entry.time_spent_seconds / 60);
        if (minutes > 0 && entry.time_spent_seconds % 60 === 0) {
            document.getElementById('time-spent').value = minutes;
            document.getElementById('time-unit').value = 'minutes';
        } else {
            document.getElementById('time-spent').value = entry.time_spent_seconds;
            document.getElementById('time-unit').value = 'seconds';
        }
    } else {
        document.getElementById('time-spent').value = '';
    }
    
    // Subjects
    EntryState.formData.primarySubjects = (entry.primary_subjects || []).map(s => ({
        id: s.id,
        name: s.name,
        path: s.path || s.name
    }));
    EntryState.formData.secondarySubjects = (entry.secondary_subjects || []).map(s => ({
        id: s.id,
        name: s.name,
        path: s.path || s.name
    }));

    // Round-trip the per-subject parent-context choice — see
    // POLYHIERARCHY_MIGRATION §7.3. Serializer exposes primary_parent_id
    // per subject; populate the formData map AND prime primaryParentSynced
    // so the next save doesn't re-write the same value.
    EntryState.formData.primaryParentChoices = {};
    EntryState.primaryParentSynced = {};
    (entry.primary_subjects || []).forEach(s => {
        if (s.primary_parent_id !== undefined && s.primary_parent_id !== null) {
            EntryState.formData.primaryParentChoices[s.id] = s.primary_parent_id;
            EntryState.primaryParentSynced[s.id] = s.primary_parent_id;
        } else {
            EntryState.primaryParentSynced[s.id] = null;
        }
    });

    dimensionNoticeArriving = true;
    renderSubjectChips('primary-subjects-chips', EntryState.formData.primarySubjects, 'primary');
    renderSubjectChips('secondary-subjects-chips', EntryState.formData.secondarySubjects, 'secondary');
    
    // Tags
    EntryState.formData.tags = (entry.tags || []).map(t => ({
        id: t.id,
        name: t.tag_name || t.name,
        color: t.color_hex || t.color || '#6B7280',
        // Join definition from the loaded tag hierarchy for chip tooltips
        description: t.description || getTagDescriptionById(t.id)
    }));
    renderTagHierarchy();
    renderTagChips();
    
    // Reflection - load into rich text editor
    if (EntryState.reflectionEditor) {
        console.log('[POPULATE] Loading reflection - json available:', !!entry.reflection_json, 'html available:', !!entry.reflection);
        if (entry.reflection_json) {
            try {
                const parsed = JSON.parse(entry.reflection_json);
                console.log('[POPULATE] Parsed reflection_json:', parsed);
                EntryState.reflectionEditor.setContent(parsed);
            } catch (e) {
                console.warn('Failed to parse reflection_json, falling back to HTML:', e);
                EntryState.reflectionEditor.setContent(entry.reflection || '');
            }
        } else if (entry.reflection) {
            console.log('[POPULATE] Using reflection HTML fallback');
            EntryState.reflectionEditor.setContent(entry.reflection);
        } else {
            console.log('[POPULATE] No reflection content, clearing editor');
            EntryState.reflectionEditor.clear();
        }
    }

    // Explanation - load into rich text editor
    if (EntryState.explanationEditor) {
        console.log('[POPULATE] Loading explanation - json available:', !!entry.explanation_json, 'html available:', !!entry.explanation);
        if (entry.explanation_json) {
            try {
                const parsed = JSON.parse(entry.explanation_json);
                console.log('[POPULATE] Parsed explanation_json:', parsed);
                EntryState.explanationEditor.setContent(parsed);
            } catch (e) {
                console.warn('Failed to parse explanation_json, falling back to HTML:', e);
                EntryState.explanationEditor.setContent(entry.explanation || '');
            }
        } else if (entry.explanation) {
            console.log('[POPULATE] Using explanation HTML fallback');
            EntryState.explanationEditor.setContent(entry.explanation);
        } else {
            console.log('[POPULATE] No explanation content, clearing editor');
            EntryState.explanationEditor.clear();
        }
    }

    // Notes - load from notes_list (multi-note system)
    clearAllNoteCards();
    if (entry.notes_list && entry.notes_list.length > 0) {
        for (const note of entry.notes_list) {
            addNoteCard(note);
        }
    } else if (entry.notes && entry.notes.trim()) {
        // Legacy fallback: single notes field → create one general note card
        addNoteCard({ content_html: entry.notes, content_json: entry.notes_json });
    }

    // Media - don't render here. MediaUpload component isn't initialized yet during
    // initial page load (initMediaUpload runs after loadExistingEntry).
    // initMediaUpload() will call loadMedia() which fetches proper thumbnail/full URLs.
    EntryState.formData.media = entry.media || [];
    syncMediaUploadSubjects();
    syncNoteSubjects();

    // #831 Wave 2: the entry's result, and the labels that go with it.
    setResultChoice(!!entry.is_correct);
    applyResultMode();

    // Update form state
    collectFormData();
    validateForm();

    scheduleRefreshAttachCandidates();
}

function resetFormForNewEntry() {
    clearAssistantMarksFromForm();
    EntryState.currentEntry = null;
    // Last entry's suggestions are not this entry's. The module also
    // discards a result that lands for the wrong entry, but that only covers
    // a pass still running -- this covers a finished list left on screen.
    EntryState.relationProposals?.clear();
    // A fresh entry starts unmarked; the missing-field cue reappears as
    // soon as this one is touched.
    document.getElementById('entry-form')?.classList.remove('show-missing');
    EntryState.formData = {
        questionId: '',
        userAnswer: '',
        correctAnswer: '',
        perceivedDifficulty: null,
        timeSpent: null,
        timeUnit: 'minutes',
        primarySubjects: [],
        secondarySubjects: [],
        tags: [],
        reflection: '',
        explanation: '',
        notes: '',
        reflection_json: null,
        explanation_json: null,
        notes_json: null,
        media: [],
        notesList: [],
        primaryParentChoices: {},
        isCorrect: false
    };
    // Drop the per-subject sync ledger too; a fresh entry has no
    // previously-synced choices to deduplicate against.
    EntryState.primaryParentSynced = {};

    // Clear form fields
    document.getElementById('question-id').value = '';
    document.getElementById('user-answer').value = '';
    document.getElementById('correct-answer').value = '';
    autoGrowTextarea(document.getElementById('user-answer'));
    autoGrowTextarea(document.getElementById('correct-answer'));
    document.getElementById('time-spent').value = '';
    document.getElementById('time-unit').value = 'minutes';

    // Clear rich text editors
    if (EntryState.reflectionEditor) {
        EntryState.reflectionEditor.clear();
    }
    if (EntryState.explanationEditor) {
        EntryState.explanationEditor.clear();
    }
    // Clear multi-note cards
    clearAllNoteCards();

    setDifficultyRating(null);

    renderSubjectChips('primary-subjects-chips', [], 'primary');
    renderSubjectChips('secondary-subjects-chips', [], 'secondary');
    renderTagHierarchy();
    renderTagChips();

    // Clear media upload
    if (EntryState.mediaUpload) {
        EntryState.mediaUpload.clear();
    }

    // #831 Wave 2: a new question starts as a mistake (owner, decision 8).
    setResultChoice(false);
    applyResultMode();

    validateForm();

    scheduleRefreshAttachCandidates();
}

// =========================================================================
// Character Count
// =========================================================================

function updateCharCount(inputId, countId) {
    const input = document.getElementById(inputId);
    const counter = document.getElementById(countId);
    
    if (input && counter) {
        counter.textContent = `${input.value.length} characters`;
    }
}

function initCharacterCounts() {
    // Character counts are no longer needed for rich text editors
    // The editors have their own content change handlers
    // This function is kept for backward compatibility but does nothing now
}

// =========================================================================
// Unsaved Changes Modal
// =========================================================================

function showUnsavedChangesModal() {
    return new Promise((resolve) => {
        Modal.open('unsaved-modal');
        
        const discardBtn = document.getElementById('unsaved-discard');
        const saveBtn = document.getElementById('unsaved-save');
        const cancelBtn = document.getElementById('unsaved-cancel');
        
        const cleanup = () => {
            discardBtn.removeEventListener('click', onDiscard);
            saveBtn.removeEventListener('click', onSave);
            cancelBtn.removeEventListener('click', onCancel);
        };
        
        const onDiscard = () => { cleanup(); Modal.close('unsaved-modal'); resolve('discard'); };
        const onSave = () => { cleanup(); Modal.close('unsaved-modal'); resolve('save'); };
        const onCancel = () => { cleanup(); Modal.close('unsaved-modal'); resolve('cancel'); };
        
        discardBtn.addEventListener('click', onDiscard);
        saveBtn.addEventListener('click', onSave);
        cancelBtn.addEventListener('click', onCancel);
    });
}

// =========================================================================
// Session Complete Modal
// =========================================================================

function showSessionComplete() {
    if (isLoggedSession()) {
        // #831 Wave 2: a new session's own count, right and wrong.
        const message = document.getElementById('complete-message');
        const { total, right, wrong } = loggedCounts();
        if (message) {
            message.textContent = `You logged ${total} question${total === 1 ? '' : 's'}: `
                + `${right} right, ${wrong} wrong.`;
        }
    }
    const countEl = document.getElementById('complete-count');
    if (countEl) {
        countEl.textContent = EntryState.session?.total_incorrect || 0;
    }
    
    Modal.open('complete-modal');
    
    document.getElementById('complete-done').onclick = async () => {
        Modal.close('complete-modal');
        await autoSuspendTimerForNavigation();
        window.location.href = 'index.html';
    };
    
    document.getElementById('complete-review').onclick = async () => {
        Modal.close('complete-modal');
        // Stop the running study timer. Without this, choosing
        // "Review Entries" leaves the timer ticking while the user
        // browses past entries — the bug reported in bugs.md
        // ("Question Review Timer does not stop when user selects the
        // complete review button"). Mirrors the call in the
        // ``complete-done`` handler above.
        await autoSuspendTimerForNavigation();
        // Mark the session as completed in the DB. The save-the-last-
        // entry code path around line 1855 already does this when the
        // modal is reached via the normal flow, but we also flip the
        // status here so other entry points to the modal (and any
        // session that arrived here without going through saveEntry's
        // last-entry branch) leave the session in a coherent state.
        // Only when nothing is unfinished (#714): the modal is reached from
        // a complete session, and this must not complete one that is not.
        // A new session was finished by Finish session already (#831).
        if (!isLoggedSession() && firstUnfinishedSlot(getEntrySlotCount()) === -1) {
            try {
                await api.updateReviewSession(EntryState.sessionId, {
                    session_status: 'completed',
                });
            } catch (updateError) {
                console.warn('Could not update session status:', updateError);
            }
        }
        // Stay on page so the user can review their entries.
    };
}

// =========================================================================
// Back Button Handling
// =========================================================================

async function handleBackButton() {
    if (EntryState.isDirty) {
        const shouldSave = await showUnsavedChangesModal();
        if (shouldSave === 'cancel') return;
        if (shouldSave === 'save') {
            // Same hazard as navigateToEntry, one step worse: this unloads the
            // document, so an edit that arrived inside the save's window has
            // nothing left holding it at all (#267).
            if (!await saveBeforeLeaving()) {
                Toast.warning('Still Unsaved',
                    'A change arrived while saving. You are still on this '
                    + 'entry — try again in a moment.');
                return;
            }
        }
    }

    // Auto-pause timer before navigating away
    await autoSuspendTimerForNavigation();

    // If we came from edit mode (entry detail page), go back to entry detail
    if (EntryState.isEditMode && EntryState.editEntryId) {
        const examId = EntryState.session?.exam_context_id || '';
        window.location.href = `entry_detail.html?id=${EntryState.editEntryId}&exam=${examId}`;
    } else {
        // Otherwise, go back to session setup
        window.location.href = `session_setup.html?exam_id=${EntryState.session?.exam_context_id}`;
    }
}

// =========================================================================
// Form Input Handlers
// =========================================================================

/**
 * Size a textarea to its content.
 *
 * The answer fields start one line tall so a short answer costs one line
 * in the facts header. A long one still has to be fully readable -- the
 * alternative, truncating with the text on hover, hides content the
 * student may want to re-read -- so the field grows instead.
 */
function autoGrowTextarea(el) {
    if (!el) return;
    el.style.height = 'auto';
    el.style.height = el.scrollHeight + 'px';
}

function initFormInputHandlers() {
    // Text inputs that trigger dirty state
    // Note: reflection, explanation, and notes are now rich text editors with their own onChange handlers
    const inputs = [
        'question-id', 'user-answer', 'correct-answer',
        'time-spent'
    ];

    inputs.forEach(id => {
        const el = document.getElementById(id);
        if (el) {
            el.addEventListener('input', () => {
                markDirty();
                validateForm();
            });
        }
    });

    ['user-answer', 'correct-answer'].forEach(id => {
        const el = document.getElementById(id);
        if (!el) return;
        el.addEventListener('input', () => autoGrowTextarea(el));
        autoGrowTextarea(el);
    });

    // Question ID auto-fill lookup on blur
    const questionIdInput = document.getElementById('question-id');
    if (questionIdInput) {
        questionIdInput.addEventListener('blur', handleQuestionIdBlur);
    }

    // Time unit change
    const timeUnit = document.getElementById('time-unit');
    if (timeUnit) {
        timeUnit.addEventListener('change', () => {
            markDirty();
        });
    }
}

// =========================================================================
// Question ID Auto-Fill
// =========================================================================

let autoFillLookupTimeout = null;

/**
 * Handle blur event on question ID field to trigger auto-fill lookup
 */
async function handleQuestionIdBlur(event) {
    const questionId = event.target.value.trim();

    // Don't lookup if empty, no session, or already has data
    if (!questionId || !EntryState.session?.exam_context_id) {
        return;
    }

    // Don't lookup if the current entry already has subjects (editing existing)
    if (EntryState.currentEntry?.id && EntryState.formData.primarySubjects.length > 0) {
        return;
    }

    // Clear previous timeout
    if (autoFillLookupTimeout) {
        clearTimeout(autoFillLookupTimeout);
    }

    // Debounce the lookup
    autoFillLookupTimeout = setTimeout(async () => {
        await lookupQuestionIdForAutofill(questionId);
    }, 300);
}

/**
 * Look up entries with the same question ID and offer auto-fill
 */
async function lookupQuestionIdForAutofill(questionId) {
    try {
        const excludeId = EntryState.currentEntry?.id || -1;
        const entries = await api.getEntriesByQuestionId(
            questionId,
            EntryState.session.exam_context_id,
            excludeId
        );

        if (!entries || entries.length === 0) {
            return;
        }

        // Use the most recent entry as the source
        const sourceEntry = entries[0];

        // Check if source has useful data to auto-fill
        const hasSubjects = (sourceEntry.primary_subjects?.length > 0) ||
                           (sourceEntry.secondary_subjects?.length > 0);
        const hasTags = sourceEntry.tags?.length > 0;

        if (!hasSubjects && !hasTags) {
            return;
        }

        // Show auto-fill prompt
        showAutofillPrompt(sourceEntry, entries.length);

    } catch (error) {
        console.error('Auto-fill lookup failed:', error);
    }
}

/**
 * Show auto-fill prompt to the user
 */
function showAutofillPrompt(sourceEntry, matchCount) {
    // Remove any existing prompt
    hideAutofillPrompt();

    const prompt = document.createElement('div');
    prompt.id = 'autofill-prompt';
    prompt.className = 'autofill-prompt';
    // Testid so a regression scenario can assert the prompt still mounts.
    // Without one this is the only prompt in the form that can vanish
    // silently when its host element changes.
    prompt.dataset.testid = 'entry-form-autofill-prompt';
    prompt.innerHTML = `
        <div class="autofill-prompt-content">
            <div class="autofill-prompt-icon">💡</div>
            <div class="autofill-prompt-text">
                <strong>Auto-fill available</strong>
                <span>Found ${matchCount} previous ${matchCount === 1 ? 'entry' : 'entries'} with this Question ID</span>
            </div>
            <div class="autofill-prompt-actions">
                <button type="button" class="btn btn-sm btn-primary" id="btn-autofill-accept">
                    Apply All Data
                </button>
                <button type="button" class="btn btn-sm btn-ghost" id="btn-autofill-dismiss">
                    Dismiss
                </button>
            </div>
        </div>
    `;

    // Insert after the question-id field. #entry-prompt-host is a stable
    // full-width hook; the .form-group fallback is the historical lookup,
    // which stops resolving once the field leaves that wrapper.
    const promptHost = document.getElementById('entry-prompt-host') ||
                       document.getElementById('question-id')?.closest('.form-group');
    if (promptHost) {
        promptHost.appendChild(prompt);
    }

    // Event listeners
    document.getElementById('btn-autofill-accept')?.addEventListener('click', () => {
        applyAutofillData(sourceEntry);
        hideAutofillPrompt();
    });

    document.getElementById('btn-autofill-dismiss')?.addEventListener('click', () => {
        hideAutofillPrompt();
    });
}

/**
 * Hide auto-fill prompt
 */
function hideAutofillPrompt() {
    const existing = document.getElementById('autofill-prompt');
    if (existing) {
        existing.remove();
    }
}

/**
 * Apply auto-fill data from source entry to current form
 */
function applyAutofillData(sourceEntry) {
    let appliedItems = [];

    // Apply correct answer (only if current field is empty)
    const correctAnswerField = document.getElementById('correct-answer');
    if (sourceEntry.correct_answer && correctAnswerField && !correctAnswerField.value.trim()) {
        correctAnswerField.value = sourceEntry.correct_answer;
        EntryState.formData.correctAnswer = sourceEntry.correct_answer;
        appliedItems.push('correct answer');
    }

    // Apply explanation (only if current editor is empty)
    if (sourceEntry.explanation && EntryState.explanationEditor && EntryState.explanationEditor.isEmpty()) {
        if (sourceEntry.explanation_json) {
            try {
                EntryState.explanationEditor.setContent(JSON.parse(sourceEntry.explanation_json));
            } catch (e) {
                EntryState.explanationEditor.setContent(sourceEntry.explanation);
            }
        } else {
            EntryState.explanationEditor.setContent(sourceEntry.explanation);
        }
        appliedItems.push('explanation');
    }

    // Apply notes (only if current editor is empty)
    if (sourceEntry.notes && EntryState.notesEditor && EntryState.notesEditor.isEmpty()) {
        if (sourceEntry.notes_json) {
            try {
                EntryState.notesEditor.setContent(JSON.parse(sourceEntry.notes_json));
            } catch (e) {
                EntryState.notesEditor.setContent(sourceEntry.notes);
            }
        } else {
            EntryState.notesEditor.setContent(sourceEntry.notes);
        }
        appliedItems.push('notes');
    }

    // Apply primary subjects
    if (sourceEntry.primary_subjects?.length > 0) {
        let addedCount = 0;
        sourceEntry.primary_subjects.forEach(subject => {
            if (!EntryState.formData.primarySubjects.some(s => s.id === subject.id)) {
                addSubjectChip('primary', subject);
                addedCount++;
            }
        });
        if (addedCount > 0) {
            appliedItems.push(`${addedCount} primary subject(s)`);
        }
    }

    // Apply secondary subjects
    if (sourceEntry.secondary_subjects?.length > 0) {
        let addedCount = 0;
        sourceEntry.secondary_subjects.forEach(subject => {
            if (!EntryState.formData.secondarySubjects.some(s => s.id === subject.id)) {
                addSubjectChip('secondary', subject);
                addedCount++;
            }
        });
        if (addedCount > 0) {
            appliedItems.push(`${addedCount} secondary subject(s)`);
        }
    }

    // Apply tags
    if (sourceEntry.tags?.length > 0) {
        let addedCount = 0;
        sourceEntry.tags.forEach(tag => {
            if (!EntryState.formData.tags.some(t => t.id === tag.id)) {
                // Add tag to state and re-render
                EntryState.formData.tags.push({
                    id: tag.id,
                    name: tag.name || tag.tag_name,
                    color: tag.color || tag.color_hex || '#6b7280',
                    description: tag.description || getTagDescriptionById(tag.id)
                });
                addedCount++;
            }
        });
        if (addedCount > 0) {
            renderTagChips();
            appliedItems.push(`${addedCount} tag(s)`);
        }
    }

    if (appliedItems.length > 0) {
        markDirty();
        validateForm();
        Toast.success('Auto-fill Applied', `Added ${appliedItems.join(', ')}`);
    } else {
        Toast.info('No New Data', 'All fields already have values or no data to apply');
    }
}

// =========================================================================
// Rich Text Editors
// =========================================================================

/**
 * Re-run validation once a rich text editor can answer for itself.
 *
 * TinyMCE initialises asynchronously, so both editors exist as objects
 * long before they hold anything. validateForm() asks them
 * `isEmpty()`, which is true for an editor whose `init` event has not
 * fired -- and `populateFormWithEntry` only queues a loaded entry's HTML
 * into the editor's pending-content slot. Without this callback the
 * verdict computed during load is the last word, so reopening a complete
 * entry left the footer reading "Draft - missing required fields" and
 * Save & Next disabled until the student typed something (#32).
 *
 * Deliberately not markDirty(): loading an entry is not an edit, and
 * flagging it would arm the autosave and the missing-field marks.
 */
function handleEditorReady() {
    validateForm();
}

function initRichTextEditors() {
    // Check if RichEditor class is available
    if (typeof window.RichEditor === 'undefined') {
        console.warn('RichEditor component not loaded, falling back to textareas');
        return;
    }

    console.log('Initializing rich text editors...');

    // Initialize explanation editor
    const explanationContainer = document.getElementById('explanation-editor');
    if (explanationContainer) {
        EntryState.explanationEditor = new RichEditor('#explanation-editor', {
            // Also required, but written after the reflection and
            // re-read less often, so it gets less of the page.
            height: 260,
            placeholder: 'Explain the reasoning behind the correct answer. What concept or rule makes this the right choice?',
            onChange: () => {
                markDirty();
                validateForm();
            },
            // TinyMCE's own input event: the student typing, never the
            // load's setContent (#1117 decision 3).
            onInput: () => assistantFieldEdited('explanation'),
            onReady: handleEditorReady
        });
        console.log('Explanation editor initialized');
    }

    // Initialize reflection editor
    const reflectionContainer = document.getElementById('reflection-editor');
    if (reflectionContainer) {
        EntryState.reflectionEditor = new RichEditor('#reflection-editor', {
            // The largest element on the page. This is the point of the
            // tool, so the layout should look like what it is for.
            height: 420,
            placeholder: 'Reflect on your thought process. What led you to choose the wrong answer? What did you miss or misunderstand?',
            onChange: () => {
                markDirty();
                validateForm();
            },
            onInput: () => assistantFieldEdited('reflection'),
            onReady: handleEditorReady
        });
        console.log('Reflection editor initialized');
    }

    // Initialize "Add Note" button
    const addNoteBtn = document.getElementById('btn-add-note');
    if (addNoteBtn) {
        addNoteBtn.addEventListener('click', () => addNoteCard());
    }

    initDictation();
    initRelationProposals();

    console.log('Rich text editors initialized');
}

/**
 * Put a microphone beside each of the two writing fields (#59).
 *
 * One component, two instances, one microphone -- `dictation.js` holds the
 * lock and every message; this is only the wiring. Attaching is DOM work and
 * happens here, beside the editors it decorates; the bridge call that reads
 * the engine / model / microphone states is made from inside
 * initializeEntryPage()'s try by refreshDictation().
 *
 * `getContext()` reads EntryState at CALL time rather than closing over it.
 * The whole staleness problem is that the form changes under a running
 * transcription, so a captured entry id would be the one thing that must
 * never be captured.
 *
 * `onInserted` is markDirty() + validateForm(), called explicitly and
 * unconditionally. A programmatic insertContent() may not reach the editor's
 * own onChange -- and if it does not, isDirty stays false, the 30-second
 * autosave skips the entry, and the student loses a transcript with no
 * error anywhere. Calling them twice is harmless; zero times is silent data
 * loss (§3.5, and #114's failure class exactly).
 */
function initDictation() {
    if (typeof window.attachDictation !== 'function') {
        console.warn('dictation.js not loaded; the entry form has no microphone');
        return;
    }

    const context = () => ({
        // null until the first save, which is not the same as "a different
        // entry" -- dictation.js pairs it with the index for that reason.
        entry_id: EntryState.currentEntry?.id ?? null,
        entry_index: EntryState.currentEntryIndex,
        subject_ids: [
            ...EntryState.formData.primarySubjects.map(s => s.id),
            ...EntryState.formData.secondarySubjects.map(s => s.id)
        ],
        exam_context_id: EntryState.session?.exam_context_id ?? null
    });

    // A transcript the student dictated is their edit of that field.
    const applied = (fieldKey) => {
        markDirty();
        validateForm();
        if (fieldKey) assistantFieldEdited(fieldKey);
    };

    // dictation.js writes every outcome to the field's own role="status"
    // line just before it calls this, so the toast paints and stays silent
    // (#417): announcing it too would speak each failure twice, and an error
    // through the assertive region would cut the polite line off.
    const notify = (level, title, message) => {
        WimiToast.show({ type: level, title, message, announce: false });
    };

    EntryState.dictation = [
        ['reflection', EntryState.reflectionEditor, 'reflection-dictation',
            'Why did you get this wrong?'],
        ['explanation', EntryState.explanationEditor, 'explanation-dictation',
            'Why is the correct answer correct?']
    ].map(([fieldKey, editor, mountId, label]) => {
        const mountEl = document.getElementById(mountId);
        if (!editor || !mountEl) return null;
        return window.attachDictation({
            editor, mountEl, fieldKey, label,
            getContext: context,
            onInserted: () => applied(fieldKey),
            notify
        });
    }).filter(Boolean);
}

/**
 * Put relation proposals under the explanation (#60).
 *
 * `relation_proposals.js` holds the button, the poll loop, the cards and
 * every message; this is only the wiring, and it is deliberately the same
 * shape as initDictation() above.
 *
 * **`getContext()` reads EntryState at CALL time**, and that is the whole
 * point rather than a style choice. A pass takes up to several seconds, and
 * in that window the student may save, move to the next entry or reset the
 * form -- so a captured entry id is the one thing that must never be
 * captured. The module pairs the id with a token and discards a result that
 * comes back for a different entry (#59 §3.5, the same race).
 *
 * `has_explanation` is read from the editor rather than from formData,
 * because formData is only refreshed on collect: a student who has just
 * typed their explanation and not yet triggered a save would otherwise be
 * told to write one.
 */
function initRelationProposals() {
    if (typeof window.attachRelationProposals !== 'function') {
        console.warn('relation_proposals.js not loaded; the entry form has '
            + 'no relation suggestions');
        return;
    }
    const mountEl = document.getElementById('explanation-relations');
    if (!mountEl) return;

    EntryState.relationProposals = window.attachRelationProposals({
        mountEl,
        getContext: () => ({
            // null until the first save. The module hides its button rather
            // than offering one that cannot work (#174).
            entry_id: EntryState.currentEntry?.id ?? null,
            has_explanation: hasExplanationText()
        }),
        // Painted, never spoken (#417, owner 2026-11-11): the proposals'
        // own status region (#397) announces every one of these outcomes,
        // and announcing the toast as well would say each of them twice.
        notify: (level, title, message) => {
            WimiToast.show({ type: level, title, message, announce: false });
        }
    });
}

/** Whether the explanation editor currently holds any prose.

 * Tags do not count: an editor left with `<p><br></p>` is empty, and the
 * bridge would answer `no_explanation` for it anyway.
 */
function hasExplanationText() {
    const editor = EntryState.explanationEditor;
    if (!editor || typeof editor.getContent !== 'function') return false;
    try {
        const content = editor.getContent();
        const html = (content && content.html) || '';
        return html.replace(/<[^>]*>/g, '').replace(/&nbsp;/g, ' ').trim().length > 0;
    } catch (e) {
        return false;
    }
}

/**
 * Read the three speech states and park each button on a resting state.
 *
 * Fire and forget on purpose: getSttStatus() hashes the model file to decide
 * whether it is the one the pin table names, and the form must not wait on
 * that. A failure is rendered on the button's own status line -- neither
 * writing field is ever disabled by a microphone problem (§7).
 */
function refreshDictation() {
    (EntryState.dictation || []).forEach(controller => {
        controller.refresh().catch(error => {
            console.warn('Could not read the speech status:', error);
        });
    });
}

// =========================================================================
// Multi-Note Card Management (Phase 9)
// =========================================================================

function addNoteCard(noteData = null) {
    const container = document.getElementById('notes-list-container');
    if (!container) return;

    const tempId = 'note-' + (++EntryState.noteIdCounter);
    const noteId = noteData?.id || null;
    const linkedSubjectIds = noteData?.linked_subject_ids || [];

    // Create card DOM
    const card = document.createElement('div');
    card.className = 'note-card';
    card.dataset.tempId = tempId;
    card.dataset.testid = `entry-form-note-card-${tempId}`;

    const header = document.createElement('div');
    header.className = 'note-card-header';

    const subjectChips = document.createElement('div');
    subjectChips.className = 'note-card-subjects';
    subjectChips.dataset.tempId = tempId;
    header.appendChild(subjectChips);

    const actions = document.createElement('div');
    actions.className = 'note-card-actions';

    const subjectBtn = document.createElement('button');
    subjectBtn.type = 'button';
    subjectBtn.className = 'btn btn-text btn-xs';
    subjectBtn.textContent = 'Subjects';
    subjectBtn.title = 'Assign subjects to this note';
    subjectBtn.dataset.testid = `entry-form-note-card-${tempId}-subject-button`;
    subjectBtn.addEventListener('click', () => editNoteSubjects(tempId));
    actions.appendChild(subjectBtn);

    const clearBtn = document.createElement('button');
    clearBtn.type = 'button';
    clearBtn.className = 'btn btn-text btn-xs';
    clearBtn.textContent = 'Clear';
    clearBtn.title = 'Clear note content';
    clearBtn.dataset.testid = `entry-form-note-card-${tempId}-clear-button`;
    clearBtn.addEventListener('click', () => clearNote(tempId));
    actions.appendChild(clearBtn);

    const deleteBtn = document.createElement('button');
    deleteBtn.type = 'button';
    deleteBtn.className = 'btn btn-text btn-xs btn-danger-text';
    deleteBtn.textContent = 'Delete';
    deleteBtn.title = 'Delete this note';
    deleteBtn.dataset.testid = `entry-form-note-card-${tempId}-delete-button`;
    // The tour's Delete step (#682) covers both branches of deleteNote(), a
    // note this entry alone uses and one shared with others.
    deleteBtn.dataset.tourAnchor = 'entry-form-note-delete';
    deleteBtn.addEventListener('click', () => deleteNote(tempId));
    actions.appendChild(deleteBtn);

    header.appendChild(actions);
    card.appendChild(header);

    const editorDiv = document.createElement('div');
    editorDiv.className = 'rich-editor-container';
    editorDiv.id = `editor-${tempId}`;
    editorDiv.dataset.testid = `entry-form-note-card-${tempId}-editor`;
    card.appendChild(editorDiv);

    container.appendChild(card);

    // Create RichEditor instance
    const editor = new RichEditor(`#editor-${tempId}`, {
        placeholder: 'Write your note here...',
        onChange: () => {
            markDirty();
        }
    });

    // Load content if provided. content_html is canonical: TinyMCE saves
    // HTML only, so a note that predates the Quill -> TinyMCE switch keeps
    // its Quill Delta in content_json (m001 copied notes_json there, and
    // update_entry_note skips a null content_json) while content_html moves
    // on with every edit. Loading the Delta first replayed the pre-edit text
    // and dropped anything Quill could not express, such as tables (#18).
    // The Delta is only a fallback for rows that never had HTML.
    if (noteData) {
        if (noteData.content_html && noteData.content_html.trim()) {
            editor.setContent(noteData.content_html);
        } else if (noteData.content_json) {
            try {
                const parsed = typeof noteData.content_json === 'string'
                    ? JSON.parse(noteData.content_json) : noteData.content_json;
                editor.setContent(parsed);
            } catch (e) {
                editor.setContent(noteData.content_html || '');
            }
        }
    }

    // Track in state. attachmentCount comes from the serializer
    // (entry_note_attachments junction); used by deleteNote() to decide
    // between the simple hard-delete path and the detach-vs-delete modal.
    EntryState.noteEditors.push({
        id: noteId,
        tempId: tempId,
        editor: editor,
        linkedSubjectIds: [...linkedSubjectIds],
        attachmentCount: typeof noteData?.attachment_count === 'number' ? noteData.attachment_count : 1
    });

    renderNoteSubjectChips(tempId, linkedSubjectIds);
    markDirty();
}

function renderNoteSubjectChips(tempId, linkedSubjectIds) {
    const container = document.querySelector(`.note-card-subjects[data-temp-id="${tempId}"]`);
    if (!container) return;

    container.innerHTML = '';
    if (!linkedSubjectIds || linkedSubjectIds.length === 0) {
        const badge = document.createElement('span');
        badge.className = 'note-general-badge';
        badge.textContent = 'General';
        container.appendChild(badge);
        return;
    }

    // Look up names from entry subjects first, then full hierarchy
    const entrySubjects = [
        ...EntryState.formData.primarySubjects,
        ...EntryState.formData.secondarySubjects
    ];

    for (const subId of linkedSubjectIds) {
        let subject = entrySubjects.find(s => s.id === subId);
        if (!subject) {
            subject = EntryState.subjects.find(s => s.id === subId);
        }
        const chip = document.createElement('span');
        chip.className = 'note-subject-chip';
        chip.textContent = subject ? subject.name : `Subject #${subId}`;
        chip.dataset.testid = `entry-form-note-card-${tempId}-subject-chip-${subId}`;
        container.appendChild(chip);
    }
}

function editNoteSubjects(tempId) {
    const noteEntry = EntryState.noteEditors.find(ne => ne.tempId === tempId);
    if (!noteEntry) return;

    const noteIndex = EntryState.noteEditors.indexOf(noteEntry) + 1;
    openNoteSubjectChooser({
        title: `Note ${noteIndex} \u2014 Assign Subjects`,
        currentIds: noteEntry.linkedSubjectIds || []
    }).then((ids) => {
        if (ids === null) return;
        noteEntry.linkedSubjectIds = ids;
        renderNoteSubjectChips(tempId, noteEntry.linkedSubjectIds);
        markDirty();
    });
}

/**
 * The subject-choosing modal the note cards use, as a function any caller
 * can await (#848 Wave 2a). The Quick note dialog (`quick_note.js`) reaches it
 * through its `chooseSubjects` option rather than owning a copy, so the two
 * cannot drift.
 *
 * Checkboxes for the entry's own subjects, a search over every subject in the
 * exam underneath. Resolves to the chosen ids on Save and to `null` on Cancel
 * or a backdrop click, so a caller can tell "nothing chosen" from "chose
 * nothing".
 *
 * @param {{title?: string, currentIds?: number[]}} options
 * @returns {Promise<number[]|null>}
 */
function openNoteSubjectChooser(options = {}) {
    const currentLinkedIds = Array.isArray(options.currentIds) ? options.currentIds : [];
    const dialogTitle = options.title || 'Assign Subjects';

    const entrySubjects = [
        ...EntryState.formData.primarySubjects,
        ...EntryState.formData.secondarySubjects
    ];
    const entrySubjectIds = entrySubjects.map(s => s.id);

    // Separate linked IDs into entry subjects vs search-added subjects
    const additionalLinkedIds = currentLinkedIds.filter(id => !entrySubjectIds.includes(id));

    // Build additional subject objects from full hierarchy
    const additionalSubjects = [];
    for (const id of additionalLinkedIds) {
        const found = EntryState.subjects.find(s => s.id === id);
        additionalSubjects.push(found || { id, name: `Unknown Subject (ID: ${id})` });
    }

    // Remove any existing modal
    const existingModal = document.getElementById('note-subject-modal');
    if (existingModal) existingModal.remove();

    // Build modal
    const backdrop = document.createElement('div');
    backdrop.className = 'modal-backdrop';
    backdrop.id = 'note-subject-modal';
    backdrop.classList.add('active');

    const modal = document.createElement('div');
    modal.className = 'modal note-subject-modal-content';

    // Title
    const title = document.createElement('h2');
    title.className = 'modal-title';
    title.id = 'note-subject-modal-title';
    title.textContent = dialogTitle;
    modal.appendChild(title);

    // The dialog semantics go on the SURFACE, never on the backdrop --
    // see docs/guides/MODAL_DIALOG.md.
    modal.setAttribute('data-modal-surface', '');
    modal.setAttribute('role', 'dialog');
    modal.setAttribute('aria-modal', 'true');
    modal.setAttribute('aria-labelledby', title.id);

    // Hint
    const hint = document.createElement('p');
    hint.className = 'note-subject-modal-hint';
    hint.textContent = 'Select which subjects this note relates to:';
    modal.appendChild(hint);

    // Entry subjects as checkboxes
    if (entrySubjects.length > 0) {
        const checkboxSection = document.createElement('div');
        checkboxSection.className = 'note-subject-checkbox-list';

        for (const subject of entrySubjects) {
            const label = document.createElement('label');
            label.className = 'note-subject-option';
            const cb = document.createElement('input');
            cb.type = 'checkbox';
            cb.value = subject.id;
            cb.checked = currentLinkedIds.includes(subject.id);
            label.appendChild(cb);
            label.appendChild(document.createTextNode(' ' + subject.name));
            checkboxSection.appendChild(label);
        }

        modal.appendChild(checkboxSection);
    } else {
        const empty = document.createElement('p');
        empty.className = 'note-subject-modal-hint';
        empty.style.fontStyle = 'italic';
        empty.textContent = 'No subjects on entry yet. Use search below to add subjects.';
        modal.appendChild(empty);
    }

    // Divider + search widget
    const divider = document.createElement('div');
    divider.style.cssText = 'border-top: 1px solid var(--border-color, #e5e7eb); margin: 16px 0 12px 0;';
    modal.appendChild(divider);

    const searchLabel = document.createElement('div');
    searchLabel.className = 'note-subject-modal-hint';
    searchLabel.textContent = 'Search for additional subjects:';
    modal.appendChild(searchLabel);

    const widgetContainer = document.createElement('div');
    widgetContainer.className = 'note-subject-search-widget';
    modal.appendChild(widgetContainer);

    // Actions
    const actions = document.createElement('div');
    actions.className = 'modal-actions';

    const cancelBtn = document.createElement('button');
    cancelBtn.type = 'button';
    cancelBtn.className = 'btn btn-secondary';
    cancelBtn.textContent = 'Cancel';

    const saveBtn = document.createElement('button');
    saveBtn.type = 'button';
    saveBtn.className = 'btn btn-primary';
    saveBtn.textContent = 'Save';
    saveBtn.dataset.testid = 'note-subject-modal-save';
    cancelBtn.dataset.testid = 'note-subject-modal-cancel';

    actions.appendChild(cancelBtn);
    actions.appendChild(saveBtn);
    modal.appendChild(actions);

    backdrop.appendChild(modal);
    document.body.appendChild(backdrop);

    let settle;
    const result = new Promise((resolve) => { settle = resolve; });

    // Initialize search widget
    const widget = new SubjectSearchSelect(widgetContainer, {
        fuzzySearch: window.fuzzySearch,
        excludeIds: entrySubjectIds,
        placeholder: 'Search for additional subjects...'
    });

    if (additionalSubjects.length > 0) {
        widget.setSelectedSubjects(additionalSubjects);
    }

    // Close on backdrop click
    backdrop.addEventListener('click', (e) => {
        if (e.target === backdrop) closeNoteSubjectModal(null);
    });

    cancelBtn.addEventListener('click', () => closeNoteSubjectModal(null));

    saveBtn.addEventListener('click', () => {
        // Collect checked entry subjects
        const checked = modal.querySelectorAll('.note-subject-checkbox-list input[type="checkbox"]:checked');
        const checkedIds = Array.from(checked).map(cb => parseInt(cb.value));

        // Collect search-added subjects
        const searchIds = widget.getSelectedIds();

        // Merge (dedup)
        closeNoteSubjectModal([...new Set([...checkedIds, ...searchIds])]);
    });

    function closeNoteSubjectModal(outcome) {
        widget.destroy();
        backdrop.classList.remove('active');
        backdrop.remove();
        settle(outcome);
    }

    return result;
}

function deleteNote(tempId) {
    const idx = EntryState.noteEditors.findIndex(ne => ne.tempId === tempId);
    if (idx === -1) return;

    const noteEntry = EntryState.noteEditors[idx];

    // An UNSAVED card (no id) has nothing to keep: a plain confirm and the
    // card goes. Nothing is in the database yet.
    if (!noteEntry.id) {
        if (!confirm('Delete this note?')) return;
        _deleteNoteHardDelete(tempId);
        return;
    }

    // Resolve attachment_count tracked on the noteEditor (mirrored from
    // the serializer at load time and refreshed after picker attach).
    // Default to 1 if missing.
    const attachmentCount = typeof noteEntry.attachmentCount === 'number'
        ? noteEntry.attachmentCount
        : 1;

    // A saved note opens the modal in both cases (#848 decision 4, owner
    // 2026-11-04: "offer detach on every note"). On this entry only it is
    // the three-way choice -- Keep as a note on its own, Delete, Cancel; on
    // several entries it is Detach from this entry / Delete everywhere.
    _showNoteDeleteModal(tempId, noteEntry.id, attachmentCount);
}

function _deleteNoteHardDelete(tempId) {
    const idx = EntryState.noteEditors.findIndex(ne => ne.tempId === tempId);
    if (idx === -1) return;
    const noteEntry = EntryState.noteEditors[idx];

    if (noteEntry.id) {
        api.deleteEntryNote(noteEntry.id).catch(e => console.error('Error deleting note:', e));
    }
    _removeNoteCardFromUi(tempId);
}

function _detachNoteFromCurrentEntry(tempId, noteId) {
    const entryId = EntryState.currentEntry?.id;
    if (!entryId || !noteId) return;
    api.detachNoteFromEntry(noteId, entryId).catch(e => console.error('Error detaching note:', e));
    _removeNoteCardFromUi(tempId);
}

function _removeNoteCardFromUi(tempId, options = {}) {
    const idx = EntryState.noteEditors.findIndex(ne => ne.tempId === tempId);
    if (idx === -1) return;
    const noteEntry = EntryState.noteEditors[idx];

    if (noteEntry.editor) {
        // TinyMCE's teardown fires a change event of its own, which reached
        // onChange -> markDirty() -- measured: a card dropped with
        // markDirty: false still left the form dirty. The teardown is not an
        // edit; whether this removal dirties the form is decided below.
        noteEntry.editor.onChange = null;
        noteEntry.editor.destroy();
    }
    EntryState.noteEditors.splice(idx, 1);

    const card = document.querySelector(`.note-card[data-temp-id="${tempId}"]`);
    if (card) card.remove();

    // Mirror in formData.notesList so subsequent candidate-refreshes
    // correctly re-surface the note as attach-able.
    EntryState.formData.notesList = (EntryState.formData.notesList || [])
        .filter(n => n.tempId !== tempId);

    // A card removed because its row was deleted elsewhere (the Quick note
    // dialog's Your notes, #848) leaves the entry exactly as it was, so that
    // caller passes markDirty: false rather than raising the leave guard.
    if (options.markDirty !== false) markDirty();
    // Re-poll candidates so the "+ Add existing" notes button reflects
    // that this note is now available to re-attach.
    scheduleRefreshAttachCandidates();
}

function _showNoteDeleteModal(tempId, noteId, attachmentCount) {
    const message = document.getElementById('note-delete-modal-message');
    const detail = document.getElementById('note-delete-modal-detail');
    const detachBtn = document.getElementById('note-delete-modal-detach');
    const deleteBtn = document.getElementById('note-delete-modal-delete-everywhere');
    const cancelBtn = document.getElementById('note-delete-modal-cancel');

    if (!message || !detail || !detachBtn || !deleteBtn || !cancelBtn) {
        // Safety fallback if modal markup is missing.
        if (confirm(`This note is attached to ${attachmentCount} entries. Delete from EVERY entry? Cancel to detach from just this one.`)) {
            _deleteNoteHardDelete(tempId);
        } else {
            _detachNoteFromCurrentEntry(tempId, noteId);
        }
        return;
    }

    // One modal, two cases, relabelled by textContent so the three testids
    // (`note-delete-modal-detach`, `-delete-everywhere`, `-cancel`) keep
    // meaning "keep it off this entry", "remove it for good" and "do
    // nothing" in both. Built from nodes (#548).
    const single = attachmentCount <= 1;
    const others = attachmentCount - 1;
    const line = (strong, rest) => {
        const row = document.createElement('div');
        const b = document.createElement('strong');
        b.textContent = strong;
        row.append(b, document.createTextNode(rest));
        return row;
    };
    detail.replaceChildren();
    if (single) {
        message.textContent = 'This note is on this entry only.';
        detail.append(
            line('Keep as a note on its own', ': takes it off this entry and keeps it, '
                + 'with its subjects, under Your notes in Quick note.'),
            line('Delete', ': removes it for good. There is no undo.'));
        detachBtn.textContent = 'Keep as a note on its own';
        deleteBtn.textContent = 'Delete';
    } else {
        message.textContent = `This note is attached to ${attachmentCount} entries. Choose how to remove it from this entry.`;
        detail.append(
            line('Detach', `: keeps the note (still appears on the other ${others} entr${others === 1 ? 'y' : 'ies'}).`),
            line('Delete everywhere', `: removes the note from all ${attachmentCount} entries.`));
        detachBtn.textContent = 'Detach from this entry';
        deleteBtn.textContent = 'Delete everywhere';
    }

    Modal.open('note-delete-modal');

    const cleanup = () => {
        detachBtn.removeEventListener('click', onDetach);
        deleteBtn.removeEventListener('click', onDelete);
        cancelBtn.removeEventListener('click', onCancel);
    };
    const onDetach = () => {
        cleanup();
        Modal.close('note-delete-modal');
        // detachNoteFromEntry frees the note when it removes the note's
        // last attachment, whichever entry the origin names (PR #864 round
        // 2) -- a pre-m036 profile can hold a single-entry note whose origin
        // is a different entry it was detached from by the old Detach. So on
        // a single-entry note this is "Keep as a note on its own" exactly,
        // and the toast's "Your notes" is true of every such note.
        _detachNoteFromCurrentEntry(tempId, noteId);
        if (single) {
            Toast.success('Kept as a note on its own', 'Find it under Your notes in Quick note.');
        } else {
            Toast.info('Detached', 'Note detached from this entry. It is still available on other entries.');
        }
    };
    const onDelete = () => {
        cleanup();
        Modal.close('note-delete-modal');
        _deleteNoteHardDelete(tempId);
        Toast.success('Deleted', single ? 'Note deleted.' : `Note removed from all ${attachmentCount} entries.`);
    };
    const onCancel = () => {
        cleanup();
        Modal.close('note-delete-modal');
    };

    detachBtn.addEventListener('click', onDetach);
    deleteBtn.addEventListener('click', onDelete);
    cancelBtn.addEventListener('click', onCancel);
}

function clearNote(tempId) {
    if (!confirm('Clear this note\'s content?')) return;

    const noteEntry = EntryState.noteEditors.find(ne => ne.tempId === tempId);
    if (!noteEntry) return;

    if (noteEntry.editor) noteEntry.editor.clear();

    if (noteEntry.id) {
        api.clearEntryNote(noteEntry.id).catch(e => console.error('Error clearing note:', e));
    }
    markDirty();
}

function clearAllNoteCards() {
    for (const ne of EntryState.noteEditors) {
        if (ne.editor) ne.editor.destroy();
    }
    EntryState.noteEditors = [];
    EntryState.noteIdCounter = 0;
    const container = document.getElementById('notes-list-container');
    if (container) container.innerHTML = '';
}

/**
 * Has this note card been left exactly as "+ Add Note" created it?
 *
 * #134: every card in `notesList` was written as its own `entry_notes`
 * row, so one abandoned click left one blank note behind permanently and
 * nothing told the student. Only a card that is *both* blank and unsaved
 * is skipped, and the asymmetry is the whole point:
 *
 * - **No id, blank** — never typed into. There is nothing to keep, so skip
 *   it. The card stays on the page; typing into it later still saves.
 * - **Has an id, blank** — an existing note the student emptied. That is
 *   what Clear means, and it is a different intent from never having
 *   typed anything, so it must still be persisted as blank.
 * - **Blank but carrying linked subjects** — assigning subjects is a
 *   deliberate act on the card, so the card is not untouched.
 *
 * Emptiness comes from the card's own editor rather than from the
 * collected HTML: `RichEditor.isEmpty()` counts an image, a table or a
 * math span as content even when the text is empty (so a note holding
 * only a screenshot is never silently discarded), and it answers from
 * queued content while TinyMCE is still mounting. With no editor to ask,
 * the card is persisted — that is the pre-#134 behaviour and the safe
 * direction to fail in.
 *
 * `attachment_count` deliberately plays no part: `addNoteCard` defaults it
 * to 1 for a brand-new card, so it says nothing about whether the card has
 * attachments.
 */
function isUntouchedNoteCard(note) {
    if (note.id) return false;
    if (note.linked_subject_ids && note.linked_subject_ids.length > 0) return false;
    const ne = EntryState.noteEditors.find(e => e.tempId === note.tempId);
    if (!ne || !ne.editor) return false;
    return ne.editor.isEmpty();
}

async function syncEntryNotes(entryId) {
    const data = collectFormData();
    if (!data.notesList) return;

    for (const note of data.notesList) {
        // #134: an abandoned "+ Add Note" click must not become a row.
        if (isUntouchedNoteCard(note)) continue;

        const payload = {
            content_html: note.content_html,
            content_json: note.content_json,
            linked_subject_ids: note.linked_subject_ids
        };

        if (note.id) {
            // Update existing note
            await api.updateEntryNote(note.id, payload);
        } else {
            // Create new note
            const result = await api.addEntryNote(entryId, payload);
            // Update the editor's tracked id
            const ne = EntryState.noteEditors.find(e => e.tempId === note.tempId);
            if (ne && result?.id) ne.id = result.id;
        }
    }
}

function syncNoteSubjects() {
    // Re-render subject chips on all note cards when entry subjects change.
    // Preserve search-added subjects (IDs that were never in the entry subject list).
    const entrySubjectIds = new Set([
        ...EntryState.formData.primarySubjects.map(s => s.id),
        ...EntryState.formData.secondarySubjects.map(s => s.id)
    ]);

    for (const ne of EntryState.noteEditors) {
        // Keep IDs that are either: (a) still in entry subjects, or (b) not from entry (search-added)
        ne.linkedSubjectIds = ne.linkedSubjectIds.filter(id => {
            // If this ID is in the current entry subjects, keep it
            if (entrySubjectIds.has(id)) return true;
            // If this ID exists in the full hierarchy but NOT in entry subjects,
            // it's a search-added subject — preserve it
            if (EntryState.subjects.some(s => s.id === id)) return true;
            // Unknown ID — drop it
            return false;
        });
        renderNoteSubjectChips(ne.tempId, ne.linkedSubjectIds);
    }
}

// =========================================================================
// Media Upload (Placeholder for Stage 5)
// =========================================================================

function initMediaUpload() {
    const container = document.getElementById('media-upload-container');
    
    if (!container) {
        console.warn('Media upload container not found');
        return;
    }
    
    // Check if MediaUpload class is available
    if (typeof window.MediaUpload === 'undefined') {
        console.warn('MediaUpload component not loaded');
        container.innerHTML = '<p class="text-muted">Media upload not available</p>';
        return;
    }
    
    // Initialize MediaUpload component
    EntryState.mediaUpload = new window.MediaUpload(container, {
        entryId: EntryState.currentEntry?.id || null,
        examContextId: EntryState.session?.exam_context_id || null,
        onUpload: (mediaItem) => {
            console.log('Media uploaded:', mediaItem);
            EntryState.formData.media.push(mediaItem);
            markDirty();
            validateForm();
            Toast.success('Image Added', mediaItem.user_filename || 'Image added');
        },
        onDelete: (mediaItem) => {
            console.log('Media deleted:', mediaItem);
            EntryState.formData.media = EntryState.formData.media.filter(m => m.id !== mediaItem.id);
            markDirty();
            validateForm();
            Toast.info('Image Deleted', mediaItem.user_filename || 'Image removed');
        },
        onError: (errorMessage) => {
            Toast.error('Media Error', errorMessage);
        },
        onSubjectAssigned: () => {
            markDirty();
            validateForm();
        },
        // #1153 Wave 2: an image bubble's Undo took an assistant's image
        // off the entry. Nothing of the form's changed, so it stays as clean
        // or as dirty as it was.
        onAssistantUndo: (result) => {
            EntryState.formData.media = [...EntryState.mediaUpload.mediaItems];
            validateForm();
            Toast.success('Undone', (result && result.message) || 'The image was taken off the entry.');
        }
    });

    // If editing an existing entry, load its media with proper URLs
    if (EntryState.currentEntry?.id) {
        EntryState.mediaUpload.loadMedia(EntryState.currentEntry.id).then(() => {
            EntryState.formData.media = [...EntryState.mediaUpload.mediaItems];
        });
    }

    // Sync current entry subjects to MediaUpload and notes (for existing entries or if subjects already added)
    syncMediaUploadSubjects();
    syncNoteSubjects();

    console.log('📷 Media upload component initialized');
}

// =========================================================================
// Initialization
// =========================================================================

// How long markEntryFormReady() will wait for the rich text editors before it
// hands the form over anyway. A form that stays `inert` forever is a far worse
// bug than the one this gate exists to fix, so the gate fails open: if TinyMCE
// never mounts the student gets a form whose reflection box is broken, not a
// page that refuses every keystroke.
const FORM_READY_EDITOR_TIMEOUT_MS = 15000;
const FORM_READY_POLL_MS = 25;
let _formReadyWaitStartedAt = null;

/**
 * Hand the form to the student: clear `inert` and drop EntryState.isLoading.
 *
 * Until this runs, .entry-page ships `inert`, so a click has nowhere to land
 * and a keystroke cannot be typed -- which is the point. Everything typed
 * before resetFormForNewEntry() / populateFormWithEntry() is overwritten, and
 * the footer buttons have no listeners until the very end of init (#114).
 *
 * Gated on the rich text editors as well as the end of the init chain, because
 * the two are not the same moment. TinyMCE mounts ~130 ms AFTER the init chain
 * finishes; the reset has by then queued '' into both editors, and the queue is
 * flushed on `init`. Text typed into an already-editable TinyMCE iframe in that
 * tail is wiped with isDirty still false and no toast -- the reflection box,
 * which is the single most valuable field on the page. Clearing on the end of
 * the chain alone would leave that window wide open.
 *
 * isLoading moves here for the same reason: it is the flag the harness waits on
 * for "form is ready" (#99, #105) and it was going false 127-147 ms early. One
 * gate now owns both, so the flag cannot disagree with the attribute.
 *
 * It also owns the announcement (#127). `inert` takes the subtree out of the
 * accessibility tree, so the gate is silence as well as refusal; the
 * PageGate.release() call below is what tells a screen reader the form has
 * arrived. One gate, one flag, one attribute, one announcement -- adding a
 * second place that clears any of the four is how they start to disagree.
 */
function markEntryFormReady() {
    if (EntryState.isFormReady) return;

    const ready = (ed) => !ed || ed.isInitialized;
    if (!ready(EntryState.reflectionEditor) || !ready(EntryState.explanationEditor)) {
        if (_formReadyWaitStartedAt === null) _formReadyWaitStartedAt = Date.now();
        if (Date.now() - _formReadyWaitStartedAt < FORM_READY_EDITOR_TIMEOUT_MS) {
            setTimeout(markEntryFormReady, FORM_READY_POLL_MS);
            return;
        }
        console.warn('⚠️ Rich text editors never reported ready; releasing the '
            + 'form anyway after ' + FORM_READY_EDITOR_TIMEOUT_MS + ' ms (#114)');
    }

    EntryState.isFormReady = true;
    EntryState.isLoading = false;
    const page = document.querySelector('.entry-page');
    if (page) page.removeAttribute('inert');

    // Say so (#127). `inert` removes .entry-page from the accessibility tree
    // as well as refusing its input, so until this moment a screen reader has
    // been reading an empty document -- measured: one non-ignored node, the
    // document root. .page-gate is the sibling element that is not gated, and
    // changing its text is what gets announced; a gate too brief to be worth
    // announcing clears it instead. See src/web/js/page_gate.js.
    //
    // AFTER removeAttribute, inside a try, behind a typeof check, and its
    // return value deliberately ignored. A permanently gated form is far
    // worse than the bug #127 describes, so nothing added for assistive tech
    // -- a forgotten <script> tag included -- may be able to cause one.
    try {
        if (typeof PageGate !== 'undefined') PageGate.release('Entry form ready.');
    } catch (err) {
        console.warn('PageGate.release failed; the form is released anyway:', err);
    }

    console.log('✅ Question entry form ready');
    startEntryTour();
}

/**
 * The first-run tour (#430). Called once the form is released, which is after
 * the editors report ready, and again when a tag-context pill mounts: the pill
 * exists only for a primary subject with two or more parents, and tour.js
 * rebuilds an open tour from what renders now. A no-op before the release,
 * when .entry-page is inert. Behind a typeof check and a try, so a broken tour
 * cannot break the form.
 */
function startEntryTour() {
    if (!EntryState.isFormReady) return;
    try {
        if (typeof WimiTour !== 'undefined') WimiTour.start('entry-form');
    } catch (err) {
        console.error('Tour failed to start:', err);
    }
}

async function initializeEntryPage() {
    console.log('🚀 Initializing question entry page...');
    
    // Get session ID from URL (support both 'session_id' and 'session' params)
    const sessionId = getUrlParam('session_id') || getUrlParam('session');
    const editEntryId = getUrlParam('entry');
    const isEditMode = getUrlParam('edit') === 'true' || !!editEntryId;
    
    console.log('🔧 DEBUG: URL params - sessionId:', sessionId, 'editEntryId:', editEntryId, 'isEditMode:', isEditMode);
    
    if (!sessionId) {
        console.error('❌ DEBUG: No session ID found in URL!');
        console.error('❌ DEBUG: Current URL:', window.location.href);
        console.error('❌ DEBUG: Search params:', window.location.search);
        // Outside the try below, so the finally does not cover it. Release the
        // form anyway: the page is about to redirect, and leaving it `inert`
        // would freeze the last frame the student sees (#114).
        markEntryFormReady();
        Toast.error('Missing Session', 'No session selected. Redirecting...');
        setTimeout(() => {
            window.location.href = 'index.html';
        }, 1500);
        return;
    }
    
    EntryState.sessionId = parseInt(sessionId);
    initAssistantScreen();
    EntryState.editEntryId = editEntryId ? parseInt(editEntryId) : null;
    EntryState.isEditMode = isEditMode;
    
    try {
        await api.ready();
        
        // Load session data
        EntryState.session = await api.getReviewSession(EntryState.sessionId);
        // #879: a session that is already complete when the form opens (the
        // Review button, or editing a finished session's entry) has had its
        // completion moment. The dialog is shown once per visit, when the
        // session reaches complete here, never on every Save & Next.
        EntryState.completionShown = !!EntryState.session
            && EntryState.session.session_status === 'completed';
        
        if (!EntryState.session) {
            Toast.error('Session Not Found', 'The session could not be loaded.');
            setTimeout(() => {
                window.location.href = 'index.html';
            }, 1500);
            return;
        }
        
        // Load exam context
        EntryState.examContext = await api.getExamContext(EntryState.session.exam_context_id);
        
        // Update header
        document.getElementById('session-name').textContent = EntryState.session.session_name || 'Review Session';
        document.getElementById('exam-badge').textContent = EntryState.examContext?.exam_name || 'Exam';

        // Initialize rich text editors BEFORE loading entries (they need to be ready to receive content)
        initRichTextEditors();

        // Load existing entries
        await loadSessionEntries();

        // Determine which entry to show
        const mode = getUrlParam('mode');
        
        console.log('🔧 DEBUG: Determining entry to show - mode:', mode, 'editEntryId:', EntryState.editEntryId, 'entries:', EntryState.entries.length);
        
        if (EntryState.editEntryId) {
            // Edit specific entry - came from entry detail page
            console.log('🔧 DEBUG: Loading specific entry for edit:', EntryState.editEntryId);
            const targetEntry = EntryState.entries.find(e => e.id === EntryState.editEntryId);
            if (targetEntry) {
                await loadExistingEntry(targetEntry.id);
                EntryState.currentEntryIndex = slotOfEntry(targetEntry);
            } else {
                // Entry not in list, try loading directly
                await loadExistingEntry(EntryState.editEntryId);
                EntryState.currentEntryIndex = 0;
            }
        } else if (mode === 'view' && EntryState.entries.length > 0) {
            // View mode - show first entry
            await loadExistingEntry(EntryState.entries[0].id);
            EntryState.currentEntryIndex = 0;
        } else {
            // Edit mode - find first incomplete or create new
            const incompleteEntry = entriesInSlotOrder().find(e => e.is_draft);
            if (incompleteEntry) {
                await loadExistingEntry(incompleteEntry.id);
                EntryState.currentEntryIndex = slotOfEntry(incompleteEntry);
            } else if (isLoggedSession()) {
                // #831 Wave 2: a new session continues at its open slot, the
                // next question, never at entry 1.
                EntryState.currentEntryIndex = EntryState.entries.length;
                resetFormForNewEntry();
            } else if (EntryState.entries.length < EntryState.session.total_incorrect) {
                // Need to create new entry
                EntryState.currentEntryIndex = EntryState.entries.length;
                resetFormForNewEntry();
            } else if (EntryState.entries.length > 0) {
                // All entries complete, show first
                await loadExistingEntry(EntryState.entries[0].id);
                EntryState.currentEntryIndex = 0;
            } else {
                // No entries, start fresh
                resetFormForNewEntry();
            }
        }
        
        // Render navigation
        renderEntryNavigation();
        
        // Load tag hierarchy
        await loadTagHierarchy();
        
        // Load all subjects for fuzzy search (Stage 4)
        await loadAllSubjectsForFuzzySearch();

        // Whether the exam has an axis, for Quick Add's parent rule (#856)
        await loadExamUsesDimensions();
        // ...and for the missing-dimension notice, whose first paint had to
        // wait for that answer (#442).
        await refreshDimensionNotice();

        // Initialize tag fuzzy search index (Stage 4)
        if (typeof fuzzySearch !== 'undefined' && EntryState.tagHierarchy) {
            fuzzySearch.initTagIndex(EntryState.tagHierarchy);
        }
        
        // Initialize components
        initDifficultyRating();
        initSubjectSearch();
        initQuickAddSubject();
        initTagSearch();
        initDropdownScrollGuard();
        initCharacterCounts();
        initFormInputHandlers();
        initMediaUpload();
        initAddEntries();
        initCorrectAnswers();
        initQuickNote();
        initEntryKeyboardNavigation();
        await initSessionTimer();
        setupTimerHotkeys();

        // Set up event handlers
        document.getElementById('btn-back').addEventListener('click', handleBackButton);
        document.getElementById('btn-save-draft').addEventListener('click',
            () => saveEntryAsDraft(false, { studentSave: true }));
        document.getElementById('btn-save-next').addEventListener('click', saveEntryAndNext);
        document.getElementById('btn-prev-entry').addEventListener('click', navigateToPrevEntry);
        document.getElementById('btn-next-entry').addEventListener('click', navigateToNextEntry);
        
        // Start auto-save
        startAutoSave();

        // Ask the bridge where speech stands (#59). Inside the try, after
        // api.ready(), so a failure has somewhere to land; not awaited, so a
        // slow model verification cannot hold up markEntryFormReady().
        refreshDictation();

        // And where relation extraction stands (#60). Not awaited for
        // the same reason: eight stat calls are cheap, but the form must
        // not wait on a bridge call to become usable. A failure leaves
        // the feature silent, which is its honest resting state.
        EntryState.relationProposals?.refresh();
        EntryState.relationProposals?.loadTypes(
            EntryState.session?.exam_context_id ?? null);

        // Take the assistant's one-use token off the address (a reload must
        // not ask again). Nothing arrives with it since #1117 Wave 3: an
        // assistant's entry is made at once and opened by entry id
        // (open_entry_in_form), so the form loads it like any other entry.
        if (typeof AiScreen !== 'undefined') await AiScreen.takeArrival();

        // The assistant made a change somewhere: redraw this entry if it
        // was one of them and the form holds nothing of the student's.
        listenForAssistantChanges();

        // Initial validation
        validateForm();
        
        console.log('✅ Question entry page initialized');

    } catch (error) {
        console.error('Error initializing entry page:', error);
        Toast.error('Initialization Failed', error.message);
    } finally {
        // Every exit from the try -- the happy path, the "session not found"
        // early return, and the catch -- lands here, so there is no way to
        // leave the page permanently `inert` (#114). markEntryFormReady() is
        // idempotent and does its own waiting for the editors.
        markEntryFormReady();
    }
}

// =========================================================================
// New sessions and correct answers (#831 Wave 2)
// =========================================================================
//
// A NEW session (totals_source 'logged') logs every question, right or
// wrong, and counts its totals from its entries. An OLDER one ('typed')
// keeps the totals the student typed and stays mistake-only: no Result
// control, no Got it right, and its slots are its typed number missed
// (owner, 2026-11-17). Everything below branches on isLoggedSession() and
// nothing else, so the two kinds cannot be told apart two different ways.

/** Whether this form is on a new session, counted from its entries. */
function isLoggedSession() {
    return !!EntryState.session && EntryState.session.totals_source === 'logged';
}

/** The Result radio's answer: true only for Correct in a new session. */
function isCorrectResult() {
    if (!isLoggedSession()) return false;
    return !!document.getElementById('entry-result-correct')?.checked;
}

/** Set the Result radio without a change event (loading is not an edit). */
function setResultChoice(correct) {
    const right = document.getElementById('entry-result-correct');
    const wrong = document.getElementById('entry-result-incorrect');
    if (right) right.checked = !!correct;
    if (wrong) wrong.checked = !correct;
    EntryState.formData.isCorrect = isCorrectResult();
}

const MISTAKE_REFLECTION_LABEL = 'Why did you get this wrong?';
const CORRECT_REFLECTION_LABEL = 'Anything worth noting? (optional)';
const MISTAKE_TAG_PLACEHOLDER = 'Search why you got this wrong...';
const CORRECT_TAG_PLACEHOLDER = 'Error types (optional)';

/**
 * Show the page for the kind of session and the entry's result. Nothing is
 * hidden from a correct answer (decision 2: the same fields as a mistake);
 * the five mistake fields simply stop being required, so their asterisks go
 * and the reflection's question is asked as an optional one. Plain
 * textContent, called from reset, populate and every Result change.
 */
function applyResultMode() {
    const logged = isLoggedSession();
    const correct = isCorrectResult();
    const group = document.getElementById('entry-result');
    if (group) group.hidden = !logged;
    document.querySelectorAll('[data-mistake-only]').forEach(el => { el.hidden = correct; });
    const reflection = document.getElementById('reflection-editor-label');
    if (reflection) reflection.textContent = correct ? CORRECT_REFLECTION_LABEL : MISTAKE_REFLECTION_LABEL;
    const tags = document.getElementById('tag-search');
    if (tags) tags.placeholder = correct ? CORRECT_TAG_PLACEHOLDER : MISTAKE_TAG_PLACEHOLDER;
    // A correct answer is never kept as a draft on purpose, so there is no
    // Save as Draft for one; Save & Next does the same thing.
    const draftBtn = document.getElementById('btn-save-draft');
    if (draftBtn) draftBtn.hidden = correct;
    document.getElementById('entry-form')?.classList.toggle('entry-form--correct', correct);
    // A new session has no slot count to raise and completes only by Finish
    // session; an older one keeps + Add Entries and completes itself.
    const add = document.getElementById('btn-add-entries');
    if (add) add.hidden = logged;
    const finish = document.getElementById('btn-finish-session');
    if (finish) finish.hidden = !logged;
    updateGotItRightButton();
}

/** The session's entries in slot order (entry_order, never renumbered). */
function entriesInSlotOrder() {
    return [...(EntryState.entries || [])].sort(
        (a, b) => (a.entry_order || 0) - (b.entry_order || 0));
}

/**
 * The entry in slot `index`, or null. An older session keeps today's
 * mapping, entry_order - 1, holes included. A new session has no declared
 * slots, so its slots are its entries in order and a deleted entry leaves no
 * hole in the dots; the open slot is index === entries.length.
 */
function entryAtSlot(index) {
    if (isLoggedSession()) return entriesInSlotOrder()[index] || null;
    return (EntryState.entries || []).find(e => e.entry_order === index + 1) || null;
}

/** The slot an entry sits in: the inverse of entryAtSlot(). */
function slotOfEntry(entry) {
    if (!entry) return 0;
    if (isLoggedSession()) {
        const i = entriesInSlotOrder().findIndex(e => e.id === entry.id);
        return i >= 0 ? i : 0;
    }
    return (entry.entry_order || 1) - 1;
}

/** The state a dot's name carries, so it is not told by colour alone. */
function entryDotState(entry) {
    if (!entry) return ', not started';
    if (entry.is_correct) return entry.is_draft ? ', correct, draft' : ', correct';
    return entry.is_draft ? ', mistake, draft' : ', mistake';
}

/** A new session's counts, from its entries (never stored, #831). */
function loggedCounts() {
    const entries = EntryState.entries || [];
    const right = entries.filter(e => e.is_correct).length;
    return { total: entries.length, right, wrong: entries.length - right };
}

/**
 * "Entry 13 · 9 right, 3 wrong". The full and short spans follow the
 * draft notice's pattern, so the compact header stays one row: it paints
 * "Entry 13" and a reader hears the whole line.
 */
function renderLoggedCounter(counter, currentIndex) {
    const { right, wrong } = loggedCounts();
    const position = `Entry ${currentIndex + 1}`;
    const full = document.createElement('span');
    full.className = 'counter-text-full';
    full.textContent = `${position} · ${right} right, ${wrong} wrong`;
    const short = document.createElement('span');
    short.className = 'counter-text-short';
    short.setAttribute('aria-hidden', 'true');
    short.textContent = position;
    counter.replaceChildren(full, short);
}

/**
 * Why Got it right cannot be pressed now, or '' when it can. It saves what
 * the form already holds, so it needs a primary subject and refuses a form
 * that already holds a mistake's details: those belong to a mistake, and
 * turning them into a correct answer silently would lose the decision.
 */
function gotItRightBlocker() {
    const data = EntryState.formData;
    if (!data.primarySubjects || data.primarySubjects.length === 0) {
        return 'Choose a primary subject first.';
    }
    const hasText = (v) => typeof v === 'string' && v.trim().length > 0;
    const reflection = EntryState.reflectionEditor
        ? !EntryState.reflectionEditor.isEmpty() : hasText(data.reflection);
    const explanation = EntryState.explanationEditor
        ? !EntryState.explanationEditor.isEmpty() : hasText(data.explanation);
    if (hasText(data.userAnswer) || hasText(data.correctAnswer) || reflection || explanation
            || (data.tags || []).length > 0) {
        return 'Has mistake details. Set Result to Correct instead.';
    }
    if (EntryState.mediaUpload?.hasUnassignedMedia()) {
        return 'Assign subjects to images first.';
    }
    return '';
}

function updateGotItRightButton() {
    const btn = document.getElementById('btn-got-it-right');
    if (!btn) return;
    // Hidden when Result already reads Correct: Save & Next does the same.
    btn.hidden = !isLoggedSession() || isCorrectResult();
    if (btn.hidden) return;
    const reason = gotItRightBlocker();
    if (reason) {
        btn.setAttribute('aria-disabled', 'true');
        btn.title = reason;
    } else {
        btn.removeAttribute('aria-disabled');
        btn.title = 'Save this question as one you got right (Ctrl+Shift+G)';
    }
}

/**
 * Got it right: save the form as a correct answer and move to the open slot,
 * ready for the next question. It updates the entry an autosave already made
 * (pick a subject, wait 30 s, and an incorrect draft exists) and creates one
 * otherwise; saveEntryAsDraft's in-flight guard is what makes a fast second
 * press, or a press during an autosave, update rather than duplicate.
 */
async function pressGotItRight() {
    if (!isLoggedSession() || !EntryState.isFormReady || EntryState.isNavigating) return;
    if (window.ModalDialog && window.ModalDialog.openSurfaces().length > 0) return;
    if (EntryState.gotItRightBusy || isCorrectResult()) return;
    collectFormData();
    const reason = gotItRightBlocker();
    if (reason) {
        Toast.info('Not saved as correct', reason);
        return;
    }
    EntryState.gotItRightBusy = true;
    try {
        const names = EntryState.formData.primarySubjects.map(x => x.name).join(', ');
        setResultChoice(true);
        markDirty();
        assistantFieldEdited('is_correct');
        applyResultMode();
        await saveEntryAsDraft(true, { studentSave: true });
        await navigateToEntry(EntryState.entries.length);
        document.getElementById('primary-subject-search')?.focus();
        Toast.success('Saved as correct', names);
    } catch (error) {
        console.error('Got it right failed:', error);
        // The form still holds the question; put Result back so the student
        // sees the mistake form they had and can try again.
        setResultChoice(false);
        applyResultMode();
        validateForm();
        Toast.error('Not saved', error.message || 'Could not save the entry.');
    } finally {
        EntryState.gotItRightBusy = false;
    }
}

/** Ctrl+Shift+G, nothing else held (#831, owner's choice of chord). */
function isGotItRightChord(key, mods) {
    return !!mods.ctrlKey && !!mods.shiftKey && !mods.altKey && !mods.metaKey
        && typeof key === 'string' && key.toUpperCase() === 'G';
}

/** The chord, unless the student bound it to the timer, which keeps it. */
function handleGotItRightChord(key, mods) {
    if (!isGotItRightChord(key, mods)) return false;
    if (!isLoggedSession()) return false;
    if (EntryState.timerHotkeyCombos && EntryState.timerHotkeyCombos.has('Ctrl+Shift+G')) return false;
    pressGotItRight();
    return true;
}

/**
 * Ask the all-wrong question. Resolves 'add', 'finish' or 'cancel'.
 */
function askAboutTheRest() {
    return new Promise((resolve) => {
        Modal.open('all-wrong-modal');
        const buttons = {
            add: document.getElementById('all-wrong-add'),
            finish: document.getElementById('all-wrong-finish'),
            cancel: document.getElementById('all-wrong-cancel')
        };
        const handlers = {};
        const done = (answer) => {
            for (const [k, b] of Object.entries(buttons)) b?.removeEventListener('click', handlers[k]);
            Modal.close('all-wrong-modal');
            resolve(answer);
        };
        for (const [k, b] of Object.entries(buttons)) {
            handlers[k] = () => done(k);
            b?.addEventListener('click', handlers[k]);
        }
        buttons.add?.focus();
    });
}

/**
 * Finish session (#831 Wave 2), the one way a new session completes.
 * Refused while a draft remains, opening the first one, as #714 does for the
 * older form's Complete Review. A session whose every logged question is a
 * mistake is asked whether the rest were right before it is finished.
 */
async function finishSession() {
    if (!isLoggedSession() || EntryState.isNavigating) return;
    if (EntryState.isDirty && !await saveBeforeLeaving()) {
        Toast.warning('Still Unsaved',
            'A change arrived while saving. Try Finish session again in a moment.');
        return;
    }
    await loadSessionEntries();
    renderEntryNavigation(false);
    // Nothing logged is nothing to finish (#831 Wave 2, owner), refused the
    // way a draft is: a sentence, and the session stays as it is.
    if ((EntryState.entries || []).length === 0) {
        Toast.info('Nothing to finish yet',
            'Nothing is logged in this session yet. Log a question, then finish it.');
        return;
    }
    const drafts = entriesInSlotOrder().filter(e => e.is_draft);
    if (drafts.length > 0) {
        // Say which entry and what it lacks (2026-11-27): a bare count sent a
        // student looking at the empty slot they were on, not at entry 39.
        const first = drafts[0];
        const slot = slotOfEntry(first);
        const name = `Entry ${slot + 1}` + (first.question_id ? ` (${first.question_id})` : '');
        const reason = window.WimiDraftReason ? WimiDraftReason.needs(first) : 'is still a draft';
        const others = drafts.length - 1;
        Toast.info(drafts.length === 1 ? 'One entry is still a draft'
                       : `${drafts.length} entries are still drafts`,
            `${name} ${reason}. Opening it`
            + (others > 0 ? `; ${others} more after it.` : '.'));
        await navigateToEntry(slot);
        return;
    }
    const { total, right } = loggedCounts();
    if (total > 0 && right === 0) {
        const answer = await askAboutTheRest();
        if (answer === 'cancel') return;
        if (answer === 'add') {
            await navigateToEntry(EntryState.entries.length);
            document.getElementById('primary-subject-search')?.focus();
            return;
        }
    }
    try {
        EntryState.session = await api.finishReviewSession(EntryState.sessionId);
    } catch (error) {
        Toast.error('Not finished', error.message || 'Could not finish the session.');
        return;
    }
    EntryState.completionShown = true;
    renderEntryNavigation(false);
    showSessionComplete();
}

function initCorrectAnswers() {
    applyResultMode();
    for (const id of ['entry-result-incorrect', 'entry-result-correct']) {
        document.getElementById(id)?.addEventListener('change', (e) => {
            if (e.isTrusted) assistantFieldEdited('is_correct');
            markDirty();
            applyResultMode();
            validateForm();
        });
    }
    document.getElementById('btn-got-it-right')?.addEventListener('click', () => pressGotItRight());
    document.getElementById('btn-finish-session')?.addEventListener('click', () => finishSession());
    // From anywhere on the page, the fields included: the moment for it is
    // just after picking the subject. Inside a TinyMCE editor the keydown
    // never reaches this document, so rich_editor.js forwards Ctrl+Shift
    // chords as wimi:editor-shortcut, as it does Ctrl+Shift+N.
    document.addEventListener('keydown', (e) => {
        if (handleGotItRightChord(e.key, e)) e.preventDefault();
    });
    document.addEventListener('wimi:editor-shortcut', (e) => {
        const d = e.detail || {};
        if (handleGotItRightChord(d.key, d)) e.preventDefault();
    });
}

// =========================================================================
// Add Entries Feature
// =========================================================================

function toggleAddEntriesPopover() {
    const popover = document.getElementById('add-entries-popover');
    if (!popover) return;

    if (popover.style.display === 'none') {
        // Position near the button
        // In the compact header (#1029) the button is inside the closed More
        // menu and has no box, so the popover sits under More instead.
        const own = document.getElementById('btn-add-entries');
        const btn = window.EntryMoreMenu ? EntryMoreMenu.visibleAnchorFor(own) : own;
        if (btn) {
            const rect = btn.getBoundingClientRect();
            popover.style.top = (rect.bottom + 4) + 'px';
            popover.style.right = (window.innerWidth - rect.right) + 'px';
        }
        document.getElementById('add-entries-count').value = 1;
        popover.style.display = 'block';
        document.getElementById('add-entries-count').focus();
    } else {
        popover.style.display = 'none';
    }
}

async function confirmAddEntries() {
    // A new session has no slot count to raise (#831 Wave 2); the button is
    // hidden there, and this refuses anything that reaches it another way.
    if (isLoggedSession()) return;
    const countInput = document.getElementById('add-entries-count');
    const count = parseInt(countInput?.value);

    if (!count || count < 1 || count > 50) {
        Toast.warning('Invalid Count', 'Please enter a number between 1 and 50.');
        return;
    }

    try {
        const session = EntryState.session;
        if (!session) return;

        const newTotal = session.total_incorrect + count;
        const updates = { total_incorrect: newTotal };

        // If session was completed, revert to in_progress
        if (session.session_status === 'completed') {
            updates.session_status = 'in_progress';
            updates.completed_at = null;
        }

        const updated = await api.updateReviewSession(EntryState.sessionId, updates);
        EntryState.session = updated;

        // Close popover
        document.getElementById('add-entries-popover').style.display = 'none';

        // Regenerate navigation
        renderEntryNavigation();

        Toast.success('Entries Added', `Added ${count} entry slot${count > 1 ? 's' : ''}. Total: ${newTotal}`);
    } catch (error) {
        console.error('Error adding entries:', error);
        Toast.error('Error', 'Failed to add entries: ' + error.message);
    }
}

/**
 * Wire the "Open question bank" button beside Add Entries.
 *
 * The button stays hidden unless the pane is actually available. That is
 * the honest state for a page that cannot know whether the feature is
 * present: getBrowserPaneStatus rejects with "browser pane not
 * available" when no controller is attached, and a button that reports
 * an error every time it is pressed is worse than no button.
 *
 * It is a toggle rather than a one-way open, because a button that does
 * nothing visible when the pane is already showing reads as broken. The
 * label always names what pressing it will do.
 */
async function initQuestionBankButton() {
    const btn = document.getElementById('btn-question-bank');
    if (!btn) return;

    const setLabel = (isOpen) => {
        btn.textContent = isOpen ? 'Hide question bank' : 'Open question bank';
        btn.title = isOpen
            ? 'Hide the question bank pane (keeps your page and login)'
            : 'Show your question bank beside this form';
    };

    let status;
    try {
        status = await api.getBrowserPaneStatus();
    } catch (e) {
        // No pane in this build. Leave the button hidden and say nothing.
        return;
    }

    btn.hidden = false;
    setLabel(!!(status && status.open));

    // Name this session to the pane (#991): its buttons become this exam's
    // banks, and opening it opens the session's bank. Every page load
    // clears the pane's session, so this runs on each load of the form.
    if (EntryState.sessionId) {
        try {
            await api.setBrowserPaneSession(EntryState.sessionId);
        } catch (e) {
            console.warn('Could not tell the question bank pane the session:', e);
        }
    }

    btn.addEventListener('click', async () => {
        btn.disabled = true;
        try {
            const isOpen = btn.textContent.startsWith('Hide');
            // No url: the first open in this session lands on the session's
            // bank, or its exam's first bank (#991); after that, or with no
            // bank to open, the pane keeps its page or follows the "when
            // the pane opens" setting.
            const next = isOpen
                ? await api.closeBrowserPane()
                : await api.openBrowserPane();
            setLabel(!!(next && next.open));
        } catch (e) {
            Toast.error('Question bank', e.message);
        } finally {
            btn.disabled = false;
        }
    });

    // The pane is also toggled from the View menu (Ctrl+B) and by its own
    // close button, so the label has to follow state it did not cause.
    //
    // Two routes, because the first is not guaranteed. The pane emits
    // browser:pane_state by injecting JS into this page, which nothing
    // subscribed to before now and which is NOT observed to arrive here
    // — so it is treated as a fast path, not the mechanism. Re-reading
    // on focus is what actually keeps the label honest: every external
    // toggle happens while the menu or the pane has focus, so coming
    // back to this form is exactly when a stale label would be seen.
    const resync = async () => {
        try {
            const s = await api.getBrowserPaneStatus();
            setLabel(!!(s && s.open));
        } catch (e) {
            // Pane went away mid-session; leave the label as it is.
        }
    };

    if (window.eventBus) {
        eventBus.on('browser:pane_state', (payload) => {
            setLabel(!!(payload && payload.open));
        });
    }
    window.addEventListener('focus', resync);
    document.addEventListener('visibilitychange', () => {
        if (!document.hidden) resync();
    });
}

// =========================================================================
// Quick note (#848 Wave 2a): a note on no entry, from the header or Ctrl+Shift+N
// =========================================================================

const QUICK_NOTE_KEY = 'N';

/** Is this keydown the Quick note chord, Ctrl+Shift+N? Alt and Meta excluded. */
function isQuickNoteChord(key, mods) {
    return !!mods.ctrlKey && !!mods.shiftKey && !mods.altKey && !mods.metaKey
        && typeof key === 'string' && key.toUpperCase() === QUICK_NOTE_KEY;
}

/**
 * The one way the dialog opens, reached by the header button, the document
 * keydown and the chord forwarded from inside a rich text editor. Nothing
 * here touches the entry: a free note is not part of it, so no markDirty()
 * and no formData write anywhere on this path.
 */
function openQuickNote(extra) {
    if (typeof QuickNote === 'undefined') return false;
    // Not while the form is still gated (#114) -- its button is inert too --
    // and never over a dialog that is already open.
    if (!EntryState.isFormReady) return false;
    if (window.ModalDialog && window.ModalDialog.openSurfaces().length > 0) return false;
    QuickNote.open({
        subjects: EntryState.subjects || [],
        chooseSubjects: (currentIds) => openNoteSubjectChooser({
            title: 'Quick note \u2014 Assign Subjects',
            currentIds: currentIds
        }),
        onSaved: (note) => {
            // A free note attached through + Add existing is also a card on
            // this form, and syncEntryNotes() rewrites every card from the
            // card's own content on the next save -- so a Your notes edit
            // that the card did not take would be undone by the autosave.
            syncNoteCardFromQuickNote(note);
            // A tagged note is offered by + Add existing straight away.
            scheduleRefreshAttachCandidates();
        },
        onDeleted: (noteId) => {
            // The row is gone; a card still carrying its id would make every
            // later save's updateEntryNote fail and leave the form dirty.
            dropNoteCardForDeletedNote(noteId);
            scheduleRefreshAttachCandidates();
        },
        notify: (title, text, kind) => Toast.show(kind || 'success', title, text)
    });
    return true;
}

/**
 * A note edited under Your notes that is also a card here: redraw the card
 * from what the dialog saved, so the entry's next save writes the new text
 * and tags back rather than the stale ones. Nothing is marked dirty -- the
 * row already holds exactly this, and the entry itself did not change.
 */
function syncNoteCardFromQuickNote(note) {
    if (!note || !note.id) return;
    const ne = EntryState.noteEditors.find(e => e.id === note.id);
    if (!ne) return;
    if (ne.editor) ne.editor.setContent(note.content_html || '');
    ne.linkedSubjectIds = Array.isArray(note.linked_subject_ids) ? [...note.linked_subject_ids] : [];
    renderNoteSubjectChips(ne.tempId, ne.linkedSubjectIds);
    const listed = (EntryState.formData.notesList || []).find(n => n && n.id === note.id);
    if (listed) {
        listed.content_html = note.content_html || '';
        listed.linked_subject_ids = [...ne.linkedSubjectIds];
    }
}

/** A note deleted under Your notes that is also a card here: the card goes, and the form stays as clean as it was. */
function dropNoteCardForDeletedNote(noteId) {
    if (!noteId) return;
    const ne = EntryState.noteEditors.find(e => e.id === noteId);
    if (!ne) return;
    _removeNoteCardFromUi(ne.tempId, { markDirty: false });
}

function initQuickNote() {
    const btn = document.getElementById('btn-quick-note');
    if (btn) btn.addEventListener('click', () => openQuickNote());

    // From anywhere on the page, fields included. This is deliberately NOT
    // part of setupTimerHotkeys(): that handler skips INPUT, TEXTAREA and
    // contentEditable on purpose, which is right for a timer and wrong for
    // this -- the moment a student wants a note is mid-sentence.
    document.addEventListener('keydown', (e) => {
        if (!isQuickNoteChord(e.key, e)) return;
        e.preventDefault();
        openQuickNote();
    });

    // A keydown inside a TinyMCE iframe never reaches this document, so
    // rich_editor.js re-emits Ctrl/Meta+Shift chords as this event on the
    // parent document; preventDefault() here cancels the original press.
    document.addEventListener('wimi:editor-shortcut', (e) => {
        const d = e.detail || {};
        if (!isQuickNoteChord(d.key, d)) return;
        e.preventDefault();
        openQuickNote();
    });
}

// =========================================================================
// Moving between entries from the keyboard (#1030)
// =========================================================================

/**
 * The entry a key in the dot row moves to, or null for a key the row does not
 * use. Clamped at both ends: the row does not wrap, so End then Right stays
 * on the last entry.
 */
function entryDotsTarget(key, current, total) {
    if (total < 1) return null;
    switch (key) {
        case 'ArrowLeft': return Math.max(0, current - 1);
        case 'ArrowRight': return Math.min(total - 1, current + 1);
        case 'Home': return 0;
        case 'End': return total - 1;
        default: return null;
    }
}

/** Is this keydown the step-between-entries chord? Alt+PageUp or Alt+PageDown, nothing else held. */
function entryStepOf(key, mods) {
    if (!mods.altKey || mods.ctrlKey || mods.metaKey || mods.shiftKey) return 0;
    if (key === 'PageUp') return -1;
    if (key === 'PageDown') return 1;
    return 0;
}

/**
 * Move to another entry through the same path a dot press takes, so the
 * unsaved-changes question (#267) and everything after it are unchanged.
 * Says nothing and does nothing when the target is where the form already
 * is, while a move is already under way, before the form is released, or
 * over an open dialog.
 */
async function goToEntryFromKeyboard(index, { refocusDots = false } = {}) {
    if (!EntryState.isFormReady || EntryState.isNavigating) return false;
    if (window.ModalDialog && window.ModalDialog.openSurfaces().length > 0) return false;
    if (index === null || index === EntryState.currentEntryIndex) return false;
    EntryState.refocusDotAfterRender = refocusDots;
    try {
        await navigateToEntry(index);
    } finally {
        EntryState.refocusDotAfterRender = false;
    }
    return true;
}

/** Left/Right/Home/End in the dot row select the entry, as pressing its dot does. */
function handleEntryDotsKey(e) {
    if (e.altKey || e.ctrlKey || e.metaKey || e.shiftKey) return;
    const target = entryDotsTarget(e.key, EntryState.currentEntryIndex, getEntrySlotCount());
    if (target === null) return;
    e.preventDefault();
    goToEntryFromKeyboard(target, { refocusDots: true });
}

/**
 * Alt+PageUp / Alt+PageDown from anywhere on the page. Returns whether the
 * chord was taken, so the editor's forwarded copy can cancel the original.
 */
function handleEntryStepChord(key, mods) {
    const step = entryStepOf(key, mods);
    if (!step) return false;
    // A timer hotkey the student set on this very chord keeps it (Settings ->
    // timer hotkeys). The student chose that binding; this one is a default.
    const combo = (step < 0 ? 'Alt+PageUp' : 'Alt+PageDown');
    if (EntryState.timerHotkeyCombos && EntryState.timerHotkeyCombos.has(combo)) return false;
    const total = getEntrySlotCount();
    const target = Math.min(total - 1, Math.max(0, EntryState.currentEntryIndex + step));
    // At either end there is nowhere to go; the chord is still the page's,
    // so the browser does not page-scroll instead.
    goToEntryFromKeyboard(target);
    return true;
}

/**
 * Where a plain Left or Right already means something, so it must not change
 * the entry: typing in a field (input, textarea, select, the rich editors'
 * own documents never reach here), and a widget that uses the arrows itself
 * (the Result radio group, the More menu, a listbox, the dot row's own
 * toolbar, which has its handler above).
 */
const ARROW_KEY_OWNERS = '[role="radiogroup"], [role="radio"], [role="menu"], '
    + '[role="menuitem"], [role="menubar"], [role="listbox"], [role="option"], '
    + '[role="tablist"], [role="tab"], [role="toolbar"], [role="slider"], '
    + '[role="spinbutton"], [role="combobox"], [role="grid"], [role="tree"], '
    + '[role="treeitem"]';

function arrowKeyBelongsToTarget(target) {
    if (!target || target === document.body || target === document.documentElement) {
        return false;
    }
    if (target.isContentEditable) return true;
    const tag = target.tagName;
    if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || tag === 'IFRAME') {
        return true;
    }
    return !!(target.closest && target.closest(ARROW_KEY_OWNERS));
}

/**
 * Plain Left / Right anywhere on the page that is not a field (owner,
 * 2026-11-27, widening #1030): the previous or the next entry, through the
 * same path as a dot press, so unsaved changes still ask first. Up and Down
 * keep scrolling the page. Clamped at both ends, like the chord.
 */
function handleEntryArrowKey(e) {
    if (e.defaultPrevented) return false;
    if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return false;
    if (e.altKey || e.ctrlKey || e.metaKey || e.shiftKey) return false;
    if (arrowKeyBelongsToTarget(e.target)) return false;
    // A timer hotkey the student set on a bare arrow keeps it, as for the chord.
    if (EntryState.timerHotkeyCombos && EntryState.timerHotkeyCombos.has(e.key)) return false;
    const total = getEntrySlotCount();
    const step = e.key === 'ArrowLeft' ? -1 : 1;
    const target = Math.min(total - 1, Math.max(0, EntryState.currentEntryIndex + step));
    goToEntryFromKeyboard(target);
    return true;
}

function initEntryKeyboardNavigation() {
    document.getElementById('entry-dots')?.addEventListener('keydown', handleEntryDotsKey);

    document.addEventListener('keydown', (e) => {
        if (handleEntryArrowKey(e)) e.preventDefault();
    });

    document.addEventListener('keydown', (e) => {
        if (handleEntryStepChord(e.key, e)) e.preventDefault();
    });

    // A keydown inside a TinyMCE iframe never reaches this document;
    // rich_editor.js forwards Alt+PageUp/PageDown as this event, as it does
    // Ctrl+Shift+N, and preventDefault() here cancels the original press.
    document.addEventListener('wimi:editor-shortcut', (e) => {
        const d = e.detail || {};
        if (handleEntryStepChord(d.key, d)) e.preventDefault();
    });
}

function initAddEntries() {
    document.getElementById('btn-add-entries')?.addEventListener('click', toggleAddEntriesPopover);
    initQuestionBankButton();
    document.getElementById('add-entries-confirm')?.addEventListener('click', confirmAddEntries);
    document.getElementById('add-entries-cancel')?.addEventListener('click', () => {
        document.getElementById('add-entries-popover').style.display = 'none';
    });

    // Close popover on outside click
    document.addEventListener('mousedown', (e) => {
        const popover = document.getElementById('add-entries-popover');
        const btn = document.getElementById('btn-add-entries');
        const more = document.getElementById('btn-entry-more');
        if (popover && popover.style.display !== 'none' &&
            !popover.contains(e.target) && !btn?.contains(e.target)
            && !more?.contains(e.target)) {
            popover.style.display = 'none';
        }
    });

    // Enter key submits
    document.getElementById('add-entries-count')?.addEventListener('keydown', (e) => {
        if (e.key === 'Enter') {
            e.preventDefault();
            confirmAddEntries();
        }
    });
}

// =========================================================================
// Session Countdown Timer
// =========================================================================

async function initSessionTimer() {
    const session = EntryState.session;
    if (!session || !session.session_duration_minutes) return;

    const timerEl = document.getElementById('session-timer');
    const pauseBtn = document.getElementById('btn-timer-pause');
    const newRoundBtn = document.getElementById('btn-new-round');
    if (!timerEl) return;

    timerEl.style.display = 'flex';

    // Load user preferences for timer display size & break intervals
    try {
        const prefs = await api.getUserPreferences();
        EntryState.userPreferences = prefs;
        if (prefs && prefs.timer_display_size === 'large') {
            timerEl.classList.add('timer-large');
        }
    } catch (err) {
        console.warn('Failed to load user preferences for timer:', err);
    }

    // Load active round from session response
    const round = session.active_round || null;
    EntryState.activeRound = round;

    if (round) {
        // Active round exists — show pause button, hide new-round button
        pauseBtn.style.display = '';
        newRoundBtn.style.display = 'none';

        EntryState.timerPaused = !!round.timer_paused_at;

        // Auto-resume if timer was auto-paused on previous navigation away
        const autoPauseKey = `wimi_timer_auto_paused_${EntryState.sessionId}`;
        if (sessionStorage.getItem(autoPauseKey) && EntryState.timerPaused) {
            sessionStorage.removeItem(autoPauseKey);
            try {
                const result = await api.unpauseRoundTimer(round.id);
                if (result) {
                    round.total_break_seconds = result.total_break_seconds;
                    round.timer_paused_at = result.timer_paused_at;
                }
                EntryState.timerPaused = false;
            } catch (err) {
                console.warn('Failed to auto-resume timer on return:', err);
            }
        }

        if (EntryState.timerPaused) {
            timerEl.classList.add('timer-paused');
            setTimerPauseAffordance('resume');
        }
        EntryState.timerExpired = false;
    } else {
        // No active round (all ended or none) — show new-round button
        pauseBtn.style.display = 'none';
        newRoundBtn.style.display = '';
        EntryState.timerExpired = true;
        timerEl.classList.add('timer-expired');
        document.getElementById('timer-display').textContent = '00:00';
    }

    updateRoundIndicator();

    pauseBtn.addEventListener('click', toggleTimerPause);
    const takeBreakBtn = document.getElementById('btn-take-break');
    if (takeBreakBtn) takeBreakBtn.addEventListener('click', openTakeBreakDialog);
    newRoundBtn.addEventListener('click', showNewRoundDialog);

    updateTimerDisplay();
    EntryState.timerIntervalId = setInterval(updateTimerDisplay, 1000);
}

/**
 * Normalize a SQLite datetime string to a valid ISO 8601 UTC string.
 * SQLite datetime('now') returns "2026-03-12 14:30:00" (space, no T, no Z).
 * JS Date requires "2026-03-12T14:30:00Z" for reliable cross-engine parsing.
 */
function toISOUTC(str) {
    if (!str) return str;
    return str.replace(' ', 'T').replace(/T(\d{2}:\d{2}:\d{2})$/, 'T$1Z');
}

function calculateRemainingSeconds() {
    const round = EntryState.activeRound;
    if (!round) return null;

    const startedAt = new Date(toISOUTC(round.started_at)).getTime();
    const totalDurationSec = round.duration_minutes * 60;
    const breakSeconds = round.total_break_seconds || 0;

    let referenceTime;
    if (EntryState.timerPaused && round.timer_paused_at) {
        referenceTime = new Date(toISOUTC(round.timer_paused_at)).getTime();
    } else {
        referenceTime = Date.now();
    }

    const elapsedSec = (referenceTime - startedAt) / 1000;
    const effectiveElapsed = elapsedSec - breakSeconds;
    return totalDurationSec - effectiveElapsed;
}

function updateTimerDisplay() {
    const displayEl = document.getElementById('timer-display');
    const timerEl = document.getElementById('session-timer');
    if (!displayEl || !timerEl) return;

    // Break countdown mode
    if (EntryState.breakActive && EntryState.breakEndTime) {
        const breakRemaining = (EntryState.breakEndTime - Date.now()) / 1000;
        timerEl.classList.remove('timer-warning', 'timer-critical', 'timer-expired');
        timerEl.classList.add('timer-break');

        if (breakRemaining <= 0) {
            endBreak(false);
            return;
        }

        const bSec = Math.ceil(breakRemaining);
        const bMin = Math.floor(bSec / 60);
        const bS = bSec % 60;
        displayEl.textContent = `${String(bMin).padStart(2, '0')}:${String(bS).padStart(2, '0')}`;
        return;
    }

    const remaining = calculateRemainingSeconds();
    if (remaining === null) return;

    timerEl.classList.remove('timer-warning', 'timer-critical', 'timer-expired', 'timer-break');

    if (remaining <= 0) {
        displayEl.textContent = '00:00';
        timerEl.classList.add('timer-expired');

        if (!EntryState.timerExpired) {
            EntryState.timerExpired = true;
            // End the round on the backend
            const endedRoundNumber = EntryState.activeRound ? EntryState.activeRound.round_number : 1;
            if (EntryState.activeRound) {
                var _endedRoundId = EntryState.activeRound.id;
                api.endTimerRound(_endedRoundId).then(function() {
                    if (window.eventBus) eventBus.emit('timer:ended', { roundId: _endedRoundId });
                }).catch(function(err) {
                    console.error('Failed to end timer round:', err);
                });
                EntryState.activeRound = null;
            }
            // Swap buttons: hide pause, show new-round
            const pauseBtn = document.getElementById('btn-timer-pause');
            const newRoundBtn = document.getElementById('btn-new-round');
            if (pauseBtn) pauseBtn.style.display = 'none';
            if (newRoundBtn) newRoundBtn.style.display = '';

            offerBreakAfterRound(endedRoundNumber);
        }
        return;
    }

    const totalSec = Math.ceil(remaining);
    const hours = Math.floor(totalSec / 3600);
    const minutes = Math.floor((totalSec % 3600) / 60);
    const seconds = totalSec % 60;

    if (hours > 0) {
        displayEl.textContent = `${hours}:${String(minutes).padStart(2, '0')}:${String(seconds).padStart(2, '0')}`;
    } else {
        displayEl.textContent = `${String(minutes).padStart(2, '0')}:${String(seconds).padStart(2, '0')}`;
    }

    if (remaining < 60) {
        timerEl.classList.add('timer-critical');
    } else if (remaining < 300) {
        timerEl.classList.add('timer-warning');
    }
}

async function toggleTimerPause() {
    const round = EntryState.activeRound;
    if (!round) return;

    const timerEl = document.getElementById('session-timer');
    if (!timerEl) return;

    try {
        let result;
        if (EntryState.timerPaused) {
            result = await api.unpauseRoundTimer(round.id);
            EntryState.timerPaused = false;
            timerEl.classList.remove('timer-paused');
            setTimerPauseAffordance('pause');
            if (window.eventBus) eventBus.emit('timer:resumed', { roundId: round.id });
        } else {
            result = await api.pauseRoundTimer(round.id);
            EntryState.timerPaused = true;
            timerEl.classList.add('timer-paused');
            setTimerPauseAffordance('resume');
            if (window.eventBus) eventBus.emit('timer:paused', { roundId: round.id });
        }

        if (result) {
            EntryState.activeRound.total_break_seconds = result.total_break_seconds;
            EntryState.activeRound.timer_paused_at = result.timer_paused_at;
        }

        updateTimerDisplay();
    } catch (err) {
        console.error('Failed to toggle timer pause:', err);
    }
}

function updateRoundIndicator() {
    const el = document.getElementById('round-indicator');
    if (!el) return;
    const round = EntryState.activeRound;
    // Also check completed rounds to determine highest round_number
    // For simplicity, derive from activeRound or hide if round 1
    if (round && round.round_number > 1) {
        el.textContent = `R${round.round_number}`;
        el.style.display = '';
    } else {
        el.style.display = 'none';
    }
}

function showNewRoundDialog() {
    const overlay = document.getElementById('new-round-dialog-overlay');
    const input = document.getElementById('new-round-duration');
    if (!overlay || !input) return;

    // Pre-fill with session default duration
    const defaultMin = (EntryState.session && EntryState.session.session_duration_minutes) || 30;
    input.value = defaultMin;
    overlay.style.display = 'flex';
    input.focus();
    input.select();
}

async function startNewRound() {
    const input = document.getElementById('new-round-duration');
    const overlay = document.getElementById('new-round-dialog-overlay');
    const duration = parseInt(input.value, 10);
    if (!duration || duration < 1) {
        Toast.error('Invalid Duration', 'Please enter a positive number of minutes.');
        return;
    }

    overlay.style.display = 'none';

    try {
        const round = await api.createTimerRound(EntryState.sessionId, duration);
        if (!round) {
            Toast.error('Error', 'Failed to create new timer round.');
            return;
        }
        if (window.eventBus) eventBus.emit('timer:started', { roundId: round.id, sessionId: EntryState.sessionId });
        EntryState.activeRound = round;
        EntryState.timerExpired = false;
        EntryState.timerPaused = false;

        const timerEl = document.getElementById('session-timer');
        const pauseBtn = document.getElementById('btn-timer-pause');
        const newRoundBtn = document.getElementById('btn-new-round');

        if (timerEl) timerEl.classList.remove('timer-expired', 'timer-paused', 'timer-warning', 'timer-critical');
        if (pauseBtn) { pauseBtn.style.display = ''; }
        if (newRoundBtn) { newRoundBtn.style.display = 'none'; }
        // Was `iconEl.innerHTML = pause glyph` alone, which left the tooltip
        // reading "Resume timer" over a pause icon when a round ended while
        // paused. The helper keeps glyph, tooltip and name together.
        setTimerPauseAffordance('pause');

        updateRoundIndicator();
        updateTimerDisplay();

        Toast.success('New Round', `Round ${round.round_number} started (${duration} min).`);
    } catch (err) {
        console.error('Failed to start new round:', err);
        Toast.error('Error', 'Failed to start new timer round.');
    }
}

function cancelNewRound() {
    const overlay = document.getElementById('new-round-dialog-overlay');
    if (overlay) overlay.style.display = 'none';
}

function showRoundCompleteOverlay(roundNumber) {
    const overlay = document.getElementById('round-complete-overlay');
    if (!overlay) return;

    const prefs = EntryState.userPreferences || {};
    const longBreakInterval = prefs.long_break_interval_rounds || 4;
    const isLongBreak = roundNumber > 0 && (roundNumber % longBreakInterval === 0);

    const messageEl = document.getElementById('round-complete-message');
    const breakInput = document.getElementById('break-duration-input');

    if (isLongBreak) {
        messageEl.textContent = `You've completed ${roundNumber} rounds — time for a long break!`;
        breakInput.value = prefs.default_long_break_minutes || 15;
    } else {
        messageEl.textContent = 'Great work! Take a short break.';
        breakInput.value = prefs.default_break_interval_minutes || 5;
    }

    overlay.style.display = 'flex';
    breakInput.focus();
    breakInput.select();
}

function startBreakFromModal() {
    const breakInput = document.getElementById('break-duration-input');
    const overlay = document.getElementById('round-complete-overlay');
    const duration = parseInt(breakInput.value, 10);
    if (!duration || duration < 1) {
        Toast.error('Invalid Duration', 'Please enter a positive number of minutes.');
        return;
    }

    overlay.style.display = 'none';
    beginBreak(duration, { midRound: false, pausedRound: false });
}

/**
 * The end of a round offers a break unless the student has said they take
 * breaks only when they choose (manual_break_control, #504). Either way the
 * Take a break button beside the timer stays available.
 */
function offerBreakAfterRound(roundNumber) {
    const prefs = EntryState.userPreferences || {};
    if (prefs.manual_break_control) {
        Toast.info('Round Complete', 'Take a break whenever you like, or start the next round.');
        return;
    }
    showRoundCompleteOverlay(roundNumber);
}

/** Glyph, tooltip and accessible name of the break button, together (#306). */
function setTakeBreakAffordance(onBreak) {
    const btn = document.getElementById('btn-take-break');
    const icon = document.getElementById('take-break-icon');
    if (!btn) return;
    const label = onBreak ? 'End break' : 'Take a break';
    btn.title = label;
    btn.setAttribute('aria-label', label);
    if (icon) icon.innerHTML = onBreak ? '&#x23F9;' : '&#x2615;';
}

function openTakeBreakDialog() {
    if (EntryState.breakActive) {
        endBreak(true);
        return;
    }
    const overlay = document.getElementById('take-break-dialog-overlay');
    const input = document.getElementById('take-break-duration');
    if (!overlay || !input) return;
    const prefs = EntryState.userPreferences || {};
    input.value = prefs.default_break_interval_minutes || 5;

    // The message has to name the state the student is actually in. Mid-round
    // there is a clock to stop and the static text is right; BETWEEN rounds
    // there is none, and the shipped sentence promised one anyway -- a surface
    // stating what it does not know (#174, #289). The Round Complete dialog
    // next door already rewrites its own message for short-versus-long, so
    // this is the same treatment rather than a new mechanism.
    const messageEl = document.getElementById('take-break-message');
    if (messageEl) {
        const midRound = !!(EntryState.activeRound && !EntryState.timerExpired);
        messageEl.textContent = midRound
            ? "The round's clock stops while you are away and starts again when the break ends."
            : 'No round is running, so there is no clock to stop. The break is '
              + 'recorded and you can start the next round when you come back.';
    }

    overlay.style.display = 'flex';
    input.focus();
    input.select();
}

function cancelTakeBreak() {
    const overlay = document.getElementById('take-break-dialog-overlay');
    if (overlay) overlay.style.display = 'none';
}

async function startTakeBreak() {
    const input = document.getElementById('take-break-duration');
    const duration = parseInt(input && input.value, 10);
    if (!duration || duration < 1) {
        Toast.error('Invalid Duration', 'Please enter a positive number of minutes.');
        return;
    }
    cancelTakeBreak();

    const round = EntryState.activeRound;
    const midRound = !!round && !EntryState.timerExpired;
    let pausedRound = false;
    if (midRound && !EntryState.timerPaused) {
        // Stop the round's clock through the same path as Pause, so the
        // break is recorded in the round's total_break_seconds.
        try {
            const result = await api.pauseRoundTimer(round.id);
            if (result) {
                round.total_break_seconds = result.total_break_seconds;
                round.timer_paused_at = result.timer_paused_at;
            }
            EntryState.timerPaused = true;
            pausedRound = true;
            if (window.eventBus) eventBus.emit('timer:paused', { roundId: round.id });
        } catch (err) {
            console.error('Failed to pause the round for a break:', err);
            Toast.error('Break Not Started', 'The round could not be paused, so no break was started.');
            return;
        }
    }
    beginBreak(duration, { midRound, pausedRound });
}

function beginBreak(duration, { midRound, pausedRound }) {
    EntryState.breakActive = true;
    EntryState.breakEndTime = Date.now() + duration * 60000;
    EntryState.breakMidRound = midRound;
    EntryState.breakPausedRound = pausedRound;

    const timerEl = document.getElementById('session-timer');
    if (timerEl) {
        timerEl.classList.remove('timer-expired', 'timer-warning', 'timer-critical', 'timer-paused');
        timerEl.classList.add('timer-break');
    }

    // Hide pause and new-round buttons during break
    const pauseBtn = document.getElementById('btn-timer-pause');
    const newRoundBtn = document.getElementById('btn-new-round');
    if (pauseBtn) pauseBtn.style.display = 'none';
    if (newRoundBtn) newRoundBtn.style.display = 'none';
    setTakeBreakAffordance(true);

    Toast.info('Break Started', `${duration} minute break started.`);
    updateTimerDisplay();
}

/**
 * End the break, on time or early. A mid-round break gives the round its
 * clock back -- if this break stopped it; a round the student had paused
 * themselves stays paused. A break between rounds offers the next round.
 */
async function endBreak(early) {
    if (!EntryState.breakActive) return;
    EntryState.breakActive = false;
    EntryState.breakEndTime = null;
    setTakeBreakAffordance(false);

    const timerEl = document.getElementById('session-timer');
    if (timerEl) timerEl.classList.remove('timer-break');
    const pauseBtn = document.getElementById('btn-timer-pause');
    const newRoundBtn = document.getElementById('btn-new-round');

    const round = EntryState.activeRound;
    if (EntryState.breakMidRound && round) {
        if (EntryState.breakPausedRound) {
            try {
                const result = await api.unpauseRoundTimer(round.id);
                if (result) {
                    round.total_break_seconds = result.total_break_seconds;
                    round.timer_paused_at = result.timer_paused_at;
                }
                EntryState.timerPaused = false;
                setTimerPauseAffordance('pause');
                if (window.eventBus) eventBus.emit('timer:resumed', { roundId: round.id });
            } catch (err) {
                console.error('Failed to resume the round after a break:', err);
            }
        }
        if (timerEl && EntryState.timerPaused) timerEl.classList.add('timer-paused');
        if (pauseBtn) pauseBtn.style.display = '';
        Toast.info(early ? 'Break Ended' : 'Break Over',
            EntryState.timerPaused ? 'The round is still paused.' : "The round's clock is running again.");
    } else {
        if (newRoundBtn) newRoundBtn.style.display = '';
        Toast.info(early ? 'Break Ended' : 'Break Over', 'Ready for the next round?');
        showNewRoundDialog();
    }
    EntryState.breakMidRound = false;
    EntryState.breakPausedRound = false;
    updateTimerDisplay();
}

function skipBreakNewRound() {
    const overlay = document.getElementById('round-complete-overlay');
    if (overlay) overlay.style.display = 'none';
    showNewRoundDialog();
}

function endTimerFromModal() {
    const overlay = document.getElementById('round-complete-overlay');
    if (overlay) overlay.style.display = 'none';
    // Timer stays expired, user can click refresh to reopen overlay later
}

async function endCurrentRoundEarly() {
    const round = EntryState.activeRound;
    if (!round) return;

    try {
        await api.endTimerRound(round.id);
        if (window.eventBus) eventBus.emit('timer:ended', { roundId: round.id });
    } catch (err) {
        console.error('Failed to end timer round early:', err);
    }

    const endedRoundNumber = round.round_number || 1;
    EntryState.activeRound = null;
    EntryState.timerExpired = true;
    EntryState.timerPaused = false;

    const timerEl = document.getElementById('session-timer');
    if (timerEl) {
        timerEl.classList.remove('timer-warning', 'timer-critical', 'timer-paused');
        timerEl.classList.add('timer-expired');
    }
    const displayEl = document.getElementById('timer-display');
    if (displayEl) displayEl.textContent = '00:00';

    const pauseBtn = document.getElementById('btn-timer-pause');
    const newRoundBtn = document.getElementById('btn-new-round');
    if (pauseBtn) pauseBtn.style.display = 'none';
    if (newRoundBtn) newRoundBtn.style.display = '';

    offerBreakAfterRound(endedRoundNumber);
}

function _buildComboString(e) {
    const parts = [];
    if (e.ctrlKey) parts.push('Ctrl');
    if (e.altKey) parts.push('Alt');
    if (e.shiftKey) parts.push('Shift');
    if (e.metaKey) parts.push('Meta');

    let key = e.key;
    if (key === ' ') key = 'Space';
    else if (key.length === 1) key = key.toUpperCase();

    parts.push(key);
    return parts.join('+');
}

function setupTimerHotkeys() {
    // Remove previous handler if re-initializing
    if (EntryState._timerHotkeyHandler) {
        document.removeEventListener('keydown', EntryState._timerHotkeyHandler);
        EntryState._timerHotkeyHandler = null;
    }

    const prefs = EntryState.userPreferences || {};
    const bindings = {};

    if (prefs.hotkey_timer_pause_resume) {
        bindings[prefs.hotkey_timer_pause_resume] = toggleTimerPause;
    }
    if (prefs.hotkey_timer_new_round) {
        bindings[prefs.hotkey_timer_new_round] = showNewRoundDialog;
    }
    if (prefs.hotkey_timer_end_round) {
        bindings[prefs.hotkey_timer_end_round] = endCurrentRoundEarly;
    }

    // #1030: Alt+PageUp/PageDown step between entries unless the student
    // bound one of them to the timer, which then keeps it everywhere.
    EntryState.timerHotkeyCombos = new Set(Object.keys(bindings));

    if (Object.keys(bindings).length === 0) return;

    const handler = (e) => {
        // Skip when focused in form fields or contentEditable
        const tag = document.activeElement?.tagName;
        if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return;
        if (document.activeElement?.isContentEditable) return;

        // Skip when any modal overlay is visible
        const overlays = document.querySelectorAll('[id$="-overlay"], .modal-overlay');
        for (const ov of overlays) {
            if (ov.style.display && ov.style.display !== 'none') return;
        }

        const combo = _buildComboString(e);
        const action = bindings[combo];
        if (action) {
            e.preventDefault();
            e.stopPropagation();
            action();
        }
    };

    document.addEventListener('keydown', handler);
    EntryState._timerHotkeyHandler = handler;
}

async function autoSuspendTimerForNavigation() {
    if (EntryState.activeRound && !EntryState.timerPaused && !EntryState.timerExpired) {
        const key = `wimi_timer_auto_paused_${EntryState.sessionId}`;
        sessionStorage.setItem(key, 'true');
        try {
            const result = await api.pauseRoundTimer(EntryState.activeRound.id);
            if (result) {
                EntryState.activeRound.total_break_seconds = result.total_break_seconds;
                EntryState.activeRound.timer_paused_at = result.timer_paused_at;
            }
            EntryState.timerPaused = true;
        } catch (err) {
            console.warn('Failed to auto-pause timer on navigation:', err);
        }
    }
}

function stopSessionTimer() {
    if (EntryState.timerIntervalId) {
        clearInterval(EntryState.timerIntervalId);
        EntryState.timerIntervalId = null;
    }
}

// =========================================================================
// Expose Global Functions
// =========================================================================

window.selectSubject = selectSubject;
window.removeSubject = removeSubject;
window.openQuickAddSubject = openQuickAddSubject;
window.toggleTag = toggleTag;
window.removeTag = removeTag;
window.selectTagFromDropdown = selectTagFromDropdown;
window.createTagInline = createTagInline;
window.updateSelectedCreateGroup = updateSelectedCreateGroup;
window.navigateToEntry = navigateToEntry;
window.dismissKeyboardHint = dismissKeyboardHint;
window.startNewRound = startNewRound;
window.cancelNewRound = cancelNewRound;
window.openQuickNote = openQuickNote;


// =========================================================================
// What the assistant entered (#1117 Wave 3; owner's decisions 2-5)
// =========================================================================
//
// An assistant's entry is made at once (Wave 2) and saved as a draft for the
// student to go through (`assistant_review`, m057). This form opens it like
// any other entry and draws an "Entered by the AI assistant" bubble
// (assistant_mark.js) under each field the assistant filled. A bubble stays
// until the student edits that field, and the edit handler says so
// (`assistantFieldEdited`); nothing is inferred from the data, so a student
// who only reads the entry keeps every bubble (decision 3). The autosave
// writes the student's typing as it always has (decision 5); only their own
// Save -- Save & Next, Save as Draft, Got it right -- ends the review
// (`finishAssistantReview`, decision 4).
//
// This replaced #984 Wave 5's prefill (an entry PROPOSAL filled into the
// form and saved by the student's Save), which retired with this wave: an
// entry no longer waits for the form.

/** Where each marked field's bubble goes: after the field's own line. */
function assistantFieldLine(id) {
    const el = document.getElementById(id);
    return el ? (el.closest('.fact-line') || el) : null;
}

function assistantWritingLabel(editorId) {
    return document.querySelector(`label[for="${editorId}"]`);
}

/** The entry fields a mark can name (Op.marks), in the form's order. */
const ASSISTANT_ENTRY_FIELDS = [
    ['question_id', () => assistantFieldLine('question-id'), 'Question ID'],
    ['is_correct', () => (isLoggedSession() ? assistantFieldLine('entry-result') : null), 'Result'],
    ['perceived_difficulty', () => assistantFieldLine('difficulty-rating'), 'Perceived Difficulty'],
    ['user_answer', () => assistantFieldLine('user-answer'), 'Your Answer'],
    ['correct_answer', () => assistantFieldLine('correct-answer'), 'Correct Answer'],
    ['time_spent_seconds', () => assistantFieldLine('time-spent'), 'Time Spent'],
    ['primary_subject_ids', () => assistantFieldLine('primary-subjects-chips'), 'Primary Subject(s)'],
    ['secondary_subject_ids', () => assistantFieldLine('secondary-subjects-chips'), 'Secondary Subject(s)'],
    ['tag_ids', () => assistantFieldLine('tags-chips'), 'Tags'],
    ['reflection', () => assistantWritingLabel('reflection-editor'), 'the reflection'],
    ['explanation', () => assistantWritingLabel('explanation-editor'), 'the explanation']
];

/** What Undo does for an operation that made a whole entry (or more). */
const ASSISTANT_UNDO_CONFIRM = {
    'entry.create': {
        text: 'Undo removes this whole entry, which the assistant made.',
        label: 'Remove the entry'
    },
    'entry.block_results': {
        text: 'Undo takes back the whole block of results the assistant logged, every entry in it.',
        label: 'Take back the block'
    },
    'import.session': {
        text: 'Undo removes the whole session the assistant imported, with every entry in it.',
        label: 'Remove the session'
    }
};

/** The operations whose Undo removes the entry on screen. */
const ASSISTANT_UNDO_REMOVES_ENTRY = new Set(['entry.create', 'entry.block_results', 'import.session']);

/**
 * Tell ai_screen.js what this page is. `isDirty` is the SAME flag the
 * beforeunload guard below reads: a page that tells the assistant it is
 * clean must be one that unloads without the modal, or an assistant's move
 * would raise it and wedge the tab. Called before the first await, so a
 * command that arrives while the form loads is refused screen_not_ready.
 */
function initAssistantScreen() {
    if (typeof AiScreen === 'undefined') return;
    AiScreen.register({
        route: 'entry-form',
        isReady: () => EntryState.isFormReady,
        isDirty: () => EntryState.isDirty
    });
    watchForStudentEdit();
}

/**
 * The plain fields' edits, from trusted input only: a scripted value or a
 * synthetic event (custom-select.js, dropdown_keyboard.js) is not the
 * student's and clears no bubble. Chips, difficulty, Result and the two
 * editors report from their own handlers.
 */
function watchForStudentEdit() {
    const form = document.getElementById('entry-form');
    if (!form) return;
    const byId = {
        'question-id': 'question_id',
        'user-answer': 'user_answer',
        'correct-answer': 'correct_answer',
        'time-spent': 'time_spent_seconds',
        'time-unit': 'time_spent_seconds'
    };
    const onEdit = (e) => {
        if (!e.isTrusted || !e.target) return;
        const field = byId[e.target.id];
        if (field) assistantFieldEdited(field);
    };
    form.addEventListener('input', onEdit, true);
    form.addEventListener('change', onEdit, true);
}

/** Take every bubble off the form; the marks themselves are untouched. */
function clearAssistantMarksFromForm() {
    EntryState.assistantMarksToken += 1;
    EntryState.assistantMarks = [];
    if (typeof AssistantMark !== 'undefined') {
        // Only the form's own field bubbles: an image's caption bubble
        // (media_upload.js) lives in the same form and is its own.
        AssistantMark.unmountAll(document.getElementById('entry-form') || document, 'entry-mark-');
    }
}

/** Read the marks on the entry on screen and draw them. */
async function refreshAssistantMarks() {
    const entryId = EntryState.currentEntry && EntryState.currentEntry.id;
    const token = ++EntryState.assistantMarksToken;
    if (typeof AssistantMark === 'undefined' || !entryId) return;
    let marks;
    try {
        const data = await api.getAssistantMarks('entry', [entryId]);
        marks = (data && data.marks) || [];
    } catch (err) {
        // A failed read draws nothing: no bubble is better than a wrong one.
        console.warn('Could not read the assistant\'s marks:', err);
        return;
    }
    if (token !== EntryState.assistantMarksToken
            || !EntryState.currentEntry || EntryState.currentEntry.id !== entryId) return;
    EntryState.assistantMarks = marks;
    drawAssistantMarks();
}

function drawAssistantMarks() {
    const form = document.getElementById('entry-form') || document;
    AssistantMark.unmountAll(form, 'entry-mark-');
    const latest = AssistantMark.latestByField(EntryState.assistantMarks);
    for (const [field, anchorOf, label] of ASSISTANT_ENTRY_FIELDS) {
        const mark = latest[field];
        if (!mark) continue;
        const anchor = anchorOf();
        if (!anchor) continue;
        AssistantMark.mount(anchor, mark, {
            key: `entry-mark-${field}`,
            fieldLabel: label,
            confirm: ASSISTANT_UNDO_CONFIRM[mark.op] || null,
            beforeUndo: () => (EntryState.isDirty
                ? 'Save your own changes first. Undo puts back only what the assistant changed, and only while nobody has changed it since.'
                : null),
            onUndone: (result, m) => afterAssistantUndo(result, m),
            onRefused: (message) => Toast.warning('Not undone', message)
        });
    }
}

/**
 * The student edited `field` of the entry on screen: its bubble goes, and
 * the mark is cleared in the store (decision 3). A field with no mark costs
 * nothing, so every edit site may call this.
 */
function assistantFieldEdited(field) {
    const entryId = EntryState.currentEntry && EntryState.currentEntry.id;
    if (!entryId || !EntryState.assistantMarks.some(m => m.field === field)) return;
    EntryState.assistantMarks = EntryState.assistantMarks.filter(m => m.field !== field);
    if (typeof AssistantMark !== 'undefined') AssistantMark.unmount(`entry-mark-${field}`);
    api.clearAssistantMarks('entry', entryId, field).catch(err => {
        console.warn('Could not clear the assistant\'s mark:', err);
    });
}

/**
 * The student's own Save of an entry the assistant made: it stops being a
 * draft to go through, and is a draft now only if it is missing something.
 */
async function finishAssistantReviewOfCurrentEntry() {
    const entry = EntryState.currentEntry;
    if (!entry || !entry.id || !entry.assistant_review) return;
    try {
        const done = await api.finishAssistantReview(entry.id);
        entry.assistant_review = !!(done && done.assistant_review);
        if (done && 'is_draft' in done) entry.is_draft = !!done.is_draft;
    } catch (err) {
        Toast.warning('Still marked to review', err.message || String(err));
    }
}

/** After a bubble's Undo worked: show what is there now. */
async function afterAssistantUndo(result, mark) {
    Toast.success('Undone', (result && result.message) || 'The assistant\'s change was undone.');
    EntryState.isDirty = false;
    if (mark.op === 'import.session') {
        // The session itself is gone: there is nothing left to show here.
        setTimeout(() => { window.location.href = 'index.html'; }, 1200);
        return;
    }
    if (ASSISTANT_UNDO_REMOVES_ENTRY.has(mark.op)) {
        EntryState.currentEntry = null;
        await loadSessionEntries();
        const slots = getEntrySlotCount();
        const first = firstUnfinishedSlot(slots);
        await navigateToEntry(first >= 0 ? first
            : Math.max(0, Math.min(EntryState.currentEntryIndex, slots - 1)));
        return;
    }
    const entryId = EntryState.currentEntry && EntryState.currentEntry.id;
    if (entryId) await loadExistingEntry(entryId);
    await loadSessionEntries();
    renderEntryNavigation(false);
    markClean();
}

/**
 * An assistant change was applied (assistantEvent `applied`, Wave 2). If it
 * marked the entry on screen, or added one to this session, show it -- but
 * only while the form holds nothing of the student's: the page never
 * discards their edits (#984 Wave 5's rule). A dirty form keeps what it
 * has and says why.
 */
function listenForAssistantChanges() {
    // #1193 Wave 11: through the shared watcher, so a burst of changes (a
    // block of results, an import) is one redraw, and a change that lands
    // while the form is still loading or moving is shown once it settles
    // rather than dropped.
    if (typeof AssistantRedraw !== 'undefined') {
        AssistantRedraw.watch({
            name: 'entry-form',
            kinds: ['entry'],
            redraw: (marks) => onAssistantChangedEntries(
                new Set(marks.map(m => Number(m.target_id))), marks)
        });
        return;
    }
    if (typeof api.onAssistantEvent !== 'function') return;
    api.onAssistantEvent((event) => {
        if (!event || event.kind !== 'applied') return;
        const entryMarks = (event.marks || []).filter(m => m.target_kind === 'entry');
        const ids = new Set(entryMarks.map(m => Number(m.target_id)));
        if (!ids.size) return;
        onAssistantChangedEntries(ids, entryMarks).catch(err => {
            console.warn('Could not show the assistant\'s change:', err);
        });
    });
}

/**
 * Whether every mark an assistant's change left on entry `entryId` is its
 * images' (`field === 'media'`, #1153's media.add and media.attach). Such a
 * change is already saved and is not part of the form's unsaved state, so
 * the grid can be redrawn whatever the student has typed.
 */
function assistantChangeIsOnlyImages(entryMarks, entryId) {
    const here = (entryMarks || []).filter(m => Number(m.target_id) === entryId);
    return here.length > 0 && here.every(m => m.field === 'media');
}

/**
 * Redraw the entry's images and the bubbles on them, even on a dirty form
 * (#1153 Wave 2): the images an assistant adds are saved the moment they
 * arrive, so this discards nothing the student typed, and the form stays
 * exactly as dirty or clean as it was.
 */
async function redrawAssistantImages(entryId) {
    const upload = EntryState.mediaUpload;
    if (!upload || typeof upload.reloadKeepingUnsaved !== 'function') return;
    if (upload.entryId !== entryId) upload.entryId = entryId;
    await upload.reloadKeepingUnsaved();
    if (!EntryState.currentEntry || EntryState.currentEntry.id !== entryId) return;
    EntryState.formData.media = [...(upload.mediaItems || [])];
    refreshAssistantMarks();
}

/**
 * A short highlight on the fields an assistant's change redrew on the entry
 * shown (#1193 Wave 11), beside the bubbles drawAssistantMarks() puts there.
 */
function highlightAssistantFields(entryMarks, entryId) {
    if (typeof AssistantRedraw === 'undefined') return;
    const fields = new Set((entryMarks || [])
        .filter(m => Number(m.target_id) === entryId).map(m => m.field));
    const elements = [];
    for (const [field, anchorOf] of ASSISTANT_ENTRY_FIELDS) {
        if (!fields.has(field)) continue;
        const anchor = anchorOf();
        if (!anchor) continue;
        elements.push(anchor.tagName === 'LABEL'
            ? (anchor.closest('.form-group') || anchor.parentElement || anchor) : anchor);
    }
    if (fields.has('media')) {
        const grid = document.getElementById('media-grid');
        if (grid) elements.push(grid);
    }
    if (elements.length) {
        AssistantRedraw.highlight(elements);
        AssistantRedraw.announce('The assistant changed this entry. The form shows it now.');
    }
}

async function onAssistantChangedEntries(ids, entryMarks) {
    // Not yet: the watcher asks again a moment later (#1193 Wave 11).
    if (!EntryState.isFormReady || EntryState.isNavigating) return false;
    const onScreen = EntryState.currentEntry && EntryState.currentEntry.id;
    const known = new Set((EntryState.entries || []).map(e => e.id));
    let touchesThis = onScreen && ids.has(onScreen);
    const maybeNew = [...ids].some(id => !known.has(id));
    if (!touchesThis && !maybeNew) return;
    if (touchesThis && assistantChangeIsOnlyImages(entryMarks, onScreen)) {
        await redrawAssistantImages(onScreen);
        highlightAssistantFields(entryMarks, onScreen);
        if (!maybeNew) return;
        touchesThis = false;
    }
    if (EntryState.isDirty) {
        if (touchesThis) {
            Toast.info('The assistant changed this entry',
                'Your unsaved changes are kept. Save them, then open the entry again to see the assistant\'s.');
        }
        return;
    }
    await loadSessionEntries();
    if (touchesThis) {
        await loadExistingEntry(onScreen);
        highlightAssistantFields(entryMarks, onScreen);
    } else if (!EntryState.currentEntry) {
        // A blank slot the assistant has just filled: show its entry rather
        // than a form whose Save would make a second one.
        const there = entryAtSlot(EntryState.currentEntryIndex);
        if (there) await loadExistingEntry(there.id);
    }
    renderEntryNavigation(false);
    if (!EntryState.isDirty) markClean();
}

// =========================================================================
// Page Initialization
// =========================================================================

document.addEventListener('DOMContentLoaded', initializeEntryPage);

// Cleanup on page unload
window.addEventListener('beforeunload', (e) => {
    stopAutoSave();
    stopSessionTimer();

    // Best-effort auto-pause for edge cases (OS back, app close) where
    // user-initiated navigation hooks don't fire
    if (EntryState.activeRound && !EntryState.timerPaused && !EntryState.timerExpired) {
        sessionStorage.setItem(`wimi_timer_auto_paused_${EntryState.sessionId}`, 'true');
        api.pauseRoundTimer(EntryState.activeRound.id).catch(() => {});
    }

    // LOAD-BEARING, and measured (#267, #270, #271). This is not a courtesy
    // prompt -- it is the last backstop on the unload path, and the only thing
    // standing behind the residual window that no amount of reordering closes:
    // every leave path has a final `await` after it has decided the form is
    // safe, and a dictated transcript inserts asynchronously, so something can
    // always land after the last check.
    //
    // Two things had to be true for that to be worth anything, and both now
    // are. `EntryState.isDirty` has to be honest, which is what #267's guard
    // in `saveEntryAsDraft` and `saveBeforeLeaving` restored -- before them a
    // save that had been overtaken cleared the flag, so this handler was asked
    // about a form it had been told was clean and waved the student through.
    // And QtWebEngine has to honour `beforeunload` for a *scripted*
    // `location.href` assignment, which is what `handleBackButton` performs;
    // it does, confirmed by catching `Page.javascriptDialogOpening` firing
    // with `type='beforeunload'`.
    //
    // So do not remove this as dead weight or as an annoyance, and do not
    // narrow the condition. If the prompt itself ever has to go, #270's
    // residual window loses its only cover and needs closing first.
    if (EntryState.isDirty) {
        e.preventDefault();
        e.returnValue = '';
    }
});
