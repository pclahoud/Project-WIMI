"""WIMI Subject Hierarchy bridge operations."""
import json
from typing import Any, Dict, List, Optional

from PyQt6.QtCore import pyqtSlot

from app.bridge_test_instrumentation import instrumented_slot

from ..bridge_helpers import serialize_response

class HierarchyBridgeMixin:
    """Bridge mixin for subject hierarchy operations. Composed into DatabaseBridge."""

    @pyqtSlot(int, result=str)
    @instrumented_slot
    def getSubjectHierarchy(self, exam_context_id: int) -> str:
        """
        Get full subject hierarchy as nested JSON.

        Args:
            exam_context_id: ID of the exam context

        Returns:
            JSON response with nested hierarchy
        """
        if not self.user_db:
            return serialize_response(False, error='No user database connected')

        try:
            config = self.user_db.get_exam_context_config(exam_context_id)
            if not config:
                return serialize_response(False, error='Exam context not found')

            root_nodes = self.user_db.get_subject_hierarchy(config.exam_name)

            # Batch-load aliases for the whole exam (one query) and group by
            # subject_node_id so node_to_dict can attach them without N+1.
            # Used by tree-editor and entry-browser search to match by alias.
            aliases_by_subject: dict = {}
            for alias in self.user_db.get_aliases_for_exam(config.exam_name):
                aliases_by_subject.setdefault(
                    alias.subject_node_id, []
                ).append(alias.alias_name)

            def node_to_dict(node):
                node_aliases = aliases_by_subject.get(node.id, [])
                return {
                    'id': node.id,
                    'name': node.name,
                    'level_type': node.level_type,
                    'sort_order': node.sort_order,
                    # Issue #67: the stable id the import file gave this
                    # subject, if any. Export writes it back out as the
                    # file's ``id`` so a round trip stays matchable;
                    # ``id`` above is the database row id and is not it.
                    'import_id': getattr(node, 'import_id', None),
                    'weight': node.exam_weight_low or 0,
                    'exam_weight_low': node.exam_weight_low,
                    'exam_weight_high': node.exam_weight_high,
                    # #454: the dimensioned path loads ``SELECT *`` and so
                    # always carried these three; this whitelist did not,
                    # so on an exam without dimensions the Add Child modal
                    # never offered Relative Weight, the weight panel was
                    # always Absolute and User Defined, a locked subject
                    # rendered editable and no row drew (rel). The two
                    # load paths must hand the page the same facts.
                    'relative_weight': node.relative_weight,
                    'weight_source': node.weight_source,
                    'weight_locked': bool(node.weight_locked),
                    'aliases': node_aliases,
                    'aliasesString': ' '.join(node_aliases),
                    # Polyhierarchy: TRUE when this row is a non-primary
                    # appearance of a multi-parent node. The renderer
                    # should mark these with an "alias chip" — the
                    # canonical/primary appearance lives elsewhere in
                    # the same tree response. See POLYHIERARCHY_MIGRATION
                    # §7.1.
                    'is_alias_appearance': getattr(
                        node, 'is_alias_appearance', False
                    ),
                    'children': [node_to_dict(c) for c in (node.children or [])]
                }

            data = {
                'exam_context_id': exam_context_id,
                'exam_name': config.exam_name,
                'root_nodes': [node_to_dict(n) for n in root_nodes]
            }

            return serialize_response(True, data=data)

        except Exception as e:
            self._log_error(f'Error getting subject hierarchy: {e}', {'exam_context_id': exam_context_id})
            return serialize_response(False, error=f'Failed to get hierarchy: {e}')

    def _derive_child_level_type(
        self, exam_context_id: Optional[int], parent_id: Optional[int]
    ) -> Optional[str]:
        """The level a new child of ``parent_id`` should be stored at.

        Issue #82: the child's level is one step below the parent's
        **stored** ``level_type``, never its depth — in a polyhierarchy a
        node has no single depth, so a depth-derived level is ambiguous
        as well as inaccurate. Both fall-throughs repeat the parent's own
        level rather than inventing one:

        - the parent is already at the bottom of the list, so there is no
          next level;
        - the parent's ``level_type`` is not in the list at all. An
          imported outline brings its own vocabulary (Section / Domain /
          Skill), which the list need not have. (A level renamed in the
          exam wizard is not this case since #449: the rename moves the
          exam's subjects at that level with it.) This branch
          used to swallow the ``ValueError`` and fall through to the
          literal ``'System'`` — substituting the app's vocabulary for
          the user's. There is no derivable "one below Domain";
          repeating it is the honest answer, and it is what the tree
          editor's Add Child modal pre-selects too: since #1159 the
          modal asks this same derivation through ``suggestChildLevel``.

        Since #1159 the step is the exam's one list with the axis skip
        (``HierarchyMixin.derive_child_level_type``, decision 7).

        Returns ``None`` when there is nothing to derive from — no
        parent, no such active parent, or a parent with no stored level —
        leaving the caller's own default in place.

        Issue #106: this is a shared helper rather than a private step of
        ``createSubjectNode`` because ``createSubjectNodeWithWeight``
        (``bridge_domains/weights.py``) needs the same answer, and had
        been defaulting an omitted ``level_type`` to the literal
        ``'System'`` — so a child of a ``Topic`` was created as a
        ``System`` through one slot and a ``Subtopic`` through the other.
        Mixins share the composed instance, so it is reachable there as
        ``self._derive_child_level_type(...)`` with no import. Keep the
        two callers in step: any change here must hold for both.
        """
        # #984 T4.0: the derivation is HierarchyMixin.derive_child_level_type,
        # so an assistant's subject proposal derives the same level.
        return self.user_db.derive_child_level_type(exam_context_id, parent_id)

    @pyqtSlot(str, result=str)
    @instrumented_slot
    def createSubjectNode(self, node_data_json: str) -> str:
        """
        Create a new subject node.

        Args:
            node_data_json: JSON string with node data

        Returns:
            JSON response with created node
        """
        if not self.user_db:
            return serialize_response(False, error='No user database connected')

        try:
            data = json.loads(node_data_json)

            exam_context_id = data.get('exam_context_id')
            config = self.user_db.get_exam_context_config(exam_context_id)
            if not config:
                return serialize_response(False, error='Exam context not found')

            parent_id = data.get('parent_id')
            dimension_id = data.get('dimension_id')

            if parent_id and not dimension_id:
                parent_row = self.user_db.fetchone(
                    "SELECT dimension_id FROM subject_nodes WHERE id = ? AND status = 'active'",
                    (parent_id,)
                )
                if parent_row and parent_row['dimension_id']:
                    dimension_id = parent_row['dimension_id']

            if parent_id and 'level_type' not in data:
                derived_level = self._derive_child_level_type(
                    exam_context_id, parent_id
                )
                if derived_level:
                    data['level_type'] = derived_level

            node = self.user_db.create_subject_node(
                exam_context=config.exam_name,
                name=data['name'],
                level_type=data.get('level_type', 'System'),
                parent_id=parent_id,
                exam_weight_low=data.get('weight', 0),
                exam_weight_high=data.get('weight', 0),
                sort_order=data.get('sort_order', 1),
                dimension_id=dimension_id
            )

            return serialize_response(True, data={
                'id': node.id,
                'name': node.name,
                'level_type': node.level_type,
                'parent_id': node.parent_id,
                'weight': node.exam_weight_low or 0,
                'sort_order': node.sort_order
            })

        except Exception as e:
            self._log_error(
                f'Error creating subject node: {e}',
                {
                    'node_data_json_len': len(node_data_json) if node_data_json else 0,
                },
            )
            return serialize_response(False, error=f'Failed to create node: {e}')

    @pyqtSlot(int, str, result=str)
    @instrumented_slot
    def updateSubjectNode(self, node_id: int, updates_json: str) -> str:
        """
        Update subject node properties.

        Args:
            node_id: ID of the node to update
            updates_json: JSON string with updates

        Returns:
            JSON response with updated node
        """
        if not self.user_db:
            return serialize_response(False, error='No user database connected')

        try:
            updates = json.loads(updates_json)

            node = self.user_db.get_subject_node(node_id)
            if not node:
                return serialize_response(False, error='Subject node not found')

            update_fields = []
            params = []

            if 'name' in updates:
                # #737: never write an empty name, whichever page sends it.
                # subject_nodes.name is NOT NULL, and SQLite takes '' happily.
                name = str(updates['name'] or '').strip()
                if not name:
                    return serialize_response(
                        False, error='A subject needs a name, so the old name'
                                     ' was kept.')
                # Written through HierarchyMixin.rename_subject below
                # (#984 T4.0), inside this slot's transaction.
            if 'sort_order' in updates:
                update_fields.append('sort_order = ?')
                params.append(updates['sort_order'])
            # A level is written through HierarchyMixin.set_subject_levels
            # below (#1159), inside this slot's transaction: it must be one
            # of the exam's listed levels and is stored in the list's
            # spelling, the same rule an assistant's re-level follows.
            level_changed = 'level_type' in updates
            # A weight band is written through
            # HierarchyMixin.set_subject_weight_range below (#984 T4.0),
            # with its history row, inside this slot's transaction.
            weight_changed = ('exam_weight_low' in updates
                              or 'exam_weight_high' in updates)
            if 'weight_source' in updates:
                update_fields.append('weight_source = ?')
                params.append(updates['weight_source'])
            if 'weight_locked' in updates:
                update_fields.append('weight_locked = ?')
                params.append(1 if updates['weight_locked'] else 0)

            if update_fields or 'name' in updates or weight_changed or level_changed:
                with self.user_db.transaction():
                    if 'name' in updates:
                        self.user_db.rename_subject(node_id, name)
                    if level_changed:
                        self.user_db.set_subject_levels(
                            [{'subject_id': node_id,
                              'level_type': updates['level_type']}])
                    if weight_changed:
                        self.user_db.set_subject_weight_range(
                            node_id,
                            updates.get('exam_weight_low', node.exam_weight_low),
                            updates.get('exam_weight_high', node.exam_weight_high),
                        )
                    if update_fields:
                        update_fields.append('updated_at = CURRENT_TIMESTAMP')
                        params.append(node_id)
                        self.user_db.execute(f"""
                            UPDATE subject_nodes
                            SET {', '.join(update_fields)}
                            WHERE id = ?
                        """, tuple(params))

            node = self.user_db.get_subject_node(node_id)

            return serialize_response(True, data={
                'id': node.id,
                'name': node.name,
                'level_type': node.level_type,
                'parent_id': node.parent_id,
                'weight': node.exam_weight_low or 0,
                'exam_weight_low': node.exam_weight_low,
                'exam_weight_high': node.exam_weight_high,
                'weight_source': node.weight_source,
                'weight_locked': node.weight_locked,
                'sort_order': node.sort_order
            })

        except Exception as e:
            self._log_error(
                f'Error updating subject node: {e}',
                {
                    'node_id': node_id,
                    'updates_json_len': len(updates_json) if updates_json else 0,
                },
            )
            return serialize_response(False, error=f'Failed to update node: {e}')

    @pyqtSlot(int, result=str)
    @instrumented_slot
    def suggestChildLevel(self, parent_id: int) -> str:
        """The level the tree editor's Add Child pre-selects (#1159).

        The one derivation, ``HierarchyMixin.derive_child_level_type``, so
        the modal's suggestion and what a create without a level stores
        cannot differ; the page used to carry its own copy of the rule
        (``suggestChildLevelName``) and could not see the axis skip.

        Returns ``{"level_type": name | None}``; None when the parent has no
        stored level, leaving the page's own default.
        """
        if not self.user_db:
            return serialize_response(False, error='No user database connected')
        try:
            row = self.user_db.fetchone(
                "SELECT ec.id AS exam_id FROM subject_nodes sn"
                " JOIN exam_contexts ec ON ec.exam_name = sn.exam_context"
                " AND ec.user_id = ?"
                " WHERE sn.id = ? AND sn.status = 'active'",
                (self.user_db.user_id, parent_id))
            if row is None:
                return serialize_response(False, error='Subject node not found')
            level = self.user_db.derive_child_level_type(row['exam_id'], parent_id)
            return serialize_response(True, data={'level_type': level})
        except Exception as e:
            self._log_error(f'Error suggesting a child level: {e}',
                            {'parent_id': parent_id})
            return serialize_response(False, error=f'Failed to suggest a level: {e}')

    @pyqtSlot(int, str, result=str)
    @instrumented_slot
    def previewLevelReconcile(self, exam_context_id: int, order_json: str) -> str:
        """What Tidy levels would do for this exam (#1159 Wave 3). Read-only.

        ``order_json`` is ``''`` for WIMI's own placement of the new level
        names, or a JSON list: the student's arrangement, in which the
        exam's existing levels keep their order (decision 4). Returns
        ``HierarchyMixin.plan_level_reconcile``'s plan, digest included,
        which ``applyLevelReconcile`` must send back.
        """
        from database.exceptions import ValidationError
        if not self.user_db:
            return serialize_response(False, error='No user database connected')
        try:
            order = json.loads(order_json) if order_json else None
            return serialize_response(
                True, data=self.user_db.plan_level_reconcile(exam_context_id, order))
        except (ValidationError, ValueError) as e:
            return serialize_response(False, error=str(e))
        except Exception as e:
            self._log_error(f'Error previewing Tidy levels: {e}',
                            {'exam_context_id': exam_context_id})
            return serialize_response(False, error=f'Could not look at the levels: {e}')

    @pyqtSlot(int, str, result=str)
    @instrumented_slot
    def applyLevelReconcile(self, exam_context_id: int, request_json: str) -> str:
        """Apply Tidy levels: ``{"order": [...] | null, "relevel": [subject ids], "digest"}``.

        Re-plans and refuses with a sentence if the preview's digest has
        moved; adds the levels and re-levels the chosen subjects in one
        transaction (``HierarchyMixin.apply_level_reconcile``). The
        student's own action: no assistant mark, no undo.
        """
        from database.exceptions import ValidationError
        if not self.user_db:
            return serialize_response(False, error='No user database connected')
        try:
            request = json.loads(request_json or '{}')
            if not isinstance(request, dict):
                raise ValidationError('Tidy levels could not read what to change.')
            result = self.user_db.apply_level_reconcile(
                exam_context_id, request.get('order'),
                request.get('relevel') or [], request.get('digest'))
            return serialize_response(True, data=result)
        except (ValidationError, ValueError) as e:
            return serialize_response(False, error=str(e))
        except Exception as e:
            self._log_error(f'Error applying Tidy levels: {e}',
                            {'exam_context_id': exam_context_id})
            return serialize_response(
                False, error=f'Nothing was changed. Tidy levels failed: {e}')

    @pyqtSlot(int, result=str)
    @instrumented_slot
    def getSubjectDeletePreview(self, node_id: int) -> str:
        """
        What deleting ``node_id`` would actually do. Read-only.

        Safe to call when the confirmation modal opens — it mutates
        nothing. Issue #15's decision 5: the modal has to state truthfully
        what will happen before the user confirms, and it used to warn
        with the *rendered* child count while the backend deleted a
        different set entirely.

        Args:
            node_id: ID of the node the user is about to delete

        Returns:
            JSON response with ``exclusive_direct_children``,
            ``shared_direct_children`` and a ``modes`` object holding the
            full plan for both the delete and the promote answer to the
            "keep direct children" question. See
            ``HierarchyMixin.get_subject_delete_preview``.
        """
        if not self.user_db:
            return serialize_response(False, error='No user database connected')

        try:
            node = self.user_db.get_subject_node(node_id)
            if not node:
                return serialize_response(False, error='Subject node not found')

            return serialize_response(
                True, data=self.user_db.get_subject_delete_preview(node_id)
            )
        except Exception as e:
            self._log_error(
                f'Error building subject delete preview: {e}',
                {'node_id': node_id},
            )
            return serialize_response(False, error=f'Failed to preview delete: {e}')

    @pyqtSlot(int, result=str)
    @pyqtSlot(int, bool, result=str)
    @instrumented_slot
    def deleteSubjectNode(self, node_id: int, promote_children: bool = False) -> str:
        """
        Soft-delete a subject node, cascading by edges rather than by the
        legacy ``parent_id`` column.

        Two registered signatures on purpose. ``deleteSubjectNode(int)``
        predates issue #15 and is still called from
        ``src/web/js/import_export.js`` (replace-mode import), so it keeps
        working unchanged and means "delete the exclusive children too".
        ``deleteSubjectNode(int, bool)`` is the tree editor's confirmation
        modal passing decision 2's single global choice. QWebChannel
        publishes both arities plus the bare name and resolves by argument
        count, so JS may call either.

        The semantics live in ``HierarchyMixin.delete_subject_subtree``;
        this slot only unwraps them. Notably the delete no longer walks
        ``subject_nodes.parent_id``: that column has been legacy since
        m004, so an edge-only child was never found and was left orphaned
        — still active, still holding an edge from an archived parent, and
        therefore invisible to every read path.

        Args:
            node_id: ID of the node to delete
            promote_children: keep the node's direct children and move
                them to the top level instead of deleting them

        Returns:
            JSON response carrying the executed plan: ``batch_id``,
            ``archived``, ``detached``, ``promoted`` and
            ``entries_unscoped``.
        """
        if not self.user_db:
            return serialize_response(False, error='No user database connected')

        try:
            node = self.user_db.get_subject_node(node_id)
            if not node:
                return serialize_response(False, error='Subject node not found')

            result = self.user_db.delete_subject_subtree(
                node_id, promote_children=bool(promote_children)
            )

            return serialize_response(True, data={
                'id': node_id,
                'deleted': True,
                'batch_id': result['batch_id'],
                'promote_children': result['promote_children'],
                'archived': result['archived'],
                'detached': result['detached'],
                'promoted': result['promoted'],
                'entries_unscoped': result['entries_unscoped'],
            })

        except Exception as e:
            self._log_error(
                f'Error deleting subject node: {e}',
                {'node_id': node_id, 'promote_children': bool(promote_children)},
            )
            return serialize_response(False, error=f'Failed to delete node: {e}')

    # ------------------------------------------------------------------
    # Subject-tree import (issue #67)
    #
    # Import is a *merge* behind a preview, not an append. Both slots
    # read the file through ``_read_import_request`` and then call
    # ``plan_subject_import`` / ``apply_subject_import``, which share one
    # planner — the same arrangement #15 uses for subject delete, and for
    # the same reason: a preview that can disagree with the mutation is
    # worse than no preview, because the student acts on it.
    # ------------------------------------------------------------------

    def _read_import_request(self, hierarchy_json: str) -> Dict[str, Any]:
        """Parse an import file into ``{root_nodes, dimension_id, file_exam_name}``.

        Issue #61: the published import spec documents the top-level
        array as ``subjects``; ``exportSubjectHierarchy`` writes
        ``root_nodes``. ``root_nodes`` stays canonical so a round-trip of
        WIMI's own export is never reinterpreted, but a file written to
        the spec has to import too. Both slots below converge here, so
        the two spellings are still reconciled in exactly one place — the
        frontend reads whichever key the file used through
        ``api.getImportRootNodes`` and passes the file through untouched.

        Issue #103: the published format documents ``exam_context`` as an
        *object* (``{"name": ..., "description": ..., "source": {...}}``),
        so the name has to be dug out of it. Handing the whole dict on as
        ``file_exam_name`` made every guide-shaped file fail the
        string comparison in ``_import_preview_payload`` and render as
        ``[object Object]`` in the modal. A bare string is still accepted
        because files may spell it either way, and anything else (a list,
        a number, an object with no ``name``) degrades to ``None``, which
        is the "file does not say" case and shows no note.
        """
        # #984 T4.0: the reading is database.domains.subject_import's
        # pure read_import_request, so an assistant's import proposal reads
        # a file exactly as this slot does.
        from database.domains.subject_import import read_import_request
        return read_import_request(hierarchy_json)

    @staticmethod
    def _import_preview_payload(
        plan: Dict[str, Any],
        file_exam_name: Optional[str],
        limit: int = 50,
    ) -> Dict[str, Any]:
        """Trim a plan down to what a modal can render.

        The plan carries one record per file node — 2,211 of them for the
        outline that prompted this issue — and the execution script is of
        no use to the UI. Counts are whole; the lists are capped and each
        carries its own ``*_total`` so the modal can say "and 37 more"
        rather than implying the cap is the number.
        """
        def cap(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
            return items[:limit]

        return {
            'exam_context_id': plan['exam_context_id'],
            'exam_name': plan['exam_name'],
            'dimension_id': plan['dimension_id'],
            # Decision 2: a file naming an exam that already exists is a
            # re-import of it. The only import path targets the exam the
            # student already has open, so the merge is automatic — but
            # if the file names a *different* exam, saying so is cheap
            # and stops a file being merged into the wrong tree.
            'file_exam_name': file_exam_name,
            'file_exam_matches': (
                file_exam_name is None
                or str(file_exam_name).strip().lower()
                == str(plan['exam_name']).strip().lower()
            ),
            'file_node_count': plan['file_node_count'],
            'file_nodes_with_id': plan['file_nodes_with_id'],
            'file_uses_ids': plan['file_uses_ids'],
            'rename_blind': plan['rename_blind'],
            'empty_file': plan['empty_file'],
            'counts': plan['counts'],
            'entries_affected': plan['entries_affected'],
            'entry_contexts_cleared': plan['entry_contexts_cleared'],
            'added': cap(plan['added']),
            'added_total': len(plan['added']),
            'updated': cap(plan['updated']),
            'updated_total': len(plan['updated']),
            'renamed': cap(plan['renamed']),
            'renamed_total': len(plan['renamed']),
            'moved': cap(plan['moved']),
            'moved_total': len(plan['moved']),
            'removed': cap(plan['removed']),
            'removed_total': len(plan['removed']),
            'kept_in_use': cap(plan['kept_in_use']),
            'kept_in_use_total': len(plan['kept_in_use']),
            'kept_as_ancestor': cap(plan['kept_as_ancestor']),
            'kept_as_ancestor_total': len(plan['kept_as_ancestor']),
            # #1159: the file's level names the exam's list gains. Small
            # (one row per distinct name), so passed whole. A whole-exam
            # payload carries it once at the top; its axes have none.
            'levels': plan.get('levels'),
            # #1159 decision 3: every conflict, NOT capped. The student has
            # to answer each one before Import, so a capped list would leave
            # answers the modal cannot ask for; the modal pages the rows.
            'level_conflicts': plan.get('level_conflicts') or [],
            'errors': plan['errors'],
        }

    @classmethod
    def _whole_exam_preview_payload(
        cls,
        plan: Dict[str, Any],
        file_exam_name: Optional[str],
        limit: int = 50,
    ) -> Dict[str, Any]:
        """Trim a whole-exam plan down to what a modal can render (#241).

        Each axis is trimmed by :meth:`_import_preview_payload`, the same
        capping the single-tree preview uses, because the raw plan carries
        one record per file node **per axis** — the outline that prompted
        #67 has 2,211 of them, and a three-axis blueprint is three of those.
        #212 already notes the renderer will not scale to several trees as
        written; handing it three uncapped execution scripts would be worse.

        **There is deliberately no top-level ``coverage``.** Coverage rides
        on each axis and is never summed: the axes are overlapping
        partitions of one item pool, so a combined figure would be the
        rescaling #64 forbids. Its absence is asserted by a test rather than
        left to be noticed.
        """
        matches = (
            file_exam_name is None
            or str(file_exam_name).strip().lower()
            == str(plan['exam_name']).strip().lower()
        )
        return {
            'exam_context_id': plan['exam_context_id'],
            'exam_name': plan['exam_name'],
            'whole_exam': True,
            'file_exam_name': file_exam_name,
            'file_exam_matches': matches,
            'axis_count': plan['axis_count'],
            'declares_no_dimensions': plan['declares_no_dimensions'],
            'dimensionless_subject_count': plan['dimensionless_subject_count'],
            # #605 Wave 2: what the first-axis prompt lists, or None. Small
            # already (one row per top-level subject), so passed whole.
            'first_axis_offer': plan.get('first_axis_offer'),
            # #1159: merged once over every axis, because one list.
            'levels': plan.get('levels'),
            # #1159 decision 3: pooled over every axis, answered once; the
            # axes below carry none, so nothing is listed twice.
            'level_conflicts': plan.get('level_conflicts') or [],
            'counts': plan['counts'],
            'entries_affected': plan['entries_affected'],
            'dimensions_added': plan['dimensions_added'],
            'dimensions_updated': plan['dimensions_updated'],
            'dimensions_unchanged': plan['dimensions_unchanged'],
            'dimensions_removed': plan['dimensions_removed'],
            'dimensions_kept_in_use': plan['dimensions_kept_in_use'],
            'final_order': plan['final_order'],
            'axes': [
                dict(
                    cls._import_preview_payload(
                        axis['plan'], file_exam_name, limit
                    ),
                    name=axis['name'],
                    file_index=axis['file_index'],
                    import_id=axis['import_id'],
                    matched_by=axis['matched_by'],
                    action=axis['action'],
                    changes=axis['changes'],
                    declares_no_subjects=axis['declares_no_subjects'],
                    coverage=axis['coverage'],
                    level_conflicts=[],
                )
                for axis in plan['axes']
            ],
            'errors': plan['errors'],
            'warnings': plan['warnings'],
        }

    @pyqtSlot(int, str, result=str)
    @instrumented_slot
    def previewSubjectHierarchyImport(
        self, exam_context_id: int, hierarchy_json: str
    ) -> str:
        """What importing this file would do, without doing any of it.

        Read-only. Issue #67 decision 1: import is destructive and used
        to be silent about it, so the counts of what will be added,
        updated, renamed, removed and kept — and how many entries are
        affected — are shown first.

        Args:
            exam_context_id: ID of the exam context to import into
            hierarchy_json: the import file, verbatim

        Returns:
            JSON response with the trimmed plan
        """
        if not self.user_db:
            return serialize_response(False, error='No user database connected')

        try:
            request = self._read_import_request(hierarchy_json)
            config = self.user_db.get_exam_context_config(exam_context_id)
            if not config:
                return serialize_response(False, error='Exam context not found')

            if request['declares_dimensions']:
                plan = self.user_db.plan_whole_exam_import(
                    exam_context_id, request['dimensions']
                )
                return serialize_response(
                    True,
                    data=self._whole_exam_preview_payload(
                        plan, request['file_exam_name']
                    ),
                )

            plan = self.user_db.plan_subject_import(
                exam_context_id,
                request['root_nodes'],
                dimension_id=request['dimension_id'],
            )
            return serialize_response(True, data=self._import_preview_payload(
                plan, request['file_exam_name']
            ))

        except Exception as e:
            self._log_error(
                f'Error previewing hierarchy import: {e}',
                {
                    'exam_context_id': exam_context_id,
                    'hierarchy_json_len': len(hierarchy_json) if hierarchy_json else 0,
                },
            )
            return serialize_response(False, error=f'Failed to preview import: {e}')

    @pyqtSlot(int, str, result=str)
    @instrumented_slot
    def importSubjectHierarchy(self, exam_context_id: int, hierarchy_json: str) -> str:
        """
        Merge a subject hierarchy from JSON into an exam context.

        Re-importable: a file imported twice is a no-op the second time
        (issue #67). Matching is on each subject's optional ``id``, and
        by name-and-path where there is none. A subject the file no
        longer lists is removed **unless** entries are tagged to it, in
        which case it is kept and reported.

        Args:
            exam_context_id: ID of the exam context
            hierarchy_json: JSON string with hierarchy data

        Returns:
            JSON response with the import result — the same shape the
            preview returned, plus ``imported_count`` (unchanged from the
            pre-merge contract: file nodes applied) and ``warnings``.
        """
        return self._import_subject_hierarchy(exam_context_id, hierarchy_json)

    @pyqtSlot(int, str, str, result=str)
    @instrumented_slot
    def importSubjectHierarchyWithChoice(
        self, exam_context_id: int, hierarchy_json: str, choice_json: str
    ) -> str:
        """Import a whole-exam file and act on the first-axis answer (#605 Wave 2).

        ``importSubjectHierarchy`` with one more argument: the student's
        answer to *"Move your existing subjects into an axis?"*, asked when
        the file gives an exam its first axis while it already has subjects.
        ``choice_json`` is ``null`` / empty (nothing was asked),
        ``{"action": "aside"}`` or ``{"action": "move", "assignments":
        [{"subject_id": int, "axis": file_index | null}]}``.

        **The answer travels here and never inside the file.** A file must
        not be able to carry a student's answer, so ``_read_import_request``
        reads no such key and a choice written into the JSON is ignored --
        a test pins that. The two-argument slot is unchanged; this is a new
        name rather than a second arity because QWebChannel's arity
        resolution is the thing #15 had to document, not something to lean
        on twice.

        A choice on a single-tree file is refused: such a file never creates
        an axis, so there is nothing for it to answer.

        Since #1159 Wave 2 it delegates to ``importSubjectHierarchyWithAnswers``
        with the choice as ``existing_subjects`` and no level answers, so a
        file whose re-import raises level conflicts is refused here.
        """
        try:
            choice = json.loads(choice_json) if choice_json else None
        except (TypeError, ValueError):
            return serialize_response(
                False, error='Nothing was saved. The choice about your '
                             'existing subjects could not be read.')
        return self.importSubjectHierarchyWithAnswers(
            exam_context_id, hierarchy_json,
            json.dumps({'existing_subjects': choice}))

    @pyqtSlot(int, str, str, result=str)
    @instrumented_slot
    def importSubjectHierarchyWithAnswers(
        self, exam_context_id: int, hierarchy_json: str, answers_json: str
    ) -> str:
        """Import a file with every answer its preview asked for (#1159 Wave 2).

        ``answers_json`` is ``{"existing_subjects": <the first-axis answer,
        as importSubjectHierarchyWithChoice takes it, or null>,
        "level_conflicts": {subject_id: "keep" | "file"}}``. The second
        answers the plan's ``level_conflicts``: subjects whose level the file
        only implies by position and which differs from the level they have
        (owner, #1159 decision 3: raised as a conflict, never settled
        silently). An unanswered conflict refuses the import with nothing
        written.

        **The answers travel here and never inside the file**, #605 Wave 2's
        rule: ``_read_import_request`` reads no such key, so answers written
        into the JSON are ignored. A new name rather than a new arity of
        ``importSubjectHierarchyWithChoice``, for #15's reason.
        """
        unreadable = ('Nothing was saved. The answers to this import\'s '
                      'questions could not be read.')
        try:
            answers = json.loads(answers_json) if answers_json else {}
        except (TypeError, ValueError):
            return serialize_response(False, error=unreadable)
        if answers is None:
            answers = {}
        if not isinstance(answers, dict):
            return serialize_response(False, error=unreadable)
        choice = answers.get('existing_subjects')
        if choice is not None and not isinstance(choice, dict):
            return serialize_response(
                False, error='Nothing was saved. The choice about your '
                             'existing subjects could not be read.')
        levels = answers.get('level_conflicts')
        if levels is not None and not isinstance(levels, dict):
            return serialize_response(
                False, error='Nothing was saved. The answers about subjects\' '
                             'levels could not be read.')
        return self._import_subject_hierarchy(
            exam_context_id, hierarchy_json, existing_subjects=choice,
            level_resolutions=levels)

    def _import_subject_hierarchy(
        self,
        exam_context_id: int,
        hierarchy_json: str,
        existing_subjects: Optional[Dict[str, Any]] = None,
        level_resolutions: Optional[Dict[str, Any]] = None,
    ) -> str:
        """The shared body of the import slots. ``existing_subjects`` and
        ``level_resolutions`` only ever come from
        ``importSubjectHierarchyWithAnswers``' own argument, never the file."""
        if not self.user_db:
            return serialize_response(False, error='No user database connected')

        try:
            request = self._read_import_request(hierarchy_json)
            config = self.user_db.get_exam_context_config(exam_context_id)
            if not config:
                return serialize_response(False, error='Exam context not found')

            if request['declares_dimensions']:
                result = self.user_db.apply_whole_exam_import(
                    exam_context_id, request['dimensions'],
                    existing_subjects=existing_subjects,
                    level_resolutions=level_resolutions,
                )
                payload = self._whole_exam_preview_payload(
                    result, request['file_exam_name']
                )
                payload.update({
                    'imported_count': result['imported_count'],
                    'created_dimension_ids': result['created_dimension_ids'],
                    'updated_dimension_ids': result['updated_dimension_ids'],
                    'removed_dimension_ids': result['removed_dimension_ids'],
                    'dimension_delete_batch_ids':
                        result['dimension_delete_batch_ids'],
                    'created_ids': result['created_ids'],
                    'updated_ids': result['updated_ids'],
                    'removed_ids': result['removed_ids'],
                    'delete_batch_ids': result['delete_batch_ids'],
                    'axis_results': result['axis_results'],
                    'warnings': result['warnings'],
                    'moved_existing': result.get('moved_existing'),
                    'levels_added': result.get('levels_added', []),
                })
                return serialize_response(True, data=payload)

            if existing_subjects is not None:
                return serialize_response(
                    False, error='Nothing was saved. This file describes one '
                                 'tree, so it cannot give the exam its first '
                                 'axis and there is no choice to make about '
                                 'existing subjects.')

            result = self.user_db.apply_subject_import(
                exam_context_id,
                request['root_nodes'],
                dimension_id=request['dimension_id'],
                level_resolutions=level_resolutions,
            )

            payload = self._import_preview_payload(
                result, request['file_exam_name']
            )
            payload.update({
                'imported_count': result['imported_count'],
                'created_ids': result['created_ids'],
                'updated_ids': result['updated_ids'],
                'removed_ids': result['removed_ids'],
                'delete_batch_ids': result['delete_batch_ids'],
                'warnings': result['warnings'],
                'levels_added': result.get('levels_added', []),
            })
            return serialize_response(True, data=payload)

        except Exception as e:
            self._log_error(
                f'Error importing hierarchy: {e}',
                {
                    'exam_context_id': exam_context_id,
                    'hierarchy_json_len': len(hierarchy_json) if hierarchy_json else 0,
                },
            )
            return serialize_response(False, error=f'Failed to import: {e}')

    @pyqtSlot(int, result=str)
    @instrumented_slot
    def exportSubjectHierarchy(self, exam_context_id: int) -> str:
        """
        Export subject hierarchy as JSON.

        Args:
            exam_context_id: ID of the exam context

        Returns:
            JSON response with hierarchy data
        """
        return self.getSubjectHierarchy(exam_context_id)
