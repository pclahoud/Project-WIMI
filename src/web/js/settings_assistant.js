/**
 * Settings -> Assistant (#984 Wave 6).
 *
 * Self-initialising and additive, like settings_assessment.js: no control
 * here carries data-field. "Let WIMI read the question bank page"
 * (#1078) saves as it changes through setBankPageReadEnabled, and "Let the
 * assistant control the question bank page" (#1079) through
 * setBrowserControlEnabled. "Steps WIMI may take before it stops and asks
 * you" (#1095) saves as it changes through setAssistantStepLimit, which
 * refuses a number outside 5 to 500 with a sentence; the page shows the
 * sentence and puts the saved number back. The model
 * settings save through
 * saveAssistantSettings (this computer's device_settings) and the key
 * through setAssistantKey (this computer's credential store). The key is
 * write-only: this page sends it once, clears the field, and is told only
 * whether a key is stored. "What the assistant remembers" (#1089) is
 * settings_assistant_memory.js, mounted here and refreshed whenever this
 * panel is opened or the window regains focus, since the assistant saves
 * memories while the page is open.
 */
(function () {
    'use strict';

    const NAMES = {
        anthropic: 'Anthropic',
        openai: 'the OpenAI-compatible service',
        local: 'your model server'
    };

    let state = null;

    function $(id) { return document.getElementById(id); }

    function say(id, text, isError) {
        const node = $(id);
        if (!node) return;
        node.textContent = text || '';
        node.hidden = !text;
        node.classList.toggle('is-error', !!isError);
    }

    function draw() {
        const provider = $('assistant_provider').value;
        const hosted = provider === 'anthropic' || provider === 'openai';
        $('assistant-model-group').hidden = !provider;
        $('assistant-endpoint-group').hidden = !(provider === 'openai' || provider === 'local');
        // Reasoning (#1020). Claude models cannot stop thinking, so Off is
        // not offered for Anthropic; a stored Off falls back to the default.
        $('assistant-reasoning-group').hidden = !provider;
        const off = $('assistant_reasoning').querySelector('option[value="none"]');
        off.hidden = off.disabled = provider === 'anthropic';
        if (provider === 'anthropic' && $('assistant_reasoning').value === 'none') {
            $('assistant_reasoning').value = '';
        }
        if (provider === 'local') {
            $('assistant-endpoint-hint').textContent =
                'The address of the OpenAI-compatible server running on this computer, ending in /v1. '
                + 'For Ollama that is ' + state.default_endpoints.local + '.';
        } else if (provider === 'openai') {
            $('assistant-endpoint-hint').textContent =
                'Leave empty for ' + state.default_endpoints.openai
                + ', or give another OpenAI-compatible service\'s address.';
        }
        // A local server may ask for a key too (LM Studio, llama-server
        // --api-key), and its refusal tells the student to add one here, so
        // the field is shown for it as well; only the hosted disclosure is not.
        $('assistant-key-group').hidden = !provider;
        $('assistant-disclosure').hidden = !hosted;
        const stored = !!(state.keys_stored && state.keys_stored[provider]);
        let status = '';
        if (hosted) {
            status = stored ? 'A key for ' + NAMES[provider] + ' is kept on this computer.'
                            : 'No key for ' + NAMES[provider] + ' is kept on this computer yet.';
        } else if (provider === 'local') {
            status = stored ? 'A key for your model server is kept on this computer.'
                            : 'Most model servers on this computer need no key. Add one only if yours asks for it.';
        }
        $('assistant-key-status').textContent = status;
        $('assistant-key-remove').hidden = !stored;
        const noStore = !!provider && !state.credential_store;
        say('assistant-no-store', noStore
            ? (hosted ? state.credential_store_message
                      : 'This computer has no credential store WIMI can use, so it cannot keep a key for your model server. Use a server that needs no key.')
            : '', true);
        $('assistant_key').disabled = noStore;
        $('assistant-key-save').disabled = noStore;
        drawWrites();
    }

    // #1258 (owner, comment 17055, "Name the exception"): "Let assistants
    // make changes" does not gate Anki (#1203 Q8), so while an assistant can
    // change Anki the "off" sentence says so. It is redrawn whenever either
    // Anki switch changes here, and when the page comes back into focus
    // (the panel's notice writes the same "Let assistants make changes").
    function drawWrites() {
        let text;
        if (state.write_enabled) {
            text = 'Changing things is on: WIMI makes changes at once, marks each one, and you can undo it. A removal asks you first.';
        } else {
            text = 'Changing things is off, so WIMI can look things up but not change them. '
                + 'Turn on "Let assistants make changes" in MCP Server to let it.';
            if (state.anki_changes_on) {
                text += ' Anki is separate: assistants can still change your Anki cards.';
            }
        }
        $('assistant-writes').textContent = text;
    }

    function apply(data) {
        state = data;
        // #1193 Wave 2: the API-key providers sit under Advanced options,
        // which opens when one of them is the one chosen (Q2). Only ever
        // opened here: a refresh never closes it under a student using it.
        const advanced = $('assistant-advanced');
        if (advanced && ['anthropic', 'openai', 'local'].indexOf(data.provider) >= 0) advanced.open = true;
        $('assistant_provider').value = data.provider || '';
        $('assistant_model').value = data.model || '';
        $('assistant_endpoint').value = data.endpoint || '';
        $('assistant_reasoning').value = data.reasoning || '';
        $('assistant_bank_read').checked = !!data.bank_read_enabled;
        $('assistant_browser_control').checked = !!data.browser_control_enabled;
        drawAnkiSwitches(data);
        $('assistant_step_limit').value = data.step_limit != null ? String(data.step_limit) : '';
        drawRepeatStop(data);
        draw();
    }

    async function refresh() {
        if (!$('assistant-settings')) return;
        try {
            await api.ready();
            apply(await api.getAssistantSettings());
            say('assistant-settings-error', '');
        } catch (err) {
            console.error('assistant settings unavailable:', err);
            say('assistant-settings-error', 'The assistant settings could not be loaded.', true);
        }
    }

    // #1079: the browser-control switch is also in the assistant panel's
    // message bar, which sits beside this page. Coming back to this page
    // re-reads the two switches only, so a model being typed is kept.
    async function refreshSwitches() {
        try {
            const data = await api.getAssistantSettings();
            $('assistant_bank_read').checked = !!data.bank_read_enabled;
            $('assistant_browser_control').checked = !!data.browser_control_enabled;
            drawAnkiSwitches(data);
            if (state) {
                state.write_enabled = data.write_enabled;
                state.anki_changes_on = data.anki_changes_on;
                drawWrites();
            }
        } catch (err) {
            // The full refresh reports a failure; this one is a courtesy.
        }
    }

    async function saveModel() {
        try {
            apply(await api.saveAssistantSettings({
                provider: $('assistant_provider').value || null,
                model: $('assistant_model').value,
                endpoint: $('assistant_endpoint').value,
                reasoning: $('assistant_reasoning').value || null
            }));
            say('assistant-save-message', 'Saved for this computer.');
        } catch (err) {
            say('assistant-save-message', err.message, true);
        }
    }

    async function saveKey() {
        const field = $('assistant_key');
        const provider = $('assistant_provider').value;
        if (provider !== state.provider) {
            say('assistant-key-message', 'Save the model settings first, then the key.', true);
            return;
        }
        try {
            apply(await api.setAssistantKey(provider, field.value));
            field.value = '';
            say('assistant-key-message', 'Key saved in this computer\'s credential store.');
        } catch (err) {
            say('assistant-key-message', err.message, true);
        }
    }

    async function removeKey() {
        try {
            apply(await api.removeAssistantKey($('assistant_provider').value));
            say('assistant-key-message', 'Key removed from this computer.');
        } catch (err) {
            say('assistant-key-message', err.message, true);
        }
    }

    // #1078: saved as it changes, for this computer only.
    async function saveBankRead() {
        const box = $('assistant_bank_read');
        try {
            apply(await api.setBankPageReadEnabled(box.checked));
            say('assistant-bank-read-message', box.checked
                ? 'WIMI can read the question bank page on this computer.'
                : 'WIMI cannot read the question bank page.');
        } catch (err) {
            box.checked = !box.checked;
            say('assistant-bank-read-message', err.message, true);
        }
    }

    // #1203 Wave 2: the assistant's two Anki switches. Changing Anki needs
    // reading on (a change starts with a read), so the change switch is
    // disabled while reading is off.
    function drawAnkiSwitches(data) {
        const read = $('assistant_anki_read');
        const change = $('assistant_anki_change');
        if (!read || !change) return;
        read.checked = !!data.anki_read_enabled;
        change.checked = !!data.anki_change_enabled;
        change.disabled = !data.anki_read_enabled;
    }

    async function saveAnkiRead() {
        const box = $('assistant_anki_read');
        try {
            apply(await api.setAssistantAnkiReadEnabled(box.checked));
            say('assistant-anki-read-message', box.checked
                ? 'WIMI can read your Anki cards on this computer.'
                : 'WIMI cannot read your Anki cards, or change them.');
        } catch (err) {
            box.checked = !box.checked;
            say('assistant-anki-read-message', err.message, true);
        }
    }

    async function saveAnkiChange() {
        const box = $('assistant_anki_change');
        try {
            apply(await api.setAssistantAnkiChangeEnabled(box.checked));
            say('assistant-anki-change-message', box.checked
                ? 'WIMI can change your Anki cards on this computer.'
                : 'WIMI cannot change your Anki cards.');
        } catch (err) {
            box.checked = !box.checked;
            say('assistant-anki-change-message', err.message, true);
        }
    }

    // #1079: saved as it changes, for this computer only.
    async function saveBrowserControl() {
        const box = $('assistant_browser_control');
        try {
            apply(await api.setBrowserControlEnabled(box.checked));
            say('assistant-browser-control-message', box.checked
                ? 'WIMI can control the question bank page on this computer.'
                : 'WIMI cannot control the question bank page.');
        } catch (err) {
            box.checked = !box.checked;
            say('assistant-browser-control-message', err.message, true);
        }
    }

    // #1095: saved as it changes, into the profile.
    async function saveStepLimit() {
        const field = $('assistant_step_limit');
        try {
            const data = await api.setAssistantStepLimit(field.value);
            apply(data);
            say('assistant-step-limit-message',
                'Saved. WIMI may take up to ' + data.step_limit + ' steps on each message.');
        } catch (err) {
            if (state && state.step_limit != null) field.value = String(state.step_limit);
            say('assistant-step-limit-message', err.message, true);
        }
    }

    // #1095: the repetition stop. 0 is never: the box is ticked and the
    // number field, which then means nothing, is disabled showing the
    // default it would go back to.
    function drawRepeatStop(data) {
        const never = data.repeat_stop === 0;
        $('assistant_repeat_never').checked = never;
        $('assistant_repeat_stop').disabled = never;
        $('assistant_repeat_stop').value = String(never ? (data.repeat_stop_default || 5)
                                                        : data.repeat_stop);
    }

    async function saveRepeatStop(value) {
        try {
            const data = await api.setAssistantRepeatStop(value);
            apply(data);
            say('assistant-repeat-stop-message', data.repeat_stop === 0
                ? 'Saved. WIMI will not end a turn for repeated steps; your step limit still does.'
                : 'Saved. WIMI ends a turn when the same step repeats ' + data.repeat_stop + ' times.');
        } catch (err) {
            if (state) drawRepeatStop(state);
            say('assistant-repeat-stop-message', err.message, true);
        }
    }

    // #1095: the panel's step-limit dialog opens this page with
    // ?focus=assistant_step_limit#assistant. Show the panel and put the
    // field in front of the student. Only once the page gate has released
    // (#119): a control inside an `inert` container cannot take focus, and
    // this panel's own state arrives before the rest of the page's does.
    function afterGate(fn) {
        const page = document.querySelector('.app-container');
        if (!page || !page.hasAttribute('inert')) { fn(); return; }
        const watch = new MutationObserver(() => {
            if (page.hasAttribute('inert')) return;
            watch.disconnect();
            fn();
        });
        watch.observe(page, { attributes: true, attributeFilter: ['inert'] });
    }

    function focusFromAddress() {
        let wanted = null;
        try { wanted = new URLSearchParams(window.location.search).get('focus'); } catch (e) { wanted = null; }
        if (wanted !== 'assistant_step_limit') return;
        afterGate(focusStepLimit);
    }

    function focusStepLimit() {
        const nav = document.querySelector('[data-testid="settings-nav-assistant"]');
        const panel = $('assistant-settings');
        if (nav && panel && !panel.classList.contains('active')) nav.click();
        const field = $('assistant_step_limit');
        field.scrollIntoView({ block: 'center' });
        field.focus();
        field.select();
    }

    // #1153 Wave 4: the folders an assistant may read image files from
    // without asking. Built from nodes, each path as text.
    function drawImageFolders(folders) {
        const list = $('assistant-image-folders');
        if (!list) return;
        list.textContent = '';
        if (!folders || !folders.length) {
            const li = document.createElement('li');
            li.className = 'assistant-image-folders-empty';
            li.dataset.testid = 'assistant-image-folders-empty';
            li.textContent = 'None yet. WIMI asks before it reads any image file.';
            list.appendChild(li);
            return;
        }
        for (const folder of folders) {
            const li = document.createElement('li');
            li.dataset.testid = 'assistant-image-folder';
            const path = document.createElement('code');
            path.textContent = folder;
            const remove = document.createElement('button');
            remove.type = 'button';
            remove.className = 'btn btn-secondary btn-sm';
            remove.dataset.testid = 'assistant-image-folder-remove';
            remove.textContent = 'Remove';
            remove.setAttribute('aria-label', 'Remove ' + folder);
            remove.addEventListener('click', () => removeImageFolder(folder));
            li.append(path, ' ', remove);
            list.appendChild(li);
        }
    }

    async function refreshImageFolders() {
        if (!$('assistant-image-folders')) return;
        try {
            await api.ready();
            const data = await api.getTrustedImageFolders();
            drawImageFolders((data || {}).folders);
        } catch (err) {
            say('assistant-image-folders-message', 'The trusted folders could not be loaded.', true);
        }
    }

    async function removeImageFolder(folder) {
        try {
            const data = await api.removeTrustedImageFolder(folder);
            drawImageFolders((data || {}).folders);
            say('assistant-image-folders-message',
                'Removed. WIMI asks again before it reads an image file from ' + folder + '.');
        } catch (err) {
            say('assistant-image-folders-message', err.message, true);
        }
    }

    async function openPanel() {
        try {
            await api.openAssistantPanel();
        } catch (err) {
            say('assistant-settings-error', err.message, true);
        }
    }

    function init() {
        if (!$('assistant-settings')) return;
        $('assistant_provider').addEventListener('change', () => { if (state) draw(); });
        $('assistant-save').addEventListener('click', saveModel);
        $('assistant-key-save').addEventListener('click', saveKey);
        $('assistant-key-remove').addEventListener('click', removeKey);
        $('assistant_bank_read').addEventListener('change', saveBankRead);
        $('assistant_browser_control').addEventListener('change', saveBrowserControl);
        $('assistant_anki_read').addEventListener('change', saveAnkiRead);
        $('assistant_anki_change').addEventListener('change', saveAnkiChange);
        $('assistant_step_limit').addEventListener('change', saveStepLimit);
        $('assistant_repeat_stop').addEventListener('change',
            () => saveRepeatStop($('assistant_repeat_stop').value));
        $('assistant_repeat_never').addEventListener('change', () => saveRepeatStop(
            $('assistant_repeat_never').checked ? '0' : $('assistant_repeat_stop').value));
        $('assistant-open').addEventListener('click', openPanel);
        window.addEventListener('focus', refreshSwitches);
        refresh().then(focusFromAddress);
        mountMemories();
        // A folder is trusted from the panel or the pane's bar while this
        // page is open, so coming back to the panel re-reads the list.
        refreshImageFolders();
        const nav = document.querySelector('[data-testid="settings-nav-assistant"]');
        if (nav) nav.addEventListener('click', refreshImageFolders);
        window.addEventListener('focus', refreshImageFolders);
    }

    // #1089: the assistant's memories, grouped by scope, with Edit and Delete.
    function mountMemories() {
        const box = $('assistant-memories');
        if (!box || !window.SettingsAssistantMemory) return;
        const list = window.SettingsAssistantMemory.mount(box, {
            grouped: true, idPrefix: 'assistant-memories', headingLevel: 'h4',
            add: { scope: 'any' },
            emptyText: 'The assistant has not remembered anything yet. It saves short notes '
                + 'for itself as it works, and they appear here.'
        });
        if (!list) return;
        const nav = document.querySelector('[data-testid="settings-nav-assistant"]');
        if (nav) nav.addEventListener('click', () => list.reload());
        window.addEventListener('focus', () => list.reload());
    }

    window.SettingsAssistant = {
        refresh: refresh, refreshSwitches: refreshSwitches,
        refreshImageFolders: refreshImageFolders,
    };

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', init);
    } else {
        init();
    }
})();
