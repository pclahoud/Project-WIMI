"""The deep dive graph's one read (#1007 Wave 4): ``get_subject_neighbourhood``.

What it must get right, each pinned below:

* **Counting is the deep dive's own rule** (#13, #898): every node's number
  equals that subject's own ``get_subject_deep_dive`` ``total_mistakes``,
  primary only -- the parity tests compare the two directly rather than
  re-deriving a number here, which would only test a copy against a copy.
* **Only confirmed, non-refuted, visible relations are drawn**: unconfirmed
  suggestions, refuted rows ("Checked -- not related"), relations hidden with
  an archived subject, and archived subjects are all absent.
* **Every child**, not the deep dive breakdown's top five with mistakes.
* **Order is stable**, which is what keeps positions the same on each visit.
"""
from __future__ import annotations

import tempfile
from pathlib import Path

import pytest

from database.master_db import MasterDatabase
from database.user_db import UserDatabase

pytestmark = pytest.mark.database


@pytest.fixture
def user_db():
    with tempfile.TemporaryDirectory() as tmpdir:
        master = MasterDatabase(data_dir=Path(tmpdir))
        user = master.create_user(
            username='map_user', display_name='Map', user_types=['student'])
        db = UserDatabase(
            db_path=master.ensure_user_database(user.id),
            user_id=user.id, username=user.username)
        try:
            yield db
        finally:
            db.close()
            master.close()


@pytest.fixture
def exam(user_db):
    return user_db.create_exam_context('USMLE')


def _node(user_db, exam, name, parent=None):
    return user_db.create_subject_node(
        exam_context=exam.exam_name, name=name, level_type='Topic',
        parent_id=parent).id


def _type(user_db, exam, label):
    return next(t['id'] for t in user_db.get_relation_types(exam.id, include_retired=True)
                if t['label'] == label)


def _entry(user_db, exam, subject_id, *, mapping='primary', primary_parent_id=None):
    session = user_db.execute(
        "INSERT INTO review_sessions (user_id, exam_context_id, total_questions, "
        "total_incorrect) VALUES (?, ?, 1, 1)", (user_db.user_id, exam.id)).lastrowid
    entry = user_db.execute(
        "INSERT INTO question_entries (review_session_id, entry_order, user_answer, "
        "correct_answer) VALUES (?, 1, 'a', 'b')", (session,)).lastrowid
    user_db.execute(
        "INSERT INTO entry_subject_mappings (question_entry_id, subject_node_id, "
        "mapping_type, primary_parent_id) VALUES (?, ?, ?, ?)",
        (entry, subject_id, mapping, primary_parent_id))
    user_db.conn.commit()
    return entry


def _dim(created):
    if isinstance(created, int):
        return created
    if isinstance(created, dict):
        return created['id']
    return created.id


def _total(user_db, exam, subject_id, parent=None):
    return user_db.get_subject_deep_dive(
        subject_id, exam_context_id=exam.id, primary_parent_id=parent)['total_mistakes']


# ==================== bands ====================

def test_parents_children_and_relations_come_back_in_their_bands(user_db, exam):
    cardio = _node(user_db, exam, 'Cardiology')
    htn = _node(user_db, exam, 'Hypertension', parent=cardio)
    lvh = _node(user_db, exam, 'LVH', parent=htn)
    stroke = _node(user_db, exam, 'Stroke')
    user_db.create_subject_relation(
        htn, stroke, 'Lipohyalinosis.', relation_type_id=_type(user_db, exam, 'causes'))

    n = user_db.get_subject_neighbourhood(htn, exam.id)

    assert n['subject']['name'] == 'Hypertension'
    assert [p['subject_id'] for p in n['parents']] == [cardio]
    assert [c['subject_id'] for c in n['children']] == [lvh]
    assert [(r['other_subject_id'], r['direction'], r['relation_label'])
            for r in n['relations']] == [(stroke, 'outgoing', 'causes')]
    assert n['relations'][0]['reason'] == 'Lipohyalinosis.'


def test_a_polyhierarchy_subject_returns_every_parent_primary_first(user_db, exam):
    renal = _node(user_db, exam, 'Renal')
    cardio = _node(user_db, exam, 'Cardiology')
    htn = _node(user_db, exam, 'Hypertension', parent=cardio)
    user_db.add_edge(renal, htn)

    parents = user_db.get_subject_neighbourhood(htn, exam.id)['parents']

    assert {p['subject_id'] for p in parents} == {cardio, renal}
    assert parents[0]['subject_id'] == cardio and parents[0]['is_primary']
    assert parents == user_db.get_subject_neighbourhood(htn, exam.id)['parents']


