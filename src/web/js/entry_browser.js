/**
 * WIMI Entry Browser
 * Phase 5: Entry Review & Browsing
 * 
 * Handles browsing, filtering, and pagination of question entries.
 */

class EntryBrowser {
    /** Rows the session filter draws before it asks for a search (#980). */
    static SESSION_LIST_RENDER_LIMIT = 20;

    /**
     * Every filter, in its "not filtering" state.
     *
     * The #898 fields, each wired into all six places (this state,
     * parseUrlParams, filterParams, clearAllFilters, the chips and
     * removeFilter) -- a field missed in one of them is a half-working
     * filter:
     *
     * - difficultyLevels: rated one of these (1-5);
     * - timeMin (inclusive) / timeMax (exclusive): seconds, either implying
     *   a recorded time; numbers, because the card's median can end in .5;
     * - missingAny: 'difficulty' and/or 'time', matching an entry missing
     *   EITHER of those named;
     * - tagMode: how several tagIds combine, 'any' or 'all';
     * - untagged: carries no error type, exclusive with tagIds;
     * - countedSubjectId / countedParentId: the subject deep dive's own
     *   counting population (primary-only), which the difficulty and time
     *   card links through. Not the Subject filter, which finds secondary
     *   tags too.
     */
    static emptyFilters() {
        return {
            searchQuery: '',
            fieldFilters: {},
            subjectIds: [],
            includeChildSubjects: false,
            subjectMode: 'or',
            tagIds: [],
            tagMode: 'any',
            untagged: false,
            difficultyLevels: [],
            timeMin: null,
            timeMax: null,
            missingAny: [],
            countedSubjectId: null,
            countedParentId: null,
            dateFrom: null,
            dateTo: null,
            sessionId: null,
            // #998: 'all', 'practice', 'practice_exam' or 'unspecified'.
            sessionKind: 'all',
            // #831 Wave 2: 'mistakes' (the default), 'all' or 'correct'.
            result: 'mistakes',
            sortBy: 'date_desc',
            isDraft: null,
            // #1117 Wave 3: only the entries an assistant made that the
            // student has not yet gone through, in the order it made them.
            assistantReview: false
        };
    }

    constructor() {
        // State
        this.examContextId = null;
        this.examName = '';
        this.entries = [];
        this.totalEntries = 0;
        this.currentPage = 1;
        this.perPage = 20;
        
        // Filter state. emptyFilters() is the one definition of "no
        // filter", used here and by clearAllFilters().
        this.filters = EntryBrowser.emptyFilters();

        // The Date preset last APPLIED (#521). The highlighted preset in the
        // dropdown is only a pending choice; this is what is in force, and
        // opening the dropdown puts the highlight back on it.
        this.appliedDatePreset = 'all';

        // Search prefix definitions for autocomplete
        this.SEARCH_PREFIXES = [
            { name: 'user_answer:', description: "User's answer" },
            { name: 'correct_answer:', description: 'Correct answer' },
            { name: 'subject:', description: 'Subject name' },
            { name: 'reflection:', description: 'Reflection text' },
            { name: 'explanation:', description: 'Explanation text' },
            { name: 'notes:', description: 'Notes content' },
            { name: 'question_id:', description: 'Question ID' }
        ];
        this.autocompleteHighlightIndex = -1;
        
        // Dropdown data
        this.subjects = [];
        this.tags = [];
        this.sessions = [];
        
        // Debounce timer for search
        this.searchDebounceTimer = null;

        // Subject tree expansion state
        this.expandedSubjectIds = new Set();

        // Selection mode state
        this.selectionMode = false;
        this.selectedEntryIds = new Set();

        // #1193 Wave 11: an assistant's change redraws the grid. Every load
        // of the student's own bumps the sequence, so a redraw that was in
        // flight when they changed a filter draws nothing (theirs wins);
        // a redraw waits while one of their loads is running.
        this.entriesRequestSeq = 0;
        this.entryLoadsInFlight = 0;
        this.assistantRedraw = null;

        // "The page is still markup." Cleared by markPageReady(), which is
        // the one place that also removes `inert` from .app-container
        // (#114, #122). Latched so the method is idempotent.
        this.isPageReady = false;

        // Initialize on DOM ready
        if (document.readyState === 'loading') {
            document.addEventListener('DOMContentLoaded', () => this.init());
        } else {
            this.init();
        }
    }
    
    /**
     * Hand the browser to the student: clear `inert` and drop isPageReady.
     *
     * Until this runs, .app-container ships `inert`, so #searchInput cannot be
     * focused or typed into and the filter buttons cannot be clicked -- which
     * is the point. The search `input` handler is bound in
     * setupEventListeners(), two awaits into init(), so a query typed before
     * that fired into nothing: the box held the student's text while the grid
     * showed every entry, unfiltered, and nothing further fired until they
     * typed another character (#122).
     *
     * Released from the `finally` of init(), i.e. AFTER loadInitialData()
     * rather than after setupEventListeners(). Two reasons, and the second is
     * the one that matters:
     *
     * - the filter dropdowns are empty until loadSubjects()/loadTags()/
     *   loadSessions() return, and the sort control does not exist until
     *   `new CustomSelect(...)` inside cacheElements';
     * - a query typed between the bind and the first load would call
     *   resetAndLoad() concurrently with loadInitialData()'s own loadEntries(),
     *   and whichever resolved last would win -- which is #122's wrong answer
     *   reached by a different route.
     *
     * In a `finally` because a permanently gated page is far worse than the
     * bug the gate fixes (#114's own rule): `api.ready()` REJECTS on a
     * connection error, and without this the page would be left dead and
     * silent rather than merely dataless.
     *
     * It also owns the announcement (#127): `inert` takes .app-container out
     * of the accessibility tree, so the gate is silence as well as refusal,
     * and #loadingState cannot say so because it is inside the gated subtree.
     */
    markPageReady() {
        if (this.isPageReady) return;
        this.isPageReady = true;

        const page = document.querySelector('.app-container');
        if (page) page.removeAttribute('inert');

        // AFTER removeAttribute, inside a try, behind a typeof check, and its
        // return value deliberately ignored. Nothing added for assistive tech
        // -- a forgotten <script> tag included -- may be able to leave the
        // page gated (#127, point 5 of page_gate.js's contract).
        try {
            if (typeof PageGate !== 'undefined') PageGate.release('Entry browser ready.');
        } catch (err) {
            console.warn('PageGate.release failed; the page is released anyway:', err);
        }
    }

    async init() {
        console.log('📋 Entry Browser initializing...');

        try {
            // Parse URL parameters
            this.parseUrlParams();

            // Wait for API
            await api.ready();

            // Apply user preferences for defaults
            try {
                const prefs = await api.getUserPreferences();
                if (prefs) {
                    if (prefs.entry_review_items_per_page) {
                        this.perPage = prefs.entry_review_items_per_page;
                    }
                    if (prefs.entry_review_default_sort_field) {
                        // The shipped default, 'answered_incorrectly_date',
                        // is none of the sort control's four values; the
                        // backend falls back to date_desc for it, so name
                        // that here or the control shows its placeholder
                        // while newest-first is in force (#476).
                        const field = prefs.entry_review_default_sort_field;
                        this.filters.sortBy =
                            field === 'answered_incorrectly_date' ? 'date_desc' : field;
                    }
                }
            } catch (e) {
                console.warn('Could not load user preferences, using defaults:', e);
            }

            // The remembered Result filter (#831 Wave 2), unless a link said.
            if (!this.resultFromUrl) {
                try {
                    const remembered = await api.getEntryBrowserResult();
                    if (remembered && ['mistakes', 'all', 'correct'].includes(remembered.result)) {
                        this.filters.result = remembered.result;
                    }
                } catch (e) {
                    console.warn('Could not read the Result filter, using Mistakes:', e);
                }
            }

            // Cache DOM elements
            this.cacheElements();

            // Set up event listeners
            this.setupEventListeners();

            // Load initial data
            await this.loadInitialData();

            // #1193 Wave 11: an assistant's change redraws the grid.
            this.listenForAssistantChanges();

            console.log('✅ Entry Browser ready');
        } finally {
            // One release, reached from the happy path and from a rejected
            // api.ready(). See markPageReady() for why it is here rather than
            // after the last statement above.
            this.markPageReady();
            this.startTour();
        }
    }

    /**
     * The first-run tour (#430). Called once the page gate has released, and
     * again when a filter panel opens: the Subject panel's Apply button and
     * its Include child subjects box exist on screen only while it is open,
     * and tour.js rebuilds an open tour from what renders now. A no-op before
     * the release, when .app-container is inert. Behind a typeof check and a
     * try, so a broken tour cannot break the page.
     */
    startTour() {
        if (!this.isPageReady) return;
        try {
            if (typeof WimiTour !== 'undefined') WimiTour.start('entry-browser');
        } catch (e) {
            console.error('Tour failed to start:', e);
        }
    }
    
    parseUrlParams() {
        const params = new URLSearchParams(window.location.search);
        this.examContextId = parseInt(params.get('exam')) || null;

        // Pre-fill filters from URL if provided
        // Support multiple subjects (comma-separated) with optional AND mode
        if (params.get('subjects')) {
            this.filters.subjectIds = params.get('subjects').split(',').map(id => parseInt(id)).filter(Boolean);
            this.filters.subjectMode = params.get('subject_mode') || 'or';
        } else if (params.get('subject')) {
            this.filters.subjectIds = [parseInt(params.get('subject'))];
        }
        if (params.get('include_children') === 'true') {
            this.filters.includeChildSubjects = true;
        }
        if (params.get('tag')) {
            this.filters.tagIds = [parseInt(params.get('tag'))];
        }
        if (params.get('session')) {
            this.filters.sessionId = parseInt(params.get('session'));
        }

        // #898, the keys the difficulty and time card links with
        // (difficulty_time_links.js builds them). A malformed value is
        // dropped rather than guessed at.
        const intList = (text) => (text || '').split(',')
            .map(x => parseInt(x, 10)).filter(n => Number.isInteger(n));
        const seconds = (text) => {
            if (text === null || text.trim() === '') return null;
            const n = parseFloat(text);
            return Number.isFinite(n) && n >= 0 ? n : null;
        };
        if (params.get('tags')) {
            this.filters.tagIds = intList(params.get('tags'));
        }
        if (params.get('tag_mode') === 'all') {
            this.filters.tagMode = 'all';
        }
        if (['1', 'true'].includes(params.get('untagged'))) {
            // Exclusive with picked types, as the request is.
            this.filters.untagged = true;
            this.filters.tagIds = [];
        }
        if (params.get('difficulty')) {
            this.filters.difficultyLevels =
                intList(params.get('difficulty')).filter(d => d >= 1 && d <= 5);
        }
        this.filters.timeMin = seconds(params.get('time_min'));
        this.filters.timeMax = seconds(params.get('time_max'));
        if (params.get('missing')) {
            this.filters.missingAny = params.get('missing').split(',')
                .filter(w => w === 'difficulty' || w === 'time');
        }
        // #831 Wave 2: a link says which results it counted (a mistake
        // view's card sends 0 with its switch off and 'all' with it on), and
        // that wins over the remembered choice without replacing it.
        const result = { '0': 'mistakes', '1': 'correct', 'all': 'all' }[params.get('is_correct')];
        this.resultFromUrl = !!result;
        if (result) this.filters.result = result;
        // #1117 Wave 3: the dashboard's "to review" link. Every result,
        // because an assistant's block logs right answers too.
        if (params.get('review') === 'assistant') {
            this.filters.assistantReview = true;
            if (!result) {
                this.filters.result = 'all';
                this.resultFromUrl = true;
            }
        }
        const counted = parseInt(params.get('counted_subject'), 10);
        if (Number.isInteger(counted)) {
            this.filters.countedSubjectId = counted;
            const parent = parseInt(params.get('counted_parent'), 10);
            this.filters.countedParentId = Number.isInteger(parent) ? parent : null;
        }
    }
    
