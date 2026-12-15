"""Analytics (#984 Wave 2).

Every number here is a count of mistakes, with one exception. Older
(``typed``) sessions record only the questions a student got wrong; since
#831 a new (``logged``) session records every question, right or wrong.
Mistake views count mistakes unless ``include_correct`` asks for both.

**The exception is ``get_weight_analysis``'s ``points_lost``** (#831 Wave 3,
owner 2026-11-17): the weight card's *Points lost* view, built from logged
sessions only, with each subject's estimated proportion right (``p_hat``,
shrunk toward the exam-wide ``prior``) and the exam points it is likely
losing as a band. It is the one place a proportion right appears, and its
keys avoid the words "accuracy" and "efficiency" so the guards on every
other reply stay meaningful (``test_mcp_server_wave2.py``). This retires the
"no accuracy anywhere" rule that stood here while #831 was parked.

The efficiency score was retired by #146 (owner, 2026-11-17) and no
payload carries it any more; ``_common.strip_efficiency`` still removes any
key naming it, at any depth, so no reply here can bring it back. What
replaced it on the weight card, ``weight_statement`` (a few sentences about
where the mistakes sit against the exam's weights, with the figures behind
them), is passed through by ``get_weight_analysis``.

Drafts count everywhere in analytics (#12); counting is primary-only and
finding is all tags (#13).
"""
from __future__ import annotations

from typing import List, Optional

from mcp_tools._common import BadArgument, call, require_exam, strip_efficiency
from mcp_tools._paging import page_of

PERFORMANCE_PERIODS = ("daily", "weekly", "monthly")


def weight_analysis(db, exam_context_id, dimension_id=None, level_type=None,
                    limit=None, offset=None, session_kind=None,
                    include_correct=False) -> dict:
    """The weight card's comparison and its statement (#146), with the
    subjects paged, and its Points lost view (#831 Wave 3) with its rows
    paged by the same limit and offset. The quadrants name subject ids
    rather than repeating every subject a second time."""
    require_exam(db, exam_context_id)
    result = strip_efficiency(db.get_subject_exam_weight_analysis(
        exam_context_id, dimension_id=dimension_id, level_type=level_type,
        session_kind=kind_filter(session_kind),
        include_correct=bool(include_correct)))
    quadrants = {
        name: [s["subject_id"] for s in subjects]
        for name, subjects in (result.pop("quadrant_analysis", None) or {}).items()
    }
    subjects = result.pop("subjects", [])
    points_lost = dict(result.pop("points_lost", None) or {})
    points_lost["rows"] = page_of(points_lost.get("rows", []), limit, offset)
    points_lost["unranked"] = page_of(points_lost.get("unranked", []), limit, offset)
    # Always both states, from logged sessions only; include_correct does
    # not reach it.
    points_lost["counts"] = "logged answers, right and wrong"
    return strip_efficiency({
        **result,
        "quadrants": quadrants,
        "subjects": page_of(subjects, limit, offset),
        "counts": "entries" if include_correct else "mistakes",
        "points_lost": points_lost,
    })


#: The analytics dashboard's Session kind filter (#998). "all" is the
#: unfiltered figure exactly; "unspecified" is sessions with no kind.
SESSION_KIND_FILTERS = ("all", "practice", "practice_exam", "unspecified")


def kind_filter(session_kind):
    if session_kind in (None, "all"):
        return None
    if session_kind not in SESSION_KIND_FILTERS:
        raise BadArgument("session_kind must be one of "
                          + ", ".join(SESSION_KIND_FILTERS))
    return session_kind


