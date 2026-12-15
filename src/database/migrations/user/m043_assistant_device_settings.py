"""User DB migration v43 -- the assistant panel's model settings (#984 Wave 6).

Announced on #984 before it was written (m043 reserved for Wave 6).

The in-app assistant panel talks to a model the student picks (owner's
decision 5 on #984): a hosted provider with the student's own key, or a
model server on this computer. Three facts about that choice are stored,
all device-local (#126/#129's test: does the value denote a machine?):

* ``assistant_provider`` -- ``'anthropic'``, ``'openai'`` (a hosted
  OpenAI-compatible service) or ``'local'`` (an OpenAI-compatible server on
  this computer). NULL until the student chooses. Device-local because the
  key it pairs with lives in THIS computer's credential store and is entered
  on each computer (owner's answer 15): a profile arriving elsewhere with
  'anthropic' chosen and no key there would be a choice that cannot work.
* ``assistant_model`` -- the model id the provider is asked for. Travels
  with the provider choice it belongs to, so it is device-local too.
* ``assistant_endpoint`` -- the base address of an OpenAI-compatible
  server. For ``'local'`` it names a process on THIS computer (the
  ``ankiconnect_host`` case); for ``'openai'`` it may name a compatible
  host other than the default.

The KEY is deliberately not here, nor anywhere in either database: both
``user_preferences`` and ``device_settings`` ride inside a ``.wimi``
(device rows keyed to the sender's device, but present). It lives in the
operating system's credential store (``app.assistant.keystore``).

No CHECK constraints, on m021's reasoning: a bad stored value must be a
value the settings code refuses or ignores, never a failed migration.
``BEGIN`` opens the transaction itself (m036's rule); a rerun changes nothing.
"""
import sqlite3

VERSION = 43
NAME = "assistant_device_settings"

_COLUMNS = (
    ("assistant_provider", "TEXT"),
    ("assistant_model", "TEXT"),
    ("assistant_endpoint", "TEXT"),
)


def upgrade(conn: sqlite3.Connection) -> None:
    if not conn.in_transaction:
        conn.execute("BEGIN")
    columns = {r[1] for r in conn.execute("PRAGMA table_info(device_settings)")}
    for name, decl in _COLUMNS:
        if name not in columns:
            conn.execute(f"ALTER TABLE device_settings ADD COLUMN {name} {decl}")
