"""
Custom Database Exceptions
"""

from .base_db import BaseDatabaseError


class DatabaseError(Exception):
    """Base exception for all database errors"""
    pass


class UserAlreadyExistsError(DatabaseError):
    """Raised when attempting to create a user that already exists"""
    pass


class UserNotFoundError(DatabaseError):
    """Raised when user cannot be found"""
    pass


class DatabaseCreationError(DatabaseError):
    """Raised when user database file creation fails"""
    pass


class InvalidUsernameError(DatabaseError):
    """Raised when username doesn't meet requirements"""
    pass


class DeletionError(DatabaseError):
    """Raised when user deletion fails"""
    pass


class InvalidUserTypeError(DatabaseError):
    """Raised when invalid user type is specified"""
    pass


class PrimaryAdminError(DatabaseError):
    """Raised when attempting invalid operations on primary admin"""
    pass


# UserDatabase-specific exceptions

class PreferencesError(DatabaseError):
    """Raised when preferences operation fails"""
    pass


class ExamContextNotFoundError(DatabaseError):
    """Raised when exam context cannot be found"""
    pass


class PrimaryExamError(DatabaseError):
    """Raised when primary exam constraint is violated"""
    pass


class HierarchyVersionError(DatabaseError):
    """Raised when hierarchy version operation fails"""
    pass


class SubjectNodeNotFoundError(DatabaseError):
    """Raised when subject node cannot be found"""
    pass


class InvalidWeightError(DatabaseError):
    """Raised when weight values are invalid"""
    pass


class CircularReferenceError(DatabaseError):
    """Raised when operation would create circular reference in hierarchy"""
    pass


class InvalidHierarchyStructureError(DatabaseError):
    """Raised when hierarchy structure is invalid"""
    pass


# Phase 1 UserDatabase exceptions

class ValidationError(DatabaseError):
    """Raised when input validation fails"""
    pass


class SubjectNodeError(DatabaseError):
    """Raised when subject node operation fails"""
    pass


class SubjectRestoreError(DatabaseError):
    """Raised when a delete batch cannot be restored (#37).

    Distinct from :class:`SubjectNodeError` because the failure is about
    the *batch* rather than a node: the batch is unknown, every member was
    deleted again afterwards, it belongs to a dimension archive that must
    be restored as a whole, or restoring it would leave a node with only
    archived parents -- invisible, the state #15 removes edges to prevent
    (#260). Every one of those is a sentence the student can act on, which
    is why they are raised here rather than surfacing as an IntegrityError
    from three frames down.
    """
    pass


class QuestionAnalysisError(DatabaseError):
    """Raised when question analysis operation fails"""
    pass


class TagError(DatabaseError):
    """Raised when tag operation fails"""
    pass


class PreferenceError(DatabaseError):
    """Raised when preference operation fails"""
    pass


# ==================== Phase 2 Exceptions ====================

class ExamContextError(DatabaseError):
    """Raised when exam context operations fail"""
    pass


class ExamContextNotCreatedError(ExamContextError):
    """Raised when exam context creation fails"""
    pass


class ExamContextAlreadyExistsError(ExamContextError):
    """Raised when attempting to create a duplicate exam context"""
    pass


class WeightValidationError(ValidationError):
    """Raised when weight validation fails"""
    pass


class WeightBalancingError(WeightValidationError):
    """Raised when weight balancing calculation fails"""
    pass


class AllocationFeasibilityError(BaseDatabaseError):
    """Raised when Hamilton allocator inputs are structurally invalid.

    Reserved for *structural* bad input — negative weights, negative
    ``total_questions``, etc. Rounding-class infeasibility (the
    ``Σ⌈child_lo·N/100⌉ > ⌊parent_hi·N/100⌋`` case) is **not** an
    exception; it is surfaced as a return value by the Stage 7
    feasibility checker per
    ``docs/planning/WEIGHT_ALLOCATION_IMPLEMENTATION_PLAN.md``.
    """
    pass


