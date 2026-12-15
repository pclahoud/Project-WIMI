"""#1159 Wave 4: an assistant re-levels subjects, adds levels and removes a
level (owner's decision 5), and a new subject's unlisted level joins the
list (owner's answer 1 on comment 15411).

Each operation goes through the writer the student's own pages use:
``set_subject_levels``, ``sync_hierarchy_levels`` and
``remove_hierarchy_level``. A removal asks first, and when subjects use the
level the student chooses where they go (decision 6).
"""
from __future__ import annotations

import pytest

from database import UserDatabase
from database.exceptions import ProposalError
from database.proposal_ops_content import register_all

from tests.database._content_proposals import seed

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def ops():
    register_all()


@pytest.fixture
def db(tmp_path):
    database = UserDatabase(tmp_path / "p.db", 1, "pat")
    yield database
    database.close()


@pytest.fixture
def s(db):
    return seed(db)


def _names(db, exam_id):
    return [lvl.level_name for lvl in db.get_hierarchy_levels(exam_id)]


def _orders(db, exam_id):
    return [lvl.level_order for lvl in db.get_hierarchy_levels(exam_id)]


def _level(db, sid):
    return db.fetchone("SELECT level_type FROM subject_nodes WHERE id = ?", (sid,))["level_type"]


def _marks(db, proposal_id):
    return [(r["target_kind"], r["target_id"], r["field"]) for r in db.fetchall(
        "SELECT target_kind, target_id, field FROM assistant_marks WHERE proposal_id = ?"
        " ORDER BY id", (proposal_id,))]


def _ids(db, exam_id):
    return {lvl.level_name: lvl.id for lvl in db.get_hierarchy_levels(exam_id)}


# -- subject.set_level ----------------------------------------------------------

def test_set_level_applies_at_once_marks_and_normalises_the_spelling(db, s):
    filed = db.create_proposal("subject.set_level", {"changes": [
        {"subject_id": s["chf"].id, "level_type": "subtopic"}]})
    assert db.apply_direct(filed["proposal_id"])["status"] == "applied"
    assert _level(db, s["chf"].id) == "Subtopic"
    assert _marks(db, filed["proposal_id"]) == [("subject", s["chf"].id, "level_type")]
    card = db._describe(db._proposal_row(filed["proposal_id"]))
    assert card["sentence"] == "Change the level of 1 subject."


def test_set_level_refuses_an_unlisted_level_and_a_no_op(db, s):
    with pytest.raises(ProposalError, match="not a level in the list"):
        db.create_proposal("subject.set_level", {"changes": [
            {"subject_id": s["chf"].id, "level_type": "Detail"}]})
    with pytest.raises(ProposalError, match="already at"):
        db.create_proposal("subject.set_level", {"changes": [
            {"subject_id": s["chf"].id, "level_type": "Topic"}]})


def test_set_level_undo_puts_back_an_unlisted_old_level(db, s):
    """Mutation check: drop require_listed=False from the inverse and the
    undo raises, because "Detail" is not in the list."""
    db.execute("UPDATE subject_nodes SET level_type = 'Detail' WHERE id = ?", (s["chf"].id,))
    filed = db.create_proposal("subject.set_level", {"changes": [
        {"subject_id": s["chf"].id, "level_type": "Subtopic"}]})
    db.apply_direct(filed["proposal_id"])
    assert _level(db, s["chf"].id) == "Subtopic"
    db.undo_assistant_proposal(filed["proposal_id"])
    assert _level(db, s["chf"].id) == "Detail"


def test_set_level_goes_stale_when_the_list_changes(db, s):
    filed = db.create_proposal("subject.set_level", {"changes": [
        {"subject_id": s["chf"].id, "level_type": "Subtopic"}]})
    db.sync_hierarchy_levels(s["exam"].id, [{"id": i, "name": n} for n, i in
                                           _ids(db, s["exam"].id).items()]
                             + [{"id": None, "name": "Detail"}])
    assert db.apply_direct(filed["proposal_id"])["status"] == "stale"
    assert _level(db, s["chf"].id) == "Topic"


