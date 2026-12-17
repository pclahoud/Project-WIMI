/**
 * WIMI Settings Page
 * Manages user preferences with live preview, save/cancel workflow.
 */

class SettingsPage {
    constructor() {
        this.originalPreferences = null;
        this.currentPreferences = null;
        this.isDirty = false;
        this.isSaving = false;
        // Latch so markSettingsPageReady() is idempotent. The page ships
        // `inert`; that one function is what removes it (#119).
        this.isPageReady = false;
        // Incremented by every markDirty(). saveSettings() snapshots it beside
        // the diff it is about to send and only calls clearDirty() if it has
        // not moved, so a field changed while a save is in flight is not
        // reported as saved (#119, the shape #267 fixed on the entry form).
        this.editGeneration = 0;

        // Default preference values (must match UserPreferences dataclass defaults)
        this.DEFAULTS = {
            theme_name: 'default',
            primary_color_hex: '#2196F3',
            secondary_color_hex: '#FFC107',
            font_family: 'system',
            font_size_scale: 1.0,
            ui_density: 'comfortable',
            show_animations: true,
            default_session_duration_minutes: 60,
            default_break_interval_minutes: 25,
            default_long_break_minutes: 15,
            manual_break_control: false,
            long_break_interval_rounds: 4,
            timer_display_size: 'normal',
            hotkey_timer_pause_resume: 'Alt+P',
            hotkey_timer_new_round: 'Alt+N',
            hotkey_timer_end_round: 'Alt+E',
            analytics_detail_level: 'advanced',
            dashboard_auto_refresh_seconds: 300,
            show_performance_trends: true,
            show_mistake_patterns: true,
            show_subject_breakdown: true,
            show_time_analytics: true,
            // #60, decided on #380: 0.80 by default, 0.10-0.95 by 0.05.
            calendar_default_view: 'week',
            calendar_time_slot_minutes: 30,
            show_weekend_in_calendar: true,
            entry_review_items_per_page: 25,
            entry_review_default_sort_field: 'answered_incorrectly_date',
            entry_review_default_sort_direction: 'desc',
            // anki_integration_enabled and ankiconnect_port are not here (#784):
            // Settings -> Anki saves them itself on change, so a Reset must not
            // switch Anki off behind a panel that says nothing waits for Save.
            auto_backup_enabled: true,
            backup_frequency_hours: 24,
            backup_retention_days: 30,
            realtime_update_delay_ms: 1500,
            mcp_server_enabled: false,
            mcp_server_port: 8000,
            // #984 Wave 1: off by default (decision 9).
            mcp_write_enabled: false,
            // Question Banks (#509). All three are user-level choices with a
            // control on this page, and they were missing here -- the case the
            // comment below warns about. pane_default_source_id goes back to
            // null, i.e. no bank chosen; the banks themselves are data and a
            // reset does not touch them.
            pane_open_mode: 'last',
            pane_default_source_id: null,
            pane_shortcut_opens: 'current',
            // Speech to text (#59). Two of these are device-local --
            // update_settings() routes stt_model_size and stt_input_device_id
            // to device_settings -- but DEFAULTS is also what
            // resetToDefaults() posts wholesale, so a field missing from here
            // is silently un-resettable whichever store owns it.
            // tests/test_settings_defaults_cover_the_page.py holds every
            // data-field on the page to that, with a named exemption list.
            //
            // null for both of those is the stored default and not a
            // placeholder: "whichever model the pin table recommends" and
            // "whatever the system calls the default microphone" each live in
            // exactly one place, and restating a size or a device id here
            // would be a second answer that drifts.
            //
            // stt_show_first_use_notice has no control on this page -- the
            // entry form clears it once the student has been told where their
            // audio goes -- but it is a stored preference, and a reset that
            // leaves it alone is a reset that lies.
            stt_priming_enabled: true,
            stt_show_first_use_notice: true,
            stt_model_size: null,
            stt_input_device_id: null
        };

        // Visual fields that trigger live preview
        this.VISUAL_FIELDS = [
            'theme_name', 'primary_color_hex', 'secondary_color_hex',
            'font_family', 'font_size_base_px', 'ui_density', 'show_animations'
        ];

        // Base px for font scale conversion
        this.FONT_BASE_PX = 16;

        // ID for the animation-kill style tag
        this._animationStyleTagId = 'wimi-no-animations';

        // Per-exam analytics chart definitions
        this.CHART_DEFINITIONS = [
            { key: 'subject_sunburst', label: 'Subject Sunburst', dimensionOnly: false },
            { key: 'tag_chart', label: 'Mistake Type Chart', dimensionOnly: false },
            { key: 'activity_chart', label: 'Activity Chart', dimensionOnly: false },
            { key: 'activity_heatmap', label: 'Activity Heatmap', dimensionOnly: false },
            { key: 'streak_stats', label: 'Streak Statistics', dimensionOnly: false },
            { key: 'weekly_goal', label: 'Weekly Goal', dimensionOnly: false },
            { key: 'difficulty_distribution', label: 'Difficulty Distribution', dimensionOnly: false },
            { key: 'difficulty_time', label: 'Difficulty and Time Spent', dimensionOnly: false },
            { key: 'patterns_insights', label: 'Patterns & Insights', dimensionOnly: false },
            { key: 'cross_dimension_heatmap', label: 'Cross-Dimension Heatmap', dimensionOnly: true },
            { key: 'study_recommendations', label: 'Study Recommendations', dimensionOnly: true },
            { key: 'interaction_effects', label: 'Interaction Effects', dimensionOnly: true },
            { key: 'weight_analysis', label: 'Weight Analysis', dimensionOnly: false },
            { key: 'source_comparison', label: 'Question Banks Compared', dimensionOnly: false }
        ];
        this._examAnalyticsConfig = null;
        this._selectedExamId = null;
        this._examHasDimensions = false;

        if (document.readyState === 'loading') {
            document.addEventListener('DOMContentLoaded', () => this.init());
        } else {
            this.init();
        }
    }

    async init() {
        try {
            await api.ready();
            this.setupNavigation();
            this.setupInputHandlers();
            this.setupActionButtons();
            this.setupKeyboardShortcuts();
            this.setupHotkeyCapture();
            this.setupUnsavedChangesGuard();
            await this.loadSettings();
            this.listenForAssistantChanges();
            await this.initExamAnalytics();
            await this.initProfileSection();
            await this.initQuestionBanks();
            await this.initSpeechToText();
            await this.initAddons();
            await this.initDataFolder();
            await this.initFolderSync();
            await this.refreshMcpStatus();
            await this.initAbout();
            this.initTourReplay();

            // Handle URL hash navigation (e.g., from gear icon on dashboard)
            this.handleHashNavigation();
        } finally {
            // In a `finally`, and that is the load-bearing part: `await
            // api.ready()` can reject and none of the init sections below it
            // is individually guaranteed to catch. A permanently gated page
            // is a far worse bug than the one this gate fixes (#114's own
            // rule), so every exit from init() releases it.
            this.markSettingsPageReady();
            this.startTour();
        }
    }

    /**
     * The first-run tour (#430). Called once the page gate has released, and
     * again on every view change -- a panel switch, an exam chosen for
     * Per-Exam Analytics -- because a step renders only on the panel it
     * describes, and a panel switch hides the old panel rather than removing
     * it. A call while a step is open rebuilds the tour from what renders now
     * (tour.js start()). Never before the release: until then .app-container
     * is inert, so a tour drawn over it could be neither reached nor read.
     * Behind a typeof check and a try, so a broken tour cannot break the page.
     */
    startTour() {
        if (!this.isPageReady) return;
        try {
            if (typeof WimiTour !== 'undefined') WimiTour.start('settings');
        } catch (e) {
            console.error('Tour failed to start:', e);
        }
    }

    /**
     * Hand the page to the student: clear `inert` and say so.
     *
     * Until this runs, .app-container ships `inert`, so a click has nowhere to
     * land and a keystroke cannot be typed -- which is the point.
     * populateForm() overwrites `value` / `checked` on every [data-field]
     * element from the stored preferences, and clearDirty() runs on the next
     * line, so a theme or a colour chosen before that moment was reverted with
     * the unsaved-changes guard still reading clean: no toast, no console
     * error, nothing (#119).
     *
     * It releases at the END of init(), not after loadSettings(). The two are
     * different moments and the tail writes controls too: renderPaneOpenMode()
     * rebuilds #pane_default_source_id, and renderSttDevices() /
     * renderSttModels() assign `select.value` outright for #stt_input_device_id
     * and #stt_model_size. All three carry `data-field`, so all three are
     * saved by the same machinery -- releasing after loadSettings() would
     * leave the same defect on a narrower window, which is the version of this
     * fix that looks finished.
     */
    markSettingsPageReady() {
        if (this.isPageReady) return;
        this.isPageReady = true;

        const page = document.querySelector('.app-container');
        if (page) page.removeAttribute('inert');

        // Say so (#127). `inert` removes .app-container from the accessibility
        // tree as well as refusing its input, so until this moment a screen
        // reader has been reading an empty document. .page-gate is the sibling
        // element that is not gated, and changing its text is what gets
        // announced; a gate too brief to be worth announcing clears it
        // instead. See src/web/js/page_gate.js.
        //
        // AFTER removeAttribute, inside a try, behind a typeof check, and its
        // return value deliberately ignored. Nothing added for assistive tech
        // -- a forgotten <script> tag included -- may be able to leave the
        // page gated.
        try {
            if (typeof PageGate !== 'undefined') PageGate.release('Settings ready.');
        } catch (err) {
            console.warn('PageGate.release failed; the page is released anyway:', err);
        }
    }

    /**
     * Fill in the About panel's version (#195).
     *
     * Read from `getAppInfo`, which returns `app.APP_VERSION`, rather than
     * written into the HTML. A version number is exactly the kind of literal
     * that goes stale silently -- the notices beside it are only worth
     * anything if they describe the build the student is actually running.
     *
     * Failure is non-fatal and leaves the placeholder: an About panel that
     * cannot show a version is a cosmetic problem, and throwing here would
     * take the rest of `init()` with it.
     */
    async initAbout() {
        const el = document.getElementById('aboutAppVersion');
        if (!el) return;
        try {
            const info = await api.getAppInfo();
            if (info && info.version) {
                el.textContent = info.version;
            }
        } catch (e) {
            console.warn('Could not read the app version for the About panel:', e);
        }
    }

    // =========================================================================
    // Navigation
    // =========================================================================

    setupNavigation() {
        // Use event delegation on the sidebar for both static and dynamic nav items
        const sidebar = document.querySelector('.settings-sidebar');
        if (sidebar) {
            sidebar.addEventListener('click', (e) => {
                const navItem = e.target.closest('.settings-nav-item');
                if (!navItem) return;

                const panelName = navItem.getAttribute('data-panel');

                // Remove active from all nav items (including dynamic ones)
                sidebar.querySelectorAll('.settings-nav-item').forEach(item => item.classList.remove('active'));

                // Remove active from all panels
                document.querySelectorAll('.settings-panel').forEach(panel => panel.classList.remove('active'));

                // Activate clicked nav item and matching panel
                navItem.classList.add('active');
                const targetPanel = document.querySelector(`.settings-panel[data-panel="${panelName}"]`);
                if (targetPanel) {
                    targetPanel.classList.add('active');
                }
                // A no-op before the release: handleHashNavigation() clicks a
                // nav item during init(), and init()'s own call covers that.
                this.startTour();
            });
        }
    }

    // =========================================================================
    // Input Handlers
    // =========================================================================

    setupInputHandlers() {
        const fields = document.querySelectorAll('[data-field]');
        // Track which fields we have already bound to avoid double-binding
        // color inputs (two elements share the same data-field).
        const boundFields = new Set();

        fields.forEach(el => {
            const field = el.getAttribute('data-field');

            // Skip disabled (coming-soon) controls
            if (el.disabled) return;

            // ------ Color inputs come in pairs (color picker + text) ------
            if (field === 'primary_color_hex' || field === 'secondary_color_hex') {
                // Only bind once per field
                if (boundFields.has(field)) return;
                boundFields.add(field);

                const group = el.closest('.color-input-group');
                if (!group) return;

                const colorInput = group.querySelector('input[type="color"]');
                const textInput = group.querySelector('input[type="text"]');

                if (colorInput) {
                    colorInput.addEventListener('input', () => {
                        if (textInput) textInput.value = colorInput.value;
                        this._onFieldChange(field, colorInput.value);
                    });
                }

                if (textInput) {
                    textInput.addEventListener('input', () => {
                        const hex = textInput.value.trim();
                        if (/^#[0-9a-fA-F]{6}$/.test(hex)) {
                            if (colorInput) colorInput.value = hex;
                            this._onFieldChange(field, hex);
                        }
                    });
                }
                return;
            }

            // ------ Checkboxes ------
            if (el.type === 'checkbox') {
                el.addEventListener('change', () => {
                    this._onFieldChange(field, el.checked);
                });
                return;
            }

            // ------ Number inputs ------
            if (el.type === 'number') {
                el.addEventListener('change', () => {
                    this._onFieldChange(field, parseFloat(el.value));
                });
                return;
            }

            // ------ Entry browser default sort (#504) ------
            if (field === 'entry_review_default_sort_field' ||
                field === 'entry_review_default_sort_direction') {
                el.addEventListener('change', () => this._onSortChange());
                return;
            }

            // ------ Select / text / everything else ------
            el.addEventListener('change', () => {
                this._onFieldChange(field, el.value);
            });
        });
    }

    /**
     * The entry browser's default sort as the page shows it: a base and a
     * direction (#504).
     *
     * The browser reads ONE value, `entry_review_default_sort_field`, and it
     * already carries the direction ("date_desc"), which is why the separate
     * direction control used to do nothing. So the page shows the two halves
     * and stores them joined. A stored value that is not of that shape (the
     * column's legacy default "answered_incorrectly_date") is shown as what
     * the browser actually does with it: date, newest first.
     */
    static splitSortPreference(prefs) {
        const m = /^(date|difficulty)_(asc|desc)$/.exec(
            (prefs && prefs.entry_review_default_sort_field) || '');
        return m ? { base: m[1], dir: m[2] } : { base: 'date', dir: 'desc' };
    }

    _onSortChange() {
        const base = document.getElementById('entry_review_default_sort_field').value;
        const dir = document.getElementById('entry_review_default_sort_direction').value;
        this._onFieldChange('entry_review_default_sort_direction', dir);
        this._onFieldChange('entry_review_default_sort_field', `${base}_${dir}`);
    }

    /**
     * Centralized handler for any field change.
     */
    _onFieldChange(field, value) {
        if (!this.currentPreferences) return;

        // The student changed this setting (#1117 decision 3): the
        // assistant's bubble on it goes.
        this._preferenceEdited(field === 'font_size_base_px' ? 'font_size_scale' : field);

        // Convert font size px → internal scale value
        if (field === 'font_size_base_px') {
            this.currentPreferences.font_size_scale = parseInt(value) / this.FONT_BASE_PX;
        } else {
            this.currentPreferences[field] = value;
        }

        // When theme changes, sync color pickers to the new theme's palette
        if (field === 'theme_name') {
            this._applyThemeToColorPickers(value);
        }

        this.markDirty();

        if (this.VISUAL_FIELDS.includes(field)) {
            this.applyLivePreview();
        }
    }

    // =========================================================================
    // The assistant's bubbles (#1117 Wave 4)
    // =========================================================================
    //
    // A preference an assistant changed (settings.update_preferences) carries
    // "Entered by the AI assistant" beside its control, and a question bank it
    // made or changed carries one on its row, until the student changes that
    // thing. The bubble is built by assistant_mark.js and carries NO
    // data-field: the page's flat save reads every [data-field], and a bubble
    // posting a key would be #476's unknown-key failure. Undo is refused while
    // the page has unsaved changes.

    /** The control a preference's bubble sits beside: its .form-group. */
    _preferenceAnchor(field) {
        const name = field === 'font_size_scale' ? 'font_size_base_px' : field;
        // Matched by reading each control's attribute rather than by a
        // selector naming it, so this file names no field it does not own.
        const control = Array.from(document.querySelectorAll('[data-field]'))
            .find(el => el.getAttribute('data-field') === name);
        if (!control) return null;
        return control.closest('.form-group') || control.parentElement;
    }

    _markOptions(mark, label, onUndone) {
        return {
            fieldLabel: label,
            confirm: AssistantMark.confirmFor(mark),
            beforeUndo: () => (this.isDirty
                ? 'Save or cancel your own changes first. Undo puts back only what the assistant changed.'
                : null),
            onUndone: onUndone,
            onRefused: () => {}
        };
    }

    async drawPreferenceMarks() {
        if (typeof AssistantMark === 'undefined') return;
        const token = (this._prefMarksToken = (this._prefMarksToken || 0) + 1);
        const marks = await AssistantMark.fetchMarks('preferences', [0]);
        if (token !== this._prefMarksToken) return;
        AssistantMark.unmountAll(document, 'settings-pref-mark-');
        this._prefMarks = AssistantMark.latestByField(marks);
        Object.entries(this._prefMarks).forEach(([field, mark]) => {
            const anchor = this._preferenceAnchor(field);
            if (!anchor) return;
            const label = anchor.querySelector('label');
            const opts = this._markOptions(mark,
                label ? label.textContent.trim() : 'this setting',
                (result) => this._afterAssistantUndo(result));
            opts.key = `settings-pref-mark-${field}`;
            opts.where = 'append';
            AssistantMark.mount(anchor, mark, opts);
        });
    }

    _preferenceEdited(field) {
        if (typeof AssistantMark === 'undefined' || !this._prefMarks || !this._prefMarks[field]) return;
        delete this._prefMarks[field];
        AssistantMark.unmount(`settings-pref-mark-${field}`);
        AssistantMark.edited('preferences', 0, field);
    }

    async _afterAssistantUndo(result) {
        this.showToast((result && result.message) || 'The assistant\'s change was undone.', 'success');
        await this.loadSettings();
        this.applyLivePreview();
        if (window.eventBus) eventBus.emit('settings:changed', this.currentPreferences);
    }