    cacheElements() {
        // Header
        this.elements = {
            backLink: document.getElementById('backLink'),
            examBadge: document.getElementById('examBadge'),
            totalEntries: document.getElementById('totalEntries'),
            draftCount: document.getElementById('draftCount'),
            reviewStat: document.getElementById('reviewStat'),
            reviewCount: document.getElementById('reviewCount'),
            reviewStatBtn: document.getElementById('reviewStatBtn'),
            assistantReviewOnly: document.getElementById('assistantReviewOnly'),
            reviewStart: document.getElementById('reviewStart'),
            correctCount: document.getElementById('correctCount'),
            
            // Search
            searchInput: document.getElementById('searchInput'),
            clearSearch: document.getElementById('clearSearch'),
            
            // Filter buttons
            subjectFilterBtn: document.getElementById('subjectFilterBtn'),
            tagFilterBtn: document.getElementById('tagFilterBtn'),
            dateFilterBtn: document.getElementById('dateFilterBtn'),
            difficultyFilterBtn: document.getElementById('difficultyFilterBtn'),
            timeFilterBtn: document.getElementById('timeFilterBtn'),
            sessionFilterBtn: document.getElementById('sessionFilterBtn'),
            
            // Filter values
            subjectFilterValue: document.getElementById('subjectFilterValue'),
            tagFilterValue: document.getElementById('tagFilterValue'),
            dateFilterValue: document.getElementById('dateFilterValue'),
            difficultyFilterValue: document.getElementById('difficultyFilterValue'),
            timeFilterValue: document.getElementById('timeFilterValue'),
            sessionFilterValue: document.getElementById('sessionFilterValue'),
            
            // Dropdowns
            subjectDropdown: document.getElementById('subjectDropdown'),
            tagDropdown: document.getElementById('tagDropdown'),
            dateDropdown: document.getElementById('dateDropdown'),
            difficultyDropdown: document.getElementById('difficultyDropdown'),
            timeDropdown: document.getElementById('timeDropdown'),
            sessionDropdown: document.getElementById('sessionDropdown'),
            
            // Dropdown content
            subjectList: document.getElementById('subjectList'),
            tagList: document.getElementById('tagList'),
            sessionList: document.getElementById('sessionList'),
            difficultyList: document.getElementById('difficultyList'),

            // #898 controls
            missingDifficulty: document.getElementById('missingDifficulty'),
            missingTime: document.getElementById('missingTime'),
            timeMin: document.getElementById('timeMin'),
            timeMax: document.getElementById('timeMax'),
            untaggedOnly: document.getElementById('untaggedOnly'),

            // Dropdown search inputs
            subjectSearch: document.getElementById('subjectSearch'),
            sessionSearch: document.getElementById('sessionSearch'),
            
            // Sort & Draft
            sortSelectContainer: document.getElementById('sortSelectContainer'),
            showDraftsOnly: document.getElementById('showDraftsOnly'),
            
            // Active filters
            activeFilters: document.getElementById('activeFilters'),
            filterChips: document.getElementById('filterChips'),
            clearAllFilters: document.getElementById('clearAllFilters'),
            
            // Main content
            loadingState: document.getElementById('loadingState'),
            emptyState: document.getElementById('emptyState'),
            entryGrid: document.getElementById('entryGrid'),
            
            // Pagination
            paginationArea: document.getElementById('paginationArea'),
            showingStart: document.getElementById('showingStart'),
            showingEnd: document.getElementById('showingEnd'),
            totalCount: document.getElementById('totalCount'),
            loadMoreBtn: document.getElementById('loadMoreBtn'),
            
            // Template
            entryCardTemplate: document.getElementById('entryCardTemplate'),

            // Selection mode
            enterSelectionBtn: document.getElementById('enterSelectionBtn'),
            selectionToolbar: document.getElementById('selectionToolbar'),
            selectAllCheckbox: document.getElementById('selectAllCheckbox'),
            selectionCount: document.getElementById('selectionCount'),
            exportSelectedBtn: document.getElementById('exportSelectedBtn'),
            exportAllVisibleBtn: document.getElementById('exportAllVisibleBtn'),
            cancelSelectionBtn: document.getElementById('cancelSelectionBtn')
        };
    }
    
    setupEventListeners() {
        // Search
        this.elements.searchInput.addEventListener('input', (e) => {
            this.handleSearchInput(e.target.value);
            this.updateAutocomplete(e.target.value);
        });
        this.elements.clearSearch.addEventListener('click', () => {
            this.elements.searchInput.value = '';
            this.handleSearchInput('');
            this.hideAutocomplete();
        });
        this.setupSearchAutocomplete();
        
        // Filter dropdowns
        this.setupDropdown('subject');
        this.setupDropdown('tag');
        this.setupDropdown('date');
        this.setupDropdown('session');
        this.setupDropdown('difficulty');
        this.setupDropdown('time');

        // Subject dropdown search
        if (this.elements.subjectSearch) {
            this.elements.subjectSearch.addEventListener('input', (e) => {
                this.filterSubjectList(e.target.value);
            });
        }

        // Session dropdown search
        if (this.elements.sessionSearch) {
            this.elements.sessionSearch.addEventListener('input', (e) => {
                this.filterSessionList(e.target.value);
            });
        }

        // Sort - Initialize CustomSelect
        this.sortSelect = new CustomSelect(this.elements.sortSelectContainer, {
            id: 'sortSelect',
            placeholder: 'Sort by...',
            options: [
                { value: 'date_desc', label: 'Date (Newest)' },
                { value: 'date_asc', label: 'Date (Oldest)' },
                { value: 'difficulty_desc', label: 'Difficulty (High→Low)' },
                { value: 'difficulty_asc', label: 'Difficulty (Low→High)' },
                { value: 'time_desc', label: 'Time spent (Longest)' },
                { value: 'time_asc', label: 'Time spent (Shortest)' }
            ],
            value: this.filters.sortBy,
            onChange: (value) => {
                this.filters.sortBy = value;
                this.resetAndLoad();
            }
        });
        // The tour's sort step points at the control a student presses, not
        // its container, whose text includes every option (#682).
        this.sortSelect.trigger?.setAttribute('data-tour-anchor', 'browser-sort-trigger');
        
        // Result (#831 Wave 2), the same shape as Kind below, remembered.
        const resultSelect = document.getElementById('resultFilter');
        if (resultSelect) resultSelect.value = this.filters.result;
        resultSelect?.addEventListener('change', () => {
            this.setResultFilter(resultSelect.value || 'mistakes');
            this.resetAndLoad();
        });

        // Session kind (#998): a native select, so it is keyboard-operable
        // and named by its <label> with nothing extra.
        const kindSelect = document.getElementById('sessionKindFilter');
        kindSelect?.addEventListener('change', () => {
            this.filters.sessionKind = kindSelect.value || 'all';
            this.resetAndLoad();
        });

        // Draft toggle
        this.elements.showDraftsOnly.addEventListener('change', (e) => {
            this.filters.isDraft = e.target.checked ? true : null;
            this.resetAndLoad();
        });

        // From the assistant, to review (#1117 Wave 3): the toggle, the
        // header's count, and "Go through them in the entry form".
        // On from the dashboard's link (parseUrlParams) before any of this.
        if (this.elements.assistantReviewOnly) {
            this.elements.assistantReviewOnly.checked = !!this.filters.assistantReview;
        }
        this.elements.assistantReviewOnly?.addEventListener('change', (e) => {
            this.setAssistantReview(e.target.checked);
        });
        this.elements.reviewStatBtn?.addEventListener('click', () => {
            this.setAssistantReview(true);
        });
        this.elements.reviewStart?.addEventListener('click', () => {
            this.startAssistantReview();
        });
        
        // Clear all filters
        this.elements.clearAllFilters.addEventListener('click', () => {
            this.clearAllFilters();
        });
        
        // Load more
        this.elements.loadMoreBtn.addEventListener('click', () => {
            this.loadMore();
        });
        
        // Close dropdowns on outside click
        document.addEventListener('click', (e) => {
            if (!e.target.closest('.filter-group')) {
                this.closeAllDropdowns();
            }
        });

        // Selection mode controls
        this.elements.enterSelectionBtn?.addEventListener('click', () => {
            this.enterSelectionMode();
        });
        this.elements.cancelSelectionBtn?.addEventListener('click', () => {
            this.exitSelectionMode();
        });
        this.elements.selectAllCheckbox?.addEventListener('change', (e) => {
            if (e.target.checked) {
                this.selectAllVisible();
            } else {
                this.deselectAll();
            }
        });
        this.elements.exportSelectedBtn?.addEventListener('click', () => {
            this.exportSelectedIds();
        });
        this.elements.exportAllVisibleBtn?.addEventListener('click', () => {
            this.exportAllVisibleIds();
        });
        
        // Subject filter controls
        document.getElementById('includeChildSubjects')?.addEventListener('change', (e) => {
            this.filters.includeChildSubjects = e.target.checked;
        });
        document.getElementById('clearSubjects')?.addEventListener('click', () => {
            this.clearSubjectSelection();
        });
        document.getElementById('applySubjects')?.addEventListener('click', () => {
            this.applySubjectFilter();
        });
        
        // Tag filter controls
        document.getElementById('clearTags')?.addEventListener('click', () => {
            this.clearTagSelection();
        });
        document.getElementById('applyTags')?.addEventListener('click', () => {
            this.applyTagFilter();
        });
        
        // No error type is exclusive with the types (#898): checking one
        // side unchecks the other, so the panel never shows a pair the
        // request would refuse.
        this.elements.untaggedOnly?.addEventListener('change', (e) => {
            if (e.target.checked) this.clearTagSelection({ keepUntagged: true });
        });
        this.elements.tagList?.addEventListener('change', (e) => {
            if (e.target.matches('input[type="checkbox"]') && e.target.checked
                    && this.elements.untaggedOnly) {
                this.elements.untaggedOnly.checked = false;
            }
        });

        // Difficulty and time spent (#898). "Not rated" and the five levels
        // exclude each other, as do "No time recorded" and the two bounds.
        document.getElementById('clearDifficulty')?.addEventListener('click', () => {
            this.clearDifficultySelection();
        });
        document.getElementById('applyDifficulty')?.addEventListener('click', () => {
            this.applyDifficultyFilter();
        });
        this.elements.missingDifficulty?.addEventListener('change', (e) => {
            if (e.target.checked) {
                this.elements.difficultyList.querySelectorAll('input[type="checkbox"]')
                    .forEach(cb => { cb.checked = false; });
            }
        });
        this.elements.difficultyList?.addEventListener('change', (e) => {
            if (e.target.checked && this.elements.missingDifficulty) {
                this.elements.missingDifficulty.checked = false;
            }
        });
        document.getElementById('clearTime')?.addEventListener('click', () => {
            this.clearTimeInputs();
        });
        document.getElementById('applyTime')?.addEventListener('click', () => {
            this.applyTimeFilter();
        });
        this.elements.missingTime?.addEventListener('change', (e) => {
            if (e.target.checked) {
                this.elements.timeMin.value = '';
                this.elements.timeMax.value = '';
            }
        });
        [this.elements.timeMin, this.elements.timeMax].forEach(input => {
            input?.addEventListener('input', () => {
                if (input.value !== '' && this.elements.missingTime) {
                    this.elements.missingTime.checked = false;
                }
            });
        });

        // Date filter controls
        document.querySelectorAll('.date-preset').forEach(btn => {
            btn.addEventListener('click', (e) => {
                this.handleDatePreset(e.target.dataset.range);
            });
        });
        document.getElementById('applyDate')?.addEventListener('click', () => {
            this.applyDateFilter();
        });
        
        // Session filter controls
        document.getElementById('clearSessions')?.addEventListener('click', () => {
            this.clearSessionSelection();
        });
        document.getElementById('applySessions')?.addEventListener('click', () => {
            this.applySessionFilter();
        });
    }
    
    setupDropdown(name) {
        const btn = this.elements[`${name}FilterBtn`];
        const dropdown = this.elements[`${name}Dropdown`];
        const filterGroup = btn.closest('.filter-group');
        
        btn.addEventListener('click', (e) => {
            e.stopPropagation();
            const isOpen = filterGroup.classList.contains('open');
            this.closeAllDropdowns();
            if (!isOpen) {
                if (name === 'date') {
                    this.syncDateControlsToApplied();
                }
                // #521's rule for the #898 panels: open on what is in
                // force, never on an abandoned, unapplied choice.
                if (name === 'difficulty' || name === 'time') {
                    this.syncFilterControls();
                }
                filterGroup.classList.add('open');
                this.startTour();
            }
        });
    }
    
    closeAllDropdowns() {
        document.querySelectorAll('.filter-group.open').forEach(group => {
            group.classList.remove('open');
        });
    }
    
