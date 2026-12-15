"""The self-assessment (#766), readable in full (#984 answer 9).

The owner's answer to question 9: every completed assessment, its scale
scores and its item answers are readable. An assessment still being taken
is not: it has no scores yet and its answers may still change, so the
answers tool refuses one and the summary says only that one is open.

Scores are the instruments' own: Need for Cognition on the paper's
nine-point scale (``nfc_total``), the three learning goal orientation
subscales (an adaptation, not independently validated), and the four
importance ratings. A subscale with no answers is null, not zero.
"""
from __future__ import annotations

from typing import Optional

from mcp_tools._common import NotFound, call
from mcp_tools._paging import page_of

SCORE_FIELDS = (
    "nfc_total", "lgo_learning", "lgo_prove", "lgo_avoid",
    "importance_exam", "importance_clinical", "importance_mastery",
    "importance_reflection",
)


def record_item(r) -> dict:
    return {
        "id": r.id,
        "instrument_version": r.instrument_version,
        "started_at": r.started_at,
        "completed_at": r.completed_at,
        "completion_time_ms": r.completion_time_ms,
        "attention_check_pass": r.attention_check_pass,
        "scores": {name: getattr(r, name) for name in SCORE_FIELDS},
    }


def summary(db) -> dict:
    latest = db.get_latest_scores()
    in_flight = db.get_in_flight_assessment()
    return {
        "latest": record_item(latest) if latest else None,
        "completed_count": len(db.get_assessment_history(limit=100_000)),
        "in_progress": in_flight is not None,
        "reassessment": db.get_reassessment_status(),
    }


def answers(db, assessment_id: int) -> list:
    from database.domains._assessment_scoring import load_fixture
    record = next((r for r in db.get_assessment_history(limit=100_000)
                   if r.id == assessment_id), None)
    if record is None:
        raise NotFound(
            f"Assessment {assessment_id} is not a completed assessment of "
            "this profile; only completed assessments are readable.")
    fixture = load_fixture(record.instrument_version)
    specs, sections = {}, {}
    for section in fixture.sections:
        for item in section.items:
            specs[item.item_code] = item
            sections[item.item_code] = section.name
    out = []
    for resp in db.get_assessment_responses(assessment_id):
        spec = specs.get(resp.item_code)
        row = {
            "item_code": resp.item_code,
            "answer": resp.raw_response,
            "answered_at": resp.answered_at,
            "response_time_ms": resp.response_time_ms,
        }
        if spec is not None:
            low, high = spec.scale.min, spec.scale.max
            row.update({
                "section": sections[resp.item_code],
                "subscale": spec.subscale,
                "prompt": spec.prompt,
                "reverse_scored": spec.reverse_scored,
                "scale": {"min": low, "max": high},
                "answer_label": (spec.scale.anchors[resp.raw_response - low]
                                 if low <= resp.raw_response <= high
                                 and len(spec.scale.anchors) == high - low + 1
                                 else None),
            })
        out.append(row)
    return out


def register(mcp, ctx) -> None:
    @mcp.tool()
    def get_assessment_summary() -> str:
        """The self-assessment: the latest completed scores, how many have
        been completed, whether one is being taken now, and when the next
        is due."""
        return call(ctx, summary)

    @mcp.tool()
    def get_assessment_history(limit: Optional[int] = None,
                               offset: Optional[int] = None) -> str:
        """Every completed self-assessment, newest first, with its scale
        scores (null where a subscale had no answers)."""
        return call(ctx, lambda db: page_of(
            [record_item(r) for r in db.get_assessment_history(limit=100_000)],
            limit, offset))

    @mcp.tool()
    def get_assessment_answers(assessment_id: int,
                               limit: Optional[int] = None,
                               offset: Optional[int] = None) -> str:
        """The item answers of one completed self-assessment, in the order
        given: each item's text, the answer and its label on the scale, and
        whether the item is reverse-scored."""
        return call(ctx, lambda db: page_of(answers(db, assessment_id),
                                            limit, offset))
