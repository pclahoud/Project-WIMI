"""WIMI Multi-dimensional analysis database operations."""

import json
import uuid
import logging
from typing import Optional, List, Dict, Any, Tuple
from datetime import datetime, date, timedelta
from ..base_db import DatabaseIntegrityError
from ..exceptions import ValidationError
from app_logging import ErrorCategory

logger = logging.getLogger('wimi.graph')


class DimensionsMixin:
    """Mixin providing multi-dimensional analysis database operations."""

    def create_dimension(
        self,
        exam_id: int,
        name: str,
        display_order: int,
        is_required: bool = True,
        allow_multiple: bool = False,
        description: Optional[str] = None
    ) -> int:
        """
        Create a new dimension for an exam.

        Dimensions are independent categories for classifying questions in
        multi-dimensional exams (e.g., Site of Care, Physician Task, System).

        Args:
            exam_id (int): ID of the exam context (from exam_contexts table)
            name (str): Dimension name (e.g., "Site of Care")
            display_order (int): UI ordering (1, 2, 3, ...)
            is_required (bool): Must tag in this dimension? Default True
            allow_multiple (bool): Allow multiple selections? Default False
            description (str, optional): Help text for users

        Returns:
            int: dimension_id of the created dimension

        Raises:
            sqlite3.IntegrityError: If dimension name or display_order already
                                    exists for this exam
            sqlite3.IntegrityError: If exam_id does not exist

        Example:
            >>> dimension_id = db.create_dimension(
            ...     exam_id=5,
            ...     name="Site of Care",
            ...     display_order=1,
            ...     is_required=True,
            ...     description="Where the patient encounter occurs"
            ... )
            >>> print(dimension_id)
            1
        """
        with self.transaction():
            cursor = self.execute("""
                INSERT INTO exam_dimensions (
                    exam_id, name, display_order, is_required, allow_multiple, description
                ) VALUES (?, ?, ?, ?, ?, ?)
            """, (exam_id, name, display_order, int(is_required), int(allow_multiple), description))

        dimension_id = cursor.lastrowid

        if hasattr(self, 'error_logger') and self.error_logger:
            self.error_logger.debug(
                f"Created dimension '{name}' (ID: {dimension_id}) for exam {exam_id}",
                category=ErrorCategory.DATABASE
            )

        return dimension_id

    def get_exam_dimensions(self, exam_id: int) -> List[Dict[str, Any]]:
        """
        Get all dimensions for an exam, ordered by display_order.

        Args:
            exam_id (int): ID of the exam context

        Returns:
            list: List of dimension dicts with keys:
                  - id, exam_id, name, display_order, is_required,
                    allow_multiple, description, created_at

        Example:
            >>> dimensions = db.get_exam_dimensions(exam_id=5)
            >>> for dim in dimensions:
            ...     print(f"{dim['display_order']}. {dim['name']}")
            1. Site of Care
            2. Physician Task
            3. System
        """
        cursor = self.conn.execute("""
            SELECT id, exam_id, name, display_order, is_required,
                   allow_multiple, description, created_at, import_id
            FROM exam_dimensions
            WHERE exam_id = ? AND status = 'active'
            ORDER BY display_order ASC
        """, (exam_id,))

        columns = [desc[0] for desc in cursor.description]
        rows = cursor.fetchall()

        return [dict(zip(columns, row)) for row in rows]

    def get_dimension(self, dimension_id: int) -> Optional[Dict[str, Any]]:
        """
        Get a single dimension by ID.

        Args:
            dimension_id (int): ID of the dimension

        Returns:
            dict or None: Dimension dict with all fields, or None if not found

        Example:
            >>> dim = db.get_dimension(dimension_id=1)
            >>> if dim:
            ...     print(f"Dimension: {dim['name']}")
            Dimension: Site of Care
        """
        cursor = self.conn.execute("""
            SELECT id, exam_id, name, display_order, is_required,
                   allow_multiple, description, created_at, import_id
            FROM exam_dimensions
            WHERE id = ? AND status = 'active'
        """, (dimension_id,))

        row = cursor.fetchone()
        if row:
            columns = [desc[0] for desc in cursor.description]
            return dict(zip(columns, row))
        return None

    def update_dimension(
        self,
        dimension_id: int,
        name: Optional[str] = None,
        display_order: Optional[int] = None,
        is_required: Optional[bool] = None,
        allow_multiple: Optional[bool] = None,
        description: Optional[str] = None
    ) -> int:
        """
        Update dimension properties. Only updates provided fields.

        Args:
            dimension_id (int): ID of dimension to update
            name (str, optional): New name
            display_order (int, optional): New display order
            is_required (bool, optional): New is_required value
            allow_multiple (bool, optional): New allow_multiple value
            description (str, optional): New description

        Returns:
            int: Number of rows affected (1 if success, 0 if not found)

        Raises:
            sqlite3.IntegrityError: If new name or display_order conflicts
                                    with existing dimension in same exam

        Example:
            >>> rows = db.update_dimension(
            ...     dimension_id=1,
            ...     name="Clinical Setting",
            ...     description="Updated help text"
            ... )
            >>> print(f"Updated {rows} row(s)")
            Updated 1 row(s)
        """
        updates = []
        params = []

        if name is not None:
            updates.append("name = ?")
            params.append(name)
        if display_order is not None:
            updates.append("display_order = ?")
            params.append(display_order)
        if is_required is not None:
            updates.append("is_required = ?")
            params.append(int(is_required))
        if allow_multiple is not None:
            updates.append("allow_multiple = ?")
            params.append(int(allow_multiple))
        if description is not None:
            updates.append("description = ?")
            params.append(description)

        if not updates:
            return 0

        params.append(dimension_id)
        with self.transaction():
            cursor = self.execute(f"""
                UPDATE exam_dimensions
                SET {', '.join(updates)}
                WHERE id = ?
            """, tuple(params))

        return cursor.rowcount

    def reorder_dimensions(self, exam_id: int, dimension_ids: List[int]) -> int:
        """Assign ``display_order`` 1..N to an exam's dimensions, atomically.

        **Why this is not a loop of `update_dimension` calls (#211).**
        ``exam_dimensions`` carries ``UNIQUE(exam_id, display_order)``, and
        SQLite checks a UNIQUE index **per row, as the statement runs** -- it
        has no deferred constraints. So assigning 1, 2, 3 one row at a time
        collides the moment a dimension moves into a slot another dimension
        still holds, and a single ``UPDATE ... CASE`` collides the same way
        for the same reason. Moving the third dimension to the top of three
        fails on the first write.

        The fix is two passes. Every row for this exam is first shifted into a
        range nothing can occupy, then given its final order. The shift
        preserves uniqueness (it is the same offset for every row), and the
        offset is computed from the data rather than assumed, because a
        previous crash could in principle have left a negative order behind.

        **Every dimension of the exam must be listed.** A partial list would
        leave unlisted rows in the 1..N range this is about to assign into,
        which is the collision again by another route. The caller gets a
        ``ValueError`` naming the difference rather than an ``IntegrityError``
        from three frames down.

        Args:
            exam_id: the exam whose dimensions are being reordered.
            dimension_ids: every dimension id of that exam, in the new order.

        Returns:
            int: the number of dimensions reordered.

        Raises:
            ValueError: if ``dimension_ids`` is not exactly the exam's
                dimensions, or contains a duplicate.
        """
        if len(set(dimension_ids)) != len(dimension_ids):
            raise ValueError(
                'reorder_dimensions was given the same dimension twice: '
                f'{dimension_ids}'
            )

        with self.transaction():
            rows = self.fetchall(
                'SELECT id, display_order FROM exam_dimensions '
                "WHERE exam_id = ? AND status = 'active'",
                (exam_id,)
            )
            existing = {row['id'] for row in rows}
            requested = set(dimension_ids)

            if requested != existing:
                missing = sorted(existing - requested)
                foreign = sorted(requested - existing)
                raise ValueError(
                    f'reorder_dimensions must be given every dimension of exam '
                    f'{exam_id} and no others. Not listed: {missing or "none"}; '
                    f'not in this exam: {foreign or "none"}. A partial reorder '
                    f'would collide with UNIQUE(exam_id, display_order).'
                )

            if not dimension_ids:
                return 0

            # Park every active row strictly below 1, where no target can
            # reach it, keeping the rows distinct by shifting them all by one
            # offset.
            #
            # Two things have to be avoided, not one. The 1..N range being
            # assigned into is the obvious one, and `highest + 1` handles it.
            # The other is the **archived** rows (#210): archiving parks a
            # dimension at `display_order = -id`, those rows keep their slot
            # in the same UNIQUE index, and they are deliberately not in
            # `rows` because this reorder is scoped to the active set. Parking
            # purely by `highest + 1` put an active row on -1 and collided
            # with an archived one sitting there.
            #
            # So the floor comes from every row of the exam, archived
            # included, and the parked range starts below it. `min(lowest, 1)`
            # keeps the guarantee when nothing is archived and the orders are
            # gapped upwards, where the lowest is itself above the target
            # range.
            highest = max((row['display_order'] or 0) for row in rows)
            lowest = self.fetchone(
                '-- includes-archived (#210): the floor must account for '
                'parked rows\n'
                'SELECT MIN(display_order) AS lo FROM exam_dimensions '
                'WHERE exam_id = ?', (exam_id,)
            )['lo']
            offset = highest - min(lowest if lowest is not None else 1, 1) + 1
            self.execute(
                'UPDATE exam_dimensions SET display_order = display_order - ? '
                "WHERE exam_id = ? AND status = 'active'",
                (offset, exam_id)
            )

            for new_order, dimension_id in enumerate(dimension_ids, start=1):
                self.execute(
                    'UPDATE exam_dimensions SET display_order = ? WHERE id = ?',
                    (new_order, dimension_id)
                )

        return len(dimension_ids)

    def get_dimension_delete_preview(self, dimension_id: int) -> Dict[str, Any]:
        """What archiving this dimension would take with it (#210).

        The student is told the subject count **before** it happens, which the
        hard delete never did. Same shape as
        ``get_subject_delete_preview``: the preview and the mutation are
        derived from the same query, so they cannot disagree.

        Returns ``{dimension_id, dimension_name, root_node_ids,
        subject_count, entry_count}``. ``subject_count`` is every active
        subject in the dimension, not only the roots, because that is the
        number the student cares about.

        **``dimension_name`` is the name the student chose, even once the row
        is archived (#244).** Archiving parks the name to free
        ``UNIQUE(exam_id, name)``, so the row itself no longer spells it; the
        journal recorded it before the parking write, and this read prefers
        the journal for an archived row. Without that, the one caller that
        looks at an archived dimension -- the ``already_archived`` short
        circuit below -- would report the parked spelling as its name.
        """
        dimension = self.fetchone(
            "SELECT d.id AS id, "
            "       COALESCE(b.dimension_name, d.name) AS name, "
            "       d.exam_id AS exam_id, d.status AS status "
            "FROM exam_dimensions d "
            "LEFT JOIN dimension_delete_batches b ON b.id = d.archived_batch_id "
            "WHERE d.id = ?",
            (dimension_id,),
        )
        if dimension is None:
            raise ValidationError(f"Dimension {dimension_id} not found")

        subjects = self.fetchall(
            "SELECT id FROM subject_nodes "
            "WHERE dimension_id = ? AND status = 'active'",
            (dimension_id,),
        )
        subject_ids = [row['id'] for row in subjects]

        entry_count = 0
        if subject_ids:
            placeholders = ','.join('?' * len(subject_ids))
            entry_count = self.fetchone(
                "SELECT COUNT(DISTINCT question_entry_id) AS n "
                f"FROM entry_subject_mappings WHERE subject_node_id IN ({placeholders})",
                tuple(subject_ids),
            )['n']

        return {
            'dimension_id': dimension_id,
            'dimension_name': dimension['name'],
            'already_archived': dimension['status'] != 'active',
            'root_node_ids': self._dimension_root_node_ids(dimension_id),
            'subject_count': len(subject_ids),
            'entry_count': entry_count,
        }

    def _dimension_root_node_ids(self, dimension_id: int) -> List[int]:
        """Active subjects in this dimension with no active parent inside it.

        The cascade starts from these. "No incoming edge from an active node
        **in the same dimension**" rather than "no incoming edge at all",
        because a subject whose only parent lives in another dimension is a
        root as far as this dimension is concerned and would otherwise be
        skipped -- leaving exactly the orphan this issue is about.
        """
        rows = self.fetchall(
            """
            SELECT sn.id
            FROM subject_nodes sn
            WHERE sn.dimension_id = ?
              AND sn.status = 'active'
              AND NOT EXISTS (
                  SELECT 1
                  FROM subject_edges se
                  JOIN subject_nodes parent ON parent.id = se.parent_id
                  WHERE se.child_id = sn.id
                    AND parent.status = 'active'
                    AND parent.dimension_id = sn.dimension_id
              )
            ORDER BY sn.id
            """,
            (dimension_id,),
        )
        return [row['id'] for row in rows]

    def get_subjects_outside_any_axis(
        self, exam_context_id: int
    ) -> List[Dict[str, Any]]:
        """Active subjects on a dimensioned exam that are in no axis (#605).

        These exist, they carry the student's entries, and **nothing in WIMI
        renders them**: the dimensioned tree filters on ``dimension_id`` and
        the plain tree is never drawn once an exam has an axis. So a student
        who adds their first axis to an exam that already had subjects
        watches their whole tree vanish, with no warning and nothing to click.
        That is the live half of #605, and this is the read that ends it.

        **Roots only.** Moving a root moves its subtree (see
        :meth:`move_subjects_into_axis`), so a flat list of every orphan
        would offer the student the same operation dozens of times and
        obscure the shape of what is stranded. "Root" here means *no active
        parent that is also outside every axis* -- the mirror of
        :meth:`_dimension_root_node_ids`, and chosen for the same reason:
        anchoring on "no parent at all" would skip a subject whose only
        parent has already been moved into an axis, which is precisely the
        half-moved state a student can reach.

        ``subtree_count`` is what the panel shows beside each row, because
        "Cardiovascular System" alone does not tell a student that 340
        subjects travel with it.

        Returns ``[]`` for an exam with no active dimensions. A dimensionless
        exam has no axes to be outside of, and every subject there is drawn
        by the plain path already -- reporting them would turn a healthy
        exam's panel on for no reason.
        """
        active_axes = self.fetchone(
            "SELECT COUNT(*) AS n FROM exam_dimensions "
            "WHERE exam_id = ? AND status = 'active'",
            (exam_context_id,),
        )
        if not active_axes or not active_axes['n']:
            return []

        rows, subtrees, groups = self._stranded_groups(exam_context_id)
        members: Dict[int, List[Any]] = {}
        for row in rows:
            members.setdefault(groups[row['id']], []).append(row)

        listing = []
        linked_axes_by_group: Dict[int, List[Dict[str, Any]]] = {}
        for row in rows:
            group = groups[row['id']]
            if group not in linked_axes_by_group:
                nodes = sorted({n for m in members[group]
                                for n in subtrees[m['id']]})
                seen: Dict[int, str] = {}
                for link in self._axis_links_of_subjects(nodes):
                    seen.setdefault(link['axis_id'], link['axis_name'])
                linked_axes_by_group[group] = [
                    {'axis_id': a, 'name': n} for a, n in seen.items()]
            listing.append({
                'subject_id': row['id'],
                'name': row['name'],
                'level_type': row['level_type'],
                'subtree_count': len(subtrees[row['id']]),
                'group': group,
                'moves_with': [
                    {'subject_id': m['id'], 'name': m['name']}
                    for m in members[group] if m['id'] != row['id']],
                'linked_axes': linked_axes_by_group[group],
            })
        return listing

    def _stranded_groups(self, exam_context_id: int):
        """Top-level subjects outside every axis, their subtrees and their groups.

        ``(rows, subtrees, groups)``: ``rows`` in display order, ``subtrees``
        root id -> :meth:`_subtree_outside_any_axis`, and ``groups`` root id
        -> :meth:`_first_axis_groups`. One read for the panel's listing, the
        panel's move (#903), the first-axis prompt and its move (#605), so
        "which roots share a subject" has one answer everywhere.
        """
        rows = self._roots_outside_any_axis(exam_context_id)
        subtrees = {row['id']: self._subtree_outside_any_axis(row['id'])
                    for row in rows}
        return rows, subtrees, self._first_axis_groups(subtrees)

    def _axis_links_of_subjects(self, nodes: List[int]) -> List[Dict[str, Any]]:
        """Edges joining a subject in ``nodes`` to an active subject in an axis.

        Each is ``{inside_name, other_name, axis_id, axis_name}``. ``nodes``
        are subjects outside every axis, so moving them into any axis but
        ``axis_id`` would turn that edge into one crossing two axes -- a
        Non-Goal (#903). Both directions count: a parent already in an axis
        binds its child just as a child already in one binds its parent.
        """
        if not nodes:
            return []
        marks = ", ".join("?" for _ in nodes)
        return [dict(row) for row in self.fetchall(
            f"""
            SELECT inside.name AS inside_name, other.name AS other_name,
                   d.id AS axis_id, d.name AS axis_name
            FROM subject_edges se
            JOIN subject_nodes inside
              ON inside.id = se.parent_id
            JOIN subject_nodes other
              ON other.id = se.child_id
            JOIN exam_dimensions d
              ON d.id = other.dimension_id AND d.status = 'active'
            WHERE se.parent_id IN ({marks})
              AND other.status = 'active'
            UNION ALL
            SELECT inside.name AS inside_name, other.name AS other_name,
                   d.id AS axis_id, d.name AS axis_name
            FROM subject_edges se
            JOIN subject_nodes inside
              ON inside.id = se.child_id
            JOIN subject_nodes other
              ON other.id = se.parent_id
            JOIN exam_dimensions d
              ON d.id = other.dimension_id AND d.status = 'active'
            WHERE se.child_id IN ({marks})
              AND other.status = 'active'
            ORDER BY axis_id, inside_name, other_name
            """,
            (*nodes, *nodes),
        )]

    @staticmethod
    def _shared_subjects_split(
        roots: List[int], groups: Dict[int, int], chosen: Dict[int, Any]
    ) -> Optional[Tuple[int, int]]:
        """The first two roots, in ``roots`` order, that share a subject but
        were given different axes, or ``None`` (#605 decision 6, #903).

        ``chosen`` maps a root to its axis id (``None`` for "kept outside").
        """
        first_in_group: Dict[int, int] = {}
        for root in roots:
            group = groups[root]
            other = first_in_group.setdefault(group, root)
            if other != root and chosen[other] != chosen[root]:
                return other, root
        return None

    @staticmethod
    def _import_id_clash_sentence(subject_name: str, axis_name: str) -> str:
        """The refusal for an ``import_id`` collision in the target axis (#904)."""
        return (f'"{subject_name}" cannot move into "{axis_name}": a subject '
                f"there already carries the same import id.")

    def _roots_outside_any_axis(self, exam_context_id: int) -> List[Any]:
        """Top-level subjects in no axis, whether or not the exam has an axis yet.

        Split out of :meth:`get_subjects_outside_any_axis` for #605's first-
        axis prompt, which has to ask about these subjects *before* the first
        axis exists -- the moment that read deliberately answers ``[]``. "Top
        level" is the same rule as there: no active parent that is also
        outside every axis.
        """
        exam = self.fetchone(
            "SELECT exam_name FROM exam_contexts WHERE id = ?",
            (exam_context_id,),
        )
        if not exam:
            return []

        return self.fetchall(
            """
            SELECT sn.id, sn.name, sn.level_type
            FROM subject_nodes sn
            WHERE sn.exam_context = ?
              AND sn.dimension_id IS NULL
              AND sn.status = 'active'
              AND NOT EXISTS (
                  SELECT 1
                  FROM subject_edges se
                  JOIN subject_nodes parent ON parent.id = se.parent_id
                  WHERE se.child_id = sn.id
                    AND parent.status = 'active'
                    AND parent.dimension_id IS NULL
              )
            ORDER BY sn.sort_order, sn.name
            """,
            (exam['exam_name'],),
        )

    @staticmethod
    def _first_axis_groups(subtrees: Dict[int, List[int]]) -> Dict[int, int]:
        """Union-find over shared descendants: root id -> group id (#605, decision 6).

        Two top-level subjects that share a subject anywhere beneath them must
        go into the same axis, or the shared subject sits in one axis under a
        parent in another -- a cross-dimensional edge, which is a Non-Goal.
        The group id is the smallest root id in the group, so it is stable
        across reads and means nothing else.
        """
        parent = {root: root for root in subtrees}

        def find(x: int) -> int:
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        owner: Dict[int, int] = {}
        for root, nodes in subtrees.items():
            for node in nodes:
                if node in owner:
                    a, b = find(owner[node]), find(root)
                    if a != b:
                        parent[max(a, b)] = min(a, b)
                else:
                    owner[node] = root
        return {root: find(root) for root in subtrees}

    def get_existing_subjects_for_first_axis(
        self,
        exam_context_id: int,
        *,
        incoming_import_ids_by_axis: Optional[Dict[Any, Any]] = None,
        incoming_names_by_axis: Optional[Dict[Any, Any]] = None,
    ) -> Dict[str, Any]:
        """What the first-axis prompt lists (#605).

        Asked before the save that creates an exam's first axis, so unlike the
        panel's read this answers on an exam with no axes -- that is the only
        time it is asked. The panel's own read still returns ``[]`` there.

        ``subject_count`` is **distinct**: a subject shared by two top-level
        subjects is in both subtrees, so summing ``subtree_count`` would count
        it twice. ``group`` links top-level subjects that share a descendant
        (decision 6); a group of one is a subject on its own.

        For a whole-exam import (#605 Wave 2) the caller passes what the file
        declares per axis, keyed however it keys its axes:
        ``import_id_clash_axes`` lists the axes where a subject in this
        subtree carries an ``import_id`` the file already holds (decision 7:
        that copy cannot move there), and ``name_clash_axes`` the axes whose
        file subjects include this subject's name (decision 8: it moves
        anyway, with a note).
        """
        active = self.fetchone(
            "SELECT COUNT(*) AS n FROM exam_dimensions "
            "WHERE exam_id = ? AND status = 'active'",
            (exam_context_id,),
        )
        rows, subtrees, groups = self._stranded_groups(exam_context_id)

        import_ids: Dict[int, set] = {}
        if incoming_import_ids_by_axis:
            every = sorted({n for nodes in subtrees.values() for n in nodes})
            if every:
                marks = ", ".join("?" for _ in every)
                held = {
                    r['id']: r['import_id'] for r in self.fetchall(
                        f"SELECT id, import_id FROM subject_nodes "
                        f"WHERE id IN ({marks}) AND import_id IS NOT NULL",
                        tuple(every))
                }
                for root, nodes in subtrees.items():
                    import_ids[root] = {held[n] for n in nodes if n in held}

        roots = []
        for row in rows:
            root = row['id']
            entry = {
                'subject_id': root,
                'name': row['name'],
                'level_type': row['level_type'],
                'subtree_count': len(subtrees[root]),
                'group': groups[root],
            }
            if incoming_import_ids_by_axis is not None:
                mine = import_ids.get(root, set())
                entry['import_id_clash_axes'] = [
                    axis for axis, ids in incoming_import_ids_by_axis.items()
                    if mine & set(ids or ())]
            if incoming_names_by_axis is not None:
                name = (row['name'] or '').strip().casefold()
                entry['name_clash_axes'] = [
                    axis for axis, names in incoming_names_by_axis.items()
                    if name in {(n or '').strip().casefold() for n in names or ()}]
            roots.append(entry)

        distinct = {n for nodes in subtrees.values() for n in nodes}
        return {
            'has_active_axis': bool(active and active['n']),
            'subject_count': len(distinct),
            'roots': roots,
        }

    def _move_existing_into_new_axes(
        self,
        exam_id: int,
        assignments: List[Dict[str, Any]],
        default_axis_id: int,
        *,
        allow_outside: bool = False,
    ) -> Dict[str, Any]:
        """Move an exam's top-level subjects outside every axis into its new axes (#605).

        Called inside the caller's transaction -- ``save_exam_edit`` for the
        wizard, the whole-exam import's apply in Wave 2 -- so a refusal here
        rolls back the axes the same save created. A second call after the
        save would let the page report success over half the work (#874,
        #240).

        ``assignments`` is ``[{"subject_id": int, "axis_id": int}]``, already
        resolved to dimension ids by the caller. The roots are worked out
        here, on the server, inside the transaction: a stale dialog is
        refused, never trusted.

        Every refusal is a ``ValidationError`` whose sentence starts *"Nothing
        was saved."*:

        * a subject listed twice;
        * a listed subject that is no longer a top-level subject outside every
          axis (moved, archived or re-parented since the dialog was drawn);
        * an axis that is not an active axis of this exam;
        * two top-level subjects that share a descendant going to different
          axes (decision 6), naming both;
        * a move that would collide on ``import_id`` in the target axis
          (m020's partial unique index), naming the subject and the axis --
          a sentence instead of the ``IntegrityError`` #904 shows today.

        A top-level subject the caller did not list (created after the dialog
        was drawn) goes to ``default_axis_id``, which is what its row would
        have defaulted to.

        ``move_subjects_into_axis`` RETURNS ``success=False`` rather than
        raising, so its refusals are turned into a ``ValidationError`` here;
        otherwise a refused move would commit the new axis without it.

        ``allow_outside`` is the whole-exam import's (#605 Wave 2, decision
        7): an assignment whose ``axis_id`` is ``None`` keeps that subject
        outside the axes. It is accepted **only** when the subject collides
        on ``import_id`` in every active axis -- the file already holds a
        copy of it everywhere it could go -- and a subject kept outside may
        not share a descendant with one that moves (decision 6 again: the
        shared subject would end up in an axis under a parent in none). The
        wizard never passes it, so there ``None`` is refused like any other
        unreadable axis.
        """
        def refuse(sentence: str):
            raise ValidationError(f"Nothing was saved. {sentence}")

        axis_rows = self.fetchall(
            "SELECT id, name FROM exam_dimensions "
            "WHERE exam_id = ? AND status = 'active' ORDER BY display_order",
            (exam_id,))
        axes = {r['id']: r['name'] for r in axis_rows}
        axis_order = [r['id'] for r in axis_rows]
        if default_axis_id not in axes:
            refuse("The axis your existing subjects were to move into is "
                   "not part of this exam.")

        root_rows, subtrees, groups = self._stranded_groups(exam_id)
        names = {r['id']: r['name'] for r in root_rows}

        chosen: Dict[int, int] = {}
        for item in assignments or []:
            try:
                subject_id = int(item.get('subject_id'))
                raw_axis = item.get('axis_id')
                axis_id = (None if raw_axis is None and allow_outside
                           else int(raw_axis))
            except (TypeError, ValueError, AttributeError):
                refuse("A subject's choice of axis could not be read.")
            if subject_id in chosen:
                refuse("A subject was listed twice.")
            if subject_id not in names:
                refuse("One of the subjects listed is no longer a top-level "
                       "subject outside every axis. Reload and try again.")
            if axis_id is not None and axis_id not in axes:
                refuse("A subject was assigned to an axis that is not part "
                       "of this exam.")
            chosen[subject_id] = axis_id
        for root in names:
            chosen.setdefault(root, default_axis_id)

        # Display order, so the sentence is stable.
        split = self._shared_subjects_split(list(names), groups, chosen)
        if split:
            other, root = split
            if chosen[other] is None or chosen[root] is None:
                kept = names[other] if chosen[other] is None else names[root]
                refuse(f'"{names[other]}" and "{names[root]}" share '
                       f'subjects, so "{kept}" cannot stay outside '
                       f"the axes while the other moves.")
            refuse(f'"{names[other]}" and "{names[root]}" share '
                   f"subjects, so they must go into the same axis.")

        exam = self.fetchone(
            "SELECT exam_name FROM exam_contexts WHERE id = ?", (exam_id,))
        for root in names:
            nodes = subtrees[root]
            if not nodes:
                continue
            if chosen[root] is None:
                free = [a for a in axis_order
                        if not self._import_id_clash_in_axis(
                            nodes, a, exam['exam_name'])]
                if free:
                    refuse(f'"{names[root]}" can move into "{axes[free[0]]}", '
                           f"so it cannot be kept outside the axes.")
                continue
            clash = self._import_id_clash_in_axis(
                nodes, chosen[root], exam['exam_name'])
            if clash:
                refuse(self._import_id_clash_sentence(
                    clash, axes[chosen[root]]))

        by_axis: List[Dict[str, Any]] = []
        moved = 0
        for axis_id in [a for a in axis_order if a in set(chosen.values())]:
            roots = [r for r in names if chosen[r] == axis_id]
            result = self.move_subjects_into_axis(roots, axis_id)
            if not result.get('success'):
                refuse(result.get('error') or "Your existing subjects could "
                       "not be moved.")
            moved += result.get('moved', 0)
            by_axis.append({'axis_id': axis_id, 'name': axes[axis_id],
                            'moved': result.get('moved', 0)})
        result: Dict[str, Any] = {'moved': moved, 'by_axis': by_axis}
        if allow_outside:
            result['kept_outside'] = [
                {'subject_id': r, 'name': names[r]}
                for r in names if chosen[r] is None]
        return result

    def _import_id_clash_in_axis(
        self, nodes: List[int], axis_id: int, exam_name: str
    ) -> Optional[str]:
        """The name of a subject in ``nodes`` whose ``import_id`` an active
        subject of ``axis_id`` already holds, or ``None``.

        m020's partial unique index is per exam context and dimension over
        active rows, so this is exactly the collision a move into that axis
        would hit -- asked first so the refusal is a sentence (#904).
        """
        if not nodes:
            return None
        marks = ", ".join("?" for _ in nodes)
        clash = self.fetchone(
            f"""
            SELECT moving.name AS name
            FROM subject_nodes moving
            JOIN subject_nodes held
              ON held.import_id = moving.import_id
             AND held.exam_context = moving.exam_context
             AND held.dimension_id = ?
             AND held.status = 'active'
            WHERE moving.id IN ({marks})
              AND moving.import_id IS NOT NULL
              AND moving.exam_context = ?
            LIMIT 1
            """,
            (axis_id, *nodes, exam_name),
        )
        return clash['name'] if clash else None

    def _subtree_outside_any_axis(self, root_id: int) -> List[int]:
        """``root_id`` and every active descendant still in no axis.

        UNION, not UNION ALL: a subject reachable by two paths inside the
        same subtree would otherwise be visited twice and, worse, a data
        cycle would recurse forever. The same choice ``get_subject_deep_dive``
        makes, for the same reason.

        The walk stops at a descendant that is already in an axis. That is
        not a tidiness check -- continuing would drag a subject back OUT of
        the axis somebody deliberately put it in.
        """
        rows = self.fetchall(
            """
            WITH RECURSIVE outside(id) AS (
                SELECT id FROM subject_nodes
                 WHERE id = ? AND status = 'active' AND dimension_id IS NULL
                UNION
                SELECT child.id
                  FROM outside
                  JOIN subject_edges se ON se.parent_id = outside.id
                  JOIN subject_nodes child ON child.id = se.child_id
                 WHERE child.status = 'active'
                   AND child.dimension_id IS NULL
            )
            SELECT id FROM outside
            """,
            (root_id,),
        )
        return [row['id'] for row in rows]

    def move_subjects_into_axis(
        self, subject_ids: List[int], dimension_id: int
    ) -> Dict[str, Any]:
        """Move subjects, and their subtrees, into an axis (#605).

        The owner's decision, 2026-10-10: the panel listing subjects outside
        every axis is *a place the student resolves them from*, not a holding
        pen. This is what the row action calls.

        **IT IS A NODE-COLUMN UPDATE, AND NO EDGE IS TOUCHED.** CLAUDE.md
        described ``subject_edges`` as holding
        ``(parent_id, child_id, dimension_id, ...)``; it does not --
        ``m004`` creates no such column, and the ``dimension_id`` in
        ``get_edges_for_child``'s payload is ``sn.dimension_id`` aliased, the
        **node's** column. A design that trusted that sentence would have
        rewritten edge rows that do not exist. Corrected in CLAUDE.md with
        this change.

        **The whole subtree moves.** Cross-dimensional edges are a Non-Goal
        (``POLYHIERARCHY_MIGRATION.md``), so moving a parent and leaving its
        children behind would manufacture exactly the thing the data model
        forbids -- and leave those children stranded in the same invisible
        state this issue exists to end.

        **Top-level subjects that share a subject move together (#903).** A
        requested subject that is a top-level subject outside every axis
        brings every other such subject in its group
        (:meth:`_first_axis_groups`), the rule the owner set for the first-
        axis prompt (#605 decision 6). Moving them one at a time let the
        second go into a different axis from the shared child the first had
        already taken. The panel names the linked subjects on the row before
        the press, and the result lists them as ``linked_subjects``.

        Refusals are sentences rather than an ``IntegrityError`` from three
        frames down (#66 2.2): an axis that is not active; an axis belonging
        to another exam (the ids come from a page that can have two exams in
        play across a navigation); a subject that would sit under, or over,
        a subject already in a *different* axis (#903 -- no move into this
        axis can avoid that crossing edge, so the sentence names the axis
        that can take it); and a subject whose ``import_id`` an active
        subject of the target axis already holds (#904, m020's partial
        unique index). All of them are checked before the write, so a
        refused move moves nothing.

        One transaction: a half-moved tree is the cross-dimensional state
        above, reached by failure instead of by design.
        """
        if not subject_ids:
            return {'success': True, 'moved': 0, 'subject_ids': []}

        axis = self.fetchone(
            "SELECT id, exam_id, name, status FROM exam_dimensions WHERE id = ?",
            (dimension_id,),
        )
        if not axis:
            return {'success': False,
                    'error': 'That axis no longer exists.'}
        if axis['status'] != 'active':
            return {'success': False,
                    'error': f"\"{axis['name']}\" has been archived, so "
                             f"subjects cannot be moved into it."}

        placeholders = ", ".join("?" for _ in subject_ids)
        rows = self.fetchall(
            f"""
            SELECT sn.id, sn.name, sn.dimension_id, ec.id AS exam_context_id,
                   ec.exam_name
            FROM subject_nodes sn
            JOIN exam_contexts ec ON ec.exam_name = sn.exam_context
            WHERE sn.id IN ({placeholders}) AND sn.status = 'active'
            """,
            tuple(subject_ids),
        )
        if len(rows) != len(subject_ids):
            return {'success': False,
                    'error': 'Some of those subjects no longer exist.'}
        wrong_exam = [r['id'] for r in rows
                      if r['exam_context_id'] != axis['exam_id']]
        if wrong_exam:
            return {'success': False,
                    'error': f"\"{axis['name']}\" belongs to a different "
                             f"exam from those subjects."}

        names = {r['id']: r['name'] for r in rows}
        root_rows, subtrees, groups = self._stranded_groups(axis['exam_id'])
        wanted_groups = {groups[s] for s in subject_ids if s in groups}
        linked = [r for r in root_rows
                  if groups[r['id']] in wanted_groups
                  and r['id'] not in subject_ids]
        requested = list(subject_ids) + [r['id'] for r in linked]

        to_move: List[int] = []
        seen = set()
        for subject_id in requested:
            nodes = subtrees.get(subject_id)
            if nodes is None:
                nodes = self._subtree_outside_any_axis(subject_id)
            for node_id in nodes:
                if node_id not in seen:
                    seen.add(node_id)
                    to_move.append(node_id)

        if not to_move:
            return {'success': True, 'moved': 0, 'subject_ids': [],
                    'dimension_name': axis['name'], 'linked_subjects': []}

        lead = names[subject_ids[0]]
        links = self._axis_links_of_subjects(to_move)
        crossing = [link for link in links if link['axis_id'] != dimension_id]
        if crossing:
            link = crossing[0]
            if len({c['axis_id'] for c in links}) == 1:
                way_out = f' Move it into "{link["axis_name"]}" instead.'
            else:
                way_out = (" Its subjects are already linked to more than "
                           "one axis, so no axis can take it.")
            return {'success': False,
                    'error': f'"{lead}" cannot go into "{axis["name"]}": '
                             f'"{link["inside_name"]}" is linked to '
                             f'"{link["other_name"]}", which is already in '
                             f'"{link["axis_name"]}", and one subject cannot '
                             f'sit across two axes.{way_out}'}

        clash = self._import_id_clash_in_axis(
            to_move, dimension_id, rows[0]['exam_name'])
        if clash:
            return {'success': False,
                    'error': self._import_id_clash_sentence(
                        clash, axis['name'])}

        with self.transaction():
            move_placeholders = ", ".join("?" for _ in to_move)
            self.execute(
                f"UPDATE subject_nodes SET dimension_id = ? "
                f"WHERE id IN ({move_placeholders})",
                (dimension_id, *to_move),
            )

        return {
            'success': True,
            'moved': len(to_move),
            'subject_ids': to_move,
            'dimension_name': axis['name'],
            'linked_subjects': [{'subject_id': r['id'], 'name': r['name']}
                                for r in linked],
        }

    def archive_dimension(self, dimension_id: int) -> Dict[str, Any]:
        """Soft-delete a dimension **and the subject trees inside it** (#210).

        Replaces the hard ``DELETE FROM exam_dimensions``, which left every
        subject in the dimension pointing at a row that no longer existed --
        absent from every dimension's view because the dimension was gone, and
        absent from the no-dimension view because ``dimension_id`` was not
        ``NULL``. The subjects kept their entries and became editable by
        nobody.

        **The cascade is not optional.** A ``status`` column on
        ``exam_dimensions`` alone does not fix that bug, it changes its shape:
        an archived dimension whose subjects are still ``'active'`` leaves the
        same unreachable state, reached differently. Worse, archiving the
        *last* dimension of an exam flips ``exam_uses_dimensions`` false, and
        the tree editor's plain path filters only on exam and status -- so it
        would cheerfully display the trees the student just archived.

        Each root goes through :meth:`delete_subject_subtree`, the **same**
        path a manual delete takes (#67: "never a second path"), so the whole
        of #15 comes with it -- the fixpoint cascade, shared children detached
        rather than deleted, archived-parent-to-surviving-child edges removed,
        orphaned ``primary_parent_id`` nulled, and a journal per root.

        Everything runs in **one** transaction. A failure part-way leaving a
        dimension archived with its trees still active is the exact state this
        method exists to prevent.

        **Archiving frees both unique slots, not one (#244).**
        ``exam_dimensions`` constrains ``UNIQUE(exam_id, name)`` *and*
        ``UNIQUE(exam_id, display_order)``, and SQLite checks both against
        archived rows. Parking only the order left the name occupied forever.

        **This does not deliver undo.** #37 is what reads a journal and it is
        open, so a dimension archived today is as restorable as a subject
        archived today: journalled, and not yet restorable. The gain is that
        the state is now *consistent* rather than *broken*.

        Returns the preview dict plus ``batch_id`` and ``subject_batch_ids``.
        """
        preview = self.get_dimension_delete_preview(dimension_id)
        if preview['already_archived']:
            # Mirrors #57's handling for subjects: archiving an archived
            # thing opens a batch that archives nothing, and #37 would list
            # it and then undo nothing.
            return {**preview, 'batch_id': None, 'subject_batch_ids': []}

        batch_id = str(uuid.uuid4())
        subject_batch_ids: List[str] = []

        with self.transaction():
            for root_id in preview['root_node_ids']:
                result = self.delete_subject_subtree(root_id)
                if result.get('batch_id'):
                    subject_batch_ids.append((result['batch_id'], root_id))

            self.execute(
                "INSERT INTO dimension_delete_batches "
                "(id, dimension_id, dimension_name, exam_id) "
                "SELECT ?, id, name, exam_id FROM exam_dimensions "
                "WHERE id = ? AND status = 'active'",
                (batch_id, dimension_id),
            )
            for subject_batch_id, root_id in subject_batch_ids:
                self.execute(
                    "INSERT INTO dimension_delete_batch_subjects "
                    "(dimension_batch_id, subject_batch_id, root_node_id) "
                    "VALUES (?, ?, ?)",
                    (batch_id, subject_batch_id, root_id),
                )

            # `display_order = -id` frees the positive slot. An archived
            # dimension holding one would block a new dimension taking it and
            # would collide with #211's reorder, which assigns 1..N over the
            # active set. Negative can never meet that range, and `id` is
            # unique so the UNIQUE(exam_id, display_order) still holds.
            #
            # **The name is parked for exactly the same reason (#244).**
            # `exam_dimensions` carries TWO unique table constraints, and both
            # are checked against archived rows. #210 freed one and left the
            # other, so archiving "System" meant no dimension in that exam
            # could ever be called "System" again -- a `DatabaseIntegrityError`
            # from three frames down, with no way out, because restore (#37)
            # and purge (#38) are both open. Uniqueness comes from `id`, the
            # same way it does for the order.
            #
            # The journal already holds the real name: the INSERT into
            # `dimension_delete_batches` above runs BEFORE this UPDATE and
            # takes `name` straight from the row, so #37 restores the name the
            # student chose rather than the parked spelling.
            self.execute(
                "UPDATE exam_dimensions "
                "SET status = 'archived', archived_batch_id = ?, "
                "    display_order = -id, "
                "    name = name || ' (archived #' || id || ')' "
                "WHERE id = ?",
                (batch_id, dimension_id),
            )

        return {
            **preview,
            'batch_id': batch_id,
            'subject_batch_ids': [b for b, _ in subject_batch_ids],
        }

    def delete_dimension(self, dimension_id: int) -> int:
        """Deprecated alias for :meth:`archive_dimension` (#210).

        Kept because ``deleteDimension`` is a registered bridge slot and
        `import_export.js` is not the only caller shape in this codebase that
        outlives a rename. It no longer deletes anything: the hard
        ``DELETE FROM exam_dimensions`` is gone, and with it the orphaned
        subject trees it left behind.

        Returns 1 if a dimension was archived, 0 if it was already archived.
        """
        result = self.archive_dimension(dimension_id)
        return 0 if result['batch_id'] is None else 1

    # ==================== Tag CRUD Methods ====================






    # ==================== Detection Method ====================

    def exam_uses_dimensions(self, exam_id: int) -> bool:
        """
        Determine if an exam uses the multi-dimensional system.

        Simple exams (SAT, GRE) don't have dimensions and use single-path
        hierarchies. Complex exams (NBME, USMLE) have dimensions defined.

        This method is used to determine which UI and logic paths to use
        when displaying and managing questions for an exam.

        Args:
            exam_id (int): ID of the exam context

        Returns:
            bool: True if exam has dimensions (multi-dimensional),
                  False if no dimensions (simple hierarchy)

        Example:
            >>> # Check if NBME Surgery exam uses dimensions
            >>> if db.exam_uses_dimensions(exam_id=5):
            ...     print("Multi-dimensional exam - show dimension selectors")
            ... else:
            ...     print("Simple exam - show standard hierarchy picker")
            Multi-dimensional exam - show dimension selectors
        """
        cursor = self.conn.execute("""
            SELECT COUNT(*) FROM exam_dimensions
            WHERE exam_id = ? AND status = 'active'
        """, (exam_id,))

        count = cursor.fetchone()[0]
        return count > 0

    # ==================== Convenience Methods ====================


    def validate_entry_dimensions_complete(
        self,
        entry_id: int,
        exam_id: int
    ) -> Dict[str, Any]:
        """
        Validate that an entry has all required dimension tags.

        Args:
            entry_id (int): ID of the question entry
            exam_id (int): ID of the exam context

        **Reads mechanism A, the live one (#209, owner's decision 2').** An
        entry reaches a dimension because the *subject* it is tagged with
        belongs to that dimension: ``entry_subject_mappings`` ->
        ``subject_nodes.dimension_id``. It used to read
        ``question_hierarchy_tags``, a parallel table that nothing ever wrote
        to, so this returned "every required dimension is missing" for every
        entry in the application. It had no callers, which is the only reason
        that was survivable.

        **Counting is primary-only (#13).** ``mapping_type = 'primary'``, so a
        secondary "also tested" tag neither satisfies a required dimension nor
        counts towards over-tagging. A secondary tag is not a classification.

        **This reports; it does not refuse.** ``over_tagged_dimensions`` names
        the dimensions carrying more than one primary subject where
        ``allow_multiple`` is off. Multi-tagging has been unconditionally
        permitted for the whole life of the feature, so existing profiles
        already hold data a hard rule would make unsaveable -- #64 decision 2,
        a checkable thing real data can violate is a warning, never a hard
        failure. Nothing here raises, and no caller may turn this into a save
        gate without reopening #209.

        Args:
            entry_id (int): ID of the question entry
            exam_id (int): ID of the exam context

        Returns:
            dict: Validation result with keys:
                  - is_complete (bool): True if all required dimensions carry
                    at least one primary subject
                  - missing_dimensions (list): required dimension IDs with none
                  - tagged_dimensions (list): dimension IDs carrying at least one
                  - missing_dimension_details (list): dicts of
                    ``{dimension_id, dimension_name}`` for the missing ones,
                    in display order (#442)
                  - over_tagged_dimensions (list): dicts of
                    ``{dimension_id, dimension_name, count}`` for dimensions
                    with >1 primary subject and ``allow_multiple`` off

        Example:
            >>> result = db.validate_entry_dimensions_complete(entry_id=123, exam_id=5)
            >>> if result['is_complete']:
            ...     print("All required dimensions are tagged!")
            >>> else:
            ...     print(f"Missing: {result['missing_dimensions']}")
        """
        rows = self.fetchall("""
            SELECT sn.dimension_id AS dimension_id,
                   COUNT(DISTINCT sn.id) AS n
            FROM entry_subject_mappings esm
            JOIN subject_nodes sn ON sn.id = esm.subject_node_id
            WHERE esm.question_entry_id = ?
              AND esm.mapping_type = 'primary'
              AND sn.dimension_id IS NOT NULL
              AND sn.status = 'active'
            GROUP BY sn.dimension_id
        """, (entry_id,))
        return self._summarise_dimension_coverage(
            exam_id, {row['dimension_id']: row['n'] for row in rows})

    def check_dimension_coverage_for_subjects(
        self,
        exam_id: int,
        primary_subject_ids: List[int]
    ) -> Dict[str, Any]:
        """
        The same report as ``validate_entry_dimensions_complete``, for a set
        of primary subjects that may not be saved yet (#442).

        The entry form shows its missing-dimension notice while the student
        is still choosing subjects, including before the entry's first save,
        so it cannot wait for ``entry_subject_mappings`` rows. Both methods
        count the same thing -- distinct active subjects per dimension -- and
        hand the counts to one rule, ``_summarise_dimension_coverage``, so
        the notice and the saved-entry check cannot disagree.

        The ids are the entry's PRIMARY subjects (#13: a secondary tag is not
        a classification). Unknown or archived ids count for nothing. Like the
        saved-entry check, this reports and never refuses (#209, #442).
        """
        ids = sorted({int(i) for i in (primary_subject_ids or [])})
        counts: Dict[int, int] = {}
        if ids:
            placeholders = ','.join('?' for _ in ids)
            rows = self.fetchall(f"""
                SELECT sn.dimension_id AS dimension_id,
                       COUNT(DISTINCT sn.id) AS n
                FROM subject_nodes sn
                WHERE sn.id IN ({placeholders})
                  AND sn.dimension_id IS NOT NULL
                  AND sn.status = 'active'
                GROUP BY sn.dimension_id
            """, tuple(ids))
            counts = {row['dimension_id']: row['n'] for row in rows}
        return self._summarise_dimension_coverage(exam_id, counts)

    def _summarise_dimension_coverage(
        self,
        exam_id: int,
        counts: Dict[int, int]
    ) -> Dict[str, Any]:
        """The one rule behind both coverage checks (#209, #442).

        ``counts`` maps a dimension id to the number of distinct primary
        subjects in it. Dimensions are read active-only and in display order,
        so ``missing_dimension_details`` lists the axes in the order the
        student sees them everywhere else.
        """
        dimensions = self.get_exam_dimensions(exam_id)
        active_ids = {d['id'] for d in dimensions}
        tagged_dim_ids = {dim_id for dim_id in counts if dim_id in active_ids}

        missing_details = [
            {'dimension_id': d['id'], 'dimension_name': d['name']}
            for d in dimensions
            if d['is_required'] and d['id'] not in tagged_dim_ids
        ]

        over_tagged = [
            {
                'dimension_id': d['id'],
                'dimension_name': d['name'],
                'count': counts[d['id']],
            }
            for d in dimensions
            if not d['allow_multiple'] and counts.get(d['id'], 0) > 1
        ]

        return {
            'is_complete': len(missing_details) == 0,
            'missing_dimensions': [m['dimension_id'] for m in missing_details],
            'missing_dimension_details': missing_details,
            'tagged_dimensions': sorted(tagged_dim_ids),
            'over_tagged_dimensions': over_tagged,
        }

    def get_hierarchy_nodes_by_dimension(
        self,
        exam_id: int,
        dimension_id: int
    ) -> List[Dict[str, Any]]:
        """
        Get all hierarchy nodes (subject_nodes) that belong to a specific dimension.

        This is useful for populating dimension-specific hierarchy pickers in the UI.

        Args:
            exam_id (int): ID of the exam context
            dimension_id (int): ID of the dimension

        Returns:
            list: List of subject node dicts filtered by dimension

        Note:
            Nodes are filtered by dimension_id column in subject_nodes.
            Nodes with dimension_id = NULL are legacy (simple hierarchy) nodes.
        """
        cursor = self.conn.execute("""
            SELECT * FROM subject_nodes
            WHERE exam_context = (
                SELECT exam_name FROM exam_contexts WHERE id = ?
            ) AND dimension_id = ?
            AND status = 'active'
            ORDER BY sort_order, name
        """, (exam_id, dimension_id))

        columns = [desc[0] for desc in cursor.description]
        return [dict(zip(columns, row)) for row in cursor.fetchall()]

    # =========================================================================
    # PHASE 7.4-7.6: MULTI-DIMENSIONAL ANALYTICS
    # =========================================================================

    # -------------------------------------------------------------------------
    # Hierarchy Aggregation Helpers
    # -------------------------------------------------------------------------

    def _aggregate_hierarchy_counts(
        self,
        nodes_with_direct_counts: List[Dict[str, Any]],
        count_field: str = 'direct_count',
        context_buckets: Optional[Dict[int, Dict[Any, int]]] = None
    ) -> Dict[int, int]:
        """
        Aggregate direct counts up through the hierarchy using bottom-up traversal.

        This method takes a list of nodes with their direct counts and calculates
        the total count for each node (including all descendants). Useful for
        dashboard views where we need aggregated stats for all nodes at once.

        Polyhierarchy migration (POLYHIERARCHY_MIGRATION.md §5.2):
        children/parents are sourced from ``subject_edges`` rather than
        ``subject_nodes.parent_id``. A node with multiple parents in
        ``subject_edges`` will contribute its count to each parent's
        rollup; this matches the OMOP "honest non-additivity" pattern
        documented in §5.3 of the plan. The legacy fallback uses the
        per-row ``parent_id`` field if ``subject_edges`` doesn't exist.

        ``context_buckets`` opts into POLYHIERARCHY_MIGRATION §5.4. Without
        it this method does §5.3 only: a node's whole count reaches every
        parent, which is right for entries the student never disambiguated
        and wrong for the ones they did.

        Pass ``{node_id: {primary_parent_id_or_None: count}}`` and a node
        contributes *upward* only what belongs to each parent -- the
        ``None`` bucket to all of them, a pinned bucket to that parent
        alone. The node's own displayed total still includes every entry
        tagged on it, because those are all its mistakes regardless of
        which branch they roll into.

        Apportionment happens only at the node carrying the entry. Above
        it the subtree flows normally: §5.4 pins the immediate parent the
        student chose, not the whole chain above it. That is why the
        per-node "what reaches my parents from below" term does not depend
        on which parent is asking.

        Args:
            nodes_with_direct_counts: List of dicts, each containing:
                - 'id': node ID (int)
                - 'parent_id': parent node ID (int or None for roots)
                  — used as a legacy fallback only.
                - count_field: the direct count for this node (int)
            count_field: Name of the field containing direct counts (default: 'direct_count')
            context_buckets: Optional §5.4 split, as above. When omitted
                the method behaves exactly as it always has.

        Returns:
            Dict mapping node_id -> total_count (including all descendants)

        Example:
            nodes = [
                {'id': 1, 'parent_id': None, 'direct_count': 5},
                {'id': 2, 'parent_id': 1, 'direct_count': 10},
                {'id': 3, 'parent_id': 1, 'direct_count': 15},
            ]
            totals = db._aggregate_hierarchy_counts(nodes)
            # totals = {1: 30, 2: 10, 3: 15}
        """
        from collections import defaultdict

        if not nodes_with_direct_counts:
            return {}

        # Build lookup structures
        nodes = {n['id']: n for n in nodes_with_direct_counts}
        node_ids = list(nodes.keys())

        children = defaultdict(list)
        # Cache parent lookups (used for depth and for legacy fallback)
        node_parents: Dict[int, List[int]] = {nid: [] for nid in node_ids}

        edges_available = self.fetchone(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='subject_edges'"
        ) is not None

        # Source-of-truth selection: per node, prefer subject_edges if
        # it has any rows for that node (polyhierarchy-aware). Fall back
        # to the per-row ``parent_id`` field for nodes without any
        # corresponding edges (legacy single-parent shape, or callers
        # that pass synthetic node lists not backed by real DB rows).
        edge_parents: Dict[int, List[int]] = defaultdict(list)
        if edges_available and node_ids:
            placeholders = ','.join(['?'] * len(node_ids))
            edge_rows = self.fetchall(
                f"""
                SELECT parent_id, child_id
                FROM subject_edges
                WHERE child_id IN ({placeholders})
                """,
                tuple(node_ids),
            )
            for er in edge_rows:
                pid = er['parent_id']
                cid = er['child_id']
                edge_parents[cid].append(pid)

        for n in nodes_with_direct_counts:
            cid = n['id']
            pids_from_edges = [p for p in edge_parents.get(cid, []) if p in nodes]
            if pids_from_edges:
                # Edges win: a node listed in subject_edges has its
                # complete parent set there, not in the per-row field.
                # De-dup defensively (UNIQUE(parent_id, child_id) makes
                # this impossible from the table side, but trim anyway).
                seen = set()
                for pid in pids_from_edges:
                    if pid in seen:
                        continue
                    seen.add(pid)
                    children[pid].append(cid)
                    node_parents.setdefault(cid, []).append(pid)
            else:
                # No edges for this child — use the per-row parent_id
                # field (legacy single-parent shape; or synthetic-data
                # tests that pass node lists not backed by DB rows).
                pid = n.get('parent_id')
                if pid is not None and pid in nodes:
                    children[pid].append(cid)
                    node_parents.setdefault(cid, []).append(pid)

        # Calculate depths for topological ordering (bottom-up processing).
        # In a DAG, depth is the longest path from any root to this node.
        depth_memo: Dict[int, int] = {}

        def get_depth(node_id: int, in_progress: Optional[set] = None) -> int:
            if node_id in depth_memo:
                return depth_memo[node_id]
            if node_id not in nodes:
                return -1
            if in_progress is None:
                in_progress = set()
            if node_id in in_progress:
                # Cycle defense — treat as root.
                return 0
            in_progress = in_progress | {node_id}
            parents_for_node = node_parents.get(node_id, [])
            # Filter parents that aren't in our node set (orphan-rooted)
            relevant_parents = [p for p in parents_for_node if p in nodes]
            if not relevant_parents:
                depth_memo[node_id] = 0
            else:
                depth_memo[node_id] = max(
                    get_depth(p, in_progress) for p in relevant_parents
                ) + 1
            return depth_memo[node_id]

        # Calculate depth for all nodes
        for nid in node_ids:
            get_depth(nid)

        # Bottom-up aggregation: process deepest nodes first.
        # When a node has multiple parents, both parents' totals
        # accumulate the same descendant subtree — that's the OMOP
        # "honest non-additivity" pattern (sums of siblings may exceed
        # the parent because shared descendants count once per parent).
        totals: Dict[int, int] = {}

        if context_buckets is None:
            for node_id in sorted(node_ids, key=lambda x: -depth_memo.get(x, 0)):
                direct = nodes[node_id].get(count_field, 0) or 0
                # Distinct child set under this parent (a child can technically
                # appear twice in `children[parent]` if duplicate edges exist;
                # dedup defensively).
                distinct_children = set(children.get(node_id, []))
                child_sum = sum(totals.get(cid, 0) for cid in distinct_children)
                totals[node_id] = direct + child_sum

            return totals

        # §5.4 pass. ``below[n]`` is what reaches n from its subtree --
        # one number per node, not per (node, parent), because a child
        # only ever apportions against its own immediate parents.
        def own(node_id, parent_id):
            by_parent = context_buckets.get(node_id, {})
            count = by_parent.get(None, 0)
            # None keys the undisambiguated bucket AND is parent_id at a
            # root; without the guard a root counts that bucket twice.
            if parent_id is not None:
                count += by_parent.get(parent_id, 0)
            return count

        below: Dict[int, int] = {}
        for node_id in sorted(node_ids, key=lambda x: -depth_memo.get(x, 0)):
            distinct_children = set(children.get(node_id, []))
            below[node_id] = sum(
                own(cid, node_id) + below.get(cid, 0)
                for cid in distinct_children
            )

        for node_id in node_ids:
            # Everything tagged on this node is this node's mistake, so
            # its own total is context-blind; only what it sends upward
            # is apportioned.
            own_all = sum(context_buckets.get(node_id, {}).values())
            totals[node_id] = own_all + below[node_id]

        return totals

    # -------------------------------------------------------------------------
    # Dimension Analytics Methods
    # -------------------------------------------------------------------------

    def get_dimension_performance(
        self,
        exam_context_id: int,
        dimension_id: int,
        include_children: bool = True,
        include_correct: bool = False,
    ) -> Dict[str, Any]:
        """
        Aggregate performance by hierarchy nodes within one dimension.

        Args:
            exam_context_id: ID of the exam context
            dimension_id: ID of the dimension to analyze
            include_children: If True, aggregate counts from child nodes (default: True)
            include_correct: Count questions logged as answered correctly
                too (#831). False, the default, counts mistakes only.

        Returns:
            Dict with dimension_name, nodes array with stats, and total count.
            Each node includes:
            - direct_entries: entries mapped directly to this node
            - total_entries: entries mapped to this node OR any descendant
            - percentage: based on total_entries
        """
        # Get dimension info
        dimension = self.get_dimension(dimension_id)
        if not dimension:
            return {'dimension_name': '', 'nodes': [], 'total': 0}

        # Nodes in this dimension with their DIRECT entry counts.
        #
        # The mapping join carries three conditions that used to be
        # missing, all of which let entries in that should not have been
        # counted:
        #   * mapping_type = 'primary' -- secondary "also tested" tags are
        #     not mistakes in that subject, and every other surface
        #     filters them out;
        #   * the review_sessions join -- there was none at all, so an
        #     entry counted regardless of which exam's session (or which
        #     user's) it belonged to;
        # They sit in the JOIN rather than the WHERE so a node with no
        # entries still produces a row with zero.
        #
        # #831's filter goes on the MAPPING join, not the entry join
        # (form E): direct_entries counts esm.question_entry_id, so an
        # entry join that dropped a correct entry would leave its mapping
        # row standing, qe NULL, and the WHERE below admitting it.
        correct_esm = ('' if include_correct else
                       ' AND esm.question_entry_id IN '
                       '(SELECT id FROM question_entries WHERE is_correct = 0)')
        cursor = self.conn.execute("""
            SELECT
                sn.id as hierarchy_id,
                sn.name,
                COUNT(DISTINCT esm.question_entry_id) as direct_entries,
                ROUND(AVG(qe.perceived_difficulty), 2) as avg_difficulty
            FROM subject_nodes sn
            LEFT JOIN entry_subject_mappings esm
                ON esm.subject_node_id = sn.id
                AND esm.mapping_type = 'primary'{correct_esm}
            LEFT JOIN question_entries qe
                ON qe.id = esm.question_entry_id
            LEFT JOIN review_sessions rs
                ON rs.id = qe.review_session_id
                AND rs.exam_context_id = ?
                AND rs.user_id = ?
            WHERE sn.exam_context = (
                SELECT exam_name FROM exam_contexts WHERE id = ?
            )
            AND sn.dimension_id = ?
            AND sn.status = 'active'
            AND (rs.id IS NOT NULL OR qe.id IS NULL)
            GROUP BY sn.id, sn.name
            ORDER BY direct_entries DESC
        """.replace('{correct_esm}', correct_esm), (exam_context_id, self.user_id, exam_context_id, dimension_id))

        # No 'parent_id': _aggregate_hierarchy_counts sources parents from
        # subject_edges and only falls back to that legacy column for
        # nodes with no edges at all, which m004's backfill rules out.
        nodes_data = []
        for row in cursor.fetchall():
            nodes_data.append({
                'id': row[0],
                'direct_count': row[2] or 0,
                'name': row[1],
                'avg_difficulty': row[3] or 0
            })

        # Aggregate counts up through hierarchy if requested
        if include_children and nodes_data:
            # Split by the parent the student chose, so a pinned entry
            # rolls up through that branch only (§5.4). Without this a
            # mistake on a subject with two parents inside the dimension
            # reached both.
            #
            # Scope it by JOINing subject_nodes on the same three
            # predicates the node query above uses -- NOT by an IN list
            # of the ids that query returned (#208).
            #
            # This is #199's fix, arrived at from the opposite
            # direction. There the IN list was *redundant*, so it was
            # deleted. Here it is a genuine filter: drop it and the
            # buckets carry every dimension's subjects, which is a
            # wrong sunburst rather than a slow one. So the predicate
            # moves into a join instead of going away.
            #
            # All three predicates, deliberately. The scoping is only
            # safe if the join sees the same subjects the query above
            # sees, and the cheap way to know that is to filter on the
            # same columns rather than argue that some of them are
            # implied. dimension_id alone looks sufficient -- a
            # dimension belongs to one exam and dimension ids are
            # globally unique -- but subject_nodes.dimension_id has no
            # foreign key and no writer validates it against
            # exam_context, so the two can disagree. status = 'active'
            # looked obviously safe too, right up until it wasn't:
            # without it an archived subject that still carries entries
            # (#15 leaves its mappings in place) arrives in a bucket
            # that the node query excluded.
            #
            # One asymmetry to know about, because it is the only place
            # the two node sets differ: the query above additionally
            # drops a node via AND (rs.id IS NOT NULL OR qe.id IS NULL)
            # -- a subject whose every primary mapping belongs to some
            # other exam's session. The join keeps such a node, and it
            # contributes no rows anyway, because this query's own
            # rs.exam_context_id / rs.user_id filter excludes exactly
            # those entries. Superset in, identical rows out.
            #
            # Why this is worth doing when the IN list returns the same
            # rows: the list changes the PLAN. With it SQLite picks the
            # composite idx_unique_entry_subject (question_entry_id,
            # subject_node_id) and probes it once per element, per
            # entry. Measured at 3,118 entries with no sqlite_stat1 --
            # a profile that has never been closed cleanly, which
            # includes every first launch after a create or an import:
            # 119 ms / 454 ms / 1,111 ms at 200 / 800 / 2,000 nodes in
            # the dimension, against 3.6 / 4.6 / 6.6 ms for this join.
            # With statistics present SQLite plans the IN list sanely
            # and the two are within noise; the join's plan does not
            # depend on the statistics either way, which is the part
            # that is actually worth having.
            #
            # Parameter order follows the SQL text: the join's three
            # bind before the WHERE clause's two.
            bucket_rows = self.fetchall("""
                SELECT esm.subject_node_id AS sid,
                       esm.primary_parent_id AS ppid,
                       COUNT(DISTINCT qe.id) AS n
                FROM entry_subject_mappings esm
                JOIN question_entries qe ON qe.id = esm.question_entry_id
                JOIN review_sessions rs ON rs.id = qe.review_session_id
                JOIN subject_nodes sn
                    ON sn.id = esm.subject_node_id
                    AND sn.exam_context = (
                        SELECT exam_name FROM exam_contexts WHERE id = ?
                    )
                    AND sn.dimension_id = ?
                    AND sn.status = 'active'
                WHERE esm.mapping_type = 'primary'
                  AND rs.exam_context_id = ?
                  AND rs.user_id = ?{correct_and}
                GROUP BY esm.subject_node_id, esm.primary_parent_id
            """.replace('{correct_and}', self.correct_and(include_correct)),
                (exam_context_id, dimension_id, exam_context_id, self.user_id))

            context_buckets = {}
            for brow in bucket_rows:
                context_buckets.setdefault(brow['sid'], {})[brow['ppid']] = brow['n']

            totals = self._aggregate_hierarchy_counts(
                nodes_data,
                count_field='direct_count',
                context_buckets=context_buckets,
            )
        else:
            totals = {n['id']: n['direct_count'] for n in nodes_data}

        # Build final node list with both direct and total counts
        nodes = []
        grand_total = 0
        for node_data in nodes_data:
            node_id = node_data['id']
            direct = node_data['direct_count']
            total = totals.get(node_id, direct)
            grand_total += direct  # Sum of direct counts (no double counting)
            nodes.append({
                'hierarchy_id': node_id,
                'name': node_data['name'],
                'direct_entries': direct,
                'total_entries': total,
                'avg_difficulty': node_data['avg_difficulty']
            })

        # Sort by total_entries descending
        nodes.sort(key=lambda x: x['total_entries'], reverse=True)

        # Calculate percentages based on total_entries
        # Use sum of all total_entries for percentage base (accounts for hierarchy)
        total_for_percentage = sum(n['total_entries'] for n in nodes if n['total_entries'] > 0)
        for node in nodes:
            node['percentage'] = round(
                (node['total_entries'] / total_for_percentage * 100), 1
            ) if total_for_percentage > 0 else 0

        return {
            'dimension_name': dimension['name'],
            'dimension_id': dimension_id,
            'nodes': nodes,
            'total': grand_total  # Total unique entries (direct count sum)
        }

    def get_subject_hierarchy_with_mistakes_by_dimension(
        self,
        exam_context_id: int,
        dimension_id: int,
        session_kind: Optional[str] = None,
        include_correct: bool = False,
    ) -> Dict[str, Any]:
        """
        Get hierarchical data for sunburst filtered by dimension.

        Args:
            exam_context_id: ID of the exam context
            dimension_id: ID of the dimension to filter by
            session_kind: Only entries from sessions of this kind (#998);
                None or 'all' filters nothing.
            include_correct: Count questions logged as answered correctly
                too (#831). False, the default, counts mistakes only.

        Returns:
            Hierarchical dict structure suitable for D3 sunburst
        """
        dimension = self.get_dimension(dimension_id)
        if not dimension:
            return {'name': 'Root', 'children': [], 'value': 0}

        # Nodes in this dimension. The tree is assembled from
        # ``subject_edges`` below, not from ``sn.parent_id``: a subject
        # with two parents inside this dimension is drawn under each of
        # them, the same way the subject sunburst does. The legacy column
        # gave every node exactly one home, so a mistake the student had
        # scoped to one parent still rolled up under the other.
        node_rows = self.fetchall("""
            SELECT sn.id, sn.name
            FROM subject_nodes sn
            WHERE sn.exam_context = (
                SELECT exam_name FROM exam_contexts WHERE id = ?
            )
            AND sn.dimension_id = ?
            AND sn.status = 'active'
            ORDER BY sn.sort_order, sn.name
        """, (exam_context_id, dimension_id))

        if not node_rows:
            return {'name': dimension['name'], 'children': [], 'value': 0}

        node_ids = [r['id'] for r in node_rows]
        names = {r['id']: r['name'] for r in node_rows}
        rank = {r['id']: i for i, r in enumerate(node_rows)}
        placeholders = ','.join(['?'] * len(node_ids))

        # Mistakes split by the parent context the student chose, so each
        # position can take only what belongs to it (POLYHIERARCHY §5.4).
        # Filtered to 'primary' to agree with the subject sunburst, Top
        # Subjects and the weight quadrant -- this query used to count
        # secondary "also tested" tags as mistakes too.
        #
        # Scoped by JOINing subject_nodes on the same three predicates
        # node_rows above selects on, NOT by an IN list of the ids it
        # returned (#208). Here the two node sets are identical by
        # construction -- same table, same three predicates, no LIMIT --
        # so this is the clean half of the pair; see the longer note at
        # get_dimension_performance for why all three predicates are
        # restated rather than reasoned away, and for the numbers.
        #
        # node_ids stays: the edge query below still needs it, and that
        # one is a plain index scan over subject_edges with no join or
        # DISTINCT to interact with -- the same shape #199 measured at
        # 12-15 ms and deliberately left alone.
        #
        # Parameter order follows the SQL text: the join's three bind
        # before the WHERE clause's two.
        # #998: the dashboard's Session kind filter; None filters nothing.
        kind_sql, kind_params = self.session_kind_condition(session_kind)
        bucket_rows = self.fetchall("""
            SELECT esm.subject_node_id AS sid,
                   esm.primary_parent_id AS ppid,
                   COUNT(DISTINCT qe.id) AS n
            FROM entry_subject_mappings esm
            JOIN question_entries qe ON qe.id = esm.question_entry_id
            JOIN review_sessions rs ON rs.id = qe.review_session_id
            JOIN subject_nodes sn
                ON sn.id = esm.subject_node_id
                AND sn.exam_context = (
                    SELECT exam_name FROM exam_contexts WHERE id = ?
                )
                AND sn.dimension_id = ?
                AND sn.status = 'active'
            WHERE esm.mapping_type = 'primary'
              AND rs.exam_context_id = ?
              AND rs.user_id = ?
              {kind}{correct_and}
            GROUP BY esm.subject_node_id, esm.primary_parent_id
        """.replace('{kind}', f'AND {kind_sql}' if kind_sql else '').replace(
            '{correct_and}', self.correct_and(include_correct)),
            (exam_context_id, dimension_id, exam_context_id, self.user_id,
             *kind_params))

        buckets: Dict[int, Dict[Any, int]] = {}
        for row in bucket_rows:
            buckets.setdefault(row['sid'], {})[row['ppid']] = row['n']

        # Edges whose BOTH ends are in this dimension. An edge reaching
        # out of the dimension is not a position inside this view.
        edge_rows = self.fetchall(f"""
            SELECT parent_id, child_id FROM subject_edges
            WHERE parent_id IN ({placeholders})
              AND child_id IN ({placeholders})
        """, tuple(node_ids + node_ids))

        children_of: Dict[int, List[int]] = {}
        has_parent = set()
        for row in edge_rows:
            children_of.setdefault(row['parent_id'], []).append(row['child_id'])
            has_parent.add(row['child_id'])

        root_ids = [nid for nid in node_ids if nid not in has_parent]

        def render(node_id, parent_id, ancestors):
            """Build one *position*, not one node.

            ``parent_id`` is where this copy is being drawn; the same
            node renders again under each of its other in-dimension
            parents with a different value here. A position draws the
            undisambiguated bucket, which belongs everywhere, plus the
            bucket the student pinned to this parent.
            """
            by_parent = buckets.get(node_id, {})
            # The None key means "never disambiguated" and belongs at
            # every position -- but None is also parent_id at a root, so
            # without the guard a root counts that bucket twice.
            direct = by_parent.get(None, 0)
            if parent_id is not None:
                direct += by_parent.get(parent_id, 0)

            kids = []
            for child_id in sorted(children_of.get(node_id, []),
                                   key=lambda c: rank.get(c, 0)):
                # add_edge rejects cycles, so this guard should never
                # fire -- but a cycle here would be unbounded recursion
                # rather than a wrong number, so it is cheap insurance.
                if child_id in ancestors:
                    continue
                kids.append(render(child_id, node_id,
                                   ancestors | {child_id}))

            return {
                'id': node_id,
                'name': names[node_id],
                'parent_id': parent_id,
                'direct_mistakes': direct,
                'children': kids,
                'value': direct + sum(k['value'] for k in kids),
            }

        root_nodes = [render(nid, None, {nid}) for nid in root_ids]
        total_value = sum(n['value'] for n in root_nodes)

        return {
            'name': dimension['name'],
            'children': root_nodes,
            'value': total_value
        }

    def get_cross_dimension_performance(
        self,
        exam_context_id: int,
        dimension_a_id: int,
        dimension_b_id: int,
        min_entries: int = 1,
        level_type_a: Optional[str] = None,
        level_type_b: Optional[str] = None,
        parent_node_a_id: Optional[int] = None,
        parent_node_b_id: Optional[int] = None,
        include_children: bool = True,
        include_correct: bool = False,
    ) -> Dict[str, Any]:
        """
        Get 2D matrix of performance at dimension intersections.

        When include_children=True (default), entries tagged to descendant nodes
        are aggregated into their ancestor display-level cells using recursive
        CTEs. Each entry is counted once per (root_a, root_b) pair via DISTINCT
        deduplication. This matches single-dimension include_children behavior.

        Args:
            exam_context_id: ID of the exam context
            dimension_a_id: First dimension ID (rows)
            dimension_b_id: Second dimension ID (columns)
            min_entries: Minimum entries for cell to be included
            level_type_a: Filter dimension A nodes by hierarchy level (e.g., 'System', 'Subsystem')
            level_type_b: Filter dimension B nodes by hierarchy level
            parent_node_a_id: Filter dimension A to children of this node (drill-down)
            parent_node_b_id: Filter dimension B to children of this node (drill-down)
            include_children: If True, aggregate descendant entries into parent cells
            include_correct: Count questions logged as answered correctly
                too (#831). False, the default, counts mistakes only.

        Returns:
            Dict with dimension info and matrix data
        """
        dim_a = self.get_dimension(dimension_a_id)
        dim_b = self.get_dimension(dimension_b_id)

        if not dim_a or not dim_b:
            return {'dimension_a': None, 'dimension_b': None, 'matrix': [], 'total': 0}

        if include_children:
            cursor = self._cross_dimension_query_with_children(
                exam_context_id,
                dimension_a_id, dimension_b_id,
                level_type_a, level_type_b,
                parent_node_a_id, parent_node_b_id,
                min_entries, include_correct=include_correct,
            )
        else:
            cursor = self._cross_dimension_query_direct(
                exam_context_id,
                dimension_a_id, dimension_b_id,
                level_type_a, level_type_b,
                parent_node_a_id, parent_node_b_id,
                min_entries, include_correct=include_correct,
            )

        matrix = []
        total = 0
        for row in cursor.fetchall():
            count = row[4] or 0
            total += count
            matrix.append({
                'dim_a_hierarchy_id': row[0],
                'dim_a_value': row[1],
                'dim_b_hierarchy_id': row[2],
                'dim_b_value': row[3],
                'count': count,
                'avg_difficulty': row[5] or 0
            })

        # Get filtered dimension values for the response
        dim_a_nodes = self._get_filtered_dimension_nodes(
            exam_context_id, dimension_a_id, level_type_a, parent_node_a_id
        )
        dim_b_nodes = self._get_filtered_dimension_nodes(
            exam_context_id, dimension_b_id, level_type_b, parent_node_b_id
        )

        return {
            'dimension_a': {
                'id': dimension_a_id,
                'name': dim_a['name'],
                'values': [{'id': n['id'], 'name': n['name']} for n in dim_a_nodes],
                'level_type': level_type_a,
                'parent_node_id': parent_node_a_id
            },
            'dimension_b': {
                'id': dimension_b_id,
                'name': dim_b['name'],
                'values': [{'id': n['id'], 'name': n['name']} for n in dim_b_nodes],
                'level_type': level_type_b,
                'parent_node_id': parent_node_b_id
            },
            'matrix': matrix,
            'total': total,
            'min_entries': min_entries,
            'include_children': include_children
        }

    def _cross_dimension_query_direct(
        self,
        exam_context_id: int,
        dimension_a_id: int,
        dimension_b_id: int,
        level_type_a: Optional[str],
        level_type_b: Optional[str],
        parent_node_a_id: Optional[int],
        parent_node_b_id: Optional[int],
        min_entries: int,
        include_correct: bool = False,
    ):
        """Direct-mapping cross-dimension query (no descendant aggregation).

        **This query does NOT aggregate up a hierarchy.** It joins
        ``sn_a.id = esm_a.subject_node_id`` and groups by
        ``esm_a.subject_node_id``, so every cell is a direct per-node
        count with no ancestor walk. POLYHIERARCHY_MIGRATION §5.4 is
        therefore definitionally inapplicable here: an entry tagged on
        node N is N's mistake whichever parent it rolls through, and no
        ``primary_parent_id`` value can change this output. Its sibling
        ``_cross_dimension_query_with_children`` *does* aggregate and
        does honour §5.4.

        What it was missing, and now has:

        * ``mapping_type = 'primary'`` on **both** axes. Without it a
          secondary "also tested" tag counted as a mistake, and because
          the filter was missing on both sides the error was
          multiplicative across the matrix.
        * A ``review_sessions`` join scoped to this exam *and* this user.
          There was no session join at all, so every other user's and
          every other exam's entries landed in the heatmap.
        * Drill-down by parent now reads ``subject_edges`` instead of the
          legacy ``subject_nodes.parent_id``, so a node attached to the
          drill-down parent only by an edge is no longer missing.
        """
        where_a_parts = ["sn_a.dimension_id = ?"]
        where_b_parts = ["sn_b.dimension_id = ?"]
        params_a = [dimension_a_id]
        params_b = [dimension_b_id]

        if level_type_a:
            where_a_parts.append("sn_a.level_type = ?")
            params_a.append(level_type_a)
        if level_type_b:
            where_b_parts.append("sn_b.level_type = ?")
            params_b.append(level_type_b)

        if parent_node_a_id is not None:
            where_a_parts.append(
                "sn_a.id IN (SELECT child_id FROM subject_edges WHERE parent_id = ?)"
            )
            params_a.append(parent_node_a_id)
        if parent_node_b_id is not None:
            where_b_parts.append(
                "sn_b.id IN (SELECT child_id FROM subject_edges WHERE parent_id = ?)"
            )
            params_b.append(parent_node_b_id)

        # Param order follows placeholder order in the SQL below:
        # sn_a join, sn_b join, the session scope, then HAVING.
        params = params_a + params_b + [
            exam_context_id, self.user_id, min_entries
        ]
        where_a_clause = " AND ".join(where_a_parts)
        where_b_clause = " AND ".join(where_b_parts)

        return self.conn.execute(f"""
            SELECT
                esm_a.subject_node_id as dim_a_hierarchy_id,
                sn_a.name as dim_a_value,
                esm_b.subject_node_id as dim_b_hierarchy_id,
                sn_b.name as dim_b_value,
                COUNT(DISTINCT esm_a.question_entry_id) as count,
                ROUND(AVG(qe.perceived_difficulty), 2) as avg_difficulty
            FROM entry_subject_mappings esm_a
            INNER JOIN entry_subject_mappings esm_b ON esm_a.question_entry_id = esm_b.question_entry_id
            INNER JOIN subject_nodes sn_a ON sn_a.id = esm_a.subject_node_id AND {where_a_clause}
            INNER JOIN subject_nodes sn_b ON sn_b.id = esm_b.subject_node_id AND {where_b_clause}
            INNER JOIN question_entries qe ON qe.id = esm_a.question_entry_id
            INNER JOIN review_sessions rs ON rs.id = qe.review_session_id
            WHERE sn_a.status = 'active' AND sn_b.status = 'active'
            AND esm_a.mapping_type = 'primary'
            AND esm_b.mapping_type = 'primary'
            AND rs.exam_context_id = ?
            AND rs.user_id = ?{self.correct_and(include_correct)}
            GROUP BY esm_a.subject_node_id, esm_b.subject_node_id
            HAVING COUNT(DISTINCT esm_a.question_entry_id) >= ?
        """, tuple(params))

    def _cross_dimension_query_with_children(
        self,
        exam_context_id: int,
        dimension_a_id: int,
        dimension_b_id: int,
        level_type_a: Optional[str],
        level_type_b: Optional[str],
        parent_node_a_id: Optional[int],
        parent_node_b_id: Optional[int],
        min_entries: int,
        include_correct: bool = False,
    ):
        """Cross-dimension query with recursive descendant aggregation.

        **This query DOES aggregate up a hierarchy.** ``dim_a_tree`` and
        ``dim_b_tree`` are recursive CTEs walking ``subject_edges`` from
        each display-level root down to every descendant, and the outer
        SELECT groups by ``root_id`` — so an entry tagged on a leaf is
        counted in its ancestor's cell. That is the discriminator that
        makes POLYHIERARCHY_MIGRATION §5.4 applicable here (and
        inapplicable to the non-aggregating
        ``_cross_dimension_query_direct``).

        Four defects, all fixed here:

        1. **§5.4 ignored.** A leaf with two parents inside the dimension
           rolled up into both roots even when the student had said which
           parent they meant. ``a_hits``/``b_hits`` now apply the
           two-branch rule per root: an entry reaches a root when its
           ``primary_parent_id`` is NULL (OMOP §5.3, all ancestors), when
           the root *is* the tagged node (a node's own tags are its own
           mistakes regardless of context — same rule
           ``_aggregate_hierarchy_counts`` uses), or when the chosen
           parent is itself inside that root's subtree.
        2. **No ``mapping_type`` filter** on either axis, so secondary
           "also tested" tags counted as mistakes — multiplicatively,
           since both axes were unfiltered.
        3. **No scoping at all.** The function contained zero references
           to ``review_sessions``, so every other user's and every other
           exam's entries leaked into the heatmap — and from there into
           ``detect_interaction_effects`` and
           ``get_weighted_study_recommendations``.
        4. **Legacy ``sn.parent_id``** in the drill-down seeds; now
           ``subject_edges``.

        UNION (not UNION ALL) is kept as cycle defence, and DISTINCT in
        ``matched_entries`` still collapses a leaf reachable through
        several paths to one count per (root_a, root_b) bucket.
        Cross-dimensional polyhierarchy remains OUT OF SCOPE (§2 plan):
        the dual-CTE shape and the seed's ``dimension_id`` filter are
        unchanged.
        """
        # Build seed WHERE clauses for each dimension's CTE
        seed_a_parts = ["sn.dimension_id = ?", "sn.status = 'active'"]
        seed_b_parts = ["sn.dimension_id = ?", "sn.status = 'active'"]
        params_a = [dimension_a_id]
        params_b = [dimension_b_id]

        if level_type_a:
            seed_a_parts.append("sn.level_type = ?")
            params_a.append(level_type_a)
        if level_type_b:
            seed_b_parts.append("sn.level_type = ?")
            params_b.append(level_type_b)

        if parent_node_a_id is not None:
            seed_a_parts.append(
                "sn.id IN (SELECT child_id FROM subject_edges WHERE parent_id = ?)"
            )
            params_a.append(parent_node_a_id)
        if parent_node_b_id is not None:
            seed_b_parts.append(
                "sn.id IN (SELECT child_id FROM subject_edges WHERE parent_id = ?)"
            )
            params_b.append(parent_node_b_id)

        seed_a_clause = " AND ".join(seed_a_parts)
        seed_b_clause = " AND ".join(seed_b_parts)

        # Params order follows placeholder order in the SQL below:
        # seed_a, seed_b, the session scope in matched_entries, HAVING.
        params = params_a + params_b + [
            exam_context_id, self.user_id, min_entries
        ]

        return self.conn.execute(f"""
            WITH RECURSIVE
            dim_a_tree AS (
                SELECT sn.id as root_id, sn.id as descendant_id
                FROM subject_nodes sn
                WHERE {seed_a_clause}
                UNION
                SELECT t.root_id, child.id
                FROM dim_a_tree t
                JOIN subject_edges se ON se.parent_id = t.descendant_id
                JOIN subject_nodes child ON child.id = se.child_id
                WHERE child.status = 'active'
            ),
            dim_b_tree AS (
                SELECT sn.id as root_id, sn.id as descendant_id
                FROM subject_nodes sn
                WHERE {seed_b_clause}
                UNION
                SELECT t.root_id, child.id
                FROM dim_b_tree t
                JOIN subject_edges se ON se.parent_id = t.descendant_id
                JOIN subject_nodes child ON child.id = se.child_id
                WHERE child.status = 'active'
            ),
            -- §5.4 per root: which entries may this root draw? The LEFT
            -- JOIN asks "is the parent the student chose inside this
            -- root's own subtree?" without a correlated sub-select.
            a_hits AS (
                SELECT DISTINCT ta.root_id AS root_id,
                                esm.question_entry_id AS entry_id
                FROM entry_subject_mappings esm
                INNER JOIN dim_a_tree ta ON ta.descendant_id = esm.subject_node_id
                LEFT JOIN dim_a_tree tp
                    ON tp.root_id = ta.root_id
                   AND tp.descendant_id = esm.primary_parent_id
                WHERE esm.mapping_type = 'primary'
                  AND (esm.primary_parent_id IS NULL
                       OR esm.subject_node_id = ta.root_id
                       OR tp.root_id IS NOT NULL)
            ),
            b_hits AS (
                SELECT DISTINCT tb.root_id AS root_id,
                                esm.question_entry_id AS entry_id
                FROM entry_subject_mappings esm
                INNER JOIN dim_b_tree tb ON tb.descendant_id = esm.subject_node_id
                LEFT JOIN dim_b_tree tp
                    ON tp.root_id = tb.root_id
                   AND tp.descendant_id = esm.primary_parent_id
                WHERE esm.mapping_type = 'primary'
                  AND (esm.primary_parent_id IS NULL
                       OR esm.subject_node_id = tb.root_id
                       OR tp.root_id IS NOT NULL)
            ),
            matched_entries AS (
                SELECT DISTINCT ah.root_id as root_a, bh.root_id as root_b,
                                ah.entry_id as entry_id
                FROM a_hits ah
                INNER JOIN b_hits bh ON bh.entry_id = ah.entry_id
                INNER JOIN question_entries qe ON qe.id = ah.entry_id
                INNER JOIN review_sessions rs ON rs.id = qe.review_session_id
                WHERE rs.exam_context_id = ?
                  AND rs.user_id = ?{self.correct_and(include_correct)}
            )
            SELECT
                me.root_a as dim_a_hierarchy_id, sn_a.name as dim_a_value,
                me.root_b as dim_b_hierarchy_id, sn_b.name as dim_b_value,
                COUNT(DISTINCT me.entry_id) as count,
                ROUND(AVG(qe.perceived_difficulty), 2) as avg_difficulty
            FROM matched_entries me
            INNER JOIN subject_nodes sn_a ON sn_a.id = me.root_a
            INNER JOIN subject_nodes sn_b ON sn_b.id = me.root_b
            INNER JOIN question_entries qe ON qe.id = me.entry_id
            GROUP BY me.root_a, me.root_b
            HAVING COUNT(DISTINCT me.entry_id) >= ?
        """, tuple(params))
        # TODO (P2.5): Graph switchover deferred for _cross_dimension_query_with_children.
        # This complex aggregation (dual CTE + GROUP BY + HAVING) needs a
        # dedicated graph query with careful testing before it can be switched.
        # SQLite remains primary for now.

    def _get_filtered_dimension_nodes(
        self,
        exam_context_id: int,
        dimension_id: int,
        level_type: Optional[str] = None,
        parent_node_id: Optional[int] = None
    ) -> List[Dict[str, Any]]:
        """
        Get dimension nodes with optional level_type and parent filtering.

        Args:
            exam_context_id: ID of the exam context
            dimension_id: ID of the dimension
            level_type: Optional filter by hierarchy level (e.g., 'System')
            parent_node_id: Optional filter to children of this node

        Returns:
            List of filtered subject node dicts

        This builds the *axes* of the cross-dimension heatmap (and the
        scope dropdown). It counts nothing and aggregates nothing, so
        §5.4 does not apply — but ``parent_node_id`` used to filter on
        the legacy ``subject_nodes.parent_id``, which gave each node
        exactly one parent. A node attached to the drill-down parent only
        through ``subject_edges`` was simply absent from that axis, so
        its cells could never render. Now sourced from ``subject_edges``.

        The returned ``parent_id`` column is the legacy one and is kept
        only for payload compatibility; nothing in the heatmap reads it.
        """
        where_parts = [
            "exam_context = (SELECT exam_name FROM exam_contexts WHERE id = ?)",
            "dimension_id = ?",
            "status = 'active'"
        ]
        params = [exam_context_id, dimension_id]

        if level_type:
            where_parts.append("level_type = ?")
            params.append(level_type)

        if parent_node_id is not None:
            where_parts.append(
                "id IN (SELECT child_id FROM subject_edges WHERE parent_id = ?)"
            )
            params.append(parent_node_id)

        where_clause = " AND ".join(where_parts)

        cursor = self.conn.execute(f"""
            SELECT id, name, parent_id, level_type
            FROM subject_nodes
            WHERE {where_clause}
            ORDER BY sort_order, name
        """, tuple(params))

        columns = [desc[0] for desc in cursor.description]
        return [dict(zip(columns, row)) for row in cursor.fetchall()]

    def get_dimension_nodes(
        self,
        exam_context_id: int,
        dimension_id: int,
        level_type: Optional[str] = None,
        parent_node_id: Optional[int] = None
    ) -> List[Dict[str, Any]]:
        """Public wrapper for _get_filtered_dimension_nodes.
        Used by scope dropdown to list parent-level nodes."""
        return self._get_filtered_dimension_nodes(
            exam_context_id, dimension_id, level_type, parent_node_id
        )

    def get_hierarchy_levels_for_dimension(
        self,
        exam_context_id: int,
        dimension_id: int
    ) -> Dict[str, Any]:
        """
        Get available hierarchy levels for a dimension with counts.

        This helps populate level selector dropdowns in the UI.

        Args:
            exam_context_id: ID of the exam context
            dimension_id: ID of the dimension

        Returns:
            Dict with dimension info and levels array:
            {
                'dimension_id': int,
                'dimension_name': str,
                'levels': [
                    {'level_type': 'System', 'count': 27, 'depth': 0},
                    {'level_type': 'Subsystem', 'count': 214, 'depth': 1},
                    ...
                ]
            }
        """
        dimension = self.get_dimension(dimension_id)
        if not dimension:
            return {'dimension_id': dimension_id, 'dimension_name': '', 'levels': []}

        counts = self.fetchall("""
            SELECT level_type, COUNT(*) AS count
            FROM subject_nodes
            WHERE exam_context = (SELECT exam_name FROM exam_contexts WHERE id = ?)
            AND dimension_id = ?
            AND status = 'active'
            GROUP BY level_type
        """, (exam_context_id, dimension_id))

        # Order (#818, owner's decision 2026-10-14): the exam's own level list
        # first, as set in its setup; a name not in that list after it, by
        # how far down this dimension's tree its subjects sit. This was a
        # CASE over five built-in names with every other name tied, so a
        # dimension whose top level is called anything else could open its
        # pickers on a lower level. A new exam's default list is those same
        # five names in that order, so such an exam orders as it always did.
        listed = {}
        for level in self.get_hierarchy_levels(exam_context_id):
            listed.setdefault(level.level_name, level.level_order)
        depth_of = self._level_depths(exam_context_id, dimension_id)

        def key(row):
            name = row['level_type']
            if name in listed:
                return (0, listed[name], 0, '')
            return (1, 0, depth_of.get(name, float('inf')), name or '')

        levels = []
        for idx, row in enumerate(sorted(counts, key=key)):
            levels.append({
                'level_type': row['level_type'],
                'count': row['count'],
                'depth': idx
            })

        return {
            'dimension_id': dimension_id,
            'dimension_name': dimension['name'],
            'levels': levels
        }

    def _level_depths(self, exam_context_id: int, dimension_id: int) -> Dict[str, int]:
        """For each level name in a dimension, the shallowest depth at which
        one of its subjects sits, counted from that dimension's roots (#818).

        A root is an active subject with no edge from an active parent in the
        same dimension. Depth runs breadth-first through ``subject_edges``, so
        a subject under two parents takes its shallowest position. A subject
        reachable from no root has no depth, and a name with no reachable
        subject sorts last.
        """
        exam_name_sql = "(SELECT exam_name FROM exam_contexts WHERE id = ?)"
        nodes = {r['id']: r['level_type'] for r in self.fetchall(
            f"SELECT id, level_type FROM subject_nodes WHERE exam_context = {exam_name_sql}"
            " AND dimension_id = ? AND status = 'active'",
            (exam_context_id, dimension_id))}
        children: Dict[int, List[int]] = {}
        has_parent = set()
        for e in self.fetchall(
                "SELECT e.parent_id, e.child_id FROM subject_edges e"
                " JOIN subject_nodes c ON c.id = e.child_id WHERE c.dimension_id = ?",
                (dimension_id,)):
            if e['parent_id'] in nodes and e['child_id'] in nodes:
                children.setdefault(e['parent_id'], []).append(e['child_id'])
                has_parent.add(e['child_id'])
        depth = {n: 0 for n in nodes if n not in has_parent}
        frontier = list(depth)
        while frontier:
            nxt = []
            for n in frontier:
                for c in children.get(n, ()):
                    if c not in depth:
                        depth[c] = depth[n] + 1
                        nxt.append(c)
            frontier = nxt
        shallowest: Dict[str, int] = {}
        for n, d in depth.items():
            name = nodes[n]
            if name not in shallowest or d < shallowest[name]:
                shallowest[name] = d
        return shallowest

    def get_intersection_entries(
        self,
        exam_context_id: int,
        hierarchy_a_id: int,
        dimension_a_id: int,
        hierarchy_b_id: int,
        dimension_b_id: int,
        limit: int = 50,
        include_children: bool = True,
        include_correct: bool = False,
    ) -> List[Dict[str, Any]]:
        """
        Get entries at specific dimension intersection for drill-down.

        **SQLite is authoritative. Do not re-add a graph-first read
        here.** This used to call the graph's intersection query
        first (the "P2.5 graph-primary" optimisation) and return its
        answer whenever it was non-empty. Three independent reasons that
        was wrong, the same ones that removed the shortcut from
        ``_get_descendant_node_ids``:

        * The graph's ``HAS_CHILD`` edges were built by its ETL
          exclusively from the legacy ``subject_nodes.parent_id`` column,
          and ``EdgesMixin`` performed no graph dual-write — so a parent
          added through ``add_parent``/``add_edge`` never reached the
          graph.
        * The truthiness guard only caught a *totally* empty answer. A
          **partial** one is truthy and was trusted: a subject reachable
          through ``parent_id`` but not through its edge-only parent
          yields a non-empty, incomplete set, and the function returned
          it.
        * The graph had no ``mapping_type`` concept and no
          ``primary_parent_id`` property on ``TAGGED_TO``, so the
          mapping-type filter and §5.4 below are not merely skipped on
          that path — they are unrepresentable on it.

        The graph's read-ready flag defaulted to True, so the shortcut
        firing would have silently reverted every fix in this function.
        The graph layer was removed entirely in #1007 Wave 0
        (2026-11-15); this note is kept as the record of why SQLite is
        the only read path.

        Args:
            exam_context_id: ID of the exam context
            hierarchy_a_id: Hierarchy node ID in dimension A
            dimension_a_id: Dimension A ID
            hierarchy_b_id: Hierarchy node ID in dimension B
            dimension_b_id: Dimension B ID
            limit: Maximum entries to return
            include_children: If True, include entries tagged to descendant nodes
            include_correct: List questions logged as answered correctly too
                (#831), as the heatmap cell this opens does. False, the
                default, lists mistakes, so the list matches the cell.

        Returns:
            List of entry dicts at this intersection

        The ``include_children`` branch **aggregates** (two recursive CTEs
        over ``subject_edges``), so POLYHIERARCHY_MIGRATION §5.4 applies —
        and it was absent, which §8.1 of the plan names explicitly as an
        outstanding item. The ``include_children=False`` branch matches
        ``esm.subject_node_id`` exactly and does **not** aggregate, so
        §5.4 is inapplicable there.

        Both branches also lacked a ``mapping_type`` filter (secondary
        "also tested" tags were returned as mistakes) and, although they
        joined ``review_sessions``, they did so only to SELECT
        ``rs.session_name`` — there was no ``rs.user_id`` or
        ``rs.exam_context_id`` predicate, so another user's or another
        exam's entries could be listed.
        """
        if include_children:
            # Polyhierarchy migration: descend via subject_edges with
            # UNION dedup. Both inner CTEs walk the junction table; the
            # outer SELECT keeps DISTINCT on qe.id so a leaf reachable
            # through multiple paths still only counts once.
            #
            # §5.4, per axis: an entry in the subtree is listed when the
            # student never disambiguated it (NULL — every ancestor),
            # when it is tagged on the intersection node itself (its own
            # tags are its own mistakes whichever branch they roll
            # through), or when the parent they chose is inside this
            # subtree.
            query = f"""
                WITH RECURSIVE descendants_a AS (
                    SELECT id FROM subject_nodes WHERE id = ? AND status = 'active'
                    UNION
                    SELECT sn.id FROM subject_nodes sn
                    JOIN subject_edges se ON se.child_id = sn.id
                    JOIN descendants_a d ON se.parent_id = d.id
                    WHERE sn.status = 'active'
                ),
                descendants_b AS (
                    SELECT id FROM subject_nodes WHERE id = ? AND status = 'active'
                    UNION
                    SELECT sn.id FROM subject_nodes sn
                    JOIN subject_edges se ON se.child_id = sn.id
                    JOIN descendants_b d ON se.parent_id = d.id
                    WHERE sn.status = 'active'
                )
                SELECT DISTINCT
                    qe.id,
                    qe.user_answer,
                    qe.correct_answer,
                    qe.reflection,
                    qe.perceived_difficulty,
                    qe.created_at,
                    rs.session_name
                FROM question_entries qe
                INNER JOIN entry_subject_mappings esm_a ON esm_a.question_entry_id = qe.id
                INNER JOIN entry_subject_mappings esm_b ON esm_b.question_entry_id = qe.id
                INNER JOIN subject_nodes sn_a ON sn_a.id = esm_a.subject_node_id AND sn_a.dimension_id = ?
                INNER JOIN subject_nodes sn_b ON sn_b.id = esm_b.subject_node_id AND sn_b.dimension_id = ?
                INNER JOIN review_sessions rs ON rs.id = qe.review_session_id
                WHERE esm_a.mapping_type = 'primary'
                AND esm_b.mapping_type = 'primary'
                AND esm_a.subject_node_id IN (SELECT id FROM descendants_a)
                AND (esm_a.primary_parent_id IS NULL
                     OR esm_a.subject_node_id = ?
                     OR esm_a.primary_parent_id IN (SELECT id FROM descendants_a))
                AND esm_b.subject_node_id IN (SELECT id FROM descendants_b)
                AND (esm_b.primary_parent_id IS NULL
                     OR esm_b.subject_node_id = ?
                     OR esm_b.primary_parent_id IN (SELECT id FROM descendants_b))
                AND rs.exam_context_id = ?
                AND rs.user_id = ?{self.correct_and(include_correct)}
                ORDER BY qe.created_at DESC
                LIMIT ?
            """
            cursor = self.conn.execute(
                query,
                (hierarchy_a_id, hierarchy_b_id,
                 dimension_a_id, dimension_b_id,
                 hierarchy_a_id, hierarchy_b_id,
                 exam_context_id, self.user_id, limit)
            )
        else:
            cursor = self.conn.execute(f"""
                SELECT DISTINCT
                    qe.id,
                    qe.user_answer,
                    qe.correct_answer,
                    qe.reflection,
                    qe.perceived_difficulty,
                    qe.created_at,
                    rs.session_name
                FROM question_entries qe
                INNER JOIN entry_subject_mappings esm_a ON esm_a.question_entry_id = qe.id
                INNER JOIN entry_subject_mappings esm_b ON esm_b.question_entry_id = qe.id
                INNER JOIN subject_nodes sn_a ON sn_a.id = esm_a.subject_node_id AND sn_a.dimension_id = ?
                INNER JOIN subject_nodes sn_b ON sn_b.id = esm_b.subject_node_id AND sn_b.dimension_id = ?
                INNER JOIN review_sessions rs ON rs.id = qe.review_session_id
                WHERE esm_a.mapping_type = 'primary'
                AND esm_b.mapping_type = 'primary'
                AND esm_a.subject_node_id = ?
                AND esm_b.subject_node_id = ?
                AND rs.exam_context_id = ?
                AND rs.user_id = ?{self.correct_and(include_correct)}
                ORDER BY qe.created_at DESC
                LIMIT ?
            """, (dimension_a_id, dimension_b_id, hierarchy_a_id, hierarchy_b_id,
                  exam_context_id, self.user_id, limit))

        columns = [desc[0] for desc in cursor.description]
        return [dict(zip(columns, row)) for row in cursor.fetchall()]

    def get_triple_dimension_performance(
        self,
        exam_context_id: int,
        dim_a_id: int,
        dim_b_id: int,
        dim_c_id: int,
        min_entries: int = 1,
        limit: int = 10,
        include_correct: bool = False,
    ) -> List[Dict[str, Any]]:
        """
        Get ranked 3-way dimension combinations (weakest first).

        Mistakes only unless ``include_correct`` (#831).

        Note: This method counts DIRECT mappings only. Entries tagged to child
        nodes are not aggregated to parent nodes. This keeps the analysis focused
        on specific topic combinations rather than broad category overlaps.

        Args:
            exam_context_id: ID of the exam context
            dim_a_id: First dimension ID
            dim_b_id: Second dimension ID
            dim_c_id: Third dimension ID
            min_entries: Minimum entries for combination to be included
            limit: Maximum combinations to return

        Returns:
            List of 3-way combinations ranked by count (highest first)

        **This query does NOT aggregate up a hierarchy** — it says so in
        the note above, and the SQL confirms it: three direct
        ``sn.id = esm.subject_node_id`` joins and a GROUP BY on the three
        ``subject_node_id`` columns, with no ancestor walk. §5.4 is
        therefore inapplicable; ``primary_parent_id`` cannot change a
        direct per-node count.

        It was missing ``mapping_type = 'primary'`` on all three axes
        (secondary "also tested" tags counted, multiplicatively) and had
        no ``review_sessions`` join at all, so another user's or another
        exam's entries counted. Both fixed.
        """
        # Uses entry_subject_mappings to find entries with subjects in all three dimensions
        cursor = self.conn.execute(f"""
            SELECT
                sn_a.name as dim_a_value,
                sn_b.name as dim_b_value,
                sn_c.name as dim_c_value,
                esm_a.subject_node_id as dim_a_hierarchy_id,
                esm_b.subject_node_id as dim_b_hierarchy_id,
                esm_c.subject_node_id as dim_c_hierarchy_id,
                COUNT(DISTINCT esm_a.question_entry_id) as count,
                ROUND(AVG(qe.perceived_difficulty), 2) as avg_difficulty
            FROM entry_subject_mappings esm_a
            INNER JOIN entry_subject_mappings esm_b ON esm_a.question_entry_id = esm_b.question_entry_id
            INNER JOIN entry_subject_mappings esm_c ON esm_a.question_entry_id = esm_c.question_entry_id
            INNER JOIN subject_nodes sn_a ON sn_a.id = esm_a.subject_node_id AND sn_a.dimension_id = ?
            INNER JOIN subject_nodes sn_b ON sn_b.id = esm_b.subject_node_id AND sn_b.dimension_id = ?
            INNER JOIN subject_nodes sn_c ON sn_c.id = esm_c.subject_node_id AND sn_c.dimension_id = ?
            INNER JOIN question_entries qe ON qe.id = esm_a.question_entry_id
            INNER JOIN review_sessions rs ON rs.id = qe.review_session_id
            WHERE esm_a.mapping_type = 'primary'
            AND esm_b.mapping_type = 'primary'
            AND esm_c.mapping_type = 'primary'
            AND rs.exam_context_id = ?
            AND rs.user_id = ?{self.correct_and(include_correct)}
            GROUP BY esm_a.subject_node_id, esm_b.subject_node_id, esm_c.subject_node_id
            HAVING COUNT(DISTINCT esm_a.question_entry_id) >= ?
            ORDER BY count DESC
            LIMIT ?
        """, (dim_a_id, dim_b_id, dim_c_id, exam_context_id, self.user_id,
              min_entries, limit))

        results = []
        for row in cursor.fetchall():
            results.append({
                'dim_a_value': row[0],
                'dim_b_value': row[1],
                'dim_c_value': row[2],
                'dim_a_hierarchy_id': row[3],
                'dim_b_hierarchy_id': row[4],
                'dim_c_hierarchy_id': row[5],
                'count': row[6] or 0,
                'avg_difficulty': row[7] or 0,
                'combination': f"{row[0]} \u00d7 {row[1]} \u00d7 {row[2]}"
            })

        return results

    def detect_interaction_effects(
        self,
        exam_context_id: int,
        dimension_a_id: int,
        dimension_b_id: int,
        threshold: float = 0.10,
        include_correct: bool = False,
    ) -> List[Dict[str, Any]]:
        """
        Detect where A x B differs from expected (avg of A and B marginals).

        An interaction effect exists when performance at the intersection
        differs significantly from what would be expected based on individual
        dimension performance.

        Args:
            exam_context_id: ID of the exam context
            dimension_a_id: First dimension ID
            dimension_b_id: Second dimension ID
            threshold: Minimum interaction magnitude to report
            include_correct: Count questions logged as answered correctly
                too (#831), in the marginals, the cells and the denominator
                alike. False, the default, counts mistakes only.

        Returns:
            List of detected interaction effects with severity
        """
        # Get marginal (individual dimension) performance
        dim_a_perf = self.get_dimension_performance(
            exam_context_id, dimension_a_id, include_correct=include_correct)
        dim_b_perf = self.get_dimension_performance(
            exam_context_id, dimension_b_id, include_correct=include_correct)

        if not dim_a_perf['nodes'] or not dim_b_perf['nodes']:
            return []

        # Create lookup for marginal rates.
        #
        # The denominator is a flat COUNT over question_entries with no
        # ancestor walk, so §5.4 is inapplicable to it (the marginals it
        # divides come from get_dimension_performance, which does
        # aggregate and does honour §5.4). It filtered exam_context_id
        # but not user_id, so on a shared database every other user's
        # entries inflated the denominator and shrank every interaction.
        total_entries = 0
        cursor = self.conn.execute(f"""
            SELECT COUNT(DISTINCT id) FROM question_entries
            WHERE {'1' if include_correct else 'is_correct = 0'}
              AND review_session_id IN (
                SELECT id FROM review_sessions
                WHERE exam_context_id = ? AND user_id = ?
            )
        """, (exam_context_id, self.user_id))
        row = cursor.fetchone()
        total_entries = row[0] if row else 0

        if total_entries == 0:
            return []

        dim_a_rates = {n['hierarchy_id']: n['total_entries'] / total_entries
                       for n in dim_a_perf['nodes']}
        dim_b_rates = {n['hierarchy_id']: n['total_entries'] / total_entries
                       for n in dim_b_perf['nodes']}

        # Get actual intersection performance
        cross_perf = self.get_cross_dimension_performance(
            exam_context_id, dimension_a_id, dimension_b_id, min_entries=1,
            include_correct=include_correct,
        )

        interactions = []
        for cell in cross_perf['matrix']:
            dim_a_hid = cell['dim_a_hierarchy_id']
            dim_b_hid = cell['dim_b_hierarchy_id']
            actual_count = cell['count']
            actual_rate = actual_count / total_entries if total_entries > 0 else 0

            # Expected rate = product of marginal rates (independence assumption)
            expected_rate = dim_a_rates.get(dim_a_hid, 0) * dim_b_rates.get(dim_b_hid, 0)
            expected_count = expected_rate * total_entries

            if expected_count > 0:
                interaction = (actual_count - expected_count) / expected_count

                if abs(interaction) >= threshold:
                    severity = 'high' if abs(interaction) >= 0.5 else 'medium' if abs(interaction) >= 0.25 else 'low'
                    interactions.append({
                        'dim_a_value': cell['dim_a_value'],
                        'dim_b_value': cell['dim_b_value'],
                        'dim_a_hierarchy_id': dim_a_hid,
                        'dim_b_hierarchy_id': dim_b_hid,
                        'expected': round(expected_count, 1),
                        'actual': actual_count,
                        'interaction': round(interaction, 3),
                        'severity': severity,
                        'direction': 'over' if interaction > 0 else 'under'
                    })

        # Sort by absolute interaction magnitude
        interactions.sort(key=lambda x: abs(x['interaction']), reverse=True)
        return interactions

    def get_mistake_type_by_dimension(
        self,
        exam_context_id: int,
        dimension_id: int,
        include_correct: bool = False,
    ) -> Dict[str, Any]:
        """
        Get mistake type breakdown per dimension value for stacked bar chart.

        Mistakes only unless ``include_correct`` (#831).

        Args:
            exam_context_id: ID of the exam context
            dimension_id: ID of the dimension

        Returns:
            Dict with dimension values and their mistake type distributions

        **This query does NOT aggregate up a hierarchy** — one direct
        ``sn.id = esm.subject_node_id`` join, GROUP BY ``sn.id, t.id``, no
        recursion and no ancestor walk. §5.4 is inapplicable: the count
        of mistake types on node N does not depend on which parent N's
        entries roll through.

        It was missing ``mapping_type = 'primary'`` (secondary tags
        counted) and had no ``review_sessions`` join at all, so entries
        from other users and other exams appeared in the bars. Both
        fixed.
        """
        dimension = self.get_dimension(dimension_id)
        if not dimension:
            return {'dimension_name': '', 'values': [], 'mistake_types': []}

        # Get mistake types distribution by dimension value
        # Uses entry_subject_mappings to link entries to dimension subjects
        cursor = self.conn.execute(f"""
            SELECT
                sn.name as dim_value,
                sn.id as hierarchy_id,
                t.tag_name as mistake_type,
                t.color_hex,
                COUNT(DISTINCT esm.question_entry_id) as count
            FROM entry_subject_mappings esm
            INNER JOIN subject_nodes sn ON sn.id = esm.subject_node_id AND sn.dimension_id = ?
            INNER JOIN entry_tags et ON et.question_entry_id = esm.question_entry_id
            INNER JOIN tags t ON t.id = et.tag_id
            INNER JOIN question_entries qe ON qe.id = esm.question_entry_id
            INNER JOIN review_sessions rs ON rs.id = qe.review_session_id
            WHERE t.tag_category = 'mistake_type'
            AND esm.mapping_type = 'primary'
            AND rs.exam_context_id = ?
            AND rs.user_id = ?{self.correct_and(include_correct)}
            GROUP BY sn.id, t.id
            ORDER BY sn.name, count DESC
        """, (dimension_id, exam_context_id, self.user_id))

        # Organize data by dimension value
        values_data = {}
        all_mistake_types = set()

        for row in cursor.fetchall():
            dim_value = row[0]
            hierarchy_id = row[1]
            mistake_type = row[2]
            color = row[3]
            count = row[4]

            if dim_value not in values_data:
                values_data[dim_value] = {
                    'name': dim_value,
                    'hierarchy_id': hierarchy_id,
                    'mistake_types': {}
                }

            values_data[dim_value]['mistake_types'][mistake_type] = {
                'count': count,
                'color': color
            }
            all_mistake_types.add(mistake_type)

        return {
            'dimension_name': dimension['name'],
            'dimension_id': dimension_id,
            'values': list(values_data.values()),
            'mistake_types': list(all_mistake_types)
        }

    def get_weighted_study_recommendations(
        self,
        exam_context_id: int,
        limit: int = 10,
        dimension_a_id: Optional[int] = None,
        dimension_b_id: Optional[int] = None,
        level_type_a: Optional[str] = None,
        level_type_b: Optional[str] = None,
        parent_node_a_id: Optional[int] = None,
        parent_node_b_id: Optional[int] = None,
        include_correct: bool = False,
    ) -> List[Dict[str, Any]]:
        """
        Generate priority-ranked study recommendations.

        Priority = weight x gap x context_penalty
        - weight: the average of the two subjects' weight midpoints, 5 for a
          subject with none (ranking only; never reported)
        - gap: the cell's share of the entries in the grid
        - context_penalty: from the cell's average difficulty, 0.8 at 2 to
          1.4 at 5. It said "multiplier for recent mistakes" until #824;
          nothing here reads a date.

        The cells ranked are the cross-dimension heatmap's (#824): the same
        two dimensions, levels and drill-down parents the student is looking
        at. It used to ask for the first two dimensions with NO level, which
        put every subject at every depth on both axes -- a system ranked
        against its own topics, one mistake in each of their pairs -- the
        query #799 fixed for the heatmap. A level the caller does not name is
        the dimension's top one, never "all of them".

        Args:
            exam_context_id: ID of the exam context
            limit: Maximum recommendations to return
            dimension_a_id / dimension_b_id: default the exam's first two
            level_type_a / level_type_b: default each dimension's top level
                (unless a parent is given, which scopes by itself)
            parent_node_a_id / parent_node_b_id: a heatmap drill-down
            include_correct: rank the heatmap's cells as the heatmap counts
                them (#831); False, the default, ranks mistakes.

        Returns:
            List of recommendations with priority scores
        """
        # Check if exam uses dimensions
        if not self.exam_uses_dimensions(exam_context_id):
            return []

        # Get dimensions for this exam
        dimensions = self.get_exam_dimensions(exam_context_id)
        if len(dimensions) < 2:
            return []

        dim_a_id = dimension_a_id or dimensions[0]['id']
        dim_b_id = dimension_b_id or dimensions[1]['id']
        if dim_a_id == dim_b_id:
            return []
        if level_type_a is None and parent_node_a_id is None:
            level_type_a = self._top_level_type(exam_context_id, dim_a_id)
        if level_type_b is None and parent_node_b_id is None:
            level_type_b = self._top_level_type(exam_context_id, dim_b_id)

        cross_perf = self.get_cross_dimension_performance(
            exam_context_id, dim_a_id, dim_b_id, min_entries=2,
            level_type_a=level_type_a, level_type_b=level_type_b,
            parent_node_a_id=parent_node_a_id, parent_node_b_id=parent_node_b_id,
            include_correct=include_correct,
        )

        # Get weights for subjects
        dim_a_nodes = self.get_hierarchy_nodes_by_dimension(exam_context_id, dim_a_id)
        dim_b_nodes = self.get_hierarchy_nodes_by_dimension(exam_context_id, dim_b_id)

        # A subject with no recorded weight is LEFT OUT of these maps rather
        # than given a number (#469). `SELECT *` means both keys are always
        # present and are None when unset, so `n.get(key, 0)` never applied
        # its default and `None / 2` raised -- on the default state of every
        # new exam. Left out, such a subject reaches the `.get(id, 5)` fallback
        # below exactly as a subject missing from the map always has, so the
        # ranking is unchanged in kind; nothing here invents a weight, and
        # nothing rescales one (#64).
        weights_a = self._weight_midpoints(dim_a_nodes)
        weights_b = self._weight_midpoints(dim_b_nodes)

        total_entries = cross_perf['total'] or 1
        recommendations = []

        for cell in cross_perf['matrix']:
            dim_a_hid = cell['dim_a_hierarchy_id']
            dim_b_hid = cell['dim_b_hierarchy_id']
            count = cell['count']

            # Calculate weight (average of both dimensions). A side with no
            # recorded weight uses the long-standing fallback of 5 for RANKING
            # only; the weight REPORTED for display is None unless both sides
            # have a real one, so the page never prints the fallback as if it
            # were the student's figure (#469).
            weight = (weights_a.get(dim_a_hid, 5) + weights_b.get(dim_b_hid, 5)) / 2
            known = dim_a_hid in weights_a and dim_b_hid in weights_b

            # Calculate gap (mistake rate)
            gap = count / total_entries

            # Context penalty (higher difficulty = more penalty)
            avg_diff = cell.get('avg_difficulty', 3) or 3
            context_penalty = 1 + (avg_diff - 3) * 0.2  # 0.8 to 1.4

            # Priority score
            priority = weight * gap * context_penalty

            recommendations.append({
                'combination': f"{cell['dim_a_value']} \u00d7 {cell['dim_b_value']}",
                'dim_a_value': cell['dim_a_value'],
                'dim_b_value': cell['dim_b_value'],
                'dim_a_hierarchy_id': dim_a_hid,
                'dim_b_hierarchy_id': dim_b_hid,
                'count': count,
                'priority_score': round(priority, 3),
                'weight': round(weight, 1) if known else None,
                'gap': round(gap, 3),
                'avg_difficulty': avg_diff,
                'recommendation': self._generate_recommendation_text(
                    cell['dim_a_value'], cell['dim_b_value'], count, avg_diff
                )
            })

        # Sort by priority score (highest first)
        recommendations.sort(key=lambda x: x['priority_score'], reverse=True)
        return recommendations[:limit]

    def _top_level_type(self, exam_context_id: int, dimension_id: int) -> Optional[str]:
        """The first level the heatmap's level picker offers (#824), so a
        caller that names no level ranks what that picker starts on."""
        levels = self.get_hierarchy_levels_for_dimension(
            exam_context_id, dimension_id).get('levels') or []
        return levels[0]['level_type'] if levels else None

    @staticmethod
    def _weight_midpoints(nodes) -> Dict[int, float]:
        """``{id: (low + high) / 2}`` for nodes with a recorded weight (#469).

        ``(low + high) / 2``, parenthesised: the expression this replaces was
        ``low + high / 2``, which printed an 11-15% band as 18.5%. A node with
        one bound uses that bound; a node with neither is omitted.
        """
        midpoints = {}
        for n in nodes:
            low, high = n.get('exam_weight_low'), n.get('exam_weight_high')
            if low is None and high is None:
                continue
            if low is None:
                low = high
            if high is None:
                high = low
            midpoints[n['id']] = (low + high) / 2
        return midpoints

    def _generate_recommendation_text(
        self,
        dim_a_value: str,
        dim_b_value: str,
        count: int,
        avg_difficulty: float
    ) -> str:
        """Generate human-readable recommendation text"""
        difficulty_label = 'challenging' if avg_difficulty >= 4 else 'moderate' if avg_difficulty >= 3 else 'manageable'
        return f"Focus on {dim_a_value} questions related to {dim_b_value}. You have {count} mistakes here with {difficulty_label} difficulty."

    def get_temporal_trends_by_dimension(
        self,
        exam_context_id: int,
        dimension_id: int,
        hierarchy_id: int = None,
        weeks: int = 12,
        include_correct: bool = False,
    ) -> Dict[str, Any]:
        """
        Get time series performance filtered by dimension.

        Mistakes only unless ``include_correct`` (#831).

        Args:
            exam_context_id: ID of the exam context
            dimension_id: ID of the dimension
            hierarchy_id: Optional specific hierarchy node ID
            weeks: Number of weeks to include

        Returns:
            Dict with weekly data points and trend info

        **Neither query aggregates up a hierarchy** — ``hierarchy_id``
        matches ``esm.subject_node_id`` exactly, and the unfiltered form
        just takes every node in the dimension. No recursion, no ancestor
        walk, so §5.4 is inapplicable: which parent an entry rolls
        through cannot change the week it was created in or whether its
        own subject is in this dimension.

        Both were missing ``mapping_type = 'primary'`` and had no
        ``review_sessions`` join at all, so the trend line mixed in other
        users' and other exams' entries. Both fixed.

        **Separate pre-existing defect, also fixed here:** the window was
        built as ``date('now', '-{weeks} weeks')``. SQLite has no
        ``weeks`` modifier — its date modifiers are days, hours, minutes,
        seconds, months and years — so that expression evaluated to
        **NULL**, ``qe.created_at >= NULL`` was NULL, and *both* queries
        returned zero rows unconditionally. This surface has always
        returned ``{'data': [], 'total': 0, 'trend': 'stable'}`` for every
        input. It had to be fixed to make any other filter here
        observable: a query that returns nothing cannot be shown to
        return the wrong thing. Converted to days.
        """
        dimension = self.get_dimension(dimension_id)
        if not dimension:
            return {'dimension_name': '', 'data': [], 'trend': 'stable'}

        # SQLite understands 'days', not 'weeks' (see docstring).
        window = f'-{int(weeks) * 7} days'

        # Build query based on whether specific hierarchy is requested
        # Uses entry_subject_mappings to link entries to dimension subjects
        correct_and = self.correct_and(include_correct)
        if hierarchy_id:
            cursor = self.conn.execute(f"""
                SELECT
                    strftime('%Y-%W', qe.created_at) as week,
                    COUNT(DISTINCT qe.id) as count,
                    ROUND(AVG(qe.perceived_difficulty), 2) as avg_difficulty
                FROM question_entries qe
                INNER JOIN entry_subject_mappings esm ON esm.question_entry_id = qe.id
                INNER JOIN subject_nodes sn ON sn.id = esm.subject_node_id AND sn.dimension_id = ?
                INNER JOIN review_sessions rs ON rs.id = qe.review_session_id
                WHERE esm.subject_node_id = ?
                AND esm.mapping_type = 'primary'
                AND rs.exam_context_id = ?
                AND rs.user_id = ?{correct_and}
                AND qe.created_at >= date('now', ?)
                GROUP BY week
                ORDER BY week
            """, (dimension_id, hierarchy_id, exam_context_id, self.user_id,
                  window))
        else:
            cursor = self.conn.execute(f"""
                SELECT
                    strftime('%Y-%W', qe.created_at) as week,
                    COUNT(DISTINCT qe.id) as count,
                    ROUND(AVG(qe.perceived_difficulty), 2) as avg_difficulty
                FROM question_entries qe
                INNER JOIN entry_subject_mappings esm ON esm.question_entry_id = qe.id
                INNER JOIN subject_nodes sn ON sn.id = esm.subject_node_id AND sn.dimension_id = ?
                INNER JOIN review_sessions rs ON rs.id = qe.review_session_id
                WHERE esm.mapping_type = 'primary'
                AND rs.exam_context_id = ?
                AND rs.user_id = ?{correct_and}
                AND qe.created_at >= date('now', ?)
                GROUP BY week
                ORDER BY week
            """, (dimension_id, exam_context_id, self.user_id, window))

        data = []
        counts = []
        for row in cursor.fetchall():
            count = row[1] or 0
            counts.append(count)
            data.append({
                'week': row[0],
                'count': count,
                'avg_difficulty': row[2] or 0
            })

        # Calculate trend
        trend = 'stable'
        if len(counts) >= 4:
            first_half = sum(counts[:len(counts)//2])
            second_half = sum(counts[len(counts)//2:])
            if second_half > first_half * 1.2:
                trend = 'increasing'
            elif second_half < first_half * 0.8:
                trend = 'decreasing'

        return {
            'dimension_name': dimension['name'],
            'dimension_id': dimension_id,
            'hierarchy_id': hierarchy_id,
            'data': data,
            'trend': trend,
            'total': sum(counts)
        }
