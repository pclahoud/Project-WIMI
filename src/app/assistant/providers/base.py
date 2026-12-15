"""The one streaming protocol every model provider speaks to the panel.

``stream(messages, tools, cancel, system=None)`` is an async iterator of:

* :class:`TextDelta` -- a piece of the model's reply, in order;
* :class:`ToolCall` -- one complete tool call (its arguments assembled
  from however many deltas the wire format split them into);
* :class:`Done` -- the reply finished;
* :class:`Failure` -- the reply could not be had; ``message`` is a
  sentence for the student (#174), ``code`` is stable.

A stream yields at most one of ``Done`` or ``Failure``, last. When
``cancel`` is set it stops at the next chunk it reads and yields neither:
the caller knows it cancelled.

``messages`` are provider-neutral dicts, translated by each adapter:

* ``{"role": "user", "text": str}``
* ``{"role": "assistant", "text": str, "tool_calls": [ToolCall-as-dict]}``
* ``{"role": "tool", "tool_call_id": str, "name": str, "content": str,
  "is_error": bool}``, and, only in what
  ``Conversation.provider_wire`` sends for the latest tool replies that
  returned images, ``"images": [{"mime_type": str, "data": base64 str}]``
  (#1203 Wave 4 follow-up; :mod:`._images` says how each adapter sends them
  and when it sends the text alone)

``tools`` are ``{"name", "description", "input_schema"}`` dicts, as an MCP
``list_tools`` reply gives them.
"""
from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Dict, List, Optional, Protocol, Union

__all__ = ["CancelToken", "Done", "Event", "Failure", "Provider", "TextDelta",
           "ToolCall"]


@dataclass(frozen=True)
class TextDelta:
    text: str


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: Dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> Dict[str, Any]:
        return {"id": self.id, "name": self.name, "arguments": dict(self.arguments)}


@dataclass(frozen=True)
class Done:
    stop_reason: Optional[str] = None


@dataclass(frozen=True)
class Failure:
    code: str
    message: str
    status: Optional[int] = None


Event = Union[TextDelta, ToolCall, Done, Failure]


class CancelToken:
    """Set from any thread; read by the stream between chunks."""

    def __init__(self) -> None:
        self._event = threading.Event()

    def set(self) -> None:
        self._event.set()

    def is_set(self) -> bool:
        return self._event.is_set()


class Provider(Protocol):
    #: ``'anthropic'``, ``'openai'`` or ``'local'``.
    kind: str
    model: str

    def stream(self, messages: List[Dict[str, Any]], tools: List[Dict[str, Any]],
               cancel: CancelToken, *, system: Optional[str] = None
               ) -> AsyncIterator[Event]:
        ...
