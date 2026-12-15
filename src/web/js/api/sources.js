/**
 * WIMI API — Question Source Operations
 */
(function(api) {
    'use strict';

    api.createQuestionSource = async function(sourceData) {
        return api._callBridge('createQuestionSource', JSON.stringify(sourceData));
    };

    api.getQuestionSources = async function(examContext) {
        return api._callBridge('getQuestionSources', examContext || '');
    };

    // #989: the banks listed on one exam, by exam id. Each bank in every
    // read carries `exam_ids`, the exams it is listed on.
    api.getQuestionSourcesForExam = async function(examContextId) {
        return api._callBridge('getQuestionSourcesForExam', Number(examContextId));
    };

    // Replace the exams a bank is listed on. An empty list leaves the bank
    // in the library on no exam.
    api.setQuestionSourceExams = async function(sourceId, examIds) {
        return api._callBridge('setQuestionSourceExams', Number(sourceId),
            JSON.stringify((examIds || []).map(Number)));
    };

    // List an existing bank on one more exam. Never copies it.
    api.addQuestionSourceToExam = async function(sourceId, examContextId) {
        return api._callBridge('addQuestionSourceToExam', Number(sourceId), Number(examContextId));
    };

    // Take a bank off one exam. The bank and its other exams stay.
    api.removeQuestionSourceFromExam = async function(sourceId, examContextId) {
        return api._callBridge('removeQuestionSourceFromExam', Number(sourceId), Number(examContextId));
    };

    api.updateQuestionSource = async function(sourceId, updates) {
        return api._callBridge('updateQuestionSource', sourceId, JSON.stringify(updates));
    };

    api.deleteQuestionSource = async function(sourceId) {
        return api._callBridge('deleteQuestionSource', sourceId);
    };

    // #831 Wave 4: what WIMI remembers about a bank for block results --
    // its results format and its category -> subject mappings per exam.
    api.getBankMemory = async function(sourceId) {
        return api._callBridge('getBankMemory', Number(sourceId));
    };

    // By the mapping's category_key (getBankMemory's), not its label.
    api.setBankCategorySubject = async function(sourceId, examContextId, categoryKey, subjectId) {
        return api._callBridge('setBankCategorySubject', Number(sourceId),
            Number(examContextId), String(categoryKey), Number(subjectId));
    };

    api.removeBankCategorySubject = async function(sourceId, examContextId, category) {
        return api._callBridge('removeBankCategorySubject', Number(sourceId),
            Number(examContextId), String(category));
    };

    api.getExamQuestionSourceIds = async function(examContextId) {
        return api._callBridge('getExamQuestionSourceIds', Number(examContextId));
    };

    // The exam wizard's bank list for a new exam (#831, owner 2026-11-20).
    api.setExamQuestionSources = async function(examContextId, banks) {
        return api._callBridge('setExamQuestionSources', Number(examContextId),
            JSON.stringify(banks || []));
    };

    // The results format is per (bank, exam) (#831, owner comment 14474).
    api.forgetBankResultFormat = async function(sourceId, examContextId) {
        return api._callBridge('forgetBankResultFormat', Number(sourceId),
            Number(examContextId));
    };

    api.setBankResultFormat = async function(sourceId, examContextId, format) {
        return api._callBridge('setBankResultFormat', Number(sourceId),
            Number(examContextId), JSON.stringify(format || {}));
    };

    // The format only; a category's subject is never copied.
    api.copyBankResultFormat = async function(sourceId, fromExamId, toExamId) {
        return api._callBridge('copyBankResultFormat', Number(sourceId),
            Number(fromExamId), Number(toExamId));
    };

    api.getBankFormatImportOffer = async function(sourceId, examContextId) {
        return api._callBridge('getBankFormatImportOffer', Number(sourceId),
            Number(examContextId));
    };

})(window._wimiApi);
