"""The Anki job layer: off the main thread, finished on poll, profile-checked (#784).

Two kinds of test, as for the speech jobs:

* **behavioural** -- a job runs on the worker against the fake AnkiConnect,
  its finish runs on the polling thread, a profile switch suppresses the
  finish, and a slow Anki does not hold ``start`` or ``poll``;
* **static** -- the worker body is ``client.py`` (and ``errors.py``), and the
  only way to prove a module cannot touch Qt or a database is to prove it
  does not import them.
"""

from __future__ import annotations

import ast
import threading
import time
from pathlib import Path

import pytest

from app.anki import client as anki_client
from app.anki import errors as anki_errors
from app.anki import fsrs as anki_fsrs
from app.anki.client import AnkiConnectClient
from app.anki.errors import AnkiError, AnkiErrorKind
from app.anki.jobs import STATE_DONE, STATE_FAILED, STATE_RUNNING, AnkiJobs
from tests._fake_ankiconnect import FakeAnkiConnect

FORBIDDEN_ROOTS = ('PyQt6', 'sqlite3', 'database')


@pytest.fixture
def anki():
    with FakeAnkiConnect() as fake:
        yield fake


class Profile:
    """Stands in for the bridge's notion of which profile is open."""

    def __init__(self, user_id):
        self.user_id = user_id

    def __call__(self):
        return self.user_id


@pytest.fixture
def profile():
    return Profile(1)


@pytest.fixture
def jobs(profile):
    j = AnkiJobs(current_user_id=profile)
    yield j
    j.shutdown()


def _wait(jobs: AnkiJobs, job_id: str, deadline_s: float = 5.0) -> dict:
    end = time.monotonic() + deadline_s
    while time.monotonic() < end:
        report = jobs.poll(job_id)
        if report['state'] != STATE_RUNNING:
            return report
        time.sleep(0.01)
    raise AssertionError(f'job {job_id} still running after {deadline_s} s')


