/**
 * WIMI toasts: the one implementation (#417).
 *
 * There used to be seven -- this file, plus a private copy in each of
 * question_entry.js, session_setup.js, tree_editor.js, landing.js,
 * profile_select.js and settings.js -- and none of them was announced to
 * assistive technology. Each created its container together with its first
 * toast, so even a role added there would have lost the first announcement:
 * a live region created with its content is commonly not spoken.
 *
 * So the announcing is separate from the painting, and it is the part that
 * matters:
 *
 * - **Two live regions exist from the moment this script runs**: a polite
 *   `role="status"` for info, success and warning, and an assertive
 *   `role="alert"` for errors. They are created at module load (or at
 *   DOMContentLoaded when a page loads this from <head>), BEFORE any toast,
 *   so the first toast is spoken like every other.
 * - **They are direct children of <body>**, never inside a page container.
 *   Seven pages ship their top-level container `inert` until ready (#114),
 *   and `inert` removes its whole subtree from the accessibility tree, so a
 *   region inside one would be silent exactly while the page is loading.
 *   modal_dialog.js likewise keeps a body-level live region audible while a
 *   dialog is open.
 * - **They are hidden by clipping (`.wimi-toast-announcer` in styles.css,
 *   which every page links)**, never `display: none` or
 *   `visibility: hidden`: both take a node out of the accessibility tree,
 *   which is #127's bug by another route.
 *
 * The painted toast is not a live region (it would be spoken twice), and it
 * keeps each page's existing look, because each page carries its own toast
 * CSS: `card` (landing.css, session.css, tree.css), `pill` (toast.css),
 * `profile` (profiles.css) and `settings` (settings.css). A page picks its
 * look with `WimiToast.configure({ look })`; the default is `card`.
 *
 * `window.Toast` is the compatibility face, so no caller had to change. It
 * accepts every signature the seven copies had between them:
 *
 *   Toast.show(type, title, message, duration)   the five page copies
 *   Toast.show(message, { type, duration })      the old toast.js class
 *   Toast.show(message, type)                    settings.js, session_import.js
 *   Toast.success(title, message)                the five page copies
 *   Toast.success(message, duration)             the old toast.js class
 *
 * A result that already has its own live region passes `announce: false`
 * to `WimiToast.show`: the entry form's relation proposals are announced by
 * their status region (#397), and the owner decided that region owns the
 * result (#417), so their toasts are painted and not spoken.
 */
