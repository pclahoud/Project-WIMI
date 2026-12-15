"""Settings -> WIMI's plan half, through the bridge (#1193 Wave 2).

A real master and profile database, the real bridge, a key store on a dict,
fake ``claude`` / ``codex`` programs on a temporary ``PATH`` and a fake home.
No real sign-in, no real ``~/.claude`` or ``~/.codex``, no network.

Ends with the sweep the plan asks for: the token is in no log, no exception,
no bridge reply, no page, and no ``.wimi``.
"""
from __future__ import annotations

import json
import logging
import sys
import time
import zipfile
from pathlib import Path

import pytest

from app.assistant import engine_signin as es
from app.bridge import DatabaseBridge
from app.bridge_domains.assistant_panel import (
    PLAN_SETUP_CODES, SETUP_MESSAGES, AssistantPanelBridge,
)
from database import UserDatabase
from database.master_db import MasterDatabase
from tests.app._engine_fakes import FAKE_TOKEN, fake_claude, fake_keystore, write_program
from tests.app._mcp_seed import seed_profile

pytestmark = pytest.mark.unit

posix_only = pytest.mark.skipif(sys.platform.startswith("win"),
                                reason="fake engines are shell scripts in a POSIX pty")

ROOT = Path(__file__).resolve().parents[2]


class World:
    def __init__(self, tmp_path, name="nora"):
        self.tmp = tmp_path
        self.data = tmp_path / "data"
        self.master = MasterDatabase(data_dir=self.data, error_logger=None)
        self.profile = seed_profile(self.master, name)
        self.user_db = UserDatabase(self.profile.db_path, self.profile.user_id, name,
                                    device_id=self.master.get_device_id())
        self.bridge = DatabaseBridge(master_db=self.master, user_db=self.user_db)
        self.store, self.raw = fake_keystore()
        self.bridge._assistant_keystore_instance = self.store
        self.bin = tmp_path / "bin"
        self.bin.mkdir(exist_ok=True)
        self.opened = []
        self.bridge._engine_open_url = self.opened.append
        self.bridge._engine_test_overrides = {
            "home": tmp_path / "home", "env": {"PATH": str(self.bin)}, "system": "linux",
            "keychain_has": lambda service: False}
        self.panel = AssistantPanelBridge(self.bridge)
        self.replies = []

    def call(self, slot, *args):
        raw = getattr(self.bridge, slot)(*args)
        self.replies.append(raw)
        return json.loads(raw)

    def ok(self, slot, *args):
        reply = self.call(slot, *args)
        assert reply["success"], reply
        return reply.get("data")

    def engine(self, name):
        data = self.ok("getAssistantEngines")
        return next(e for e in data["engines"] if e["engine"] == name)

    def panel_state(self):
        raw = self.panel.getPanelState()
        self.replies.append(raw)
        return json.loads(raw)["data"]

    def close(self):
        self.panel.shutdown()
        self.user_db.close()
        self.master.close()


@pytest.fixture
def world(tmp_path):
    w = World(tmp_path)
    yield w
    w.close()


def _wait_signin(world, engine, seconds=30):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        state = world.ok("pollAssistantEngineSignIn", engine)
        if state["state"] not in ("starting", "waiting"):
            return state
        time.sleep(0.1)
    raise AssertionError("the sign-in never ended")


# -- the plan kinds and the panel's setup messages ------------------------------


def test_the_plan_kinds_are_provider_kinds_in_both_places():
    from app.assistant.providers import PLAN_KINDS, PROVIDER_KINDS
    from database.domains.device_settings import ASSISTANT_PROVIDERS
    assert PROVIDER_KINDS == ASSISTANT_PROVIDERS
    assert set(PLAN_KINDS) == {"claude_plan", "chatgpt_plan"} <= set(PROVIDER_KINDS)


def test_every_plan_setup_message_names_the_control_that_fixes_it():
    for code in PLAN_SETUP_CODES:
        message = SETUP_MESSAGES[code]
        assert "Settings (" in message and "then WIMI" in message, code


