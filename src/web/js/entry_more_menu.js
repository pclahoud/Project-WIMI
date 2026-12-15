/**
 * The entry form's More menu (#1029).
 *
 * When the form is narrow (the question bank pane open) or the window short,
 * entry.css collapses + Add Entries, Quick note and Open question bank behind
 * a More button. This module makes that collapsed container a menu in the
 * WAI-ARIA menu button sense, and only while it is one:
 *
 *   - the button carries aria-haspopup="menu" and aria-expanded;
 *   - Enter, Space or ArrowDown on it opens the menu on its first item,
 *     ArrowUp on its last; a click opens it on the first item too;
 *   - inside, ArrowUp/ArrowDown move between the items (wrapping), Home and
 *     End jump, Escape closes and puts focus back on More, and Tab closes and
 *     lets focus go on;
 *   - choosing an item closes the menu and puts focus on More BEFORE the
 *     item's own handler runs, so a dialog the item opens (Quick note)
 *     returns focus to a control that is still on screen.
 *
 * On a wide window the same container is an ordinary row of buttons, so
 * every role this module writes is removed again there.
 *
 * Whether the header is compact is read from the stylesheet -- is More
 * displayed? -- never from a breakpoint written here, so the two cannot
 * disagree.
 */
(function () {
    'use strict';

    let button = null;
    let menu = null;
    let compact = null;

    function isCompact() {
        return !!button && getComputedStyle(button).display !== 'none';
    }

    function isOpen() {
        return !!menu && menu.classList.contains('open');
    }

    /** The items a student can use now: every button in the menu not hidden. */
    function items() {
        if (!menu) return [];
        return [...menu.querySelectorAll('button')].filter(b => !b.hidden);
    }

    function applyMode() {
        if (!button || !menu) return;
        const now = isCompact();
        if (now === compact) return;
        compact = now;
        if (now) {
            menu.setAttribute('role', 'menu');
            menu.setAttribute('aria-labelledby', button.id);
            for (const item of menu.querySelectorAll('button')) {
                item.setAttribute('role', 'menuitem');
                item.setAttribute('tabindex', '-1');
            }
        } else {
            close(false);
            menu.removeAttribute('role');
            menu.removeAttribute('aria-labelledby');
            for (const item of menu.querySelectorAll('button')) {
                item.removeAttribute('role');
                item.removeAttribute('tabindex');
            }
        }
    }

    function open(which) {
        if (!button || !menu || !isCompact()) return;
        menu.classList.add('open');
        button.setAttribute('aria-expanded', 'true');
        const list = items();
        if (!list.length) return;
        (which === 'last' ? list[list.length - 1] : list[0]).focus();
    }

    function close(focusButton) {
        if (!button || !menu) return;
        const wasOpen = isOpen();
        menu.classList.remove('open');
        button.setAttribute('aria-expanded', 'false');
        if (wasOpen && focusButton) button.focus();
    }

    function onButtonKey(e) {
        if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
            e.preventDefault();
            open(e.key === 'ArrowUp' ? 'last' : 'first');
        }
    }

    function onMenuKey(e) {
        if (!isOpen()) return;
        const list = items();
        const at = list.indexOf(document.activeElement);
        let to = null;
        switch (e.key) {
            case 'ArrowDown': to = at < 0 ? 0 : (at + 1) % list.length; break;
            case 'ArrowUp': to = at < 0 ? list.length - 1 : (at - 1 + list.length) % list.length; break;
            case 'Home': to = 0; break;
            case 'End': to = list.length - 1; break;
            case 'Escape':
                e.preventDefault();
                e.stopPropagation();
                close(true);
                return;
            case 'Tab':
                close(false);
                return;
            default:
                return;
        }
        e.preventDefault();
        if (list[to]) list[to].focus();
    }

    function init() {
        button = document.getElementById('btn-entry-more');
        menu = document.getElementById('entry-header-actions');
        if (!button || !menu) return;
        applyMode();
        window.addEventListener('resize', applyMode);

        button.addEventListener('click', () => {
            if (isOpen()) close(true);
            else open('first');
        });
        button.addEventListener('keydown', onButtonKey);
        menu.addEventListener('keydown', onMenuKey);

        // Capture: runs before the chosen item's own click handler, so the
        // menu is closed and focus is on More by the time that handler opens
        // anything.
        menu.addEventListener('click', (e) => {
            if (!isOpen()) return;
            const item = e.target.closest && e.target.closest('button');
            if (item && menu.contains(item)) close(true);
        }, true);

        // A press anywhere else closes it, without moving focus.
        document.addEventListener('mousedown', (e) => {
            if (!isOpen()) return;
            if (menu.contains(e.target) || button.contains(e.target)) return;
            close(false);
        });
        menu.addEventListener('focusout', (e) => {
            if (!isOpen()) return;
            const to = e.relatedTarget;
            if (to && (menu.contains(to) || to === button)) return;
            // No relatedTarget: focus left the document (or went nowhere); a
            // press inside is handled by the mousedown above.
            if (to) close(false);
        });
    }

    /**
     * The control a student can see that stands for this one: itself, or More
     * while it is collapsed into the menu. For a popover that positions itself
     * beside the control that opened it (+ Add Entries).
     */
    function visibleAnchorFor(el) {
        if (!el) return null;
        const r = el.getBoundingClientRect();
        if (r.width > 0 && r.height > 0) return el;
        if (menu && menu.contains(el) && isCompact()) return button;
        return el;
    }

    window.EntryMoreMenu = {
        init, open, close, isOpen, isCompact, visibleAnchorFor,
        refresh: () => { compact = null; applyMode(); },
    };

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', init);
    } else {
        init();
    }
})();
