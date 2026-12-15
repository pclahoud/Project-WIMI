"""``get_subject_analytics`` counts each entry once per branch (#973).

Owner's decision on #973 (option 1, 2026-11-12): use the Quick Analytics
card's calculation. Untagged systems join the ranking, and a subject's rolled-up
number is the count of distinct entries anywhere in its branch, so a system has
one number on the card and in the lists that read this method -- the analytics
dashboard's subject donut fallback and Patterns and insights.

Before #973 the method selected only subjects carrying a direct primary tag and
summed per child through ``_aggregate_hierarchy_counts``, which only rolls a
child into a parent already in that set. Three consequences, one test each:

* a system nobody tags never ranked;
* an untagged middle level stopped its subtopics reaching the system above;
* an entry on two topics of one system counted twice there.

Summing per child (option 2) is #983, kept for a future trial; it is not this.
"""
from __future__ import annotations

import tempfile
from datetime import date, timedelta
from pathlib import Path

import pytest

from database import MasterDatabase, UserDatabase


@pytest.fixture
def user_db():
    with tempfile.TemporaryDirectory() as tmpdir:
        master = MasterDatabase(data_dir=Path(tmpdir))
        user = master.create_user(
            username="s973", display_name="Subject 973", user_types=["student"]
        )
        db = UserDatabase(
            db_path=master.ensure_user_database(user.id),
            user_id=user.id,
            username=user.username,
        )
        db._ensure_phase2_schema()
        db._ensure_phase4_schema()
        try:
            yield db
        finally:
            db.close()
            master.close()


class World:
    """One exam; nodes by name; entries by the subjects they are tagged on."""

    def __init__(self, db, exam_name="Exam 973", days_ago=0):
        self.db = db
        self.exam_name = exam_name
        self.exam = db.create_exam_context(
            exam_name=exam_name, exam_description="#973"
        )
        self.session = db.create_review_session(
            exam_context_id=self.exam.id, total_questions=50,
            total_incorrect=50, session_name="s",
            date_encountered=date.today() - timedelta(days=days_ago),
        )
        self.ids = {}
        self._order = 0

    def node(self, name, parent=None):
        n = self.db.create_subject_node(
            exam_context=self.exam_name, name=name,
            level_type="Topic" if parent else "System",
            parent_id=self.ids[parent] if parent else None,
            sort_order=1,
        )
        self.ids[name] = n.id
        return n.id

    def entry(self, *subjects, mapping="primary"):
        self._order += 1
        cur = self.db.execute(
            "INSERT INTO question_entries "
            "(review_session_id, entry_order, user_answer, correct_answer, "
            " is_draft) VALUES (?, ?, 'a', 'b', 0)",
            (self.session.id, self._order),
        )
        eid = cur.lastrowid
        for name in subjects:
            self.db.execute(
                "INSERT INTO entry_subject_mappings "
                "(question_entry_id, subject_node_id, mapping_type) "
                "VALUES (?, ?, ?)",
                (eid, self.ids[name], mapping),
            )
        self.db.conn.commit()
        return eid

    def rows(self, **kwargs):
        return {
            r["subject_name"]: r
            for r in self.db.get_subject_analytics(
                self.exam.id, limit=50, **kwargs
            )
        }


def test_an_untagged_system_ranks_with_its_branch(user_db):
    """The issue's reproduction: Sys2 has no entry, A has 2 and B has 1."""
    w = World(user_db)
    w.node("Sys2")
    w.node("A", "Sys2")
    w.node("B", "Sys2")
    w.entry("A")
    w.entry("A")
    w.entry("B")

    ranked = user_db.get_subject_analytics(w.exam.id, limit=5)
    assert [(r["subject_name"], r["total_mistake_count"]) for r in ranked] == [
        ("Sys2", 3), ("A", 2), ("B", 1),
    ], ranked
    sys2 = ranked[0]
    assert sys2["mistake_count"] == 0, "nothing is tagged on Sys2 itself"
    assert sys2["percentage"] == 100.0


