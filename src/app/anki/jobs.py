"""AnkiConnect calls off the Qt main thread, and nothing else moved off it (#784).

This mirrors ``src/app/foldersync/jobs.py`` and ``src/app/stt/jobs.py``
deliberately, because the constraint is the same one: ``base_db.py`` records
that **nothing in this application writes to the database from a second
thread**, and transaction depth is a per-connection counter. The plugin this
replaces made every AnkiConnect call synchronously inside a bridge slot, so a
closed Anki or a slow review-log fetch froze the window for up to ten seconds
per request (#784, plan finding 5).

===============  ==========================  ===============================
phase            thread                      may touch
===============  ==========================  ===============================
``start``        caller's (Qt main)          anything -- it runs inline
``work``         worker                      an ``AnkiConnectClient`` only
``finish``       caller's (Qt main)          the database, Qt, anything
===============  ==========================  ===============================

``work`` is handed a client and nothing else. The bridge (Wave 2) reads what
it needs from the database **before** calling ``start`` and passes plain data
into the closure, and writes what came back in ``finish``. ``client.py`` --
the entire body of every ``work`` -- imports neither Qt nor ``sqlite3`` nor
``database``, and ``tests/app/test_anki_jobs.py`` asserts that statically.

The profile check
-----------------

A student can switch profile while a job is in flight. ``start`` records the
user id that was open; the finish phase compares it with the one open *now*
and, if they differ, fails the job as ``PROFILE_CHANGED`` **without running
``finish``**, so one profile's card data is never written into another's
database. Folder sync's ``_Job`` records ``user_id`` for the same reason.

When the finish runs: on poll, or on the next settle for a durable job
-----------------------------------------------------------------------

A job's ``finish`` runs on the Qt main thread and exactly once, whoever
triggers it. For an ordinary job that is ``poll``: a page that navigated away
before polling -- the entry detail page's previous/next is a full page load --
leaves a finished job nobody collects, and nothing is written on its behalf.
That is right for a read (``refresh_entry``): the next open fetches again.

It was wrong for a job that **changes Anki** (#953). A suspend Anki accepted
but nobody polled left the cache showing the card active, and with
auto-refresh off nothing corrected it. So a job may be started ``durable``
(the bridge marks ``suspend``, ``unsuspend`` and ``save_image``), and
``collect_ready`` runs the finish of every finished, uncollected durable job,
on the calling thread, in submission order, without ever raising. The bridge
calls it at the start of every Anki slot that reads the cache or starts a
job, and ``poll`` calls it first -- so whatever the next page reads, the
answer is already in. No completion signal and no ``QTimer``: this module
stays free of Qt, and the write still happens on the one writer thread.

A job collected this way keeps its report for a late poll, which answers it
without running anything again. One that nobody ever reads is evicted
``UNREAD_RETAIN_S`` after it was collected, by the injected ``clock``.

``shutdown`` waits up to ``TEARDOWN_WAIT_S`` for durable jobs still in
flight, collects them, and only then stops the worker. A durable job that
**still** has not answered gets its ``abandon`` callback, which for a
suspension forgets the matches holding those cards so the next open
refetches: Anki may yet apply it, so the cache cannot claim either state. A
job cancelled while still queued never reached Anki and is not abandoned.
Ordinary jobs are neither waited for nor abandoned, so a slow read never
delays closing.

A profile switch is still the accepted leftover (owner, #953): a durable job
collected under another profile fails as ``PROFILE_CHANGED`` without its
finish, and is not abandoned either; a manual Refresh corrects it.

**One worker, not a pool.** AnkiConnect serves requests one at a time on
Anki's main thread; two concurrent jobs would queue there anyway, and two
refreshes of one entry racing to write the cache is the worse outcome.
"""

from __future__ import annotations

import logging
import threading
import time
import uuid
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from concurrent.futures import wait as wait_futures
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

from .client import AnkiConnectClient
from .errors import AnkiError, AnkiErrorKind

logger = logging.getLogger(__name__)

#: The same three states, with the same strings, as folder sync and speech,
#: so the bridge layer does not learn a third vocabulary.
STATE_RUNNING = 'running'
STATE_DONE = 'done'
STATE_FAILED = 'failed'

#: Thread name prefix, so a stack dump says which feature owns the worker.
THREAD_NAME_PREFIX = 'wimi-anki'

#: How long a durable job collected by ``collect_ready`` waits for a poll
#: before its report is dropped (#953).
UNREAD_RETAIN_S = 60.0

#: How long ``shutdown`` waits for a durable job still in flight (owner, #953:
#: "about 2 s, and only while a durable job is in flight"). Read at call
#: time, so a test may shorten it.
TEARDOWN_WAIT_S = 2.0

