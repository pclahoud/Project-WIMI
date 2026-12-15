"""Exams, their axes, question banks and error types (#984 Wave 2).

Banks are read through the ``question_source_exams`` junction (#989): a
bank is one row, listed on any number of exams by id. Error types are one
library per profile with a per-exam list (#888); ``list_error_types``
reports both the types the exam lists and the types its entries still
carry after the exam stopped listing them (``listed: false``).
"""
from __future__ import annotations

from typing import Optional

from mcp_tools._common import call, require_exam
from mcp_tools._paging import page_of


def exam_item(e) -> dict:
    return {
        "id": e.id,
        "name": e.exam_name,
        "description": e.exam_description,
        "exam_date": e.exam_date,
        "is_active": e.is_active,
        "hierarchy_levels": e.default_hierarchy_levels,
    }


def exams(db) -> list:
    return [exam_item(e) for e in db.get_all_exam_contexts(active_only=False)]


def exam_detail(db, exam_context_id: int) -> dict:
    exam = require_exam(db, exam_context_id)
    dims = db.get_exam_dimensions(exam_context_id)
    return {
        **exam_item(exam),
        "notes": exam.notes,
        "color_hex": exam.color_hex,
        "length": db.get_exam_length(exam_context_id),
        "analytics_config": db.get_exam_analytics_config(exam_context_id),
        "uses_dimensions": db.exam_uses_dimensions(exam_context_id),
        "dimensions": dims,
        "levels": [
            {"name": lvl.level_name, "order": lvl.level_order,
             "is_required": lvl.is_required, "is_custom": lvl.is_custom_level}
            for lvl in db.get_hierarchy_levels(exam_context_id)
        ],
        "source_ids": [s.id for s in
                       db.get_question_sources(exam_context_id=exam_context_id)],
    }


def source_item(s) -> dict:
    return {
        "id": s.id,
        "name": s.source_name,
        "type": s.source_type,
        "url": s.url,
        "description": s.description,
        "total_questions": s.total_questions,
        "rating": s.user_rating,
        "is_active": s.is_active,
        "exam_ids": list(getattr(s, "exam_ids", None) or []),
    }


def error_types(db, exam_context_id: int) -> list:
    """Every type the exam lists, then every type its entries carry that
    it does not list, flattened, each with ``listed`` (#888, #898)."""
    require_exam(db, exam_context_id)
    out = []

    def walk(nodes, group):
        for node in nodes:
            if node.get("is_group"):
                walk(node.get("children") or [],
                     None if node.get("not_listed_group") else node.get("name"))
                continue
            out.append({
                "id": node["id"],
                "name": node["name"],
                "group": node.get("group_name") or group,
                "description": node.get("description"),
                "listed": bool(node.get("listed_on_exam")),
                "entries_on_this_exam": node.get("usage_count", 0),
            })
            walk(node.get("children") or [], group)

    walk(db.get_error_types_for_filter(exam_context_id), None)
    return out


def register(mcp, ctx) -> None:
    @mcp.tool()
    def list_exams(limit: Optional[int] = None, offset: Optional[int] = None) -> str:
        """List every exam of the served profile."""
        return call(ctx, lambda db: page_of(exams(db), limit, offset))

    @mcp.tool()
    def get_exam_detail(exam_context_id: int) -> str:
        """One exam in full: its length, analytics settings, dimensions
        (axes), hierarchy levels and the ids of the question banks listed
        on it."""
        return call(ctx, lambda db: exam_detail(db, exam_context_id))

    @mcp.tool()
    def get_dimensions(exam_context_id: int, limit: Optional[int] = None,
                       offset: Optional[int] = None) -> str:
        """The dimensions (axes) of a multi-dimensional exam."""
        return call(ctx, lambda db: page_of(
            db.get_exam_dimensions(exam_context_id), limit, offset))

    @mcp.tool()
    def check_dimensions_enabled(exam_context_id: int) -> str:
        """Whether an exam uses multi-dimensional analysis."""
        return call(ctx, lambda db: {
            "exam_context_id": exam_context_id,
            "uses_dimensions": db.exam_uses_dimensions(exam_context_id),
        })

    @mcp.tool()
    def list_sources(exam_context_id: Optional[int] = None,
                     exam_context: Optional[str] = None,
                     include_inactive: bool = False,
                     limit: Optional[int] = None,
                     offset: Optional[int] = None) -> str:
        """List question banks: every bank, or the banks listed on one exam
        (by id, or by name in exam_context). A bank is one row listed on any
        number of exams; exam_ids names them."""
        return call(ctx, lambda db: page_of([
            source_item(s) for s in db.get_question_sources(
                exam_context=exam_context, exam_context_id=exam_context_id,
                include_inactive=include_inactive)
        ], limit, offset))

    @mcp.tool()
    def list_error_types(exam_context_id: int, limit: Optional[int] = None,
                         offset: Optional[int] = None) -> str:
        """The error types of one exam. listed: true is a type the exam
        offers for new entries; listed: false is a type the exam no longer
        lists that some of its entries still carry (they keep it).
        entries_on_this_exam counts this exam's entries carrying each."""
        return call(ctx, lambda db: page_of(
            error_types(db, exam_context_id), limit, offset))
