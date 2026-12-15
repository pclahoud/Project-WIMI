/**
 * Why an entry is still a draft, in words (2026-11-27).
 *
 * Finish session refused with "1 entry is still a draft" and nothing else, and
 * a correct entry with no primary subject (block results can create exactly
 * that) looked like a finished one everywhere. This turns the backend's own
 * answer, `draft_missing_fields` from `missing_required_fields`, into the
 * phrase every surface uses, so the entry form and Edit Session cannot name
 * the same gap differently.
 *
 * Exposed as `window.WimiDraftReason` so a page and a scenario can reach it.
 */
(function () {
    'use strict';

    // In the order the form shows them.
    const FIELD_PHRASES = [
        ['primary_subjects', 'a primary subject'],
        ['user_answer', 'your answer'],
        ['correct_answer', 'the correct answer'],
        ['reflection', 'a reflection'],
        ['explanation', 'an explanation'],
    ];

    function missingFields(entry) {
        const raw = entry && entry.draft_missing_fields;
        if (Array.isArray(raw)) return raw;
        if (typeof raw === 'string' && raw) {
            try {
                const parsed = JSON.parse(raw);
                return Array.isArray(parsed) ? parsed : [];
            } catch (e) {
                return [];
            }
        }
        return [];
    }

    function joinPhrases(parts) {
        if (parts.length <= 1) return parts.join('');
        return parts.slice(0, -1).join(', ') + ' and ' + parts[parts.length - 1];
    }

    /**
     * "needs a primary subject", "needs a reflection and an explanation", or,
     * for an assistant's entry with nothing missing, what the student has to
     * do. Empty for an entry that is not a draft.
     */
    function needs(entry) {
        if (!entry || !entry.is_draft) return '';
        const missing = missingFields(entry);
        const parts = FIELD_PHRASES.filter(([key]) => missing.includes(key))
            .map(([, phrase]) => phrase);
        if (parts.length > 0) return 'needs ' + joinPhrases(parts);
        if (entry.assistant_review) {
            return 'was entered by the AI assistant and needs you to check it and save';
        }
        return 'is missing a required field';
    }

    window.WimiDraftReason = { needs, missingFields };
})();
