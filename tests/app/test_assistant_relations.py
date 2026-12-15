"""The assistant producer for Find related topics (#1007 Wave 2).

Pure pieces only: the prompt, the tool's schema, the parser, the validator,
the failure sentences and the job runner over a fake provider. The bridge's
use of them against a real database is ``test_bridge_relation_proposals.py``.

The validator is decision 2's enforcement, so each of its rules has its own
test here and a matching end-to-end one in the bridge file. Mutating any one
rule out of ``validate_candidates`` turns its tests red (measured when this
file was written; see the PR for #1007 Wave 2).
"""
from __future__ import annotations

import ast
import asyncio
import threading
import time
from pathlib import Path

import pytest

from app.assistant import relations as rel
from app.assistant.providers.base import Done, Failure, TextDelta, ToolCall

pytestmark = pytest.mark.unit

MODULE = Path(rel.__file__)

SUBJECTS = [
    {'id': 10, 'name': 'Hypertension', 'dimension_id': 1, 'aliases': ['HTN']},
    {'id': 11, 'name': 'Stroke', 'dimension_id': 1, 'aliases': []},
    {'id': 12, 'name': 'Metformin', 'dimension_id': None, 'aliases': []},
]
TYPES = [
    {'id': 1, 'label': 'risk factor for', 'reverse_label': 'has risk factor',
     'is_symmetric': False},
    {'id': 2, 'label': 'confused with', 'reverse_label': 'confused with',
     'is_symmetric': True},
]
SYMMETRIC = {2}


def canonical(head, tail, type_id):
    if type_id in SYMMETRIC and head > tail:
        return tail, head
    return head, tail


def clean(reason):
    text = (reason or '').strip()
    if not text:
        raise ValueError('blank')
    if len(text) > 2000:
        raise ValueError('long')
    return text


def validate(candidates, suppressed=()):
    return rel.validate_candidates(
        candidates, subject_ids=[10, 11, 12], type_ids=[1, 2],
        suppressed=set(suppressed), canonical=canonical, clean_reason=clean)


C = rel.Candidate


# ==================== the prompt ====================

def test_the_prompt_lists_subjects_by_id_with_axis_and_aliases():
    system, user = rel.build_prompt(
        'Hypertension is a risk factor for stroke.', SUBJECTS, TYPES,
        axis_names={1: 'System'})
    assert '10: Hypertension (System) -- also called HTN' in user
    assert '11: Stroke (System)' in user
    assert '12: Metformin' in user and '12: Metformin (' not in user
    assert 'Hypertension is a risk factor for stroke.' in user


def test_the_prompt_lists_the_types_with_both_readings_and_symmetry():
    _system, user = rel.build_prompt('x', SUBJECTS, TYPES)
    assert '1: risk factor for (read the other way: has risk factor)' in user
    assert '2: confused with (symmetric)' in user


def test_the_instructions_say_what_the_brief_requires():
    system, _user = rel.build_prompt('x', SUBJECTS, TYPES)
    for phrase in ('Link only subjects in the subject list',
                   'by their id',
                   'say nothing about subjects that are not in the list',
                   "the explanation's own claim, in one sentence, in the "
                   "student's terms",
                   'Propose only what the explanation actually states',
                   'call it with an empty list'):
        assert phrase in system, phrase


def test_the_tool_takes_ids_a_type_or_null_and_a_reason():
    schema = rel.REPORT_TOOL['input_schema']
    item = schema['properties']['relations']['items']
    assert set(item['properties']) == {
        'from_subject_id', 'to_subject_id', 'relation_type_id', 'reason'}
    assert item['properties']['relation_type_id']['type'] == ['integer', 'null']
    assert rel.REPORT_TOOL['name'] == rel.TOOL_NAME == 'report_relations'


def test_plain_text_strips_the_editors_markup():
    assert rel.plain_text('<p>a &amp; b</p><p>c</p>') == 'a & b\n\nc'
    assert rel.plain_text('') == ''


# ==================== the parser ====================

def test_the_parser_reads_report_relations_and_ignores_the_rest():
    calls = [
        ToolCall('1', 'report_relations', {'relations': [
            {'from_subject_id': 10, 'to_subject_id': 11, 'relation_type_id': 1,
             'reason': 'HTN raises stroke risk.'},
            {'from_subject_id': '12', 'to_subject_id': 10,
             'relation_type_id': None, 'reason': 'x'},
            {'from_subject_id': True, 'to_subject_id': 10,
             'relation_type_id': None, 'reason': 'a bool is not an id'},
            {'from_subject_id': 10, 'to_subject_id': 11,
             'relation_type_id': 'causes', 'reason': 'a name is not a type id'},
            'not an object',
        ]}),
        ToolCall('2', 'something_else', {'relations': []}),
    ]
    candidates, malformed = rel.parse_tool_calls(calls)
    assert candidates == [C(10, 11, 1, 'HTN raises stroke risk.'),
                          C(12, 10, None, 'x')]
    assert malformed == 4


