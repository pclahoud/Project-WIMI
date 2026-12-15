"""
WIMI Bridge Domain Mixins.
Each mixin encapsulates a domain of bridge operations.
Composed into DatabaseBridge via multiple inheritance.
"""

from ._serializers import SerializerMixin
from .preferences import PreferencesBridgeMixin
from .assessment import AssessmentBridgeMixin
from .calendar import CalendarBridgeMixin
from .assistant_proposals import AssistantProposalsBridgeMixin
from .assistant_settings import AssistantSettingsBridgeMixin
from .assistant_engines import AssistantEnginesBridgeMixin
from .screen import ScreenBridgeMixin
from .anki import AnkiBridgeMixin
from .profiles import ProfileBridgeMixin
from .profile_transfer import ProfileTransferBridgeMixin
from .browser_pane import BrowserPaneBridgeMixin
from .foldersync import FolderSyncBridgeMixin
from .stt import SttBridgeMixin
from .utility import UtilityBridgeMixin
from .tags import TagBridgeMixin
from .timer import TimerBridgeMixin
from .notes import NoteBridgeMixin
from .goals import GoalsBridgeMixin
from .aliases import AliasBridgeMixin
from .sources import SourceBridgeMixin
from .sessions import SessionBridgeMixin
from .entries import EntryBridgeMixin
from .media import MediaBridgeMixin
from .hierarchy import HierarchyBridgeMixin
from .edges import EdgesBridgeMixin
from .relations import RelationsBridgeMixin
from .subject_neighbourhood import SubjectNeighbourhoodBridgeMixin
from .relation_extraction import RelationExtractionBridgeMixin
from .subject_restore import SubjectRestoreBridgeMixin
from .exam_contexts import ExamContextBridgeMixin
from .weights import WeightBridgeMixin
from .browsing import BrowsingBridgeMixin
from .analytics import AnalyticsBridgeMixin
from .dimensions import DimensionBridgeMixin
from .dimension_analytics import DimensionAnalyticsBridgeMixin
from .import_export import ImportExportBridgeMixin
from .plugin_dispatch import PluginDispatchMixin
from .plugin_management import PluginManagementMixin

__all__ = [
    'SerializerMixin',
    'AssistantProposalsBridgeMixin',
    'AssistantSettingsBridgeMixin',
    'AssistantEnginesBridgeMixin',
    'ScreenBridgeMixin',
    'PreferencesBridgeMixin',
    'ProfileBridgeMixin',
    'ProfileTransferBridgeMixin',
    'BrowserPaneBridgeMixin',
    'FolderSyncBridgeMixin',
    'SttBridgeMixin',
    'UtilityBridgeMixin',
    'TagBridgeMixin',
    'TimerBridgeMixin',
    'NoteBridgeMixin',
    'GoalsBridgeMixin',
    'AliasBridgeMixin',
    'SourceBridgeMixin',
    'SessionBridgeMixin',
    'EntryBridgeMixin',
    'MediaBridgeMixin',
    'HierarchyBridgeMixin',
    'EdgesBridgeMixin',
    'RelationsBridgeMixin',
    'SubjectNeighbourhoodBridgeMixin',
    'RelationExtractionBridgeMixin',
    'SubjectRestoreBridgeMixin',
    'ExamContextBridgeMixin',
    'WeightBridgeMixin',
    'BrowsingBridgeMixin',
    'AnalyticsBridgeMixin',
    'DimensionBridgeMixin',
    'DimensionAnalyticsBridgeMixin',
    'ImportExportBridgeMixin',
    'PluginDispatchMixin',
    'PluginManagementMixin',
    'AssessmentBridgeMixin',
    'CalendarBridgeMixin',
    'AnkiBridgeMixin',
]
