"""A session's totals are read through ``session_totals_select`` (#831).

A ``logged`` session stores the placeholder ``(1, 0)`` in
``review_sessions.total_questions`` / ``total_incorrect`` (the first is
``CHECK (> 0)``) and counts its real totals from its entries when they are
read. So any SQL that reads those two columns directly hands out the
placeholder as if it were the session's totals, silently. This scan fails on
such SQL anywhere in ``src/`` outside the allow-list.

What it flags, in any string literal (an f-string's parts joined):
* ``total_questions`` / ``total_incorrect`` beside ``review_sessions`` or an
  ``rs.`` alias;
* ``rs.*`` or ``SELECT * FROM review_sessions``, which read them implicitly.

A literal that calls ``session_totals_select(...)`` inside its own f-string
is reading through the helper and passes. Migrations are not scanned: they
run before the column exists and never read a session's totals for display.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src"

_TOTALS = re.compile(r"\btotal_(questions|incorrect)\b")
_SESSIONS = re.compile(r"\breview_sessions\b|\brs\.")
_STAR = re.compile(r"\brs\.\*|SELECT\s+\*\s+FROM\s+review_sessions\b", re.IGNORECASE)

#: (path relative to src, function) -> why it may read the stored columns.
ALLOWED = {
    ("database/domains/sessions.py", "create_review_session"):
        "the INSERT: writes the typed totals, or a logged session's placeholder",
    ("database/proposal_ops_plans.py", "_session_stable"):
        "a staleness fingerprint of the stored row; a logged session's change "
        "shows in the entry count read beside it",
}


def _literals(source: str):
    tree = ast.parse(source)
    out = []

    def text_and_helper(node):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value, False
        parts, helper = [], False
        for v in node.values:
            if isinstance(v, ast.Constant):
                parts.append(str(v.value))
            else:
                code = ast.unparse(v.value)
                helper = helper or "session_totals_select" in code
                parts.append("{" + code + "}")
        return "".join(parts), helper

    def visit(node, func):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            func = node.name
        if isinstance(node, ast.JoinedStr) or (
                isinstance(node, ast.Constant) and isinstance(node.value, str)):
            out.append((func,) + text_and_helper(node))
            if isinstance(node, ast.JoinedStr):
                return
        for child in ast.iter_child_nodes(node):
            visit(child, func)

    visit(tree, None)
    return out


def _reads_stored_totals(text: str, helper: bool) -> bool:
    if helper:
        return False
    if _STAR.search(text):
        return True
    return bool(_TOTALS.search(text) and _SESSIONS.search(text))


def _violations(sources):
    bad = set()
    for rel, source in sources:
        for func, text, helper in _literals(source):
            if _reads_stored_totals(text, helper) and (rel, func) not in ALLOWED:
                bad.add(f"{rel}:{func}")
    return sorted(bad)


def _src_files():
    for path in sorted(SRC.rglob("*.py")):
        rel = path.relative_to(SRC).as_posix()
        if "/migrations/" in f"/{rel}":
            continue
        yield rel, path.read_text(encoding="utf-8")


def test_no_sql_reads_a_sessions_stored_totals_outside_the_helper():
    bad = _violations(_src_files())
    assert not bad, (
        "these read review_sessions.total_questions/total_incorrect directly, "
        "which is a logged session's placeholder (1, 0); select "
        f"session_totals_select() instead: {bad}")


def test_the_scan_catches_the_reads_it_replaced():
    """Controls: the two readers this wave rewrote, as they were, are caught;
    the same reads through the helper are not."""
    calendar_before = (
        "def get_calendar_range(self):\n"
        "    return self.fetchall(\n"
        "        'SELECT rs.id, rs.session_name, rs.total_questions, rs.total_incorrect, '\n"
        "        'FROM review_sessions rs')\n")
    session_before = (
        "def get_review_session(self, i):\n"
        "    return self.fetchone('''SELECT rs.*, ec.exam_name FROM review_sessions rs''')\n")
    through_helper = (
        "def get_review_session(self, i):\n"
        "    return self.fetchone(f'''SELECT rs.*, {self.session_totals_select('rs')}\n"
        "        FROM review_sessions rs''')\n")
    assert _violations([("x.py", calendar_before)]) == ["x.py:get_calendar_range"]
    assert _violations([("x.py", session_before)]) == ["x.py:get_review_session"]
    assert _violations([("x.py", through_helper)]) == []


def test_every_allow_list_entry_still_matches():
    live = set()
    for rel, source in _src_files():
        for func, text, helper in _literals(source):
            if _reads_stored_totals(text, helper):
                live.add((rel, func))
    stale = sorted(k for k in ALLOWED if k not in live)
    assert not stale, f"allow-list entries that match nothing now: {stale}"
