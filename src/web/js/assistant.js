/**
 * The assistant panel's page (#984 Wave 6).
 *
 * Talks only to `assistant` (AssistantPanelBridge) on the panel's own
 * channel. The reply arrives as `assistantPanelEvent` signals, queued to the
 * GUI thread: text deltas, tool calls starting and finishing, and the end of
 * the turn. Everything the model or a tool says is drawn with textContent,
 * never as markup: an entry the assistant read may carry text written to
 * look like instructions, and it must stay inert text here.
 *
 * Gated (docs/guides/PAGE_GATE.md): markAssistantReady() is the one place
 * that removes `inert`, from a `finally`, with a fail-open timer.
 *
 * #1077 (owner, 2026-11-21): the "Changing things is off" notice carries its own
 * checkbox, which calls `setWriteEnabled` on the panel's object and hides
 * the notice once changes are on; past conversations are listed from the
 * profile (`listConversations`), reopened (`openConversation`) and deleted
 * (`deleteConversation`); the message box starts at two lines and grows
 * with what is typed.
 *
 * #1079 (owner, 2026-11-21): the message bar carries "Control the bank
 * page", the switch that lets the assistant navigate, click and type in the
 * question bank pane (`setBrowserControlEnabled`, the same setting as
 * Settings, Assistant). Each action arrives as a `tool_finished` notice line.
 * A click that looks irreversible arrives as `browser_confirm`: a row with
 * Allow and Don't, answered through `answerBrowserConfirmation` and only by
 * a press the browser marks as the student's (`event.isTrusted`). It closes
 * on `browser_confirm_closed` (answered, a minute without an answer, or
 * Stop). A memory the assistant wants to save after reading or using the
 * bank page (#1089) arrives the same way, with `action: 'remember'`, and
 * since #1117 (owner decision 7) waits with no time limit: one left
 * unanswered stays waiting in the profile and is listed again with Allow
 * and Don't (`getPendingMemories`, `answerPendingMemory`).
 *
 * #1079 follow-up (owner, comment 14585, and the owner's choice of visuals):
 * each action in the pane is a row in the style of Claude Code's action
 * lines, a status dot, a bold verb and its target, with one result line
 * under it ("⎿ loaded …"); consecutive rows group under a button that says
 * how many and collapses them. While a turn runs the status line reads
 * "Step N of 50: …". A turn that used its 50 steps ends with Continue, which
 * carries the same conversation on (`continueTurn`) without a new message.
 *
 * #1095 (owner, 2026-11-22): the number is the student's, Settings,
 * Assistant (5 to 500, default 50), read by the bridge when each turn
 * starts; `tool_started` and `turn_end` carry it as `step_cap`. A turn that
 * reaches it opens the step-limit dialog: it says how many steps WIMI took,
 * offers Continue (one more batch of the same size), and links to the
 * setting (`openStepLimitSetting`, the main view's own navigation). Not
 * now closes it and leaves the Continue button beside Send.
 *
 * #1090 (owner, 2026-11-21): the assistant is WIMI the Fox. The panel is
 * titled WIMI and replies are labelled WIMI. Each row's dot became a small
 * WIMI (wimi_fox.js) in the pose of its action: moving while it runs, still
 * when it is done, still with an error mark when it was refused or failed.
 * While it runs the row reads WIMI's words for it (`action.playful`, from a
 * fixed list in app/assistant/actions.py, never from the model); finished,
 * it reads the plain verb and target again, and the result line is as
 * before. A thinking WIMI sits beside the status line while it waits on the
 * model, and an empty conversation opens with WIMI's hello.
 *
 * #1102 Wave 3 (owner's decisions on #1102): a run over a session. "Run over
 * a session" opens the run dialog: the instruction, the number of questions
 * and the pause (the last run's, remembered), what WIMI may record (metadata
 * only every time; the text choice carries its own warning), and the account
 * warning, shown before every run. Start is `startLoopRun`; the bridge
 * refuses it with a sentence while "Control the bank page" is off or no
 * session is open, and the dialog shows it. The run's events
 * (`loop_run_started`, `loop_question_started`, `loop_question_ended`,
 * `loop_run_ended`) draw a line per question in the conversation, and
 * `loop_run_progress` redraws the run strip above the form: "Question 14 of
 * 40, 2 skipped" with Stop while it runs, and Resume and End for a paused
 * run, listed again after a restart (`getLoopRunState`).
 *
 * #1193 Wave 8: questions the model asks with `ask_user` arrive as an
 * `ask_user` event and are drawn by assistant_questions.js, a carousel in
 * the conversation answered through `answerQuestions`; `ask_user_closed`
 * closes them, and a reopened conversation draws the answers as the
 * student's (`role: 'answers'`).
 *
 * #1193 Wave 9: the steps of a long job arrive as a `progress` event with
 * the whole list and are drawn by assistant_progress.js above the message
 * box; the panel's state (`data.progress`) draws them again on a redraw, a
 * reopen and New.
 *
 * #1193 Wave 10: a turn that made changes ends with a block listing them
 * (assistant_turn_changes.js): what each changed, field by field, each one's
 * own Undo and "Undo all of this turn". It is drawn at `turn_end`, and a
 * redrawn or reopened conversation carries a `role: 'changes'` row where
 * each such turn ended, which the module fills from the store.
 */
