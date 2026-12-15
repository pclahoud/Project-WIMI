"""Device-local settings, and the profile's own identifier (#126, #129).

Two identifiers with **opposite travel rules** meet in this module, and
swapping them would be a quiet, serious bug:

======================  =========================================
identifier              must it travel with a profile?
======================  =========================================
device id               **No.** It names the machine. It lives in
                        the master database's ``app_settings``
                        (``MasterDatabase.get_device_id``), which
                        is per-install and never packed into a
                        ``.wimi``. This module only *consumes* it.
profile uuid            **Yes.** It names the profile. It lives in
                        ``profile_identity`` in this database, so
                        it survives export, import, rename and
                        re-install for free.
======================  =========================================

``ankiconnect_host = 'localhost'`` is the canonical argument for the
first row: it **denotes a different machine on each device**, so copying
it is wrong even when the two values are byte-identical.

**How a profile behaves on a machine it has never met.** It finds no
``device_settings`` row for that machine's device id, so it takes the
schema defaults. Rows belonging to other devices travel along inside the
snapshot and are simply ignored. That is self-healing, needs no master
involvement, and is precisely the behaviour the issue asks for.

**The legacy columns are still on ``user_preferences``.** m021 leaves
them rather than rebuilding two tables of real user data for columns
that, once nothing reads them, are inert. The guard that matters is
here and in ``PreferencesMixin``: the moved fields are gone from the
``UserPreferences`` dataclass, and ``update_preferences`` raises rather
than writing one.
"""
from __future__ import annotations

from typing import Any, Dict, List

from ..device_local import (
    DEVICE_LOCAL_SETTING_FIELDS,
    LEGACY_DEVICE_ID,
    UNKNOWN_DEVICE_ID,
    partition_settings,
)
from ..exceptions import ValidationError
from ..models import DeviceSettings

#: The only values ``device_settings.ankiconnect_host`` may take (#784
#: decision 4). m021's default is ``'localhost'``.
_ANKICONNECT_HOSTS = ("localhost", "127.0.0.1")

#: The assistant panel's provider kinds (#984 Wave 6, m043): a hosted
#: Anthropic account, a hosted OpenAI-compatible service, or an
#: OpenAI-compatible server on this computer; and since #1193 Wave 2 the
#: student's own Claude or ChatGPT plan. m043 declares no CHECK, so adding a
#: kind needs no migration.
ASSISTANT_PROVIDERS = ("anthropic", "openai", "local", "claude_plan", "chatgpt_plan")

#: The reasoning levels Settings -> Assistant offers (#1020, m045). NULL is
#: "Model's default" and sends nothing. ``none`` exists only for
#: OpenAI-compatible servers: current Claude models cannot stop thinking, and
#: Anthropic's ``output_config.effort`` has no such value. A test ties this to
#: ``app.assistant.providers.REASONING_LEVELS``.
ASSISTANT_REASONING_LEVELS = ("none", "low", "medium", "high")

ANTHROPIC_NO_REASONING_OFF = (
    "Claude models cannot turn reasoning off. Choose Low, or Model's default.")

#: Longest model id or endpoint stored. Generous; it exists so a pasted
#: paragraph is refused rather than kept.
_ASSISTANT_TEXT_MAX = 300

#: Settings copy promises that "A local model sends nothing off this
#: computer" (#984 Wave 6, plan design item 4: v1 talks to an endpoint on
#: localhost), so the 'local' kind takes only a loopback address -- the
#: ankiconnect_host precedent. A server elsewhere is an "OpenAI-compatible
#: service", which shows the disclosure.
LOCAL_ENDPOINT_MESSAGE = (
    "A model on this computer must be at an address on this computer "
    "(localhost, 127.0.0.1 or ::1). For a server on another computer, choose "
    "\"An OpenAI-compatible service\" instead.")


#: The most folders a student may trust for an assistant's image reads
#: (#1153, m061). Trust is given one ask at a time, so a long list means a
#: list nobody reads any more.
TRUSTED_IMAGE_FOLDERS_MAX = 50


def _folder_list(value: Any) -> List[str]:
    """m061's JSON list as a list of strings; anything else is no folders."""
    import json
    try:
        parsed = json.loads(value) if value else []
    except (TypeError, ValueError):
        return []
    if not isinstance(parsed, list):
        return []
    return [f for f in parsed if isinstance(f, str) and f]


def _is_within(path: str, folder: str) -> bool:
    """Whether the resolved ``path`` is ``folder`` or inside it."""
    import os
    path, folder = os.path.normcase(path), os.path.normcase(folder)
    try:
        return os.path.commonpath([path, folder]) == folder
    except ValueError:  # different drives on Windows
        return False


