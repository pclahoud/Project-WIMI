"""Who is served, and their settings (#984 Wave 2).

``get_preferences`` and ``get_device_settings`` read their rows directly
rather than through ``get_preferences()`` / ``get_device_settings()``,
because both of those insert a default row when none exists, which the
read-only connection refuses. A missing row is reported as the defaults
with ``stored: false``.
"""
from __future__ import annotations

import dataclasses
from typing import Optional

from mcp_tools._common import call, error, strip_efficiency
from mcp_tools._paging import dump, page_of
from mcp_tools.context import ProfileUnavailable, open_master_read_only, open_served_profile

#: Device-local fields this server never sends. ``pane_last_url`` is the
#: last page the browser pane showed, and a question bank's URL can carry
#: a session token or a student's account in its query string. Anything
#: that looks like a credential is refused by name as well (see
#: :func:`_is_secret`), so a key added to ``device_settings`` later (Wave
#: 6's provider keys) is excluded without anybody remembering to.
#: ``assistant_image_folders`` (#1153, m061) names folders on this computer
#: an assistant may read images from without asking; it is not a
#: ``DEVICE_LOCAL_SETTING_FIELDS`` member either, so it never reaches this
#: read, and it is listed here so that stays true if it ever becomes one.
SECRET_DEVICE_FIELDS = frozenset({"pane_last_url", "assistant_image_folders"})

#: Preference fields that are not settings a student chooses, so
#: ``get_settings_schema`` does not offer them: bookkeeping, a record of
#: what the student has been told, and #146's disabled score.
NOT_PROPOSABLE = frozenset({
    "id", "user_id", "created_at", "updated_at",
    "stt_show_first_use_notice",
    "efficiency_show_confidence_band",
})


def _is_secret(name: str) -> bool:
    lowered = name.lower()
    return name in SECRET_DEVICE_FIELDS or any(
        word in lowered for word in ("secret", "token", "password", "api_key", "apikey"))


def current_profile(ctx) -> dict:
    """Who is served, and which changes the student allows right now.

    #1268: this reply carried ``"read_only": ctx.connection_policy ==
    "read_only"``, which is true on every connection (the reader connection
    is read-only by design; changes go through ``propose()``). Codex took it
    to mean changes were off and refused a change the student had allowed.
    ``changes`` reports the switches ``propose()`` itself reads, fresh, with
    the same methods, so the two cannot disagree."""
    with open_served_profile(ctx) as (served, db):
        anki_read = db.is_assistant_anki_read_enabled()
        changes = {
            # "Let assistants make changes" (m042): WIMI's own changes.
            "wimi": db.is_mcp_write_enabled(),
            # m062: a change in Anki needs its own switch AND the read one.
            "anki": anki_read and db.is_assistant_anki_change_enabled(),
            "anki_reading": anki_read,
        }
    return {
        "user_id": served.user_id,
        "username": served.username,
        "chosen_by": served.chosen_by,
        "transport": ctx.transport,
        "app_data_dir": str(ctx.app_data_dir),
        "changes": changes,
    }


def preferences(db) -> dict:
    """Every ``UserPreferences`` field under its real name (#132), except
    #146's: the efficiency score was retired and Settings no longer offers
    its control, so a client is not told about a setting over nothing."""
    return strip_efficiency(_preferences(db))


def _preferences(db) -> dict:
    from database.models import UserPreferences
    row = db.fetchone("SELECT * FROM user_preferences WHERE user_id = ?",
                      (db.user_id,))
    if row is None:
        values = {
            f.name: f.default for f in dataclasses.fields(UserPreferences)
            if f.default is not dataclasses.MISSING
        }
        return {"stored": False, "user_id": db.user_id, **values}
    prefs = UserPreferences.from_db_row(row)
    return {"stored": True, **{
        f.name: getattr(prefs, f.name)
        for f in dataclasses.fields(UserPreferences) if f.name != "id"
    }}