(function () {
    'use strict';

    const GATE_FAIL_OPEN_MS = 15000;
    let assistant = null;
    let busy = false;
    let replyText = null;     // the <p> the current reply is being written into
    let released = false;
    // Events of a turn from a conversation that has been cleared arrive late
    // (its turn_end comes after 'cleared'); 'cleared' says the last job id
    // issued before it, and anything at or below it is dropped.
    let staleUpTo = 0;
    // The row of the student's last sent message, so a send that failed
    // before WIMI answered can take it back (#1105).
    let lastStudentRow = null;
    // The longest the message box grows to, as a share of the panel.
    const BOX_MAX_SHARE = 0.4;
    // #1092: counts conversation switches ('cleared'), so a transcript can
    // tell whether the conversation it was spoken into is still open.
    let conversationEpoch = 0;
    let dictation = null;

    function $(id) { return document.getElementById(id); }

    function markAssistantReady(message) {
        if (released) return;
        released = true;
        const page = document.querySelector('.assistant-page');
        if (page) page.removeAttribute('inert');
        try {
            if (typeof PageGate !== 'undefined') PageGate.release(message || 'WIMI is ready.');
        } catch (err) {
            // The voice is for assistive tech; it must never keep the page gated.
        }
    }

    function parse(raw) {
        try { return JSON.parse(raw); } catch (e) { return { success: false, error: 'The panel could not read its answer.' }; }
    }

    // Follow the newest item only while the student is at the bottom
    // (owner, machine B 2026-11-21: every row yanked the view down, so a long
    // turn could not be read back while it ran). Scrolling up stops the
    // following and shows "Jump to latest"; the button, scrolling back down,
    // or sending a message starts it again.
    const FOLLOW_SLACK_PX = 24;
    let following = true;
    // New items are counted as rows (<li>, messages and action rows alike)
    // added since the student scrolled up, not as calls: one streamed
    // message scrolls several times.
    let seenRows = 0;

    function rowCount() {
        return $('assistant-transcript').querySelectorAll('li').length;
    }

    function atBottom(log) {
        return log.scrollHeight - log.scrollTop - log.clientHeight < FOLLOW_SLACK_PX;
    }

    function updateJump() {
        const btn = $('assistant-jump');
        if (!btn) return;
        btn.hidden = following;
        const unseen = Math.max(0, rowCount() - seenRows);
        btn.textContent = unseen
            ? 'Jump to latest (' + unseen + ' new)'
            : 'Jump to latest';
    }

    function scrollToEnd(force) {
        const log = $('assistant-transcript');
        if (force) following = true;
        if (following) {
            log.scrollTop = log.scrollHeight;
            seenRows = rowCount();
        }
        updateJump();
    }

    function onTranscriptScroll() {
        const was = following;
        following = atBottom($('assistant-transcript'));
        if (following || was) seenRows = rowCount();
        updateJump();
    }

    function addItem(kind, text) {
        const li = document.createElement('li');
        li.className = 'assistant-item assistant-item--' + kind;
        const who = document.createElement('span');
        who.className = 'assistant-who';
        who.textContent = kind === 'student' ? 'You' : kind === 'assistant' ? 'WIMI' : '';
        if (who.textContent) li.appendChild(who);
        const body = document.createElement('p');
        body.className = 'assistant-text';
        body.textContent = text || '';
        li.appendChild(body);
        $('assistant-transcript').appendChild(li);
        scrollToEnd();
        return body;
    }

    // The model's name and the status line share one place: the status
    // while it has something to say, the model otherwise.
    function setStatus(text) {
        $('assistant-status').textContent = text || '';
        syncModelLine();
    }

    function syncModelLine() {
        const model = $('assistant-model');
        model.hidden = !model.textContent || !!$('assistant-status').textContent;
    }

    function setBusy(value) {
        busy = value;
        $('assistant-send').disabled = value;
        $('assistant-stop').hidden = !value;
        if (!value) {
            setStatus('');
            statusFox(false);
        }
    }

    // #1090: WIMI thinking beside the status line, while it waits on the
    // model or runs a tool that draws no row of its own.
    function statusFox(show) {
        const slot = $('assistant-status-fox');
        if (!slot || typeof WimiFox === 'undefined') return;
        if (show && !slot.firstChild) slot.appendChild(WimiFox.svg('think', { live: true, size: 20 }));
        slot.hidden = !show;
    }

    // #1090: the hello shows while the conversation has nothing in it.
    function syncEmpty() {
        const empty = $('assistant-empty');
        if (empty) empty.hidden = !!$('assistant-transcript').firstElementChild;
    }

    function growBox() {
        const box = $('assistant-message');
        box.style.height = 'auto';
        const most = Math.round(window.innerHeight * BOX_MAX_SHARE);
        box.style.height = Math.min(box.scrollHeight + 2, most) + 'px';
    }

    function showProblem(text) {
        const p = $('assistant-problem');
        p.textContent = text || '';
        p.hidden = !text;
    }

    function friendly(name) {
        return String(name || '').replace(/_/g, ' ');
    }

    // #1117 Wave 2: an assistant's change is made at once, and a removal
    // asks first. The row says which happened, from the tool's own status.
    function changeLine(ev) {
        const which = ' (change ' + ev.proposal_id + ')';
        switch (ev.status) {
        case 'applied':
            return ev.asked_first
                ? 'You accepted a removal' + which + '. You can undo it on the Assistant changes page.'
                : 'Made a change' + which + '. It is marked as entered by the AI assistant, and you can undo it.';
        case 'rejected':
            return 'You said no to a removal' + which + ', so nothing was removed.';
        case 'stale':
            return 'A change was not made' + which
                + ': what it was based on has changed since.';
        case 'failed':
            return 'A change could not be made' + which + '.';
        default:
            return (ev.asked_first ? 'A removal' : 'A change') + which
                + ' waits for you on the Assistant changes page.';
        }
    }

    // #1024: text the student sent from the question-bank pane. It goes into
    // the box above whatever they had typed, and is never sent by itself:
    // they add their question and press Send.
    async function takeQuote() {
        const reply = parse(await assistant.takeQuote());
        const quote = (reply.data || {}).text;
        if (!quote) return;
        const box = $('assistant-message');
        box.value = quote + box.value;
        box.focus();
        box.setSelectionRange(box.value.length, box.value.length);
        growBox();
        box.scrollTop = box.scrollHeight;
        setStatus('The selection is in the message box. Add your question, then send it.');
    }

    function onEvent(raw) {
        const ev = parse(raw);
        if (ev.kind !== 'cleared' && typeof ev.job_id === 'number' && ev.job_id <= staleUpTo) return;
        switch (ev.kind) {
        case 'turn_started':
            showContinue(false);
            closeStepLimit(false);
            setBusy(true);
            replyText = null;
            setStatus('WIMI is thinking.');
            statusFox(true);
            break;
        case 'text':
            if (!replyText) replyText = addItem('assistant', '');
            replyText.textContent += ev.text || '';
            scrollToEnd();
            break;
        case 'tool_started':
            setStatus(ev.step
                ? 'Step ' + ev.step + ' of ' + ev.step_cap + ': ' + (ev.doing || friendly(ev.name))
                : 'Using ' + friendly(ev.name) + '.');
            replyText = null;
            // The row's own WIMI moves while an action runs; one is enough.
            statusFox(!ev.action);
            if (ev.action) startAction(ev.action);
            break;
        case 'tool_finished':
            if (busy) statusFox(true);
            if (ev.action) {
                // #1079: the row says it, refusals included.
                finishAction(ev.action);
                break;
            }
            // #1078: a read of the question bank page, by host only.
            if (ev.notice) addItem('tool', ev.notice);
            if (ev.proposal_id != null) {
                addItem('tool', changeLine(ev));
            } else if (!ev.ok && ev.message) {
                addItem('tool', friendly(ev.name) + ': ' + ev.message);
            }
            break;
        case 'turn_end':
            setBusy(false);
            replyText = null;
            settleRunningActions();
            if (typeof ev.unsent === 'string') {
                takeBackUnsent(ev.unsent);
                addItem('notice', (ev.message ? ev.message + ' ' : '')
                    + 'Your message was not sent. It is back in the message box.');
            } else if (ev.state !== 'done' && ev.message) {
                addItem('notice', ev.message);
            }
            showContinue(ev.state === 'step_cap');
            if (ev.state === 'step_cap') openStepLimit(ev.step_cap || ev.steps);
            // #1193 Wave 10: what this turn changed, with Undo.
            if (window.AssistantTurnChanges) AssistantTurnChanges.showLatest();
            break;
        case 'quote':
            takeQuote();
            break;
        case 'turn_changes_changed':
            // #1269: a change was made or undone elsewhere, an Anki job's
            // finish included: each turn's list reads the store again.
            if (window.AssistantTurnChanges) AssistantTurnChanges.refreshAll();
            break;
        case 'browser_confirm':
            addConfirm(ev);
            break;
        case 'browser_confirm_closed':
            closeConfirm(ev.id, ev.outcome);
            break;
        case 'ask_user':
            // #1193 Wave 8: questions as choices (assistant_questions.js).
            if (window.AssistantQuestions) {
                AssistantQuestions.add(ev);
                statusFox(false);
            }
            break;
        case 'progress':
            // #1193 Wave 9: a long job's steps (assistant_progress.js).
            drawProgress(ev.plan, true, ev.changed);
            break;
        case 'ask_user_closed':
            if (window.AssistantQuestions) AssistantQuestions.close(ev.id, ev.outcome, ev.answers);
            if (busy) setStatus('WIMI is thinking.');
            break;
        case 'pending_memories_changed':
            refreshPendingMemories();
            break;
        case 'cleared':
            // #1092: a transcript that was recorded for the conversation
            // before this one is discarded when it arrives, and says so.
            conversationEpoch += 1;
            if (typeof ev.after_job === 'number') staleUpTo = Math.max(staleUpTo, ev.after_job);
            $('assistant-transcript').textContent = '';
            replyText = null;
            showContinue(false);
            closeStepLimit(false);
            setBusy(false);
            // A new conversation, a reopened one, or a profile switch: draw
            // whatever the panel holds now, and the profile's list.
            redrawTranscript();
            refreshHistory();
            break;
        case 'loop_run_started':
            // #1102 Wave 3: the panel is busy for the whole run; Stop pauses it.
            showContinue(false);
            setBusy(true);
            replyText = null;
            setStatus('WIMI is running over the session.');
            statusFox(true);
            break;
        case 'loop_question_started':
            replyText = null;
            settleRunningActions();
            addItem('notice', 'Question ' + ev.ordinal + ' of up to ' + ev.question_cap + '.');
            break;
        case 'loop_question_ended':
            replyText = null;
            if (ev.status === 'failed' || ev.status === 'skipped') {
                addItem('notice', 'Question ' + ev.ordinal + ' ' + ev.status + ': '
                    + String(ev.note || QUESTION_REASONS[ev.reason] || friendly(ev.reason)).replace(/\.$/, '') + '.');
            }
            break;
        case 'loop_run_ended':
            setBusy(false);
            replyText = null;
            settleRunningActions();
            if (ev.message) addItem('notice', ev.message);
            refreshRuns();
            break;
        case 'loop_run_progress':
            drawRunProgress(ev.run);
            break;
        case 'switches_changed':
            // #1258: an Anki switch changed in Settings, Assistant.
            refreshState();
            break;
        case 'conversations_changed':
            refreshHistory();
            break;
        default:
            break;
        }
    }

    let openId = null;

    // -- a run over a session (#1102 Wave 3) --------------------------------

    // Why a question failed or was skipped, from the driver's reason codes
    // (app/assistant/loop_runs.py), when the model gave no note.
    const QUESTION_REASONS = {
        step_cap: 'it used all its steps',
        stuck: 'WIMI kept trying the same thing',
        no_report: 'WIMI did not say how it ended',
        model_failed: 'WIMI could not finish it',
        internal: 'something inside WIMI failed',
        click_not_answered: 'a click waited for your Allow and got no answer',
        removal_refused: 'a removal is not allowed inside a run',
    };

    function runRow(run) {
        const li = document.createElement('li');
        li.className = 'assistant-run-item';
        li.dataset.runId = String(run.id);
        li.dataset.status = run.status;
        li.dataset.testid = 'assistant-run-item';
        const text = document.createElement('p');
        text.className = 'assistant-run-progress';
        text.dataset.testid = 'assistant-run-progress';
        text.textContent = run.progress || '';
        const what = document.createElement('span');
        what.className = 'assistant-run-what';
        what.textContent = '\u201c' + (run.instruction || '') + '\u201d'
            + (run.session_label ? ', ' + run.session_label : '');
        text.appendChild(what);
        li.appendChild(text);
        const button = (label, testid, handler) => {
            const b = document.createElement('button');
            b.type = 'button';
            b.className = 'btn btn-secondary btn-sm';
            b.dataset.testid = testid;
            b.textContent = label;
            b.addEventListener('click', handler);
            li.appendChild(b);
        };
        if (run.status === 'running') {
            button('Stop', 'assistant-run-stop', pauseRun);
        } else if (run.status === 'paused') {
            button('Resume', 'assistant-run-resume', () => resumeRun(run.id));
            button('End', 'assistant-run-end', () => endRun(run.id));
        }
        return li;
    }

    // One row per run going or paused; a finished or ended run leaves.
    function drawRunProgress(run) {
        if (!run) return;
        const list = $('assistant-run-list');
        const old = list.querySelector('[data-run-id="' + CSS.escape(String(run.id)) + '"]');
        const keep = run.status === 'running' || run.status === 'paused';
        if (!keep) {
            if (old) old.remove();
            setStatus(run.progress);
            return;
        }
        const row = runRow(run);
        if (old) old.replaceWith(row);
        else list.prepend(row);
    }

    async function refreshRuns() {
        if (!assistant) return null;
        const reply = parse(await assistant.getLoopRunState());
        const data = reply.data || {};
        $('assistant-run-list').replaceChildren(...(data.runs || []).map(runRow));
        return data;
    }

    async function pauseRun() {
        const reply = parse(await assistant.pauseLoopRun());
        if (!reply.success) setStatus(reply.error);
    }

    async function resumeRun(id) {
        const reply = parse(await assistant.resumeLoopRun(Number(id)));
        if (!reply.success) {
            setStatus(reply.error);
            return;
        }
    }

    async function endRun(id) {
        const reply = parse(await assistant.endLoopRun(Number(id)));
        if (!reply.success) {
            setStatus(reply.error);
            return;
        }
        drawRunProgress((reply.data || {}).run);
    }

    function runDialogOpen() {
        return !$('assistant-run-dialog').hidden;
    }

    function showRunError(text) {
        const p = $('assistant-run-error');
        p.textContent = text || '';
        p.hidden = !text;
    }

    async function openRunDialog() {
        const data = (await refreshRuns()) || {};
        const defaults = data.defaults || {};
        $('assistant-run-cap').value = defaults.question_cap != null ? defaults.question_cap : '';
        $('assistant-run-pause').value = defaults.pause_seconds != null ? defaults.pause_seconds : '';
        // Decision 1: asked every run, never remembered.
        $('assistant-run-collect-metadata').checked = true;
        $('assistant-run-collect-text').checked = false;
        $('assistant-run-session').textContent = data.session_label
            ? 'review session ' + data.session_label
            : 'the review session open on the entry form';
        showRunError('');
        $('assistant-run-dialog').hidden = false;
        $('assistant-run-instruction').focus();
    }

    function closeRunDialog() {
        if (!runDialogOpen()) return;
        $('assistant-run-dialog').hidden = true;
        $('assistant-run-open').focus();
    }

    async function startRun(event) {
        if (event) event.preventDefault();
        const collect = $('assistant-run-collect-text').checked ? 'with_text' : 'metadata';
        const reply = parse(await assistant.startLoopRun(JSON.stringify({
            instruction: $('assistant-run-instruction').value,
            question_cap: $('assistant-run-cap').value,
            pause_seconds: $('assistant-run-pause').value,
            collect_mode: collect,
        })));
        if (!reply.success) {
            showRunError(reply.error);
            return;
        }
        $('assistant-run-instruction').value = '';
        closeRunDialog();
    }

    // -- Continue and the action rows (#1079 follow-up) ---------------------

    function showContinue(show) {
        $('assistant-continue').hidden = !show;
    }

    // -- the step-limit dialog (#1095) -------------------------------------

    function stepLimitOpen() {
        return !$('assistant-step-limit').hidden;
    }

    function openStepLimit(steps) {
        const n = Number(steps);
        const count = Number.isFinite(n) && n > 0 ? String(n) : '';
        $('assistant-step-limit-count').textContent = count;
        $('assistant-step-limit-count-2').textContent = count;
        $('assistant-step-limit').hidden = false;
        // modal_dialog.js moves focus in and returns it on close; Continue
        // is the answer most students want, so it is where focus lands.
        $('assistant-step-limit-continue').focus();
    }

    // `toContinue`: put focus on the Continue button beside Send, which is
    // still there, rather than on whatever had it before the turn ended.
    function closeStepLimit(toContinue) {
        if (!stepLimitOpen()) return;
        $('assistant-step-limit').hidden = true;
        if (toContinue && !$('assistant-continue').hidden) $('assistant-continue').focus();
    }

    async function openStepLimitSetting() {
        closeStepLimit(true);
        const reply = parse(await assistant.openStepLimitSetting());
        if (!reply.success) {
            setStatus('Settings could not be opened from here. Open Settings, then WIMI, to change the number of steps.');
            return;
        }
        setStatus('Settings is open at the number of steps. Press Continue here when you are ready.');
    }

    function drawTranscript(items) {
        for (const item of items || []) {
            if (item.role === 'action' && item.action) finishAction(item.action, true);
            else if (item.role === 'answers' && window.AssistantQuestions) AssistantQuestions.answeredItem(item);
            else if (item.role === 'answers') addItem('student', item.text);
            else if (item.role === 'changes') {
                // #1193 Wave 10: a turn's changes, filled from the store.
                if (window.AssistantTurnChanges) AssistantTurnChanges.placeholder(item.turn);
            } else addItem(item.role, item.text);
        }
    }

    const STATE_TEXT = { running: 'Running: ', done: 'Done: ', error: 'Not done: ' };

    // The group the next row joins: the transcript's last item when it is a
    // group, else a new one. Anything else in between starts a new group.
    function actionGroup() {
        const log = $('assistant-transcript');
        const last = log.lastElementChild;
        if (last && last.classList.contains('assistant-actions')) return last;
        const li = document.createElement('li');
        li.className = 'assistant-item assistant-actions';
        li.dataset.testid = 'assistant-actions';
        const toggle = document.createElement('button');
        toggle.type = 'button';
        toggle.className = 'assistant-actions-toggle';
        toggle.dataset.testid = 'assistant-actions-toggle';
        toggle.setAttribute('aria-expanded', 'true');
        const list = document.createElement('ol');
        list.className = 'assistant-actions-list';
        list.id = 'assistant-actions-' + (log.querySelectorAll('.assistant-actions').length + 1);
        toggle.setAttribute('aria-controls', list.id);
        toggle.addEventListener('click', () => {
            const open = toggle.getAttribute('aria-expanded') !== 'true';
            toggle.setAttribute('aria-expanded', open ? 'true' : 'false');
            list.hidden = !open;
        });
        li.append(toggle, list);
        log.appendChild(li);
        return li;
    }

    function countActions(group) {
        const n = group.querySelectorAll('.assistant-action').length;
        group.querySelector('.assistant-actions-toggle').textContent =
            n === 1 ? '1 action' : n + ' actions';
    }

    // #1090: WIMI in the pose of the action, moving only while it runs, with
    // the error mark when it was refused or failed.
    function actionFox(action, state) {
        const slot = document.createElement('span');
        slot.className = 'assistant-action-fox';
        slot.setAttribute('aria-hidden', 'true');
        if (typeof WimiFox !== 'undefined') {
            slot.appendChild(WimiFox.svg(action.kind || 'tool',
                { live: state === 'running', error: state === 'error' }));
        }
        return slot;
    }

    function fillAction(row, action) {
        row.dataset.state = action.state || 'running';
        row.dataset.tool = action.tool || '';
        row.dataset.kind = action.kind || 'tool';
        row._action = action;
        row.textContent = '';
        const head = document.createElement('p');
        head.className = 'assistant-action-head';
        const state = document.createElement('span');
        state.className = 'assistant-sr-only';
        state.textContent = STATE_TEXT[row.dataset.state] || '';
        head.appendChild(state);
        if (row.dataset.state === 'running' && action.playful) {
            // WIMI's words while it works; the plain verb comes back when
            // the action finishes.
            const words = document.createElement('span');
            words.className = 'assistant-action-playful';
            words.textContent = action.playful + '\u2026';
            head.appendChild(words);
        } else {
            const verb = document.createElement('span');
            verb.className = 'assistant-action-verb';
            verb.textContent = action.verb || '';
            head.appendChild(verb);
            if (action.target) {
                const target = document.createElement('span');
                target.className = 'assistant-action-target';
                target.textContent = ' ' + action.target;
                head.appendChild(target);
            }
        }
        row.append(actionFox(action, row.dataset.state), head);
        if (action.result) {
            const result = document.createElement('p');
            result.className = 'assistant-action-result';
            const elbow = document.createElement('span');
            elbow.setAttribute('aria-hidden', 'true');
            elbow.textContent = '\u23bf ';
            const text = document.createElement('span');
            text.textContent = action.result;
            result.append(elbow, text);
            row.appendChild(result);
        }
    }

    function startAction(action) {
        const group = actionGroup();
        const row = document.createElement('li');
        row.className = 'assistant-action';
        row.dataset.testid = 'assistant-action';
        fillAction(row, action);
        group.querySelector('.assistant-actions-list').appendChild(row);
        countActions(group);
        scrollToEnd();
        return row;
    }

    // A finished action replaces its running row (the newest running row of
    // the same tool), or is added as a new row (a redrawn transcript).
    function finishAction(action, redraw) {
        let row = null;
        if (!redraw) {
            const running = document.querySelectorAll(
                '.assistant-action[data-state="running"][data-tool="' + CSS.escape(action.tool || '') + '"]');
            row = running.length ? running[running.length - 1] : null;
        }
        if (row) fillAction(row, action);
        else startAction(action);
        scrollToEnd();
    }

    // A turn that ended (Stop, a failure) leaves no row drawn as running.
    function settleRunningActions() {
        document.querySelectorAll('.assistant-action[data-state="running"]').forEach((row) => {
            const action = row._action || { tool: row.dataset.tool, kind: row.dataset.kind };
            fillAction(row, Object.assign({}, action, {
                state: 'error', result: action.result || 'stopped before it answered',
            }));
        });
    }

    // -- the pane's control (#1079) ---------------------------------------

    const CONFIRM_ACTIONS = { click: 'click', press_key: 'press a key on' };
    const CLOSED_TEXT = {
        allow: 'You allowed it.',
        deny: 'You chose Don\u2019t, so WIMI did not do it.',
        timeout: 'No answer within a minute, so WIMI did not do it.',
        stopped: 'Stopped, so WIMI did not do it.',
        no_panel: 'WIMI could not ask, so it did not do it.',
        allow_trust: 'You allowed it and trusted the folder. Settings, Assistant lists the '
            + 'folders WIMI reads images from without asking.',
    };

    // #1193 Wave 9: the steps of a long job; `announce` only for a change
    // as it happens, never for a redraw.
    function drawProgress(plan, announce, changed) {
        if (!window.AssistantProgress) return;
        AssistantProgress.draw(plan || null, { announce: !!announce, changed: changed == null ? null : changed });
    }

    // #1193 Wave 8: questions still waiting when the page draws again.
    function drawPendingQuestions(items) {
        if (!window.AssistantQuestions) return;
        for (const pending of items || []) AssistantQuestions.add(pending);
    }

    function confirmRow(id) {
        return document.querySelector('[data-confirm-id="' + CSS.escape(String(id)) + '"]');
    }

    function addConfirm(ev) {
        if (!ev.id || confirmRow(ev.id)) return;
        const li = document.createElement('li');
        li.className = 'assistant-item assistant-item--tool assistant-item--confirm';
        li.dataset.confirmId = String(ev.id);
        li.dataset.testid = 'assistant-confirm';
        const body = document.createElement('p');
        body.className = 'assistant-text';
        const verb = CONFIRM_ACTIONS[ev.action] || 'click';
        if (ev.action === 'remember') {
            // #1089: a memory saved after WIMI read or controlled the
            // question bank page waits for the student's OK. #1117: it
            // waits as long as it takes, and one left unanswered is kept.
            li.dataset.confirmKind = 'remember';
            const what = ev.memory_kind === 'update'
                ? 'WIMI wants to change a memory ' + (ev.host || 'in general') + ' to: \u201c'
                : 'WIMI wants to remember this ' + (ev.host || 'in general') + ': \u201c';
            body.textContent = what + (ev.text || ev.label || '') + '\u201d. WIMI has read or used the '
                + 'question bank page since your last message, so it asks first. '
                + 'Allow it? WIMI waits for your answer. If you stop it or leave, '
                + 'WIMI keeps it unsaved and asks you again.';
        } else if (ev.action === 'read_file') {
            // #1153 Wave 4 (owner: "ask each time, with a trust this
            // directory"): the full path, and no time limit.
            li.dataset.confirmKind = 'read_file';
            body.textContent = 'WIMI wants to read this image file on your computer and add it '
                + 'to an entry: \u201c' + (ev.text || ev.label || '') + '\u201d. Allow it? WIMI '
                + 'waits for your answer and reads nothing until you allow it.';
        } else {
            body.textContent = 'WIMI wants to ' + verb + ' \u201c' + (ev.label || 'an unnamed button')
                + '\u201d' + (ev.host ? ' on ' + ev.host : '') + '. That may not be undoable. '
                + 'Allow it? WIMI waits a minute, then does not.';
        }
        const actions = document.createElement('div');
        actions.className = 'assistant-confirm-actions';
        const allow = document.createElement('button');
        allow.type = 'button';
        allow.className = 'btn btn-secondary btn-sm';
        allow.dataset.testid = 'assistant-confirm-allow';
        allow.textContent = 'Allow';
        const deny = document.createElement('button');
        deny.type = 'button';
        deny.className = 'btn btn-secondary btn-sm';
        deny.dataset.testid = 'assistant-confirm-deny';
        deny.textContent = 'Don\u2019t';
        if (ev.action === 'read_file') {
            allow.addEventListener('click', (e) => answerFileRead(e, ev.id, 'allow'));
            deny.addEventListener('click', (e) => answerFileRead(e, ev.id, 'deny'));
            actions.append(allow);
            // Offered only when the prompt names a folder WIMI would trust;
            // the folder is the prompt's own, never sent back from here.
            if (ev.folder) {
                const trust = document.createElement('button');
                trust.type = 'button';
                trust.className = 'btn btn-secondary btn-sm';
                trust.dataset.testid = 'assistant-confirm-trust';
                trust.textContent = 'Allow, and trust this folder';
                trust.title = ev.folder;
                trust.addEventListener('click', (e) => answerFileRead(e, ev.id, 'allow_trust'));
                actions.append(trust);
            }
            actions.append(deny);
        } else {
            allow.addEventListener('click', (e) => answerConfirm(e, ev.id, true));
            deny.addEventListener('click', (e) => answerConfirm(e, ev.id, false));
            actions.append(allow, deny);
        }
        li.append(body, actions);
        $('assistant-transcript').appendChild(li);
        scrollToEnd(true);  // it waits for the student, so it is always shown
        setStatus('WIMI is waiting for your answer.');
        statusFox(false);
    }

    function closeConfirm(id, outcome) {
        const li = confirmRow(id);
        if (!li || li.dataset.closed) return;
        li.dataset.closed = outcome;
        const actions = li.querySelector('.assistant-confirm-actions');
        if (actions) actions.remove();
        const note = document.createElement('p');
        note.className = 'assistant-text';
        const kept = li.dataset.confirmKind === 'remember' && outcome !== 'allow' && outcome !== 'deny';
        note.textContent = kept ? MEMORY_KEPT_TEXT : (CLOSED_TEXT[outcome] || CLOSED_TEXT.timeout);
        li.appendChild(note);
        if (busy) setStatus('WIMI is thinking.');
        if (kept) refreshPendingMemories();
    }

    // -- memories waiting for an answer (#1117, owner decision 7) ------------
    //
    // A memory prompt left unanswered (Stop, New, a profile switch, closing
    // WIMI) keeps the memory waiting in the profile. Each is listed here
    // with Allow and Don't, when the panel starts, when a profile opens and
    // when a prompt closes unanswered; Settings, Assistant lists them too.

    const MEMORY_KEPT_TEXT = 'Not answered, so it is not saved yet. WIMI keeps it and asks you again.';

    function pendingMemoryRow(id) {
        return document.querySelector('[data-pending-memory-id="' + CSS.escape(String(id)) + '"]');
    }

    function addPendingMemory(item) {
        if (item.memory_id == null || pendingMemoryRow(item.memory_id)) return;
        const li = document.createElement('li');
        li.className = 'assistant-item assistant-item--tool assistant-item--confirm';
        li.dataset.pendingMemoryId = String(item.memory_id);
        li.dataset.pendingMemoryKind = item.kind || 'remember';
        li.dataset.testid = 'assistant-pending-memory';
        const body = document.createElement('p');
        body.className = 'assistant-text';
        // #1102 (owner: "Queue it too"): a memory the assistant asked to
        // forget inside a run stays in use until the student allows it.
        let why = null;
        if (item.kind === 'forget') {
            body.textContent = 'Forget: ' + (item.text || '');
            why = document.createElement('p');
            why.className = 'assistant-text';
            why.textContent = 'Still waiting for your answer: during a run, WIMI asked to '
                + 'forget this memory ' + item.where + '. It stays in use until you allow it.';
        }
        else body.textContent = (item.kind === 'update'
            ? 'Still waiting for your answer: WIMI wants to change a memory ' + item.where
              + ' from “' + (item.old_text || '') + '” to “'
            : 'Still waiting for your answer: WIMI wants to remember this ' + item.where + ': “')
            + (item.text || '') + '”. Allow it?';
        const actions = document.createElement('div');
        actions.className = 'assistant-confirm-actions';
        const allow = document.createElement('button');
        allow.type = 'button';
        allow.className = 'btn btn-secondary btn-sm';
        allow.dataset.testid = 'assistant-pending-memory-allow';
        allow.textContent = 'Allow';
        const deny = document.createElement('button');
        deny.type = 'button';
        deny.className = 'btn btn-secondary btn-sm';
        deny.dataset.testid = 'assistant-pending-memory-deny';
        deny.textContent = 'Don’t';
        allow.addEventListener('click', (e) => answerPendingMemory(e, item.memory_id, true));
        deny.addEventListener('click', (e) => answerPendingMemory(e, item.memory_id, false));
        actions.append(allow, deny);
        li.append(body);
        if (why) li.append(why);
        li.append(actions);
        $('assistant-transcript').appendChild(li);
    }

    function closePendingMemory(id, text) {
        const li = pendingMemoryRow(id);
        if (!li || li.dataset.closed) return;
        li.dataset.closed = 'answered';
        const actions = li.querySelector('.assistant-confirm-actions');
        if (actions) actions.remove();
        const note = document.createElement('p');
        note.className = 'assistant-text';
        note.textContent = text;
        li.appendChild(note);
    }

    function drawPendingMemories(items) {
        const wanted = new Set((items || []).map((i) => String(i.memory_id)));
        // A row answered elsewhere (Settings) is no longer waiting.
        document.querySelectorAll('[data-pending-memory-id]').forEach((li) => {
            if (!li.dataset.closed && !wanted.has(li.dataset.pendingMemoryId)) li.remove();
        });
        for (const item of items || []) addPendingMemory(item);
    }

    async function refreshPendingMemories() {
        if (!assistant) return;
        const reply = parse(await assistant.getPendingMemories());
        if (reply.success) drawPendingMemories((reply.data || {}).pending_memories);
    }

    async function answerPendingMemory(event, id, allow) {
        // Only the student's own press, as for a live prompt.
        if (!event.isTrusted) return;
        const reply = parse(await assistant.answerPendingMemory(Number(id), !!allow));
        if (!reply.success) {
            closePendingMemory(id, reply.error || 'That memory is no longer waiting.');
        } else if ((pendingMemoryRow(id) || { dataset: {} }).dataset.pendingMemoryKind === 'forget') {
            closePendingMemory(id, allow ? 'You allowed it, so WIMI forgot it.'
                : 'You chose Don’t, so WIMI kept it.');
        } else {
            closePendingMemory(id, allow ? 'You allowed it, so WIMI saved it.'
                : 'You chose Don’t, so WIMI did not save it.');
        }
    }

    async function answerConfirm(event, id, allow) {
        // Only the student's own press: a script's synthetic click is not
        // trusted, so nothing the page or a tool runs can answer for them.
        if (!event.isTrusted) return;
        const reply = parse(await assistant.answerBrowserConfirmation(String(id), !!allow));
        if (!reply.success) {
            closeConfirm(id, 'timeout');
            setStatus(reply.error);
        } else {
            closeConfirm(id, allow ? 'allow' : 'deny');
        }
    }

    // #1153 Wave 4: an image file on this computer. Only the student's own
    // press answers, as for a click.
    async function answerFileRead(event, id, choice) {
        if (!event.isTrusted) return;
        const reply = parse(await assistant.answerFileReadConfirmation(String(id), choice));
        if (!reply.success) {
            closeConfirm(id, 'stopped');
            setStatus(reply.error);
            return;
        }
        const data = reply.data || {};
        closeConfirm(id, data.outcome || choice);
        if (data.not_trusted) {
            setStatus('WIMI read the file, but did not trust its folder: ' + data.not_trusted);
        }
    }

    async function onBrowserToggle(event) {
        const box = event.target;
        const wanted = box.checked;
        const reply = parse(await assistant.setBrowserControlEnabled(wanted));
        if (!reply.success) {
            box.checked = !wanted;
            setStatus(reply.error);
            return;
        }
        box.checked = !!(reply.data || {}).browser_control_enabled;
        setStatus(box.checked
            ? 'WIMI can now navigate, click and type in the question bank pane. It asks before a click that looks irreversible.'
            : 'WIMI can no longer act in the question bank pane.');
    }

    async function refreshState() {
        const state = parse(await assistant.getPanelState());
        const data = state.data || {};
        $('assistant-browser-toggle').checked = !!data.browser_control_enabled;
        showProblem(data.ready ? '' : data.problem);
        $('assistant-problem-settings-row').hidden = data.ready || !data.problem_opens_settings;
        $('assistant-writes-off').hidden = !data.ready || !!data.write_enabled;
        $('assistant-write-toggle').checked = !!data.write_enabled;
        drawWritesOffText(!!data.anki_changes_on);
        // The bridge words the line (#1223): a plan left on the engine's
        // default names the default rather than leaving the line blank.
        $('assistant-model').textContent = data.model_line || '';
        syncModelLine();
        openId = data.conversation_id == null ? null : data.conversation_id;
        return data;
    }

    async function redrawTranscript() {
        const data = await refreshState();
        const log = $('assistant-transcript');
        log.textContent = '';
        drawTranscript(data.transcript);
        for (const pending of data.confirmations || []) addConfirm(pending);
        drawPendingQuestions(data.questions);
        drawPendingMemories(data.pending_memories);
        drawProgress(data.progress);
        scrollToEnd(true);
        showContinue(!!data.can_continue);
    }

    // -- the notice's switch (#1077 change 1) ------------------------------

    // #1258 (owner, comment 17055, "Name the exception"): "Let assistants
    // make changes" does not gate Anki (#1203 Q8), so while an assistant can
    // change Anki the notice says so rather than claiming nothing changes.
    const WRITES_OFF_TEXT = 'Changing things is off, so WIMI can look things up but not change them.';
    const WRITES_OFF_ANKI_TEXT = WRITES_OFF_TEXT
        + ' Anki is separate: assistants can still change your Anki cards.';

    function drawWritesOffText(ankiChangesOn) {
        $('assistant-writes-off-text').textContent =
            ankiChangesOn ? WRITES_OFF_ANKI_TEXT : WRITES_OFF_TEXT;
    }

    async function onWriteToggle(event) {
        const box = event.target;
        const wanted = box.checked;
        const reply = parse(await assistant.setWriteEnabled(wanted));
        if (!reply.success) {
            box.checked = !wanted;
            showProblem(reply.error);
            return;
        }
        const on = !!(reply.data || {}).write_enabled;
        $('assistant-writes-off').hidden = on;
        drawWritesOffText(!!(reply.data || {}).anki_changes_on);
        if (on) {
            setStatus('Changing things is on. WIMI marks each change it makes, and you can undo it; a removal asks you first.');
            $('assistant-message').focus();
        }
    }

    // -- past conversations (#1077 change 2) -------------------------------

    // A stored time is UTC ("YYYY-MM-DD HH:MM:SS.fff"); show the student's
    // own day.
    function when(stamp) {
        const d = new Date(String(stamp || '').replace(' ', 'T') + 'Z');
        if (isNaN(d.getTime())) return '';
        return d.toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' });
    }

    function historyRow(conv) {
        const li = document.createElement('li');
        li.className = 'assistant-history-item';
        li.dataset.conversationId = String(conv.id);
        if (conv.id === openId) li.setAttribute('aria-current', 'true');
        const open = document.createElement('button');
        open.type = 'button';
        open.className = 'assistant-history-open';
        open.dataset.testid = 'assistant-history-open';
        const name = document.createElement('span');
        name.className = 'assistant-history-name';
        name.textContent = conv.title;
        const meta = document.createElement('span');
        meta.className = 'assistant-history-meta';
        const parts = [when(conv.updated_at)];
        if (conv.model) parts.push(conv.model);
        if (conv.id === openId) parts.push('open now');
        meta.textContent = parts.filter(Boolean).join(', ');
        open.append(name, meta);
        open.addEventListener('click', () => openConversation(conv.id));
        const del = document.createElement('button');
        del.type = 'button';
        del.className = 'assistant-history-delete';
        del.dataset.testid = 'assistant-history-delete';
        del.textContent = 'Delete';
        del.setAttribute('aria-label', 'Delete the conversation ' + conv.title);
        del.addEventListener('click', () => deleteConversation(conv.id, conv.title));
        li.append(open, del);
        return li;
    }

    async function refreshHistory() {
        if (!assistant) return;
        const reply = parse(await assistant.listConversations());
        const data = reply.data || {};
        if (data.open_id !== undefined) openId = data.open_id;
        const list = $('assistant-history-list');
        const items = data.conversations || [];
        list.replaceChildren(...items.map(historyRow));
        $('assistant-history-empty').hidden = items.length > 0;
    }

    function showHistory(show) {
        $('assistant-history').hidden = !show;
        $('assistant-history-toggle').setAttribute('aria-expanded', show ? 'true' : 'false');
        if (show) refreshHistory();
    }

    async function openConversation(id) {
        const reply = parse(await assistant.openConversation(id));
        if (!reply.success) {
            setStatus(reply.error);
            return;
        }
        showHistory(false);
        // The 'cleared' event that follows redraws from the panel's state;
        // drawing the reply now means no blank moment before it arrives.
        const log = $('assistant-transcript');
        log.textContent = '';
        drawTranscript((reply.data || {}).transcript);
        drawProgress((reply.data || {}).progress);
        scrollToEnd(true);
        showContinue(false);
        openId = (reply.data || {}).conversation_id;
        setStatus('Reopened. WIMI carries on from where this conversation ended.');
        $('assistant-message').focus();
    }

    async function deleteConversation(id, title) {
        const reply = parse(await assistant.deleteConversation(id));
        if (!reply.success) {
            setStatus(reply.error);
            return;
        }
        setStatus('Deleted the conversation "' + title + '".');
        await refreshHistory();
        $('assistant-history-toggle').focus();
    }

    async function send(event) {
        if (event) event.preventDefault();
        if (busy) return;
        const box = $('assistant-message');
        const text = box.value.trim();
        if (!text) { box.focus(); return; }
        const reply = parse(await assistant.send(text));
        if (!reply.success) {
            if ((reply.data || {}).code === 'long_conversation') {
                showLongQuestion(reply.error);
                return;
            }
            await refreshState();
            showProblem(reply.error);
            return;
        }
        showLongQuestion(null);
        showContinue(false);
        scrollToEnd(true);  // sending always returns to the newest item
        lastStudentRow = addItem('student', text).parentNode;
        box.value = '';
        growBox();
    }

    // #1193 N3 (owner: "Ask the student"): a reopened conversation too long
    // to hand the plan's engine whole. The words stay in the box; either
    // answer sends them.
    function showLongQuestion(text) {
        const box = $('assistant-long');
        $('assistant-long-text').textContent = text || '';
        box.hidden = !text;
        if (text) $('assistant-long-latest').focus();
    }

    async function answerLong(choice) {
        const reply = parse(await assistant.chooseLongConversation(choice));
        showLongQuestion(null);
        if (!reply.success) {
            setStatus(reply.error);
            return;
        }
        // After 'fresh' the panel's 'cleared' event redraws the empty
        // conversation; the old one stays in Past conversations.
        await send();
    }

    // #1105: the turn failed before WIMI answered, and the conversation no
    // longer holds the message, so the transcript must not either. The
    // words go back in the box (above anything typed since) to send again.
    function takeBackUnsent(text) {
        const row = lastStudentRow;
        lastStudentRow = null;
        if (row && row.parentNode && row.querySelector('.assistant-text').textContent === text) {
            row.remove();
        }
        const box = $('assistant-message');
        box.value = box.value ? text + '\n\n' + box.value : text;
        growBox();
    }

    async function continueTurn() {
        closeStepLimit(false);
        if (busy) return;
        const reply = parse(await assistant.continueTurn());
        if (!reply.success) {
            showContinue(false);
            setStatus(reply.error);
            return;
        }
        showContinue(false);
    }

    function wire() {
        $('assistant-form').addEventListener('submit', send);
        $('assistant-transcript').addEventListener('scroll', onTranscriptScroll, { passive: true });
        $('assistant-jump').addEventListener('click', () => {
            scrollToEnd(true);
            $('assistant-transcript').focus();
        });
        $('assistant-transcript').addEventListener('keydown', (e) => {
            if (e.key === 'End' && !e.ctrlKey) { scrollToEnd(true); }
        });
        $('assistant-message').addEventListener('keydown', (e) => {
            if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) send(e);
        });
        $('assistant-stop').addEventListener('click', () => assistant.cancel());
        $('assistant-continue').addEventListener('click', continueTurn);
        $('assistant-step-limit-continue').addEventListener('click', continueTurn);
        $('assistant-step-limit-close').addEventListener('click', () => closeStepLimit(true));
        $('assistant-step-limit-settings').addEventListener('click', openStepLimitSetting);
        // #1193 Wave 2: a plan's setup message opens Settings, WIMI.
        $('assistant-problem-settings').addEventListener('click', () => assistant.openPlanSetting());
        $('assistant-step-limit').addEventListener('click', (e) => {
            if (e.target === e.currentTarget) closeStepLimit(true);
        });
        document.addEventListener('keydown', (e) => {
            if (e.key === 'Escape' && stepLimitOpen()) {
                e.preventDefault();
                closeStepLimit(true);
            } else if (e.key === 'Escape' && runDialogOpen()) {
                e.preventDefault();
                closeRunDialog();
            }
        });
        $('assistant-run-open').addEventListener('click', openRunDialog);
        $('assistant-run-form').addEventListener('submit', startRun);
        $('assistant-run-cancel').addEventListener('click', closeRunDialog);
        $('assistant-run-dialog').addEventListener('click', (e) => {
            if (e.target === e.currentTarget) closeRunDialog();
        });
        $('assistant-long-latest').addEventListener('click', () => answerLong('latest'));
        $('assistant-long-fresh').addEventListener('click', () => answerLong('fresh'));
        $('assistant-new').addEventListener('click', () => {
            showLongQuestion(null);
            showHistory(false);
            assistant.clearConversation();
        });
        $('assistant-history-toggle').addEventListener('click', () => {
            showHistory($('assistant-history').hidden);
        });
        $('assistant-write-toggle').addEventListener('change', onWriteToggle);
        $('assistant-browser-toggle').addEventListener('change', onBrowserToggle);
        $('assistant-message').addEventListener('input', growBox);
        $('assistant-close').addEventListener('click', () => assistant.closePanel());
        $('assistant-review').addEventListener('click', () => assistant.openReviewList());
        window.addEventListener('focus', () => { refreshState(); });
        document.addEventListener('visibilitychange', () => {
            if (document.visibilityState === 'visible') refreshState();
        });
    }

    // #1092 (owner, 2026-11-22): the entry form's microphone, in the message
    // bar. What the student says goes into the box at the cursor and waits
    // for Send ("Put it in the box"); one recording at a time across the
    // panel and the entry form, the other button naming who has it ("One at
    // a time, say why"); and with no speech model the first press offers the
    // one-time download here ("Offer the download there"). dictation.js does
    // all three; this is the wiring.
    function initDictation() {
        const mount = $('assistant-dictation');
        if (!mount || typeof window.attachDictation !== 'function'
            || !window.Dictation || typeof window.Dictation.textareaEditor !== 'function') {
            return null;
        }
        const controller = window.attachDictation({
            editor: window.Dictation.textareaEditor($('assistant-message')),
            mountEl: mount,
            statusMountEl: $('assistant-dictation-status'),
            hideEmptyStatus: true,
            hideWhenNoEngine: true,
            // #1180 (owner 2026-12-04): "No microphone found" waits for a
            // press here, so it does not take the conversation's room.
            noDeviceOnPress: true,
            readyTitle: '',
            fieldKey: 'assistant_message',
            holder: 'panel:message',
            label: 'WIMI message box',
            movedReason: 'you switched to another conversation',
            getContext: () => ({
                entry_id: 'conversation-' + conversationEpoch,
                subject_ids: [],
                exam_context_id: null
            }),
            onInserted: () => {
                growBox();
                $('assistant-send').disabled = busy;
            }
        });
        controller.refresh();
        return controller;
    }

    async function init() {
        const timer = setTimeout(() => markAssistantReady('WIMI could not load.'), GATE_FAIL_OPEN_MS);
        try {
            drawFoxes();
            new MutationObserver(syncEmpty).observe($('assistant-transcript'), { childList: true });
            syncEmpty();
            assistant = await window.assistantChannel;
            if (window.AssistantQuestions) {
                AssistantQuestions.attach({
                    channel: assistant, list: $('assistant-transcript'),
                    scrollToEnd: scrollToEnd, setStatus: setStatus,
                });
            }
            if (window.AssistantProgress) AssistantProgress.attach($('assistant-progress'));
            if (window.AssistantTurnChanges) {
                AssistantTurnChanges.attach({
                    channel: assistant, list: $('assistant-transcript'), scrollToEnd: scrollToEnd,
                });
            }
            assistant.assistantPanelEvent.connect(onEvent);
            wire();
            const data = await refreshState();
            drawTranscript(data.transcript);
            for (const pending of data.confirmations || []) addConfirm(pending);
            drawPendingQuestions(data.questions);
            drawPendingMemories(data.pending_memories);
            drawProgress(data.progress);
            setBusy(!!data.busy);
            showContinue(!!data.can_continue);
            await takeQuote();
            await refreshHistory();
            await refreshRuns();
            try {
                dictation = initDictation();
            } catch (err) {
                // The box still takes typing; speech is an extra on top of it.
                console.error('assistant panel dictation failed to start:', err);
            }
            if (typeof _wimiApplyThemeVariables === 'function' && data.preferences) {
                _wimiApplyThemeVariables(data.preferences.theme_name || 'default');
                _wimiApplyColourPreferences(data.preferences);
            }
        } catch (err) {
            console.error('assistant panel failed to start:', err);
            showProblem('WIMI\u2019s panel could not start. Close it and open it again from the View menu.');
        } finally {
            clearTimeout(timer);
            markAssistantReady();
        }
    }

    // #1090: the still WIMIs of the header and the hello.
    function drawFoxes() {
        if (typeof WimiFox === 'undefined') return;
        const title = $('assistant-title-fox');
        if (title && !title.firstChild) title.appendChild(WimiFox.svg('find', { size: 22 }));
        const hello = $('assistant-empty-fox');
        if (hello && !hello.firstChild) hello.appendChild(WimiFox.svg('find', { size: 56 }));
    }

    window.AssistantPanel = {
        onEvent: onEvent,
        refreshState: refreshState,
        refreshRuns: refreshRuns,
        dictation: () => dictation
    };

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', init);
    } else {
        init();
    }
})();
