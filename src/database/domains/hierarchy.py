"""WIMI Subject hierarchy, weights, and question analysis operations."""

import json
import math
import uuid
from typing import Optional, List, Dict, Any, Callable, Mapping, Sequence, Tuple
from datetime import date
from decimal import Decimal
from ..base_db import DatabaseIntegrityError
from ..exceptions import (
    ValidationError,
    SubjectNodeError,
    QuestionAnalysisError,
    AllocationFeasibilityError,
)
from ..models import UserPreferences, SubjectNode, QuestionAnalysis, QuestionTopicAssignment, Tag, QuestionTag
from app_logging import ErrorCategory


# Default half-life (days) for the recency decay applied to mistake
# weights in ``HierarchyMixin.compute_weakness_scores``. Surfaced as a
# module-level constant so it can be tuned without touching call sites
# (per Stage 1 §"Open questions" of
# ``docs/planning/WEIGHT_ALLOCATION_IMPLEMENTATION_PLAN.md``).
_HALF_LIFE_DAYS = 90


class HierarchyMixin:
    """Mixin for subject hierarchy, weight management, and question analysis operations."""

    def create_subject_node(
        self,
        exam_context: str,
        name: str,
        level_type: str,
        parent_id: Optional[int] = None,
        exam_weight_low: Optional[float] = None,
        exam_weight_high: Optional[float] = None,
        exam_source: Optional[str] = None,
        sort_order: int = 1,
        outline_type: str = 'content',
        dimension_id: Optional[int] = None
    ) -> SubjectNode:
        """
        Create a subject node in the hierarchy.

        Args:
            exam_context: Exam code (e.g., 'SAT', 'GRE')
            name: Node name
            level_type: Hierarchy level (e.g., 'Domain', 'Topic')
            parent_id: Parent node ID for hierarchy
            exam_weight_low: Lower bound of exam weight percentage
            exam_weight_high: Upper bound of exam weight percentage
            exam_source: Source document for weights
            sort_order: Display order
            outline_type: Type of outline ('content', 'competency', etc.)
            dimension_id: Dimension ID for multi-dimensional exams (NULL for simple exams)

        Returns:
            Created SubjectNode object
        """
        # Checked here as well as by the table's
        # `UNIQUE(exam_context, name, parent_id)`, because that constraint
        # cannot see two ROOTS of the same name: `parent_id` is NULL in both
        # rows and SQLite treats NULLs as distinct in an index. So for roots
        # this query is the only duplicate check there is.
        #
        # **Scoped by dimension (#246).** A subject's identity is exam context
        # plus dimension, never the exam alone. The axes of a real blueprint
        # are overlapping partitions of one item pool -- USMLE publishes
        # Behavioral Health as both a System and a Discipline -- so a name
        # shared across axes is ordinary data, not a duplicate. Without the
        # dimension this refused the second one with "Subject node already
        # exists", from the tree editor as well as from an import.
        #
        # m020's index on the stable id already had this right
        # (`COALESCE(dimension_id, -1)`); this check predates dimensions and
        # was not revisited. `IS ?` rather than `COALESCE` because `IS` is
        # NULL-safe in a query -- the COALESCE there is only needed because an
        # index expression has no equivalent.
        if parent_id is None:
            existing = self.fetchone(
                "SELECT id FROM subject_nodes WHERE exam_context = ? AND name = ? "
                "AND parent_id IS NULL AND dimension_id IS ? AND status = 'active'",
                (exam_context, name, dimension_id)
            )
        else:
            existing = self.fetchone(
                "SELECT id FROM subject_nodes WHERE exam_context = ? AND name = ? "
                "AND parent_id = ? AND dimension_id IS ? AND status = 'active'",
                (exam_context, name, parent_id, dimension_id)
            )

        if existing:
            raise SubjectNodeError(
                f"Subject node already exists: {exam_context}/{name}"
            )

        try:
            with self.transaction():
                cursor = self.execute("""
                    INSERT INTO subject_nodes (
                        exam_context, name, parent_id, level_type, sort_order,
                        exam_weight_low, exam_weight_high, exam_source,
                        outline_type, dimension_id, status
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active')
                """, (
                    exam_context, name, parent_id, level_type, sort_order,
                    exam_weight_low, exam_weight_high, exam_source,
                    outline_type, dimension_id
                ))

                node_id = cursor.lastrowid

                # Polyhierarchy migration: also write a primary subject_edges
                # row so the new edge-based traversal helpers see this
                # parent-child relationship. Backward-compatible because
                # subject_nodes.parent_id is also still populated above; the
                # backfill in m004 created edges for all pre-migration rows.
                # Guard with a table-existence check so this is safe when
                # legacy DBs predate the migration.
                if parent_id is not None:
                    try:
                        self.execute(
                            """
                            INSERT OR IGNORE INTO subject_edges
                                (parent_id, child_id, is_primary, display_order)
                            VALUES (?, ?, TRUE, ?)
                            """,
                            (parent_id, node_id, sort_order or 0),
                        )
                    except Exception:
                        # subject_edges table may not exist on very old DBs;
                        # legacy parent_id traversal still works in that case.
                        pass

                if self.error_logger:
                    self.error_logger.debug(
                        f"Created subject node: {name} (ID: {node_id})",
                        category=ErrorCategory.DATABASE
                    )

                result_node = self.get_subject_node(node_id)

                return result_node

        except DatabaseIntegrityError as e:
            if "UNIQUE constraint failed" in str(e):
                raise SubjectNodeError(
                    f"Subject node already exists: {exam_context}/{name}"
                ) from e
            raise

    def get_subject_node(self, node_id: int) -> Optional[SubjectNode]:
        """Get subject node by ID.

        SQLite-primary (P2.5): graph lacks full SubjectNode fields (weights, etc.).
        """
        row = self.fetchone(
            "SELECT * FROM subject_nodes WHERE id = ? AND status = 'active'",
            (node_id,)
        )
        return SubjectNode.from_db_row(row) if row else None

    def get_subject_hierarchy(
        self,
        exam_context: str,
        parent_id: Optional[int] = None,
        include_weights: bool = True
    ) -> List[SubjectNode]:
        """
        Get subject hierarchy for an exam, walking ``subject_edges``.

        Polyhierarchy-aware: a node with multiple parent edges appears
        once under each parent. Non-primary appearances are flagged via
        ``SubjectNode.is_alias_appearance=True`` and do NOT recurse into
        their subtree (the canonical/primary appearance carries the
        children — duplicating subtrees under every alias parent would
        produce huge trees and isn't what the SNOMED-style renderer
        wants per ``docs/planning/POLYHIERARCHY_MIGRATION.md`` §7.1).

        A "root" is a node with no incoming ``subject_edges`` row. The
        legacy ``subject_nodes.parent_id`` column is intentionally
        ignored — the m004 migration backfilled an ``is_primary=TRUE``
        edge for every existing parent_id, so the edges table is the
        single source of truth post-migration.

        Args:
            exam_context: Exam code
            parent_id: Parent node id, or None for root nodes
            include_weights: Include weight information (currently
                always loaded; kept for API compatibility)

        Returns:
            List of SubjectNode objects
        """
        if parent_id is None:
            # Roots: nodes with no incoming edge **from an active parent**
            # (#260). The parent status join is load-bearing, not tidiness.
            #
            # This predicate used to be "no incoming edge at all", which made
            # a node whose every parent is archived render *nowhere*: not a
            # root, because it holds an edge; and not anybody's child, because
            # the traversal below starts from roots and an archived parent is
            # never one. #15 removes archived-parent-to-surviving-child edges
            # specifically to stop that state arising -- i.e. it was deleting
            # structure to satisfy this query. `dimensions.py`'s cascade root
            # finder always had the join; these two did not, and three
            # predicates answering the same question differently is how the
            # hole stayed open (#260, found while building #37's restore).
            query = """
                SELECT sn.*, 0 AS _is_alias_appearance
                FROM subject_nodes sn
                WHERE sn.exam_context = ?
                  AND sn.status = 'active'
                  AND NOT EXISTS (
                      SELECT 1 FROM subject_edges se
                      JOIN subject_nodes p ON p.id = se.parent_id
                      WHERE se.child_id = sn.id
                        AND p.status = 'active'
                  )
                ORDER BY sn.sort_order, sn.name
            """
            params: tuple = (exam_context,)
        else:
            # Children of `parent_id`: every edge from that parent,
            # including non-primary ones. Order by edge display_order
            # first so the renderer can lay out parents consistently.
            query = """
                SELECT
                    sn.*,
                    CASE WHEN se.is_primary THEN 0 ELSE 1 END AS _is_alias_appearance
                FROM subject_edges se
                JOIN subject_nodes sn ON sn.id = se.child_id
                WHERE se.parent_id = ?
                  AND sn.exam_context = ?
                  AND sn.status = 'active'
                ORDER BY se.display_order, sn.sort_order, sn.name
            """
            params = (parent_id, exam_context)

        rows = self.fetchall(query, params)
        nodes: List[SubjectNode] = []
        for row in rows:
            node = SubjectNode.from_db_row(row)
            node.is_alias_appearance = bool(row.get('_is_alias_appearance', 0))
            nodes.append(node)

        # Don't recurse under alias appearances — the primary appearance
        # carries the subtree, and showing the same descendants under
        # every non-primary parent would multiply the tree size.
        for node in nodes:
            if node.is_alias_appearance:
                node.children = []
            else:
                node.children = self.get_subject_hierarchy(
                    exam_context, node.id, include_weights
                )

        return nodes

    def update_subject_weights(
        self,
        node_id: int,
        exam_weight_low: float,
        exam_weight_high: float,
        exam_source: Optional[str] = None
    ) -> SubjectNode:
        """Update exam weights for a subject node"""
        with self.transaction():
            self.execute("""
                UPDATE subject_nodes
                SET exam_weight_low = ?,
                    exam_weight_high = ?,
                    exam_source = ?,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
            """, (exam_weight_low, exam_weight_high, exam_source, node_id))

        return self.get_subject_node(node_id)

    # ==================== Question Analysis ====================

    def create_question_analysis(
        self,
        exam_context: str,
        question_source: str,
        question_source_id: str,
        answered_incorrectly_date: date,
        user_selected_answer: Optional[str] = None,
        correct_answer: Optional[str] = None,
        perceived_difficulty: Optional[int] = None,
        metacognitive_reflection: Optional[str] = None,
        mistake_category: Optional[str] = None,
        confidence_before_answer: Optional[int] = None,
        time_spent_on_question: Optional[int] = None,
        question_explanation: Optional[str] = None,
        user_notes: Optional[str] = None
    ) -> QuestionAnalysis:
        """
        Create a question analysis entry.

        Args:
            exam_context: Exam code
            question_source: Source of question (e.g., "Official SAT Practice Test 1")
            question_source_id: Unique ID within source (e.g., "Section3_Q15")
            answered_incorrectly_date: Date question was answered incorrectly
            user_selected_answer: Answer user selected
            correct_answer: Correct answer
            perceived_difficulty: User's difficulty rating (1-5)
            metacognitive_reflection: User's reflection on why they got it wrong
            mistake_category: Category of mistake
            confidence_before_answer: Confidence level before answering (1-5)
            time_spent_on_question: Time in seconds
            question_explanation: Explanation of correct answer
            user_notes: Additional user notes

        Returns:
            Created QuestionAnalysis object
        """
        # Validate inputs
        if mistake_category and mistake_category not in self.VALID_MISTAKE_CATEGORIES:
            raise ValidationError(f"Invalid mistake category: {mistake_category}")

        if perceived_difficulty and not (1 <= perceived_difficulty <= 5):
            raise ValidationError("Perceived difficulty must be between 1 and 5")

        if confidence_before_answer and not (1 <= confidence_before_answer <= 5):
            raise ValidationError("Confidence must be between 1 and 5")

        try:
            with self.transaction():
                cursor = self.execute("""
                    INSERT INTO question_analyses (
                        exam_context, question_source, question_source_id,
                        answered_incorrectly_date, user_selected_answer,
                        correct_answer, perceived_difficulty,
                        metacognitive_reflection, question_explanation,
                        user_notes, time_spent_on_question,
                        confidence_before_answer, mistake_category,
                        review_status
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending_review')
                """, (
                    exam_context, question_source, question_source_id,
                    answered_incorrectly_date.isoformat(),
                    user_selected_answer, correct_answer,
                    perceived_difficulty, metacognitive_reflection,
                    question_explanation, user_notes,
                    time_spent_on_question, confidence_before_answer,
                    mistake_category
                ))

                question_id = cursor.lastrowid

                if self.error_logger:
                    self.error_logger.info(
                        f"Created question analysis ID {question_id} for {exam_context}",
                        category=ErrorCategory.DATABASE
                    )

                return self.get_question_analysis(question_id)

        except DatabaseIntegrityError as e:
            raise QuestionAnalysisError(
                f"Failed to create question analysis: {str(e)}"
            ) from e

    def get_question_analysis(self, question_id: int) -> Optional[QuestionAnalysis]:
        """Get question analysis by ID"""
        row = self.fetchone(
            "SELECT * FROM question_analyses WHERE id = ?",
            (question_id,)
        )
        return QuestionAnalysis.from_db_row(row) if row else None

    def assign_question_to_topics(
        self,
        question_id: int,
        subject_node_ids: List[int],
        assignment_type: str = 'primary'
    ) -> None:
        """
        Assign a question to subject nodes.

        Args:
            question_id: Question analysis ID
            subject_node_ids: List of subject node IDs to assign
            assignment_type: 'primary' or 'secondary'
        """
        if assignment_type not in self.VALID_ASSIGNMENT_TYPES:
            raise ValidationError(f"Invalid assignment type: {assignment_type}")

        # Get question to verify it exists and get exam context
        question = self.get_question_analysis(question_id)
        if not question:
            raise QuestionAnalysisError(f"Question {question_id} not found")

        with self.transaction():
            for node_id in subject_node_ids:
                # Verify node exists
                node = self.get_subject_node(node_id)
                if not node:
                    raise SubjectNodeError(f"Subject node {node_id} not found")

                # Check if assignment already exists
                existing = self.fetchone("""
                    SELECT id FROM question_topic_assignments
                    WHERE question_analysis_id = ? AND subject_node_id = ?
                """, (question_id, node_id))

                if not existing:
                    self.execute("""
                        INSERT INTO question_topic_assignments (
                            question_analysis_id, subject_node_id,
                            exam_context, assignment_type, assigned_by
                        ) VALUES (?, ?, ?, ?, 'user')
                    """, (question_id, node_id, question.exam_context, assignment_type))

    def get_questions_by_topic(
        self,
        subject_node_id: int,
        include_children: bool = False,
        limit: Optional[int] = None
    ) -> List[QuestionAnalysis]:
        """
        Get questions assigned to a topic.

        Args:
            subject_node_id: Subject node ID
            include_children: Include questions from child nodes
            limit: Maximum number of questions to return

        Returns:
            List of QuestionAnalysis objects
        """
        node_ids = [subject_node_id]

        if include_children:
            # Get all descendant node IDs
            node_ids.extend(self._get_descendant_node_ids(subject_node_id))

        placeholders = ','.join(['?'] * len(node_ids))
        query = f"""
            SELECT DISTINCT qa.*
            FROM question_analyses qa
            JOIN question_topic_assignments qta ON qa.id = qta.question_analysis_id
            WHERE qta.subject_node_id IN ({placeholders})
            ORDER BY qa.answered_incorrectly_date DESC
        """

        if limit:
            query += f" LIMIT {limit}"

        rows = self.fetchall(query, tuple(node_ids))
        return [QuestionAnalysis.from_db_row(row) for row in rows]

    def get_recent_questions(
        self,
        exam_context: Optional[str] = None,
        days_back: int = 30,
        limit: Optional[int] = 50
    ) -> List[QuestionAnalysis]:
        """
        Get recently analyzed questions.

        Args:
            exam_context: Optional exam filter
            days_back: Number of days to look back
            limit: Maximum number of questions

        Returns:
            List of QuestionAnalysis objects
        """
        query = """
            SELECT * FROM question_analyses
            WHERE answered_incorrectly_date >= date('now', ? || ' days')
        """
        params = [-days_back]

        if exam_context:
            query += " AND exam_context = ?"
            params.append(exam_context)

        query += " ORDER BY answered_incorrectly_date DESC, created_at DESC"

        if limit:
            query += f" LIMIT {limit}"

        rows = self.fetchall(query, tuple(params))
        return [QuestionAnalysis.from_db_row(row) for row in rows]

    def get_questions_by_mistake_category(
        self,
        mistake_category: str,
        exam_context: Optional[str] = None
    ) -> List[QuestionAnalysis]:
        """
        Get questions by mistake category.

        Args:
            mistake_category: Category of mistake
            exam_context: Optional exam filter

        Returns:
            List of QuestionAnalysis objects
        """
        if mistake_category not in self.VALID_MISTAKE_CATEGORIES:
            raise ValidationError(f"Invalid mistake category: {mistake_category}")

        query = "SELECT * FROM question_analyses WHERE mistake_category = ?"
        params = [mistake_category]

        if exam_context:
            query += " AND exam_context = ?"
            params.append(exam_context)

        query += " ORDER BY answered_incorrectly_date DESC"

        rows = self.fetchall(query, tuple(params))
        return [QuestionAnalysis.from_db_row(row) for row in rows]

    def get_mistake_statistics(
        self,
        exam_context: Optional[str] = None
    ) -> Dict[str, int]:
        """
        Get statistics on mistake categories.

        Args:
            exam_context: Optional exam filter

        Returns:
            Dictionary of category -> count
        """
        query = """
            SELECT mistake_category, COUNT(*) as count
            FROM question_analyses
            WHERE mistake_category IS NOT NULL
        """

        if exam_context:
            query += " AND exam_context = ?"
            params = (exam_context,)
        else:
            params = None

        query += " GROUP BY mistake_category ORDER BY count DESC"

        rows = self.fetchall(query, params)
        return {row['mistake_category']: row['count'] for row in rows}

    def search_questions(
        self,
        search_term: str,
        exam_context: Optional[str] = None,
        include_notes: bool = True,
        include_reflection: bool = True
    ) -> List[QuestionAnalysis]:
        """
        Search questions by text content.

        Args:
            search_term: Text to search for
            exam_context: Optional exam filter
            include_notes: Search in user notes
            include_reflection: Search in metacognitive reflection

        Returns:
            List of matching QuestionAnalysis objects
        """
        conditions = []
        params = []

        # Build search conditions
        search_fields = ["question_source", "question_source_id"]
        if include_notes:
            search_fields.append("user_notes")
        if include_reflection:
            search_fields.append("metacognitive_reflection")

        search_conditions = " OR ".join([f"{field} LIKE ?" for field in search_fields])
        conditions.append(f"({search_conditions})")
        params.extend([f"%{search_term}%"] * len(search_fields))

        if exam_context:
            conditions.append("exam_context = ?")
            params.append(exam_context)

        query = f"""
            SELECT * FROM question_analyses
            WHERE {' AND '.join(conditions)}
            ORDER BY answered_incorrectly_date DESC
        """

        rows = self.fetchall(query, tuple(params))
        return [QuestionAnalysis.from_db_row(row) for row in rows]

    def get_hierarchy_levels(
        self,
        exam_context_id: int
    ) -> List['HierarchyLevelDefinition']:
        """
        Get all hierarchy levels for an exam context, ordered by level_order.

        Args:
            exam_context_id: ID of the exam context

        Returns:
            List of HierarchyLevelDefinition objects
        """
        from ..models import HierarchyLevelDefinition

        rows = self.fetchall("""
            SELECT * FROM hierarchy_level_definitions
            WHERE exam_context_id = ?
            ORDER BY level_order
        """, (exam_context_id,))

        return [HierarchyLevelDefinition.from_db_row(row) for row in rows]

    def count_subjects_by_level(self, exam_context_id: int) -> Dict[str, int]:
        """``{stored level name: subjects}`` for one exam, archived ones included.

        Keyed by the exact stored spelling, which is what
        :meth:`remove_hierarchy_level` moves (#1159): the wizard asks where a
        removed level's subjects go only when this says there are any.
        """
        return {row['level_type']: row['n'] for row in self.fetchall(
            "SELECT sn.level_type, COUNT(*) AS n FROM subject_nodes sn"
            " JOIN exam_contexts ec ON ec.exam_name = sn.exam_context"
            " WHERE ec.id = ? AND sn.level_type IS NOT NULL"
            " GROUP BY sn.level_type", (exam_context_id,))}

    def get_hierarchy_level_definition(
        self,
        level_id: int
    ) -> Optional['HierarchyLevelDefinition']:
        """
        Get a specific hierarchy level definition.

        Args:
            level_id: ID of the hierarchy level

        Returns:
            HierarchyLevelDefinition object or None
        """
        from ..models import HierarchyLevelDefinition

        row = self.fetchone(
            "SELECT * FROM hierarchy_level_definitions WHERE id = ?",
            (level_id,)
        )
        return HierarchyLevelDefinition.from_db_row(row) if row else None

    def add_custom_hierarchy_level(
        self,
        exam_context_id: int,
        level_name: Optional[str] = None,
        display_name_template: Optional[str] = None
    ) -> 'HierarchyLevelDefinition':
        """
        Add a level at the end of the exam's list.

        Args:
            exam_context_id: ID of the exam context
            level_name: Optional custom name (defaults to "Level N")
            display_name_template: Optional display template. There is no
                default any more (#449): ``get_display_name`` has no caller,
                so a "Daughter of {parent_name}" default described a name
                no screen ever showed. A level is shown by its name.

        Returns:
            HierarchyLevelDefinition object

        Raises:
            ValidationError: a blank or over-long name, or a name another
                level of this exam already has.
        """
        from ..models import HierarchyLevelDefinition
        from ..exceptions import HierarchyLevelError

        # Get current max level order
        row = self.fetchone("""
            SELECT MAX(level_order) as max_order
            FROM hierarchy_level_definitions
            WHERE exam_context_id = ?
        """, (exam_context_id,))

        max_order = row['max_order'] if row and row['max_order'] else 0
        new_order = max_order + 1

        # Default name for custom levels
        if level_name is None:
            level_name = f"Level {new_order}"
        level_name = self._clean_level_name(level_name, new_order)
        taken = self._level_name_taken(
            level_name,
            [lvl.level_name for lvl in self.get_hierarchy_levels(exam_context_id)])
        if taken:
            raise ValidationError(taken)

        try:
            with self.transaction():
                cursor = self.execute("""
                    INSERT INTO hierarchy_level_definitions (
                        exam_context_id, level_name, level_order,
                        is_required, display_name_template, is_custom_level
                    ) VALUES (?, ?, ?, ?, ?, ?)
                """, (
                    exam_context_id,
                    level_name,
                    new_order,
                    False,
                    display_name_template,
                    True
                ))

                level_id = cursor.lastrowid

                if self.error_logger:
                    self.error_logger.debug(
                        f"Added custom hierarchy level: {level_name} (order {new_order})",
                        category=ErrorCategory.DATABASE
                    )

            return self.get_hierarchy_level_definition(level_id)

        except DatabaseIntegrityError as e:
            raise HierarchyLevelError(
                f"Failed to add custom hierarchy level: {e}"
            ) from e

    def update_hierarchy_level(
        self,
        level_id: int,
        level_name: Optional[str] = None,
        display_name_template: Optional[str] = None
    ) -> 'HierarchyLevelDefinition':
        """
        Update a hierarchy level definition.

        A new ``level_name`` is a RENAME of the level (#449, owner
        2026-11-11): every subject of this exam stored at the old name is
        moved to the new one in the same transaction, through
        :meth:`sync_hierarchy_levels`, so there is one rename path. Before
        #449 this renamed the definition alone and left the exam's subjects
        carrying a name the list no longer had.

        Args:
            level_id: ID of the hierarchy level
            level_name: New level name
            display_name_template: New display template

        Returns:
            Updated HierarchyLevelDefinition object

        Raises:
            ValidationError: a blank name, or one another level of the exam has.
        """
        level = self.get_hierarchy_level_definition(level_id)
        if level is None:
            raise ValidationError("That level no longer exists.")

        with self.transaction():
            if level_name is not None:
                current = self.get_hierarchy_levels(level.exam_context_id)
                self.sync_hierarchy_levels(level.exam_context_id, [
                    {'id': lvl.id,
                     'name': level_name if lvl.id == level_id else lvl.level_name}
                    for lvl in current
                ])
            if display_name_template is not None:
                self.execute("""
                    UPDATE hierarchy_level_definitions
                    SET display_name_template = ?, updated_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                """, (display_name_template, level_id))

        return self.get_hierarchy_level_definition(level_id)

    # Level names are stored in ``subject_nodes.level_type``, VARCHAR(50).
    LEVEL_NAME_MAX_LENGTH = 50

    def _clean_level_name(self, name: Any, position: int) -> str:
        """A level name as it will be stored, or a sentence saying why not (#449)."""
        text = name.strip() if isinstance(name, str) else ''
        if not text:
            raise ValidationError(f"Level {position} needs a name.")
        if len(text) > self.LEVEL_NAME_MAX_LENGTH:
            raise ValidationError(
                f"Level {position}'s name is {len(text)} characters long;"
                f" a level name can be at most {self.LEVEL_NAME_MAX_LENGTH}.")
        return text

    @staticmethod
    def _level_name_taken(name: str, others: Sequence[str]) -> Optional[str]:
        """The sentence refusing ``name`` when another level has it, else None.

        Compared without case: "Topic" and "topic" as two levels of one exam
        would read as one level everywhere a subject shows its level.
        """
        folded = name.casefold()
        for other in others:
            if other.casefold() == folded:
                return (f'Another level of this exam is already called'
                        f' "{other}". Two levels can\'t share a name.')
        return None

    def sync_hierarchy_levels(
        self,
        exam_context_id: int,
        wanted: Sequence[Mapping[str, Any]],
    ) -> Dict[str, Any]:
        """Make the exam's level list read ``wanted``: renames and added levels (#449, #1159).

        ``wanted`` is the whole list in order, ``{"id": level id | None,
        "name": str}``. It must name **every current level id exactly once,
        in its current order** (#1159 decision 4: existing levels never
        move); an item with no id is a new level and may go anywhere, so a
        level can be *inserted* between two existing ones. A new item may
        also carry ``is_required``, ``is_custom_level`` (default True) and
        ``display_name_template``, which only an undo restoring a removed
        level sends. A missing, unknown or out-of-order id is refused as a
        stale page: removing a level is :meth:`remove_hierarchy_level`'s
        business, never a list that is one short.

        A renamed level carries its subjects with it (owner, 2026-11-11):
        every subject of THIS exam stored at the old name, in any dimension
        and archived ones included (so a restore brings it back under the
        current vocabulary), is moved to the new name in the same
        transaction. Level lists are per exam
        (``hierarchy_level_definitions.exam_context_id``; #818 orders every
        dimension's pickers by that one list), so the scope is the exam and
        never another exam that uses the same word. All renames are one
        ``UPDATE ... CASE``, so swapping two names cannot pass a subject
        through both.

        An old name that an UNCHANGED level still carries (reachable only
        when the list already held one name twice) keeps its subjects: they
        are at a level that still exists.

        Refuses, with a sentence and before writing anything: a blank or
        over-long name, and a changed or new name that another level of the
        list has. An unchanged duplicate already in the list is left alone,
        so a save that touches no level never fails on one.

        Returns:
            ``{"renamed": [{"from", "to", "subjects"}],
            "added": [{"name", "id", "position"}]}``, ``position`` 1-based in
            the final list.
        """
        current = self.get_hierarchy_levels(exam_context_id)
        if not isinstance(wanted, (list, tuple)):
            raise ValidationError("The exam's level list could not be read.")

        current_ids = [lvl.id for lvl in current]
        by_id = {lvl.id: lvl for lvl in current}
        names: List[str] = []
        ids: List[Optional[int]] = []
        for position, item in enumerate(wanted, start=1):
            if not isinstance(item, Mapping):
                raise ValidationError("The exam's level list could not be read.")
            names.append(self._clean_level_name(item.get('name'), position))
            want_id = item.get('id')
            if want_id is None:
                ids.append(None)
                continue
            try:
                ids.append(int(want_id))
            except (TypeError, ValueError):
                raise ValidationError(
                    "The exam's levels changed since this was opened. Reload"
                    " the wizard and try again.")

        given = [i for i in ids if i is not None]
        if given != current_ids:
            # Short by a level, with everything else in place, is a removal
            # sent as a list: refused in the words #449's test pins.
            if (len(given) < len(current_ids) and len(given) == len(set(given))
                    and given == [i for i in current_ids if i in set(given)]):
                raise ValidationError(
                    "The exam's levels changed since this was opened, or a"
                    " level can't be removed this way. Reload the wizard and"
                    " try again.")
            raise ValidationError(
                "The exam's levels changed since this was opened, or a"
                " level was moved. Reload the wizard and try again.")

        changed = [i for i in range(len(names))
                   if ids[i] is None or names[i] != by_id[ids[i]].level_name]
        for i in changed:
            taken = self._level_name_taken(names[i], names[:i] + names[i + 1:])
            if taken:
                raise ValidationError(taken)

        if not changed:
            return {'renamed': [], 'added': []}

        exam = self.fetchone("SELECT exam_name FROM exam_contexts WHERE id = ?",
                             (exam_context_id,))
        if exam is None:
            raise ValidationError("That exam no longer exists.")
        exam_name = exam['exam_name']

        new_name = {ids[i]: names[i] for i in range(len(names)) if ids[i] is not None}
        # A name an unchanged level still carries keeps its subjects; only
        # reachable when the list already held that name twice.
        kept = {lvl.level_name for lvl in current
                if new_name[lvl.id] == lvl.level_name}
        renames: Dict[str, str] = {}
        for level in current:
            if new_name[level.id] != level.level_name and level.level_name not in kept:
                renames.setdefault(level.level_name, new_name[level.id])

        # A rename onto a name some of this exam's subjects already carry
        # outside the renamed level (an imported outline's own vocabulary,
        # #82) would merge the two groups for good: nothing could tell them
        # apart afterwards, and renaming back would move both (#449 review).
        if renames:
            moving = {old.casefold() for old in renames}
            stored = {row['level_type'] for row in self.fetchall(
                "SELECT DISTINCT level_type FROM subject_nodes"
                " WHERE exam_context = ? AND level_type IS NOT NULL",
                (exam_name,))}
            for old, new in renames.items():
                for existing in stored:
                    if (existing.casefold() == new.casefold()
                            and existing.casefold() not in moving):
                        raise ValidationError(
                            f'Some subjects of this exam are already at a'
                            f' level called "{existing}", which is not in'
                            f' the level list. Renaming "{old}" to "{new}"'
                            f' would merge them with the subjects at "{old}"'
                            f' for good. Pick another name.')

        renamed: List[Dict[str, Any]] = []
        added: List[Dict[str, Any]] = []
        with self.transaction():
            counts: Dict[str, int] = {}
            if renames:
                placeholders = ', '.join('?' for _ in renames)
                for row in self.fetchall(f"""
                    SELECT level_type, COUNT(*) AS n FROM subject_nodes
                    WHERE exam_context = ? AND level_type IN ({placeholders})
                    GROUP BY level_type
                """, (exam_name, *renames)):
                    counts[row['level_type']] = row['n']
                cases = ' '.join('WHEN ? THEN ?' for _ in renames)
                case_params: List[Any] = []
                for old, new in renames.items():
                    case_params += [old, new]
                self.execute(f"""
                    UPDATE subject_nodes
                    SET level_type = CASE level_type {cases} END
                    WHERE exam_context = ? AND level_type IN ({placeholders})
                """, (*case_params, exam_name, *renames))

            for level in current:
                if new_name[level.id] != level.level_name:
                    self.execute("""
                        UPDATE hierarchy_level_definitions
                        SET level_name = ?, updated_at = CURRENT_TIMESTAMP
                        WHERE id = ?
                    """, (new_name[level.id], level.id))
                    renamed.append({
                        'from': level.level_name, 'to': new_name[level.id],
                        'subjects': counts.get(level.level_name, 0)
                        if renames.get(level.level_name) == new_name[level.id] else 0})

            # New rows start above every order in use, so no insert can meet
            # UNIQUE(exam_context_id, level_order); _renumber_levels then
            # puts the whole list at 1..n in its final order.
            top = max((lvl.level_order for lvl in current), default=0)
            final_ids: List[int] = []
            for position, (level_id, item) in enumerate(zip(ids, wanted), start=1):
                if level_id is not None:
                    final_ids.append(level_id)
                    continue
                top += 1
                cursor = self.execute("""
                    INSERT INTO hierarchy_level_definitions (
                        exam_context_id, level_name, level_order,
                        is_required, display_name_template, is_custom_level
                    ) VALUES (?, ?, ?, ?, ?, ?)
                """, (exam_context_id, names[position - 1], top,
                      bool(item.get('is_required', False)),
                      item.get('display_name_template'),
                      bool(item.get('is_custom_level', True))))
                final_ids.append(cursor.lastrowid)
                added.append({'name': names[position - 1], 'id': cursor.lastrowid,
                              'position': position})
            self._renumber_levels(exam_context_id, final_ids)

            # The exam's own copy of the list, which ``getExamContext``'s
            # ``hierarchy_levels`` and the MCP server still return.
            self._write_level_mirror(exam_context_id, names)

        return {'renamed': renamed, 'added': added}

    def _write_level_mirror(self, exam_context_id: int, names: Sequence[str]) -> None:
        """``exam_contexts.default_hierarchy_levels``, the list's JSON copy."""
        self.execute("""
            UPDATE exam_contexts SET default_hierarchy_levels = ?
            WHERE id = ?
        """, (json.dumps(list(names)), exam_context_id))

    def _renumber_levels(self, exam_context_id: int, ordered_ids: Sequence[int]) -> None:
        """Give the exam's levels ``level_order`` 1..n in ``ordered_ids``' order (#1159).

        Two phases, inside the caller's transaction, because SQLite checks
        ``UNIQUE(exam_context_id, level_order)`` per row as a statement runs
        (#211's lesson): a one-statement ``level_order + 1`` collides with
        the row above it mid-statement, and parking below zero fails
        ``CHECK (level_order >= 1)``. So every row is first lifted above
        every order in use, then each is set to its final place.
        """
        rows = self.fetchall(
            "SELECT id, level_order FROM hierarchy_level_definitions"
            " WHERE exam_context_id = ?", (exam_context_id,))
        orders = {row['id']: row['level_order'] for row in rows}
        if sorted(orders) != sorted(ordered_ids):
            raise ValidationError(
                "The exam's levels changed while they were being saved. Reload"
                " and try again.")
        if [orders[i] for i in ordered_ids] == list(range(1, len(ordered_ids) + 1)):
            return
        lift = max(orders.values(), default=0) + len(ordered_ids)
        self.execute(
            "UPDATE hierarchy_level_definitions SET level_order = level_order + ?"
            " WHERE exam_context_id = ?", (lift, exam_context_id))
        for position, level_id in enumerate(ordered_ids, start=1):
            self.execute(
                "UPDATE hierarchy_level_definitions SET level_order = ?,"
                " updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (position, level_id))

    def remove_hierarchy_level(
        self, level_id: int, move_subjects_to: Optional[str] = None, *,
        leave_subject_ids: Sequence[int] = (),
    ) -> Dict[str, Any]:
        """Remove one level from its exam's list (#1159 decision 6).

        Any level may go, while subjects use it, except the exam's only one:
        the list is never empty (``create_exam_context`` refuses an empty
        one). Every subject of the exam stored at the level's exact name,
        **archived ones included** (a rename's scope, so a restore lands on
        a listed name), moves to ``move_subjects_to``, which must then be
        another listed level; it is matched case aside and stored in the
        list's spelling. The move, the delete, the renumbering and the JSON
        copy are one transaction.

        This writes; asking the student first is the caller's business (an
        assistant's removal asks first, #1117 decision 6).

        ``leave_subject_ids`` exists only for an undo (#1159 Wave 4: undoing
        an assistant's new subject takes back the level it added): those
        subjects keep the removed name, unlisted, and are neither moved nor
        counted as using the level. No page and no forward change passes it.

        Returns:
            ``{"level": {id, name, level_order, is_required, is_custom_level,
            display_name_template}, "position": 1-based, "moved_ids": [...],
            "move_to": name | None}``.
        """
        level = self.get_hierarchy_level_definition(level_id)
        if level is None:
            raise ValidationError("That level no longer exists.")
        exam_id = level.exam_context_id
        current = self.get_hierarchy_levels(exam_id)
        if len(current) <= 1:
            raise ValidationError(
                f'"{level.level_name}" is this exam\'s only level, and an exam'
                f' needs at least one, so it can\'t be removed.')
        exam = self.fetchone("SELECT exam_name FROM exam_contexts WHERE id = ?",
                             (exam_id,))
        if exam is None:
            raise ValidationError("That exam no longer exists.")

        target: Optional[str] = None
        if move_subjects_to is not None:
            wanted = str(move_subjects_to).strip().casefold()
            if wanted == level.level_name.strip().casefold():
                raise ValidationError(
                    f'The subjects at "{level.level_name}" can\'t move to the'
                    f' level being removed. Choose another level.')
            target = next((lvl.level_name for lvl in current
                           if lvl.id != level.id
                           and lvl.level_name.strip().casefold() == wanted), None)
            if target is None:
                raise ValidationError(
                    f'"{str(move_subjects_to).strip()}" is not a level in this'
                    f' exam\'s list. Choose one of its levels.')

        left = {int(i) for i in leave_subject_ids}
        moved_ids = [row['id'] for row in self.fetchall(
            "SELECT id FROM subject_nodes WHERE exam_context = ? AND level_type = ?"
            " ORDER BY id", (exam['exam_name'], level.level_name))
            if row['id'] not in left]
        if moved_ids and target is None:
            count = len(moved_ids)
            raise ValidationError(
                f'{count} subject{"s are" if count != 1 else " is"} at'
                f' "{level.level_name}". Choose which level'
                f' {"they move" if count != 1 else "it moves"} to.')

        position = [lvl.id for lvl in current].index(level.id) + 1
        remaining = [lvl for lvl in current if lvl.id != level.id]
        with self.transaction():
            if moved_ids:
                placeholders = ', '.join('?' for _ in moved_ids)
                self.execute(
                    f"UPDATE subject_nodes SET level_type = ?,"
                    f" updated_at = CURRENT_TIMESTAMP WHERE id IN ({placeholders})",
                    (target, *moved_ids))
            self.execute("DELETE FROM hierarchy_level_definitions WHERE id = ?",
                         (level.id,))
            self._renumber_levels(exam_id, [lvl.id for lvl in remaining])
            self._write_level_mirror(exam_id, [lvl.level_name for lvl in remaining])

        return {
            'level': {
                'id': level.id, 'name': level.level_name,
                'level_order': level.level_order,
                'is_required': level.is_required,
                'is_custom_level': level.is_custom_level,
                'display_name_template': level.display_name_template,
            },
            'position': position,
            'moved_ids': moved_ids,
            'move_to': target,
        }

    # ==================== Stage 1: Hamilton Allocator ====================
    #
    # Implements §3.1 of
    # ``docs/planning/HIERARCHICAL_WEIGHT_ALLOCATION_REWORK.md`` — the
    # Largest Remainder (Hamilton) integer apportionment with a
    # weakness-biased tie-break. Pure read-side functions: no writes to
    # ``subject_node_weights`` from here. Higher-level callers (Stage 5
    # bridge surface, Stage 6 UI) are responsible for any audit-trail
    # bookkeeping.

    def allocate_questions_hamilton(
        self,
        parent_id: int,
        total_questions: int,
        *,
        weakness_lookup: Optional[Callable[[int], float]] = None,
        is_adaptive: bool = False,
    ) -> Dict[int, Any]:
        """Distribute ``total_questions`` across ``parent_id``'s child edges.

        Implements §3.1 of
        ``docs/planning/HIERARCHICAL_WEIGHT_ALLOCATION_REWORK.md``:

        1. Enumerate sibling edges via :meth:`EdgesMixin.get_sibling_edges`
           (cross-mixin call goes through ``self.*`` per the project's
           mixin-composition rule).
        2. **Anchored edges keep their explicit allocation.** For each
           edge with ``is_anchor=TRUE`` and a non-NULL ``relative_weight``,
           the allocation is ``round(relative_weight * total_questions /
           100)`` (banker's rounding via Python's built-in ``round``,
           clamped to ``[0, total_questions]``). The anchored share is
           then removed from the budget that the non-anchored siblings
           compete over. Anchored edges with NULL ``relative_weight``
           are treated as carrying weight 0 (they receive 0 questions).
        3. For non-anchored edges, compute exact share
           ``q_i = remaining_N · w_i / Σw``, ``floor`` each, and
           distribute leftover units one-by-one to the edges with the
           largest fractional remainder. Tie-break order:

           1. Larger fractional remainder
           2. Higher weakness score (lower historical accuracy →
              preferred for the marginal question)
           3. Lower ``edge_id`` (stable last-resort)

        Stage 8 — adaptive (CAT) branch
        --------------------------------
        When ``is_adaptive=True`` the allocator skips steps 2 (integer
        rounding) and 3 (remainder distribution / weakness tie-break)
        and returns the **raw exact share** ``q_i = N · w_i / Σw`` as
        a float for each non-anchored edge. Anchored edges still keep
        their explicit allocation ``relative_weight × total_questions
        / 100`` but as a float instead of an integer round. Rationale:
        CAT exams (NCLEX-RN, etc.) have no fixed length — forcing an
        integer Hamilton rounding lies about precision the underlying
        test doesn't have, and downstream UI rendering needs the float
        to display ``~26.4 q (planning estimate)`` instead of
        ``~26 q``.

        Edge cases:

        - Zero siblings → ``{}``.
        - All non-anchored weights sum to 0 → every non-anchored edge
          gets 0 questions; the function never divides by zero.
        - ``total_questions == 0`` → every edge gets 0.
        - Single non-anchored sibling with a positive weight → it
          receives the entire remaining budget.

        Args:
            parent_id: ``subject_nodes.id`` of the parent whose outgoing
                edges receive the allocation.
            total_questions: Effective question budget for the parent
                (typically ``length_typical * parent_effective_weight``,
                computed by the caller).
            weakness_lookup: Optional callable mapping ``edge_id ->
                float`` weakness score. Higher = weaker = preferred for
                the leftover question on a fractional-remainder tie.
                When omitted, every edge gets the neutral score 1.0,
                so tie-break rule 2 collapses and rule 3 (``edge_id``)
                decides. Ignored when ``is_adaptive=True`` (no
                tie-break path is exercised).
            is_adaptive: Stage 8 — when ``True`` (the exam's
                ``length_kind='range'`` i.e. CAT), return raw float
                shares instead of integer-rounded allocations.

        Returns:
            ``{edge_id: allocated_q}`` for every outgoing edge of
            ``parent_id``. Values are ``int`` when ``is_adaptive=False``
            (the canonical Hamilton output, summing to
            ``total_questions``) and ``float`` when ``is_adaptive=True``
            (raw exact shares; sum equals ``total_questions`` within
            float epsilon). For the adaptive case, anchored edges
            carry float ``relative_weight × total_questions / 100``
            (no rounding) so their precision is preserved end-to-end.

        Raises:
            AllocationFeasibilityError: When ``total_questions < 0`` or
                when any sibling edge carries a negative
                ``relative_weight``. Rounding-class infeasibility is
                **not** an exception — it lands in the Stage 7
                feasibility report instead.
        """
        if total_questions < 0:
            raise AllocationFeasibilityError(
                f"total_questions must be non-negative; got {total_questions}"
            )

        sibling_edges = self.get_sibling_edges(parent_id)
        if not sibling_edges:
            return {}

        # Validate weights up front so a single bad row is reported
        # before we start partitioning the budget.
        for edge in sibling_edges:
            rw = edge['relative_weight']
            if rw is not None and rw < 0:
                raise AllocationFeasibilityError(
                    f"Edge {edge['edge_id']} has negative relative_weight "
                    f"({rw}); Hamilton allocator requires non-negative weights."
                )

        if weakness_lookup is None:
            def weakness_lookup(_edge_id: int) -> float:  # type: ignore[misc]
                return 1.0

        allocations: Dict[int, Any] = {}

        # ---- Step 1/2: handle anchored edges, deduct from budget ----
        # Track the int and float anchored shares separately so the
        # adaptive branch can preserve float precision through the
        # remaining-budget computation.
        anchored_total_int = 0
        anchored_total_float = 0.0
        non_anchored: List[Dict[str, Any]] = []

        for edge in sibling_edges:
            if edge['is_anchor']:
                rw = edge['relative_weight']
                if rw is None:
                    # Anchored without a value: treat as 0 questions.
                    # Distinct from "anchored at 0" only in audit copy;
                    # both produce the same numeric outcome.
                    allocations[edge['edge_id']] = 0.0 if is_adaptive else 0
                    continue
                if is_adaptive:
                    # Float-precise anchored share. Clamp to [0, N] to
                    # match the int-mode clamping invariant.
                    anchored_q_float = max(
                        0.0,
                        min(float(total_questions), rw * total_questions / 100.0),
                    )
                    allocations[edge['edge_id']] = anchored_q_float
                    anchored_total_float += anchored_q_float
                else:
                    # Round to nearest whole question; clamp to the budget.
                    anchored_q = max(
                        0,
                        min(total_questions, int(round(rw * total_questions / 100.0))),
                    )
                    allocations[edge['edge_id']] = anchored_q
                    anchored_total_int += anchored_q
            else:
                non_anchored.append(edge)

        if is_adaptive:
            remaining_float = max(
                0.0, float(total_questions) - anchored_total_float
            )
        else:
            remaining_float = float(
                max(0, total_questions - anchored_total_int)
            )

        # If anchors consumed the entire budget, every non-anchored
        # edge gets 0. Same when there are no non-anchored edges.
        if (
            not non_anchored
            or remaining_float <= 0
            or total_questions == 0
        ):
            zero: Any = 0.0 if is_adaptive else 0
            for edge in non_anchored:
                allocations[edge['edge_id']] = zero
            return allocations

        # ---- Step 3: largest-remainder distribution over non-anchored ----
        weights = [
            (edge['edge_id'], (edge['relative_weight'] or 0.0))
            for edge in non_anchored
        ]
        total_weight = sum(w for _eid, w in weights)

        if total_weight <= 0:
            # No information to distribute by — every non-anchored edge
            # gets 0. Defensive against division-by-zero per the design
            # doc's "Sum of weights = 0" edge case.
            zero = 0.0 if is_adaptive else 0
            for edge_id, _w in weights:
                allocations[edge_id] = zero
            return allocations

        exact_shares = [
            (edge_id, remaining_float * w / total_weight)
            for edge_id, w in weights
        ]

        if is_adaptive:
            # Stage 8 — return raw float shares; no flooring, no
            # remainder distribution. The UI renders these as
            # ``~26.4 q (planning estimate)`` so the user can see the
            # CAT exam has no fixed precision.
            for edge_id, share in exact_shares:
                allocations[edge_id] = share
            return allocations

        # Integer Hamilton: floor then distribute leftover via the
        # tie-break in :meth:`_largest_remainder`.
        non_anchored_alloc = self._largest_remainder(
            exact_shares, int(remaining_float), weakness_lookup
        )
        allocations.update(non_anchored_alloc)
        return allocations

    @staticmethod
    def _largest_remainder(
        shares: List[Tuple[int, float]],
        total: int,
        weakness_lookup: Callable[[int], float],
    ) -> Dict[int, int]:
        """Floor each exact share, then distribute leftover units.

        Pure function — no DB access, no instance state. Easy to unit
        test in isolation per
        ``docs/planning/WEIGHT_ALLOCATION_IMPLEMENTATION_PLAN.md`` Stage 1.

        Args:
            shares: ``[(edge_id, exact_share_float), ...]``. Order is
                preserved as a stable secondary key only insofar as
                tie-break rule 3 (lower ``edge_id``) reproduces it.
            total: Integer budget being apportioned. Equals the sum of
                the exact shares (within float epsilon).
            weakness_lookup: ``edge_id -> float``. Higher value wins
                tie-break rule 2.

        Returns:
            ``{edge_id: integer_allocation}``. Values sum to ``total``
            when ``shares`` contains at least one entry with a positive
            exact share (otherwise the budget is unreachable and the
            return collapses to all zeros, which is safe — the public
            allocator handles the zero-weight case before calling here).
        """
        if not shares:
            return {}

        floors: Dict[int, int] = {}
        remainders: List[Tuple[int, float]] = []
        for edge_id, exact in shares:
            floor_val = int(math.floor(exact))
            floors[edge_id] = floor_val
            remainders.append((edge_id, exact - floor_val))

        leftover = total - sum(floors.values())
        if leftover <= 0:
            # Defensive: floor sum can briefly exceed total when
            # callers pass slightly-too-generous shares (e.g., from
            # round-trip floating point math). Trim deterministically
            # by reducing the edges with the smallest fractional
            # remainder — but in practice this branch should not fire
            # for the budgets the allocator constructs above.
            return floors

        # Sort by tie-break:
        # 1. Larger fractional remainder (descending → negate)
        # 2. Higher weakness score (descending → negate)
        # 3. Lower edge_id (ascending → no negate)
        ranked = sorted(
            remainders,
            key=lambda er: (
                -er[1],
                -float(weakness_lookup(er[0])),
                er[0],
            ),
        )

        for edge_id, _rem in ranked[:leftover]:
            floors[edge_id] += 1
        return floors

    def compute_weakness_scores(
        self,
        edge_ids: List[int],
        *,
        half_life_days: int = _HALF_LIFE_DAYS,
    ) -> Dict[int, float]:
        """Recency-decayed mistake-rate per edge.

        Used by :meth:`allocate_questions_hamilton` as tie-break rule 2.
        Higher score = weaker topic (lower historical accuracy) =
        preferred to receive the leftover question per pedagogy goal in
        §3.1 of ``HIERARCHICAL_WEIGHT_ALLOCATION_REWORK.md``.

        Algorithm (per the implementation plan's Stage 1 spec):

        1. For each ``edge_id``, look up the edge's parent_id and child_id.
        2. Find ``entry_subject_mappings`` rows where the entry is mapped
           to the child (or the child's primary mapping is overridden via
           ``primary_parent_id``) and where the *parent context* is the
           edge's parent_id. This scopes mistakes correctly: a leaf
           reachable through multiple parents does not pollute its
           other-parent weakness scores.
        3. Apply exponential recency decay to each entry's session date:
           ``weight = exp(-ln(2) · age_days / half_life_days)``.
        4. Score = ``weighted_mistake_count / weighted_attempt_count``.

        WIMI logs only mistakes (every ``question_entries`` row is a
        wrong answer the user reflected on — see the schema in
        ``user_db_schema_v1_phase4.sql``), so weighted_mistake_count and
        weighted_attempt_count coincide. The ratio is therefore 1.0 for
        any edge with at least one mapping. We still compute the
        weighted sum so the score reflects *recency*: an edge with one
        very old mistake gets a smaller weighted count than an edge
        with one recent mistake, and on a fractional-remainder tie the
        more-recent edge wins. Edges with no mappings return 1.0
        (neutral — does not bias tie-break beyond rule 3).

        Args:
            edge_ids: List of ``subject_edges.id`` to score. Empty
                list returns ``{}``.
            half_life_days: Number of days after which a mistake's
                contribution is halved. Defaults to the module
                constant ``_HALF_LIFE_DAYS`` (90 days). Must be > 0.

        Returns:
            ``{edge_id: weakness_score}`` for every edge_id in the
            input list (including edges with no mistake history, which
            map to ``1.0``).
        """
        if not edge_ids:
            return {}
        if half_life_days <= 0:
            raise ValidationError(
                f"half_life_days must be positive; got {half_life_days}"
            )

        # SQLite cannot bind a list directly — build a placeholder set.
        placeholders = ",".join(["?"] * len(edge_ids))
        edge_rows = self.fetchall(
            f"SELECT id AS edge_id, parent_id, child_id "
            f"FROM subject_edges WHERE id IN ({placeholders})",
            tuple(edge_ids),
        )
        edge_lookup = {
            row['edge_id']: (row['parent_id'], row['child_id'])
            for row in edge_rows
        }

        decay = math.log(2) / half_life_days
        today = date.today()
        scores: Dict[int, float] = {}

        for edge_id in edge_ids:
            ctx = edge_lookup.get(edge_id)
            if ctx is None:
                # Edge id doesn't exist (defensive — caller passed a
                # stale id). Neutral score so it doesn't crash the
                # allocator.
                scores[edge_id] = 1.0
                continue
            parent_id, child_id = ctx

            # Pull every dated mistake on this child whose parent
            # context matches this edge's parent. ``primary_parent_id``
            # NULL means "count under all parents" per §5.4 of the
            # polyhierarchy plan, so the OR clause includes those rows
            # even when they didn't pin a context — they still belong
            # to *this* edge's parent unless explicitly overridden.
            rows = self.fetchall(
                """
                SELECT rs.date_encountered AS d
                FROM entry_subject_mappings esm
                JOIN question_entries qe ON qe.id = esm.question_entry_id
                JOIN review_sessions rs ON rs.id = qe.review_session_id
                WHERE esm.subject_node_id = ?
                  AND (
                        esm.primary_parent_id = ?
                        OR (esm.primary_parent_id IS NULL)
                      )
                """,
                (child_id, parent_id),
            )

            if not rows:
                scores[edge_id] = 1.0
                continue

            weighted = 0.0
            for row in rows:
                d_raw = row['d']
                if d_raw is None:
                    continue
                # ``date_encountered`` arrives as a string (SQLite stores
                # DATE as text); be tolerant of both that and a real
                # ``date`` instance.
                if isinstance(d_raw, date):
                    enc_date = d_raw
                else:
                    try:
                        enc_date = date.fromisoformat(str(d_raw)[:10])
                    except (ValueError, TypeError):
                        continue
                age_days = max(0, (today - enc_date).days)
                weighted += math.exp(-decay * age_days)

            if weighted <= 0:
                # All rows had unparseable dates — neutral score.
                scores[edge_id] = 1.0
            else:
                # Weighted mistake count divided by weighted attempt
                # count. Since WIMI logs only mistakes, both sums are
                # the same, so the ratio is 1.0 by construction. The
                # *value* still encodes recency via the weighted sum
                # — but for the public API contract we return the
                # ratio so callers don't need to know the model.
                # However, returning 1.0 for everything would defeat
                # tie-break rule 2; we therefore expose ``weighted``
                # itself as the score, since "more recent activity =
                # weaker topic, prefer for leftover" is the desired
                # semantic and weighted sums are monotonic in recency.
                scores[edge_id] = weighted

        return scores

    # ==================== Phase 2: Weight Management ====================

    def update_subject_node_weight(
        self,
        node_id: int,
        new_weight: float,
        reason: Optional[str] = None,
        user_notes: Optional[str] = None
    ) -> 'WeightUpdateResult':
        """
        Update one subject node's weight. Siblings are never touched (#961).

        Owner's decision on #961 (2026-11-11): *write one subject only*. This
        is the ``updateSubjectNodeWeight`` bridge slot's method, which stays
        registered because plugins reach it through ``window.api``; no WIMI
        page calls it. It used to share the delta across siblings whenever
        the exam's ``autonomous_weight_balancing`` was true *or absent*, so a
        plugin calling it on an exam the wizard created after #687 (which
        stores no such key) rewrote every sibling. That contradicted #447:
        nothing redistributes a weight except the student's own **Rebalance
        siblings** press (``rebalance_sibling_edge_weights``). So this writes
        the subject it names and records one history row, the way
        ``setExplicitWeight`` writes one edge. ``autonomous_weight_balancing``
        and ``balancing_algorithm`` are no longer read here.

        Args:
            node_id: ID of the node to update
            new_weight: New weight value (0-100)
            reason: Optional reason for the change
            user_notes: Optional user notes

        Returns:
            WeightUpdateResult whose ``affected_siblings`` is always empty

        Raises:
            WeightValidationError: If weight is invalid
            SubjectNodeError: If node not found
        """
        from ..models import WeightUpdateResult

        # Ensure Phase 2 tables exist
        self._ensure_phase2_schema()

        node = self.get_subject_node(node_id)
        if not node:
            raise SubjectNodeError(f"Subject node {node_id} not found")

        # Range and precision only. require_exact_100 applied to the
        # redistributed sibling total, which no longer exists.
        exam_context = self.get_exam_context_by_name(node.exam_context)
        settings = (exam_context.weight_validation_rules
                    if exam_context else {'precision_decimal_places': 1})
        self._validate_weight(new_weight, settings)

        old_weight = node.exam_weight_low or 0.0
        weight_history_ids = []

        with self.transaction():
            self.execute("""
                UPDATE subject_nodes
                SET exam_weight_low = ?, exam_weight_high = ?, updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
            """, (new_weight, new_weight, node_id))

            # ``edge_id`` is NULL: a node-level write with no parent-edge
            # context (Stage 0 of WEIGHT_ALLOCATION_IMPLEMENTATION_PLAN.md).
            cursor = self.execute("""
                INSERT INTO subject_node_weights (
                    subject_node_id, weight_value, edited_by, edited_reason,
                    previous_weight, change_type, affected_siblings, user_notes,
                    edge_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                node_id,
                new_weight,
                'user',
                reason or 'User manual edit',
                old_weight,
                'manual_edit',
                json.dumps([]),
                user_notes,
                None,
            ))
            weight_history_ids.append(cursor.lastrowid)

            if self.error_logger:
                self.error_logger.info(
                    f"Updated weight for node {node_id}: {old_weight}% -> {new_weight}%",
                    category=ErrorCategory.DATABASE
                )

        return WeightUpdateResult(
            updated_node=self.get_subject_node(node_id),
            affected_siblings=[],
            total_updates=1,
            weight_history_ids=weight_history_ids
        )

    def _validate_weight(
        self,
        weight: float,
        settings: Dict[str, Any]
    ) -> None:
        """
        Validate weight against settings.

        Args:
            weight: Weight value to validate
            settings: Weight validation rules from exam context

        Raises:
            WeightValidationError: If validation fails
        """
        from ..exceptions import WeightValidationError

        # Range check
        if weight < 0 or weight > 100:
            raise WeightValidationError(
                f"Weight {weight}% must be between 0% and 100%"
            )

        # Precision check
        precision = settings.get('precision_decimal_places', 1)
        rounded = round(weight, precision)
        tolerance = 10 ** (-(precision + 2))  # Allow for float precision issues
        if abs(weight - rounded) > tolerance:
            raise WeightValidationError(
                f"Weight {weight}% exceeds precision of {precision} decimal place(s)"
            )

    def get_weight_history(
        self,
        node_id: int,
        limit: Optional[int] = 50
    ) -> List['SubjectNodeWeight']:
        """
        Get weight change history for a subject node.

        Args:
            node_id: ID of the subject node
            limit: Maximum number of records to return

        Returns:
            List of SubjectNodeWeight objects, most recent first
        """
        from ..models import SubjectNodeWeight

        query = """
            SELECT * FROM subject_node_weights
            WHERE subject_node_id = ?
            ORDER BY id DESC
        """

        if limit:
            query += f" LIMIT {limit}"

        rows = self.fetchall(query, (node_id,))
        return [SubjectNodeWeight.from_db_row(row) for row in rows]

    def get_recent_weight_changes(
        self,
        exam_context: Optional[str] = None,
        days_back: int = 30,
        limit: Optional[int] = 100
    ) -> List['SubjectNodeWeight']:
        """
        Get recent weight changes across all nodes.

        Args:
            exam_context: Optional filter by exam context
            days_back: Number of days to look back
            limit: Maximum number of records to return

        Returns:
            List of SubjectNodeWeight objects, most recent first
        """
        from ..models import SubjectNodeWeight

        query = """
            SELECT snw.*
            FROM subject_node_weights snw
            JOIN subject_nodes sn ON snw.subject_node_id = sn.id
            WHERE snw.edited_date >= date('now', ? || ' days')
        """
        params = [-days_back]

        if exam_context:
            query += " AND sn.exam_context = ?"
            params.append(exam_context)

        query += " ORDER BY snw.edited_date DESC, snw.created_at DESC"

        if limit:
            query += f" LIMIT {limit}"

        rows = self.fetchall(query, tuple(params))
        return [SubjectNodeWeight.from_db_row(row) for row in rows]

    def get_weight_statistics(
        self,
        exam_context: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Get weight change statistics.

        Args:
            exam_context: Optional filter by exam context

        Returns:
            Dictionary with statistics about weight changes
        """
        base_query = """
            SELECT
                COUNT(*) as total_changes,
                SUM(CASE WHEN snw.change_type = 'manual_edit' THEN 1 ELSE 0 END) as manual_edits,
                SUM(CASE WHEN snw.change_type = 'auto_recalculate' THEN 1 ELSE 0 END) as auto_adjustments,
                COUNT(DISTINCT snw.subject_node_id) as nodes_changed
            FROM subject_node_weights snw
        """

        if exam_context:
            base_query += """
                JOIN subject_nodes sn ON snw.subject_node_id = sn.id
                WHERE sn.exam_context = ?
            """
            row = self.fetchone(base_query, (exam_context,))
        else:
            row = self.fetchone(base_query)

        if not row:
            return {
                'total_changes': 0,
                'manual_edits': 0,
                'auto_adjustments': 0,
                'nodes_changed': 0
            }

        return {
            'total_changes': row['total_changes'] or 0,
            'manual_edits': row['manual_edits'] or 0,
            'auto_adjustments': row['auto_adjustments'] or 0,
            'nodes_changed': row['nodes_changed'] or 0
        }

    def update_subject_relative_weight(
        self,
        node_id: int,
        relative_weight: float,
        reason: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Update a subject's relative weight on its primary parent edge.

        .. deprecated:: Stage 2 (WEIGHT_ALLOCATION_IMPLEMENTATION_PLAN.md)
            Prefer :meth:`update_edge_relative_weight` for edge-aware
            writes; this shim remains for one release for backward
            compatibility.

        **Behavior change in Stage 2:** sibling weights are **no longer
        auto-mutated** when this method is called. Callers wanting
        redistribution must invoke
        :meth:`rebalance_sibling_edge_weights` separately. The returned
        payload always reports ``rebalanced=False`` and
        ``affected_siblings=[]`` so the contract is explicit.

        Internally, this delegates to
        :meth:`update_edge_relative_weight` keyed on the node's primary
        parent edge (``subject_edges.is_primary=TRUE``). When the node
        has no primary edge (top-level/root node), the legacy
        ``subject_nodes.relative_weight`` column is updated directly so
        existing call sites still see a write.

        Args:
            node_id: Subject node ID to update
            relative_weight: New relative weight (0-100)
            reason: Optional reason for the change

        Returns:
            Dictionary with update results::

                {
                    'updated_node': SubjectNode,
                    'affected_siblings': [],   # always empty (Stage 2)
                    'old_weight': float,
                    'new_weight': float,
                    'rebalanced': False        # always False (Stage 2)
                }

        Raises:
            SubjectNodeError: If node not found or is locked
            WeightValidationError: If weight is invalid
        """
        from ..exceptions import WeightValidationError

        # Validate weight
        if relative_weight < 0 or relative_weight > 100:
            raise WeightValidationError("Relative weight must be between 0 and 100")

        # Get the node
        node = self.get_subject_node(node_id)
        if not node:
            raise SubjectNodeError(f"Subject node {node_id} not found")

        # Check if locked (legacy flag)
        if node.weight_locked:
            raise SubjectNodeError(f"Subject node {node_id} has locked weights and cannot be modified")

        old_weight = node.relative_weight or 0.0

        # Look up the node's primary parent edge so we can delegate to
        # the edge-aware writer. This is the canonical write path going
        # forward (Stage 3 will replace this shim entirely).
        primary_edge_row = self.fetchone(
            "SELECT id FROM subject_edges "
            "WHERE child_id = ? AND is_primary = TRUE LIMIT 1",
            (node_id,)
        )

        if primary_edge_row is not None:
            # Delegate to the edge-aware writer. It handles the
            # subject_edges UPDATE plus a properly-tagged history row.
            edge_result = self.update_edge_relative_weight(
                edge_id=primary_edge_row['id'],
                relative_weight=relative_weight,
                set_anchor=False,
                source='user_estimate',
                reason=reason,
            )
            # Also mirror the value onto the legacy
            # ``subject_nodes.relative_weight`` column for any read
            # paths that have not yet been cut over to ``subject_edges``
            # (Stage 10 will drop those columns, but until then they
            # must stay in sync to avoid silent regressions).
            with self.transaction():
                self.execute(
                    """
                    UPDATE subject_nodes
                    SET relative_weight = ?,
                        weight_source = CASE
                            WHEN weight_source = 'official' THEN 'official'
                            ELSE 'user_estimate'
                        END,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                    """,
                    (relative_weight, node_id),
                )
        else:
            # No primary edge — node is root (or orphaned). Fall back to
            # the legacy node-level write so the column still updates.
            # No edge means no edge_id for the history row.
            with self.transaction():
                self.execute(
                    """
                    UPDATE subject_nodes
                    SET relative_weight = ?,
                        weight_source = CASE
                            WHEN weight_source = 'official' THEN 'official'
                            ELSE 'user_estimate'
                        END,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                    """,
                    (relative_weight, node_id),
                )
                try:
                    self.execute(
                        """
                        INSERT INTO subject_node_weights (
                            subject_node_id, weight_value, relative_weight_value,
                            weight_type, edited_by, edited_reason,
                            previous_weight, change_type, affected_siblings,
                            edge_id
                        ) VALUES (?, ?, ?, 'relative', 'user', ?, ?, 'manual_edit', ?, ?)
                        """,
                        (
                            node_id,
                            node.exam_weight_low,
                            relative_weight,
                            reason or 'User manual edit',
                            old_weight,
                            json.dumps([]),
                            None,
                        ),
                    )
                except Exception:
                    pass  # Phase 2 tables may not exist

        if self.error_logger:
            self.error_logger.info(
                f"Updated relative weight for node {node_id}: {old_weight}% -> {relative_weight}% "
                f"(no sibling rebalance — Stage 2 opt-in)",
                category=ErrorCategory.DATABASE
            )

        return {
            'updated_node': self.get_subject_node(node_id),
            'affected_siblings': [],
            'old_weight': old_weight,
            'new_weight': relative_weight,
            'rebalanced': False,
        }

    def update_edge_relative_weight(
        self,
        edge_id: int,
        relative_weight: float,
        *,
        set_anchor: bool = False,
        source: str = 'user_explicit',
        reason: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Update the ``relative_weight`` for a single ``subject_edges`` row.

        Stage 2 of the Hierarchical Weight Allocation Implementation
        Plan. This is the canonical per-edge writer — it touches
        exactly one edge and **never** rebalances siblings. Callers
        that want sibling redistribution must call
        :meth:`rebalance_sibling_edge_weights` separately.

        Args:
            edge_id: ``subject_edges.id`` to update.
            relative_weight: New weight value (0-100).
            set_anchor: When True, also sets ``subject_edges.is_anchor``
                to True on the same edge. Stage 3 will add a dedicated
                ``set_edge_anchor`` method that is the canonical anchor
                toggle; this parameter is a convenience for callers
                that need to write-and-anchor in one operation (e.g.
                the explicit-typed-value flow).
            source: ``weight_source`` value to record on the edge.
                Defaults to ``'user_explicit'`` since this method is
                the user-typed write path; pass other enum values for
                non-user writes.
            reason: Optional reason for the change (recorded in the
                history row).

        Returns:
            ``{'ok': True, 'edge_id': int, 'old_weight': float,
            'new_weight': float, 'anchor_set': bool}``

        Raises:
            WeightValidationError: When ``relative_weight`` is outside
                ``[0, 100]``.
            SubjectNodeError: When ``edge_id`` does not exist.
        """
        from ..exceptions import WeightValidationError

        if relative_weight < 0 or relative_weight > 100:
            raise WeightValidationError("Relative weight must be between 0 and 100")

        edge_row = self.fetchone(
            "SELECT id, parent_id, child_id, relative_weight, is_anchor, weight_source "
            "FROM subject_edges WHERE id = ?",
            (edge_id,),
        )
        if edge_row is None:
            raise SubjectNodeError(f"Subject edge {edge_id} not found")

        old_weight = float(edge_row['relative_weight']) if edge_row['relative_weight'] is not None else 0.0
        child_id = edge_row['child_id']

        with self.transaction():
            # Write the new edge weight + (optionally) anchor flag.
            # Anchor flips run in the same statement so the edge row
            # is internally consistent at every commit boundary.
            if set_anchor:
                self.execute(
                    "UPDATE subject_edges "
                    "SET relative_weight = ?, weight_source = ?, "
                    "    is_anchor = TRUE, "
                    "    updated_at = CURRENT_TIMESTAMP "
                    "WHERE id = ?",
                    (relative_weight, source, edge_id),
                )
            else:
                self.execute(
                    "UPDATE subject_edges "
                    "SET relative_weight = ?, weight_source = ?, "
                    "    updated_at = CURRENT_TIMESTAMP "
                    "WHERE id = ?",
                    (relative_weight, source, edge_id),
                )

            # Record the history row tagged with the new
            # ``edge_weight_edit`` change_type (added by m006). The
            # subject_node_weights table still requires a child node id,
            # so we use the edge's child_id for the FK; ``edge_id``
            # carries the per-parent context that node_id alone cannot.
            #
            # Note: we only reference columns that are actually present
            # in the live phase 2 schema (``user_db_schema_v1_phase2.sql``).
            # Earlier code in this file historically referenced
            # ``relative_weight_value`` / ``weight_type`` which exist
            # only in legacy planning docs — the broad ``except`` below
            # was silently swallowing those bind errors. We keep the
            # ``try/except`` for environments that may not yet have the
            # phase 2 table at all (some early-phase test setups).
            try:
                self.execute(
                    """
                    INSERT INTO subject_node_weights (
                        subject_node_id, weight_value,
                        edited_by, edited_reason,
                        previous_weight, change_type, affected_siblings,
                        edge_id
                    ) VALUES (?, ?, 'user', ?, ?, 'edge_weight_edit', '[]', ?)
                    """,
                    (
                        child_id,
                        relative_weight,
                        reason or 'Edge weight edit',
                        old_weight,
                        edge_id,
                    ),
                )
            except Exception:
                # Phase 2 tables may not exist in older test setups.
                pass

        if self.error_logger:
            self.error_logger.info(
                f"Updated edge {edge_id} relative_weight: {old_weight}% -> {relative_weight}% "
                f"(anchor_set={set_anchor}, source={source})",
                category=ErrorCategory.DATABASE,
            )

        return {
            'ok': True,
            'edge_id': edge_id,
            'old_weight': old_weight,
            'new_weight': relative_weight,
            'anchor_set': bool(set_anchor),
        }

    def _get_relative_weight_siblings(
        self,
        node_id: int
    ) -> List[Dict[str, Any]]:
        """
        Get sibling nodes with their relative weights for rebalancing.

        Args:
            node_id: Reference node ID

        Returns:
            List of sibling dicts with id, name, relative_weight, weight_locked
        """
        # Get parent_id of the node
        node_row = self.fetchone(
            "SELECT parent_id FROM subject_nodes WHERE id = ?",
            (node_id,)
        )

        if not node_row or node_row['parent_id'] is None:
            return []  # Root nodes have no siblings to rebalance with

        parent_id = node_row['parent_id']

        # Get all siblings (excluding self)
        siblings = self.fetchall("""
            SELECT id, name, relative_weight, weight_locked
            FROM subject_nodes
            WHERE parent_id = ? AND id != ? AND status = 'active'
        """, (parent_id, node_id))

        return [
            {
                'id': s['id'],
                'name': s['name'],
                'relative_weight': s['relative_weight'] or 0.0,
                'weight_locked': bool(s['weight_locked'])
            }
            for s in siblings
        ]

    def rebalance_sibling_edge_weights(
        self,
        parent_id: int,
        *,
        exclude_anchored: bool = True,
        reason: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Rebalance sibling edge weights so they sum to 100% under ``parent_id``.

        Stage 2 of the Hierarchical Weight Allocation Implementation
        Plan. This is the **explicit** rebalance entry point — the
        writer methods (:meth:`update_edge_relative_weight`,
        :meth:`update_subject_relative_weight`) no longer call this
        implicitly. Callers must opt in.

        Edge-aware: walks ``subject_edges`` via
        :meth:`EdgesMixin.get_sibling_edges`, not
        ``subject_nodes.parent_id``. Excludes from the adjustable set:

        - Edges with ``is_anchor=TRUE`` (when ``exclude_anchored=True``)
        - Edges whose child node has the legacy
          ``subject_nodes.weight_locked=TRUE`` flag set (both flags
          exclude — they coexist per plan §3.3 / Stage 2 open-question
          decision).

        The unallocated remainder is distributed proportionally across
        the adjustable set. Anchored / locked edges keep their existing
        weight byte-identical.

        Args:
            parent_id: Parent node whose outgoing edges to rebalance.
            exclude_anchored: When True (default), edges with
                ``is_anchor=TRUE`` are skipped. Set False to force
                rebalance across every non-locked edge regardless of
                anchor state (used rarely — typically by a "reset all"
                flow that the user has explicitly confirmed).
            reason: Optional reason recorded on each history row.

        Returns:
            ``{
                'ok': True,
                'parent_id': int,
                'affected_edges': [
                    {'edge_id': int, 'child_id': int,
                     'old_weight': float, 'new_weight': float}, ...
                ],
                'skipped': [
                    {'edge_id': int, 'child_id': int, 'reason': str}, ...
                ]
            }``
        """
        # Enumerate all outgoing edges via the canonical edge query.
        # EdgesMixin.get_sibling_edges is the source of truth for
        # "what are the siblings under this parent" — see plan
        # Stage 1 §"Files to create / modify".
        sibling_edges = self.get_sibling_edges(parent_id)

        if not sibling_edges:
            return {
                'ok': True,
                'parent_id': parent_id,
                'affected_edges': [],
                'skipped': [],
            }

        # Fetch the legacy weight_locked flags in one query so we can
        # filter without a per-edge round-trip. The flag lives on
        # subject_nodes (it predates the polyhierarchy migration); we
        # JOIN on child_id to learn whether each edge's child is
        # locked.
        child_ids = tuple(e['child_id'] for e in sibling_edges)
        placeholders = ','.join('?' * len(child_ids))
        locked_rows = self.fetchall(
            f"SELECT id, weight_locked FROM subject_nodes WHERE id IN ({placeholders})",
            child_ids,
        )
        locked_lookup = {
            row['id']: bool(row['weight_locked']) for row in locked_rows
        }

        adjustable: List[Dict[str, Any]] = []
        skipped: List[Dict[str, Any]] = []

        for edge in sibling_edges:
            edge_id = edge['edge_id']
            child_id = edge['child_id']
            is_anchor = edge['is_anchor']
            is_locked = locked_lookup.get(child_id, False)

            if exclude_anchored and is_anchor:
                skipped.append({
                    'edge_id': edge_id,
                    'child_id': child_id,
                    'reason': 'anchored',
                })
                continue
            if is_locked:
                skipped.append({
                    'edge_id': edge_id,
                    'child_id': child_id,
                    'reason': 'weight_locked',
                })
                continue
            adjustable.append(edge)

        if not adjustable:
            # Everything is anchored or locked — nothing to rebalance.
            return {
                'ok': True,
                'parent_id': parent_id,
                'affected_edges': [],
                'skipped': skipped,
            }

        # Compute the locked/anchored weight footprint and the budget
        # left over for the adjustable edges. NULL weights count as
        # zero so an uncategorized edge participates as 0.
        anchored_total = sum(
            float(e['relative_weight']) if e['relative_weight'] is not None else 0.0
            for e in sibling_edges
            if e not in adjustable
        )
        remainder = max(0.0, 100.0 - anchored_total)

        adjustable_current_total = sum(
            float(e['relative_weight']) if e['relative_weight'] is not None else 0.0
            for e in adjustable
        )

        affected_edges: List[Dict[str, Any]] = []

        with self.transaction():
            if adjustable_current_total <= 0.001:
                # All adjustable edges are zero or null — split the
                # remainder evenly. This is the "first-time rebalance"
                # path where no priors exist to anchor against.
                per_edge = remainder / len(adjustable)
                for edge in adjustable:
                    old_w = (
                        float(edge['relative_weight'])
                        if edge['relative_weight'] is not None
                        else 0.0
                    )
                    new_w = round(per_edge, 3)
                    self._write_rebalanced_edge_weight(
                        edge_id=edge['edge_id'],
                        child_id=edge['child_id'],
                        old_weight=old_w,
                        new_weight=new_w,
                        reason=reason,
                    )
                    affected_edges.append({
                        'edge_id': edge['edge_id'],
                        'child_id': edge['child_id'],
                        'old_weight': old_w,
                        'new_weight': new_w,
                    })
            else:
                # Proportional distribution — keep each edge's relative
                # share of the adjustable pool, scaled to fill the
                # remainder budget.
                for edge in adjustable:
                    old_w = (
                        float(edge['relative_weight'])
                        if edge['relative_weight'] is not None
                        else 0.0
                    )
                    proportion = old_w / adjustable_current_total
                    new_w = round(proportion * remainder, 3)
                    self._write_rebalanced_edge_weight(
                        edge_id=edge['edge_id'],
                        child_id=edge['child_id'],
                        old_weight=old_w,
                        new_weight=new_w,
                        reason=reason,
                    )
                    affected_edges.append({
                        'edge_id': edge['edge_id'],
                        'child_id': edge['child_id'],
                        'old_weight': old_w,
                        'new_weight': new_w,
                    })

        if self.error_logger:
            self.error_logger.info(
                f"Rebalanced {len(affected_edges)} edges under parent {parent_id} "
                f"(skipped {len(skipped)}; anchored_total={anchored_total}%)",
                category=ErrorCategory.DATABASE,
            )

        return {
            'ok': True,
            'parent_id': parent_id,
            'affected_edges': affected_edges,
            'skipped': skipped,
        }

    def _write_rebalanced_edge_weight(
        self,
        *,
        edge_id: int,
        child_id: int,
        old_weight: float,
        new_weight: float,
        reason: Optional[str],
    ) -> None:
        """Internal helper: update one edge weight + log auto_recalculate history.

        Used exclusively by :meth:`rebalance_sibling_edge_weights`.
        Caller is expected to already hold a ``self.transaction()``.
        """
        self.execute(
            "UPDATE subject_edges "
            "SET relative_weight = ?, "
            "    weight_source = CASE "
            "        WHEN weight_source = 'official' THEN 'official' "
            "        WHEN weight_source = 'user_explicit' THEN 'user_explicit' "
            "        ELSE 'derived' "
            "    END, "
            "    updated_at = CURRENT_TIMESTAMP "
            "WHERE id = ?",
            (new_weight, edge_id),
        )
        # Mirror the value onto the legacy ``subject_nodes.relative_weight``
        # column so chip-render and other read paths that have not yet
        # been cut over to ``subject_edges`` see the rebalanced value.
        # Without this the audit log records the change but the UI keeps
        # displaying the pre-rebalance number until Stage 10 drops the
        # legacy column. Mirrors the pattern in
        # ``update_subject_relative_weight``.
        self.execute(
            "UPDATE subject_nodes "
            "SET relative_weight = ?, "
            "    weight_source = CASE "
            "        WHEN weight_source = 'official' THEN 'official' "
            "        ELSE 'derived' "
            "    END, "
            "    updated_at = CURRENT_TIMESTAMP "
            "WHERE id = ?",
            (new_weight, child_id),
        )
        try:
            self.execute(
                """
                INSERT INTO subject_node_weights (
                    subject_node_id, weight_value,
                    edited_by, edited_reason,
                    previous_weight, change_type, affected_siblings,
                    edge_id
                ) VALUES (?, ?, 'system', ?, ?, 'auto_recalculate', '[]', ?)
                """,
                (
                    child_id,
                    new_weight,
                    reason or 'Auto-rebalance',
                    old_weight,
                    edge_id,
                ),
            )
        except Exception:
            # Phase 2 history table may not exist in older test setups.
            pass

    def get_subjects_with_effective_weights(
        self,
        exam_context_id: int,
        include_children: bool = True
    ) -> List[Dict[str, Any]]:
        """
        Get all subjects with calculated effective weights.

        Effective weight = parent's midpoint x (relative_weight / 100)
        For top-level subjects, effective weight = midpoint of range

        Stage 5 extension (``WEIGHT_ALLOCATION_IMPLEMENTATION_PLAN.md``):
        each subject's ``weight`` dict now also carries ``q_typical`` —
        the integer question count for the subject under its parent path
        when the exam declares a ``length_typical``. When the exam is
        ``length_kind='unknown'``, ``q_typical`` is ``None``. Legacy
        callers that ignore the field continue to work unchanged.

        Args:
            exam_context_id: Exam context ID
            include_children: Include children in the hierarchy

        Returns:
            List of subject dicts with weight information:
            [
                {
                    'id': int,
                    'name': str,
                    'parent_id': int | None,
                    'level_type': str,
                    'weight': {
                        'absolute_low': float | None,
                        'absolute_high': float | None,
                        'relative': float | None,
                        'effective': float,
                        'effective_low': float,  # calculated from parent range
                        'effective_high': float,
                        'source': str,
                        'locked': bool,
                        'confidence': str,  # 'high', 'medium', 'low'
                        'q_typical': int | None  # Stage 5 — int when
                            # the exam has a length_typical, NULL when
                            # length_kind='unknown'.
                    },
                    'children': [...] if include_children
                },
                ...
            ]
        """
        # Get exam context
        exam_config = self.get_exam_context_config(exam_context_id)
        if not exam_config:
            raise ValueError(f"Exam context {exam_context_id} not found")

        exam_name = exam_config.exam_name

        # Stage 5 — read the exam length triple once so the recursive
        # walk can attach ``q_typical`` to every subject's weight dict.
        # When the exam is ``length_kind='unknown'`` (no planning
        # baseline), ``length_typical`` is ``None`` and ``q_typical``
        # degrades to ``None`` on every node.
        try:
            length_info = self.get_exam_length(exam_context_id)
            length_typical = length_info.get('typical')
        except Exception:
            # Exam-length triple is a newer column; older test fixtures
            # may not have it. Degrade gracefully — same behavior as
            # length_kind='unknown'.
            length_typical = None

        def calculate_effective_weights(
            parent_id: Optional[int],
            parent_effective_low: float = 100.0,
            parent_effective_high: float = 100.0,
            parent_q_typical: Optional[float] = None,
        ) -> List[Dict[str, Any]]:
            """Recursively calculate effective weights."""

            if parent_id is None:
                query = """
                    SELECT * FROM subject_nodes
                    WHERE exam_context = ? AND parent_id IS NULL AND status = 'active'
                    ORDER BY sort_order, name
                """
                params = (exam_name,)
            else:
                query = """
                    SELECT * FROM subject_nodes
                    WHERE exam_context = ? AND parent_id = ? AND status = 'active'
                    ORDER BY sort_order, name
                """
                params = (exam_name, parent_id)

            rows = self.fetchall(query, params)
            subjects = []

            for row in rows:
                abs_low = row['exam_weight_low']
                abs_high = row['exam_weight_high']
                relative = row['relative_weight']
                source = row['weight_source'] or 'user_defined'
                locked = bool(row['weight_locked'])

                # Calculate effective weights
                if abs_low is not None:
                    # Has absolute weight - use it directly
                    effective_low = abs_low
                    effective_high = abs_high if abs_high is not None else abs_low
                    effective = (effective_low + effective_high) / 2
                    confidence = 'high' if source == 'official' else 'medium'
                elif relative is not None:
                    # Has relative weight - calculate from parent
                    parent_midpoint = (parent_effective_low + parent_effective_high) / 2
                    effective = parent_midpoint * (relative / 100)
                    effective_low = parent_effective_low * (relative / 100)
                    effective_high = parent_effective_high * (relative / 100)
                    confidence = 'medium' if source in ('official', 'derived') else 'low'
                else:
                    # No weight information
                    effective = 0
                    effective_low = 0
                    effective_high = 0
                    confidence = 'none'

                # Stage 5 — compute q_typical for this node from the
                # effective midpoint when length_typical is known.
                # Root nodes (parent_id is None): the System-level
                # carries an `exam_weight_low/high` range or no info;
                # `effective` is the percentage of the whole exam.
                # Child nodes: derive from the parent's q_typical via
                # the per-edge relative_weight. We do NOT call the
                # Hamilton allocator here because this read-side path
                # is whole-tree and rounds each node independently
                # (per the float-then-round contract for the
                # node-keyed call site). The per-parent allocator is
                # available via :meth:`get_effective_question_counts`
                # for callers that need integer Hamilton output.
                if length_typical is None:
                    q_typical: Optional[int] = None
                elif parent_id is None:
                    # System level: percentage of the whole exam.
                    q_typical = int(round(effective * length_typical / 100.0))
                elif parent_q_typical is not None and relative is not None:
                    q_typical = int(round(parent_q_typical * (relative / 100.0)))
                elif parent_q_typical is not None and abs_low is not None:
                    # Child with explicit absolute weight (rare for
                    # non-root): use the midpoint as a percent of the
                    # parent's effective range. We treat the absolute
                    # weight as a slice of the whole exam.
                    q_typical = int(round(effective * length_typical / 100.0))
                else:
                    q_typical = None

                subject_dict = {
                    'id': row['id'],
                    'name': row['name'],
                    'parent_id': row['parent_id'],
                    'level_type': row['level_type'],
                    'weight': {
                        'absolute_low': abs_low,
                        'absolute_high': abs_high,
                        'relative': relative,
                        'effective': round(effective, 3),
                        'effective_low': round(effective_low, 3),
                        'effective_high': round(effective_high, 3),
                        'source': source,
                        'locked': locked,
                        'confidence': confidence,
                        'q_typical': q_typical,
                    }
                }

                if include_children:
                    # Recursively get children — thread q_typical down
                    # so child nodes can scale their share of the
                    # parent's question budget.
                    subject_dict['children'] = calculate_effective_weights(
                        row['id'],
                        effective_low if effective_low > 0 else parent_effective_low,
                        effective_high if effective_high > 0 else parent_effective_high,
                        q_typical if q_typical is not None else parent_q_typical,
                    )

                subjects.append(subject_dict)

            return subjects

        return calculate_effective_weights(None)

    # =====================================================================
    # Stage 5 — Question allocation read-side API
    # (WEIGHT_ALLOCATION_IMPLEMENTATION_PLAN.md §"Stage 5")
    # =====================================================================

    def get_effective_question_counts(
        self,
        exam_context_id: int,
    ) -> List[Dict[str, Any]]:
        """Return per-edge effective question counts for an exam context.

        Walks ``subject_edges`` for every node belonging to the exam
        context (matched via ``subject_nodes.exam_context = exam_name``)
        and emits one row per edge. Each row carries:

        * ``edge_id``        — ``subject_edges.id``
        * ``child_id``       — ``subject_edges.child_id``
        * ``child_name``     — ``subject_nodes.name`` for the child
        * ``parent_id``      — ``subject_edges.parent_id``
        * ``parent_name``    — ``subject_nodes.name`` for the parent
        * ``parent_path``    — ``" / ".join(ancestor_names)`` from root
          down to the parent. Used for stable sort and UI display.
        * ``relative_weight`` — ``subject_edges.relative_weight`` (or
          ``None`` when uncategorized).
        * ``weight_source``  — ``subject_edges.weight_source``
        * ``is_anchor``      — bool
        * ``q_typical``      — question count under this edge when
          ``length_kind != 'unknown'``, else ``None``. Computed by
          walking down from the root System level via the per-parent
          Hamilton allocator so totals match the centralized
          :meth:`allocate_questions_hamilton` contract from Stage 1.
          When the exam is adaptive (``length_kind='range'``) this is
          a ``float`` (raw share, not integer-rounded); otherwise an
          ``int``.
        * ``q_low`` / ``q_high`` — integer question counts derived from
          the System-level ``exam_weight_low/high`` range (still on
          ``subject_nodes``, per design §2 Non-Goals) propagated through
          per-edge ``relative_weight``. ``None`` when length is unknown.
        * ``is_adaptive``    — bool. ``True`` iff the exam context's
          ``length_kind == 'range'`` (Stage 8). Stamped on every row
          (including the synthetic root rows) so downstream UI code
          can format ``q_typical`` as ``~26.4 q (planning estimate)``
          for adaptive exams and ``~26 q`` otherwise.

        Behavior under ``length_kind='unknown'``:
            ``q_typical``, ``q_low``, ``q_high`` are all ``None`` so the
            UI can render percentages without fabricating integer
            counts that the user would mistake for grounded numbers.
            ``is_adaptive`` is ``False`` (CAT semantics only apply
            when the planning baseline is known).

        Caching is intentionally **not** applied. WIMI hierarchies are
        <10K nodes and the recursive walk benchmarks under 10 ms per
        ``POLYHIERARCHY_MIGRATION.md`` §11. A cache would add
        invalidation complexity (every weight write would need to bust
        it) for negligible gain.

        Ordering: stable, by ``parent_path`` ASC, then ``sort_order``
        ASC, then ``edge_id`` ASC. Ties on parent_path are rare (only
        possible if two parents share the same lineage names), but the
        triple key guarantees a deterministic order suitable for
        analytics tables and regression assertions.

        Args:
            exam_context_id: Exam context whose subject tree is walked.

        Returns:
            A flat list of dicts as described above. Empty when the
            exam context has no subject edges yet.

        Raises:
            ValueError: When ``exam_context_id`` does not exist.
        """
        exam_config = self.get_exam_context_config(exam_context_id)
        if not exam_config:
            raise ValueError(f"Exam context {exam_context_id} not found")
        exam_name = exam_config.exam_name

        # Stage 4 — pull the length triple. When kind='unknown' the
        # ``typical`` slot is None and every q_* is None.
        try:
            length_info = self.get_exam_length(exam_context_id)
            length_typical = length_info.get('typical')
            length_kind = length_info.get('kind') or 'unknown'
        except Exception:
            length_typical = None
            length_kind = 'unknown'

        # Stage 8 — adaptive (CAT) exams have a planning baseline but
        # no fixed item count. The allocator should skip integer
        # rounding so downstream UI renders ``~26.4 q (planning
        # estimate)`` instead of fabricating precision the exam
        # doesn't have. The flag also rides on every returned row so
        # the bridge layer doesn't need to re-look-up the exam config.
        is_adaptive = length_kind == 'range'

        # Roots: nodes belonging to this exam_context with no incoming
        # edge **from an active parent** (#260). These are the System-level
        # nodes that carry official range semantics on
        # ``subject_nodes.exam_weight_low/high``.
        #
        # The parent status join matches `get_subject_hierarchy` above and
        # `dimensions.py`'s cascade. Keeping the two in step is the point: a
        # node the tree editor draws at the top level must also be a top-level
        # share of the Q budget, or the student sees a subject whose questions
        # are allocated to nobody. Visible and counted are the same predicate.
        root_rows = self.fetchall(
            """
            SELECT sn.id, sn.name, sn.sort_order,
                   sn.exam_weight_low, sn.exam_weight_high,
                   sn.relative_weight AS legacy_relative_weight
            FROM subject_nodes sn
            WHERE sn.exam_context = ?
              AND sn.status = 'active'
              AND NOT EXISTS (
                  SELECT 1 FROM subject_edges se
                  JOIN subject_nodes p ON p.id = se.parent_id
                  WHERE se.child_id = sn.id
                    AND p.status = 'active'
              )
            ORDER BY sn.sort_order ASC, sn.id ASC
            """,
            (exam_name,),
        )

        results: List[Dict[str, Any]] = []
        # Cycle guard: a defensive recursion-visit set on the path
        # (NOT global) so a node that legitimately appears under
        # multiple parents still gets fully walked under each one.
        # Cycles in subject_edges are blocked at write-time by
        # EdgesMixin.add_edge, but the guard is cheap insurance.
        def _walk(
            parent_id: int,
            parent_name: str,
            parent_path: str,
            parent_q_typical: Optional[int],
            parent_q_low: Optional[int],
            parent_q_high: Optional[int],
            ancestors: set,
        ) -> None:
            # Use the Stage 1 Hamilton allocator for the per-parent
            # integer distribution so q_typical totals match the
            # canonical writer contract.
            sibling_edges = self.get_sibling_edges(parent_id)
            if not sibling_edges:
                return

            if parent_q_typical is not None and parent_q_typical > 0:
                # Stage 1 contract: the allocator returns
                # {edge_id: int} summing to parent_q_typical (modulo
                # anchored-clamp edge cases).
                # Stage 8: pass ``is_adaptive`` so adaptive (CAT)
                # exams skip integer rounding and return float shares.
                # In adaptive mode the parent_q_typical is a float
                # propagated from the root; we forward it as-is so
                # precision is preserved end-to-end. The allocator's
                # adaptive branch coerces to float internally.
                allocations = self.allocate_questions_hamilton(
                    parent_id,
                    parent_q_typical if is_adaptive else int(parent_q_typical),
                    is_adaptive=is_adaptive,
                )
            else:
                allocations = {edge['edge_id']: None for edge in sibling_edges}

            for edge in sibling_edges:
                edge_id = edge['edge_id']
                child_id = edge['child_id']
                child_name = edge['child_name']
                rw = edge['relative_weight']

                # Range propagation: q_low/q_high scale by per-edge
                # relative_weight (falling back to 0 when NULL so we
                # don't propagate a fictional share).
                if (
                    parent_q_low is not None
                    and parent_q_high is not None
                    and rw is not None
                ):
                    edge_q_low = int(math.floor(parent_q_low * rw / 100.0))
                    edge_q_high = int(math.ceil(parent_q_high * rw / 100.0))
                elif (
                    parent_q_low is not None
                    and parent_q_high is not None
                    and rw is None
                ):
                    # Uncategorized edge — no information to scale by.
                    edge_q_low = None
                    edge_q_high = None
                else:
                    edge_q_low = None
                    edge_q_high = None

                edge_q_typical = allocations.get(edge_id)

                path = f"{parent_path} / {child_name}" if parent_path else parent_name

                results.append({
                    'edge_id': edge_id,
                    'child_id': child_id,
                    'child_name': child_name,
                    'parent_id': parent_id,
                    'parent_name': parent_name,
                    'parent_path': parent_path,
                    'relative_weight': rw,
                    'weight_source': edge['weight_source'],
                    'is_anchor': bool(edge['is_anchor']),
                    'q_typical': edge_q_typical,
                    'q_low': edge_q_low,
                    'q_high': edge_q_high,
                    # Stage 8 — adaptive flag rides on every row so
                    # the bridge layer doesn't need a second lookup
                    # and the UI can pick the right q_typical formatter
                    # (``~26.4 q (planning estimate)`` vs ``~26 q``).
                    'is_adaptive': is_adaptive,
                })

                # Descend only if we haven't visited this node on the
                # current path (defensive cycle guard).
                if child_id in ancestors:
                    continue
                _walk(
                    child_id,
                    child_name,
                    path,
                    edge_q_typical,
                    edge_q_low,
                    edge_q_high,
                    ancestors | {child_id},
                )

        for root in root_rows:
            root_id = root['id']
            root_name = root['name']

            # Compute the root's q_typical / q_low / q_high from the
            # System-level range columns (still on subject_nodes per
            # design §2 Non-Goals).
            #
            # Stage 8: in adaptive (CAT) mode the typical is a float
            # so the float precision propagates down to children via
            # the allocator's adaptive branch. q_low/q_high remain
            # integers because they're floor/ceil of the official
            # range — that's the user-visible "best case / worst
            # case" question count and rounding it doesn't introduce
            # fake precision.
            abs_low = root['exam_weight_low']
            abs_high = root['exam_weight_high']
            if length_typical is None:
                root_q_typical: Optional[Any] = None
                root_q_low: Optional[int] = None
                root_q_high: Optional[int] = None
            elif abs_low is not None:
                root_q_low = int(math.floor(abs_low * length_typical / 100.0))
                if abs_high is not None:
                    root_q_high = int(math.ceil(abs_high * length_typical / 100.0))
                else:
                    root_q_high = root_q_low
                # Typical = midpoint, integer-rounded for non-adaptive
                # / float-preserved for adaptive so the chip can show
                # ``~84.0 q (planning estimate)`` for a System under a
                # CAT exam.
                mid = (abs_low + (abs_high if abs_high is not None else abs_low)) / 2.0
                root_q_typical_raw = mid * length_typical / 100.0
                root_q_typical = (
                    root_q_typical_raw if is_adaptive
                    else int(round(root_q_typical_raw))
                )
            else:
                # No range info on root. Some user-defined exams set
                # everything via the relative-weight chain only; in
                # that case the root's effective share is 100% of the
                # exam (a single system) — but with multiple systems
                # and no range info, we have no signal. Fall back to
                # the whole-exam budget so child allocations still
                # work; the UI clearly shows the missing data.
                root_q_typical = (
                    float(length_typical) if is_adaptive else length_typical
                )
                root_q_low = length_typical
                root_q_high = length_typical

            # Emit a synthetic row for the root System node itself so
            # the UI chip-stamping code (which keys on ``child_id``)
            # finds a ``q_typical`` for the System chips visible at
            # the top of the tree. Roots have no incoming edge, so we
            # use ``edge_id=None`` and ``parent_id=None`` as the
            # convention for "this is a root, not an edge row".
            results.append({
                'edge_id': None,
                'child_id': root_id,
                'child_name': root_name,
                'parent_id': None,
                'parent_name': None,
                'parent_path': '',
                'relative_weight': None,
                'weight_source': 'official',
                'is_anchor': False,
                'q_typical': root_q_typical,
                'q_low': root_q_low,
                'q_high': root_q_high,
                # Stage 8 — root rows also carry the adaptive flag so
                # downstream UI doesn't need a side-channel lookup.
                'is_adaptive': is_adaptive,
            })

            _walk(
                root_id,
                root_name,
                '',
                root_q_typical,
                root_q_low,
                root_q_high,
                ancestors={root_id},
            )

        # Stable sort: parent_path → child sort_order is already the
        # walk order, but assert the contract for callers that depend
        # on it. Root rows (edge_id=None) sort first within their
        # empty parent_path bucket via the explicit None-handling key.
        results.sort(key=lambda r: (r['parent_path'], r['edge_id'] is not None, r['edge_id'] or 0))
        return results

    def get_weight_config_for_exam(
        self,
        exam_context_id: int
    ) -> Dict[str, Any]:
        """
        Get weight configuration for an exam context.

        Args:
            exam_context_id: Exam context ID

        Returns:
            Dictionary with weight configuration:
            {
                'weight_mode': str,  # 'official_ranges', 'official_fixed', 'user_defined'
                'has_official_weights': bool,
                'official_weight_count': int,
                'user_weight_count': int,
                'source_name': str | None,
                'source_url': str | None,
                'total_weight_sum': float,
                'weight_complete': bool
            }
        """
        # Get exam context
        exam_config = self.get_exam_context_config(exam_context_id)
        if not exam_config:
            raise ValueError(f"Exam context {exam_context_id} not found")

        exam_name = exam_config.exam_name

        # Count weights by source
        counts = self.fetchone("""
            SELECT
                SUM(CASE WHEN weight_source = 'official' THEN 1 ELSE 0 END) as official_count,
                SUM(CASE WHEN weight_source != 'official' THEN 1 ELSE 0 END) as user_count,
                SUM(CASE WHEN exam_weight_low IS NOT NULL THEN 1 ELSE 0 END) as has_absolute,
                SUM(CASE WHEN exam_weight_low != exam_weight_high THEN 1 ELSE 0 END) as has_range
            FROM subject_nodes
            WHERE exam_context = ? AND parent_id IS NULL AND status = 'active'
        """, (exam_name,))

        official_count = counts['official_count'] or 0
        user_count = counts['user_count'] or 0
        has_ranges = (counts['has_range'] or 0) > 0

        # Determine weight mode
        if official_count > 0:
            weight_mode = 'official_ranges' if has_ranges else 'official_fixed'
        else:
            weight_mode = 'user_defined'

        # Get source info from first official weight
        source_info = self.fetchone("""
            SELECT exam_source
            FROM subject_nodes
            WHERE exam_context = ? AND weight_source = 'official' AND status = 'active'
            LIMIT 1
        """, (exam_name,))

        # Calculate total weight
        weight_sum = self.fetchone("""
            SELECT SUM((COALESCE(exam_weight_low, 0) + COALESCE(exam_weight_high, exam_weight_low, 0)) / 2.0) as total
            FROM subject_nodes
            WHERE exam_context = ? AND parent_id IS NULL AND status = 'active'
        """, (exam_name,))

        total = weight_sum['total'] or 0.0

        return {
            'weight_mode': weight_mode,
            'has_official_weights': official_count > 0,
            'official_weight_count': official_count,
            'user_weight_count': user_count,
            'source_name': source_info['exam_source'] if source_info else None,
            'source_url': None,  # Could be stored in exam_contexts weight_validation_rules
            'total_weight_sum': round(total, 1),
            'weight_complete': abs(total - 100.0) < 1.0  # Within 1% of 100
        }

    def create_subject_node_with_weight(
        self,
        exam_context: str,
        name: str,
        level_type: str,
        parent_id: Optional[int] = None,
        exam_weight_low: Optional[float] = None,
        exam_weight_high: Optional[float] = None,
        relative_weight: Optional[float] = None,
        weight_source: str = 'user_defined',
        weight_locked: bool = False,
        exam_source: Optional[str] = None,
        sort_order: int = 1,
        outline_type: str = 'content',
        dimension_id: Optional[int] = None
    ) -> SubjectNode:
        """
        Create a subject node with full weight configuration.

        This is an enhanced version of create_subject_node that supports
        the hybrid weight system and multi-dimensional hierarchies.

        Args:
            exam_context: Exam code (e.g., 'USMLE Step 1')
            name: Node name
            level_type: Hierarchy level (e.g., 'System', 'Topic')
            parent_id: Parent node ID for hierarchy
            exam_weight_low: Lower bound of absolute weight
            exam_weight_high: Upper bound of absolute weight
            relative_weight: Relative weight within parent (0-100)
            weight_source: Source of weight ('official', 'derived', 'user_estimate', 'user_defined')
            weight_locked: Whether weight can be edited
            exam_source: Source document for weights
            sort_order: Display order
            outline_type: Type of outline
            dimension_id: Dimension ID for multi-dimensional exams (NULL for simple exams)

        Returns:
            Created SubjectNode object
        """
        from ..exceptions import WeightValidationError

        # Validate weight source
        valid_sources = ('official', 'derived', 'user_estimate', 'user_defined')
        if weight_source not in valid_sources:
            raise WeightValidationError(f"Invalid weight_source: {weight_source}. Must be one of {valid_sources}")

        # Validate weights
        if exam_weight_low is not None and exam_weight_low < 0:
            raise WeightValidationError("exam_weight_low cannot be negative")
        if exam_weight_high is not None and exam_weight_high < 0:
            raise WeightValidationError("exam_weight_high cannot be negative")
        if relative_weight is not None and (relative_weight < 0 or relative_weight > 100):
            raise WeightValidationError("relative_weight must be between 0 and 100")

        # If only low is provided, set high to same value
        if exam_weight_low is not None and exam_weight_high is None:
            exam_weight_high = exam_weight_low

        # Check for duplicates
        if parent_id is None:
            existing = self.fetchone(
                "SELECT id FROM subject_nodes WHERE exam_context = ? AND name = ? AND parent_id IS NULL AND status = 'active'",
                (exam_context, name)
            )
        else:
            existing = self.fetchone(
                "SELECT id FROM subject_nodes WHERE exam_context = ? AND name = ? AND parent_id = ? AND status = 'active'",
                (exam_context, name, parent_id)
            )

        if existing:
            raise SubjectNodeError(f"Subject node already exists: {exam_context}/{name}")

        try:
            with self.transaction():
                cursor = self.execute("""
                    INSERT INTO subject_nodes (
                        exam_context, name, parent_id, level_type, sort_order,
                        exam_weight_low, exam_weight_high, exam_source,
                        relative_weight, weight_source, weight_locked,
                        outline_type, dimension_id, status
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active')
                """, (
                    exam_context, name, parent_id, level_type, sort_order,
                    exam_weight_low, exam_weight_high, exam_source,
                    relative_weight, weight_source, weight_locked,
                    outline_type, dimension_id
                ))

                node_id = cursor.lastrowid

                # Polyhierarchy: mirror create_subject_node by writing a
                # primary subject_edges row whenever parent_id is set, so
                # the edge-based traversal helpers (and the polyhierarchy-
                # aware get_subject_hierarchy) see this parent-child
                # relationship. Guarded against legacy DBs that pre-date
                # the m004 migration.
                if parent_id is not None:
                    try:
                        self.execute(
                            """
                            INSERT OR IGNORE INTO subject_edges
                                (parent_id, child_id, is_primary, display_order)
                            VALUES (?, ?, TRUE, ?)
                            """,
                            (parent_id, node_id, sort_order or 0),
                        )
                    except Exception:
                        pass

                if self.error_logger:
                    self.error_logger.debug(
                        f"Created subject node with weight: {name} (ID: {node_id})",
                        category=ErrorCategory.DATABASE
                    )

                result_node = self.get_subject_node(node_id)

                return result_node

        except DatabaseIntegrityError as e:
            if "UNIQUE constraint failed" in str(e):
                raise SubjectNodeError(
                    f"Subject node already exists: {exam_context}/{name}"
                ) from e
            raise

    # =====================================================================
    # Stage 7 — Interval-Rounding Feasibility Checker
    # (docs/planning/WEIGHT_ALLOCATION_IMPLEMENTATION_PLAN.md §"Stage 7";
    #  docs/planning/HIERARCHICAL_WEIGHT_ALLOCATION_REWORK.md §3.5)
    #
    # Save-then-warn: backend never refuses a write. These methods are
    # pure read-side validators.
    #
    # **THEY NO LONGER REPORT A FAULT (#664, owner 2026-10-10).** They
    # produced a per-parent verdict on whether the children's [low, high]
    # ranges fit inside the parent's — 'over', 'infeasible', 'under' — and
    # every one of those presumed that a parent's weight CONTAINS its
    # children's. #64 denies it: a weight is a percentage of the whole exam
    # at any depth. So `status` is always 'ok' now and what remains is the
    # arithmetic: the children's summed low and high, in per cent and in
    # questions, beside the parent's own q range. The full reasoning is at
    # the decision point inside validate_hierarchy_feasibility.
    #
    # The name of this section is left as Stage 7 wrote it, because the two
    # planning documents it cites are the record of what was built and why.
    #
    # Appended at the end of the mixin to dodge merge conflicts with the
    # parallel Stage 8 (CAT) work that modifies allocate_questions_hamilton
    # and get_effective_question_counts above.
    # =====================================================================

    @staticmethod
    def _index_q_ranges(
        counts: Sequence[Mapping[str, Any]],
    ) -> Dict[int, Tuple[Optional[int], Optional[int], Optional[int]]]:
        """Collapse ``get_effective_question_counts`` rows to one range per node.

        The three bounds are maximised **independently**, which is what
        the per-parent scan in :meth:`_resolve_parent_q_range` did when
        it read the same rows one parent at a time. A polyhierarchy node
        appears once per incoming edge, and the convention is the most
        generous bound (matching ``_compute_parent_q_budget``'s
        chip-stamping); this reproduces it exactly rather than
        approximating it with, say, the row having the largest
        ``q_typical``.
        """
        index: Dict[int, Tuple[Optional[int], Optional[int], Optional[int]]] = {}
        for row in counts:
            child_id = row['child_id']
            best_low, best_high, best_typical = index.get(child_id, (None, None, None))
            q_low = row.get('q_low')
            q_high = row.get('q_high')
            q_typical = row.get('q_typical')
            if q_low is not None and (best_low is None or q_low > best_low):
                best_low = q_low
            if q_high is not None and (best_high is None or q_high > best_high):
                best_high = q_high
            if q_typical is not None and (best_typical is None or q_typical > best_typical):
                best_typical = q_typical
            index[child_id] = (best_low, best_high, best_typical)
        return index

    def _resolve_parent_q_range(
        self,
        parent_id: int,
        length_typical: int,
        q_range_index: Optional[
            Dict[int, Tuple[Optional[int], Optional[int], Optional[int]]]
        ] = None,
    ) -> Tuple[Optional[int], Optional[int], Optional[int]]:
        """Return ``(parent_low_q, parent_high_q, parent_typical_q)`` for a parent.

        Helper for :meth:`validate_hierarchy_feasibility`. The parent's
        question range is derived in one of two ways:

        * **System (root) parents**: use ``subject_nodes.exam_weight_low``
          and ``exam_weight_high`` scaled by ``length_typical`` — these
          are the official-outline percentage ranges that stay on the
          node per design §2 Non-Goals.
        * **Non-root parents**: walk the effective-question-counts table
          produced by :meth:`get_effective_question_counts` (which is
          already polyhierarchy-aware and Hamilton-consistent) and pick
          the row matching ``parent_id``. ``q_low``/``q_high``/
          ``q_typical`` come straight from that row.

        When the parent's range information is unavailable (no exam
        weight set, no edge weights propagated yet), returns
        ``(None, None, None)``. The caller treats that as ``'ok'``
        because there's no constraint to violate.

        ``q_range_index`` is the whole-exam answer, precomputed once by
        :meth:`_index_q_ranges`. **It exists because the non-root branch
        below is the most expensive line in the tree editor** (#177):
        ``get_effective_question_counts`` walks the entire tree through
        the Hamilton allocator, and calling it per parent recomputed the
        identical table once for every parent, keeping one node's rows
        and discarding the rest. Measured on the owner's profile (425
        parents, 10,453 nodes): **403 calls, 16.81 s, 98.9% of a 17 s
        total**. Pass the index when validating more than one parent of
        the same exam; omit it and the behaviour is unchanged, which is
        what every single-parent caller still does.
        """
        # System-level: read the absolute range straight off subject_nodes.
        node_row = self.fetchone(
            """
            SELECT exam_weight_low, exam_weight_high
            FROM subject_nodes
            WHERE id = ?
            """,
            (parent_id,),
        )
        if node_row is None:
            return (None, None, None)

        is_root = self.fetchone(
            "SELECT 1 FROM subject_edges WHERE child_id = ? LIMIT 1",
            (parent_id,),
        ) is None

        if (
            is_root
            and node_row['exam_weight_low'] is not None
            and node_row['exam_weight_high'] is not None
        ):
            plow_pct = float(node_row['exam_weight_low'])
            phigh_pct = float(node_row['exam_weight_high'])
            parent_low_q = int(math.floor(plow_pct * length_typical / 100.0))
            parent_high_q = int(math.floor(phigh_pct * length_typical / 100.0))
            # Typical = midpoint, rounded to nearest whole question
            # (same convention used by get_effective_question_counts).
            mid_pct = (plow_pct + phigh_pct) / 2.0
            parent_typical_q = int(round(mid_pct * length_typical / 100.0))
            return (parent_low_q, parent_high_q, parent_typical_q)

        # Non-root: defer to the canonical walker. Picks the row for the
        # parent under any incoming-edge context (polyhierarchy nodes
        # have multiple rows; pick the largest for the most generous
        # bound — matches _compute_parent_q_budget's chip-stamping
        # convention).
        #
        # A precomputed index answers this without touching the database
        # at all. A parent absent from the index has no row in the
        # counts table, which is the same "no constraint to violate"
        # case the scan below reaches by finding no match.
        if q_range_index is not None:
            return q_range_index.get(parent_id, (None, None, None))

        exam_row = self.fetchone(
            """
            SELECT ec.id AS exam_context_id
            FROM subject_nodes sn
            JOIN exam_contexts ec ON ec.exam_name = sn.exam_context
            WHERE sn.id = ?
            """,
            (parent_id,),
        )
        if exam_row is None:
            return (None, None, None)

        try:
            counts = self.get_effective_question_counts(
                exam_row['exam_context_id']
            )
        except Exception:
            return (None, None, None)

        best_low: Optional[int] = None
        best_high: Optional[int] = None
        best_typical: Optional[int] = None
        for row in counts:
            if row['child_id'] != parent_id:
                continue
            q_low = row.get('q_low')
            q_high = row.get('q_high')
            q_typical = row.get('q_typical')
            if q_typical is not None and (best_typical is None or q_typical > best_typical):
                best_typical = q_typical
            if q_low is not None and (best_low is None or q_low > best_low):
                best_low = q_low
            if q_high is not None and (best_high is None or q_high > best_high):
                best_high = q_high

        return (best_low, best_high, best_typical)

    def validate_hierarchy_feasibility(
        self,
        parent_id: int,
        length_typical: int,
        q_range_index: Optional[
            Dict[int, Tuple[Optional[int], Optional[int], Optional[int]]]
        ] = None,
    ) -> Dict[str, Any]:
        """Validate that a parent's child weights are feasible.

        Stage 7 of the Hierarchical Weight Allocation Implementation
        Plan. Pure read-side validator — never writes, never refuses.
        Produces a structured report the UI consumes to render the
        soft-warning badge in the weight modal (and the warning dots
        on tree rows whose parent is non-``'ok'``).

        Math:

        * ``parent_low_q  = ⌊parent_low_pct  · N / 100⌋``
        * ``parent_high_q = ⌊parent_high_pct · N / 100⌋``
        * ``child_low_q[i]  = ⌈child_low_pct[i]  · N / 100⌉``
        * ``child_high_q[i] = ⌈child_high_pct[i] · N / 100⌉``
        * Outward rounding (floor on parent caps, ceil on child caps)
          *widens* intervals rather than over-constraining them, per
          design §3.5.

        **`status` is always ``'ok'`` and ``violators`` is always empty
        (#664, owner 2026-10-10).** This method reports figures, not a
        verdict.

        It used to decide between ``'over'``, ``'infeasible'`` and
        ``'under'``, each by summing the children's weights and comparing
        them with the parent's. **#64 makes that comparison meaningless**:
        a weight is a percentage of the whole exam at any depth, never a
        share of the subject above it, so a child may legitimately carry
        more than its parent and the three faults fired on correct data.
        The reasoning, the measurement and why ``'under'`` went with the
        other two are at the decision point in the body — read that before
        reinstating anything here.

        What the figures below still mean is unchanged and is honest: the
        children's summed low and high, in per cent and in ceiling-rounded
        questions, beside the parent's own floor-rounded q range. A caller
        that wants to *show* those numbers may; one that wants to call them
        a fault may not.

        Args:
            parent_id: ``subject_nodes.id`` whose outgoing edges to
                validate.
            length_typical: Exam length integer used for q conversion.
                When ``length_typical <= 0`` the rounding-class check
                is skipped and the status is decided on percentages
                alone.
            q_range_index: Optional precomputed parent q-ranges for the
                whole exam (see :meth:`_index_q_ranges`). Only an
                optimisation, and only worth passing when validating
                many parents of one exam — it removes a whole-tree
                Hamilton walk per parent (#177). Omitting it is
                behaviourally identical.

        Returns:
            ``{
                'status': 'ok',   # always; see above (#664)
                'parent_low_q':  int | None,
                'parent_high_q': int | None,
                'children_low_sum_q':  int,
                'children_high_sum_q': int,
                'children_low_sum_pct':  float,
                'children_high_sum_pct': float,
                'violators': [
                    {'edge_id', 'child_id', 'child_name', 'reason'}, ...
                ]
            }``
        """
        sibling_edges = self.get_sibling_edges(parent_id)
        if not sibling_edges:
            return {
                'status': 'ok',
                'parent_low_q': None,
                'parent_high_q': None,
                'children_low_sum_q': 0,
                'children_high_sum_q': 0,
                'children_low_sum_pct': 0.0,
                'children_high_sum_pct': 0.0,
                'violators': [],
            }

        # Resolve parent's q range. When unavailable (root with no
        # exam_weight_*, or orphaned non-root with no propagation),
        # collapse to 'ok' — there's no constraint to violate.
        parent_low_q, parent_high_q, _parent_typical_q = self._resolve_parent_q_range(
            parent_id, length_typical, q_range_index
        )

        # Each child's percent low/high. We read absolute % ranges from
        # subject_nodes.exam_weight_low/high when set; otherwise we
        # treat the edge's relative_weight as a point estimate (low =
        # high = rw). NULL relative_weight + NULL ranges ⇒ 0 (no signal).
        child_data: List[Dict[str, Any]] = []
        for edge in sibling_edges:
            child_row = self.fetchone(
                "SELECT exam_weight_low, exam_weight_high FROM subject_nodes WHERE id = ?",
                (edge['child_id'],),
            )
            cn_low_pct = child_row['exam_weight_low'] if child_row else None
            cn_high_pct = child_row['exam_weight_high'] if child_row else None
            rw = edge['relative_weight']

            if cn_low_pct is not None and cn_high_pct is not None:
                low_pct = float(cn_low_pct)
                high_pct = float(cn_high_pct)
            elif rw is not None:
                low_pct = float(rw)
                high_pct = float(rw)
            else:
                low_pct = 0.0
                high_pct = 0.0

            child_data.append({
                'edge_id': edge['edge_id'],
                'child_id': edge['child_id'],
                'child_name': edge['child_name'],
                'low_pct': low_pct,
                'high_pct': high_pct,
            })

        children_low_sum_pct = sum(c['low_pct'] for c in child_data)
        children_high_sum_pct = sum(c['high_pct'] for c in child_data)

        # Convert children's bounds to integer q (ceil outward).
        N = length_typical if length_typical and length_typical > 0 else 0
        children_low_sum_q = 0
        children_high_sum_q = 0
        if N > 0:
            for c in child_data:
                c['low_q'] = int(math.ceil(c['low_pct'] * N / 100.0))
                c['high_q'] = int(math.ceil(c['high_pct'] * N / 100.0))
                children_low_sum_q += c['low_q']
                children_high_sum_q += c['high_q']
        else:
            for c in child_data:
                c['low_q'] = 0
                c['high_q'] = 0

        # Resolve parent's percent range too — needed for the over/under
        # checks that don't depend on integer rounding.
        parent_row = self.fetchone(
            """
            SELECT exam_weight_low, exam_weight_high
            FROM subject_nodes
            WHERE id = ?
            """,
            (parent_id,),
        )
        if parent_row:
            parent_low_pct = (
                float(parent_row['exam_weight_low'])
                if parent_row['exam_weight_low'] is not None
                else None
            )
            parent_high_pct = (
                float(parent_row['exam_weight_high'])
                if parent_row['exam_weight_high'] is not None
                else None
            )
        else:
            parent_low_pct = None
            parent_high_pct = None

        violators: List[Dict[str, Any]] = []
        status = 'ok'

        # THERE IS NO PARENT/CHILD WEIGHT COMPARISON. The status is always
        # 'ok' and `violators` is always empty (#664, owner 2026-10-10).
        #
        # Stage 7 reported three faults here -- 'over' (Σ child low pct >
        # parent high pct), 'infeasible' (the same in ceiling-rounded
        # question counts) and 'under' (Σ child high pct < parent low pct).
        # All three presumed that a parent's weight CONTAINS its children's.
        # #64 denies exactly that: a weight is a percentage of the whole
        # exam at any depth, never a share of the subject above it, so
        # summing children and comparing them with their parent has no
        # referent.
        #
        # It was not a theoretical objection. #64's own published example
        # tripped it: Step 2 CK lists Nutrition at 15-20% and Multisystem
        # Processes & Disorders at 4-8% as SIBLING rows, so a student who
        # files nutrition under multisystem -- a perfectly good way to
        # organise revision -- got a warning dot on the parent, using two
        # numbers copied straight off the blueprint. Measured in the real
        # app: status 'over', children_low_sum_pct 15 > parent_high 8.
        #
        # 'under' is not an oversight in this list. The issue named only
        # 'over' and 'infeasible', and the owner was asked about the third
        # separately once it was found (#664 comment #9705): it is the same
        # comparison pointing the other way, and `tree_editor.js` drew the
        # same warning dot for it, so dropping two of three would have left
        # the defect live in its third form.
        #
        # WHY THE FUNCTION STAYS. `getFeasibilityReport` and
        # `getAllFeasibilityReports` are registered bridge slots, and
        # deleting a registered slot is a breaking change. The figures below
        # are also honest -- children's summed low/high in per cent and in
        # questions, and the parent's own q range -- and a caller may
        # legitimately want them. Only the VERDICT rested on the false
        # premise, so only the verdict is gone.
        #
        # DO NOT REINTRODUCE A COMPARISON HERE. If WIMI ever gains a way to
        # know that a particular tree is genuinely nested -- that its
        # children partition their parent's share rather than cross-cutting
        # it -- then this check becomes meaningful for those trees and needs
        # that notion first (#664 option 3). That is new product surface,
        # not a revival of this code.

        return {
            'status': status,
            'parent_low_q': parent_low_q,
            'parent_high_q': parent_high_q,
            'children_low_sum_q': children_low_sum_q,
            'children_high_sum_q': children_high_sum_q,
            'children_low_sum_pct': children_low_sum_pct,
            'children_high_sum_pct': children_high_sum_pct,
            'violators': violators,
        }

    def validate_hierarchy_feasibility_recursive(
        self,
        exam_context_id: int,
    ) -> Dict[int, Dict[str, Any]]:
        """Walk every parent in the exam's subject tree and produce a feasibility report.

        Stage 7 companion to :meth:`validate_hierarchy_feasibility`.
        Used by the tree editor to show warning dots on every parent
        row whose status is non-``'ok'``.

        Args:
            exam_context_id: Target exam context. The walk enumerates
                every ``subject_node`` belonging to this exam (matched
                via ``subject_nodes.exam_context = exam_name``) that has
                at least one outgoing edge — i.e. every node that is
                someone's parent.

        Returns:
            ``{parent_id: <feasibility-report-dict>, ...}`` — one entry
            per parent. Empty when the exam context has no subject
            edges. When ``length_kind='unknown'`` every parent's status
            is ``'ok'`` (no integer feasibility check possible without a
            length budget) but the percentage-only over/under checks
            still apply.
        """
        exam_config = self.get_exam_context_config(exam_context_id)
        if not exam_config:
            raise ValueError(f"Exam context {exam_context_id} not found")
        exam_name = exam_config.exam_name

        try:
            length_info = self.get_exam_length(exam_context_id)
            length_typical = length_info.get('typical')
        except Exception:
            length_typical = None

        # If length is unknown, we still walk and report the percentage
        # over/under cases — the integer feasibility class is just
        # skipped (length_typical=0 in the helper coerces N=0).
        effective_length = int(length_typical) if length_typical else 0

        # Every distinct parent_id in subject_edges whose parent_node
        # belongs to this exam. Includes both root Systems (whose
        # parent_id appears in edges as a parent) and intermediate
        # parents.
        parent_rows = self.fetchall(
            """
            SELECT DISTINCT se.parent_id AS parent_id
            FROM subject_edges se
            JOIN subject_nodes sn ON sn.id = se.parent_id
            WHERE sn.exam_context = ?
              AND sn.status = 'active'
            """,
            (exam_name,),
        )

        # The whole exam's parent q-ranges, computed ONCE. Every non-root
        # parent needs them, and before #177 each one re-derived the
        # entire table for itself: 403 identical whole-tree Hamilton
        # walks for 425 parents, 16.81 s of a 17.0 s call on the owner's
        # profile. The result does not depend on which parent is asking,
        # so asking once is not a cache -- it is the same computation
        # stopped from being repeated.
        #
        # A failure here must not lose the whole report: the per-parent
        # path degrades to computing its own range, which is slow but
        # correct, and that is strictly better than 425 stub 'ok's.
        try:
            q_range_index = self._index_q_ranges(
                self.get_effective_question_counts(exam_context_id)
            )
        except Exception as e:
            if getattr(self, 'error_logger', None):
                self.error_logger.warning(
                    f"effective question counts unavailable for exam "
                    f"{exam_context_id}; feasibility falls back to the "
                    f"per-parent walk: {e}",
                    category=ErrorCategory.DATABASE,
                )
            q_range_index = None

        reports: Dict[int, Dict[str, Any]] = {}
        for row in parent_rows:
            pid = row['parent_id']
            try:
                reports[pid] = self.validate_hierarchy_feasibility(
                    pid, effective_length, q_range_index
                )
            except Exception as e:
                # Defensive — a malformed parent shouldn't poison the
                # whole tree's report. Log via the error logger when
                # available; surface a stub 'ok' so the UI doesn't show
                # a phantom warning dot on a parent we couldn't
                # validate.
                if getattr(self, 'error_logger', None):
                    self.error_logger.warning(
                        f"validate_hierarchy_feasibility failed for parent "
                        f"{pid}: {e}",
                        category=ErrorCategory.DATABASE,
                    )
                reports[pid] = {
                    'status': 'ok',
                    'parent_low_q': None,
                    'parent_high_q': None,
                    'children_low_sum_q': 0,
                    'children_high_sum_q': 0,
                    'children_low_sum_pct': 0.0,
                    'children_high_sum_pct': 0.0,
                    'violators': [],
                }
        return reports

    def ensure_hybrid_weight_columns(self) -> bool:
        """
        Ensure the hybrid weight columns exist in subject_nodes table.

        This method checks for and adds the new columns if they don't exist,
        supporting migration of existing databases.

        Returns:
            True if columns were added, False if they already existed
        """
        columns = self.fetchall("PRAGMA table_info(subject_nodes)")
        column_names = {col['name'] for col in columns}

        added_columns = False

        if 'relative_weight' not in column_names:
            self.execute("""
                ALTER TABLE subject_nodes ADD COLUMN relative_weight REAL
                CHECK (relative_weight IS NULL OR (relative_weight >= 0 AND relative_weight <= 100))
            """)
            added_columns = True

        if 'weight_source' not in column_names:
            self.execute("""
                ALTER TABLE subject_nodes ADD COLUMN weight_source VARCHAR(50)
                DEFAULT 'user_defined'
            """)
            # SQLite doesn't support adding CHECK constraint via ALTER TABLE
            # The constraint is enforced at the application level
            added_columns = True

        if 'weight_locked' not in column_names:
            self.execute("""
                ALTER TABLE subject_nodes ADD COLUMN weight_locked BOOLEAN
                DEFAULT FALSE
            """)
            added_columns = True

        if added_columns:
            self.conn.commit()

            # Set existing weights as user_defined
            self.execute("""
                UPDATE subject_nodes
                SET weight_source = 'user_defined', weight_locked = FALSE
                WHERE weight_source IS NULL
            """)
            self.conn.commit()

            if self.error_logger:
                self.error_logger.info(
                    f"Added hybrid weight columns to subject_nodes for user {self.username}",
                    category=ErrorCategory.DATABASE
                )

        return added_columns

    # ------------------------------------------------------------------
    # Subject deletion (issue #15)
    # ------------------------------------------------------------------

    def _delete_plan_context(self, node_id: int) -> Dict[str, Any]:
        """Gather the graph facts a delete plan needs, before any mutation.

        Returns a dict with:

        - ``node``          — the target row (id, name, status).
        - ``descendants``   — every active node reachable from the target
          through ``subject_edges``. This is the *former descendant set*
          the fixpoint in :meth:`plan_subject_delete` iterates over; it is
          captured up front because the delete removes edges as it goes
          and the set must not shrink underneath the loop.
        - ``parents_of``    — ``{child_id: {parent_id, ...}}`` restricted
          to parents whose node is ``status='active'``. An edge from an
          already-archived parent is not a *surviving* parent edge — it is
          exactly the orphan-making row issue #15 records as casualty 1 —
          so it must not keep a node alive here either.
        - ``direct_children`` — the target's immediate edge children
          (active only), in display order. Decision 2's promote choice is
          only ever asked about these.
        - ``names``         — ``{node_id: name}`` for everything above.
        """
        node = self.fetchone(
            "SELECT id, name, status FROM subject_nodes WHERE id = ?",
            (node_id,),
        )
        if node is None:
            raise SubjectNodeError(f"Subject node {node_id} not found")

        descendants = set(self._get_descendant_node_ids(node_id))
        universe_params = tuple(sorted(descendants | {node_id}))
        placeholders = ','.join(['?'] * len(universe_params))

        parent_rows = self.fetchall(
            f"""
            SELECT se.parent_id AS parent_id, se.child_id AS child_id
            FROM subject_edges se
            JOIN subject_nodes p ON p.id = se.parent_id
            WHERE se.child_id IN ({placeholders})
              AND p.status = 'active'
            """,
            universe_params,
        )
        parents_of: Dict[int, set] = {}
        for row in parent_rows:
            parents_of.setdefault(row['child_id'], set()).add(row['parent_id'])

        direct_children = [
            row['child_id']
            for row in self.fetchall(
                """
                SELECT se.child_id AS child_id
                FROM subject_edges se
                JOIN subject_nodes sn ON sn.id = se.child_id
                WHERE se.parent_id = ?
                  AND sn.status = 'active'
                ORDER BY se.display_order ASC, se.id ASC
                """,
                (node_id,),
            )
        ]

        names = {
            row['id']: row['name']
            for row in self.fetchall(
                f"SELECT id, name FROM subject_nodes WHERE id IN ({placeholders})",
                universe_params,
            )
        }

        return {
            'node': node,
            'descendants': descendants,
            'parents_of': parents_of,
            'direct_children': direct_children,
            'names': names,
        }

    def plan_subject_delete(
        self,
        node_id: int,
        promote_children: bool = False,
    ) -> Dict[str, Any]:
        """Work out exactly what deleting ``node_id`` would do. Read-only.

        Single source of truth for delete semantics: both
        :meth:`get_subject_delete_preview` (what the confirmation modal
        shows) and :meth:`delete_subject_subtree` (what actually runs)
        consume it, so the preview cannot drift from the mutation.

        **The cascade is a fixpoint, not a recursive walk.** Order matters
        when a node inside the doomed subtree is reachable by several
        paths — given ``P→A→X`` and ``P→B→X``, archiving ``A`` does not
        orphan ``X`` (``B`` still holds it), and a depth-first walk that
        archived ``X`` on the way through ``A`` would be wrong. So: mark
        the target archived, then repeatedly archive any node in its
        former descendant set whose surviving parent set has become empty,
        until a pass changes nothing.

        A *surviving* parent edge is one from a node that is still active.
        Subtracting the archived set each round is what makes the fixpoint
        equivalent to "the edges into archived nodes are gone", without
        mutating anything to find out.

        Issue #15's decision 1 falls straight out of that rule: a child
        with another parent never enters the archived set, so it survives
        and merely loses its edge to the deleted parent. Decision 2 is the
        ``promote_children`` flag — the target's *direct* children are
        exempted from the fixpoint, so they end up parentless (top-level)
        instead of archived, and carry their own exclusive descendants
        with them because those descendants still have a surviving parent.

        Args:
            node_id: the subject to delete.
            promote_children: when True, the target's direct children are
                kept and become roots (decision 2's single global choice,
                applied to all of them at once).

        Returns:
            A dict with:

            - ``archived``  — ``{'id', 'name'}`` for every node that will
              be soft-deleted, target first; the rest are its exclusive
              descendants.
            - ``detached``  — surviving children that lose an edge, as
              ``{'edge_id', 'parent_id', 'parent_name', 'child_id',
              'child_name'}``. The shared-and-surviving ones, plus any
              promoted children.
            - ``promoted``  — ``{'id', 'name'}`` for nodes left with no
              parent at all, i.e. that become top-level.
            - ``removed_edge_ids`` — the ``subject_edges`` rows the delete
              will remove (the ``detached`` rows' edges).
            - ``entries_unscoped`` — how many ``entry_subject_mappings``
              rows carry a ``primary_parent_id`` pointing into
              ``archived`` and will therefore be nulled (decision 3).
            - ``entry_mapping_ids`` — those mapping row ids.

        Raises:
            SubjectNodeError: if ``node_id`` does not exist.
        """
        ctx = self._delete_plan_context(node_id)
        descendants = ctx['descendants']
        parents_of = ctx['parents_of']
        names = ctx['names']

        protected = set(ctx['direct_children']) if promote_children else set()

        archived = {node_id}
        changed = True
        while changed:
            changed = False
            for candidate in sorted(descendants):
                if candidate in archived or candidate in protected:
                    continue
                if not (parents_of.get(candidate, set()) - archived):
                    archived.add(candidate)
                    changed = True

        # Edges to remove: every edge out of an archived node into a node
        # that survives. Edges *into* an archived node, and edges between
        # two archived nodes, are deliberately left in place — the status
        # filter already hides them, and keeping them means a restore
        # (#37) only replays this list rather than rebuilding the whole
        # subtree's wiring. A surviving child is the only case where the
        # row does harm: it leaves the child neither a root (it has an
        # incoming edge) nor anybody's child (its parent is archived),
        # which is issue #15's casualty 1.
        archived_params = tuple(sorted(archived))
        archived_placeholders = ','.join(['?'] * len(archived_params))
        detached: List[Dict[str, Any]] = []
        for row in self.fetchall(
            f"""
            SELECT se.id AS edge_id, se.parent_id AS parent_id,
                   se.child_id AS child_id, sn.name AS child_name
            FROM subject_edges se
            JOIN subject_nodes sn ON sn.id = se.child_id
            WHERE se.parent_id IN ({archived_placeholders})
              AND sn.status = 'active'
            ORDER BY se.id ASC
            """,
            archived_params,
        ):
            if row['child_id'] in archived:
                continue
            detached.append({
                'edge_id': row['edge_id'],
                'parent_id': row['parent_id'],
                'parent_name': names.get(row['parent_id'], ''),
                'child_id': row['child_id'],
                'child_name': row['child_name'],
            })

        # A detached child with nothing left holding it becomes a root.
        promoted_ids: List[int] = []
        for item in detached:
            child = item['child_id']
            if child in promoted_ids:
                continue
            if not (parents_of.get(child, set()) - archived):
                promoted_ids.append(child)

        entry_mapping_ids = [
            row['id']
            for row in self.fetchall(
                f"""
                SELECT id FROM entry_subject_mappings
                WHERE primary_parent_id IN ({archived_placeholders})
                ORDER BY id ASC
                """,
                archived_params,
            )
        ]

        archived_ordered = [node_id] + sorted(archived - {node_id})

        return {
            'node_id': node_id,
            'node_name': ctx['node']['name'],
            'promote_children': bool(promote_children),
            'archived': [
                {'id': nid, 'name': names.get(nid, '')}
                for nid in archived_ordered
            ],
            'detached': detached,
            'promoted': [
                {'id': nid, 'name': names.get(nid, '')}
                for nid in promoted_ids
            ],
            'removed_edge_ids': [item['edge_id'] for item in detached],
            'entries_unscoped': len(entry_mapping_ids),
            'entry_mapping_ids': entry_mapping_ids,
        }

    def get_subject_delete_preview(self, node_id: int) -> Dict[str, Any]:
        """Both outcomes of deleting ``node_id``, for the confirm modal.

        Issue #15's decision 5 puts a truthful preview in scope. The modal
        used to warn using the *rendered* child count, which is
        edge-derived, while the delete walked the legacy
        ``subject_nodes.parent_id`` column — so it promised to delete a set
        the backend did not delete.

        Both modes come back from one call, so flipping the "keep direct
        children" checkbox re-renders from cached data instead of making
        the user wait on a round trip mid-decision.

        Returns ``node_id``, ``node_name``, ``direct_child_count``,
        ``exclusive_direct_children`` (the direct children the checkbox is
        about — no other parent holds them, so the choice really is delete
        vs. promote), ``shared_direct_children`` (direct children that
        survive either way) and ``modes``: ``{'delete': <plan>, 'promote':
        <plan>}``, each a full :meth:`plan_subject_delete` payload.
        """
        delete_plan = self.plan_subject_delete(node_id, promote_children=False)
        promote_plan = self.plan_subject_delete(node_id, promote_children=True)

        ctx = self._delete_plan_context(node_id)
        direct = ctx['direct_children']
        names = ctx['names']
        archived_on_delete = {item['id'] for item in delete_plan['archived']}

        return {
            'node_id': node_id,
            'node_name': ctx['node']['name'],
            'direct_child_count': len(direct),
            'exclusive_direct_children': [
                {'id': cid, 'name': names.get(cid, '')}
                for cid in direct if cid in archived_on_delete
            ],
            'shared_direct_children': [
                {'id': cid, 'name': names.get(cid, '')}
                for cid in direct if cid not in archived_on_delete
            ],
            'modes': {
                'delete': delete_plan,
                'promote': promote_plan,
            },
        }

    def delete_subject_subtree(
        self,
        node_id: int,
        promote_children: bool = False,
    ) -> Dict[str, Any]:
        """Soft-delete ``node_id`` per :meth:`plan_subject_delete`.

        Executes the plan in one transaction and journals every reversible
        mutation under a single **delete batch id** (issue #15's decision
        4), so restore (#37) can undo the operation rather than un-archive
        one row. Nothing here reads the journal; it only writes it.

        Four mutations, in this order:

        1. Archive each planned node, stamping ``deleted_batch_id``.
        2. Remove the planned edges — those from an archived parent to a
           surviving child. Everything else stays wired.
        3. Null ``entry_subject_mappings.primary_parent_id`` wherever it
           points at a node this batch archived (decision 3). ``m005``
           declares that column ``ON DELETE SET NULL``; the FK never fires
           because the delete is soft, so doing it by hand honours the
           intent the schema already states rather than inventing policy.
           Those entries drop into §5.4's NULL branch and roll up through
           every ancestor of their leaf again, instead of nowhere.
        4. Hide every semantic relation (#14) with an endpoint in the
           archived set, journalling each as a ``relation_hidden`` item
           (issue #14's decision 9). Delegated to
           ``RelationsMixin.hide_relations_for_delete_batch`` so the
           relation table's shape stays that domain's business; it is
           called inside this transaction and opens none of its own.

        Deleting an **already-archived** node is a no-op (issue #57): it
        returns an empty plan with ``batch_id=None`` and
        ``already_archived=True`` rather than opening a batch that
        archives nothing. Those empty rows had no owner — restore (#37)
        would list them and then undo nothing — and while no UI path
        reaches here (the tree renders only active nodes, and the
        bridge's ``get_subject_node`` lookup is status-filtered),
        ``src/web/js/import_export.js`` deletes in a loop over a list it
        built earlier and a stale list arrives here.

        This is hygiene, **not** a re-delete guard. Deleting a still-
        active node that was archived and restored before is legitimate
        and re-stamps ``deleted_batch_id`` on purpose — the later delete
        is the more recent statement of intent (owner, 2026-09-14); #37
        handles reporting what a restore skipped. The gate is the
        target's own ``status`` and nothing else.

        Returns the plan dict with ``batch_id`` added.
        """
        node = self.fetchone(
            "SELECT id, name, status FROM subject_nodes WHERE id = ?", (node_id,)
        )
        if node is None:
            raise SubjectNodeError(f"Subject node {node_id} not found")
        if node['status'] != 'active':
            # Worth a line: reaching here means a caller held a stale id,
            # and the no-op is otherwise indistinguishable from a delete.
            if self.error_logger:
                self.error_logger.info(
                    f"Subject node {node_id} is already "
                    f"{node['status']}; delete is a no-op",
                    category=ErrorCategory.DATABASE,
                )
            return {
                'node_id': node_id,
                'node_name': node['name'],
                'promote_children': bool(promote_children),
                'archived': [],
                'detached': [],
                'promoted': [],
                'removed_edge_ids': [],
                'entries_unscoped': 0,
                'entry_mapping_ids': [],
                'relations_hidden': 0,
                'batch_id': None,
                'already_archived': True,
            }

        plan = self.plan_subject_delete(node_id, promote_children=promote_children)
        batch_id = uuid.uuid4().hex
        archived_ids = [item['id'] for item in plan['archived']]

        with self.transaction():
            self.execute(
                "INSERT INTO subject_delete_batches "
                "(id, root_node_id, root_node_name, promote_children) "
                "VALUES (?, ?, ?, ?)",
                (batch_id, node_id, plan['node_name'], bool(promote_children)),
            )

            for nid in archived_ids:
                previous = self.fetchone(
                    "SELECT status FROM subject_nodes WHERE id = ?", (nid,)
                )
                self.execute(
                    "INSERT INTO subject_delete_batch_items "
                    "(batch_id, item_type, subject_node_id, payload) "
                    "VALUES (?, 'node_archived', ?, ?)",
                    (
                        batch_id,
                        nid,
                        json.dumps({
                            'previous_status': previous['status'] if previous else None
                        }),
                    ),
                )
                self.execute(
                    "UPDATE subject_nodes "
                    "SET status = 'archived', deleted_batch_id = ?, "
                    "    updated_at = CURRENT_TIMESTAMP "
                    "WHERE id = ?",
                    (batch_id, nid),
                )

            promoted_ids = {item['id'] for item in plan['promoted']}
            for edge_id in plan['removed_edge_ids']:
                edge = self.fetchone(
                    "SELECT * FROM subject_edges WHERE id = ?", (edge_id,)
                )
                if edge is None:
                    continue
                self.execute(
                    "INSERT INTO subject_delete_batch_items "
                    "(batch_id, item_type, subject_node_id, parent_id, payload) "
                    "VALUES (?, 'edge_removed', ?, ?, ?)",
                    (
                        batch_id,
                        edge['child_id'],
                        edge['parent_id'],
                        json.dumps({
                            'is_primary': bool(edge['is_primary']),
                            'display_order': edge['display_order'],
                            'is_anchor': bool(edge['is_anchor']),
                            'relative_weight': edge['relative_weight'],
                            'weight_source': edge['weight_source'],
                            # #37 treats the two kinds of detachment
                            # differently — a merely-shared child gets its
                            # edge back on restore, a promoted one does
                            # not, because promotion is a fact the user
                            # chose. Whether the child had another parent
                            # is only knowable at delete time, so record
                            # it here rather than leaving restore to guess.
                            'promoted': edge['child_id'] in promoted_ids,
                        }),
                    ),
                )
                self.execute("DELETE FROM subject_edges WHERE id = ?", (edge_id,))

            for mapping_id in plan['entry_mapping_ids']:
                mapping = self.fetchone(
                    "SELECT id, subject_node_id, primary_parent_id "
                    "FROM entry_subject_mappings WHERE id = ?",
                    (mapping_id,),
                )
                if mapping is None:
                    continue
                self.execute(
                    "INSERT INTO subject_delete_batch_items "
                    "(batch_id, item_type, subject_node_id, parent_id, "
                    " entry_subject_mapping_id) "
                    "VALUES (?, 'primary_parent_cleared', ?, ?, ?)",
                    (
                        batch_id,
                        mapping['subject_node_id'],
                        mapping['primary_parent_id'],
                        mapping_id,
                    ),
                )
                self.execute(
                    "UPDATE entry_subject_mappings "
                    "SET primary_parent_id = NULL WHERE id = ?",
                    (mapping_id,),
                )

            # Issue #14, decision 9. Relations are hidden by the same
            # batch that archived their subject so #37's restore brings
            # them back with it. Inside this transaction on purpose: a
            # relation left visible after its subject disappeared points
            # the student at a topic the tree no longer has.
            relations_hidden = self.hide_relations_for_delete_batch(
                batch_id, archived_ids
            )

        if self.error_logger:
            self.error_logger.info(
                f"Deleted subject node {node_id} as batch {batch_id}: "
                f"{len(archived_ids)} archived, "
                f"{len(plan['removed_edge_ids'])} edges removed, "
                f"{plan['entries_unscoped']} entry contexts cleared, "
                f"{relations_hidden} relations hidden",
                category=ErrorCategory.DATABASE,
            )

        result = dict(plan)
        result['batch_id'] = batch_id
        result['relations_hidden'] = relations_hidden
        result['already_archived'] = False
        return result

    # ------------------------------------------------------------------
    # Writes that used to live only in bridge slots (#984 Wave 4, T4.0).
    #
    # Each of these was the body of a ``@pyqtSlot``, so the only way to
    # make the change was through the bridge. An accepted assistant
    # proposal has to make the same change through the same code (#15,
    # #67: never a second write path), so the bodies moved here and the
    # slots became thin wrappers that call them.
    # ------------------------------------------------------------------

    def derive_child_level_type(
        self, exam_context_id: Optional[int], parent_id: Optional[int]
    ) -> Optional[str]:
        """The level a new child of ``parent_id`` should be stored at.

        Issue #82: one step below the parent's **stored** ``level_type``,
        never its depth -- in a polyhierarchy a node has no single depth.
        The step is :func:`_level_order.next_level` on the exam's one list
        (#1159), matched case aside and answered in the list's spelling.

        **The axis skip (#1159 decision 7).** On an exam with several axes
        the list is shared, so a listed name that this exam's active
        subjects carry only in *another* axis, and nowhere in the parent's,
        is stepped over. Subjects in no axis are a scope of their own. A
        name no subject carries yet is never skipped: it may be exactly the
        level the student added for this axis.

        The repeat stays as the last resort: the parent is at the bottom of
        the list, or its level is not in the list at all (an exam not yet
        tidied; there is no derivable "one below Domain", #82).

        Returns ``None`` when there is nothing to derive from -- no parent,
        no such active parent, or a parent with no stored level -- leaving
        the caller's own default in place. Both create-a-subject slots, the
        assistant's subject proposal and the tree editor's Add Child
        (``suggestChildLevel``) call this (#106: one derivation).
        """
        from ._level_order import level_key, next_level

        if not parent_id:
            return None
        parent_row = self.fetchone(
            "SELECT level_type, dimension_id, exam_context FROM subject_nodes "
            "WHERE id = ? AND status = 'active'",
            (parent_id,)
        )
        if not parent_row or not parent_row['level_type']:
            return None
        parent_level = parent_row['level_type']
        level_names = [l.level_name for l in self.get_hierarchy_levels(exam_context_id)]

        scope = parent_row['dimension_id']
        here: set = set()
        elsewhere: set = set()
        for row in self.fetchall(
                "SELECT DISTINCT level_type, dimension_id FROM subject_nodes"
                " WHERE exam_context = ? AND status = 'active'"
                " AND level_type IS NOT NULL",
                (parent_row['exam_context'],)):
            (here if row['dimension_id'] == scope else elsewhere).add(
                level_key(row['level_type']))
        skip = elsewhere - here
        return next_level(level_names, parent_level, skip)

    def set_subject_levels(
        self,
        changes: Sequence[Any],
        *,
        require_listed: bool = True,
        include_archived: bool = False,
    ) -> Dict[str, Any]:
        """Re-level subjects, all or nothing (#1159): the one write path for ``level_type``.

        ``changes`` is ``[{"subject_id", "level_type"}]`` (or
        ``(subject_id, level_type)`` pairs). Each target must be a level in
        the subject's own exam's list; it is matched case aside and stored
        in the list's spelling, so "topic" lands as "Topic". A subject
        already at that exact spelling is left alone. Only active subjects
        are touched; an archived one is skipped.

        ``require_listed=False`` and ``include_archived=True`` exist only for
        an undo putting back a level the list no longer has, on subjects a
        level removal moved, archived ones included. No page and no op may
        pass them for a forward change.

        Refuses, before writing anything: a subject named twice, a subject
        that does not exist, a blank level, and (unless
        ``require_listed=False``) a level the exam's list does not have.

        Returns:
            ``{"changed": [{"subject_id", "from", "to"}]}``.
        """
        from ._level_order import level_key

        if not isinstance(changes, (list, tuple)):
            raise ValidationError("The level changes could not be read.")
        wanted: List[Tuple[int, str]] = []
        for item in changes:
            if isinstance(item, Mapping):
                subject_id, level = item.get('subject_id'), item.get('level_type')
            elif isinstance(item, (list, tuple)) and len(item) == 2:
                subject_id, level = item
            else:
                raise ValidationError("The level changes could not be read.")
            try:
                subject_id = int(subject_id)
            except (TypeError, ValueError):
                raise ValidationError("The level changes could not be read.")
            text = level.strip() if isinstance(level, str) else ''
            if not text:
                raise ValidationError(f"Subject {subject_id} needs a level.")
            wanted.append((subject_id, text))
        ids = [subject_id for subject_id, _ in wanted]
        if len(ids) != len(set(ids)):
            raise ValidationError("A subject is named twice in these level changes.")

        lists: Dict[str, Dict[str, str]] = {}
        plan: List[Tuple[int, str, str]] = []
        for subject_id, level in wanted:
            row = self.fetchone(
                "SELECT id, name, level_type, status, exam_context FROM subject_nodes"
                " WHERE id = ?", (subject_id,))
            if row is None:
                raise ValidationError(f"There is no subject {subject_id}.")
            if row['status'] != 'active' and not include_archived:
                continue
            target = level
            if require_listed:
                exam_name = row['exam_context']
                if exam_name not in lists:
                    exam = self.fetchone(
                        "SELECT id FROM exam_contexts WHERE user_id = ? AND exam_name = ?",
                        (self.user_id, exam_name))
                    names = ([l.level_name for l in self.get_hierarchy_levels(exam['id'])]
                             if exam else [])
                    lists[exam_name] = {level_key(n): n for n in names}
                target = lists[exam_name].get(level_key(level))
                if target is None:
                    raise ValidationError(
                        f'"{level}" is not a level in the list of {exam_name},'
                        f' so {row["name"]} keeps "{row["level_type"]}".'
                        f' Add the level to the list first.')
            if target != row['level_type']:
                plan.append((subject_id, row['level_type'], target))

        if plan:
            with self.transaction():
                for subject_id, _, target in plan:
                    self.execute(
                        "UPDATE subject_nodes SET level_type = ?,"
                        " updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                        (target, subject_id))
        return {'changed': [{'subject_id': subject_id, 'from': old, 'to': new}
                            for subject_id, old, new in plan]}

    # ------------------------------------------------------------------
    # Tidy levels (#1159 Wave 3): the student's own reconcile of an exam
    # whose subjects use levels its list does not have (exam 6's ~25).
    # ------------------------------------------------------------------

    def plan_level_reconcile(
        self, exam_context_id: int, order: Optional[Sequence[Any]] = None
    ) -> Dict[str, Any]:
        """What Tidy levels would do for one exam. Read-only (#1159 decision 2).

        **Levels.** Every distinct level the exam's ACTIVE subjects carry
        that its list does not have is placed in the list by
        :func:`_level_order.merge_level_order`, with every active edge as
        ``(parent level, child level)`` evidence and a pre-order walk over
        primary edges (by ``sort_order``) as first appearance. **Tree depth
        is never read** (#49, #82). ``order`` is the student's own
        arrangement of the new names: every listed name must be there, in
        the list's order (decision 4: existing levels never move), and only
        the names this plan would add may be added. A name left out stays
        off the list and its subjects keep it.

        **Candidates.** The exam's subjects are walked top-down by PRIMARY
        parent (so per axis: an axis's trees never cross), judging each
        child against its parent's *proposed* level, so a chain of repeats
        is fixed in one pass (Topic, Topic, Topic becomes Topic, Subtopic,
        Detail). With ``expected`` the step below the parent's proposed
        level (:func:`next_level`, with :meth:`derive_child_level_type`'s
        axis skip), a row is one of:

        * ``repeat``: stored at its parent's stored level, and ``expected``
          is a different, listed level. Checked.
        * ``spelling``: a listed level apart from case or space. Checked.
        * ``odd_one_out``: at least two of its siblings (under the same
          primary parent) share a listed level and this one differs.
          Unchecked: a sibling at another level may be exactly right.

        A subject with several parents is judged under its primary one, and
        its row says how many others it has.

        Returns:
            ``{"exam_context_id", "listed": [names], "order": [names],
            "added": [{name, after, before}], "movable": [names],
            "ignored_pairs", "refused", "unlisted_count",
            "unlisted": [{name, subjects}], "candidates": [...],
            "digest"}``. Each candidate is ``{subject_id, name, path, axis,
            kind, current, suggestion, checked, parent_id, parent_name,
            other_parents}``.
        """
        import hashlib
        from ._level_order import level_key, merge_level_order, next_level

        exam = self.fetchone(
            "SELECT exam_name FROM exam_contexts WHERE id = ?", (exam_context_id,))
        if exam is None:
            raise ValidationError("That exam no longer exists.")
        exam_name = exam['exam_name']
        listed = [lvl.level_name for lvl in self.get_hierarchy_levels(exam_context_id)]
        listed_keys = {level_key(name): name for name in listed}

        subjects = {row['id']: row for row in self.fetchall(
            "SELECT id, name, level_type, dimension_id, sort_order FROM subject_nodes"
            " WHERE exam_context = ? AND status = 'active'", (exam_name,))}
        axes = {row['id']: row['name'] for row in self.fetchall(
            "SELECT id, name FROM exam_dimensions WHERE exam_id = ?"
            " AND status = 'active'", (exam_context_id,))}

        edges = self.fetchall(
            "SELECT e.id, e.parent_id, e.child_id, e.is_primary FROM subject_edges e"
            " JOIN subject_nodes p ON p.id = e.parent_id"
            " JOIN subject_nodes c ON c.id = e.child_id"
            " WHERE p.exam_context = ? AND c.exam_context = ?"
            "   AND p.status = 'active' AND c.status = 'active'"
            " ORDER BY e.id", (exam_name, exam_name))
        parents_of: Dict[int, List[Any]] = {}
        for edge in edges:
            parents_of.setdefault(edge['child_id'], []).append(edge)
        primary: Dict[int, int] = {}
        for child, rows in parents_of.items():
            chosen = sorted(rows, key=lambda r: (0 if r['is_primary'] else 1, r['id']))[0]
            primary[child] = chosen['parent_id']
        children: Dict[Optional[int], List[int]] = {}
        for sid in subjects:
            children.setdefault(primary.get(sid), []).append(sid)

        def sort_key(sid: int):
            row = subjects[sid]
            return (row['sort_order'] if row['sort_order'] is not None else 0, sid)

        for kids in children.values():
            kids.sort(key=sort_key)

        walk: List[int] = []
        stack = list(reversed(children.get(None, [])))
        visited: set = set()
        while stack:
            sid = stack.pop()
            if sid in visited:
                continue
            visited.add(sid)
            walk.append(sid)
            stack.extend(reversed(children.get(sid, [])))

        def level_of(sid: int) -> str:
            return (subjects[sid]['level_type'] or '').strip()

        wanted: List[str] = []
        wanted_keys: set = set()
        unlisted_counts: Dict[str, int] = {}
        for sid in walk:
            level = level_of(sid)
            key = level_key(level)
            if not key or key in listed_keys:
                continue
            unlisted_counts[key] = unlisted_counts.get(key, 0) + 1
            if key not in wanted_keys:
                wanted_keys.add(key)
                wanted.append(level)
        pairs = [(subjects[e['parent_id']]['level_type'],
                  subjects[e['child_id']]['level_type']) for e in edges]
        merged = merge_level_order(listed, pairs, [level_of(s) for s in walk], wanted)
        movable = [n for n in merged['order'] if level_key(n) not in listed_keys]

        if order is None:
            final = list(merged['order'])
        else:
            final = self._validated_reconcile_order(order, listed, movable)
        added = []
        for i, name in enumerate(final):
            if level_key(name) not in listed_keys:
                added.append({'name': name,
                              'after': final[i - 1] if i > 0 else None,
                              'before': final[i + 1] if i + 1 < len(final) else None})
        final_keys = {level_key(n): n for n in final}

        # The axis skip, as derive_child_level_type applies it: a name used
        # only in another scope (an axis; no axis is a scope of its own) is
        # stepped over. A name nobody uses yet is never skipped.
        by_scope: Dict[Optional[int], set] = {}
        for row in subjects.values():
            if row['level_type']:
                by_scope.setdefault(row['dimension_id'], set()).add(
                    level_key(row['level_type']))

        def skip_for(scope: Optional[int]) -> set:
            here = by_scope.get(scope, set())
            elsewhere: set = set()
            for other, names in by_scope.items():
                if other != scope:
                    elsewhere |= names
            return elsewhere - here

        def path_of(sid: int) -> List[str]:
            names, seen, current = [], set(), sid
            while current is not None and current not in seen:
                seen.add(current)
                names.append(subjects[current]['name'])
                current = primary.get(current)
            return list(reversed(names))

        proposed: Dict[int, str] = {sid: level_of(sid) for sid in walk}
        rows: Dict[int, Dict[str, Any]] = {}

        def row_for(sid: int, kind: str, suggestion: str, checked: bool) -> Dict[str, Any]:
            parent = primary.get(sid)
            row = subjects[sid]
            return {
                'subject_id': sid, 'name': row['name'], 'path': path_of(sid),
                'axis': axes.get(row['dimension_id']),
                'kind': kind, 'current': row['level_type'],
                'suggestion': suggestion, 'checked': checked,
                'parent_id': parent,
                'parent_name': subjects[parent]['name'] if parent is not None else None,
                'other_parents': max(len(parents_of.get(sid, [])) - 1, 0),
            }

        for sid in walk:
            current = level_of(sid)
            key = level_key(current)
            parent = primary.get(sid)
            if parent is not None and key and key == level_key(level_of(parent)):
                parent_level = proposed[parent]
                expected = next_level(final, parent_level,
                                      skip_for(subjects[sid]['dimension_id']))
                # The repeat is the last resort (#82): with nothing listed
                # below the parent there is no better level to offer.
                if (expected and level_key(expected) in final_keys
                        and level_key(expected) != level_key(parent_level)
                        and expected != current):
                    proposed[sid] = expected
                    rows[sid] = row_for(sid, 'repeat', expected, True)
                    continue
            if key in final_keys and final_keys[key] != current:
                proposed[sid] = final_keys[key]
                rows[sid] = row_for(sid, 'spelling', final_keys[key], True)

        # Odd one out: among three or more children of one parent, a level
        # at least two of the others share, and no tie for that place.
        for parent, kids in children.items():
            if parent is None or len(kids) < 3:
                continue
            tally: Dict[str, int] = {}
            for kid in kids:
                k = level_key(proposed.get(kid, ''))
                if k:
                    tally[k] = tally.get(k, 0) + 1
            ranked = sorted(tally.items(), key=lambda item: -item[1])
            if not ranked:
                continue
            top_key, top_count = ranked[0]
            if top_count < 2 or (len(ranked) > 1 and ranked[1][1] == top_count):
                continue
            if top_key not in final_keys:
                continue
            for kid in kids:
                if kid in rows or level_key(proposed.get(kid, '')) == top_key:
                    continue
                rows[kid] = row_for(kid, 'odd_one_out', final_keys[top_key], False)

        candidates = [rows[sid] for sid in walk if sid in rows]
        unlisted = [{'name': name, 'subjects': unlisted_counts[level_key(name)]}
                    for name in wanted]
        material = json.dumps({
            'listed': listed, 'order': final,
            'candidates': [[c['subject_id'], c['current'], c['kind'], c['suggestion']]
                           for c in candidates],
            'unlisted': [[u['name'], u['subjects']] for u in unlisted],
        }, sort_keys=True)
        return {
            'exam_context_id': exam_context_id,
            'listed': listed,
            'order': final,
            'added': added,
            'movable': movable,
            'ignored_pairs': merged['ignored_pairs'],
            'refused': merged['refused'],
            'unlisted_count': sum(unlisted_counts.values()),
            'unlisted': unlisted,
            'candidates': candidates,
            'digest': hashlib.sha256(material.encode('utf-8')).hexdigest(),
        }

    @staticmethod
    def _validated_reconcile_order(
        order: Sequence[Any], listed: Sequence[str], movable: Sequence[str]
    ) -> List[str]:
        """The student's arrangement of Tidy levels' new names, or a refusal (decision 4)."""
        from ._level_order import level_key

        if not isinstance(order, (list, tuple)) or not all(
                isinstance(name, str) for name in order):
            raise ValidationError("The level order could not be read.")
        listed_keys = {level_key(n): n for n in listed}
        movable_keys = {level_key(n): n for n in movable}
        seen: set = set()
        final: List[str] = []
        for name in order:
            key = level_key(name)
            if key in seen:
                raise ValidationError(f'"{name.strip()}" is in the level order twice.')
            seen.add(key)
            if key in listed_keys:
                final.append(listed_keys[key])
            elif key in movable_keys:
                final.append(movable_keys[key])
            else:
                raise ValidationError(
                    f'"{name.strip()}" is not a level this exam\'s subjects use,'
                    f' so Tidy levels can\'t add it.')
        kept = [n for n in final if level_key(n) in listed_keys]
        if kept != list(listed):
            raise ValidationError(
                "The exam's existing levels can't be moved or left out here;"
                " only the new ones can. Reload and try again.")
        return final

    def apply_level_reconcile(
        self,
        exam_context_id: int,
        order: Optional[Sequence[Any]],
        relevel: Sequence[Any],
        digest: str,
    ) -> Dict[str, Any]:
        """Tidy levels: add the levels and re-level the chosen subjects, all or nothing.

        Re-plans with ``order`` and refuses if the plan's ``digest`` has
        moved since the student looked (#67: the preview and the apply
        cannot disagree). ``relevel`` is the subject ids the student left
        checked; each must be one of the plan's rows and takes that row's
        suggestion. The list is written by :meth:`sync_hierarchy_levels`
        (insertion only) and the levels by :meth:`set_subject_levels`, in
        one transaction. This is the student's own action, like the wizard:
        it writes no assistant mark and has no undo.

        Returns:
            ``{"added": [{name, id, position}], "changed": [{subject_id,
            from, to}]}``.
        """
        from ._level_order import level_key

        plan = self.plan_level_reconcile(exam_context_id, order)
        if not isinstance(digest, str) or digest != plan['digest']:
            raise ValidationError(
                "This exam's subjects or levels changed since Tidy levels was"
                " opened, so nothing was changed. Look again and apply.")
        if not isinstance(relevel, (list, tuple)):
            raise ValidationError("The subjects to re-level could not be read.")
        rows = {c['subject_id']: c for c in plan['candidates']}
        changes = []
        seen: set = set()
        for item in relevel:
            try:
                sid = int(item)
            except (TypeError, ValueError):
                raise ValidationError("The subjects to re-level could not be read.")
            if sid not in rows:
                raise ValidationError(
                    f"Subject {sid} is not one Tidy levels offered to re-level.")
            if sid in seen:
                continue
            seen.add(sid)
            changes.append({'subject_id': sid, 'level_type': rows[sid]['suggestion']})

        ids = {level_key(lvl.level_name): lvl.id
               for lvl in self.get_hierarchy_levels(exam_context_id)}
        wanted = [{'id': ids.get(level_key(name)), 'name': name}
                  for name in plan['order']]
        with self.transaction():
            added = (self.sync_hierarchy_levels(exam_context_id, wanted)['added']
                     if plan['added'] else [])
            changed = (self.set_subject_levels(changes)['changed']
                       if changes else [])
        return {'added': added, 'changed': changed}

    def rename_subject(self, node_id: int, name: str) -> SubjectNode:
        """Rename one subject. Refuses an empty name (#737): the column is
        NOT NULL and SQLite takes ``''`` happily, so the check is here, not
        in whichever page sends it."""
        clean = str(name or '').strip()
        if not clean:
            raise ValidationError(
                'A subject needs a name, so the old name was kept.')
        if self.get_subject_node(node_id) is None:
            raise SubjectNodeError(f"Subject node {node_id} not found")
        with self.transaction():
            self.execute(
                "UPDATE subject_nodes SET name = ?, "
                "updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (clean, node_id),
            )
        return self.get_subject_node(node_id)

    def set_subject_weight_range(
        self,
        node_id: int,
        weight_low: Optional[float],
        weight_high: Optional[float],
        reason: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Set a subject's published weight band, percent of the whole exam.

        The band is stored as written (#64: never rescaled, coverage is
        reported elsewhere and never corrected). The write and its history
        row are one transaction. This is what the weight editor's range
        and single-value Apply do, through ``updateSubjectNode``.

        Returns ``{'node_id', 'old_low', 'old_high', 'new_low', 'new_high'}``.
        """
        from ..exceptions import WeightValidationError

        node = self.get_subject_node(node_id)
        if node is None:
            raise SubjectNodeError(f"Subject node {node_id} not found")
        old_low, old_high = node.exam_weight_low, node.exam_weight_high
        new_low = old_low if weight_low is None else float(weight_low)
        new_high = old_high if weight_high is None else float(weight_high)
        for value in (new_low, new_high):
            if value is not None and not (0 <= float(value) <= 100):
                raise WeightValidationError(
                    'A weight is a percentage of the exam, from 0 to 100.')
        if new_low is not None and new_high is not None and new_low > new_high:
            raise WeightValidationError(
                'The low end of a weight range cannot be above its high end.')

        with self.transaction():
            self.execute(
                "UPDATE subject_nodes SET exam_weight_low = ?, "
                "exam_weight_high = ?, updated_at = CURRENT_TIMESTAMP "
                "WHERE id = ?",
                (new_low, new_high, node_id),
            )
            if new_low != new_high:
                weight_value = ((new_low or 0) + (new_high or 0)) / 2
                default_reason = (f"Weight range updated: {old_low}%-{old_high}%"
                                  f" → {new_low}%-{new_high}%")
            else:
                weight_value = new_low
                default_reason = f"Weight updated: {old_low}% → {new_low}%"
            try:
                self.execute("""
                    INSERT INTO subject_node_weights (
                        subject_node_id, weight_value, edited_by, edited_reason,
                        previous_weight, change_type, affected_siblings
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """, (node_id, weight_value, 'user', reason or default_reason,
                      old_low or 0, 'manual_edit', '[]'))
            except Exception as exc:  # the history row never blocks the write
                if self.error_logger:
                    self.error_logger.warning(
                        f'Could not record weight history: {exc}',
                        category=ErrorCategory.DATABASE)
        return {'node_id': node_id, 'old_low': old_low, 'old_high': old_high,
                'new_low': new_low, 'new_high': new_high}

    def compute_parent_q_budget(self, parent_id: int, length_typical: int) -> int:
        """The parent's integer question budget, for Q <-> % conversion.

        Delegates to :meth:`get_effective_question_counts` -- never a second
        walk (an earlier one fell back to ``length_typical`` on the first
        uncategorised edge and made nested budgets absurd). A node with
        several parents takes its largest budget, as the chips do.
        ``length_typical`` is only the fallback for orphaned data.
        """
        exam_row = self.fetchone(
            """
            SELECT ec.id AS exam_context_id
            FROM subject_nodes sn
            JOIN exam_contexts ec ON ec.exam_name = sn.exam_context
            WHERE sn.id = ?
            """,
            (parent_id,),
        )
        if not exam_row:
            return length_typical
        try:
            counts = self.get_effective_question_counts(exam_row['exam_context_id'])
        except Exception:
            return length_typical
        best_q: Optional[int] = None
        for row in counts:
            if row['child_id'] != parent_id:
                continue
            q = row['q_typical']
            if q is None:
                continue
            if best_q is None or q > best_q:
                best_q = q
        return length_typical if best_q is None else int(best_q)

    def _parent_q_typical(self, parent_id: int) -> Optional[int]:
        """The parent's question budget, or None when the exam has no
        length (``length_kind='unknown'``)."""
        try:
            parent_row = self.fetchone(
                """
                SELECT ec.length_kind AS length_kind,
                       ec.length_typical AS length_typical
                FROM subject_nodes sn
                LEFT JOIN exam_contexts ec
                    ON ec.exam_name = sn.exam_context
                WHERE sn.id = ?
                """,
                (parent_id,),
            )
            if (parent_row
                    and parent_row['length_kind'] not in (None, 'unknown')
                    and parent_row['length_typical'] is not None):
                return self.compute_parent_q_budget(
                    parent_id, int(parent_row['length_typical']))
        except Exception:
            return None
        return None

    def set_explicit_edge_weight(
        self,
        edge_id: int,
        value: float,
        unit: str = '%',
        reason: str = '',
    ) -> Dict[str, Any]:
        """A weight the student typed, on one edge (Stage 6's canonical write).

        ``unit`` is ``'%'`` (the edge's ``relative_weight``) or ``'Q'`` (a
        question count, converted against the parent's budget). The write
        is anchored and tagged ``user_explicit``, and is mirrored onto
        ``subject_nodes.relative_weight`` for the legacy read paths.

        **The edge write and the mirror are one transaction** (#984 T4.0).
        In the slot they were two, and a failing mirror was logged and
        ignored, leaving the edge and the node disagreeing. Now a failing
        mirror rolls the edge back with it. Siblings are never touched:
        redistribution is Rebalance siblings, and only when asked (#447).

        Raises ``ValidationError`` for a bad unit or a Q value with no
        budget to convert against, ``WeightValidationError`` for a value
        outside 0-100, ``SubjectNodeError`` for an unknown edge.
        """
        normalized_unit = (unit or '').strip()
        if normalized_unit not in ('%', 'Q'):
            raise ValidationError(f"unit must be '%' or 'Q' (got {unit!r})")
        edge_row = self.fetchone(
            "SELECT id, parent_id, child_id FROM subject_edges WHERE id = ?",
            (edge_id,),
        )
        if edge_row is None:
            raise SubjectNodeError(f'Subject edge {edge_id} not found')
        parent_id = edge_row['parent_id']
        child_id = edge_row['child_id']
        parent_q_typical = self._parent_q_typical(parent_id)

        if normalized_unit == 'Q':
            if not parent_q_typical or parent_q_typical <= 0:
                raise ValidationError(
                    "Cannot interpret value as questions: the "
                    "exam has no length_typical (length_kind="
                    "'unknown') or the parent has no question "
                    "budget. Use '%' instead."
                )
            computed_rw = (float(value) / float(parent_q_typical)) * 100.0
        else:
            computed_rw = float(value)

        with self.transaction():
            writer_result = self.update_edge_relative_weight(
                edge_id,
                computed_rw,
                set_anchor=True,
                source='user_explicit',
                reason=reason or 'User-typed explicit value',
            )
            # The legacy mirror. subject_nodes.weight_source has a CHECK
            # allowing only the original four values; 'user_explicit' is
            # per-edge only, so the node records 'user_defined'.
            self.execute(
                """
                UPDATE subject_nodes
                SET relative_weight = ?,
                    weight_source = CASE
                        WHEN weight_source = 'official' THEN 'official'
                        ELSE 'user_defined'
                    END,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (computed_rw, child_id),
            )

        if parent_q_typical and parent_q_typical > 0:
            applied_q = int(round(computed_rw * parent_q_typical / 100.0))
        else:
            applied_q = None
        return {
            'ok': True,
            'edge_id': edge_id,
            'child_id': child_id,
            'parent_id': parent_id,
            'applied_relative_weight': computed_rw,
            'applied_question_count': applied_q,
            'unit': normalized_unit,
            'old_weight': writer_result.get('old_weight'),
        }