    async loadInitialData() {
        try {
            this.showLoading();
            
            // Load exam context info if we have an exam ID
            if (this.examContextId) {
                const examContext = await api.getExamContext(this.examContextId);
                this.examName = examContext.exam_name;
                this.elements.examBadge.textContent = this.examName;
                this.elements.examBadge.style.display = 'inline-block';
            } else {
                this.elements.examBadge.style.display = 'none';
            }
            
            // The #898 panels need no bridge data: draw them now, on the
            // state parseUrlParams() read, so a link from the difficulty and
            // time card opens with its filters visible as well as applied.
            this.renderDifficultyList();
            this.syncFilterControls();

            // Load filter data
            await Promise.all([
                this.loadSubjects(),
                this.loadTags(),
                this.loadSessions(),
                this.loadStatistics()
            ]);
            
            // Load entries
            await this.loadEntries();
            
        } catch (error) {
            console.error('Failed to load initial data:', error);
            this.showError('Failed to load entries. Please try again.');
        }
    }
    
    async loadSubjects() {
        if (!this.examContextId) return;

        try {
            this.subjects = await api.getSubjectsForFilter(this.examContextId);
            // Load tree expansion state from sessionStorage
            this.expandedSubjectIds = this.loadSubjectTreeState();
            this.renderSubjectList();
        } catch (error) {
            console.error('Failed to load subjects:', error);
        }
    }

    // Subject tree state management methods

    /**
     * Get the sessionStorage key for subject tree state based on exam context
     */
    getSubjectTreeStateKey() {
        return `subjectTreeState_${this.examContextId || 'global'}`;
    }

    /**
     * Load subject tree expansion state from sessionStorage
     */
    loadSubjectTreeState() {
        try {
            const stored = sessionStorage.getItem(this.getSubjectTreeStateKey());
            if (stored) {
                return new Set(JSON.parse(stored));
            }
        } catch (error) {
            console.warn('Failed to load subject tree state:', error);
        }
        return new Set();
    }

    /**
     * Save subject tree expansion state to sessionStorage
     */
    saveSubjectTreeState(expandedIds) {
        try {
            sessionStorage.setItem(this.getSubjectTreeStateKey(), JSON.stringify([...expandedIds]));
        } catch (error) {
            console.warn('Failed to save subject tree state:', error);
        }
    }

    /**
     * Toggle expansion state for a subject node
     */
    toggleSubjectExpanded(subjectId) {
        if (this.expandedSubjectIds.has(subjectId)) {
            this.expandedSubjectIds.delete(subjectId);
        } else {
            this.expandedSubjectIds.add(subjectId);
        }

        // Update pre-search state too, so manual toggles during search persist
        if (this._preSearchExpandedIds) {
            if (this._preSearchExpandedIds.has(subjectId)) {
                this._preSearchExpandedIds.delete(subjectId);
            } else {
                this._preSearchExpandedIds.add(subjectId);
            }
        }

        this.saveSubjectTreeState(this.expandedSubjectIds);
        this.renderSubjectList();

        // Re-apply active search filter after re-render
        const searchTerm = this.elements.subjectSearch?.value;
        if (searchTerm) {
            this.filterSubjectList(searchTerm);
        }
    }
    
    async loadTags() {
        if (!this.examContextId) return;
        
        try {
            this.tags = await api.getTagsForFilter(this.examContextId);
            this.renderTagList();
            this.syncFilterControls();
        } catch (error) {
            console.error('Failed to load tags:', error);
        }
    }
    
    async loadSessions() {
        if (!this.examContextId) return;
        
        try {
            this.sessions = await api.getSessionsForFilter(this.examContextId);
            const search = this.elements.sessionSearch;
            this.renderSessionList({ searchTerm: search ? search.value : '' });
        } catch (error) {
            console.error('Failed to load sessions:', error);
        }
    }
    
    async loadStatistics() {
        try {
            // No exam selected means "all exams", the same scope loadEntries
            // uses. A null id becomes '' on the wire, which the bridge reads
            // as no filter; a sentinel like -1 is taken as a real exam id and
            // matches nothing (#2).
            const stats = await api.getEntryStatistics(this.examContextId);
            this.elements.totalEntries.textContent = stats.total || 0;
            this.elements.draftCount.textContent = stats.drafts || 0;
            this.paintAssistantReviewCount(stats.to_review || 0);
            if (this.elements.correctCount) this.elements.correctCount.textContent = stats.correct || 0;
            this.stats = stats;
        } catch (error) {
            console.error('Failed to load statistics:', error);
        }
    }
    
    /**
     * The filters in force, as the request parameters that carry them.
     *
     * #702: loadEntries() and showEmpty() each used to decide on their own
     * what counted as a filter, and showEmpty()'s hand-kept list missed three:
     * a prefix-only search (notes:warfarin leaves searchQuery empty and puts
     * everything in fieldFilters), a custom range with only a To date, and
     * "finished entries only" (isDraft === false, which is falsy). Each of
     * those, matching nothing, told the student "No entries yet" on an exam
     * full of entries. Both now read this one function, so a filter the
     * request sends is a filter the empty state counts.
     */
    filterParams() {
        const params = {};
        if (this.filters.searchQuery) {
            params.search_query = this.filters.searchQuery;
        }
        if (this.filters.fieldFilters && Object.keys(this.filters.fieldFilters).length > 0) {
            params.field_filters = this.filters.fieldFilters;
        }
        if (this.filters.subjectIds.length > 0) {
            params.subject_ids = this.filters.subjectIds;
            params.include_child_subjects = this.filters.includeChildSubjects;
            if (this.filters.subjectMode === 'and') {
                params.subject_mode = 'and';
            }
        }
        if (this.filters.tagIds.length > 0) {
            params.tag_ids = this.filters.tagIds;
            // 'any' is the default and is not sent, so a page with no tag
            // filter sends no tag key at all (the #702 negative control).
            if (this.filters.tagMode === 'all') {
                params.tag_mode = 'all';
            }
        }
        if (this.filters.untagged) {
            params.untagged = true;
        }
        if (this.filters.difficultyLevels.length > 0) {
            params.difficulty_levels = this.filters.difficultyLevels;
        }
        if (this.filters.timeMin !== null) {
            params.time_min_seconds = this.filters.timeMin;
        }
        if (this.filters.timeMax !== null) {
            params.time_max_seconds = this.filters.timeMax;
        }
        if (this.filters.missingAny.length > 0) {
            params.missing_any = this.filters.missingAny;
        }
        if (this.filters.countedSubjectId !== null) {
            params.counted_subject_id = this.filters.countedSubjectId;
            if (this.filters.countedParentId !== null) {
                params.counted_parent_id = this.filters.countedParentId;
            }
        }
        if (this.filters.dateFrom) {
            params.date_from = this.filters.dateFrom;
        }
        if (this.filters.dateTo) {
            params.date_to = this.filters.dateTo;
        }
        if (this.filters.sessionId) {
            params.session_id = this.filters.sessionId;
        }
        if (this.filters.isDraft !== null) {
            params.is_draft = this.filters.isDraft;
        }
        if (this.filters.assistantReview) {
            params.assistant_review = true;
        }
        if (this.filters.sessionKind && this.filters.sessionKind !== 'all') {
            params.session_kind = this.filters.sessionKind;
        }
        // #831 Wave 2: the Result filter. Mistakes is the default and is
        // still a filter: it is sent, and it narrows.
        if (this.filters.result === 'mistakes') params.is_correct = false;
        else if (this.filters.result === 'correct') params.is_correct = true;
        return params;
    }

    async loadEntries(append = false) {
        this.entriesRequestSeq += 1;
        this.entryLoadsInFlight += 1;
        try {
            if (!append) {
                this.showLoading();
            }
            
            const params = {
                page: this.currentPage,
                per_page: this.perPage,
                sort_by: this.filters.sortBy
            };
            
            // Add filters. The exam is scope, not a filter; everything else
            // comes from filterParams(), which showEmpty() reads too (#702).
            if (this.examContextId) {
                params.exam_context_id = this.examContextId;
            }
            Object.assign(params, this.filterParams());
            
            const result = await api.getEntriesPaginated(params);
            
            if (append) {
                this.entries = [...this.entries, ...result.entries];
            } else {
                this.entries = result.entries;
            }
            this.totalEntries = result.total;
            
            this.renderEntries(append, result.entries);
            this.updatePagination();
            this.updateActiveFilters();
            
        } catch (error) {
            console.error('Failed to load entries:', error);
            this.showError('Failed to load entries. Please try again.');
        } finally {
            this.entryLoadsInFlight -= 1;
        }
    }

    /**
     * Redraw when an assistant's change lands (#1193 Wave 11). The kinds
     * are what a card or a filter list shows: the entry itself, the
     * subjects and error types named on it, and the sessions listed in the
     * Session filter. A burst is one redraw (assistant_redraw.js).
     */
    listenForAssistantChanges() {
        if (typeof AssistantRedraw === 'undefined') return;
        this.assistantRedraw = AssistantRedraw.watch({
            name: 'entry-browser',
            kinds: ['entry', 'subject', 'subject_edge', 'subject_alias', 'dimension',
                'error_type', 'review_session', 'session'],
            redraw: (marks) => this.redrawForAssistant(marks)
        });
    }

    /** Whether the filter panel holding `element` is open. */
    filterPanelOpen(element) {
        const group = element && element.closest('.filter-group');
        return !!(group && group.classList.contains('open'));
    }

    /**
     * Read the grid again in place: the same filters, sort and number of
     * rows the student has loaded, no loading state (so nothing jumps), the
     * selection kept, focus kept. A filter list is read again only while its
     * panel is closed: an open panel may hold choices not yet applied, and
     * those are the student's. Returns false (try later) while a load of
     * the student's own is running.
     */
    async redrawForAssistant(marks) {
        if (!this.isPageReady || this.entryLoadsInFlight > 0) return false;
        const kinds = new Set((marks || []).map(m => m.target_kind));
        const seq = ++this.entriesRequestSeq;
        const params = {
            page: 1,
            per_page: Math.max(this.perPage, this.currentPage * this.perPage),
            sort_by: this.filters.sortBy
        };
        if (this.examContextId) params.exam_context_id = this.examContextId;
        Object.assign(params, this.filterParams());
        const before = new Map(this.entries.map(e => [e.id, JSON.stringify(e)]));
        const result = await api.getEntriesPaginated(params);
        if (seq !== this.entriesRequestSeq) return true;   // the student's load won

        const changed = [];
        await AssistantRedraw.keepFocus(async () => {
            this.entries = result.entries || [];
            this.totalEntries = result.total;
            if (this.entries.length === 0) {
                this.showEmpty();
            } else {
                this.renderEntries(false);
            }
            this.updatePagination();
            this.updateActiveFilters();
            this.updateSelectionUI();
        });
        const marked = new Set(AssistantRedraw.idsOf(marks, 'entry'));
        this.entries.forEach(entry => {
            const was = before.get(entry.id);
            if (marked.has(entry.id) || (was !== undefined && was !== JSON.stringify(entry))
                    || (was === undefined && marked.size)) {
                const card = this.elements.entryGrid.querySelector(
                    `.entry-card[data-entry-id="${Number(entry.id)}"]`);
                if (card) changed.push(card);
            }
        });

        const lists = [this.loadStatistics()];
        if ((kinds.has('subject') || kinds.has('subject_edge') || kinds.has('subject_alias')
                || kinds.has('dimension')) && !this.filterPanelOpen(this.elements.subjectDropdown)) {
            lists.push(this.loadSubjects());
        }
        if (kinds.has('error_type') && !this.filterPanelOpen(this.elements.tagDropdown)) {
            lists.push(this.loadTags());
        }
        if ((kinds.has('review_session') || kinds.has('session'))
                && !this.filterPanelOpen(this.elements.sessionDropdown)) {
            lists.push(this.loadSessions());
        }
        await Promise.all(lists);

        if (changed.length) {
            AssistantRedraw.highlight(changed);
            AssistantRedraw.announce(changed.length === 1
                ? 'The assistant changed an entry. The list shows it now.'
                : `The assistant changed ${changed.length} entries. The list shows them now.`);
        }
        return true;
    }
    
