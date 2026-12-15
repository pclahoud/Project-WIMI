/**
 * Exam Setup Wizard
 * Multi-step wizard for creating exam contexts
 * 
 * Phase 7.2: Updated to support multi-dimensional exam type selection
 */

class ExamWizard {
    constructor() {
        // Step configuration based on exam type.
        // Step 'length' (Stage 4 of HIERARCHICAL_WEIGHT_ALLOCATION_REWORK.md
        // §3.2/§7.4) sits between hierarchy and weights — it captures the
        // exam-length triple that downstream stages consume for question-count
        // grounding and Hamilton allocation. Persisted via api.updateExamLength
        // after the exam context itself is created (handled in createNewExam).
        this.stepConfigs = {
            simple: {
                steps: ['type', 'template', 'info', 'hierarchy', 'length', 'weights', 'review'],
                stepIds: ['step-1', 'step-1-template', 'step-2', 'step-3', 'step-exam-length', 'step-4', 'step-5'],
                labels: ['Exam Type', 'Template', 'Exam Info', 'Hierarchy', 'Length', 'Weights', 'Review'],
                totalSteps: 7
            },
            multi_dimensional: {
                steps: ['type', 'template', 'info', 'dimensions', 'hierarchy', 'length', 'weights', 'review'],
                stepIds: ['step-1', 'step-1-template', 'step-2', 'step-3-dimensions', 'step-3', 'step-exam-length', 'step-4', 'step-5'],
                labels: ['Exam Type', 'Template', 'Exam Info', 'Dimensions', 'Hierarchy', 'Length', 'Weights', 'Review'],
                totalSteps: 8
            }
        };

        this.currentStep = 1;
        this.isEditMode = false;
        this.editExamId = null;

        // Did the exam being edited have axes when it was opened? true, false,
        // or null when that could not be read (loadExistingExam's fallback).
        // ONE field, read by three things that must agree: #444's Add
        // dimensions control (shown only on false), #605's first-axis prompt
        // (asked only on false) and #900's refusal to save an exam with axes
        // as Simple (only on true). null does none of them: an exam whose axes
        // could not be read is neither offered a first axis -- the list sent
        // would archive any axis it has -- nor refused, and it is saved with
        // `dimensions: null`, which leaves its axes alone.
        this.loadedWithAxes = null;

        // Template system properties
        this.templates = [];           // All loaded templates
        this.filteredTemplates = [];   // Templates filtered by exam type and search
        this.selectedTemplateId = null; // Currently selected template ID (null = scratch)
        this.templateCategoryFilter = 'all';
        this.templateSearchQuery = '';
        this.originalTemplateData = null; // Store original template data for reset functionality
        this.templateModified = false;    // Track if user has modified template data

        // The Subject Hierarchy step (#449). `levelIds` are the saved levels'
        // ids in order when editing an exam (null when they could not be
        // read, which locks the step rather than risk a rename against the
        // wrong level); `loadedLevelNames` is that list as it was opened, so
        // a save that renamed nothing sends nothing. `levelBaseCount` is how
        // many rows came from the template, the defaults or the saved exam.
        // A row added after it is simply taken out; a saved level (edit
        // mode, #1159 Wave 3, owner 2026-12-02: "Yes, same question") goes
        // into `removedLevels`, and when subjects are at it the step asks
        // which level they move to before it can be saved. `levelCounts`
        // is how many subjects (archived ones included) each saved level
        // has, in `levelIds`' order; `levelOrigin` is each saved id's place
        // when the step opened, so "Keep this level" can put it back.
        this.levelIds = [];
        this.loadedLevelNames = [];
        this.levelBaseCount = 5;
        this.levelCounts = [];
        this.levelOrigin = {};
        this.removedLevels = [];

        this.data = {
            examType: 'simple',  // 'simple' or 'multi_dimensional'
            examName: '',
            examDescription: '',
            examDate: '',
            examColor: '',        // '#rrggbb' or '' (#778 decision 9)
            notes: '',
            hierarchyLevels: ['System', 'Subsystem', 'Topic', 'Subtopic', 'Child'],
            dimensions: [],  // For multi-dimensional exams
            weightSettings: {
                precision: 1
            },
            // Stage 4: exam-length triple (HIERARCHICAL_WEIGHT_ALLOCATION_REWORK.md §3.2)
            // 'unknown' is the safe default — wizard skip-friendly and matches
            // the migration's column default.
            examLength: {
                kind: 'unknown',
                min: null,
                max: null,
                typical: null,
                note: ''
            },
            templateId: null,  // Track which template was used (for reference only)
            templateModified: false  // Track if template data has been modified
        };

        this.init();
    }
    
    get currentConfig() {
        return this.stepConfigs[this.data.examType];
    }
    
    get totalSteps() {
        return this.currentConfig.totalSteps;
    }
    
    async init() {
        // Check for edit mode
        const urlParams = new URLSearchParams(window.location.search);
        const editId = urlParams.get('edit');

        if (editId) {
            this.isEditMode = true;
            this.editExamId = parseInt(editId);
            this.updateUIForEditMode();
        }

        // Load templates (non-blocking - continues even if fails). The
        // template-card step can only show once the cards exist, so the tour
        // is re-started when they do (a no-op unless that view is showing).
        this.loadTemplates().then(() => this.startTour()).catch(err => {
            console.warn('Failed to load templates:', err);
        });

        // Setup event listeners
        this.setupEventListeners();

        // Initialize UI
        this.renderHierarchyLevels();
        this.updateProgressBar();

        // If editing, load existing data
        if (this.isEditMode) {
            await this.loadExistingExam();
        }

        // #831 Wave 4 (owner 2026-11-20): the exam's question banks, on the
        // Exam Information step. Not awaited: a slow read must not hold the
        // wizard, and until it has read, forSave() leaves the banks alone.
        if (typeof WizardBanks !== 'undefined') {
            this.banks = new WizardBanks();
            this.banks.init(this.isEditMode ? this.editExamId : null,
                () => this.data.examName || document.getElementById('exam-name').value || '')
                .catch(err => console.warn('Question banks did not load:', err));
        }

        // #1193 Wave 11 (owner, #1199): in edit mode, an assistant's change
        // to this exam is said, never drawn over what the student typed.
        if (this.isEditMode) this.listenForAssistantChanges();

        console.log(`Exam Wizard initialized (${this.isEditMode ? 'Edit' : 'Create'} mode)`);
        this.startTour();
    }

    /**
     * An assistant changed the exam open here (#1193 Wave 11; owner's answer
     * on #1199). The wizard is a form the student is filling in, so it is
     * never redrawn: it says what happened and that their changes here are
     * kept, the entry form's rule (#984 Wave 5). Edit mode only; a new exam
     * has nothing an assistant could change yet. The marks that concern it
     * are the exam's own (its fields, its levels list) and its levels'.
     */
    listenForAssistantChanges() {
        if (typeof AssistantRedraw === 'undefined') return;
        this.assistantRedraw = AssistantRedraw.watch({
            name: 'exam-wizard',
            kinds: ['exam', 'hierarchy_level'],
            redraw: (marks) => {
                const examId = Number(this.editExamId);
                const levels = new Set((this.levelIds || []).map(Number));
                const here = marks.some(m => (m.target_kind === 'exam'
                        && Number(m.target_id) === examId)
                    || (m.target_kind === 'hierarchy_level' && levels.has(Number(m.target_id))));
                if (here) this.showAssistantChangedNotice();
                return true;
            }
        });
    }

    showAssistantChangedNotice() {
        const region = document.getElementById('wizard-assistant-notice');
        if (!region) return;
        let notice = region.querySelector('.wizard-assistant-notice-text');
        if (!notice) {
            notice = document.createElement('p');
            notice.className = 'alert alert-info wizard-assistant-notice-text';
            notice.setAttribute('data-testid', 'wizard-assistant-notice-text');
            region.appendChild(notice);
        }
        notice.textContent = 'The assistant changed this exam while it was open here. '
            + 'Your changes here are kept. Save them, then open the exam again to see '
            + 'the assistant\'s.';
    }

    /**
     * The first-run tour (#430). Every wizard step is a `.wizard-step` in one
     * document, shown by updateUI(), so a tour step renders only on its own
     * wizard step: this is called on load and on every step change, and
     * tour.js rebuilds an open tour from what renders now. The wizard is not
     * page-gated, so there is no release to wait for. Behind a typeof check
     * and a try, so a broken tour cannot break the wizard.
     */
    startTour() {
        try {
            if (typeof WimiTour !== 'undefined') WimiTour.start('exam-wizard');
        } catch (e) {
            console.error('Tour failed to start:', e);
        }
    }
    
    updateUIForEditMode() {
        // Update page title
        document.title = 'Edit Exam - WIMI';
        
        // Update wizard header
        const headerTitle = document.querySelector('.wizard-header h1');
        if (headerTitle) {
            headerTitle.textContent = 'Edit Exam';
        }
        const headerSubtitle = document.querySelector('.wizard-header p');
        if (headerSubtitle) {
            headerSubtitle.textContent = 'Update your exam configuration and settings.';
        }
        
        // Update Create button text
        const btnCreate = document.getElementById('btn-create');
        if (btnCreate) {
            const btnText = btnCreate.querySelector('.btn-text');
            if (btnText) {
                btnText.textContent = 'Save Changes';
            }
        }
    }
    
    async loadExistingExam() {
        try {
            // Wait for API
            await api.ready();
            
            // Fetch exam data
            const exam = await api.getExamContext(this.editExamId);
            
            if (!exam) {
                throw new Error('Exam not found');
            }
            
            // Populate data object
            this.data.examName = exam.exam_name || '';
            this.data.examDescription = exam.exam_description || '';
            this.data.examDate = exam.exam_date || '';
            this.data.examColor = exam.color_hex || '';
            this.data.notes = exam.notes || '';
            
            // Determine exam type based on dimensions
            try {
                const { uses_dimensions } = await api.examUsesDimensions(this.editExamId);
                this.data.examType = uses_dimensions ? 'multi_dimensional' : 'simple';
                
                // Load existing dimensions if multi-dimensional
                if (uses_dimensions) {
                    const dimensions = await api.getDimensions(this.editExamId);
                    this.data.dimensions = dimensions.map(dim => ({
                        id: dim.id,
                        dbId: dim.id,  // Track the database ID for updates
                        name: dim.name,
                        description: dim.description || '',
                        isRequired: dim.is_required,
                        allowMultiple: dim.allow_multiple,
                        displayOrder: dim.display_order
                    }));
                    console.log('📊 Loaded dimensions:', this.data.dimensions);
                }
                this.loadedWithAxes = !!uses_dimensions;
            } catch (dimError) {
                console.warn('Could not check dimensions (may be legacy exam):', dimError);
                this.data.examType = 'simple';
                // Unknown, not "none": see the constructor. This keeps the
                // save at `dimensions: null`, and never `[]` (#900).
                this.loadedWithAxes = null;
            }
            
            // Populate hierarchy levels if available
            if (exam.hierarchy_levels && Array.isArray(exam.hierarchy_levels)) {
                this.data.hierarchyLevels = exam.hierarchy_levels;
            }
            // #449: the saved level definitions, with their ids, are what a
            // rename is written against. They are also what the tree editor
            // reads, so they win over the exam's own copy of the list. If
            // they cannot be read the step is shown locked, and the save
            // leaves the levels alone.
            try {
                const defs = await api.getHierarchyLevels(this.editExamId);
                if (Array.isArray(defs) && defs.length > 0) {
                    this.data.hierarchyLevels = defs.map(d => d.level_name);
                    this.levelIds = defs.map(d => d.id);
                    this.rememberSavedLevels(defs);
                } else {
                    this.levelIds = null;
                }
            } catch (levelError) {
                console.warn('Could not load hierarchy levels:', levelError);
                this.levelIds = null;
            }
            this.loadedLevelNames = [...this.data.hierarchyLevels];
            this.levelBaseCount = this.data.hierarchyLevels.length;
            
            // Populate weight settings
            this.data.weightSettings = {
                precision: exam.precision ?? 1
            };

            // Stage 4 — load the exam-length triple so the length step
            // pre-fills with the existing values when the user edits.
            try {
                const length = await api.getExamLength(this.editExamId);
                this.data.examLength = {
                    kind: (length && length.kind) || 'unknown',
                    min: length ? length.min : null,
                    max: length ? length.max : null,
                    typical: length ? length.typical : null,
                    note: (length && length.note) || ''
                };
            } catch (lengthError) {
                console.warn('Could not load exam length:', lengthError);
            }

            // Update form fields
            this.populateFormFields();

            // In edit mode, skip type selection and template selection.
            // Step 1 = type, Step 2 = template, Step 3 = info. A Simple exam
            // gains dimensions from a control on the info step instead (#444).
            this.currentStep = 3;
            this.updateAddDimensionsOffer();
            this.updateUI();

            console.log('Loaded existing exam data:', this.data);
            
        } catch (error) {
            console.error('Error loading exam:', error);
            alert(`Failed to load exam: ${error.message}`);
            this.goHome();
        }
    }
    
