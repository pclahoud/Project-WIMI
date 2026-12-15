"""Matching a question bank's block results against a session (#831 Wave 4).

Reads only. The block-results proposal (``proposal_ops_block_results``)
calls :func:`match_rows` when it is filed and again whenever the card is
drawn or accepted, so what the card says is matched is what is true now.

A row is one question of the block: ``position`` (the table's own number, or
its row order), ``bank_qid`` (the bank's question id, or None), ``result``
(``correct``, ``incorrect`` or ``omitted``; owner 2026-11-19: an omitted
question is logged as incorrect) and ``subject_id`` (or None). Each entry
already in the session is matched to at most one row, in passes:

1. **The bank's question id.** ``normalise_qid(entry.question_id) ==
   normalise_qid(row.bank_qid)``. A right entry on a right row, or a wrong
   entry on a wrong row, is ``already_logged``; a result that differs is a
   ``conflict``, shown and never logged, and the entry is left alone. Two
   entries with one id: the lower ``entry_order`` is matched, the other is
   named as a possible duplicate.
2. **Position.** An entry whose question id is a whole number from 1 to the
   number of rows, when no row uses that number as its bank id, matches the
   row in that position.
3. **Subject, wrong rows only.** An unmatched mistake with no usable id
   matches a wrong row whose subject is its own primary subject, or an
   ancestor or descendant of it along active edges. Exact before related,
   rows by position, entries by ``entry_order``. Rows with one subject and
   one result are interchangeable for counting, so WIMI picks and says
   "by subject"; it never refuses.

What is left is reported, never acted on: mistakes WIMI could not match
because they carry no subject and no usable id (``unusable``), and mistakes
that matched nothing (``unmatched``).
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Set, Tuple

__all__ = ["RESULTS", "normalise_qid", "position_of", "match_rows",
           "session_entries"]

#: The results a row may carry. ``omitted`` is logged as a mistake.
RESULTS = ("correct", "incorrect", "omitted")

#: A word prefix is dropped only before a number, so "Q12" is "12" and a
#: bank id such as "node7" stays as it is.
_PREFIX = re.compile(
    r"^(?:#|(?:qid|question|q|no\.?)(?=[\s:#.\-]*\d))\s*[:#.\-]?\s*", re.IGNORECASE)


def normalise_qid(text: Any) -> str:
    """A bank question id as WIMI compares it: stripped, casefolded, a
    leading ``#``, ``q``, ``qid``, ``question`` or ``no.`` dropped, and the
    leading zeros of an all-digit id removed. Empty for nothing."""
    if text is None:
        return ""
    value = " ".join(str(text).split()).casefold()
    previous = None
    while value and value != previous:
        previous = value
        value = _PREFIX.sub("", value, count=1).strip()
    if value.isdigit():
        value = value.lstrip("0") or "0"
    return value


def position_of(text: Any) -> Optional[int]:
    """The whole number an entry's question id is, if it is one."""
    value = normalise_qid(text)
    return int(value) if value.isdigit() else None


def row_is_correct(row: Dict[str, Any]) -> bool:
    return row.get("result") == "correct"


def session_entries(db, session_id: int) -> List[Dict[str, Any]]:
    """Every entry of the session, in ``entry_order``, with its primary
    subjects: what the matching reads, and what the fingerprint digests."""
    rows = db.fetchall(
        "SELECT id, question_id, is_correct, is_draft, entry_order"
        " FROM question_entries WHERE review_session_id = ?"
        " ORDER BY entry_order, id", (session_id,))
    out = []
    for r in rows:
        primaries = [m["subject_node_id"] for m in db.fetchall(
            "SELECT subject_node_id FROM entry_subject_mappings"
            " WHERE question_entry_id = ? AND mapping_type = 'primary'"
            " ORDER BY subject_node_id", (r["id"],))]
        out.append({"id": r["id"], "question_id": r["question_id"],
                    "is_correct": bool(r["is_correct"]),
                    "is_draft": bool(r["is_draft"]),
                    "entry_order": r["entry_order"], "primaries": primaries})
    return out


def _descendants(db, subject_id: int, cache: Dict[int, Set[int]]) -> Set[int]:
    if subject_id not in cache:
        cte = db._build_descendant_cte(int(subject_id))
        cache[subject_id] = {r["id"] for r in db.fetchall(
            cte + " SELECT id FROM descendants")}
    return cache[subject_id]


