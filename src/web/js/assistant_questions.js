/**
 * Questions as choices in the assistant panel (#1193 Wave 8, `ask_user`).
 *
 * The model asks one to six questions; they arrive as an `ask_user` event
 * and are drawn here as a carousel in the conversation: one question at a
 * time, with Back and Next, a step button per question, and "Send answers"
 * on the last. A choice question is radio buttons (one answer) or
 * checkboxes (any number), always with Other and its own line to type in; a
 * text question is a box. Every answer goes at once through
 * `answerQuestions`, the panel's own slot, and only on a press the browser
 * marks as the student's (`event.isTrusted`), the rule the panel's Allow
 * and Don't follow. "Don't answer" tells WIMI the student chose not to.
 * Stop, New and the rest close the questions from the bridge
 * (`ask_user_closed`); a closed set shows what was answered, or why not.
 *
 * Keyboard: every control is a native one, so Tab, Space and the arrow keys
 * within a radio group work as anywhere. Next and Back move focus to the
 * question they show, and the counter above it is a polite live region.
 * Enter in an Other line or a one-line answer moves to the next question.
 *
 * Everything the model wrote is drawn with textContent, never as markup.
 *
 * Talks to the panel page through `AssistantQuestions.attach(host)`:
 * `host.channel` (the `assistant` object), `host.list` (the transcript),
 * `host.scrollToEnd(force)` and `host.setStatus(text)`.
 */
