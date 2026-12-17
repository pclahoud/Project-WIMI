/**
 * Settings -> WIMI: the student's own Claude or ChatGPT plan (#1193 Wave 2).
 *
 * Self-initialising and additive, like settings_assistant.js. One card per
 * plan, drawn from nodes (no markup from strings) from getAssistantEngines:
 *
 * - the program: WIMI's download (once for this computer), or "Use the one
 *   on this computer" for a copy found here, with its version; a copy outside
 *   the supported range is listed with its reason and cannot be chosen;
 * - the choice screen (N1, N4, N5): "Use the sign-in already on this
 *   computer", "Sign this computer in through WIMI", "Sign this profile in
 *   separately", with the sentences the backend gives (the shared-computer
 *   one, the settings-kept-out one, and why a student's own sign-in cannot be
 *   used when it cannot);
 * - Sign out, Stop using this computer's sign-in, and Sign this computer out
 *   behind an inline confirmation carrying the every-profile warning (N6);
 * - the model (Q5): WIMI's short list, the engine's default, or another
 *   model typed in and passed as typed (N2), and the Reasoning level the
 *   plan uses (#1241), which is the one stored level Advanced options also
 *   sets;
 * - the providers' pages (Q10), named by key, never by URL.
 *
 * No reply holds a token; the code box sends the code once and clears.
 */