    populateFormFields() {
        // Step 2: Basic Info
        document.getElementById('exam-name').value = this.data.examName;
        document.getElementById('exam-description').value = this.data.examDescription;
        document.getElementById('exam-date').value = this.data.examDate;
        document.getElementById('exam-notes').value = this.data.notes;
        
        // Step 3: Hierarchy (re-render)
        this.renderHierarchyLevels();
        
        // Weight Settings: precision only. The balancing toggle and its
        // algorithm select are gone (#687): nothing redistributes a weight
        // except the tree editor's Rebalance siblings button (#447).

        // Update precision select
        const precisionSelect = document.getElementById('weight-precision-select');
        if (precisionSelect) {
            precisionSelect.dataset.value = this.data.weightSettings.precision;
            const precisionLabels = {
                0: 'Whole numbers (0)',
                1: 'One decimal (0.0)',
                2: 'Two decimals (0.00)'
            };
            const valueDisplay = precisionSelect.querySelector('.custom-select-value');
            if (valueDisplay) {
                valueDisplay.textContent = precisionLabels[this.data.weightSettings.precision];
            }
            // Update selected option
            precisionSelect.querySelectorAll('.custom-select-option').forEach(opt => {
                opt.classList.toggle('selected', opt.dataset.value === String(this.data.weightSettings.precision));
            });
        }
        
    }
    
    setupEventListeners() {
        // Navigation buttons
        document.getElementById('btn-next').addEventListener('click', () => this.nextStep());
        document.getElementById('btn-back').addEventListener('click', () => this.prevStep());
        document.getElementById('btn-create').addEventListener('click', () => this.createExam());
        
        // Cancel/Exit button
        document.getElementById('btn-cancel').addEventListener('click', () => this.confirmCancel());

        // #449: a deeper level goes on the end of the list.
        document.getElementById('btn-add-level')?.addEventListener('click', () => this.addHierarchyLevel());
        
        // Exam type selection (Step 1)
        this.setupExamTypeSelection();
        
        // Learn More modals
        this.setupLearnMoreModals();
        
        // Form validation on input with template modification tracking
        document.getElementById('exam-name').addEventListener('input', (e) => {
            this.data.examName = e.target.value.trim();
            this.validateCurrentStep();
            this.markTemplateModified();
        });

        document.getElementById('exam-description').addEventListener('input', (e) => {
            this.markTemplateModified();
        });

        document.getElementById('exam-date').addEventListener('change', (e) => {
            this.markTemplateModified();
        });

        document.getElementById('exam-notes').addEventListener('input', (e) => {
            this.markTemplateModified();
        });
        
        // Custom select dropdowns
        this.initCustomSelects();
        
        // Dimension management (for multi-dimensional exams)
        this.setupDimensionListeners();
        
        // Modal buttons
        document.getElementById('btn-continue').addEventListener('click', () => {
            this.goHome();
        });

        document.getElementById('btn-dismiss-error').addEventListener('click', () => {
            document.getElementById('error-modal').classList.add('hidden');
        });

        // #605 decision 5: after Keep them aside, the success screen offers
        // the place those subjects are listed.
        document.getElementById('btn-open-tree-editor')?.addEventListener('click', () => {
            window.location.href = `../tree_editor.html?exam_id=${encodeURIComponent(this.editExamId)}`;
        });

        // #444: give a Simple exam dimensions, from the info step.
        document.getElementById('btn-add-dimensions')?.addEventListener('click', () => {
            this.selectExamType('multi_dimensional');
            document.getElementById('btn-keep-simple')?.focus();
        });
        document.getElementById('btn-keep-simple')?.addEventListener('click', () => {
            this.selectExamType('simple');
            document.getElementById('btn-add-dimensions')?.focus();
        });

        // Template reset button
        const resetBtn = document.getElementById('btn-reset-template');
        if (resetBtn) {
            resetBtn.addEventListener('click', () => this.resetToTemplateDefaults());
        }

        // Stage 4: Exam-length step radio + numeric inputs.
        this.setupExamLengthListeners();
    }

    /**
     * Stage 4 — wire the exam-length step.
     * Radio change toggles the visible field group; numeric inputs
     * stream into ``this.data.examLength`` so saveStepData has the
     * canonical state when the user clicks Next.
     *
     * Stage 8 — the CAT radio also refreshes the planning-baseline
     * copy so the user sees the right typical/min/max values per
     * design §7.4.
     */
    setupExamLengthListeners() {
        const radios = document.querySelectorAll('input[name="exam-length-kind"]');
        radios.forEach(radio => {
            radio.addEventListener('change', (e) => {
                if (!e.target.checked) return;
                this.data.examLength.kind = e.target.value;
                this.updateExamLengthFieldVisibility();
                this.updatePlanningBaselineCopy();
                this.markTemplateModified();
            });
        });

        const wireNumeric = (id, key) => {
            const el = document.getElementById(id);
            if (!el) return;
            el.addEventListener('input', (e) => {
                const raw = e.target.value;
                this.data.examLength[key] = raw === '' ? null : parseInt(raw, 10);
                this.updatePlanningBaselineCopy();
                this.markTemplateModified();
            });
        };
        wireNumeric('exam-length-fixed-typical', 'typical');
        wireNumeric('exam-length-range-min', 'min');
        wireNumeric('exam-length-range-typical', 'typical');
        wireNumeric('exam-length-range-max', 'max');

        const noteEl = document.getElementById('exam-length-note');
        if (noteEl) {
            noteEl.addEventListener('input', (e) => {
                this.data.examLength.note = e.target.value;
                this.markTemplateModified();
            });
        }
    }

    /**
     * Show/hide the fixed vs range field groups based on the current kind.
     */
    updateExamLengthFieldVisibility() {
        const fixed = document.getElementById('exam-length-fields-fixed');
        const range = document.getElementById('exam-length-fields-range');
        const kind = this.data.examLength.kind;
        if (fixed) fixed.classList.toggle('hidden', kind !== 'fixed');
        if (range) range.classList.toggle('hidden', kind !== 'range');
    }

    /**
     * Stage 8 — refresh the CAT (Variable length) planning-baseline
     * help copy per design §7.4:
     *
     *   "Planning baseline: ~{typical} items (actual exam: {min}–{max}).
     *    Use this to budget your study allocation; the real exam ends
     *    when the algorithm reaches a confident decision."
     *
     * Visible only when the CAT radio is active (parent container
     * ``.exam-length-fields-range`` handles visibility via the
     * ``hidden`` class). Falls back to a generic message when the
     * typical/min/max inputs haven't been filled in yet, so the copy
     * isn't broken before the user finishes typing.
     */
    updatePlanningBaselineCopy() {
        const textEl = document.getElementById('exam-length-cat-planning-copy-text');
        if (!textEl) return;
        if (this.data.examLength.kind !== 'range') {
            // Not adaptive — nothing to render (the parent container
            // is hidden anyway, but we reset the text so a later
            // toggle starts from the static fallback).
            return;
        }
        const { typical, min, max } = this.data.examLength || {};
        if (
            typical === null || typical === undefined
            || min === null || min === undefined
            || max === null || max === undefined
        ) {
            textEl.textContent = (
                'Use the typical value to budget your study allocation; '
                + 'the real exam ends when the algorithm reaches a '
                + 'confident decision.'
            );
            return;
        }
        textEl.textContent = (
            `~${typical} items (actual exam: ${min}–${max}). `
            + 'Use this to budget your study allocation; the real exam '
            + 'ends when the algorithm reaches a confident decision.'
        );
    }

    /**
     * Push the current ``this.data.examLength`` state into the form
     * controls. Called when entering the length step (so a pre-fill
     * from a known exam name takes effect on render).
     */
    populateExamLengthFields() {
        const kind = this.data.examLength.kind || 'unknown';
        const radio = document.getElementById(`exam-length-kind-${kind}`);
        if (radio) radio.checked = true;

        const setVal = (id, val) => {
            const el = document.getElementById(id);
            if (!el) return;
            el.value = (val === null || val === undefined) ? '' : String(val);
        };
        if (kind === 'fixed') {
            setVal('exam-length-fixed-typical', this.data.examLength.typical);
        } else if (kind === 'range') {
            setVal('exam-length-range-min', this.data.examLength.min);
            setVal('exam-length-range-typical', this.data.examLength.typical);
            setVal('exam-length-range-max', this.data.examLength.max);
        }
        setVal('exam-length-note', this.data.examLength.note || '');

        const errEl = document.getElementById('exam-length-error');
        if (errEl) errEl.classList.add('hidden');

        this.updateExamLengthFieldVisibility();
        // Stage 8 — refresh the CAT planning baseline copy so a
        // pre-filled NCLEX context (e.g. typical=100, min=85,
        // max=150) renders the design §7.4 message immediately.
        this.updatePlanningBaselineCopy();
    }

    /**
     * Pre-fill the length step from the bridge's known-exam-length
     * lookup. Called when the user enters the length step so a typed
     * exam name (e.g. "USMLE Step 1") auto-populates 280/280/280.
     * Only writes when the user hasn't already set a kind.
     */
    async prefillExamLengthFromName() {
        if (this.data.examLength.kind && this.data.examLength.kind !== 'unknown') {
            return;  // user already chose; don't clobber
        }
        if (!this.data.examName || !this.data.examName.trim()) {
            return;
        }
        try {
            const result = await api.getKnownExamLength(this.data.examName);
            if (result && result.found) {
                this.data.examLength = {
                    kind: result.kind,
                    min: result.min ?? null,
                    max: result.max ?? null,
                    typical: result.typical ?? null,
                    note: result.note || ''
                };
                this.populateExamLengthFields();
            }
        } catch (err) {
            console.warn('prefillExamLengthFromName failed:', err);
        }
    }
    
    setupExamTypeSelection() {
        const cards = document.querySelectorAll('.exam-type-card');
        
        cards.forEach(card => {
            card.addEventListener('click', (e) => {
                // Don't trigger if clicking on learn more button
                if (e.target.closest('.btn-learn-more')) return;
                
                const type = card.dataset.type;
                this.selectExamType(type);
            });
        });
    }
    
    selectExamType(type) {
        // #900, option C: an exam with axes cannot be switched back to
        // Simple. Nothing a student can click reaches this in edit mode, and
        // updateExam() refuses the save regardless; this keeps the wizard from
        // drawing a state it would then refuse.
        if (type === 'simple' && this.isEditMode && this.loadedWithAxes === true) {
            return;
        }
        // Back to Simple before saving (#444's Keep it Simple): the axes
        // drafted on this visit were never saved, and an exam that loaded with
        // no axes has no saved one, so the list goes with the choice.
        if (type === 'simple' && this.isEditMode && this.loadedWithAxes === false) {
            this.data.dimensions = [];
        }

        // Update data
        this.data.examType = type;
        
        // Update radio buttons
        document.getElementById('type-simple').checked = (type === 'simple');
        document.getElementById('type-multi').checked = (type === 'multi_dimensional');
        
        // Update card visual state
        document.querySelectorAll('.exam-type-card').forEach(card => {
            card.classList.toggle('selected', card.dataset.type === type);
        });
        
        // Update progress bar to reflect new step count
        this.updateProgressBar();
        this.updateAddDimensionsOffer();

        console.log(`📋 Exam type selected: ${type}`);
    }

