/**
 * WIMI API — Settings -> Assistant, and the assistant panel's visibility
 * (#984 Wave 6).
 *
 * The key is write-only from the page: `setAssistantKey` sends it once and
 * nothing ever returns it; `getAssistantSettings` says only whether one is
 * stored (`key_stored`, `keys_stored`). Every refusal is a sentence;
 * `_callBridge` throws it, so show `error.message` as it is.
 */
(function(api) {
    'use strict';

    api.getAssistantSettings = async function() {
        return api._callBridge('getAssistantSettings');
    };

    // {provider: 'anthropic'|'openai'|'local'|null, model, endpoint}
    api.saveAssistantSettings = async function(settings) {
        return api._callBridge('saveAssistantSettings', JSON.stringify(settings || {}));
    };

    api.setAssistantKey = async function(provider, key) {
        return api._callBridge('setAssistantKey', provider, key);
    };

    api.removeAssistantKey = async function(provider) {
        return api._callBridge('removeAssistantKey', provider);
    };

    // #1078: whether the assistant may read the question bank page, on this
    // computer. Off until the student turns it on; no tool can change it.
    api.setBankPageReadEnabled = async function(enabled) {
        return api._callBridge('setBankPageReadEnabled', !!enabled);
    };

    // #1079: whether the assistant may control the question bank pane, on
    // this computer. Off until the student turns it on; no tool can change it.
    api.setBrowserControlEnabled = async function(enabled) {
        return api._callBridge('setBrowserControlEnabled', !!enabled);
    };

    // #1203 Wave 2: whether the assistant may read, and change, the student's
    // Anki on this computer. Off until the student turns them on; no tool can
    // change either. Changing needs reading on.
    api.setAssistantAnkiReadEnabled = async function(enabled) {
        return api._callBridge('setAssistantAnkiReadEnabled', !!enabled);
    };

    api.setAssistantAnkiChangeEnabled = async function(enabled) {
        return api._callBridge('setAssistantAnkiChangeEnabled', !!enabled);
    };

    // #1153 Wave 4: the folders on this computer an assistant may read image
    // files from without asking. Listed and removed here; there is no add,
    // because trust is given at the moment WIMI asks.
    api.getTrustedImageFolders = async function() {
        return api._callBridge('getTrustedImageFolders');
    };

    api.removeTrustedImageFolder = async function(folder) {
        return api._callBridge('removeTrustedImageFolder', String(folder || ''));
    };

    // #1095: how many steps WIMI may take in one turn, 5 to 500. Sent as
    // the text typed; a value out of range is refused with a sentence.
    api.setAssistantStepLimit = async function(value) {
        return api._callBridge('setAssistantStepLimit', String(value == null ? '' : value));
    };

    // #1095: when WIMI ends a turn for repeating the same step: a whole
    // number of 2 or more, or 0 for never.
    api.setAssistantRepeatStop = async function(value) {
        return api._callBridge('setAssistantRepeatStop', String(value == null ? '' : value));
    };

    // #1089: what the assistant remembers. The student reads, adds, edits
    // and deletes here; the assistant writes through its own panel.
    api.getAssistantMemories = async function(filter) {
        return api._callBridge('getAssistantMemories', JSON.stringify(filter || {}));
    };

    // #1089: the student may also add one by hand (owner, 2026-11-21).
    api.addAssistantMemory = async function(memory) {
        return api._callBridge('addAssistantMemory', JSON.stringify(memory || {}));
    };

    api.updateAssistantMemory = async function(memoryId, text) {
        return api._callBridge('updateAssistantMemory', Number(memoryId), String(text || ''));
    };

    // #1117: the student's Allow or Don't on a memory waiting for an answer.
    api.answerAssistantMemory = async function(memoryId, allow) {
        return api._callBridge('answerAssistantMemory', Number(memoryId), !!allow);
    };

    api.deleteAssistantMemory = async function(memoryId) {
        return api._callBridge('deleteAssistantMemory', Number(memoryId));
    };

    api.openAssistantPanel = async function() {
        return api._callBridge('openAssistantPanel');
    };

    api.closeAssistantPanel = async function() {
        return api._callBridge('closeAssistantPanel');
    };

    api.getAssistantPanelStatus = async function() {
        return api._callBridge('getAssistantPanelStatus');
    };

    // #1077: the page's answer to the panel's Assistant changes press
    // (ai_screen.js calls it; see app/assistant_view.py).
    api.answerReviewDialog = async function(requestId, opened) {
        return api._callBridge('answerReviewDialog', requestId, !!opened);
    };

    // Test mode only (the slot refuses otherwise): resize WIMI's window so a
    // scenario can measure layout at the 1130x689 reference viewport.
    api.resizeWindowForTest = async function(width, height) {
        return api._callBridge('resizeWindowForTest', width, height);
    };

})(window._wimiApi);
