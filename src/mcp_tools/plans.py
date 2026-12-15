"""Goals and their plans (#984 Wave 2).

Goal progress is counted on read, never stored (#70), and a weekly goal
counts finished entries only, so each period also says how many drafts
remain (#12).
"""
from __future__ import annotations

from typing import Optional

from mcp_tools._common import BadArgument, NotFound, call
from mcp_tools._paging import page_of


def register(mcp, ctx) -> None:
    @mcp.tool()
    def get_goals(exam_context_id: Optional[int] = None,
                  limit: Optional[int] = None,
                  offset: Optional[int] = None) -> str:
        """Goals and this week's progress (finished entries; drafts_remaining
        says how many drafts this week are not counted yet)."""
        return call(ctx, lambda db: page_of(
            db.get_user_goals(exam_context_id), limit, offset))

    @mcp.tool()
    def get_goal_history(exam_context_id: Optional[int] = None, weeks: int = 8,
                         limit: Optional[int] = None,
                         offset: Optional[int] = None) -> str:
        """Past weeks of the weekly goal (1-52 weeks): the target the
        student had set that week and what was logged against it."""
        def read(db):
            if not 1 <= weeks <= 52:
                raise BadArgument("weeks must be between 1 and 52")
            return page_of(db.get_goal_history(exam_context_id, weeks=weeks),
                           limit, offset)
        return call(ctx, read)

    @mcp.tool()
    def get_goal_plan_summary(goal_id: int) -> str:
        """One goal against the calendar: this week's target and progress,
        and the planned sessions and questions still ahead this week."""
        def read(db):
            from database.exceptions import PlannedSessionError
            try:
                return db.get_goal_plan_summary(goal_id)
            except PlannedSessionError as exc:
                raise NotFound(str(exc)) from exc
        return call(ctx, read)
