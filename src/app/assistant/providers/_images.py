"""A tool's image, sent to the model as an image (#1203 Wave 4 follow-up,
owner on #1203 comment 16237: "Teach panel images").

A tool message in the provider-neutral list may carry ``images``: a list of
``{"mime_type", "data"}`` (``data`` is base64), put there only by
:meth:`app.assistant.conversation.Conversation.provider_wire` for the
latest tool replies that returned images. Each adapter turns them into its
own wire shape, and ALWAYS keeps the tool's text reply beside them, so a
server that silently drops an image still leaves the model the text it had
before this change.

Which providers take images is decided by the adapter from the provider's
own answer, never from a list of model names guessed at (comment 16237's
analysis): a request carrying images that is refused before anything
arrives is sent once more without them, and the refusal is remembered for
that endpoint and model for the rest of this run of WIMI, so later requests
go text-only from the start. The retry's own failure, if it has one, is
the one the student sees, so an unrelated refusal is never hidden.

Nothing here is saved; the images live only in memory (see the conversation).
"""
from __future__ import annotations

import threading
from typing import Any, AsyncIterator, Callable, Dict, List, Set, Tuple

from .base import Event, Failure

__all__ = ["IMAGE_MIME_TYPES", "REFUSAL_STATUSES", "forget_image_refusals",
           "has_images", "images_refused", "stream_with_image_fallback",
           "tool_images"]

#: The image types WIMI passes on: the four Anthropic and OpenAI both
#: document, and the four ``anki_view_image`` sends.
IMAGE_MIME_TYPES = ("image/png", "image/jpeg", "image/gif", "image/webp")

#: The statuses that read as "this request's images were refused": a bad
#: request, too large, an unsupported media type, an unprocessable body. A
#: local server is also allowed a 500, because ``llama-server`` without a
#: vision projector has answered an image with one.
REFUSAL_STATUSES = (400, 413, 415, 422)
LOCAL_REFUSAL_STATUSES = REFUSAL_STATUSES + (500,)

_lock = threading.Lock()
#: ``(kind, base_url, model)`` that refused a request with images, this run.
_refused: Set[Tuple[str, str, str]] = set()


def _key(provider) -> Tuple[str, str, str]:
    return (str(getattr(provider, "kind", "") or ""),
            str(getattr(provider, "base_url", "") or ""),
            str(getattr(provider, "model", "") or ""))


def images_refused(provider) -> bool:
    with _lock:
        return _key(provider) in _refused


def _remember_refusal(provider) -> None:
    with _lock:
        _refused.add(_key(provider))


def forget_image_refusals() -> None:
    """Forget every remembered refusal (tests; a new run starts empty)."""
    with _lock:
        _refused.clear()


def tool_images(message: Dict[str, Any]) -> List[Dict[str, str]]:
    """The usable images a tool message carries, or ``[]``."""
    if message.get("role") != "tool" or message.get("is_error"):
        return []
    out = []
    for image in message.get("images") or []:
        if (isinstance(image, dict) and image.get("mime_type") in IMAGE_MIME_TYPES
                and isinstance(image.get("data"), str) and image["data"]):
            out.append({"mime_type": image["mime_type"], "data": image["data"]})
    return out


def has_images(messages: List[Dict[str, Any]]) -> bool:
    return any(tool_images(m) for m in messages)


async def stream_with_image_fallback(
        provider, messages: List[Dict[str, Any]],
        build: Callable[[bool], AsyncIterator[Event]]) -> AsyncIterator[Event]:
    """``build(True)``'s events, or ``build(False)``'s when the first try,
    carrying images, was refused before anything arrived. ``build(flag)``
    streams one request with or without the images."""
    if not has_images(messages) or images_refused(provider):
        async for event in build(False):
            yield event
        return
    statuses = (LOCAL_REFUSAL_STATUSES if getattr(provider, "kind", None) == "local"
                else REFUSAL_STATUSES)
    first = True
    async for event in build(True):
        if first and isinstance(event, Failure) and event.status in statuses:
            retried_first = True
            async for again in build(False):
                if retried_first and not isinstance(again, Failure):
                    # The text-only request went through: the images were
                    # what it refused.
                    _remember_refusal(provider)
                retried_first = False
                yield again
            return
        first = False
        yield event