#: ``work(client) -> result``; runs on the worker.
Work = Callable[[AnkiConnectClient], Any]
#: ``finish(result) -> payload``; runs on the polling (Qt main) thread.
Finish = Callable[[Any], Any]
#: ``abandon()``; runs on the closing (Qt main) thread for a durable job that
#: had not answered when the worker was stopped.
Abandon = Callable[[], None]


@dataclass
class _Job:
    future: Future
    finish: Finish
    context: dict
    user_id: Optional[int]
    durable: bool = False
    abandon: Optional[Abandon] = None
    collected: bool = False
    #: When ``collect_ready`` collected it; ``None`` once a poll has read it
    #: or if a poll collected it. Drives the unread eviction.
    swept_at: Optional[float] = None
    result: Any = None
    error: Optional[dict] = None
    state: str = STATE_RUNNING


@dataclass
class AnkiJobs:
    """One worker, a dictionary of jobs, and no Qt anywhere in it.

    ``client_factory`` is called **on the worker** at the start of each job,
    so the port the student saved a moment ago is the one used, and builds a
    client from plain data (it must not read the database -- the bridge
    captures the port before calling ``start``). ``current_user_id`` is
    called on the polling thread and answers which profile is open now.
    ``clock`` is the monotonic clock the unread eviction reads.
    """

    current_user_id: Callable[[], Optional[int]]
    clock: Callable[[], float] = time.monotonic
    _pool: ThreadPoolExecutor = field(init=False)
    _jobs: Dict[str, _Job] = field(init=False, default_factory=dict)
    _lock: threading.Lock = field(init=False, default_factory=threading.Lock)

    def __post_init__(self) -> None:
        self._pool = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix=THREAD_NAME_PREFIX
        )

    # ------------------------------------------------------------------ start

    def start(
        self,
        work: Work,
        *,
        client_factory: Callable[[], AnkiConnectClient],
        finish: Optional[Finish] = None,
        context: Optional[dict] = None,
        user_id: Optional[int] = None,
        durable: bool = False,
        abandon: Optional[Abandon] = None,
    ) -> str:
        """Queue one job and return its id immediately.

        ``user_id`` is the profile open at the moment of the press; ``None``
        means "no profile", which only a profile-independent job such as the
        connection ping should pass. ``durable`` makes ``collect_ready`` and
        ``shutdown`` run the finish without a poll; ``abandon`` is what
        ``shutdown`` calls for a durable job Anki had not answered.
        """
        job_id = uuid.uuid4().hex

        def run() -> Any:
            return work(client_factory())

        job = _Job(
            future=self._pool.submit(run),
            finish=finish or (lambda result: result),
            context=dict(context or {}),
            user_id=user_id,
            durable=durable,
            abandon=abandon,
        )
        with self._lock:
            self._jobs[job_id] = job
        logger.info('queued anki job %s %s%s', job_id, job.context.get('kind', ''),
                    ' (durable)' if durable else '')
        return job_id

    def call(
        self,
        work: Work,
        *,
        client_factory: Callable[[], AnkiConnectClient],
        timeout: float,
    ) -> Any:
        """Run ``work`` on the worker and wait for its answer on **this**
        thread, for at most ``timeout`` seconds (#1203 Wave 1: an assistant
        tool reading Anki, on the tool's own thread).

        It queues behind the page's jobs on the one worker, so the two never
        race in Anki. It is not a job: no finish runs and nothing is
        collected, so calling it from a thread that must not touch the
        database is safe -- ``poll`` and ``collect_ready`` would run other
        jobs' finishes there. ``work``'s ``AnkiError`` is raised as it is;
        no answer in time raises ``FAILED`` (the work may still run).
        """
        future = self._pool.submit(lambda: work(client_factory()))
        try:
            return future.result(timeout=timeout)
        except FutureTimeout:
            future.cancel()
            raise AnkiError(AnkiErrorKind.FAILED,
                            f'Anki did not answer within {timeout:g} s') from None

    def is_pending(self, job_id: Optional[str]) -> bool:
        """Whether ``job_id`` is a job whose finish has not run yet."""
        with self._lock:
            job = self._jobs.get(job_id) if job_id else None
            return job is not None and not job.collected

    def outstanding_durable(self) -> int:
        """How many durable jobs have not been collected yet: what the bridge's
        settle timer waits for (#1203 Wave 1)."""
        with self._lock:
            return sum(1 for j in self._jobs.values() if j.durable and not j.collected)

    # ------------------------------------------------------------------- poll

    def poll(self, job_id: str) -> Dict[str, Any]:
        """Where the job has got to, running the finish phase on **this** thread.

        Settles the other durable jobs first, so their writes land in order.
        Polling again after completion returns the same answer without
        re-running anything.
        """
        self.collect_ready()
        with self._lock:
            job = self._jobs.get(job_id)
        if job is None:
            return {
                'state': STATE_FAILED,
                'error': AnkiError(
                    AnkiErrorKind.UNKNOWN_JOB, f'no such Anki job: {job_id}'
                ).to_dict(),
                'context': {},
            }

        if not job.collected:
            if not job.future.done():
                return {'state': STATE_RUNNING, 'context': dict(job.context)}
            self._collect(job_id, job)
        job.swept_at = None          # read: no longer the eviction's business
        return self._report(job)

    def collect_ready(self) -> None:
        """Run the finish of every finished, uncollected durable job, on this
        thread, in submission order; then evict swept jobs nobody read.

        Never raises: it runs at the top of bridge slots that have their own
        work to do, and a failed finish is reported to whoever polls.
        """
        try:
            with self._lock:
                pending: List[Tuple[str, _Job]] = list(self._jobs.items())
            for job_id, job in pending:
                if job.durable and not job.collected and job.future.done():
                    self._collect(job_id, job)
                    job.swept_at = self.clock()
            self._evict_unread()
        except Exception:  # noqa: BLE001 - a settle must never break its caller
            logger.exception('collecting finished anki jobs failed')

    def forget(self, job_id: str) -> None:
        """Drop a collected job. Uncollected work is left alone."""
        with self._lock:
            job = self._jobs.get(job_id)
            if job is not None and job.collected:
                del self._jobs[job_id]

    def shutdown(self, wait_s: Optional[float] = None) -> None:
        """Settle what can be settled, then stop the worker.

        1. wait up to ``wait_s`` (default ``TEARDOWN_WAIT_S``) for durable
           jobs still in flight -- ordinary jobs never delay closing;
        2. run their finishes (``collect_ready``);
        3. stop the pool, cancelling whatever is still queued;
        4. call ``abandon`` for a durable job that has still not answered and
           was not cancelled (a cancelled one never reached Anki);
        5. drop everything, so no finish runs after teardown.

        Runs while the window closes, with the databases still open; it must
        not raise.
        """
        if wait_s is None:
            wait_s = TEARDOWN_WAIT_S
        with self._lock:
            in_flight = [j.future for j in self._jobs.values()
                         if j.durable and not j.collected and not j.future.done()]
        if in_flight and wait_s > 0:
            wait_futures(in_flight, timeout=wait_s)
        self.collect_ready()
        self._pool.shutdown(wait=False, cancel_futures=True)
        with self._lock:
            leftover = [(i, j) for i, j in self._jobs.items()
                        if j.durable and not j.collected and not j.future.cancelled()]
        for job_id, job in leftover:
            if job.future.done():
                # Answered between the settle and the stop: still a write
                # the student made, so record it rather than forget it.
                self._collect(job_id, job)
                continue
            self._abandon(job_id, job)
        with self._lock:
            self._jobs.clear()

    # -------------------------------------------------------------- internals

    def _collect(self, job_id: str, job: _Job) -> None:
        """Run one finished job's finish phase, exactly once. Never raises."""
        if job.collected:
            return
        job.collected = True
        try:
            result = job.future.result()
            if job.user_id is not None and self.current_user_id() != job.user_id:
                raise AnkiError(
                    AnkiErrorKind.PROFILE_CHANGED,
                    f'started for user {job.user_id}; that profile is no longer open',
                )
            job.result = job.finish(result)
            job.state = STATE_DONE
        except AnkiError as exc:
            job.state = STATE_FAILED
            job.error = exc.to_dict()
            logger.warning('anki job %s failed: %s', job_id, exc)
        except BaseException as exc:  # noqa: BLE001 - reported, not swallowed
            job.state = STATE_FAILED
            job.error = AnkiError(
                AnkiErrorKind.FAILED, str(exc) or exc.__class__.__name__
            ).to_dict()
            logger.exception('anki job %s raised', job_id)

    def _abandon(self, job_id: str, job: _Job) -> None:
        if job.abandon is None:
            logger.warning('anki job %s %s was still running at close; its answer is lost',
                           job_id, job.context.get('kind', ''))
            return
        try:
            if job.user_id is not None and self.current_user_id() != job.user_id:
                logger.warning('anki job %s not abandoned: its profile is no longer open',
                               job_id)
                return
            job.abandon()
            logger.info('anki job %s %s abandoned at close', job_id,
                        job.context.get('kind', ''))
        except Exception:  # noqa: BLE001 - close must not raise
            logger.exception('abandoning anki job %s failed', job_id)

    def _evict_unread(self) -> None:
        now = self.clock()
        with self._lock:
            for job_id in [i for i, j in self._jobs.items()
                           if j.swept_at is not None
                           and now - j.swept_at >= UNREAD_RETAIN_S]:
                del self._jobs[job_id]

    @staticmethod
    def _report(job: _Job) -> Dict[str, Any]:
        if job.state == STATE_FAILED:
            return {'state': STATE_FAILED, 'error': job.error, 'context': dict(job.context)}
        return {'state': STATE_DONE, 'result': job.result, 'context': dict(job.context)}