def test_every_child_comes_back_not_the_breakdowns_top_five(user_db, exam):
    parent = _node(user_db, exam, 'Pharmacology')
    kids = [_node(user_db, exam, f'Drug {i:02d}', parent=parent) for i in range(12)]
    _entry(user_db, exam, kids[3])

    n = user_db.get_subject_neighbourhood(parent, exam.id)

    assert [c['subject_id'] for c in n['children']] == kids, (
        'all twelve, in display order then name -- including the eleven with no '
        'mistakes, which the deep dive breakdown drops')
    breakdown = user_db.get_subject_deep_dive(parent, exam_context_id=exam.id)['child_subjects']
    assert len(breakdown) == 1, 'the control: the breakdown really is narrower'


def test_an_archived_child_or_parent_is_absent(user_db, exam):
    top = _node(user_db, exam, 'Top')
    mid = _node(user_db, exam, 'Mid', parent=top)
    gone = _node(user_db, exam, 'Gone', parent=mid)
    kept = _node(user_db, exam, 'Kept', parent=mid)
    user_db.delete_subject_subtree(gone)

    n = user_db.get_subject_neighbourhood(mid, exam.id)
    assert [c['subject_id'] for c in n['children']] == [kept]

    user_db.delete_subject_subtree(top, promote_children=True)
    assert user_db.get_subject_neighbourhood(mid, exam.id)['parents'] == []


# ==================== which relations are drawn ====================

def test_unconfirmed_refuted_and_hidden_relations_are_not_drawn(user_db, exam):
    htn = _node(user_db, exam, 'Hypertension')
    drawn = _node(user_db, exam, 'Drawn')
    proposal = _node(user_db, exam, 'Proposal')
    refuted = _node(user_db, exam, 'Refuted')
    archived = _node(user_db, exam, 'Archived')
    causes = _type(user_db, exam, 'causes')
    user_db.create_subject_relation(htn, drawn, 'Real.', relation_type_id=causes)
    user_db.create_subject_relation(
        htn, proposal, 'A passage.', origin='extracted',
        source_entry_id=_entry(user_db, exam, htn), relation_type_id=causes)
    user_db.create_subject_relation(htn, refuted, 'Checked.', strength=-1)
    user_db.create_subject_relation(htn, archived, 'Hidden later.', relation_type_id=causes)
    user_db.delete_subject_subtree(archived)

    n = user_db.get_subject_neighbourhood(htn, exam.id)

    assert [r['other_subject_id'] for r in n['relations']] == [drawn]
    listed = [r['other_subject_id'] for r in user_db.get_subject_relations(htn)['relations']]
    assert refuted in listed, 'the control: the refuted row is still in the LIST'


def test_an_asymmetric_type_reads_from_both_ends(user_db, exam):
    htn, stroke = _node(user_db, exam, 'Hypertension'), _node(user_db, exam, 'Stroke')
    user_db.create_subject_relation(
        htn, stroke, 'Lipohyalinosis.', relation_type_id=_type(user_db, exam, 'risk factor for'))

    here = user_db.get_subject_neighbourhood(htn, exam.id)['relations'][0]
    there = user_db.get_subject_neighbourhood(stroke, exam.id)['relations'][0]

    assert (here['direction'], here['relation_label']) == ('outgoing', 'risk factor for')
    assert (there['direction'], there['relation_label']) == ('incoming', 'has risk factor')
    assert here['relation_type_label'] == there['relation_type_label'] == 'risk factor for'


def test_a_cross_axis_relation_carries_the_other_dimension(user_db, exam):
    sys_id = _dim(user_db.create_dimension(exam.id, 'System', 1))
    site_id = _dim(user_db.create_dimension(exam.id, 'Site of Care', 2))
    a = _node(user_db, exam, 'Sepsis')
    b = _node(user_db, exam, 'Emergency department')
    user_db.execute("UPDATE subject_nodes SET dimension_id = ? WHERE id = ?", (sys_id, a))
    user_db.execute("UPDATE subject_nodes SET dimension_id = ? WHERE id = ?", (site_id, b))
    user_db.conn.commit()
    user_db.create_subject_relation(a, b, 'Seen first there.')

    rel = user_db.get_subject_neighbourhood(a, exam.id)['relations'][0]
    assert rel['crosses_dimension'] is True
    assert rel['other_dimension_name'] == 'Site of Care'


