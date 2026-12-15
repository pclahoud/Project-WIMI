/**
 * The assistant panel's channel (#984 Wave 6).
 *
 * The panel's QWebChannel carries one object, `assistant`
 * (AssistantPanelBridge). This connects to it once and exposes it as
 * `window.assistantChannel` (a promise of the object), plus the two calls
 * themes.js makes -- `api.ready()` and `api.getUserPreferences()` -- so the
 * panel wears the student's theme without the main bridge being on this
 * page. It is deliberately not the app's `api`: nothing else is on it,
 * except (#1092) a `_callBridge` over the panel's own object, which
 * `api/stt.js` attaches the speech calls to. Those reach only the panel's
 * delegating speech slots, never a database slot.
 */
(function () {
    'use strict';

    var channelPromise = new Promise(function (resolve, reject) {
        function connect() {
            if (typeof QWebChannel === 'undefined' || typeof qt === 'undefined') {
                reject(new Error('The panel channel is not available.'));
                return;
            }
            new QWebChannel(qt.webChannelTransport, function (channel) {
                resolve(channel.objects.assistant);
            });
        }
        if (document.readyState === 'loading') {
            document.addEventListener('DOMContentLoaded', connect);
        } else {
            connect();
        }
    });

    window.assistantChannel = channelPromise;

    var api = {
        ready: function () { return channelPromise.then(function () { return true; }); },
        getUserPreferences: async function () {
            var assistant = await channelPromise;
            var state = JSON.parse(await assistant.getPanelState());
            return (state.data && state.data.preferences) || {};
        },
        /**
         * The same contract as the app's `_callBridge` (#1092), against the
         * panel's object: resolves with `data`, throws on `success=false`.
         * It is what `api/stt.js` (loaded after this file) calls, so the
         * message box's microphone uses the entry form's speech code. Only
         * the slots the panel's object has exist: a speech call it lacks
         * throws, and no database slot is reachable this way.
         */
        _callBridge: async function (name) {
            var args = Array.prototype.slice.call(arguments, 1);
            var assistant = await channelPromise;
            if (typeof assistant[name] !== 'function') {
                throw new Error('The panel cannot do ' + name + '.');
            }
            var raw = await assistant[name].apply(assistant, args);
            var reply;
            try { reply = JSON.parse(raw); } catch (e) {
                throw new Error('The panel could not read its answer.');
            }
            if (!reply || !reply.success) {
                throw new Error((reply && reply.error) || 'The panel call failed.');
            }
            return reply.data;
        }
    };
    // `api/stt.js` reads `_bridge.microphoneChanged` for its signal.
    channelPromise.then(function (assistant) { api._bridge = assistant; });

    window.api = api;
    // `api/stt.js` attaches itself to this name, as it does on a main page
    // before `_loader.js` moves the object to `window.api`.
    window._wimiApi = api;
})();