    /**
     * #444: the info step's Add dimensions control. Present only when editing
     * an exam that loaded with no axes -- absent on an exam with axes (it
     * cannot go back to Simple, #900) and on one whose axes could not be read.
     * Once pressed it says what happens next and offers the way back, which
     * is safe until Save because nothing has been written.
     */
    updateAddDimensionsOffer() {
        const offer = document.getElementById('add-dimensions-offer');
        if (!offer) return;
        const offered = this.isEditMode && this.loadedWithAxes === false;
        offer.classList.toggle('hidden', !offered);
        const chosen = this.data.examType === 'multi_dimensional';
        document.getElementById('btn-add-dimensions')?.classList.toggle('hidden', chosen);
        document.getElementById('add-dimensions-added')?.classList.toggle('hidden', !chosen);
    }
    
    setupLearnMoreModals() {
        // Learn More buttons
        document.querySelectorAll('.btn-learn-more').forEach(btn => {
            btn.addEventListener('click', (e) => {
                e.stopPropagation(); // Prevent card selection
                const type = btn.dataset.type;
                const modalId = type === 'simple' ? 'modal-learn-simple' : 'modal-learn-multi';
                document.getElementById(modalId).classList.remove('hidden');
            });
        });
        
        // Close modal buttons
        document.querySelectorAll('.modal-close[data-dismiss="modal"]').forEach(btn => {
            btn.addEventListener('click', () => {
                btn.closest('.modal-backdrop').classList.add('hidden');
            });
        });
        
        // Close on backdrop click
        document.querySelectorAll('.learn-more-modal').forEach(modal => {
            modal.addEventListener('click', (e) => {
                if (e.target === modal) {
                    modal.classList.add('hidden');
                }
            });
        });
    }
    
    setupDimensionListeners() {
        // Add dimension button
        const btnAdd = document.getElementById('btn-add-dimension');
        if (btnAdd) {
            btnAdd.addEventListener('click', () => this.addDimension());
        }
    }

    // =========================================================================
    // Template System (Phase 7.2 Stage 2.4)
    // =========================================================================

    /**
     * Load templates from JSON file
     */
    async loadTemplates() {
        try {
            const response = await fetch('../../data/exam_templates.json');
            if (!response.ok) {
                throw new Error(`HTTP ${response.status}: ${response.statusText}`);
            }

            const data = await response.json();
            this.templates = data.templates || [];

            console.log(`Loaded ${this.templates.length} exam templates`);

            // Setup template UI event listeners after templates are loaded
            this.setupTemplateListeners();

            // If we're already on the template step, render it
            if (this.getCurrentStepType() === 'template') {
                this.displayTemplates(this.data.examType);
            }

            return this.templates;
        } catch (error) {
            console.error('Error loading templates:', error);
            this.templates = [];
            return [];
        }
    }

    /**
     * Setup event listeners for template selection UI
     */
    setupTemplateListeners() {
        // Start from scratch option
        const scratchOption = document.getElementById('template-scratch');
        if (scratchOption) {
            scratchOption.addEventListener('click', () => {
                this.selectTemplate(null);
            });
        }

        // Search input
        const searchInput = document.getElementById('template-search-input');
        if (searchInput) {
            searchInput.addEventListener('input', (e) => {
                this.templateSearchQuery = e.target.value.trim().toLowerCase();
                this.filterAndDisplayTemplates();
            });
        }

        // Category filter buttons
        const categoryFilters = document.getElementById('template-category-filters');
        if (categoryFilters) {
            categoryFilters.addEventListener('click', (e) => {
                const btn = e.target.closest('.category-filter-btn');
                if (btn) {
                    // Update active state
                    categoryFilters.querySelectorAll('.category-filter-btn').forEach(b => {
                        b.classList.remove('active');
                    });
                    btn.classList.add('active');

                    // Update filter and re-render
                    this.templateCategoryFilter = btn.dataset.category;
                    this.filterAndDisplayTemplates();
                }
            });
        }
    }

    /**
     * Display templates filtered by exam type
     * @param {string} examType - 'simple' or 'multi_dimensional'
     */
    displayTemplates(examType) {
        // Reset selection to scratch when displaying templates
        this.selectedTemplateId = null;
        this.data.templateId = null;

        // Reset filters
        this.templateSearchQuery = '';
        this.templateCategoryFilter = 'all';

        // Clear search input
        const searchInput = document.getElementById('template-search-input');
        if (searchInput) {
            searchInput.value = '';
        }

        // Reset category filter buttons
        const categoryFilters = document.getElementById('template-category-filters');
        if (categoryFilters) {
            categoryFilters.querySelectorAll('.category-filter-btn').forEach(btn => {
                btn.classList.toggle('active', btn.dataset.category === 'all');
            });
        }

        // Update scratch option selection state
        this.updateScratchOptionState(true);

        // Filter and display
        this.filterAndDisplayTemplates();
    }

    /**
     * Filter templates based on current exam type, category, and search query
     */
    filterAndDisplayTemplates() {
        const examType = this.data.examType;

        // Filter templates
        this.filteredTemplates = this.templates.filter(template => {
            // Must match exam type
            if (template.examType !== examType) {
                return false;
            }

            // Must match category filter
            if (this.templateCategoryFilter !== 'all' &&
                template.category !== this.templateCategoryFilter) {
                return false;
            }

            // Must match search query (search in name, description, and tags)
            if (this.templateSearchQuery) {
                const searchableText = [
                    template.name,
                    template.description,
                    ...(template.tags || []),
                    ...(template.targetUsers || [])
                ].join(' ').toLowerCase();

                if (!searchableText.includes(this.templateSearchQuery)) {
                    return false;
                }
            }

            return true;
        });

        // Sort by popularity (descending)
        this.filteredTemplates.sort((a, b) => (b.popularity || 0) - (a.popularity || 0));

        // Render template cards
        this.renderTemplateCards();
    }

    /**
     * Render template cards in the grid
     */
    renderTemplateCards() {
        const container = document.getElementById('template-cards-grid');
        const noResults = document.getElementById('template-no-results');

        if (!container) return;

        // Show/hide no results message
        if (this.filteredTemplates.length === 0) {
            container.innerHTML = '';
            if (noResults) noResults.classList.remove('hidden');
            return;
        }

        if (noResults) noResults.classList.add('hidden');

        // Generate template cards HTML
        container.innerHTML = this.filteredTemplates.map(template => {
            const isSelected = this.selectedTemplateId === template.id;
            const categoryLabel = this.getCategoryLabel(template.category);
            const categoryClass = `category-${template.category}`;
            const targetUsersHtml = template.targetUsers
                ? `<div class="template-target-users">${template.targetUsers.join(' | ')}</div>`
                : '';

            // Generate dimension preview for multi-dimensional templates
            let dimensionPreviewHtml = '';
            if (template.examType === 'multi_dimensional' && template.dimensions) {
                dimensionPreviewHtml = `
                    <div class="template-dimensions-preview">
                        ${template.dimensions.slice(0, 3).map(d =>
                            `<span class="template-dimension-badge">${WimiEscape.html(d.name)}</span>`
                        ).join('')}
                        ${template.dimensions.length > 3 ? `<span class="template-dimension-more">+${template.dimensions.length - 3} more</span>` : ''}
                    </div>
                `;
            }

            return `
                <div class="template-card ${isSelected ? 'selected' : ''}"
                     data-template-id="${template.id}"
                     data-testid="wizard-step1-template-card-${WimiEscape.html(template.id)}" data-tour-anchor="template-card">
                    <div class="template-card-header">
                        <span class="template-category-badge ${categoryClass}">${categoryLabel}</span>
                        ${template.popularity >= 4 ? '<span class="template-popular-badge">Popular</span>' : ''}
                    </div>
                    <div class="template-card-body">
                        <h3 class="template-name">${WimiEscape.html(template.name)}</h3>
                        <p class="template-description">${WimiEscape.html(template.description)}</p>
                        ${dimensionPreviewHtml}
                        ${targetUsersHtml}
                    </div>
                    <div class="template-card-footer">
                        <div class="template-radio">
                            <input type="radio" name="template-selection"
                                   value="${template.id}" ${isSelected ? 'checked' : ''}>
                        </div>
                    </div>
                </div>
            `;
        }).join('');

        // Attach click listeners to template cards
        container.querySelectorAll('.template-card').forEach(card => {
            card.addEventListener('click', () => {
                const templateId = card.dataset.templateId;
                this.selectTemplate(templateId);
            });
        });
    }

    /**
     * Select a template (or null for "start from scratch")
     * @param {string|null} templateId - Template ID or null for scratch
     */
    selectTemplate(templateId) {
        this.selectedTemplateId = templateId;
        this.data.templateId = templateId;

        // Update scratch option visual state
        this.updateScratchOptionState(templateId === null);

        // Update template cards visual state
        document.querySelectorAll('.template-card').forEach(card => {
            const isSelected = card.dataset.templateId === templateId;
            card.classList.toggle('selected', isSelected);

            // Update radio button
            const radio = card.querySelector('input[type="radio"]');
            if (radio) {
                radio.checked = isSelected;
            }
        });

        // Update scratch option radio
        const scratchRadio = document.querySelector('#template-scratch input[type="radio"]');
        if (scratchRadio) {
            scratchRadio.checked = (templateId === null);
        }

        // Apply template data or clear for scratch
        if (templateId) {
            const template = this.templates.find(t => t.id === templateId);
            if (template) {
                this.applyTemplate(template);
                console.log(`Template selected and applied: ${template.name}`);
            } else {
                console.warn(`Template not found: ${templateId}`);
            }
        } else {
            this.clearTemplateData();
            console.log('Starting from scratch (no template)');
        }
    }

    /**
     * Apply template data to populate wizard fields
     * @param {Object} template - The template object to apply
     */
    applyTemplate(template) {
        // Store original template data for reset functionality (deep copy)
        this.originalTemplateData = JSON.parse(JSON.stringify(template));
        this.templateModified = false;
        this.data.templateModified = false;

        // Set exam type based on template
        if (template.examType) {
            this.data.examType = template.examType;
            // Update UI for exam type selection
            document.getElementById('type-simple').checked = (template.examType === 'simple');
            document.getElementById('type-multi').checked = (template.examType === 'multi_dimensional');
            document.querySelectorAll('.exam-type-card').forEach(card => {
                card.classList.toggle('selected', card.dataset.type === template.examType);
            });
        }

        // Populate suggested exam name and description
        if (template.suggestedName) {
            this.data.examName = template.suggestedName;
        }
        if (template.suggestedDescription) {
            this.data.examDescription = template.suggestedDescription;
        }

        // Populate dimensions for multi-dimensional templates
        if (template.examType === 'multi_dimensional' && template.dimensions && template.dimensions.length > 0) {
            this.data.dimensions = template.dimensions.map((dim, index) => ({
                id: Date.now() + index,  // Temporary ID for UI purposes
                name: dim.name || '',
                description: dim.description || '',
                isRequired: dim.isRequired !== undefined ? dim.isRequired : true,
                allowMultiple: dim.allowMultiple !== undefined ? dim.allowMultiple : false,
                displayOrder: dim.displayOrder || (index + 1),
                fromTemplate: true  // Mark as template-provided for visual indication
            }));
            console.log(`Populated ${this.data.dimensions.length} dimensions from template`);
        }

        // Populate hierarchy levels from template, or use defaults if not provided
        if (template.hierarchyLevels && Array.isArray(template.hierarchyLevels) && template.hierarchyLevels.length > 0) {
            this.data.hierarchyLevels = [...template.hierarchyLevels];
            this.levelBaseCount = this.data.hierarchyLevels.length;
            console.log(`Hierarchy levels set from template: ${this.data.hierarchyLevels.join(' > ')}`);
        } else {
            // Use defaults if template doesn't have hierarchy levels
            this.data.hierarchyLevels = ['System', 'Subsystem', 'Topic', 'Subtopic', 'Child'];
            this.levelBaseCount = this.data.hierarchyLevels.length;
            console.log('Using default hierarchy levels (template had none)');
        }

        // Populate weight settings from template, or use defaults if not provided
        if (template.weightSettings) {
            this.data.weightSettings = {
                precision: template.weightSettings.precision !== undefined
                    ? template.weightSettings.precision : 1
            };
            console.log(`Weight settings set from template:`, this.data.weightSettings);
        } else {
            // Use defaults if template doesn't have weight settings
            this.data.weightSettings = {
                precision: 1
            };
            console.log('Using default weight settings (template had none)');
        }

        // Update progress bar to reflect exam type (step count may change)
        this.updateProgressBar();

        // Update modification indicator (shows "Using template defaults")
        this.updateTemplateModificationIndicator();
    }