# -- levels.add -----------------------------------------------------------------

def test_add_inserts_after_before_and_at_the_end(db, s):
    exam = s["exam"].id
    before = _ids(db, exam)
    filed = db.create_proposal("levels.add", {"exam_context_id": exam, "levels": [
        {"name": "Category", "after": "System"},
        {"name": "Subcategory", "after": "category"},
        {"name": "Domain", "before": "System"},
        {"name": "Detail"}]})
    assert db.apply_direct(filed["proposal_id"])["status"] == "applied"
    assert _names(db, exam) == ["Domain", "System", "Category", "Subcategory", "Topic",
                                "Subtopic", "Detail"]
    assert _orders(db, exam) == [1, 2, 3, 4, 5, 6, 7]
    after = _ids(db, exam)
    # Existing levels keep their rows (decision 4: nothing moves or is rebuilt).
    assert all(after[n] == i for n, i in before.items())
    marks = _marks(db, filed["proposal_id"])
    assert ("exam", exam, "levels") in marks
    assert {t for k, t, _ in marks if k == "hierarchy_level"} == {
        after["Category"], after["Subcategory"], after["Domain"], after["Detail"]}


def test_add_card_names_the_level_whose_next_level_changes(db, s):
    filed = db.create_proposal("levels.add", {"exam_context_id": s["exam"].id,
                                              "levels": [{"name": "Category", "after": "System"}]})
    fields = {f["key"]: f["value"] for f in db._describe(
        db._proposal_row(filed["proposal_id"]))["fields"]}
    assert fields["list"] == "System → Category (new) → Topic → Subtopic"
    assert fields["deeper"] == "System: Category"


@pytest.mark.parametrize("levels, sentence", [
    ([{"name": "topic"}], "already has a level"),
    ([{"name": "A"}, {"name": "a"}], "already has a level"),
    ([{"name": "A", "after": "Nowhere"}], "has nowhere to go"),
    ([{"name": "A", "after": "System", "before": "Topic"}], "not both"),
    ([{"name": "x" * 51}], "at most 50"),
])
def test_add_refuses(db, s, levels, sentence):
    with pytest.raises(ProposalError, match=sentence):
        db.create_proposal("levels.add", {"exam_context_id": s["exam"].id, "levels": levels})


def test_add_undo_removes_the_level_and_is_refused_once_a_subject_uses_it(db, s):
    """Mutation check: leave the added levels' subject counts out of
    applied_state and the second undo removes a level a subject is at
    (remove_hierarchy_level then refuses, so the undo fails loudly)."""
    exam = s["exam"].id
    filed = db.create_proposal("levels.add", {"exam_context_id": exam,
                                              "levels": [{"name": "Detail"}]})
    db.apply_direct(filed["proposal_id"])
    db.undo_assistant_proposal(filed["proposal_id"])
    assert _names(db, exam) == ["System", "Topic", "Subtopic"]

    again = db.create_proposal("levels.add", {"exam_context_id": exam,
                                              "levels": [{"name": "Detail"}]})
    db.apply_direct(again["proposal_id"])
    db.set_subject_levels([{"subject_id": s["chf"].id, "level_type": "Detail"}])
    assert db._can_undo(again["proposal_id"]) is False
    with pytest.raises(ProposalError, match="Nothing was undone"):
        db.undo_assistant_proposal(again["proposal_id"])
    assert "Detail" in _names(db, exam)


# -- levels.remove --------------------------------------------------------------

def _remove(db, s, level="Topic", **extra):
    return db.create_proposal("levels.remove", {"exam_context_id": s["exam"].id,
                                                "level": level, **extra})


def test_remove_asks_first_and_changes_nothing(db, s):
    filed = _remove(db, s)
    assert db.apply_direct(filed["proposal_id"]) ["status"] == "asks_first"
    assert _names(db, s["exam"].id) == ["System", "Topic", "Subtopic"]
    assert _level(db, s["chf"].id) == "Topic"


