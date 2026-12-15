"""WIMI MCP Server bridge operations — start/stop SSE server from the GUI."""

import json
import sys
import threading
from pathlib import Path

from PyQt6.QtCore import pyqtSlot

from app.bridge_test_instrumentation import instrumented_slot

from ..bridge_helpers import serialize_response


class McpServerBridgeMixin:
    """Bridge mixin for the in-app MCP server's lifecycle.

    One uvicorn server on 127.0.0.1 answers two transports, because MCP
    clients disagree on which they speak: the original SSE pair (``/sse`` and
    ``/messages/``) and Streamable HTTP (``/mcp``), which superseded SSE in the
    2025-03-26 protocol revision. A client that launches its servers as
    processes gets ``stdio_command`` instead -- ``--mcp-server`` on this very
    executable. The Settings panel shows all three so it favours no one
    client; the server itself has no model and no vendor in it.

    Since #1104 (owner, 2026-11-23: *"i'd like for it to be 1-1
    experience"*) a client of this server gets the assistant panel's tools:
    screen moves happen at once, the question bank pane's ``read_bank_page``,
    ``read_bank_page_code`` (#1106) and ``bank_*`` tools are registered behind the same switches, and the
    memory writes go to the GUI thread through :meth:`_outside_memory_hop`.
    What it does in the pane is shown on the pane's activity bar
    (``app.outside_activity``, ``app.browser_pane_activity``).

    Since #1117 Wave 2 its changes are made at once on the GUI thread
    (:meth:`_outside_apply_hop`), and a removal opens the proposals dialog
    and waits for the student. :meth:`_proposal_waits` is the one set of
    those waits for the window, shared with the assistant panel.
    """

    #: Streamable HTTP's path. FastMCP's default; stated so the panel and the
    #: server cannot drift.
    MCP_HTTP_PATH = '/mcp'

    def _mcp_connection(self, port: int) -> dict:
        """Every way a client can reach this computer's server, for one port."""
        base = f'http://127.0.0.1:{port}'
        if getattr(sys, 'frozen', False):
            command = [sys.executable, '--mcp-server']
            cwd = str(Path(sys.executable).parent)
        else:
            root = Path(__file__).resolve().parents[3]
            command = [sys.executable, str(root / 'run_wimi.py'), '--mcp-server']
            cwd = str(root)
        # The stdio server reads the folder the flags name (#984 Wave 0). When
        # this window runs on any other folder (test mode, --app-data-dir),
        # the command says so, or it would serve a different WIMI's data.
        data_dir = self._mcp_app_data_dir()
        if data_dir is not None:
            from app.data_folder import resolve_app_data_dir
            if Path(data_dir).resolve() != resolve_app_data_dir().resolve():
                command += ['--app-data-dir', str(data_dir)]
        return {
            'url': f'{base}/sse',               # kept: the key pages and .mcp.json already read
            'sse_url': f'{base}/sse',
            'http_url': f'{base}{self.MCP_HTTP_PATH}',
            'stdio_command': command,
            'stdio_cwd': cwd,
        }

    def _mcp_app_data_dir(self):
        master = getattr(self, 'master_db', None)
        return getattr(master, 'data_dir', None)

    def _mcp_served_profile(self):
        """The profile the in-app server serves: the one open in WIMI.

        Called by the server on EVERY tool call, from the server's thread, so
        a profile switch is followed at once and nothing is captured. It reads
        attributes only; the server opens its own read-only connection and
        never touches the GUI's (#984 Wave 0).
        """
        from mcp_tools.context import ProfileUnavailable, ServedProfile
        db = self.user_db
        if db is None:
            raise ProfileUnavailable(
                'no_open_profile',
                "No profile is open in WIMI. Choose a profile in WIMI, then "
                "try again.",
            )
        return ServedProfile(
            user_id=db.user_id,
            username=db.username,
            db_path=Path(db.db_path),
            device_id=getattr(db, '_device_id', None),
            chosen_by='open_in_wimi',
        )

    _mcp_gate = None

    def _mcp_profile_gate(self):
        """The one ProfileGate for this window: every start of the server
        uses it, and the code that replaces the open profile pauses it
        (``_released_profile``)."""
        if self._mcp_gate is None:
            from mcp_tools.context import ProfileGate
            self._mcp_gate = ProfileGate()
        return self._mcp_gate

    def _build_in_app_mcp_server(self):
        """A fresh server instance for one start of the in-app server."""
        from mcp_server import build_server
        from mcp_tools.context import ServerContext
        return build_server(ServerContext(
            app_data_dir=Path(self._mcp_app_data_dir() or '.'),
            profile_resolver=self._mcp_served_profile,
            transport='in-app',
            gate=self._mcp_profile_gate(),
            # #984 Wave 5: the window's screen driver, read at call time.
            screen=lambda: getattr(self, '_screen_driver', None),
            # #1104: outside clients write the panel's memories too, on the
            # GUI thread, through the window's own connection.
            memory=self._outside_memory_hop,
            # #1117 Wave 2: an outside client's change is made at once on
            # the GUI thread, and a removal asks the student first.
            apply=self._outside_apply_hop,
            # #1153 Wave 3: an image an outside client sends is stored by
            # the window's own MediaManager, on the GUI thread.
            media=self._outside_media_hop,
            # #1203 Wave 1: Anki reads on the window's one Anki worker.
            anki=self._assistant_anki_hop(),
        ))

    # -- the assistant's changes (#1117 Wave 2) -------------------------------

    _proposal_waits_instance = None

    def _proposal_waits(self):
        """The one :class:`app.assistant.direct_changes.ProposalWaits` for
        this window, shared by the panel and outside clients, so the
        student's Accept or Reject wakes whichever is waiting."""
        if self._proposal_waits_instance is None:
            from app.assistant.direct_changes import ProposalWaits
            self._proposal_waits_instance = ProposalWaits()
        return self._proposal_waits_instance

    def _wake_proposal_waits(self) -> None:
        waits = self._proposal_waits_instance
        if waits is not None:
            waits.wake()

    def _open_removal_dialog(self, proposal_id: int) -> None:
        """On the GUI thread: open the proposals dialog over the page,
        showing the one removal that asks first (#1117 decision 6), through
        the same request the panel's Assistant changes press makes."""
        controller = getattr(self, '_assistant_panel_controller', None)
        if controller is None:
            return
        try:
            controller.open_review_list(proposal_ids=[int(proposal_id)])
        except Exception as exc:  # noqa: BLE001 - the change still waits in the list
            self._log_error(f'assistant removal dialog: {exc}')

    def _announce_applied(self, db, outcome: dict) -> None:
        """On the GUI thread, after a change was made: tell the open pages
        (``app.assistant_notifier.announce_applied``)."""
        from app.assistant_notifier import announce_applied
        announce_applied(self, db, outcome)

    def _outside_apply_hop(self, proposal_id: int, who: dict) -> dict:
        """An outside client's change (#1117 Wave 2), called on the server's
        worker thread once ``propose`` has recorded it: made on the GUI
        thread through the window's own ``UserDatabase`` (the screen driver's
        ``call_on_gui`` hop, as :meth:`_outside_memory_hop` writes), in the
        profile that was open when it arrived, and refused if another one is
        open by then. A removal opens the proposals dialog and waits for the
        student's answer with no time limit; the client's Stop on the pane's
        activity bar, or a profile switch, ends the wait and leaves it
        pending."""
        from app.assistant.direct_changes import apply_now
        from app.outside_activity import UNKNOWN_CLIENT
        from mcp_tools.context import ProfileUnavailable
        client = (who or {}).get('client') or UNKNOWN_CLIENT
        try:
            served = self._mcp_served_profile()
        except ProfileUnavailable as exc:
            return {'status': 'pending', 'error': str(exc)}
        driver = getattr(self, '_screen_driver', None)
        channel = getattr(driver, 'channel', None)
        if channel is None:
            return {'status': 'pending',
                    'error': "WIMI's window is not ready, so the change was not made."}
        pinned = (served.user_id, Path(served.db_path))

        def on_gui(work, timeout):
            def run(answer):
                db = getattr(self, 'user_db', None)
                if db is None or (db.user_id, Path(db.db_path)) != pinned:
                    answer({'ok': False, 'code': 'profile_changed', 'message': (
                        "The profile open in WIMI changed, so WIMI did not make "
                        "that change.")})
                    return
                try:
                    answer(work(db))
                except Exception as exc:  # noqa: BLE001 - the tool must get an answer
                    self._log_error(f'assistant change: {exc}')
                    answer({'ok': False, 'code': 'apply_failed', 'message': (
                        "WIMI could not make the change just now; WIMI's log "
                        "may say why.")})
            return channel.call_on_gui(
                run, timeout,
                timeout_message="WIMI's window did not answer in time, so the "
                                "change was not made yet.")

        outside = getattr(driver, 'outside', None)
        stopped = (lambda: outside.stopped(client)) if outside is not None else None
        return apply_now(proposal_id, on_gui=on_gui, waits=self._proposal_waits(),
                         owner=client, open_dialog=self._open_removal_dialog,
                         announce=self._announce_applied, stopped=stopped,
                         # #1203 Wave 1: a change in Anki is made by a job.
                         start_remote=lambda db, pid: self.start_assistant_anki_apply(
                             pid, surface="direct", db=db),
                         settle=self._anki_settle)

    #: How long an outside client's image save waits for the GUI thread.
    OUTSIDE_MEDIA_TIMEOUT_S = 30.0

    def _outside_media_hop(self, action: str, args: dict) -> dict:
        """The image tools' file work for an outside client (#1153 Wave 3),
        called on the server's worker thread: saving an assistant's image,
        or removing one no change needs, done on the GUI thread by the
        window's own ``MediaManager``
        (:func:`app.assistant.media_release.media_op`), in the profile that
        was open when the call arrived, and refused if another one is open
        by then. No database row is written here."""
        from app.assistant.media_release import media_op
        from mcp_tools.context import ProfileUnavailable
        try:
            served = self._mcp_served_profile()
        except ProfileUnavailable as exc:
            return {'ok': False, 'code': exc.code, 'message': str(exc)}
        driver = getattr(self, '_screen_driver', None)
        channel = getattr(driver, 'channel', None)
        if channel is None:
            return {'ok': False, 'code': 'media_failed',
                    'message': "WIMI's window is not ready. Try again in a moment."}
        pinned = (served.user_id, Path(served.db_path))

        def run(answer):
            db = getattr(self, 'user_db', None)
            manager = getattr(self, 'media_manager', None)
            if (db is None or (db.user_id, Path(db.db_path)) != pinned
                    or manager is None or getattr(manager, 'user_id', None) != db.user_id):
                answer({'ok': False, 'code': 'profile_changed', 'message': (
                    "The profile open in WIMI changed, so WIMI did not store "
                    "that image.")})
                return
            try:
                answer(media_op(db, manager, action, args))
            except Exception as exc:  # noqa: BLE001 - the tool must get an answer
                self._log_error(f'assistant image: {exc}')
                answer({'ok': False, 'code': 'media_failed', 'message': (
                    "WIMI could not store the image just now; WIMI's log may "
                    "say why.")})
        return channel.call_on_gui(
            run, self.OUTSIDE_MEDIA_TIMEOUT_S,
            timeout_message="WIMI's window did not answer in time. Try again "
                            "in a moment.")

    #: How long an outside client's memory write waits for the GUI thread.
    OUTSIDE_MEMORY_TIMEOUT_S = 10.0

    def _outside_memory_hop(self, op: str, args: dict) -> dict:
        """The memory tools' writes for an outside client (#1104), called on
        the server's worker thread.

        The write is done on the GUI thread through the window's own
        ``UserDatabase`` (the screen driver's ``call_on_gui`` hop), exactly as
        the panel's are, by the same :func:`app.assistant.memory_ops.apply_memory_op`.
        It goes into the profile that was open when the call arrived and is
        refused if another one is open by the time the GUI thread gets to it.
        A bank or exam memory with no id is about the bank open in the pane
        and the exam the entry form's session is on, read at the write.

        After this MCP connection has read or controlled the pane
        (``OutsideActivity.touched``), a memory saved or edited first asks on
        the pane's activity bar, as the panel's do after a page read
        (#1089's "Ask me for those"), with no time limit (#1117): Don't means
        it is not saved; Stop or a profile switch leaves it waiting, to be
        answered in the panel or in Settings.
        """
        from app.assistant.memory_ops import (
            apply_memory_op, pane_memory_context, resolve_memory, waiting,
        )
        from app.outside_activity import UNKNOWN_CLIENT
        from mcp_tools.context import ProfileUnavailable
        args = dict(args or {})
        who = args.pop('_who', None) or {}
        client = who.get('client') or UNKNOWN_CLIENT
        session = who.get('session')
        try:
            served = self._mcp_served_profile()
        except ProfileUnavailable as exc:
            return {'ok': False, 'code': exc.code, 'message': str(exc)}
        driver = getattr(self, '_screen_driver', None)
        channel = getattr(driver, 'channel', None)
        if channel is None:
            return {'ok': False, 'code': 'memory_failed',
                    'message': "WIMI's window is not ready. Try again in a moment."}
        pinned = (served.user_id, Path(served.db_path))

        def context(db) -> dict:
            controller = self._get_browser_pane_controller() if hasattr(
                self, '_get_browser_pane_controller') else None
            url, session_id = '', None
            if controller is not None:
                try:
                    url = str((controller.get_status() or {}).get('url') or '')
                except Exception:  # noqa: BLE001 - no pane is no bank
                    url = ''
                value = getattr(controller, 'session_id', None)
                if isinstance(value, int) and not isinstance(value, bool):
                    session_id = value
            exam, bank = pane_memory_context(db, url, session_id)
            return {'exam': exam, 'bank': bank}

        def on_gui(work) -> dict:
            def run(answer):
                db = getattr(self, 'user_db', None)
                if db is None or (db.user_id, Path(db.db_path)) != pinned:
                    answer({'ok': False, 'code': 'profile_changed', 'message': (
                        "The profile open in WIMI changed, so WIMI did not change "
                        "that memory.")})
                    return
                answer(work(db))
            return channel.call_on_gui(
                run, self.OUTSIDE_MEMORY_TIMEOUT_S,
                timeout_message="WIMI's window did not answer in time. Try again "
                                "in a moment.")

        outside = getattr(driver, 'outside', None)
        if op in ('remember', 'update') and outside is not None and outside.touched(session):
            # #1117 (owner decision 7): written first as waiting, then asked
            # with no time limit. Unanswered (Stop on the bar, a profile
            # switch, no bar to ask on) it stays waiting, and the panel and
            # Settings ask again.
            staged = on_gui(lambda db: apply_memory_op(
                db, op, args, context=context(db), stage=True))
            if not staged.get('ok'):
                return staged
            if not staged.get('duplicate'):
                text = staged.get('text') or ''
                outcome = outside.confirmations_for(client).request(
                    action='remember', label=text, host=staged.get('where') or '',
                    text=text, wait_forever=True,
                    extra={'memory_id': staged.get('memory_id'), 'memory_kind': op})
                if outcome in ('allow', 'deny'):
                    return on_gui(lambda db: resolve_memory(
                        db, staged.get('memory_id'), outcome == 'allow',
                        expect_text=staged.get('text')))
                return waiting(op)
        return on_gui(lambda db: apply_memory_op(db, op, args, context=context(db)))

    _mcp_thread: threading.Thread = None
    _mcp_uvicorn_server = None  # uvicorn.Server instance
    _mcp_running: bool = False
    _mcp_port: int = None
    _mcp_error: str = None

    @pyqtSlot(str, result=str)
    @instrumented_slot
    def startMcpServer(self, params_json: str) -> str:
        """Start the MCP SSE server on the configured port."""
        if self._mcp_running:
            return serialize_response(True, data={
                'running': True, 'port': self._mcp_port,
                **self._mcp_connection(self._mcp_port)})

        try:
            params = json.loads(params_json)
            port = int(params.get('port', 8000))

            if port < 1024 or port > 65535:
                return serialize_response(False, error='Port must be between 1024 and 65535')

            # Test if port is available before starting
            import socket
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                result = sock.connect_ex(('127.0.0.1', port))
                if result == 0:
                    return serialize_response(
                        False,
                        error=f'Port {port} is already in use. Choose a different port.'
                    )

            self._mcp_error = None
            self._mcp_port = port

            # Start server in a daemon thread
            self._mcp_thread = threading.Thread(
                target=self._run_mcp_sse_server,
                args=(port,),
                daemon=True,
                name='mcp-sse-server'
            )
            self._mcp_thread.start()

            # Brief wait to catch immediate startup errors
            self._mcp_thread.join(timeout=1.0)

            if self._mcp_error:
                self._mcp_running = False
                return serialize_response(False, error=self._mcp_error)

            if not self._mcp_thread.is_alive():
                self._mcp_running = False
                return serialize_response(False, error='MCP server failed to start')

            # Say "running" only once the port answers (#1104). Building the
            # server and binding the port can take longer than the second
            # above, and since #1104 the in-app server registers the pane and
            # memory tools too; a client connecting at once, as the screen
            # scenarios do, then met "All connection attempts failed".
            if not self._mcp_wait_until_listening(port):
                self._mcp_running = False
                return serialize_response(
                    False, error=self._mcp_error or 'MCP server failed to start')

            self._mcp_running = True
            return serialize_response(True, data={
                'running': True, 'port': port, **self._mcp_connection(port)})

        except Exception as e:
            self._mcp_running = False
            return serialize_response(False, error=f'Failed to start MCP server: {e}')

    #: How long startMcpServer waits for the port to answer.
    MCP_LISTEN_TIMEOUT_S = 15.0

    def _mcp_wait_until_listening(self, port: int) -> bool:
        """Whether the server thread is accepting on ``port`` before it dies
        or :data:`MCP_LISTEN_TIMEOUT_S` passes."""
        import socket
        import time
        deadline = time.monotonic() + self.MCP_LISTEN_TIMEOUT_S
        while time.monotonic() < deadline:
            if self._mcp_error or not (self._mcp_thread and self._mcp_thread.is_alive()):
                return False
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                sock.settimeout(0.5)
                if sock.connect_ex(('127.0.0.1', port)) == 0:
                    return True
            time.sleep(0.05)
        return False

    @pyqtSlot(result=str)
    @instrumented_slot
    def stopMcpServer(self) -> str:
        """Stop the running MCP SSE server."""
        if not self._mcp_running or self._mcp_uvicorn_server is None:
            self._mcp_running = False
            return serialize_response(True, data={'running': False})

        try:
            self._mcp_uvicorn_server.should_exit = True

            if self._mcp_thread and self._mcp_thread.is_alive():
                self._mcp_thread.join(timeout=5)

            self._mcp_running = False
            self._mcp_uvicorn_server = None
            self._mcp_thread = None

            return serialize_response(True, data={'running': False})

        except Exception as e:
            return serialize_response(False, error=f'Failed to stop MCP server: {e}')

    @pyqtSlot(result=str)
    @instrumented_slot
    def getMcpServerStatus(self) -> str:
        """Check if the MCP server is currently running."""
        # Verify the thread is actually still alive
        if self._mcp_running and self._mcp_thread and not self._mcp_thread.is_alive():
            self._mcp_running = False
            self._mcp_uvicorn_server = None
            self._mcp_thread = None

        data = {
            'running': self._mcp_running,
            'port': self._mcp_port,
        }
        if self._mcp_running and self._mcp_port:
            data.update(self._mcp_connection(self._mcp_port))
        if self._mcp_error:
            data['error'] = self._mcp_error

        return serialize_response(True, data=data)

    def _run_mcp_sse_server(self, port: int):
        """Run the MCP SSE server in a background thread with its own event loop."""
        import asyncio

        try:
            import uvicorn
            # A new instance per start (#984 Wave 0): FastMCP's Streamable
            # HTTP session manager may run once per instance, and a shared
            # module instance would also be shared with every other server
            # in the process.
            mcp_instance = self._build_in_app_mcp_server()

            # Configure the FastMCP instance with the requested port
            mcp_instance.settings.host = '127.0.0.1'
            mcp_instance.settings.port = port
            mcp_instance.settings.streamable_http_path = self.MCP_HTTP_PATH

            # Both transports on one port. The Streamable HTTP app carries the
            # lifespan its session manager needs, so it is the app uvicorn
            # runs; the SSE routes are added to it, since the SSE transport
            # needs no lifespan of its own. tests/app/test_mcp_server_transports.py
            # connects over each and compares the tool lists.
            #
            # FastMCP's StreamableHTTPSessionManager.run() may be called ONCE
            # per instance, so a server stopped and started again (Save,
            # Reset, a port change) failed with "can only be called once per
            # instance" while this reused a module singleton. Each start now
            # builds its own instance above.
            starlette_app = mcp_instance.streamable_http_app()
            starlette_app.router.routes.extend(mcp_instance.sse_app().routes)

            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)

            config = uvicorn.Config(
                starlette_app,
                host='127.0.0.1',
                port=port,
                log_level='warning',
            )
            self._mcp_uvicorn_server = uvicorn.Server(config)
            loop.run_until_complete(self._mcp_uvicorn_server.serve())

        except OSError as e:
            self._mcp_error = f'Port {port} is already in use: {e}'
            self._mcp_running = False
        except Exception as e:
            self._mcp_error = f'MCP server error: {e}'
            self._mcp_running = False