class TestBehaviour:
    def test_work_runs_on_the_worker_and_finish_on_the_poller(self, jobs, anki):
        threads = {}

        def work(client):
            threads['work'] = threading.current_thread().name
            return client.version()

        def finish(result):
            threads['finish'] = threading.current_thread().name
            return {'version': result}

        job_id = jobs.start(work, client_factory=lambda: AnkiConnectClient(anki.port),
                            finish=finish, context={'kind': 'ping'}, user_id=1)
        report = _wait(jobs, job_id)
        assert report == {'state': STATE_DONE, 'result': {'version': 6},
                          'context': {'kind': 'ping'}}
        assert threads['work'].startswith('wimi-anki')
        assert threads['finish'] == threading.current_thread().name

    def test_finish_runs_once_however_often_it_is_polled(self, jobs, anki):
        calls = []
        job_id = jobs.start(lambda c: c.version(),
                            client_factory=lambda: AnkiConnectClient(anki.port),
                            finish=lambda r: calls.append(r) or len(calls), user_id=1)
        first = _wait(jobs, job_id)
        assert jobs.poll(job_id) == first
        assert calls == [6]

    def test_an_anki_failure_reaches_the_page_as_its_kind(self, jobs):
        port = _closed_port()
        finished = []
        job_id = jobs.start(lambda c: c.version(),
                            client_factory=lambda: AnkiConnectClient(port),
                            finish=finished.append, user_id=1)
        report = _wait(jobs, job_id)
        assert report['state'] == STATE_FAILED
        assert report['error']['kind'] == AnkiErrorKind.UNAVAILABLE.value
        assert report['error']['retryable'] is True
        assert finished == [], 'a failed fetch must not reach the finish phase'

    def test_anything_else_is_failed_with_the_message(self, jobs, anki):
        def work(client):
            raise RuntimeError('boom')
        report = _wait(jobs, jobs.start(work, client_factory=lambda: AnkiConnectClient(anki.port)))
        assert report['error']['kind'] == AnkiErrorKind.FAILED.value
        assert report['error']['detail'] == 'boom'

    def test_a_profile_switch_suppresses_the_finish(self, jobs, anki, profile):
        finished = []
        gate = threading.Event()

        def work(client):
            gate.wait(5)
            return client.version()

        job_id = jobs.start(work, client_factory=lambda: AnkiConnectClient(anki.port),
                            finish=finished.append, user_id=1)
        profile.user_id = 2          # the student switched profile mid-job
        gate.set()
        report = _wait(jobs, job_id)
        assert report['state'] == STATE_FAILED
        assert report['error']['kind'] == AnkiErrorKind.PROFILE_CHANGED.value
        assert finished == []

    def test_control_the_same_job_finishes_when_the_profile_stays(self, jobs, anki):
        finished = []
        job_id = jobs.start(lambda c: c.version(),
                            client_factory=lambda: AnkiConnectClient(anki.port),
                            finish=finished.append, user_id=1)
        assert _wait(jobs, job_id)['state'] == STATE_DONE
        assert finished == [6]

    def test_a_slow_anki_holds_neither_start_nor_poll(self, jobs, anki):
        """The plugin froze the window; this is the property that replaces it."""
        anki.delay_s = 1.5
        t0 = time.monotonic()
        job_id = jobs.start(lambda c: c.version(),
                            client_factory=lambda: AnkiConnectClient(anki.port), user_id=1)
        assert jobs.poll(job_id)['state'] == STATE_RUNNING
        assert time.monotonic() - t0 < 0.5
        assert _wait(jobs, job_id)['state'] == STATE_DONE

    def test_the_client_is_built_on_the_worker(self, jobs, anki):
        built_on = []

        def factory():
            built_on.append(threading.current_thread().name)
            return AnkiConnectClient(anki.port)

        _wait(jobs, jobs.start(lambda c: c.version(), client_factory=factory))
        assert built_on[0].startswith('wimi-anki')

    def test_an_unknown_job_is_a_report_not_an_exception(self, jobs):
        report = jobs.poll('nope')
        assert report['state'] == STATE_FAILED
        assert report['error']['kind'] == AnkiErrorKind.UNKNOWN_JOB.value

    def test_forget_drops_only_collected_jobs(self, jobs, anki):
        gate = threading.Event()
        running = jobs.start(lambda c: gate.wait(5),
                             client_factory=lambda: AnkiConnectClient(anki.port))
        jobs.forget(running)
        assert jobs.poll(running)['state'] == STATE_RUNNING
        gate.set()
        _wait(jobs, running)
        jobs.forget(running)
        assert jobs.poll(running)['error']['kind'] == AnkiErrorKind.UNKNOWN_JOB.value

    def test_after_shutdown_no_finish_runs(self, profile, anki):
        jobs = AnkiJobs(current_user_id=profile)
        finished = []
        job_id = jobs.start(lambda c: c.version(),
                            client_factory=lambda: AnkiConnectClient(anki.port),
                            finish=finished.append)
        jobs.shutdown()
        assert jobs.poll(job_id)['error']['kind'] == AnkiErrorKind.UNKNOWN_JOB.value
        assert finished == []


class Clock:
    """An injected clock for the unread-job eviction."""

    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def _done(jobs: AnkiJobs, *job_ids: str) -> None:
    """Wait for the worker without polling -- polling is what these must not do."""
    for job_id in job_ids:
        jobs._jobs[job_id].future.result(timeout=5)


