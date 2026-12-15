/**
 * Pages that redraw when an assistant's change lands (#1193 Wave 11).
 *
 * Since #1117 Wave 2 every change an assistant makes is applied at once and
 * announced on the main bridge's `assistantEvent` as `{kind: 'applied',
 * proposal_id, marks: [{target_kind, target_id, field}, ...]}`. This module
 * is the shared half of a page's answer to it:
 *
 *     const watch = AssistantRedraw.watch({
 *         kinds: ['entry', 'subject'],  // which marks concern this page
 *         redraw: async (marks) => {},  // read again and draw; may return
 *                                       // false for "busy now, try later"
 *         name: 'entry-browser',        // for a scenario reading counts
 *     });
 *     watch.count                        // redraws run so far
 *
 *     AssistantRedraw.highlight(elements)  // a short highlight on what moved
 *     AssistantRedraw.announce(text)       // say it, politely, once
 *     await AssistantRedraw.keepFocus(fn)  // run fn; give focus back if the
 *                                          // focused node was redrawn away
 *     AssistantRedraw.receive(event)       // hand it an event, as the signal
 *                                          // would (scenarios use this)
 *
 * Four rules, each from the plan or from an earlier wave:
 *
 * - **A burst is one redraw.** A block of results or an import applies many
 *   changes in a row, each its own `applied`. A watcher waits COALESCE_MS
 *   after the last one (never more than MAX_WAIT_MS after the first) and
 *   then redraws once with every mark it collected. A redraw already
 *   running is never overlapped; marks that arrive meanwhile get one more.
 * - **Busy means later, not never.** A page whose student is in the middle
 *   of something (an open dialog, a load of their own) returns `false` and
 *   is asked again RETRY_MS later, with the marks kept.
 * - **A redraw never moves focus.** `keepFocus` puts focus back on the same
 *   control (by id, test id or the row it sits in) when the redraw replaced
 *   the node, without scrolling.
 * - **The highlight is motion only when motion is wanted.** The class
 *   `assistant-redrawn` (styles.css, which every page links) fades an
 *   outline; under `prefers-reduced-motion: reduce` it is a still outline
 *   for the same time. It is decoration: `announce` says the same in words.
 *
 * What a dirty form does is the page's own rule and is not here: the entry
 * form and Settings keep what the student has and say why (#984 Wave 5).
 */
