"""One microphone across the entry form and the WIMI panel (#1092).

Owner, 2026-11-22: "One at a time, say why". The entry form and the panel
are separate views with separate JavaScript worlds, so the lock both obey is
in ``SttBridgeMixin``. These tests drive it the way the two pages do: the
entry form through ``DatabaseBridge``'s own slots with a holder, the panel
through ``AssistantPanelBridge``'s delegating slots, which must reach the
SAME recorder, job queue and lock rather than building their own.

Every recorder and runtime is a fake (``test_bridge_stt``'s), so nothing here
needs a microphone, a whisper binary or a model.
"""
from __future__ import annotations

import json
import time

import pytest

from app.bridge import DatabaseBridge
from app.bridge_domains.assistant_panel import PANEL_MICROPHONE, AssistantPanelBridge
from app.stt.jobs import TranscriptionJobs

from tests.app.test_bridge_stt import (  # noqa: F401 - fixtures by name
    FakeRecorder, FakeRuntime, await_state, install_fake_recorder, master_db,
    ok, temp_db_path, temp_master_db_dir, user_db,
)

pytestmark = pytest.mark.unit

REFLECTION = {'holder': 'entry:reflection', 'label': 'Why did you get this wrong?'}
EXPLANATION = {'holder': 'entry:explanation', 'label': 'Why is the correct answer correct?'}


def context(holder=None, token=1):
    ctx = {'entry_id': 7, 'field_key': 'reflection', 'token': token, 'subject_ids': []}
    if holder is not None:
        ctx['holder'] = holder
    return json.dumps(ctx)


@pytest.fixture
def bridge(user_db, master_db, monkeypatch):
    b = DatabaseBridge(master_db=master_db, user_db=user_db)
    install_fake_recorder(monkeypatch)
    runtime = FakeRuntime()
    b._stt_jobs_obj = TranscriptionJobs(runtime=runtime)
    b._fake_runtime = runtime
    yield b
    b.shutdown_stt()


@pytest.fixture
def panel(bridge):
    p = AssistantPanelBridge(bridge)
    yield p


@pytest.fixture
def announced(bridge):
    seen = []
    bridge.microphoneChanged.connect(lambda raw: seen.append(json.loads(raw)))
    return seen


class TestTheLockIsShared:

    def test_the_panel_is_refused_while_the_entry_form_records_and_is_told_who(
            self, bridge, panel):
        ok(bridge.startRecording('', json.dumps(REFLECTION)))

        refused = ok(panel.startRecording(''))
        assert refused['busy'] is True
        assert refused['recording'] is True  # the entry form's, still running
        assert refused['microphone']['label'] == 'Why did you get this wrong?'
        assert refused['microphone']['view'] == 'main'
        assert refused['microphone']['phase'] == 'recording'

    def test_the_entry_form_is_refused_while_the_panel_records(self, bridge, panel):
        ok(panel.startRecording(''))
        refused = ok(bridge.startRecording('', json.dumps(EXPLANATION)))
        assert refused['busy'] is True
        assert refused['microphone'] == {
            'holder': PANEL_MICROPHONE['holder'], 'label': 'WIMI message box',
            'view': 'panel', 'phase': 'recording'}

    def test_the_lock_is_held_until_the_transcript_is_read(self, bridge, panel):
        bridge._fake_runtime.delay = 0.3
        ok(panel.startRecording(''))
        job = ok(panel.stopRecording(context()))['job_id']

        waiting = ok(bridge.startRecording('', json.dumps(REFLECTION)))
        assert waiting['busy'] is True
        assert waiting['microphone']['phase'] == 'transcribing'

        report = await_state(panel, job)
        assert report['state'] == 'done'
        assert ok(bridge.getSttStatus())['microphone'] is None
        ok(bridge.startRecording('', json.dumps(REFLECTION)))

    def test_status_names_the_holder_for_both_views(self, bridge, panel):
        ok(bridge.startRecording('', json.dumps(REFLECTION)))
        for view in (bridge, panel):
            holder = ok(view.getSttStatus())['microphone']
            assert holder['holder'] == 'entry:reflection'

    def test_a_page_cannot_claim_to_be_the_entry_form_from_the_panel(self, bridge, panel):
        """The panel's object ignores any holder its page sends."""
        ok(panel.startRecording('', json.dumps(REFLECTION)))
        assert ok(bridge.getSttStatus())['microphone']['holder'] == 'panel:message'

    def test_every_change_is_announced(self, bridge, panel, announced):
        ok(panel.startRecording(''))
        job = ok(panel.stopRecording(context()))['job_id']
        await_state(panel, job)
        phases = [None if a is None else a['phase'] for a in announced]
        assert phases[0] == 'recording'
        assert 'transcribing' in phases
        assert phases[-1] is None

    def test_the_panel_relays_the_announcement_to_its_page(self, bridge, panel):
        relayed = []
        panel.microphoneChanged.connect(lambda raw: relayed.append(json.loads(raw)))
        ok(bridge.startRecording('', json.dumps(REFLECTION)))
        assert relayed and relayed[-1]['label'] == 'Why did you get this wrong?'


