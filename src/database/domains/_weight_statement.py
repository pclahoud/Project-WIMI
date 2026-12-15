"""What the weight card says about where the mistakes sit (#146, option d).

Owner's decision, 2026-11-17: the weight card stops reporting a 0-100
efficiency score and a rating band, and says something concrete instead --
*"Your mistakes are concentrated in 3 subjects worth 8% of the exam."* The
quadrant analysis stays beside it.

This module is the statement and nothing else: a pure function over rows the
database layer has already prepared, so it can be tested on any blueprint
without a database. ``AdvancedAnalyticsMixin._weight_statement`` builds the
rows.

The rules it keeps, each of which a later "improvement" could break:

* **#64 -- never rescale.** A weight is the blueprint's own share of the whole
  exam. A band reads as a band ("worth 6-10% of the exam"), a set of subjects
  is worth the sum of their lows to the sum of their highs, and nothing is
  divided by the blueprint's total, which need not be 100%.
* **#831 -- mistakes, not accuracy.** Every figure is a count of mistakes or a
  share of them. Nothing here says a subject is strong or weak.
* **#828 -- ``min_mistakes_to_flag``.** With fewer mistakes in the listed
  subjects than that setting, the statement says so and draws no conclusion.
* **#12 -- drafts count.** The caller does not filter them, and neither does
  this.
* **Mistakes are counted distinct, never summed across rows.** One entry can
  carry two primary subjects, and a parent's rows include its children's, so
  adding row figures would count an entry twice (#6). Each row therefore
  carries the set of entry ids it holds, and the statement unions them.
"""
from __future__ import annotations

import math
from typing import Any, Dict, Iterable, List

#: The share of all mistakes a set of subjects must hold to be named.
CONCENTRATION_SHARE = 0.5

#: Past this many subjects, half the mistakes are spread rather than
#: concentrated, and the statement says so instead of listing them.
CONCENTRATION_MAX_SUBJECTS = 4


def format_pct(value: float) -> str:
    """``7.5`` -> ``'7.5'``, ``8.0`` -> ``'8'``. One decimal at most."""
    rounded = round(float(value), 1)
    if rounded == int(rounded):
        return str(int(rounded))
    return f"{rounded:.1f}"


def format_band(low: float, high: float) -> str:
    """A published weight as the blueprint states it: ``'6–10%'``, or
    ``'8%'`` when the two ends agree. Never a midpoint (#64)."""
    lo, hi = format_pct(low), format_pct(high)
    if lo == hi:
        return f"{lo}%"
    return f"{lo}–{hi}%"


def format_share(count: int, total: int) -> str:
    """A count as a whole-number share of ``total``; ``'under 1%'`` rather
    than a ``0%`` that contradicts a non-zero count."""
    if total <= 0:
        return "0%"
    pct = count / total * 100
    if count > 0 and round(pct) == 0:
        return "under 1%"
    return f"{round(pct)}%"


def join_names(names: List[str]) -> str:
    """``['A', 'B', 'C']`` -> ``'A, B and C'``."""
    if len(names) <= 1:
        return "".join(names)
    return ", ".join(names[:-1]) + " and " + names[-1]


def _mistakes(n: int) -> str:
    return "mistake" if n == 1 else "mistakes"


def _greedy_cover(rows: List[Dict[str, Any]], target: int) -> List[Dict[str, Any]]:
    """The fewest rows, chosen greedily, whose entries reach ``target``.

    Each step takes the row adding the most entries not already held; ties go
    to the lighter subject (the more telling one to name), then the name, so
    the answer does not depend on row order. Stops early when nothing more can
    be added.
    """
    chosen: List[Dict[str, Any]] = []
    held: set = set()
    remaining = list(rows)
    while len(held) < target and remaining:
        best = max(
            remaining,
            key=lambda r: (len(r['entry_ids'] - held),
                           -float(r['high']), -float(r['low']),
                           _reverse_name(r['name'])),
        )
        gain = best['entry_ids'] - held
        if not gain:
            break
        chosen.append(best)
        held |= gain
        remaining.remove(best)
    return chosen


def _reverse_name(name: str):
    # max() picks the largest key; invert the name so A beats B on a tie.
    return tuple(-ord(c) for c in name)


