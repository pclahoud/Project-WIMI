"""
Profile archive engine — export/import of `.wimi` profile archives.

Archive format (format_version 1, plain zip):

    manifest.json          informational preview metadata (see below)
    user.db                snapshot of the per-user SQLite database
    media/<uuid>.<ext>     optional, flat (legacy entry_* subdirs are
    media/<uuid>_thumb.jpg flattened at export time)

Manifest schema (format_version 1)::

    {
      "format": "wimi-profile",
      "format_version": 1,
      "app_version": "<informational>",
      "created_at": "<UTC ISO-8601>",
      "user": {"username", "display_name", "email", "user_types"},
      "profile": {"uuid"},          # #129 - null for pre-m021 archives
      "db": {"schema_max_version", "applied_versions"},
      "media": {"included", "file_count", "total_bytes"},
      "stats": {"entries", "sessions", "exam_contexts"}
    }

Permissions / ``is_primary_admin`` are deliberately NOT carried — importing
a profile must never mint a second primary admin. The manifest is
preview-informational only; import re-verifies everything against the
actual ``user.db``.

This module has NO Qt imports — pure stdlib + project database modules —
so it is unit-testable without a QApplication. The bridge layer
(``bridge_domains/profile_transfer.py``) is a thin wrapper around it.

All public functions accept an optional ``progress_cb`` callable. It is
ignored in v1 (synchronous execution + JS busy overlay); the parameter
exists so a later QThread upgrade doesn't require a signature redesign.
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import sqlite3
import tempfile
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from database.master_db import MasterDatabase
from database.schema_fingerprint import SchemaShape, compare, fingerprint
from database.user_db import UserDatabase
from database.migration_runner import MigrationRunner, MigrationChecksumMismatchError
from database.migrations.user import MIGRATIONS as USER_MIGRATIONS

# Reaches the log file through the handler `ErrorLogger` attaches to the
# `app` package root — see CLAUDE.md, Logging invariant 1. This module has
# no instance to carry an `error_logger`, and a rollback that cannot say
# what it failed to remove is how #292 stayed hidden.
logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------- constants

ARCHIVE_FORMAT = "wimi-profile"
ARCHIVE_FORMAT_VERSION = 1

MANIFEST_MEMBER = "manifest.json"
DB_MEMBER = "user.db"
MEDIA_PREFIX = "media/"

# Preflight verdicts
VERDICT_OK = "ok"
VERDICT_WILL_UPGRADE = "will_upgrade"
VERDICT_NEWER_APP_REQUIRED = "newer_app_required"
# The archive's tables are not the ones WIMI creates (#593). Not
# "newer_app_required", whose message tells the student to update WIMI:
# updating fixes nothing here.
VERDICT_UNRECOGNISED_STRUCTURE = "unrecognised_structure"

# A verdict in this set refuses the archive. ``preflight_schema`` reports it as
# ``blocked`` so callers read one flag rather than each keeping its own list:
# before #593 every caller compared against NEWER_APP_REQUIRED alone, so a
# new refusing verdict would have been ignored by all of them.
BLOCKING_VERDICTS = frozenset({
    VERDICT_NEWER_APP_REQUIRED, VERDICT_UNRECOGNISED_STRUCTURE,
})

# Require free disk space >= uncompressed size x this factor before importing.
DISK_SPACE_SAFETY_FACTOR = 1.1

_USERNAME_RE = re.compile(r'^[a-zA-Z0-9_-]+$')


# ---------------------------------------------------------------------- exceptions

class ProfileArchiveError(Exception):
    """Base error for profile archive operations."""


class ArchiveValidationError(ProfileArchiveError):
    """The archive file is not a valid WIMI profile archive."""


class ProfileImportError(ProfileArchiveError):
    """A profile import failed (state was rolled back where applicable)."""


# ---------------------------------------------------------------------- small helpers

def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _app_version() -> str:
    """Best-effort app version for the (informational) manifest field."""
    try:
        from app import APP_VERSION
        return str(APP_VERSION)
    except Exception:
        return "unknown"


def _media_dir_for(master_db: MasterDatabase, user_id: int, username: str) -> Path:
    """Media directory for a user: {data_dir}/media/user_{id}_{username}.

    The purge removes the same folder, so both read it from
    ``MasterDatabase.media_dir_for`` rather than spelling it twice.
    """
    return master_db.media_dir_for(user_id, username)


def _snapshot_database(source_db_path: Path, dest_path: Path) -> None:
    """Copy a SQLite database via ``Connection.backup`` (WAL-safe).

    Always used for export — it produces a consistent snapshot even while
    the profile is open in the app with uncommitted WAL frames.
    """
    src = sqlite3.connect(str(source_db_path))
    try:
        dst = sqlite3.connect(str(dest_path))
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()


def _question_entry_count(db_path: Path) -> int:
    """``question_entries`` count, read THROUGH a connection.

    Reading through a connection rather than off the file is the point: in
    WAL mode the newest commits may still be in the ``-wal``, and this number
    is used to decide whether a safety copy is complete. ``_count_rows``
    answers 0 for a table that is not there, which keeps this usable on a
    profile whose schema predates it.
    """
    conn = sqlite3.connect(str(db_path))
    try:
        return _count_rows(conn, 'question_entries')
    finally:
        conn.close()


def _safety_backup_database(source_db_path: Path, dest_path: Path) -> None:
    """Take a VERIFIED safety copy of a database that may be live (#155).

    Uses ``Connection.backup()`` rather than ``PRAGMA wal_checkpoint`` plus a
    file copy. Three reasons, measured on Python 3.12.3 / SQLite 3.45.1:

    * **A checkpoint can be blocked, and says so in a return value.** With a
      read snapshot pinned on a second connection,
      ``PRAGMA wal_checkpoint(TRUNCATE)`` returns
      ``(busy=1, log_frames=1, checkpointed=0)`` -- it copies *nothing*. A
      checkpoint may not copy WAL frames past the oldest reader's mark, so
      this is not a race that retrying wins: a reader that stays put keeps it
      blocked for as long as it likes. Copying the ``.db`` alone afterwards
      loses every commit still in the WAL (measured: 200 of 201 rows, the
      newest missing).
    * **``backup()`` reads through a connection**, so it sees the WAL tail and
      does not care whether a snapshot is pinned. That also makes it immune to
      the transaction-control question: it would still be correct if
      ``BaseDatabase._connect`` ever moved off
      ``LEGACY_TRANSACTION_CONTROL``, where any bare ``SELECT`` pins a
      snapshot and this rare race becomes the normal case. Export has always
      done it this way (``_snapshot_database``); this path was the only one
      that did not.
    * **It writes ONE self-contained file.** ``replace_profile``'s rollback
      restores the backup with a single ``os.replace``, so a ``.db`` + ``-wal``
      + ``-shm`` triplet would need a three-file restore -- and a ``.db``
      paired with a WAL from another generation is a worse failure than the
      one being fixed. Copying a triplet is not even atomic: the two files are
      read at different instants, so they can be mutually inconsistent.

    The copy is then **read back**. A backup that silently lacks recent
    commits is worse than a refused backup, because the only moment it is ever
    opened is a moment when something has already gone wrong. So a shortfall
    raises here, before the caller touches anything.

    Raises:
        ProfileImportError: the copy could not be made, or came back short.
            Nothing is left behind at ``dest_path`` in either case -- a
            truncated ``pre_replace_*.db`` reads as a real safety backup to
            anyone browsing the folder.
    """
    live_entries = _question_entry_count(source_db_path)
    try:
        _snapshot_database(source_db_path, dest_path)
        copied_entries = _question_entry_count(dest_path)
    except Exception as exc:
        _discard_partial_backup(dest_path)
        raise ProfileImportError(
            f"Could not take a safety backup of the profile database, so "
            f"nothing was changed: {exc}"
        ) from exc

    if copied_entries < live_entries:
        _discard_partial_backup(dest_path)
        raise ProfileImportError(
            f"The safety backup of the profile database came back incomplete "
            f"({copied_entries} entries instead of {live_entries}), so "
            f"nothing was changed. Nothing was deleted; try again."
        )


def _discard_partial_backup(dest_path: Path) -> None:
    """Remove a safety copy that failed, so it cannot be mistaken for one."""
    try:
        if dest_path.exists():
            dest_path.unlink()
    except OSError:
        pass


def _count_rows(conn: sqlite3.Connection, table: str) -> int:
    try:
        row = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()
        return int(row[0]) if row else 0
    except sqlite3.Error:
        return 0


def _scalar(conn: sqlite3.Connection, sql: str):
    """One value, or None on any error. Stats must never fail an export."""
    try:
        row = conn.execute(sql).fetchone()
        return row[0] if row else None
    except sqlite3.Error:
        return None


def _profile_stats(conn: sqlite3.Connection) -> Dict[str, Any]:
    """The figures a student needs to tell two copies of a profile apart (#124).

    Computed from the **snapshot being shipped**, not the live database, so
    they cannot drift from the bytes they describe. That is why fork
    resolution may use them directly.

    Counts alone do not answer the question a fork poses -- "a month of
    independent work" and "a stale copy from before I switched machines" can
    have identical row counts. The date range is what separates them, and it
    is the cheapest thing that does.

    Two ranges, because they answer different questions: ``encountered_*`` is
    when the student actually sat the questions, which is what they remember;
    ``logged_*`` is when the rows were written, which is what tells you which
    copy was being used more recently. A profile restored from an old backup
    has an old ``encountered`` range and a fresh ``logged`` one.

    Subjects are counted ``active`` only -- an archived subject is not
    something a student is choosing between.
    """
    return {
        "entries": _count_rows(conn, "question_entries"),
        "sessions": _count_rows(conn, "review_sessions"),
        "exam_contexts": _count_rows(conn, "exam_contexts"),
        "subjects": _scalar(
            conn, "SELECT COUNT(*) FROM subject_nodes WHERE status = 'active'") or 0,
        "encountered_first": _scalar(
            conn, "SELECT MIN(date_encountered) FROM review_sessions"),
        "encountered_last": _scalar(
            conn, "SELECT MAX(date_encountered) FROM review_sessions"),
        "logged_first": _scalar(
            conn, "SELECT MIN(created_at) FROM question_entries"),
        "logged_last": _scalar(
            conn, "SELECT MAX(created_at) FROM question_entries"),
    }


def _read_profile_uuid(db_path: Path) -> Optional[str]:
    """Read a (closed) user database's own profile id (#129).

    ``None`` for an archive built before m021 — which is exactly the
    signal the caller wants, since such a profile has no identity to
    recognise and must not be given a synthetic one here.
    """
    conn = sqlite3.connect(str(db_path))
    try:
        row = conn.execute(
            "SELECT profile_uuid FROM profile_identity WHERE id = 1"
        ).fetchone()
        return str(row[0]) if row and row[0] else None
    except sqlite3.Error:
        return None
    finally:
        conn.close()


def _read_db_info(db_path: Path) -> Dict[str, Any]:
    """Read schema + stats info from a (closed) user database file."""
    conn = sqlite3.connect(str(db_path))
    try:
        try:
            rows = conn.execute(
                "SELECT version FROM schema_migrations ORDER BY version"
            ).fetchall()
            applied = [int(r[0]) for r in rows]
        except sqlite3.Error:
            applied = []
        try:
            prof = conn.execute(
                "SELECT profile_uuid FROM profile_identity WHERE id = 1"
            ).fetchone()
            profile_uuid = str(prof[0]) if prof and prof[0] else None
        except sqlite3.Error:
            profile_uuid = None
        return {
            "schema_max_version": max(applied) if applied else 0,
            "applied_versions": applied,
            "profile_uuid": profile_uuid,
            "stats": _profile_stats(conn),
        }
    finally:
        conn.close()


def _collect_media_files(media_dir: Path) -> List[Tuple[Path, str]]:
    """List (source_path, flat_archive_name) pairs for a user's media dir.

    Flat files in the user media dir win; legacy ``entry_*`` subdirectory
    files are flattened into the same namespace (first occurrence wins,
    matching ``MediaManager._find_media_file``'s flat-first lookup order).
    """
    files: List[Tuple[Path, str]] = []
    seen: set = set()
    if not media_dir.is_dir():
        return files
    for item in sorted(media_dir.iterdir()):
        if item.is_file():
            files.append((item, item.name))
            seen.add(item.name)
    for item in sorted(media_dir.iterdir()):
        if item.is_dir() and item.name.startswith("entry_"):
            for legacy in sorted(item.iterdir()):
                if legacy.is_file() and legacy.name not in seen:
                    files.append((legacy, legacy.name))
                    seen.add(legacy.name)
    return files


def count_profile_media(
    master_db: MasterDatabase, user_id: int, username: str
) -> int:
    """How many media files a profile holds on this computer.

    Public because the import preview needs it to say what a replace would
    destroy: ``replace_profile`` with ``keep_existing_media=False`` deletes
    the whole media directory, legacy ``entry_*`` subdirectories included,
    so this counts exactly what is at stake (#150).
    """
    return len(
        _collect_media_files(_media_dir_for(master_db, user_id, username))
    )


def _reject_path_traversal(names) -> None:
    """Reject zip entries containing '..' path components.

    Same pattern as ``PluginManager.install_plugin`` (plugin_manager.py:221).
    """
    for entry in names:
        if '..' in entry.split('/') or '..' in entry.split('\\'):
            raise ArchiveValidationError(
                f'Archive contains a path-traversal entry: {entry}'
            )


def _remove_db_artifacts(db_path: Path) -> None:
    """Remove a user DB file and its WAL/SHM side files and any old graph sibling (best-effort).

    Best-effort means *it does not raise*; it does not mean it says
    nothing. Each branch below used to be a bare ``except OSError: pass``,
    and that silence is the whole reason #292 went unnoticed through every
    Windows run: the import rollback left an orphan ``user_NNN_<name>.db``
    behind, with the registry row already removed, so the file was
    invisible to the application and nothing anywhere recorded it.

    ``PermissionError`` is an ``OSError``, so the old handler caught
    exactly the Windows failure — *the process cannot access the file
    because it is being used by another process* — that this function
    exists to survive. **The silence is platform-independent**: on POSIX
    the unlink happens to succeed, so a future failure of any other kind
    would have been equally invisible there.

    A module logger rather than ``error_logger``: this is a module-level
    function with no instance to carry one. ``logging.getLogger(__name__)``
    is ``app.profile_archive``, which the handler attached to the ``app``
    package root picks up (CLAUDE.md, Logging invariant 1).
    """
    for candidate in (
        db_path,
        Path(str(db_path) + "-wal"),
        Path(str(db_path) + "-shm"),
    ):
        try:
            if candidate.exists():
                candidate.unlink()
        except OSError as exc:
            logger.warning(
                f"Could not remove {candidate}: {exc}. A failed profile "
                f"operation has left this file behind."
            )
    # A LadybugDB sibling (file or directory). WIMI no longer creates one --
    # the graph layer was removed in #1007 Wave 0 -- but builds before that
    # did, and the file can still sit beside a profile on a real disk. So a
    # profile's removal still takes it, best-effort like the rest.
    graph_path = db_path.with_suffix('.lbdb')
    try:
        if graph_path.is_dir():
            shutil.rmtree(str(graph_path), ignore_errors=True)
        elif graph_path.exists():
            graph_path.unlink()
    except OSError as exc:
        logger.warning(
            f"Could not remove {graph_path}: {exc}. A failed profile "
            f"operation has left this file behind."
        )


def _ensure_disk_space(dest_dir: Path, required_bytes: int) -> None:
    free = shutil.disk_usage(str(dest_dir)).free
    needed = int(required_bytes * DISK_SPACE_SAFETY_FACTOR)
    if needed > free:
        raise ProfileImportError(
            f"Not enough disk space to import this profile: it needs about "
            f"{needed} bytes free but only {free} bytes are available."
        )


def _sanitize_candidate_username(raw: Optional[str]) -> str:
    """Reduce a manifest username to a valid one (>=3 chars of [a-zA-Z0-9_-])."""
    candidate = re.sub(r'[^a-zA-Z0-9_-]', '', str(raw or ''))
    if len(candidate) < 3:
        candidate = 'imported_profile'
    return candidate


def _next_free_username(master_db: MasterDatabase, base: str) -> str:
    """Return ``base`` or the first free ``base_N`` (N starting at 2)."""
    candidate = base
    suffix = 2
    while master_db.get_user_by_username(candidate) is not None:
        candidate = f"{base}_{suffix}"
        suffix += 1
    return candidate


def _copy_flat_media(media_src: Path, media_dest: Path) -> int:
    """Copy top-level files from an extracted ``media/`` dir into place."""
    copied = 0
    if not media_src.is_dir():
        return copied
    media_dest.mkdir(parents=True, exist_ok=True)
    for item in sorted(media_src.iterdir()):
        if item.is_file():
            shutil.copy2(str(item), str(media_dest / item.name))
            copied += 1
    return copied


def _merge_flat_media(media_src: Path, media_dest: Path) -> List[Path]:
    """Add an extracted ``media/`` dir's files to an existing one.

    Never overwrites and never removes: a file already present is left as it
    is. Media files are named by UUID, so a name match is the same file.
    Returns the files it added, which is exactly what a rollback may delete.
    """
    added: List[Path] = []
    if not media_src.is_dir():
        return added
    media_dest.mkdir(parents=True, exist_ok=True)
    for item in sorted(media_src.iterdir()):
        target = media_dest / item.name
        if item.is_file() and not target.exists():
            shutil.copy2(str(item), str(target))
            added.append(target)
    return added


def _local_max_version() -> int:
    return max(m.version for m in USER_MIGRATIONS)


# ---------------------------------------------------------------------- export

def build_profile_archive(
    master_db: MasterDatabase,
    user_id: int,
    dest_path: str | Path,
    include_media: bool = False,
    progress_cb: Optional[Callable[..., None]] = None,
    sync: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Export a user's profile to a ``.wimi`` archive (plain zip).

    The user database is ALWAYS snapshotted via ``sqlite3.Connection.backup``
    to a temp file first — WAL-safe, and works even while the profile is
    open in the app. Stats and schema info in the manifest are computed
    from that snapshot, so they describe exactly the bytes shipped.

    Args:
        master_db: Master database (locates the user + files)
        user_id: User to export
        dest_path: Destination ``.wimi`` file path (overwritten if present)
        include_media: Also pack the user's media files (flattened)
        progress_cb: Ignored in v1 (reserved for a later async upgrade)
        sync: Written into the manifest as ``"sync"`` when given. Folder
            sync passes a per-push nonce: its lineage names generations by
            the archive's SHA-256 (#148), and two builds of an unchanged
            profile inside one second are otherwise byte-identical --
            ``created_at`` has one-second resolution and zip timestamps two
            -- so a generation would name itself as its own parent.

    Returns:
        {"dest_path", "manifest"}

    Raises:
        ProfileArchiveError: unknown user or missing user database file
    """
    del progress_cb  # v1: synchronous, no progress reporting

    user = master_db.get_user(user_id)
    if user is None:
        raise ProfileArchiveError(f"User {user_id} not found")

    source_db = master_db.users_dir / user.database_filename
    if not source_db.exists():
        raise ProfileArchiveError(
            f"User database file not found for '{user.username}': {source_db.name}"
        )

    dest_path = Path(dest_path)
    dest_path.parent.mkdir(parents=True, exist_ok=True)

    tmp_dir = Path(tempfile.mkdtemp(prefix='wimi_export_'))
    try:
        snapshot = tmp_dir / DB_MEMBER
        _snapshot_database(source_db, snapshot)
        db_info = _read_db_info(snapshot)

        media_files: List[Tuple[Path, str]] = []
        if include_media:
            media_files = _collect_media_files(
                _media_dir_for(master_db, user.id, user.username)
            )
        media_total_bytes = sum(src.stat().st_size for src, _ in media_files)

        manifest = {
            "format": ARCHIVE_FORMAT,
            "format_version": ARCHIVE_FORMAT_VERSION,
            "app_version": _app_version(),
            "created_at": _utc_now_iso(),
            "user": {
                "username": user.username,
                "display_name": user.display_name,
                "email": user.email,
                "user_types": list(user.user_type or []),
            },
            # Informational, like everything else in the manifest. The
            # authority is ``profile_identity`` inside ``user.db``, which
            # is what import reads — a manifest that disagreed would be
            # ignored, not obeyed. It is here so a reader (and the folder
            # sync of #123) can see which profile an archive holds
            # without unzipping and opening the database.
            "profile": {
                "uuid": db_info.get("profile_uuid"),
            },
            "db": {
                "schema_max_version": db_info["schema_max_version"],
                "applied_versions": db_info["applied_versions"],
            },
            "media": {
                "included": bool(include_media),
                "file_count": len(media_files),
                "total_bytes": media_total_bytes,
            },
            "stats": db_info["stats"],
        }
        if sync:
            manifest["sync"] = dict(sync)

        with zipfile.ZipFile(str(dest_path), 'w', zipfile.ZIP_DEFLATED) as zf:
            zf.writestr(MANIFEST_MEMBER, json.dumps(manifest, indent=2))
            zf.write(str(snapshot), DB_MEMBER)
            for src, arc_name in media_files:
                zf.write(str(src), MEDIA_PREFIX + arc_name)

        return {"dest_path": str(dest_path), "manifest": manifest}
    finally:
        shutil.rmtree(str(tmp_dir), ignore_errors=True)


# ---------------------------------------------------------------------- read / validate

def read_profile_archive(
    zip_path: str | Path,
    progress_cb: Optional[Callable[..., None]] = None,
) -> Dict[str, Any]:
    """
    Validate a ``.wimi`` archive and inventory its contents WITHOUT extracting.

    Checks performed: file exists, is a zip, no path-traversal entries,
    ``manifest.json`` + ``user.db`` present, manifest is valid JSON with
    ``format == "wimi-profile"`` and a supported ``format_version``.

    Returns:
        {"path", "manifest", "has_media", "media_file_count",
         "media_total_bytes", "db_uncompressed_bytes",
         "total_uncompressed_bytes"}

    Raises:
        ArchiveValidationError: on any validation failure
    """
    del progress_cb  # v1: synchronous, no progress reporting

    zip_path = Path(zip_path)
    if not zip_path.exists():
        raise ArchiveValidationError(f"File not found: {zip_path}")
    if not zipfile.is_zipfile(str(zip_path)):
        raise ArchiveValidationError(
            "Not a valid WIMI profile archive (the file is not a zip archive)."
        )

    with zipfile.ZipFile(str(zip_path), 'r') as zf:
        names = zf.namelist()
        _reject_path_traversal(names)

        if MANIFEST_MEMBER not in names:
            raise ArchiveValidationError(
                "Not a WIMI profile archive: manifest.json is missing."
            )
        if DB_MEMBER not in names:
            raise ArchiveValidationError(
                "Invalid WIMI profile archive: user.db is missing."
            )

        try:
            manifest = json.loads(zf.read(MANIFEST_MEMBER).decode('utf-8'))
        except (ValueError, UnicodeDecodeError) as e:
            raise ArchiveValidationError(
                f"Invalid WIMI profile archive: manifest.json is not valid JSON ({e})."
            ) from e

        if not isinstance(manifest, dict) or manifest.get("format") != ARCHIVE_FORMAT:
            raise ArchiveValidationError(
                "Not a WIMI profile archive (unexpected manifest format)."
            )

        fmt_version = manifest.get("format_version")
        if not isinstance(fmt_version, int) or fmt_version < 1:
            raise ArchiveValidationError(
                "Invalid WIMI profile archive: bad format_version in manifest."
            )
        if fmt_version > ARCHIVE_FORMAT_VERSION:
            raise ArchiveValidationError(
                "This profile archive was exported from a newer version of "
                "WIMI. Please update WIMI and try again."
            )

        media_bytes = 0
        media_count = 0
        db_bytes = 0
        for zinfo in zf.infolist():
            if zinfo.is_dir():
                continue
            if zinfo.filename == DB_MEMBER:
                db_bytes = zinfo.file_size
            elif zinfo.filename.startswith(MEDIA_PREFIX):
                media_count += 1
                media_bytes += zinfo.file_size
        total_bytes = sum(z.file_size for z in zf.infolist() if not z.is_dir())

    return {
        "path": str(zip_path),
        "manifest": manifest,
        "has_media": media_count > 0,
        "media_file_count": media_count,
        "media_total_bytes": media_bytes,
        "db_uncompressed_bytes": db_bytes,
        "total_uncompressed_bytes": total_bytes,
    }


# ---------------------------------------------------------------------- preflight

def preflight_schema(
    db_path: str | Path,
    progress_cb: Optional[Callable[..., None]] = None,
) -> Dict[str, Any]:
    """
    Decide whether an archive's user database can be opened by this app.

    Compares ``MAX(version) FROM schema_migrations`` against the local user
    migration registry, and runs ``MigrationRunner.verify_checksums`` on a
    temp COPY of the database (the runner's constructor writes the
    ``schema_migrations`` table, so it must never touch the original).

    This must run BEFORE any ``UserDatabase.__init__`` verify-open so a
    newer-schema or checksum-divergent database is turned into a friendly
    verdict instead of the runner's hard failure.

    Then (#593) it migrates a second throwaway copy and compares that
    copy's table structure with a freshly created database's
    (``database.schema_fingerprint``). The archive's ``user.db`` is copied into
    place byte for byte, DDL included, so a file whose tables differ from the
    ones WIMI creates would otherwise bring its own CHECKs, declared types and
    primary keys, and every page that relies on those would be relying on the
    file.

    Returns:
        {"verdict": "ok" | "will_upgrade" | "newer_app_required"
                    | "unrecognised_structure",
         "blocked": bool,      # verdict in BLOCKING_VERDICTS; callers read this
         "archive_max_version", "local_max_version",
         "pending_versions", "reason"}
    """
    del progress_cb  # v1: synchronous, no progress reporting

    db_path = Path(db_path)
    local_max = _local_max_version()

    conn = sqlite3.connect(str(db_path))
    try:
        try:
            rows = conn.execute(
                "SELECT version FROM schema_migrations ORDER BY version"
            ).fetchall()
            applied = [int(r[0]) for r in rows]
        except sqlite3.Error:
            applied = []
    finally:
        conn.close()

    archive_max = max(applied) if applied else 0
    result = {
        "verdict": VERDICT_OK,
        "blocked": False,
        "archive_max_version": archive_max,
        "local_max_version": local_max,
        "pending_versions": [],
        "reason": "",
    }

    if archive_max > local_max:
        result["verdict"] = VERDICT_NEWER_APP_REQUIRED
        result["blocked"] = True
        result["reason"] = (
            "This profile was exported from a newer version of WIMI "
            f"(database schema v{archive_max}; this app supports up to "
            f"v{local_max}). Please update WIMI and try again."
        )
        return result

    # Checksum verification on a throwaway copy — MigrationRunner's
    # constructor creates the schema_migrations table (a write), so never
    # point it at the caller's file.
    tmp_dir = Path(tempfile.mkdtemp(prefix='wimi_preflight_'))
    try:
        copy_path = tmp_dir / 'preflight_copy.db'
        shutil.copy2(str(db_path), str(copy_path))
        copy_conn = sqlite3.connect(str(copy_path))
        try:
            runner = MigrationRunner(copy_conn, USER_MIGRATIONS, scope="user")
            try:
                runner.verify_checksums()
            except MigrationChecksumMismatchError as e:
                result["verdict"] = VERDICT_NEWER_APP_REQUIRED
                result["blocked"] = True
                result["reason"] = (
                    "This profile's database has a migration checksum mismatch "
                    "— it was likely exported from a newer or modified version "
                    f"of WIMI ({e}). Please update WIMI and try again."
                )
                return result
            result["pending_versions"] = [m.version for m in runner.pending()]
        finally:
            copy_conn.close()
    finally:
        shutil.rmtree(str(tmp_dir), ignore_errors=True)

    problems = _structure_problems(db_path)
    if problems:
        shown = '; '.join(problems[:3])
        more = (f" (and {len(problems) - 3} more difference"
                f"{'s' if len(problems) - 3 != 1 else ''})"
                if len(problems) > 3 else '')
        result["verdict"] = VERDICT_UNRECOGNISED_STRUCTURE
        result["blocked"] = True
        result["reason"] = (
            "WIMI won't install this profile, because its database is not "
            f"built the way WIMI builds one: {shown}{more}. A profile "
            "exported by WIMI never looks like this, so the file was probably "
            "changed after it was exported. Nothing on this computer has been "
            "changed."
        )
        logger.warning("Refused a profile archive's database (#593): %s",
                       '; '.join(problems))
        return result

    if result["pending_versions"]:
        result["verdict"] = VERDICT_WILL_UPGRADE
        result["reason"] = (
            "This profile was exported from an older version of WIMI and "
            "will be upgraded automatically on import."
        )
    return result


_EXPECTED_SHAPE: Optional[SchemaShape] = None


def _expected_shape() -> SchemaShape:
    """The structure of a freshly created user database, built once per process.

    Built rather than written down, so that it can never drift from what
    WIMI actually creates: the next migration changes it automatically.
    """
    global _EXPECTED_SHAPE
    if _EXPECTED_SHAPE is None:
        tmp_dir = Path(tempfile.mkdtemp(prefix='wimi_expected_schema_'))
        try:
            fresh = UserDatabase(db_path=tmp_dir / 'fresh.db', user_id=0,
                                 username='expected_schema')
            try:
                _EXPECTED_SHAPE = fingerprint(fresh.conn)
            finally:
                fresh.close()
        finally:
            shutil.rmtree(str(tmp_dir), ignore_errors=True)
    return _EXPECTED_SHAPE


def _structure_problems(db_path: Path) -> List[str]:
    """How an archive's database differs from the one WIMI creates (#593).

    It runs on a throwaway copy that is migrated first, so an archive from an
    older WIMI is compared as it will be once installed. If the copy cannot
    even be opened, the answer is ``[]`` and the failure is left where it
    always surfaced: the installer's verify-open runs the same migrations,
    fails the same way, and rolls the install back. Refusing here as well
    would only change which message the student sees.
    """
    tmp_dir = Path(tempfile.mkdtemp(prefix='wimi_structure_'))
    try:
        copy_path = tmp_dir / 'structure_copy.db'
        shutil.copy2(str(db_path), str(copy_path))
        try:
            migrated = UserDatabase(db_path=copy_path, user_id=0,
                                    username='structure_check')
        except Exception as exc:
            logger.info("Structure check skipped; the archive's database "
                        "would not open: %s", exc)
            return []
        try:
            return compare(_expected_shape(), fingerprint(migrated.conn))
        finally:
            migrated.close()
    finally:
        shutil.rmtree(str(tmp_dir), ignore_errors=True)


# ---------------------------------------------------------------------- import: create new

def _single_column_unique_on(db: UserDatabase, table: str, column: str) -> bool:
    """True when ``table`` has a UNIQUE index over exactly ``column``."""
    for idx in db.fetchall(f'PRAGMA index_list("{table}")'):
        if not idx.get('unique'):
            continue
        cols = [c['name'] for c in db.fetchall(f'PRAGMA index_info("{idx["name"]}")')]
        if cols == [column]:
            return True
    return False


def rehome_user_rows(db: UserDatabase, new_user_id: int) -> Dict[str, Any]:
    """Make every ``user_id`` column in an installed database name its new owner (#776).

    A ``.wimi`` carries the sender's user database byte for byte, and nine of
    its tables (``exam_contexts``, ``review_sessions``, ``question_sources``,
    ``entry_media``, ``user_preferences``, ``user_goals``,
    ``reflection_themes``, ``user_assessments``,
    ``user_assessment_preferences`` on the 2026-10-12 schema) carry the
    ``users.id`` the sender's master database gave that profile. The receiver
    registers the copy under its own next free id, and every domain read
    filters on ``self.user_id``, so a profile installed under any id other
    than the one it left with showed **no exams at all** — measured on the
    owner's real import: six exams, 163 sessions and 1,055 media links all
    still saying ``1`` inside a database registered as user 2 (#776).

    This runs against the verify-open connection, after migrations, so the
    table list is read from ``sqlite_master`` rather than written here: a
    table added later is covered the day it carries the column. Rules:

    - Every row whose ``user_id`` is not ``new_user_id`` is rewritten to it.
    - A **one-row-per-user** table (``user_id`` is the primary key, or has a
      single-column UNIQUE index) first drops the row the verify-open's own
      initialisation may have created for the new id — the archive's row is
      the student's, the fresh one is a default — and, if the archive
      somehow carries rows for more than one foreign id (an archive exported
      from an install this bug had already touched), keeps the one with the
      latest ``updated_at`` when the table has that column and the lowest id
      otherwise, so the outcome is deterministic.
    - One transaction. A UNIQUE collision that cannot be resolved (two
      foreign exams with one name, say) raises and the caller's rollback
      removes the whole install; a half-rehomed profile would be this bug
      with a different shape.

    Returns ``{"tables": {name: rows_rewritten}, "foreign_user_ids": [...]}``.
    An archive installed under the id it left with rewrites nothing, which is
    the case every round-trip test exercised and why this went unseen.
    """
    tables = [
        r['name'] for r in db.fetchall(
            "SELECT name FROM sqlite_master WHERE type = 'table' "
            "AND name NOT LIKE 'sqlite_%' ORDER BY name"
        )
    ]
    rewritten: Dict[str, int] = {}
    foreign: set = set()
    with db.transaction():
        for table in tables:
            cols = db.fetchall(f'PRAGMA table_info("{table}")')
            uid = next((c for c in cols if c['name'] == 'user_id'), None)
            if uid is None:
                continue
            others = [
                r['user_id'] for r in db.fetchall(
                    f'SELECT DISTINCT user_id FROM "{table}" '
                    f'WHERE user_id IS NOT NULL AND user_id != ?',
                    (new_user_id,),
                )
            ]
            if not others:
                continue
            foreign.update(int(o) for o in others)
            one_per_user = bool(uid.get('pk')) or _single_column_unique_on(db, table, 'user_id')
            if one_per_user:
                db.execute(f'DELETE FROM "{table}" WHERE user_id = ?', (new_user_id,))
                if len(others) > 1:
                    has_updated = any(c['name'] == 'updated_at' for c in cols)
                    order = 'updated_at DESC, user_id ASC' if has_updated else 'user_id ASC'
                    keep = db.fetchone(
                        f'SELECT user_id FROM "{table}" ORDER BY {order} LIMIT 1'
                    )['user_id']
                    db.execute(f'DELETE FROM "{table}" WHERE user_id != ?', (keep,))
            cur = db.execute(
                f'UPDATE "{table}" SET user_id = ? WHERE user_id != ?',
                (new_user_id, new_user_id),
            )
            rewritten[table] = int(cur.rowcount)
    return {"tables": rewritten, "foreign_user_ids": sorted(foreign)}


def install_profile_as_new(
    master_db: MasterDatabase,
    archive_path: str | Path,
    display_name: Optional[str] = None,
    progress_cb: Optional[Callable[..., None]] = None,
) -> Dict[str, Any]:
    """
    Import a ``.wimi`` archive as a brand-new profile.

    Flow: validate + extract to temp -> schema preflight -> disk-space check
    -> collision-safe username -> email-collision check -> ``create_user``
    -> copy the archive DB straight into the new slot (deliberately NOT
    calling ``ensure_user_database`` first — that would create an
    empty-schema file) -> copy media into ``media/user_{id}_{username}/``
    -> verify-open with ``UserDatabase`` (auto-migrates older schemas) +
    sanity count -> close.

    ROLLBACK on any failure after user creation: the DB file (+wal/shm),
    media directory, and the registry row (``remove_user_record``) are all
    removed — a failed import leaves zero residue.

    Args:
        master_db: Target master database
        archive_path: Path to the ``.wimi`` archive
        display_name: Optional override for the new profile's display name
        progress_cb: Ignored in v1

    Returns:
        {"user_id", "username", "display_name", "email", "warnings",
         "schema_verdict", "entries", "media_files_copied"}

    Raises:
        ArchiveValidationError: invalid archive (no state changed)
        ProfileImportError: preflight/disk-space failure (no state changed)
            or a mid-import failure (state rolled back)
    """
    del progress_cb  # v1: synchronous, no progress reporting

    info = read_profile_archive(archive_path)
    manifest = info["manifest"]
    manifest_user = manifest.get("user") or {}
    warnings: List[str] = []

    tmp_dir = Path(tempfile.mkdtemp(prefix='wimi_import_'))
    try:
        with zipfile.ZipFile(str(archive_path), 'r') as zf:
            # Entry names were traversal-checked in read_profile_archive.
            zf.extractall(str(tmp_dir))

        db_temp = tmp_dir / DB_MEMBER
        preflight = preflight_schema(db_temp)
        if preflight["blocked"]:
            raise ProfileImportError(preflight["reason"])

        _ensure_disk_space(master_db.users_dir, info["total_uncompressed_bytes"])

        # Collision-safe username within ^[a-zA-Z0-9_-]+$
        requested = manifest_user.get("username")
        base = _sanitize_candidate_username(requested)
        username = _next_free_username(master_db, base)
        if requested and username != requested:
            warnings.append(
                f"Username '{requested}' was taken or invalid — imported as "
                f"'{username}'."
            )

        # Email collision: users.email is UNIQUE — drop it rather than fail.
        email = manifest_user.get("email")
        if email and master_db.email_in_use(email):
            warnings.append(
                f"Email '{email}' is already used by another profile — the "
                f"imported profile has no email set."
            )
            email = None

        user_types = [
            t for t in (manifest_user.get("user_types") or [])
            if t in MasterDatabase.VALID_USER_TYPES
        ] or ['student']
        resolved_display = (
            display_name or manifest_user.get("display_name") or username
        )

        # The profile carries its own identifier inside user.db (#129),
        # so install preserves it simply by copying the database — there
        # is nothing to re-mint and nothing to carry by hand. What the
        # import path DOES owe the caller is an honest answer when that
        # identifier is already installed here.
        #
        # A duplicate is not an error. ``install_profile_as_new`` forks
        # on a name collision by design, and #22 comment #1454 decided
        # "keep both" is one of the two options a student is offered.
        # Choosing between the copies is fork resolution (#124) and is
        # deliberately NOT done here: this reports, and stops.
        incoming_uuid = _read_profile_uuid(db_temp)
        already_installed = [
            {"user_id": u.id, "username": u.username,
             "display_name": u.display_name}
            for u in master_db.find_users_by_profile_uuid(incoming_uuid)
        ] if incoming_uuid else []
        if already_installed:
            names = ", ".join(u["username"] for u in already_installed)
            warnings.append(
                f"This profile is already installed on this device as "
                f"{names}. Installing it again creates a second, "
                f"independent copy."
            )

        user = master_db.create_user(
            username=username,
            display_name=resolved_display,
            email=email,
            user_types=user_types,
        )

        dest_db = master_db.users_dir / user.database_filename
        media_dest = _media_dir_for(master_db, user.id, user.username)
        verify_db: Optional[UserDatabase] = None
        try:
            # Copy the archive DB into the slot directly — ensure_user_database
            # would create an empty-schema file we'd immediately clobber.
            shutil.copy2(str(db_temp), str(dest_db))

            media_copied = _copy_flat_media(tmp_dir / 'media', media_dest)

            # Verify-open: runs pending migrations for older-schema archives.
            # That upgrade is also what mints a profile id for an archive
            # built before m021 — inside the new copy, where it belongs.
            #
            # error_logger is load-bearing here specifically (#131).
            # MigrationRunner._log returns immediately when it is None, and
            # the runner has no stdlib logger of its own, so WITHOUT it the
            # whole migration narrative of this upgrade is lost: which
            # versions were applied, and — on the path that reaches the
            # rollback below — the "Migration user/vNNN (name) failed ...
            # Rolled back." line naming the version that failed. The
            # exception text that survives names the archive, not the step.
            verify_db = UserDatabase(
                db_path=dest_db, user_id=user.id, username=user.username,
                error_logger=master_db.error_logger,
                device_id=master_db.get_device_id(),
            )
            # The copy still names the SENDER's users.id in nine tables and
            # every read filters on ours, so without this the profile opens
            # with no exams (#776). After the migrations, so the table list
            # is the current schema's.
            rehomed = rehome_user_rows(verify_db, user.id)
            if len(rehomed["foreign_user_ids"]) > 1:
                warnings.append(
                    f"The archive carried rows for {len(rehomed['foreign_user_ids'])} "
                    f"different profile ids ({rehomed['foreign_user_ids']}); all were "
                    f"assigned to this profile, keeping one preferences row."
                )
            row = verify_db.fetchone("SELECT COUNT(*) AS n FROM question_entries")
            entry_count = int(row['n']) if row else 0
            installed_uuid = verify_db.get_profile_uuid()
            verify_db.close()
            verify_db = None
            master_db.record_profile_uuid(user.id, installed_uuid)

            expected = (manifest.get("stats") or {}).get("entries")
            if expected is not None and entry_count != expected:
                warnings.append(
                    f"Imported entry count ({entry_count}) differs from the "
                    f"manifest ({expected})."
                )
        except Exception as exc:
            # Rollback: leave zero residue.
            if verify_db is not None:
                try:
                    verify_db.close()
                except Exception:
                    pass
            _remove_db_artifacts(dest_db)
            shutil.rmtree(str(media_dest), ignore_errors=True)
            try:
                master_db.remove_user_record(user.id)
            except Exception:
                pass
            raise ProfileImportError(
                f"Profile import failed and was rolled back: {exc}"
            ) from exc

        return {
            "user_id": user.id,
            "username": user.username,
            "display_name": resolved_display,
            "email": email,
            "warnings": warnings,
            "schema_verdict": preflight["verdict"],
            "entries": entry_count,
            "media_files_copied": media_copied,
            # The profile's own id, and every OTHER local profile already
            # carrying it. Empty is the normal case. A non-empty list is
            # the fork question (#124) handed to the caller intact.
            "profile_uuid": installed_uuid,
            "already_installed_as": already_installed,
        }
    finally:
        shutil.rmtree(str(tmp_dir), ignore_errors=True)


# ---------------------------------------------------------------------- import: replace existing

def replace_profile(
    master_db: MasterDatabase,
    archive_path: str | Path,
    target_user_id: int,
    active_user_id: Optional[int] = None,
    confirm_replace: bool = False,
    progress_cb: Optional[Callable[..., None]] = None,
    keep_existing_media: bool = False,
) -> Dict[str, Any]:
    """
    Replace an existing profile's data with a ``.wimi`` archive's contents.

    ``keep_existing_media=True`` leaves the target's media directory where it
    is and only **adds** the archive's media to it. Folder sync needs this:
    its archives are built without media (#125), so the default below --
    rename the media aside, copy the archive's in, delete the old on success
    -- would delete every image the student has and put nothing back. That
    is what fork resolution's ``keep_remote`` did until #148.

    Guards: requires ``confirm_replace=True``, and the target must not be
    the currently open profile (``active_user_id``) — switch profiles first.

    Safety net: the target's DB is backed up to
    ``{archive_dir}/pre_replace_{filename}.{ts}.db`` and KEPT on success;
    its media dir is renamed to ``{name}.pre_replace_{ts}`` and DELETED on
    success (media can be gigabytes and this flow repeats). The new DB is
    installed via a ``.importing`` temp file + ``os.replace``. The target
    keeps its username and ``database_filename`` (structural); only
    display_name/email are updated from the manifest.

    ROLLBACK on failure: pure file moves back (DB from the safety backup,
    media dir rename undone) plus a single row UPDATE restoring the
    original display_name/email.

    Args:
        master_db: Master database
        archive_path: Path to the ``.wimi`` archive
        target_user_id: The profile to replace
        active_user_id: The currently open profile's ID, if any
        confirm_replace: Must be True — explicit confirmation flag
        progress_cb: Ignored in v1

    Returns:
        {"user_id", "username", "display_name", "email", "warnings",
         "schema_verdict", "entries", "media_files_copied",
         "backup_db_path"}
    """
    del progress_cb  # v1: synchronous, no progress reporting

    if not confirm_replace:
        raise ProfileImportError(
            "Replacing a profile requires explicit confirmation."
        )
    if active_user_id is not None and int(target_user_id) == int(active_user_id):
        raise ProfileImportError(
            "This profile is currently open — switch to another profile "
            "before replacing it."
        )

    user = master_db.get_user(target_user_id)
    if user is None:
        raise ProfileImportError(f"User {target_user_id} not found")
    if user.account_status != 'active':
        raise ProfileImportError(
            f"Only active profiles can be replaced (status: {user.account_status})."
        )

    info = read_profile_archive(archive_path)
    manifest = info["manifest"]
    manifest_user = manifest.get("user") or {}
    warnings: List[str] = []

    target_db = master_db.users_dir / user.database_filename
    media_dir = _media_dir_for(master_db, user.id, user.username)
    orig_display = user.display_name
    orig_email = user.email

    tmp_dir = Path(tempfile.mkdtemp(prefix='wimi_replace_'))
    backup_db: Optional[Path] = None
    media_backup: Optional[Path] = None
    moved_media = False
    installed_db = False
    row_updated = False
    media_added: List[Path] = []
    verify_db: Optional[UserDatabase] = None
    importing = Path(str(target_db) + '.importing')

    try:
        with zipfile.ZipFile(str(archive_path), 'r') as zf:
            zf.extractall(str(tmp_dir))

        db_temp = tmp_dir / DB_MEMBER
        preflight = preflight_schema(db_temp)
        if preflight["blocked"]:
            raise ProfileImportError(preflight["reason"])

        _ensure_disk_space(master_db.users_dir, info["total_uncompressed_bytes"])

        ts = time.strftime('%Y%m%d_%H%M%S')

        try:
            # ---- Safety backups (before any destructive step) ----
            if target_db.exists():
                candidate = master_db.archive_dir / (
                    f"pre_replace_{user.database_filename}.{ts}.db"
                )
                counter = 1
                while candidate.exists():
                    candidate = master_db.archive_dir / (
                        f"pre_replace_{user.database_filename}.{ts}_{counter}.db"
                    )
                    counter += 1
                # `backup_db` is assigned only once that file exists AND has
                # been read back (#155), because the rollback below reads a
                # non-None `backup_db` as authority to delete the live
                # database before restoring from it. A name reserved before
                # the copy succeeded therefore turned a FAILED backup into a
                # destroyed profile -- measured: the half-written file was
                # moved on top of the live database, which then was not a
                # database at all (#297).
                _safety_backup_database(target_db, candidate)
                backup_db = candidate

            if media_dir.exists() and not keep_existing_media:
                media_backup = media_dir.with_name(
                    media_dir.name + f".pre_replace_{ts}"
                )
                counter = 1
                while media_backup.exists():
                    media_backup = media_dir.with_name(
                        media_dir.name + f".pre_replace_{ts}_{counter}"
                    )
                    counter += 1
                os.rename(str(media_dir), str(media_backup))
                moved_media = True

            # ---- Install the new DB via .importing temp + os.replace ----
            shutil.copy2(str(db_temp), str(importing))
            os.replace(str(importing), str(target_db))
            for suffix in ('-wal', '-shm'):
                stale = Path(str(target_db) + suffix)
                if stale.exists():
                    stale.unlink()
            installed_db = True

            # ---- Media ----
            if keep_existing_media:
                media_added = _merge_flat_media(tmp_dir / 'media', media_dir)
                media_copied = len(media_added)
            else:
                media_copied = _copy_flat_media(tmp_dir / 'media', media_dir)

            # ---- Row update (keep username/database_filename; they are
            #      structural — baked into the filename and media dir) ----
            new_display = manifest_user.get("display_name") or orig_display
            new_email = manifest_user.get("email")
            if new_email and new_email != orig_email:
                other = master_db.fetchone(
                    "SELECT id FROM users WHERE email = ? AND id != ?",
                    (new_email, user.id),
                )
                if other is not None:
                    warnings.append(
                        f"Email '{new_email}' is already used by another "
                        f"profile — the existing email was kept."
                    )
                    new_email = orig_email
            with master_db.transaction():
                master_db.execute(
                    "UPDATE users SET display_name = ?, email = ? WHERE id = ?",
                    (new_display, new_email, user.id),
                )
            row_updated = True

            # ---- Verify-open (auto-migrates older schemas) ----
            # error_logger for the same reason as install_profile_as_new's
            # verify-open above (#131): the migration runner logs through it
            # and through nothing else.
            verify_db = UserDatabase(
                db_path=target_db, user_id=user.id, username=user.username,
                error_logger=master_db.error_logger,
                device_id=master_db.get_device_id(),
            )
            # Same as install_profile_as_new: the archive's rows name the
            # sender's users.id, and this slot's id is the target's (#776).
            rehomed = rehome_user_rows(verify_db, user.id)
            if len(rehomed["foreign_user_ids"]) > 1:
                warnings.append(
                    f"The archive carried rows for {len(rehomed['foreign_user_ids'])} "
                    f"different profile ids ({rehomed['foreign_user_ids']}); all were "
                    f"assigned to this profile, keeping one preferences row."
                )
            row = verify_db.fetchone("SELECT COUNT(*) AS n FROM question_entries")
            entry_count = int(row['n']) if row else 0
            # The archive's profile id is preserved, and it REPLACES the
            # target's: "replace" means this slot now holds that
            # profile's data, and an identifier that named the discarded
            # data would name nothing. username and database_filename
            # stay structural; identity follows the bytes.
            replaced_uuid = verify_db.get_profile_uuid()
            verify_db.close()
            verify_db = None
            master_db.record_profile_uuid(user.id, replaced_uuid)

        except Exception as exc:
            # ---- Rollback: pure file moves back + one row UPDATE ----
            if verify_db is not None:
                try:
                    verify_db.close()
                except Exception:
                    pass
            try:
                if importing.exists():
                    importing.unlink()
            except OSError:
                pass
            if installed_db or backup_db is not None:
                _remove_db_artifacts(target_db)
                if backup_db is not None and backup_db.exists():
                    os.replace(str(backup_db), str(target_db))
            if keep_existing_media:
                # The directory was never moved, so it holds the student's
                # media. Remove only what this call added -- an rmtree here
                # would be the very deletion keep_existing_media prevents.
                for added in media_added:
                    try:
                        added.unlink()
                    except OSError:
                        pass
            elif moved_media:
                shutil.rmtree(str(media_dir), ignore_errors=True)
                if media_backup is not None and media_backup.exists():
                    os.rename(str(media_backup), str(media_dir))
            elif media_dir.exists():
                # No pre-existing media dir; remove the one we created.
                shutil.rmtree(str(media_dir), ignore_errors=True)
            if row_updated:
                with master_db.transaction():
                    master_db.execute(
                        "UPDATE users SET display_name = ?, email = ? WHERE id = ?",
                        (orig_display, orig_email, user.id),
                    )
            raise ProfileImportError(
                f"Profile replace failed and was rolled back: {exc}"
            ) from exc

        # ---- Success: media backup is deleted; the DB backup is KEPT ----
        if moved_media and media_backup is not None:
            shutil.rmtree(str(media_backup), ignore_errors=True)

        updated = master_db.get_user(user.id)
        return {
            "user_id": user.id,
            "username": user.username,
            "display_name": updated.display_name if updated else new_display,
            "email": updated.email if updated else new_email,
            "warnings": warnings,
            "schema_verdict": preflight["verdict"],
            "entries": entry_count,
            "media_files_copied": media_copied,
            "backup_db_path": str(backup_db) if backup_db else None,
            "profile_uuid": replaced_uuid,
        }
    finally:
        shutil.rmtree(str(tmp_dir), ignore_errors=True)
