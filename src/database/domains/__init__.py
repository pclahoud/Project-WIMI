"""WIMI Database domain mixins.

All mixins are composed into the UserDatabase class via multiple inheritance.
They share state through ``self.*`` and must NOT import each other.
"""

from ._base import SharedHelpersMixin
from .schema_migrations import SchemaMigrationMixin
from .preferences import PreferencesMixin
from .device_settings import DeviceSettingsMixin
from .exam_contexts import ExamContextMixin
from .hierarchy import HierarchyMixin
from .edges import EdgesMixin
from .relations import RelationsMixin
from .subject_neighbourhood import SubjectNeighbourhoodMixin
from .tags import TagsMixin
from .sessions import SessionsMixin
from .timer import TimerMixin
from .sources import SourcesMixin
from .entries import EntriesMixin
from .media import MediaMixin
from .notes import NotesMixin
from .analytics import AnalyticsMixin
from .analytics_advanced import AdvancedAnalyticsMixin
from .goals import GoalsMixin
from .dimensions import DimensionsMixin
from .aliases import AliasesMixin
from .import_export import ImportExportMixin
from .subject_import import SubjectImportMixin
from .subject_restore import SubjectRestoreMixin
from .plugin_data import PluginDataMixin
from .assessments import AssessmentsMixin
from .calendar import CalendarMixin
from .anki import AnkiMixin
from .proposals import ProposalsMixin
from .assistant_conversations import AssistantConversationsMixin
from .assistant_memories import AssistantMemoriesMixin
from .assistant_loops import AssistantLoopsMixin

__all__ = [
    'SharedHelpersMixin',
    'SchemaMigrationMixin',
    'PreferencesMixin',
    'DeviceSettingsMixin',
    'ExamContextMixin',
    'HierarchyMixin',
    'EdgesMixin',
    'RelationsMixin',
    'SubjectNeighbourhoodMixin',
    'TagsMixin',
    'SessionsMixin',
    'TimerMixin',
    'SourcesMixin',
    'EntriesMixin',
    'MediaMixin',
    'NotesMixin',
    'AnalyticsMixin',
    'AdvancedAnalyticsMixin',
    'GoalsMixin',
    'DimensionsMixin',
    'AliasesMixin',
    'ImportExportMixin',
    'SubjectImportMixin',
    'SubjectRestoreMixin',
    'PluginDataMixin',
    'AssessmentsMixin',
    'CalendarMixin',
    'AnkiMixin',
    'ProposalsMixin',
    'AssistantConversationsMixin',
    'AssistantMemoriesMixin',
    'AssistantLoopsMixin',
]
