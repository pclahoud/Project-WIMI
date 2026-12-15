"""Opening a profile removes the image files no assistant change needs (#1153).

Plan section 5: the sweep runs once on every profile open, to catch a crash
between an undo's commit and its delete, and an image that went with a
deleted entry. ``MainWindow._release_assistant_media_files`` is called here
as an unbound function against stand-ins (the #153 pattern), so no
``QApplication`` is needed; a source check pins that both places a profile
is opened call it, and that the window registers ``media.add``'s resolver.

Run with: pytest tests/app/test_main_window_releases_assistant_media.py --no-cov -v
"""
from __future__ import annotations

import ast
import inspect
import textwrap
from types import SimpleNamespace

import pytest

from app.main_window import MainWindow

pytestmark = pytest.mark.unit


class _Logger:
    def __init__(self):
        self.errors = []

    def error(self, message, context=None):
        self.errors.append(message)


def test_it_hands_the_window_database_and_manager_to_the_sweep(monkeypatch):
    seen = []
    import app.assistant.media_release as release
    monkeypatch.setattr(release, "release_assistant_media_files",
                        lambda db, mm, ids=None: seen.append((db, mm, ids)) or [])
    window = SimpleNamespace(user_db="DB", media_manager="MM", error_logger=_Logger())
    MainWindow._release_assistant_media_files(window)
    assert seen == [("DB", "MM", None)]   # everything, not some ids


def test_a_failing_sweep_never_stops_a_profile_opening(monkeypatch):
    import app.assistant.media_release as release

    def boom(*_a, **_k):
        raise RuntimeError("disk gone")
    monkeypatch.setattr(release, "release_assistant_media_files", boom)
    window = SimpleNamespace(user_db="DB", media_manager="MM", error_logger=_Logger())
    MainWindow._release_assistant_media_files(window)
    assert window.error_logger.errors and "disk gone" in window.error_logger.errors[0]


def _calls(fn) -> set:
    tree = ast.parse(textwrap.dedent(inspect.getsource(fn)))
    return {node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
            for node in ast.walk(tree) if isinstance(node, ast.Call)}


@pytest.mark.parametrize("method", ["set_user_database", "_setup_media_handler"])
def test_both_profile_open_paths_sweep(method):
    assert "_release_assistant_media_files" in _calls(getattr(MainWindow, method))


def test_the_window_registers_where_media_add_finds_its_file():
    assert "set_media_dir_resolver" in _calls(MainWindow._setup_media_handler)


def test_the_server_registers_it_too(tmp_path):
    from database.proposal_ops_media import media_dir_resolver, set_media_dir_resolver
    from mcp_server import build_server
    from mcp_tools.context import ServerContext
    previous = media_dir_resolver()
    try:
        set_media_dir_resolver(None)
        params = inspect.signature(ServerContext).parameters
        assert "app_data_dir" in params
        ctx = SimpleNamespace(app_data_dir=tmp_path)
        try:
            build_server(ctx)
        except Exception:  # noqa: BLE001 - a stand-in context; only the resolver matters
            pass
        resolver = media_dir_resolver()
        assert resolver is not None
        db = SimpleNamespace(user_id=3, username="ann")
        assert resolver(db) == tmp_path / "media" / "user_3_ann"
    finally:
        set_media_dir_resolver(previous)
