"""The assistant's reasoning level reaches the wire, and only when set (#1020).

No test here contacts a provider: MockTransport records what each adapter
sent. The bridge tests drive the real slots on a real profile.
"""
from __future__ import annotations

import json

import httpx
import pytest

from app.assistant.keystore import KeyStore
from app.assistant.providers import REASONING_LEVELS, Failure, make_provider
from app.bridge import DatabaseBridge
from database import UserDatabase
from database.domains.device_settings import ASSISTANT_REASONING_LEVELS
from database.master_db import MasterDatabase
from tests.app._assistant_fakes import (
    TEST_KEY, ScriptedTransport, anthropic_text_reply, openai_text_reply,
)
from tests.app._mcp_seed import seed_profile
from tests.app.test_assistant_keystore import fake_keyring
from tests.app.test_assistant_providers import collect

pytestmark = pytest.mark.unit


def _openai(script, level, local=False):
    return make_provider("local" if local else "openai", "m",
                         api_key=None if local else TEST_KEY,
                         endpoint="http://127.0.0.1:9/v1" if local else None,
                         transport=script.transport, reasoning_effort=level)


def _anthropic(script, level):
    return make_provider("anthropic", "m", api_key=TEST_KEY,
                         transport=script.transport, reasoning_effort=level)


def test_the_two_level_lists_are_one_list():
    assert REASONING_LEVELS == ASSISTANT_REASONING_LEVELS


@pytest.mark.parametrize("local", [False, True])
@pytest.mark.parametrize("level", REASONING_LEVELS)
def test_an_openai_compatible_server_is_sent_reasoning_effort(level, local):
    script = ScriptedTransport([openai_text_reply("ok")])
    collect(_openai(script, level, local))
    assert script.bodies()[0]["reasoning_effort"] == level


@pytest.mark.parametrize("level", ["low", "medium", "high"])
def test_anthropic_is_sent_output_config_effort(level):
    script = ScriptedTransport([anthropic_text_reply("ok")])
    collect(_anthropic(script, level))
    body = script.bodies()[0]
    assert body["output_config"] == {"effort": level}
    assert "reasoning_effort" not in body


def test_the_models_default_sends_no_reasoning_field_to_either_provider():
    """The default must send nothing: a server that does not know the field
    may refuse the whole request (measured: an unknown value is a 400)."""
    o = ScriptedTransport([openai_text_reply("ok")])
    collect(_openai(o, None))
    a = ScriptedTransport([anthropic_text_reply("ok")])
    collect(_anthropic(a, None))
    assert "reasoning_effort" not in o.bodies()[0]
    assert "output_config" not in a.bodies()[0]


def test_off_is_never_sent_to_anthropic():
    script = ScriptedTransport([anthropic_text_reply("ok")])
    collect(_anthropic(script, "none"))
    assert "output_config" not in script.bodies()[0]


@pytest.mark.parametrize("which", ["openai", "anthropic"])
def test_a_refused_request_with_a_level_set_names_the_way_out(which):
    body = {"error": {"type": "x", "message": "Unsupported parameter"}}
    script = ScriptedTransport([httpx.Response(400, json=body)])
    provider = _anthropic(script, "low") if which == "anthropic" else _openai(script, "low")
    (failure,) = collect(provider)
    assert isinstance(failure, Failure) and failure.code == "bad_request"
    assert "Model's default" in failure.message
    assert "Settings, then WIMI" in failure.message


def test_a_refused_request_without_a_level_does_not_blame_reasoning():
    body = {"error": {"type": "x", "message": "max_tokens is too large"}}
    script = ScriptedTransport([httpx.Response(400, json=body)])
    (failure,) = collect(_openai(script, None))
    assert "Reasoning" not in failure.message


# -- the bridge -----------------------------------------------------------------

@pytest.fixture
def bridge(tmp_path):
    master = MasterDatabase(data_dir=tmp_path / "data", error_logger=None)
    profile = seed_profile(master, "nora")
    db = UserDatabase(profile.db_path, profile.user_id, "nora",
                      device_id=master.get_device_id())
    b = DatabaseBridge(master_db=master, user_db=db)
    b._assistant_keystore_instance = KeyStore(fake_keyring())
    yield b
    db.close()
    master.close()


def _save(bridge, **params):
    return json.loads(bridge.saveAssistantSettings(json.dumps(params)))


def test_settings_save_and_read_back_the_level(bridge):
    saved = _save(bridge, provider="openai", model="m", reasoning="low")
    assert saved["success"], saved
    assert saved["data"]["reasoning"] == "low"
    read = json.loads(bridge.getAssistantSettings())["data"]
    assert read["reasoning"] == "low"
    cleared = _save(bridge, provider="openai", model="m", reasoning=None)
    assert cleared["data"]["reasoning"] is None


def test_a_save_without_the_key_keeps_the_stored_level(bridge):
    """A caller written before #1020 sends no ``reasoning``; it must not reset
    the student's choice."""
    _save(bridge, provider="openai", model="m", reasoning="medium")
    again = _save(bridge, provider="openai", model="m2")
    assert again["success"] and again["data"]["reasoning"] == "medium"


def test_off_is_refused_for_anthropic_with_a_sentence(bridge):
    refused = _save(bridge, provider="anthropic", model="m", reasoning="none")
    assert refused["success"] is False
    assert "cannot turn reasoning off" in refused["error"]


def test_switching_to_anthropic_drops_a_stored_off(bridge):
    _save(bridge, provider="local", model="m", endpoint="http://127.0.0.1:9/v1",
          reasoning="none")
    switched = _save(bridge, provider="anthropic", model="claude")
    assert switched["success"], switched
    assert switched["data"]["reasoning"] is None


def test_the_panel_and_find_related_topics_build_their_provider_with_it(bridge):
    from app.bridge_domains.assistant_panel import AssistantPanelBridge
    _save(bridge, provider="local", model="m", endpoint="http://127.0.0.1:9/v1",
          reasoning="low")
    panel = AssistantPanelBridge(bridge)
    try:
        assert panel._provider().reasoning_effort == "low"
    finally:
        panel.shutdown()
    assert bridge._relations_provider().reasoning_effort == "low"


def test_a_find_related_topics_timeout_names_the_reasoning_setting():
    """#174: the sentence names a control that exists, and here pressing again
    alone would not help a model that thinks for minutes."""
    from app.assistant.relations import failure_payload
    message = failure_payload(Failure("timeout", ""), hosted=False)["message"]
    assert "Reasoning" in message and "Settings, then WIMI" in message
    html = open("src/web/html/settings.html", encoding="utf-8").read()
    assert '<label for="assistant_reasoning">Reasoning</label>' in html
