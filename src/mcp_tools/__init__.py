"""Support code for WIMI's MCP server (#984).

``src/mcp_server.py`` registers the tools; this package holds what every
tool shares: the server context and profile resolution (``context``) and
the list envelope with its size caps (``_paging``). Nothing here imports
PyQt, because the stdio server runs without a GUI.
"""
