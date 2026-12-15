"""WIMI's assistant panel (#984 Wave 6).

The panel is one more client of WIMI's own MCP server: it opens an
in-memory MCP session against a server built by ``mcp_server.build_server``
(``client.panel_context``), lists the same tools an outside app sees, and
hands them to a model the student chose in Settings -> Assistant.

* ``providers/`` -- one streaming protocol and two wire adapters on
  ``httpx`` (no vendor SDK): Anthropic Messages, and OpenAI-compatible
  chat completions, which covers hosted OpenAI-style services and every
  local server.
* ``loop`` -- the bounded agent loop: stream, tool calls, results, up to a
  step cap.
* ``jobs`` -- :class:`~app.assistant.jobs.AssistantJobs`, a daemon thread
  with an asyncio loop holding the provider stream and the MCP session.
  It imports neither Qt nor ``database``; the Qt half is
  ``app.bridge_domains.assistant_panel``.
* ``keystore`` -- the key, in the operating system's credential store
  (``keyring``), never in either database.

Everything the panel can change is a proposal the student accepts in WIMI,
because the proposal rules live in the server and the panel gets them by
construction.
"""
