/**
 * ai_screen.js -- an assistant moving WIMI's window (#984 Wave 5).
 *
 * Loaded on every page. It listens to the bridge signal `assistantEvent`
 * for `{kind: "screen", ...}` commands from `app/screen_driver.py` and
 * answers each one through the bridge slot `reportScreenResult`.
 *
 * A page says what it is and what state it is in by registering:
 *
 *     AiScreen.register({route, isReady, isDirty, handlers})
 *
 * `isReady()` false (still loading, or still gated) and an unregistered page
 * both refuse with `screen_not_ready`. Every page is registered with the
 * generic answer below when it loads (ready once the document has loaded and
 * no gated container is still inert); a page with state of its own -- the
 * entry form, Settings, Analytics -- registers over it. The generic answer
 * is dirty once the student has typed or chosen anything inside a
 * `data-ai-screen-work` container (the exam wizard, session setup's new
 * session form): those pages keep no dirty flag of their own and leave the
 * page when they save, so "touched since this page opened" is unsaved work.
 *
 * LEAVING IS THE PAGE'S OWN ACT. Python never loads a page for the
 * assistant: a scripted unload of a dirty form raises the `beforeunload`
 * modal and wedges the tab (CLAUDE.md, Testing hazards). So the page checks
 * its own unsaved changes, refuses `unsaved_changes` (or `dialog_open` while
 * a dialog is up), and only a clean, ready page assigns `location.href` --
 * with `?ai=<token>`, which the page it opens trades for its payload at the
 * end of its own setup (`AiScreen.takeArrival()`).
 *
 * Every client's navigation happens at once (#1104, owner 2026-11-23: "move
 * at once"). Until then an outside client's was an OFFER (#984 answer 18), a
 * "Go there" box the student pressed; nothing else used it, so the box, its
 * styles and the `offer` mode are gone.
 *
 * The allowlist below is the same list as `ACTIONS` in
 * `app/screen_driver.py`; a test compares them. There is no save, delete,
 * submit or profile-switch command, and none may be added.
 *
 * Text from a command reaches the page as textContent only.
 *
 * THE REVIEW DIALOG (#1077) is not a screen command. The student's own
 * press on the assistant panel's Assistant changes emits
 * `{kind: "review_dialog", request_id}` (never `kind: "screen"`, so no
 * tool can send it); this page answers through `answerReviewDialog`
 * whether it opened the dialog, loading proposals_dialog.js and the cards'
 * scripts and stylesheets on demand, because stylesheets and scripts are
 * per page. A page that is still loading, or the profile picker, answers
 * no, and the panel's controller navigates to the proposals page instead.
 * Since #1117 Wave 2 WIMI emits it too, with `proposal_ids`, when an
 * assistant asks to remove something (a removal asks first): the dialog
 * then opens by itself showing just that card.
 */
