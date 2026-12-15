"""User DB migration v46 -- one caption per image (#1031).

Announced on #1031 before it was written ("m046 taken by #1031").

* ``entry_media.caption`` -- nullable TEXT. ``NULL`` means the image has no
  caption, which is every image before this migration. The caption is on
  the image row, not on ``entry_media_mapping``, because the owner decided
  one caption per image (#1031 decision 1): an image shared by several
  entries shows the same caption on each, and editing it on one entry
  changes it everywhere. It is content, so it travels in a ``.wimi``.

No CHECK constraint, on m021's reasoning: ``MediaMixin.update_media_caption``
refuses an over-long caption and stores a blank one as ``NULL``. ``BEGIN``
opens the transaction itself (m036's rule); a rerun changes nothing.
"""
import sqlite3

VERSION = 46
NAME = "image_captions"


def upgrade(conn: sqlite3.Connection) -> None:
    if not conn.in_transaction:
        conn.execute("BEGIN")
    columns = {r[1] for r in conn.execute("PRAGMA table_info(entry_media)")}
    if "caption" not in columns:
        conn.execute("ALTER TABLE entry_media ADD COLUMN caption TEXT")