def test_one_entry_on_two_topics_counts_once_in_their_system(user_db):
    """Distinct per branch, the Quick Analytics card's rule (#709).

    E1 is tagged Hypertension AND Heart failure, E2 Hypertension, E3 Heart
    failure. Cardiovascular holds three entries, not four: summing per child
    (#983, not built) would give 4.
    """
    w = World(user_db)
    w.node("Cardiovascular")
    w.node("Hypertension", "Cardiovascular")
    w.node("Heart failure", "Cardiovascular")
    w.entry("Hypertension", "Heart failure")
    w.entry("Hypertension")
    w.entry("Heart failure")

    rows = w.rows()
    assert rows["Cardiovascular"]["total_mistake_count"] == 3, rows
    assert rows["Hypertension"]["total_mistake_count"] == 2
    assert rows["Heart failure"]["total_mistake_count"] == 2

    top = user_db.get_top_system_and_topic(w.exam.id)["top_system"]
    assert (top["subject_name"], top["entry_count"]) == ("Cardiovascular", 3), (
        "the card and the list must give one system one number"
    )


def test_an_untagged_middle_level_passes_counts_through(user_db):
    """Sys carries 1 entry; Mid carries none; Leaf, under Mid, carries 2.

    Before #973 Sys read 1: the rollup only moved a child into a parent
    already in the tagged set, and Mid was not, so Leaf's entries stopped
    there. Sys has an entry of its own here precisely so it appeared under
    the old rule too -- the number is what this test is about.
    """
    w = World(user_db)
    w.node("Sys")
    w.node("Mid", "Sys")
    w.node("Leaf", "Mid")
    w.entry("Sys")
    w.entry("Leaf")
    w.entry("Leaf")

    rows = w.rows()
    assert rows["Sys"]["total_mistake_count"] == 3, rows
    assert rows["Sys"]["mistake_count"] == 1
    assert rows["Mid"]["total_mistake_count"] == 2
    assert rows["Mid"]["mistake_count"] == 0


def test_secondary_tags_reach_nothing(user_db):
    """Counting stays primary-only (#13): a secondary tag ranks no system."""
    w = World(user_db)
    w.node("Sys")
    w.node("T", "Sys")
    w.entry("T", mapping="secondary")
    assert w.rows() == {}


def test_without_children_only_tagged_subjects_rank(user_db):
    """``include_children=False`` is the direct count, and no untagged row.

    Dictation's priming fallback reads it this way, because it wants the
    names a student actually tags (bridge_domains/stt.py).
    """
    w = World(user_db)
    w.node("Sys2")
    w.node("A", "Sys2")
    w.entry("A")
    w.entry("A")

    rows = w.rows(include_children=False)
    assert set(rows) == {"A"}
    assert rows["A"]["total_mistake_count"] == 2


def test_patterns_name_an_untagged_system_with_its_branch_count(user_db):
    """Patterns and insights reads this list, so an untagged system can rise.

    Every entry is this week, so the trend over Sys2's branch is up. The
    sentence quotes the branch count beside the branch percentage; it quoted
    the direct count, which for an untagged system is 0.
    """
    w = World(user_db)
    w.node("Sys2")
    w.node("A", "Sys2")
    w.node("B", "Sys2")
    w.entry("A")
    w.entry("A")
    w.entry("B")

    rising = [
        i for i in user_db.get_patterns_and_insights(w.exam.id)
        if i["type"] == "SUBJECT_INCREASE"
    ]
    titles = [i["title"] for i in rising]
    assert "Increasing mistakes in Sys2" in titles, titles
    sys2 = next(i for i in rising if i["title"].endswith("Sys2"))
    assert "(3 total, 100.0% of all mistakes)" in sys2["description"], (
        sys2["description"]
    )