    /**
     * Mark that the user has modified template data
     * Called when any field that was pre-populated by template is changed
     */
    markTemplateModified() {
        // Only mark as modified if we have a template selected
        if (this.selectedTemplateId && !this.templateModified) {
            this.templateModified = true;
            this.data.templateModified = true;
            console.log('Template data has been modified by user');

            // Update UI to show modification indicator
            this.updateTemplateModificationIndicator();
        }
    }

    /**
     * Update the UI to show whether template data has been modified
     */
    updateTemplateModificationIndicator() {
        const statusBar = document.getElementById('template-status-bar');
        const indicator = document.getElementById('template-modification-indicator');
        const resetBtn = document.getElementById('btn-reset-template');

        // Show/hide the entire status bar based on template selection
        if (statusBar) {
            if (this.selectedTemplateId) {
                statusBar.style.display = 'flex';
            } else {
                statusBar.style.display = 'none';
            }
        }

        if (indicator) {
            if (this.templateModified && this.selectedTemplateId) {
                indicator.classList.remove('hidden');
                indicator.textContent = 'Modified from template';
                indicator.classList.add('modified');
                indicator.classList.remove('default');
            } else if (this.selectedTemplateId) {
                indicator.classList.remove('hidden');
                indicator.textContent = 'Using template defaults';
                indicator.classList.add('default');
                indicator.classList.remove('modified');
            } else {
                indicator.classList.add('hidden');
            }
        }

        // Show/hide reset button
        if (resetBtn) {
            if (this.templateModified && this.selectedTemplateId) {
                resetBtn.classList.remove('hidden');
            } else {
                resetBtn.classList.add('hidden');
            }
        }
    }

    /**
     * Reset all data to the original template defaults
     */
    resetToTemplateDefaults() {
        if (!this.originalTemplateData || !this.selectedTemplateId) {
            console.warn('No template data to reset to');
            return;
        }

        const confirmed = confirm(
            'Reset to template defaults?\n\n' +
            'This will undo all changes you\'ve made to the pre-filled data.'
        );

        if (!confirmed) {
            return;
        }

        // Re-apply the original template
        this.applyTemplate(this.originalTemplateData);

        // Update current form fields if we're on a relevant step
        const currentStepType = this.getCurrentStepType();

        if (currentStepType === 'info') {
            this.populateInfoFormFields();
        } else if (currentStepType === 'dimensions') {
            this.renderDimensions();
        } else if (currentStepType === 'hierarchy') {
            this.renderHierarchyLevels();
        } else if (currentStepType === 'weights') {
            this.populateWeightSettingsUI();
        }

        console.log('Reset to template defaults:', this.originalTemplateData.name);
    }

    /**
     * Clear template-populated data (for "start from scratch" option)
     */
    clearTemplateData() {
        // Clear exam info (but keep exam type - user already selected it in step 1)
        this.data.examName = '';
        this.data.examDescription = '';

        // Clear dimensions
        this.data.dimensions = [];

        // Reset hierarchy levels to default
        this.data.hierarchyLevels = ['System', 'Subsystem', 'Topic', 'Subtopic', 'Child'];
        this.levelBaseCount = this.data.hierarchyLevels.length;

        // Reset weight settings to default
        this.data.weightSettings = {
            precision: 1
        };

        // Clear template tracking state
        this.originalTemplateData = null;
        this.templateModified = false;
        this.data.templateModified = false;

        // Update modification indicator (hide it since no template)
        this.updateTemplateModificationIndicator();

        console.log('Cleared template data - starting from scratch');
    }

    /**
     * Update the visual state of the "start from scratch" option
     * @param {boolean} isSelected - Whether scratch is selected
     */
    updateScratchOptionState(isSelected) {
        const scratchOption = document.getElementById('template-scratch');
        if (scratchOption) {
            scratchOption.classList.toggle('selected', isSelected);
        }
    }

    /**
     * Get display label for a category
     * @param {string} category - Category identifier
     * @returns {string} Display label
     */
    getCategoryLabel(category) {
        const labels = {
            'medical': 'Medical',
            'graduate': 'Graduate',
            'undergraduate': 'Undergraduate',
            'professional': 'Professional',
            'other': 'Other'
        };
        return labels[category] || category;
    }

    /**
     * Get the currently selected template object
     * @returns {Object|null} Template object or null if starting from scratch
     */
    getSelectedTemplate() {
        if (!this.selectedTemplateId) return null;
        return this.templates.find(t => t.id === this.selectedTemplateId) || null;
    }
    
    // =========================================================================
    // Dimension Management (Phase 7.2 Stage 2.2)
    // =========================================================================
    
    addDimension() {
        // The step opens with one empty card already drawn (renderDimensions
        // seeds it), so pressing Add Dimension on arrival used to leave a
        // second blank card and an alert on Next: "Please enter a name for
        // Dimension 2" (#605 Wave 0). An unsaved card with no name is already
        // the card Add Dimension would make, so the press goes there instead.
        const blank = this.data.dimensions.findIndex(d => !d.dbId && !(d.name || '').trim());
        if (blank !== -1) {
            document.querySelectorAll('.dimension-name')[blank]?.focus();
            return;
        }
        const newDimension = {
            id: Date.now(), // Temporary ID for UI purposes
            name: '',
            description: '',
            isRequired: true,
            allowMultiple: false,
            displayOrder: this.data.dimensions.length + 1,
            fromTemplate: false  // New dimension, not from template
        };

        this.data.dimensions.push(newDimension);
        this.renderDimensions();

        // Mark as modified since user added a new dimension
        this.markTemplateModified();

        // Focus the new dimension's name input
        setTimeout(() => {
            const inputs = document.querySelectorAll('.dimension-name');
            const lastInput = inputs[inputs.length - 1];
            if (lastInput) lastInput.focus();
        }, 50);
    }
    
    updateDimension(index, field, value) {
        if (this.data.dimensions[index]) {
            this.data.dimensions[index][field] = value;
        }
    }
    
    // Removing an axis that EXISTS in the database archives it and every
    // subject tree in it when the wizard is saved -- api.deleteDimension ->
    // archive_dimension -> delete_subject_subtree per root, #210's whole
    // cascade. The student was told nothing (#486). The only confirm() here
    // short-circuited on `length > 1` and the button is disabled at <= 1, so
    // in practice nothing was ever asked.
    //
    // An axis with no dbId was added in this wizard session and is in no
    // database, so there is nothing to archive and nothing to confirm.
    // Asking there would be the inverse lie.
    async deleteDimension(index) {
        const dim = this.data.dimensions[index];
        if (!dim) return false;

        if (dim.dbId) {
            const confirmed = await this.confirmDimensionRemoval(dim);
            if (!confirmed) return false;
        }
        this.removeDimensionAt(index);
        return true;
    }

    removeDimensionAt(index) {
        this.data.dimensions.splice(index, 1);
        // Update display orders
        this.data.dimensions.forEach((dim, i) => {
            dim.displayOrder = i + 1;
        });
        this.renderDimensions();
    }

    // Resolves true if the student confirms. The counts come from
    // getDimensionDeletePreview, the slot #210 wrote for exactly this and
    // that had no caller until now; a failure to read them does NOT skip the
    // confirmation -- it asks without the numbers, because the action is
    // destructive either way and silence is the thing being fixed.
    async confirmDimensionRemoval(dim) {
        let preview = null;
        try {
            preview = await api.getDimensionDeletePreview(dim.dbId);
        } catch (error) {
            console.warn('Could not read the dimension delete preview:', error);
        }

        const name = (preview && preview.dimension_name) || dim.name || 'this dimension';
        const subjects = preview ? (preview.subject_count || 0) : null;
        const entries = preview ? (preview.entry_count || 0) : null;

        const messageEl = document.getElementById('remove-dimension-message');
        if (messageEl) {
            messageEl.textContent = this.dimensionRemovalMessage(name, subjects, entries);
        }

        const overlay = document.getElementById('remove-dimension-modal');
        const yes = document.getElementById('btn-confirm-remove-dimension');
        const no = document.getElementById('btn-cancel-remove-dimension');
        if (!overlay || !yes || !no) return true;  // never block on missing markup

        overlay.classList.remove('hidden');
        return new Promise((resolve) => {
            const finish = (answer) => {
                overlay.classList.add('hidden');
                yes.removeEventListener('click', onYes);
                no.removeEventListener('click', onNo);
                resolve(answer);
            };
            const onYes = () => finish(true);
            const onNo = () => finish(false);
            yes.addEventListener('click', onYes);
            no.addEventListener('click', onNo);
            no.focus();
        });
    }

    // Says what goes, when it happens, and that it can be undone. "When you
    // save" is load-bearing: the archive runs in saveDimensions, not here, so
    // a sentence in the present tense would be wrong about both the timing
    // and what Cancel still gets you.
    dimensionRemovalMessage(name, subjects, entries) {
        const counted = subjects === null
            ? `Its subjects will be archived with it.`
            : subjects === 0
                ? `It has no subjects in it.`
                : `${subjects} ${subjects === 1 ? 'subject' : 'subjects'} in it will be archived too` +
                  (entries ? `, carrying ${entries} ${entries === 1 ? 'entry' : 'entries'}` : '') + '.';
        return `${name} is part of this exam. ${counted} `
            + 'Nothing happens until you save the wizard, and you can undo it '
            + 'afterwards from Archived subjects at the foot of the tree editor.';
    }
    
    renderDimensions() {
        const container = document.getElementById('dimensions-list');
        if (!container) return;

        // Initialize with one dimension if empty
        if (this.data.dimensions.length === 0) {
            this.data.dimensions.push({
                id: Date.now(),
                name: '',
                description: '',
                isRequired: true,
                allowMultiple: false,
                displayOrder: 1
            });
        }

        container.innerHTML = this.data.dimensions.map((dim, index) => {
            // Show template badge if dimension came from template
            const templateBadge = dim.fromTemplate
                ? '<span class="template-source-badge" title="Pre-filled from template">From template</span>'
                : '';

            // NOTE: testids use the array index for now. TODO (per UI_AUDIT.md):
            // switch to a stable identifier (e.g. dim.dbId or a UUID) once
            // dimensions get UUIDs at create-time so tests don't break on
            // reorder/delete-and-re-add.
            return `
                <div class="dimension-card ${dim.fromTemplate ? 'from-template' : ''}"
                     data-dimension-index="${index}"
                     data-testid="wizard-step3-dimension-${index}"
                     draggable="true">
                    <div class="dimension-header">
                        <span class="drag-handle" title="Drag to reorder">⋮⋮</span>
                        <span class="dimension-number">Dimension ${index + 1}</span>
                        ${templateBadge}
                        <button type="button" class="btn-delete-dimension"
                                data-testid="wizard-step3-dimension-${index}-delete-button"
                                title="Delete dimension"
                                ${this.data.dimensions.length <= 1 ? 'disabled' : ''}>
                            ✕
                        </button>
                    </div>
                    <div class="dimension-body">
                        <div class="form-group">
                            <label>Name <span class="required">*</span></label>
                            <input type="text" class="dimension-name"
                                   data-testid="wizard-step3-dimension-${index}-name-input"
                                   placeholder="e.g., Site of Care"
                                   value="${WimiEscape.html(dim.name)}"
                                   required>
                        </div>
                        <div class="form-group">
                            <label>Description <span class="optional">(optional)</span></label>
                            <input type="text" class="dimension-description"
                                   data-testid="wizard-step3-dimension-${index}-description-input"
                                   placeholder="e.g., Where the patient encounter occurs"
                                   value="${WimiEscape.html(dim.description || '')}">
                        </div>
                        <div class="form-row dimension-options">
                            <label class="checkbox-label">
                                <input type="checkbox" class="dimension-required"
                                       data-testid="wizard-step3-dimension-${index}-required-checkbox"
                                       ${dim.isRequired ? 'checked' : ''}>
                                Required
                            </label>
                            <label class="checkbox-label">
                                <input type="checkbox" class="dimension-allow-multiple"
                                       data-testid="wizard-step3-dimension-${index}-allow-multiple-checkbox"
                                       ${dim.allowMultiple ? 'checked' : ''}>
                                Allow multiple selections
                            </label>
                        </div>
                    </div>
                </div>
            `;
        }).join('');

        // Re-attach event listeners
        this.attachDimensionListeners();
    }
    