class TestOneCallerCannotStopAnother:

    def test_the_panel_cannot_cancel_the_entry_forms_recording(self, bridge, panel):
        ok(bridge.startRecording('', json.dumps(REFLECTION)))
        assert ok(panel.cancelRecording())['cancelled'] is False
        assert bridge._stt_recorder_obj().is_recording is True

    def test_the_panel_cannot_stop_the_entry_forms_recording(self, bridge, panel):
        ok(bridge.startRecording('', json.dumps(REFLECTION)))
        stopped = ok(panel.stopRecording(context()))
        assert stopped['job_id'] is None
        assert bridge._stt_recorder_obj().is_recording is True

    def test_its_own_cancel_frees_the_microphone(self, bridge, panel):
        ok(panel.startRecording(''))
        assert ok(panel.cancelRecording())['cancelled'] is True
        assert ok(bridge.getSttStatus())['microphone'] is None

    def test_one_callers_stop_does_not_drop_another_callers_job(self, bridge, panel):
        """The entry form's transcription is still running when its page goes
        away and the panel records. The panel's stop must leave that job
        pollable, and the job is forgotten once it has been read."""
        bridge._fake_runtime.delay = 0.4
        ok(bridge.startRecording('', json.dumps(REFLECTION)))
        first = ok(bridge.stopRecording(context(REFLECTION)))['job_id']
        assert bridge.release_microphone_for_view('main') is True

        ok(panel.startRecording(''))
        second = ok(panel.stopRecording(context(token=2)))['job_id']

        assert await_state(bridge, first)['state'] == 'done'
        assert await_state(panel, second)['state'] == 'done'
        assert first in bridge._stt_job_ids

        ok(panel.startRecording(''))
        ok(panel.stopRecording(context(token=3)))
        # Both earlier jobs had been read, so the third stop forgot both.
        assert first not in bridge._stt_job_ids
        assert second not in bridge._stt_job_ids
        gone = ok(bridge.pollTranscription(first))
        assert gone['error']['kind'] == 'unknown_job'


class TestLeavingAView:

    def test_navigating_the_main_view_discards_its_recording(self, bridge, panel):
        ok(bridge.startRecording('', json.dumps(REFLECTION)))
        recorder = bridge._stt_recorder_obj()
        assert bridge.release_microphone_for_view('main') is True
        assert recorder.aborted is True
        ok(panel.startRecording(''))

    def test_navigating_one_view_leaves_the_other_alone(self, bridge, panel):
        ok(panel.startRecording(''))
        assert bridge.release_microphone_for_view('main') is False
        assert bridge._stt_recorder_obj().is_recording is True

    def test_the_panel_reloading_frees_its_microphone(self, bridge, panel):
        ok(panel.startRecording(''))
        assert panel.release_microphone() is True
        assert ok(bridge.getSttStatus())['microphone'] is None

    def test_a_finished_job_nobody_polls_frees_the_microphone(self, bridge, panel):
        ok(panel.startRecording(''))
        ok(panel.stopRecording(context()))
        deadline = time.monotonic() + 5
        while ok(bridge.getSttStatus())['microphone'] is not None:
            assert time.monotonic() < deadline, 'the lock never noticed the job end'
            time.sleep(0.02)
        ok(bridge.startRecording('', json.dumps(REFLECTION)))


class TestThePanelDelegates:

    def test_it_reaches_the_one_recorder(self, bridge, panel):
        ok(panel.startRecording(''))
        assert isinstance(bridge._stt_recorder_obj(), FakeRecorder)
        level = ok(panel.getRecordingLevel())
        assert level['recording'] is True

    def test_it_reaches_the_one_job_queue(self, bridge, panel):
        ok(panel.startRecording(''))
        job = ok(panel.stopRecording(context()))['job_id']
        # The main bridge can read the panel's job: there is one queue.
        assert await_state(bridge, job)['text'] == 'the patient has hypertension'

    def test_the_transcript_echoes_the_panels_context(self, bridge, panel):
        ok(panel.startRecording(''))
        ctx = {'entry_id': 'conversation-3', 'field_key': 'assistant_message',
               'token': 4, 'subject_ids': []}
        job = ok(panel.stopRecording(json.dumps(ctx)))['job_id']
        report = await_state(panel, job)
        assert report['entry_id'] == 'conversation-3'
        assert report['field_key'] == 'assistant_message'

    def test_the_download_is_shared_and_not_fetched_twice(self, bridge, panel, monkeypatch):
        import threading
        release = threading.Event()

        def slow_download(app_data, size, *, progress=None, cancel=None):
            release.wait(5)
            raise RuntimeError('not fetched in tests')

        monkeypatch.setattr('app.stt.download.download_model', slow_download)
        first = ok(bridge.startModelDownload(''))
        joined = ok(panel.startModelDownload(''))
        assert joined['job_id'] == first['job_id']
        assert joined['joined'] is True
        assert ok(panel.pollModelDownload(first['job_id']))['state'] == 'running'
        assert ok(panel.cancelModelDownload(first['job_id']))['cancelled'] is True
        release.set()

    def test_without_the_speech_mixin_it_says_so(self):
        class NoSpeech:
            pass

        p = AssistantPanelBridge(NoSpeech())
        for reply in (p.getSttStatus(), p.startRecording(''), p.stopRecording('{}'),
                      p.cancelRecording(), p.pollTranscription('x'),
                      p.startModelDownload(''), p.pollModelDownload('x'),
                      p.cancelModelDownload('x'), p.getRecordingLevel()):
            parsed = json.loads(reply)
            assert parsed['success'] is False
            assert 'not available' in parsed['error']


class TestTheEntryFormIsUnchanged:

    def test_a_caller_naming_nobody_still_works(self, bridge):
        """An older page, or a test, that sends no holder."""
        ok(bridge.startRecording(''))
        job = ok(bridge.stopRecording(context()))['job_id']
        assert await_state(bridge, job)['state'] == 'done'
        ok(bridge.startRecording(''))
        assert ok(bridge.cancelRecording())['cancelled'] is True