(function () {
    'use strict';

    let host = null;
    let serial = 0;

    const CLOSED_TEXT = {
        answered: 'You answered.',
        declined: 'You chose not to answer.',
        stopped: 'Not answered: Stop or a new conversation ended the questions.',
        profile_changed: 'Not answered: another profile was opened.',
        closing: 'Not answered: WIMI was closing.',
        not_open: 'Not answered: this conversation was no longer open.',
        no_panel: 'Not answered.',
    };

    function el(tag, className, text) {
        const node = document.createElement(tag);
        if (className) node.className = className;
        if (text != null) node.textContent = text;
        return node;
    }

    function setRow(id) {
        return host && host.list
            ? host.list.querySelector('[data-question-set-id="' + CSS.escape(String(id)) + '"]')
            : null;
    }

    function answerList(items) {
        const dl = el('dl', 'assistant-questions-answers');
        dl.dataset.testid = 'assistant-questions-answers';
        for (const item of items || []) {
            dl.append(el('dt', 'assistant-questions-answer-q', item.question || ''),
                el('dd', 'assistant-questions-answer-a', item.answer || ''));
        }
        return dl;
    }

    // -- one question ----------------------------------------------------------

    function choiceQuestion(q, index, prefix) {
        const multiple = q.kind === 'multiple';
        const type = multiple ? 'checkbox' : 'radio';
        const name = prefix + '-q' + index;
        const group = el('div', 'assistant-question-options');
        group.setAttribute('role', multiple ? 'group' : 'radiogroup');
        group.setAttribute('aria-labelledby', name + '-legend');
        q.options.forEach((label, i) => {
            const row = el('label', 'assistant-question-option');
            const input = document.createElement('input');
            input.type = type;
            input.name = name;
            input.value = String(i);
            input.dataset.testid = 'assistant-question-option';
            row.append(input, el('span', null, label));
            group.appendChild(row);
        });
        const otherRow = el('div', 'assistant-question-option assistant-question-other');
        const otherLabel = el('label', 'assistant-question-other-choice');
        const other = document.createElement('input');
        other.type = type;
        other.name = name;
        other.value = 'other';
        other.dataset.testid = 'assistant-question-other';
        otherLabel.append(other, el('span', null, 'Other'));
        const line = document.createElement('input');
        line.type = 'text';
        line.className = 'form-control assistant-question-other-text';
        line.dataset.testid = 'assistant-question-other-text';
        line.setAttribute('aria-label', 'Other, in your words');
        line.placeholder = 'In your words';
        line.maxLength = 4000;
        // Typing an Other answer chooses Other; for one answer, clearing
        // the line leaves the radio as it is so a choice is never lost.
        line.addEventListener('input', () => { if (line.value.trim()) other.checked = true; });
        otherRow.append(otherLabel, line);
        group.appendChild(otherRow);
        return group;
    }

    function textQuestion(prefix, index) {
        const box = document.createElement('textarea');
        box.className = 'form-control assistant-question-text';
        box.rows = 3;
        box.maxLength = 4000;
        box.dataset.testid = 'assistant-question-text';
        box.setAttribute('aria-labelledby', prefix + '-q' + index + '-legend');
        return box;
    }

    function answerOf(fieldset, q) {
        if (q.kind === 'text') {
            return { text: fieldset.querySelector('textarea').value };
        }
        const choices = [];
        let otherOn = false;
        for (const input of fieldset.querySelectorAll('input[type="radio"], input[type="checkbox"]')) {
            if (!input.checked) continue;
            if (input.value === 'other') otherOn = true;
            else choices.push(Number(input.value));
        }
        const line = fieldset.querySelector('.assistant-question-other-text').value;
        return { choices: choices, other: otherOn ? line : null };
    }

    function answered(fieldset, q) {
        const a = answerOf(fieldset, q);
        if (q.kind === 'text') return !!a.text.trim();
        return a.choices.length > 0 || !!(a.other && a.other.trim());
    }

    // -- the carousel ------------------------------------------------------------

    function add(ev) {
        if (!host || !ev || !ev.id || setRow(ev.id)) return;
        const questions = ev.questions || [];
        serial += 1;
        const prefix = 'assistant-ask-' + serial;
        const li = el('li', 'assistant-item assistant-questions');
        li.dataset.questionSetId = String(ev.id);
        li.dataset.testid = 'assistant-questions';
        const section = el('section', 'assistant-questions-box');
        section.setAttribute('aria-labelledby', prefix + '-title');
        const title = el('p', 'assistant-questions-title',
            questions.length === 1 ? 'WIMI has a question for you'
                : 'WIMI has ' + questions.length + ' questions for you');
        title.id = prefix + '-title';
        const count = el('p', 'assistant-questions-count');
        count.dataset.testid = 'assistant-questions-count';
        count.setAttribute('aria-live', 'polite');

        const steps = el('div', 'assistant-questions-steps');
        steps.setAttribute('role', 'group');
        steps.setAttribute('aria-label', 'Questions');

        const sets = [];
        questions.forEach((q, i) => {
            const fieldset = el('fieldset', 'assistant-question');
            fieldset.dataset.testid = 'assistant-question';
            fieldset.dataset.kind = q.kind;
            const legend = el('legend', 'assistant-question-legend', q.question);
            legend.id = prefix + '-q' + i + '-legend';
            legend.tabIndex = -1;
            fieldset.appendChild(legend);
            if (q.kind === 'multiple') {
                fieldset.appendChild(el('p', 'assistant-question-hint', 'Choose any that apply.'));
            }
            fieldset.appendChild(q.kind === 'text' ? textQuestion(prefix, i) : choiceQuestion(q, i, prefix));
            fieldset.hidden = i !== 0;
            sets.push(fieldset);
            const step = el('button', 'assistant-questions-step', String(i + 1));
            step.type = 'button';
            step.dataset.testid = 'assistant-questions-step';
            step.addEventListener('click', () => show(i, true));
            steps.appendChild(step);
        });

        const error = el('p', 'assistant-questions-error');
        error.setAttribute('role', 'alert');
        error.dataset.testid = 'assistant-questions-error';
        error.hidden = true;

        const nav = el('div', 'assistant-questions-nav');
        const back = el('button', 'btn btn-secondary btn-sm', 'Back');
        back.type = 'button';
        back.dataset.testid = 'assistant-questions-back';
        const next = el('button', 'btn btn-secondary btn-sm', 'Next');
        next.type = 'button';
        next.dataset.testid = 'assistant-questions-next';
        const send = el('button', 'btn btn-primary btn-sm', 'Send answers');
        send.type = 'button';
        send.dataset.testid = 'assistant-questions-send';
        const decline = el('button', 'btn btn-ghost btn-sm', 'Don’t answer');
        decline.type = 'button';
        decline.dataset.testid = 'assistant-questions-decline';
        nav.append(back, next, send, decline);

        let current = 0;

        function refreshSteps() {
            Array.from(steps.children).forEach((step, i) => {
                const done = answered(sets[i], questions[i]);
                step.dataset.answered = done ? 'true' : 'false';
                step.setAttribute('aria-label', 'Question ' + (i + 1)
                    + (done ? ', answered' : ', not answered yet'));
                if (i === current) step.setAttribute('aria-current', 'step');
                else step.removeAttribute('aria-current');
            });
        }

        function show(index, focus) {
            current = Math.max(0, Math.min(sets.length - 1, index));
            sets.forEach((fs, i) => { fs.hidden = i !== current; });
            count.textContent = 'Question ' + (current + 1) + ' of ' + sets.length;
            back.hidden = current === 0;
            next.hidden = current === sets.length - 1;
            send.hidden = current !== sets.length - 1;
            refreshSteps();
            if (focus) {
                const first = sets[current].querySelector('input, textarea');
                (first || sets[current].querySelector('legend')).focus();
            }
        }

        function showError(text) {
            error.textContent = text || '';
            error.hidden = !text;
        }

        section.addEventListener('input', () => { showError(''); refreshSteps(); });
        section.addEventListener('change', refreshSteps);
        section.addEventListener('keydown', (event) => {
            const target = event.target;
            if (event.key !== 'Enter' || !(target instanceof HTMLInputElement)
                    || target.type !== 'text') return;
            event.preventDefault();
            if (current < sets.length - 1) show(current + 1, true);
            else send.focus();
        });
        back.addEventListener('click', () => show(current - 1, true));
        next.addEventListener('click', () => show(current + 1, true));

        send.addEventListener('click', async (event) => {
            // Only the student's own press: a script's click is not trusted,
            // so nothing a page or a tool runs can answer for them.
            if (!event.isTrusted) return;
            const missing = sets.findIndex((fs, i) => !answered(fs, questions[i]));
            if (missing >= 0) {
                show(missing, true);
                showError('Question ' + (missing + 1) + ' has no answer yet. Answer it, or press Don’t answer.');
                return;
            }
            const answers = sets.map((fs, i) => answerOf(fs, questions[i]));
            send.disabled = true;
            let reply;
            try {
                reply = JSON.parse(await host.channel.answerQuestions(String(ev.id),
                    JSON.stringify({ answers: answers })));
            } catch (err) {
                reply = { success: false, error: 'WIMI could not send your answers.' };
            }
            send.disabled = false;
            if (!reply.success) showError(reply.error);
        });

        decline.addEventListener('click', async (event) => {
            if (!event.isTrusted) return;
            let reply;
            try {
                reply = JSON.parse(await host.channel.answerQuestions(String(ev.id),
                    JSON.stringify({ declined: true })));
            } catch (err) {
                reply = { success: false, error: 'WIMI could not send that.' };
            }
            if (!reply.success) showError(reply.error);
        });

        section.append(title, count, steps);
        sets.forEach((fs) => section.appendChild(fs));
        section.append(error, nav);
        li.appendChild(section);
        host.list.appendChild(li);
        show(0, false);
        host.scrollToEnd(true);  // it waits for the student, so it is always shown
        host.setStatus('WIMI is waiting for your answers.');
    }

    function close(id, outcome, answers) {
        const li = setRow(id);
        if (!li || li.dataset.closed) return;
        li.dataset.closed = outcome || 'stopped';
        const hadFocus = li.contains(document.activeElement);
        const section = li.querySelector('.assistant-questions-box');
        if (section) {
            for (const part of section.querySelectorAll(
                '.assistant-questions-count, .assistant-questions-steps, .assistant-question, '
                + '.assistant-questions-error, .assistant-questions-nav')) {
                part.remove();
            }
            if (outcome === 'answered') section.appendChild(answerList(answers));
            const note = el('p', 'assistant-questions-note', CLOSED_TEXT[outcome] || CLOSED_TEXT.stopped);
            note.dataset.testid = 'assistant-questions-note';
            note.tabIndex = -1;
            section.appendChild(note);
            // The control that had focus is gone; keep the student's place.
            if (hadFocus) note.focus();
        }
        if (host) host.setStatus('');
    }

    // A reopened or redrawn conversation: the answers, as the student's.
    function answeredItem(item) {
        if (!host) return null;
        const li = el('li', 'assistant-item assistant-item--student assistant-item--answers');
        li.dataset.testid = 'assistant-answers';
        li.append(el('span', 'assistant-who', 'You'), answerList(item.items));
        host.list.appendChild(li);
        return li;
    }

    window.AssistantQuestions = {
        attach: function (value) { host = value; },
        add: add,
        close: close,
        answeredItem: answeredItem,
    };
})();