class TestDurable:
    """#953: a durable job's finish runs on the next ``collect_ready`` even
    when nobody polls, once, on the calling thread, in submission order."""

    def test_collect_runs_finishes_in_order_on_the_calling_thread(self, jobs):
        seen = []
        ids = [jobs.start(lambda c, n=n: n, client_factory=lambda: None,
                          finish=lambda r: seen.append((r, threading.current_thread().name)),
                          durable=True, user_id=1)
               for n in range(3)]
        _done(jobs, *ids)
        jobs.collect_ready()
        me = threading.current_thread().name
        assert seen == [(0, me), (1, me), (2, me)]
        jobs.collect_ready()
        assert len(seen) == 3, 'exactly once'
        assert [jobs.poll(i)['result'] for i in ids] == [None, None, None]
        assert len(seen) == 3, 'a late poll answers without re-running the finish'

    def test_control_a_job_that_is_not_durable_is_left_for_its_poll(self, jobs):
        seen = []
        job_id = jobs.start(lambda c: 1, client_factory=lambda: None,
                            finish=seen.append, user_id=1)
        _done(jobs, job_id)
        jobs.collect_ready()
        assert seen == []
        assert jobs.poll(job_id)['state'] == STATE_DONE and seen == [1]

    def test_poll_settles_the_other_durable_jobs_first(self, jobs):
        seen = []
        durable = jobs.start(lambda c: 'durable', client_factory=lambda: None,
                             finish=seen.append, durable=True, user_id=1)
        polled = jobs.start(lambda c: 'polled', client_factory=lambda: None,
                            finish=seen.append, user_id=1)
        _done(jobs, durable, polled)
        jobs.poll(polled)
        assert seen == ['durable', 'polled']

    def test_a_raising_finish_is_reported_and_never_raises(self, jobs):
        def finish(result):
            raise RuntimeError('disk I/O error')
        job_id = jobs.start(lambda c: 1, client_factory=lambda: None, finish=finish,
                            durable=True, user_id=1)
        _done(jobs, job_id)
        jobs.collect_ready()                          # must not raise
        report = jobs.poll(job_id)
        assert report['state'] == STATE_FAILED and report['error']['detail'] == 'disk I/O error'

    def test_a_profile_switch_suppresses_a_collected_finish(self, jobs, profile):
        seen = []
        job_id = jobs.start(lambda c: 1, client_factory=lambda: None, finish=seen.append,
                            durable=True, user_id=1)
        _done(jobs, job_id)
        profile.user_id = 2
        jobs.collect_ready()
        assert seen == []
        assert jobs.poll(job_id)['error']['kind'] == AnkiErrorKind.PROFILE_CHANGED.value

    def test_a_swept_job_nobody_reads_is_evicted_by_the_clock(self, profile):
        from app.anki.jobs import UNREAD_RETAIN_S
        clock = Clock()
        jobs = AnkiJobs(current_user_id=profile, clock=clock)
        try:
            kept = jobs.start(lambda c: 1, client_factory=lambda: None, durable=True,
                              user_id=1)
            gone = jobs.start(lambda c: 2, client_factory=lambda: None, durable=True,
                              user_id=1)
            _done(jobs, kept, gone)
            jobs.collect_ready()
            clock.now = UNREAD_RETAIN_S - 1
            jobs.collect_ready()
            assert jobs.poll(kept)['result'] == 1, 'read inside the window'
            clock.now = UNREAD_RETAIN_S + 1
            jobs.collect_ready()
            assert jobs.poll(gone)['error']['kind'] == AnkiErrorKind.UNKNOWN_JOB.value
        finally:
            jobs.shutdown(wait_s=0)