    /**
     * An assistant changed a preference or a question bank while this page
     * is open: show it, unless the student has unsaved changes here, which
     * are never overwritten.
     */
    listenForAssistantChanges() {
        if (typeof AssistantMark === 'undefined') return;
        // settings_bank_memory.js says when the student pointed one of a
        // bank's categories at a subject, or forgot one.
        window.addEventListener('wimi:bank-categories-edited', (e) => {
            const bankId = e && e.detail ? Number(e.detail.bankId) : NaN;
            if (Number.isInteger(bankId)) this._questionBankEdited(bankId, 'category_subjects');
        });
        AssistantMark.onApplied(['preferences', 'question_source'], (event, marks) => {
            if (marks.some(m => m.target_kind === 'question_source')) {
                this.initQuestionBanks();
            }
            if (!marks.some(m => m.target_kind === 'preferences')) return;
            if (this.isDirty) {
                this.showToast('The assistant changed a setting. Your unsaved changes are kept; save or cancel them to see its change.', 'info');
                return;
            }
            this.loadSettings().then(() => this.applyLivePreview());
        });
    }

    /** The bubbles on the question banks listed (#1117 Wave 4). */
    async drawQuestionBankMarks() {
        if (typeof AssistantMark === 'undefined') return;
        const container = document.getElementById('questionBankList');
        if (!container) return;
        const token = (this._bankMarksToken = (this._bankMarksToken || 0) + 1);
        const marks = await AssistantMark.fetchMarks('question_source',
            (this._questionBanks || []).map(b => b.id));
        if (token !== this._bankMarksToken) return;
        AssistantMark.unmountAll(container, 'settings-qbank-mark-');
        this._bankMarks = AssistantMark.byTarget(marks);
        this._bankMarks.forEach((list, bankId) => {
            const item = container.querySelector(`[data-testid="settings-qbank-item-${bankId}"]`);
            if (!item) return;
            const bank = (this._questionBanks || []).find(b => b.id === bankId);
            const name = bank ? bank.name : 'this bank';
            const byField = AssistantMark.latestByField(list);
            const categories = byField.category_subjects;
            delete byField.category_subjects;
            const rest = AssistantMark.newest(Object.values(byField));
            const undone = (result) => {
                this.showToast((result && result.message) || 'The assistant\'s change was undone.', 'success');
                this.initQuestionBanks();
            };
            if (rest) {
                const row = item.querySelector('.qbank-row');
                const opts = this._markOptions(rest, name, undone);
                opts.key = `settings-qbank-mark-${bankId}`;
                opts.where = 'after';
                if (row) AssistantMark.mount(row, rest, opts);
            }
            if (categories) {
                const opts = this._markOptions(categories,
                    `where ${name}'s categories go`, undone);
                opts.key = `settings-qbank-mark-${bankId}-categories`;
                opts.where = 'append';
                AssistantMark.mount(item, categories, opts);
            }
        });
    }

    /** The student changed `field` of a question bank: its bubble goes. */
    async _questionBankEdited(bankId, field) {
        if (typeof AssistantMark === 'undefined') return;
        await AssistantMark.edited('question_source', bankId, field);
        await this.drawQuestionBankMarks();
    }

    /**
     * Sync color picker inputs and currentPreferences to a theme's palette.
     * @param {string} themeName - Key in WIMI_THEMES
     */
    _applyThemeToColorPickers(themeName) {
        const theme = window.WIMI_THEMES && window.WIMI_THEMES[themeName];
        if (!theme) return;

        // Update primary color
        this.currentPreferences.primary_color_hex = theme.primaryColorHex;
        const primaryPicker = document.getElementById('primary_color_hex_picker');
        const primaryText = document.getElementById('primary_color_hex');
        if (primaryPicker) primaryPicker.value = theme.primaryColorHex;
        if (primaryText) primaryText.value = theme.primaryColorHex;

        // Update secondary color
        this.currentPreferences.secondary_color_hex = theme.secondaryColorHex;
        const secondaryPicker = document.getElementById('secondary_color_hex_picker');
        const secondaryText = document.getElementById('secondary_color_hex');
        if (secondaryPicker) secondaryPicker.value = theme.secondaryColorHex;
        if (secondaryText) secondaryText.value = theme.secondaryColorHex;
    }

    // =========================================================================
    // Action Buttons
    // =========================================================================

    setupActionButtons() {
        const saveBtn = document.getElementById('saveBtn');
        const cancelBtn = document.getElementById('cancelBtn');
        const resetBtn = document.getElementById('resetDefaultsBtn');

        if (saveBtn) {
            saveBtn.addEventListener('click', () => this.saveSettings());
        }
        if (cancelBtn) {
            cancelBtn.addEventListener('click', () => this.cancelChanges());
        }
        if (resetBtn) {
            resetBtn.addEventListener('click', () => this.resetToDefaults());
        }
    }

    // =========================================================================
    // Keyboard Shortcuts
    // =========================================================================

    setupKeyboardShortcuts() {
        document.addEventListener('keydown', (e) => {
            // Skip when a hotkey capture field is focused
            if (document.activeElement && document.activeElement.classList.contains('hotkey-capture')) {
                return;
            }
            // Ctrl+S / Cmd+S -> save
            if ((e.ctrlKey || e.metaKey) && e.key === 's') {
                e.preventDefault();
                this.saveSettings();
                return;
            }
            // Escape -> cancel
            if (e.key === 'Escape') {
                this.cancelChanges();
            }
        });
    }

    // =========================================================================
    // Unsaved Changes Guard
    // =========================================================================

    setupUnsavedChangesGuard() {
        // Warn on browser/app-level navigation when dirty
        window.addEventListener('beforeunload', (e) => {
            if (this.isDirty) {
                e.preventDefault();
                e.returnValue = '';
            }
        });

        // Intercept the back link so we can (a) honor in-app history and
        // (b) prompt to save if dirty. If the user reached settings from
        // another WIMI page (e.g. Analytics Dashboard via the gear icon),
        // history.back() returns them to that page; otherwise we fall back
        // to the dashboard.
        const backLink = document.getElementById('backLink');
        if (backLink) {
            const goBack = () => {
                const ref = document.referrer || '';
                const cameFromWimi = ref.includes('/web/html/') && !ref.endsWith('/settings.html');
                if (cameFromWimi && window.history.length > 1) {
                    window.history.back();
                } else {
                    window.location.href = backLink.href;
                }
            };

            backLink.addEventListener('click', (e) => {
                e.preventDefault();
                if (!this.isDirty) {
                    goBack();
                    return;
                }
                if (confirm('You have unsaved changes. Save before leaving?')) {
                    this.saveSettings().then(goBack);
                } else {
                    this.revertLivePreview();
                    goBack();
                }
            });
        }
    }

    // =========================================================================
    // Load / Populate
    // =========================================================================

    async loadSettings() {
        try {
            const prefs = await api.getUserPreferences();
            this.originalPreferences = JSON.parse(JSON.stringify(prefs));
            this.currentPreferences = JSON.parse(JSON.stringify(prefs));
            this.populateForm(prefs);
            // #1117 Wave 4: the assistant's bubbles on the preferences it
            // changed. Not awaited: a slow read must not hold the page.
            this.drawPreferenceMarks();
            // This clearDirty() is only honest because the page ships `inert`
            // and is not released until init() finishes (#119). populateForm()
            // above overwrites every [data-field] control, so without the gate
            // a student's change made during load was reverted here and then
            // declared clean -- no toast, no console error, and the
            // unsaved-changes guard silent. Drop the gate and this line is a
            // lie again.
            this.clearDirty();
        } catch (e) {
            console.error('Failed to load settings:', e);
            this.showToast('Failed to load settings', 'error');
        }
    }

    /**
     * Populate the form controls from a preferences object.
     */
    populateForm(prefs) {
        const fields = document.querySelectorAll('[data-field]');
        // Track color fields we already populated (two elements per field)
        const populatedColorFields = new Set();

        fields.forEach(el => {
            const field = el.getAttribute('data-field');

            // ------ Font size select (virtual field → stored as font_size_scale) ------
            // Must be checked before the `field in prefs` guard since
            // font_size_base_px is a virtual field not present in prefs.
            if (field === 'font_size_base_px') {
                const scale = prefs.font_size_scale != null ? prefs.font_size_scale : 1.0;
                const px = Math.round(scale * 16);
                el.value = String(px);
                return;
            }

            // ------ Entry browser default sort, stored joined (#504) ------
            if (field === 'entry_review_default_sort_field' ||
                field === 'entry_review_default_sort_direction') {
                const sort = SettingsPage.splitSortPreference(prefs);
                el.value = field === 'entry_review_default_sort_field' ? sort.base : sort.dir;
                return;
            }

            if (!(field in prefs)) return;

            const value = prefs[field];

            // ------ Color inputs (pair) ------
            if (field === 'primary_color_hex' || field === 'secondary_color_hex') {
                if (populatedColorFields.has(field)) return;
                populatedColorFields.add(field);

                const group = el.closest('.color-input-group');
                if (!group) return;

                const colorInput = group.querySelector('input[type="color"]');
                const textInput = group.querySelector('input[type="text"]');
                if (colorInput) colorInput.value = value;
                if (textInput) textInput.value = value;
                return;
            }

            // ------ Checkboxes ------
            if (el.type === 'checkbox') {
                el.checked = !!value;
                return;
            }

            // ------ Select / text / number ------
            el.value = value;

            // A <select> handed a value no option carries lands on
            // selectedIndex -1, which paints an empty control with just the
            // chevron (issue #9). Degrade to the default the markup declares
            // instead. Only `option[selected]` counts: selects whose options
            // are built at runtime (the question bank picker) declare no
            // default on purpose, so a dangling id still shows blank there.
            if (el.tagName === 'SELECT' && el.selectedIndex === -1) {
                const declared = el.querySelector('option[selected]');
                if (declared) el.value = declared.value;
            }
        });
    }

    // =========================================================================
    // Dirty State
    // =========================================================================

    markDirty() {
        this.isDirty = true;
        // A save that started before this edit and finishes after it must not
        // claim the page is clean -- see the guard at the end of
        // saveSettings() (#119, #267). Bumping it here rather than in the
        // input handlers is deliberate: markDirty() is the single funnel every
        // edit already goes through (_onFieldChange is its only caller, and
        // every control, the hotkey capture included, routes through that), so
        // a new edit site cannot forget.
        this.editGeneration += 1;
        const warning = document.getElementById('previewWarning');
        if (warning) {
            warning.style.display = 'flex';
            warning.classList.add('visible');
        }
        const saveBtn = document.getElementById('saveBtn');
        if (saveBtn) {
            saveBtn.disabled = false;
        }
    }

    clearDirty() {
        this.isDirty = false;
        const warning = document.getElementById('previewWarning');
        if (warning) {
            warning.classList.remove('visible');
            warning.style.display = 'none';
        }
    }

    // =========================================================================
    // Live Preview
    // =========================================================================

    applyLivePreview() {
        if (!this.currentPreferences) return;
        const prefs = this.currentPreferences;
        const root = document.documentElement.style;

        // --- Theme Base Variables ---
        const themeName = prefs.theme_name || 'default';
        if (typeof _wimiApplyThemeVariables === 'function') {
            _wimiApplyThemeVariables(themeName);
            if (window.eventBus) eventBus.emit('theme:changed', { theme: themeName });
        }

        // --- Primary & Secondary Color ---
        // Derived by the same applier the page-load path uses, so a preview
        // cannot disagree with what a reload renders. This block had its own
        // copy of the arithmetic until #307, and the issue named only this
        // one -- the copy in themes.js was colouring every other page.
        if (typeof _wimiApplyColourPreferences === 'function') {
            _wimiApplyColourPreferences(prefs);
        }

        // --- Font Family ---
        // Applied by the same helper themes.js runs on every page load, so
        // the preview and the saved state cannot diverge.
        if (typeof _wimiApplyFontFamily === 'function') {
            _wimiApplyFontFamily(prefs.font_family);
        }

        // --- Font Size ---
        if (prefs.font_size_scale != null) {
            root.fontSize = (prefs.font_size_scale * this.FONT_BASE_PX) + 'px';
        }

        // --- UI Density ---
        if (prefs.ui_density) {
            switch (prefs.ui_density) {
                case 'compact':
                    root.setProperty('--space-sm', '0.25rem');
                    root.setProperty('--space-md', '0.75rem');
                    root.setProperty('--space-lg', '1rem');
                    root.setProperty('--space-xl', '1.5rem');
                    break;
                case 'spacious':
                    root.setProperty('--space-sm', '0.75rem');
                    root.setProperty('--space-md', '1.25rem');
                    root.setProperty('--space-lg', '2rem');
                    root.setProperty('--space-xl', '2.5rem');
                    break;
                case 'comfortable':
                default:
                    // Remove overrides, revert to CSS defaults
                    root.removeProperty('--space-sm');
                    root.removeProperty('--space-md');
                    root.removeProperty('--space-lg');
                    root.removeProperty('--space-xl');
                    break;
            }
        }

        // --- Animations ---
        this._applyAnimationPreference(prefs.show_animations);
    }

    /**
     * Enable or disable all CSS transitions via an injected style tag.
     */
    _applyAnimationPreference(showAnimations) {
        let tag = document.getElementById(this._animationStyleTagId);
        if (!showAnimations) {
            if (!tag) {
                tag = document.createElement('style');
                tag.id = this._animationStyleTagId;
                tag.textContent = '*, *::before, *::after { transition-duration: 0s !important; animation-duration: 0s !important; }';
                document.head.appendChild(tag);
            }
        } else {
            if (tag) {
                tag.remove();
            }
        }
    }

    /**
     * Revert all live preview CSS overrides back to stylesheet defaults.
     */
    revertLivePreview() {
        const root = document.documentElement.style;

        // Clear all theme variable overrides
        if (typeof _wimiGetAllThemeVarNames === 'function') {
            const allVars = _wimiGetAllThemeVarNames();
            for (const varName of allVars) {
                root.removeProperty(varName);
            }
        }

        // Color overrides
        root.removeProperty('--color-primary');
        root.removeProperty('--color-primary-hover');
        root.removeProperty('--color-primary-light');
        root.removeProperty('--color-primary-bg');
        root.removeProperty('--color-secondary');
        root.removeProperty('--color-secondary-hover');

        // Font family and size
        root.removeProperty('--font-family');
        root.fontSize = '';

        // Density spacing
        root.removeProperty('--space-sm');
        root.removeProperty('--space-md');
        root.removeProperty('--space-lg');
        root.removeProperty('--space-xl');

        // Animations style tag
        const tag = document.getElementById(this._animationStyleTagId);
        if (tag) {
            tag.remove();
        }
    }

    // =========================================================================
    // Save / Cancel / Reset
    // =========================================================================

    async saveSettings() {
        if (this.isSaving) return;
        this.isSaving = true;

        try {
            // Compute diff: only send changed fields
            const changes = {};
            for (const [key, value] of Object.entries(this.currentPreferences)) {
                if (JSON.stringify(value) !== JSON.stringify(this.originalPreferences[key])) {
                    changes[key] = value;
                }
            }

            if (Object.keys(changes).length === 0) {
                this.showToast('No changes to save', 'info');
                this.isSaving = false;
                return;
            }

            // Snapshot the diff and the edit counter in the same synchronous
            // block. Anything the student changes from here on is not in
            // `changes` (#119, #267).
            const savedGeneration = this.editGeneration;
            const storedBefore = this.originalPreferences;

            const updated = await api.updateUserPreferences(changes);
            // What the server now holds, whatever happened meanwhile.
            this.originalPreferences = JSON.parse(JSON.stringify(updated));

            // Did the student change a field while this write was in flight?
            // If so the write succeeded but the page is NOT clean, and saying
            // it was is the second half of #119: `currentPreferences` was
            // overwritten with the server's answer, so the newer value was
            // discarded while the control on screen still showed it, and
            // clearDirty() then hid the whole thing -- a second Save reported
            // "No changes to save", because the diff had been erased along
            // with the edit.
            const editedMidSave = this.editGeneration !== savedGeneration;
            if (!editedMidSave) {
                this.currentPreferences = JSON.parse(JSON.stringify(updated));
                this.clearDirty();
            }
            // When it was edited mid-save, `currentPreferences` is deliberately
            // left alone -- it still carries the newer value, so the diff on
            // the next save is exactly the in-flight edit and nothing else --
            // and `isDirty` is already true, set by the markDirty() that moved
            // the counter. There is nothing to do but not undo it.
            if (window.eventBus) eventBus.emit('settings:changed', updated);

            await this._reconcileMcpServer(storedBefore, updated);

            // A partial success must not read as a complete one (#240's rule,
            // #119's second half). "Settings saved successfully" beside a
            // still-dirty page is the sentence that hid this.
            this.showToast(
                editedMidSave
                    ? 'Settings saved. A change you made while it was saving is still unsaved.'
                    : 'Settings saved successfully',
                editedMidSave ? 'info' : 'success');
        } catch (e) {
            console.error('Failed to save settings:', e);
            this.showToast('Failed to save settings: ' + e.message, 'error');
        } finally {
            this.isSaving = false;
        }
    }

    cancelChanges() {
        if (!this.isDirty) return;
        this.currentPreferences = JSON.parse(JSON.stringify(this.originalPreferences));
        this.populateForm(this.originalPreferences);
        this.revertLivePreview();
        this.applyLivePreview();
        this.clearDirty();
    }

    async resetToDefaults() {
        // The scope is in the label and here, at the moment of the press
        // (owner, #652): Reset posts DEFAULTS, which covers exactly what the
        // page's Save covers. Controls that save themselves on change keep
        // their values. Not "device-local": stt_model_size is device-local
        // and IS reset; the line is whether a control waits for Save.
        if (!confirm('Reset everything Save covers to its default? Controls that save '
            + 'themselves keep their values: per-exam analytics, question bank '
            + 'addresses, Desktop site switches, Anki and add-ons. Your exams, subjects '
            + 'and entries are untouched.')) return;
        try {
            const storedBefore = this.originalPreferences;
            const updated = await api.updateUserPreferences(this.DEFAULTS);
            this.originalPreferences = JSON.parse(JSON.stringify(updated));
            this.currentPreferences = JSON.parse(JSON.stringify(updated));
            this.populateForm(updated);
            this.revertLivePreview();
            this.clearDirty();
            // The student reset every setting Save covers, the assistant's
            // ones included: their bubbles go (#1117 decision 3).
            if (typeof AssistantMark !== 'undefined' && this._prefMarks) {
                Object.keys(this._prefMarks).forEach(field => this._preferenceEdited(field));
            }
            // Reset writes mcp_server_enabled: false like any other default, so
            // it has to stop the server the way Save would (#707). Before this
            // the box read unchecked while the server kept listening until the
            // next launch.
            await this._reconcileMcpServer(storedBefore, updated);
            this.showToast('Everything Save covers is back to its default', 'success');
        } catch (e) {
            console.error('Failed to reset settings:', e);
            this.showToast('Failed to reset settings', 'error');
        }
    }