(function () {
    'use strict';

    const ACTIONS = ['status', 'navigate', 'highlight'];

    // A navigation's target is a WIMI page under src/web/html/, never a
    // scheme, a host or a path climbing out of it.
    const PAGE_URL = /^[a-z_\-]+(\/[a-z_\-]+)?\.html(\?[A-Za-z0-9_=&%.\-]*)?$/;

    const FILE_ROUTES = {
        'index.html': 'dashboard', 'question_entry.html': 'entry-form',
        'analytics_dashboard.html': 'analytics', 'entry_browser.html': 'entry-browser',
        'entry_detail.html': 'entry-detail', 'tree_editor.html': 'tree-editor',
        'session_setup.html': 'session-setup', 'subject_deep_dive.html': 'subject-deep-dive',
        'settings.html': 'settings', 'exam_wizard.html': 'exam-wizard',
        'error-viewer.html': 'error-viewer', 'profile_select.html': 'profile-select',
        'assessment.html': 'assessment', 'calendar.html': 'calendar',
        'assistant_proposals.html': 'assistant-proposals', 'help.html': 'help'
    };

    // Where this file was loaded from, so the review dialog's files are
    // found from any page (the wizard sits one folder further down).
    const SELF_SRC = (document.currentScript && document.currentScript.src) || '';
    const JS_BASE = SELF_SRC.replace(/[^/]*$/, '');

    function fileName() {
        const parts = window.location.pathname.split('/');
        return parts[parts.length - 1] || '';
    }

    function defaultRoute() {
        const name = fileName();
        if (FILE_ROUTES[name]) return FILE_ROUTES[name];
        return name.indexOf('help_') === 0 ? 'help-chapter' : name;
    }

    function genericReady() {
        if (document.readyState !== 'complete') return false;
        return !document.querySelector('[data-page-gated][inert]');
    }

    let registration = null;
    let touchedWork = false;

    // A trusted input or change inside a work container is unsaved work.
    // Synthetic events (a script setting a value) are not the student's.
    function noteWork(e) {
        if (!e.isTrusted || !e.target || typeof e.target.closest !== 'function') return;
        if (e.target.closest('[data-ai-screen-work]')) touchedWork = true;
    }
    document.addEventListener('input', noteWork, true);
    document.addEventListener('change', noteWork, true);

    function genericDirty() {
        return touchedWork;
    }

    function register(reg) {
        registration = {
            route: (reg && reg.route) || defaultRoute(),
            isReady: (reg && typeof reg.isReady === 'function') ? reg.isReady : genericReady,
            isDirty: (reg && typeof reg.isDirty === 'function') ? reg.isDirty : genericDirty,
            handlers: (reg && reg.handlers) || {}
        };
    }

    function dialogOpen() {
        try {
            return !!(window.ModalDialog && window.ModalDialog.openSurfaces().length > 0);
        } catch (e) {
            return false;
        }
    }

    function reply(command, result) {
        if (!window.api || typeof window.api._callBridge !== 'function') return;
        window.api._callBridge('reportScreenResult',
            JSON.stringify(Object.assign({ command_id: command.command_id }, result)))
            .catch((err) => console.warn('AiScreen: could not answer', err));
    }

    function refuse(code, message) {
        return { ok: false, code: code, message: message };
    }

    /** Why this page cannot be left now, or null. */
    function cannotLeave() {
        if (registration.isDirty()) {
            return refuse('unsaved_changes',
                'This page has changes the student has not saved, so WIMI '
                + 'stayed where it is. Ask them to save or leave first.');
        }
        if (dialogOpen()) {
            return refuse('dialog_open',
                'A dialog is open on this page, so WIMI stayed where it is.');
        }
        return null;
    }

    function targetOf(url, token) {
        const joined = url + (url.indexOf('?') === -1 ? '?' : '&')
            + 'ai=' + encodeURIComponent(token);
        // The wizard sits one folder below the other pages.
        const below = window.location.pathname.indexOf('/wizards/') !== -1;
        return (below ? '../' : '') + joined;
    }

    function leave(url, token) {
        window.location.href = targetOf(url, token);
    }

    function run(command) {
        if (ACTIONS.indexOf(command.action) === -1) {
            return refuse('not_allowed', 'This page carries out no such command.');
        }
        if (!registration || !registration.isReady()) {
            return refuse('screen_not_ready',
                'The page is still loading. Try again in a moment.');
        }
        if (command.action === 'status') {
            return { ok: true, status: 'here', route: registration.route,
                     dirty: !!registration.isDirty(), dialog_open: dialogOpen() };
        }
        if (command.action === 'highlight') {
            const handler = registration.handlers.highlight;
            if (typeof handler !== 'function') {
                return refuse('not_on_this_page', 'This page has no cards to point at.');
            }
            return handler(String(command.card || ''));
        }
        // navigate
        if (typeof command.url !== 'string' || !PAGE_URL.test(command.url) || !command.token) {
            return refuse('not_allowed', 'That is not a WIMI page.');
        }
        if (command.mode !== undefined && command.mode !== 'direct') {
            return refuse('not_allowed', 'Unknown mode.');
        }
        const why = cannotLeave();
        if (why) return why;
        // Answer first: once location.href is assigned this document cannot.
        reply(command, { ok: true, status: 'left', route: registration.route });
        leave(command.url, command.token);
        return null;
    }

    // -- the review dialog (#1077) ------------------------------------------

    // In load order. A file the page already links (the Calendar carries
    // the cards) is not loaded twice; the check is on the <script> tags,
    // so this file names no module's global and links none it does not use.
    const REVIEW_SCRIPTS = [
        'rich_html.js', 'proposal_cards.js', 'proposal_cards_content.js',
        'proposal_cards_block_results.js', 'proposals_review.js',
        'modal_dialog.js', 'proposals_dialog.js',
    ];
    const REVIEW_STYLES = ['assistant_proposals.css', 'proposals_dialog.css'];
    let reviewLoading = null;

    function scriptPresent(name) {
        return Array.from(document.scripts).some((tag) => {
            const src = tag.getAttribute('src') || '';
            return src === name || src.endsWith('/' + name);
        });
    }

    function loadScript(name) {
        return new Promise((resolve, reject) => {
            const tag = document.createElement('script');
            tag.src = JS_BASE + name;
            tag.onload = () => resolve();
            tag.onerror = () => reject(new Error('could not load ' + name));
            document.head.appendChild(tag);
        });
    }

    function loadStyle(name) {
        const href = JS_BASE.replace(/js\/$/, 'css/') + name;
        const have = Array.from(document.querySelectorAll('link[rel="stylesheet"]'))
            .some((link) => link.href === href);
        if (have) return Promise.resolve();
        return new Promise((resolve) => {
            const link = document.createElement('link');
            link.rel = 'stylesheet';
            link.href = href;
            // A stylesheet that fails still leaves a working, plainer dialog.
            link.onload = () => resolve();
            link.onerror = () => resolve();
            document.head.appendChild(link);
        });
    }

    function loadReviewFiles() {
        if (!reviewLoading) {
            reviewLoading = (async () => {
                await Promise.all(REVIEW_STYLES.map(loadStyle));
                for (const name of REVIEW_SCRIPTS) {
                    if (!scriptPresent(name)) await loadScript(name);
                }
            })();
            reviewLoading.catch(() => { reviewLoading = null; });
        }
        return reviewLoading;
    }

    function answerReview(requestId, opened) {
        if (!window.api || typeof window.api._callBridge !== 'function') return;
        window.api._callBridge('answerReviewDialog', String(requestId || ''), !!opened)
            .catch((err) => console.warn('AiScreen: could not answer the review request', err));
    }

    async function openReviewDialog(payload) {
        const route = registration && registration.route;
        const ready = !!(registration && registration.isReady());
        if (!ready || route === 'profile-select' || route === 'assistant-proposals') {
            // The proposals page is already the list; the controller
            // reloads it. A page still loading cannot hold a dialog yet.
            answerReview(payload.request_id, false);
            return false;
        }
        answerReview(payload.request_id, true);
        try {
            await loadReviewFiles();
            await window.ProposalsDialog.open({ proposalIds: payload.proposal_ids || null });
            return true;
        } catch (err) {
            console.warn('AiScreen: the review dialog could not open', err);
            answerReview(payload.request_id, false);
            return false;
        }
    }

    function onEvent(payload) {
        if (payload && payload.kind === 'review_dialog') {
            openReviewDialog(payload);
            return null;
        }
        if (!payload || payload.kind !== 'screen') return null;
        let result;
        try {
            result = run(payload);
        } catch (err) {
            result = refuse('page_error', 'The page could not do that: ' + (err && err.message));
        }
        if (result) reply(payload, result);
        return result;
    }

    /**
     * What the assistant opened this page with, once, or null. A page calls
     * it at the end of its own setup. The `ai` parameter is taken off the
     * address first, so a reload does not ask again.
     */
    async function takeArrival() {
        const params = new URLSearchParams(window.location.search);
        const token = params.get('ai');
        if (!token) return null;
        params.delete('ai');
        try {
            const rest = params.toString();
            window.history.replaceState(null, '',
                window.location.pathname + (rest ? '?' + rest : '') + window.location.hash);
        } catch (e) { /* the address keeps the token; the token is one-use */ }
        try {
            return await window.api._callBridge('takeScreenArrival', token);
        } catch (err) {
            console.warn('AiScreen: no arrival', err);
            return null;
        }
    }

    /**
     * Point at one element: true when it is drawn, the refusal otherwise.
     * A hidden card is `card_hidden`, never a claimed success.
     */
    function isDrawn(el) {
        if (!el || !el.isConnected) return false;
        if (el.closest('[hidden]')) return false;
        for (let node = el; node && node.nodeType === 1; node = node.parentElement) {
            const style = window.getComputedStyle(node);
            if (style.display === 'none' || style.visibility === 'hidden') return false;
        }
        return el.getClientRects().length > 0;
    }

    function highlightElement(el) {
        if (!isDrawn(el)) {
            return refuse('card_hidden',
                'That card is not shown on this page right now (it is turned '
                + 'off, or this exam has nothing for it), so nothing was pointed at.');
        }
        el.scrollIntoView({ block: 'center' });
        el.classList.add('ai-highlight');
        setTimeout(() => el.classList.remove('ai-highlight'), 4000);
        return { ok: true, status: 'highlighted' };
    }

    function connect() {
        if (!window.api || typeof window.api.onAssistantEvent !== 'function') return;
        window.api.onAssistantEvent(onEvent).catch(() => {});
    }

    register(null);

    window.AiScreen = {
        ACTIONS: ACTIONS.slice(),
        register: register,
        takeArrival: takeArrival,
        highlightElement: highlightElement,
        isDrawn: isDrawn,
        // For scenarios: the registration in force.
        route: function () { return registration && registration.route; },
        // The review dialog (#1077) asks before an "Open in form" leaves.
        isDirty: function () { return !!(registration && registration.isDirty()); },
        // For scenarios: hand the page a command as assistantEvent would,
        // and get its answer back. The only way to drive "direct" mode
        // before Wave 6's panel exists. It carries out nothing a page's
        // own script could not: the same allowlist, WIMI pages only.
        receive: onEvent
    };

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', connect);
    } else {
        connect();
    }
})();
