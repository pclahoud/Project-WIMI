"""m058: a default error type keeps its identity when renamed (#1142)."""
from __future__ import annotations

import sqlite3

from database.migration_runner import MigrationRunner
from database.migrations.user import MIGRATIONS


def test_registry_has_v58():
    """The registry snapshot moved to m059's test (#1102 Wave 0)."""
    versions = [m.version for m in MIGRATIONS]
    assert versions[versions.index(58) - 1] == 57
    assert {m.version: m.name for m in MIGRATIONS}[58] == "error_type_default_keys"


def _at(path, top):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    MigrationRunner(conn, registry=[m for m in MIGRATIONS if m.version <= top],
                    scope="user").apply_pending()
    return conn


def _insert(conn, name, parent=None, group=False):
    return conn.execute(
        "INSERT INTO tags (exam_context, tag_name, tag_category, color_hex,"
        " is_active, parent_id, is_group) VALUES (NULL, ?, 'other', '#000000',"
        " 1, ?, ?)", (name, parent, 1 if group else 0)).lastrowid


def test_the_backfill_claims_only_shipped_names_in_shipped_places(tmp_path):
    path = tmp_path / "f.db"
    conn = _at(path, 57)
    try:
        knowledge = _insert(conn, "Knowledge Issues", group=True)
        gap = _insert(conn, "Knowledge Gap", knowledge)
        renamed = _insert(conn, "Didn't know it", knowledge)     # was Memory Failure
        mine = _insert(conn, "My own type", knowledge)
        stray = _insert(conn, "Careless Mistake")                 # top level, not in its group
        conn.commit()
    finally:
        conn.close()

    conn = _at(path, 58)
    try:
        keys = {r["id"]: r["default_key"] for r in conn.execute(
            "SELECT id, default_key FROM tags")}
        assert keys[knowledge] == "group:Knowledge Issues"
        assert keys[gap] == "type:Knowledge Gap"
        assert keys[renamed] is None and keys[mine] is None
        assert keys[stray] is None, "a shipped name outside its group is not the default"
        # Unique where set: a second row cannot take a key.
        try:
            conn.execute("UPDATE tags SET default_key = 'type:Knowledge Gap' WHERE id = ?",
                         (mine,))
        except sqlite3.IntegrityError:
            pass
        else:
            raise AssertionError("default_key is not unique")
    finally:
        conn.close()


def test_a_rerun_changes_nothing(tmp_path):
    conn = _at(tmp_path / "f.db", 58)
    try:
        from database.migrations.user import m058_error_type_default_keys as m058
        m058.upgrade(conn)
        conn.commit()
        cols = [r[1] for r in conn.execute("PRAGMA table_info(tags)")]
        assert cols.count("default_key") == 1
    finally:
        conn.close()