    // =========================================================================
    // Per-Exam Analytics
    // =========================================================================

    async initExamAnalytics() {
        const selector = document.getElementById('analytics_exam_selector');
        if (!selector) return;

        // Populate exam dropdown
        try {
            const exams = await api.getAllExamContexts(true);
            exams.forEach(exam => {
                const option = document.createElement('option');
                option.value = exam.id;
                option.textContent = exam.exam_name;
                selector.appendChild(option);
            });
        } catch (e) {
            console.error('Failed to load exams for analytics config:', e);
        }

        // On exam change, load its analytics config
        selector.addEventListener('change', async () => {
            const examId = selector.value ? parseInt(selector.value) : null;
            this._selectedExamId = examId;

            const configDiv = document.getElementById('examAnalyticsConfig');
            if (!examId) {
                configDiv.style.display = 'none';
                this.startTour();
                return;
            }

            await this.loadExamAnalyticsConfig(examId);
            configDiv.style.display = 'block';
            this.startTour();
        });

        // Save button
        const saveBtn = document.getElementById('saveExamAnalyticsBtn');
        if (saveBtn) {
            saveBtn.addEventListener('click', () => this.saveExamAnalyticsConfig());
        }
    }

    async loadExamAnalyticsConfig(examId) {
        try {
            // Load config
            const config = await api.getExamAnalyticsConfig(examId);
            this._examAnalyticsConfig = config;

            // Check if exam uses dimensions
            let hasDimensions = false;
            try {
                const dimResult = await api.examUsesDimensions(examId);
                hasDimensions = dimResult && dimResult.uses_dimensions;
            } catch (e) {
                hasDimensions = false;
            }
            this._examHasDimensions = hasDimensions;

            // Show/hide dimension selector
            const dimGroup = document.getElementById('defaultDimensionGroup');
            if (hasDimensions) {
                dimGroup.style.display = 'block';
                await this.populateDimensionSelector(examId, config.default_dimension_id);
            } else {
                dimGroup.style.display = 'none';
            }

            // The weight card's minimum (#828); every exam has one.
            const minInput = document.getElementById('min_mistakes_to_flag');
            if (minInput) minInput.value = String(config.min_mistakes_to_flag ?? 3);

            // Render chart toggles
            this.renderChartToggles(config.chart_visibility, hasDimensions);

        } catch (e) {
            console.error('Failed to load exam analytics config:', e);
            this.showToast('Failed to load exam analytics config', 'error');
        }
    }

    async populateDimensionSelector(examId, currentDimensionId) {
        const select = document.getElementById('default_dimension_id');
        if (!select) return;

        // Clear existing options except first
        select.innerHTML = '<option value="">All Dimensions</option>';

        try {
            const dimensions = await api.getDimensions(examId);
            dimensions.forEach(dim => {
                const option = document.createElement('option');
                option.value = dim.id;
                option.textContent = dim.name;
                select.appendChild(option);
            });

            if (currentDimensionId) {
                select.value = String(currentDimensionId);
            }
        } catch (e) {
            console.error('Failed to load dimensions:', e);
        }
    }

    renderChartToggles(chartVisibility, hasDimensions) {
        const container = document.getElementById('chartToggleList');
        if (!container) return;
        container.innerHTML = '';

        this.CHART_DEFINITIONS.forEach(def => {
            // Hide dimension-only charts if exam has no dimensions
            if (def.dimensionOnly && !hasDimensions) return;

            const isVisible = chartVisibility[def.key] !== false;

            const item = document.createElement('div');
            item.className = 'chart-toggle-item';
            item.innerHTML = `
                <label>
                    <input type="checkbox" data-chart-key="${def.key}" data-testid="settings-analytics-chart-${def.key}" ${isVisible ? 'checked' : ''}>
                    <span>${def.label}</span>
                </label>
            `;
            container.appendChild(item);
        });
    }

    async saveExamAnalyticsConfig() {
        if (!this._selectedExamId) return;

        // Collect dimension filter
        const dimSelect = document.getElementById('default_dimension_id');
        const defaultDimensionId = dimSelect && dimSelect.value ? parseInt(dimSelect.value) : null;

        // Collect chart visibility
        const chartVisibility = {};
        document.querySelectorAll('#chartToggleList input[data-chart-key]').forEach(cb => {
            chartVisibility[cb.dataset.chartKey] = cb.checked;
        });

        // A whole number from 1 to 50 (#828). Refused with a sentence rather
        // than clamped, so what is saved is what the student typed.
        const minInput = document.getElementById('min_mistakes_to_flag');
        const minMistakes = minInput ? Number(minInput.value) : undefined;
        if (minInput && !(Number.isInteger(minMistakes) && minMistakes >= 1 && minMistakes <= 50)) {
            this.showToast('The minimum number of mistakes must be a whole number from 1 to 50.', 'error');
            minInput.focus();
            return;
        }

        try {
            await api.updateExamAnalyticsConfig({
                examContextId: this._selectedExamId,
                defaultDimensionId: defaultDimensionId,
                chartVisibility: chartVisibility,
                minMistakesToFlag: minMistakes
            });
            this.showToast('Exam analytics config saved', 'success');
        } catch (e) {
            console.error('Failed to save exam analytics config:', e);
            this.showToast('Failed to save exam analytics config', 'error');
        }
    }

    handleHashNavigation() {
        const hash = window.location.hash.replace('#', '');
        if (!hash) return;

        const navItem = document.querySelector(`.settings-nav-item[data-panel="${hash}"]`);
        if (navItem) {
            navItem.click();
        }
    }

    // =========================================================================
    // Hotkey Capture
    // =========================================================================

    /**
     * Reserved key combos that should not be assignable as timer hotkeys.
     */
    static RESERVED_COMBOS = new Set([
        'Ctrl+S', 'Ctrl+C', 'Ctrl+V', 'Ctrl+Z', 'Ctrl+X', 'Ctrl+A', 'Ctrl+P', 'Ctrl+F',
        'Meta+S', 'Meta+C', 'Meta+V', 'Meta+Z', 'Meta+X', 'Meta+A', 'Meta+P', 'Meta+F',
        'Tab', 'Escape', 'F5', 'F12',
        // #1030: the entry form moves between entries on these. A binding
        // saved before they were reserved keeps working: the entry form
        // yields its chord to a timer hotkey on the same keys.
        'Alt+PageUp', 'Alt+PageDown'
    ]);

    /**
     * All hotkey field IDs for cross-field duplicate detection.
     */
    static HOTKEY_FIELDS = [
        'hotkey_timer_pause_resume',
        'hotkey_timer_new_round',
        'hotkey_timer_end_round'
    ];

    setupHotkeyCapture() {
        const inputs = document.querySelectorAll('.hotkey-capture');
        inputs.forEach(input => {
            const field = input.getAttribute('data-field');

            input.addEventListener('focus', () => {
                input.classList.add('recording');
                input.dataset.originalValue = input.value;
                input.value = 'Press a key combo...';
            });

            input.addEventListener('blur', () => {
                input.classList.remove('recording');
                // If still showing placeholder, restore original value
                if (input.value === 'Press a key combo...') {
                    input.value = input.dataset.originalValue || '';
                }
                this._hideConflictWarning();
            });

            input.addEventListener('keydown', (e) => {
                e.preventDefault();
                e.stopPropagation();

                // Escape clears the binding
                if (e.key === 'Escape') {
                    input.value = '';
                    input.classList.remove('recording');
                    input.blur();
                    this._onFieldChange(field, '');
                    this._hideConflictWarning();
                    return;
                }

                // Ignore bare modifier keys
                if (['Control', 'Shift', 'Alt', 'Meta'].includes(e.key)) {
                    return;
                }

                const combo = this._buildComboString(e);

                // Check reserved
                if (SettingsPage.RESERVED_COMBOS.has(combo)) {
                    this._showConflictWarning(combo.startsWith('Alt+Page')
                        ? `"${combo}" moves between entries on the entry form.`
                        : `"${combo}" is reserved by the application.`);
                    return;
                }

                // Check duplicates among the 3 hotkey fields
                const duplicate = SettingsPage.HOTKEY_FIELDS.find(f => {
                    if (f === field) return false;
                    const otherInput = document.getElementById(f);
                    return otherInput && otherInput.value === combo;
                });
                if (duplicate) {
                    const label = duplicate.replace('hotkey_timer_', '').replace(/_/g, ' ');
                    this._showConflictWarning(`"${combo}" is already assigned to ${label}.`);
                    return;
                }

                // Accept the combo
                input.value = combo;
                input.classList.remove('recording');
                input.blur();
                this._onFieldChange(field, combo);
                this._hideConflictWarning();
            });
        });

        // Clear buttons
        document.querySelectorAll('.hotkey-clear-btn').forEach(btn => {
            btn.addEventListener('click', () => {
                const field = btn.getAttribute('data-hotkey-field');
                const input = document.getElementById(field);
                if (input) {
                    input.value = '';
                    this._onFieldChange(field, '');
                }
                this._hideConflictWarning();
            });
        });
    }

    /**
     * Build a normalized combo string from a KeyboardEvent.
     * e.g. "Ctrl+Shift+K", "Alt+P", "F5"
     */
    _buildComboString(e) {
        const parts = [];
        if (e.ctrlKey) parts.push('Ctrl');
        if (e.altKey) parts.push('Alt');
        if (e.shiftKey) parts.push('Shift');
        if (e.metaKey) parts.push('Meta');

        let key = e.key;
        // Normalize key name
        if (key === ' ') key = 'Space';
        else if (key.length === 1) key = key.toUpperCase();

        parts.push(key);
        return parts.join('+');
    }

    _showConflictWarning(message) {
        const el = document.getElementById('hotkeyConflictWarning');
        if (el) {
            el.textContent = message;
            el.style.display = 'block';
        }
    }

    _hideConflictWarning() {
        const el = document.getElementById('hotkeyConflictWarning');
        if (el) {
            el.style.display = 'none';
        }
    }

    // =========================================================================
    // Profile (export / import — same flows as the profile picker)
    // =========================================================================

    /**
     * True when the profile transfer API (Task-4 bridge surface) is
     * available. Mirrors the feature detection in profile_select.js.
     */
    _profileTransferApiAvailable() {
        return typeof api.openProfileExportDialog === 'function' &&
               typeof api.exportProfile === 'function' &&
               typeof api.openProfileImportDialog === 'function' &&
               typeof api.readProfileArchive === 'function';
    }

    /** Normalize a file-dialog response ({file_path} | string | null). */
    _profileDialogPath(result) {
        if (!result) return null;
        if (typeof result === 'string') return result;
        return result.file_path || result.dest_path || result.path || null;
    }

    /** Two-letter initials from a display name (fallback: username). */
    _profileInitials(displayName, username) {
        const source = (displayName || username || '?').trim();
        const words = source.split(/\s+/).filter(Boolean);
        if (words.length >= 2) {
            return (words[0][0] + words[1][0]).toUpperCase();
        }
        return source.slice(0, 2).toUpperCase();
    }

    async initProfileSection() {
        const navItem = document.getElementById('profileNavItem');
        const panel = document.getElementById('profilePanel');
        if (!navItem || !panel) return;

        // Feature-detect the profile API — hide the whole section when the
        // bridge surface is absent so this page keeps working standalone.
        if (typeof api.getCurrentProfile !== 'function') {
            navItem.style.display = 'none';
            return;
        }

        this._currentProfile = null;
        try {
            const data = await api.getCurrentProfile();
            this._currentProfile = (data && data.profile) || null;
        } catch (e) {
            console.warn('Failed to load current profile:', e);
        }

        // Render the current-profile card.
        const avatarEl = document.getElementById('profileSettingsAvatar');
        const nameEl = document.getElementById('profileSettingsName');
        const usernameEl = document.getElementById('profileSettingsUsername');
        if (this._currentProfile) {
            const p = this._currentProfile;
            if (avatarEl) avatarEl.textContent = this._profileInitials(p.display_name, p.username);
            if (nameEl) nameEl.textContent = p.display_name || p.username;
            if (usernameEl) usernameEl.textContent = '@' + p.username;
        } else {
            if (avatarEl) avatarEl.textContent = '?';
            if (nameEl) nameEl.textContent = 'No profile open';
            if (usernameEl) usernameEl.textContent = '';
        }

        // Transfer controls (export/import) need the Task-4 bridge surface.
        const transferSection = document.getElementById('profileTransferSection');
        if (!this._profileTransferApiAvailable()) {
            if (transferSection) transferSection.style.display = 'none';
            return;
        }

        const exportBtn = document.getElementById('profileExportBtn');
        const importBtn = document.getElementById('profileImportBtn');
        if (exportBtn) {
            exportBtn.disabled = !this._currentProfile;
            exportBtn.addEventListener('click', () => this.handleProfileExport());
        }
        if (importBtn) {
            importBtn.addEventListener('click', () => this.handleProfileImport());
        }
    }

    async handleProfileExport() {
        const profile = this._currentProfile;
        if (!profile || !this._profileTransferApiAvailable()) return;

        const includeMedia = !!document.getElementById('profileExportIncludeMedia')?.checked;
        const exportBtn = document.getElementById('profileExportBtn');
        const originalText = exportBtn ? exportBtn.textContent : '';

        try {
            const dialogResult = await api.openProfileExportDialog({
                default_filename: profile.username + '.wimi'
            });
            const destPath = this._profileDialogPath(dialogResult);
            if (!destPath) return; // user cancelled the save dialog

            if (exportBtn) {
                exportBtn.disabled = true;
                exportBtn.textContent = 'Exporting…';
            }

            await api.exportProfile({
                user_id: profile.id,
                include_media: includeMedia,
                dest_path: destPath
            });
            this.showToast('Profile exported to ' + destPath, 'success');
        } catch (e) {
            console.error('Failed to export profile:', e);
            this.showToast(e.message || 'Failed to export profile', 'error');
        } finally {
            if (exportBtn) {
                exportBtn.disabled = false;
                exportBtn.textContent = originalText;
            }
        }
    }

    async handleProfileImport() {
        if (!this._profileTransferApiAvailable()) return;

        try {
            const dialogResult = await api.openProfileImportDialog();
            const archivePath = this._profileDialogPath(dialogResult);
            if (!archivePath) return; // user cancelled

            // Hand off to the profile picker page, which owns the single
            // import-preview implementation (profile_select.js checks this
            // sessionStorage key on load and auto-opens the preview modal).
            try {
                sessionStorage.setItem('wimi.pendingProfileImport', archivePath);
            } catch (storageError) {
                console.error('Failed to stage import path:', storageError);
                this.showToast('Could not start the import', 'error');
                return;
            }
            window.location.href = 'profile_select.html';
        } catch (e) {
            console.error('Failed to open import dialog:', e);
            this.showToast(e.message || 'Failed to open the file dialog', 'error');
        }
    }

    // =========================================================================
    // Question Banks
    // =========================================================================

    /**
     * Load the question-bank rows for the browser pane.
     *
     * Two reads, because they answer different questions: getPaneSources()
     * returns only sources that already have a web address, in the order the
     * pane shows them (most recently opened first), while getQuestionSources()
     * returns everything — the difference is exactly the set of rows that need
     * an invitation to add an address.
     */
    async initQuestionBanks() {
        const container = document.getElementById('questionBankList');
        if (!container) return;

        // Feature-detect the pane API so this page keeps working standalone.
        if (typeof api.getPaneSources !== 'function') {
            const navItem = document.querySelector('.settings-nav-item[data-panel="question_banks"]');
            if (navItem) navItem.style.display = 'none';
            return;
        }

        try {
            // The exams too (#989): each bank lists the exams it is on, as
            // checkboxes. Suspended exams are included, since a bank can be
            // listed on one, and are labelled so.
            const [paneSources, allSources, exams] = await Promise.all([
                api.getPaneSources(),
                api.getQuestionSources(),
                api.getAllExamContexts(false)
            ]);
            this._questionBanks = this._mergeQuestionBanks(paneSources, allSources);
            this._qbankExams = (exams || []).map(ex => ({
                id: ex.id,
                name: ex.exam_name || '',
                suspended: ex.is_active === false || ex.is_active === 0
            }));
        } catch (e) {
            console.error('Failed to load question banks:', e);
            this._questionBanks = null;
            container.innerHTML =
                '<div class="qbank-empty">Could not load your question banks. Reopen settings to try again.</div>';
            return;
        }

        this.renderQuestionBanks();
    }

    /**
     * Sources with an address in pane order, then the rest by name.
     *
     * @param {Array<object>} paneSources - From getPaneSources().
     * @param {Array<object>} allSources - From getQuestionSources().
     * @returns {Array<object>} Rows of {id, name, url, desktopSite, examIds}.
     */
    _mergeQuestionBanks(paneSources, allSources) {
        const examsOf = new Map((allSources || []).map(s => [s.id, (s.exam_ids || []).slice()]));
        const withUrl = (paneSources || []).map(s => ({
            id: s.id,
            name: s.source_name || '',
            url: s.url || '',
            desktopSite: !!s.desktop_site,
            examIds: examsOf.get(s.id) || []
        }));

        const seen = new Set(withUrl.map(s => s.id));
        const withoutUrl = (allSources || [])
            .filter(s => !seen.has(s.id))
            .map(s => ({
                id: s.id,
                name: s.source_name || '',
                url: '',
                desktopSite: false,
                examIds: (s.exam_ids || []).slice()
            }))
            .sort((a, b) => a.name.localeCompare(b.name));

        return withUrl.concat(withoutUrl);
    }

    /**
     * Fill the "which bank" picker.
     *
     * Options come from the same list the shortcut rows render, so a
     * bank can only be nominated once it has an address — nominating one
     * the pane cannot open would be a setting that silently does
     * nothing.
     *
     * The picker used to be hidden unless the open mode was 'source'.
     * It is always visible now: the same choice also decides which bank
     * a new tab lands on, so it applies whatever the open mode is.
     *
     * The select carries data-field, so the existing save machinery
     * persists it; this only supplies the options.
     *
     * populateForm runs before this select has any options, so on the
     * first render its value is empty even when a bank is saved. Fall
     * back to the saved preference then; a later re-render (a row gained
     * or lost an address) keeps whatever the select currently shows.
     */
    renderPaneOpenMode() {
        const pick = document.getElementById('pane_default_source_id');
        if (!pick) return;

        const withUrl = (this._questionBanks || []).filter(b => b.url);
        const saved = this.currentPreferences
            ? this.currentPreferences.pane_default_source_id
            : null;
        const chosen = pick.value || (saved != null ? String(saved) : '');
        pick.innerHTML = withUrl.length
            ? withUrl.map(b =>
                '<option value="' + b.id + '">' + WimiEscape.html(b.name) + '</option>'
              ).join('')
            : '<option value="">Add a web address to a question bank first</option>';
        if (chosen && withUrl.some(b => String(b.id) === String(chosen))) {
            pick.value = chosen;
        }
    }

