"""User DB migration v44 -- the related-topics disclosure, per computer (#1007 Wave 2).

Announced on #1007 before it was written (comment #13725).

#1007's decision 4: when *Find related topics* asks a HOSTED provider (an
Anthropic account, or an OpenAI-compatible service), the first press on this
computer says, before anything is sent, that the entry's explanation and the
exam's subject names go to that provider under the student's key. The
student's Continue is remembered here, so the question is asked once.

* ``relations_disclosure_seen`` -- ``0`` until the student presses Continue
  on this computer, then ``1``. Device-local (#126/#129's test: does the
  value denote a machine?) because the provider it discloses is a
  device-local choice (m043): a profile carried to another computer may be
  talking to a different provider there, or to none.

``saveAssistantSettings`` clears it when the provider or its address changes,
because the sentence the student agreed to named the old one.

No CHECK constraint, on m021's reasoning. ``BEGIN`` opens the transaction
itself (m036's rule); a rerun changes nothing.
"""
import sqlite3

VERSION = 44
NAME = "relations_disclosure"


def upgrade(conn: sqlite3.Connection) -> None:
    if not conn.in_transaction:
        conn.execute("BEGIN")
    columns = {r[1] for r in conn.execute("PRAGMA table_info(device_settings)")}
    if "relations_disclosure_seen" not in columns:
        conn.execute("ALTER TABLE device_settings ADD COLUMN "
                     "relations_disclosure_seen INTEGER NOT NULL DEFAULT 0")