    attachDimensionListeners() {
        const container = document.getElementById('dimensions-list');
        if (!container) return;

        // Name inputs
        container.querySelectorAll('.dimension-name').forEach((input, index) => {
            input.addEventListener('input', (e) => {
                this.updateDimension(index, 'name', e.target.value.trim());
                this.markTemplateModified();
            });
        });

        // Description inputs
        container.querySelectorAll('.dimension-description').forEach((input, index) => {
            input.addEventListener('input', (e) => {
                this.updateDimension(index, 'description', e.target.value.trim());
                this.markTemplateModified();
            });
        });

        // Required checkboxes
        container.querySelectorAll('.dimension-required').forEach((checkbox, index) => {
            checkbox.addEventListener('change', (e) => {
                this.updateDimension(index, 'isRequired', e.target.checked);
                this.markTemplateModified();
            });
        });

        // Allow multiple checkboxes
        container.querySelectorAll('.dimension-allow-multiple').forEach((checkbox, index) => {
            checkbox.addEventListener('change', (e) => {
                this.updateDimension(index, 'allowMultiple', e.target.checked);
                this.markTemplateModified();
            });
        });

        // Delete buttons
        container.querySelectorAll('.btn-delete-dimension').forEach((btn, index) => {
            btn.addEventListener('click', async () => {
                // Awaited, because deleteDimension now asks first (#486).
                // Marking the template modified before the answer would
                // record a change the student declined.
                if (await this.deleteDimension(index)) {
                    this.markTemplateModified();
                }
            });
        });

        // Setup drag and drop for reordering
        this.setupDimensionDragDrop();
    }
    
    setupDimensionDragDrop() {
        const container = document.getElementById('dimensions-list');
        if (!container) return;
        
        const cards = container.querySelectorAll('.dimension-card');
        let draggedItem = null;
        
        cards.forEach(card => {
            card.addEventListener('dragstart', (e) => {
                draggedItem = card;
                card.classList.add('dragging');
                e.dataTransfer.effectAllowed = 'move';
            });
            
            card.addEventListener('dragend', () => {
                card.classList.remove('dragging');
                draggedItem = null;

                // Update dimension order based on DOM order
                const newOrder = [...container.querySelectorAll('.dimension-card')].map(
                    (c, i) => parseInt(c.dataset.dimensionIndex)
                );

                // Check if order actually changed
                const orderChanged = newOrder.some((oldIdx, newIdx) => oldIdx !== newIdx);

                // Reorder dimensions array
                const reordered = newOrder.map(oldIndex => this.data.dimensions[oldIndex]);
                reordered.forEach((dim, i) => dim.displayOrder = i + 1);
                this.data.dimensions = reordered;

                // Mark as modified if order changed
                if (orderChanged) {
                    this.markTemplateModified();
                }

                // Re-render with new order
                this.renderDimensions();
            });
            
            card.addEventListener('dragover', (e) => {
                e.preventDefault();
                e.dataTransfer.dropEffect = 'move';
                
                if (draggedItem && draggedItem !== card) {
                    const rect = card.getBoundingClientRect();
                    const midpoint = rect.top + rect.height / 2;
                    
                    if (e.clientY < midpoint) {
                        container.insertBefore(draggedItem, card);
                    } else {
                        container.insertBefore(draggedItem, card.nextSibling);
                    }
                }
            });
        });
    }
    
    
    // =========================================================================
    // Navigation
    // =========================================================================
    
    nextStep() {
        // Save current step data
        this.saveStepData();

        // Validate current step
        if (!this.validateCurrentStep()) {
            return;
        }

        if (this.currentStep < this.totalSteps) {
            this.currentStep++;
            this.updateUI();

            // Update summary if on last step
            if (this.currentStep === this.totalSteps) {
                this.updateSummary();
            }

            // Populate info form fields when entering info step (e.g., from template)
            if (this.getCurrentStepType() === 'info') {
                this.populateInfoFormFields();
            }

            // Render dimensions if entering dimensions step
            if (this.getCurrentStepType() === 'dimensions') {
                this.renderDimensions();
            }

            // Render templates if entering template step
            if (this.getCurrentStepType() === 'template') {
                this.displayTemplates(this.data.examType);
            }

            // Render hierarchy levels if entering hierarchy step
            if (this.getCurrentStepType() === 'hierarchy') {
                this.renderHierarchyLevels();
            }

            // Update weight settings UI if entering weights step
            if (this.getCurrentStepType() === 'weights') {
                this.populateWeightSettingsUI();
            }

            // Stage 4 — render the length step + try to pre-fill from
            // the known-exam-length lookup. Pre-fill is async but the
            // initial render fires synchronously.
            if (this.getCurrentStepType() === 'length') {
                this.populateExamLengthFields();
                this.prefillExamLengthFromName();
            }
        }
    }

    /**
     * Populate the info step form fields from this.data
     * Used when navigating to info step after template selection
     */
    populateInfoFormFields() {
        const nameInput = document.getElementById('exam-name');
        const descInput = document.getElementById('exam-description');
        const dateInput = document.getElementById('exam-date');
        const notesInput = document.getElementById('exam-notes');

        // Always set the values, even if empty (to properly clear from previous state)
        if (nameInput) {
            nameInput.value = this.data.examName || '';
        }
        if (descInput) {
            descInput.value = this.data.examDescription || '';
        }
        if (dateInput) {
            dateInput.value = this.data.examDate || '';
        }
        const colorEnabled = document.getElementById('exam-color-enabled');
        const colorInput = document.getElementById('exam-color');
        if (colorEnabled && colorInput) {
            colorEnabled.checked = !!this.data.examColor;
            colorInput.disabled = !this.data.examColor;
            if (this.data.examColor) colorInput.value = this.data.examColor;
            if (!colorEnabled.dataset.wired) {
                colorEnabled.dataset.wired = '1';
                colorEnabled.addEventListener('change', () => { colorInput.disabled = !colorEnabled.checked; });
            }
        }
        if (notesInput) {
            notesInput.value = this.data.notes || '';
        }
    }

    /**
     * Populate weight settings UI from this.data
     * Used when navigating to weights step after template selection
     */
    populateWeightSettingsUI() {
        // Update precision select
        const precisionSelect = document.getElementById('weight-precision-select');
        if (precisionSelect) {
            const precision = this.data.weightSettings.precision;
            precisionSelect.dataset.value = precision;
            const precisionLabels = {
                0: 'Whole numbers (0)',
                1: 'One decimal (0.0)',
                2: 'Two decimals (0.00)'
            };
            const valueDisplay = precisionSelect.querySelector('.custom-select-value');
            if (valueDisplay) {
                valueDisplay.textContent = precisionLabels[precision];
            }
            precisionSelect.querySelectorAll('.custom-select-option').forEach(opt => {
                opt.classList.toggle('selected', opt.dataset.value === String(precision));
            });
        }
    }
    
    prevStep() {
        if (this.currentStep > 1) {
            this.currentStep--;
            this.updateUI();
        }
    }
    
    getCurrentStepType() {
        const stepIndex = this.currentStep - 1;
        return this.currentConfig.steps[stepIndex];
    }
    
    getCurrentStepId() {
        const stepIndex = this.currentStep - 1;
        return this.currentConfig.stepIds[stepIndex];
    }
    
    saveStepData() {
        const stepType = this.getCurrentStepType();
        
        switch (stepType) {
            case 'info':
                this.data.examName = document.getElementById('exam-name').value.trim();
                this.data.examDescription = document.getElementById('exam-description').value.trim();
                this.data.examDate = document.getElementById('exam-date').value;
                this.data.examColor = document.getElementById('exam-color-enabled')?.checked
                    ? (document.getElementById('exam-color').value || '') : '';
                this.data.notes = document.getElementById('exam-notes').value.trim();
                break;
                
            case 'dimensions':
                // Dimensions are saved in real-time via event listeners
                break;
                
            case 'weights':
                // Get values from custom selects
                const precisionSelect = document.getElementById('weight-precision-select');

                this.data.weightSettings = {
                    precision: parseInt(precisionSelect ? precisionSelect.dataset.value : 1)
                };
                break;

            case 'length':
                // The radio + input listeners stream to this.data.examLength
                // already; force a final read here so a pre-fill that bypassed
                // the input event still wins.
                const checkedRadio = document.querySelector('input[name="exam-length-kind"]:checked');
                if (checkedRadio) {
                    this.data.examLength.kind = checkedRadio.value;
                }
                if (this.data.examLength.kind === 'fixed') {
                    const v = document.getElementById('exam-length-fixed-typical');
                    const parsed = v && v.value !== '' ? parseInt(v.value, 10) : null;
                    this.data.examLength.min = parsed;
                    this.data.examLength.max = parsed;
                    this.data.examLength.typical = parsed;
                } else if (this.data.examLength.kind === 'range') {
                    const minEl = document.getElementById('exam-length-range-min');
                    const typEl = document.getElementById('exam-length-range-typical');
                    const maxEl = document.getElementById('exam-length-range-max');
                    this.data.examLength.min = minEl && minEl.value !== '' ? parseInt(minEl.value, 10) : null;
                    this.data.examLength.typical = typEl && typEl.value !== '' ? parseInt(typEl.value, 10) : null;
                    this.data.examLength.max = maxEl && maxEl.value !== '' ? parseInt(maxEl.value, 10) : null;
                } else {
                    // unknown
                    this.data.examLength.min = null;
                    this.data.examLength.max = null;
                    this.data.examLength.typical = null;
                }
                const noteEl = document.getElementById('exam-length-note');
                if (noteEl) {
                    this.data.examLength.note = noteEl.value;
                }
                break;
        }
    }
    
    validateCurrentStep() {
        const stepType = this.getCurrentStepType();
        
        switch (stepType) {
            case 'type':
                // Type is always valid (has default selection)
                return true;
                
            case 'info':
                const examName = document.getElementById('exam-name').value.trim();
                const errorEl = document.getElementById('exam-name-error');
                
                if (!examName) {
                    errorEl.textContent = 'Exam name is required';
                    errorEl.classList.remove('hidden');
                    return false;
                }
                
                if (examName.length < 2) {
                    errorEl.textContent = 'Exam name must be at least 2 characters';
                    errorEl.classList.remove('hidden');
                    return false;
                }
                
                errorEl.classList.add('hidden');
                return true;
                
            case 'length':
                // Stage 4: validate the exam-length triple before advancing.
                // Mirrors the user_db invariants in update_exam_length so the
                // user sees the error inline rather than via a bridge round-trip.
                const errEl = document.getElementById('exam-length-error');
                const showError = (msg) => {
                    if (errEl) {
                        errEl.textContent = msg;
                        errEl.classList.remove('hidden');
                    } else {
                        alert(msg);
                    }
                };
                if (errEl) errEl.classList.add('hidden');

                const len = this.data.examLength;
                if (len.kind === 'unknown') {
                    return true;
                }
                if (len.kind === 'fixed') {
                    if (!Number.isFinite(len.typical) || len.typical < 1) {
                        showError('Enter a positive integer for the number of items.');
                        return false;
                    }
                    return true;
                }
                if (len.kind === 'range') {
                    if (!Number.isFinite(len.min) || !Number.isFinite(len.max) || !Number.isFinite(len.typical)) {
                        showError('Fill in min, typical, and max for variable-length exams.');
                        return false;
                    }
                    if (len.min < 1 || len.max < 1 || len.typical < 1) {
                        showError('Length values must be positive integers.');
                        return false;
                    }
                    if (!(len.min <= len.typical && len.typical <= len.max)) {
                        showError('Range invariant: min ≤ typical ≤ max.');
                        return false;
                    }
                    return true;
                }
                showError('Pick a length kind to continue.');
                return false;

            case 'hierarchy':
                return this.validateHierarchyLevels();

            case 'dimensions':
                // Validate dimensions for multi-dimensional exams
                if (this.data.dimensions.length === 0) {
                    alert('Please add at least one dimension.');
                    return false;
                }
                
                // Check all dimensions have names
                for (let i = 0; i < this.data.dimensions.length; i++) {
                    if (!this.data.dimensions[i].name.trim()) {
                        alert(`Please enter a name for Dimension ${i + 1}.`);
                        return false;
                    }
                }
                
                // Check for duplicate names
                const names = this.data.dimensions.map(d => d.name.toLowerCase().trim());
                const uniqueNames = new Set(names);
                if (uniqueNames.size !== names.length) {
                    alert('Dimension names must be unique.');
                    return false;
                }
                
                return true;
                
            default:
                return true;
        }
    }
    