class HierarchyLevelError(DatabaseError):
    """Raised when hierarchy level operations fail"""
    pass


# ==================== Phase 4 Exceptions ====================

class ReviewSessionError(DatabaseError):
    """Raised when review session operations fail"""
    pass


class ReviewSessionNotFoundError(ReviewSessionError):
    """Raised when review session cannot be found"""
    pass


class QuestionEntryError(DatabaseError):
    """Raised when question entry operations fail"""
    pass


class QuestionEntryNotFoundError(QuestionEntryError):
    """Raised when question entry cannot be found"""
    pass


class QuestionSourceError(DatabaseError):
    """Raised when question source operations fail"""
    pass


class MediaError(DatabaseError):
    """Raised when media operations fail"""
    pass


# ==================== Phase 7 Exceptions ====================

class DimensionError(DatabaseError):
    """Raised when dimension operations fail"""
    pass


class DimensionNotFoundError(DimensionError):
    """Raised when dimension cannot be found"""
    pass


class DimensionAlreadyExistsError(DimensionError):
    """Raised when attempting to create a duplicate dimension"""
    pass


class HierarchyTagError(DatabaseError):
    """Raised when hierarchy tag operations fail"""
    pass


class HierarchyTagNotFoundError(HierarchyTagError):
    """Raised when hierarchy tag cannot be found"""
    pass


class DuplicateTagError(HierarchyTagError):
    """Raised when attempting to create a duplicate tag"""
    pass


# ==================== Psychometric Assessment Exceptions ====================
# See docs/planning/PSYCHOMETRIC_ASSESSMENT_IMPLEMENTATION_PLAN.md (Stage 1).


class AssessmentError(DatabaseError):
    """Base class for psychometric-assessment operation failures."""
    pass


class AssessmentNotFoundError(AssessmentError):
    """Raised when an assessment row cannot be found or is not owned by the current user."""
    pass


class AssessmentAlreadyCompleteError(AssessmentError):
    """Raised when attempting to mutate an administration that is already finished."""
    pass


class InvalidLikertResponseError(AssessmentError):
    """Raised when a raw response is outside the item's scale bounds or the item code is unknown."""
    pass


class PlannedSessionError(DatabaseError):
    """A planned session, template or calendar request was refused, with a
    sentence (#778). Raised instead of letting an IntegrityError out."""
    pass


class AnkiDataError(DatabaseError):
    """An Anki template, match or setting was refused, with a sentence (#784).
    Raised instead of letting an IntegrityError out."""
    pass


class ProfileSchemaMismatchError(DatabaseError):
    """A read-only open found a profile whose schema this WIMI does not match.

    Raised by ``UserDatabase(..., read_only=True)`` (#984 Wave 0), which
    never runs migrations: a profile ``behind`` the binary is opened by WIMI
    itself first, which migrates it; one ``ahead`` was written by a newer
    WIMI. ``missing`` and ``unknown`` are the migration versions this binary
    has and the file lacks, and the reverse.
    """

    def __init__(self, missing, unknown):
        self.missing = sorted(missing)
        self.unknown = sorted(unknown)
        if self.missing:
            self.state = 'behind'
            message = (
                "This profile has not been opened by this version of WIMI yet. "
                "Open WIMI with this profile once, then try again."
            )
        else:
            self.state = 'ahead'
            message = (
                "This profile was last opened by a newer version of WIMI. "
                "Update WIMI, then try again."
            )
        super().__init__(message)


class ProposalError(DatabaseError):
    """An assistant proposal could not be filed, accepted, rejected or undone
    (#984 Wave 1). The message is a sentence for the student and names the
    proposal; ``proposal_ids`` are the ones it is about."""

    def __init__(self, message, proposal_ids=()):
        self.proposal_ids = list(proposal_ids)
        super().__init__(message)