def test_an_empty_list_is_no_candidates_and_nothing_malformed():
    assert rel.parse_tool_calls(
        [ToolCall('1', 'report_relations', {'relations': []})]) == ([], 0)
    assert rel.parse_tool_calls([]) == ([], 0)


# ==================== the validator: one test per rule ====================

def test_a_foreign_id_is_refused():
    result = validate([C(10, 999, 1, 'r')])
    assert result.kept == [] and result.refused == {'unknown_subject': 1}


def test_an_archived_subject_is_refused_because_it_is_not_in_the_active_list():
    # The bridge passes get_extraction_vocabulary's ids, which filter
    # status='active'; an archived subject's id is simply absent.
    result = validate([C(13, 10, 1, 'r')])
    assert result.refused == {'unknown_subject': 1}


def test_a_self_loop_is_refused():
    result = validate([C(10, 10, None, 'r')])
    assert result.kept == [] and result.refused == {'self_loop': 1}


def test_a_retired_or_foreign_type_is_refused():
    result = validate([C(10, 11, 7, 'r')])
    assert result.kept == [] and result.refused == {'unknown_type': 1}


def test_a_null_type_is_allowed():
    result = validate([C(10, 11, None, 'r')])
    assert result.kept == [C(10, 11, None, 'r')]


def test_a_blank_reason_is_refused():
    result = validate([C(10, 11, 1, '   \n ')])
    assert result.kept == [] and result.refused == {'bad_reason': 1}


def test_the_reason_is_kept_stripped():
    assert validate([C(10, 11, 1, '  why  ')]).kept == [C(10, 11, 1, 'why')]


def test_a_duplicate_in_one_response_is_refused():
    result = validate([C(10, 11, 1, 'a'), C(10, 11, 1, 'b')])
    assert result.kept == [C(10, 11, 1, 'a')]
    assert result.refused == {'duplicate': 1}


def test_a_symmetric_pair_given_in_reverse_is_canonicalised_and_deduplicated():
    result = validate([C(11, 10, 2, 'a'), C(10, 11, 2, 'b')])
    assert result.kept == [C(10, 11, 2, 'a')]
    assert result.refused == {'duplicate': 1}


def test_an_asymmetric_pair_keeps_its_direction():
    result = validate([C(11, 10, 1, 'a'), C(10, 11, 1, 'b')])
    assert result.kept == [C(11, 10, 1, 'a'), C(10, 11, 1, 'b')]


def test_a_suppressed_pair_is_refused_and_reported():
    result = validate([C(11, 10, 2, 'r')], suppressed={(10, 11, 2)})
    assert result.kept == []
    assert result.refused == {'suppressed': 1}
    assert result.suppressed == [C(10, 11, 2, 'r')], (
        'the canonical spelling must be checked against the suppression set')


def test_an_empty_list_validates_to_nothing():
    result = validate([])
    assert result.kept == [] and result.refused == {} and result.suppressed == []


# ==================== failures ====================

def test_a_retryable_failure_names_this_button_not_the_panels():
    payload = rel.failure_payload(Failure('rate_limited', 'send your message again'),
                                  hosted=True)
    assert payload['retryable'] is True
    assert 'Find related topics' in payload['message']
    assert 'send your message' not in payload['message']


def test_a_key_problem_keeps_the_settings_sentence_and_offers_no_retry():
    payload = rel.failure_payload(
        Failure('auth', 'The provider refused the key. Check the key in Settings, then WIMI.'),
        hosted=True)
    assert payload['retryable'] is False
    assert 'Settings' in payload['message']


# ==================== the job runner ====================

class FakeProvider:
    kind = 'local'
    model = 'fake'

    def __init__(self, events=(), *, hold: threading.Event = None):
        self.events = list(events)
        self.hold = hold
        self.calls = []
        self.threads = []
        self.entered = threading.Event()

    def stream(self, messages, tools, cancel, *, system=None):
        self.calls.append({'messages': messages, 'tools': tools, 'system': system})
        self.threads.append(threading.current_thread().name)

        async def gen():
            self.entered.set()
            while self.hold is not None and not self.hold.is_set():
                if cancel.is_set():
                    return
                await asyncio.sleep(0.01)
            for event in self.events:
                yield event
        return gen()


