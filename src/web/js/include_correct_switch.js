/**
 * WIMI "Include correct answers" switch (#831 Wave 1).
 *
 * Every view that counts mistakes counts mistakes by default. A student who
 * logs the questions they answered correctly (a new session, #831) can add
 * them to one view with this switch, and the choice is remembered per view
 * in `user_preferences.include_correct_by_view` (m048), not per exam.
 *
 *     await IncludeCorrectSwitch.load();             // once per page
 *     IncludeCorrectSwitch.isOn('analytics.by_subject');
 *     IncludeCorrectSwitch.mount(headerEl, 'analytics.by_subject',
 *                                on => reloadThatCard(on));
 *
 * mount() draws
 *     <label class="include-correct-switch">
 *       <input type="checkbox" data-testid="include-correct-{key}">
 *       Include correct answers
 *     </label>
 * inside `headerEl`, before its `.size-preset-group` when it has one.
 *
 * A change is optimistic: the card reloads at once and the choice is saved
 * behind it. If the save fails, the box goes back, the card reloads the way
 * it was, and a line under the switch says the choice was not kept.
 *
 * Built from nodes and textContent throughout; nothing here goes through
 * innerHTML.
 */
(function (global) {
    'use strict';

    var LABEL = 'Include correct answers';
    var views = {};
    var loading = null;

    function testidFor(viewKey) {
        return 'include-correct-' + String(viewKey).replace(/[^a-z0-9]+/gi, '-');
    }

    /** Read every view's switch once. A failed read leaves every switch
     *  off, which is the default: the page still counts mistakes. */
    function load() {
        if (loading) return loading;
        loading = (async function () {
            try {
                var data = await global.api.getIncludeCorrectByView();
                var stored = data && data.views;
                views = (stored && typeof stored === 'object') ? Object.assign({}, stored) : {};
            } catch (e) {
                if (global.console) console.warn('Include correct answers: could not read the switches', e);
                views = {};
            }
            return views;
        })();
        return loading;
    }

    function isOn(viewKey) {
        return views[viewKey] === true;
    }

    /**
     * Draw one switch for `viewKey` in `host` and call `onChange(on)` when
     * it changes (also when a failed save puts it back). Returns the label.
     * A second mount for the same key in the same host replaces the first.
     */
    function mount(host, viewKey, onChange) {
        if (!host) return null;
        var old = host.querySelector(':scope > .include-correct-switch[data-view="' + viewKey + '"]');
        if (old) old.remove();

        var label = document.createElement('label');
        label.className = 'include-correct-switch';
        label.setAttribute('data-view', viewKey);
        var input = document.createElement('input');
        input.type = 'checkbox';
        input.checked = isOn(viewKey);
        input.setAttribute('data-testid', testidFor(viewKey));
        var text = document.createElement('span');
        text.className = 'include-correct-switch-text';
        text.textContent = LABEL;
        var status = document.createElement('span');
        status.className = 'include-correct-switch-status';
        status.setAttribute('role', 'status');
        status.setAttribute('data-testid', testidFor(viewKey) + '-status');
        label.appendChild(input);
        label.appendChild(text);
        label.appendChild(status);

        var seq = 0;
        input.addEventListener('change', async function () {
            var on = input.checked;
            var was = !on;
            var mine = ++seq;
            status.textContent = '';
            views[viewKey] = on;
            notify(on);
            try {
                var saved = await global.api.setIncludeCorrectForView(viewKey, on);
                if (saved && saved.views && mine === seq) {
                    views = Object.assign({}, saved.views);
                }
            } catch (e) {
                if (mine !== seq) return;
                views[viewKey] = was;
                input.checked = was;
                var why = (e && e.message) ? e.message : String(e);
                status.textContent = 'Not saved, so the switch is back as it was: ' + why;
                notify(was);
            }
        });

        function notify(value) {
            if (typeof onChange !== 'function') return;
            try {
                var result = onChange(value);
                if (result && typeof result.catch === 'function') {
                    result.catch(function (err) {
                        if (global.console) console.error('Include correct answers: reload failed', err);
                    });
                }
            } catch (err) {
                if (global.console) console.error('Include correct answers: reload failed', err);
            }
        }

        var sizes = host.querySelector(':scope > .size-preset-group');
        if (sizes) host.insertBefore(label, sizes);
        else host.appendChild(label);
        return label;
    }

    global.IncludeCorrectSwitch = {
        LABEL: LABEL,
        load: load,
        isOn: isOn,
        mount: mount,
        testidFor: testidFor
    };
})(window);
