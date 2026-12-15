"""Top system and Top topic on the dashboard (#709).

The owner chose option (c) on #709: show BOTH a top system and a top topic,
because "leaves are the focus of student's study". Before this the card read
``get_subject_analytics()[0]``, which ranks only subjects carrying a direct
primary tag and rolls a child up only into a parent that is itself tagged --
so a system nobody tags never ranked, and an untagged topic in between stopped
its subtopics reaching the system above it.

The first two tests are the issue's own reproductions. Each of the others pins
one rule ``get_top_system_and_topic`` states in its docstring.
"""
from __future__ import annotations

import tempfile
from datetime import date
from pathlib import Path

import pytest

from database import MasterDatabase, UserDatabase


@pytest.fixture
def user_db():
    with tempfile.TemporaryDirectory() as tmpdir:
        master = MasterDatabase(data_dir=Path(tmpdir))
        user = master.create_user(
            username="top709", display_name="Top 709", user_types=["student"]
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
    """A tiny builder: one exam, nodes by name, entries by subject."""

    def __init__(self, db, exam_name="Exam 709"):
        self.db = db
        self.exam_name = exam_name
        self.exam = db.create_exam_context(
            exam_name=exam_name, exam_description="#709"
        )
        self.session = db.create_review_session(
            exam_context_id=self.exam.id, total_questions=50,
            total_incorrect=50, session_name="s",
            date_encountered=date.today(),
        )
        self.ids = {}
        self._order = 0

    def node(self, name, parent=None, dimension_id=None):
        n = self.db.create_subject_node(
            exam_context=self.exam_name, name=name,
            level_type="Topic" if parent else "System",
            parent_id=self.ids[parent] if parent else None,
            sort_order=1, dimension_id=dimension_id,
        )
        self.ids[name] = n.id
        return n.id

    def entry(self, *subjects, ppid=None, mapping="primary", draft=0):
        """One entry tagged on every subject named (all with one mapping)."""
        self._order += 1
        cur = self.db.execute(
            "INSERT INTO question_entries "
            "(review_session_id, entry_order, user_answer, correct_answer, "
            " is_draft) VALUES (?, ?, 'a', 'b', ?)",
            (self.session.id, self._order, draft),
        )
        eid = cur.lastrowid
        for name in subjects:
            self.db.execute(
                "INSERT INTO entry_subject_mappings "
                "(question_entry_id, subject_node_id, mapping_type, "
                " primary_parent_id) VALUES (?, ?, ?, ?)",
                (eid, self.ids[name], mapping,
                 self.ids[ppid] if ppid else None),
            )
        self.db.conn.commit()
        return eid

    def tops(self):
        return self.db.get_top_system_and_topic(self.exam.id)


def _named(top):
    return None if top is None else (top["subject_name"], top["entry_count"])


def test_an_untagged_topic_does_not_break_the_chain(user_db):
    """#709 reproduction 1: Sys (1) > Top (none) > Sub (3).

    Before: ``[('Sub', 3, 3), ('Sys', 1, 1)]`` -- Sub's entries never reached
    Sys because Top, carrying none of its own, was not in the rollup set.
    """
    w = World(user_db)
    w.node("Sys")
    w.node("Top", parent="Sys")
    w.node("Sub", parent="Top")
    w.entry("Sys")
    for _ in range(3):
        w.entry("Sub")

    tops = w.tops()
    assert _named(tops["top_system"]) == ("Sys", 4)
    assert _named(tops["top_topic"]) == ("Sub", 3)


def test_a_system_nobody_tags_still_ranks(user_db):
    """#709 reproduction 2: Sys2 (none) over A (2) and B (1).

    Before: ``[('A', 2, 2), ('B', 1, 1)]`` -- Sys2 was not ranked at all.
    """
    w = World(user_db)
    w.node("Sys2")
    w.node("A", parent="Sys2")
    w.node("B", parent="Sys2")
    w.entry("A")
    w.entry("A")
    w.entry("B")

    tops = w.tops()
    assert _named(tops["top_system"]) == ("Sys2", 3)
    assert _named(tops["top_topic"]) == ("A", 2)


def test_a_branch_counts_an_entry_once(user_db):
    """One entry primary on two topics of one system counts once there."""
    w = World(user_db)
    w.node("Sys")
    w.node("A", parent="Sys")
    w.node("B", parent="Sys")
    w.node("Other")
    w.entry("A", "B")
    w.entry("Other")
    w.entry("Other")

    tops = w.tops()
    # Summed, Sys would read 2 and tie Other; distinct, it is 1.
    assert _named(tops["top_system"]) == ("Other", 2)


def test_secondary_tags_never_count(user_db):
    """Counting is primary-only (#13)."""
    w = World(user_db)
    w.node("Sys")
    w.node("A", parent="Sys")
    w.node("Busy")
    w.entry("A")
    for _ in range(3):
        w.entry("Busy", mapping="secondary")

    tops = w.tops()
    assert _named(tops["top_system"]) == ("Sys", 1)
    assert _named(tops["top_topic"]) == ("A", 1)


def test_a_pinned_parent_context_reaches_that_system_only(user_db):
    """§5.4, as _aggregate_hierarchy_counts applies it.

    ``htn`` sits under Cardio and Pregnancy. Two entries pinned to Cardio and
    one undisambiguated entry: Cardio reaches 3, Pregnancy only 1.
    """
    w = World(user_db)
    w.node("Cardio")
    w.node("Pregnancy")
    w.node("htn", parent="Cardio")
    user_db.add_edge(w.ids["Pregnancy"], w.ids["htn"], is_primary=False)
    w.entry("htn", ppid="Cardio")
    w.entry("htn", ppid="Cardio")
    w.entry("htn")

    tops = w.tops()
    assert _named(tops["top_system"]) == ("Cardio", 3)

    # And the undisambiguated entry does reach Pregnancy: pin the other
    # way and Pregnancy wins with 2 + 1.
    w.entry("htn", ppid="Pregnancy")
    w.entry("htn", ppid="Pregnancy")
    w.entry("htn", ppid="Pregnancy")
    assert _named(w.tops()["top_system"]) == ("Pregnancy", 4)


def test_drafts_count(user_db):
    """Drafts count everywhere but goals (#12)."""
    w = World(user_db)
    w.node("Sys")
    w.node("A", parent="Sys")
    w.entry("A", draft=1)

    tops = w.tops()
    assert _named(tops["top_system"]) == ("Sys", 1)
    assert _named(tops["top_topic"]) == ("A", 1)


def test_a_dimensioned_exam_reads_its_first_axis(user_db):
    """Both figures come from the exam's first active axis.

    Task's one root holds every entry, so ranked across axes it would beat
    every system by being coarse. It is not the first axis, so it is not
    ranked.
    """
    w = World(user_db)
    system_axis = user_db.create_dimension(w.exam.id, "System", 1)
    task_axis = user_db.create_dimension(w.exam.id, "Task", 2)
    w.node("Cardio", dimension_id=system_axis)
    w.node("htn", parent="Cardio", dimension_id=system_axis)
    w.node("Neuro", dimension_id=system_axis)
    w.node("migraine", parent="Neuro", dimension_id=system_axis)
    w.node("Diagnosis", dimension_id=task_axis)
    w.node("Next step", parent="Diagnosis", dimension_id=task_axis)
    w.entry("htn", "Next step")
    w.entry("htn", "Next step")
    w.entry("migraine", "Next step")

    tops = w.tops()
    assert _named(tops["top_system"]) == ("Cardio", 2)
    assert _named(tops["top_topic"]) == ("htn", 2)


def test_nothing_to_count_is_none(user_db):
    """No entries: both are None, which the card draws empty (#289)."""
    w = World(user_db)
    w.node("Sys")
    assert w.tops() == {"top_system": None, "top_topic": None}


def test_all_exams_pools_the_profile(user_db):
    """With no exam, every exam contributes its own tree."""
    one = World(user_db, "Exam one")
    one.node("Sys1")
    one.node("A", parent="Sys1")
    one.entry("A")
    two = World(user_db, "Exam two")
    two.node("Sys2")
    two.node("B", parent="Sys2")
    two.entry("B")
    two.entry("B")

    tops = user_db.get_top_system_and_topic(None)
    assert _named(tops["top_system"]) == ("Sys2", 2)
    assert _named(tops["top_topic"]) == ("B", 2)
