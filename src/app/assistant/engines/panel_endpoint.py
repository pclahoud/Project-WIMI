"""A panel-scoped MCP endpoint for one conversation (#1193 Wave 4).

The plan (*The ChatGPT engine (Wave 4)*): Codex reaches tools only over a
transport of its own, so WIMI serves **the panel's own server** for one
conversation on ``127.0.0.1``, a free port, a random path, over Streamable
HTTP, behind a random bearer token handed to Codex in its environment
(``mcp_servers.wimi.bearer_token_env_var``). It is a different object from
Settings -> MCP Server's in-app server and runs whether or not that is on,
so an outside client never reaches the panel's context and the panel's
safeguards (a risky click asks in the panel, decision 14 reads this
conversation, a removal asks first) come along by construction.

Wave 0 item 4 measured the shape on Windows and macOS: no bearer and a wrong
bearer get HTTP 401, the right one 200.

The endpoint runs uvicorn on a thread of its own with its own event loop, so
a tool that waits (a removal, with no time limit) never holds the jobs loop
that reads Codex's notifications. It is closed with the conversation.

The bearer is never logged, put in an event or returned: only
:attr:`PanelEndpoint.env` carries it, and that goes into the child's
environment alone. ``repr`` names neither the token nor the path.

No Qt and no database: the server it serves is built by the caller.
"""
from __future__ import annotations

import asyncio
import contextlib
import hmac
import logging
import secrets
import socket
import threading
from typing import Dict, Optional

logger = logging.getLogger(__name__)

__all__ = ["BEARER_ENV", "PanelEndpoint"]

#: The environment variable Codex reads the bearer from.
BEARER_ENV = "WIMI_PANEL_MCP_BEARER"

#: How long starting or stopping the endpoint may take.
START_SECONDS = 15.0
STOP_SECONDS = 10.0


class PanelEndpoint:
    """One low-level ``mcp.server.Server`` served over Streamable HTTP on
    ``127.0.0.1``, behind a bearer token, until :meth:`close`.

    ``server`` is the low-level server (a FastMCP's ``_mcp_server``, after
    the turn policy was installed, or a one-shot job's recording server)."""

    def __init__(self, server, *, host: str = "127.0.0.1"):
        self._server = server
        self._host = host
        self.token = secrets.token_urlsafe(32)
        self.path = "/wimi/" + secrets.token_urlsafe(16)
        self.port: Optional[int] = None
        self._uvicorn = None
        self._thread: Optional[threading.Thread] = None
        self._started = threading.Event()
        self._failed: Optional[BaseException] = None

    def __repr__(self) -> str:  # never the token or the path
        return f"PanelEndpoint(port={self.port!r}, running={self.running!r})"

    __str__ = __repr__

    # -- what Codex is given -------------------------------------------------

    @property
    def url(self) -> str:
        return f"http://{self._host}:{self.port}{self.path}"

    @property
    def env(self) -> Dict[str, str]:
        """The child's environment entry carrying the bearer."""
        return {BEARER_ENV: self.token}

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive() and self._started.is_set()

    # -- the ASGI app ----------------------------------------------------------

    def _app(self):
        from starlette.applications import Starlette
        from starlette.routing import Route
        from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
        from mcp.server.transport_security import TransportSecuritySettings

        manager = StreamableHTTPSessionManager(
            app=self._server,
            security_settings=TransportSecuritySettings(
                enable_dns_rebinding_protection=True,
                allowed_hosts=[f"{self._host}:*", "localhost:*"],
                allowed_origins=[f"http://{self._host}:*", "http://localhost:*"]))
        expected = f"Bearer {self.token}".encode("ascii")

        class Guarded:
            """An ASGI app (a class, so Starlette's route hands it the raw
            scope rather than a request): 401 unless the bearer matches."""

            async def __call__(self, scope, receive, send):
                headers = dict(scope.get("headers") or [])
                given = headers.get(b"authorization", b"")
                if not hmac.compare_digest(given, expected):
                    await send({"type": "http.response.start", "status": 401,
                                "headers": [(b"content-type", b"text/plain"),
                                            (b"www-authenticate", b"Bearer")]})
                    await send({"type": "http.response.body", "body": b"Unauthorized"})
                    return
                await manager.handle_request(scope, receive, send)

        @contextlib.asynccontextmanager
        async def lifespan(_app):
            async with manager.run():
                yield

        return Starlette(routes=[Route(self.path, endpoint=Guarded(),
                                       methods=["GET", "POST", "DELETE"])],
                         lifespan=lifespan)

    # -- start and stop ---------------------------------------------------------

    def start(self) -> "PanelEndpoint":
        """Bind a free port and serve. Raises when the endpoint cannot start."""
        import uvicorn
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((self._host, 0))
        self.port = sock.getsockname()[1]
        config = uvicorn.Config(self._app(), log_level="warning", lifespan="on",
                                access_log=False)
        self._uvicorn = uvicorn.Server(config)

        def serve():
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            try:
                task = loop.create_task(self._uvicorn.serve(sockets=[sock]))

                async def watch():
                    while not self._uvicorn.started and not task.done():
                        await asyncio.sleep(0.01)
                    if self._uvicorn.started:
                        self._started.set()
                loop.run_until_complete(watch())
                loop.run_until_complete(task)
            except BaseException as exc:  # noqa: BLE001 - reported to start()
                self._failed = exc
            finally:
                self._started.set()
                try:
                    sock.close()
                except OSError:
                    pass
                try:  # what the transport left running ends with the loop
                    left = asyncio.all_tasks(loop)
                    for task in left:
                        task.cancel()
                    if left:
                        loop.run_until_complete(
                            asyncio.gather(*left, return_exceptions=True))
                except Exception:  # noqa: BLE001 - closing is best effort
                    pass
                loop.close()

        self._thread = threading.Thread(target=serve, name="wimi-panel-endpoint", daemon=True)
        self._thread.start()
        if not self._started.wait(START_SECONDS) or not self.running:
            self.close()
            raise RuntimeError("the panel's endpoint did not start")
        return self

    def close(self) -> None:
        """Stop serving. Safe to call more than once."""
        server, thread = self._uvicorn, self._thread
        if server is not None:
            server.should_exit = True
        if thread is not None and thread is not threading.current_thread():
            thread.join(STOP_SECONDS)
            if thread.is_alive():
                if server is not None:
                    server.force_exit = True
                thread.join(STOP_SECONDS)
        self._thread = None

    async def aclose(self) -> None:
        await asyncio.get_running_loop().run_in_executor(None, self.close)

    def __enter__(self):
        return self.start()

    def __exit__(self, *_exc):
        self.close()