def _related(db, a: int, b: int, cache) -> bool:
    return b in _descendants(db, a, cache) or a in _descendants(db, b, cache)


def _category_key(parts) -> str:
    if isinstance(parts, str):
        parts = [parts]
    return " \u203a ".join(" ".join(str(p).split()).casefold()
                           for p in (parts or []) if str(p).strip())


def _block_shape(rows) -> Dict[int, tuple]:
    return {int(r["position"]): (_category_key(r.get("bank_category")), r.get("result"))
            for r in rows}


#: A resend is recognised only on a block at least this long (round-3
#: review F2): a one-row or two-row block is too likely to repeat by chance.
SAME_BLOCK_MIN_ROWS = 5


def _formats_match(a, b) -> bool:
    def norm(f):
        f = f or {}
        return ((f.get("result_column") or "").casefold(),
                tuple(str(c).casefold() for c in f.get("category_columns") or []),
                (f.get("question_id_column") or "").casefold())
    return norm(a) == norm(b)


def _same_block_claims(db, session_id, rows, entries, taken, fmt=None):
    """``[(row, entry, accepted_at)]`` for a block already accepted into this
    session that is the same block as ``rows``: equal at every position
    (category and result; the subjects are the student's and may differ),
    read in the same format, at least :data:`SAME_BLOCK_MIN_ROWS` rows with
    at least one category. Only for a table with no bank ids: with ids, pass
    1 already matches a resend (round-3 review F1).

    Not recognised, on purpose (round-3 review F5, F6): an earlier block that
    was partly undone (its undo kept edited entries, but the batch is marked
    undone, so it is excluded with the rest) and an earlier block whose rows
    the student edited on its card (its stored rows are the edited ones, so
    an unchanged resend no longer equals them). Both fall back to the other
    passes; a false "same block" would hide new mistakes, which is worse
    than asking again."""
    import json
    if len(rows) < SAME_BLOCK_MIN_ROWS:
        return []
    if not any(_category_key(r.get("bank_category")) for r in rows):
        return []
    wanted = _block_shape(rows)
    by_id = {e["id"]: e for e in entries}
    # Only this session's blocks are read (round-3 review F4).
    for prior in db.fetchall(
            "SELECT payload_json, result_json, applied_at FROM assistant_proposals"
            " WHERE op = 'entry.block_results' AND status = 'applied'"
            " AND json_extract(payload_json, '$.review_session_id') = ?"
            " ORDER BY id DESC", (session_id,)):
        try:
            payload = json.loads(prior["payload_json"] or "{}")
            result = json.loads(prior["result_json"] or "{}")
        except ValueError:
            continue
        if isinstance(result, dict) and "proposed_payload" in result:
            result = result.get("result") or {}
        if _block_shape(payload.get("rows") or []) != wanted:
            continue
        if fmt is not None and not _formats_match(payload.get("format"), fmt):
            continue
        made = {}
        for item in (result or {}).get("entries") or []:
            pos = item.get("position")
            if pos is None and str(item.get("row_key", "")).startswith("r"):
                try:
                    pos = int(item["row_key"][1:])
                except ValueError:
                    pos = None
            if pos is not None:
                made[int(pos)] = item.get("entry_id")
        claims = []
        for row in sorted(rows, key=lambda r: r["position"]):
            entry = by_id.get(made.get(row["position"]))
            if row["match"] is None and entry is not None and entry["id"] not in taken:
                claims.append((row, entry, prior["applied_at"]))
        return claims
    return []


