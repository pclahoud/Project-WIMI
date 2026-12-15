/**
 * WIMI Analytics Preview Component
 * Phase 6 Stage 14 - Landing page analytics widget
 * 
 * Displays a compact analytics summary on the landing page with:
 * - Exam filter dropdown
 * - Quick stats (this week, top system, top topic, top mistake, streak)
 * - Goal progress bar
 * - Top insight
 * - Link to full analytics dashboard (filtered by selected exam)
 */

class AnalyticsPreview {
    constructor(containerId) {
        this.container = document.getElementById(containerId);
        this.data = null;
        this.exams = [];
        this.selectedExamId = null; // null = "All Exams"
        this.isDropdownOpen = false;
    }
    
    /**
     * Initialize the component - load exams first, then analytics
     */
    async load() {
        if (!this.container) return;
        
        this.renderLoading();
        
        try {
            // First load available exams
            await this.loadExams();

            // #831: the preview's Include correct answers switch.
            if (typeof IncludeCorrectSwitch !== 'undefined') {
                await IncludeCorrectSwitch.load();
            }
            
            // Then load analytics data
            await this.loadAnalyticsData();
            
        } catch (error) {
            console.error('Error loading analytics preview:', error);
            this.renderError();
        }
    }
    
    /**
     * Load available exam contexts
     */
    async loadExams() {
        try {
            const exams = await api.getAllExamContexts(true); // active only
            this.exams = exams || [];
        } catch (error) {
            console.warn('Failed to load exams:', error);
            this.exams = [];
        }
    }
    
    /**
     * Load analytics data for the selected exam
     */
    /** Whether the preview counts correct answers too (#831). The streak
     *  and the goal are activity and ignore it. */
    includeCorrect() {
        return typeof IncludeCorrectSwitch !== 'undefined'
            && IncludeCorrectSwitch.isOn('dashboard.preview');
    }

    async loadAnalyticsData() {
        try {
            const examId = this.selectedExamId;
            const includeCorrect = this.includeCorrect();
            
            // Load all data in parallel
            const [overview, tops, tags, goals, streak, insights] = await Promise.all([
                this.safeApiCall(() => api.getAnalyticsOverview(examId, null, includeCorrect)),
                this.safeApiCall(() => api.getTopSystemAndTopic({ examContextId: examId, includeCorrect })),
                this.safeApiCall(() => api.getTagAnalytics({ examContextId: examId, includeCorrect })),
                this.safeApiCall(() => api.getUserGoals({ examContextId: examId })),
                this.safeApiCall(() => api.getStreakInfo({ examContextId: examId })),
                this.safeApiCall(() => api.getPatternsAndInsights({ examContextId: examId, limit: 1, includeCorrect }))
            ]);
            
            // Debug logging
            console.log('[AnalyticsPreview] Loaded data:', {
                examId,
                overview,
                tops,
                tags,
                goals,
                streak,
                insights
            });
            
            // Aggregate goals when viewing "All Exams"
            let aggregatedGoal = this.aggregateGoals(goals, examId);
            
            // Top system and Top topic (#709, owner's option c). They were one
            // "Top subject" read off get_subject_analytics()[0], which never
            // ranked a system with no direct tag of its own. Each is null when
            // there is nothing to rank, or when the call failed.
            const topSystem = (tops && tops.top_system) || null;
            const topTopic = (tops && tops.top_topic) || null;
            
            // Extract top tag - handle different response structures
            let topTag = null;
            if (tags) {
                const tagArray = tags.top_tags || tags;
                if (Array.isArray(tagArray) && tagArray.length > 0) {
                    topTag = tagArray[0];
                }
            }
            
            // Extract top insight. get_patterns_and_insights returns a list
            // sorted warnings first; [0] is the one Patterns & Insights on the
            // analytics dashboard draws first. Its keys are title /
            // description / severity -- there is no message or detail (#545).
            let topInsight = null;
            if (Array.isArray(insights) && insights.length > 0) {
                topInsight = insights[0];
            }
            
            this.data = {
                overview: overview || {},
                topSystem: topSystem,
                topTopic: topTopic,
                topTag: topTag,
                goal: aggregatedGoal,
                streak: streak || {},
                insight: topInsight
            };
            
            this.render();
        } catch (error) {
            console.error('Error loading analytics data:', error);
            this.renderError();
        }
    }
    
