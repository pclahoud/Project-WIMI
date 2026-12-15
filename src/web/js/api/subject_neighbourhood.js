/**
 * WIMI API — the deep dive graph's one read (#1007 Wave 4).
 */
(function(api) {
    'use strict';

    /**
     * A subject's parents, all its children and its drawn relations, each
     * node with the deep dive's own mistake count (#898, primary only).
     *
     * Drawn relations are confirmed and not refuted; the list
     * (`getSubjectRelations`) is still the full text equivalent.
     *
     * @param {{subjectId: number, examContextId?: (number|null),
     *          primaryParentId?: (number|null), relationsOnly?: boolean}} params
     *   `primaryParentId` scopes the centre's count only, so it matches the
     *   page's Total Mistakes. `relationsOnly` is the one-hop expansion.
     * @returns {Promise<{subject: Object, parents: Array, children: Array,
     *   relations: Array, relation_types: Array}>}
     */
    api.getSubjectNeighbourhood = async function(params) {
        params = params || {};
        return api._callBridge('getSubjectNeighbourhood', JSON.stringify({
            subject_id: params.subjectId,
            exam_context_id: params.examContextId || null,
            primary_parent_id: params.primaryParentId || null,
            relations_only: !!params.relationsOnly
        }));
    };

})(window._wimiApi);
