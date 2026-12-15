"""
Database Bridge for PyQt6 WebChannel
Provides Python-JavaScript communication for database operations.

This module composes domain-specific mixins from bridge_domains/ into
a single DatabaseBridge class exposed to the frontend via WebChannel.
"""

import sys
import traceback
from typing import Optional

from PyQt6.QtCore import QObject, pyqtSignal

from database import MasterDatabase, UserDatabase
from app_logging import ErrorLogger

# Re-export helpers for backward compatibility (used by tests)
from app.bridge_helpers import DateTimeEncoder, serialize_response  # noqa: F401

from app.bridge_domains import (
    AnkiBridgeMixin,
    AssistantProposalsBridgeMixin,
    AssistantSettingsBridgeMixin,
    AssistantEnginesBridgeMixin,
    ScreenBridgeMixin,
    SerializerMixin,
    PreferencesBridgeMixin,
    ProfileBridgeMixin,
    ProfileTransferBridgeMixin,
    BrowserPaneBridgeMixin,
    FolderSyncBridgeMixin,
    SttBridgeMixin,
    UtilityBridgeMixin,
    TagBridgeMixin,
    TimerBridgeMixin,
    NoteBridgeMixin,
    GoalsBridgeMixin,
    AliasBridgeMixin,
    SourceBridgeMixin,
    SessionBridgeMixin,
    EntryBridgeMixin,
    MediaBridgeMixin,
    HierarchyBridgeMixin,
    EdgesBridgeMixin,
    RelationsBridgeMixin,
    SubjectNeighbourhoodBridgeMixin,
    RelationExtractionBridgeMixin,
    SubjectRestoreBridgeMixin,
    ExamContextBridgeMixin,
    AssessmentBridgeMixin,
    CalendarBridgeMixin,
    WeightBridgeMixin,
    BrowsingBridgeMixin,
    AnalyticsBridgeMixin,
    DimensionBridgeMixin,
    DimensionAnalyticsBridgeMixin,
    ImportExportBridgeMixin,
    PluginDispatchMixin,
    PluginManagementMixin,
)
from app.bridge_domains.mcp_server import McpServerBridgeMixin


class DatabaseBridge(
    QObject,                      # MUST be first for PyQt6 MRO
    SerializerMixin,
    ExamContextBridgeMixin,
    AssessmentBridgeMixin,
    CalendarBridgeMixin,
    AnkiBridgeMixin,
    AssistantProposalsBridgeMixin,
    AssistantSettingsBridgeMixin,
    AssistantEnginesBridgeMixin,
    ScreenBridgeMixin,
    HierarchyBridgeMixin,
    EdgesBridgeMixin,
    RelationsBridgeMixin,
    SubjectNeighbourhoodBridgeMixin,
    RelationExtractionBridgeMixin,
    SubjectRestoreBridgeMixin,
    WeightBridgeMixin,
    DimensionBridgeMixin,
    DimensionAnalyticsBridgeMixin,
    SessionBridgeMixin,
    TimerBridgeMixin,
    EntryBridgeMixin,
    MediaBridgeMixin,
    NoteBridgeMixin,
    SourceBridgeMixin,
    TagBridgeMixin,
    AliasBridgeMixin,
    BrowsingBridgeMixin,
    AnalyticsBridgeMixin,
    GoalsBridgeMixin,
    ImportExportBridgeMixin,
    PreferencesBridgeMixin,
    ProfileBridgeMixin,
    ProfileTransferBridgeMixin,
    BrowserPaneBridgeMixin,
    FolderSyncBridgeMixin,
    SttBridgeMixin,
    UtilityBridgeMixin,
    PluginDispatchMixin,
    PluginManagementMixin,
    McpServerBridgeMixin,
):
    """
    Bridge class for Python-JavaScript database operations.

    All methods return JSON strings for JavaScript consumption.
    Methods use pyqtSlot decorator for WebChannel exposure.

    Domain logic lives in mixin classes under bridge_domains/.
    This class provides the QObject base, signals, and shared state.
    """

    # Signals for UI updates (must be on the QObject-derived class)
    examContextCreated = pyqtSignal(str)  # Emits exam_context_id
    examContextUpdated = pyqtSignal(str)  # Emits exam_context_id
    weightUpdated = pyqtSignal(str)       # Emits node_id
    userDatabaseLoaded = pyqtSignal(int)  # Emits user_id when a profile's DB is attached (selectProfile + test-mode loadTestUserDatabase)
    # #984 Wave 1: something changed in the assistant's proposal store from
    # OUTSIDE this connection (an MCP client filed a proposal). JSON:
    # {"kind": "proposals_changed", "pending": N}. Emitted by
    # app.assistant_notifier.AssistantNotifier; pages connect to it in their
    # own JS world through the channel (Wave 5 reuses it).
    assistantEvent = pyqtSignal(str)
    # #1092: who has the microphone, as JSON ({holder, label, view, phase})
    # or "null" when it is free. Emitted by SttBridgeMixin whenever the
    # lock changes; the entry form listens here and the WIMI panel through
    # the panel's own channel object, which relays it.
    microphoneChanged = pyqtSignal(str)

    def __init__(
        self,
        master_db: Optional[MasterDatabase] = None,
        user_db: Optional[UserDatabase] = None,
        error_logger: Optional[ErrorLogger] = None
    ):
        super().__init__()
        self.master_db = master_db
        self.user_db = user_db
        self.error_logger = error_logger
        self._plugin_registry = {}

    def set_user_database(self, user_db: UserDatabase):
        """Update the user database reference"""
        self.user_db = user_db

    def _log_error(self, message: str, context: dict = None):
        """Log an error if error logger is available.

        When called from inside an ``except`` block (the common case for
        bridge slots), capture the current exception's traceback and
        forward it so the log entry actually contains a stack trace.
        Without this, ``_log_error('Error updating foo: <e>')`` writes
        only the rendered message — useless for debugging a real user
        failure where you need to know which line raised.
        """
        if not self.error_logger:
            return
        exc_type, exc_value, _ = sys.exc_info()
        if exc_type is not None:
            self.error_logger.error(
                message,
                context=context,
                stack_trace=traceback.format_exc(),
            )
        else:
            self.error_logger.error(message, context=context)
