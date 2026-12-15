"""Where an exam's level names go in its one level list (#1159).

Owner's decisions (#1159 comments 15380, 15402; the plan is
``docs/planning/OUTLINE_LEVELS_PLAN.md``):

* **Decision 1 -- an outline's levels join the list**, "in the order they
  appear, so 'one level deeper' always exists". :func:`merge_level_order`
  decides where each new name goes.
* **Decision 4 -- existing levels never change order.** The current list is
  chained by hard edges that no evidence can break; a new name may be
  *inserted* between two existing ones, which reorders nothing.
* **Decision 7 -- the axis skip.** :func:`next_level` takes the names to
  skip; the database layer decides which (a name used only by another axis).
* **#49, #82 -- a level comes from ``level_type``, never from tree depth.**
  The only evidence here is ``(parent level, child level)`` pairs. Nothing in
  this module reads, or is given, a depth; a subject with two parents is
  two pairs.

This module is pure: no Qt, no database, so every rule is testable on its
own (the ``_points_lost.py`` precedent).
"""
from __future__ import annotations

from collections import Counter
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

# ``subject_nodes.level_type`` is VARCHAR(50), and the list refuses longer
# names (``HierarchyMixin.LEVEL_NAME_MAX_LENGTH``).
LEVEL_NAME_MAX_LENGTH = 50


def level_key(name: Any) -> str:
    """How two level names are compared: case and surrounding space aside."""
    return name.strip().casefold() if isinstance(name, str) else ''


def merge_level_order(
    listed: Sequence[str],
    pairs: Iterable[Tuple[Any, Any]],
    first_seen: Sequence[Any],
    wanted: Iterable[Any],
) -> Dict[str, Any]:
    """The exam's list with the ``wanted`` names inserted where the evidence puts them.

    Args:
        listed: the exam's current level names, in order. Their order is
            kept whatever the evidence says (decision 4).
        pairs: ``(parent level, child level)`` observations, one per edge,
            repeats counted. A pair naming the same level twice says nothing
            about order and is dropped.
        first_seen: level names in the order they first appear in the
            source (an outline's pre-order). Ties go to the earlier name.
        wanted: level names to add. One that matches a listed name (case and
            space aside) is not added; a blank one, or one over 50
            characters, is refused.

    Returns:
        ``{"order": [names], "added": [{"name", "after", "before"}],
        "ignored_pairs": [{"parent", "child", "count"}],
        "refused": [{"name", "reason"}]}``. ``after``/``before`` are the
        neighbours in ``order`` (None at either end). An ignored pair is
        evidence that would have closed a cycle, i.e. contradicted the list
        or stronger evidence.
    """
    listed = [str(name) for name in listed]
    spelling: Dict[str, str] = {level_key(name): name for name in listed}
    listed_index = {level_key(name): i for i, name in enumerate(listed)}

    seen_index: Dict[str, int] = {}
    for i, name in enumerate(first_seen):
        seen_index.setdefault(level_key(name), i)

    refused: List[Dict[str, str]] = []
    new_names: List[str] = []
    for raw in wanted:
        text = raw.strip() if isinstance(raw, str) else ''
        if not text:
            refused.append({'name': '' if raw is None else str(raw),
                            'reason': 'A level needs a name.'})
            continue
        if len(text) > LEVEL_NAME_MAX_LENGTH:
            refused.append({
                'name': text,
                'reason': (f'A level name can be at most {LEVEL_NAME_MAX_LENGTH}'
                           f' characters; this one is {len(text)}.')})
            continue
        key = level_key(text)
        if key in spelling:
            continue
        spelling[key] = text
        new_names.append(text)

    # First appearance for a new name; one the source never shows goes after
    # every one it does, in the order it was asked for.
    unseen_base = len(seen_index)
    new_rank = {}
    for i, name in enumerate(new_names):
        key = level_key(name)
        new_rank[key] = seen_index.get(key, unseen_base + i)

    def appearance(key: str) -> Tuple[int, int]:
        """Listed names by list position, then new names by first appearance."""
        if key in listed_index:
            return (0, listed_index[key])
        return (1, new_rank.get(key, unseen_base + len(new_names)))

    counts: Counter = Counter()
    for pair in pairs:
        try:
            parent, child = pair
        except (TypeError, ValueError):
            continue
        p, c = level_key(parent), level_key(child)
        if not p or not c or p == c or p not in spelling or c not in spelling:
            continue
        counts[(p, c)] += 1

    edges: Dict[str, set] = {key: set() for key in spelling}

    def reaches(start: str, goal: str) -> bool:
        stack, visited = [start], set()
        while stack:
            node = stack.pop()
            if node == goal:
                return True
            if node in visited:
                continue
            visited.add(node)
            stack.extend(edges[node])
        return False

    # Hard edges: the existing list, which nothing may reorder (decision 4).
    # A list already holding one name twice (case aside) is left to the
    # first spelling; its repeat adds no edge, so no cycle can form.
    for a, b in zip(listed, listed[1:]):
        ka, kb = level_key(a), level_key(b)
        if ka != kb and not reaches(kb, ka):
            edges[ka].add(kb)

    ignored: List[Dict[str, Any]] = []
    for (p, c), n in sorted(counts.items(),
                            key=lambda item: (-item[1], appearance(item[0][1]),
                                              appearance(item[0][0]))):
        if c in edges[p]:
            continue
        if reaches(c, p):
            ignored.append({'parent': spelling[p], 'child': spelling[c], 'count': n})
            continue
        edges[p].add(c)

    indegree = {key: 0 for key in spelling}
    for p, children in edges.items():
        for c in children:
            indegree[c] += 1

    ready = [key for key, d in indegree.items() if d == 0]
    order: List[str] = []
    last: Optional[str] = None
    while ready:
        def rank(key: str):
            observed = counts.get((last, key), 0) if last is not None else 0
            return (0 if observed else 1, -observed,
                    0 if key in listed_index else 1,
                    appearance(key)[1], spelling[key])
        ready.sort(key=rank)
        key = ready.pop(0)
        order.append(key)
        last = key
        for c in sorted(edges[key]):
            indegree[c] -= 1
            if indegree[c] == 0:
                ready.append(c)

    names = [spelling[key] for key in order]
    new_keys = {level_key(n) for n in new_names}
    added = []
    for i, name in enumerate(names):
        if level_key(name) in new_keys:
            added.append({'name': name,
                          'after': names[i - 1] if i > 0 else None,
                          'before': names[i + 1] if i + 1 < len(names) else None})
    return {'order': names, 'added': added, 'ignored_pairs': ignored,
            'refused': refused}


def next_level(order: Sequence[str], parent_level: Any,
               skip: Iterable[str] = frozenset()) -> Optional[str]:
    """The level one step below ``parent_level`` in ``order`` (#82, #1159).

    Matched case and space aside, and answered in the list's spelling.
    Names in ``skip`` (also compared case aside) are stepped over: the axis
    skip of decision 7.

    Repeats the parent's level when nothing is left below it, or when the
    parent's level is not in ``order`` at all: there is no derivable "one
    below" an unlisted name, so the student's own word is kept. Returns
    None for an empty ``parent_level``: nothing to derive from.
    """
    key = level_key(parent_level)
    if not key:
        return None
    keys = [level_key(name) for name in order]
    if key not in keys:
        return parent_level.strip()
    skipped = {level_key(name) for name in skip}
    index = keys.index(key)
    for name, name_key in zip(order[index + 1:], keys[index + 1:]):
        if name_key not in skipped:
            return name
    return order[index]
