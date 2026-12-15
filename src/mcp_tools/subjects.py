"""Subjects, weights and relations (#984 Wave 2).

The tree is the polyhierarchy as ``get_subject_hierarchy`` walks it: a
subject with several parents appears under each, and only its primary
appearance carries its children (``alias_appearance: true`` marks the
others). A weight is a percentage of the whole exam at any depth, as
published; WIMI never rescales one (#64), so neither does this server.
"""
from __future__ import annotations

from typing import Optional

from mcp_tools._common import BadArgument, NotFound, call, require_exam
from mcp_tools._paging import clamp, envelope, page_of


def _node(node, depth: int, max_depth: Optional[int]) -> dict:
    d = {
        "id": node.id,
        "name": node.name,
        "level_type": node.level_type,
        "weight_low": node.exam_weight_low,
        "weight_high": node.exam_weight_high,
    }
    if node.is_alias_appearance:
        d["alias_appearance"] = True
    if node.children:
        if max_depth is not None and depth >= max_depth:
            d["child_count"] = len(node.children)
        else:
            d["children"] = [_node(c, depth + 1, max_depth) for c in node.children]
    return d


def subject_tree(db, exam_context_id, dimension_id=None, max_depth=None):
    exam = require_exam(db, exam_context_id)
    if max_depth is not None and max_depth < 1:
        raise BadArgument("max_depth must be 1 or more (1 = top level only)")
    roots = db.get_subject_hierarchy(exam.exam_name)
    if dimension_id is not None:
        in_axis = {n["id"] for n in
                   db.get_hierarchy_nodes_by_dimension(exam_context_id, dimension_id)}
        roots = [r for r in roots if r.id in in_axis]
    return [_node(r, 1, max_depth) for r in roots]


def _prune(nodes: list, depth: int, max_depth: Optional[int]) -> list:
    """``nodes`` with nesting stopped below ``max_depth`` (a cut subject
    says ``child_count`` instead of carrying ``children``)."""
    for node in nodes:
        children = node.get("children")
        if not children:
            node.pop("children", None)
        elif max_depth is not None and depth >= max_depth:
            node["child_count"] = len(node.pop("children"))
        else:
            _prune(children, depth + 1, max_depth)
    return nodes


def _find(nodes: list, subject_id: int):
    for node in nodes:
        if node.get("id") == subject_id:
            return node
        found = _find(node.get("children") or [], subject_id)
        if found is not None:
            return found
    return None


def weight_tree(db, exam_context_id, under_subject_id=None, max_depth=None):
    """The exam's subjects with their weights, top level first; or, with
    ``under_subject_id``, that subject's children. One top-level subject of
    a real outline nests 89 KB, so a client needs both levers to read a
    large tree under the reply cap."""
    if max_depth is not None and max_depth < 1:
        raise BadArgument("max_depth must be 1 or more (1 = one level only)")
    roots = db.get_subjects_with_effective_weights(exam_context_id)
    if under_subject_id is not None:
        node = _find(roots, under_subject_id)
        if node is None:
            raise NotFound(f"Subject {under_subject_id} is not in exam "
                           f"{exam_context_id}'s weight tree")
        roots = node.get("children") or []
    return _prune(roots, 1, max_depth)


def register(mcp, ctx) -> None:
    @mcp.tool()
    def get_subject_tree(exam_context_id: int,
                         dimension_id: Optional[int] = None,
                         max_depth: Optional[int] = None,
                         limit: Optional[int] = None,
                         offset: Optional[int] = None) -> str:
        """The subject tree of one exam; items are its top-level subjects,
        each with its children nested. dimension_id keeps one axis's tree;
        max_depth stops nesting (a cut subject says child_count instead).
        weight_low/weight_high are the published percentage of the whole
        exam."""
        return call(ctx, lambda db: page_of(
            subject_tree(db, exam_context_id, dimension_id, max_depth),
            limit, offset))

    @mcp.tool()
    def search_subjects(exam_context_id: int, query: str,
                        limit: Optional[int] = None,
                        offset: Optional[int] = None) -> str:
        """Search one exam's subjects by name."""
        def read(db):
            # total is counted in SQL: fetching a fixed 1,000 and paging that
            # capped total at 1,000 and made matches past it unreachable.
            lim, off = clamp(limit, offset)
            total = db.count_subject_search_matches(exam_context_id, query)
            rows = db.search_subjects(exam_context_id, query, limit=off + lim)
            return envelope(rows[off:], total, off, lim)
        return call(ctx, read)

    @mcp.tool()
    def get_subject_weights(exam_context_id: int,
                            subject_id: Optional[int] = None,
                            under_subject_id: Optional[int] = None,
                            max_depth: Optional[int] = None,
                            limit: Optional[int] = None,
                            offset: Optional[int] = None) -> str:
        """Weights. With subject_id: that subject's weight under each of
        its parents (relative_weight is its share of that parent, is_anchor
        a value the student typed). Without: the exam's subjects with their
        published band and effective weight, top level first, children
        nested; under_subject_id starts at that subject's children and
        max_depth stops nesting (a cut subject says child_count). A large
        tree is read a level at a time with those two."""
        def read(db):
            require_exam(db, exam_context_id)
            if subject_id is not None:
                if db.get_subject_node(subject_id) is None:
                    raise NotFound(f"Subject {subject_id} not found")
                return page_of(db.get_edges_for_child(subject_id), limit, offset)
            return page_of(weight_tree(db, exam_context_id, under_subject_id,
                                       max_depth), limit, offset)
        return call(ctx, read)

    @mcp.tool()
    def get_weight_history(subject_id: int, limit: Optional[int] = None,
                           offset: Optional[int] = None) -> str:
        """The audit log of one subject's weight changes, newest first."""
        def read(db):
            if db.get_subject_node(subject_id) is None:
                raise NotFound(f"Subject {subject_id} not found")
            return page_of([
                {"id": w.id, "weight": w.weight_value,
                 "previous_weight": w.previous_weight,
                 "change_type": w.change_type, "edited_by": w.edited_by,
                 "reason": w.edited_reason, "date": w.edited_date,
                 "created_at": w.created_at}
                for w in db.get_weight_history(subject_id, limit=None)
            ], limit, offset)
        return call(ctx, read)

    @mcp.tool()
    def get_subject_relations(subject_id: int,
                              primary_parent_id: Optional[int] = None) -> str:
        """The related topics the student recorded for one subject, both
        directions, each with its type and the student's own reason.
        primary_parent_id only changes the order, never the set."""
        return call(ctx, lambda db: db.get_subject_relations(
            subject_id, primary_parent_id))

    @mcp.tool()
    def list_relation_types(exam_context_id: int, include_retired: bool = False,
                            limit: Optional[int] = None,
                            offset: Optional[int] = None) -> str:
        """The relation types of one exam (causes, treats, ...), each with
        the label read in the reverse direction."""
        return call(ctx, lambda db: page_of(db.get_relation_types(
            exam_context_id, include_retired=include_retired), limit, offset))

    @mcp.tool()
    def list_relation_rejections(kind: Optional[str] = None,
                                 source_entry_id: Optional[int] = None,
                                 limit: Optional[int] = None,
                                 offset: Optional[int] = None) -> str:
        """Pairs the student rejected when WIMI proposed them. kind
        not_related means never related; misread means only not in that
        entry (source_entry_id)."""
        return call(ctx, lambda db: page_of(db.list_relation_rejections(
            kind=kind, source_entry_id=source_entry_id), limit, offset))
