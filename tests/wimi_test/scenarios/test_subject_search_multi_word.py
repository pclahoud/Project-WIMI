"""Regression (#1147): a two-word subject query finds the name with both words.

Reported 2026-11-27 with a screenshot: "colon carcinoma" listed gallbladder,
small intestine and esophageal carcinoma above "colon, rectum, anus
carcinoma(s)", which came last. Fuse scored the query as one pattern, so the
name containing "...ne carcinoma" beat the one containing both words apart.

Owner's decision on #1147, "only when 2+ words": a query of two or more
words is matched word by word; one word searches exactly as before. Both
halves are asserted here through the real search box, typed for real.
"""
from __future__ import annotations

import pytest

from _helpers.subject_search import (
    dropdown_state, open_entry_form, seed_exam, subject, type_query)
from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

NAMES = (
    "gallbladder carcinoma",
    "small intestine carcinoma",
    "esophageal carcinoma, squamous and adenocarcinoma",
    "colon, rectum, anus carcinoma(s)",
)


@pytest.mark.slow
@pytest.mark.regression
def test_two_words_put_the_name_with_both_first_and_one_word_is_unchanged(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    db = wimi_session.user.db
    exam = "Multi Word Exam 1147"
    _exam_id, _axis, session_id = seed_exam(db, exam)
    ids = {name: subject(db, exam, name, level="Topic") for name in NAMES}
    open_entry_form(wimi_page, session_id)

    type_query(wimi_page, "primary", "colon carcinoma")
    shown = dropdown_state(wimi_page, "primary")["optionIds"]
    target = str(ids["colon, rectum, anus carcinoma(s)"])
    assert shown and shown[0] == target, (
        f"'colon carcinoma' did not put the name with both words first: {shown} "
        f"(target {target})")

    # One word: every carcinoma is still offered, as before.
    type_query(wimi_page, "primary", "carcinoma")
    one = dropdown_state(wimi_page, "primary")["optionIds"]
    assert set(one) == {str(i) for i in ids.values()}, (
        f"a one-word query no longer lists every match: {one}")

    # A second word half typed (one letter) does not empty the list.
    type_query(wimi_page, "primary", "colon c")
    assert target in dropdown_state(wimi_page, "primary")["optionIds"]