    /**
     * Draw the grid. On a Load More press (`append`), draw exactly the rows
     * that page returned -- `newEntries` -- and nothing else (#467).
     *
     * This used to slice the accumulated array from `length - perPage`,
     * which assumes the page just appended was FULL. The last page usually
     * is not: 14 entries at 10 per page appended entries 5-14 onto a grid
     * already holding 1-10, i.e. 20 cards under "Showing 1-14 of 14".
     */
    renderEntries(append = false, newEntries = null) {
        this.hideLoading();
        
        if (this.entries.length === 0) {
            this.showEmpty();
            return;
        }
        
        this.elements.emptyState.style.display = 'none';
        this.elements.entryGrid.style.display = 'grid';
        
        if (!append) {
            this.elements.entryGrid.innerHTML = '';
        }
        
        const entriesToRender = append ? (newEntries || []) : this.entries;
        
        entriesToRender.forEach(entry => {
            const card = this.createEntryCard(entry);
            this.elements.entryGrid.appendChild(card);
        });
    }
    
    createEntryCard(entry) {
        const template = this.elements.entryCardTemplate.content.cloneNode(true);
        const card = template.querySelector('.entry-card');

        card.dataset.entryId = entry.id;
        // Per-entry testid (entry card is the foundation of navigation tests)
        card.setAttribute('data-testid', `browser-row-${entry.id}`);

        // Selection mode: show checkbox, toggle selection on click
        if (this.selectionMode) {
            card.classList.add('selection-mode');
            const checkboxContainer = card.querySelector('.card-select-checkbox');
            const checkbox = card.querySelector('.entry-checkbox');
            if (checkboxContainer) checkboxContainer.style.display = '';
            if (checkbox) {
                checkbox.setAttribute('data-testid', `browser-row-${entry.id}-checkbox`);
                checkbox.checked = this.selectedEntryIds.has(entry.id);
                checkbox.addEventListener('click', (e) => e.stopPropagation());
                checkbox.addEventListener('change', () => {
                    this.toggleEntrySelection(entry.id);
                });
            }
            if (this.selectedEntryIds.has(entry.id)) {
                card.classList.add('selected');
            }
        }

        card.addEventListener('click', () => {
            if (this.selectionMode) {
                this.toggleEntrySelection(entry.id);
                return;
            }
            this.navigateToEntry(entry.id);
        });
        
        // Difficulty badge
        const difficultyBadge = card.querySelector('.difficulty-badge');
        if (entry.perceived_difficulty) {
            // perceived_difficulty accepts 1-5. The word, the data attribute
            // the swatch is keyed off, and the level class all come from
            // WimiDifficulty (js/difficulty.js) -- the same definition the
            // entry detail page renders from, carrying the entry form's own
            // button tooltips. Issue #46: a literal map here disagreed both
            // with the detail page and with the buttons the student clicked.
            window.WimiDifficulty.applyToBadge(
                difficultyBadge, entry.perceived_difficulty
            );
        } else {
            difficultyBadge.style.display = 'none';
        }
        
        // Date
        const dateEl = card.querySelector('.entry-date');
        if (entry.session_date) {
            dateEl.textContent = this.formatDate(entry.session_date);
            // The tour's card step says this date is the session's Date
            // Encountered, so only a date that is one carries its anchor.
            dateEl.setAttribute('data-tour-anchor', 'browser-row-date');
        } else {
            dateEl.textContent = this.formatDate(entry.created_at);
        }
        
        // Subjects container - display all associated subjects
        const subjectsContainer = card.querySelector('.subjects-container');
        this.renderSubjectsOnCard(subjectsContainer, entry);
        subjectsContainer.setAttribute('data-testid', `browser-row-${entry.id}-subjects`);
        
        // Answers
        card.querySelector('.your-answer').textContent = entry.user_answer || '—';
        card.querySelector('.correct-answer').textContent = entry.correct_answer || '—';
        // #831 Wave 2: a question answered correctly has no wrong answer to
        // show, and says Correct in words.
        if (entry.is_correct) {
            card.querySelector('.answer-row.wrong')?.setAttribute('hidden', '');
            const badge = card.querySelector('.result-badge');
            if (badge) {
                badge.hidden = false;
                badge.setAttribute('data-testid', `browser-row-${entry.id}-correct`);
            }
            if (!entry.correct_answer) card.querySelector('.answer-preview')?.setAttribute('hidden', '');
        }
        
        // Reflection preview. Reflections are stored as TinyMCE HTML, so
        // reduce them to plain text for the two-line clamp (#3): assigning
        // the raw string to textContent showed the tags as literal text.
        // The reduction lives in WimiTextPreview (js/text_preview.js) --
        // the same inert parse the session-setup entry picker uses (#41).
        const reflectionPreview = card.querySelector('.reflection-preview');
        const reflectionText = window.WimiTextPreview.htmlToPreviewText(entry.reflection);
        if (reflectionText) {
            reflectionPreview.textContent = reflectionText;
        } else if (!entry.is_correct) {
            // A correct answer needs no reflection, so its absence is not
            // worth a line (#831 Wave 2).
            reflectionPreview.textContent = 'No reflection added';
            reflectionPreview.style.fontStyle = 'italic';
        }
        
        // Tags
        const tagsRow = card.querySelector('.tags-row');
        if (entry.tags && entry.tags.length > 0) {
            entry.tags.slice(0, 3).forEach(tag => {
                const chip = document.createElement('span');
                chip.className = 'tag-chip';
                chip.textContent = tag.name;
                chip.style.backgroundColor = this.lightenColor(tag.color, 0.8);
                chip.style.color = tag.color;
                chip.setAttribute('data-testid', `browser-row-${entry.id}-tag-${tag.id}`);
                tagsRow.appendChild(chip);
            });
            if (entry.tags.length > 3) {
                const more = document.createElement('span');
                more.className = 'tag-chip';
                more.textContent = `+${entry.tags.length - 3}`;
                more.style.backgroundColor = 'var(--bg-tertiary)';
                more.style.color = 'var(--text-muted)';
                more.setAttribute('data-testid', `browser-row-${entry.id}-tag-more`);
                tagsRow.appendChild(more);
            }
        }
        
        // Media count
        const mediaCount = card.querySelector('.media-count');
        if (entry.media && entry.media.length > 0) {
            mediaCount.style.display = 'inline';
            mediaCount.querySelector('.count').textContent = entry.media.length;
        }
        
        // Draft badge
        const draftBadge = card.querySelector('.draft-badge');
        if (entry.is_draft) {
            draftBadge.style.display = 'inline';
        }
        
        return card;
    }

    /**
     * Render all subjects (primary and secondary) on an entry card.
     * Shows up to MAX_VISIBLE subjects with a "+N more" chip for overflow.
     */
    renderSubjectsOnCard(container, entry) {
        const MAX_VISIBLE = 3;
        const allSubjects = [];

        // Collect primary subjects
        if (entry.primary_subjects && entry.primary_subjects.length > 0) {
            entry.primary_subjects.forEach(s => {
                allSubjects.push({ ...s, isPrimary: true });
            });
        }

        // Collect secondary subjects
        if (entry.secondary_subjects && entry.secondary_subjects.length > 0) {
            entry.secondary_subjects.forEach(s => {
                allSubjects.push({ ...s, isPrimary: false });
            });
        }

        // Handle empty state
        if (allSubjects.length === 0) {
            const emptyText = document.createElement('span');
            emptyText.className = 'no-subjects-text';
            emptyText.textContent = 'No subject assigned';
            container.appendChild(emptyText);
            return;
        }

        // Group subjects by dimension for better display
        const byDimension = new Map();
        const noDimension = [];

        allSubjects.forEach(subject => {
            if (subject.dimension_name) {
                if (!byDimension.has(subject.dimension_name)) {
                    byDimension.set(subject.dimension_name, []);
                }
                byDimension.get(subject.dimension_name).push(subject);
            } else {
                noDimension.push(subject);
            }
        });

        // Build display list: dimension groups first, then ungrouped
        const displayItems = [];

        // Add dimension-grouped subjects
        byDimension.forEach((subjects, dimensionName) => {
            subjects.forEach(subject => {
                displayItems.push({
                    subject,
                    dimensionName,
                    label: subject.name,
                    tooltip: subject.path
                });
            });
        });

        // Add ungrouped subjects
        noDimension.forEach(subject => {
            displayItems.push({
                subject,
                dimensionName: null,
                label: subject.name,
                tooltip: subject.path
            });
        });

        // Render visible items
        const visibleItems = displayItems.slice(0, MAX_VISIBLE);
        const hiddenCount = displayItems.length - MAX_VISIBLE;

        visibleItems.forEach(item => {
            const chip = document.createElement('span');
            chip.className = 'subject-chip';
            if (item.subject.isPrimary) {
                chip.classList.add('primary');
            }
            if (item.dimensionName) {
                chip.classList.add('has-dimension');
            }

            // Add dimension label if present
            if (item.dimensionName) {
                const dimLabel = document.createElement('span');
                dimLabel.className = 'dimension-label';
                dimLabel.textContent = item.dimensionName + ':';
                chip.appendChild(dimLabel);
            }

            const nameSpan = document.createElement('span');
            nameSpan.className = 'subject-name';
            nameSpan.textContent = item.label;
            chip.appendChild(nameSpan);

            // Add tooltip for full path.
            //
            // #301: the path is filtered now, so an archived ancestor is no
            // longer in it. This chip ALREADY carries the path in a `title`,
            // and `title` is the mechanism #301 rejected for the pages that
            // needed a new affordance -- so the note is appended to the one
            // that exists rather than nesting a `tabindex="0"` tooltip host
            // inside a chip that is itself a clickable filter control. A
            // second tab stop inside each chip would be a worse trade than
            // the weaker tooltip, and the sentence is identical either way.
            const chipPathNote = (
                typeof ArchivedAncestorNote !== 'undefined'
                && item.subject
                    ? ArchivedAncestorNote.sentence(
                        item.subject.path_omitted_ancestors)
                    : ''
            );
            if (item.tooltip && item.tooltip !== item.label) {
                chip.title = chipPathNote
                    ? `${item.tooltip}\n${chipPathNote}`
                    : item.tooltip;
            } else if (chipPathNote) {
                chip.title = chipPathNote;
            }

            // Per-card subject testid
            if (entry && entry.id != null && item.subject && item.subject.id != null) {
                chip.setAttribute('data-testid', `browser-row-${entry.id}-subject-${item.subject.id}`);
            }

            container.appendChild(chip);
        });

        // Add "+N more" chip if there are hidden items
        if (hiddenCount > 0) {
            const moreChip = document.createElement('span');
            moreChip.className = 'subject-chip more-chip';
            moreChip.textContent = `+${hiddenCount} more`;

            // Build tooltip showing all hidden subjects
            const hiddenItems = displayItems.slice(MAX_VISIBLE);
            const hiddenNames = hiddenItems.map(item => {
                if (item.dimensionName) {
                    return `${item.dimensionName}: ${item.label}`;
                }
                return item.label;
            });
            moreChip.title = hiddenNames.join('\n');

            if (entry && entry.id != null) {
                moreChip.setAttribute('data-testid', `browser-row-${entry.id}-subject-more`);
            }

            container.appendChild(moreChip);
        }
    }

    navigateToEntry(entryId) {
        // Find the index of this entry in the current list
        const currentIndex = this.entries.findIndex(e => e.id === entryId);

        // Store navigation context in sessionStorage for prev/next navigation
        const navContext = {
            ids: this.entries.map(e => e.id),
            index: currentIndex >= 0 ? currentIndex : 0,
            total: this.totalEntries,
            examContextId: this.examContextId,
            // Store current filter state for potential "back to filtered results"
            filters: { ...this.filters }
        };
        sessionStorage.setItem('entryNavContext', JSON.stringify(navContext));

        window.location.href = `entry_detail.html?id=${entryId}`;
    }