def _await(jobs, job_id, timeout_s=5.0):
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        report = jobs.poll(job_id)
        if report['state'] != 'running':
            return report
        time.sleep(0.01)
    raise AssertionError('job never finished')


def test_one_request_with_one_tool_and_text_ignored():
    provider = FakeProvider([TextDelta('Sure!'),
                             ToolCall('1', 'report_relations', {'relations': []}),
                             Done('tool_calls')])
    jobs = rel.AssistantRelationJobs()
    try:
        job_id = jobs.start(provider, 'SYS', 'USER', context={'entry_id': 3})
        report = _await(jobs, job_id)
    finally:
        jobs.shutdown()
    assert report['state'] == 'done'
    assert report['result'] == [ToolCall('1', 'report_relations', {'relations': []})]
    assert report['context'] == {'entry_id': 3}
    assert len(provider.calls) == 1
    assert provider.calls[0]['tools'] == [rel.REPORT_TOOL]
    assert provider.calls[0]['system'] == 'SYS'
    assert provider.calls[0]['messages'] == [{'role': 'user', 'text': 'USER'}]
    assert provider.threads == [rel.THREAD_NAME]


def test_finish_runs_on_the_polling_thread_once():
    seen = []
    provider = FakeProvider([ToolCall('1', 'report_relations', {'relations': []})])
    jobs = rel.AssistantRelationJobs()
    try:
        job_id = jobs.start(provider, 's', 'u', finish=lambda calls: seen.append(
            threading.current_thread().name) or 'written')
        report = _await(jobs, job_id)
        again = jobs.poll(job_id)
    finally:
        jobs.shutdown()
    assert report['result'] == again['result'] == 'written'
    assert seen == [threading.current_thread().name]


def test_a_failure_surfaces_as_a_sentence():
    provider = FakeProvider([Failure('server_error', 'x', 503)])
    jobs = rel.AssistantRelationJobs()
    try:
        report = _await(jobs, jobs.start(provider, 's', 'u', hosted=True))
    finally:
        jobs.shutdown()
    assert report['state'] == 'failed'
    assert report['error']['kind'] == 'server_error'
    assert report['error']['retryable'] is True
    assert 'Find related topics' in report['error']['message']


def test_cancel_stops_a_waiting_stream():
    hold = threading.Event()
    provider = FakeProvider([ToolCall('1', 'report_relations', {'relations': []})],
                            hold=hold)
    jobs = rel.AssistantRelationJobs()
    try:
        job_id = jobs.start(provider, 's', 'u')
        assert provider.entered.wait(5)
        assert jobs.cancel(job_id) is True
        report = _await(jobs, job_id)
        assert jobs.cancel(job_id) is False, 'nothing left to stop'
    finally:
        hold.set()
        jobs.shutdown()
    assert report['state'] == 'cancelled'


def test_a_pass_past_the_ceiling_is_a_timeout():
    hold = threading.Event()
    provider = FakeProvider([], hold=hold)
    jobs = rel.AssistantRelationJobs(ceiling_s=0.1)
    try:
        report = _await(jobs, jobs.start(provider, 's', 'u'))
    finally:
        hold.set()
        jobs.shutdown()
    assert report['state'] == 'failed' and report['error']['kind'] == 'timeout'


def test_a_raising_finish_is_a_failure_not_an_exception():
    provider = FakeProvider([])
    jobs = rel.AssistantRelationJobs()

    def boom(_calls):
        raise RuntimeError('db went away')
    try:
        report = _await(jobs, jobs.start(provider, 's', 'u', finish=boom))
    finally:
        jobs.shutdown()
    assert report['state'] == 'failed' and report['error']['kind'] == 'internal'
    assert report['error']['retryable'] is False


def test_an_unknown_job_is_a_named_failure():
    jobs = rel.AssistantRelationJobs()
    try:
        assert jobs.poll('nope')['error']['kind'] == 'unknown_job'
    finally:
        jobs.shutdown()


def test_the_module_imports_no_qt_no_sqlite_and_no_database():
    tree = ast.parse(MODULE.read_text(encoding='utf-8'))
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            names.add(node.module or '')
    for banned in ('PyQt6', 'sqlite3', 'database', 'app.relation_extraction'):
        assert not any(n == banned or n.startswith(banned + '.') for n in names), banned
