"""Who is acting in the question bank pane, for the pane and memory tools
(#1104).

Owner, 2026-11-23: an outside MCP client over SSE or Streamable HTTP gets
the same tools as the assistant panel (*"i'd like for it to be 1-1
experience"*). So ``read_bank_page``, ``read_bank_page_code`` (#1106), the nine ``bank_*``
tools and the memory writes are registered on :data:`PANE_TRANSPORTS`: the panel's
in-memory transport and the in-app server WIMI runs while "Enable MCP
Server" is on. Never on stdio: a ``--mcp-server`` process has no window and
no pane, and its instructions say to use the HTTP endpoint while WIMI is
open (:data:`STDIO_HINT`).

What differs is who sees and answers, and :func:`access_for` hides it from
the tools:

* **the panel**: the screen driver's own confirmations, answered and stopped
  in the panel, and the panel draws each line from the reply itself;
* **an outside client**: its own confirmations on the pane's activity bar
  (``ScreenDriver.outside``, :class:`app.outside_activity.OutsideActivity`),
  its Stop held until Resume on the bar, and each reply's line recorded on
  the bar with the client's name.

The client's name comes from MCP's ``initialize`` ``clientInfo`` and is used
for the bar's text only (:func:`app.outside_activity.client_label`).
"""
from __future__ import annotations

from contextlib import nullcontext
from typing import Any, Optional

from mcp_tools.context import ServerContext

__all__ = ["OUTSIDE_STOPPED_MESSAGE", "PANE_TRANSPORTS", "STDIO_HINT", "Access",
           "access_for", "client_name", "is_outside", "session_key"]

#: The transports that have a window, so the pane and memory tools.
PANE_TRANSPORTS = ("panel", "in-app")

#: What a stdio server says about the pane and the screen (#1104).
STDIO_HINT = (
    "This server was started with --mcp-server and has no WIMI window. To "
    "move WIMI's screen, read or use the question bank pane, or save a "
    "memory, connect to the server WIMI runs while it is open: Settings, MCP "
    "Server, Enable MCP Server, then its SSE or Streamable HTTP address.")

#: An outside client's actions after the student pressed Stop on the bar.
OUTSIDE_STOPPED_MESSAGE = (
    "The student pressed Stop on WIMI's activity bar, so WIMI will not read "
    "or act in the question bank page for this app until they press Resume "
    "there. Do not try it another way; ask the student instead.")


def is_outside(ctx: ServerContext) -> bool:
    return ctx.transport != "panel"


def _request_session(mcp):
    try:
        return mcp.get_context().session
    except Exception:  # noqa: BLE001 - outside a request there is none
        return None


def client_name(mcp) -> str:
    """The calling client's name as the bar shows it."""
    from app.outside_activity import client_label
    session = _request_session(mcp)
    params = getattr(session, "client_params", None)
    info = getattr(params, "clientInfo", None)
    return client_label(getattr(info, "name", None))


def session_key(mcp) -> Optional[str]:
    """A key for the calling MCP connection, for "has it touched the pane"."""
    session = _request_session(mcp)
    return None if session is None else f"session-{id(session)}"


class Access:
    """The confirmations, Stop state and line-recording for one call."""

    def __init__(self, driver, *, client: Optional[str] = None,
                 session: Optional[str] = None, touches_pane: bool = True):
        self.driver = driver
        self.client = client
        self.session = session
        outside = getattr(driver, "outside", None) if client is not None else None
        self.outside = outside
        if client is None:
            self.confirmations = getattr(driver, "confirmations", None)
        else:
            self.confirmations = (outside.confirmations_for(client)
                                  if outside is not None else None)
            # An ask to read an image file on this computer (#1153 Wave 4)
            # is not the pane: it must not make a later memory save ask.
            if outside is not None and touches_pane:
                outside.mark_touched(session)

    @property
    def is_outside(self) -> bool:
        return self.client is not None

    @property
    def stopped(self) -> bool:
        if self.is_outside:
            return bool(self.outside is not None and self.outside.stopped(self.client))
        return bool(self.confirmations is not None and self.confirmations.stopped)

    def acting(self):
        if self.is_outside and self.outside is not None:
            return self.outside.acting(self.client)
        return nullcontext()

    def record(self, tool: str, reply: str) -> None:
        """Put ``reply``'s line on the bar, for an outside client. The text
        is the panel's own (:func:`app.assistant.conversation.bank_read_notice`);
        the panel draws it from the reply, so nothing is recorded for it."""
        if not self.is_outside or self.outside is None:
            return
        from app.assistant.conversation import bank_read_notice
        line = bank_read_notice(tool, reply, False)
        if line:
            self.outside.record(self.client, line, session=self.session)


def access_for(ctx: ServerContext, mcp, driver: Any, *,
               touches_pane: bool = True) -> Access:
    """The confirmations, Stop and lines for one call. A question of a loop
    run an OUTSIDE client started (#1102 Wave 3, owner on #1102 comment
    15625) arrives on the panel's transport, because WIMI's own assistant
    drives every run, but it is that client's run: its risky clicks are
    asked on the pane's activity bar, the bar's Stop ends the wait and its
    actions are lines there, exactly as for the client's own calls. A run
    started from the panel keeps asking in the panel.

    ``touches_pane=False`` (#1153 Wave 4, the image-file ask) asks in the
    same place without marking the connection as having touched the pane,
    so a later memory save on it does not ask because of a disk read."""
    run = getattr(ctx, "loop_run", None)
    client = getattr(run, "outside_client", None)
    if not is_outside(ctx) and client:
        return Access(driver, client=client, touches_pane=touches_pane)
    if not is_outside(ctx):
        return Access(driver)
    return Access(driver, client=client_name(mcp), session=session_key(mcp),
                  touches_pane=touches_pane)