def is_loopback_endpoint(endpoint: str) -> bool:
    """True when ``endpoint``'s host is this computer."""
    import ipaddress
    from urllib.parse import urlsplit
    try:
        host = urlsplit(endpoint).hostname
    except ValueError:
        return False
    if not host:
        return False
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class DeviceSettingsMixin:
    """Mixin for device-local settings + profile identity. Composed into UserDatabase."""

    # Instance flag, declared on the class so a mixin needs no __init__.
    _legacy_device_rows_claimed = False

    # ------------------------------------------------------------------
    # Identity
    # ------------------------------------------------------------------

    def device_id(self) -> str:
        """This machine's device id, as handed to ``UserDatabase``.

        Resolved at call time, never captured: the id is supplied by the
        master database and a profile switch rebuilds the user database
        around it.
        """
        return getattr(self, "_device_id", None) or UNKNOWN_DEVICE_ID

    def get_profile_uuid(self) -> str:
        """This profile's stable identifier (#129).

        Minted by m021 and never re-minted. The defensive re-mint below
        covers a database that somehow reached here without the row —
        a mint is strictly better than returning ``None`` to a caller
        that is about to record an identity somewhere.
        """
        row = self.fetchone(
            "SELECT profile_uuid FROM profile_identity WHERE id = 1"
        )
        if row and row["profile_uuid"]:
            return str(row["profile_uuid"])

        import uuid as _uuid

        minted = str(_uuid.uuid4())
        with self.transaction():
            self.execute(
                "INSERT OR IGNORE INTO profile_identity (id, profile_uuid) "
                "VALUES (1, ?)",
                (minted,),
            )
        row = self.fetchone(
            "SELECT profile_uuid FROM profile_identity WHERE id = 1"
        )
        return str(row["profile_uuid"]) if row else minted

    # ------------------------------------------------------------------
    # The one-time handover from the pre-m021 world
    # ------------------------------------------------------------------

    def _claim_legacy_device_rows(self) -> None:
        """Re-key m021's handover rows onto this machine, exactly once.

        A migration cannot know the device id — it lives in a different
        database — so m021 parks the values it moved under
        ``LEGACY_DEVICE_ID``. They belong to the machine that ran the
        migration, and that machine is this process, microseconds later.
        Re-keying them here means a second machine opening the same
        profile can never inherit them.

        Idempotent and cheap; guarded by an instance flag so it costs two
        UPDATEs per opened database rather than two per read.
        """
        if self._legacy_device_rows_claimed:
            return
        self._legacy_device_rows_claimed = True

        device = self.device_id()
        if device == LEGACY_DEVICE_ID:
            return

        with self.transaction():
            # If this device already has a row, the handover is stale —
            # drop it rather than fail the UNIQUE index.
            mine = self.fetchone(
                "SELECT id FROM device_settings WHERE device_id = ?", (device,)
            )
            if mine:
                self.execute(
                    "DELETE FROM device_settings WHERE device_id = ?",
                    (LEGACY_DEVICE_ID,),
                )
            else:
                self.execute(
                    "UPDATE device_settings SET device_id = ? WHERE device_id = ?",
                    (device, LEGACY_DEVICE_ID),
                )

            self.execute(
                "DELETE FROM device_source_settings "
                "WHERE device_id = ? AND source_id IN ("
                "  SELECT source_id FROM device_source_settings WHERE device_id = ?"
                ")",
                (LEGACY_DEVICE_ID, device),
            )
            self.execute(
                "UPDATE device_source_settings SET device_id = ? WHERE device_id = ?",
                (device, LEGACY_DEVICE_ID),
            )

    # ------------------------------------------------------------------
    # device_settings
    # ------------------------------------------------------------------

    def get_device_settings(self) -> DeviceSettings:
        """Settings for this machine, creating the row on first use."""
        self._claim_legacy_device_rows()

        row = self.fetchone(
            "SELECT * FROM device_settings WHERE device_id = ?",
            (self.device_id(),),
        )
        if row:
            return DeviceSettings.from_db_row(row)
        return self.create_default_device_settings()

    def ankiconnect_port_of_device(self) -> int:
        """This computer's AnkiConnect port, read without creating its row,
        so an MCP server can ask on a read-only connection (#1203). No row,
        or no port, means AnkiConnect's default, 8765."""
        row = self.fetchone(
            "SELECT ankiconnect_port FROM device_settings WHERE device_id = ?",
            (self.device_id(),),
        )
        return int(row['ankiconnect_port']) if row and row['ankiconnect_port'] else 8765

    def is_mcp_write_enabled(self) -> bool:
        """Whether this computer lets MCP clients file proposals (#984).

        Reads the column and nothing else -- never creates this machine's
        row, unlike :meth:`get_device_settings` -- so the MCP server can ask
        on a read-only connection, fresh on every call. No row means the
        default: off.
        """
        row = self.fetchone(
            "SELECT mcp_write_enabled FROM device_settings WHERE device_id = ?",
            (self.device_id(),),
        )
        return bool(row and row['mcp_write_enabled'])

    def is_bank_page_read_enabled(self) -> bool:
        """Whether this computer lets the in-app assistant read the question
        bank pane's page (#1078). Like :meth:`is_mcp_write_enabled`: reads
        the column and nothing else, never creates the row, so the MCP
        server asks on a read-only connection, fresh on every call. No row
        means the default: off."""
        row = self.fetchone(
            "SELECT bank_page_read_enabled FROM device_settings WHERE device_id = ?",
            (self.device_id(),),
        )
        return bool(row and row['bank_page_read_enabled'])

    def is_browser_control_enabled(self) -> bool:
        """Whether this computer lets the in-app assistant act in the
        question bank pane (#1079): navigate, click, type, press keys. Reads
        the column and nothing else, never creates the row, like
        :meth:`is_bank_page_read_enabled`. No row means the default: off."""
        row = self.fetchone(
            "SELECT browser_control_enabled FROM device_settings WHERE device_id = ?",
            (self.device_id(),),
        )
        return bool(row and row['browser_control_enabled'])

    def is_assistant_anki_read_enabled(self) -> bool:
        """Whether this computer lets an assistant read the student's Anki
        (#1203, m062). Reads the column and nothing else, never creates the
        row, like :meth:`is_browser_control_enabled`, so the MCP server asks
        on a read-only connection, fresh on every call. No row means off.
        Neither ``anki_integration_enabled`` nor ``mcp_write_enabled`` is
        consulted (owner, Q8 on #1203: "No existing switch")."""
        row = self.fetchone(
            "SELECT assistant_anki_read_enabled FROM device_settings WHERE device_id = ?",
            (self.device_id(),),
        )
        return bool(row and row['assistant_anki_read_enabled'])

    def is_assistant_anki_change_enabled(self) -> bool:
        """Whether this computer lets an assistant change the student's Anki
        (#1203, m062): the change switch's own column only. A change also
        needs :meth:`is_assistant_anki_read_enabled` (it starts with a
        read); the tools ask both. Never creates the row; no row means off."""
        row = self.fetchone(
            "SELECT assistant_anki_change_enabled FROM device_settings WHERE device_id = ?",
            (self.device_id(),),
        )
        return bool(row and row['assistant_anki_change_enabled'])

    # ------------------------------------------------------------------
    # Folders an assistant may read images from without asking (#1153, m061)
    # ------------------------------------------------------------------

    def get_trusted_image_folders(self) -> List[str]:
        """The folders on this computer the student trusted, from an
        assistant's ask to read an image file (#1153, owner: "ask each time,
        with a trust this directory"). Reads the column and nothing else,
        never creates the row, like :meth:`is_browser_control_enabled`, so
        the MCP server asks on a read-only connection. No row, or a value
        that is not a JSON list, means none."""
        row = self.fetchone(
            "SELECT assistant_image_folders FROM device_settings WHERE device_id = ?",
            (self.device_id(),),
        )
        return _folder_list(row['assistant_image_folders'] if row else None)

    def add_trusted_image_folder(self, folder: str, *,
                                 app_data_dir: Any = None) -> List[str]:
        """Trust ``folder`` on this computer and return the list.

        Called only from the student's own press on *Allow, and trust this
        folder* (#1153 Wave 4), with the folder of the file that was asked
        about. The folder is stored resolved (``os.path.realpath``). Refused
        with a sentence: a path that is not an existing absolute folder, a
        filesystem root, the home folder itself, anything inside
        ``app_data_dir`` (WIMI's own data, when the caller names it), and a
        51st folder. Trusting a folder already trusted changes nothing.
        """
        import json
        import os
        if not isinstance(folder, str) or not folder.strip():
            raise ValidationError("Name a folder to trust.")
        raw = os.path.expanduser(folder.strip())
        if not os.path.isabs(raw):
            raise ValidationError(
                f"A trusted folder must be a full path, not {folder!r}.")
        real = os.path.realpath(raw)
        if not os.path.isdir(real):
            raise ValidationError(f"There is no folder at {real}.")
        if os.path.dirname(real) == real:
            raise ValidationError(
                "WIMI does not trust a whole drive. Trust the folder the images are in.")
        home = os.path.realpath(os.path.expanduser("~"))
        if os.path.normcase(real) == os.path.normcase(home):
            raise ValidationError(
                "WIMI does not trust your whole home folder. Trust the folder "
                "the images are in.")
        if app_data_dir is not None and _is_within(real, os.path.realpath(str(app_data_dir))):
            raise ValidationError(
                "That folder is part of WIMI's own data, so WIMI does not read "
                "images from it.")
        folders = self.get_trusted_image_folders()
        if any(os.path.normcase(f) == os.path.normcase(real) for f in folders):
            return folders
        if len(folders) >= TRUSTED_IMAGE_FOLDERS_MAX:
            raise ValidationError(
                f"WIMI trusts at most {TRUSTED_IMAGE_FOLDERS_MAX} folders. Remove "
                f"one in Settings, Assistant, first.")
        folders.append(real)
        self._write_trusted_image_folders(json.dumps(folders))
        return folders

    def remove_trusted_image_folder(self, folder: str) -> List[str]:
        """Stop trusting ``folder`` (as the list names it) on this computer,
        and return the list. A folder not in the list changes nothing."""
        import json
        folders = self.get_trusted_image_folders()
        kept = [f for f in folders if f != folder]
        if len(kept) != len(folders):
            self._write_trusted_image_folders(json.dumps(kept))
        return kept

    def _write_trusted_image_folders(self, value: str) -> None:
        self.get_device_settings()  # this machine's row, made on first use
        with self.transaction():
            self.execute(
                "UPDATE device_settings SET assistant_image_folders = ?,"
                " updated_at = CURRENT_TIMESTAMP WHERE device_id = ?",
                (value, self.device_id()))

    def create_default_device_settings(self) -> DeviceSettings:
        """Insert this machine's row with the schema defaults."""
        with self.transaction():
            self.execute(
                "INSERT OR IGNORE INTO device_settings (device_id) VALUES (?)",
                (self.device_id(),),
            )
        row = self.fetchone(
            "SELECT * FROM device_settings WHERE device_id = ?",
            (self.device_id(),),
        )
        return DeviceSettings.from_db_row(row)

    def update_device_settings(self, **kwargs) -> DeviceSettings:
        """Update this machine's settings.

        Validation mirrors ``update_preferences`` — the ranges did not
        change when the columns moved, they just moved with them. m021
        deliberately puts no CHECK constraints on these columns: an
        out-of-range legacy value must be a value to clamp, not a failed
        migration and an app that will not open.
        """
        settings = self.get_device_settings()

        validated_fields = {
            "pane_zoom_pct": (25, 500),
            "pane_split_app_pct": (5, 95),
            "ankiconnect_port": (1000, 65535),
            "mcp_server_port": (1024, 65535),
        }

        updates: List[str] = []
        params: List[Any] = []
        assistant_new: Dict[str, Any] = {}
        for field, value in kwargs.items():
            if field not in DEVICE_LOCAL_SETTING_FIELDS:
                raise ValidationError(
                    f"'{field}' is not a device-local setting. User-level "
                    f"preferences go through update_preferences()."
                )
            if field == "ankiconnect_host" and value is None:
                raise ValidationError("ankiconnect_host cannot be empty")
            if field == "ankiconnect_host" and value not in _ANKICONNECT_HOSTS:
                # Owner, #784 decision 4: AnkiConnect is loopback only and
                # the host is not exposed. The client dials 127.0.0.1
                # whatever this says; refusing anything else here keeps the
                # stored value from claiming a connection WIMI never makes.
                raise ValidationError(
                    "ankiconnect_host must be this computer "
                    "('localhost' or '127.0.0.1'); WIMI talks to Anki only "
                    "on this machine."
                )
            if field == "assistant_provider" and value is not None \
                    and value not in ASSISTANT_PROVIDERS:
                raise ValidationError(
                    "assistant_provider must be one of "
                    + ", ".join(ASSISTANT_PROVIDERS))
            if field in ("assistant_model", "assistant_endpoint"):
                if value is not None and not isinstance(value, str):
                    raise ValidationError(f"{field} must be text")
                if value is not None:
                    value = value.strip() or None
                if value is not None and len(value) > _ASSISTANT_TEXT_MAX:
                    raise ValidationError(f"{field} is too long")
            if field == "assistant_endpoint" and value is not None \
                    and not value.lower().startswith(("http://", "https://")):
                raise ValidationError(
                    "The address must start with http:// or https://")
            if field == "assistant_reasoning_effort" and value is not None \
                    and value not in ASSISTANT_REASONING_LEVELS:
                raise ValidationError(
                    "assistant_reasoning_effort must be one of "
                    + ", ".join(ASSISTANT_REASONING_LEVELS))
            if field in ("assistant_provider", "assistant_endpoint",
                         "assistant_reasoning_effort"):
                assistant_new[field] = value
            constraint = validated_fields.get(field)
            if constraint is not None and value is not None:
                low, high = constraint
                if not (low <= value <= high):
                    raise ValidationError(
                        f"{field} must be between {low} and {high}"
                    )
            updates.append(f"{field} = ?")
            params.append(value)

        if assistant_new:
            provider = assistant_new.get("assistant_provider",
                                         settings.assistant_provider)
            endpoint = assistant_new.get("assistant_endpoint",
                                         settings.assistant_endpoint)
            if provider == "local" and endpoint is not None \
                    and not is_loopback_endpoint(endpoint):
                raise ValidationError(LOCAL_ENDPOINT_MESSAGE)
            reasoning = assistant_new.get("assistant_reasoning_effort",
                                          settings.assistant_reasoning_effort)
            if provider == "anthropic" and reasoning == "none":
                raise ValidationError(ANTHROPIC_NO_REASONING_OFF)

        if not updates:
            return settings

        updates.append("updated_at = CURRENT_TIMESTAMP")
        params.append(self.device_id())

        with self.transaction():
            self.execute(
                f"UPDATE device_settings SET {', '.join(updates)} "
                f"WHERE device_id = ?",
                tuple(params),
            )

        return self.get_device_settings()

    # ------------------------------------------------------------------
    # The merged view the UI works in
    # ------------------------------------------------------------------

    def get_all_settings(self) -> Dict[str, Any]:
        """User preferences and this machine's device settings, merged.

        The split is a *storage and travel* property, not something the
        settings page has any reason to model, so the UI keeps seeing one
        flat object. Ordering matters: device values win, because any
        overlap would be a legacy column nothing should be reading.
        """
        from dataclasses import asdict

        prefs = self.get_preferences()
        device = self.get_device_settings()

        merged: Dict[str, Any] = {}
        if prefs is not None:
            merged.update(asdict(prefs))
        device_dict = asdict(device)
        device_dict.pop("id", None)
        device_dict.pop("device_id", None)
        device_dict.pop("created_at", None)
        device_dict.pop("updated_at", None)
        merged.update(device_dict)
        return merged

    def update_settings(self, **kwargs) -> Dict[str, Any]:
        """Write a mixed bag of settings to whichever store owns each one."""
        user_fields, device_fields = partition_settings(kwargs)
        # One transaction over both writes: #95 made ``transaction()``
        # re-entrant with real savepoints, so the inner blocks nest and
        # the whole composite is atomic.
        with self.transaction():
            if user_fields:
                self.update_preferences(**user_fields)
            if device_fields:
                self.update_device_settings(**device_fields)
        return self.get_all_settings()

    # ------------------------------------------------------------------
    # device_source_settings — the per-question-source half
    # ------------------------------------------------------------------

    def get_device_source_settings(self) -> Dict[int, Dict[str, Any]]:
        """This machine's pane state per question source, keyed by source id."""
        self._claim_legacy_device_rows()
        rows = self.fetchall(
            "SELECT source_id, pane_desktop_site, pane_last_opened_at "
            "FROM device_source_settings WHERE device_id = ?",
            (self.device_id(),),
        )
        return {
            int(r["source_id"]): {
                "desktop_site": bool(r["pane_desktop_site"]),
                "last_opened_at": r["pane_last_opened_at"],
            }
            for r in rows
        }

    def _upsert_device_source(self, source_id: int, column: str, value: Any) -> None:
        """Set one per-source, per-device column, creating the row if needed.

        ``column`` is never caller-supplied — the two callers below pass
        a literal — so the f-string carries no injection surface.
        """
        self._claim_legacy_device_rows()
        with self.transaction():
            self.execute(
                "INSERT OR IGNORE INTO device_source_settings "
                "(device_id, source_id) VALUES (?, ?)",
                (self.device_id(), source_id),
            )
            self.execute(
                f"UPDATE device_source_settings "
                f"SET {column} = ?, updated_at = CURRENT_TIMESTAMP "
                f"WHERE device_id = ? AND source_id = ?",
                (value, self.device_id(), source_id),
            )
