"""The pure points-lost computation (#831 Wave 3, ``_points_lost.py``).

The worked numbers are the plan's (``docs/planning/accuracy_plan/
wave3_points_lost.md`` §3), with p0 = 61/102 from K = 60, N = 100.
"""
import itertools
import random

import pytest

from database.domains._points_lost import (
    FEW_QUESTIONS_BELOW, SHRINKAGE_M, STATUS_FEW, STATUS_NOT_PRACTICED,
    STATUS_NO_WEIGHT, STATUS_RANKED, UNKNOWNS_LIMIT, biggest_unknowns,
    build_points_lost, overall_prior, shrunk_accuracy, weight_band,
)

P0 = 61 / 102


def row(sid, low, high, correct, attempts, name=None):
    return {'subject_id': sid, 'name': name or f's{sid}', 'low': low,
            'high': high, 'correct': correct, 'attempts': attempts}


def by_id(result):
    return {r['subject_id']: r for r in result['rows']}


def test_the_constants_are_the_owners():
    assert SHRINKAGE_M == 20  # comment 14256
    assert FEW_QUESTIONS_BELOW == 5  # comment 14263, decision 7


def test_the_prior_is_laplace_and_half_with_nothing_logged():
    assert overall_prior(60, 100) == pytest.approx(P0, abs=1e-12)
    assert overall_prior(0, 0) == 0.5


@pytest.mark.parametrize('k, n, expected', [
    (4, 10, 0.532026), (0, 0, P0), (0, 1, 0.569561),
    (40, 80, 0.519608), (9, 10, 0.698693),
])
def test_the_worked_shrunk_accuracies(k, n, expected):
    assert shrunk_accuracy(k, n, P0) == pytest.approx(expected, abs=1e-6)


@pytest.mark.parametrize('n, own', [(20, 0.5), (80, 0.8)])
def test_the_subjects_own_record_carries_n_over_n_plus_20(n, own):
    """p_hat is linear in k with slope 1/(n+m), so the own record's weight
    is p_hat(all right) - p_hat(all wrong) = n / (n + m)."""
    assert (shrunk_accuracy(n, n, P0) - shrunk_accuracy(0, n, P0)) == pytest.approx(own)


def test_the_worked_lost_bands():
    result = build_points_lost([
        row(1, 10, 14, 4, 10), row(2, 10, 14, 0, 0), row(3, 10, 14, 0, 1),
        row(4, 6, 10, 40, 80), row(5, 1, 4, 9, 10), row(6, 0, 4, 2, 7),
    ], 60, 100)
    rows = by_id(result)
    assert (rows[1]['lost_low'], rows[1]['lost_high'], rows[1]['lost_mid']) == (4.68, 6.55, 5.62)
    assert (rows[2]['lost_low'], rows[2]['lost_high'], rows[2]['lost_mid']) == (4.02, 5.63, 4.82)
    assert rows[3]['lost_mid'] == 5.17
    assert (rows[4]['lost_low'], rows[4]['lost_high'], rows[4]['lost_mid']) == (2.88, 4.8, 3.84)
    assert (rows[5]['lost_low'], rows[5]['lost_high']) == (0.3, 1.21)
    assert rows[6]['lost_low'] == 0.0
    assert result['prior'] == {'correct': 60, 'attempts': 100, 'p0': 0.598}
    assert result['m'] == 20


def test_an_unpracticed_heavy_subject_outranks_a_practiced_lighter_one():
    """The plan's note under its table, decision 8 as the owner saw it."""
    result = build_points_lost([row(1, 6, 10, 40, 80), row(2, 10, 14, 0, 0)], 60, 100)
    assert [r['subject_id'] for r in result['rows']] == [2, 1]
    assert result['rows'][0]['status'] == STATUS_NOT_PRACTICED


def test_all_right_and_all_wrong():
    result = build_points_lost([row(1, 10, 10, 30, 30), row(2, 10, 10, 0, 30)], 30, 60)
    rows = by_id(result)
    assert rows[1]['lost_mid'] < rows[2]['lost_mid']
    assert 0 < rows[1]['p_hat'] < 1 and 0 < rows[2]['p_hat'] < 1


def test_a_zero_percent_band_is_ranked_last_at_zero():
    result = build_points_lost([row(1, 0, 0, 0, 10), row(2, 1, 2, 9, 10)], 9, 20)
    last = result['rows'][-1]
    assert last['subject_id'] == 1 and last['status'] == STATUS_RANKED
    assert (last['lost_low'], last['lost_high']) == (0.0, 0.0)