    updateUI() {
        // Hide all wizard steps
        document.querySelectorAll('.wizard-step').forEach(step => {
            step.classList.remove('active');
        });
        
        // Show current step
        const currentStepId = this.getCurrentStepId();
        const currentStepEl = document.getElementById(currentStepId);
        if (currentStepEl) {
            currentStepEl.classList.add('active');
        }
        
        // Update progress
        this.updateProgressBar();
        
        // Update navigation buttons
        this.updateNavigation();

        // Safe although nextStep() draws the template cards AFTER this call:
        // The tour's start awaits the tour state before it resolves any
        // anchor, so it reads the page once this synchronous step change,
        // displayTemplates() included, has finished.
        this.startTour();
    }
    
    updateProgressBar() {
        const config = this.currentConfig;
        
        // Update progress bar fill
        const progress = (this.currentStep / config.totalSteps) * 100;
        document.getElementById('progress-fill').style.width = `${progress}%`;
        
        // Re-render progress steps based on exam type
        const stepsContainer = document.getElementById('progress-steps');
        stepsContainer.innerHTML = config.labels.map((label, index) => {
            const stepNum = index + 1;
            let className = 'progress-step';
            
            if (stepNum === this.currentStep) {
                className += ' active';
            } else if (stepNum < this.currentStep) {
                className += ' completed';
            }
            
            return `
                <div class="${className}" data-step="${stepNum}" data-testid="wizard-progress-step-${stepNum}">
                    <div class="step-circle">${stepNum}</div>
                    <div class="step-label">${label}</div>
                </div>
            `;
        }).join('');
    }
    
    updateNavigation() {
        const btnBack = document.getElementById('btn-back');
        const btnNext = document.getElementById('btn-next');
        const btnCreate = document.getElementById('btn-create');

        // Back button - disabled on first step
        btnBack.disabled = this.currentStep === 1;

        // In edit mode, disable back on step 3 (info step - can't go back to type/template selection)
        if (this.isEditMode && this.currentStep === 3) {
            btnBack.disabled = true;
        }
        
        // Next/Create buttons
        if (this.currentStep === this.totalSteps) {
            btnNext.classList.add('hidden');
            btnCreate.classList.remove('hidden');
        } else {
            btnNext.classList.remove('hidden');
            btnCreate.classList.add('hidden');
        }
    }
    
    renderHierarchyLevels() {
        // #449: each level is an input, so the step does what it says. Built
        // from nodes: a level name is the student's own text (and, on an
        // exam being edited, whatever its database holds), never markup
        // (#548). There is no Required/Optional badge: nothing enforces one.
        // A saved level can be removed (#1159 Wave 3); the step then asks
        // where its subjects go, in the list drawn under the rows.
        const container = document.getElementById('hierarchy-levels');
        container.replaceChildren();
        const locked = this.isEditMode && this.levelIds === null;

        this.data.hierarchyLevels.forEach((level, index) => {
            const levelEl = document.createElement('div');
            levelEl.className = 'hierarchy-level';

            const order = document.createElement('div');
            order.className = 'level-order';
            order.setAttribute('aria-hidden', 'true');
            order.textContent = String(index + 1);

            const input = document.createElement('input');
            input.type = 'text';
            input.className = 'level-name-input';
            input.maxLength = 50;
            input.autocomplete = 'off';
            input.value = level;
            input.disabled = locked;
            input.dataset.levelIndex = String(index);
            input.setAttribute('aria-label', `Level ${index + 1} name`);
            input.setAttribute('aria-describedby', 'hierarchy-levels-description');
            const savedId = this.isEditMode && Array.isArray(this.levelIds)
                && index < this.levelIds.length ? this.levelIds[index] : null;
            if (savedId !== null) levelEl.dataset.levelId = String(savedId);
            input.addEventListener('input', () => {
                this.data.hierarchyLevels[index] = input.value;
                // #1159 Wave 4: typing over a level the assistant added is
                // the student's own edit of it, so its bubble goes.
                if (savedId !== null) this.clearLevelMark(savedId);
                this.markTemplateModified();
                this.showHierarchyError('');
                // The move-to choices name the kept levels as typed.
                this.renderRemovedLevels();
            });

            levelEl.append(order, input);

            const saved = this.isEditMode && Array.isArray(this.levelIds)
                && index < this.levelIds.length;
            if (!locked && saved && this.data.hierarchyLevels.length > 1) {
                const remove = document.createElement('button');
                remove.type = 'button';
                remove.className = 'btn btn-secondary btn-sm level-remove';
                remove.textContent = 'Remove';
                remove.setAttribute('aria-label', `Remove level ${index + 1}, ${level}`);
                remove.setAttribute('data-testid', `wizard-remove-level-${index}`);
                remove.addEventListener('click', () => this.removeSavedLevel(index));
                levelEl.append(remove);
            } else if (!locked && !saved && index >= this.levelBaseCount) {
                const remove = document.createElement('button');
                remove.type = 'button';
                remove.className = 'btn btn-secondary btn-sm level-remove';
                remove.textContent = 'Remove';
                remove.setAttribute('aria-label', `Remove level ${index + 1}, added just now`);
                remove.addEventListener('click', () => {
                    this.data.hierarchyLevels.splice(index, 1);
                    this.showHierarchyError('');
                    this.renderHierarchyLevels();
                    document.getElementById('btn-add-level')?.focus();
                });
                levelEl.append(remove);
            }

            container.appendChild(levelEl);
        });

        this.renderRemovedLevels();
        this.drawLevelMarks();

        const addBtn = document.getElementById('btn-add-level');
        if (addBtn) addBtn.classList.toggle('hidden', locked);
        const lockedNote = document.getElementById('hierarchy-levels-locked');
        if (lockedNote) {
            lockedNote.textContent = locked
                ? "This exam's levels could not be read, so they can't be changed here. Saving leaves them as they are."
                : '';
            lockedNote.classList.toggle('hidden', !locked);
        }
    }

    /**
     * The "Entered by the AI assistant" bubble on each saved level an
     * assistant added (#1159 Wave 4: `levels.add`, or a new subject whose
     * level joined the list). Read after every render, since a render
     * rebuilds the rows; only the newest read draws.
     */
    async drawLevelMarks() {
        if (typeof AssistantMark === 'undefined' || !this.isEditMode
                || !Array.isArray(this.levelIds) || !this.levelIds.length) return;
        this.levelMarksToken = (this.levelMarksToken || 0) + 1;
        const token = this.levelMarksToken;
        const marks = await AssistantMark.fetchMarks('hierarchy_level', this.levelIds);
        if (token !== this.levelMarksToken) return;
        const container = document.getElementById('hierarchy-levels');
        if (!container) return;
        AssistantMark.unmountAll(container, 'wizard-level-mark-');
        this.levelMarked = new Set();
        AssistantMark.byTarget(marks).forEach((list, id) => {
            const mark = AssistantMark.newest(list);
            const row = Array.from(container.querySelectorAll('.hierarchy-level'))
                .find(el => el.dataset.levelId === String(id));
            if (!mark || !row) return;
            this.levelMarked.add(id);
            AssistantMark.mount(row, mark, {
                key: `wizard-level-mark-${id}`,
                where: 'after',
                fieldLabel: 'this level',
                confirm: AssistantMark.confirmFor(mark),
                onUndone: () => this.reloadSavedLevels(),
            });
        });
    }

    /** The student typed over a level the assistant added: clear its mark. */
    clearLevelMark(id) {
        if (!this.levelMarked || !this.levelMarked.has(id)) return;
        this.levelMarked.delete(id);
        if (typeof AssistantMark === 'undefined') return;
        AssistantMark.unmount(`wizard-level-mark-${id}`);
        AssistantMark.edited('hierarchy_level', id, null);
    }

    /**
     * Read the saved levels again after the bubble's Undo changed them, so
     * the step (and its save, which is refused against a stale list) shows
     * the list as it now is.
     */
    async reloadSavedLevels() {
        try {
            const defs = await api.getHierarchyLevels(this.editExamId);
            if (!Array.isArray(defs) || !defs.length) return;
            this.levelIds = defs.map(d => d.id);
            this.data.hierarchyLevels = defs.map(d => d.level_name);
            this.rememberSavedLevels(defs);
            this.loadedLevelNames = [...this.data.hierarchyLevels];
            this.levelBaseCount = this.data.hierarchyLevels.length;
            this.renderHierarchyLevels();
        } catch (err) {
            console.warn('Could not read the levels again:', err);
        }
    }

    /** The saved levels' ids, subject counts and places, as just read (#1159). */
    rememberSavedLevels(defs) {
        this.levelCounts = defs.map(d => d.subject_count || 0);
        this.levelOrigin = {};
        defs.forEach((d, i) => { this.levelOrigin[d.id] = i; });
        this.removedLevels = [];
    }

    /**
     * Take a saved level out of the list (#1159 Wave 3). Nothing is written
     * until the exam is saved; if subjects are at it, the step asks which
     * kept level they move to, and the save is refused until that is
     * answered. An exam keeps at least one level.
     */
    removeSavedLevel(index) {
        if (!Array.isArray(this.levelIds) || index >= this.levelIds.length) return;
        if (this.data.hierarchyLevels.length <= 1) return;
        const id = this.levelIds[index];
        this.removedLevels.push({
            id,
            name: String(this.loadedLevelNames[this.levelOrigin[id]] ?? this.data.hierarchyLevels[index]),
            count: this.levelCounts[index] || 0,
            moveToId: null
        });
        this.levelIds.splice(index, 1);
        this.levelCounts.splice(index, 1);
        this.data.hierarchyLevels.splice(index, 1);
        this.levelBaseCount -= 1;
        this.markTemplateModified();
        this.showHierarchyError('');
        this.renderHierarchyLevels();
        const pending = document.querySelector('#hierarchy-levels-removed select');
        (pending || document.getElementById('btn-add-level'))?.focus();
    }

    /** Put a removed saved level back where it was (#1159 Wave 3). */
    keepRemovedLevel(position) {
        const item = this.removedLevels[position];
        if (!item) return;
        this.removedLevels.splice(position, 1);
        const at = this.levelIds.filter(id => this.levelOrigin[id] < this.levelOrigin[item.id]).length;
        this.levelIds.splice(at, 0, item.id);
        this.levelCounts.splice(at, 0, item.count);
        this.data.hierarchyLevels.splice(at, 0, item.name);
        this.levelBaseCount += 1;
        // A level kept again is a target once more; nothing else changes.
        this.showHierarchyError('');
        this.renderHierarchyLevels();
    }

