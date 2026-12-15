"""The weight card's *Points lost* view (#831 Wave 3).

Owner's decisions (#831 comments 14256 and 14263, recorded in
``docs/planning/ACCURACY_AND_CORRECT_ENTRIES_PLAN.md``): the weight card ranks
subjects by the exam points a student is likely losing in each, and shows the
weight band rather than a single figure.

    p0    = (K + 1) / (N + 2)              the student's own accuracy on the
                                           exam, over new (logged) sessions
    p_hat = (k + m * p0) / (n + m)         a subject's accuracy, shrunk toward
                                           p0 with m = 20 (comment 14256)
    lost  = (1 - p_hat) * [low, high]      points lost, in % of the exam

This module is that computation and nothing else: a pure function over rows
the database layer has already counted (``AdvancedAnalyticsMixin._points_lost``
counts them), so every rule can be tested without a database.

The rules it keeps, each of which a later "improvement" could break:

* **#64 -- never rescale.** A weight is the blueprint's own share of the whole
  exam. Nothing here divides by the blueprint's total, which need not be 100%.
* **#6 -- rows overlap and never sum.** A parent's attempts include its
  children's, so there is no "total points lost" and nothing returns one.
* **Few questions are ranked, with a label** (owner, decision 7): shrinkage is
  what makes a small sample safe to rank, so a subject is not pulled out of
  the ranking for having few attempts. ``few_questions`` below
  ``FEW_QUESTIONS_BELOW``.
* **Unpracticed subjects are ranked, labeled** (decision 8): with no
  attempts, p_hat is p0, the student's overall accuracy.
* **A subject with no published weight is unranked**, never given a 0 band.
  A subject published at 0% is ranked, with the band [0, 0] (#468).
* **Biggest unknowns are chosen by weight alone** (owner, #831, after
  comment 14378): the subjects with too few questions to judge -- not yet
  practiced or *few questions* -- ordered by their weight band, as where to
  practice next. They are never the ranked list's top rows again, and a
  subject with no published weight is never one of them.
* **No blend with mistake share** (comment 14256). That is the *By mistakes*
  view's, and this module knows nothing of it.
* **No key contains the word "efficiency"** (``strip_efficiency`` in the MCP
  layer, #146) or "accuracy": the names are ``p_hat``, ``p0``, ``attempts``,
  ``correct`` and ``lost_*``.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional

#: Shrinkage strength, in questions (owner, #831 comment 14256): a subject's
#: own record counts half at 20 attempts and 80% at 80.
SHRINKAGE_M = 20

#: Below this many attempts a ranked subject is labeled *few questions*
#: (owner, #831 comment 14263 decision 7).
FEW_QUESTIONS_BELOW = 5

STATUS_RANKED = 'ranked'
STATUS_FEW = 'few_questions'
STATUS_NOT_PRACTICED = 'not_practiced'
STATUS_NO_WEIGHT = 'no_weight'

#: How many biggest unknowns the card shows.
UNKNOWNS_LIMIT = 3


def _check_counts(correct: int, attempts: int, what: str) -> None:
    if (not isinstance(correct, int) or not isinstance(attempts, int)
            or isinstance(correct, bool) or isinstance(attempts, bool)):
        raise ValueError(f"{what}: counts are whole numbers, not "
                         f"{correct!r} of {attempts!r}")
    if attempts < 0 or correct < 0 or correct > attempts:
        raise ValueError(f"{what}: {correct} right of {attempts} is not a count")


def overall_prior(correct: int, attempts: int) -> float:
    """p0 = (K + 1) / (N + 2): 0.5 with nothing logged."""
    _check_counts(correct, attempts, 'the overall prior')
    return (correct + 1) / (attempts + 2)


def shrunk_accuracy(correct: int, attempts: int, p0: float,
                    m: int = SHRINKAGE_M) -> float:
    """p_hat = (k + m * p0) / (n + m). Its own record carries n / (n + m)."""
    _check_counts(correct, attempts, 'a subject')
    if not 0.0 <= p0 <= 1.0:
        raise ValueError(f"the prior is a proportion, not {p0!r}")
    if m <= 0:
        raise ValueError(f"the shrinkage strength is positive, not {m!r}")
    return (correct + m * p0) / (attempts + m)


def weight_band(low: Optional[float], high: Optional[float]):
    """The band as the weight query reads it, or None for no weight.

    ``w_low = low or 0`` and ``w_high = high`` (falling back to ``low``), the
    same COALESCEs ``get_subject_exam_weight_analysis`` applies, so the two
    views read one subject's weight identically.
    """
    if low is None and high is None:
        return None
    w_low = float(low) if low is not None else 0.0
    w_high = float(high) if high is not None else w_low
    if w_high < w_low:
        w_low, w_high = w_high, w_low
    return w_low, w_high


def biggest_unknowns(rows: Iterable[Dict[str, Any]], *,
                     limit: int = UNKNOWNS_LIMIT) -> List[Dict[str, Any]]:
    """The heaviest subjects with too few questions to judge.

    ``rows`` are :func:`build_points_lost`'s ranked rows. A row qualifies when
    its status is ``not_practiced`` or ``few_questions``; the error estimate
    plays no part. Ordered by the middle of the weight band, descending, then
    the band's top, then the name casefolded, then the id, and cut to
    ``limit``. Unranked subjects (no published weight) are not in ``rows``,
    so they can never appear. An empty list means every weighted subject in
    scope has at least ``few_below`` questions.
    """
    if limit < 0:
        raise ValueError(f"the limit is not negative, not {limit!r}")
    picks = [r for r in rows if r['status'] in (STATUS_NOT_PRACTICED, STATUS_FEW)]
    picks.sort(key=lambda r: (-(float(r['low']) + float(r['high'])) / 2.0,
                              -float(r['high']), r['name'].casefold(),
                              r['subject_id']))
    return [dict(r) for r in picks[:limit]]


def build_points_lost(rows: Iterable[Dict[str, Any]], prior_correct: int,
                      prior_attempts: int, *,
                      few_below: int = FEW_QUESTIONS_BELOW,
                      m: int = SHRINKAGE_M) -> Dict[str, Any]:
    """Rank ``rows`` by expected points lost.

    Each row is ``{subject_id, name, low, high, attempts, correct}``, with
    ``low``/``high`` the published band (either may be None) and the counts
    distinct entries from logged sessions. ``prior_correct`` and
    ``prior_attempts`` are the exam-wide K and N.

    Returns ``{'m', 'few_below', 'prior': {'correct', 'attempts', 'p0'},
    'rows': [...], 'unranked': [...], 'unknowns': [...]}``, ``unknowns``
    being :func:`biggest_unknowns` of the rows. Ranked rows are ordered by the
    unrounded midpoint of the lost band, descending, then the band's top,
    then the name casefolded, then the id, so the order never depends on the
    order the rows arrived in. Each carries ``p_hat``, ``lost_low``,
    ``lost_high``, ``lost_mid``, ``status`` and ``rank``; displayed figures
    are rounded (p_hat to 3 places, points to 2) after ranking.
    """
    p0 = overall_prior(prior_correct, prior_attempts)
    ranked: List[Dict[str, Any]] = []
    unranked: List[Dict[str, Any]] = []
    for row in rows:
        k, n = row.get('correct', 0), row.get('attempts', 0)
        _check_counts(k, n, f"subject {row.get('subject_id')!r}")
        base = {
            'subject_id': row['subject_id'],
            'name': row.get('name') or '',
            'attempts': n,
            'correct': k,
        }
        band = weight_band(row.get('low'), row.get('high'))
        if band is None:
            unranked.append({**base, 'status': STATUS_NO_WEIGHT})
            continue
        p_hat = shrunk_accuracy(k, n, p0, m)
        w_low, w_high = band
        lost_low = (1.0 - p_hat) * w_low
        lost_high = (1.0 - p_hat) * w_high
        if n == 0:
            status = STATUS_NOT_PRACTICED
        elif n < few_below:
            status = STATUS_FEW
        else:
            status = STATUS_RANKED
        ranked.append({
            **base,
            'low': w_low, 'high': w_high,
            '_p_hat': p_hat, '_lost_low': lost_low, '_lost_high': lost_high,
            '_lost_mid': (lost_low + lost_high) / 2.0,
            'status': status,
        })

    ranked.sort(key=lambda r: (-r['_lost_mid'], -r['high'],
                               r['name'].casefold(), r['subject_id']))
    out_rows = []
    for i, r in enumerate(ranked, start=1):
        out_rows.append({
            'subject_id': r['subject_id'], 'name': r['name'],
            'attempts': r['attempts'], 'correct': r['correct'],
            'low': round(r['low'], 2), 'high': round(r['high'], 2),
            'p_hat': round(r['_p_hat'], 3),
            'lost_low': round(r['_lost_low'], 2),
            'lost_high': round(r['_lost_high'], 2),
            'lost_mid': round(r['_lost_mid'], 2),
            'status': r['status'],
            'rank': i,
        })
    unranked.sort(key=lambda r: (r['name'].casefold(), r['subject_id']))
    return {
        'm': m,
        'few_below': few_below,
        'prior': {'correct': prior_correct, 'attempts': prior_attempts,
                  'p0': round(p0, 3)},
        'rows': out_rows,
        'unranked': unranked,
        'unknowns': biggest_unknowns(out_rows),
    }
