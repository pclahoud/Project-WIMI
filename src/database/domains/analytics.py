"""WIMI analytics operations."""

from typing import Optional, List, Dict, Any
from datetime import datetime, timedelta
from app_logging import ErrorCategory


class AnalyticsMixin:
    """Mixin for analytics. Composed into UserDatabase."""

    def get_analytics_overview(
        self,
        exam_context_id: Optional[int] = None,
        session_kind: Optional[str] = None,
        include_correct: bool = False,
    ) -> Dict[str, Any]:
        """
        Get high-level analytics overview for the dashboard.

        Args:
            exam_context_id: Filter by exam context (optional)
            session_kind: Only entries from sessions of this kind (#998):
                'practice', 'practice_exam', 'unspecified'; None or 'all'
                filters nothing, which is the unfiltered figure exactly.
            include_correct: Count questions logged as answered correctly
                too (#831). False, the default, counts mistakes only.

        Every figure counts entries except the two session counts, which
        count sessions and so take no correct-entry filter.

        Returns:
            Dictionary with overview statistics:
            {
                'total_entries': int,
                'completed_entries': int,
                'draft_entries': int,
                'total_sessions': int,
                'completed_sessions': int,
                'this_week': int,
                'last_week': int,
                'week_change': int,
                'this_month': int,
                'avg_difficulty': float | None,  # None when nothing is rated (#659)
                'completion_rate': float
            }
        """
        from datetime import datetime, timedelta

        # Base query conditions
        where_conditions = ["rs.user_id = ?"]
        params = [self.user_id]

        if exam_context_id:
            where_conditions.append("rs.exam_context_id = ?")
            params.append(exam_context_id)

        kind_sql, kind_params = self.session_kind_condition(session_kind)
        if kind_sql:
            where_conditions.append(kind_sql)
            params.extend(kind_params)

        where_clause = " AND ".join(where_conditions)
        # #831: the entry counts only. The session query below reuses
        # where_clause and has no qe alias, so this is spliced per statement.
        correct_and = self.correct_and(include_correct)

        # Total entries
        total_query = f"""
            SELECT
                COUNT(*) as total,
                SUM(CASE WHEN qe.is_draft = 0 THEN 1 ELSE 0 END) as completed,
                SUM(CASE WHEN qe.is_draft = 1 THEN 1 ELSE 0 END) as drafts
            FROM question_entries qe
            JOIN review_sessions rs ON qe.review_session_id = rs.id
            WHERE {where_clause}{correct_and}
        """
        total_row = self.fetchone(total_query, tuple(params))

        total_entries = total_row['total'] or 0
        completed_entries = total_row['completed'] or 0
        draft_entries = total_row['drafts'] or 0

        # Session statistics
        session_query = f"""
            SELECT
                COUNT(*) as total,
                SUM(CASE WHEN session_status = 'completed' THEN 1 ELSE 0 END) as completed
            FROM review_sessions rs
            WHERE {where_clause}
        """
        session_row = self.fetchone(session_query, tuple(params))

        total_sessions = session_row['total'] or 0
        completed_sessions = session_row['completed'] or 0

        # This week and last week: two equal, non-overlapping 7-day windows of
        # the session's Date Encountered, as the student manual defines them
        # ("the last seven days -- a rolling window", against "the seven days
        # before that"):
        #   this week  today-6  .. today
        #   last week  today-13 .. today-7
        # Both inclusive, both local calendar days (#286). This Week used to
        # be `>= today-7` with no upper bound -- eight days -- so an entry
        # from exactly a week ago counted as this week and the change badge
        # leaned upward every day (#530).
        today = datetime.now().date()
        this_week_start = today - timedelta(days=6)
        last_week_start = today - timedelta(days=13)
        last_week_end = today - timedelta(days=7)
        month_ago = today - timedelta(days=30)

        window_query = f"""
            SELECT COUNT(*) as count
            FROM question_entries qe
            JOIN review_sessions rs ON qe.review_session_id = rs.id
            WHERE {where_clause}{correct_and}
                AND DATE(rs.date_encountered) >= ?
                AND DATE(rs.date_encountered) <= ?
        """
        this_week = self.fetchone(
            window_query,
            tuple(params + [this_week_start.isoformat(), today.isoformat()]),
        )['count'] or 0
        last_week = self.fetchone(
            window_query,
            tuple(params + [last_week_start.isoformat(), last_week_end.isoformat()]),
        )['count'] or 0

        # This month
        this_month_query = f"""
            SELECT COUNT(*) as count
            FROM question_entries qe
            JOIN review_sessions rs ON qe.review_session_id = rs.id
            WHERE {where_clause}{correct_and} AND rs.date_encountered >= ?
        """
        this_month = self.fetchone(this_month_query, tuple(params + [month_ago.isoformat()]))['count'] or 0

        # Average difficulty
        difficulty_query = f"""
            SELECT AVG(perceived_difficulty) as avg_difficulty
            FROM question_entries qe
            JOIN review_sessions rs ON qe.review_session_id = rs.id
            WHERE {where_clause}{correct_and} AND qe.perceived_difficulty IS NOT NULL
        """
        # AVG over no rated rows is NULL, and that is the answer: a rating
        # runs 1-5, so 0.0 is a value no student can give, and defaulting to
        # it made the Avg Difficulty card read "0.0 out of 5" on an exam with
        # nothing rated (#659, #289's rule: an unknown value is empty).
        avg_difficulty = self.fetchone(difficulty_query, tuple(params))['avg_difficulty']

        # Completion rate
        completion_rate = (completed_entries / total_entries * 100) if total_entries > 0 else 0.0

        # Week change
        week_change = this_week - last_week if last_week > 0 else this_week

        return {
            'total_entries': total_entries,
            'completed_entries': completed_entries,
            'draft_entries': draft_entries,
            'total_sessions': total_sessions,
            'completed_sessions': completed_sessions,
            'this_week': this_week,
            'last_week': last_week,
            'week_change': week_change,
            'this_month': this_month,
            'avg_difficulty': (
                round(avg_difficulty, 2) if avg_difficulty is not None else None
            ),
            'completion_rate': round(completion_rate, 1)
        }

    def get_subject_analytics(
        self,
        exam_context_id: Optional[int] = None,
        limit: int = 10,
        include_children: bool = True,
        session_kind: Optional[str] = None,
        include_correct: bool = False,
    ) -> List[Dict[str, Any]]:
        """
        Get mistake counts by subject for visualization.

        **#973 (owner's option 1, 2026-11-12): a subject's rolled-up number is
        the count of DISTINCT entries in its branch**, from the same walk
        ``get_top_system_and_topic`` uses (``_primary_entry_branches``), so a
        system's figure here is the figure on the Quick Analytics card. Before
        #973 this ranked only subjects carrying a direct primary tag and
        summed per child through ``_aggregate_hierarchy_counts``, which stops
        at an untagged parent: a system nobody tags never ranked, an untagged
        middle level cut its subtopics off from the system above it, and an
        entry on two topics of one system counted twice there. Summing per
        child (#973's option 2) is #983 and is deliberately not this.

        Rules, all inherited from the walk:

        * Primary tags only (#13); drafts count (#12).
        * A subject appears when at least one entry reaches it -- tagged on it,
          or anywhere beneath it -- whether or not it carries a tag itself.
        * §5.4: an entry pinned to one parent reaches that parent's ancestors
          only; an unpinned one reaches every ancestor.
        * Archived subjects are neither ranked nor walked through.
        * Unlike Top system, every axis is ranked: this list has always mixed
          the dimensions of an exam, and #973 did not change that.

        Args:
            exam_context_id: Filter by exam context (optional)
            limit: Maximum number of subjects to return
            include_children: When True (the default) rank by the branch's
                distinct entry count, and compute ``avg_difficulty``,
                ``last_mistake_date`` and ``trend`` over those same entries.
                When False, by entries tagged on the subject directly.
            session_kind: Only entries from sessions of this kind (#998):
                'practice', 'practice_exam', 'unspecified'; None or 'all'
                filters nothing, which is the unfiltered figure exactly.
            include_correct: Count questions logged as answered correctly
                too (#831). False, the default, counts mistakes only.

        Returns:
            List of dictionaries with subject analytics:
            [
                {
                    'subject_id': int,
                    'subject_name': str,
                    'full_path': str,
                    'path_omitted_ancestors': [str, ...] | None,  # #301
                    'mistake_count': int,        # Tagged on the subject directly
                    'total_mistake_count': int,  # Distinct entries in its branch (if include_children)
                    'percentage': float,
                    'exam_weight': float,
                    'avg_difficulty': float | None,  # None when unrated (#659)
                    'last_mistake_date': str,
                    'trend': str ('up', 'down', 'stable')
                },
                ...
            ]

            Ties break by name, then id, as on the Quick Analytics card.
        """
        from datetime import datetime, timedelta

        where_conditions = ["rs.user_id = ?"]
        params = [self.user_id]

        if exam_context_id:
            where_conditions.append("rs.exam_context_id = ?")
            params.append(exam_context_id)

        kind_sql, kind_params = self.session_kind_condition(session_kind)
        if kind_sql:
            where_conditions.append(kind_sql)
            params.extend(kind_params)

        where_clause = " AND ".join(where_conditions)

        # Get total entries for percentage calculation
        total_query = f"""
            SELECT COUNT(*) as total
            FROM question_entries qe
            JOIN review_sessions rs ON qe.review_session_id = rs.id
            WHERE {where_clause}{self.correct_and(include_correct)}
        """
        total_entries = self.fetchone(total_query, tuple(params))['total'] or 1

        walk = self._primary_entry_branches(exam_context_id, first_axis_only=False,
                                            session_kind=session_kind,
                                            include_correct=include_correct)
        direct = walk['direct']
        counted = walk['branch'] if include_children else direct
        if not counted:
            return []

        # Names and weights for every active subject, in one statement: no id
        # list, which #199 measured changing the plan on a real outline.
        info = {
            n['id']: n for n in self.fetchall(
                "SELECT id, name, exam_weight_low, exam_weight_high "
                "FROM subject_nodes WHERE status = 'active'"
            )
        }

        ranked = sorted(
            (sid for sid in counted if sid in info),
            key=lambda sid: (
                -len(counted[sid]),
                (info[sid]['name'] or '').lower(),
                sid,
            ),
        )[:limit]

        # Trend: last 7 days against the 7 before, over the same entries the
        # count beside the arrow is made of.
        week_ago = (datetime.now() - timedelta(days=7)).date().isoformat()
        two_weeks_ago = (datetime.now() - timedelta(days=14)).date().isoformat()
        entry_facts = walk['entries']

        results = []
        for subject_id in ranked:
            node = info[subject_id]
            entries = counted[subject_id]
            direct_count = len(direct.get(subject_id, ()))
            total_count = len(entries) if include_children else direct_count

            low = node['exam_weight_low']
            high = node['exam_weight_high']
            weight_low = low or 0.0
            weight_high = (high if high is not None else low) or 0.0
            exam_weight = (weight_low + weight_high) / 2.0

            ratings = [
                entry_facts[e]['difficulty'] for e in entries
                if entry_facts[e]['difficulty'] is not None
            ]
            avg_difficulty = sum(ratings) / len(ratings) if ratings else None
            dates = [
                entry_facts[e]['encountered'] for e in entries
                if entry_facts[e]['encountered'] is not None
            ]
            last_mistake_date = max(dates) if dates else None
            days = [str(d)[:10] for d in dates]
            recent_count = sum(1 for d in days if d >= week_ago)
            previous_count = sum(
                1 for d in days if two_weeks_ago <= d < week_ago
            )
            if recent_count > previous_count:
                trend = 'up'
            elif recent_count < previous_count:
                trend = 'down'
            else:
                trend = 'stable'

            percentage = (total_count / total_entries * 100) if total_entries > 0 else 0

            # Get full path.
            #
            # #301 filters archived ancestors out of it. The names it removed
            # travel too, so a caller rendering the path never needs a second,
            # unfiltered walk -- the disagreement #301 exists to remove.
            full_path_info = self._build_subject_path_info(subject_id)
            full_path = full_path_info['path']

            results.append({
                'subject_id': subject_id,
                'subject_name': node['name'],
                'full_path': full_path,
                # #301. Names when the path was shortened, `None` otherwise,
                # never an empty list -- one rule across every payload.
                'path_omitted_ancestors': (
                    full_path_info['omitted_ancestors'] or None
                ),
                'mistake_count': direct_count,
                'total_mistake_count': total_count,
                'percentage': round(percentage, 1),
                'exam_weight': exam_weight,
                'exam_weight_low': weight_low,
                'exam_weight_high': weight_high,
                # None, not 0.0, when no entry on the subject is rated (#659).
                'avg_difficulty': (
                    round(avg_difficulty, 2)
                    if avg_difficulty is not None else None
                ),
                'last_mistake_date': last_mistake_date,
                'trend': trend
            })

        return results

    def _primary_entry_branches(
        self,
        exam_context_id: Optional[int],
        *,
        first_axis_only: bool,
        session_kind: Optional[str] = None,
        include_correct: bool = False,
        logged_only: bool = False,
    ) -> Dict[str, Any]:
        """Which entries reach which subject, by primary tag (#709, #973).

        The one walk behind Top system / Top topic and ``get_subject_analytics``,
        so the two cannot give one system two numbers. Returns::

            {
                'direct':  {subject_id: {entry_id, ...}},  # tagged on it
                'branch':  {subject_id: {entry_id, ...}},  # it or beneath it
                'parents': {subject_id: [active parent ids]},
                'entries': {entry_id: {'difficulty', 'encountered',
                                       'correct', 'totals_source'}},
            }

        * Primary tags only (#13); no ``is_draft`` predicate (#12).
        * Archived subjects are neither counted nor walked through.
        * Ancestors come from ``subject_edges`` whether or not the levels in
          between carry entries, and ``branch`` holds SETS, so an entry on two
          topics of one system is in that system once.
        * §5.4: an entry with no ``primary_parent_id`` reaches every ancestor
          of its subject; one pinned to a parent reaches that parent and its
          ancestors only; a pin naming a parent the subject no longer has
          reaches no ancestor (it still counts on the subject itself).
        * ``first_axis_only``: on an exam with dimensions keep only subjects in
          the exam's first active axis (lowest ``display_order``). Top system
          needs it (#709); the subject list does not use it.
        * Mistakes only unless ``include_correct`` (#831).
        * ``logged_only`` keeps entries of new (``logged``) sessions only
          (#831 Wave 3: points lost reads nothing else). Each entry's
          ``correct`` (bool) and its session's ``totals_source`` are in
          ``entries`` whatever the flags.
        """
        where_conditions = ["rs.user_id = ?"]
        params: List[Any] = [self.user_id]
        if exam_context_id:
            where_conditions.append("rs.exam_context_id = ?")
            params.append(exam_context_id)
        # #998: the dashboard's Session kind filter; None filters nothing.
        kind_sql, kind_params = self.session_kind_condition(session_kind)
        if kind_sql:
            where_conditions.append(kind_sql)
            params.extend(kind_params)
        if logged_only:
            where_conditions.append("rs.totals_source = 'logged'")
        where_clause = " AND ".join(where_conditions)

        result: Dict[str, Any] = {
            'direct': {}, 'branch': {}, 'parents': {}, 'entries': {},
        }

        rows = self.fetchall(f"""
            SELECT esm.question_entry_id AS eid,
                   esm.subject_node_id AS sid,
                   esm.primary_parent_id AS ppid,
                   rs.exam_context_id AS exam_id,
                   sn.dimension_id AS dimension_id,
                   qe.perceived_difficulty AS difficulty,
                   rs.date_encountered AS encountered,
                   qe.is_correct AS correct,
                   rs.totals_source AS totals_source
            FROM entry_subject_mappings esm
            JOIN question_entries qe ON qe.id = esm.question_entry_id
            JOIN review_sessions rs ON rs.id = qe.review_session_id
            JOIN subject_nodes sn ON sn.id = esm.subject_node_id
            WHERE {where_clause}{self.correct_and(include_correct)}
              AND esm.mapping_type = 'primary'
              AND sn.status = 'active'
        """, tuple(params))
        if not rows:
            return result

        if first_axis_only:
            # The first active axis of every exam in scope, or None for an
            # exam with no axes (then every subject of it is in scope).
            first_axis: Dict[int, Optional[int]] = {}
            for exam_id in {r['exam_id'] for r in rows}:
                axis = self.fetchone(
                    "SELECT id FROM exam_dimensions "
                    "WHERE exam_id = ? AND status = 'active' "
                    "ORDER BY display_order LIMIT 1",
                    (exam_id,),
                )
                first_axis[exam_id] = axis['id'] if axis else None
            rows = [
                r for r in rows
                if first_axis[r['exam_id']] is None
                or r['dimension_id'] == first_axis[r['exam_id']]
            ]
            if not rows:
                return result

        # Active parents of every active subject. Edges never cross exams,
        # so reading them all is bounded by the profile's own outline.
        parents: Dict[int, List[int]] = result['parents']
        for edge in self.fetchall("""
            SELECT e.parent_id AS pid, e.child_id AS cid
            FROM subject_edges e
            JOIN subject_nodes p ON p.id = e.parent_id AND p.status = 'active'
            JOIN subject_nodes c ON c.id = e.child_id AND c.status = 'active'
        """):
            parents.setdefault(edge['cid'], []).append(edge['pid'])

        up_memo: Dict[int, frozenset] = {}

        def up(node_id: int, in_progress: frozenset = frozenset()) -> frozenset:
            """The node itself and every active ancestor above it."""
            # EdgesMixin refuses cycles; in_progress only stops a corrupt
            # database recursing forever, so memoising under it is safe.
            if node_id in up_memo:
                return up_memo[node_id]
            found = frozenset([node_id])
            for p in parents.get(node_id, []):
                if p not in in_progress:
                    found |= up(p, in_progress | {node_id})
            up_memo[node_id] = found
            return found

        direct: Dict[int, set] = result['direct']
        branch: Dict[int, set] = result['branch']
        for r in rows:
            sid, eid, ppid = r['sid'], r['eid'], r['ppid']
            result['entries'][eid] = {
                'difficulty': r['difficulty'],
                'encountered': r['encountered'],
                'correct': bool(r['correct']),
                'totals_source': r['totals_source'],
            }
            direct.setdefault(sid, set()).add(eid)
            if ppid is None:
                reached = up(sid)
            elif ppid in parents.get(sid, []):
                reached = frozenset([sid]) | up(ppid)
            else:
                # A stale pin: like _aggregate_hierarchy_counts' bucket for a
                # parent the subject no longer has, it reaches no parent.
                reached = frozenset([sid])
            for node in reached:
                branch.setdefault(node, set()).add(eid)

        return result

    def get_top_system_and_topic(
        self,
        exam_context_id: Optional[int] = None,
        include_correct: bool = False,
    ) -> Dict[str, Any]:
        """The dashboard's *Top system* and *Top topic* (#709).

        Owner's decision on #709 (option c, 2026-11-11): show both, because
        "leaves are the focus of student's study" while a system says which
        branch the mistakes pile up in. ``get_subject_analytics`` could not
        answer the first question then: it ranked only subjects carrying a
        direct primary tag, and its rollup stopped at an untagged parent, so a
        system nobody tagged never ranked and an untagged topic broke the
        chain. Since #973 it reads this method's walk and ranks the same way.

        Returns::

            {
                'top_system': {'subject_id', 'subject_name', 'entry_count'} | None,
                'top_topic':  {'subject_id', 'subject_name', 'entry_count'} | None,
            }

        Rules, each stated because each is a choice:

        * **Counting is primary-only** (#13). Secondary tags never count.
          Drafts count (#12): no ``is_draft`` predicate.
        * **Top topic** is the subject with the most entries tagged on it
          *directly* -- no rollup, so a parent never outranks the topic its
          entries are actually about.
        * **Top system** is the top-level subject (an active subject with no
          active parent in ``subject_edges``) with the most entries anywhere
          in its branch. Ancestors are walked through ``subject_edges``
          whether or not the levels in between carry entries of their own,
          and a branch's entries are counted **distinctly**: one entry on two
          topics of one system counts once there.
        * **Polyhierarchy follows §5.4, the rule ``_aggregate_hierarchy_counts``
          applies.** An entry whose ``primary_parent_id`` is NULL reaches every
          system above its subject; one pinned to a parent reaches only the
          systems above that parent. As in that helper, a pin naming a parent
          the subject no longer has reaches no system (it still counts toward
          the subject's own Top topic figure). A topic under two systems
          therefore counts once in each -- the non-additivity #6 settled.
        * **One axis.** On an exam with dimensions both figures read the
          exam's first active axis (lowest ``display_order``, the one the tree
          editor opens on). The axes are overlapping partitions of one set of
          entries (#241), so ranking one axis's roots against another's would
          compare two different ways of cutting the same mistakes, and a
          coarse axis would win by being coarse. With **All Exams** each exam
          contributes its own first axis.
        * Archived subjects are neither ranked nor walked through.
        * Ties break by name, then id, so the card is stable between loads.
        * Mistakes only, unless ``include_correct`` (#831, the preview's
          *Include correct answers* switch).
        """
        # The walk is shared with get_subject_analytics (#973), so a system's
        # figure on this card and in that list cannot disagree.
        walk = self._primary_entry_branches(exam_context_id, first_axis_only=True,
                                            include_correct=include_correct)
        result: Dict[str, Any] = {'top_system': None, 'top_topic': None}
        parents = walk['parents']
        # A system is a reached subject with no active parent.
        system_entries = {
            node: entries for node, entries in walk['branch'].items()
            if not parents.get(node)
        }
        topic_entries = walk['direct']

        def top(counts: Dict[int, set]) -> Optional[Dict[str, Any]]:
            if not counts:
                return None
            most = max(len(v) for v in counts.values())
            tied = [i for i, v in counts.items() if len(v) == most]
            placeholders = ','.join('?' * len(tied))
            names = {
                n['id']: n['name'] for n in self.fetchall(
                    f"SELECT id, name FROM subject_nodes WHERE id IN ({placeholders})",
                    tuple(tied),
                )
            }
            best = min(tied, key=lambda i: ((names.get(i) or '').lower(), i))
            return {
                'subject_id': best,
                'subject_name': names.get(best),
                'entry_count': most,
            }

        result['top_system'] = top(system_entries)
        result['top_topic'] = top(topic_entries)
        return result

    def get_tag_analytics(
        self,
        exam_context_id: Optional[int] = None,
        group_by_parent: bool = True,
        dimension_id: Optional[int] = None,
        session_kind: Optional[str] = None,
        include_correct: bool = False,
    ) -> Dict[str, Any]:
        """
        Get mistake type distribution by tags.

        Args:
            exam_context_id: Filter by exam context (optional)
            group_by_parent: Group tags by parent tag group
            dimension_id: Filter entries to those with a subject mapping in this dimension (optional)
            session_kind: Only entries from sessions of this kind (#998):
                'practice', 'practice_exam', 'unspecified'; None or 'all'
                filters nothing, which is the unfiltered figure exactly.
            include_correct: Count questions logged as answered correctly
                too (#831). False, the default, counts mistakes only.

        Returns:
            Dictionary with tag analytics:
            {
                'total_tagged': int,
                'by_group': {
                    'Mistake Type': [...],
                    'Priority': [...],
                    'Status': [...]
                },
                'top_tags': [...]
            }
        """
        where_conditions = ["rs.user_id = ?"]
        params = [self.user_id]

        if exam_context_id:
            where_conditions.append("rs.exam_context_id = ?")
            params.append(exam_context_id)

        # Filter to entries that have a subject mapping in the specified dimension.
        #
        # Deliberately NOT filtered to mapping_type = 'primary' — reviewed
        # 2026-09-11 and concluded not to be a defect. This is an *inclusion*
        # test ("did this entry touch the dimension at all?"), not a count
        # attributed to a subject: membership is `qe.id IN (...)`, so each
        # entry is admitted at most once and nothing inflates. An entry whose
        # only link to the dimension is a secondary "also tested" tag did
        # genuinely touch that dimension, and its tags are part of that
        # dimension's mistake-type picture.
        #
        # It does leave the page slightly asymmetric — the dimension-scoped
        # subject counts are primary-only while this card's denominator is
        # not — which is an `is_draft`-style cross-surface consistency
        # question, not a wrong number here. Do not "fix" it without deciding
        # that question; narrowing it to primary would silently drop entries
        # from the tag distribution.
        if dimension_id:
            where_conditions.append("""
                qe.id IN (
                    SELECT esm.question_entry_id
                    FROM entry_subject_mappings esm
                    JOIN subject_nodes sn ON esm.subject_node_id = sn.id
                    WHERE sn.dimension_id = ?
                )
            """)
            params.append(dimension_id)

        kind_sql, kind_params = self.session_kind_condition(session_kind)
        if kind_sql:
            where_conditions.append(kind_sql)
            params.extend(kind_params)

        where_clause = " AND ".join(where_conditions)
        correct_and = self.correct_and(include_correct)

        # Get total tagged entries
        total_query = f"""
            SELECT COUNT(DISTINCT qe.id) as total
            FROM question_entries qe
            JOIN review_sessions rs ON qe.review_session_id = rs.id
            JOIN entry_tags et ON qe.id = et.question_entry_id
            WHERE {where_clause}{correct_and}
        """
        total_tagged = self.fetchone(total_query, tuple(params))['total'] or 0

        # Get tag counts grouped by category (parent_id column doesn't exist in schema)
        if group_by_parent:
            tag_query = f"""
                SELECT
                    t.id as tag_id,
                    t.tag_name,
                    t.color_hex,
                    t.description,
                    COALESCE(t.tag_category, 'other') as group_name,
                    COUNT(DISTINCT qe.id) as count
                FROM tags t
                JOIN entry_tags et ON t.id = et.tag_id
                JOIN question_entries qe ON et.question_entry_id = qe.id
                JOIN review_sessions rs ON qe.review_session_id = rs.id
                WHERE {where_clause}{correct_and}
                GROUP BY t.id, t.tag_name, t.color_hex, t.description, t.tag_category
                ORDER BY count DESC
            """
            tag_rows = self.fetchall(tag_query, tuple(params))

            # Group by parent
            by_group = {}
            for row in tag_rows:
                group_name = row['group_name']
                if group_name not in by_group:
                    by_group[group_name] = []

                by_group[group_name].append({
                    'tag_id': row['tag_id'],
                    'name': row['tag_name'],
                    'color': row['color_hex'],
                    'description': row['description'],
                    'count': row['count'],
                    'percentage': round(row['count'] / total_tagged * 100, 1) if total_tagged > 0 else 0
                })
        else:
            by_group = {}

        # Get top tags (limit 10)
        top_tags_query = f"""
            SELECT
                t.id as tag_id,
                t.tag_name,
                t.color_hex,
                t.description,
                COUNT(DISTINCT qe.id) as count
            FROM tags t
            JOIN entry_tags et ON t.id = et.tag_id
            JOIN question_entries qe ON et.question_entry_id = qe.id
            JOIN review_sessions rs ON qe.review_session_id = rs.id
            WHERE {where_clause}{correct_and}
            GROUP BY t.id, t.tag_name, t.color_hex, t.description
            ORDER BY count DESC
            LIMIT 10
        """
        top_tags = self.fetchall(top_tags_query, tuple(params))

        return {
            'total_tagged': total_tagged,
            'by_group': by_group,
            'top_tags': [
                {
                    'tag_id': row['tag_id'],
                    'name': row['tag_name'],
                    'color': row['color_hex'],
                    'description': row['description'],
                    'count': row['count'],
                    'percentage': round(row['count'] / total_tagged * 100, 1) if total_tagged > 0 else 0
                }
                for row in top_tags
            ]
        }

    def get_difficulty_distribution(
        self,
        exam_context_id: Optional[int] = None,
        include_correct: bool = False,
    ) -> Dict[str, Any]:
        """
        Get distribution of entries by difficulty level.

        Args:
            exam_context_id: Filter by exam context (optional)
            include_correct: Count questions logged as answered correctly
                too (#831). False, the default, counts mistakes only.

        Returns:
            Dictionary with difficulty distribution:
            {
                'distribution': {
                    1: {'count': int, 'percentage': float, 'label': 'Easy'},
                    2: {'count': int, 'percentage': float, 'label': 'Moderate'},
                    3: {'count': int, 'percentage': float, 'label': 'Medium'},
                    4: {'count': int, 'percentage': float, 'label': 'Hard'},
                    5: {'count': int, 'percentage': float, 'label': 'Very Hard'}
                },
                'average': float,
                'total_rated': int
            }
        """
        where_conditions = ["rs.user_id = ?"]
        params = [self.user_id]

        if exam_context_id:
            where_conditions.append("rs.exam_context_id = ?")
            params.append(exam_context_id)

        where_clause = " AND ".join(where_conditions)

        # Get difficulty distribution
        difficulty_query = f"""
            SELECT
                perceived_difficulty,
                COUNT(*) as count
            FROM question_entries qe
            JOIN review_sessions rs ON qe.review_session_id = rs.id
            WHERE {where_clause}{self.correct_and(include_correct)}
              AND perceived_difficulty IS NOT NULL
            GROUP BY perceived_difficulty
            ORDER BY perceived_difficulty
        """
        rows = self.fetchall(difficulty_query, tuple(params))

        # Build distribution
        labels = {
            1: 'Easy',
            2: 'Moderate',
            3: 'Medium',
            4: 'Hard',
            5: 'Very Hard'
        }

        distribution = {}
        total_rated = 0
        total_score = 0

        for level in range(1, 6):
            distribution[level] = {'count': 0, 'percentage': 0.0, 'label': labels[level]}

        for row in rows:
            level = row['perceived_difficulty']
            count = row['count']
            distribution[level]['count'] = count
            total_rated += count
            total_score += level * count

        # Calculate percentages
        for level in distribution:
            if total_rated > 0:
                distribution[level]['percentage'] = round(distribution[level]['count'] / total_rated * 100, 1)

        # Calculate average
        average = (total_score / total_rated) if total_rated > 0 else 0.0

        return {
            'distribution': distribution,
            'average': round(average, 2),
            'total_rated': total_rated
        }

    def get_activity_over_time(
        self,
        exam_context_id: Optional[int] = None,
        period: str = '30d',
        granularity: str = 'day'
    ) -> List[Dict[str, Any]]:
        """
        Get entry counts over time for trend charts.

        Args:
            exam_context_id: Filter by exam context (optional)
            period: Time period ('7d', '30d', '90d', '1y', 'all')
            granularity: Time granularity ('day', 'week', 'month')

        Returns:
            List of data points:
            [
                {
                    'date': str,
                    'label': str,
                    'count': int,
                    'cumulative': int
                },
                ...
            ]
        """
        from datetime import datetime, timedelta

        where_conditions = ["rs.user_id = ?"]
        params = [self.user_id]

        if exam_context_id:
            where_conditions.append("rs.exam_context_id = ?")
            params.append(exam_context_id)

        # Determine date range
        today = datetime.now().date()
        if period == '7d':
            start_date = today - timedelta(days=7)
        elif period == '30d':
            start_date = today - timedelta(days=30)
        elif period == '90d':
            start_date = today - timedelta(days=90)
        elif period == '1y':
            start_date = today - timedelta(days=365)
        else:  # 'all'
            start_date = None

        if start_date:
            where_conditions.append("rs.date_encountered >= ?")
            params.append(start_date.isoformat())

        where_clause = " AND ".join(where_conditions)

        # Determine grouping format
        if granularity == 'day':
            date_format = '%Y-%m-%d'
            label_format = '%b %d'
        elif granularity == 'week':
            date_format = '%Y-%W'  # Year-Week
            label_format = 'Week %W'
        else:  # 'month'
            date_format = '%Y-%m'
            label_format = '%b %Y'

        # Get activity data
        activity_query = f"""
            SELECT
                strftime('{date_format}', rs.date_encountered) as period,
                rs.date_encountered,
                COUNT(*) as count
            FROM question_entries qe
            JOIN review_sessions rs ON qe.review_session_id = rs.id
            WHERE {where_clause}
            GROUP BY period
            ORDER BY period
        """
        rows = self.fetchall(activity_query, tuple(params))

        # Build result with cumulative count
        result = []
        cumulative = 0

        for row in rows:
            date_str = row['date_encountered']
            count = row['count']
            cumulative += count

            # Parse date for label
            date_obj = datetime.fromisoformat(date_str).date()
            label = date_obj.strftime(label_format)

            result.append({
                'date': date_str,
                'label': label,
                'count': count,
                'cumulative': cumulative
            })

        return result

    def get_study_streak(
        self,
        exam_context_id: Optional[int] = None
    ) -> Dict[str, Any]:
        """
        Calculate study streak information.

        Args:
            exam_context_id: Filter by exam context (optional)

        Returns:
            Dictionary with streak information:
            {
                'current_streak': int,
                'longest_streak': int,
                'streak_at_risk': bool,
                'last_entry_date': str,
                'days_since_last_entry': int
            }
        """
        # A study day is a day with at least one ENTRY, not a day with a
        # review session (owner's decision on #531, 2026-10-07). This used
        # to run its own query over review_sessions alone, so a session
        # started today with nothing logged counted here -- "3 days, safe"
        # in Patterns & Insights -- while the streak card, which counts
        # entries, said "2 days, at risk". There is one definition now, in
        # _calculate_streak_info; this only maps its fields onto this
        # method's documented shape. Do not reintroduce a query here.
        info = self._calculate_streak_info(exam_context_id)

        return {
            'current_streak': info['current_streak'],
            'longest_streak': info['longest_streak'],
            'streak_at_risk': info['streak_at_risk'],
            'last_entry_date': info['last_active_date'],
            'days_since_last_entry': info['days_since_last_active'],
        }

    def get_patterns_and_insights(
        self,
        exam_context_id: Optional[int] = None,
        limit: int = 5,
        include_correct: bool = False,
    ) -> List[Dict[str, Any]]:
        """
        Detect patterns and generate actionable insights.

        Args:
            exam_context_id: Filter by exam context (optional)
            limit: Maximum number of insights to return
            include_correct: Count questions logged as answered correctly
                too (#831). False, the default, reads mistakes only. The
                streak insight is activity and counts every entry either way.

        Returns:
            List of insights with pattern detection:
            [
                {
                    'type': str,  # Pattern type identifier
                    'title': str,
                    'description': str,
                    'severity': str ('info', 'warning', 'success'),
                    'actionable': str,  # Suggested action
                    'data': Dict  # Additional data
                },
                ...
            ]
        """
        from datetime import datetime, timedelta

        insights = []

        # Get overview data for patterns
        overview = self.get_analytics_overview(exam_context_id,
                                               include_correct=include_correct)
        # Ranked by each subject's branch, untagged systems included, and
        # counted distinctly per branch: the Quick Analytics card's rule (#973).
        subject_data = self.get_subject_analytics(exam_context_id, limit=5,
                                                  include_correct=include_correct)
        tag_data = self.get_tag_analytics(exam_context_id,
                                          include_correct=include_correct)
        difficulty_data = self.get_difficulty_distribution(
            exam_context_id, include_correct=include_correct)
        streak_data = self.get_study_streak(exam_context_id)

        # Pattern 1: Streak at risk
        if streak_data['streak_at_risk']:
            insights.append({
                'type': 'STREAK_AT_RISK',
                'title': f"{streak_data['current_streak']}-day streak at risk!",
                'description': f"You haven't logged any mistakes today. Your current {streak_data['current_streak']}-day streak will break if you don't study today.",
                'severity': 'warning',
                'actionable': 'Log an entry today to maintain your streak.',
                'data': streak_data
            })

        # Pattern 2: Subject with increasing mistakes
        if subject_data:
            for subject in subject_data[:2]:  # Check top 2 subjects
                if subject['trend'] == 'up':
                    insights.append({
                        'type': 'SUBJECT_INCREASE',
                        'title': f"Increasing mistakes in {subject['subject_name']}",
                        'description': f"You're making more mistakes in {subject['full_path']} recently ({subject['total_mistake_count']} total, {subject['percentage']}% of all mistakes).",
                        'severity': 'warning',
                        'actionable': f"Review {subject['subject_name']} concepts and past mistakes.",
                        'data': subject
                    })

        # Pattern 3: Subject weight mismatch
        if subject_data:
            for subject in subject_data[:3]:
                if subject['exam_weight'] > 0 and subject['percentage'] > subject['exam_weight'] * 1.5:
                    insights.append({
                        'type': 'SUBJECT_WEIGHT_MISMATCH',
                        'title': f"High mistakes in {subject['subject_name']}",
                        'description': f"This subject represents {subject['exam_weight']}% of the exam but {subject['percentage']}% of your mistakes.",
                        'severity': 'warning',
                        'actionable': f"Focus extra study time on {subject['subject_name']}.",
                        'data': subject
                    })

        # Pattern 4: Difficulty skew (mostly hard questions)
        if difficulty_data['total_rated'] > 10:
            hard_percentage = (difficulty_data['distribution'][4]['count'] + difficulty_data['distribution'][5]['count']) / difficulty_data['total_rated'] * 100
            if hard_percentage > 60:
                insights.append({
                    'type': 'DIFFICULTY_SKEW',
                    'title': 'Most mistakes are on hard questions',
                    'description': f"{int(hard_percentage)}% of your mistakes are rated as hard or very hard (avg difficulty: {difficulty_data['average']}/5).",
                    'severity': 'info',
                    'actionable': 'This is normal - focus on understanding hard concepts deeply.',
                    'data': difficulty_data
                })

        # Pattern 5: Tag high frequency
        if tag_data['top_tags']:
            top_tag = tag_data['top_tags'][0]
            if top_tag['percentage'] > 30:
                insights.append({
                    'type': 'TAG_HIGH_FREQUENCY',
                    'title': f"'{top_tag['name']}' appears in {top_tag['percentage']}% of mistakes",
                    'description': f"This mistake type is very common in your practice ({top_tag['count']} occurrences).",
                    'severity': 'warning',
                    'actionable': f"Review entries tagged with '{top_tag['name']}' to identify common patterns.",
                    'data': top_tag
                })

        # Pattern 6: Progress (positive week change)
        if overview['week_change'] < -5:
            insights.append({
                'type': 'PROGRESS',
                'title': 'Great progress this week!',
                'description': f"You logged {abs(overview['week_change'])} fewer mistakes this week compared to last week.",
                'severity': 'success',
                'actionable': 'Keep up the good work! Your practice is paying off.',
                'data': {'week_change': overview['week_change']}
            })

        # Pattern 7: Incomplete sessions
        if overview['total_sessions'] > 0:
            completion_rate = overview['completed_sessions'] / overview['total_sessions'] * 100
            if completion_rate < 50:
                insights.append({
                    'type': 'SESSION_INCOMPLETE',
                    'title': 'Many incomplete review sessions',
                    'description': f"Only {int(completion_rate)}% of your sessions are marked complete ({overview['completed_sessions']}/{overview['total_sessions']}).",
                    'severity': 'warning',
                    'actionable': 'Try to complete review sessions to get better analytics.',
                    'data': {'completion_rate': completion_rate}
                })

        # Pattern 8: Long streak achievement
        if streak_data['current_streak'] >= 7:
            insights.append({
                'type': 'STREAK_ACHIEVEMENT',
                'title': f"\U0001f525 {streak_data['current_streak']}-day streak!",
                'description': f"You've studied for {streak_data['current_streak']} days in a row. Longest streak: {streak_data['longest_streak']} days.",
                'severity': 'success',
                'actionable': 'Amazing consistency! Keep it up.',
                'data': streak_data
            })

        # Sort by severity (warning > info > success) and limit
        severity_order = {'warning': 0, 'info': 1, 'success': 2}
        insights.sort(key=lambda x: severity_order.get(x['severity'], 3))

        return insights[:limit]
