"""The entry form's dimension notice reads one rule, before and after a save (#442).

`validate_entry_dimensions_complete` (#209) had no caller. #442 gives it its
first: the entry form's non-blocking notice. That notice has to answer while
the student is still choosing subjects, including before the entry's first
save, so `check_dimension_coverage_for_subjects` takes subject ids instead of
an entry id. The two must not become two rules -- these tests pin that they
give the same answer for the same subjects, and that the new variant keeps
the three properties #209's tests pin for the old one: primary-only counting,
report-never-refuse, and `allow_multiple` meaning over-tagging.
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent.parent / 'src'))

from database import MasterDatabase, UserDatabase  # noqa: E402


@pytest.fixture
def user_db():
    with tempfile.TemporaryDirectory() as tmpdir:
        master = MasterDatabase(data_dir=Path(tmpdir))
        user = master.create_user(username='dim442', display_name='Probe',
                                  user_types=['student'])
        db = UserDatabase(db_path=master.ensure_user_database(user.id),
                          user_id=user.id, username='dim442')
        db._ensure_phase7_schema()
        yield db
        db.close()
        master.close()


@pytest.fixture
def exam(user_db):
    return user_db.create_exam_context(exam_name='Issue 442 Coverage')


def _dimension(user_db, exam, name, order, *, required=True, multiple=False):
    return user_db.create_dimension(
        exam_id=exam.id, name=name, display_order=order,
        is_required=required, allow_multiple=multiple,
    )


def _subject(user_db, exam, name, dimension_id):
    return user_db.create_subject_node(
        exam_context=exam.exam_name, name=name,
        level_type='System', dimension_id=dimension_id,
    )


def _entry(user_db, exam, primary, secondary=None):
    session = user_db.create_review_session(
        exam_context_id=exam.id, total_questions=5, total_incorrect=1)
    return user_db.create_question_entry(
        review_session_id=session.id, user_answer='A', correct_answer='B',
        reflection='r', explanation='e', primary_subject_ids=primary,
        secondary_subject_ids=secondary or [],
    )


@pytest.mark.database
def test_unsaved_subjects_name_the_missing_required_dimension(user_db, exam):
    """The notice's whole job: which required axis is empty, by name."""
    system = _dimension(user_db, exam, 'System', 1, required=True)
    task = _dimension(user_db, exam, 'Task', 2, required=False)
    diagnosis = _subject(user_db, exam, 'Diagnosis', task)

    result = user_db.check_dimension_coverage_for_subjects(exam.id, [diagnosis.id])

    assert result['is_complete'] is False
    assert result['missing_dimensions'] == [system]
    assert result['missing_dimension_details'] == [
        {'dimension_id': system, 'dimension_name': 'System'}]
    assert result['over_tagged_dimensions'] == []


@pytest.mark.database
def test_adding_a_subject_from_the_required_axis_clears_it(user_db, exam):
    system = _dimension(user_db, exam, 'System', 1, required=True)
    task = _dimension(user_db, exam, 'Task', 2, required=False)
    cardio = _subject(user_db, exam, 'Cardio', system)
    diagnosis = _subject(user_db, exam, 'Diagnosis', task)

    result = user_db.check_dimension_coverage_for_subjects(
        exam.id, [diagnosis.id, cardio.id])

    assert result['is_complete'] is True
    assert result['missing_dimension_details'] == []


@pytest.mark.database
def test_no_subjects_at_all_lists_every_required_axis_in_display_order(user_db, exam):
    task = _dimension(user_db, exam, 'Task', 2, required=True)
    system = _dimension(user_db, exam, 'System', 1, required=True)
    _dimension(user_db, exam, 'Setting', 3, required=False)

    result = user_db.check_dimension_coverage_for_subjects(exam.id, [])

    assert [m['dimension_name'] for m in result['missing_dimension_details']] == [
        'System', 'Task']
    assert result['missing_dimensions'] == [system, task]


@pytest.mark.database
def test_over_tagging_a_single_choice_axis_is_reported(user_db, exam):
    system = _dimension(user_db, exam, 'System', 1, multiple=False)
    a = _subject(user_db, exam, 'Cardio', system)
    b = _subject(user_db, exam, 'Renal', system)

    result = user_db.check_dimension_coverage_for_subjects(exam.id, [a.id, b.id])

    assert result['over_tagged_dimensions'] == [
        {'dimension_id': system, 'dimension_name': 'System', 'count': 2}]
    assert result['is_complete'] is True


@pytest.mark.database
def test_archived_and_unknown_ids_count_for_nothing(user_db, exam):
    system = _dimension(user_db, exam, 'System', 1, required=True)
    cardio = _subject(user_db, exam, 'Cardio', system)
    user_db.delete_subject_subtree(cardio.id)

    result = user_db.check_dimension_coverage_for_subjects(exam.id, [cardio.id, 999999])

    assert result['missing_dimensions'] == [system]


@pytest.mark.database
@pytest.mark.parametrize('primary_names, secondary_names', [
    (['Diagnosis'], []),
    (['Diagnosis', 'Cardio'], []),
    (['Cardio', 'Renal'], ['Diagnosis']),
    (['Diagnosis'], ['Cardio']),
    ([], ['Cardio']),
])
def test_the_saved_entry_check_and_the_unsaved_check_agree(
        user_db, exam, primary_names, secondary_names):
    """One rule, two inputs. A secondary tag is not a classification (#13),
    so the unsaved check is handed primary ids only -- which is exactly what
    the saved check reads from `entry_subject_mappings`."""
    system = _dimension(user_db, exam, 'System', 1, required=True)
    task = _dimension(user_db, exam, 'Task', 2, required=True)
    by_name = {
        'Cardio': _subject(user_db, exam, 'Cardio', system).id,
        'Renal': _subject(user_db, exam, 'Renal', system).id,
        'Diagnosis': _subject(user_db, exam, 'Diagnosis', task).id,
    }
    primary = [by_name[n] for n in primary_names]
    secondary = [by_name[n] for n in secondary_names]
    entry = _entry(user_db, exam, primary, secondary)

    saved = user_db.validate_entry_dimensions_complete(entry.id, exam.id)
    unsaved = user_db.check_dimension_coverage_for_subjects(exam.id, primary)

    assert saved == unsaved


@pytest.mark.database
def test_an_entry_missing_a_required_axis_still_saves(user_db, exam):
    """Report, never refuse (#209, owner 2026-11-11 on #442)."""
    _dimension(user_db, exam, 'System', 1, required=True)
    task = _dimension(user_db, exam, 'Task', 2, required=True)
    diagnosis = _subject(user_db, exam, 'Diagnosis', task)

    entry = _entry(user_db, exam, [diagnosis.id])

    assert entry.id is not None
    assert user_db.check_dimension_coverage_for_subjects(
        exam.id, [diagnosis.id])['is_complete'] is False
