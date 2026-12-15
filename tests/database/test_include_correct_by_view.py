"""Each view's *Include correct answers* switch, remembered (#831 Wave 0).

Stored in ``user_preferences.include_correct_by_view`` (m048), off the
``UserPreferences`` dataclass like ``tour_seen_steps`` so a Settings save
cannot rewrite it, refused as a proposable preference, and user-level.
"""
from __future__ import annotations

import pytest

from database.device_local import DEVICE_LOCAL_SETTING_FIELDS
from database.domains.preferences import (
    PREFERENCE_PROPOSABLE_FIELDS, PREFERENCE_REFUSALS,
)
from database.exceptions import ValidationError
from database.models import UserPreferences
from database.user_db import UserDatabase

pytestmark = pytest.mark.database


@pytest.fixture
def db(tmp_path):
    d = UserDatabase(tmp_path / "views.db", user_id=1, username="v_user")
    yield d
    d.close()


def test_every_switch_starts_off(db):
    assert db.get_include_correct_by_view() == {}


def test_a_view_is_remembered_and_others_are_left_alone(db):
    assert db.set_include_correct_for_view("analytics.by_subject", True) == {
        "analytics.by_subject": True}
    db.set_include_correct_for_view("deep_dive", True)
    db.set_include_correct_for_view("analytics.by_subject", False)
    assert db.get_include_correct_by_view() == {"analytics.by_subject": False,
                                                "deep_dive": True}


def test_an_unknown_view_or_a_non_boolean_is_refused(db):
    with pytest.raises(ValidationError, match="no view"):
        db.set_include_correct_for_view("analytics.nonsense", True)
    with pytest.raises(ValidationError, match="on or off"):
        db.set_include_correct_for_view("deep_dive", 1)
    assert db.get_include_correct_by_view() == {}


@pytest.mark.parametrize("stored", ["not json", "[1, 2]",
                                    '{"deep_dive": "yes", "bogus": true}'])
def test_a_value_no_wimi_wrote_reads_as_every_switch_off(db, stored):
    db.get_preferences()
    with db.transaction():
        db.execute("UPDATE user_preferences SET include_correct_by_view = ?", (stored,))
    assert db.get_include_correct_by_view() == {}


def test_a_settings_save_cannot_touch_it(db):
    db.set_include_correct_for_view("deep_dive", True)
    assert "include_correct_by_view" not in UserPreferences.__dataclass_fields__
    with pytest.raises(ValidationError):
        db.update_preferences(include_correct_by_view='{}')
    assert db.get_include_correct_by_view() == {"deep_dive": True}


def test_it_is_refused_as_a_proposal_with_a_sentence_and_is_user_level():
    assert "include_correct_by_view" not in PREFERENCE_PROPOSABLE_FIELDS
    assert PREFERENCE_REFUSALS["include_correct_by_view"] == (
        "Each card's Include correct answers switch is set on the card")
    assert "include_correct_by_view" not in DEVICE_LOCAL_SETTING_FIELDS


# -- the entry browser's Result filter (#831 Wave 2) ------------------------

def test_the_result_filter_defaults_to_mistakes(db):
    assert db.get_entry_browser_result() == "mistakes"


def test_the_result_filter_and_the_switches_keep_each_other(db):
    """One store, two kinds of value: setting either keeps the other."""
    db.set_include_correct_for_view("deep_dive", True)
    assert db.set_entry_browser_result("correct") == "correct"
    db.set_include_correct_for_view("analytics.weight", True)
    assert db.get_entry_browser_result() == "correct"
    assert db.get_include_correct_by_view() == {"deep_dive": True, "analytics.weight": True}


@pytest.mark.parametrize("bad", ["", "wrong", None, True, 1])
def test_a_bad_result_filter_is_refused(db, bad):
    with pytest.raises(ValidationError, match="mistakes, all or correct"):
        db.set_entry_browser_result(bad)
    assert db.get_entry_browser_result() == "mistakes"