def test_low_only_high_only_and_point_bands():
    assert weight_band(5, None) == (5.0, 5.0)
    assert weight_band(None, 8) == (0.0, 8.0)
    assert weight_band(7, 7) == (7.0, 7.0)
    assert weight_band(None, None) is None
    result = build_points_lost([row(1, 7, 7, 3, 10)], 3, 10)
    only = result['rows'][0]
    assert only['lost_low'] == only['lost_high'] == only['lost_mid']


def test_no_published_weight_is_unranked():
    result = build_points_lost([row(1, None, None, 3, 10), row(2, 4, 6, 3, 10)], 6, 20)
    assert [r['subject_id'] for r in result['rows']] == [2]
    assert result['unranked'] == [{'subject_id': 1, 'name': 's1', 'attempts': 10,
                                   'correct': 3, 'status': STATUS_NO_WEIGHT}]


@pytest.mark.parametrize('k, n', [(5, 4), (-1, 3), (1, -1), (True, 2), (1.5, 3)])
def test_impossible_counts_are_refused(k, n):
    with pytest.raises(ValueError):
        build_points_lost([row(1, 1, 2, k, n)], 0, 0)


@pytest.mark.parametrize('K, N', [(5, 4), (-1, 0)])
def test_an_impossible_prior_is_refused(K, N):
    with pytest.raises(ValueError):
        build_points_lost([], K, N)


def test_order_does_not_depend_on_row_order_and_ties_break_as_stated():
    rows = [
        # Same lost_mid as 3, wider band -> first.
        row(1, 4, 8, 0, 0, 'beta'),
        row(2, 6, 6, 0, 0, 'Alpha'),   # same mid, lower top -> after 1
        row(3, 6, 6, 0, 0, 'alpha'),   # same mid and top: name casefold, then id
        row(4, 1, 3, 5, 5, 'zed'),
    ]
    expected = None
    for perm in itertools.permutations(rows):
        got = [r['subject_id'] for r in build_points_lost(list(perm), 0, 0)['rows']]
        expected = expected or got
        assert got == expected
    assert expected == [1, 2, 3, 4]
    ranks = [r['rank'] for r in build_points_lost(rows, 0, 0)['rows']]
    assert ranks == [1, 2, 3, 4]


def test_labels_by_attempts():
    result = build_points_lost([row(1, 5, 5, 0, 0), row(2, 5, 5, 2, 4),
                                row(3, 5, 5, 2, 5)], 4, 9)
    status = {r['subject_id']: r['status'] for r in result['rows']}
    assert status == {1: STATUS_NOT_PRACTICED, 2: STATUS_FEW, 3: STATUS_RANKED}


# ---------------------------------------------------------------- #64

STEP2_LIKE = [  # (low, high): the three Step 2 CK tables total 84-153% etc.
    (10, 14), (6, 10), (8, 12), (5, 9), (3, 7), (12, 16), (1, 4), (0, 3),
]


def _random_rows(seed):
    rnd = random.Random(seed)
    out = []
    for i, (lo, hi) in enumerate(STEP2_LIKE, start=1):
        n = rnd.randint(0, 60)
        out.append(row(i, lo, hi, rnd.randint(0, n), n))
    return out


@pytest.mark.parametrize('seed', range(5))
def test_lost_values_do_not_depend_on_the_blueprints_total(seed):
    """Adding a heavy subject changes the prior only through the counts
    passed in, never through the weights: nothing is divided by a total."""
    rows = _random_rows(seed)
    a = by_id(build_points_lost(rows, 50, 120))
    b = by_id(build_points_lost(rows + [row(99, 40, 60, 0, 0)], 50, 120))
    for sid, r in a.items():
        assert (b[sid]['lost_low'], b[sid]['lost_high']) == (r['lost_low'], r['lost_high'])


@pytest.mark.parametrize('seed', range(5))
def test_scaling_every_weight_scales_every_loss_and_keeps_the_order(seed):
    rows = _random_rows(seed)
    a = build_points_lost(rows, 50, 120)
    scaled = [{**r, 'low': r['low'] * 3, 'high': r['high'] * 3} for r in rows]
    b = build_points_lost(scaled, 50, 120)
    assert [r['subject_id'] for r in a['rows']] == [r['subject_id'] for r in b['rows']]
    for x, y in zip(a['rows'], b['rows']):
        assert y['lost_high'] == pytest.approx(x['lost_high'] * 3, abs=0.02)


@pytest.mark.parametrize('seed', range(5))
def test_no_loss_exceeds_its_band(seed):
    for r in build_points_lost(_random_rows(seed), 50, 120)['rows']:
        assert r['lost_high'] <= r['high'] and r['lost_low'] <= r['low']


def test_nothing_returns_a_total():
    result = build_points_lost(_random_rows(0), 50, 120)
    assert not any('total' in k for k in result)
    assert not any('efficiency' in k or 'accuracy' in k
                   for r in result['rows'] for k in r)


