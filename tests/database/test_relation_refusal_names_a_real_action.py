"""A relation refusal may only name an action that exists (#484, #174, #1007).

History, because this file has pointed both ways. `create_subject_relation`
refused a duplicate with *"Those two subjects already carry a relation in that
direction. **Edit or remove it** rather than stating it twice."* while **there
was no edit** at any layer (#484). The fix named Remove only, and a guard
asserted the absence of an update path so the wording could not go stale
silently.

#1007 Wave 4b built relation editing (owner's decision, #1007 comment 13665):
`update_subject_relation`, the `updateSubjectRelation` slot, its JS wrapper and
an **Edit** action beside Remove on every row. So the refusals name Edit again,
and the absence guard is replaced by the opposite one: every layer the
refusals send a student to must exist, and the edit must work on the very row
a duplicate refusal points at.

#174's rule -- a message may not direct a press when nothing is pressable --
applies to a message as much as to a button.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.database

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
RELATIONS = REPO_ROOT / "src" / "database" / "domains" / "relations.py"
BRIDGE = REPO_ROOT / "src" / "app" / "bridge_domains" / "relations.py"

#: Four refusals carry these markers: the untyped and typed duplicates in
#: `create_subject_relation`, a clash raised while confirming a proposal, and
#: a clash raised while editing a relation (#1007).
_DUPLICATE_MARKER = "already carry a relation"
_TYPED_MARKER = "are already related by"


def _source(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _refusal_blocks(src: str) -> list[str]:
    """The ValidationError bodies that refuse a duplicate.

    Taken as whole `raise ValidationError(...)` calls rather than by line, so a
    message split across concatenated strings is read entire. A line-wise read
    would see one fragment of the typed variant and miss the rest -- the same
    shape as #548's grep.
    """
    blocks = []
    for m in re.finditer(r"raise ValidationError\(", src):
        depth, i = 0, m.end() - 1
        while i < len(src):
            if src[i] == "(":
                depth += 1
            elif src[i] == ")":
                depth -= 1
                if depth == 0:
                    break
            i += 1
        body = src[m.end():i]
        if _DUPLICATE_MARKER in body or _TYPED_MARKER in body:
            blocks.append(body)
    return blocks


def test_every_duplicate_refusal_names_a_real_action():
    """All four, read as whole `raise` calls.

    1. the untyped duplicate in ``create_subject_relation`` (#484's subject);
    2. the typed duplicate in the same method;
    3. a clash found while confirming a proposal, in
       ``confirm_subject_relation``;
    4. a clash found while editing one, in ``update_subject_relation``
       (#1007), whose own suggestion-in-the-way variant carries no marker
       because it names Confirm and Reject instead.

    The count is pinned so a fifth fails here and gets read, rather than
    inheriting whatever wording it was written with.
    """
    blocks = _refusal_blocks(_source(RELATIONS))

    assert len(blocks) == 4, (
        f"expected four duplicate refusals, found {len(blocks)}. A new one "
        "needs the same treatment; a missing one may have been reworded past "
        "this reader rather than removed"
    )
    for body in blocks:
        assert "edit" in body.lower(), (
            f"the refusal must name the edit that now exists: {body!r}")
        assert "write it again" not in body, (
            f"remove-and-rewrite is no longer the only route (#1007): {body!r}")


def test_the_edit_the_refusals_name_exists_at_every_layer():
    """Replaces #484's ``test_there_is_still_no_way_to_edit_a_relation``.

    If any of these goes, the refusals above are naming a control that does
    not exist again, which is #484 exactly.
    """
    relations = _source(RELATIONS)
    bridge = _source(BRIDGE)
    wrapper = _source(REPO_ROOT / "src" / "web" / "js" / "api" / "relations.js")
    panel = _source(REPO_ROOT / "src" / "web" / "js" / "subject_relations.js")

    assert "def update_subject_relation" in relations
    assert "def updateSubjectRelation" in bridge
    assert "api.updateSubjectRelation = " in wrapper
    assert "deep-dive-relation-edit-" in panel, (
        "the relations list must offer Edit on a row")


def test_a_duplicate_refusal_points_at_a_row_the_edit_can_change(tmp_path):
    """Behaviour, not names: hit the refusal, then do what it says."""
    from database.exceptions import ValidationError
    from database.user_db import UserDatabase

    db = UserDatabase(db_path=tmp_path / "u.db", user_id=1, username="u")
    try:
        exam = db.create_exam_context("USMLE").id
        causes = next(t["id"] for t in db.get_relation_types(exam)
                      if t["label"] == "causes")
        ids = []
        for name in ("A", "B"):
            ids.append(db.execute(
                "INSERT INTO subject_nodes (exam_context, name, level_type, "
                "status) VALUES ('USMLE', ?, 'Topic', 'active')", (name,)
            ).lastrowid)
        db.conn.commit()
        first = db.create_subject_relation(
            ids[0], ids[1], "First.", relation_type_id=causes)

        with pytest.raises(ValidationError, match="Edit it"):
            db.create_subject_relation(
                ids[0], ids[1], "Second.", relation_type_id=causes)

        edited = db.update_subject_relation(first["id"], reason="Second.")
        assert edited["reason"] == "Second."
    finally:
        db.close()