(function () {
    'use strict';

    const DEFAULT_MODEL = '';
    const OTHER_MODEL = '__other__';
    let state = null;
    const polls = {};
    const downloadPolls = {};
    const confirming = {};

    function $(id) { return document.getElementById(id); }

    function el(tag, attrs, text) {
        const node = document.createElement(tag);
        Object.keys(attrs || {}).forEach((key) => {
            if (key === 'class') node.className = attrs[key];
            else if (key === 'hidden') node.hidden = !!attrs[key];
            else node.setAttribute(key, attrs[key]);
        });
        if (text != null) node.textContent = text;
        return node;
    }

    function button(label, testid, onClick, secondary) {
        const b = el('button', { type: 'button', class: secondary ? 'btn btn-secondary btn-sm' : 'btn btn-primary btn-sm',
                                 'data-testid': testid }, label);
        b.addEventListener('click', onClick);
        return b;
    }

    function say(text, isError) {
        const node = $('assistant-plan-message');
        if (!node) return;
        node.textContent = text || '';
        node.hidden = !text;
        node.classList.toggle('is-error', !!isError);
    }

    async function run(action, done) {
        try {
            const data = await action();
            say((data && data.notice) || done || '');
            if (data && data.engines) apply(data);
            else await refresh();
        } catch (err) {
            say(err.message, true);
        }
    }

    // -- the program ---------------------------------------------------------

    function drawProgram(card, item) {
        const part = el('div', { class: 'assistant-plan-part', 'data-testid': 'plan-program-' + item.engine });
        part.appendChild(el('h5', {}, 'The program'));
        const program = item.program || {};
        const job = item.download_job;
        let line;
        if (job && job.state === 'running') {
            const mb = Math.round((job.done || 0) / 1000000);
            line = 'Downloading ' + item.label + ': ' + mb + ' MB'
                + (job.total ? ' of ' + Math.round(job.total / 1000000) + ' MB' : '') + '.';
        } else if (program.code === null || program.code === undefined) {
            line = program.source === 'installed'
                ? 'WIMI uses your own ' + item.label + ', version ' + program.version + ', at ' + program.path + '.'
                : 'WIMI uses its own copy of ' + item.label + ', version ' + program.version + ', on this computer.';
        } else if (program.code === 'version_unsupported') {
            line = 'The copy of ' + item.label + ' WIMI was told to use is '
                + (program.version ? 'version ' + program.version : 'not answering')
                + '; WIMI works with ' + item.supported_range + '. Download WIMI\'s own copy, or choose another.';
        } else {
            line = item.label + ' is not set up on this computer yet.';
        }
        if (job && (job.state === 'failed' || job.state === 'cancelled') && job.message) {
            line += ' ' + job.message;
        }
        part.appendChild(el('p', { 'data-testid': 'plan-program-status-' + item.engine }, line));

        const actions = el('div', { class: 'assistant-plan-actions' });
        if (job && job.state === 'running') {
            actions.appendChild(button('Cancel the download', 'plan-download-cancel-' + item.engine,
                () => run(() => api.cancelAssistantEngineDownload(item.engine)), true));
            watchDownload(item.engine);
        } else if (item.download && !item.downloaded) {
            actions.appendChild(button('Download (about ' + item.download.megabytes + ' MB)',
                'plan-download-' + item.engine,
                () => run(() => api.startAssistantEngineDownload(item.engine)), true));
        } else if (item.downloaded && program.source !== 'download') {
            actions.appendChild(button('Use WIMI\'s own copy', 'plan-download-' + item.engine,
                () => run(() => api.startAssistantEngineDownload(item.engine)), true));
        }
        (item.found || []).forEach((found, index) => {
            if (found.supported) {
                if (program.source === 'installed' && program.path === found.path) return;
                actions.appendChild(button('Use the one on this computer (version ' + found.version + ')',
                    'plan-use-installed-' + item.engine + '-' + index,
                    () => run(() => api.useInstalledAssistantEngine(item.engine, found.path)), true));
            }
        });
        part.appendChild(actions);
        drawRemove(part, item);
        const unusable = (item.found || []).filter((f) => !f.supported);
        unusable.forEach((found) => {
            part.appendChild(el('p', { class: 'assistant-plan-note' }, found.path + ': ' + found.reason));
        });
        if (!(item.found || []).length) {
            part.appendChild(el('p', { class: 'assistant-plan-note' },
                'No copy of ' + item.label + ' of your own was found on this computer.'));
        }
        card.appendChild(part);
    }

    // Removing WIMI's own copy: only while no profile uses it (the plan's
    // rule), named on the page, and behind a confirmation saying what goes.
    function drawRemove(part, item) {
        const offer = item.remove_download;
        if (!offer || (item.download_job && item.download_job.state === 'running')) return;
        const row = el('div', { class: 'assistant-plan-actions' });
        const remove = button('Remove WIMI\'s copy', 'plan-remove-download-' + item.engine, () => {
            if (offer.refusal) { say(offer.refusal, true); return; }
            confirming['remove-' + item.engine] = true;
            draw();
        }, true);
        row.appendChild(remove);
        part.appendChild(row);
        if (offer.in_use_by && offer.in_use_by.length) {
            part.appendChild(el('p', { class: 'assistant-plan-note', 'data-testid': 'plan-remove-in-use-' + item.engine },
                'In use by: ' + offer.in_use_by.join(', ') + '. It can be removed once no profile uses it.'));
        }
        if (confirming['remove-' + item.engine]) {
            const box = el('div', { class: 'assistant-plan-warning', role: 'alertdialog',
                                    'aria-label': 'Remove WIMI\'s copy',
                                    'data-testid': 'plan-remove-confirm-' + item.engine });
            box.appendChild(el('p', {}, offer.confirm));
            const buttons = el('div', { class: 'assistant-plan-actions' });
            buttons.appendChild(button('Remove it', 'plan-remove-confirm-yes-' + item.engine, () => {
                delete confirming['remove-' + item.engine];
                run(() => api.removeAssistantEngineDownload(item.engine, true),
                    'WIMI\'s copy of ' + item.label + ' is removed from this computer.');
            }));
            buttons.appendChild(button('Cancel', 'plan-remove-confirm-no-' + item.engine, () => {
                delete confirming['remove-' + item.engine];
                draw();
            }, true));
            box.appendChild(buttons);
            part.appendChild(box);
        }
    }

    function watchDownload(engine) {
        if (downloadPolls[engine]) return;
        downloadPolls[engine] = setTimeout(async () => {
            delete downloadPolls[engine];
            await refresh();
        }, 1000);
    }

    // -- the sign-in -----------------------------------------------------------

    const OFFER_LABELS = {
        use_computer: 'Use the sign-in already on this computer',
        sign_in_computer: 'Sign this computer in through WIMI',
        sign_in_profile: 'Sign this profile in separately'
    };

    function drawSignIn(card, item) {
        const part = el('div', { class: 'assistant-plan-part', 'data-testid': 'plan-signin-' + item.engine });
        part.appendChild(el('h5', {}, 'Signing in'));
        const signin = item.signin;
        if (!signin) { card.appendChild(part); return; }
        part.appendChild(el('p', { 'data-testid': 'plan-signin-status-' + item.engine }, signin.status));
        const ready = !(item.program && item.program.code);
        const actions = el('div', { class: 'assistant-plan-actions' });
        let deviceBox = null;
        signin.offers.forEach((offer) => {
            const b = button(OFFER_LABELS[offer], 'plan-offer-' + offer + '-' + item.engine, () => {
                if (offer === 'use_computer') {
                    run(() => api.useComputerAssistantSignIn(item.engine),
                        'This profile now uses this computer\'s ' + item.plan + ' sign-in.');
                } else {
                    startSignIn(item.engine, offer === 'sign_in_computer' ? 'computer' : 'profile',
                        deviceBox && deviceBox.checked);
                }
            }, true);
            if (offer !== 'use_computer' && !ready) b.disabled = true;
            actions.appendChild(b);
        });
        if (signin.can_stop_using_computer) {
            actions.appendChild(button('Stop using this computer\'s sign-in', 'plan-stop-computer-' + item.engine,
                () => run(() => api.stopUsingComputerAssistantSignIn(item.engine)), true));
        }
        if (signin.can_sign_out_profile) {
            actions.appendChild(button('Sign out', 'plan-signout-profile-' + item.engine,
                () => run(() => api.signOutAssistantEngineProfile(item.engine),
                    'This profile is signed out of ' + item.plan + '.'), true));
        }
        if (signin.can_sign_out_computer) {
            actions.appendChild(button('Sign this computer out', 'plan-signout-computer-' + item.engine,
                () => { confirming[item.engine] = true; draw(); }, true));
        }
        part.appendChild(actions);
        if (!ready) {
            part.appendChild(el('p', { class: 'assistant-plan-note' },
                'Set up the program above first; then you can sign in.'));
        }
        if (item.engine === 'codex') {
            const label = el('label', { class: 'checkbox-label' });
            deviceBox = el('input', { type: 'checkbox', 'data-testid': 'plan-device-code-codex' });
            label.appendChild(deviceBox);
            label.appendChild(el('span', {}, ' Sign in with a one-time code instead (if the browser sign-in cannot finish)'));
            part.appendChild(label);
        }
        signin.notes.forEach((note, index) => {
            part.appendChild(el('p', { class: 'assistant-plan-note', 'data-testid': 'plan-note-' + item.engine + '-' + index }, note));
        });
        if (confirming[item.engine]) {
            const box = el('div', { class: 'assistant-plan-warning', role: 'alertdialog',
                                    'aria-label': 'Sign this computer out',
                                    'data-testid': 'plan-signout-confirm-' + item.engine });
            box.appendChild(el('p', {}, signin.sign_out_computer_warning));
            const row = el('div', { class: 'assistant-plan-actions' });
            row.appendChild(button('Sign this computer out', 'plan-signout-confirm-yes-' + item.engine, () => {
                delete confirming[item.engine];
                run(() => api.signOutAssistantEngineComputer(item.engine, true),
                    'This computer is signed out of ' + item.plan + '.');
            }));
            row.appendChild(button('Cancel', 'plan-signout-confirm-no-' + item.engine, () => {
                delete confirming[item.engine];
                draw();
            }, true));
            if (signin.links && signin.links.revoke) {
                row.appendChild(button('Claude Code sign-ins in your Claude account', 'plan-link-revoke-' + item.engine,
                    () => run(() => api.openAssistantProviderPage(item.engine, 'revoke')), true));
            }
            box.appendChild(row);
            part.appendChild(box);
        }
        const flow = el('div', { id: 'plan-flow-' + item.engine, 'data-testid': 'plan-flow-' + item.engine, hidden: true });
        part.appendChild(flow);
        card.appendChild(part);
    }

    async function startSignIn(engine, scope, deviceCode) {
        try {
            const flow = await api.startAssistantEngineSignIn(engine, scope, deviceCode);
            say('');
            drawFlow(engine, flow);
            pollFlow(engine);
        } catch (err) {
            say(err.message, true);
        }
    }

    function pollFlow(engine) {
        clearTimeout(polls[engine]);
        polls[engine] = setTimeout(async () => {
            let flow;
            try {
                flow = await api.pollAssistantEngineSignIn(engine);
            } catch (err) {
                say(err.message, true);
                await refresh();
                return;
            }
            if (flow.state === 'starting' || flow.state === 'waiting') {
                drawFlow(engine, flow);
                pollFlow(engine);
                return;
            }
            say(flow.message, flow.state !== 'done');
            await refresh();
        }, 800);
    }

    function drawFlow(engine, flow) {
        const box = $('plan-flow-' + engine);
        if (!box) return;
        box.hidden = false;
        box.textContent = '';
        box.appendChild(el('p', { 'data-testid': 'plan-flow-state-' + engine },
            flow.link ? 'Finish signing in in your browser. If it did not open, press Open the sign-in page.'
                      : 'Starting the sign-in.'));
        const row = el('div', { class: 'assistant-plan-actions' });
        if (flow.link) {
            row.appendChild(button('Open the sign-in page', 'plan-flow-open-' + engine,
                () => run(() => api.openAssistantEngineSignInLink(engine)), true));
        }
        row.appendChild(button('Cancel', 'plan-flow-cancel-' + engine,
            () => run(() => api.cancelAssistantEngineSignIn(engine)), true));
        box.appendChild(row);
        if (flow.user_code) {
            box.appendChild(el('p', { 'data-testid': 'plan-flow-user-code-' + engine },
                'Enter this code on the sign-in page: ' + flow.user_code));
        }
        if (flow.hint) box.appendChild(el('p', { class: 'assistant-plan-note' }, flow.hint));
        if (flow.code_box) {
            const label = el('label', { for: 'plan-flow-code-' + engine },
                'If the page shows a code instead of finishing, paste it here');
            const input = el('input', { type: 'text', id: 'plan-flow-code-' + engine, autocomplete: 'off',
                                        spellcheck: 'false', 'data-testid': 'plan-flow-code-' + engine });
            const send = button('Send code', 'plan-flow-send-' + engine, async () => {
                const code = input.value;
                input.value = '';
                try {
                    await api.sendAssistantEngineSignInCode(engine, code);
                } catch (err) {
                    say(err.message, true);
                }
            }, true);
            box.appendChild(label);
            box.appendChild(input);
            box.appendChild(send);
        }
    }

    // -- the model and the plan ---------------------------------------------------

    function drawModel(card, item) {
        const part = el('div', { class: 'assistant-plan-part' });
        const id = 'plan-model-' + item.engine;
        part.appendChild(el('label', { for: id }, 'Model'));
        const select = el('select', { id: id, 'data-testid': id });
        select.appendChild(el('option', { value: DEFAULT_MODEL }, 'The engine\'s default'));
        item.models.forEach((name) => select.appendChild(el('option', { value: name }, name)));
        select.appendChild(el('option', { value: OTHER_MODEL }, 'Another model'));
        const other = el('input', { type: 'text', id: id + '-other', 'aria-label': 'Model name, as the plan names it',
                                    autocomplete: 'off', spellcheck: 'false', 'data-testid': id + '-other', hidden: true });
        const stored = item.chosen ? (state.model || '') : '';
        if (!stored) select.value = DEFAULT_MODEL;
        else if (item.models.indexOf(stored) >= 0) select.value = stored;
        else { select.value = OTHER_MODEL; other.value = stored; other.hidden = false; }
        select.addEventListener('change', () => { other.hidden = select.value !== OTHER_MODEL; });
        part.appendChild(select);
        part.appendChild(other);
        part.appendChild(el('p', { class: 'assistant-plan-note' },
            'Another model is passed to ' + item.label + ' exactly as you type it; if your plan does not have it, the panel shows '
            + item.label + '\'s own message.'));
        const reasoning = drawReasoning(part, item);
        const use = button(item.chosen ? 'Save the model' : 'Use ' + item.plan + ' for WIMI',
            'plan-choose-' + item.engine, () => {
                const model = select.value === OTHER_MODEL ? other.value : select.value;
                run(async () => {
                    const data = await api.chooseAssistantPlan(item.kind, model, reasoning.value);
                    if (window.SettingsAssistant) window.SettingsAssistant.refresh();
                    return data;
                }, 'WIMI uses your ' + item.plan + ' plan in this profile on this computer.');
            });
        const row = el('div', { class: 'assistant-plan-actions' });
        row.appendChild(use);
        part.appendChild(row);
        card.appendChild(part);
    }

    // #1241: the plan uses the stored Reasoning level (m045), so its card
    // shows and saves it. Only the levels this engine sends something for
    // are offered (item.reasoning_levels); a stored level it does not take,
    // such as Off on ChatGPT, shows as Model's default, which is what the
    // engine does with it.
    const REASONING_NAMES = { none: 'Off', low: 'Low', medium: 'Medium', high: 'High' };

    function drawReasoning(part, item) {
        const id = 'plan-reasoning-' + item.engine;
        const hint = id + '-hint';
        part.appendChild(el('label', { for: id }, 'Reasoning'));
        part.appendChild(el('p', { class: 'assistant-plan-note', id: hint },
            'How long the model may think before it answers. Less is faster. Model\'s default sends nothing, '
            + 'so the model thinks as it does by default. One level for this computer, shared with Advanced options.'));
        const select = el('select', { id: id, 'data-testid': id, 'aria-describedby': hint });
        select.appendChild(el('option', { value: '' }, 'Model\'s default'));
        const levels = item.reasoning_levels || [];
        levels.forEach((level) => select.appendChild(el('option', { value: level }, REASONING_NAMES[level] || level)));
        const stored = state.reasoning || '';
        select.value = levels.indexOf(stored) >= 0 ? stored : '';
        part.appendChild(select);
        return select;
    }

    function drawLinks(card, item) {
        const row = el('div', { class: 'assistant-plan-actions assistant-plan-part' });
        row.appendChild(button(item.plan + ' plans', 'plan-link-plans-' + item.engine,
            () => run(() => api.openAssistantProviderPage(item.engine, 'plans')), true));
        row.appendChild(button(item.plan + ' terms', 'plan-link-terms-' + item.engine,
            () => run(() => api.openAssistantProviderPage(item.engine, 'terms')), true));
        card.appendChild(row);
    }

    // -- the cards ---------------------------------------------------------------------

    function draw() {
        const mount = $('assistant-plan-engines');
        if (!mount || !state) return;
        mount.textContent = '';
        state.engines.forEach((item) => {
            const card = el('div', { class: 'assistant-plan-engine', 'data-testid': 'plan-engine-' + item.engine });
            card.appendChild(el('h4', {}, item.plan + ' (' + item.label + ')'));
            if (item.chosen) {
                // #1265: chosen is not signed in. After a sign-out the
                // choice stays, and WIMI cannot use the plan until the
                // profile signs in again, so the line says that instead.
                const signedOut = !!(item.signin && item.signin.problem);
                card.appendChild(el('p', { 'data-testid': 'plan-chosen-' + item.engine },
                    signedOut
                        ? 'WIMI is set to use your ' + item.plan + ' plan in this profile. Sign in below to use it.'
                        : 'WIMI uses your ' + item.plan + ' plan in this profile on this computer.'));
            }
            drawProgram(card, item);
            drawSignIn(card, item);
            drawModel(card, item);
            drawLinks(card, item);
            mount.appendChild(card);
        });
    }

    function apply(data) {
        state = data;
        draw();
    }

    async function refresh() {
        if (!$('assistant-plan')) return;
        try {
            await api.ready();
            apply(await api.getAssistantEngines());
        } catch (err) {
            console.error('plan settings unavailable:', err);
            say('The plan settings could not be loaded.', true);
        }
    }

    // The panel's "Open Settings, WIMI" press (openPlanSetting) opens this
    // page with ?focus=assistant_plan#assistant. Only once the page gate has
    // released (#119): an inert section cannot be scrolled to usefully.
    function focusFromAddress() {
        let wanted = null;
        try { wanted = new URLSearchParams(window.location.search).get('focus'); } catch (e) { wanted = null; }
        if (wanted !== 'assistant_plan') return;
        const go = () => {
            const nav = document.querySelector('[data-testid="settings-nav-assistant"]');
            const panel = $('assistant-settings');
            if (nav && panel && !panel.classList.contains('active')) nav.click();
            const section = $('assistant-plan');
            if (section) section.scrollIntoView({ block: 'start' });
        };
        const page = document.querySelector('.app-container');
        if (!page || !page.hasAttribute('inert')) { go(); return; }
        const watch = new MutationObserver(() => {
            if (page.hasAttribute('inert')) return;
            watch.disconnect();
            go();
        });
        watch.observe(page, { attributes: true, attributeFilter: ['inert'] });
    }

    function init() {
        if (!$('assistant-plan')) return;
        refresh();
        const nav = document.querySelector('[data-testid="settings-nav-assistant"]');
        if (nav) nav.addEventListener('click', refresh);
        focusFromAddress();
    }

    window.SettingsAssistantPlan = { refresh: refresh };

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', init);
    } else {
        init();
    }
})();