    /**
     * Safely call an API method, returning null on error
     */
    async safeApiCall(apiCall) {
        try {
            return await apiCall();
        } catch (error) {
            console.warn('Analytics preview API call failed:', error);
            return null;
        }
    }
    
    /**
     * Aggregate goals for "All Exams" view.
     * When viewing all exams, sum up current_value and target_value across all goals.
     * When viewing a specific exam, return just that exam's goal.
     * 
     * @param {Array|null} goals - Array of goal objects from API
     * @param {number|null} examId - Currently selected exam ID (null for "All Exams")
     * @returns {object|null} Aggregated goal object or null if no goals
     */
    aggregateGoals(goals, examId) {
        // Handle null/empty cases
        if (!goals) return null;
        
        const goalsArray = Array.isArray(goals) ? goals : [goals];
        if (goalsArray.length === 0) return null;
        
        // If viewing a specific exam, return just that exam's goal
        if (examId !== null) {
            // Find the goal for this specific exam
            const examGoal = goalsArray.find(g => g.exam_context_id === examId);
            return examGoal || null;
        }
        
        // Viewing "All Exams" - aggregate all goals
        let totalCurrent = 0;
        let totalTarget = 0;
        let allComplete = true;
        
        for (const goal of goalsArray) {
            const current = goal.current_value || goal.achieved || 0;
            const target = goal.target_value || goal.target || 0;
            
            totalCurrent += current;
            totalTarget += target;
            
            // Track if all individual goals are complete
            if (current < target) {
                allComplete = false;
            }
        }
        
        // If no targets set, return null
        if (totalTarget === 0) return null;
        
        // Calculate aggregated progress
        const progressPct = (totalCurrent / totalTarget) * 100;
        const isComplete = totalCurrent >= totalTarget;
        
        console.log('[AnalyticsPreview] Aggregated goals:', {
            goalsCount: goalsArray.length,
            totalCurrent,
            totalTarget,
            progressPct: progressPct.toFixed(1),
            isComplete
        });
        
        return {
            current_value: totalCurrent,
            target_value: totalTarget,
            progress_pct: progressPct,
            is_complete: isComplete,
            is_aggregated: true,  // Flag to indicate this is an aggregated goal
            goal_count: goalsArray.length
        };
    }
    
    /**
     * Handle exam selection change
     */
    async onExamChange(examId) {
        this.selectedExamId = examId ? parseInt(examId) : null;
        this.isDropdownOpen = false;
        
        // Show loading in stats area while keeping header
        const statsContainer = this.container.querySelector('.analytics-preview-stats');
        if (statsContainer) {
            statsContainer.innerHTML = `
                ${this.renderSkeletonStat()}
                ${this.renderSkeletonStat()}
                ${this.renderSkeletonStat()}
                ${this.renderSkeletonStat()}
            `;
        }
        
        await this.loadAnalyticsData();
    }
    
    /**
     * Toggle dropdown open/close
     */
    toggleDropdown() {
        this.isDropdownOpen = !this.isDropdownOpen;
        const dropdown = this.container.querySelector('.custom-select');
        if (dropdown) {
            dropdown.classList.toggle('open', this.isDropdownOpen);
        }
    }
    
    /**
     * Close dropdown when clicking outside
     */
    setupClickOutside() {
        document.addEventListener('click', (e) => {
            const dropdown = this.container.querySelector('.custom-select');
            if (dropdown && !dropdown.contains(e.target)) {
                this.isDropdownOpen = false;
                dropdown.classList.remove('open');
            }
        });
    }
    
    /**
     * Navigate to full analytics report
     */
    viewFullReport() {
        let url = 'analytics_dashboard.html';
        if (this.selectedExamId) {
            url += `?exam=${this.selectedExamId}`;
        }
        window.location.href = url;
    }
    