(function () {
    'use strict';

    const COALESCE_MS = 250;
    const MAX_WAIT_MS = 1000;
    const RETRY_MS = 1000;
    const HIGHLIGHT_MS = 1600;
    const CLASS = 'assistant-redrawn';

    const watchers = [];
    let connected = false;
    let announcer = null;

    function connect() {
        if (connected) return;
        connected = true;
        const hook = function () {
            if (!window.api || typeof window.api.onAssistantEvent !== 'function') return;
            window.api.onAssistantEvent(receive).catch(function (err) {
                console.warn('Could not listen for the assistant\'s changes:', err);
            });
        };
        if (document.readyState === 'loading') {
            document.addEventListener('DOMContentLoaded', hook, { once: true });
        } else {
            hook();
        }
    }

    function schedule(w, delay) {
        if (w.timer) clearTimeout(w.timer);
        const now = Date.now();
        if (w.firstAt === null) w.firstAt = now;
        const wait = Math.max(0, Math.min(delay, w.firstAt + MAX_WAIT_MS - now));
        w.timer = setTimeout(function () { run(w); }, wait);
    }

    async function run(w) {
        w.timer = null;
        if (w.running) return;          // marks are kept; finally re-arms
        if (!w.marks.length) { w.firstAt = null; return; }
        const marks = w.marks;
        w.marks = [];
        w.firstAt = null;
        w.running = true;
        let busy = false;
        try {
            const outcome = await w.redraw(marks);
            if (outcome === false) {
                busy = true;
                w.marks = marks.concat(w.marks);
            } else {
                w.count += 1;
            }
        } catch (err) {
            console.warn('Could not show the assistant\'s change:', err);
        } finally {
            w.running = false;
            if (w.marks.length) schedule(w, busy ? RETRY_MS : COALESCE_MS);
        }
    }

    /** Hand the watchers one event, as the bridge signal does. */
    function receive(event) {
        if (!event || event.kind !== 'applied') return;
        const all = Array.isArray(event.marks) ? event.marks : [];
        watchers.forEach(function (w) {
            const marks = w.kinds
                ? all.filter(function (m) { return m && w.kinds.has(m.target_kind); })
                : all.slice();
            if (!marks.length) return;
            w.marks = w.marks.concat(marks);
            if (!w.running) schedule(w, COALESCE_MS);
        });
    }

    function watch(options) {
        const opts = options || {};
        const w = {
            name: opts.name || '',
            kinds: Array.isArray(opts.kinds) ? new Set(opts.kinds) : null,
            redraw: typeof opts.redraw === 'function' ? opts.redraw : function () {},
            marks: [], timer: null, firstAt: null, running: false, count: 0
        };
        watchers.push(w);
        connect();
        return {
            get count() { return w.count; },
            get pending() { return w.marks.length + (w.running ? 1 : 0); },
            stop: function () {
                if (w.timer) clearTimeout(w.timer);
                const i = watchers.indexOf(w);
                if (i >= 0) watchers.splice(i, 1);
            }
        };
    }

    /** {name: count} of every watcher, for a scenario. */
    function counts() {
        const out = {};
        watchers.forEach(function (w) { out[w.name] = w.count; });
        return out;
    }

    /** Ids of the marks of `kind`, as numbers, without repeats. */
    function idsOf(marks, kind) {
        const out = [];
        (marks || []).forEach(function (m) {
            if (kind && m.target_kind !== kind) return;
            const n = Number(m.target_id);
            if (Number.isInteger(n) && out.indexOf(n) < 0) out.push(n);
        });
        return out;
    }

    function highlight(elements) {
        const list = [];
        (elements || []).forEach(function (el) {
            if (el && el.nodeType === 1 && list.indexOf(el) < 0) list.push(el);
        });
        list.forEach(function (el) {
            if (el._assistantRedrawnTimer) clearTimeout(el._assistantRedrawnTimer);
            el.classList.remove(CLASS);
            void el.offsetWidth;        // restart the fade on a repeat
            el.classList.add(CLASS);
            el._assistantRedrawnTimer = setTimeout(function () {
                el.classList.remove(CLASS);
                el._assistantRedrawnTimer = null;
            }, HIGHLIGHT_MS);
        });
        return list.length;
    }

    /** A polite live region, clipped rather than hidden (#127). */
    function announce(text) {
        if (!text || !document.body) return;
        if (!announcer || !document.body.contains(announcer)) {
            announcer = document.createElement('div');
            announcer.className = 'assistant-redraw-announcer';
            announcer.setAttribute('role', 'status');
            announcer.setAttribute('aria-live', 'polite');
            announcer.setAttribute('data-testid', 'assistant-redraw-announcer');
            document.body.appendChild(announcer);
        }
        announcer.textContent = '';
        setTimeout(function () { announcer.textContent = String(text); }, 50);
    }

    function cssEscape(value) {
        return (window.CSS && typeof window.CSS.escape === 'function')
            ? window.CSS.escape(String(value)) : String(value).replace(/["\\]/g, '\\$&');
    }

    /** How to find the focused control again after its node is replaced. */
    function locatorFor(el) {
        if (el.id) return '#' + cssEscape(el.id);
        const testid = el.getAttribute('data-testid');
        if (testid) return '[data-testid="' + cssEscape(testid) + '"]';
        const row = el.closest('[data-testid]');
        if (row && row !== el) {
            const action = el.getAttribute('data-action');
            const tag = el.tagName.toLowerCase();
            return '[data-testid="' + cssEscape(row.getAttribute('data-testid')) + '"] '
                + (action ? tag + '[data-action="' + cssEscape(action) + '"]' : tag);
        }
        return null;
    }

    /**
     * Run `fn` (a redraw). If the focused element was inside what it
     * replaced, focus the control that took its place, without scrolling.
     * A control that is still in the document keeps focus by itself.
     */
    async function keepFocus(fn) {
        const active = document.activeElement;
        const had = active && active !== document.body && active !== document.documentElement;
        const locator = had ? locatorFor(active) : null;
        const result = await fn();
        if (had && !document.contains(active) && locator) {
            const again = document.querySelector(locator);
            if (again && typeof again.focus === 'function') {
                try { again.focus({ preventScroll: true }); } catch (e) { again.focus(); }
            }
        }
        return result;
    }

    window.AssistantRedraw = {
        watch: watch,
        receive: receive,
        counts: counts,
        idsOf: idsOf,
        highlight: highlight,
        announce: announce,
        keepFocus: keepFocus,
        CLASS: CLASS,
        COALESCE_MS: COALESCE_MS,
        HIGHLIGHT_MS: HIGHLIGHT_MS
    };
})();
