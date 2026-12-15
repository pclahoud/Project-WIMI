"""
Master Database Manager
Handles user accounts, app settings, and cross-user relationships
"""
import re
import json
import time
import shutil
from pathlib import Path
from typing import Optional, List, Dict, Any, Callable
from datetime import datetime, timedelta, timezone

from .base_db import BaseDatabase, DatabaseConnectionError, DatabaseIntegrityError
from .exceptions import (
    UserAlreadyExistsError, UserNotFoundError, DatabaseCreationError,
    InvalidUsernameError, DeletionError, InvalidUserTypeError, PrimaryAdminError
)
from .models import User, UserDatabaseSchema, AppSetting
from .migration_runner import MigrationRunner
from app_logging import ErrorLevel, ErrorCategory, ErrorContext



def _utc_now() -> datetime:
    """Now, as a naive UTC datetime -- the shape ``soft_deleted_at`` is read in.

    ``CURRENT_TIMESTAMP`` writes UTC and ``User.from_row`` parses it naive,
    so comparing it with ``datetime.now()`` mixes two clocks (#501, the
    #286 class). Compare it with this instead.
    """
    return datetime.now(timezone.utc).replace(tzinfo=None)

class MasterDatabase(BaseDatabase):
    """
    Master database manager for user accounts and app-level data.
    
    Database location: ~/.wimi/users.db
    User databases: ~/.wimi/users/user_XXX_username.db
    """
    
    VALID_USER_TYPES = {'student', 'power_user', 'admin'}
    VALID_ACCOUNT_STATUSES = {'active', 'suspended', 'disabled', 'soft_deleted'}
    DELETION_GRACE_PERIOD_DAYS = 10
    
    def __init__(
        self,
        data_dir: Optional[Path] = None,
        error_logger: Optional[Any] = None,
        read_only: bool = False,
    ):
        """
        Initialize master database.
        
        Args:
            data_dir: Base data directory (defaults to ~/.wimi)
            error_logger: Error logger instance for error tracking
            read_only: Open an existing ``users.db`` for the MCP server
                (#984 Wave 0): no directories are created, no migrations
                run, the connection carries ``read_only_authorizer``, and
                ``get_device_id`` returns ``None`` rather than minting one.
        """
        # Set up directories
        if data_dir is None:
            data_dir = Path.home() / '.wimi'
        
        self.data_dir = Path(data_dir)
        self.users_dir = self.data_dir / 'users'
        self.archive_dir = self.data_dir / 'archive'
        
        if read_only:
            self.error_logger = error_logger
            super().__init__(self.data_dir / 'users.db', read_only=True)
            return

        # Create directories if they don't exist
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.users_dir.mkdir(exist_ok=True)
        self.archive_dir.mkdir(exist_ok=True)
        
        # Set up error logger
        self.error_logger = error_logger
        
        # Initialize database connection
        db_path = self.data_dir / 'users.db'
        super().__init__(db_path)

        # Initialize schema if needed.
        #
        # Guarded for the same reason `UserDatabase.__init__` is: a master
        # migration that raises escapes this constructor before the
        # caller's assignment completes, so nothing is left holding an
        # object to close, and `users.db` stays open for the life of the
        # process. This instance of the defect was not the one filed —
        # #292 is about the per-user database, where a rollback has to
        # unlink the file — but it is the same two lines, and on Windows a
        # leaked handle on `users.db` is what turns one failing test into
        # a failure plus a teardown error (CLAUDE.md, Testing).
        with self.closing_on_failed_init():
            self._initialize_schema()
    
    def _initialize_schema(self) -> None:
        """Apply pending master-DB schema migrations via the versioned runner."""
        from .migrations.master import MIGRATIONS as MASTER_MIGRATIONS
        MigrationRunner(
            self.conn,
            MASTER_MIGRATIONS,
            scope="master",
            error_logger=self.error_logger,
        ).apply_pending()
    
    # ==================== User Management ====================
    
    def create_user(
        self,
        username: str,
        display_name: str,
        email: Optional[str] = None,
        user_types: Optional[List[str]] = None,
        is_primary_admin: bool = False
    ) -> User:
        """
        Create a new user account.
        
        Args:
            username: Unique username
            display_name: Display name for the user
            email: Optional email address
            user_types: List of user types (default: ['student'])
            is_primary_admin: Whether this is the primary admin
            
        Returns:
            Created User object
            
        Raises:
            UserAlreadyExistsError: If username or email already exists
            InvalidUsernameError: If username is invalid
            InvalidUserTypeError: If user_types contains invalid types
        """
        # Default to student if no types specified
        if user_types is None:
            user_types = ['student']
        
        # Validate inputs
        self._validate_username(username)
        self._validate_user_types(user_types)
        
        try:
            with self.transaction():
                # Check if primary admin already exists
                if is_primary_admin:
                    existing_admin = self.fetchone(
                        "SELECT id FROM users WHERE is_primary_admin = TRUE"
                    )
                    if existing_admin:
                        raise PrimaryAdminError("Primary admin already exists")
                
                # Generate database filename
                user_count = self._get_user_count() + 1
                sanitized = self._sanitize_username(username)
                db_filename = f"user_{user_count:03d}_{sanitized}.db"
                
                # Insert user record
                cursor = self.execute("""
                    INSERT INTO users (
                        username, display_name, email, user_type,
                        database_filename, account_status, is_primary_admin,
                        cloud_sync_enabled, cloud_user_id,
                        deletion_confirmed, database_encryption_enabled,
                        can_manage_users, can_view_all_statistics,
                        can_export_all_data, can_manage_app_settings,
                        current_schema_version
                    ) VALUES (?, ?, ?, ?, ?, 'active', ?, FALSE, NULL, FALSE, FALSE, ?, ?, ?, ?, '1.0.0')
                """, (
                    username,
                    display_name,
                    email,
                    json.dumps(user_types),
                    db_filename,
                    is_primary_admin,
                    'admin' in user_types,  # Admins can manage users
                    'admin' in user_types,  # Admins can view all stats
                    'admin' in user_types,  # Admins can export data
                    'admin' in user_types   # Admins can manage settings
                ))
                
                user_id = cursor.lastrowid
                
                # Create schema tracking record
                self.execute("""
                    INSERT INTO user_database_schemas (
                        user_id, database_filename, current_schema_version,
                        needs_migration, migration_backup_created
                    ) VALUES (?, ?, '1.0.0', FALSE, FALSE)
                """, (user_id, db_filename))
                
                if self.error_logger:
                    self.error_logger.info(
                        f"Created user: {username} (ID: {user_id})",
                        category=ErrorCategory.DATABASE
                    )
                
                return self.get_user(user_id)
        
        except DatabaseIntegrityError as e:
            if self.error_logger:
                self.error_logger.error(
                    f"User already exists: {username}",
                    category=ErrorCategory.DATABASE,
                    error=e
                )
            raise UserAlreadyExistsError(f"User '{username}' already exists") from e
    
    def get_user(self, user_id: Optional[int] = None, username: Optional[str] = None) -> Optional[User]:
        """
        Get user by ID or username.
        
        Args:
            user_id: User ID to fetch
            username: Username to fetch
            
        Returns:
            User object or None if not found
        """
        if user_id is not None:
            row = self.fetchone("SELECT * FROM users WHERE id = ?", (user_id,))
        elif username is not None:
            row = self.fetchone("SELECT * FROM users WHERE username = ?", (username,))
        else:
            raise ValueError("Must provide either user_id or username")
        
        return User.from_db_row(row) if row else None
    
    def get_user_by_username(self, username: str) -> Optional[User]:
        """Get user by username (convenience method)"""
        return self.get_user(username=username)
    
    def get_all_users(
        self,
        include_deleted: bool = False,
        account_status: Optional[str] = None
    ) -> List[User]:
        """
        Get all users.
        
        Args:
            include_deleted: Include soft-deleted users
            account_status: Filter by specific account status
            
        Returns:
            List of User objects
        """
        query = "SELECT * FROM users WHERE 1=1"
        params = []
        
        if not include_deleted:
            query += " AND account_status != 'soft_deleted'"
        
        if account_status:
            query += " AND account_status = ?"
            params.append(account_status)
        
        query += " ORDER BY created_at DESC"
        
        rows = self.fetchall(query, tuple(params) if params else None)
        return [User.from_db_row(row) for row in rows]
    
    def update_user(
        self,
        user_id: int,
        display_name: Optional[str] = None,
        email: Optional[str] = None,
        user_types: Optional[List[str]] = None,
        account_status: Optional[str] = None
    ) -> User:
        """
        Update user information.
        
        Args:
            user_id: User ID to update
            display_name: New display name
            email: New email
            user_types: New user types
            account_status: New account status
            
        Returns:
            Updated User object
            
        Raises:
            UserNotFoundError: If user doesn't exist
        """
        user = self.get_user(user_id)
        if not user:
            raise UserNotFoundError(f"User {user_id} not found")
        
        updates = []
        params = []
        
        if display_name is not None:
            updates.append("display_name = ?")
            params.append(display_name)
        
        if email is not None:
            updates.append("email = ?")
            params.append(email)
        
        if user_types is not None:
            self._validate_user_types(user_types)
            updates.append("user_type = ?")
            params.append(json.dumps(user_types))
        
        if account_status is not None:
            if account_status not in self.VALID_ACCOUNT_STATUSES:
                raise ValueError(f"Invalid account status: {account_status}")
            updates.append("account_status = ?")
            params.append(account_status)
        
        if not updates:
            return user
        
        params.append(user_id)
        query = f"UPDATE users SET {', '.join(updates)} WHERE id = ?"
        
        with self.transaction():
            self.execute(query, tuple(params))

        return self.get_user(user_id)

    def touch_user_last_active(self, user_id: int) -> None:
        """
        Update a user's last_active_at timestamp to now.

        Args:
            user_id: User ID to touch (no-op if the user doesn't exist)
        """
        with self.transaction():
            self.execute(
                "UPDATE users SET last_active_at = CURRENT_TIMESTAMP WHERE id = ?",
                (user_id,)
            )

    @staticmethod
    def _database_file_names(db_filename: str) -> List[str]:
        """A user database's file and the WAL sidecars that belong with it."""
        return [db_filename, f"{db_filename}-wal", f"{db_filename}-shm"]

    def media_dir_for(self, user_id: int, username: str) -> Path:
        """A profile's media folder: ``{data_dir}/media/user_{id}_{username}``.

        Mirrors ``MediaManager.user_media_path``, which lives in the app layer
        and so cannot be imported here.
        """
        return self.data_dir / "media" / f"user_{user_id}_{username}"

    def soft_delete_user(self, user_id: int) -> None:
        """
        Soft delete a user (10-day grace period before permanent deletion).
        
        Args:
            user_id: User ID to delete
            
        Raises:
            UserNotFoundError: If user doesn't exist
            PrimaryAdminError: If attempting to delete primary admin
        """
        user = self.get_user(user_id)
        if not user:
            raise UserNotFoundError(f"User {user_id} not found")
        
        if user.is_primary_admin:
            raise PrimaryAdminError("Cannot delete primary admin")
        
        try:
            with self.transaction():
                self.execute("""
                    UPDATE users 
                    SET account_status = 'soft_deleted',
                        soft_deleted_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                """, (user_id,))
                
                # Move user database to archive, with any -wal/-shm beside
                # it: a -wal left in users/ holds commits the archived file
                # lacks, and would belong to no profile (#496)
                for name in self._database_file_names(user.database_filename):
                    user_db_path = self.users_dir / name
                    if user_db_path.exists():
                        shutil.move(str(user_db_path), str(self.archive_dir / name))
            
            if self.error_logger:
                self.error_logger.info(
                    f"Soft deleted user: {user.username}",
                    category=ErrorCategory.DATABASE
                )
        
        except Exception as e:
            if self.error_logger:
                self.error_logger.error(
                    f"Failed to soft delete user: {user.username}",
                    category=ErrorCategory.DATABASE,
                    error=e
                )
            raise DeletionError(f"Failed to delete user {user_id}") from e
    
    def confirm_user_deletion(self, user_id: int) -> None:
        """
        Confirm deletion of a soft-deleted user.
        User will be permanently deleted after grace period.
        
        Args:
            user_id: User ID to confirm deletion
        """
        with self.transaction():
            self.execute(
                "UPDATE users SET deletion_confirmed = TRUE WHERE id = ?",
                (user_id,)
            )
    
    def restore_user(self, user_id: int) -> User:
        """
        Restore a soft-deleted user within grace period.
        
        Args:
            user_id: User ID to restore
            
        Returns:
            Restored User object
            
        Raises:
            UserNotFoundError: If user doesn't exist
            DeletionError: If grace period has expired
        """
        user = self.get_user(user_id)
        if not user:
            raise UserNotFoundError(f"User {user_id} not found")
        
        if user.account_status != 'soft_deleted':
            raise DeletionError(f"User {user_id} is not deleted")
        
        # Check grace period
        if user.soft_deleted_at:
            grace_end = user.soft_deleted_at + timedelta(days=self.DELETION_GRACE_PERIOD_DAYS)
            if _utc_now() > grace_end and user.deletion_confirmed:
                raise DeletionError(f"Grace period expired for user {user_id}")
        
        try:
            with self.transaction():
                self.execute("""
                    UPDATE users 
                    SET account_status = 'active',
                        soft_deleted_at = NULL,
                        deletion_confirmed = FALSE
                    WHERE id = ?
                """, (user_id,))
                
                # Restore user database (and its sidecars) from archive
                for name in self._database_file_names(user.database_filename):
                    archive_path = self.archive_dir / name
                    if archive_path.exists():
                        shutil.move(str(archive_path), str(self.users_dir / name))
            
            return self.get_user(user_id)
        
        except Exception as e:
            if self.error_logger:
                self.error_logger.error(
                    f"Failed to restore user: {user.username}",
                    category=ErrorCategory.DATABASE,
                    error=e
                )
            raise DeletionError(f"Failed to restore user {user_id}") from e
    
    def deletion_days_remaining(self, user: User) -> int:
        """Whole days left before a soft-deleted profile is purged (#501).

        Counted in UTC because ``soft_deleted_at`` is: it is written by
        SQLite's ``CURRENT_TIMESTAMP`` and read back naive. Elapsed time is
        floored to whole days, so the figure never overstates what is left
        by more than the part of a day already spent.
        """
        grace = self.DELETION_GRACE_PERIOD_DAYS
        if user.soft_deleted_at is None:
            return grace
        elapsed_days = max(0, (_utc_now() - user.soft_deleted_at).days)
        return grace - elapsed_days

    def permanently_delete_expired_users(
        self, on_purged: Optional[Callable[[str], None]] = None
    ) -> List[int]:
        """
        Permanently delete users past grace period.
        Should be run periodically (e.g., daily cron job).

        ``on_purged(profile_uuid)`` is called after each profile is gone,
        for what lives outside both databases (#1193 Wave 2: the plan
        engines' sign-in in the credential store and the profile's engine
        folders). It is skipped while another profile row still carries the
        same uuid, which two installs of one archive legitimately do (#124):
        those are one profile's sign-in, and the other copy still uses it.
        A failure there is logged and never undoes the delete.
        
        Returns:
            List of deleted user IDs
        """
        # The cutoff is computed by SQLite, in the regime the stamp was
        # written in (#501): CURRENT_TIMESTAMP is UTC and so is
        # datetime('now'), and both are 'YYYY-MM-DD HH:MM:SS', so the
        # comparison is chronological. A Python cutoff was local time, and
        # its isoformat() separator 'T' sorts after the stamp's ' ', which
        # made every stamp on the cutoff DATE compare as expired.
        rows = self.fetchall("""
            SELECT id, username, database_filename, profile_uuid
            FROM users 
            WHERE account_status = 'soft_deleted'
              AND deletion_confirmed = TRUE
              AND soft_deleted_at <= datetime('now', ?)
        """, (f'-{int(self.DELETION_GRACE_PERIOD_DAYS)} days',))
        
        deleted_ids = []
        
        for row in rows:
            user_id = row['id']
            username = row['username']
            db_filename = row['database_filename']
            
            try:
                with self.transaction():
                    # Delete user record
                    self.execute("DELETE FROM users WHERE id = ?", (user_id,))

                    # The images go too: the delete modal promises "all its
                    # entries and data", and once the row is gone nothing can
                    # find this folder again (#506, #496). Removed first and
                    # inside the transaction, so a file Windows refuses to
                    # delete rolls the row back and the next launch retries.
                    media_dir = self.media_dir_for(user_id, username)
                    if media_dir.exists():
                        shutil.rmtree(media_dir)

                    # Delete archived database file and its sidecars
                    for name in self._database_file_names(db_filename):
                        archive_path = self.archive_dir / name
                        if archive_path.exists():
                            archive_path.unlink()
                
                deleted_ids.append(user_id)
                self._release_purged_profile(row['profile_uuid'], on_purged)
                
                if self.error_logger:
                    self.error_logger.info(
                        f"Permanently deleted user: {username}",
                        category=ErrorCategory.DATABASE
                    )
            
            except Exception as e:
                if self.error_logger:
                    self.error_logger.error(
                        f"Failed to permanently delete user: {username}",
                        category=ErrorCategory.DATABASE,
                        error=e
                    )
        
        return deleted_ids
    
    def _release_purged_profile(
        self, profile_uuid: Optional[str], on_purged: Optional[Callable[[str], None]]
    ) -> None:
        if on_purged is None or not profile_uuid:
            return
        if self.find_users_by_profile_uuid(profile_uuid):
            return
        try:
            on_purged(str(profile_uuid))
        except Exception as e:
            if self.error_logger:
                self.error_logger.error(
                    "Failed to release a deleted profile's assistant sign-in",
                    category=ErrorCategory.DATABASE,
                    error=e
                )

    def email_in_use(self, email: str) -> bool:
        """
        Check whether any user record (including soft-deleted ones) uses this email.

        ``users.email`` carries a UNIQUE constraint, so importing a profile
        whose email is already registered must drop the email instead of
        failing the whole import.

        Args:
            email: Email address to check (None/empty returns False)

        Returns:
            True if some user row already has this email
        """
        if not email:
            return False
        row = self.fetchone("SELECT 1 AS present FROM users WHERE email = ?", (email,))
        return row is not None

    def remove_user_record(self, user_id: int) -> None:
        """
        Hard-delete a user's registry rows (``users`` + ``user_database_schemas``).

        FOR PROFILE-IMPORT ROLLBACK ONLY. This is deliberately distinct from
        :meth:`soft_delete_user` (the user-facing deletion flow with its
        10-day grace period): when ``install_profile_as_new`` fails partway
        through, the freshly created registry row must disappear without a
        trace so the failed import leaves zero residue. Does not touch any
        files on disk — the import rollback handles those separately.

        Args:
            user_id: User ID whose registry rows should be removed
        """
        with self.transaction():
            self.execute(
                "DELETE FROM user_database_schemas WHERE user_id = ?", (user_id,)
            )
            self.execute("DELETE FROM users WHERE id = ?", (user_id,))

        if self.error_logger:
            self.error_logger.info(
                f"Removed user record {user_id} (import rollback)",
                category=ErrorCategory.DATABASE
            )

    # ==================== User Database Management ====================
    
    def ensure_user_database(self, user_id: int) -> Path:
        """
        Ensure user database exists, create if needed (lazy creation).
        Call this before opening a user's database.
        
        Args:
            user_id: User ID
            
        Returns:
            Path to user database file
            
        Raises:
            UserNotFoundError: If user doesn't exist
            DatabaseCreationError: If database creation fails
        """
        user = self.get_user(user_id)
        if not user:
            raise UserNotFoundError(f"User {user_id} not found")
        
        user_db_path = self.users_dir / user.database_filename
        
        if not user_db_path.exists():
            try:
                self._create_user_database(user_id, user.username, user_db_path)
                
                # Verify creation
                if not user_db_path.exists():
                    raise DatabaseCreationError(
                        f"Database file not created: {user_db_path}"
                    )
                
                if self.error_logger:
                    self.error_logger.info(
                        f"Created user database: {user.database_filename}",
                        category=ErrorCategory.DATABASE
                    )
            
            except Exception as e:
                if self.error_logger:
                    self.error_logger.critical(
                        f"Failed to create user database for {user.username}",
                        category=ErrorCategory.DATABASE,
                        error=e
                    )
                raise DatabaseCreationError(
                    f"Failed to create database for user {user_id}"
                ) from e
        
        return user_db_path
    
    def _create_user_database(self, user_id: int, username: str, db_path: Path) -> None:
        """
        Create a new user database file with Phase 1 schema.
        
        Args:
            user_id: User ID
            username: Username for logging
            db_path: Path where database should be created
        """
        import sqlite3
        
        # Read Phase 1 user schema
        schema_path = Path(__file__).parent / 'schema' / 'user_db_schema_v1_phase1.sql'
        
        if not schema_path.exists():
            raise FileNotFoundError(f"User schema file not found: {schema_path}")
        
        with open(schema_path, 'r') as f:
            schema_sql = f.read()
        
        # Create and initialize database
        conn = sqlite3.connect(str(db_path))
        try:
            conn.executescript(schema_sql)
            conn.commit()
        finally:
            conn.close()
    
    # ==================== Bootstrap & First User ====================
    
    def bootstrap_first_user(
        self,
        username: str,
        display_name: str,
        email: Optional[str] = None
    ) -> User:
        """
        Create the first user (primary admin) during initial setup.
        
        Args:
            username: Admin username
            display_name: Admin display name
            email: Admin email
            
        Returns:
            Created admin User object
            
        Raises:
            PrimaryAdminError: If primary admin already exists
        """
        # Check if any users exist
        user_count = self._get_user_count()
        if user_count > 0:
            raise PrimaryAdminError("Users already exist, cannot bootstrap")
        
        return self.create_user(
            username=username,
            display_name=display_name,
            email=email,
            user_types=['admin', 'student'],
            is_primary_admin=True
        )
    
    # ==================== App Settings ====================
    
    def get_setting(self, setting_key: str) -> Optional[AppSetting]:
        """Get an app setting by key"""
        row = self.fetchone(
            "SELECT * FROM app_settings WHERE setting_key = ?",
            (setting_key,)
        )
        return AppSetting.from_db_row(row) if row else None
    
    def set_setting(
        self,
        setting_key: str,
        setting_value: str,
        setting_type: str = 'string',
        description: Optional[str] = None,
        requires_admin: bool = False,
        updated_by_user_id: Optional[int] = None
    ) -> AppSetting:
        """Set or update an app setting"""
        valid_types = {'string', 'integer', 'boolean', 'json'}
        if setting_type not in valid_types:
            raise ValueError(f"Invalid setting type: {setting_type}")
        
        with self.transaction():
            # Try to update existing
            self.execute("""
                INSERT INTO app_settings (
                    setting_key, setting_value, setting_type, description,
                    requires_admin, updated_by_user_id
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(setting_key) DO UPDATE SET
                    setting_value = excluded.setting_value,
                    setting_type = excluded.setting_type,
                    description = excluded.description,
                    requires_admin = excluded.requires_admin,
                    updated_by_user_id = excluded.updated_by_user_id,
                    updated_at = CURRENT_TIMESTAMP
            """, (setting_key, setting_value, setting_type, description, requires_admin, updated_by_user_id))
        
        return self.get_setting(setting_key)
    
    # ==================== Device Identity (#126) ====================

    #: ``app_settings`` keys for this installation's identity. They live
    #: in the MASTER database on purpose: master is per-install and is
    #: never packed into a ``.wimi`` archive (``build_profile_archive``
    #: writes the manifest, ``user.db`` and media, and nothing else), so
    #: an id kept here cannot travel with a profile. That is the whole
    #: requirement — ``ankiconnect_host = 'localhost'`` denotes a
    #: different machine on each device, so the thing that names the
    #: machine must stay behind.
    DEVICE_ID_SETTING_KEY = 'device.id'
    DEVICE_NAME_SETTING_KEY = 'device.name'

    def get_device_id(self) -> str:
        """This installation's device id, minting it on first use.

        Stable across restarts because it is a row in ``users.db``, and
        absent from every profile archive because ``users.db`` is not in
        one. Pass it to ``UserDatabase(..., device_id=...)`` so
        ``device_settings`` has something to key on.
        """
        existing = self.get_setting(self.DEVICE_ID_SETTING_KEY)
        if existing is not None and existing.setting_value:
            return str(existing.setting_value)
        if self._read_only:
            # Minting is a write. A machine with no id has never run WIMI's
            # GUI, so there are no device settings to key on either.
            return None

        import uuid as _uuid

        minted = str(_uuid.uuid4())
        self.set_setting(
            self.DEVICE_ID_SETTING_KEY,
            minted,
            description=(
                'This installation. Names the machine, never the student '
                '- it must not travel inside a .wimi archive (#126).'
            ),
        )
        # Re-read rather than trusting the mint: two processes racing on
        # the same app-data directory must agree on one id, and the
        # ON CONFLICT upsert means the second write wins the row.
        row = self.get_setting(self.DEVICE_ID_SETTING_KEY)
        return str(row.setting_value) if row and row.setting_value else minted

    def get_device_name(self) -> str:
        """A human-recognisable label for this machine.

        Cosmetic — the id is what keys anything. Falls back to the host
        name so a fresh install has something better than a UUID to show.
        """
        existing = self.get_setting(self.DEVICE_NAME_SETTING_KEY)
        if existing is not None and existing.setting_value:
            return str(existing.setting_value)
        import platform
        return platform.node() or 'This device'

    def set_device_name(self, name: str) -> str:
        """Rename this machine. The id is stable; only the label changes."""
        cleaned = (name or '').strip()
        if not cleaned:
            raise ValueError('Device name cannot be blank')
        self.set_setting(
            self.DEVICE_NAME_SETTING_KEY,
            cleaned,
            description='Human-readable label for this installation.',
        )
        return cleaned

    # ==================== Profile Identity (#129) ====================

    def record_profile_uuid(self, user_id: int, profile_uuid: str) -> None:
        """Mirror a profile's own identifier into the registry.

        The authority is ``profile_identity.profile_uuid`` inside the
        user database — it travels with the data and so can never be out
        of step with it. This copy is an index, re-derived every time a
        profile is opened or installed, so a divergence is always
        resolved in the user database's favour. Writing it is therefore
        always an overwrite, never a merge.
        """
        if not profile_uuid:
            return
        with self.transaction():
            self.execute(
                "UPDATE users SET profile_uuid = ? WHERE id = ?",
                (str(profile_uuid), user_id),
            )

    def find_users_by_profile_uuid(
        self, profile_uuid: str, exclude_user_id: Optional[int] = None
    ) -> List[User]:
        """Every locally-registered profile carrying this identifier.

        Normally zero or one. **More than one is legitimate**, not a
        corruption: ``install_profile_as_new()`` forks on a name
        collision by design, and #22 comment #1454 decided "keep both" is
        one of the two options a student is offered at first connect. So
        the column is indexed but not ``UNIQUE``, and callers get a list
        and decide. Choosing between copies is fork resolution (#124) and
        is deliberately not done here.
        """
        if not profile_uuid:
            return []
        sql = "SELECT * FROM users WHERE profile_uuid = ?"
        params: List[Any] = [str(profile_uuid)]
        if exclude_user_id is not None:
            sql += " AND id != ?"
            params.append(exclude_user_id)
        sql += " ORDER BY id"
        return [User.from_db_row(r) for r in self.fetchall(sql, tuple(params))]

    # ==================== Validation & Utilities ====================
    
    def _validate_username(self, username: str) -> None:
        """Validate username meets requirements"""
        if not username or len(username) < 3:
            raise InvalidUsernameError("Username must be at least 3 characters")
        
        if not re.match(r'^[a-zA-Z0-9_-]+$', username):
            raise InvalidUsernameError(
                "Username can only contain letters, numbers, hyphens, and underscores"
            )
    
    def _validate_user_types(self, user_types: List[str]) -> None:
        """Validate user types are valid"""
        invalid = set(user_types) - self.VALID_USER_TYPES
        if invalid:
            raise InvalidUserTypeError(
                f"Invalid user types: {invalid}. Valid types: {self.VALID_USER_TYPES}"
            )
    
    def _sanitize_username(self, username: str) -> str:
        """Sanitize username for use in filenames"""
        # Replace spaces with underscores
        sanitized = username.replace(' ', '_')
        # Remove any characters that aren't alphanumeric, underscore, or hyphen
        sanitized = re.sub(r'[^a-zA-Z0-9_-]', '', sanitized)
        # Limit length to 50 characters for filesystem compatibility
        sanitized = sanitized[:50]
        return sanitized.lower()
    
    def _get_user_count(self) -> int:
        """Get total number of users (including deleted)"""
        result = self.fetchone("SELECT COUNT(*) as count FROM users")
        return result['count'] if result else 0