def build_weight_statement(
    rows: Iterable[Dict[str, Any]],
    total_mistakes: int,
    min_mistakes: int,
) -> Dict[str, Any]:
    """One to three short sentences about where the mistakes sit.

    Args:
        rows: The subjects the card compares, none an ancestor of another
            (the caller prunes them, so a parent and its child are never
            both counted). Each is ``{'subject_id', 'name', 'low', 'high',
            'entry_ids'}``, ``low``/``high`` the published band as stored and
            ``entry_ids`` the set of mistakes it holds, drafts included.
        total_mistakes: Every mistake on the exam, the card's own
            denominator (the "% of your mistakes" on each row).
        min_mistakes: The exam's ``min_mistakes_to_flag`` (#828).

    Returns:
        ``{'kind', 'sentences', ...figures}``. ``kind`` is one of
        ``no_weights``, ``no_mistakes``, ``none_weighted``, ``too_few``,
        ``below_half``, ``spread`` or ``concentrated``; the figures are there
        for a reader that wants them, and ``sentences`` is what the card
        draws.
    """
    rows = [r for r in rows]
    for r in rows:
        r['entry_ids'] = set(r.get('entry_ids') or ())
    total = max(0, int(total_mistakes or 0))
    floor = max(1, int(min_mistakes or 1))
    held_all = set().union(*(r['entry_ids'] for r in rows)) if rows else set()
    weighted = min(len(held_all), total) if total else len(held_all)

    base = {'total_mistakes': total, 'weighted_mistakes': weighted,
            'subjects_compared': len(rows), 'min_mistakes_to_flag': floor}

    if not rows:
        return {**base, 'kind': 'no_weights', 'sentences': [
            "None of the subjects here has an exam weight, so there is "
            "nothing to set your mistakes against."]}
    if total == 0:
        return {**base, 'kind': 'no_mistakes', 'sentences': [
            "No mistakes are logged on this exam yet, so there is nothing "
            "to set against its weights."]}
    if weighted == 0:
        return {**base, 'kind': 'none_weighted', 'sentences': [
            f"None of your {total} {_mistakes(total)} is in a subject "
            "listed here, so there is nothing to set against their weights."]}
    if weighted < floor:
        verb = "is" if weighted == 1 else "are"
        return {**base, 'kind': 'too_few', 'sentences': [
            f"{weighted} {_mistakes(weighted)} {verb} in the subjects listed "
            f"here, fewer than the {floor} set in Settings as enough to be a "
            "pattern, so this card draws no conclusion yet."]}

    # The smallest whole number of mistakes that is at least the share.
    target = max(1, math.ceil(total * CONCENTRATION_SHARE))
    sentences: List[str] = []
    result: Dict[str, Any] = dict(base)

    if weighted < target:
        result['kind'] = 'below_half'
        sentences.append(
            f"Fewer than half of your {total} mistakes are in the subjects "
            f"listed here: {weighted} {'is' if weighted == 1 else 'are'}, and the rest are in subjects "
            "without an exam weight or outside this list.")
        chosen: List[Dict[str, Any]] = []
    else:
        chosen = _greedy_cover(rows, target)
        held = set().union(*(r['entry_ids'] for r in chosen))
        count = len(held)
        if len(chosen) > CONCENTRATION_MAX_SUBJECTS:
            result['kind'] = 'spread'
            result['subjects_to_half'] = len(chosen)
            sentences.append(
                f"Your mistakes are spread out: it takes {len(chosen)} of the "
                f"{len(rows)} subjects listed here to hold half of your "
                f"{total}.")
            chosen = []
        else:
            low = sum(float(r['low']) for r in chosen)
            high = sum(float(r['high']) for r in chosen)
            share = format_share(count, total)
            band = format_band(low, high)
            names = [r['name'] for r in chosen]
            verb = "is" if count == 1 else "are"
            result.update({
                'kind': 'concentrated',
                'subjects': [{'subject_id': r.get('subject_id'),
                              'name': r['name']} for r in chosen],
                'mistakes_held': count,
                'weight_low': round(low, 1),
                'weight_high': round(high, 1),
            })
            if len(chosen) == 1:
                sentences.append(
                    f"{count} of your {total} mistakes ({share}) {verb} in one "
                    f"subject, {names[0]}, worth {band} of the exam.")
            else:
                sentences.append(
                    f"{count} of your {total} mistakes ({share}) {verb} in "
                    f"{len(chosen)} subjects worth {band} of the exam: "
                    f"{join_names(names)}.")
            pct = count / total * 100
            their = "its" if len(chosen) == 1 else "their"
            if pct > high:
                sentences.append(
                    f"That is a larger share of your mistakes than {their} "
                    "weight in the exam.")
            elif pct < low:
                sentences.append(
                    f"That is a smaller share of your mistakes than {their} "
                    "weight in the exam.")

    # The widest gap the other way: a subject the exam weights well above
    # its share of the mistakes. A share below the band's LOW end, measured
    # in percentage points against that end, so a band is never collapsed
    # to a midpoint (#64).
    named = {id(r) for r in chosen}
    gaps = []
    for r in rows:
        if id(r) in named:
            continue
        low = float(r['low'])
        held = len(r['entry_ids'])
        pct = held / total * 100
        if low > 0 and pct < low:
            gaps.append((low - pct, -held, r['name'], r, held))
    if gaps:
        gaps.sort(key=lambda g: (-g[0], -g[1], g[2]))
        _, _, _, r, held = gaps[0]
        result['widest_gap'] = {'subject_id': r.get('subject_id'),
                                'name': r['name'], 'mistakes': held,
                                'weight_low': round(float(r['low']), 1),
                                'weight_high': round(float(r['high']), 1)}
        holds = ("none of your mistakes" if held == 0 else
                 f"{held} of your {total} mistakes ({format_share(held, total)})")
        sentences.append(
            f"{r['name']} is worth {format_band(r['low'], r['high'])} of the "
            f"exam and holds {holds}.")

    result['sentences'] = sentences
    return result
