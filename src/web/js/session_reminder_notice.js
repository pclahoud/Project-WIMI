/**
 * Dashboard reminder for planned sessions (#778 Wave 3, owner decision 7).
 *
 * The v1 reminder is this notice and nothing else: WIMI runs only while the
 * student runs it, so a desktop toast could not fire while it is closed, and
 * nothing here pretends otherwise. It shows the plans due TODAY and the plans
 * OVERDUE (dated before today and still planned; a missed plan stays planned
 * until the student acts, decision 3), once per profile per launch: Dismiss
 * is recorded on the bridge, not in a column (`dismissSessionReminders`).
 *
 * Self-initialising and additive, the assessment offer's shape: index.html
 * links this after landing.js, the markup ships `hidden`, and it is revealed
 * only once `getSessionReminders` has answered, so a failed read paints
 * nothing (#151). Built with textContent; the plan titles are the student's
 * own text.
 *
 * Days arrive as YYYY-MM-DD strings from the bridge and are shown as such;
 * no Date is built from them, so this module needs no LocalDate link.
 */
(function () {
    'use strict';

    function $(id) { return document.getElementById(id); }

    // A plan dict carries exam_context_id and no exam name, so an untitled
    // plan is named from the profile's exams, read once in load(). Without a
    // title or an exam the sentences are worded to need no name (#1057: the
    // old fallback read "You planned a planned session for today").
    let examNames = new Map();

    function examName(plan) {
        return plan.exam_context_id ? examNames.get(plan.exam_context_id) || null : null;
    }

    function describe(rem) {
        const due = rem.due_today || [];
        const overdue = rem.overdue || [];
        const parts = [];
        if (due.length === 1) {
            const at = due[0].planned_start_time ? ' at ' + due[0].planned_start_time : '';
            const exam = examName(due[0]);
            if (due[0].title) parts.push('You planned ' + due[0].title + ' for today' + at + '.');
            else if (exam) parts.push('You planned a ' + exam + ' session for today' + at + '.');
            else parts.push('You have a session planned for today' + at + '.');
        } else if (due.length > 1) {
            parts.push('You planned ' + due.length + ' sessions for today.');
        }
        if (overdue.length === 1) {
            const name = overdue[0].title || examName(overdue[0]);
            parts.push('A session you planned for ' + overdue[0].planned_date
                + (name ? ' (' + name + ')' : '') + ' has not happened yet.');
        } else if (overdue.length > 1) {
            parts.push(overdue.length + ' planned sessions are overdue; the oldest was for ' + overdue[0].planned_date + '.');
        }
        return parts.join(' ');
    }

    function calendarHref(plan) {
        return 'calendar.html' + (plan.planned_date ? '?date=' + encodeURIComponent(plan.planned_date) : '');
    }

    function startHref(plan) {
        // A series occurrence has no row yet; the calendar materialises it on
        // Start, so send the student there instead of to session setup, on
        // the plan's own day rather than today (#1057).
        if (plan.id === null || plan.id === undefined) return calendarHref(plan);
        const q = 'planned_id=' + encodeURIComponent(plan.id)
            + (plan.exam_context_id ? '&exam_id=' + encodeURIComponent(plan.exam_context_id) : '');
        return 'session_setup.html?' + q;
    }

    async function dismiss(box) {
        try {
            await api.dismissSessionReminders();
        } catch (err) {
            console.error('dismissSessionReminders failed:', err);
        }
        box.hidden = true;
    }

    async function load() {
        const box = $('session-reminder-notice');
        if (!box) return;
        let rem;
        try {
            await api.ready();
            rem = await api.getSessionReminders();
        } catch (err) {
            console.error('session reminders unavailable:', err);
            return;                          // stays hidden: nothing false is painted
        }
        if (!rem || rem.dismissed) return;
        const due = rem.due_today || [];
        const overdue = rem.overdue || [];
        if (!due.length && !overdue.length) return;
        try {
            const exams = await api.getAllExamContexts(false);
            examNames = new Map((exams || []).map(ex => [ex.id, ex.exam_name]));
        } catch (err) {
            console.warn('exam names unavailable for the reminder:', err);   // worded without them
        }

        $('session-reminder-text').textContent = describe(rem);
        const start = $('session-reminder-start');
        const first = due[0] || overdue[0];
        start.href = startHref(first);
        start.textContent = first.id === null || first.id === undefined ? 'Open calendar' : 'Start session';
        $('session-reminder-calendar').href = calendarHref(first);
        $('session-reminder-calendar').hidden = start.href.indexOf('calendar.html') !== -1;
        $('session-reminder-dismiss').addEventListener('click', function () { dismiss(box); }, { once: true });
        box.hidden = false;
    }

    // Exposed for scenarios and for a page that wants to re-check.
    window.loadSessionReminderNotice = load;

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', load);
    } else {
        load();
    }
})();