def register(mcp, ctx) -> None:
    @mcp.tool()
    def get_analytics_overview(exam_context_id: Optional[int] = None,
                               session_kind: str = "all",
                               include_correct: bool = False) -> str:
        """High-level analytics: total entries, drafts, sessions, this week
        against last. session_kind: all (default), practice, practice_exam
        or unspecified counts only entries from sessions of that kind.
        It counts mistakes; include_correct adds questions logged as
        answered correctly."""
        return call(ctx, lambda db: db.get_analytics_overview(
            exam_context_id, session_kind=kind_filter(session_kind),
            include_correct=bool(include_correct)))

    @mcp.tool()
    def get_subject_analytics(exam_context_id: Optional[int] = None,
                              session_kind: str = "all",
                              limit: Optional[int] = None,
                              offset: Optional[int] = None,
                              include_correct: bool = False) -> str:
        """Mistake counts by subject, most mistakes first. session_kind:
        all (default), practice, practice_exam or unspecified counts only
        entries from sessions of that kind. It counts mistakes;
        include_correct adds questions logged as answered correctly."""
        return call(ctx, lambda db: page_of(
            db.get_subject_analytics(exam_context_id, limit=100_000,
                                     session_kind=kind_filter(session_kind),
                                     include_correct=bool(include_correct)),
            limit, offset))

    @mcp.tool()
    def get_tag_analytics(exam_context_id: Optional[int] = None,
                          session_kind: str = "all",
                          include_correct: bool = False) -> str:
        """Mistake type distribution by error type. session_kind: all
        (default), practice, practice_exam or unspecified counts only
        entries from sessions of that kind. It counts mistakes;
        include_correct adds questions logged as answered correctly."""
        return call(ctx, lambda db: db.get_tag_analytics(
            exam_context_id, session_kind=kind_filter(session_kind),
            include_correct=bool(include_correct)))

    @mcp.tool()
    def get_study_streak(exam_context_id: Optional[int] = None) -> str:
        """Study streak information."""
        return call(ctx, lambda db: db.get_study_streak(exam_context_id))

    @mcp.tool()
    def get_subject_deep_dive(subject_id: int,
                              exam_context_id: Optional[int] = None,
                              primary_parent_id: Optional[int] = None,
                              include_correct: bool = False) -> str:
        """Everything the subject deep dive page shows for one subject: its
        mistakes (every entry tagged on it or routing into it), weekly
        timeline, error types, recent entries with their reflections and
        the notes tagged with it. primary_parent_id narrows to one parent's
        chain. It counts mistakes; include_correct adds questions logged as
        answered correctly."""
        return call(ctx, lambda db: strip_efficiency(db.get_subject_deep_dive(
            subject_id, exam_context_id, primary_parent_id,
            include_correct=bool(include_correct))))

    @mcp.tool()
    def get_weight_analysis(exam_context_id: int,
                            dimension_id: Optional[int] = None,
                            level_type: Optional[str] = None,
                            session_kind: str = "all",
                            limit: Optional[int] = None,
                            offset: Optional[int] = None,
                            include_correct: bool = False) -> str:
        """The weight card's two views.

        By mistakes: each subject's share of the exam's mistakes against its
        published weight, and the quadrant it falls in (priority,
        well_maintained, reduce_focus, low_priority). A share says something
        about how a student is doing only when practice is spread evenly.
        weight_statement is the card's few sentences about where the
        mistakes sit against the weights (#146). include_correct adds
        questions logged as answered correctly to the shares (counts then
        reads "entries").

        points_lost: subjects ranked by the exam points the student is
        likely losing, from new (logged) sessions only, right and wrong
        answers alike. Each row has attempts, correct, p_hat (the estimated
        proportion right, shrunk toward prior.p0 as if 20 more questions had
        gone at that rate), the published band (low, high) and the band
        lost (lost_low, lost_high; ranked by lost_mid), with status ranked,
        few_questions (under 5 attempts) or not_practiced. unranked lists
        practiced subjects with no published weight. unknowns (at most 3,
        not paged) are the heaviest weighted subjects with too few questions
        to judge, not_practiced or few_questions, ordered by weight band:
        where to practice next. basis says how many
        questions and sessions it rests on. Rows overlap (a parent includes
        its children), so never add them up, and never rescale a weight.

        subjects, points_lost.rows and points_lost.unranked are paged by
        limit and offset; quadrants names subject ids. session_kind: all
        (default), practice, practice_exam or unspecified counts only
        entries from sessions of that kind, in both views."""
        return call(ctx, lambda db: weight_analysis(
            db, exam_context_id, dimension_id, level_type, limit, offset,
            session_kind, include_correct))

    @mcp.tool()
    def get_study_recommendations(exam_context_id: int,
                                  dimension_a_id: Optional[int] = None,
                                  dimension_b_id: Optional[int] = None,
                                  level_type_a: Optional[str] = None,
                                  level_type_b: Optional[str] = None,
                                  limit: Optional[int] = None,
                                  offset: Optional[int] = None,
                                  include_correct: bool = False) -> str:
        """The cross-dimension heatmap's cells ranked for study (needs an
        exam with at least two dimensions; empty otherwise). A level not
        named is the dimension's top level. It counts mistakes;
        include_correct adds questions logged as answered correctly."""
        def read(db):
            require_exam(db, exam_context_id)
            rows = db.get_weighted_study_recommendations(
                # The whole ranking, paged here: limit=100 capped total at
                # 100 and made every cell ranked below it unreachable.
                exam_context_id, limit=100_000,
                dimension_a_id=dimension_a_id, dimension_b_id=dimension_b_id,
                level_type_a=level_type_a, level_type_b=level_type_b,
                include_correct=bool(include_correct))
            return strip_efficiency(page_of(rows, limit, offset))
        return call(ctx, read)

    @mcp.tool()
    def get_activity_heatmap(exam_context_id: Optional[int] = None,
                             weeks: int = 16) -> str:
        """Entries logged per local day over the last weeks (1-52)."""
        def read(db):
            if not 1 <= weeks <= 52:
                raise BadArgument("weeks must be between 1 and 52")
            return db.get_activity_heatmap(exam_context_id, weeks=weeks)
        return call(ctx, read)

    @mcp.tool()
    def get_difficulty_time_quadrants(exam_context_id: int,
                                      subject_id: Optional[int] = None,
                                      primary_parent_id: Optional[int] = None,
                                      tag_ids: Optional[List[int]] = None,
                                      untagged: bool = False,
                                      match: str = "any",
                                      include_correct: bool = False) -> str:
        """The Difficulty and Time Spent card: mistakes placed hard or easy
        by the student's difficulty rating and fast or slow against the
        exam's median time, with the error types in each. Counting is the
        deep dive's rule when subject_id is given. It counts mistakes;
        include_correct adds questions logged as answered correctly. The
        median is always over mistakes."""
        def read(db):
            if match not in ("any", "all"):
                raise BadArgument("match must be any or all")
            return db.get_difficulty_time_quadrants(
                exam_context_id, subject_id=subject_id,
                primary_parent_id=primary_parent_id, tag_ids=tag_ids or None,
                untagged=untagged, match=match,
                include_correct=bool(include_correct))
        return call(ctx, read)

    @mcp.tool()
    def get_source_comparison(exam_context_id: Optional[int] = None,
                              months: int = 6,
                              include_correct: bool = False) -> str:
        """Mistakes by question bank: each bank's share of the entries, its
        average difficulty and top subject, and a monthly timeline. It
        counts mistakes; include_correct adds questions logged as answered
        correctly."""
        def read(db):
            if not 1 <= months <= 24:
                raise BadArgument("months must be between 1 and 24")
            return db.get_source_comparison(exam_context_id, months=months,
                                            include_correct=bool(include_correct))
        return call(ctx, read)

    @mcp.tool()
    def get_performance_over_time(exam_context_id: Optional[int] = None,
                                  period: str = "weekly", weeks: int = 12,
                                  limit: Optional[int] = None,
                                  offset: Optional[int] = None) -> str:
        """Entries logged, average difficulty and active days per day, week or
        month over the last weeks (1-104)."""
        def read(db):
            if period not in PERFORMANCE_PERIODS:
                raise BadArgument("period must be daily, weekly or monthly")
            if not 1 <= weeks <= 104:
                raise BadArgument("weeks must be between 1 and 104")
            return page_of(db.get_performance_over_time(
                exam_context_id, period=period, weeks=weeks), limit, offset)
        return call(ctx, read)
