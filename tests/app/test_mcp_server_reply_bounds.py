"""#984 Wave 2 review: every reply is bounded and every page is reachable.

Three ways the reply rules failed on PR #999, each pinned here against a
profile built to trip it:

* a page nested inside a reply (``get_weight_analysis``'s ``subjects``)
  was shortened by the reply cap without moving its ``next_offset``, so
  following ``next_offset`` skipped the dropped subjects for good;
* a reply that is a page skipped the cap and the text cut entirely, so a
  bank's description or a plan's notes went out whole, and one top-level
  subject of a real outline sent 102 KB from ``get_subject_weights``;
* the weight tree had no way to read a large subtree under the cap.
"""
from __future__ import annotations

import json
from datetime import date

import pytest

from database import MasterDatabase, UserDatabase
from mcp_server import build_server
from mcp_tools import _common, _paging
from mcp_tools.context import stdio_context

from tests.app._mcp_seed import call_text, seed_profile

pytestmark = pytest.mark.unit

LONG = 60_000


def _server(data):
    return build_server(stdio_context(data, dev_tools=True))


def _reply(server, name, args=None):
    text = call_text(server, name, args)
    assert len(text.encode("utf-8")) <= _paging.MAX_REPLY_BYTES, (name, len(text))
    return json.loads(text)


@pytest.fixture(scope="module")
def wide(tmp_path_factory):
    """150 top-level subjects, each with entries, and a bank and a plan
    whose text is far past the cut."""
    data = tmp_path_factory.mktemp("bounds") / "data"
    master = MasterDatabase(data_dir=data, error_logger=None)
    b = seed_profile(master, "wanda")
    db = UserDatabase(b.db_path, b.user_id, "wanda", device_id=master.get_device_id())
    try:
        ids = [db.create_subject_node(
            exam_context=b.exam_name, level_type="System",
            name=f"Subject number {i:03d} with a fairly long descriptive name",
            exam_weight_low=1, exam_weight_high=3).id for i in range(150)]
        with db.transaction():
            for i, sid in enumerate(ids):
                for k in range(i % 4 + 1):
                    db.create_question_entry(
                        review_session_id=b.session_id, question_id=f"W{i}-{k}",
                        user_answer="A", correct_answer="B",
                        perceived_difficulty=3, primary_subject_ids=[sid])
        db.create_question_source("Big bank", description="d" * LONG,
                                  exam_ids=[b.exam_id])
        db.create_planned_session(date.today(), exam_context_id=b.exam_id,
                                  title="Long plan", notes="n" * LONG)
    finally:
        db.close()
        master.close()
    return {"server": _server(data), "base": b, "subject_ids": set(ids)}


def test_following_next_offset_reaches_every_weighted_subject(wide):
    b = wide["base"]
    seen, offset, pages = [], 0, 0
    while offset is not None:
        reply = _reply(wide["server"], "get_weight_analysis", {
            "exam_context_id": b.exam_id, "limit": 100, "offset": offset})
        page = reply["subjects"]
        assert page["offset"] == offset
        seen += [s["subject_id"] for s in page["items"]]
        if page["next_offset"] is not None:
            assert page["next_offset"] == offset + len(page["items"])
        offset, pages = page["next_offset"], pages + 1
        assert pages < 20
    assert pages > 1, "the probe never paged, so it proves nothing"
    assert len(seen) == len(set(seen))
    assert wide["subject_ids"] <= set(seen)
    assert len(seen) == page["total"]


@pytest.mark.parametrize("name,args,field", [
    ("list_sources", {}, "description"),
    ("list_planned_sessions", None, "notes"),
])
def test_a_page_cuts_long_text_and_says_so(wide, name, args, field):
    if args is None:
        today = date.today().isoformat()
        args = {"start": today, "end": today}
    items = _reply(wide["server"], name, args)["items"]
    long = [i for i in items if i.get("full_length", {}).get(field) == LONG]
    assert long, items
    assert len(long[0][field]) == _paging.MAX_TEXT_CHARS


def test_a_nested_page_shortened_by_the_cap_moves_its_next_offset():
    big = [{"name": "x" * 1_000} for _ in range(80)]
    # The page fits on its own; the five siblings push the reply over.
    siblings = {f"field_{i}": "y" * 1_900 for i in range(5)}
    reply = _common.fit({**siblings, "page": _paging.page_of(big, 100, 0)})
    page = reply["page"]
    assert _paging.reply_bytes(reply) <= _paging.MAX_REPLY_BYTES
    assert page["truncated"] is True
    assert page["next_offset"] == len(page["items"]) < 80
    assert "omitted" not in reply


def test_a_page_of_one_oversized_item_is_cut_inside_the_item():
    item = {"name": "root", "children": [{"name": "c" * 1_000} for _ in range(80)]}
    reply = _common.fit(_paging.page_of([item], 25, 0))
    assert _paging.reply_bytes(reply) <= _paging.MAX_REPLY_BYTES
    assert len(reply["items"]) == 1
    root = reply["items"][0]
    assert root["omitted"]["children"]["total"] == 80
    assert root["omitted"]["children"]["shown"] == len(root["children"]) < 80


# -- The synthetic outline: one root nests ~89 KB ---------------------------------

@pytest.fixture(scope="module")
def outline(tmp_path_factory):
    from wimi_test.db.seeders import seed_exam_outline
    data = tmp_path_factory.mktemp("outline") / "data"
    master = MasterDatabase(data_dir=data, error_logger=None)
    b = seed_profile(master, "otto")
    db = UserDatabase(b.db_path, b.user_id, "otto", device_id=master.get_device_id())
    try:
        seed_exam_outline(db)
        exam_id = max(e.id for e in db.get_all_exam_contexts())
    finally:
        db.close()
        master.close()
    return {"server": _server(data), "exam_id": exam_id}


@pytest.mark.parametrize("name", ["get_subject_weights", "get_subject_tree"])
def test_the_outline_stays_under_the_cap(outline, name):
    reply = _reply(outline["server"], name, {"exam_context_id": outline["exam_id"]})
    assert reply["total"] == 21


def test_the_weight_tree_reads_a_level_at_a_time(outline):
    server, exam_id = outline["server"], outline["exam_id"]
    top = _reply(server, "get_subject_weights",
                 {"exam_context_id": exam_id, "max_depth": 1, "limit": 100})
    assert top["total"] == 21 and len(top["items"]) == 21
    assert top["truncated"] is False
    assert all("children" not in n for n in top["items"])
    biggest = max(top["items"], key=lambda n: n.get("child_count", 0))
    under = _reply(server, "get_subject_weights", {
        "exam_context_id": exam_id, "under_subject_id": biggest["id"],
        "max_depth": 1, "limit": 100})
    assert under["total"] == biggest["child_count"]
    assert _reply(server, "get_subject_weights", {
        "exam_context_id": exam_id, "under_subject_id": 10 ** 9})["code"] == "not_found"


def test_the_study_ranking_is_read_whole_before_it_is_paged(wide, monkeypatch):
    """A cut ranking paged as if whole reports total 100 and hides every
    cell ranked below it."""
    from database import UserDatabase as UDB
    asked = {}

    def ranking(self, exam_context_id, limit=10, **kwargs):
        asked["limit"] = limit
        return [{"combination": f"cell {i}", "count": 1}
                for i in range(min(limit, 150))]

    monkeypatch.setattr(UDB, "get_weighted_study_recommendations", ranking)
    reply = _reply(wide["server"], "get_study_recommendations", {
        "exam_context_id": wide["base"].exam_id, "limit": 100, "offset": 100})
    assert reply["total"] == 150 and len(reply["items"]) == 50, asked