    /**
     * The removed saved levels, each with the question the owner chose:
     * which kept level its subjects move to. Built from nodes (#548).
     */
    renderRemovedLevels() {
        const host = document.getElementById('hierarchy-levels-removed');
        if (!host) return;
        host.replaceChildren();
        const kept = new Set(this.levelIds || []);
        this.removedLevels.forEach((item, position) => {
            if (item.moveToId !== null && !kept.has(item.moveToId)) item.moveToId = null;
            const row = document.createElement('li');
            row.className = 'removed-level';
            row.setAttribute('data-testid', `wizard-removed-level-${position}`);
            const text = document.createElement('span');
            text.className = 'removed-level-name';
            text.textContent = `"${item.name}" will be removed.`;
            row.appendChild(text);
            if (item.count > 0) {
                const label = document.createElement('label');
                const selectId = `removed-level-move-${position}`;
                label.htmlFor = selectId;
                label.textContent = item.count === 1
                    ? 'Its 1 subject moves to'
                    : `Its ${item.count} subjects move to`;
                const select = document.createElement('select');
                select.id = selectId;
                select.setAttribute('data-testid', `wizard-removed-level-move-${position}`);
                const empty = document.createElement('option');
                empty.value = '';
                empty.textContent = 'Choose a level';
                select.appendChild(empty);
                (this.levelIds || []).forEach((id, i) => {
                    const option = document.createElement('option');
                    option.value = String(id);
                    option.textContent = String(this.data.hierarchyLevels[i] ?? '').trim()
                        || `Level ${i + 1}`;
                    select.appendChild(option);
                });
                select.value = item.moveToId === null ? '' : String(item.moveToId);
                select.addEventListener('change', () => {
                    item.moveToId = select.value ? Number(select.value) : null;
                    this.showHierarchyError('');
                    this.updateLevelRemovalGate();
                });
                row.append(label, select);
            }
            const keep = document.createElement('button');
            keep.type = 'button';
            keep.className = 'btn btn-ghost btn-sm';
            keep.textContent = 'Keep this level';
            keep.setAttribute('data-testid', `wizard-keep-level-${position}`);
            keep.addEventListener('click', () => this.keepRemovedLevel(position));
            row.appendChild(keep);
            host.appendChild(row);
        });
        host.classList.toggle('hidden', this.removedLevels.length === 0);
        this.updateLevelRemovalGate();
    }

    /** The removed level whose subjects have nowhere to go yet, if any. */
    unansweredLevelRemoval() {
        return this.removedLevels.find(item => item.count > 0 && item.moveToId === null) || null;
    }

    /** Save stays disabled until every removed level in use is answered. */
    updateLevelRemovalGate() {
        const btnCreate = document.getElementById('btn-create');
        if (!btnCreate || !this.isEditMode) return;
        btnCreate.disabled = !!this.unansweredLevelRemoval();
    }

    /**
     * Add an empty level at the end and put the cursor in it (#449).
     */
    addHierarchyLevel() {
        if (this.isEditMode && this.levelIds === null) return;
        this.data.hierarchyLevels.push('');
        this.markTemplateModified();
        this.renderHierarchyLevels();
        const inputs = document.querySelectorAll('#hierarchy-levels .level-name-input');
        inputs[inputs.length - 1]?.focus();
    }

    showHierarchyError(message) {
        const errorEl = document.getElementById('hierarchy-levels-error');
        if (!errorEl) return;
        errorEl.textContent = message;
        errorEl.classList.toggle('hidden', !message);
    }

    /**
     * The level names as the save will send them: trimmed, none blank, none
     * too long for a subject's stored level, no two the same (#449). The
     * server checks the same three things and refuses with a sentence; this
     * says it before the student leaves the step.
     */
    validateHierarchyLevels() {
        const names = this.data.hierarchyLevels.map(n => String(n ?? '').trim());
        for (let i = 0; i < names.length; i++) {
            if (!names[i]) {
                this.showHierarchyError(`Level ${i + 1} needs a name.`);
                return false;
            }
            if (names[i].length > 50) {
                this.showHierarchyError(`Level ${i + 1}'s name is too long: a level name can be at most 50 characters.`);
                return false;
            }
            const clash = names.findIndex(
                (other, j) => j < i && other.toLowerCase() === names[i].toLowerCase());
            if (clash !== -1) {
                this.showHierarchyError(
                    `Levels ${clash + 1} and ${i + 1} are both called "${names[i]}". Two levels can't share a name.`);
                return false;
            }
        }
        const unanswered = this.unansweredLevelRemoval();
        if (unanswered) {
            this.showHierarchyError(unanswered.count === 1
                ? `Choose which level the 1 subject at "${unanswered.name}" moves to.`
                : `Choose which level the ${unanswered.count} subjects at "${unanswered.name}" move to.`);
            return false;
        }
        this.data.hierarchyLevels = names;
        this.showHierarchyError('');
        return true;
    }

    /**
     * The `levels` part of an edit save (#449): null when nothing about the
     * levels changed or they could not be read, so such a save never touches
     * them.
     */
    levelsForSave() {
        if (this.levelIds === null) return null;
        const names = this.data.hierarchyLevels.map(n => String(n ?? '').trim());
        const unchanged = !this.removedLevels.length
            && names.length === this.loadedLevelNames.length
            && names.every((n, i) => n === this.loadedLevelNames[i]);
        if (unchanged) return null;
        return names.map((name, i) => ({
            id: i < this.levelIds.length ? this.levelIds[i] : null,
            name
        }));
    }

    updateSummary() {
        // Exam information
        document.getElementById('summary-name').textContent = this.data.examName || '-';
        document.getElementById('summary-type').textContent =
            this.data.examType === 'multi_dimensional' ? 'Multi-Dimensional' : 'Simple';
        document.getElementById('summary-description').textContent =
            this.data.examDescription || 'No description provided';
        const summaryBanks = document.getElementById('summary-banks');
        if (summaryBanks) {
            const names = this.banks ? this.banks.names() : [];
            summaryBanks.textContent = names.length ? names.join(', ') : 'None';
        }
        document.getElementById('summary-date').textContent =
            this.data.examDate ? this.formatDate(this.data.examDate) : 'Not scheduled';

        // Template used (if applicable)
        const templateSection = document.getElementById('summary-template-section');
        const templateValue = document.getElementById('summary-template');
        if (templateSection && templateValue) {
            const template = this.getSelectedTemplate();
            if (template) {
                templateSection.style.display = 'block';
                templateValue.textContent = template.name;
            } else {
                templateSection.style.display = 'none';
            }
        }

        // Dimensions (multi-dimensional only)
        const dimensionsSection = document.getElementById('summary-dimensions-section');
        const dimensionsContainer = document.getElementById('summary-dimensions');
        
        if (this.data.examType === 'multi_dimensional' && this.data.dimensions.length > 0) {
            dimensionsSection.style.display = 'block';
            dimensionsContainer.innerHTML = this.data.dimensions.map(dim => `
                <div class="summary-dimension-item">
                    <span class="dimension-name-badge">${WimiEscape.html(dim.name)}</span>
                    ${dim.isRequired ? '<span class="badge badge-required" title="The entry form notes an entry with no subject from this dimension. The entry still saves.">Required</span>' : ''}
                    ${dim.allowMultiple
                        ? '<span class="badge badge-optional" title="More than one subject from this dimension is expected on an entry.">Multi-select</span>'
                        : '<span class="badge badge-optional" title="One subject from this dimension is expected. The entry form notes an entry that carries more. The entry still saves.">One expected</span>'}
                </div>
            `).join('');
        } else {
            dimensionsSection.style.display = 'none';
        }
        
        // Hierarchy
        const hierarchyContainer = document.getElementById('summary-hierarchy');
        // Built from text nodes (#548): the level names may be the exam's
        // stored list, which a profile import carries as written.
        hierarchyContainer.innerHTML = '';
        this.data.hierarchyLevels.forEach((level, index) => {
            const item = document.createElement('span');
            item.className = 'hierarchy-item';
            item.textContent = level;
            hierarchyContainer.append(item, ' ');
            if (index < this.data.hierarchyLevels.length - 1) {
                const arrow = document.createElement('span');
                arrow.className = 'hierarchy-arrow';
                arrow.textContent = '→';
                hierarchyContainer.append(arrow, ' ');
            }
        });
        
        // Weight settings
        const precisionLabels = {
            0: 'Whole numbers',
            1: 'One decimal place',
            2: 'Two decimal places'
        };
        document.getElementById('summary-precision').textContent = 
            precisionLabels[this.data.weightSettings.precision];
    }
    
    formatDate(dateString) {
        if (!dateString) return '';
        const [y, m, d] = dateString.slice(0, 10).split('-').map(Number);
        if (!y || !m || !d) return dateString;
        const date = new Date(y, m - 1, d);
        return date.toLocaleDateString('en-US', {
            year: 'numeric',
            month: 'long',
            day: 'numeric'
        });
    }
    
    confirmCancel() {
        // Check if any data has been entered
        const hasData = this.data.examName || 
                        this.data.examDescription || 
                        this.data.examDate || 
                        this.data.notes ||
                        this.data.dimensions.some(d => d.name);
        
        if (hasData) {
            // Show confirmation dialog
            const confirmed = confirm(
                'Are you sure you want to cancel?\n\n' +
                'Any information you\'ve entered will be lost.'
            );
            
            if (confirmed) {
                this.goHome();
            }
        } else {
            // No data entered, just go home
            this.goHome();
        }
    }
    
    goHome() {
        window.location.href = '../index.html';
    }
    
    initCustomSelects() {
        // Initialize all custom select dropdowns
        document.querySelectorAll('.custom-select').forEach(select => {
            const trigger = select.querySelector('.custom-select-trigger');
            const options = select.querySelectorAll('.custom-select-option');
            const valueDisplay = select.querySelector('.custom-select-value');
            
            // Toggle dropdown on trigger click
            trigger.addEventListener('click', (e) => {
                e.stopPropagation();
                
                // Close other open selects
                document.querySelectorAll('.custom-select.open').forEach(other => {
                    if (other !== select) {
                        other.classList.remove('open');
                    }
                });
                
                select.classList.toggle('open');
            });
            
            // Handle option selection
            options.forEach(option => {
                option.addEventListener('click', (e) => {
                    e.stopPropagation();
                    
                    const value = option.dataset.value;
                    const text = option.textContent;
                    
                    // Update visual state
                    options.forEach(opt => opt.classList.remove('selected'));
                    option.classList.add('selected');
                    valueDisplay.textContent = text;
                    select.dataset.value = value;
                    
                    // Close dropdown
                    select.classList.remove('open');
                    
                    // Handle specific selects
                    if (select.id === 'weight-precision-select') {
                        this.data.weightSettings.precision = parseInt(value);
                        this.markTemplateModified();
                    }
                });
            });
        });
        
        // Close dropdowns when clicking outside
        document.addEventListener('click', () => {
            document.querySelectorAll('.custom-select.open').forEach(select => {
                select.classList.remove('open');
            });
        });
    }
    
    async createExam() {
        const btnCreate = document.getElementById('btn-create');
        const btnText = btnCreate.querySelector('.btn-text');
        const btnLoading = btnCreate.querySelector('.btn-loading');

        // #605: ask about the exam's existing subjects BEFORE the button goes
        // into its loading state, so Go back leaves the page exactly as it
        // was, with nothing saved and nothing to undo.
        let existingSubjects = null;
        if (this.isEditMode) {
            if (btnCreate.disabled) return;
            btnCreate.disabled = true;
            let answer;
            try {
                answer = await this.askAboutExistingSubjects();
            } catch (error) {
                // Nothing has been saved; say so rather than failing silently.
                console.error('Could not ask about the existing subjects:', error);
                document.getElementById('error-message').textContent =
                    `Nothing was saved. ${error.message || 'The question about your existing subjects could not be shown.'}`;
                document.getElementById('error-modal').classList.remove('hidden');
                return;
            } finally {
                btnCreate.disabled = false;
            }
            if (answer === null) return;  // Go back
            existingSubjects = answer.choice;
        }

        // Show loading state
        btnCreate.disabled = true;
        btnText.classList.add('hidden');
        btnLoading.classList.remove('hidden');
        this.resetSuccessExtras();

        try {
            let result;

            if (this.isEditMode) {
                // Update existing exam
                result = await this.updateExam(existingSubjects);
                // #1117 decision 3: the student saved this exam's details
                // themselves, so the assistant's bubbles on it go. The form
                // saves every field at once, so every mark on it does.
                if (api.clearAssistantMarks) {
                    api.clearAssistantMarks('exam', Number(this.editExamId), null)
                        .catch(err => console.warn('Could not clear the assistant\'s marks:', err));
                }
            } else {
                // Create new exam
                result = await this.createNewExam();
            }
            
            console.log(`✅ Exam ${this.isEditMode ? 'updated' : 'created'}:`, result);
            
            // Show success modal with appropriate message
            // #718: name the exam the database now holds, not the field. The
            // field is what the student typed; the result is what was saved.
            const savedName = (this.isEditMode && result && result.exam_name)
                || this.data.examName;
            let successMessage = this.isEditMode
                ? `"${savedName}" has been updated successfully.`
                : `"${this.data.examName}" has been created and is ready to use.`;
            // A format copy whose source went since the offer was skipped;
            // the banks were still listed (round-2 review E).
            const skippedCopies = (result && result.banks && result.banks.formats_skipped) || [];
            if (skippedCopies.length) {
                successMessage += ` ${skippedCopies.length === 1 ? 'One results format was' : skippedCopies.length + ' results formats were'}`
                    + ' not copied, because the exam it was copied from no longer has it;'
                    + ' WIMI remembers it again once you save an entry from the next block.';
            }
            if (result && result.banksError) {
                successMessage += ` Its question banks were not saved (${result.banksError}).`
                    + ' Add them with the exam card\'s Edit button.';
            }
            document.getElementById('success-message').textContent = successMessage;
            if (this.isEditMode) this.showExistingSubjectsOutcome(result);
            document.getElementById('success-modal').classList.remove('hidden');
            
        } catch (error) {
            console.error(`❌ Error ${this.isEditMode ? 'updating' : 'creating'} exam:`, error);
            
            // Show error modal
            document.getElementById('error-message').textContent = 
                error.message || 'An unexpected error occurred. Please try again.';
            document.getElementById('error-modal').classList.remove('hidden');
            
        } finally {
            // Reset button state
            btnCreate.disabled = false;
            btnText.classList.remove('hidden');
            btnLoading.classList.add('hidden');
        }
    }
    
