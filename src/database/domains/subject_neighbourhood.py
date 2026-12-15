"""A subject's neighbourhood, drawn as the deep dive's graph (#1007 Wave 4).

The owner's decision 6 on #1007 reversed #14's *"Do not draw a graph. A
list."* for one view: the subject deep dive draws the subject's **parents**
above it, its **children** below it, and its **confirmed related subjects** to
either side (comment 13652). This module is the one read that view needs,
kept out of ``relations.py`` and ``edges.py`` because it is a composition of
both plus the deep dive's counting rule, and owned by neither.

What it decides, each of which a later edit could get wrong:

* **Counting is the deep dive's own rule (#13, #898).** Every node's
  ``mistake_count`` is the population behind that subject's own deep dive
  ``Total Mistakes``: :meth:`_deep_dive_counted_entries_sql`, primary only,
  the subject and everything beneath it. There is deliberately no second
  counting rule here; a node that disagreed with the page it opens would be
  worse than no number. The centre takes the page's parent context, so its
  number is the one on the Statistics card beside it; every other node is
  counted as its own page counts it, with no context, because that is the
  page a click on it opens.
* **Only relations a student can see, and only real ones.**
  ``get_subject_relations`` is reused rather than re-queried, so hidden
  (archived) relations, archived subjects and unconfirmed suggestions are
  excluded by the same predicates the list uses (``UNCONFIRMED_IS_HIDDEN``).
  On top of that, two more are left out of the *graph* only: a row without a
  ``confirmed_at`` (belt and braces: decision 6 says user-approved) and a
  **refuted** row, *"Checked -- not related"*, which is a recorded absence;
  drawing it as a line would assert the link the student ruled out. Both stay
  in the list, which is the graph's text equivalent.
* **Every child, not the deep dive's five.** ``get_subject_deep_dive``'s
  ``child_subjects`` keeps the five with the most mistakes and drops children
  with none, which is right for a breakdown and wrong for a map; the graph
  needs the whole band so its "+N more" node can say how many it holds.
* **Order is stable**, so positions are the same on every visit: parents as
  ``get_edges_for_child`` orders them (primary first), children as the deep
  dive orders them (``display_order``, then name), relations by the other
  subject's name, then relation id.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional


class SubjectNeighbourhoodMixin:
    """Read-only. Composed into ``UserDatabase``."""

    def _neighbourhood_count(
        self,
        subject_id: int,
        exam_context_id: Optional[int],
        primary_parent_id: Optional[int] = None,
    ) -> int:
        """One subject's deep-dive total, by the deep dive's own helper."""
        sql, params = self._deep_dive_counted_entries_sql(
            subject_id, primary_parent_id)
        if exam_context_id:
            sql += " AND rs.exam_context_id = ?"
            params = list(params) + [exam_context_id]
        row = self.fetchone(
            f"SELECT COUNT(*) AS n FROM ({sql})", tuple(params))
        return int(row['n'] or 0) if row else 0

    def get_subject_neighbourhood(
        self,
        subject_id: int,
        exam_context_id: Optional[int] = None,
        primary_parent_id: Optional[int] = None,
        *,
        relations_only: bool = False,
    ) -> Dict[str, Any]:
        """The subject, its parents, all its children and its drawn relations.

        Args:
            subject_id: the deep dive's subject.
            exam_context_id: the page's exam, which scopes every count as it
                scopes the page's own.
            primary_parent_id: the page's "Show as part of" choice. It scopes
                the **centre's** count only, so the centre agrees with Total
                Mistakes; it never changes which neighbours are returned.
            relations_only: for the graph's one-hop expansion of a related
                subject, which draws that subject's relations and nothing
                else. Parents and children come back empty.

        Returns:
            ``{'subject': {...}, 'parents': [...], 'children': [...],
            'relations': [...], 'relation_types': [...]}``. Every node dict
            carries ``subject_id``, ``name`` and ``mistake_count``. Each
            relation carries ``relation_id``, ``other_subject_id``,
            ``other_subject_name``, ``direction`` (``outgoing``/``incoming``/
            ``symmetric``), ``relation_type_id``, ``relation_type_label``,
            ``relation_label`` (as read from this subject, ``None`` when
            untyped), ``reason``, ``crosses_dimension`` and
            ``other_dimension_name``. ``relation_types`` lists the types the
            drawn relations use, in first-seen order of the relations list,
            with ``None`` standing for untyped -- what the type filters offer.

        Raises:
            SubjectNodeError: no such subject (from ``get_subject_relations``).
        """
        relations_payload = self.get_subject_relations(subject_id)
        subject_row = self.fetchone(
            "SELECT id, name, dimension_id FROM subject_nodes WHERE id = ?",
            (subject_id,))
        dimension_names = self._dimension_names()
        subject = {
            'subject_id': subject_id,
            'name': subject_row['name'],
            'dimension_id': subject_row['dimension_id'],
            'dimension_name': dimension_names.get(subject_row['dimension_id']),
            'mistake_count': self._neighbourhood_count(
                subject_id, exam_context_id, primary_parent_id),
        }

        drawn = [
            r for r in relations_payload['relations']
            if r.get('confirmed_at') is not None and not r.get('is_refuted')
        ]
        drawn.sort(key=lambda r: (str(r['other_subject_name']).casefold(),
                                  r['relation_id']))
        counts: Dict[int, int] = {}

        def count(node_id: int) -> int:
            if node_id not in counts:
                counts[node_id] = self._neighbourhood_count(
                    node_id, exam_context_id)
            return counts[node_id]

        relations: List[Dict[str, Any]] = []
        types: List[Dict[str, Any]] = []
        seen_types = set()
        for r in drawn:
            relations.append({
                'relation_id': r['relation_id'],
                'other_subject_id': r['other_subject_id'],
                'other_subject_name': r['other_subject_name'],
                'direction': r['direction'],
                'relation_type_id': r['relation_type_id'],
                'relation_type_label': r['relation_type_label'],
                'relation_label': r['relation_label'],
                'reason': r['reason'],
                'crosses_dimension': r['crosses_dimension'],
                'other_dimension_name': (
                    r['other_dimension_name'] if r['crosses_dimension'] else None),
                'mistake_count': count(r['other_subject_id']),
            })
            key = r['relation_type_id']
            if key not in seen_types:
                seen_types.add(key)
                types.append({
                    'relation_type_id': key,
                    'label': r['relation_type_label'] if key is not None else None,
                })

        parents: List[Dict[str, Any]] = []
        children: List[Dict[str, Any]] = []
        if not relations_only:
            for edge in self.get_edges_for_child(subject_id):
                parents.append({
                    'subject_id': edge['parent_id'],
                    'name': edge['parent_name'],
                    'is_primary': bool(edge['is_primary']),
                    'mistake_count': count(edge['parent_id']),
                })
            for row in self.fetchall(
                "SELECT sn.id AS subject_id, sn.name AS name "
                "FROM subject_nodes sn "
                "JOIN subject_edges se ON se.child_id = sn.id "
                "WHERE se.parent_id = ? AND sn.status = 'active' "
                "GROUP BY sn.id, sn.name "
                "ORDER BY MIN(se.display_order), sn.name, sn.id",
                (subject_id,),
            ):
                children.append({
                    'subject_id': row['subject_id'],
                    'name': row['name'],
                    'mistake_count': count(row['subject_id']),
                })

        return {
            'subject': subject,
            'parents': parents,
            'children': children,
            'relations': relations,
            'relation_types': types,
        }