(function () {
    'use strict';

    var TYPES = ['success', 'error', 'warning', 'info'];
    var ICONS = { success: '✓', error: '✕', warning: '⚠', info: 'ℹ' };
    var PILL_ICONS = { info: 'i', success: '✓', warning: '!', error: '✗' };

    var LOOKS = {
        // landing.css, session.css (entry form, session setup), tree.css.
        card: {
            container: 'toast-container',
            toast: function (t) { return 'toast toast--' + t; },
            shown: 'show',
            leaveMs: 300,
            duration: 4000
        },
        // toast.css (analytics dashboard, entry detail).
        pill: {
            container: 'toast-container',
            toast: function (t) { return 'toast toast-' + t; },
            shown: 'toast-visible',
            hiding: 'toast-hiding',
            leaveMs: 300,
            duration: 2500
        },
        // profiles.css (profile picker). pf- prefixed there on purpose.
        profile: {
            container: 'pf-toast-container',
            toast: function (t) { return 'pf-toast pf-toast--' + t; },
            shown: 'show',
            leaveMs: 300,
            duration: 5000
        },
        // settings.css: one element, reused, text only.
        settings: {
            single: true,
            toast: function (t) { return 'settings-toast ' + t; },
            shown: 'visible',
            leaveMs: 0,
            duration: 3000
        }
    };

    var config = { look: 'card', testid: null, onContainer: null };
    var container = null;
    var single = null;
    var singleTimer = null;
    var regions = { polite: null, assertive: null };
    var clearTimers = { polite: null, assertive: null };

    // ---------------------------------------------------------------
    // The live regions
    // ---------------------------------------------------------------

    function makeRegion(assertive) {
        var el = document.createElement('div');
        el.className = 'wimi-toast-announcer';
        el.setAttribute('role', assertive ? 'alert' : 'status');
        el.setAttribute('aria-live', assertive ? 'assertive' : 'polite');
        el.setAttribute('aria-atomic', 'true');
        el.setAttribute('data-testid',
            assertive ? 'toast-announcer-assertive' : 'toast-announcer-polite');
        return el;
    }

    function ensureRegions() {
        if (!document.body) return false;
        if (!regions.polite || !regions.polite.isConnected) {
            regions.polite = makeRegion(false);
            document.body.appendChild(regions.polite);
        }
        if (!regions.assertive || !regions.assertive.isConnected) {
            regions.assertive = makeRegion(true);
            document.body.appendChild(regions.assertive);
        }
        return true;
    }

    /**
     * Speak `text`: assertively for an error, politely otherwise.
     *
     * The region is emptied first and written a moment later, so the same
     * sentence twice in a row is still a change and is spoken twice.
     * Emptying a live region announces nothing.
     */
    function announce(text, type) {
        if (!text || !ensureRegions()) return;
        var which = type === 'error' ? 'assertive' : 'polite';
        var region = regions[which];
        region.textContent = '';
        if (clearTimers[which]) clearTimeout(clearTimers[which]);
        setTimeout(function () {
            region.textContent = text;
            // Leave it long enough to be read, then empty it so the
            // accessibility tree does not keep a stale outcome around.
            clearTimers[which] = setTimeout(function () {
                if (region.textContent === text) region.textContent = '';
                clearTimers[which] = null;
            }, 10000);
        }, 100);
    }

    function spoken(title, message) {
        title = title == null ? '' : String(title);
        message = message == null ? '' : String(message);
        if (!message) return title;
        if (!title) return message;
        return /[.!?:…]$/.test(title)
            ? title + ' ' + message
            : title + '. ' + message;
    }

    // ---------------------------------------------------------------
    // The painted toast
    // ---------------------------------------------------------------

    function look() {
        return LOOKS[config.look] || LOOKS.card;
    }

    function ensureContainer(l) {
        if (container && container.isConnected
                && container.className === l.container) {
            return container;
        }
        container = document.createElement('div');
        container.className = l.container;
        document.body.appendChild(container);
        if (typeof config.onContainer === 'function') {
            try { config.onContainer(container); } catch (e) {
                console.warn('toast container hook failed:', e);
            }
        }
        return container;
    }

    function el(tag, className, text) {
        var node = document.createElement(tag);
        if (className) node.className = className;
        if (text != null) node.textContent = text;
        return node;
    }

    // Every builder writes text nodes only (#548): callers put subject, exam,
    // tag and source names in a title or message, and a name is text a
    // student typed or a file supplied.
    function buildCard(toast, type, title, message) {
        var content = el('div', 'toast-content');
        content.appendChild(el('p', 'toast-title', title));
        if (message) content.appendChild(el('p', 'toast-message', message));
        var close = el('button', 'toast-close', '×');
        close.type = 'button';
        close.setAttribute('aria-label', 'Close');
        close.addEventListener('click', function () { dismiss(toast); });
        toast.append(el('span', 'toast-icon', ICONS[type] || ICONS.info),
            content, close);
    }

    function buildPill(toast, type, title, message) {
        toast.append(el('span', 'toast-icon', PILL_ICONS[type] || PILL_ICONS.info),
            el('span', 'toast-message', spoken(title, message)));
    }

    function buildProfile(toast, type, title, message) {
        var body = el('div');
        body.appendChild(el('p', 'pf-toast-title', title));
        if (message) body.appendChild(el('p', 'pf-toast-message', message));
        toast.appendChild(body);
    }

    function testidFor(type) {
        if (typeof config.testid === 'function') return config.testid(type);
        return config.testid || null;
    }

    function paintSingle(l, type, title, message, duration) {
        if (!single || !single.isConnected) {
            single = document.createElement('div');
            document.body.appendChild(single);
        }
        if (singleTimer) { clearTimeout(singleTimer); singleTimer = null; }
        single.className = l.toast(type);
        var id = testidFor(type);
        if (id) single.setAttribute('data-testid', id);
        single.textContent = spoken(title, message);
        // Force a reflow so the transition re-fires on a repeat.
        void single.offsetWidth;
        single.classList.add(l.shown);
        if (duration > 0) {
            singleTimer = setTimeout(function () {
                single.classList.remove(l.shown);
                singleTimer = null;
            }, duration);
        }
        return single;
    }

    /**
     * Show a toast and, unless told otherwise, announce it.
     *
     * @param {Object} opts
     * @param {string} [opts.type='info'] success | error | warning | info
     * @param {string} [opts.title='']
     * @param {string} [opts.message='']
     * @param {number} [opts.duration] ms; 0 keeps it until closed. Defaults
     *        to the page look's own duration.
     * @param {boolean} [opts.announce=true] false when another live region
     *        on the page already speaks this outcome.
     * @returns {HTMLElement|null} the painted toast
     */
    function show(opts) {
        opts = opts || {};
        var type = TYPES.indexOf(opts.type) >= 0 ? opts.type : 'info';
        var title = opts.title == null ? '' : String(opts.title);
        var message = opts.message == null ? '' : String(opts.message);
        var l = look();
        var duration = typeof opts.duration === 'number' ? opts.duration : l.duration;

        if (opts.announce !== false) announce(spoken(title, message), type);
        if (!document.body) return null;

        if (l.single) return paintSingle(l, type, title, message, duration);

        var toast = document.createElement('div');
        toast.className = l.toast(type);
        var id = testidFor(type);
        if (id) toast.setAttribute('data-testid', id);
        toast._wimiToastLook = l;
        if (config.look === 'pill') buildPill(toast, type, title, message);
        else if (config.look === 'profile') buildProfile(toast, type, title, message);
        else buildCard(toast, type, title, message);

        ensureContainer(l).appendChild(toast);
        requestAnimationFrame(function () { toast.classList.add(l.shown); });
        if (duration > 0) setTimeout(function () { dismiss(toast); }, duration);
        return toast;
    }

    function dismiss(toast) {
        if (!toast || toast._wimiToastGone) return;
        var l = toast._wimiToastLook || look();
        if (l.single) {
            toast.classList.remove(l.shown);
            return;
        }
        toast._wimiToastGone = true;
        toast.classList.remove(l.shown);
        if (l.hiding) toast.classList.add(l.hiding);
        setTimeout(function () { toast.remove(); }, l.leaveMs);
    }

    function configure(options) {
        options = options || {};
        if (options.look && LOOKS[options.look]) config.look = options.look;
        if ('testid' in options) config.testid = options.testid;
        if ('onContainer' in options) config.onContainer = options.onContainer;
    }

    // ---------------------------------------------------------------
    // The compatibility face: every old call signature
    // ---------------------------------------------------------------

    function isType(value) {
        return typeof value === 'string' && TYPES.indexOf(value) >= 0;
    }

    var Toast = {
        show: function (a, b, c, d) {
            // show(type, title, message, duration) -- the page copies.
            if (isType(a) && (b === undefined || typeof b === 'string')) {
                return show({ type: a, title: b, message: c, duration: d });
            }
            // show(message, type) -- settings.js, session_import.js.
            if (isType(b)) return show({ type: b, title: a });
            // show(message, { type, duration }) -- the old toast.js class.
            var o = (b && typeof b === 'object') ? b : {};
            return show({ type: o.type, title: a, duration: o.duration });
        },
        dismiss: dismiss
    };
    TYPES.forEach(function (type) {
        // (title, message) from the page copies, (message, duration) from
        // the old class: a number second argument is a duration.
        Toast[type] = function (a, b) {
            return typeof b === 'number'
                ? show({ type: type, title: a, duration: b })
                : show({ type: type, title: a, message: b });
        };
    });

    window.WimiToast = {
        show: show,
        dismiss: dismiss,
        announce: announce,
        configure: configure
    };
    window.Toast = Toast;

    // The regions go in now, before anything can toast. A script in <head>
    // has no body yet, so it waits for the parser rather than for a toast.
    if (!ensureRegions()) {
        document.addEventListener('DOMContentLoaded', ensureRegions);
    }
}());
