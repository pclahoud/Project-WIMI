"""The plain hierarchy payload carries a node's weight provenance (#454).

``getSubjectHierarchy`` builds each node from a hand-written key whitelist,
and until #454 that whitelist left out ``weight_source``, ``relative_weight``
and ``weight_locked``. The dimensioned load path reads ``SELECT *`` and always
had them, so on an exam without dimensions the tree editor could not tell an
official parent from any other, never drew a ``(rel)`` marker, and rendered a
locked subject as editable. The two paths must hand the page the same facts.
"""
import json
import tempfile
from pathlib import Path
from typing import Generator

import pytest

from app.bridge import DatabaseBridge
from database.master_db import MasterDatabase
from database.user_db import UserDatabase


@pytest.fixture
def user_db() -> Generator[UserDatabase, None, None]:
    with tempfile.TemporaryDirectory() as tmpdir:
        db = UserDatabase(db_path=Path(tmpdir) / 'u.db', user_id=1,
                          username='issue454_user')
        yield db
        db.close()


@pytest.fixture
def bridge(user_db: UserDatabase) -> Generator[DatabaseBridge, None, None]:
    with tempfile.TemporaryDirectory() as tmpdir:
        master = MasterDatabase(data_dir=Path(tmpdir), error_logger=None)
        master.bootstrap_first_user(username='issue454_admin',
                                    display_name='Issue 454')
        yield DatabaseBridge(master_db=master, user_db=user_db)
        master.close()


def _flatten(nodes):
    for node in nodes:
        yield node
        yield from _flatten(node['children'])


def test_the_plain_payload_carries_source_relative_weight_and_lock(
    user_db: UserDatabase, bridge: DatabaseBridge
) -> None:
    exam = user_db.create_exam_context(exam_name='Issue 454 Payload')
    parent = user_db.create_subject_node_with_weight(
        exam_context=exam.exam_name, name='Official Parent',
        level_type='System', exam_weight_low=20, exam_weight_high=20,
        weight_source='official', weight_locked=True,
    )
    user_db.create_subject_node_with_weight(
        exam_context=exam.exam_name, name='Relative Child', level_type='Topic',
        parent_id=parent.id, relative_weight=40, weight_source='user_estimate',
    )

    response = json.loads(bridge.getSubjectHierarchy(exam.id))
    assert response['success'], response.get('error')
    by_name = {n['name']: n for n in _flatten(response['data']['root_nodes'])}

    official = by_name['Official Parent']
    assert official['weight_source'] == 'official'
    assert official['weight_locked'] is True
    assert official['relative_weight'] is None

    child = by_name['Relative Child']
    assert child['weight_source'] == 'user_estimate'
    assert child['weight_locked'] is False
    assert child['relative_weight'] == 40
