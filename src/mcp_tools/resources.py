"""Resources: four fixed reads a client can attach without a tool call
(#984 Wave 2). Each is the same read as the tool named in its
description, so the two can never disagree.
"""
from __future__ import annotations

from mcp_tools import exams as exams_area
from mcp_tools import profile as profile_area
from mcp_tools import subjects as subjects_area
from mcp_tools._common import BadArgument, call, error
from mcp_tools._paging import dump
from mcp_tools.context import ProfileUnavailable


def _exam_id(value: str) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        raise BadArgument(f"an exam id is a number, not {value!r}")


def register(mcp, ctx) -> None:
    @mcp.resource("wimi://profile", name="profile", mime_type="application/json",
                  description="The served profile and how it was chosen "
                              "(the same as the get_current_profile tool).")
    def profile_resource() -> str:
        try:
            return dump(profile_area.current_profile(ctx))
        except ProfileUnavailable as exc:
            return error(exc.code, str(exc))

    @mcp.resource("wimi://exams", name="exams", mime_type="application/json",
                  description="Every exam of the served profile (list_exams, "
                              "unpaged).")
    def exams_resource() -> str:
        return call(ctx, lambda db: {"exams": exams_area.exams(db)})

    @mcp.resource("wimi://exam/{exam_id}/subjects", name="exam-subjects",
                  mime_type="application/json",
                  description="One exam's subject tree with published weights "
                              "(get_subject_tree, every top-level subject).")
    def subjects_resource(exam_id: str) -> str:
        return call(ctx, lambda db: {"subjects": subjects_area.subject_tree(
            db, _exam_id(exam_id))})

    @mcp.resource("wimi://exam/{exam_id}/error-types", name="exam-error-types",
                  mime_type="application/json",
                  description="One exam's error types, listed or only carried "
                              "by its entries (list_error_types, unpaged).")
    def error_types_resource(exam_id: str) -> str:
        return call(ctx, lambda db: {"error_types": exams_area.error_types(
            db, _exam_id(exam_id))})