    // Filter rendering methods
    renderSubjectList() {
        const container = this.elements.subjectList;
        container.innerHTML = '';

        const renderNodes = (nodes, level = 0) => {
            nodes.forEach(node => {
                const hasChildren = node.children && node.children.length > 0;
                const isExpanded = this.expandedSubjectIds.has(node.id);

                // Create wrapper for the tree item
                const itemWrapper = document.createElement('div');
                itemWrapper.className = 'subject-tree-node';
                itemWrapper.dataset.subjectId = node.id;
                itemWrapper.setAttribute('data-testid', `browser-subject-item-${node.id}`);

                // Create the main item row
                const item = document.createElement('label');
                item.className = 'subject-tree-item';
                item.style.paddingLeft = `${8 + level * 20}px`;

                // Add toggle button or spacer
                if (hasChildren) {
                    const toggle = document.createElement('span');
                    toggle.className = 'tree-toggle';
                    toggle.textContent = isExpanded ? '\u25BC' : '\u25B6'; // Down or right chevron
                    toggle.title = isExpanded ? 'Collapse' : 'Expand';
                    toggle.setAttribute('data-testid', `browser-subject-toggle-${node.id}`);
                    toggle.addEventListener('click', (e) => {
                        e.preventDefault();
                        e.stopPropagation();
                        this.toggleSubjectExpanded(node.id);
                    });
                    item.appendChild(toggle);
                } else {
                    const spacer = document.createElement('span');
                    spacer.className = 'tree-toggle-spacer';
                    item.appendChild(spacer);
                }

                const checkbox = document.createElement('input');
                checkbox.type = 'checkbox';
                checkbox.value = node.id;
                checkbox.checked = this.filters.subjectIds.includes(node.id);
                checkbox.setAttribute('data-testid', `browser-subject-checkbox-${node.id}`);

                const name = document.createElement('span');
                name.className = 'subject-name';
                name.textContent = node.name;

                // Add child count indicator for parent nodes
                if (hasChildren) {
                    const childCount = document.createElement('span');
                    childCount.className = 'subject-child-count';
                    childCount.textContent = `(${node.children.length})`;
                    name.appendChild(childCount);
                }

                item.appendChild(checkbox);
                item.appendChild(name);
                itemWrapper.appendChild(item);
                container.appendChild(itemWrapper);

                // Render children if expanded
                if (hasChildren && isExpanded) {
                    const childrenContainer = document.createElement('div');
                    childrenContainer.className = 'subject-tree-children';
                    container.appendChild(childrenContainer);

                    // Temporarily set container to childrenContainer for recursive rendering
                    const originalContainer = container;
                    this.elements.subjectList = childrenContainer;
                    renderNodes(node.children, level + 1);
                    this.elements.subjectList = originalContainer;
                }
            });
        };

        renderNodes(this.subjects);
    }

    /**
     * Filter subject list based on search term
     * Shows matching subjects and their ancestors (for hierarchy context)
     * Auto-expands ancestor nodes so matching children inside collapsed parents are visible
     * Case-insensitive partial matching
     */
    filterSubjectList(searchTerm) {
        const lowerSearch = searchTerm.toLowerCase().trim();

        if (!lowerSearch) {
            // Search cleared: restore original expansion state and re-render
            if (this._preSearchExpandedIds) {
                this.expandedSubjectIds = new Set(this._preSearchExpandedIds);
                this._preSearchExpandedIds = null;
                this.renderSubjectList();
            } else {
                // No saved state - just show all items
                const container = this.elements.subjectList;
                container.querySelectorAll('.subject-tree-node').forEach(node => {
                    node.style.display = '';
                });
                container.querySelectorAll('.subject-tree-children').forEach(child => {
                    child.style.display = '';
                });
            }
            return;
        }

        // Build a set of node IDs that should be visible
        // (either matching or ancestors of matching nodes)
        const visibleIds = new Set();
        const ancestorIdsToExpand = new Set();

        // Recursive function to find matches and mark ancestors
        const findMatchesAndAncestors = (nodes, ancestorPath = []) => {
            nodes.forEach(node => {
                const currentPath = [...ancestorPath, node.id];
                const nameMatches = node.name.toLowerCase().includes(lowerSearch)
                    || (node.aliasesString || '').toLowerCase().includes(lowerSearch);

                if (nameMatches) {
                    // Add this node and all its ancestors to visible set
                    currentPath.forEach(id => visibleIds.add(id));
                    // Mark ancestors for expansion (not the match itself)
                    ancestorPath.forEach(id => ancestorIdsToExpand.add(id));
                }

                if (node.children && node.children.length > 0) {
                    findMatchesAndAncestors(node.children, currentPath);
                }
            });
        };

        findMatchesAndAncestors(this.subjects);

        // Save pre-search expansion state (only once per search session)
        if (!this._preSearchExpandedIds) {
            this._preSearchExpandedIds = new Set(this.expandedSubjectIds);
        }

        // Auto-expand ancestor nodes of matches so their children are rendered
        let needsRerender = false;
        ancestorIdsToExpand.forEach(id => {
            if (!this.expandedSubjectIds.has(id)) {
                this.expandedSubjectIds.add(id);
                needsRerender = true;
            }
        });

        if (needsRerender) {
            this.renderSubjectList();
        }

        // Apply visibility to DOM items
        const container = this.elements.subjectList;
        container.querySelectorAll('.subject-tree-node').forEach(node => {
            const nodeId = parseInt(node.dataset.subjectId);
            node.style.display = visibleIds.has(nodeId) ? '' : 'none';
        });

        // Show child containers only if they have visible children
        container.querySelectorAll('.subject-tree-children').forEach(child => {
            const hasVisibleContent = Array.from(child.querySelectorAll('.subject-tree-node')).some(n => {
                const id = parseInt(n.dataset.subjectId);
                return visibleIds.has(id);
            });
            child.style.display = hasVisibleContent ? '' : 'none';
        });
    }

    /**
     * Filter session list based on search term
     * Case-insensitive partial matching on session name
     */
    filterSessionList(searchTerm) {
        // Re-render rather than hide rows: only a bounded number of sessions
        // is drawn (#980), so a match outside that window has no row to
        // reveal. The radio the student has checked but not applied is kept.
        this.renderSessionList({ searchTerm, keepPending: true });
    }

    /**
     * The error-type list: the exam's groups, any types it lists outside a
     * group, and -- from getTagsForFilter since #898 -- a last group of
     * types its entries still carry that it no longer lists. Removing a type
     * from an exam decides only what can be added to an entry (#888), so
     * those entries still count on the analytics, and the filter has to be
     * able to find them.
     */
    renderTagList() {
        const container = this.elements.tagList;
        container.innerHTML = '';

        const makeItem = (tag, meta) => {
            const item = document.createElement('label');
            item.className = 'tag-item';
            item.setAttribute('data-testid', `browser-tag-item-${tag.id}`);

            const checkbox = document.createElement('input');
            checkbox.type = 'checkbox';
            checkbox.value = tag.id;
            checkbox.checked = this.filters.tagIds.includes(tag.id);
            checkbox.setAttribute('data-testid', `browser-tag-checkbox-${tag.id}`);

            const dot = document.createElement('span');
            dot.className = 'tag-color-dot';
            if (tag.color) dot.style.backgroundColor = tag.color;

            const tagName = document.createElement('span');
            tagName.className = 'tag-name';
            tagName.textContent = tag.name;

            item.appendChild(checkbox);
            item.appendChild(dot);
            item.appendChild(tagName);
            if (meta) {
                const note = document.createElement('span');
                note.className = 'tag-item-meta';
                note.textContent = meta;
                item.appendChild(note);
            }
            return item;
        };

        const ungrouped = this.tags.filter(node => !node.is_group);
        if (ungrouped.length) {
            const looseDiv = document.createElement('div');
            looseDiv.className = 'tag-group';
            looseDiv.setAttribute('data-testid', 'browser-tag-group-ungrouped');
            ungrouped.forEach(tag => looseDiv.appendChild(makeItem(tag)));
            container.appendChild(looseDiv);
        }

        this.tags.forEach(group => {
            if (!group.is_group) return;

            const groupDiv = document.createElement('div');
            groupDiv.className = 'tag-group';
            if (group.not_listed_group) {
                groupDiv.classList.add('tag-group-not-listed');
                groupDiv.setAttribute('data-testid', 'browser-tag-group-not-listed');
            } else if (group.id != null) {
                groupDiv.setAttribute('data-testid', `browser-tag-group-${group.id}`);
            }

            const header = document.createElement('div');
            header.className = 'tag-group-header';

            const colorDot = document.createElement('span');
            colorDot.className = 'tag-group-color';
            if (group.color) colorDot.style.backgroundColor = group.color;

            const name = document.createElement('span');
            name.textContent = group.name;

            header.appendChild(colorDot);
            header.appendChild(name);
            groupDiv.appendChild(header);

            if (group.not_listed_group) {
                const hint = document.createElement('p');
                hint.className = 'tag-group-hint';
                hint.textContent = 'Removed from this exam\'s list, still on some of its entries.';
                groupDiv.appendChild(hint);
            }

            if (group.children) {
                group.children.forEach(tag => {
                    const meta = group.not_listed_group && tag.group_name
                        ? tag.group_name : '';
                    groupDiv.appendChild(makeItem(tag, meta));
                });
            }

            container.appendChild(groupDiv);
        });
    }

    /** The difficulty panel's five levels, in WimiDifficulty's words (#46). */
    renderDifficultyList() {
        const container = this.elements.difficultyList;
        if (!container) return;
        container.innerHTML = '';
        window.WimiDifficulty.LEVELS.forEach(level => {
            const item = document.createElement('label');
            item.className = 'filter-check-item';
            item.setAttribute('data-testid', `browser-difficulty-item-${level.value}`);

            const checkbox = document.createElement('input');
            checkbox.type = 'checkbox';
            checkbox.value = level.value;
            checkbox.checked = this.filters.difficultyLevels.includes(level.value);
            checkbox.setAttribute('data-testid', `browser-difficulty-checkbox-${level.value}`);

            const name = document.createElement('span');
            name.textContent = level.label;

            item.appendChild(checkbox);
            item.appendChild(name);
            container.appendChild(item);
        });
    }
    
    /**
     * Draw the session filter's rows (#980).
     *
     * At most SESSION_LIST_RENDER_LIMIT rows are drawn, the most recently
     * active first (the slot's order). The search field reaches every
     * session, not only the drawn ones, and a line under the list says how
     * many are not drawn, so a bound never reads as the whole list. The
     * checked session is always drawn, even outside the window or the
     * search, because Apply applies it and a choice nobody can see is not
     * one the student can check.
     */
    renderSessionList({ searchTerm = '', keepPending = false } = {}) {
        const container = this.elements.sessionList;

        let checkedId = this.filters.sessionId;
        if (keepPending) {
            const prior = container.querySelector('input[type="radio"]:checked');
            checkedId = prior ? parseInt(prior.value) : null;
        }

        const label = s => s.name || `Session ${s.id}`;
        const needle = (searchTerm || '').toLowerCase().trim();
        const matches = needle
            ? this.sessions.filter(s => label(s).toLowerCase().includes(needle))
            : this.sessions;
        const shown = matches.slice(0, EntryBrowser.SESSION_LIST_RENDER_LIMIT);
        if (checkedId !== null && !shown.some(s => s.id === checkedId)) {
            const checked = this.sessions.find(s => s.id === checkedId);
            if (checked) shown.unshift(checked);
        }

        container.innerHTML = '';

        shown.forEach(session => {
            const item = document.createElement('label');
            item.className = 'session-item';
            item.setAttribute('data-testid', `browser-session-item-${session.id}`);

            const radio = document.createElement('input');
            radio.type = 'radio';
            radio.name = 'session';
            radio.value = session.id;
            radio.checked = checkedId === session.id;
            radio.setAttribute('data-testid', `browser-session-radio-${session.id}`);
            
            const info = document.createElement('div');
            info.className = 'session-info';
            
            const name = document.createElement('div');
            name.className = 'session-name';
            name.textContent = session.name || `Session ${session.id}`;
            
            const meta = document.createElement('div');
            meta.className = 'session-meta';
            // A new session counts its questions (#831 Wave 2); an older one
            // keeps its finished-of-typed figure.
            meta.textContent = session.totals_source === 'logged'
                ? `${this.formatDate(session.date)} • ${session.total_questions} question${session.total_questions === 1 ? '' : 's'}`
                : `${this.formatDate(session.date)} • ${session.entries_completed}/${session.total_incorrect} entries`;
            
            info.appendChild(name);
            info.appendChild(meta);
            
            item.appendChild(radio);
            item.appendChild(info);
            container.appendChild(item);
        });

        const notDrawn = matches.filter(s => !shown.includes(s)).length;
        if (notDrawn > 0) {
            const more = document.createElement('div');
            more.className = 'session-list-more';
            more.setAttribute('data-testid', 'browser-session-more');
            more.textContent = needle
                ? `${notDrawn} more ${notDrawn === 1 ? 'session matches' : 'sessions match'}. Type more of the name to narrow the list.`
                : `${notDrawn} older ${notDrawn === 1 ? 'session is' : 'sessions are'} not listed. Search to find ${notDrawn === 1 ? 'it' : 'them'}.`;
            container.appendChild(more);
        } else if (needle && shown.length === 0) {
            const none = document.createElement('div');
            none.className = 'session-list-more';
            none.setAttribute('data-testid', 'browser-session-more');
            none.textContent = 'No session matches that name.';
            container.appendChild(none);
        }
    }
    
