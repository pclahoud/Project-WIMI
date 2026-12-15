/**
 * WIMI Landing Page JavaScript
 * Phase 3 - Exam management and navigation
 */

// =========================================================================
// Analytics Preview
// =========================================================================

let analyticsPreview = null;

async function loadAnalyticsPreview() {
    try {
        analyticsPreview = new AnalyticsPreview('analytics-preview-container');
        window.analyticsPreview = analyticsPreview; // For retry button
        await analyticsPreview.load();
    } catch (error) {
        console.error('Error loading analytics preview:', error);
    }
}

// =========================================================================
// State Management
// =========================================================================

const LandingState = {
    exams: [],
    isLoading: true,
    selectedExamId: null,
    deleteModalExam: null,
    suspendModalExam: null,
    // What applyHeroState was last handed: true, false, or null before the
    // exams have loaded (and after a failed load, which does not know). The
    // tour's `has-exams` fork reads this rather than counting cards itself,
    // so the step and the hero cannot disagree (#313, #430).
    hasExams: null
};

// =========================================================================
// Toast Notification System
// =========================================================================

// Toasts are toast.js's (#417): one implementation, announced through a live
// region that exists before the first toast. `Toast` is its window global and
// takes the same calls this file's own copy did. landing.css paints the card.
WimiToast.configure({ look: 'card' });

// =========================================================================
// Suspend Modal
// =========================================================================

const SuspendModal = {
    backdrop: null,

    init() {
        this.backdrop = document.getElementById('delete-modal');
        if (!this.backdrop) return;

        // Close on backdrop click
        this.backdrop.addEventListener('click', (e) => {
            if (e.target === this.backdrop) {
                this.close();
            }
        });

        // Close button
        document.getElementById('delete-cancel')?.addEventListener('click', () => this.close());

        // Confirm button
        document.getElementById('delete-confirm')?.addEventListener('click', () => this.confirm());

        // ESC key
        document.addEventListener('keydown', (e) => {
            if (e.key === 'Escape' && this.backdrop?.classList.contains('active')) {
                this.close();
            }
        });
    },

    open(exam) {
        if (!this.backdrop) return;

        LandingState.suspendModalExam = exam;

        // Update modal content
        const nameEl = document.getElementById('delete-exam-name');
        if (nameEl) {
            nameEl.textContent = exam.exam_name;
        }

        this.backdrop.classList.add('active');
        document.body.style.overflow = 'hidden';
    },

    close() {
        if (!this.backdrop) return;

        this.backdrop.classList.remove('active');
        document.body.style.overflow = '';
        LandingState.suspendModalExam = null;
    },

    async confirm() {
        const exam = LandingState.suspendModalExam;
        if (!exam) return;

        const confirmBtn = document.getElementById('delete-confirm');
        const originalText = confirmBtn?.textContent;

        try {
            // Show loading state
            if (confirmBtn) {
                confirmBtn.disabled = true;
                confirmBtn.innerHTML = '<span class="spinner spinner-sm"></span> Suspending...';
            }

            await api.deleteExamContext(exam.id);

            this.close();
            Toast.success('Exam Suspended', `"${exam.exam_name}" has been suspended.`);

            // Refresh the exam list
            await loadExams();

        } catch (error) {
            console.error('Error suspending exam:', error);
            Toast.error('Suspend Failed', error.message || 'Could not suspend the exam.');
        } finally {
            if (confirmBtn) {
                confirmBtn.disabled = false;
                confirmBtn.textContent = originalText;
            }
        }
    }
};

// =========================================================================
// Exam Card Rendering
// =========================================================================