def test_remove_ready_refuses_an_empty_choice_while_subjects_use_the_level(db, s):
    """Mutation check: make ready return early and the Accept with no
    choice removes the level (remove_hierarchy_level then refuses inside
    the apply, so the proposal fails instead of staying pending)."""
    filed = _remove(db, s)
    with pytest.raises(ProposalError, match="Choose which level its 2 subjects move to"):
        db.apply_proposals([filed["proposal_id"]], surface="asked")
    assert db._proposal_row(filed["proposal_id"])["status"] == "pending"


def test_remove_needs_no_choice_when_no_subject_uses_the_level(db, s):
    filed = _remove(db, s, level="Subtopic")
    keys = [f["key"] for f in db._describe(db._proposal_row(filed["proposal_id"]))["fields"]]
    assert "move_to" not in keys
    db.apply_proposals([filed["proposal_id"]], surface="asked")
    assert _names(db, s["exam"].id) == ["System", "Topic"]


def test_the_suggestion_is_shown_and_not_chosen(db, s):
    """Mutation check: ship move_to's value as the suggestion and this
    fails (decision 6: the student chooses)."""
    filed = _remove(db, s, suggest_move_to="subtopic")
    fields = {f["key"]: f for f in db._describe(db._proposal_row(filed["proposal_id"]))["fields"]}
    assert fields["move_to"]["value"] == ""
    assert fields["move_to"]["editable"] is True and fields["move_to"]["kind"] == "choice"
    assert [o["value"] for o in fields["move_to"]["options"]] == ["", "System", "Subtopic"]
    assert fields["suggest_move_to"]["value"] == "Subtopic"
    assert fields["suggest_move_to"]["editable"] is False


def _archive_one(db, s):
    """A third Topic, archived, so a removal moves it too."""
    old = db.create_subject_node(exam_context=s["exam"].exam_name, name="Old",
                                 level_type="Topic", parent_id=s["cardio"].id)
    db.delete_subject_subtree(old.id)
    return old.id


def test_accept_with_the_choice_moves_the_subjects_archived_included(db, s):
    old = _archive_one(db, s)
    filed = _remove(db, s)
    db.apply_proposals([filed["proposal_id"]], edits={filed["proposal_id"]: {
        "move_to": "subtopic"}}, surface="asked")
    assert _names(db, s["exam"].id) == ["System", "Subtopic"]
    assert _orders(db, s["exam"].id) == [1, 2]
    for sid in (s["htn"].id, s["chf"].id, old):
        assert _level(db, sid) == "Subtopic"
    marks = _marks(db, filed["proposal_id"])
    assert ("exam", s["exam"].id, "levels") in marks
    assert ("subject", s["chf"].id, "level_type") in marks
    assert ("subject", old, "level_type") not in marks  # archived: nothing to draw it on


def test_the_only_level_cannot_be_removed(db, s):
    other = db.create_exam_context(exam_name="Solo", exam_description="",
                                   hierarchy_levels=["System"])
    with pytest.raises(ProposalError, match="only level"):
        db.create_proposal("levels.remove", {"exam_context_id": other.id, "level": "System"})


def test_remove_refuses_moving_to_itself_or_to_no_level(db, s):
    with pytest.raises(ProposalError, match="not another level"):
        _remove(db, s, suggest_move_to="Topic")
    with pytest.raises(ProposalError, match="not another level"):
        _remove(db, s, suggest_move_to="Nowhere")


