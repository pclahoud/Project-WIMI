/**
 * WIMI API — Student-authored semantic relations between subjects.
 *
 * Issue #14. A relation says something the containment hierarchy cannot
 * ("hypertension leads to hypertensive nephrosclerosis"), in the
 * student's own words. The sentence is the payload, not decoration:
 * `createSubjectRelation` will be refused without one.
 */
(function(api) {
    'use strict';

    /**
     * Every visible relation touching a subject, ordered for a context.
     *
     * `primaryParentId` is the deep dive's selected parent context. It
     * **orders** the list and never shortens it — both
     * *hypertension → eclampsia* and *hypertension → RPGN* are true of
     * hypertension, and hiding a true relation is the expensive error in
     * a mistakes log. Pass null for "All parents".
     *
     * @param {{subjectId: number, primaryParentId?: (number|null)}} params
     * @returns {Promise<Object>} `{subject_id, relations, incoming_count,
     *   outgoing_count, fanin_soft_cap, fanin_over_cap, ...}`. An empty
     *   `relations` array is the normal state — the caller renders
     *   nothing at all rather than an empty card.
     */
    api.getSubjectRelations = async function(params) {
        params = params || {};
        return api._callBridge('getSubjectRelations', JSON.stringify({
            subject_id: params.subjectId,
            primary_parent_id: params.primaryParentId || null
        }));
    };

    /**
     * Record one directional relation.
     *
     * @param {{fromSubjectId: number, toSubjectId: number, reason: string,
     *          strength?: number, origin?: string,
     *          sourceEntryId?: (number|null),
     *          relationTypeId?: (number|null)}} params
     *   `reason` is required and must not be blank. `strength` is
     *   3/2/1 for certain/likely/possible and -1 for "checked — not
     *   related".
     * @returns {Promise<Object>} the created row. Rejects with the
     *   database layer's own message when the relation is refused (no
     *   reason, self-loop, duplicate, archived endpoint) — show it.
     *
     *   **May resolve with an adopted proposal instead** (#60, #382). If
     *   relation extraction had already suggested this exact pair and type
     *   from an explanation, that unconfirmed row is confirmed with the
     *   reason given here rather than a second relation being created, and
     *   the payload carries `adopted_proposal: true` and
     *   `adopted_from_entry_id`. **Say so.** The student pressed Save and
     *   what happened was an edit to a row they had never seen — which is
     *   only not a surprise if the toast names it. `origin` stays
     *   `extracted` and `source_entry_id` is kept, because the entry really
     *   is where the pair was first noticed; the reason and `confirmed_at`
     *   are what now say the student endorsed it.
     */
    api.createSubjectRelation = async function(params) {
        params = params || {};
        return api._callBridge('createSubjectRelation', JSON.stringify({
            from_subject_id: params.fromSubjectId,
            to_subject_id: params.toSubjectId,
            reason: params.reason,
            strength: params.strength === undefined ? null : params.strength,
            origin: params.origin || 'user',
            source_entry_id: params.sourceEntryId || null,
            relation_type_id: params.relationTypeId || null
        }));
    };

    /**
     * Remove a relation. Resolves with `{deleted: false}` when it was
     * already gone, which is not an error.
     *
     * @param {number} relationId
     * @returns {Promise<{deleted: boolean}>}
     */
    api.deleteSubjectRelation = async function(relationId) {
        return api._callBridge('deleteSubjectRelation', relationId);
    };

    /**
     * Edit a confirmed relation's reason and, optionally, its type (#1007).
     *
     * Endpoints and direction are not editable; that is Remove and link
     * again. `relationTypeId` is sent only when the key is present in
     * `params`: a number retypes, `null` makes the relation untyped, and
     * leaving the key out keeps the type. `readFromSubjectId` names the end
     * a symmetric relation starts from when it becomes a one-way type.
     *
     * @param {{relationId: number, reason: string,
     *          relationTypeId?: (number|null),
     *          readFromSubjectId?: (number|null)}} params
     * @returns {Promise<Object>} the updated row. Rejects with the database
     *   layer's own sentence when the edit is refused -- show it.
     */
    api.updateSubjectRelation = async function(params) {
        params = params || {};
        const body = {
            relation_id: params.relationId,
            reason: params.reason
        };
        if (Object.prototype.hasOwnProperty.call(params, 'relationTypeId')) {
            body.relation_type_id = params.relationTypeId;
        }
        if (params.readFromSubjectId !== undefined && params.readFromSubjectId !== null) {
            body.read_from_subject_id = params.readFromSubjectId;
        }
        return api._callBridge('updateSubjectRelation', JSON.stringify(body));
    };

    /**
     * Candidates for a new relation from this subject.
     *
     * Spans dimensions on purpose: a topic in one dimension relating to
     * a technique in another is what containment cannot express. Each
     * result reports `crosses_dimension` and `incoming_count` so the
     * picker can label the crossing and warn near the soft fan-in cap.
     *
     * `direction` and `relationTypeId` together decide what is hidden:
     * only partners already related *by that type* in that direction
     * (either direction for a symmetric type), so *A causes B* does not
     * hide B when writing *A confused with B*. `direction` hides only the
     * partners that direction already covers. Pass it: without it a subject already related the *other*
     * way would still be offered, and with a direction-blind exclusion
     * a cycle (`A→B` and `B→A`, both legitimate — decision 7) could not
     * be written from the second subject's page at all.
     *
     * @param {{subjectId: number, query: string, limit?: number,
     *          direction?: ('outgoing'|'incoming'|'symmetric'),
     *          relationTypeId?: (number|null)}} params
     * @returns {Promise<Array<Object>>}
     */
    api.searchRelatableSubjects = async function(params) {
        params = params || {};
        return api._callBridge('searchRelatableSubjects', JSON.stringify({
            subject_id: params.subjectId,
            query: params.query || '',
            limit: params.limit || 10,
            direction: params.direction || null,
            relation_type_id: params.relationTypeId || null
        }));
    };

    /**
     * The relation types offered when writing a new relation (m026).
     *
     * Per exam, looked up from the subject. Retired types are left out --
     * relations already using one still render, through
     * `getSubjectRelations`. An empty list means the exam has no active
     * types, and the picker falls back to an untyped relation.
     *
     * @param {{subjectId?: number, examId?: number,
     *          includeRetired?: boolean}} params
     * @returns {Promise<Array<{id: number, label: string,
     *   reverse_label: string, is_symmetric: boolean}>>}
     */
    api.getRelationTypes = async function(params) {
        params = params || {};
        return api._callBridge('getRelationTypes', JSON.stringify({
            subject_id: params.subjectId || null,
            exam_id: params.examId || null,
            include_retired: !!params.includeRetired
        }));
    };

})(window._wimiApi);
