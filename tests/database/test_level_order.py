"""Where a level name goes in an exam's list (#1159 Wave 0, pure).

``merge_level_order`` and ``next_level`` in ``database/domains/_level_order.py``.
Each test names the wrong implementation it exists to catch; the evidence is
only ``(parent level, child level)`` pairs, never a depth (#49, #82).
"""
from __future__ import annotations

import pytest

from database.domains._level_order import merge_level_order, next_level

pytestmark = pytest.mark.unit


def test_the_existing_chain_is_kept_against_contrary_evidence():
    """Kills dropping the hard edges: decision 4, existing levels never move."""
    result = merge_level_order(['Topic', 'Detail'], [('Detail', 'Topic')],
                               ['Detail', 'Topic'], [])
    assert result['order'] == ['Topic', 'Detail']
    assert result['ignored_pairs'] == [{'parent': 'Detail', 'child': 'Topic', 'count': 1}]
    assert result['added'] == []


def test_a_new_child_level_goes_straight_below_its_parent():
    """Kills "listed first": Subtopic is seen under Topic, so it precedes Detail."""
    result = merge_level_order(['Topic', 'Detail'], [('Topic', 'Subtopic')],
                               ['Topic', 'Subtopic'], ['Subtopic'])
    assert result['order'] == ['Topic', 'Subtopic', 'Detail']
    assert result['added'] == [{'name': 'Subtopic', 'after': 'Topic', 'before': 'Detail'}]


def test_unrelated_names_go_at_the_end_in_first_appearance_order():
    """Kills alphabetical: Task appeared first, so it goes before Competency."""
    result = merge_level_order(['System', 'Topic'], [],
                               ['Task', 'Competency'], ['Competency', 'Task'])
    assert result['order'] == ['System', 'Topic', 'Task', 'Competency']


def test_a_same_level_pair_alone_changes_nothing():
    """Kills keeping same-level pairs (the very repeat #1159 is about)."""
    with_pair = merge_level_order(['Topic', 'Detail'], [('Task', 'Task'), ('Topic', 'Topic')],
                                  ['Task'], ['Task'])
    without = merge_level_order(['Topic', 'Detail'], [], ['Task'], ['Task'])
    assert with_pair == without
    assert with_pair['order'] == ['Topic', 'Detail', 'Task']
    assert with_pair['ignored_pairs'] == []


def test_the_majority_wins_between_contradictory_pairs():
    """Kills first-come: the minority pair is offered first and still loses."""
    result = merge_level_order(
        ['System'],
        [('Domain', 'Skill'), ('Skill', 'Domain'), ('Skill', 'Domain')],
        ['Domain', 'Skill'], ['Domain', 'Skill'])
    assert result['order'] == ['System', 'Skill', 'Domain']
    assert result['ignored_pairs'] == [{'parent': 'Domain', 'child': 'Skill', 'count': 1}]


def test_a_name_under_two_listed_levels_lands_after_the_later_one():
    result = merge_level_order(['System', 'Category', 'Topic', 'Detail'],
                               [('Category', 'Subcategory'), ('Topic', 'Subcategory')],
                               ['Subcategory'], ['Subcategory'])
    assert result['order'] == ['System', 'Category', 'Topic', 'Subcategory', 'Detail']


def test_a_deeper_appearance_of_the_same_pair_changes_nothing():
    """No depth: the same pair met again further down the tree is the same evidence."""
    shallow = merge_level_order(['System', 'Topic', 'Detail'],
                                [('Topic', 'Subtopic')], ['Subtopic'], ['Subtopic'])
    deeper = merge_level_order(['System', 'Topic', 'Detail'],
                               [('Topic', 'Subtopic'), ('Topic', 'Subtopic')],
                               ['Subtopic'], ['Subtopic'])
    assert shallow['order'] == deeper['order'] == ['System', 'Topic', 'Subtopic', 'Detail']


def test_names_match_without_case_and_a_long_name_is_refused():
    long_name = 'x' * 51
    result = merge_level_order(['Topic', 'Detail'], [(' topic ', 'subtopic')],
                               ['subtopic'], [' TOPIC', 'subtopic', long_name, '  '])
    assert result['order'] == ['Topic', 'subtopic', 'Detail']
    assert [a['name'] for a in result['added']] == ['subtopic']
    assert [r['name'] for r in result['refused']] == [long_name, '  ']
    assert 'at most 50' in result['refused'][0]['reason']


# ------------------------------------------------------------- next_level

ORDER = ['System', 'Topic', 'Subtopic', 'Detail']


def test_next_level_steps_down_one():
    assert next_level(ORDER, 'Topic') == 'Subtopic'


def test_next_level_matches_without_case_and_answers_in_the_list_spelling():
    assert next_level(ORDER, ' topic ') == 'Subtopic'


def test_next_level_repeats_at_the_bottom():
    assert next_level(ORDER, 'Detail') == 'Detail'


def test_next_level_repeats_an_unlisted_level():
    assert next_level(ORDER, 'Domain') == 'Domain'


def test_next_level_skips_and_repeats_when_everything_below_is_skipped():
    assert next_level(ORDER, 'Topic', skip={'subtopic'}) == 'Detail'
    assert next_level(ORDER, 'Subtopic', skip={'Detail'}) == 'Subtopic'


@pytest.mark.parametrize('empty', [None, '', '   '])
def test_next_level_has_nothing_to_derive_from_an_empty_level(empty):
    assert next_level(ORDER, empty) is None
