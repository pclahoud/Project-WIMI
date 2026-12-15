"""What a provider's failure means to the student (#174).

Every sentence says what happened and what the student can do, and none
says "try again" where trying again cannot work: a refused key stays
refused until the key is changed, so that sentence names Settings ->
Assistant, which exists. A rate limit and a provider outage do clear on
their own, so those two say to send the message again later -- the Send
button is there to press.

Nothing here ever includes the key, a request header or the request body;
a provider's own error text is quoted only for a 400, where it is the one
thing that says what was wrong, and it is cut short.
"""
from __future__ import annotations

from typing import Optional
from urllib.parse import urlsplit

import httpx

from .base import Failure

__all__ = ["SETTINGS_PLACE", "failure_for_exception", "failure_for_status",
           "malformed"]

#: Where the student fixes a provider setting. Named once so every sentence
#: points at the same control (a test ties it to settings.html).
SETTINGS_PLACE = "Settings, then WIMI"

_QUOTE_MAX = 200


def _host(endpoint: Optional[str]) -> str:
    try:
        return urlsplit(endpoint or "").netloc or (endpoint or "the provider")
    except ValueError:
        return "the provider"


def _quote(text: Optional[str]) -> str:
    text = " ".join(str(text or "").split())
    if len(text) > _QUOTE_MAX:
        text = text[:_QUOTE_MAX].rstrip() + "..."
    return text


def failure_for_status(status: int, *, kind: str, endpoint: Optional[str],
                       model: str, detail: Optional[str] = None,
                       reasoning: Optional[str] = None) -> Failure:
    """A sentence for an HTTP error status from the provider.

    ``reasoning`` is the level WIMI asked for (#1020). A model or server that
    does not take a reasoning field refuses the whole request with a 400, and
    nothing in the provider's text is guaranteed to say why, so a refused
    request that carried one names the setting that would fix it.
    """
    local = kind == "local"
    if status == 401:
        if local:
            return Failure("auth", (
                f"The model server at {_host(endpoint)} asked for a key and "
                f"refused the one it was given. Add or change the key in "
                f"{SETTINGS_PLACE}."), status)
        return Failure("auth", (
            "The provider refused the key. Check the key in "
            f"{SETTINGS_PLACE}, or paste a new one."), status)
    if status == 403:
        return Failure("forbidden", (
            f"The provider says this key may not use the model {model!r}. "
            f"Choose another model, or check the account, in {SETTINGS_PLACE}."),
            status)
    if status == 404:
        if local:
            return Failure("not_found", (
                f"The server at {_host(endpoint)} has no chat endpoint there, "
                f"or no model called {model!r}. Check the address and the "
                f"model name in {SETTINGS_PLACE}."), status)
        return Failure("not_found", (
            f"The provider has no model called {model!r}. Check the model "
            f"name in {SETTINGS_PLACE}."), status)
    if status == 429:
        return Failure("rate_limited", (
            "The provider says this key has reached its limit for now. Wait "
            "a minute, then send your message again."), status)
    if status in (408, 504):
        return Failure("timeout", (
            "The provider took too long to answer. Send your message again in "
            "a little while."), status)
    if status >= 500:
        return Failure("server_error", (
            f"The provider had a problem on its side (error {status}). Send "
            "your message again in a little while."), status)
    quoted = _quote(detail)
    hint = f" If it names the model, check it in {SETTINGS_PLACE}."
    if reasoning:
        hint = (f" WIMI asked for reasoning level {reasoning!r}; if this model "
                f"does not take one, set Reasoning to Model's default in "
                f"{SETTINGS_PLACE}.")
    return Failure("bad_request", (
        f"The provider refused the request (error {status})"
        + (f": {quoted}" if quoted else ".")
        + hint), status)


def failure_for_exception(exc: BaseException, *, kind: str,
                          endpoint: Optional[str]) -> Failure:
    """A sentence for a request that never got an HTTP answer."""
    if isinstance(exc, httpx.TimeoutException):
        return Failure("timeout", (
            "The provider took too long to answer. Send your message again in "
            "a little while."))
    if isinstance(exc, (httpx.ConnectError, httpx.NetworkError)):
        if kind == "local":
            return Failure("unreachable", (
                f"Nothing answered at {_host(endpoint)}. Start your model "
                f"server on this computer, or check its address in "
                f"{SETTINGS_PLACE}."))
        return Failure("unreachable", (
            f"WIMI could not reach {_host(endpoint)}. Check this computer's "
            "internet connection, then send your message again."))
    if isinstance(exc, httpx.HTTPError):
        return Failure("network", (
            f"The connection to {_host(endpoint)} failed part way. Send your "
            "message again."))
    return malformed()


def malformed() -> Failure:
    return Failure("malformed", (
        "The provider's answer could not be read, so WIMI stopped. "
        "Nothing was changed by that answer."))