def match_rows(db, session_id: int, rows: List[Dict[str, Any]], fmt=None
               ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], List[Dict[str, Any]]]:
    """``(rows, unmatched, unusable)``. Each returned row is a copy carrying
    ``match`` (None, or ``{"entry_id", "how", "kind", "entry_label"}``) and,
    for a duplicate id, ``duplicate_entry_ids``. See the module."""
    entries = session_entries(db, session_id)
    rows = [dict(r, match=None) for r in rows]
    taken: Set[int] = set()

    def label(entry) -> str:
        qid = (entry["question_id"] or "").strip()
        return f"your entry {qid}" if qid else f"your entry #{entry['id']}"

    def claim(row, entry, how):
        kind = ("already_logged" if entry["is_correct"] == row_is_correct(row)
                else "conflict")
        row["match"] = {"entry_id": entry["id"], "how": how, "kind": kind,
                        "entry_label": label(entry),
                        "entry_question_id": entry["question_id"]}
        taken.add(entry["id"])

    # 1. the bank's question id
    by_qid: Dict[str, List[Dict[str, Any]]] = {}
    for entry in entries:
        key = normalise_qid(entry["question_id"])
        if key:
            by_qid.setdefault(key, []).append(entry)
    row_qids = {normalise_qid(r.get("bank_qid")) for r in rows} - {""}
    #: Entries named as a possible duplicate of a matched one: shown on that
    #: row, so never also listed as "not in this table".
    duplicates: Set[int] = set()
    for row in sorted(rows, key=lambda r: r["position"]):
        key = normalise_qid(row.get("bank_qid"))
        if not key or key not in by_qid:
            continue
        free = [e for e in by_qid[key] if e["id"] not in taken]
        if not free:
            continue
        claim(row, free[0], "question_id")
        if len(free) > 1:
            row["duplicate_entry_ids"] = [e["id"] for e in free[1:]]
            duplicates.update(row["duplicate_entry_ids"])

    # 2. position, for an entry whose id is a row number no bank id uses
    by_position = {r["position"]: r for r in rows}
    for entry in entries:
        if entry["id"] in taken:
            continue
        pos = position_of(entry["question_id"])
        if pos is None or pos < 1 or pos > len(rows) or str(pos) in row_qids:
            continue
        row = by_position.get(pos)
        if row is None or row["match"] is not None:
            continue
        claim(row, entry, "position")

    # 2b. the same block sent again (round-2 review B). Rows with no bank id
    # store no question id, so a resend of an id-less block would otherwise
    # log its right answers again. A block ALREADY ACCEPTED into this session
    # (undone ones excluded) whose rows equal these at every position --
    # same positions, same category, same result -- is the same block, and
    # the entries it made are matched by position. A merely similar block
    # matches nothing.
    if not row_qids:
        for row, entry, accepted_at in _same_block_claims(db, session_id, rows, entries,
                                                         taken, fmt):
            claim(row, entry, "same_block")
            row["match"]["accepted_at"] = accepted_at

    # 3. subject, mistakes on wrong rows only (round-2 review A). When the
    # table carries bank ids, an entry with ANY id is out of this pass: an id
    # the table lacks is another block's question (11111 from block 1 is not
    # block 2's 22222), and matching it by subject would swallow block 2's
    # mistakes. When the table carries none, only an entry whose id is one of
    # its positions is out (pass 2's to match); a real bank id such as 88888
    # may still meet its row by subject.
    positions = {r["position"] for r in rows}

    def usable_id(entry) -> bool:
        key = normalise_qid(entry["question_id"])
        if not key:
            return False
        if row_qids:
            return True
        return position_of(key) in positions

    candidates = [e for e in entries
                  if e["id"] not in taken and not e["is_correct"] and e["primaries"]
                  and not usable_id(e)]
    open_rows = sorted((r for r in rows if r["match"] is None
                        and not row_is_correct(r) and r.get("subject_id")),
                       key=lambda r: r["position"])
    cache: Dict[int, Set[int]] = {}
    for exact in (True, False):
        for row in open_rows:
            if row["match"] is not None:
                continue
            for entry in candidates:
                if entry["id"] in taken:
                    continue
                sid = row["subject_id"]
                fits = (sid in entry["primaries"] if exact else any(
                    _related(db, sid, p, cache) for p in entry["primaries"]))
                if fits:
                    claim(row, entry, "subject")
                    break

    leftovers = [e for e in entries if e["id"] not in taken and not e["is_correct"]
                 and e["id"] not in duplicates]
    unusable = [{"entry_id": e["id"], "entry_label": label(e)} for e in leftovers
                if not e["primaries"] and not normalise_qid(e["question_id"])]
    unusable_ids = {u["entry_id"] for u in unusable}
    unmatched = [{"entry_id": e["id"], "entry_label": label(e)} for e in leftovers
                 if e["id"] not in unusable_ids]
    return rows, unmatched, unusable
