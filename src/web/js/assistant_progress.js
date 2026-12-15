/**
 * The steps of a long job in the assistant panel (#1193 Wave 9,
 * `set_progress_steps` and `mark_progress_step`).
 *
 * The model lists the steps of a job that will take several of them and
 * marks each started and done; each change arrives as a `progress` event
 * carrying the whole list, and the panel's state carries it again for a
 * redraw, a reopened conversation and New (which has none, so the list goes).
 * Drawn above the message box as a numbered list. Each step says its state
 * in words (To do, Started, Done) as well as by its mark, never by colour
 * alone; the started step carries `aria-current="step"`. A change is said
 * once in a polite live region ("Step 2 of 5 done: ..."); a redraw says
 * nothing. "Hide steps" folds the list away and keeps the count line, a
 * native button with `aria-expanded`. Everything the model wrote is drawn
 * with textContent, never as markup.
 *
 * Talks to the panel page through `AssistantProgress.attach(root)`, the
 * `#assistant-progress` section, and `AssistantProgress.draw(plan, opts)`.
 */
(function () {
    'use strict';

    const STATE_TEXT = { to_do: 'To do', started: 'Started', done: 'Done' };
    const STATE_MARK = { to_do: '○', started: '▸', done: '✓' };
    const DEFAULT_TITLE = 'Steps WIMI is working through';

    let root = null;
    let folded = false;

    function part(id) {
        return root ? root.querySelector('#' + id) : null;
    }

    function el(tag, className, text) {
        const node = document.createElement(tag);
        if (className) node.className = className;
        if (text != null) node.textContent = text;
        return node;
    }

    function stateOf(step) {
        return Object.prototype.hasOwnProperty.call(STATE_TEXT, step.state) ? step.state : 'to_do';
    }

    function stepRow(step, index, total) {
        const state = stateOf(step);
        const row = el('li', 'assistant-progress-step');
        row.dataset.state = state;
        row.dataset.testid = 'assistant-progress-step';
        if (state === 'started') row.setAttribute('aria-current', 'step');
        const mark = el('span', 'assistant-progress-mark', STATE_MARK[state]);
        mark.setAttribute('aria-hidden', 'true');
        const text = el('span', 'assistant-progress-text', String(step.text || ''));
        // The state in words, read with the step: "Step 2 of 5, Done".
        const said = el('span', 'assistant-progress-state', STATE_TEXT[state]);
        said.dataset.testid = 'assistant-progress-state';
        const where = el('span', 'assistant-sr-only', 'Step ' + (index + 1) + ' of ' + total + ', ');
        row.append(mark, where, said, text);
        return row;
    }

    function countLine(steps) {
        const done = steps.filter((s) => stateOf(s) === 'done').length;
        return done + ' of ' + steps.length + ' done';
    }

    function announce(text) {
        const status = part('assistant-progress-status');
        if (!status) return;
        // Cleared first, so the same words twice are said twice.
        status.textContent = '';
        window.setTimeout(() => { status.textContent = text; }, 50);
    }

    function changeText(plan, changed) {
        const steps = plan.steps;
        if (changed == null) {
            return 'WIMI listed ' + steps.length + (steps.length === 1 ? ' step' : ' steps')
                + (plan.title ? ': ' + plan.title : '') + '.';
        }
        const step = steps[changed - 1];
        if (!step) return '';
        return 'Step ' + changed + ' of ' + steps.length + ' '
            + STATE_TEXT[stateOf(step)].toLowerCase() + ': ' + String(step.text || '') + '.';
    }

    function syncFold() {
        const list = part('assistant-progress-list');
        const toggle = part('assistant-progress-toggle');
        if (list) list.hidden = folded;
        if (toggle) {
            toggle.setAttribute('aria-expanded', folded ? 'false' : 'true');
            toggle.textContent = folded ? 'Show steps' : 'Hide steps';
        }
    }

    /**
     * Draw `plan` (`{title, steps: [{text, state}]}`), or take the list away
     * when there is none. `opts.announce` says the change in the live region;
     * `opts.changed` is the step that changed (counted from 1), or null for a
     * new list.
     */
    function draw(plan, opts) {
        if (!root) return;
        const options = opts || {};
        const list = part('assistant-progress-list');
        const steps = plan && Array.isArray(plan.steps) ? plan.steps : [];
        list.textContent = '';
        if (!steps.length) {
            root.hidden = true;
            part('assistant-progress-status').textContent = '';
            return;
        }
        part('assistant-progress-title').textContent = plan.title ? String(plan.title) : DEFAULT_TITLE;
        part('assistant-progress-count').textContent = countLine(steps);
        steps.forEach((step, i) => list.append(stepRow(step, i, steps.length)));
        root.hidden = false;
        syncFold();
        const current = list.querySelector('[aria-current="step"]');
        if (current && !folded && typeof current.scrollIntoView === 'function') {
            current.scrollIntoView({ block: 'nearest' });
        }
        if (options.announce) announce(changeText(plan, options.changed == null ? null : options.changed));
    }

    function attach(section) {
        root = section || null;
        if (!root) return;
        const toggle = part('assistant-progress-toggle');
        if (toggle) {
            toggle.addEventListener('click', () => {
                folded = !folded;
                syncFold();
            });
        }
        syncFold();
    }

    window.AssistantProgress = { attach, draw, stateText: STATE_TEXT };
})();
