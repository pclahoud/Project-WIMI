"""User DB migration v61 -- the folders an assistant may read images from without asking, per computer (#1153).

Owner, 2026-12-01 (#1153 comment 15330): an assistant may add an image to an
entry from a file on this computer, and WIMI asks each time, with an option
to "trust this directory". This column holds the folders the student has
trusted.

* ``assistant_image_folders`` -- TEXT NOT NULL, DEFAULT ``'[]'``: a JSON list
  of absolute folder paths. Device-local, because a path names a folder on
  THIS computer; the rows travel in a ``.wimi`` keyed by the sending
  computer's device id and are ignored everywhere else, which is
  ``device_settings``' existing rule.

It is deliberately kept away from every general settings path: it is not on
the ``DeviceSettings`` dataclass, not in ``DEVICE_LOCAL_SETTING_FIELDS``
(so neither ``update_device_settings`` nor the Settings page's flat save can
write it), refused as a preference proposal, and withheld from the MCP
``get_device_settings``. Only ``DeviceSettingsMixin``'s three trusted-folder
methods touch it.

No CHECK constraint, on m021's reasoning: the methods validate. ``BEGIN``
opens the transaction itself (m036's rule); a rerun changes nothing.
"""
import sqlite3

VERSION = 61
NAME = "assistant_image_folders"


def upgrade(conn: sqlite3.Connection) -> None:
    if not conn.in_transaction:
        conn.execute("BEGIN")
    columns = {r[1] for r in conn.execute("PRAGMA table_info(device_settings)")}
    if "assistant_image_folders" not in columns:
        conn.execute("ALTER TABLE device_settings ADD COLUMN "
                     "assistant_image_folders TEXT NOT NULL DEFAULT '[]'")