# ------------------------------------------------------------ monotonicity

@pytest.mark.parametrize('k, n', [(0, 1), (3, 10), (19, 40), (0, 0)])
def test_one_more_correct_answer_never_raises_the_loss(k, n):
    before = by_id(build_points_lost([row(1, 6, 10, k, n)], 30, 60))[1]['lost_mid']
    after = by_id(build_points_lost([row(1, 6, 10, k + 1, n + 1)], 31, 61))[1]['lost_mid']
    assert after <= before


def test_shrinkage_stops_one_wrong_answer_jumping_the_ranking():
    """0/1 at 4-8% does not outrank 50/100 at 10-14%."""
    result = build_points_lost([row(1, 4, 8, 0, 1), row(2, 10, 14, 50, 100)], 50, 101)
    assert [r['subject_id'] for r in result['rows']] == [2, 1]


# Biggest unknowns (owner, #831, after comment 14378): the heaviest
# subjects with too few questions to judge, by weight band.

def unknown_ids(result):
    return [r['subject_id'] for r in result['unknowns']]


def test_unknowns_are_the_unpracticed_and_few_ordered_by_weight_alone():
    result = build_points_lost([
        row(1, 2, 4, 0, 0),        # not practiced, light
        row(2, 20, 30, 1, 4),      # few, heaviest
        row(3, 10, 14, 0, 0),      # not practiced
        row(4, 40, 50, 1, 20),     # ranked: enough questions, never an unknown
    ], 50, 100)
    assert unknown_ids(result) == [2, 3, 1]
    assert {r['status'] for r in result['unknowns']} == {STATUS_FEW, STATUS_NOT_PRACTICED}
    assert result['rows'][0]['subject_id'] == 4, 'the control: 4 tops the ranked list'


def test_the_error_estimate_plays_no_part_in_the_order():
    """A few-questions subject all wrong and one all right, same band: the
    order is the name's, not the estimate's."""
    a = build_points_lost([row(1, 10, 14, 0, 4, 'Beta'),
                           row(2, 10, 14, 4, 4, 'Alpha')], 8, 8)
    b = build_points_lost([row(1, 10, 14, 4, 4, 'Beta'),
                           row(2, 10, 14, 0, 4, 'Alpha')], 8, 8)
    assert unknown_ids(a) == unknown_ids(b) == [2, 1]
    assert [r['subject_id'] for r in a['rows']] != [r['subject_id'] for r in b['rows']], \
        'the control: the same swap reorders the ranked list'


def test_unknowns_break_ties_on_the_band_top_then_name_then_id():
    result = build_points_lost([
        row(1, 8, 16, 0, 0, 'b'),   # mid 12, top 16
        row(2, 10, 14, 0, 0, 'a'),  # mid 12, top 14
        row(3, 10, 14, 0, 0, 'a'),  # same as 2, higher id
        row(4, 10, 14, 0, 0, 'A'),  # casefolds to 2's name, ties on id
    ], 0, 0, )
    ordered = biggest_unknowns(result['rows'], limit=10)
    assert [r['subject_id'] for r in ordered] == [1, 2, 3, 4]


@pytest.mark.parametrize('seed', range(5))
def test_the_unknowns_do_not_depend_on_row_order(seed):
    rows = [row(i, i % 7, i % 7 + 3, 0, i % 4) for i in range(1, 15)]
    first = unknown_ids(build_points_lost(rows, 10, 40))
    random.Random(seed).shuffle(rows)
    assert unknown_ids(build_points_lost(rows, 10, 40)) == first


def test_at_most_three_and_none_without_a_published_weight():
    assert UNKNOWNS_LIMIT == 3
    rows = [row(i, 10 + i, 12 + i, 0, 0) for i in range(1, 6)]
    rows.append(row(9, None, None, 0, 0))
    result = build_points_lost(rows, 0, 0)
    assert unknown_ids(result) == [5, 4, 3]
    assert result['unranked'][0]['subject_id'] == 9, 'the control: it is listed, unranked'
    assert 9 not in unknown_ids(build_points_lost(rows[-1:], 0, 0))


def test_no_unknowns_when_every_weighted_subject_has_enough_questions():
    result = build_points_lost([row(1, 10, 14, 3, 5), row(2, 2, 4, 0, 9),
                                row(3, None, None, 0, 1)], 3, 15)
    assert result['unknowns'] == []
    assert len(result['rows']) == 2


def test_an_unknown_is_its_ranked_row():
    result = build_points_lost([row(1, 10, 14, 1, 2)], 1, 2)
    assert result['unknowns'] == result['rows']
    assert result['unknowns'][0] is not result['rows'][0]


def test_a_negative_limit_is_refused():
    with pytest.raises(ValueError):
        biggest_unknowns([], limit=-1)
