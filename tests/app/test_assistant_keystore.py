"""The assistant's key store (#984 Wave 6, T6.4). The real ``keyring`` is
never needed: every test injects a stand-in module."""
from __future__ import annotations

import sys
import types

import pytest

from app.assistant.keystore import (
    NO_STORE_MESSAGE, SERVICE, KeyStore, KeyStoreError,
)
from tests.app._assistant_fakes import TEST_KEY

pytestmark = pytest.mark.unit


class _Backend:
    priority = 5


def fake_keyring(backend=None):
    store = {}

    class NoKeyringError(RuntimeError):
        pass

    def get_keyring():
        if backend == "raise":
            raise NoKeyringError("none")
        return backend or _Backend()

    module = types.SimpleNamespace(
        get_password=lambda s, a: store.get((s, a)),
        set_password=lambda s, a, k: store.__setitem__((s, a), k),
        delete_password=lambda s, a: store.pop((s, a)),
        get_keyring=get_keyring,
        errors=types.SimpleNamespace(NoKeyringError=NoKeyringError),
        store=store,
    )
    return module


def test_a_key_round_trips_per_profile_and_provider():
    module = fake_keyring()
    ks = KeyStore(module)
    assert ks.available()
    ks.set("uuid-1", "anthropic", TEST_KEY)
    assert ks.get("uuid-1", "anthropic") == TEST_KEY
    assert ks.get("uuid-1", "openai") is None
    assert ks.get("uuid-2", "anthropic") is None
    assert module.store == {(SERVICE, "uuid-1:anthropic"): TEST_KEY}
    assert ks.delete("uuid-1", "anthropic") is True
    assert ks.delete("uuid-1", "anthropic") is False
    assert not ks.has("uuid-1", "anthropic")


def _fail_backend():
    cls = type("Keyring", (), {"priority": 0})
    cls.__module__ = "keyring.backends.fail"
    return cls()


@pytest.mark.parametrize("backend", ["raise", "fail", "chainer-empty"])
def test_no_store_is_one_state_whatever_the_cause(backend):
    if backend == "fail":
        backend = _fail_backend()
    elif backend == "chainer-empty":
        backend = types.SimpleNamespace(backends=[], priority=10)
    ks = KeyStore(fake_keyring(backend))
    assert ks.available() is False
    assert ks.get("u", "anthropic") is None
    with pytest.raises(KeyStoreError) as exc:
        ks.set("u", "anthropic", TEST_KEY)
    assert str(exc.value) == NO_STORE_MESSAGE
    assert TEST_KEY not in str(exc.value)


def test_a_missing_package_is_no_store(monkeypatch):
    monkeypatch.setitem(sys.modules, "keyring", None)  # import raises ImportError
    ks = KeyStore()
    assert ks.availability() == (False, "keyring is not installed")


def test_the_no_store_sentence_offers_what_still_works():
    assert "on this computer" in NO_STORE_MESSAGE
    assert "Settings, then WIMI" in NO_STORE_MESSAGE
    assert "again" not in NO_STORE_MESSAGE.lower()


def test_a_refusing_store_says_so_without_the_key():
    module = fake_keyring()

    def refuse(s, a, k):
        raise RuntimeError(f"denied {k}")
    module.set_password = refuse
    with pytest.raises(KeyStoreError) as exc:
        KeyStore(module).set("u", "openai", TEST_KEY)
    assert TEST_KEY not in str(exc.value)
    assert exc.value.__cause__ is None and exc.value.__suppress_context__


def test_the_module_imports_keyring_only_inside_a_function():
    import ast
    from pathlib import Path
    src = Path(__file__).resolve().parents[2] / "src/app/assistant/keystore.py"
    tree = ast.parse(src.read_text(encoding="utf-8"))
    top = [n for n in tree.body if isinstance(n, (ast.Import, ast.ImportFrom))]
    names = {a.name for n in top for a in n.names} | {
        getattr(n, "module", None) for n in top}
    assert "keyring" not in names
