"""The getTopSystemAndTopic slot carries #709's two answers to the page.

``tests/database/test_top_system_and_topic.py`` covers the ranking; this
covers the slot's contract: no profile is a refusal, and the payload is the
database method's dict with both keys present, each null when nothing ranks.
"""
import json
import tempfile
from datetime import date
from pathlib import Path

import pytest

from app.bridge import DatabaseBridge
from database.master_db import MasterDatabase
from database.user_db import UserDatabase


@pytest.fixture
def dbs():
    with tempfile.TemporaryDirectory() as tmpdir:
        master = MasterDatabase(data_dir=Path(tmpdir))
        user = UserDatabase(
            db_path=Path(tmpdir) / 'u.db', user_id=1, username='t709'
        )
        try:
            yield master, user
        finally:
            user.close()
            master.close()


def test_no_profile_is_a_refusal(dbs):
    master, _ = dbs
    bridge = DatabaseBridge(master_db=master, user_db=None)
    payload = json.loads(bridge.getTopSystemAndTopic('{}'))
    assert payload['success'] is False


def test_the_slot_returns_both_answers(dbs):
    master, db = dbs
    exam = db.create_exam_context(exam_name='E709', exam_description='')
    system = db.create_subject_node(
        exam_context='E709', name='Sys', level_type='System', sort_order=1,
    )
    topic = db.create_subject_node(
        exam_context='E709', name='Topic', level_type='Topic',
        parent_id=system.id, sort_order=1,
    )
    session = db.create_review_session(
        exam_context_id=exam.id, total_questions=1, total_incorrect=1,
        session_name='s', date_encountered=date.today(),
    )
    entry = db.create_question_entry(
        review_session_id=session.id, user_answer='A', correct_answer='B',
    )
    db.execute(
        "INSERT INTO entry_subject_mappings "
        "(question_entry_id, subject_node_id, mapping_type) "
        "VALUES (?, ?, 'primary')",
        (entry.id, topic.id),
    )
    db.conn.commit()

    bridge = DatabaseBridge(master_db=master, user_db=db)
    payload = json.loads(
        bridge.getTopSystemAndTopic(json.dumps({'exam_context_id': exam.id}))
    )
    assert payload['success'] is True
    assert payload['data']['top_system'] == {
        'subject_id': system.id, 'subject_name': 'Sys', 'entry_count': 1,
    }
    assert payload['data']['top_topic'] == {
        'subject_id': topic.id, 'subject_name': 'Topic', 'entry_count': 1,
    }


def test_nothing_to_rank_is_two_nulls(dbs):
    master, db = dbs
    bridge = DatabaseBridge(master_db=master, user_db=db)
    payload = json.loads(bridge.getTopSystemAndTopic('{}'))
    assert payload['success'] is True
    assert payload['data'] == {'top_system': None, 'top_topic': None}