    // Filter application methods
    handleSearchInput(value) {
        clearTimeout(this.searchDebounceTimer);
        this.searchDebounceTimer = setTimeout(() => {
            const parsed = this.parseSearchQuery(value);
            this.filters.searchQuery = parsed.plainText;
            this.filters.fieldFilters = parsed.fieldFilters;
            this.resetAndLoad();
        }, 300);
    }

    /**
     * Parse search input into plain text and field-specific filters.
     * Syntax: field:"multi word" or field:single_word
     * Supported fields: user_answer, correct_answer, subject, reflection, explanation, notes, question_id
     */
    parseSearchQuery(rawInput) {
        const fieldFilters = {};
        const regex = /\b(user_answer|correct_answer|subject|reflection|explanation|notes|question_id):(?:"([^"]*)"|([\S]+))/g;
        let match;
        let remaining = rawInput;

        while ((match = regex.exec(rawInput)) !== null) {
            const field = match[1];
            const value = match[2] !== undefined ? match[2] : match[3];
            if (value) {
                fieldFilters[field] = value;
            }
            remaining = remaining.replace(match[0], '');
        }

        const plainText = remaining.replace(/\s+/g, ' ').trim();
        return { plainText, fieldFilters };
    }
    
    /**
     * A preset click only moves the highlight and shows or hides the
     * custom-range panel (#521). It used to write filters.dateFrom/dateTo
     * here, so a preset clicked and abandoned without Apply was carried into
     * the next unrelated filter change. applyDateFilter() is what puts a
     * range in force.
     */
    handleDatePreset(range) {
        document.querySelectorAll('.date-preset').forEach(btn => {
            btn.classList.toggle('active', btn.dataset.range === range);
        });
        document.getElementById('customDateRange').style.display =
            range === 'custom' ? 'block' : 'none';
    }

    /** The bounds a non-custom preset stands for, computed now. */
    datePresetBounds(range) {
        const today = new Date();
        const daysAgo = (n) => {
            const d = new Date();
            d.setDate(d.getDate() - n);
            return this.formatDateISO(d);
        };
        switch (range) {
            case 'today':
                return { from: this.formatDateISO(today), to: this.formatDateISO(today) };
            case '7days':
                return { from: daysAgo(7), to: this.formatDateISO(today) };
            case '30days':
                return { from: daysAgo(30), to: this.formatDateISO(today) };
            case 'month':
                return {
                    from: this.formatDateISO(new Date(today.getFullYear(), today.getMonth(), 1)),
                    to: this.formatDateISO(today),
                };
            case 'all':
            default:
                return { from: null, to: null };
        }
    }

    /**
     * Put the dropdown back on the state in force before it opens (#521):
     * the applied preset highlighted, the custom panel shown only for an
     * applied Custom range, and the inputs holding that range or nothing.
     * Whatever was clicked or typed and then abandoned without Apply is
     * discarded here, so the dropdown never shows a state that is not
     * filtering the list.
     */
    syncDateControlsToApplied() {
        const range = this.appliedDatePreset;
        this.handleDatePreset(range);
        const custom = range === 'custom';
        document.getElementById('dateFrom').value = custom ? (this.filters.dateFrom || '') : '';
        document.getElementById('dateTo').value = custom ? (this.filters.dateTo || '') : '';
    }
    
    applySubjectFilter() {
        const checkboxes = this.elements.subjectList.querySelectorAll('input[type="checkbox"]:checked');
        this.filters.subjectIds = Array.from(checkboxes).map(cb => parseInt(cb.value));
        
        const count = this.filters.subjectIds.length;
        this.elements.subjectFilterValue.textContent = count === 0 ? 'All' : `${count} selected`;
        
        this.closeAllDropdowns();
        this.resetAndLoad();
    }
    
    clearSubjectSelection() {
        this.elements.subjectList.querySelectorAll('input[type="checkbox"]').forEach(cb => {
            cb.checked = false;
        });
    }
    
    /**
     * Put the checked types, the match mode and No error type in force.
     *
     * #898: this used to rebuild tagIds from the checked boxes alone, so a
     * type that arrived in the URL with no box in the list -- one no longer
     * on the exam's list, before getTagsForFilter offered those -- was
     * silently dropped by Apply, and the page went on filtering by fewer
     * types than the link asked for. A picked type the list does not draw
     * is now kept; its chip's cross is the way to take it off.
     */
    applyTagFilter() {
        const boxes = Array.from(this.elements.tagList.querySelectorAll('input[type="checkbox"]'));
        const drawn = new Set(boxes.map(cb => parseInt(cb.value, 10)));
        const checked = boxes.filter(cb => cb.checked).map(cb => parseInt(cb.value, 10));
        const undrawn = this.filters.tagIds.filter(id => !drawn.has(id));

        this.filters.untagged = !!this.elements.untaggedOnly?.checked;
        this.filters.tagIds = this.filters.untagged
            ? []
            : [...new Set([...checked, ...undrawn])];
        const mode = document.querySelector('input[name="tagMatchMode"]:checked');
        this.filters.tagMode = mode && mode.value === 'all' ? 'all' : 'any';

        this.syncFilterControls();
        this.closeAllDropdowns();
        this.resetAndLoad();
    }

    clearTagSelection({ keepUntagged = false } = {}) {
        this.elements.tagList.querySelectorAll('input[type="checkbox"]').forEach(cb => {
            cb.checked = false;
        });
        if (!keepUntagged && this.elements.untaggedOnly) {
            this.elements.untaggedOnly.checked = false;
        }
    }

    // ---------------------------------------------------------------
    // Difficulty and time spent (#898)
    // ---------------------------------------------------------------

    applyDifficultyFilter() {
        const checked = this.elements.difficultyList
            .querySelectorAll('input[type="checkbox"]:checked');
        this.filters.difficultyLevels = Array.from(checked)
            .map(cb => parseInt(cb.value, 10)).sort((a, b) => a - b);
        this.setMissing('difficulty', !!this.elements.missingDifficulty?.checked);
        this.syncFilterControls();
        this.closeAllDropdowns();
        this.resetAndLoad();
    }

    applyTimeFilter() {
        const read = (input) => {
            if (!input || input.value.trim() === '') return null;
            const n = parseFloat(input.value);
            return Number.isFinite(n) && n >= 0 ? n : null;
        };
        this.filters.timeMin = read(this.elements.timeMin);
        this.filters.timeMax = read(this.elements.timeMax);
        this.setMissing('time', !!this.elements.missingTime?.checked);
        this.syncFilterControls();
        this.closeAllDropdowns();
        this.resetAndLoad();
    }

    /** Add or take away one word of missingAny, keeping the other. */
    setMissing(what, on) {
        const rest = this.filters.missingAny.filter(w => w !== what);
        this.filters.missingAny = on ? [...rest, what] : rest;
    }

    clearDifficultySelection() {
        this.elements.difficultyList?.querySelectorAll('input[type="checkbox"]')
            .forEach(cb => { cb.checked = false; });
        if (this.elements.missingDifficulty) this.elements.missingDifficulty.checked = false;
    }

    clearTimeInputs() {
        if (this.elements.timeMin) this.elements.timeMin.value = '';
        if (this.elements.timeMax) this.elements.timeMax.value = '';
        if (this.elements.missingTime) this.elements.missingTime.checked = false;
    }

    /**
     * Make the #898 controls and the three button labels say what is in
     * force: called after the URL is read, after every Apply, after a chip's
     * cross and after Clear all, and when the difficulty or time panel opens.
     */
    syncFilterControls() {
        const f = this.filters;
        const el = this.elements || {};

        if (el.tagFilterValue) {
            const n = f.tagIds.length;
            el.tagFilterValue.textContent = f.untagged ? 'None'
                : n === 0 ? 'All'
                : (n > 1 && f.tagMode === 'all') ? `${n} selected, all`
                : `${n} selected`;
        }
        document.querySelectorAll('input[name="tagMatchMode"]').forEach(radio => {
            radio.checked = radio.value === f.tagMode;
        });
        if (el.untaggedOnly) el.untaggedOnly.checked = f.untagged;
        if (f.untagged && el.tagList) {
            this.clearTagSelection({ keepUntagged: true });
        }

        if (el.difficultyList) {
            el.difficultyList.querySelectorAll('input[type="checkbox"]').forEach(cb => {
                cb.checked = f.difficultyLevels.includes(parseInt(cb.value, 10));
            });
        }
        const noRating = f.missingAny.includes('difficulty');
        const noTime = f.missingAny.includes('time');
        if (el.missingDifficulty) el.missingDifficulty.checked = noRating;
        if (el.difficultyFilterValue) {
            const n = f.difficultyLevels.length;
            el.difficultyFilterValue.textContent = n
                ? `${n} selected`
                : noRating ? 'Not rated' : 'All';
        }

        if (el.timeMin) el.timeMin.value = f.timeMin === null ? '' : String(f.timeMin);
        if (el.timeMax) el.timeMax.value = f.timeMax === null ? '' : String(f.timeMax);
        if (el.missingTime) el.missingTime.checked = noTime;
        if (el.timeFilterValue) {
            const hasRange = f.timeMin !== null || f.timeMax !== null;
            el.timeFilterValue.textContent = hasRange
                ? window.WimiDifficultyTimeLinks.timeRangeLabel(f.timeMin, f.timeMax)
                : noTime ? 'None recorded' : 'All';
        }
    }

    /** Find a node by id in a {children}-tree (error types or subjects). */
    findInTree(nodes, id) {
        for (const node of nodes || []) {
            if (node.id === id) return node;
            const found = this.findInTree(node.children, id);
            if (found) return found;
        }
        return null;
    }

    /** "Error type: Rushed", "Error types: A or B", "Error types: A and B". */
    tagChipLabel() {
        const names = this.filters.tagIds.map(id => {
            const node = this.findInTree(this.tags, id);
            return node ? node.name : `error type ${id}`;
        });
        if (names.length === 1) return `Error type: ${names[0]}`;
        const joiner = this.filters.tagMode === 'all' ? ' and ' : ' or ';
        return `Error types: ${names.join(joiner)}`;
    }

    /** "Counted under: Shared", with ", as part of <parent>" for a context. */
    countedChipLabel() {
        const name = (id) => {
            const node = this.findInTree(this.subjects, id);
            return node ? node.name : `subject ${id}`;
        };
        let label = `Counted under: ${name(this.filters.countedSubjectId)}`;
        if (this.filters.countedParentId !== null) {
            label += `, as part of ${name(this.filters.countedParentId)}`;
        }
        return label;
    }
    
    /**
     * Apply whichever date preset is active in the dropdown (#475).
     *
     * The active preset decides, not the two date inputs: they used to be
     * read on every Apply and could only ever ADD a bound, so once a range
     * had been typed nothing -- All Time, the chip's cross, Clear all --
     * could take it off again. They are now read only for Custom Range and
     * cleared for every other preset. The button names the preset in
     * force; "Custom" is reserved for a typed range.
     */
    applyDateFilter() {
        const active = document.querySelector('.date-preset.active');
        const range = active ? active.dataset.range : 'all';

        if (range === 'custom') {
            const customFrom = document.getElementById('dateFrom').value;
            const customTo = document.getElementById('dateTo').value;
            if (customFrom || customTo) {
                this.filters.dateFrom = customFrom || null;
                this.filters.dateTo = customTo || null;
                this.appliedDatePreset = 'custom';
                this.elements.dateFilterValue.textContent = 'Custom';
            } else {
                // Custom Range with nothing typed is no range at all.
                this.resetDateControls();
            }
        } else {
            // Computed at Apply -- the only place a preset's range is put in
            // force (#521) -- then the stale typed range is cleared.
            const bounds = this.datePresetBounds(range);
            this.filters.dateFrom = bounds.from;
            this.filters.dateTo = bounds.to;
            this.appliedDatePreset = range;
            document.getElementById('dateFrom').value = '';
            document.getElementById('dateTo').value = '';
            this.elements.dateFilterValue.textContent =
                range === 'all' ? 'All Time' : active.textContent.trim();
        }

        this.closeAllDropdowns();
        this.resetAndLoad();
    }

    /**
     * Put the date filter and its dropdown back to All Time: the filter,
     * the button label, the active preset and both date inputs (#475).
     * Shared by Clear all and the date chip's cross, so neither leaves a
     * typed range behind for the next Apply to restore.
     */
    resetDateControls() {
        this.filters.dateFrom = null;
        this.filters.dateTo = null;
        this.appliedDatePreset = 'all';
        this.elements.dateFilterValue.textContent = 'All Time';
        document.getElementById('dateFrom').value = '';
        document.getElementById('dateTo').value = '';
        document.getElementById('customDateRange').style.display = 'none';
        document.querySelectorAll('.date-preset').forEach(btn => {
            btn.classList.toggle('active', btn.dataset.range === 'all');
        });
    }
    
    applySessionFilter() {
        const selected = this.elements.sessionList.querySelector('input[type="radio"]:checked');
        this.filters.sessionId = selected ? parseInt(selected.value) : null;
        
        if (this.filters.sessionId) {
            const session = this.sessions.find(s => s.id === this.filters.sessionId);
            this.elements.sessionFilterValue.textContent = session?.name || 'Selected';
        } else {
            this.elements.sessionFilterValue.textContent = 'All';
        }
        
        this.closeAllDropdowns();
        this.resetAndLoad();
    }
    
    clearSessionSelection() {
        this.elements.sessionList.querySelectorAll('input[type="radio"]').forEach(rb => {
            rb.checked = false;
        });
    }
    
    clearAllFilters() {
        this.filters = EntryBrowser.emptyFilters();
        
        // Reset UI
        this.elements.searchInput.value = '';
        if (this.sortSelect) {
            this.sortSelect.setValue('date_desc');
        }
        this.elements.showDraftsOnly.checked = false;
        if (this.elements.assistantReviewOnly) this.elements.assistantReviewOnly.checked = false;
        this.paintReviewStart();

        this.elements.subjectFilterValue.textContent = 'All';
        this.elements.tagFilterValue.textContent = 'All';
        this.elements.dateFilterValue.textContent = 'All Time';
        const kindSelect = document.getElementById('sessionKindFilter');
        if (kindSelect) kindSelect.value = 'all';
        // Back to the default, Mistakes, and remembered as the choice.
        this.setResultFilter('mistakes');
        this.elements.sessionFilterValue.textContent = 'All';
        
        this.clearSubjectSelection();
        this.clearTagSelection();
        this.clearSessionSelection();
        this.clearDifficultySelection();
        this.clearTimeInputs();
        this.syncFilterControls();

        this.resetDateControls();

        this.resetAndLoad();
    }
    

    updateActiveFilters() {
        const chips = [];

        if (this.filters.searchQuery) {
            chips.push({ label: `Search: "${this.filters.searchQuery}"`, type: 'search' });
        }
        if (this.filters.fieldFilters) {
            for (const [field, value] of Object.entries(this.filters.fieldFilters)) {
                chips.push({ label: `${field}: "${value}"`, type: `field_${field}` });
            }
        }
        if (this.filters.subjectIds.length > 0) {
            const subjectLabel = this.filters.subjectMode === 'and'
                ? `${this.filters.subjectIds.length} subjects (all match)`
                : `${this.filters.subjectIds.length} subject(s)`;
            chips.push({ label: subjectLabel, type: 'subject' });
        }
        if (this.filters.tagIds.length > 0) {
            chips.push({ label: this.tagChipLabel(), type: 'tag' });
        }
        if (this.filters.untagged) {
            chips.push({ label: 'No error type', type: 'untagged' });
        }
        if (this.filters.difficultyLevels.length > 0) {
            const words = [...this.filters.difficultyLevels].sort((a, b) => a - b)
                .map(d => window.WimiDifficulty.labelFor(d) || String(d));
            chips.push({ label: `Difficulty: ${words.join(', ')}`, type: 'difficulty' });
        }
        if (this.filters.timeMin !== null || this.filters.timeMax !== null) {
            const range = window.WimiDifficultyTimeLinks.timeRangeLabel(
                this.filters.timeMin, this.filters.timeMax);
            chips.push({ label: `Time: ${range}`, type: 'time' });
        }
        if (this.filters.missingAny.length > 0) {
            const missing = ['difficulty', 'time']
                .filter(w => this.filters.missingAny.includes(w));
            chips.push({ label: `Missing ${missing.join(' or ')}`, type: 'missing' });
        }
        if (this.filters.countedSubjectId !== null) {
            chips.push({ label: this.countedChipLabel(), type: 'counted' });
        }
        if (this.filters.dateFrom || this.filters.dateTo) {
            chips.push({ label: 'Date range', type: 'date' });
        }
        if (this.filters.sessionId) {
            chips.push({ label: 'Session', type: 'session' });
        }
        if (this.filters.sessionKind && this.filters.sessionKind !== 'all') {
            const kindLabels = { practice: 'Practice', practice_exam: 'Practice exam',
                                 unspecified: 'Unspecified' };
            chips.push({ label: `Kind: ${kindLabels[this.filters.sessionKind] || this.filters.sessionKind}`,
                         type: 'kind' });
        }
        if (this.filters.isDraft) {
            chips.push({ label: 'Drafts only', type: 'draft' });
        }
        if (this.filters.assistantReview) {
            chips.push({ label: 'From the assistant, to review, in the order it made them',
                         type: 'review' });
        }
        // Only a departure from the default (Mistakes) is a chip.
        if (this.filters.result === 'all' || this.filters.result === 'correct') {
            chips.push({ label: this.filters.result === 'all' ? 'Result: All' : 'Result: Correct',
                         type: 'result' });
        }
        
        this.elements.activeFilters.style.display = chips.length > 0 ? 'flex' : 'none';

        // The remove control is a <button>, not a <span onclick>. That is
        // #304's defect verbatim -- a span with a click handler and no role,
        // tabindex or key handler is operable by mouse only -- on an element
        // the audit did not reach because it walked the page with no filters
        // applied. Same change, same reason, named in the PR rather than
        // left for a second pass.
        this.elements.filterChips.innerHTML = chips.map(chip => `
            <span class="filter-chip" data-testid="browser-filter-chip-${WimiEscape.attr(chip.type)}">
                ${WimiEscape.attr(chip.label)}
                <button type="button" class="remove-chip" data-type="${WimiEscape.attr(chip.type)}" data-testid="browser-filter-chip-${WimiEscape.attr(chip.type)}-remove" aria-label="Remove filter ${WimiEscape.attr(chip.label)}">×</button>
            </span>
        `).join('');
        
        // Add remove handlers
        this.elements.filterChips.querySelectorAll('.remove-chip').forEach(btn => {
            btn.addEventListener('click', (e) => {
                e.stopPropagation();
                this.removeFilter(btn.dataset.type);
            });
        });
    }
    
    removeFilter(type) {
        if (type.startsWith('field_')) {
            const fieldName = type.substring(6);
            delete this.filters.fieldFilters[fieldName];
            this.rebuildSearchInput();
            this.resetAndLoad();
            return;
        }
        switch (type) {
            case 'search':
                this.filters.searchQuery = '';
                this.filters.fieldFilters = {};
                this.elements.searchInput.value = '';
                break;
            case 'subject':
                this.filters.subjectIds = [];
                this.elements.subjectFilterValue.textContent = 'All';
                this.clearSubjectSelection();
                break;
            case 'tag':
                this.filters.tagIds = [];
                this.filters.tagMode = 'any';
                this.clearTagSelection();
                this.syncFilterControls();
                break;
            case 'untagged':
                this.filters.untagged = false;
                this.syncFilterControls();
                break;
            case 'difficulty':
                this.filters.difficultyLevels = [];
                this.clearDifficultySelection();
                this.syncFilterControls();
                break;
            case 'time':
                this.filters.timeMin = null;
                this.filters.timeMax = null;
                this.clearTimeInputs();
                this.syncFilterControls();
                break;
            case 'missing':
                this.filters.missingAny = [];
                this.syncFilterControls();
                break;
            case 'counted':
                this.filters.countedSubjectId = null;
                this.filters.countedParentId = null;
                break;
            case 'date':
                this.resetDateControls();
                break;
            case 'session':
                this.filters.sessionId = null;
                this.elements.sessionFilterValue.textContent = 'All';
                this.clearSessionSelection();
                break;
            case 'draft':
                this.filters.isDraft = null;
                this.elements.showDraftsOnly.checked = false;
                break;
            case 'review':
                this.setAssistantReview(false, { reload: false });
                break;
            case 'kind': {
                this.filters.sessionKind = 'all';
                const kindSelect = document.getElementById('sessionKindFilter');
                if (kindSelect) kindSelect.value = 'all';
                break;
            }
            case 'result':
                this.setResultFilter('mistakes');
                break;
        }
        this.resetAndLoad();
    }

    /**
     * Rebuild the search input text from current plainText + fieldFilters.
     */
    rebuildSearchInput() {
        let parts = [];
        if (this.filters.searchQuery) {
            parts.push(this.filters.searchQuery);
        }
        for (const [field, value] of Object.entries(this.filters.fieldFilters)) {
            if (value.includes(' ')) {
                parts.push(`${field}:"${value}"`);
            } else {
                parts.push(`${field}:${value}`);
            }
        }
        this.elements.searchInput.value = parts.join(' ');
    }
    
    // Pagination
    updatePagination() {
        const hasMore = this.entries.length < this.totalEntries;
        
        this.elements.paginationArea.style.display = this.entries.length > 0 ? 'flex' : 'none';
        this.elements.loadMoreBtn.style.display = hasMore ? 'inline-block' : 'none';
        
        this.elements.showingStart.textContent = this.entries.length > 0 ? 1 : 0;
        this.elements.showingEnd.textContent = this.entries.length;
        this.elements.totalCount.textContent = this.totalEntries;
    }
    
    loadMore() {
        this.currentPage++;
        this.loadEntries(true);
    }
    
    resetAndLoad() {
        this.currentPage = 1;
        this.entries = [];
        this.loadEntries();
    }
    
    // UI state methods
    showLoading() {
        this.elements.loadingState.style.display = 'flex';
        this.elements.emptyState.style.display = 'none';
        this.elements.entryGrid.style.display = 'none';
    }
    
    hideLoading() {
        this.elements.loadingState.style.display = 'none';
    }
    
    /**
     * From the assistant, to review (#1117 Wave 3), on or off. On, it shows
     * every result -- an assistant's block logs right answers too -- for
     * this visit only: the remembered Result choice is not overwritten,
     * and turning the filter off puts it back.
     */
    setAssistantReview(on, { reload = true } = {}) {
        this.filters.assistantReview = !!on;
        if (this.elements.assistantReviewOnly) this.elements.assistantReviewOnly.checked = !!on;
        const select = document.getElementById('resultFilter');
        if (on) {
            if (this.filters.result !== 'all') this.resultBeforeReview = this.filters.result;
            this.filters.result = 'all';
            if (select) select.value = 'all';
        } else if (this.resultBeforeReview) {
            this.filters.result = this.resultBeforeReview;
            if (select) select.value = this.resultBeforeReview;
            this.resultBeforeReview = null;
        }
        this.paintReviewStart();
        if (reload) this.resetAndLoad();
    }

    /** The header's count, shown only while there is something to review. */
    paintAssistantReviewCount(count) {
        this.assistantReviewTotal = count;
        if (this.elements.reviewCount) this.elements.reviewCount.textContent = String(count);
        if (this.elements.reviewStat) this.elements.reviewStat.hidden = count === 0;
        this.paintReviewStart();
    }

    paintReviewStart() {
        const btn = this.elements.reviewStart;
        if (btn) btn.hidden = !(this.filters.assistantReview && this.assistantReviewTotal > 0);
    }

    /** Open the first one in the entry form; Save & Next goes on from it. */
    async startAssistantReview() {
        try {
            const found = await api.getAssistantReviewCount(this.examContextId);
            const first = found && found.first;
            if (!first) {
                this.paintAssistantReviewCount(0);
                return;
            }
            window.location.href = `question_entry.html?session_id=${encodeURIComponent(first.review_session_id)}`
                + `&entry=${encodeURIComponent(first.entry_id)}`;
        } catch (e) {
            console.error('Could not open the first entry to review:', e);
        }
    }

    /** Set the Result filter and remember it (#831 Wave 2). A failed save
     *  leaves the filter applied for this visit and says nothing. */
    setResultFilter(value) {
        this.filters.result = value;
        const select = document.getElementById('resultFilter');
        if (select) select.value = value;
        api.setEntryBrowserResult(value).catch(e =>
            console.warn('Could not remember the Result filter:', e));
    }

    showEmpty() {
        this.elements.emptyState.style.display = 'flex';
        this.elements.entryGrid.style.display = 'none';
        this.elements.paginationArea.style.display = 'none';
        
        // Update empty state message based on filters
        // #702: whatever loadEntries() sent as a filter counts here. The
        // Result filter is always sent (Mistakes is the default), so it
        // counts only when entries exist for it to have hidden (#831).
        const params = this.filterParams();
        const resultOnly = Object.keys(params).length === 1 && 'is_correct' in params;
        const hasFilters = resultOnly
            ? (this.stats ? (this.stats.total || 0) > 0 : true)
            : Object.keys(params).length > 0;

        document.getElementById('emptyTitle').textContent = hasFilters 
            ? 'No entries match your filters'
            : 'No entries yet';
        document.getElementById('emptyMessage').textContent = hasFilters
            ? 'Try adjusting your filters or search query.'
            : 'Start by creating your first question entry.';
    }
    
    showError(message) {
        this.hideLoading();
        this.elements.emptyState.style.display = 'flex';
        document.getElementById('emptyTitle').textContent = 'Error';
        document.getElementById('emptyMessage').textContent = message;
    }
    
    // Utility methods
    formatDate(dateStr) {
        if (!dateStr) return '';
        // Bridge dates are bare ISO days ("2026-09-11"). new Date() would
        // parse that as UTC midnight and render the previous day anywhere
        // west of Greenwich, so build a local date from the components.
        const [y, m, d] = dateStr.slice(0, 10).split('-').map(Number);
        if (!y || !m || !d) return dateStr;
        const date = new Date(y, m - 1, d);
        return date.toLocaleDateString('en-US', {
            month: 'short',
            day: 'numeric',
            year: 'numeric'
        });
    }
    
    formatDateISO(date) {
        // Local calendar day, not toISOString() (UTC): after 20:00 in
        // UTC-4 the latter names tomorrow, and the "Today" preset filters
        // on a day that has no entries yet. This file got that right before
        // the other five sites did; it delegates since #286 so there is one
        // statement of the rule rather than two that can drift.
        return LocalDate.toISODate(date);
    }
    
    lightenColor(hex, amount) {
        if (!hex) return '#f3f4f6';
        // Convert hex to RGB, lighten, convert back
        let color = hex.replace('#', '');
        if (color.length === 3) {
            color = color.split('').map(c => c + c).join('');
        }
        const num = parseInt(color, 16);
        const r = Math.min(255, Math.floor((num >> 16) + (255 - (num >> 16)) * amount));
        const g = Math.min(255, Math.floor(((num >> 8) & 0x00FF) + (255 - ((num >> 8) & 0x00FF)) * amount));
        const b = Math.min(255, Math.floor((num & 0x0000FF) + (255 - (num & 0x0000FF)) * amount));
        return `rgb(${r}, ${g}, ${b})`;
    }

    // =========================================================================
    // Selection Mode (Export IDs)
    // =========================================================================

    enterSelectionMode() {
        this.selectionMode = true;
        this.selectedEntryIds.clear();

        // Show selection toolbar, hide the enter button
        if (this.elements.selectionToolbar) this.elements.selectionToolbar.style.display = 'flex';
        if (this.elements.enterSelectionBtn) this.elements.enterSelectionBtn.style.display = 'none';

        // Re-render cards to show checkboxes
        this.renderEntries(false);
        this.updateSelectionUI();

        // The selection toolbar exists on screen only from here, so the tour
        // rebuilds to reach its step (Export All Visible, #682).
        this.startTour();
    }

    exitSelectionMode() {
        this.selectionMode = false;
        this.selectedEntryIds.clear();

        // Hide selection toolbar, show the enter button
        if (this.elements.selectionToolbar) this.elements.selectionToolbar.style.display = 'none';
        if (this.elements.enterSelectionBtn) this.elements.enterSelectionBtn.style.display = '';
        if (this.elements.selectAllCheckbox) this.elements.selectAllCheckbox.checked = false;

        // Re-render cards to remove checkboxes
        this.renderEntries(false);
    }

    toggleEntrySelection(entryId) {
        if (this.selectedEntryIds.has(entryId)) {
            this.selectedEntryIds.delete(entryId);
        } else {
            this.selectedEntryIds.add(entryId);
        }

        // Update the card's visual state
        const card = this.elements.entryGrid.querySelector(`[data-entry-id="${entryId}"]`);
        if (card) {
            const checkbox = card.querySelector('.entry-checkbox');
            const isSelected = this.selectedEntryIds.has(entryId);
            card.classList.toggle('selected', isSelected);
            if (checkbox) checkbox.checked = isSelected;
        }

        this.updateSelectionUI();
    }

    selectAllVisible() {
        this.entries.forEach(entry => {
            this.selectedEntryIds.add(entry.id);
        });

        // Update all card visuals
        this.elements.entryGrid.querySelectorAll('.entry-card').forEach(card => {
            card.classList.add('selected');
            const checkbox = card.querySelector('.entry-checkbox');
            if (checkbox) checkbox.checked = true;
        });

        this.updateSelectionUI();
    }

    deselectAll() {
        this.selectedEntryIds.clear();

        this.elements.entryGrid.querySelectorAll('.entry-card').forEach(card => {
            card.classList.remove('selected');
            const checkbox = card.querySelector('.entry-checkbox');
            if (checkbox) checkbox.checked = false;
        });

        this.updateSelectionUI();
    }

    updateSelectionUI() {
        const count = this.selectedEntryIds.size;
        if (this.elements.selectionCount) {
            this.elements.selectionCount.textContent = `${count} selected`;
        }
        if (this.elements.exportSelectedBtn) {
            this.elements.exportSelectedBtn.disabled = count === 0;
        }
        if (this.elements.selectAllCheckbox) {
            this.elements.selectAllCheckbox.checked = count > 0 && count === this.entries.length;
        }
    }

    /**
     * Collect question IDs from selected entries and open the export dialog.
     */
    async exportSelectedIds() {
        const questionIds = [];
        let skippedCount = 0;

        this.entries.forEach(entry => {
            if (this.selectedEntryIds.has(entry.id)) {
                if (entry.question_id) {
                    questionIds.push(String(entry.question_id));
                } else {
                    skippedCount++;
                }
            }
        });

        if (questionIds.length === 0) {
            // Use a simple alert since toast.js may not be loaded on this page
            alert('None of the selected entries have a question ID.');
            return;
        }

        await ExportQuestionIdsDialog.show(questionIds, { skippedCount });
    }

    /**
     * Collect question IDs from all currently loaded/visible entries and open the export dialog.
     */
    async exportAllVisibleIds() {
        const questionIds = [];
        let skippedCount = 0;

        this.entries.forEach(entry => {
            if (entry.question_id) {
                questionIds.push(String(entry.question_id));
            } else {
                skippedCount++;
            }
        });

        if (questionIds.length === 0) {
            alert('None of the visible entries have a question ID.');
            return;
        }

        await ExportQuestionIdsDialog.show(questionIds, { skippedCount });
    }

    // ========================================
    // Search Autocomplete
    // ========================================

    setupSearchAutocomplete() {
        const input = this.elements.searchInput;
        const dropdown = document.getElementById('searchAutocomplete');
        if (!dropdown) return;

        input.addEventListener('keydown', (e) => {
            if (!dropdown.classList.contains('visible')) return;
            const items = dropdown.querySelectorAll('.autocomplete-item');
            if (items.length === 0) return;

            if (e.key === 'ArrowDown') {
                e.preventDefault();
                this.moveAutocompleteHighlight(1, items);
            } else if (e.key === 'ArrowUp') {
                e.preventDefault();
                this.moveAutocompleteHighlight(-1, items);
            } else if (e.key === 'Enter' || e.key === 'Tab') {
                if (this.autocompleteHighlightIndex >= 0) {
                    e.preventDefault();
                    this.selectAutocompleteItem(this.autocompleteHighlightIndex);
                }
            } else if (e.key === 'Escape') {
                this.hideAutocomplete();
            }
        });

        input.addEventListener('blur', () => {
            // Delay to allow click on item
            setTimeout(() => this.hideAutocomplete(), 150);
        });

        input.addEventListener('focus', () => {
            this.updateAutocomplete(input.value);
        });
    }

    updateAutocomplete(inputValue) {
        const dropdown = document.getElementById('searchAutocomplete');
        if (!dropdown) return;

        const input = this.elements.searchInput;
        const cursorPos = input.selectionStart || inputValue.length;

        // Get the word at cursor position
        const textBeforeCursor = inputValue.substring(0, cursorPos);
        const wordMatch = textBeforeCursor.match(/(\S+)$/);
        const currentWord = wordMatch ? wordMatch[1] : '';

        // Only show autocomplete for partial prefix matches (not already complete prefix:)
        if (!currentWord || currentWord.includes(':')) {
            this.hideAutocomplete();
            return;
        }

        const matches = this.SEARCH_PREFIXES.filter(p =>
            p.name.startsWith(currentWord.toLowerCase())
        );

        if (matches.length === 0) {
            this.hideAutocomplete();
            return;
        }

        this.autocompleteHighlightIndex = -1;
        dropdown.innerHTML = matches.map((p, i) => `
            <div class="autocomplete-item" data-index="${i}" data-prefix="${p.name}" data-testid="browser-autocomplete-item-${p.name.replace(':', '')}">
                <span class="prefix-name">${p.name}</span>
                <span class="prefix-desc">${p.description}</span>
            </div>
        `).join('');

        dropdown.querySelectorAll('.autocomplete-item').forEach(item => {
            item.addEventListener('mousedown', (e) => {
                e.preventDefault();
                this.selectAutocompleteItem(parseInt(item.dataset.index));
            });
        });

        dropdown.classList.add('visible');
    }

    selectAutocompleteItem(index) {
        const dropdown = document.getElementById('searchAutocomplete');
        if (!dropdown) return;
        const items = dropdown.querySelectorAll('.autocomplete-item');
        if (index < 0 || index >= items.length) return;

        const prefix = items[index].dataset.prefix;
        const input = this.elements.searchInput;
        const value = input.value;
        const cursorPos = input.selectionStart || value.length;

        // Find the partial word before cursor
        const textBeforeCursor = value.substring(0, cursorPos);
        const wordMatch = textBeforeCursor.match(/(\S+)$/);
        const wordStart = wordMatch ? cursorPos - wordMatch[1].length : cursorPos;

        // Replace partial word with full prefix
        const newValue = value.substring(0, wordStart) + prefix + value.substring(cursorPos);
        input.value = newValue;

        // Position cursor after the colon
        const newCursorPos = wordStart + prefix.length;
        input.setSelectionRange(newCursorPos, newCursorPos);
        input.focus();

        this.hideAutocomplete();
    }

    moveAutocompleteHighlight(direction, items) {
        if (!items || items.length === 0) return;

        // Remove previous highlight
        items.forEach(item => item.classList.remove('highlighted'));

        // Calculate new index with wrapping
        this.autocompleteHighlightIndex += direction;
        if (this.autocompleteHighlightIndex >= items.length) {
            this.autocompleteHighlightIndex = 0;
        } else if (this.autocompleteHighlightIndex < 0) {
            this.autocompleteHighlightIndex = items.length - 1;
        }

        items[this.autocompleteHighlightIndex].classList.add('highlighted');
    }

    hideAutocomplete() {
        const dropdown = document.getElementById('searchAutocomplete');
        if (dropdown) {
            dropdown.classList.remove('visible');
            dropdown.innerHTML = '';
        }
        this.autocompleteHighlightIndex = -1;
    }
}

// Initialize browser
const entryBrowser = new EntryBrowser();