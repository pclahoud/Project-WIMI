"""The assistant's key, in this computer's credential store (#984 Wave 6).

The key is stored with ``keyring`` (Windows Credential Manager, the macOS
Keychain, the Secret Service on Linux), keyed by the profile's
``profile_uuid`` and the provider kind. It is NOT stored in
``user_preferences`` or ``device_settings``: both ride inside a ``.wimi``
(device rows keyed to the sender's computer, but present in the file).
So a key entered on one computer is entered again on the next one
(owner's answer 15), and an exported profile carries none.

``keyring`` is imported lazily, here and only here. No credential store is
one state with three causes, all treated the same: the package is missing,
it raises ``NoKeyringError``, or the only backend it finds is the ``fail``
or ``null`` one (a headless Linux box with no Secret Service). Then the
panel offers a model on this computer only. There is deliberately no
fallback to a file: the plan records that a 0600 file was never measured
against what an export packs, so it is not built.

Nothing here logs the key, puts it in an exception message, or returns it
to a page. :meth:`KeyStore.get` is called by the panel when it builds a
provider and nowhere else.

The plan engines (#1193 Wave 2) keep their Claude sign-in here too, by the
same rules: a profile signed in separately under ``<profile_uuid>:claude_plan``,
and WIMI's sign-in for the whole computer under
``computer:<device_id>:claude_plan`` (:func:`computer_owner`). The ``computer:``
prefix cannot collide with a profile's uuid. Neither is ever in a database,
so neither is in a ``.wimi``.
"""
from __future__ import annotations

from typing import Optional, Tuple

__all__ = ["KeyStore", "KeyStoreError", "NO_STORE_MESSAGE", "SERVICE", "computer_owner"]

#: The credential store's service name. A student who looks in Keychain
#: Access or Credential Manager sees this.
SERVICE = "WIMI assistant"

NO_STORE_MESSAGE = (
    "This computer has no credential store WIMI can use, so it cannot keep "
    "a key for a hosted provider. You can still use a model server on this "
    "computer: choose \"A model on this computer\" in Settings, then "
    "WIMI."
)

#: Backends that store nothing: keyring's own placeholders.
_PLACEHOLDER_BACKENDS = ("keyring.backends.fail", "keyring.backends.null")


class KeyStoreError(Exception):
    """A sentence for the student; never carries the key."""


def _account(profile_uuid: str, provider: str) -> str:
    return f"{profile_uuid}:{provider}"


def computer_owner(device_id: str) -> str:
    """The owner part of the account for WIMI's sign-in for this computer
    (#1193 N4), keyed by the master database's device id, which never
    travels (#126). Passed where a profile's uuid would be:
    ``store.get(computer_owner(device_id), "claude_plan")``."""
    if not device_id or ":" in str(device_id):
        raise ValueError("a device id is needed")
    return f"computer:{device_id}"


class KeyStore:
    """``keyring`` behind four calls. ``keyring_module`` is for tests: a
    stand-in with ``get_password``/``set_password``/``delete_password``/
    ``get_keyring`` and ``errors``; production leaves it ``None`` and the
    real package is imported on first use."""

    def __init__(self, keyring_module=None):
        self._module = keyring_module
        self._loaded = keyring_module is not None
        self._reason: Optional[str] = None

    # -- availability ------------------------------------------------------

    def _keyring(self):
        if not self._loaded:
            self._loaded = True
            try:
                import keyring  # noqa: PLC0415 - lazy on purpose
            except ImportError:
                self._module = None
                self._reason = "keyring is not installed"
            else:
                self._module = keyring
        return self._module

    def availability(self) -> Tuple[bool, Optional[str]]:
        """``(True, None)``, or ``(False, why)`` -- ``why`` is for a log line
        or a test, the student is shown :data:`NO_STORE_MESSAGE`."""
        module = self._keyring()
        if module is None:
            return False, self._reason or "keyring is not installed"
        try:
            backend = module.get_keyring()
        except Exception as exc:  # noqa: BLE001 - NoKeyringError and kin
            return False, type(exc).__name__
        name = type(backend).__module__
        if name.startswith(_PLACEHOLDER_BACKENDS):
            return False, f"only the placeholder backend ({name})"
        backends = getattr(backend, "backends", None)
        if backends is not None and not list(backends):
            return False, "no backend behind the chainer"
        priority = getattr(backend, "priority", 1)
        try:
            if priority is not None and float(priority) <= 0:
                return False, f"backend {name} has priority {priority}"
        except (TypeError, ValueError):
            pass
        return True, None

    def available(self) -> bool:
        return self.availability()[0]

    # -- the key -----------------------------------------------------------

    def _require(self):
        if not self.available():
            raise KeyStoreError(NO_STORE_MESSAGE)
        return self._module

    def get(self, profile_uuid: str, provider: str) -> Optional[str]:
        if not self.available():
            return None
        try:
            return self._module.get_password(SERVICE, _account(profile_uuid, provider))
        except Exception:  # noqa: BLE001 - a locked or broken store reads as none
            return None

    def has(self, profile_uuid: str, provider: str) -> bool:
        return bool(self.get(profile_uuid, provider))

    def set(self, profile_uuid: str, provider: str, key: str) -> None:
        module = self._require()
        try:
            module.set_password(SERVICE, _account(profile_uuid, provider), key)
        except Exception:  # noqa: BLE001 - never chain: the cause may carry the key
            raise KeyStoreError(
                "This computer's credential store did not accept the key, so "
                "nothing was saved. If it asked to be unlocked, unlock it and "
                "save the key again.") from None

    def delete(self, profile_uuid: str, provider: str) -> bool:
        """Remove the key; ``True`` if there was one."""
        module = self._require()
        if not self.has(profile_uuid, provider):
            return False
        try:
            module.delete_password(SERVICE, _account(profile_uuid, provider))
        except Exception:  # noqa: BLE001
            raise KeyStoreError(
                "This computer's credential store did not remove the key. "
                "Remove the entry named \"WIMI assistant\" from the "
                "credential store itself.") from None
        return True
