/**
 * WIMI API — User Preferences Operations
 */
(function(api) {
    'use strict';

    api.getUserPreferences = async function() {
        return api._callBridge('getUserPreferences');
    };

    api.updateUserPreferences = async function(preferences) {
        return api._callBridge('updateUserPreferences', JSON.stringify(preferences));
    };

    // First-run tour (#430). The tour's state is not a preference field:
    // Settings' bulk save must never rewrite which steps were shown.
    api.getTourState = async function() {
        return api._callBridge('getTourState');
    };

    // #831: each mistake view's Include correct answers switch.
    api.getIncludeCorrectByView = async function() {
        return api._callBridge('getIncludeCorrectByView');
    };

    api.setIncludeCorrectForView = async function(viewKey, on) {
        return api._callBridge('setIncludeCorrectForView', String(viewKey), !!on);
    };

    // #831 Wave 2: the entry browser's Result filter, remembered.
    api.getEntryBrowserResult = async function() {
        return api._callBridge('getEntryBrowserResult');
    };

    api.setEntryBrowserResult = async function(value) {
        return api._callBridge('setEntryBrowserResult', String(value));
    };

    /** #831 Wave 3: which view the weight card opens on, or null. */
    api.getWeightCardView = async function() {
        return api._callBridge('getWeightCardView');
    };

    api.setWeightCardView = async function(view) {
        return api._callBridge('setWeightCardView', String(view));
    };

    api.markTourStepsSeen = async function(keys) {
        return api._callBridge('markTourStepsSeen', JSON.stringify(keys));
    };

    api.resetTour = async function() {
        return api._callBridge('resetTour');
    };

    api.setTourAutoStartForTest = async function(enabled) {
        return api._callBridge('setTourAutoStartForTest', !!enabled);
    };

})(window._wimiApi);