    renderQuestionBanks() {
        this.renderPaneOpenMode();
        const container = document.getElementById('questionBankList');
        if (!container) return;
        container.innerHTML = '';

        const banks = this._questionBanks || [];
        if (banks.length === 0) {
            container.innerHTML =
                '<div class="qbank-empty">No question banks yet. Add one when you start a study session.</div>';
            return;
        }

        // Banks that share a name but were not merged by m040, because their
        // addresses or types differ (#989 decision 2). Said on each of them.
        const nameKey = b => String(b.name || '').trim().toLowerCase();
        const sharing = new Map();
        banks.forEach(b => sharing.set(nameKey(b), (sharing.get(nameKey(b)) || 0) + 1));

        banks.forEach(bank => {
            const hasUrl = !!bank.url;
            const item = document.createElement('div');
            item.className = 'qbank-item';
            item.setAttribute('data-testid', 'settings-qbank-item-' + bank.id);
            const row = document.createElement('div');
            row.className = 'qbank-row';
            row.dataset.sourceId = String(bank.id);
            row.setAttribute('data-testid', 'settings-qbank-row-' + bank.id);

            const urlId = 'qbank-url-' + bank.id;
            const toggleId = 'qbank-desktop-' + bank.id;

            row.innerHTML =
                '<label class="qbank-row-name" for="' + urlId + '">' + WimiEscape.html(bank.name) + '</label>' +
                '<input type="url" class="qbank-row-url" id="' + urlId + '"' +
                    ' data-testid="settings-qbank-url-' + bank.id + '"' +
                    ' value="' + WimiEscape.html(bank.url) + '"' +
                    ' placeholder="Add a web address"' +
                    ' spellcheck="false" autocomplete="off">' +
                (hasUrl
                    ? '<label class="qbank-row-desktop" for="' + toggleId + '">' +
                          '<input type="checkbox" id="' + toggleId + '"' +
                              ' data-testid="settings-qbank-desktop-' + bank.id + '"' +
                              // The tour's Desktop site step (#682); every
                              // row carries it and the first one is used.
                              ' data-tour-anchor="settings-qbank-desktop"' +
                              (bank.desktopSite ? ' checked' : '') + '>' +
                          '<span>Desktop site</span>' +
                      '</label>'
                    : '<span class="qbank-row-nodesktop" aria-hidden="true">&mdash;</span>');

            item.appendChild(row);
            const footer = document.createElement('div');
            footer.className = 'qbank-item-footer';
            footer.appendChild(this._renderQuestionBankExams(bank));
            // #989 (owner 2026-11-12): a bank is deleted everywhere here, and
            // only here; session setup only takes it off one exam. Not a
            // data-field: it acts at once, behind its own confirmation.
            const del = document.createElement('button');
            del.type = 'button';
            del.className = 'btn btn-danger btn-sm qbank-row-delete';
            del.setAttribute('data-testid', 'settings-qbank-delete-' + bank.id);
            del.textContent = 'Delete';
            del.setAttribute('aria-label', 'Delete ' + bank.name);
            del.addEventListener('click', () => this.handleQuestionBankDelete(bank));
            footer.appendChild(del);
            item.appendChild(footer);
            if (sharing.get(nameKey(bank)) > 1) {
                const note = document.createElement('p');
                note.className = 'qbank-note';
                note.setAttribute('data-testid', 'settings-qbank-shared-name-' + bank.id);
                note.textContent = 'Another bank has this name. They were kept '
                    + 'separate because their web addresses or types differ.';
                item.appendChild(note);
            }
            // #831 Wave 4: what WIMI remembers about this bank for block
            // results (settings_bank_memory.js). Behind a typeof check, so a
            // missing script leaves the rest of the panel working.
            if (typeof SettingsBankMemory !== 'undefined') {
                try {
                    SettingsBankMemory.mount(item, bank);
                } catch (e) {
                    console.error('Bank memory failed to draw:', e);
                }
            }
            container.appendChild(item);

            const urlInput = row.querySelector('.qbank-row-url');
            if (urlInput) {
                urlInput.addEventListener('change', () => this.handleQuestionBankUrl(bank, urlInput));
            }

            const toggle = row.querySelector('.qbank-row-desktop input[type="checkbox"]');
            if (toggle) {
                toggle.addEventListener('change', () => this.handleQuestionBankDesktopSite(bank, toggle));
            }
        });
        this.drawQuestionBankMarks();
    }

    /**
     * The exams a bank is listed on, as checkboxes (#989). They save
     * themselves through setQuestionSourceExams the moment one changes, so
     * none carries data-field: the list lives in question_source_exams, not
     * in user_preferences, and the page's flat save would post an unknown key.
     * Built from nodes, so an exam's name is never markup.
     */
    _renderQuestionBankExams(bank) {
        const box = document.createElement('fieldset');
        box.className = 'qbank-exams';
        box.setAttribute('data-testid', 'settings-qbank-exams-' + bank.id);
        const legend = document.createElement('legend');
        legend.className = 'qbank-exams-legend';
        legend.textContent = 'Listed on';
        box.appendChild(legend);

        const none = document.createElement('span');
        none.className = 'qbank-exams-none';
        none.setAttribute('data-testid', 'settings-qbank-none-' + bank.id);
        none.textContent = 'On no exam';

        const exams = this._qbankExams || [];
        const boxes = [];
        exams.forEach(exam => {
            const label = document.createElement('label');
            label.className = 'qbank-exam';
            const input = document.createElement('input');
            input.type = 'checkbox';
            input.value = String(exam.id);
            input.setAttribute('data-testid', 'settings-qbank-exam-' + bank.id + '-' + exam.id);
            input.checked = (bank.examIds || []).includes(exam.id);
            const text = document.createElement('span');
            text.textContent = exam.suspended ? exam.name + ' (suspended)' : exam.name;
            label.appendChild(input);
            label.appendChild(text);
            box.appendChild(label);
            boxes.push(input);
        });
        box.appendChild(none);

        const showNone = () => { none.hidden = boxes.some(b => b.checked); };
        showNone();
        boxes.forEach(input => {
            input.addEventListener('change', () => this.handleQuestionBankExams(bank, boxes, input, showNone));
        });
        return box;
    }

    /**
     * Delete a bank everywhere, after a dialog naming every exam it is on
     * (#989, owner 2026-11-12). The delete is the existing soft delete
     * (is_active = 0), so sessions that used the bank keep their record.
     */
    async handleQuestionBankDelete(bank) {
        const nameOf = new Map((this._qbankExams || []).map(e => [e.id, e.name]));
        const exams = (bank.examIds || []).map(id => nameOf.get(id)).filter(Boolean);
        const ok = await this.confirmQuestionBankDelete(bank.name, exams);
        if (!ok) return;
        try {
            await api.deleteQuestionSource(bank.id);
        } catch (e) {
            console.error('Failed to delete a question bank:', e);
            this.showToast('Could not delete ' + bank.name + '. Try again.', 'error');
            return;
        }
        this._questionBanks = (this._questionBanks || []).filter(b => b.id !== bank.id);
        this.renderQuestionBanks();
        this._announceQuestionBanksChanged();
        this.showToast(bank.name + ' deleted', 'success');
    }

    /**
     * The delete dialog. Resolves true for Delete. The shared modal pattern
     * (#318/#319), as confirmFolderSyncWarnings: role, aria-modal and the
     * name in the markup, modal_dialog.js moves focus in and back. Built from
     * nodes, so a bank's or an exam's name is never markup. Escape is stopped
     * here because the page's own Escape discards unsaved settings.
     */
    confirmQuestionBankDelete(bankName, examNames) {
        return new Promise(resolve => {
            const make = (tag, cls, text) => {
                const n = document.createElement(tag);
                if (cls) n.className = cls;
                if (text !== undefined) n.textContent = text;
                return n;
            };
            const host = make('div', 'qbank-delete-modal');
            host.setAttribute('data-testid', 'settings-qbank-delete-modal');
            const backdrop = make('div', 'modal-backdrop');
            const surface = make('div', 'modal-content');
            surface.setAttribute('data-modal-surface', '');
            surface.setAttribute('role', 'dialog');
            surface.setAttribute('aria-modal', 'true');
            surface.setAttribute('aria-labelledby', 'qbank-delete-title');
            surface.setAttribute('aria-describedby', 'qbank-delete-lede');

            const header = make('div', 'modal-header');
            const title = make('h2', null, 'Delete ' + bankName + '?');
            title.id = 'qbank-delete-title';
            header.appendChild(title);

            const body = make('div', 'modal-body');
            const lede = make('p', null, examNames.length
                ? 'This deletes the bank from every exam it is listed on:'
                : 'This bank is on no exam. Deleting it removes it from this list.');
            lede.id = 'qbank-delete-lede';
            body.appendChild(lede);
            if (examNames.length) {
                const list = make('ul', 'qbank-delete-exams');
                list.setAttribute('data-testid', 'settings-qbank-delete-exams');
                examNames.forEach(name => list.appendChild(make('li', null, name)));
                body.appendChild(list);
            }
            body.appendChild(make('p', null,
                'Sessions you logged with it keep their record of which bank they used.'));

            const footer = make('div', 'modal-footer');
            const cancel = make('button', 'btn-secondary', 'Cancel');
            cancel.type = 'button';
            cancel.setAttribute('data-testid', 'settings-qbank-delete-cancel');
            const confirm = make('button', 'btn-danger', 'Delete');
            confirm.type = 'button';
            confirm.setAttribute('data-testid', 'settings-qbank-delete-confirm');
            footer.appendChild(cancel);
            footer.appendChild(confirm);

            surface.appendChild(header);
            surface.appendChild(body);
            surface.appendChild(footer);
            host.appendChild(backdrop);
            host.appendChild(surface);

            const finish = (answer) => {
                host.removeEventListener('keydown', onKey);
                if (host.parentNode) host.parentNode.removeChild(host);
                resolve(answer);
            };
            const onKey = (e) => {
                if (e.key === 'Escape') {
                    e.stopPropagation();
                    e.preventDefault();
                    finish(false);
                }
            };
            host.addEventListener('keydown', onKey);
            backdrop.addEventListener('click', () => finish(false));
            cancel.addEventListener('click', () => finish(false));
            confirm.addEventListener('click', () => finish(true));
            document.body.appendChild(host);
        });
    }

    /**
     * Tell the Anki panel on this page that a bank's exams changed, so its
     * per-exam bank list is read again (settings_anki.js listens).
     */
    _announceQuestionBanksChanged() {
        try {
            window.dispatchEvent(new CustomEvent('wimi:question-banks-changed'));
        } catch (e) {
            console.warn('Could not announce the question bank change:', e);
        }
    }

    async handleQuestionBankExams(bank, boxes, changed, showNone) {
        const wanted = boxes.filter(b => b.checked).map(b => Number(b.value));
        showNone();
        try {
            const saved = await api.setQuestionSourceExams(bank.id, wanted);
            bank.examIds = (saved && saved.exam_ids) || wanted;
            this._questionBankEdited(bank.id, 'exam_ids');
            this._announceQuestionBanksChanged();
        } catch (e) {
            console.error('Failed to save the exams for a question bank:', e);
            changed.checked = !changed.checked;
            showNone();
            this.showToast('Could not save the exams for ' + bank.name + '. Try again.', 'error');
            return;
        }
        this.showToast(bank.name + ' saved', 'success');
        // #831 Wave 4 (owner, comment 14474): a bank just listed on an exam
        // may copy a results format it already has on another exam.
        if (changed.checked && typeof BankFormatOffer !== 'undefined') {
            const exam = (this._qbankExams || []).find(e => e.id === Number(changed.value));
            const copied = await BankFormatOffer.afterLink(bank.id, Number(changed.value),
                bank.name, exam ? exam.name : '');
            if (copied) {
                this.showToast(copied.copied
                    ? 'Copied the results format to ' + (exam ? exam.name : 'that exam')
                    : 'The format was not copied: ' + copied.error,
                copied.copied ? 'success' : 'error');
            }
        }
    }

    /**
     * Save an address the student typed, and re-render when the row changes
     * state — gaining an address is what earns the Desktop site checkbox.
     */
    async handleQuestionBankUrl(bank, input) {
        const url = this._normalizeUrl(input.value);
        if (url === bank.url) {
            input.value = url;
            return;
        }

        try {
            await api.updateQuestionSource(bank.id, { url: url });
        } catch (e) {
            console.error('Failed to save question bank address:', e);
            input.value = bank.url;
            this.showToast('Could not save the address. Try again.', 'error');
            return;
        }

        const hadUrl = !!bank.url;
        bank.url = url;
        if (!url) bank.desktopSite = false;
        await this._questionBankEdited(bank.id, 'url');

        this.showToast(url ? 'Address saved' : 'Address removed', 'success');

        if (hadUrl !== !!url) {
            this.renderQuestionBanks();
        } else {
            input.value = url;
        }
    }

    async handleQuestionBankDesktopSite(bank, toggle) {
        const enabled = toggle.checked;
        try {
            await api.setPaneDesktopSite(bank.id, enabled);
            bank.desktopSite = enabled;
            this.showToast(
                'Desktop site ' + (enabled ? 'on' : 'off') + ' for ' + bank.name,
                'success'
            );
        } catch (e) {
            console.error('Failed to save desktop site setting:', e);
            toggle.checked = !enabled;
            this.showToast('Could not change the desktop site setting. Try again.', 'error');
        }
    }