def test_remove_undo_puts_the_level_back_with_its_flags_and_only_the_moved_subjects(db, s):
    """Mutation check: restore by name (every subject now at "Subtopic"
    back to "Topic") and the subject moved there later is caught too."""
    exam = s["exam"].id
    old = _archive_one(db, s)
    db.execute("UPDATE hierarchy_level_definitions SET is_required = 1,"
               " display_name_template = 'T: {name}' WHERE exam_context_id = ?"
               " AND level_name = 'Topic'", (exam,))
    later = db.create_subject_node(exam_context=s["exam"].exam_name, name="Later",
                                   level_type="Subtopic", parent_id=s["chf"].id)
    filed = _remove(db, s)
    db.apply_proposals([filed["proposal_id"]], edits={filed["proposal_id"]: {
        "move_to": "Subtopic"}}, surface="asked")
    db.undo_assistant_proposal(filed["proposal_id"])
    levels = db.get_hierarchy_levels(exam)
    assert [lvl.level_name for lvl in levels] == ["System", "Topic", "Subtopic"]
    topic = levels[1]
    assert (bool(topic.is_required), topic.display_name_template) == (True, "T: {name}")
    for sid in (s["htn"].id, s["chf"].id, old):
        assert _level(db, sid) == "Topic"
    assert _level(db, later.id) == "Subtopic"


def test_remove_undo_is_refused_after_the_student_relevels_a_moved_subject(db, s):
    filed = _remove(db, s)
    db.apply_proposals([filed["proposal_id"]], edits={filed["proposal_id"]: {
        "move_to": "Subtopic"}}, surface="asked")
    db.set_subject_levels([{"subject_id": s["chf"].id, "level_type": "System"}])
    with pytest.raises(ProposalError, match="Nothing was undone"):
        db.undo_assistant_proposal(filed["proposal_id"])
    assert _names(db, s["exam"].id) == ["System", "Subtopic"]


# -- subject.create adds its level (owner's answer 1) ----------------------------

def _create(db, s, level, parent="chf", name="Afterload"):
    return db.create_proposal("subject.create", {
        "exam_context_id": s["exam"].id, "name": name,
        "parent_id": s[parent].id if parent else None, "level_type": level})


def test_a_new_subjects_unlisted_level_joins_the_list_after_the_parents(db, s):
    """Mutation check: skip the sync in the apply and the list stays
    System, Topic, Subtopic."""
    filed = _create(db, s, "Mechanism", parent="cardio")
    fields = {f["key"]: f["value"] for f in db._describe(
        db._proposal_row(filed["proposal_id"]))["fields"]}
    assert fields["level_added"] == "Also adds the level Mechanism to Step 1's list, after System."
    out = db.apply_direct(filed["proposal_id"])
    assert out["status"] == "applied"
    assert _names(db, s["exam"].id) == ["System", "Mechanism", "Topic", "Subtopic"]
    level_id = _ids(db, s["exam"].id)["Mechanism"]
    assert ("hierarchy_level", level_id, None) in _marks(db, filed["proposal_id"])


def test_a_listed_level_in_another_spelling_adds_nothing(db, s):
    filed = _create(db, s, "subtopic")
    db.apply_direct(filed["proposal_id"])
    node = db.fetchone("SELECT level_type FROM subject_nodes WHERE name = 'Afterload'")
    assert node["level_type"] == "Subtopic"
    assert _names(db, s["exam"].id) == ["System", "Topic", "Subtopic"]


def test_undoing_the_subject_removes_the_level_it_added(db, s):
    filed = _create(db, s, "Detail")
    db.apply_direct(filed["proposal_id"])
    assert "Detail" in _names(db, s["exam"].id)
    db.undo_assistant_proposal(filed["proposal_id"])
    assert _names(db, s["exam"].id) == ["System", "Topic", "Subtopic"]


def test_undo_leaves_the_level_when_another_subject_took_it(db, s):
    """Mutation check: drop the "others" count and the undo removes a level
    another subject is at (it moves nobody, so remove_hierarchy_level
    refuses and the undo fails)."""
    filed = _create(db, s, "Detail")
    db.apply_direct(filed["proposal_id"])
    db.set_subject_levels([{"subject_id": s["htn"].id, "level_type": "Detail"}])
    outcome = db.undo_assistant_proposal(filed["proposal_id"])
    assert "Detail" in _names(db, s["exam"].id)
    assert "stays in the list" in outcome["message"]


def test_a_level_over_fifty_characters_is_refused(db, s):
    with pytest.raises(ProposalError, match="at most 50"):
        _create(db, s, "L" * 51)
