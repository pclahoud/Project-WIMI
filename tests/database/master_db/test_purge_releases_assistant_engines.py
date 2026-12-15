"""A purged profile takes its plan-engine sign-in and folders with it (#1193 Wave 2).

``permanently_delete_expired_users(on_purged=...)`` calls back with the
profile's uuid once its row is gone, and ``app.main`` passes
``engine_signin.release_profile``. The callback is skipped while another
profile row carries the same uuid (two installs of one archive, #124), and a
failure in it never undoes the delete.

Measured before this change, 2026-12-11: the purge removed nothing from the
credential store, not even a profile's API key, so "do what the purge does
with the keys" (the plan's wording) would have removed nothing. The Wave 2
test list asks for the sign-in to go, so it goes; the API keys are unchanged.
"""
from __future__ import annotations

from app.assistant import engine_signin as es
from app.main import _release_assistant_engines
from tests.app._engine_fakes import FAKE_TOKEN, fake_keystore


def _deleted_profile(master_db, username, uuid, *, days_ago=20):
    user = master_db.create_user(username=username, display_name=username)
    master_db.ensure_user_database(user.id)
    master_db.record_profile_uuid(user.id, uuid)
    master_db.soft_delete_user(user.id)
    master_db.confirm_user_deletion(user.id)
    with master_db.transaction():
        master_db.execute(
            "UPDATE users SET soft_deleted_at = datetime('now', ?) WHERE id = ?",
            (f"-{days_ago} days", user.id))
    return user


def test_the_callback_gets_the_purged_profiles_uuid(master_db, admin_user):
    user = _deleted_profile(master_db, "sam", "uuid-sam")
    seen = []
    assert master_db.permanently_delete_expired_users(on_purged=seen.append) == [user.id]
    assert seen == ["uuid-sam"]


def test_a_second_copy_of_the_same_profile_keeps_its_sign_in(master_db, admin_user):
    _deleted_profile(master_db, "sam", "uuid-shared")
    other = master_db.create_user(username="sam_2", display_name="sam")
    master_db.record_profile_uuid(other.id, "uuid-shared")
    seen = []
    master_db.permanently_delete_expired_users(on_purged=seen.append)
    assert seen == []


def test_a_failing_callback_does_not_undo_the_delete(master_db, admin_user):
    user = _deleted_profile(master_db, "sam", "uuid-sam")

    def boom(uuid):
        raise RuntimeError("store locked")

    assert master_db.permanently_delete_expired_users(on_purged=boom) == [user.id]
    assert master_db.get_user(user.id) is None


def test_inside_the_grace_period_nothing_is_released(master_db, admin_user):
    _deleted_profile(master_db, "sam", "uuid-sam", days_ago=1)
    seen = []
    assert master_db.permanently_delete_expired_users(on_purged=seen.append) == []
    assert seen == []


def test_the_release_removes_the_profiles_own_and_keeps_the_computers(tmp_path, monkeypatch):
    store, raw = fake_keystore()
    store.set("uuid-sam", "claude_plan", "own")
    store.set("computer:dev", "claude_plan", FAKE_TOKEN)
    folder = es.profile_dir(tmp_path, "uuid-sam", "codex")
    folder.mkdir(parents=True)
    (folder / "auth.json").write_text("own")
    monkeypatch.setattr("app.assistant.keystore.KeyStore", lambda: store)
    master = type("Master", (), {"data_dir": tmp_path})()
    _release_assistant_engines(master, "uuid-sam")
    assert not es.profile_root(tmp_path, "uuid-sam").exists()
    assert list(raw) == [("WIMI assistant", "computer:dev:claude_plan")]