    /**
     * Render loading state
     *
     * The "Quick Analytics" title is an `h2` in all four render paths
     * (loading, error, empty, populated) and must stay one (#317). This
     * block renders into `#analytics-preview-container`, which sits in
     * `index.html` ABOVE the `h2` of "Your Exams" -- so an `h3` here made
     * the dashboard's *rendered* outline skip `h1 -> h3` while the page's
     * markup stayed clean, which is why `tests/test_heading_order.py`
     * cannot see it and
     * `tests/wimi_test/scenarios/test_heading_levels_descend.py` can.
     *
     * The size comes from `.analytics-preview-title` in
     * `analytics_preview.css`, so the level is free to be the one the
     * outline implies rather than the one that looks right.
     */
    renderLoading() {
        this.container.innerHTML = `
            <div class="analytics-preview analytics-preview--loading">
                <div class="analytics-preview-header">
                    <h2 class="analytics-preview-title">
                        <span class="analytics-preview-icon">📊</span>
                        Quick Analytics
                    </h2>
                </div>
                <div class="analytics-preview-content">
                    <div class="analytics-preview-stats">
                        ${this.renderSkeletonStat()}
                        ${this.renderSkeletonStat()}
                        ${this.renderSkeletonStat()}
                        ${this.renderSkeletonStat()}
                        ${this.renderSkeletonStat()}
                    </div>
                </div>
            </div>
        `;
    }
    
    /**
     * Render skeleton stat card for loading
     */
    renderSkeletonStat() {
        return `
            <div class="preview-stat preview-stat--skeleton">
                <div class="skeleton skeleton-label"></div>
                <div class="skeleton skeleton-value"></div>
            </div>
        `;
    }
    
    /**
     * Render error state
     */
    renderError() {
        // The h2 below is the level the dashboard's outline implies,
        // not a size choice -- see renderLoading's note (#317).
        this.container.innerHTML = `
            <div class="analytics-preview analytics-preview--error">
                <div class="analytics-preview-header">
                    <h2 class="analytics-preview-title">
                        <span class="analytics-preview-icon">📊</span>
                        Quick Analytics
                    </h2>
                </div>
                <div class="analytics-preview-content">
                    <p class="analytics-preview-error-text">Unable to load analytics data</p>
                    <button class="btn btn-secondary btn-sm" onclick="window.analyticsPreview?.load()">
                        Retry
                    </button>
                </div>
            </div>
        `;
    }
    
    /**
     * The tour's two Quick Analytics steps are about choosing between exams
     * and opening one exam's report, so they point at a control only once
     * the profile has an exam. On a true first run the dashboard's one step
     * is the one that says to create it (#682).
     */
    tourAnchor(name) {
        return this.exams && this.exams.length ? ` data-tour-anchor="${name}"` : '';
    }

    /**
     * Render empty state when no data exists
     */
    renderEmpty() {
        const selectedExamName = this.getSelectedExamName();
        
        // The h2 below is the level the dashboard's outline implies,
        // not a size choice -- see renderLoading's note (#317).
        this.container.innerHTML = `
            <div class="analytics-preview analytics-preview--empty">
                <div class="analytics-preview-header">
                    <h2 class="analytics-preview-title">
                        <span class="analytics-preview-icon">📊</span>
                        Quick Analytics
                    </h2>
                    <div class="analytics-preview-actions">
                        ${this.renderExamDropdown()}
                        <button class="btn btn-primary btn-sm analytics-preview-report-btn" onclick="window.analyticsPreview?.viewFullReport()" data-testid="dashboard-analytics-report-link"${this.tourAnchor('dashboard-preview-report-link')}>
                            View Full Report →
                        </button>
                    </div>
                </div>
                <div class="analytics-preview-content">
                    <div class="analytics-preview-empty-state">
                        <span class="analytics-preview-empty-icon">📝</span>
                        <p>No entries logged yet${selectedExamName ? ` for ${WimiEscape.html(selectedExamName)}` : ''}</p>
                        <p class="analytics-preview-empty-hint">
                            Create a review session to start tracking your mistakes
                        </p>
                    </div>
                </div>
            </div>
        `;
        
        this.setupDropdownListeners();
    }
    
    /**
     * Get the name of the currently selected exam
     */
    getSelectedExamName() {
        if (!this.selectedExamId) return null;
        const exam = this.exams.find(e => e.id === this.selectedExamId);
        return exam ? exam.exam_name : null;
    }
    