    /**
     * The axes as the save will send them: final order, the order the
     * first-axis prompt's `axis` indexes point into.
     */
    orderedDimensions() {
        return [...this.data.dimensions].sort((a, b) => a.displayOrder - b.displayOrder);
    }

    /**
     * #605: ask what happens to the subjects the exam already has when this
     * save gives it its first axis. Resolves `{choice}` -- `null` when no
     * question applies, or the dialog's answer -- or `null` for Go back.
     *
     * Asked only in edit mode, on an exam that loaded with no axes
     * (loadedWithAxes === false, never null), being saved as multi-
     * dimensional with at least one named axis, holding at least one subject.
     * If the preview read fails it asks anyway, without the list, and every
     * subject takes the first axis (#486's rule: a failed read does not skip
     * a question).
     */
    async askAboutExistingSubjects() {
        if (!this.isEditMode || this.loadedWithAxes !== false
                || this.data.examType !== 'multi_dimensional') {
            return { choice: null };
        }
        const axes = this.orderedDimensions()
            .map((dim, index) => ({ index, name: (dim.name || '').trim() }))
            .filter(axis => axis.name);
        if (!axes.length || typeof FirstAxisDialog === 'undefined') {
            return { choice: null };
        }

        let preview = null;
        try {
            preview = await api.getExistingSubjectsForFirstAxis(this.editExamId);
        } catch (error) {
            console.warn('Could not read the existing subjects:', error);
        }
        // Gained an axis since this page opened: ask nothing, and let the
        // save refuse with the sentence that says so (first_axis below).
        if (preview && preview.has_active_axis) return { choice: null };
        if (preview && !preview.subject_count) return { choice: null };

        const choice = await FirstAxisDialog.ask({
            subjects: preview ? preview.roots : null,
            subjectCount: preview ? preview.subject_count : null,
            axes,
            context: 'wizard'
        });
        return choice === null ? null : { choice };
    }

    resetSuccessExtras() {
        document.getElementById('success-existing-subjects')?.classList.add('hidden');
        document.getElementById('btn-open-tree-editor')?.classList.add('hidden');
    }

    /**
     * #605: the success screen says what happened to the subjects the exam
     * already had. After Keep them aside it says where they are and offers to
     * go there (decision 5); after a move it says how many went where, and
     * there is nothing to go and fix.
     */
    showExistingSubjectsOutcome(result) {
        const outcome = result && result.moved_existing;
        const detail = document.getElementById('success-existing-subjects');
        const openTree = document.getElementById('btn-open-tree-editor');
        if (!outcome || !detail) return;
        let text = '';
        if (outcome.action === 'aside') {
            text = 'Your existing subjects are listed under Subjects not in any '
                + 'axis in the tree editor.';
            openTree?.classList.remove('hidden');
        } else if (outcome.action === 'move' && outcome.moved > 0) {
            const word = outcome.moved === 1 ? 'subject' : 'subjects';
            const into = (outcome.by_axis || []).filter(a => a.moved > 0);
            text = into.length === 1
                ? `${outcome.moved} ${word} moved into ${into[0].name}.`
                : `${outcome.moved} ${word} moved into your axes.`;
        }
        if (!text) return;
        detail.textContent = text;
        detail.classList.remove('hidden');
    }

    async createNewExam() {
        // Prepare weight rules
        // No autonomous_weight_balancing / balancing_algorithm (#687): the
        // wizard no longer offers either, because nothing redistributes a
        // weight except Rebalance siblings (#447).
        const weightRules = {
            precision_decimal_places: this.data.weightSettings.precision,
            require_exact_100: true
        };
        
        // Create exam context via API
        const examResult = await api.createExamContext({
            examName: this.data.examName,
            examDescription: this.data.examDescription,
            examDate: this.data.examDate,
            weightRules: weightRules,
            hierarchyLevels: this.data.hierarchyLevels,
            notes: this.data.notes
        });
        // #778 decision 9: createExamContext's slot signature is positional and
        // predates the colour; set it with the settings slot instead of
        // widening a registered signature.
        if (this.data.examColor) {
            await api.updateExamContextSettings(examResult.id, { color_hex: this.data.examColor });
        }

        // Stage 4 — persist the length triple. We always call this
        // (including for kind='unknown') so the row's length_kind is
        // explicitly set to the user's pick rather than left at the
        // migration default. Failures don't abort exam creation; they
        // surface as a console warning and the user can retry from the
        // edit screen.
        try {
            await api.updateExamLength({
                examContextId: examResult.id,
                kind: this.data.examLength.kind,
                min: this.data.examLength.min,
                max: this.data.examLength.max,
                typical: this.data.examLength.typical,
                note: this.data.examLength.note
            });
        } catch (lengthError) {
            console.warn('Failed to persist exam length:', lengthError);
        }

        // If multi-dimensional, create dimensions
        if (this.data.examType === 'multi_dimensional' && this.data.dimensions.length > 0) {
            console.log('📊 Creating dimensions for multi-dimensional exam...');
            
            const createdDimensions = [];
            
            for (const dim of this.data.dimensions) {
                try {
                    const createdDim = await api.createDimension({
                        examContextId: examResult.id,
                        name: dim.name,
                        displayOrder: dim.displayOrder,
                        isRequired: dim.isRequired,
                        allowMultiple: dim.allowMultiple,
                        description: dim.description || ''
                    });
                    
                    createdDimensions.push(createdDim);
                    console.log(`  ✓ Created dimension: ${dim.name} (ID: ${createdDim.id})`);
                } catch (dimError) {
                    console.error(`⚠️ Failed to create dimension "${dim.name}":`, dimError);
                    // Continue with other dimensions, but log the error
                }
            }
            
            console.log(`📊 Created ${createdDimensions.length}/${this.data.dimensions.length} dimensions`);
            
            // Attach created dimensions to result for reference
            examResult.dimensions = createdDimensions;
        }

        // #831 Wave 4 (owner 2026-11-20): the exam's question banks, right
        // after the exam exists, in one transaction of their own. The exam
        // stands either way; a failure is said on the success screen, with
        // where to add them.
        const banks = this.banks ? this.banks.forSave() : null;
        if (banks && banks.length) {
            try {
                examResult.banks = await api.setExamQuestionSources(examResult.id, banks);
            } catch (bankError) {
                examResult.banksError = bankError.message || String(bankError);
            }
        }

        return examResult;
    }
    
    async updateExam(existingSubjects = null) {
        // #900, option C: an exam that loaded with axes cannot be saved as
        // Simple. A Simple save sends `dimensions: null`, which leaves every
        // axis in place, so without this the wizard would report "updated
        // successfully" over a type change that did not happen (#240). Never
        // send `[]` instead: that archives every axis and every subject tree.
        // createExam() shows the sentence in the error modal.
        if (this.loadedWithAxes === true && this.data.examType !== 'multi_dimensional') {
            throw new Error("Nothing was saved. This exam has dimensions, and an "
                + "exam with dimensions can't be switched back to Simple.");
        }
        // #874: ONE call, ONE transaction. The settings, the length and the
        // dimension sync used to be three independent saves, and only the
        // first could fail the save: the length and every axis caught their
        // own errors and logged them, so the success modal showed over a
        // part that had not been saved. saveExamEdit writes them all or
        // nothing, and a failure throws a sentence naming the part, which
        // createExam() shows in the error modal.
        // #718: exam_name is sent, and an empty exam_date is a clear.
        const settings = {
            exam_name: this.data.examName,
            exam_description: this.data.examDescription,
            exam_date: this.data.examDate,
            color_hex: this.data.examColor || null,
            notes: this.data.notes,
            precision: this.data.weightSettings.precision
        };
        const length = {
            kind: this.data.examLength.kind,
            min: this.data.examLength.min,
            max: this.data.examLength.max,
            typical: this.data.examLength.typical,
            note: this.data.examLength.note
        };
        const ordered = this.data.examType === 'multi_dimensional'
            ? this.orderedDimensions()
            : null;
        const dimensions = ordered && ordered.map(dim => ({
            id: dim.dbId || null,
            name: dim.name,
            description: dim.description || '',
            is_required: dim.isRequired,
            allow_multiple: dim.allowMultiple
        }));

        // #605: the answer about existing subjects travels in the same call,
        // so the move runs in the same transaction as the axes it fills.
        // `first_axis` tells the server this page saw no axis when it opened;
        // if one exists now, the save is refused rather than archiving an
        // axis this page never drew.
        const firstAxis = this.loadedWithAxes === false && ordered !== null;
        // #449: renamed and added levels ride in the same call, so a rename
        // and the subjects that follow it are saved with the rest or not at
        // all. The list is checked here as well as on its step, because edit
        // mode can reach Save without passing through the step's Next.
        if (!this.validateHierarchyLevels()) {
            throw new Error('Nothing was saved. '
                + document.getElementById('hierarchy-levels-error').textContent);
        }
        const levels = this.levelsForSave();
        // #831 Wave 4: the bank list rides in the same transaction; null
        // (the list never loaded) leaves the exam's banks alone.
        const banks = this.banks ? this.banks.forSave() : null;
        // #1159 Wave 3: saved levels the student removed, each with the
        // level its subjects move to; removed before `levels` is synced.
        const removeLevels = this.removedLevels.length
            ? this.removedLevels.map(item => ({
                id: item.id, move_to_id: item.count > 0 ? item.moveToId : null }))
            : null;
        const result = await api.saveExamEdit(this.editExamId, {
            settings, length, dimensions,
            existing_subjects: existingSubjects,
            first_axis: firstAxis,
            levels,
            remove_levels: removeLevels,
            banks
        });
        // Read the list back, so a second save from this page writes against
        // what is saved now (a new bank has an id; a copied format is the
        // exam's own and is not copied again).
        if (banks && this.banks) {
            await this.banks.init(this.editExamId,
                () => this.data.examName || '').catch(() => {});
        }

        // New axes now have ids; keep the local list in step with them.
        if (ordered && result && Array.isArray(result.dimension_ids)) {
            ordered.forEach((dim, i) => { dim.dbId = result.dimension_ids[i]; });
        }
        // #449: likewise the levels, so a second save from this page writes
        // against the list as it now is rather than the one it opened with.
        if (levels || removeLevels) {
            try {
                const defs = await api.getHierarchyLevels(this.editExamId);
                this.levelIds = defs.map(d => d.id);
                this.data.hierarchyLevels = defs.map(d => d.level_name);
                this.rememberSavedLevels(defs);
            } catch (e) {
                this.levelIds = null;
            }
            this.loadedLevelNames = [...this.data.hierarchyLevels];
            this.levelBaseCount = this.data.hierarchyLevels.length;
        }
        return result;
    }

}


// Initialize wizard when DOM is ready
document.addEventListener('DOMContentLoaded', () => {
    window.examWizard = new ExamWizard();
});