function formatDate(dateStr) {
    if (!dateStr) return 'Not set';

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

function getDaysUntil(dateStr) {
    if (!dateStr) return null;
    
    try {
        const [year, month, day] = dateStr.split('-').map(Number);
        const examDate = new Date(year, month - 1, day);
        const today = new Date();
        today.setHours(0, 0, 0, 0);
        
        const diffTime = examDate - today;
        const diffDays = Math.ceil(diffTime / (1000 * 60 * 60 * 24));
        
        return diffDays;
    } catch {
        return null;
    }
}

function getExamDateBadge(dateStr) {
    const days = getDaysUntil(dateStr);
    if (days === null) return '';
    
    if (days < 0) {
        return `<span class="badge badge-gray">Passed</span>`;
    } else if (days === 0) {
        return `<span class="badge badge-error">Today!</span>`;
    } else if (days <= 7) {
        return `<span class="badge badge-warning">${days} day${days === 1 ? '' : 's'}</span>`;
    } else if (days <= 30) {
        return `<span class="badge badge-primary">${days} days</span>`;
    }
    return '';
}

function renderExamCard(exam) {
    // No stats means the read failed: both values render empty, never as
    // a zero the page does not know (#686, #289's "empty, not a dash").
    const stats = exam.stats || null;
    const subjectText = stats
        ? `${stats.subject_count} subject${stats.subject_count !== 1 ? 's' : ''}`
        : '';
    const loggedText = stats ? `${stats.question_count} logged` : '';
    const dateBadge = getExamDateBadge(exam.exam_date);
    const isSuspended = !exam.is_active;
    const suspendedStyle = isSuspended ? ' style="opacity: 0.6; filter: grayscale(0.5);"' : '';

    // Build utility actions based on active/suspended state
    let utilityActions = '';
    if (isSuspended) {
        utilityActions = `
                <div class="exam-card-actions-utility">
                    <button class="btn btn-ghost btn-sm" onclick="reactivateExam(${exam.id})" title="Reactivate Exam" data-testid="dashboard-exam-${exam.id}-reactivate-btn">
                        ▶️ Reactivate
                    </button>
                    <button class="btn btn-ghost btn-sm btn-danger-text" data-hard-delete-exam-id="${exam.id}" title="Permanently Delete Exam" data-testid="dashboard-exam-${exam.id}-delete-btn" data-tour-anchor="exam-card-delete">
                        🗑️ Delete Permanently
                    </button>
                </div>`;
    } else {
        utilityActions = `
                <div class="exam-card-actions-utility">
                    <button class="btn btn-ghost btn-sm" onclick="editExam(${exam.id})" title="Edit Exam Settings" data-testid="dashboard-exam-${exam.id}-edit-btn">
                        ✏️ Edit
                    </button>
                    <button class="btn btn-ghost btn-sm btn-danger-text" onclick="confirmSuspendExam(${exam.id})" title="Suspend Exam" data-testid="dashboard-exam-${exam.id}-suspend-btn" data-tour-anchor="exam-card-suspend">
                        ⏸️ Suspend
                    </button>
                </div>`;
    }

    return `
        <div class="exam-card" data-exam-id="${exam.id}"${suspendedStyle} data-testid="dashboard-exam-card-${exam.id}" data-tour-anchor="exam-card">
            <div class="exam-card-header">
                <div class="exam-card-icon">📚</div>
                <div class="exam-card-status">
                    ${exam.is_active
                        ? '<span class="badge badge-success">Active</span>'
                        : '<span class="badge badge-gray">Suspended</span>'}
                    ${dateBadge}
                </div>
            </div>

            <h3 class="exam-card-title">${WimiEscape.html(exam.exam_name)}</h3>
            <p class="exam-card-description">
                ${exam.exam_description ? WimiEscape.html(exam.exam_description) : 'No description provided'}
            </p>

            <div class="exam-card-stats">
                <div class="exam-stat">
                    <span class="exam-stat-icon">📅</span>
                    <div>
                        <div class="exam-stat-label">Exam Date</div>
                        <div class="exam-stat-value">${formatDate(exam.exam_date)}</div>
                    </div>
                </div>
                <div class="exam-stat">
                    <span class="exam-stat-icon">📊</span>
                    <div>
                        <div class="exam-stat-label">Subjects</div>
                        <div class="exam-stat-value" data-testid="dashboard-exam-${exam.id}-subject-count">${subjectText}</div>
                    </div>
                </div>
                <div class="exam-stat">
                    <span class="exam-stat-icon">❓</span>
                    <div>
                        <div class="exam-stat-label">Questions</div>
                        <div class="exam-stat-value" data-testid="dashboard-exam-${exam.id}-logged-count">${loggedText}</div>
                    </div>
                </div>
                <div class="exam-stat">
                    <span class="exam-stat-icon">📆</span>
                    <div>
                        <div class="exam-stat-label">Created</div>
                        <div class="exam-stat-value">${formatDate(exam.created_date || exam.created_at)}</div>
                    </div>
                </div>
            </div>

            <div class="exam-card-actions">
                <!-- Primary action - full width -->
                <button class="btn btn-primary exam-card-btn-main" onclick="startNewSession(${exam.id})" data-testid="dashboard-exam-${exam.id}-new-session-btn">
                    📝 New Review Session
                </button>

                <!-- Secondary actions row -->
                <div class="exam-card-actions-row">
                    <button class="btn btn-secondary" onclick="browseEntries(${exam.id})" title="Browse All Entries" data-testid="dashboard-exam-${exam.id}-browse-btn" data-tour-anchor="exam-card-browse">
                        📋 Browse
                    </button>
                    <button class="btn btn-secondary" onclick="viewAnalytics(${exam.id})" title="View Analytics" data-testid="dashboard-exam-${exam.id}-analytics-btn" data-tour-anchor="exam-card-analytics">
                        📈 Analytics
                    </button>
                    <button class="btn btn-secondary" onclick="openExam(${exam.id})" title="Edit Subject Tree" data-testid="dashboard-exam-${exam.id}-subjects-btn" data-tour-anchor="exam-card-subjects">
                        🗂️ Subjects
                    </button>
                </div>

                <!-- Utility actions -->
                ${utilityActions}
            </div>
        </div>
    `;
}

function renderCreateCard() {
    return `
        <a href="wizards/exam_wizard.html" class="exam-card exam-card--create">
            <div class="exam-card-icon">+</div>
            <h3 class="exam-card-title">Create New Exam</h3>
            <p class="exam-card-description">
                Set up a new exam with custom hierarchy and weights
            </p>
        </a>
    `;
}

function renderEmptyState() {
    return `
        <div class="empty-state">
            <div class="empty-state-icon">📋</div>
            <h3 class="empty-state-title">No Exams Yet</h3>
            <p class="empty-state-text">
                Create your first exam to start tracking your mistakes and improving your study strategy.
            </p>
            <a href="wizards/exam_wizard.html" class="btn btn-primary btn-lg empty-state-action" data-testid="dashboard-create-first-exam">
                Create Your First Exam
            </a>
        </div>
    `;
}

function renderLoadingState() {
    return `
        <div class="exam-card--skeleton">
            <div class="skeleton skeleton-icon"></div>
            <div class="skeleton skeleton-title"></div>
            <div class="skeleton skeleton-text"></div>
            <div class="skeleton skeleton-text"></div>
            <div class="skeleton skeleton-stats"></div>
            <div class="skeleton skeleton-button"></div>
        </div>
    `.repeat(3);
}

/**
 * Size the hero to whether this profile has exams (#313).
 *
 * The owner's decision: a first-run profile wants the hero, the 500th
 * launch does not. At 1130x689 the full hero filled about the top half, so
 * the dashboard needed a scroll every launch to reach anything actionable.
 *
 * **One predicate, called from the same branch that picks the empty
 * state.** The expanded hero and "No Exams Yet" are two renderings of one
 * fact, and deriving them separately is how they end up disagreeing — a
 * full welcome above a grid of exam cards, or a compact bar above "Create
 * your first exam". `loadExams()` already decides this once; this reads the
 * same decision rather than asking again.
 *
 * Deliberately NOT called from the error branch. A failed load means we do
 * not know how many exams there are, and the honest answer is to leave the
 * markup's compact default alone rather than guess a welcome.
 *
 * @param {boolean} hasExams Whether this profile has at least one exam,
 *     active or suspended — the same set `getAllExamContexts(false)`
 *     returns, so a profile holding only suspended exams is still a
 *     returning profile and still gets the compact hero.
 */
function applyHeroState(hasExams) {
    LandingState.hasExams = !!hasExams;
    const hero = document.querySelector('.landing-header');
    if (!hero) return;
    hero.classList.toggle('landing-header--compact', !!hasExams);
}


// =========================================================================
// Exam Operations
// =========================================================================

async function loadExams({ quiet = false } = {}) {
    const container = document.getElementById('exams-grid');
    if (!container) return;
    
    LandingState.isLoading = true;
    // #1193 Wave 11: an assistant's redraw keeps the cards on screen while
    // it reads, so nothing flashes and the page does not jump.
    if (!quiet) container.innerHTML = renderLoadingState();
    
    try {
        await api.ready();
        
        // Get all exam contexts
        const exams = await api.getAllExamContexts(false); // Include inactive
        LandingState.exams = exams || [];
        
        // Get stats for each exam (if method exists)
        for (const exam of LandingState.exams) {
            try {
                const stats = await api.getExamContextStats(exam.id);
                exam.stats = stats;
            } catch (e) {
                // The card leaves both counts blank rather than reading a
                // false "0" (#686, #289): a failed read does not know them.
                console.error('Error loading exam stats:', e);
                exam.stats = null;
            }
        }
        
        // Render exams. #313: the hero's size comes off this same
        // predicate -- see applyHeroState for why it is not derived
        // separately.
        if (LandingState.exams.length === 0) {
            applyHeroState(false);
            container.innerHTML = renderEmptyState();
        } else {
            applyHeroState(true);
            const cardsHtml = LandingState.exams.map(renderExamCard).join('');
            container.innerHTML = cardsHtml + renderCreateCard();
            // A listener, not an inline handler (#548): the handler used to
            // carry the exam's name as a JavaScript string inside an HTML
            // attribute, where HTML escaping is undone by the attribute
            // parser before the script reads it, so a name holding ' ran as
            // code. The id is all the button needs; the name is looked up.
            container.querySelectorAll('[data-hard-delete-exam-id]').forEach(btn => {
                btn.addEventListener('click', () => {
                    confirmHardDeleteExam(Number(btn.dataset.hardDeleteExamId));
                });
            });
            drawExamMarks();
        }

    } catch (error) {
        console.error('Error loading exams:', error);
        container.innerHTML = `
            <div class="alert alert-error">
                <strong>Failed to load exams:</strong> ${error.message || 'Unknown error'}
                <br><br>
                <button class="btn btn-secondary" onclick="loadExams()">Retry</button>
            </div>
        `;
    } finally {
        LandingState.isLoading = false;
    }
}

/**
 * The assistant's bubble on an exam it made or changed (#1117 Wave 4,
 * exams.*): under the card's title, with Undo while the exam is as it left
 * it. An exam is edited in the exam wizard, whose save clears the mark.
 */
let examMarksToken = 0;
async function drawExamMarks() {
    const container = document.getElementById('exams-grid');
    if (!container || typeof AssistantMark === 'undefined') return;
    const token = ++examMarksToken;
    const marks = await AssistantMark.fetchMarks('exam', LandingState.exams.map(e => e.id));
    if (token !== examMarksToken) return;
    AssistantMark.unmountAll(container, 'exam-card-mark-');
    AssistantMark.byTarget(marks).forEach((list, examId) => {
        const mark = AssistantMark.newest(list);
        const title = container.querySelector(`.exam-card[data-exam-id="${examId}"] .exam-card-title`);
        if (!mark || !title) return;
        AssistantMark.mount(title, mark, {
            key: `exam-card-mark-${examId}`,
            where: 'after',
            fieldLabel: 'this exam',
            confirm: AssistantMark.confirmFor(mark),
            onUndone: (result) => {
                Toast.success('Undone', (result && result.message) || 'The assistant\'s change was undone.');
                loadExams();
            },
            onRefused: (message) => Toast.warning('Not undone', message)
        });
    });
}

// An assistant made or changed an exam: the cards are redrawn. The
// dashboard holds nothing unsaved.
//
// #1193 Wave 11 (owner, #1199): also an entry or a session, which the exam
// cards count ("N logged") and Quick Analytics reads. Through the shared
// watcher, so a block of results is one redraw; the cards are read again
// in place (no loading state), focus is kept, and a card whose counts
// changed gets the short highlight. Quick Analytics waits while its exam
// menu is open.
function examCardSnapshot() {
    const out = new Map();
    (LandingState.exams || []).forEach(e => out.set(e.id, JSON.stringify(e.stats || null)));
    return out;
}

async function redrawDashboardForAssistant(marks) {
    if (LandingState.isLoading) return false;
    const preview = window.analyticsPreview;
    if (preview && preview.isDropdownOpen) return false;
    const before = examCardSnapshot();
    await AssistantRedraw.keepFocus(async () => {
        await loadExams({ quiet: true });
        if (preview && typeof preview.loadAnalyticsData === 'function'
                && marks.some(m => m.target_kind !== 'exam')) {
            await preview.loadAnalyticsData();
        }
    });
    const changed = [];
    examCardSnapshot().forEach((stats, id) => {
        if (!before.has(id) || before.get(id) !== stats) {
            const card = document.querySelector(`.exam-card[data-exam-id="${Number(id)}"]`);
            if (card) changed.push(card);
        }
    });
    if (changed.length) AssistantRedraw.highlight(changed);
    AssistantRedraw.announce('The assistant changed your data. The dashboard is up to date.');
    return true;
}

if (typeof AssistantRedraw !== 'undefined') {
    AssistantRedraw.watch({
        name: 'dashboard',
        kinds: ['exam', 'entry', 'review_session', 'session'],
        redraw: redrawDashboardForAssistant
    });
}

function openExam(examId) {
    // Navigate to the tree editor for this exam
    window.location.href = `tree_editor.html?exam_id=${examId}`;
}

function startNewSession(examId) {
    // Navigate to the session setup page for this exam
    window.location.href = `session_setup.html?exam_id=${examId}`;
}

function browseEntries(examId) {
    // Navigate to the entry browser for this exam
    window.location.href = `entry_browser.html?exam=${examId}`;
}

function viewAnalytics(examId) {
    // Navigate to the analytics dashboard for this exam
    window.location.href = `analytics_dashboard.html?exam=${examId}`;
}

function editExam(examId) {
    // Navigate to the wizard in edit mode
    window.location.href = `wizards/exam_wizard.html?edit=${examId}`;
}

function confirmSuspendExam(examId) {
    const exam = LandingState.exams.find(e => e.id === examId);
    if (exam) {
        SuspendModal.open(exam);
    }
}

async function reactivateExam(examId) {
    try {
        await api.reactivateExamContext(examId);
        Toast.success('Exam Reactivated', 'The exam has been reactivated.');
        await loadExams();
    } catch (error) {
        console.error('Error reactivating exam:', error);
        Toast.error('Reactivation Failed', error.message || 'Could not reactivate the exam.');
    }
}

async function confirmHardDeleteExam(examId, examName) {
    if (examName === undefined) {
        const exam = LandingState.exams.find(e => e.id === examId);
        examName = exam ? exam.exam_name : '';
    }
    if (!confirm('Are you sure you want to permanently delete "' + examName + '"? This will remove all sessions, entries, and data. This cannot be undone.')) {
        return;
    }
    try {
        await api.hardDeleteExamContext(examId);
        Toast.success('Exam Deleted', 'The exam has been permanently deleted.');
        await loadExams();
    } catch (error) {
        console.error('Error permanently deleting exam:', error);
        Toast.error('Delete Failed', error.message || 'Could not permanently delete the exam.');
    }
}

// =========================================================================
// Profile Chip (header, links to the profile picker)
// =========================================================================

function profileChipInitials(displayName, username) {
    const source = (displayName || username || '?').trim();
    const words = source.split(/\s+/).filter(Boolean);
    if (words.length >= 2) {
        return (words[0][0] + words[1][0]).toUpperCase();
    }
    return source.slice(0, 2).toUpperCase();
}

async function loadProfileChip() {
    const chip = document.getElementById('profileChip');
    if (!chip) return;
    try {
        await api.ready();
        const data = await api.getCurrentProfile();
        const profile = data && data.profile;
        if (!profile) return; // no loaded user — keep the chip hidden

        const avatarEl = document.getElementById('profileChipAvatar');
        const nameEl = document.getElementById('profileChipName');
        if (avatarEl) avatarEl.textContent = profileChipInitials(profile.display_name, profile.username);
        if (nameEl) nameEl.textContent = profile.display_name || profile.username;
        chip.title = `Switch profile (currently ${profile.display_name || profile.username})`;
        chip.classList.remove('hidden');
    } catch (error) {
        // Fail soft: profile bridge unavailable or no master DB — no chip.
        console.warn('Profile chip unavailable:', error);
    }
}

// =========================================================================
// Status Initialization
// =========================================================================

async function initializeStatus() {
    try {
        await api.ready();
        
        // Update API status
        const apiStatus = document.getElementById('api-status');
        if (apiStatus) {
            apiStatus.classList.add('connected');
        }
        
        // Check database connection
        const connection = await api.checkConnection();
        const dbStatus = document.getElementById('db-status');
        if (dbStatus) {
            if (connection.user_db_connected) {
                dbStatus.classList.add('connected');
            } else {
                dbStatus.classList.add('disconnected');
            }
        }
        
        // Get app info
        const appInfo = await api.getAppInfo();
        const versionEl = document.getElementById('app-version');
        if (versionEl) {
            versionEl.textContent = `Version: ${appInfo.version} (Phase ${appInfo.phase})`;
        }
        
    } catch (error) {
        console.error('Error initializing status:', error);
        document.getElementById('api-status')?.classList.add('disconnected');
        document.getElementById('db-status')?.classList.add('disconnected');
    }
}

// =========================================================================
// Page Initialization
// =========================================================================

async function initializeLandingPage() {
    console.log('🚀 Initializing landing page...');
    
    // Initialize modal
    SuspendModal.init();
    
    // Initialize status
    await initializeStatus();

    // Profile chip in the header (fails soft when no profile is loaded)
    await loadProfileChip();
    
    // Load analytics preview
    await loadAnalyticsPreview();
    
    // Load exams
    await loadExams();

    // Not awaited: a folder look can take as long as the cloud client does,
    // and nothing on the dashboard waits for it.
    checkFolderSyncAtStartup();

    // The first-run tour (#430), after the exams and Quick Analytics have
    // rendered, because every anchor on this page is drawn by JS. Behind a
    // typeof check and a try, so a broken tour can never break the dashboard.
    try {
        if (typeof WimiTour !== 'undefined') {
            // hasExams is null when the exams did not load. `=== true` folds
            // that into false deliberately: the failed-load branch paints
            // neither the Create button nor an exam card, so the fork step
            // has nothing to point at and waits (see anchorFor in tour.js).
            WimiTour.registerPredicate('has-exams', () => LandingState.hasExams === true);
            WimiTour.start('dashboard');
        }
    } catch (e) {
        console.error('Tour failed to start:', e);
    }

    console.log('✅ Landing page initialized');
}

// =========================================================================
// Folder sync notice (#148)
// =========================================================================

/**
 * What the student must act on, from one status look, or null.
 *
 * Four states earn a notice, in this order: this computer's copy was set
 * aside elsewhere; two copies are waiting to be chosen between; a choice was
 * made here and never sent; a newer copy from another computer builds on
 * this one (#151). "Nothing new" is not one of them -- the
 * folder cannot tell us that, and a banner saying so would be the green
 * tick #123 forbids.
 */
function folderSyncNoticeText(status) {
    if (!status || !status.linked) return null;
    const forks = status.forks || [];
    if (status.pending_state === 'folder_moved') {
        return 'You chose which copy of this profile to keep, but another computer '
            + 'has sent a copy since. Nothing was sent from here - look at the copies again.';
    }
    if (forks.some(f => f.set_aside && !f.resolved_here)) {
        const by = (status.relation_detail && status.relation_detail.device_name) || 'Another computer';
        return by + ' kept its own copy of this profile instead of this computer\u2019s. '
            + 'Nothing has been removed here - choose which copy you want.';
    }
    if (forks.some(f => !f.resolved_here)) {
        return 'Two of your computers changed this profile independently. '
            + 'Nothing is lost - choose which copy to keep.';
    }
    if (status.pending) {
        return 'You chose which copy of this profile to keep, but have not sent it yet. '
            + 'Your other computer will keep seeing two copies until you do.';
    }
    // #151, owner's decision: the moment a student sits down at the second
    // computer is exactly when they would otherwise start on a stale copy --
    // and every entry added then turns a catch-up into a choice.
    if (status.base_relation === 'behind') {
        const from = (status.relation_detail && status.relation_detail.device_name) || 'your other computer';
        // Three states, as the Settings panel reads them (#499): changes
        // found, none found, and could not look. An unchecked comparison
        // has an empty `differs`, so it must not share the "none found"
        // sentence -- that is the confident advice given where WIMI does
        // not know.
        const changes = status.local_changes || {};
        const changed = changes.checked && (changes.differs || []).length > 0;
        let advice;
        if (changed) {
            advice = 'This computer has changes of its own since it last synced - open sync settings to choose what to keep.';
        } else if (changes.checked) {
            advice = 'Take it before adding work here, or the two copies will need choosing between.';
        } else {
            advice = 'WIMI could not check whether this computer has changes of its own since it last synced - open sync settings before taking it.';
        }
        return 'A newer copy of this profile from ' + from + ' is in the sync folder. ' + advice;
    }
    return null;
}

async function checkFolderSyncAtStartup() {
    const box = document.getElementById('sync-notice');
    const text = document.getElementById('sync-notice-text');
    if (!box || !text || typeof api.runFolderSyncStartupCheck !== 'function') return;
    let status = null;
    try {
        await api.ready();
        status = await api.runFolderSyncStartupCheck();
    } catch (e) {
        // No profile, no master database, or an unreadable folder. The
        // Settings panel reports folder problems in full; a dashboard banner
        // for them would fire on every flaky network.
        console.warn('folder sync startup check:', e);
        return;
    }
    const message = folderSyncNoticeText(status);
    if (!message) return;
    text.textContent = message;
    box.hidden = false;
    const dismiss = document.getElementById('sync-notice-dismiss');
    if (dismiss) dismiss.addEventListener('click', () => { box.hidden = true; }, { once: true });
}

// =========================================================================
// Expose Global Functions for onclick handlers
// =========================================================================

window.openExam = openExam;
window.startNewSession = startNewSession;
window.browseEntries = browseEntries;
window.editExam = editExam;
window.confirmSuspendExam = confirmSuspendExam;
window.reactivateExam = reactivateExam;
window.confirmHardDeleteExam = confirmHardDeleteExam;
window.loadExams = loadExams;

// =========================================================================
// Page Initialization - Run when DOM is ready
// =========================================================================

document.addEventListener('DOMContentLoaded', initializeLandingPage);

// Listen for exam creation events (from wizard)
window.addEventListener('wimi:exam-created', () => {
    Toast.success('Exam Created', 'Your new exam has been set up successfully.');
    loadExams();
});

// Refresh exam cards when the user returns from question_entry / session pages.
// bfcache-restored navigations skip DOMContentLoaded, so we listen for pageshow.
window.addEventListener('pageshow', (e) => {
    if (e.persisted) loadExams();
});

// Refresh when an entry is created or updated elsewhere in the app.
if (window.eventBus && typeof window.eventBus.on === 'function') {
    window.eventBus.on('entry:saved', () => loadExams());
}