    /**
     * Render the exam filter dropdown
     */
    renderExamDropdown() {
        const selectedExam = this.exams.find(e => e.id === this.selectedExamId);
        const displayText = selectedExam ? selectedExam.exam_name : 'All Exams';
        
        let optionsHtml = `
            <div class="custom-select-option ${!this.selectedExamId ? 'selected' : ''}" 
                 data-value="" 
                 tabindex="0"
                 role="option">
                All Exams
            </div>
        `;
        
        this.exams.forEach(exam => {
            const isSelected = exam.id === this.selectedExamId;
            optionsHtml += `
                <div class="custom-select-option ${isSelected ? 'selected' : ''}" 
                     data-value="${exam.id}" 
                     tabindex="0"
                     role="option">
                    ${WimiEscape.html(exam.exam_name)}
                </div>
            `;
        });
        
        return `
            <div class="custom-select analytics-exam-select ${this.isDropdownOpen ? 'open' : ''}" data-select="exam-filter" data-testid="dashboard-analytics-exam-filter">
                <div class="custom-select-trigger" tabindex="0" role="combobox" aria-expanded="${this.isDropdownOpen}" data-testid="dashboard-analytics-exam-filter-trigger"${this.tourAnchor('dashboard-preview-exam-filter')}>
                    <span class="custom-select-value">${WimiEscape.html(displayText)}</span>
                    <span class="custom-select-arrow">▼</span>
                </div>
                <div class="custom-select-options" role="listbox">
                    ${optionsHtml}
                </div>
            </div>
        `;
    }
    
    /**
     * Setup dropdown event listeners
     */
    setupDropdownListeners() {
        const dropdown = this.container.querySelector('.custom-select');
        if (!dropdown) return;
        
        const trigger = dropdown.querySelector('.custom-select-trigger');
        const options = dropdown.querySelectorAll('.custom-select-option');
        
        // Toggle on trigger click
        trigger?.addEventListener('click', (e) => {
            e.stopPropagation();
            this.toggleDropdown();
        });
        
        // Handle keyboard on trigger
        trigger?.addEventListener('keydown', (e) => {
            if (e.key === 'Enter' || e.key === ' ') {
                e.preventDefault();
                this.toggleDropdown();
            }
        });
        
        // Option selection
        options.forEach(option => {
            option.addEventListener('click', (e) => {
                e.stopPropagation();
                const value = option.dataset.value;
                this.onExamChange(value);
            });
            
            option.addEventListener('keydown', (e) => {
                if (e.key === 'Enter' || e.key === ' ') {
                    e.preventDefault();
                    const value = option.dataset.value;
                    this.onExamChange(value);
                }
            });
        });
        
        // Close on outside click
        this.setupClickOutside();
    }
    
    /**
     * Main render method
     */
    render() {
        const { overview, topSystem, topTopic, topTag, goal, streak, insight } = this.data;
        
        // Check if there's any data to show
        const totalEntries = overview?.total_entries || overview?.completed_entries || 0;
        const hasData = totalEntries > 0;
        
        if (!hasData) {
            this.renderEmpty();
            return;
        }
        
        // The h2 below is the level the dashboard's outline implies,
        // not a size choice -- see renderLoading's note (#317).
        this.container.innerHTML = `
            <div class="analytics-preview">
                <div class="analytics-preview-header">
                    <h2 class="analytics-preview-title">
                        <span class="analytics-preview-icon">📊</span>
                        Quick Analytics
                    </h2>
                    <div class="analytics-preview-actions">
                        ${this.renderExamDropdown()}
                        <button class="btn btn-primary btn-sm analytics-preview-report-btn" onclick="window.analyticsPreview?.viewFullReport()" data-testid="dashboard-analytics-report-link"${this.tourAnchor('dashboard-preview-report-link')}>
                            View Full Report →
                        </button>
                    </div>
                </div>
                
                <div class="analytics-preview-content">
                    <!-- Stats Row -->
                    <div class="analytics-preview-stats">
                        ${this.renderThisWeekStat(overview)}
                        ${this.renderTopSubjectStat('Top system', topSystem, 'dashboard-preview-top-system')}
                        ${this.renderTopSubjectStat('Top topic', topTopic, 'dashboard-preview-top-topic')}
                        ${this.renderTopTagStat(topTag)}
                        ${this.renderStreakStat(streak)}
                    </div>
                    
                    <!-- Goal Progress -->
                    ${this.renderGoalProgress(goal)}
                    
                    <!-- Top Insight -->
                    ${this.renderTopInsight(insight)}
                </div>
            </div>
        `;
        this.mountIncludeCorrectSwitch();
        
        this.setupDropdownListeners();
    }
    
