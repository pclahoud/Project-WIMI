"""The user/device split, defined once (#126).

``user_preferences`` used to be one row carrying two incompatible kinds
of setting. ``theme_name`` and the session defaults follow the student to
any machine. ``ankiconnect_host`` — whose default is ``localhost`` —
**denotes a different machine on each device**, so copying it is wrong
even when the two values are byte-identical.

This module is the single definition of which side each setting is on,
and it lives outside ``domains/`` deliberately: the mixins must not
import each other, but ``PreferencesMixin`` and ``DeviceSettingsMixin``
both have to agree about the boundary, and so do the bridge and
``MainWindow``. A column that is device-local in one place and
user-level in another is silent either way, which is exactly the failure
this split exists to prevent.

The **per-source half** of the same split lives in
``device_source_settings``: ``question_sources.name`` and ``url`` are
shared facts about a question bank, while ``pane_desktop_site`` and
``pane_last_opened_at`` are this machine's pane state for it. Those two
are read and written through ``SourcesMixin``, which kept its method
names, so there is no field list here to keep in step.

The **device id** itself is not defined here. It names a machine, so it
lives in the master database's ``app_settings``
(``MasterDatabase.get_device_id``) — per-install, and never packed into
a ``.wimi``.
"""
from __future__ import annotations

from typing import Any, Dict, Tuple

#: Device id used when no machine identity was supplied. Production code
#: always threads one through from ``MasterDatabase.get_device_id()``;
#: this is what a bare ``UserDatabase(...)`` in a test, or a short-lived
#: verify-open during import, gets — so such a connection still has
#: somewhere coherent to read and write.
UNKNOWN_DEVICE_ID = "unknown-device"

#: Reserved device id that m021 parks pre-migration values under until
#: the machine that owns them claims the row. A migration runs against a
#: bare connection and cannot know the device id, because it lives in a
#: different database.
LEGACY_DEVICE_ID = "__pre_m021__"

#: The columns m021 moved out of ``user_preferences``.
#:
#: What is **not** here is as deliberate as what is:
#:
#: * ``pane_open_mode``, ``pane_shortcut_opens`` — stated preferences
#:   with a control in Settings. Each means the same thing on any
#:   machine.
#: * ``pane_default_source_id`` — references a ``question_sources`` row,
#:   and that row travels inside the same snapshot, so the id denotes the
#:   same question bank on the other machine. Contrast
#:   ``ankiconnect_host``, whose identical string denotes a different
#:   machine. That is the test.
#: * ``realtime_update_delay_ms``, the backup policy numbers,
#:   ``anki_cache_refresh_interval_minutes`` — tuning and policy. A
#:   faster machine might want a different delay, but the value is
#:   meaningful everywhere; it does not *denote* a machine.
#: * ``stt_priming_enabled``, ``stt_show_first_use_notice`` (#59) — a
#:   stated preference about decoding, and a record of what the student
#:   has been told about their audio. The notice's wording ("never
#:   leaves *this computer*") invites the opposite reading, but the
#:   column records the student's knowledge, not a machine's state, and
#:   the claim holds on every machine.
DEVICE_LOCAL_SETTING_FIELDS: Tuple[str, ...] = (
    # Browser pane geometry and session state: this machine's display,
    # this machine's window, where this machine was.
    "pane_last_url",
    "pane_split_app_pct",
    "pane_zoom_pct",
    # AnkiConnect names a process on THIS machine.
    "ankiconnect_enabled",
    "anki_integration_enabled",
    "ankiconnect_host",
    "ankiconnect_port",
    # The MCP server binds a TCP port on THIS machine and is auto-started
    # at launch, so whether it runs — and on which port — is a fact about
    # one machine's processes.
    "mcp_server_enabled",
    "mcp_server_port",
    # Whether an MCP client may file proposals (#984 Wave 1, owner's answer
    # 2 on the plan): per computer, beside "Enable MCP Server", because the
    # clients it governs are processes on THIS machine. A profile carried to
    # another computer arrives with writing off there.
    "mcp_write_enabled",
    # Speech-to-text (#59). The microphone id names a piece of hardware
    # plugged into THIS computer; on another machine it selects nothing.
    # The model size names a weights file in THIS machine's
    # ``app_data/models/``, which does not travel -- a profile carrying
    # 'small' onto a machine that only downloaded 'base' names something
    # that is not there. Note the narrowness of that second argument: it
    # is NOT "a faster CPU wants a bigger model", which is the form
    # ``realtime_update_delay_ms`` was rejected on above.
    "stt_model_size",
    "stt_input_device_id",
    # The assistant panel's model (#984 Wave 6, m043). The provider and the
    # model pair with a key kept in THIS computer's credential store and
    # entered on each computer (owner's answer 15), so a choice that arrived
    # from elsewhere would name a key that is not here. A local endpoint
    # names a server process on THIS computer, the ``ankiconnect_host``
    # case. The key itself is in neither database.
    "assistant_provider",
    "assistant_model",
    "assistant_endpoint",
    # The reasoning level sent with each request (#1020, m045). It belongs to
    # the model chosen on THIS computer: a level one model takes, another may
    # refuse with a 400.
    "assistant_reasoning_effort",
    # Find related topics' one-time disclosure (#1007 Wave 2, m044): it named
    # THIS computer's provider, so it is remembered with that choice.
    "relations_disclosure_seen",
    # Whether the in-app assistant may read the question bank pane's page
    # (#1078, m052). The pane's logins and pages are THIS computer's
    # (``app_data/browser_pane/`` does not travel), and the switch is the
    # owner's "behind its own switch, off until you turn it on", on
    # ``mcp_write_enabled``'s reasoning: a profile carried to another
    # computer arrives with reading off there.
    "bank_page_read_enabled",
    # Whether the in-app assistant may act in the question bank pane: navigate,
    # click, type (#1079, m053). Device-local on m052's reasoning: the pane and
    # its logins are THIS computer's, so a profile carried elsewhere arrives
    # with control off there.
    "browser_control_enabled",
    # Whether an assistant may read, and change, the student's Anki (#1203
    # Wave 2, m062; owner's Q8 on #1203: two switches, "No existing
    # switch"). AnkiConnect is a process on THIS computer (the
    # ``ankiconnect_host`` case), so a profile carried elsewhere arrives
    # with both off there.
    "assistant_anki_read_enabled",
    "assistant_anki_change_enabled",
)


def partition_settings(
    fields: Dict[str, Any],
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Split a flat settings dict into ``(user_fields, device_fields)``.

    Callers that accept a mixed bag from the UI — the settings page saves
    every ``data-field`` through one call — use this so neither store
    ever sees a key belonging to the other.
    """
    user_fields: Dict[str, Any] = {}
    device_fields: Dict[str, Any] = {}
    for key, value in fields.items():
        if key in DEVICE_LOCAL_SETTING_FIELDS:
            device_fields[key] = value
        else:
            user_fields[key] = value
    return user_fields, device_fields
