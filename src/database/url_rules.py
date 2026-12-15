"""Addresses WIMI stores for a question bank (#984 T3.6). Qt-free.

:func:`normalize_url` is the browser pane's own rule (moved here from
``app.browser_pane``, which imports it back, so there is one definition):
trim, and prefix ``https://`` when no scheme is written.

:func:`checked_bank_url` is what an assistant's proposal must pass: after
:func:`normalize_url`, the address is ``http`` or ``https`` with a host, or
it is refused. A ``javascript:``, ``data:``, ``file:`` or ``vbscript:``
address is refused BEFORE normalising, because ``normalize_url`` would
otherwise turn ``javascript:alert(1)`` into ``https://javascript:alert(1)``,
which parses as a host called "javascript" and would slip through.
"""
from __future__ import annotations

import re
from typing import Optional
from urllib.parse import urlparse

__all__ = ["normalize_url", "checked_bank_url", "REFUSED_SCHEMES"]

_SCHEME_RE = re.compile(r'^[a-zA-Z][a-zA-Z0-9+.-]*://')

#: Schemes refused outright, even written without ``//``.
REFUSED_SCHEMES = ("javascript", "data", "file", "vbscript", "about", "blob", "chrome", "qrc")


def normalize_url(raw: str) -> str:
    """Trim ``raw`` and auto-prefix ``https://`` when no scheme is given.

    Returns ``''`` for empty/whitespace input (callers decide the
    default; ``open_pane`` falls back to ``about:blank``).
    """
    raw = (raw or '').strip()
    if not raw:
        return ''
    if not _SCHEME_RE.match(raw):
        raw = 'https://' + raw
    return raw


def checked_bank_url(raw) -> Optional[str]:
    """A question bank's address as WIMI would store it, or ``None`` for no
    address; raises ``ValueError`` with a sentence for anything that is not
    an ordinary web address."""
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ValueError("A question bank's address is text")
    # Browsers ignore leading control characters and spaces, and strip tabs
    # and newlines inside a scheme; do the same before looking at it.
    probe = re.sub(r'[\x00-\x20]', '', raw).lower()
    if not probe:
        return None
    for scheme in REFUSED_SCHEMES:
        if probe.startswith(scheme + ':'):
            raise ValueError(
                f"A question bank's address must be a web address (http or "
                f"https), not a {scheme}: address")
    url = normalize_url(raw)
    parsed = urlparse(url)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        raise ValueError(
            "A question bank's address must be a web address starting "
            "http:// or https://")
    if len(url) > 2000:
        raise ValueError("A question bank's address is at most 2,000 characters")
    return url