    /**
     * The preview's Include correct answers switch (#831), in the header's
     * actions. render() replaces the header, so a change that reloads the
     * preview gives focus back to the new box.
     */
    mountIncludeCorrectSwitch() {
        if (typeof IncludeCorrectSwitch === 'undefined') return;
        const host = this.container.querySelector('.analytics-preview-actions');
        const label = IncludeCorrectSwitch.mount(host, 'dashboard.preview', () => {
            this.refocusSwitch = true;
            return this.loadAnalyticsData();
        });
        if (label && this.refocusSwitch) {
            this.refocusSwitch = false;
            label.querySelector('input')?.focus();
        }
    }

    /**
     * Render "This Week" stat card
     */
    renderThisWeekStat(overview) {
        const thisWeek = overview?.this_week || 0;
        const lastWeek = overview?.last_week || 0;
        const change = thisWeek - lastWeek;
        
        let trendHtml = '';
        // Neutral, as on the analytics dashboard (#470, owner's decision
        // 2026-10-07): entries logged is what the goal and the streak reward
        // and what Insights calls a concern, so the change carries no colour
        // that would side with either. U+2212 for the minus.
        if (change !== 0) {
            const sign = change > 0 ? '+' : '\u2212';
            trendHtml = `<span class="preview-stat-trend">${sign}${Math.abs(change)} vs last</span>`;
        }
        
        return `
            <div class="preview-stat" data-tour-anchor="dashboard-preview-this-week">
                <span class="preview-stat-label">This Week</span>
                <span class="preview-stat-value">${thisWeek}</span>
                <span class="preview-stat-subtitle">entries</span>
                ${trendHtml}
            </div>
        `;
    }
    
    /**
     * Render the "Top system" or "Top topic" stat card (#709).
     *
     * `top` is one half of get_top_system_and_topic's payload:
     * { subject_id, subject_name, entry_count }, or null when there is
     * nothing to rank. A system's count is the entries anywhere in its
     * branch, each counted once; a topic's is the entries tagged on it
     * directly. Null draws an EMPTY value -- not a dash and not 0, which
     * would both read as a figure (#289).
     */
    renderTopSubjectStat(label, top, testId) {
        if (!top || !top.subject_name) {
            return `
                <div class="preview-stat" data-testid="${testId}">
                    <span class="preview-stat-label">${label}</span>
                    <span class="preview-stat-value preview-stat-value--text preview-stat-value--empty"></span>
                </div>
            `;
        }

        const name = WimiEscape.html(top.subject_name);
        const count = Number(top.entry_count) || 0;
        const noun = count === 1 ? 'entry' : 'entries';

        return `
            <div class="preview-stat" data-testid="${testId}">
                <span class="preview-stat-label">${label}</span>
                <span class="preview-stat-value preview-stat-value--text" title="${name}">
                    ${name}
                </span>
                <span class="preview-stat-subtitle">(${count} ${noun})</span>
            </div>
        `;
    }

    /**
     * Render "Top Mistake" stat card
     */
    renderTopTagStat(topTag) {
        if (!topTag) {
            return `
                <div class="preview-stat" data-testid="dashboard-preview-top-mistake">
                    <span class="preview-stat-label">Top Mistake</span>
                    <span class="preview-stat-value preview-stat-value--text preview-stat-value--empty">—</span>
                    <span class="preview-stat-subtitle">no data</span>
                </div>
            `;
        }
        
        // Handle different possible field names
        const rawName = topTag.tag_name || topTag.name || '—';
        const count = topTag.count || topTag.entry_count || 0;
        
        return `
            <div class="preview-stat" data-testid="dashboard-preview-top-mistake">
                <span class="preview-stat-label">Top Mistake</span>
                <span class="preview-stat-value preview-stat-value--text" title="${WimiEscape.html(rawName)}">
                    ${WimiEscape.html(rawName)}
                </span>
                <span class="preview-stat-subtitle">(${count} entries)</span>
            </div>
        `;
    }
    
