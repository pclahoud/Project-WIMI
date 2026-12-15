"""The folders an assistant may read images from without asking (#1153, m061).

Owner, 2026-12-01 (#1153 comment 15330): a file on this computer is read only
after the student's Allow, and the ask offers to "trust this directory".
The list is device-local and kept away from every general settings path
(plan section 6): not on the dataclass, not a device-local setting field,
refused as a preference proposal, never in the MCP ``get_device_settings``.

Run with: pytest tests/database/test_trusted_image_folders.py --no-cov -v
"""
from __future__ import annotations

import dataclasses
import os
from pathlib import Path

import pytest

from database import UserDatabase
from database.device_local import DEVICE_LOCAL_SETTING_FIELDS
from database.domains.device_settings import TRUSTED_IMAGE_FOLDERS_MAX
from database.exceptions import ValidationError
from database.models import DeviceSettings

pytestmark = pytest.mark.unit

FIELD = "assistant_image_folders"


@pytest.fixture
def db(tmp_path):
    database = UserDatabase(db_path=tmp_path / "t.db", user_id=1,
                            username="trust", device_id="dev-a")
    yield database
    database.close()


@pytest.fixture
def home(tmp_path, monkeypatch):
    folder = tmp_path / "home"
    folder.mkdir()
    monkeypatch.setenv("HOME", str(folder))
    monkeypatch.setenv("USERPROFILE", str(folder))
    return folder


def _folder(base: Path, name: str) -> Path:
    path = base / name
    path.mkdir(parents=True, exist_ok=True)
    return path


def test_a_fresh_profile_trusts_nothing_and_reading_makes_no_row(db):
    db.execute("DELETE FROM device_settings")
    db.conn.commit()
    assert db.get_trusted_image_folders() == []
    assert db.fetchone("SELECT COUNT(*) AS n FROM device_settings")["n"] == 0


def test_a_folder_is_stored_resolved_once(db, home):
    images = _folder(home, "images")
    link = home / "link"
    link.symlink_to(images, target_is_directory=True)
    assert db.add_trusted_image_folder(str(link)) == [os.path.realpath(images)]
    assert db.add_trusted_image_folder(str(images)) == [os.path.realpath(images)]
    assert db.get_trusted_image_folders() == [os.path.realpath(images)]


def test_removing_a_folder(db, home):
    a = os.path.realpath(_folder(home, "a"))
    b = os.path.realpath(_folder(home, "b"))
    db.add_trusted_image_folder(a)
    db.add_trusted_image_folder(b)
    assert db.remove_trusted_image_folder(a) == [b]
    assert db.remove_trusted_image_folder("/not/there") == [b]
    assert db.get_trusted_image_folders() == [b]


def test_a_root_is_refused(db, home):
    root = os.path.abspath(os.sep)
    with pytest.raises(ValidationError, match="whole drive"):
        db.add_trusted_image_folder(root)
    assert db.get_trusted_image_folders() == []


def test_the_home_folder_itself_is_refused(db, home):
    with pytest.raises(ValidationError, match="home folder"):
        db.add_trusted_image_folder(str(home))
    with pytest.raises(ValidationError, match="home folder"):
        db.add_trusted_image_folder("~")
    # A folder inside it is fine.
    assert db.add_trusted_image_folder(str(_folder(home, "Pictures")))


def test_relative_missing_and_app_data_paths_are_refused(db, home, tmp_path):
    with pytest.raises(ValidationError, match="full path"):
        db.add_trusted_image_folder("images")
    with pytest.raises(ValidationError, match="no folder"):
        db.add_trusted_image_folder(str(home / "missing"))
    app_data = _folder(tmp_path, "app_data")
    media = _folder(app_data, "media/user_1_trust")
    with pytest.raises(ValidationError, match="WIMI's own data"):
        db.add_trusted_image_folder(str(media), app_data_dir=app_data)
    assert db.get_trusted_image_folders() == []


def test_at_most_fifty(db, home):
    for i in range(TRUSTED_IMAGE_FOLDERS_MAX):
        db.add_trusted_image_folder(str(_folder(home, f"f{i}")))
    assert len(db.get_trusted_image_folders()) == TRUSTED_IMAGE_FOLDERS_MAX == 50
    with pytest.raises(ValidationError, match="at most 50"):
        db.add_trusted_image_folder(str(_folder(home, "one-more")))
    assert len(db.get_trusted_image_folders()) == 50


def test_it_belongs_to_one_computer(db, home):
    folder = os.path.realpath(_folder(home, "imgs"))
    db.add_trusted_image_folder(folder)
    other = UserDatabase(db_path=Path(db.db_path), user_id=1, username="trust",
                         device_id="dev-b")
    try:
        assert other.get_trusted_image_folders() == []
    finally:
        other.close()


def test_a_malformed_value_trusts_nothing(db):
    db.get_device_settings()
    db.execute(f"UPDATE device_settings SET {FIELD} = 'not json'")
    db.conn.commit()
    assert db.get_trusted_image_folders() == []
    db.execute(f"UPDATE device_settings SET {FIELD} = '{{\"a\": 1}}'")
    db.conn.commit()
    assert db.get_trusted_image_folders() == []


def test_no_general_settings_path_reaches_it(db, home):
    """Not a dataclass field, not a device-local field, so the flat save and
    update_device_settings refuse it; not in get_all_settings."""
    assert FIELD not in {f.name for f in dataclasses.fields(DeviceSettings)}
    assert FIELD not in DEVICE_LOCAL_SETTING_FIELDS
    with pytest.raises(ValidationError):
        db.update_device_settings(**{FIELD: '["/tmp"]'})
    # The flat save routes a non-device field to update_preferences, which
    # has no such column: refused (as an unknown field always is), nothing
    # written.
    with pytest.raises(Exception):
        db.update_settings(**{FIELD: '["/tmp"]'})
    assert FIELD not in db.get_all_settings()
    assert db.get_trusted_image_folders() == []


def test_no_assistant_can_propose_it(db):
    from database.domains.preferences import PREFERENCE_REFUSALS
    assert FIELD in PREFERENCE_REFUSALS
    with pytest.raises(ValidationError, match="no assistant can propose it"):
        db.validate_preference_changes({FIELD: ["/tmp"]})


def test_the_mcp_device_settings_read_never_shows_it(db, home):
    from mcp_tools.profile import SECRET_DEVICE_FIELDS, device_settings
    db.add_trusted_image_folder(str(_folder(home, "secret-images")))
    assert FIELD in SECRET_DEVICE_FIELDS
    reply = device_settings(db)
    assert FIELD not in reply
    assert "secret-images" not in repr(reply)