    /**
     * Trim an address and give it a scheme, so a bare "uworld.com" still
     * opens. The normalized value is written back into the field rather
     * than saved invisibly.
     */
    _normalizeUrl(value) {
        const trimmed = String(value || '').trim();
        if (!trimmed) return '';
        if (/^[a-z][a-z0-9+.-]*:\/\//i.test(trimmed)) return trimmed;
        return 'https://' + trimmed;
    }

    // =========================================================================
    // Addons
    // =========================================================================

    async initAddons() {
        try {
            this._installedPlugins = await api.getInstalledPlugins();
        } catch (e) {
            console.error('Failed to load installed plugins:', e);
            this._installedPlugins = [];
        }
        this.renderAddonList();
        this.renderPluginSubNav();
        await this.renderPluginSettingsPanels();

        // Install button
        const installBtn = document.getElementById('installPluginBtn');
        if (installBtn) {
            installBtn.addEventListener('click', () => this.handleInstallPlugin());
        }

        // Signal that plugin settings panels (and their slots) are now in the DOM.
        // Plugin frontend.js that builds custom settings UI should listen for this
        // event, since the slot elements don't exist until initAddons() completes.
        window.dispatchEvent(new CustomEvent('wimi:plugin-settings-ready'));
    }

    async handleInstallPlugin() {
        try {
            const result = await api.installPlugin();
            if (result == null) return; // user cancelled (data omitted → undefined)
            const msg = result.replaced
                ? result.name + ' v' + result.version + ' replaced successfully'
                : result.name + ' v' + result.version + ' installed successfully';
            this.showToast(msg, 'success');
            await this.initAddons();
        } catch (e) {
            console.error('Failed to install plugin:', e);
            this.showToast(e.message || 'Failed to install plugin', 'error');
        }
    }

    async handleUninstallPlugin(pluginId, pluginName) {
        if (!confirm('Uninstall "' + pluginName + '"? This will remove the plugin and all its data.')) {
            return;
        }
        try {
            await api.uninstallPlugin(pluginId);
            this.showToast(pluginName + ' uninstalled', 'success');
            await this.initAddons();
        } catch (e) {
            console.error('Failed to uninstall plugin:', e);
            this.showToast(e.message || 'Failed to uninstall plugin', 'error');
        }
    }

    renderAddonList() {
        const container = document.getElementById('addonList');
        if (!container) return;
        container.innerHTML = '';

        if (!this._installedPlugins || this._installedPlugins.length === 0) {
            container.innerHTML = '<div class="addon-empty">No addons installed. Use "Install from .zip" above or place plugin folders in <code>app_data/plugins/</code> and restart WIMI.</div>';
            return;
        }

        this._installedPlugins.forEach(plugin => {
            const card = document.createElement('div');
            card.className = 'addon-card';
            card.dataset.pluginId = plugin.id;
            card.setAttribute('data-testid', 'settings-addon-card-' + plugin.id);

            const toggleId = 'addon-toggle-' + plugin.id;
            const safePluginId = WimiEscape.html(plugin.id);

            card.innerHTML =
                '<div class="addon-card-header">' +
                    '<div class="addon-card-info">' +
                        '<span class="addon-card-name">' + WimiEscape.html(plugin.name) + '</span>' +
                        '<span class="addon-card-version">v' + WimiEscape.html(plugin.version) + '</span>' +
                        (plugin.author ? '<span class="addon-card-author">by ' + WimiEscape.html(plugin.author) + '</span>' : '') +
                    '</div>' +
                    '<label class="addon-toggle-label" for="' + toggleId + '">' +
                        '<input type="checkbox" id="' + toggleId + '" data-testid="settings-addon-toggle-' + safePluginId + '" ' + (plugin.enabled ? 'checked' : '') + '>' +
                        '<span>Enabled</span>' +
                    '</label>' +
                '</div>' +
                (plugin.description ? '<p class="addon-card-description">' + WimiEscape.html(plugin.description) + '</p>' : '') +
                (plugin.permissions && plugin.permissions.length > 0 ?
                    '<div class="addon-permissions">' +
                        plugin.permissions.map(function(p) {
                            return '<span class="addon-permission-badge">' + p + '</span>';
                        }).join('') +
                    '</div>' : '') +
                '<div class="addon-card-actions">' +
                    '<button class="btn-addon-uninstall" data-testid="settings-addon-uninstall-' + safePluginId + '" data-plugin-id="' + plugin.id + '">Uninstall</button>' +
                '</div>';

            container.appendChild(card);

            // Toggle handler
            const toggle = card.querySelector('#' + toggleId);
            if (toggle) {
                toggle.addEventListener('change', async () => {
                    try {
                        await api.setPluginEnabled(plugin.id, toggle.checked);
                        plugin.enabled = toggle.checked;
                        this.showToast(
                            plugin.name + ' ' + (toggle.checked ? 'enabled' : 'disabled'),
                            'success'
                        );
                    } catch (e) {
                        console.error('Failed to toggle plugin:', e);
                        toggle.checked = !toggle.checked;
                        this.showToast('Failed to update plugin state', 'error');
                    }
                });
            }

            // Uninstall handler
            const uninstallBtn = card.querySelector('.btn-addon-uninstall');
            if (uninstallBtn) {
                uninstallBtn.addEventListener('click', () => {
                    this.handleUninstallPlugin(plugin.id, plugin.name);
                });
            }
        });
    }

    renderPluginSubNav() {
        const container = document.getElementById('pluginSubNav');
        if (!container) return;
        container.innerHTML = '';

        if (!this._installedPlugins) return;

        this._installedPlugins.forEach(plugin => {
            var hasManifestSettings = plugin.settings && plugin.settings.length > 0;
            var hasCustomSlot = plugin.slots && plugin.slots['plugin-settings-' + plugin.id];
            if (!hasManifestSettings && !hasCustomSlot) return;

            const btn = document.createElement('button');
            btn.className = 'settings-nav-item plugin-sub-nav';
            btn.setAttribute('data-panel', 'plugin-settings-' + plugin.id);
            btn.setAttribute('data-testid', 'settings-plugin-nav-' + plugin.id);
            btn.innerHTML =
                '<span class="nav-icon">&#128268;</span>' +
                '<span class="nav-label">' + WimiEscape.html(plugin.name) + '</span>';
            container.appendChild(btn);
        });
    }

    async renderPluginSettingsPanels() {
        const container = document.getElementById('pluginSettingsPanels');
        if (!container) return;
        container.innerHTML = '';

        if (!this._installedPlugins) return;

        for (var i = 0; i < this._installedPlugins.length; i++) {
            var plugin = this._installedPlugins[i];
            var hasManifestSettings = plugin.settings && plugin.settings.length > 0;
            var hasCustomSlot = plugin.slots && plugin.slots['plugin-settings-' + plugin.id];
            if (!hasManifestSettings && !hasCustomSlot) continue;

            const panel = document.createElement('div');
            panel.className = 'settings-panel';
            panel.setAttribute('data-panel', 'plugin-settings-' + plugin.id);
            panel.setAttribute('data-testid', 'settings-plugin-panel-' + plugin.id);

            let html = '<h2 class="panel-title">' + WimiEscape.html(plugin.name) + ' Settings</h2>';

            if (hasManifestSettings) {
                plugin.settings.forEach(setting => {
                    html += '<div class="form-group">';
                    html += '<label for="plugin-setting-' + plugin.id + '-' + setting.key + '">' + WimiEscape.html(setting.label) + '</label>';
                    if (setting.description) {
                        html += '<p class="field-description">' + WimiEscape.html(setting.description) + '</p>';
                    }
                    html += this._renderPluginSettingField(plugin.id, setting, setting.default);
                    html += '</div>';
                });
            }

            // Per-plugin custom settings slot
            html += '<div data-plugin-slot="plugin-settings-' + plugin.id + '"></div>';

            if (hasManifestSettings) {
                html += '<button class="btn-save plugin-settings-save" data-testid="settings-plugin-save-' + WimiEscape.html(plugin.id) + '" data-plugin-id="' + plugin.id + '">Save ' + WimiEscape.html(plugin.name) + ' Settings</button>';
            }

            panel.innerHTML = html;
            container.appendChild(panel);

            if (hasManifestSettings) {
                // Load saved settings and populate form before continuing
                await this._loadPluginSettingsIntoForm(plugin.id, plugin.settings);

                // Save button handler
                const saveBtn = panel.querySelector('.plugin-settings-save');
                if (saveBtn) {
                    saveBtn.addEventListener('click', () => this._savePluginSettings(plugin.id, plugin.settings));
                }
            }
        }

        // Retroactive injection: PluginLoader may have already run before
        // these panels were created. Re-inject any plugin-settings-* slots.
        if (window.PluginLoader) {
            var loaded = PluginLoader.getLoadedPlugins();
            for (var pluginId in loaded) {
                var manifest = loaded[pluginId];
                if (!manifest.slots) continue;
                var slotName = 'plugin-settings-' + pluginId;
                if (!manifest.slots[slotName]) continue;
                var slotEl = document.querySelector('[data-plugin-slot="' + slotName + '"]');
                if (slotEl && !slotEl.querySelector('[data-plugin-id="' + pluginId + '"]')) {
                    var wrapper = document.createElement('div');
                    wrapper.dataset.pluginId = pluginId;
                    wrapper.innerHTML = manifest.slots[slotName];
                    slotEl.appendChild(wrapper);
                }
            }
        }
    }

    _renderPluginSettingField(pluginId, setting, value) {
        const id = 'plugin-setting-' + pluginId + '-' + setting.key;

        switch (setting.type) {
            case 'text':
                return '<input type="text" id="' + id + '" data-plugin-setting="' + setting.key + '" value="' + WimiEscape.html(String(value || '')) + '">';

            case 'number': {
                var attrs = '';
                if (setting.min != null) attrs += ' min="' + setting.min + '"';
                if (setting.max != null) attrs += ' max="' + setting.max + '"';
                return '<input type="number" id="' + id + '" data-plugin-setting="' + setting.key + '" value="' + (value != null ? value : '') + '"' + attrs + '>';
            }

            case 'toggle':
                return '<label class="checkbox-label"><input type="checkbox" id="' + id + '" data-plugin-setting="' + setting.key + '" ' + (value ? 'checked' : '') + '><span>' + WimiEscape.html(setting.label) + '</span></label>';

            case 'select': {
                var html = '<select id="' + id + '" data-plugin-setting="' + setting.key + '">';
                (setting.options || []).forEach(function(opt) {
                    var optValue = typeof opt === 'object' ? opt.value : opt;
                    var optLabel = typeof opt === 'object' ? opt.label : opt;
                    var selected = optValue === value ? ' selected' : '';
                    html += '<option value="' + optValue + '"' + selected + '>' + optLabel + '</option>';
                });
                html += '</select>';
                return html;
            }

            default:
                return '<input type="text" id="' + id + '" data-plugin-setting="' + setting.key + '" value="' + WimiEscape.html(String(value || '')) + '">';
        }
    }

    async _loadPluginSettingsIntoForm(pluginId, settingDefs) {
        try {
            const saved = await api.getPluginSettings(pluginId);
            settingDefs.forEach(setting => {
                const el = document.getElementById('plugin-setting-' + pluginId + '-' + setting.key);
                if (!el) return;
                const value = saved[setting.key] != null ? saved[setting.key] : setting.default;
                if (el.type === 'checkbox') {
                    el.checked = !!value;
                } else {
                    el.value = value != null ? value : '';
                }
            });
        } catch (e) {
            console.error('Failed to load plugin settings for ' + pluginId + ':', e);
        }
    }

    async _savePluginSettings(pluginId, settingDefs) {
        const settings = {};
        settingDefs.forEach(setting => {
            const el = document.getElementById('plugin-setting-' + pluginId + '-' + setting.key);
            if (!el) return;
            if (el.type === 'checkbox') {
                settings[setting.key] = el.checked;
            } else if (setting.type === 'number') {
                settings[setting.key] = el.value !== '' ? parseFloat(el.value) : null;
            } else {
                settings[setting.key] = el.value;
            }
        });

        try {
            await api.updatePluginSettings(pluginId, settings);
            this.showToast('Plugin settings saved', 'success');
        } catch (e) {
            console.error('Failed to save plugin settings:', e);
            this.showToast('Failed to save plugin settings', 'error');
        }
    }


    // =========================================================================
    // Toast Notifications
    // =========================================================================

    /**
     * Show a brief toast message.
     * @param {string} message - Text to display
     * @param {'success'|'error'|'info'} type - Visual style
     */
    showToast(message, type = 'info') {
        // toast.js's, since #417: one implementation for every page, announced
        // through a live region that exists before the first toast (this
        // page's own copy was never announced). The 'settings' look keeps
        // settings.css's single reused .settings-toast element.
        WimiToast.show({ type, title: message });
    }

    // =========================================================================
    // MCP Server
    // =========================================================================

    async refreshMcpStatus() {
        try {
            const status = await api.getMcpServerStatus();
            this._updateMcpStatusUI(status);
        } catch (e) {
            // This used to say "hide panel silently". It hid nothing: the
            // panel stayed up showing whatever the markup shipped, which was
            // `Stopped` -- so a bridge that could not answer the question
            // rendered as a confident answer to it (#90).
            //
            // The panel deliberately still does not hide. This catch is not
            // specific to an older bridge: `_callBridge` throws here for any
            // failure, including a transient one, and removing a settings
            // panel on a failed read would take away the only way to try
            // again. What it must not do is leave a state claim standing, so
            // say the true thing -- the status could not be read -- which is
            // a different fact from "the server is stopped" and now looks
            // like one. Logged rather than swallowed: a real error in the
            // slot left no trace at all before.
            console.warn('Could not read MCP server status:', e);
            this._setMcpStatusUnavailable();
        }
    }

    /** Render the "we could not find out" state, distinct from "stopped". */
    _setMcpStatusUnavailable() {
        const dot = document.getElementById('mcpStatusDot');
        const text = document.getElementById('mcpStatusText');
        const urlWrap = document.getElementById('mcpConnectionUrl');
        const instructions = document.getElementById('mcpConnectInstructions');

        if (!dot || !text) return;

        dot.className = 'mcp-status-dot unknown';
        text.textContent = 'Status unavailable';
        // No URL and no connect instructions: both describe a running server,
        // and we do not know that there is one.
        if (urlWrap) urlWrap.style.display = 'none';
        if (instructions) instructions.style.display = 'none';
    }

    /**
     * Make the running server match what was just stored, given what was
     * stored before. One rule for Save and Reset (#707): a write that flips
     * mcp_server_enabled starts or stops the server, and a port change while
     * enabled restarts it on the new port. Anything that writes the MCP
     * preferences and does not call this leaves the server and the switch
     * disagreeing.
     */
    async _reconcileMcpServer(storedBefore, storedAfter) {
        const before = storedBefore || {};
        const enabledChanged = !!before.mcp_server_enabled !== !!storedAfter.mcp_server_enabled;
        const portChanged = Number(before.mcp_server_port) !== Number(storedAfter.mcp_server_port);
        if (enabledChanged) {
            await this._applyMcpServerState(storedAfter.mcp_server_enabled, storedAfter.mcp_server_port);
        } else if (portChanged && storedAfter.mcp_server_enabled) {
            await api.stopMcpServer();
            await this._applyMcpServerState(true, storedAfter.mcp_server_port);
        }
    }

    async _applyMcpServerState(enabled, port) {
        try {
            if (enabled) {
                const result = await api.startMcpServer(port || 8000);
                this._updateMcpStatusUI(result);
                if (!result.running) {
                    this.showToast('MCP server failed: ' + (result.error || 'Unknown error'), 'error');
                }
            } else {
                const result = await api.stopMcpServer();
                this._updateMcpStatusUI(result);
            }
        } catch (e) {
            this.showToast('MCP server error: ' + e.message, 'error');
        }
    }

    _updateMcpStatusUI(status) {
        const dot = document.getElementById('mcpStatusDot');
        const text = document.getElementById('mcpStatusText');
        const urlWrap = document.getElementById('mcpConnectionUrl');
        const urlValue = document.getElementById('mcpUrlValue');
        const httpUrlValue = document.getElementById('mcpHttpUrlValue');
        const instructions = document.getElementById('mcpConnectInstructions');

        if (!dot || !text) return;

        dot.className = 'mcp-status-dot';
        if (status.running) {
            dot.classList.add('running');
            text.textContent = 'Running on port ' + status.port;
            if (urlWrap && urlValue) {
                urlValue.textContent = status.sse_url || status.url;
                if (httpUrlValue) httpUrlValue.textContent = status.http_url || '';
                urlWrap.style.display = '';
            }
            if (instructions) {
                this._populateMcpInstructions(status);
                instructions.style.display = '';
            }
        } else if (status.error) {
            dot.classList.add('error');
            text.textContent = 'Error: ' + status.error;
            if (urlWrap) urlWrap.style.display = 'none';
            if (instructions) instructions.style.display = 'none';
        } else {
            dot.classList.add('stopped');
            text.textContent = 'Stopped';
            if (urlWrap) urlWrap.style.display = 'none';
            if (instructions) instructions.style.display = 'none';
        }
    }

    /**
     * The three ways an assistant can reach the server, as copy-ready
     * blocks. Client-agnostic on purpose: every block is the de facto
     * `mcpServers` shape, which is what most assistants and editors read, and
     * no block names a product or runs one vendor's command-line tool. The
     * bridge decides the stdio command (frozen build or checkout), so the page
     * never guesses a path.
     */
    _populateMcpInstructions(status) {
        const blocks = {
            mcpConfigHttp: status.http_url && {
                mcpServers: { 'wimi-db': { type: 'http', url: status.http_url } }
            },
            mcpConfigJson: {
                mcpServers: { 'wimi-db': { type: 'sse', url: status.sse_url || status.url } }
            },
            mcpConfigStdio: Array.isArray(status.stdio_command) && status.stdio_command.length && {
                mcpServers: {
                    'wimi-db': {
                        command: status.stdio_command[0],
                        args: status.stdio_command.slice(1),
                        cwd: status.stdio_cwd || undefined
                    }
                }
            }
        };
        const buttons = {
            mcpConfigHttp: 'mcpCopyHttpBtn',
            mcpConfigJson: 'mcpCopyJsonBtn',
            mcpConfigStdio: 'mcpCopyStdioBtn'
        };
        Object.keys(blocks).forEach((id) => {
            const el = document.getElementById(id);
            const btn = document.getElementById(buttons[id]);
            const block = el ? el.closest('.mcp-config-block') : null;
            if (!el) return;
            if (!blocks[id]) {
                // A route the bridge did not offer is not drawn at all (#174).
                if (block) block.hidden = true;
                return;
            }
            if (block) block.hidden = false;
            el.textContent = JSON.stringify(blocks[id], null, 2);
            if (btn) btn.onclick = () => this._copyToClipboard(el.textContent, btn);
        });
    }

    /**
     * Copy a block through the Qt bridge, then a scratch textarea (#948).
     *
     * This used navigator.clipboard alone. In QtWebEngine that raises a
     * ClipboardReadWrite permission request, nothing answers one for WIMI's
     * own pages, and the promise never settles: no "Copied!", no error
     * toast, an empty clipboard. The bridge is the route the import guide,
     * entry detail and export dialog already take first. navigator.clipboard
     * is deliberately not tried, because a hang there would leave the
     * button with no answer at all.
     */
    async _copyToClipboard(text, btn) {
        let copied = false;
        if (typeof api !== 'undefined' && api.copyToClipboard) {
            try {
                await api.copyToClipboard(text);
                copied = true;
            } catch (e) {
                // Bridge unavailable; fall through.
            }
        }
        if (!copied) {
            const scratch = document.createElement('textarea');
            scratch.value = text;
            scratch.setAttribute('readonly', 'readonly');
            scratch.style.position = 'fixed';
            scratch.style.opacity = '0';
            document.body.appendChild(scratch);
            try {
                scratch.select();
                copied = document.execCommand('copy');
            } catch (e) {
                copied = false;
            }
            scratch.remove();
        }
        if (!copied) {
            this.showToast('Could not copy to clipboard. Select the text and press Ctrl+C.', 'error');
            return;
        }
        const original = btn.textContent;
        btn.textContent = 'Copied!';
        btn.classList.add('copied');
        setTimeout(() => {
            btn.textContent = original;
            btn.classList.remove('copied');
        }, 2000);
    }
    /** Where the data is (#1259). A failed read leaves the section hidden. */
    async initDataFolder() {
        const section = document.getElementById('data-folder-section');
        if (!section) return;
        try {
            const info = await api.getDataFolder();
            document.getElementById('data-folder-path').textContent = info.path;
            if (info.moved) {
                const moved = document.getElementById('data-folder-moved');
                const day = String(info.moved.when).slice(0, 10);
                moved.textContent = 'Moved here on ' + day + ' from ' + info.moved.from + '. '
                    + 'The old folder was kept, at ' + info.moved.old_folder_now + '.';
                moved.hidden = false;
            }
            section.hidden = false;
        } catch (error) {
            console.error('[SETTINGS] Data folder:', error);
            return;
        }
        document.getElementById('data-folder-open').addEventListener('click', async () => {
            try {
                await api.openDataFolder();
            } catch (error) {
                this.showToast(error.message, 'error');
            }
        });
    }

    // =========================================================================
    // Folder Sync (#123)
    //
    // The "Enable Cloud Sync" checkbox reflects and toggles THE LINK. No
    // boolean is stored for it (settled 2026-09-21): `user_preferences.
    // cloud_sync_enabled` is user-level and so travels inside a .wimi, which
    // would have a profile arrive on a second machine claiming to sync with
    // no folder linked there. The control therefore carries no data-field and
    // never goes through saveSettings() -- this section owns it end to end.
    //
    // Nothing here ever draws a tick meaning "in sync". You cannot force a
    // sync or know when one finished, so "nothing new" and "the other device
    // has not uploaded yet" are the same observation from the filesystem.
    // Every line rendered below is something we saw, with when we saw it.
    // =========================================================================

    async initFolderSync() {
        const checkbox = document.getElementById('cloud_sync_enabled');
        if (!checkbox) return;

        this.folderSyncProviders = [];
        try {
            this.folderSyncProviders = await api.getFolderSyncProviders();
        } catch (e) {
            // Providers are static data; failing to read them is not a reason
            // to hide the feature, only to offer the generic folder.
            console.warn('folder sync: could not read providers', e);
        }

        const select = document.getElementById('folder-sync-provider');
        if (select) {
            select.innerHTML = this.folderSyncProviders
                .map(p => `<option value="${WimiEscape.html(p.id)}">${WimiEscape.html(p.name)}</option>`)
                .join('');
            select.addEventListener('change', () => this.relinkFolderSync());
        }

        checkbox.addEventListener('change', () => this.toggleFolderSync(checkbox.checked));
        this.bindClick('folder-sync-change-folder', () => this.chooseFolderSyncFolder());
        this.bindClick('folder-sync-refresh', () => this.refreshFolderSyncStatus());
        this.bindClick('folder-sync-push', () => this.pushFolderSync());
        this.bindClick('folder-sync-fetch', () => this.fetchFolderSync());
        this.bindClick('folder-sync-keep-both', () => this.resolveFolderSyncFork('keep_both'));
        this.bindClick('folder-sync-keep-local', () => this.resolveFolderSyncFork('keep_local'));
        this.bindClick('folder-sync-keep-remote', () => this.resolveFolderSyncFork('keep_remote'));
        this.bindClick('folder-sync-take-newer', () => this.takeNewerFolderSyncCopy());
        this.bindClick('folder-sync-send-first', () => this.pushFolderSync());

        await this.renderFolderSyncLink();
        this.showFolderSyncFlash();
    }

    /** A message left by a resolution that reloaded the page (see resolveFolderSyncFork). */
    showFolderSyncFlash() {
        let flash = null;
        try {
            flash = sessionStorage.getItem('wimi.folderSync.flash');
            sessionStorage.removeItem('wimi.folderSync.flash');
        } catch (e) { return; }
        if (flash) this.showToast(flash, 'success');
    }

    /**
     * Replay for the first-run tour (#430). Clears the shown-tips list
     * straight away; the tips then reappear on each page once their target
     * is on screen. The status line says what happened in words, because a
     * button that changes nothing visible on this page would otherwise read
     * as broken.
     */
    initTourReplay() {
        const status = document.getElementById('tour-replay-status');
        this.bindClick('tour-replay-btn', async () => {
            try {
                await api.resetTour();
                if (status) {
                    status.textContent = 'Done. Each page will show its tips again, '
                        + 'starting the next time you open it.';
                }
            } catch (error) {
                if (status) {
                    status.textContent = `The tips could not be reset: ${error.message || error}`;
                }
            }
        });
    }

    bindClick(id, handler) {
        const el = document.getElementById(id);
        if (el) el.addEventListener('click', handler);
    }

    /** Read the link and paint the control from it. Cheap; never touches the folder. */
    async renderFolderSyncLink() {
        const checkbox = document.getElementById('cloud_sync_enabled');
        const details = document.getElementById('folder-sync-details');
        if (!checkbox || !details) return;

        let link = {linked: false};
        try {
            link = await api.getFolderSyncLink();
        } catch (e) {
            // No master database yet, or the feature is unavailable. Treat it
            // as "not present" rather than surfacing an error the student
            // cannot act on.
            checkbox.disabled = true;
            details.hidden = true;
            return;
        }

        this.folderSyncLink = link;
        checkbox.checked = !!link.linked;
        details.hidden = !link.linked;
        if (!link.linked) return;

        const folderEl = document.getElementById('folder-sync-folder');
        if (folderEl) folderEl.textContent = link.folder;

        const select = document.getElementById('folder-sync-provider');
        if (select && link.provider_id) select.value = link.provider_id;

        const pin = document.getElementById('folder-sync-pin-hint');
        if (pin) {
            const p = pin.querySelector('.field-description');
            if (link.pin_hint) {
                // The single most useful sentence this panel says. An
                // immutable-file design is the worst case for a streaming
                // client's cache policy: our files are written once and never
                // modified, which is exactly the condition Box evicts on.
                p.innerHTML = 'Pin this folder in ' + WimiEscape.html(link.provider_name || 'your cloud client')
                    + ' so its files stay on this computer - the setting is called <strong>'
                    + WimiEscape.html(link.pin_hint) + '</strong>.';
                pin.hidden = false;
            } else {
                pin.hidden = true;
            }
        }

        this.renderFolderSyncObservations(link);
        this.renderFolderSyncPending(link.pending || null, null);
    }

    /**
     * A choice made on this computer and not yet sent (#148).
     *
     * Two things must be clear, and they are different: what has ALREADY
     * happened here (keep_remote replaced this copy; keep_both installed a
     * second profile -- neither waits for anything), and what is WAITING
     * for the send (the other computer being told). A panel that blurred
     * them would let a student think an overwrite could still be called off.
     *
     * @param {object|null} pending the link's pending choice.
     * @param {string|null} state 'ready', 'folder_moved', or null when no
     *     folder look has come back yet.
     */
    renderFolderSyncPending(pending, state, unseen) {
        const box = document.getElementById('folder-sync-pending');
        const text = document.getElementById('folder-sync-pending-text');
        const push = document.getElementById('folder-sync-push');
        if (!box || !text) return;
        if (!pending) {
            box.hidden = true;
            text.innerHTML = '';
            if (push) push.textContent = "Send this device's copy";
            return;
        }
        const when = pending.resolved_at ? ' on ' + this.formatSyncTime(pending.resolved_at) : '';
        const already = {
            keep_local: "This computer's copy was kept - nothing on this computer changed.",
            keep_remote: "This computer now holds the other computer's copy. That has "
                + 'already happened and is not undone by leaving it unsent; the '
                + 'previous copy is in the backup.',
            keep_both: 'The other copy is already on this computer as a separate '
                + 'profile. This profile is the one that stays synced.',
        }[pending.choice] || '';
        const lines = [
            `<p class="field-description"><strong>You chose which copy to keep${when}, `
            + 'but have not sent it yet.</strong> ' + already + '</p>',
        ];
        if (state === 'folder_moved') {
            const who = (unseen || []).map(u => WimiEscape.html(u.device_name || 'another computer')
                + ' (generation ' + u.generation + ')').join(', ');
            lines.push('<p class="field-description folder-sync-problem">The folder has '
                + 'changed since you chose' + (who ? ': ' + who + ' sent a copy' : '')
                + '. Nothing will be sent until you look at the copies again and choose.</p>');
        } else {
            const others = (pending.set_aside_devices || [])
                .map(d => WimiEscape.html(d || 'the other computer')).join(', ');
            lines.push('<p class="field-description">Until you send, '
                + (others || 'the other computer') + ' still sees two copies. '
                + 'Sending tells it which one you kept.</p>');
        }
        text.innerHTML = lines.join('');
        box.hidden = false;
        if (push) push.textContent = state === 'folder_moved' ? "Send this device's copy" : 'Send your choice';
    }

    /**
     * What we saw, and when. Never a claim about what is true now.
     */
    renderFolderSyncObservations(state) {
        const mount = document.getElementById('folder-sync-observations');
        if (!mount) return;

        const lines = [];
        const seen = state.last_seen_generation;
        if (seen !== undefined && seen !== null && seen > 0) {
            lines.push(`Newest copy seen in the folder: <strong>generation ${seen}</strong>`
                + (state.head_device ? ` from ${WimiEscape.html(state.head_device)}` : '')
                + (state.last_seen_at ? `, when we looked at ${this.formatSyncTime(state.last_seen_at)}` : ''));
            // #147: we read the small manifest, not the archive. Checking the
            // archive means downloading it, which on a streaming client is the
            // whole file - so say plainly that we have not, rather than let
            // "seen" be read as "verified".
            if (state.head_verified === false) {
                lines.push('That copy is still in the cloud, so its contents have not '
                    + 'been checked yet - WIMI would have had to download it to do that. '
                    + 'It is checked when you bring it over.');
            }
        } else {
            lines.push('No copy seen in this folder yet. If the other computer has '
                + 'just sent one, its cloud client may still be uploading.');
        }

        const pushed = state.last_pushed_generation;
        if (pushed !== undefined && pushed !== null && pushed > 0) {
            lines.push(`This computer last sent <strong>generation ${pushed}</strong>`
                + (state.last_pushed_at ? ` at ${this.formatSyncTime(state.last_pushed_at)}` : '')
                + '. Whether the cloud client has finished uploading it is not '
                + 'something WIMI can see.');
        }

        if (state.rejected && state.rejected.length) {
            lines.push(state.rejected
                .map(r => `Ignored generation ${r.generation}: ${WimiEscape.html(r.reason)}`)
                .join('<br>'));
        }

        // Where this computer's copy stands (#148). "superseded" is the one
        // the owner required be said out loud: another computer chose its
        // own copy over this one's.
        const rel = state.relation_detail || {};
        if (state.base_relation === 'superseded') {
            lines.push('<strong>This computer\u2019s copy was not the one kept.</strong> '
                + WimiEscape.html(rel.device_name || 'Another computer')
                + (rel.created_at ? ' chose its own copy on ' + this.formatSyncTime(rel.created_at) : ' chose its own copy')
                + '. Nothing has been removed from this computer - choose below what you want.');
        } else if (state.base_relation === 'behind') {
            lines.push('The folder has a newer copy from '
                + WimiEscape.html(rel.device_name || 'another computer')
                + (rel.generation ? ` (generation ${rel.generation})` : '')
                + ' that builds on this computer\u2019s - see below.');
        }

        const openForks = (state.forks || []).filter(f => !f.resolved_here && !f.set_aside);
        if (openForks.length) {
            lines.push('<strong>Two computers changed this profile independently.</strong> '
                + 'Compare them below and choose which to keep.');
        }

        if (state.conflict_copies && state.conflict_copies.length) {
            lines.push(`Your cloud client left ${state.conflict_copies.length} conflict `
                + 'copy/copies in this folder. They may hold work that never arrived '
                + 'under its own name.');
        }

        mount.innerHTML = lines.map(l => `<p class="field-description">${l}</p>`).join('');
    }

    formatSyncTime(iso) {
        try {
            return new Date(iso).toLocaleString();
        } catch (e) {
            return iso;
        }
    }

    /** Checking the box links; unchecking unlinks. That is all the state there is. */
    async toggleFolderSync(wanted) {
        if (!wanted) {
            try {
                await api.unlinkFolderSync();
                this.showToast('Cloud sync turned off. Nothing in the folder was changed.', 'success');
            } catch (e) {
                this.showToast('Could not turn off cloud sync: ' + e.message, 'error');
            }
            await this.renderFolderSyncLink();
            return;
        }
        const linked = await this.chooseFolderSyncFolder();
        if (!linked) {
            // Cancelled or refused: the box must not stay checked claiming a
            // link that does not exist.
            await this.renderFolderSyncLink();
        }
    }

    async chooseFolderSyncFolder() {
        let picked;
        try {
            picked = await api.pickFolderSyncFolder();
        } catch (e) {
            this.showToast('Could not open the folder picker: ' + e.message, 'error');
            return false;
        }
        if (!picked || !picked.folder) return false;

        const select = document.getElementById('folder-sync-provider');
        const providerId = (select && select.value) || 'generic';

        // Say what is already there BEFORE linking. #129 recorded that no
        // "this profile is already linked here" check existed anywhere and
        // that linking was "a manual act of faith"; the folder segment is the
        // profile uuid now, so it need not be.
        try {
            const found = await api.discoverFolderSync(picked.folder, providerId);
            const mine = found.filter(f => (f.local_profiles || []).length);
            if (found.length && !mine.length) {
                this.showToast(
                    `That folder already holds ${found.length} other WIMI profile(s). `
                    + 'Yours will sit alongside them, not merge with them.', 'info');
            }
        } catch (e) {
            // Discovery is advisory. A folder we cannot enumerate may still be
            // linkable, and the link's own preflight is what decides.
            console.warn('folder sync: discovery failed', e);
        }

        try {
            const linked = await this.linkFolderSyncAsking(picked.folder, providerId);
            if (!linked) {
                await this.renderFolderSyncLink();
                return false;
            }
            this.showToast('Cloud sync folder set.', 'success');
        } catch (e) {
            this.showToast('Could not use that folder: ' + e.message, 'error');
            await this.renderFolderSyncLink();
            return false;
        }
        await this.renderFolderSyncLink();
        await this.refreshFolderSyncStatus();
        return true;
    }

    async relinkFolderSync() {
        // Changing the client for an already-linked folder re-links in place;
        // the folder and the profile's segment are unchanged. A client with a
        // stricter limit can bring warnings the old one did not (#412), so
        // this asks too; declining keeps the link as it was, and the render
        // below puts the select back to the recorded client.
        if (!this.folderSyncLink || !this.folderSyncLink.linked) return;
        const select = document.getElementById('folder-sync-provider');
        try {
            await this.linkFolderSyncAsking(this.folderSyncLink.folder, select.value);
        } catch (e) {
            this.showToast('Could not change the cloud client: ' + e.message, 'error');
        }
        await this.renderFolderSyncLink();
    }

    /**
     * Link a folder, showing its warnings FIRST if it has any (#412).
     *
     * Owner's decision on #412: the problems a folder check finds that do not
     * stop a link -- Box's 255-character path budget, a folder name the client
     * will not sync -- are shown in the dialog before the link is recorded.
     * Until then they were computed and discarded, and the student saw only
     * "Cloud sync folder set." (measured on Windows machine B). The backend
     * records nothing on the first attempt when there are warnings, so
     * declining here leaves no half-made link behind.
     *
     * Every warning the check returns is listed: the backend defines warnings
     * by exclusion from the blocking set, so a new one reaches this dialog
     * without a change here.
     *
     * @returns {Promise<boolean>} true when linked, false when declined.
     */
    async linkFolderSyncAsking(folder, providerId) {
        const first = await api.linkFolderSync(folder, providerId);
        if (!first || !first.needs_confirmation) return true;
        const proceed = await this.confirmFolderSyncWarnings(first.warnings || []);
        if (!proceed) return false;
        await api.linkFolderSync(folder, providerId, undefined, {acknowledged: true});
        return true;
    }

    /**
     * The warnings dialog. Resolves true for "Use this folder anyway".
     *
     * The shared modal pattern (#318/#319): role, aria-modal and the name are
     * in the markup, and modal_dialog.js moves focus in and back. Escape,
     * the backdrop and Cancel all decline. Escape is stopped here because the
     * page's own Escape shortcut discards unsaved settings, which is not what
     * dismissing a dialog should do.
     *
     * No button promises a fix WIMI cannot make (#174): each warning names a
     * limit of the cloud client or of the folder chosen, and the only actions
     * offered are the two that work -- link anyway, or don't.
     */
    confirmFolderSyncWarnings(warnings) {
        return new Promise(resolve => {
            const items = warnings.map(w => {
                const text = String(w);
                return '<li>' + WimiEscape.html(text.charAt(0).toUpperCase() + text.slice(1)) + '</li>';
            }).join('');
            const host = document.createElement('div');
            host.className = 'folder-sync-warning-modal';
            host.setAttribute('data-testid', 'folder-sync-warning-modal');
            host.innerHTML = `
                <div class="modal-backdrop"></div>
                <div class="modal-content" data-modal-surface role="dialog"
                     aria-modal="true" aria-labelledby="folder-sync-warning-title"
                     aria-describedby="folder-sync-warning-lede">
                    <div class="modal-header">
                        <h2 id="folder-sync-warning-title">Check this folder before you use it</h2>
                    </div>
                    <div class="modal-body">
                        <p id="folder-sync-warning-lede">WIMI can use this folder, but syncing may not work as expected:</p>
                        <ul class="folder-sync-warning-list" data-testid="folder-sync-warnings">${items}</ul>
                        <p class="folder-sync-warning-note">The folder is not set up until you choose.</p>
                    </div>
                    <div class="modal-footer">
                        <button type="button" class="btn-secondary"
                                data-testid="folder-sync-warning-cancel">Cancel</button>
                        <button type="button" class="btn-primary"
                                data-testid="folder-sync-warning-accept">Use this folder anyway</button>
                    </div>
                </div>`;
            const finish = (answer) => {
                host.removeEventListener('keydown', onKey);
                if (host.parentNode) host.parentNode.removeChild(host);
                resolve(answer);
            };
            const onKey = (e) => {
                if (e.key === 'Escape') {
                    e.stopPropagation();
                    e.preventDefault();
                    finish(false);
                }
            };
            host.addEventListener('keydown', onKey);
            host.querySelector('.modal-backdrop').addEventListener('click', () => finish(false));
            host.querySelector('[data-testid="folder-sync-warning-cancel"]')
                .addEventListener('click', () => finish(false));
            host.querySelector('[data-testid="folder-sync-warning-accept"]')
                .addEventListener('click', () => finish(true));
            document.body.appendChild(host);
        });
    }

    async withFolderSyncBusy(buttonId, label, work) {
        const btn = document.getElementById(buttonId);
        const original = btn ? btn.textContent : null;
        if (btn) { btn.disabled = true; btn.textContent = label; }
        try {
            return await work();
        } finally {
            if (btn) { btn.disabled = false; btn.textContent = original; }
        }
    }

    async refreshFolderSyncStatus() {
        try {
            const status = await this.withFolderSyncBusy(
                'folder-sync-refresh', 'Checking...', () => api.getFolderSyncStatus());
            if (!status.linked) { await this.renderFolderSyncLink(); return; }
            this.renderFolderSyncObservations(status);
            this.renderFolderSyncProblems(status.problems || []);
            this.renderFolderSyncPending(status.pending || null, status.pending_state || null,
                status.pending ? status.pending.unseen : null);
            this.renderFolderSyncCatchup(status);
            // status already told us whether there are forks; only build the
            // full report (which downloads both sides) when there is one --
            // and not when it was already chosen here and only awaits a send.
            // Asking the same question twice is how a student ends up
            // answering it differently the second time.
            const open = (status.forks || []).filter(f => !f.resolved_here);
            if (open.length) {
                await this.refreshFolderSyncFork();
            } else {
                const panel = document.getElementById('folder-sync-fork');
                if (panel) panel.hidden = true;
            }
        } catch (e) {
            this.showToast('Could not read the folder: ' + e.message, 'error');
        }
    }

    renderFolderSyncProblems(problems) {
        const mount = document.getElementById('folder-sync-problems');
        if (!mount) return;
        if (!problems.length) { mount.hidden = true; mount.innerHTML = ''; return; }
        mount.hidden = false;
        mount.innerHTML = problems
            .map(p => `<p class="field-description folder-sync-problem">${WimiEscape.html(p)}</p>`)
            .join('');
    }

    async pushFolderSync() {
        try {
            const result = await this.withFolderSyncBusy(
                'folder-sync-push', 'Sending...', () => api.pushFolderSync());
            // Deliberately not "synced". The file is written; whether the
            // cloud client has uploaded it is not observable from here, and
            // Box destroys a failed upload on logout without saying so.
            const carried = this.folderSyncLink && this.folderSyncLink.pending;
            this.showToast(
                (carried ? 'Your choice was sent. ' : '')
                + `Generation ${result.generation} written to the folder. Your cloud `
                + 'client uploads it on its own schedule.', 'success');
            await this.renderFolderSyncLink();
            await this.refreshFolderSyncStatus();
        } catch (e) {
            this.showToast('Could not send this copy: ' + e.message, 'error');
        }
    }

    /**
     * "Look for a newer copy": look at the folder and say what is there.
     *
     * Taking the copy is the catch-up block's job (#151), which appears when
     * there is one -- so this looks, rather than downloading an archive
     * nobody has asked to install yet.
     */
    async fetchFolderSync() {
        let status;
        try {
            status = await this.withFolderSyncBusy(
                'folder-sync-fetch', 'Looking...', () => api.getFolderSyncStatus());
        } catch (e) {
            this.showToast('Could not read the folder: ' + e.message, 'error');
            return;
        }
        if (!status.linked) { await this.renderFolderSyncLink(); return; }
        await this.refreshFolderSyncStatus();
        const open = (status.forks || []).filter(f => !f.resolved_here);
        if (open.length) {
            this.showToast('Two copies need choosing between - see below.', 'info');
        } else if (status.base_relation === 'behind') {
            this.showToast('A newer copy is in the folder - see below.', 'info');
        } else if (status.base_relation === 'current') {
            // "Shows", not "has": a copy the other computer has not finished
            // uploading is invisible from here.
            this.showToast(`This computer has the newest copy the folder shows `
                + `(generation ${status.head_generation}).`, 'success');
        }
    }

    /**
     * Another computer built on this one's copy (#151).
     *
     * Shown only when that is the whole story: no unresolved fork (the fork
     * panel owns that) and no unsent choice (the pending block does).
     * The owner's rule: say exactly what was checked about work on this
     * computer, and offer both ways forward when there is any.
     */
    renderFolderSyncCatchup(status) {
        const box = document.getElementById('folder-sync-catchup');
        const text = document.getElementById('folder-sync-catchup-text');
        const take = document.getElementById('folder-sync-take-newer');
        const sendFirst = document.getElementById('folder-sync-send-first');
        if (!box || !text || !take || !sendFirst) return;

        const open = (status.forks || []).filter(f => !f.resolved_here);
        const newer = status.relation_detail;
        if (status.base_relation !== 'behind' || open.length || status.pending || !newer) {
            box.hidden = true;
            this.folderSyncNewer = null;
            return;
        }
        this.folderSyncNewer = newer;

        const lines = [
            '<p class="field-description"><strong>'
            + WimiEscape.html(newer.device_name || 'Another computer') + '</strong> sent generation '
            + newer.generation
            + (newer.created_at ? ' on ' + this.formatSyncTime(newer.created_at) : '')
            + ', built on this computer\u2019s copy'
            + (newer.entries !== null && newer.entries !== undefined ? ` (${newer.entries} entries)` : '')
            + '.</p>',
        ];
        const changes = status.local_changes || {};
        const differs = changes.differs || [];
        let anyway = false;
        if (changes.checked && differs.length) {
            anyway = true;
            const list = differs.map(d => `${WimiEscape.html(d.label)}: ${WimiEscape.html(String(d.here))} `
                + `here, ${WimiEscape.html(String(d.then))} when it last synced`).join('; ');
            lines.push('<p class="field-description"><strong>This computer has changed since it last '
                + 'synced</strong> - ' + list + '. Using the newer copy replaces those changes; '
                + 'they are kept in the backup WIMI takes first. <strong>Send mine first</strong> '
                + 'keeps both, and you then choose between the two copies.</p>');
        } else if (changes.checked) {
            lines.push('<p class="field-description">No changes found on this computer since it last '
                + 'synced. WIMI compares counts and dates, so an edit to an existing entry would '
                + 'not show here - WIMI takes a backup of this computer\u2019s copy first either way.</p>');
        } else {
            anyway = true;
            lines.push('<p class="field-description">WIMI cannot tell whether this computer has changes '
                + 'the newer copy lacks' + (changes.reason ? ' (' + WimiEscape.html(changes.reason) + ')' : '')
                + '. Using the newer copy replaces this computer\u2019s; it is kept in the backup '
                + 'WIMI takes first.</p>');
        }
        text.innerHTML = lines.join('');
        take.textContent = anyway ? 'Use the newer copy anyway' : 'Use the newer copy';
        sendFirst.hidden = !anyway;
        box.hidden = false;
    }

    /** Catch up: keep_remote onto the newer copy. Needs no send; reopens the profile. */
    async takeNewerFolderSyncCopy() {
        const newer = this.folderSyncNewer;
        if (!newer || !newer.blob_name) {
            this.showToast('Look at the folder again first - WIMI no longer knows which copy is newer.', 'error');
            return;
        }
        try {
            const result = await this.withFolderSyncBusy(
                'folder-sync-take-newer', 'Working...',
                () => api.resolveFolderSyncFork('keep_remote', newer.blob_name));
            const lines = ['This computer now has the newer copy.'];
            const backup = result.safety_export && result.safety_export.path;
            if (backup) lines.push('Its previous copy is backed up at ' + backup);
            if (result.replaced_local) {
                // The profile was closed, replaced and reopened under this page.
                try {
                    sessionStorage.setItem('wimi.folderSync.flash', lines.join(' '));
                } catch (e) { /* the status block will say it anyway */ }
                window.location.reload();
                return;
            }
            this.showToast(lines.join(' '), 'success');
            await this.renderFolderSyncLink();
            await this.refreshFolderSyncStatus();
        } catch (e) {
            this.showToast('Could not take the newer copy: ' + e.message, 'error');
        }
    }

    // ---------------------------------------------------------------------
    // Fork resolution (#124)
    //
    // "The report is the feature." A dialog that says "there is a conflict,
    // choose one" without numbers is a coin flip with extra steps, so the
    // four figures per side are the point and the buttons are incidental.
    //
    // Two states that must never be rendered alike:
    //   report === null        -> no fork. Panel stays hidden.
    //   report.compared false  -> there IS a fork but a side could not be
    //                             read, so the empty "only on this side"
    //                             lists mean NOBODY LOOKED. Saying "no
    //                             differences" there is a comforting lie.
    // ---------------------------------------------------------------------

    async refreshFolderSyncFork() {
        const panel = document.getElementById('folder-sync-fork');
        if (!panel) return;
        let report = null;
        try {
            report = await api.getFolderSyncForkReport();
        } catch (e) {
            // Looking for a fork failed. That is not the same as there being
            // none, so say so rather than hiding the panel.
            this.renderFolderSyncProblems(['Could not check for conflicting copies: ' + e.message]);
            panel.hidden = true;
            return;
        }
        this.folderSyncFork = report;
        if (!report) { panel.hidden = true; return; }

        panel.hidden = false;
        this.renderForkFraming(report);
        const mount = document.getElementById('folder-sync-fork-sides');
        mount.innerHTML = report.sides.map(s => this.renderForkSide(s, report)).join('');

        const note = document.getElementById('folder-sync-fork-note');
        if (report.notes && report.notes.length) {
            note.hidden = false;
            note.innerHTML = report.notes.map(n => WimiEscape.html(n)).join('<br>');
        } else {
            note.hidden = true;
        }
    }

    /**
     * The same three choices at three moments (#124, #148), framed for each.
     * The question is always "which copy do I want"; what differs is why
     * the student is being asked.
     */
    renderForkFraming(report) {
        const title = document.getElementById('folder-sync-fork-title');
        const intro = document.getElementById('folder-sync-fork-intro');
        if (!title || !intro) return;
        if (report.set_aside) {
            title.textContent = 'Another computer kept a different copy';
            intro.innerHTML = 'Another of your computers chose to keep its own copy of '
                + 'this profile instead of this one. <strong>Nothing has been removed from '
                + 'this computer.</strong> Take the kept copy, or keep this one - WIMI saves '
                + 'a backup of this computer\u2019s copy before doing anything.';
        } else if (report.first_connect) {
            title.textContent = 'Two copies that have never synced';
            intro.innerHTML = 'This folder already holds a copy of this profile that was '
                + 'never synced with this computer\u2019s. <strong>Nothing is lost</strong> - '
                + 'WIMI saves a backup of this computer\u2019s copy first. '
                + '<strong>WIMI will not merge them</strong>; you choose which to keep.';
        } else {
            title.textContent = 'Two copies have gone their own way';
            intro.innerHTML = 'Two of your computers both changed this profile without '
                + 'seeing each other\u2019s work. <strong>Nothing is lost</strong> - both '
                + 'copies are safe in the folder, and WIMI saves a backup of this '
                + 'computer\u2019s copy before doing anything at all. '
                + '<strong>WIMI will not merge them</strong>; you choose which to keep.';
        }
    }

    renderForkSide(side, report) {
        const rows = [];
        rows.push(`<strong>${WimiEscape.html(side.device_name || 'Unknown computer')}</strong>`
            + (side.is_local ? ' <em>(this computer\u2019s copy)</em>' : ''));
        if (side.entries !== null && side.entries !== undefined) {
            rows.push(`${WimiEscape.html(String(side.entries))} entries`);
        }
        // The date range is what separates "a month of work" from "a stale
        // copy" -- two copies can have identical counts.
        if (side.encountered_first && side.encountered_last) {
            rows.push('questions sat ' + WimiEscape.html(side.encountered_first)
                + ' to ' + WimiEscape.html(side.encountered_last));
        }
        if (side.logged_last) {
            rows.push('last added to ' + WimiEscape.html(String(side.logged_last).slice(0, 16)));
        }
        if (side.created_at) {
            rows.push('sent to the folder ' + this.formatSyncTime(side.created_at));
        }

        let unique;
        if (!report.compared) {
            unique = '<em>Could not compare subjects - see the note below.</em>';
        } else if (side.subjects_only_here_count === 0) {
            unique = 'No subjects that the other copy lacks.';
        } else {
            const named = side.subjects_only_here_named.map(s => WimiEscape.html(s)).join(', ');
            const extra = side.subjects_only_here_count - side.subjects_only_here_named.length;
            unique = `<strong>Only here:</strong> ${named}`
                + (extra > 0 ? ` and ${extra} more` : '');
        }

        return '<div class="folder-sync-fork-side" data-blob="'
            + WimiEscape.html(side.blob_name || '') + '">'
            + '<p class="field-description">' + rows.join(' &middot; ') + '</p>'
            + '<p class="field-description">' + unique + '</p>'
            + '</div>';
    }

    /**
     * Which side is not this computer's, by device id rather than name.
     *
     * Names are hostnames and two machines can share one; the device id
     * cannot. Picking by name here would be the same class of bug that let
     * two devices write one file.
     */
    otherForkSide() {
        const report = this.folderSyncFork;
        if (!report || !report.sides || report.sides.length !== 2) return null;
        // The service knows which side this computer's copy is -- by what
        // it descends from, which a device id cannot say once a copy has
        // been installed from another computer (#148).
        const local = report.sides.filter(s => s.is_local);
        if (local.length === 1) return report.sides.find(s => !s.is_local);
        // No side is known to be this computer's copy. Refuse rather than
        // guess -- in particular not by device id: a computer that published
        // a side and then took the other one holds the OTHER one's rows, so
        // "the side I published" is a coin flip between the copy the student
        // chose and the one they rejected.
        return null;
    }

    async resolveFolderSyncFork(choice) {
        const other = this.otherForkSide();
        if (!other || !other.blob_name) {
            this.showToast('WIMI cannot tell which of these copies this computer holds, '
                + 'so it will not choose between them from here.', 'error');
            return;
        }
        const buttonId = {
            keep_both: 'folder-sync-keep-both',
            keep_local: 'folder-sync-keep-local',
            keep_remote: 'folder-sync-keep-remote',
        }[choice];

        try {
            const result = await this.withFolderSyncBusy(
                buttonId, 'Working...',
                () => api.resolveFolderSyncFork(choice, other.blob_name));

            // Always lead with the backup. It is the reassurance that makes
            // the choice safe to make, and the student should not have to
            // hunt for whether one was taken.
            const backup = result.safety_export && result.safety_export.path;
            const lines = (result.notes || []).slice();
            if (backup) lines.push('A backup of this computer’s copy is at ' + backup);
            this.showToast(lines.join(' '), 'success');

            if (result.replaced_local) {
                // The profile was closed, replaced and reopened underneath
                // this page. Everything on it describes a database that no
                // longer exists, so start again from the new one -- carrying
                // the message across, since it names the backup.
                try {
                    sessionStorage.setItem('wimi.folderSync.flash', lines.join(' '));
                } catch (e) { /* storage unavailable: the pending block still says it */ }
                window.location.reload();
                return;
            }
            await this.renderFolderSyncLink();
            await this.refreshFolderSyncStatus();
        } catch (e) {
            this.showToast('Could not resolve: ' + e.message, 'error');
        }
    }

    // =========================================================================
    // Speech to Text (#59)
    //
    // "The mic button is greyed out and I don't know why" is the failure this
    // section prevents, and there are three separate reasons it can happen:
    // the engine is missing from the build, the model has not been downloaded,
    // or the microphone is unusable. getSttStatus() reports all three
    // independently and this page renders all three -- never one `available`
    // boolean, because a broken build, a 190 MB download and an unplugged
    // headset have nothing in common but the symptom.
    //
    // THE ONE THING TO KNOW BEFORE EDITING ANY OF THIS: a named speech failure
    // RESOLVES; it does not reject. api._callBridge throws on success=false
    // and discards `data` with it, so a failure returned that way would arrive
    // with no `kind` -- and the kind is the whole point. Every slot therefore
    // answers success=true carrying `error: {kind, detail, retryable}`. A
    // plain try/catch around these calls reads "the model is not downloaded"
    // as success and silently does nothing. Check the payload; a rejection
    // still means what it always meant (no profile, malformed arguments).
    //
    // `error.retryable` is the taxonomy's own answer to whether offering a
    // retry is honest. Do not re-derive it from the kind here.
    // =========================================================================

    /** Poll interval for a running download. Matches api/stt.js's POLL_MS. */
    get STT_POLL_MS() { return 400; }

    async initSpeechToText() {
        // Feature-detect the way the question-bank section does, so this page
        // still works against a build without the speech api module.
        if (typeof api.getSttStatus !== 'function'
                || typeof api.getSttSettings !== 'function') {
            const navItem = document.querySelector(
                '.settings-nav-item[data-panel="speech"]');
            if (navItem) navItem.style.display = 'none';
            return;
        }

        this._sttDownloadJobId = null;
        this._sttStatus = null;
        this._sttSettings = null;

        this.bindClick('sttRefreshBtn', () => this.refreshSpeechToText());
        this.bindClick('sttPermissionBtn', () => this.requestSttPermission());
        this.bindClick('sttDownloadBtn', () => this.startSttModelDownload());
        this.bindClick('sttCancelDownloadBtn', () => this.cancelSttModelDownload());

        // The model picker drives more than a preference: what is on disk for
        // the *selected* size decides what the Download button offers. That is
        // separate from setupInputHandlers' own binding, which records the
        // change for saving.
        const modelSelect = document.getElementById('stt_model_size');
        if (modelSelect) {
            modelSelect.addEventListener('change', () => this.renderSttModelNote());
        }

        // Delegated, because the rows are rebuilt on every refresh.
        const installed = document.getElementById('sttInstalledModels');
        if (installed) {
            installed.addEventListener('click', event => {
                const button = event.target.closest('[data-stt-remove]');
                if (button) this.removeSttModel(button.getAttribute('data-stt-remove'));
            });
        }

        await this.refreshSpeechToText();
    }

    /** Re-read both payloads and repaint everything that depends on them. */
    async refreshSpeechToText() {
        let status = null;
        let settings = null;
        let failure = '';

        try {
            status = await api.getSttStatus();
        } catch (e) {
            failure = e && e.message ? e.message : String(e);
        }
        try {
            settings = await api.getSttSettings();
        } catch (e) {
            if (!failure) failure = e && e.message ? e.message : String(e);
        }

        this._sttStatus = status;
        this._sttSettings = settings;

        this.renderSttStatus(status, failure);
        this.renderSttDevices(status);
        this.renderSttModels(settings);
        this.renderSttModelNote();
        this.renderSttInstalledModels(settings);
    }

    // -- status ------------------------------------------------------------

    /**
     * Paint the three status rows.
     *
     * @param {object|null} status - getSttStatus() payload, or null.
     * @param {string} failure - Why there is no payload, if there is none.
     */
    renderSttStatus(status, failure) {
        const lines = {
            sttEngine: this._sttEngineLine(status, failure),
            sttModel: this._sttModelLine(status, failure),
            sttMic: this._sttMicLine(status, failure)
        };
        Object.keys(lines).forEach(prefix => {
            const dot = document.getElementById(prefix + 'Dot');
            const text = document.getElementById(prefix + 'Text');
            if (dot) dot.className = 'stt-status-dot ' + lines[prefix].state;
            if (text) text.textContent = lines[prefix].text;
        });

        // Only ever offered for an undetermined answer. On macOS a denial is
        // remembered system-wide and the OS will not ask again, so a button
        // there would be a lie -- the message names the settings pane instead.
        const askBtn = document.getElementById('sttPermissionBtn');
        if (askBtn) {
            const mic = (status && status.mic) || null;
            const undetermined = !!mic && mic.permission === 'undetermined';
            askBtn.style.display = undetermined ? '' : 'none';
        }
    }

    _sttEngineLine(status, failure) {
        if (!status) {
            return { state: 'unknown', text: this._sttUnreadable(failure) };
        }
        if (status.engine_ready) {
            return { state: 'ready', text: 'Installed with WIMI and ready.' };
        }
        const error = (status.engine || {}).error || {};
        if (error.kind === 'binary_missing') {
            return {
                state: 'problem',
                text: 'Missing from this copy of WIMI. The speech engine is '
                    + 'part of the application rather than something you '
                    + 'download, so this is an incomplete installation: '
                    + 'reinstall WIMI.'
            };
        }
        return {
            state: 'problem',
            text: error.detail
                ? 'The speech engine could not be used: ' + error.detail
                : 'The speech engine could not be used.'
        };
    }

    _sttModelLine(status, failure) {
        if (!status) {
            return { state: 'unknown', text: this._sttUnreadable(failure) };
        }
        const size = status.model_size || (status.model || {}).size || 'the model';
        if (status.model_ready) {
            return {
                state: 'ready',
                text: size + ' is downloaded and in use' + this._sttSizeSuffix(size) + '.'
            };
        }
        const error = (status.model || {}).error || {};
        if (error.kind === 'model_corrupt') {
            return {
                state: 'problem',
                text: 'The ' + size + ' file on this computer does not match '
                    + 'what it should be, so WIMI will not use it. Download it '
                    + 'again below.'
            };
        }
        if (error.kind === 'model_missing') {
            // NOT an error state. This is the first-run resting state and it
            // is one button away from resolved; rendering it in red is how the
            // download prompt ends up looking like something broke.
            return {
                state: 'action',
                text: 'Not downloaded yet' + this._sttSizeSuffix(size)
                    + '. Download it below, once. After that speech works '
                    + 'offline and nothing is sent anywhere.'
            };
        }
        return {
            state: 'problem',
            text: error.detail
                ? 'The speech model could not be used: ' + error.detail
                : 'The speech model could not be used.'
        };
    }

    _sttMicLine(status, failure) {
        if (!status) {
            return { state: 'unknown', text: this._sttUnreadable(failure) };
        }
        const mic = status.mic;
        if (!mic) {
            // `null` means nobody asked, which is not the same as "none", and
            // must not be rendered as one.
            return {
                state: 'unknown',
                text: 'WIMI has not asked about the microphone yet.'
            };
        }
        const devices = mic.devices || [];
        if (mic.ready) {
            const count = devices.length === 1
                ? '1 microphone found'
                : devices.length + ' microphones found';
            return {
                state: 'ready',
                text: count + '. Recording from ' + this._sttChosenDeviceLabel(mic) + '.'
            };
        }
        const error = mic.error || {};
        if (error.kind === 'no_input_device') {
            return {
                state: 'problem',
                text: 'No microphone found. Plug one in or connect a headset '
                    + 'and press Check again. Both writing fields still work '
                    + 'by typing in the meantime -- speaking is an '
                    + 'alternative to typing, never a requirement.'
            };
        }
        if (error.kind === 'permission_denied') {
            return { state: 'problem', text: this._sttPermissionRemedy() };
        }
        return {
            state: 'problem',
            text: error.detail
                ? 'The microphone could not be used: ' + error.detail
                : 'The microphone could not be used.'
        };
    }

    /**
     * Where to go to undo a microphone denial, which differs by platform.
     *
     * Qt has no Windows permission backend and reports Granted there whatever
     * the OS thinks, so a denial reaching this branch is a macOS one in
     * practice. Windows keeps a sentence anyway, because if it ever does get
     * here the settings pane is the same answer.
     */
    _sttPermissionRemedy() {
        const ua = navigator.userAgent || '';
        if (/Mac OS X|Macintosh/.test(ua)) {
            return 'macOS is blocking access to the microphone. Open System '
                + 'Settings, then Privacy & Security, then Microphone, and '
                + 'switch WIMI on. macOS remembers this answer and will not '
                + 'ask again, so it has to be changed there rather than here.';
        }
        if (/Windows/.test(ua)) {
            return 'Windows is blocking access to the microphone. Open '
                + 'Settings, then Privacy & security, then Microphone, and '
                + 'turn on both microphone access and "Let desktop apps '
                + 'access your microphone".';
        }
        return 'This computer is blocking access to the microphone. Grant '
            + 'WIMI microphone access in your system settings, then press '
            + 'Check again.';
    }

    _sttUnreadable(failure) {
        return 'WIMI could not read the speech status on this computer'
            + (failure ? ': ' + failure : '.');
    }

    /** " (about 190 MB)" for a size the pin table knows, else "". */
    _sttSizeSuffix(size) {
        const spec = this._sttModelSpec(size);
        return spec ? ' (about ' + Math.round(spec.megabytes) + ' MB)' : '';
    }

    _sttModelSpec(size) {
        const models = (this._sttSettings || {}).available_models || [];
        return models.find(m => m.size === size) || null;
    }

    /** What startRecording() would open, said the way a student reads it. */
    _sttChosenDeviceLabel(mic) {
        const devices = mic.devices || [];
        const stored = this.currentPreferences
            ? this.currentPreferences.stt_input_device_id : null;
        if (stored) {
            const match = devices.find(d => String(d.id) === String(stored));
            if (match) return match.label;
            // The stored microphone is gone. startRecording() falls back to
            // the default and says so through device_choice_honoured; saying
            // it here too is cheaper than finding out mid-sentence.
            const fallback = devices.find(d => d.is_default) || devices[0];
            return (fallback ? fallback.label : 'the system default')
                + ' -- the microphone you chose is not connected right now';
        }
        const preferred = devices.find(d => d.is_default) || devices[0];
        return preferred ? preferred.label : 'the system default';
    }

    // -- the two pickers ----------------------------------------------------

    /**
     * Rebuild the microphone list.
     *
     * A stored id the machine no longer offers is APPENDED rather than
     * dropped, following #49's rule for an unconfigured level name: the
     * control has to show what is stored, and silently painting "System
     * default" over a choice that is merely unplugged is a lie that survives
     * the next save.
     */
    renderSttDevices(status) {
        const select = document.getElementById('stt_input_device_id');
        if (!select) return;

        const devices = (status && status.mic && status.mic.devices) || [];
        const stored = this.currentPreferences
            ? this.currentPreferences.stt_input_device_id : null;
        const storedId = stored == null ? '' : String(stored);

        const options = ['<option value="">System default</option>'];
        devices.forEach(device => {
            options.push('<option value="' + WimiEscape.html(device.id) + '">'
                + WimiEscape.html(device.label)
                + (device.is_default ? ' (system default)' : '')
                + '</option>');
        });
        if (storedId && !devices.some(d => String(d.id) === storedId)) {
            options.push('<option value="' + WimiEscape.html(storedId) + '">'
                + 'The microphone you chose &mdash; not connected right now'
                + '</option>');
        }

        select.innerHTML = options.join('');
        select.value = storedId;
    }

    /** Rebuild the model list: what is offered, how big, what is already here. */
    renderSttModels(settings) {
        const select = document.getElementById('stt_model_size');
        if (!select) return;

        const models = (settings && settings.available_models) || [];
        const recommended = (settings && settings.default_model_size) || '';
        const stored = this.currentPreferences
            ? this.currentPreferences.stt_model_size : null;
        const storedSize = stored == null ? '' : String(stored);

        const options = ['<option value="">Recommended'
            + (recommended ? ' (' + WimiEscape.html(recommended) + ')' : '')
            + '</option>'];
        models.forEach(model => {
            const bits = [WimiEscape.html(model.size),
                Math.round(model.megabytes) + ' MB'];
            if (model.size === recommended) bits.push('recommended');
            bits.push(model.installed ? 'downloaded' : 'not downloaded');
            options.push('<option value="' + WimiEscape.html(model.size) + '">'
                + bits.join(' &middot; ') + '</option>');
        });
        if (storedSize && !models.some(m => m.size === storedSize)) {
            options.push('<option value="' + WimiEscape.html(storedSize) + '">'
                + WimiEscape.html(storedSize)
                + ' &middot; no longer offered</option>');
        }

        select.innerHTML = options.join('');
        select.value = storedSize;
    }

    /** The size the Download button would fetch: the picker, then the default. */
    _selectedSttModelSize() {
        const select = document.getElementById('stt_model_size');
        const picked = select ? String(select.value || '') : '';
        if (picked) return picked;
        return (this._sttSettings || {}).default_model_size || '';
    }

    /**
     * The line under the model picker, and the Download button's state.
     *
     * The status row above reports the model actually IN USE, which is the
     * saved one. This reports the SELECTED one. They differ for as long as a
     * change is unsaved, and saying so is the whole reason both exist.
     */
    renderSttModelNote() {
        const note = document.getElementById('sttModelSelectionNote');
        const button = document.getElementById('sttDownloadBtn');
        const size = this._selectedSttModelSize();
        const spec = this._sttModelSpec(size);
        const status = this._sttStatus || {};
        const inUse = status.model_size || '';
        const corrupt = size === inUse
            && ((status.model || {}).error || {}).kind === 'model_corrupt';

        const parts = [];
        if (!size) {
            parts.push('No model is offered on this computer.');
        } else if (!spec) {
            parts.push(WimiEscape.html(size) + ' is not one of the models '
                + 'this version of WIMI knows how to fetch.');
        } else if (corrupt) {
            parts.push('The ' + WimiEscape.html(size) + ' file here is damaged.');
        } else if (spec.installed) {
            parts.push(WimiEscape.html(size) + ' is on this computer ('
                + Math.round(spec.megabytes) + ' MB).');
        } else {
            parts.push(WimiEscape.html(size) + ' has not been downloaded yet: '
                + 'about ' + Math.round(spec.megabytes) + ' MB, once.');
        }

        const saved = this.originalPreferences
            ? this.originalPreferences.stt_model_size : null;
        const savedSize = saved == null ? '' : String(saved);
        const select = document.getElementById('stt_model_size');
        if (select && String(select.value || '') !== savedSize) {
            parts.push('Save to start using it.');
        }

        if (note) note.innerHTML = parts.join(' ');

        if (button) {
            const running = !!this._sttDownloadJobId;
            const have = !!(spec && spec.installed) && !corrupt;
            button.disabled = running || !spec || have;
            button.textContent = running
                ? 'Downloading…'
                : (have ? 'Already downloaded'
                        : (corrupt ? 'Download again' : 'Download'));
        }
    }

    // -- the download -------------------------------------------------------

    /**
     * Fetch the selected model, showing progress and offering a cancel.
     *
     * This drives start/poll/cancel by hand rather than calling
     * api.downloadSttModel(). Since #171 the composite *is* cancellable --
     * `pollModelDownload` returns `job_id` and the composite hands each poll
     * payload to `onProgress` -- so the job id is no longer the reason. What
     * is: `_sttDownloadJobId` is set the instant the start call resolves, so
     * the re-entry guard above and the Cancel button are both live before the
     * first poll rather than one round trip later; the progress bar is drawn
     * from `started.total_bytes` straight away instead of starting blank; and
     * a start that is refused ("Could not start the download") is reported
     * differently from a poll that stops answering ("Lost track of the
     * download"), which one `catch` around the composite could not separate.
     *
     * Changing size downloads the new model and leaves the old one where it
     * is, deliberately: a student who switches, dislikes it and switches back
     * should not pay for the download twice.
     */
    async startSttModelDownload() {
        if (this._sttDownloadJobId) return;
        const size = this._selectedSttModelSize();
        this._setSttDownloadError('');

        let started;
        try {
            started = await api.startModelDownload(size);
        } catch (e) {
            // A rejection here is the bridge refusing outright -- an unknown
            // size, no app data directory. Not a taxonomy error.
            this._setSttDownloadError('Could not start the download: ' + e.message);
            return;
        }

        this._sttDownloadJobId = started.job_id;
        this._setSttDownloadRunning(true);
        this._renderSttDownloadProgress({
            bytes: 0, total: started.total_bytes, size: started.size
        });

        for (;;) {
            let report;
            try {
                report = await api.pollModelDownload(this._sttDownloadJobId);
            } catch (e) {
                this._setSttDownloadRunning(false);
                this._setSttDownloadError('Lost track of the download: ' + e.message);
                await this.refreshSpeechToText();
                return;
            }

            if (report.state === 'running') {
                this._renderSttDownloadProgress(report);
                await new Promise(resolve => setTimeout(resolve, this.STT_POLL_MS));
                continue;
            }

            this._setSttDownloadRunning(false);

            if (report.state === 'done') {
                this.showToast(report.size + ' downloaded. Speech is ready to '
                    + 'use on this computer.', 'success');
            } else {
                // A named failure RESOLVES with state 'failed' and an error
                // object. It does not reject, so this branch is reached by
                // reading the payload and never by a catch.
                const error = report.error || {};
                if (error.kind === 'download_cancelled') {
                    this.showToast('Download canceled. Nothing was kept.', 'info');
                } else {
                    this._setSttDownloadError(
                        this._sttDownloadFailureText(error), error.retryable);
                }
            }

            await this.refreshSpeechToText();
            return;
        }
    }

    async cancelSttModelDownload() {
        const jobId = this._sttDownloadJobId;
        if (!jobId) return;
        try {
            await api.cancelModelDownload(jobId);
        } catch (e) {
            this._setSttDownloadError('Could not cancel the download: ' + e.message);
            return;
        }
        // Do not tear anything down here. The job reaches 'failed' with
        // download_cancelled a moment later and the poll loop above ends on
        // it, which is also what deletes the partial file.
    }

    _sttDownloadFailureText(error) {
        const detail = error.detail ? ' (' + error.detail + ')' : '';
        return 'The download did not finish' + detail + '.';
    }

    /**
     * Draw the progress bar.
     *
     * `total` MAY BE NULL -- a response without a Content-Length is legal, and
     * the bridge passes that through rather than inventing a number. When it
     * is null the track is hidden and only the byte count moves: a bar that
     * cannot know where it is must not draw a position.
     */
    _renderSttDownloadProgress(report) {
        const wrap = document.getElementById('sttDownloadProgress');
        const bar = document.getElementById('sttDownloadBar');
        const text = document.getElementById('sttDownloadText');
        if (!wrap || !bar || !text) return;

        const track = wrap.querySelector('.stt-progress-track');
        const bytes = Number(report.bytes || 0);
        const total = report.total;

        wrap.style.display = '';
        if (total) {
            const pct = Math.max(0, Math.min(100, (bytes / total) * 100));
            if (track) track.style.display = '';
            bar.style.width = pct.toFixed(1) + '%';
            text.textContent = this._sttMegabytes(bytes) + ' of '
                + this._sttMegabytes(total) + ' MB (' + Math.round(pct) + '%)';
        } else {
            if (track) track.style.display = 'none';
            bar.style.width = '0%';
            text.textContent = this._sttMegabytes(bytes) + ' MB so far. This '
                + 'download did not say how big it is, so there is no '
                + 'percentage to show.';
        }
    }

    _sttMegabytes(bytes) {
        return (Number(bytes || 0) / 1000000).toFixed(1);
    }

    _setSttDownloadRunning(running) {
        if (!running) this._sttDownloadJobId = null;
        const cancel = document.getElementById('sttCancelDownloadBtn');
        if (cancel) cancel.style.display = running ? '' : 'none';
        const progress = document.getElementById('sttDownloadProgress');
        if (progress && !running) progress.style.display = 'none';
        const select = document.getElementById('stt_model_size');
        if (select) select.disabled = running;
        this.renderSttModelNote();
    }

    /**
     * Show or clear the download problem line.
     *
     * `retryable` comes straight off the taxonomy. It is the answer to "is a
     * retry button honest here", and re-deriving it from the kind is how a
     * page ends up offering a retry that cannot work.
     */
    _setSttDownloadError(message, retryable) {
        const el = document.getElementById('sttDownloadError');
        if (!el) return;
        if (!message) {
            el.style.display = 'none';
            el.textContent = '';
            return;
        }
        el.style.display = '';
        el.textContent = retryable
            ? message + ' Press Download to try again.'
            : message;
    }

    // -- what is on disk, and getting rid of it -----------------------------

    /**
     * List the models actually downloaded here, each with a Remove.
     *
     * Changing size downloads the new model and leaves the old one alone, so
     * that a student who switches, dislikes it and switches back does not pay
     * twice. That decision is only tenable with an explicit way out, which is
     * this list -- 190 MB accumulating silently per change is not a feature.
     *
     * The whole group is hidden while nothing is installed. An empty list is
     * not information, and the way that would usually be written -- a CSS
     * `:empty` rule -- renders at zero pixels on QtWebEngine 6.10 once the
     * container gains its first child (#134, #136, #141).
     */
    renderSttInstalledModels(settings) {
        const group = document.getElementById('sttInstalledGroup');
        const list = document.getElementById('sttInstalledModels');
        if (!group || !list) return;

        const models = ((settings && settings.available_models) || [])
            .filter(model => model.installed);
        if (!models.length) {
            group.style.display = 'none';
            list.innerHTML = '';
            return;
        }

        const inUse = (this._sttStatus || {}).model_size || '';
        // No Remove against a build whose bridge cannot delete one. The list
        // is still worth showing: it says what is taking up the disk.
        const removable = typeof api.removeSttModel === 'function';
        group.style.display = '';
        list.innerHTML = models.map(model => {
            const bits = [WimiEscape.html(model.size),
                Math.round(model.megabytes) + ' MB'];
            if (model.size === inUse) bits.push('in use');
            return '<div class="stt-model-row">'
                + '<span class="stt-model-name">' + bits.join(' &middot; ') + '</span>'
                + (removable
                    ? '<button class="btn-cancel" data-stt-remove="'
                        + WimiEscape.html(model.size)
                        + '" data-testid="settings-stt-remove">Remove</button>'
                    : '')
                + '</div>';
        }).join('');
    }

    /**
     * Delete a downloaded model, after asking.
     *
     * Removing the model currently in use is allowed: reclaiming the disk is
     * a legitimate thing to want, and what follows is the first-run resting
     * state rather than a breakage. The confirmation says which of the two
     * the student is about to do.
     */
    async removeSttModel(size) {
        if (!size) return;
        const inUse = (this._sttStatus || {}).model_size || '';
        const warning = size === inUse
            ? '\n\nThis is the model speech is set to use, so speech will stop '
                + 'working until you download it again or choose another one.'
            : '';
        if (!confirm('Delete ' + size + ' from this computer?' + warning)) return;

        try {
            const result = await api.removeSttModel(size);
            this.showToast(result.removed
                ? size + ' deleted from this computer.'
                : size + ' was not on this computer.', 'success');
        } catch (e) {
            this.showToast('Could not delete ' + size + ': ' + e.message, 'error');
        }
        await this.refreshSpeechToText();
    }

    // -- permission ---------------------------------------------------------

    async requestSttPermission() {
        try {
            const result = await api.requestMicrophonePermission();
            if (result.pending) {
                this.showToast('WIMI asked for microphone access. The answer '
                    + 'has not come back yet -- press Check again in a '
                    + 'moment.', 'info');
            }
        } catch (e) {
            this.showToast('Could not ask for microphone access: ' + e.message,
                'error');
        }
        await this.refreshSpeechToText();
    }
}

// =========================================================================
// Instantiate
// =========================================================================

// Toasts are toast.js's (#417); this page keeps its single .settings-toast.
WimiToast.configure({ look: 'settings' });

const settingsPage = new SettingsPage();

// #984 Wave 5: what ai_screen.js asks before an assistant may move WIMI
// away from here. isDirty is the flag the beforeunload guard reads.
if (typeof AiScreen !== 'undefined') {
    AiScreen.register({
        route: 'settings',
        isReady: () => settingsPage.isPageReady === true,
        isDirty: () => !!settingsPage.isDirty
    });
}