def device_settings(db) -> dict:
    """This machine's settings for the served profile: only the fields in
    ``DEVICE_LOCAL_SETTING_FIELDS``, minus secrets (#126).

    Keyed on the served device id, never on whatever row is there: a
    ``.wimi`` carries the sending machine's rows too, and only the device
    id predicate keeps them out.
    """
    from database.device_local import DEVICE_LOCAL_SETTING_FIELDS
    from database.models import DeviceSettings
    allowed = [f for f in DEVICE_LOCAL_SETTING_FIELDS if not _is_secret(f)]
    row = db.fetchone("SELECT * FROM device_settings WHERE device_id = ?",
                      (db.device_id(),))
    if row is None:
        defaults = {f.name: f.default for f in dataclasses.fields(DeviceSettings)
                    if f.default is not dataclasses.MISSING}
        return {"stored": False,
                **{name: defaults.get(name) for name in allowed},
                "withheld": sorted(set(DEVICE_LOCAL_SETTING_FIELDS) - set(allowed))}
    settings = DeviceSettings.from_db_row(row)
    return {"stored": True,
            **{name: getattr(settings, name) for name in allowed},
            "withheld": sorted(set(DEVICE_LOCAL_SETTING_FIELDS) - set(allowed))}


def settings_schema() -> dict:
    """The preferences a student sets, with their types, defaults and the
    range or choices ``update_preferences`` enforces."""
    import typing
    from database.device_local import DEVICE_LOCAL_SETTING_FIELDS
    from database.domains.preferences import (
        PREFERENCE_CONSTRAINTS, PREFERENCE_PROPOSABLE_FIELDS,
        PREFERENCE_PROPOSAL_CHOICES)
    from database.models import UserPreferences
    hints = typing.get_type_hints(UserPreferences)
    fields = []
    for f in dataclasses.fields(UserPreferences):
        if f.name in NOT_PROPOSABLE or f.name in DEVICE_LOCAL_SETTING_FIELDS:
            continue
        # #984 Wave 3: exactly what propose_preferences accepts, so a field
        # listed here is never one the proposal refuses.
        if f.name not in PREFERENCE_PROPOSABLE_FIELDS:
            continue
        hint = hints.get(f.name)
        args = [a for a in typing.get_args(hint) if a is not type(None)]
        base = args[0] if args else hint
        item = {
            "name": f.name,
            "type": getattr(base, "__name__", str(base)),
            "nullable": type(None) in typing.get_args(hint),
            "default": None if f.default is dataclasses.MISSING else f.default,
        }
        constraint = PREFERENCE_CONSTRAINTS.get(f.name)
        if isinstance(constraint, tuple):
            item["min"], item["max"] = constraint
        elif isinstance(constraint, list):
            item["choices"] = list(constraint)
        if f.name in PREFERENCE_PROPOSAL_CHOICES:
            item["choices"] = list(PREFERENCE_PROPOSAL_CHOICES[f.name])
        fields.append(item)
    return {
        "fields": fields,
        "device_local": sorted(DEVICE_LOCAL_SETTING_FIELDS),
        "note": ("These are the profile's own preferences, which travel with "
                 "it. Device-local settings belong to one computer and are "
                 "not listed as settable."),
    }


def register(mcp, ctx) -> None:
    @mcp.tool()
    def get_current_profile() -> str:
        """Which profile this server serves, how it was chosen, and which
        changes the student allows now (``changes``: ``wimi`` for WIMI's own
        data, ``anki`` for Anki). A change you are not allowed to make is
        refused with a sentence; you do not need to check first."""
        try:
            return dump(current_profile(ctx))
        except ProfileUnavailable as exc:
            return error(exc.code, str(exc))

    @mcp.tool()
    def list_users(limit: Optional[int] = None, offset: Optional[int] = None) -> str:
        """The profile this server serves, as a one-item list. Other profiles
        in the data folder are not shown: the server chooses the profile, the
        client never does (see get_current_profile)."""
        # Answer 1(a) on #984: an outside client sees only the served
        # profile.
        try:
            served = ctx.profile_resolver()
            with open_master_read_only(ctx.app_data_dir) as master:
                user = master.get_user(user_id=served.user_id)
        except ProfileUnavailable as exc:
            return error(exc.code, str(exc))
        return dump(page_of([{
            "id": served.user_id,
            "username": served.username,
            "display_name": getattr(user, "display_name", None),
            "served": True,
        }], limit, offset))

    @mcp.tool()
    def get_preferences() -> str:
        """The served profile's preferences, every field by its real name.
        These travel with the profile to any computer."""
        return call(ctx, preferences)

    @mcp.tool()
    def get_device_settings() -> str:
        """This computer's settings for the served profile (browser pane
        zoom and split, AnkiConnect, the MCP server's port, speech to text).
        They do not travel with the profile. The browser pane's last address
        is withheld, and so is anything that is a credential; ``withheld``
        names them."""
        return call(ctx, device_settings)

    @mcp.tool()
    def get_settings_schema() -> str:
        """The preferences a student can set, each with its type, default
        and the range or choices WIMI accepts."""
        return call(ctx, lambda db: settings_schema())