def test_a_plan_with_no_program_says_not_installed_and_links_to_settings(world):
    world.ok("chooseAssistantPlan", "claude_plan", "")
    settings = world.user_db.get_all_settings()
    assert settings["assistant_provider"] == "claude_plan"
    assert settings["assistant_model"] is None  # the engine's default
    state = world.panel_state()
    assert state["problem_code"] == "not_installed"
    assert state["problem_opens_settings"] is True
    assert state["problem"] == SETUP_MESSAGES["not_installed"]


def test_an_api_key_provider_problem_does_not_link_to_the_plan_section(world):
    state = world.panel_state()
    assert state["problem_code"] == "no_provider"
    assert state["problem_opens_settings"] is False


@posix_only
def test_a_copy_outside_the_range_is_listed_with_its_version_and_refused(world):
    write_program(world.bin / "claude", 'echo "2.0.1 (Claude Code)"\n')
    item = world.engine("claude")
    assert [(f["version"], f["supported"]) for f in item["found"]] == [("2.0.1", False)]
    assert "2.0.1" in item["found"][0]["reason"]
    reply = world.call("useInstalledAssistantEngine", "claude", str(world.bin / "claude"))
    assert not reply["success"] and "2.0.1" in reply["error"]


# -- the whole path, then the sweep ------------------------------------------------


def _set_up_claude(world):
    program = fake_claude(world.bin)
    program.write_text(program.read_text().replace(
        "#!/bin/sh\n", '#!/bin/sh\n[ "$1" = "--version" ] && echo "2.1.340 (Claude Code)" && exit 0\n'))
    world.ok("useInstalledAssistantEngine", "claude", str(program))
    world.ok("chooseAssistantPlan", "claude_plan", "claude-opus-5-5")
    return program


@posix_only
def test_one_program_per_computer_serves_a_second_profile(world):
    program = _set_up_claude(world)
    other_profile = seed_profile(world.master, "omar")
    other_db = UserDatabase(other_profile.db_path, other_profile.user_id, "omar",
                            device_id=world.master.get_device_id())
    try:
        world.bridge.user_db = other_db
        item = world.engine("claude")
        assert item["program"] == {"code": None, "source": "installed",
                                   "path": str(program), "version": "2.1.340"}
    finally:
        world.bridge.user_db = world.user_db
        other_db.close()