class TestShutdown:
    def test_a_durable_job_that_answers_inside_the_wait_is_finished(self, profile):
        jobs = AnkiJobs(current_user_id=profile)
        seen, abandoned = [], []
        gate = threading.Event()
        jobs.start(lambda c: gate.wait(5) and 'answered', client_factory=lambda: None,
                   finish=seen.append, abandon=lambda: abandoned.append(1),
                   durable=True, user_id=1)
        threading.Timer(0.1, gate.set).start()
        jobs.shutdown(wait_s=5)
        assert seen == ['answered'] and abandoned == []

    def test_one_still_running_is_abandoned(self, profile):
        jobs = AnkiJobs(current_user_id=profile)
        seen, abandoned = [], []
        gate = threading.Event()
        try:
            jobs.start(lambda c: gate.wait(5), client_factory=lambda: None,
                       finish=seen.append, abandon=lambda: abandoned.append(1),
                       durable=True, user_id=1)
            t0 = time.monotonic()
            jobs.shutdown(wait_s=0.2)
            assert time.monotonic() - t0 < 2
        finally:
            gate.set()
        assert seen == [] and abandoned == [1]

    def test_one_cancelled_before_it_ran_is_neither_finished_nor_abandoned(self, profile):
        """It never reached Anki, so there is nothing to forget."""
        jobs = AnkiJobs(current_user_id=profile)
        seen, abandoned = [], []
        gate = threading.Event()
        try:
            jobs.start(lambda c: gate.wait(5), client_factory=lambda: None, user_id=1)
            jobs.start(lambda c: 'queued', client_factory=lambda: None,
                       finish=seen.append, abandon=lambda: abandoned.append('queued'),
                       durable=True, user_id=1)
            jobs.shutdown(wait_s=0.1)
        finally:
            gate.set()
        assert seen == [] and abandoned == []

    def test_a_job_that_is_not_durable_is_neither_waited_for_nor_abandoned(self, profile):
        jobs = AnkiJobs(current_user_id=profile)
        seen = []
        gate = threading.Event()
        try:
            jobs.start(lambda c: gate.wait(5), client_factory=lambda: None,
                       finish=seen.append, user_id=1)
            t0 = time.monotonic()
            jobs.shutdown(wait_s=5)
            assert time.monotonic() - t0 < 1, 'close is never delayed for a read'
        finally:
            gate.set()
        assert seen == []

    def test_a_raising_abandon_does_not_raise(self, profile):
        jobs = AnkiJobs(current_user_id=profile)
        gate = threading.Event()

        def abandon():
            raise RuntimeError('database is closed')
        try:
            jobs.start(lambda c: gate.wait(5), client_factory=lambda: None,
                       abandon=abandon, durable=True, user_id=1)
            jobs.shutdown(wait_s=0.1)                 # must not raise
        finally:
            gate.set()

    def test_no_abandon_after_a_profile_switch(self, profile):
        """Forgetting is a write too; it belongs to the profile that started it."""
        jobs = AnkiJobs(current_user_id=profile)
        abandoned = []
        gate = threading.Event()
        try:
            jobs.start(lambda c: gate.wait(5), client_factory=lambda: None,
                       abandon=lambda: abandoned.append(1), durable=True, user_id=1)
            profile.user_id = 2
            jobs.shutdown(wait_s=0.1)
        finally:
            gate.set()
        assert abandoned == []


def _closed_port() -> int:
    import socket
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


# --------------------------------------------------------- the static invariant

#: The modules a ``work`` body reaches: the client, what it raises, and the
#: pure estimates a worker may compute. ``jobs.py`` itself is not here -- it
#: runs ``finish`` on the polling thread by design -- but it must not import
#: the database either, so it is checked separately below.
WORKER_MODULES = (anki_client, anki_errors, anki_fsrs)


def _imports(module) -> list[str]:
    tree = ast.parse(Path(module.__file__).read_text(encoding='utf-8'))
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.append(node.module)
    return names


@pytest.mark.parametrize('module', WORKER_MODULES, ids=lambda m: m.__name__)
def test_the_worker_body_imports_no_qt_and_no_database(module):
    offenders = [n for n in _imports(module) if n.split('.')[0] in FORBIDDEN_ROOTS]
    assert not offenders, f'{module.__name__} imports {offenders}'


def test_the_job_layer_imports_no_database():
    from app.anki import jobs as anki_jobs
    offenders = [n for n in _imports(anki_jobs) if n.split('.')[0] in FORBIDDEN_ROOTS]
    assert not offenders, f'app.anki.jobs imports {offenders}'


def test_the_static_check_can_fail(tmp_path, monkeypatch):
    """Control: the reader sees an import when one is there."""
    probe = tmp_path / 'probe.py'
    probe.write_text('import sqlite3\nfrom database.domains import x\n', encoding='utf-8')

    class Module:
        __file__ = str(probe)
        __name__ = 'probe'

    found = [n for n in _imports(Module) if n.split('.')[0] in FORBIDDEN_ROOTS]
    assert found == ['sqlite3', 'database.domains']