    /**
     * Render "Streak" stat card
     */
    renderStreakStat(streak) {
        const currentStreak = streak?.current_streak || 0;
        const atRisk = streak?.streak_at_risk || false;
        
        return `
            <div class="preview-stat ${atRisk ? 'preview-stat--warning' : ''}" data-tour-anchor="dashboard-preview-streak">
                <span class="preview-stat-label">Streak</span>
                <span class="preview-stat-value">
                    <span class="preview-stat-streak-icon">🔥</span>
                    ${currentStreak}
                </span>
                <span class="preview-stat-subtitle">day${currentStreak !== 1 ? 's' : ''}</span>
                ${atRisk ? '<span class="preview-stat-warning">At risk!</span>' : ''}
            </div>
        `;
    }
    
    /**
     * Render goal progress bar
     */
    renderGoalProgress(goal) {
        if (!goal) {
            return `
                <div class="analytics-preview-goal analytics-preview-goal--empty">
                    <span class="goal-icon">🎯</span>
                    <span class="goal-text">No weekly goal set</span>
                    <a href="analytics_dashboard.html#goals" class="goal-set-link">Set a goal →</a>
                </div>
            `;
        }
        
        const current = goal.current_value || goal.achieved || 0;
        const target = goal.target_value || goal.target || 20;
        const progress = Math.min(100, goal.progress_pct || (current / target * 100));
        const isComplete = goal.is_complete || current >= target;
        
        // Show "Combined" label when viewing aggregated goals from multiple exams
        const isAggregated = goal.is_aggregated && goal.goal_count > 1;
        const goalLabel = isAggregated 
            ? `Weekly Goals (${goal.goal_count} exams):` 
            : 'Weekly Goal:';
        
        return `
            <div class="analytics-preview-goal ${isAggregated ? 'analytics-preview-goal--aggregated' : ''}">
                <div class="goal-header">
                    <span class="goal-icon">🎯</span>
                    <span class="goal-label">${goalLabel}</span>
                    <span class="goal-progress-text">${current}/${target}</span>
                    <span class="goal-percent">(${Math.round(progress)}%)</span>
                    ${isComplete ? '<span class="goal-complete-badge">✓</span>' : ''}
                </div>
                <div class="goal-progress-bar">
                    <div class="goal-progress-fill ${isComplete ? 'complete' : ''}" style="width: ${progress}%"></div>
                </div>
            </div>
        `;
    }
    
    /**
     * Render top insight.
     *
     * The insight objects come from `get_patterns_and_insights` and carry
     * `title`, `description`, `severity` ('warning' | 'info' | 'success'),
     * `type` (an identifier such as 'STREAK_AT_RISK') and `actionable`.
     * This read `message || detail`, neither of which exists, so the line
     * never drew (#545). It now draws the same title and description that
     * Patterns & Insights on the analytics dashboard draws for the same
     * object, with the same severity icon.
     *
     * The colour keys on `severity`, never `type`: `type` is an upper-case
     * identifier no stylesheet rule matches. An unknown severity falls back
     * to info. Title and description carry subject and tag names, so both
     * are escaped (#546's hazard).
     */
    renderTopInsight(insight) {
        if (!insight) {
            return '';
        }

        const title = insight.title || '';
        const description = insight.description || '';
        if (!title && !description) {
            return '';
        }

        // Mirrors renderInsights' map in analytics_dashboard.js, which this
        // page does not load.
        const icons = {
            warning: '\u26a0\ufe0f',
            info: '\u2139\ufe0f',
            success: '\u2713'
        };
        const severity = Object.prototype.hasOwnProperty.call(icons, insight.severity)
            ? insight.severity
            : 'info';

        const titleHtml = title
            ? `<strong class="insight-title">${WimiEscape.html(title)}</strong>`
            : '';
        const descriptionHtml = description
            ? `<span class="insight-description">${WimiEscape.html(description)}</span>`
            : '';
        const gap = title && description ? ' ' : '';

        return `
            <div class="analytics-preview-insight insight-card--${severity}">
                <span class="insight-icon" aria-hidden="true">${icons[severity]}</span>
                <span class="insight-message">${titleHtml}${gap}${descriptionHtml}</span>
            </div>
        `;
    }

}

// Export for use in landing page
window.AnalyticsPreview = AnalyticsPreview;