@posix_only
def test_a_profile_signs_in_separately_and_its_token_is_nowhere(world, tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    _set_up_claude(world)
    assert world.panel_state()["problem_code"] == "not_signed_in"
    item = world.engine("claude")
    assert item["signin"]["offers"] == ["sign_in_computer", "sign_in_profile"]

    started = world.ok("startAssistantEngineSignIn", "claude", "profile", False)
    assert started["engine"] == "claude"
    final = _wait_signin(world, "claude")
    assert final["state"] == "done", final
    world.ok("openAssistantEngineSignInLink", "claude")
    assert world.opened == ["https://claude.ai/oauth/authorize?code=true&state=fake"]

    uuid = world.user_db.get_profile_uuid()
    assert world.raw == {("WIMI assistant", f"{uuid}:claude_plan"): FAKE_TOKEN}
    item = world.engine("claude")
    assert item["signin"]["source"] == "profile" and item["chosen"]
    # Signed in: since #1193 Wave 3 the Claude plan answers, so nothing is in the way.
    assert world.panel_state()["problem_code"] is None

    # The sweep: replies, logs, databases, an exported .wimi, the fake home.
    from app.profile_archive import build_profile_archive
    dest = tmp_path / "nora.wimi"
    build_profile_archive(world.master, world.profile.user_id, dest)
    places = "\n".join(world.replies) + caplog.text
    with zipfile.ZipFile(dest) as zf:
        archive = b"".join(zf.read(name) for name in zf.namelist())
    files = b"".join(p.read_bytes() for p in world.data.rglob("*")
                     if p.is_file() and "assistant_engines" not in p.parts)
    for piece in (FAKE_TOKEN, FAKE_TOKEN[-29:], FAKE_TOKEN[13:41]):
        assert piece not in places
        assert piece.encode() not in archive
        assert piece.encode() not in files
    engines = world.data / "assistant_engines"
    for path in engines.rglob("*"):
        if path.is_file():
            assert FAKE_TOKEN.encode() not in path.read_bytes(), path


@posix_only
def test_the_computer_sign_in_serves_a_second_profile_and_signs_out_with_a_warning(world):
    _set_up_claude(world)
    world.ok("startAssistantEngineSignIn", "claude", "computer", False)
    assert _wait_signin(world, "claude")["state"] == "done"
    device = world.master.get_device_id()
    assert ("WIMI assistant", f"computer:{device}:claude_plan") in world.raw
    item = world.engine("claude")
    assert item["signin"]["source"] == "wimi" and item["signin"]["can_sign_out_computer"]

    other_profile = seed_profile(world.master, "omar")
    other_db = UserDatabase(other_profile.db_path, other_profile.user_id, "omar",
                            device_id=device)
    try:
        world.bridge.user_db = other_db
        world.ok("chooseAssistantPlan", "claude_plan", "")
        assert world.engine("claude")["signin"]["offers"][0] == "use_computer"
        world.ok("useComputerAssistantSignIn", "claude")
        refused = world.call("signOutAssistantEngineComputer", "claude", False)
        assert not refused["success"]
        assert "Every profile on this computer that uses this sign-in" in refused["error"]
        world.ok("signOutAssistantEngineComputer", "claude", True)  # N6: any profile
        assert world.panel_state()["problem_code"] == "computer_signed_out"
        world.bridge.user_db = world.user_db
        assert world.panel_state()["problem_code"] == "computer_signed_out"
    finally:
        world.bridge.user_db = world.user_db
        other_db.close()


def test_the_providers_pages_are_opened_by_name_only(world):
    world.ok("openAssistantProviderPage", "claude", "plans")
    world.ok("openAssistantProviderPage", "codex", "terms")
    assert world.opened == [es.PROVIDER_LINKS["claude"]["plans"],
                            es.PROVIDER_LINKS["codex"]["terms"]]
    refused = world.call("openAssistantProviderPage", "claude", "https://example.com")
    assert not refused["success"] and world.opened[-1] != "https://example.com"


def test_a_plan_kind_takes_no_api_key(world):
    reply = world.call("setAssistantKey", "claude_plan", "sk-ant-something")
    assert not reply["success"] and "sign in" in reply["error"]
    assert world.raw == {}


def test_the_code_slot_is_redacted_from_the_bridge_log():
    from app.bridge_domains.assistant_engines import AssistantEnginesBridgeMixin
    from app.bridge_test_instrumentation import REDACT_ARGS_ATTR
    slot = AssistantEnginesBridgeMixin.sendAssistantEngineSignInCode
    assert getattr(slot, REDACT_ARGS_ATTR, None) == (1,)


# -- the page -------------------------------------------------------------------------


def test_the_settings_page_leads_with_the_plans_and_folds_the_rest_under_advanced():
    html = (ROOT / "src" / "web" / "html" / "settings.html").read_text(encoding="utf-8")
    plan = html.index('id="assistant-plan"')
    advanced = html.index('id="assistant-advanced"')
    provider = html.index('id="assistant_provider"')
    key = html.index('id="assistant-key-group"')
    closing = html.index("</details>", advanced)
    assert plan < advanced < provider < key < closing
    assert "settings_assistant_plan.js" in html
    script = (ROOT / "src" / "web" / "js" / "settings_assistant.js").read_text(encoding="utf-8")
    assert ("if (advanced && ['anthropic', 'openai', 'local'].indexOf(data.provider) >= 0)"
            " advanced.open = true;") in script


def test_the_plan_page_builds_from_nodes_and_offers_the_three_choices():
    script = (ROOT / "src" / "web" / "js" / "settings_assistant_plan.js").read_text(encoding="utf-8")
    assert "innerHTML" not in script
    for label in ("Use the sign-in already on this computer",
                  "Sign this computer in through WIMI", "Sign this profile in separately",
                  "Stop using this computer\\'s sign-in", "Sign this computer out",
                  "The engine\\'s default", "Another model"):
        assert label in script, label


# -- removing WIMI's downloaded program (owner, 2026-12-11) ----------------------


def _fake_download(world, engine="claude"):
    """WIMI's own downloaded copy, as downloaded_program() recognises it."""
    from app.assistant.engine_install import pin_for, program_dir
    pin = pin_for(engine)
    if pin is None:
        pytest.skip("no pinned download for this system")
    folder = program_dir(world.data, pin)
    for item in pin.files:
        target = folder / item.path
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(target, "wb") as handle:
            handle.truncate(item.size)
    return folder


def _snapshot(folder):
    return {p.relative_to(folder).as_posix(): p.read_bytes()
            for p in sorted(folder.rglob("*")) if p.is_file()} if folder.exists() else {}


def _second_profile(world, name="omar"):
    profile = seed_profile(world.master, name)
    return UserDatabase(profile.db_path, profile.user_id, name,
                        device_id=world.master.get_device_id())


def test_removal_is_refused_while_a_profile_uses_it_and_names_the_profiles(world):
    folder = _fake_download(world)
    world.ok("chooseAssistantPlan", "claude_plan", "")
    other = _second_profile(world)
    try:
        world.bridge.user_db = other
        world.ok("chooseAssistantPlan", "claude_plan", "")
        offer = world.engine("claude")["remove_download"]
        assert offer["in_use_by"] == ["Nora", "Omar"]
        for confirmed in (False, True):
            refused = world.call("removeAssistantEngineDownload", "claude", confirmed)
            assert not refused["success"]
            assert "Nora" in refused["error"] and "Omar" in refused["error"]
        assert folder.is_dir()
        # Omar leaves the plan through Advanced options; Nora still uses it.
        world.ok("saveAssistantSettings", json.dumps(
            {"provider": "local", "model": "m", "endpoint": "http://127.0.0.1:9/v1"}))
        assert world.engine("claude")["remove_download"]["in_use_by"] == ["Nora"]
        # A profile deleted (and so no longer active) does not hold it either.
        world.ok("chooseAssistantPlan", "claude_plan", "")
        world.bridge.user_db = world.user_db
        world.master.soft_delete_user(other.user_id)
        assert world.engine("claude")["remove_download"]["in_use_by"] == ["Nora"]
    finally:
        world.bridge.user_db = world.user_db
        other.close()


@posix_only
def test_the_students_own_copy_in_use_does_not_hold_the_download(world):
    _fake_download(world)
    _set_up_claude(world)  # the computer now runs the student's own copy
    offer = world.engine("claude")["remove_download"]
    assert offer["in_use_by"] == [] and offer["refusal"] is None


@posix_only
def test_removal_asks_first_and_deletes_only_wimis_copy(world):
    folder = _fake_download(world)
    own = fake_claude(world.bin)  # the student's own installed copy
    own_before = own.read_bytes()
    device = world.master.get_device_id()
    world.store.set("computer:" + device, "claude_plan", FAKE_TOKEN)
    world.store.set(world.user_db.get_profile_uuid(), "claude_plan", "profile-token")
    keys_before = dict(world.raw)
    profile_dir = es.profile_root(world.data, world.user_db.get_profile_uuid())
    (profile_dir / "claude").mkdir(parents=True)
    (profile_dir / "signin.json").write_text('{"claude": "profile"}')
    computer = es.computer_dir(world.data, device, "codex")
    computer.mkdir(parents=True)
    (computer / "auth.json").write_text("computer")
    kept_before = (_snapshot(profile_dir), _snapshot(computer))

    asked = world.call("removeAssistantEngineDownload", "claude", False)
    assert not asked["success"]
    assert "deletes WIMI's own downloaded copy of Claude Code" in asked["error"]
    assert "Your own installed copy" in asked["error"] and "every sign-in" in asked["error"]
    assert folder.is_dir()

    done = world.ok("removeAssistantEngineDownload", "claude", True)
    assert done["removed"] == "claude"
    assert not (world.data / "assistant_engines" / "claude").exists()
    assert own.read_bytes() == own_before
    assert dict(world.raw) == keys_before
    assert (_snapshot(profile_dir), _snapshot(computer)) == kept_before
    item = next(e for e in done["engines"] if e["engine"] == "claude")
    assert item["remove_download"] is None and item["downloaded"] is False


def test_the_settings_page_draws_the_removal_with_its_confirmation():
    script = (ROOT / "src" / "web" / "js" / "settings_assistant_plan.js").read_text(encoding="utf-8")
    for needle in ("Remove WIMI\\'s copy", "plan-remove-confirm-", "offer.confirm",
                   "'In use by: '", "removeAssistantEngineDownload(item.engine, true)"):
        assert needle in script, needle


# -- the plan's Reasoning level (#1241) -------------------------------------------
#
# The plan engines read the stored device_settings.assistant_reasoning_effort
# (m045) at Send, as the approved plan says ("effort from #1020's setting";
# Codex "the reasoning setting as model_reasoning_effort"). Before #1241 the
# only control for it sat under Advanced options and was hidden whenever a
# plan was chosen, so a plan ran at a level the student could not see.


def test_each_plan_offers_the_levels_its_engine_sends_something_for():
    from app.assistant.engines import chatgpt_plan, claude_plan
    from app.assistant.providers import REASONING_LEVELS
    assert set(es.PLAN_REASONING) == {es.CLAUDE, es.CODEX}
    # Claude: "none" turns thinking off, the rest are its effort.
    assert set(es.PLAN_REASONING[es.CLAUDE]) == set(claude_plan._EFFORT) | {"none"}
    # Codex: no measured "off", so "none" would send nothing and is not offered.
    assert set(es.PLAN_REASONING[es.CODEX]) == set(chatgpt_plan._EFFORT)
    for levels in es.PLAN_REASONING.values():
        assert set(levels) <= set(REASONING_LEVELS)


def test_the_plan_cards_carry_the_stored_level_and_their_own_levels(world):
    world.user_db.update_device_settings(assistant_reasoning_effort="medium")
    data = world.ok("getAssistantEngines")
    assert data["reasoning"] == "medium"
    levels = {e["engine"]: e["reasoning_levels"] for e in data["engines"]}
    assert levels == {es.CLAUDE: ["none", "low", "medium", "high"],
                      es.CODEX: ["low", "medium", "high"]}


def test_choosing_a_plan_saves_the_reasoning_level_it_will_use(world):
    world.ok("chooseAssistantPlan", "claude_plan", "", "high")
    assert world.user_db.get_device_settings().assistant_reasoning_effort == "high"
    assert world.ok("getAssistantEngines")["reasoning"] == "high"
    world.ok("chooseAssistantPlan", "claude_plan", "", "none")
    assert world.user_db.get_device_settings().assistant_reasoning_effort == "none"
    world.ok("chooseAssistantPlan", "chatgpt_plan", "gpt-6-luna", "low")
    assert world.user_db.get_device_settings().assistant_reasoning_effort == "low"
    # Empty is Model's default: nothing stored, nothing sent.
    world.ok("chooseAssistantPlan", "chatgpt_plan", "", "")
    assert world.user_db.get_device_settings().assistant_reasoning_effort is None


def test_the_two_argument_form_keeps_the_stored_level(world):
    world.user_db.update_device_settings(assistant_reasoning_effort="medium")
    world.ok("chooseAssistantPlan", "claude_plan", "claude-opus-5-5")
    assert world.user_db.get_device_settings().assistant_reasoning_effort == "medium"


@pytest.mark.parametrize("kind,level", [("chatgpt_plan", "none"), ("claude_plan", "max"),
                                        ("chatgpt_plan", "extreme")])
def test_a_level_the_plan_does_not_take_is_refused_and_nothing_changes(world, kind, level):
    world.user_db.update_device_settings(assistant_provider="anthropic",
                                         assistant_model="claude-x",
                                         assistant_reasoning_effort="medium")
    reply = world.call("chooseAssistantPlan", kind, "", level)
    assert not reply["success"]
    assert "Reasoning level" in reply["error"]
    after = world.user_db.get_device_settings()
    assert (after.assistant_provider, after.assistant_reasoning_effort) == ("anthropic", "medium")


def test_the_plan_card_draws_and_sends_its_reasoning_level():
    script = (ROOT / "src" / "web" / "js" / "settings_assistant_plan.js").read_text(encoding="utf-8")
    assert "function drawReasoning(part, item)" in script
    assert "'plan-reasoning-' + item.engine" in script
    assert "item.reasoning_levels" in script
    assert "api.chooseAssistantPlan(item.kind, model, reasoning.value)" in script
    wrapper = (ROOT / "src" / "web" / "js" / "api" / "assistant_engines.js").read_text(encoding="utf-8")
    assert "'chooseAssistantPlan', kind, model || '', reasoning || ''" in wrapper
