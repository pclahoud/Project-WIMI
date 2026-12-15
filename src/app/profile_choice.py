"""Which profile WIMI would open at launch, decided without side effects.

Extracted from ``app.main.resolve_startup_profile`` for #984 Wave 0, so the
stdio MCP server can choose a profile by exactly the rule the app uses
without purging expired profiles, touching ``last_active_at`` or opening
anything. ``resolve_startup_profile`` does those things around this call;
this function only reads the master database.

The rules, in order (unchanged from the launch cascade):

1. ``profiles.always_ask == 'true'``     -> no choice (the picker shows).
2. a valid, active ``profiles.last_used_id`` -> that profile.
3. exactly one active profile            -> that profile.
4. otherwise (none, or several)          -> no choice.

There is deliberately no "first in the list" fallback: ``get_all_users``
orders by ``created_at DESC``, so ``users[0]`` is the newest profile, which
is what the MCP server served before this existed.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

__all__ = ["ProfileChoice", "choose_startup_profile"]


@dataclass(frozen=True)
class ProfileChoice:
    """The outcome of :func:`choose_startup_profile`.

    ``user`` is the master ``User`` row, or ``None``. ``reason`` is one of
    ``'always_ask'``, ``'last_used'``, ``'only_profile'``, ``'no_profiles'``
    or ``'several_profiles'``.
    """
    user: Optional[Any]
    reason: str


def choose_startup_profile(master_db) -> ProfileChoice:
    """Apply the launch rule to ``master_db``. Reads only."""
    always_ask = master_db.get_setting('profiles.always_ask')
    if always_ask is not None and always_ask.setting_value == 'true':
        return ProfileChoice(None, 'always_ask')

    last_used = master_db.get_setting('profiles.last_used_id')
    if last_used is not None:
        try:
            last_used_id = int(last_used.setting_value)
        except (TypeError, ValueError):
            last_used_id = None
        if last_used_id is not None:
            user = master_db.get_user(user_id=last_used_id)
            if user is not None and user.account_status == 'active':
                return ProfileChoice(user, 'last_used')
            # Stale reference (deleted/suspended user) -- fall through.

    active_users = master_db.get_all_users(account_status='active')
    if len(active_users) == 1:
        return ProfileChoice(active_users[0], 'only_profile')
    if not active_users:
        return ProfileChoice(None, 'no_profiles')
    return ProfileChoice(None, 'several_profiles')