def test_relation_types_list_what_the_filters_offer(user_db, exam):
    a, b, c, d = (_node(user_db, exam, n) for n in 'ABCD')
    user_db.create_subject_relation(a, b, 'x', relation_type_id=_type(user_db, exam, 'treats'))
    user_db.create_subject_relation(a, c, 'y')
    user_db.create_subject_relation(a, d, 'z', relation_type_id=_type(user_db, exam, 'treats'))

    types = user_db.get_subject_neighbourhood(a, exam.id)['relation_types']

    assert types == [
        {'relation_type_id': _type(user_db, exam, 'treats'), 'label': 'treats'},
        {'relation_type_id': None, 'label': None},
    ]


def test_relations_only_skips_the_bands(user_db, exam):
    top = _node(user_db, exam, 'Top')
    a = _node(user_db, exam, 'A', parent=top)
    _node(user_db, exam, 'Child', parent=a)
    b = _node(user_db, exam, 'B')
    user_db.create_subject_relation(a, b, 'x')

    n = user_db.get_subject_neighbourhood(a, exam.id, relations_only=True)
    assert n['parents'] == [] and n['children'] == []
    assert [r['other_subject_id'] for r in n['relations']] == [b]


# ==================== counting is the deep dive's rule ====================

def test_every_count_is_that_subjects_own_deep_dive_total(user_db, exam):
    cardio = _node(user_db, exam, 'Cardiology')
    htn = _node(user_db, exam, 'Hypertension', parent=cardio)
    lvh = _node(user_db, exam, 'LVH', parent=htn)
    stroke = _node(user_db, exam, 'Stroke')
    user_db.create_subject_relation(htn, stroke, 'x')
    for subject in (htn, lvh, lvh, stroke):
        _entry(user_db, exam, subject)
    # A secondary tag is found, never counted (#13).
    _entry(user_db, exam, stroke, mapping='secondary')

    n = user_db.get_subject_neighbourhood(htn, exam.id)

    assert n['subject']['mistake_count'] == _total(user_db, exam, htn) == 3
    assert n['children'][0]['mistake_count'] == _total(user_db, exam, lvh) == 2
    assert n['parents'][0]['mistake_count'] == _total(user_db, exam, cardio) == 3
    assert n['relations'][0]['mistake_count'] == _total(user_db, exam, stroke) == 1


def test_the_centre_count_follows_the_parent_context(user_db, exam):
    renal = _node(user_db, exam, 'Renal')
    cardio = _node(user_db, exam, 'Cardiology')
    htn = _node(user_db, exam, 'Hypertension', parent=cardio)
    user_db.add_edge(renal, htn)
    _entry(user_db, exam, htn, primary_parent_id=cardio)
    _entry(user_db, exam, htn, primary_parent_id=renal)
    _entry(user_db, exam, htn, primary_parent_id=renal)

    for parent in (None, cardio, renal):
        n = user_db.get_subject_neighbourhood(htn, exam.id, primary_parent_id=parent)
        assert n['subject']['mistake_count'] == _total(user_db, exam, htn, parent), parent
    assert _total(user_db, exam, htn, renal) != _total(user_db, exam, htn, cardio), (
        'the control: the two contexts really do count differently')


def test_another_exams_mistakes_are_not_counted(user_db, exam):
    other = user_db.create_exam_context('COMLEX')
    a = _node(user_db, exam, 'A')
    _entry(user_db, exam, a)
    _entry(user_db, other, a)
    assert user_db.get_subject_neighbourhood(a, exam.id)['subject']['mistake_count'] == 1


# ==================== stable order ====================

def test_relations_are_ordered_by_name_then_id_whatever_their_age(user_db, exam):
    a = _node(user_db, exam, 'A')
    zeta, alpha = _node(user_db, exam, 'Zeta'), _node(user_db, exam, 'alpha')
    user_db.create_subject_relation(a, zeta, 'z')
    user_db.create_subject_relation(a, alpha, 'a')
    names = [r['other_subject_name'] for r in
             user_db.get_subject_neighbourhood(a, exam.id)['relations']]
    assert names == ['alpha', 'Zeta']
