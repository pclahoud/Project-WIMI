/**
 * Settings -> WIMI: the student's own Claude or ChatGPT plan (#1193 Wave 2).
 *
 * The program (WIMI's download, or the student's own copy), how this
 * profile signs in, the guided sign-in and the sign-outs. No call returns a
 * token. `sendAssistantEngineSignInCode` sends a code the sign-in page shows
 * and is redacted from test mode's bridge log. Every refusal is a sentence;
 * `_callBridge` throws it, so show `error.message` as it is.
 */
(function(api) {
    'use strict';

    api.getAssistantEngines = async function() {
        return api._callBridge('getAssistantEngines');
    };

    api.startAssistantEngineDownload = async function(engine) {
        return api._callBridge('startAssistantEngineDownload', engine);
    };

    api.cancelAssistantEngineDownload = async function(engine) {
        return api._callBridge('cancelAssistantEngineDownload', engine);
    };

    api.removeAssistantEngineDownload = async function(engine, confirmed) {
        return api._callBridge('removeAssistantEngineDownload', engine, !!confirmed);
    };

    api.useInstalledAssistantEngine = async function(engine, path) {
        return api._callBridge('useInstalledAssistantEngine', engine, path);
    };

    // reasoning (#1241): '' is Model's default; leave it out to keep the
    // stored level (the two-argument slot).
    api.chooseAssistantPlan = async function(kind, model, reasoning) {
        if (reasoning === undefined) {
            return api._callBridge('chooseAssistantPlan', kind, model || '');
        }
        return api._callBridge('chooseAssistantPlan', kind, model || '', reasoning || '');
    };

    api.startAssistantEngineSignIn = async function(engine, scope, deviceCode) {
        return api._callBridge('startAssistantEngineSignIn', engine, scope, !!deviceCode);
    };

    api.pollAssistantEngineSignIn = async function(engine) {
        return api._callBridge('pollAssistantEngineSignIn', engine);
    };

    api.sendAssistantEngineSignInCode = async function(engine, code) {
        return api._callBridge('sendAssistantEngineSignInCode', engine, code);
    };

    api.cancelAssistantEngineSignIn = async function(engine) {
        return api._callBridge('cancelAssistantEngineSignIn', engine);
    };

    api.openAssistantEngineSignInLink = async function(engine) {
        return api._callBridge('openAssistantEngineSignInLink', engine);
    };

    api.useComputerAssistantSignIn = async function(engine) {
        return api._callBridge('useComputerAssistantSignIn', engine);
    };

    api.stopUsingComputerAssistantSignIn = async function(engine) {
        return api._callBridge('stopUsingComputerAssistantSignIn', engine);
    };

    api.signOutAssistantEngineProfile = async function(engine) {
        return api._callBridge('signOutAssistantEngineProfile', engine);
    };

    api.signOutAssistantEngineComputer = async function(engine, confirmed) {
        return api._callBridge('signOutAssistantEngineComputer', engine, !!confirmed);
    };

    api.openAssistantProviderPage = async function(engine, which) {
        return api._callBridge('openAssistantProviderPage', engine, which);
    };

})(window._wimiApi);
