"""Settings -> WIMI: the Claude and ChatGPT plans (#1193 Wave 2).

The slots behind the plan half of Settings -> WIMI: getting the engine's
program (WIMI's download, or the student's own copy), choosing how this
profile signs in (the choice screen, N1/N4/N5), the guided sign-in, the
three sign-outs, and the providers' pages (Q10). The rules are in
``app.assistant.engine_install`` and ``app.assistant.engine_signin``; this
mixin reads the master and profile databases for them on the GUI thread.

What is stored where:

* which program this computer uses for each engine -- one ``app_settings``
  row per engine in the MASTER database (never in a ``.wimi``);
* which sign-in this profile uses on this computer -- ``signin.json`` in the
  profile's own folder under ``app_data/assistant_engines/profiles/``,
  device-local, so no migration;
* the tokens -- the credential store (Claude) or Codex's own file in WIMI's
  folder (ChatGPT). **No slot here returns a token**, and the one slot that
  takes text a student pastes (:meth:`sendAssistantEngineSignInCode`) has it
  redacted from test mode's bridge log.

The chosen plan and model are saved through ``saveAssistantSettings``, as
for every provider.
"""
from __future__ import annotations

import json
import logging
import threading
from typing import Any, Dict, Optional

from PyQt6.QtCore import pyqtSlot

from app.bridge_test_instrumentation import instrumented_slot, redact_args

from ..bridge_helpers import serialize_response

__all__ = ["AssistantEnginesBridgeMixin", "PLAN_KINDS"]

logger = logging.getLogger(__name__)

#: The two plan provider kinds, as ``device_settings.assistant_provider``
#: stores them.
PLAN_KINDS = ("claude_plan", "chatgpt_plan")

NO_PROFILE = "No profile is open."
NO_DATA_DIR = "WIMI's data folder is not known in this window."


class _Download:
    """One engine's download on a worker thread."""

    def __init__(self, app_data, engine: str):
        self.cancel = threading.Event()
        self.state = "running"
        self.done = 0
        self.total: Optional[int] = None
        self.message: Optional[str] = None
        self._thread = threading.Thread(target=self._run, args=(app_data, engine),
                                        name=f"wimi-engine-download-{engine}", daemon=True)
        self._thread.start()

    def _progress(self, done, total):
        self.done, self.total = done, total

    def _run(self, app_data, engine):
        from app.assistant.engine_install import EngineInstallError, download_engine
        try:
            download_engine(app_data, engine, progress=self._progress, cancel=self.cancel)
        except EngineInstallError as exc:
            self.state = "cancelled" if exc.code == "cancelled" else "failed"
            self.message = str(exc)
            return
        except Exception as exc:  # noqa: BLE001 - a sentence for the page
            logger.warning("engine download failed: %s", type(exc).__name__)
            self.state, self.message = "failed", "The download failed. Try again."
            return
        self.state = "done"

    def report(self) -> Dict[str, Any]:
        return {"state": self.state, "done": self.done, "total": self.total,
                "message": self.message}


def scripted_claude_engine(script, data_dir=None) -> Dict[str, Any]:
    """``{"sdk", "launch"}`` for a scripted Claude engine (tests and
    :meth:`AssistantEnginesBridgeMixin.setClaudeEngineForTest`): no program,
    no token, a working folder of its own under ``data_dir`` (or a temporary
    one)."""
    import tempfile
    from pathlib import Path
    from app.assistant.engine_signin import EngineLaunch
    from app.assistant.engines.claude_scripted import ScriptedSdk
    root = Path(data_dir) if data_dir else Path(tempfile.mkdtemp(prefix="wimi-scripted-"))
    folder = root / "assistant_engines" / "scripted" / "claude"
    work = folder.parent / "claude-work"

    def launch(model=None):
        folder.mkdir(parents=True, exist_ok=True)
        work.mkdir(parents=True, exist_ok=True)
        options = {"cli_path": "scripted-claude", "cwd": str(work), "tools": [],
                   "setting_sources": [], "strict_mcp_config": True}
        if model:
            options["model"] = model
        return EngineLaunch("claude", "scripted-claude", {"CLAUDE_CONFIG_DIR": str(folder)},
                            str(folder), str(work), model, "profile", options)

    return {"sdk": ScriptedSdk(script), "launch": launch}


def scripted_codex_engine(script, data_dir=None) -> Dict[str, Any]:
    """``{"adapter", "launch"}`` for a scripted ChatGPT engine (tests and
    :meth:`AssistantEnginesBridgeMixin.setCodexEngineForTest`): no program,
    no sign-in, a ``CODEX_HOME`` of its own under ``data_dir`` (or a
    temporary one). The app-server is
    ``app.assistant.engines.codex_scripted.ScriptedAppServer``, which calls
    WIMI's real panel endpoint over HTTP."""
    import tempfile
    from pathlib import Path
    from app.assistant.engine_signin import EngineLaunch
    from app.assistant.engines.codex_scripted import ScriptedAppServer
    root = Path(data_dir) if data_dir else Path(tempfile.mkdtemp(prefix="wimi-scripted-"))
    folder = root / "assistant_engines" / "scripted" / "codex"
    work = folder.parent / "codex-work"

    def launch(model=None):
        folder.mkdir(parents=True, exist_ok=True)
        work.mkdir(parents=True, exist_ok=True)
        args = ["--ignore-user-config", "--ignore-rules",
                "-c", 'cli_auth_credentials_store="file"']
        if model:
            args += ["-m", model]
        return EngineLaunch("codex", "scripted-codex", {"CODEX_HOME": str(folder)},
                            str(folder), str(work), model, "profile", {"args": args})

    return {"adapter": ScriptedAppServer(script), "launch": launch}


class AssistantEnginesBridgeMixin:
    """Bridge mixin for the plan engines' install and sign-in."""

    #: Tests set these: a ``SignInContext`` factory's overrides (``home``,
    #: ``env``, ``system``, ``keychain_has``) and a ``terminal_factory``.
    _engine_test_overrides: Optional[Dict[str, Any]] = None
    _engine_downloads: Optional[Dict[str, _Download]] = None
    _engine_flows: Optional[Dict[tuple, Any]] = None
    #: Opens a URL in the student's browser; tests replace it.
    _engine_open_url = None
    #: #1193 Wave 3: test mode's scripted Claude engine (``sdk``, ``launch``),
    #: set only by :meth:`setClaudeEngineForTest`, or a unit test.
    _claude_engine_test: Optional[Dict[str, Any]] = None
    #: #1193 Wave 4: test mode's scripted ChatGPT engine (``adapter``,
    #: ``launch``), set only by :meth:`setCodexEngineForTest`, or a unit test.
    _codex_engine_test: Optional[Dict[str, Any]] = None

    # -- helpers --------------------------------------------------------------

    def _engines_data_dir(self):
        from pathlib import Path
        base = getattr(self.master_db, 'data_dir', None) if self.master_db else None
        return Path(base) if base else None

    def _engine_name(self, engine: str) -> Optional[str]:
        from app.assistant.engine_install import ENGINES
        return engine if engine in ENGINES else None

    def _engine_program_choice(self, engine: str):
        from app.assistant.engine_install import decode_choice, program_choice_key
        row = self.master_db.get_setting(program_choice_key(engine)) if self.master_db else None
        return decode_choice(row.setting_value if row else None)

    def _engine_program_status(self, engine: str):
        from app.assistant.engine_install import resolve_program
        env = (self._engine_test_overrides or {}).get('env')
        return resolve_program(self._engines_data_dir(), engine,
                               self._engine_program_choice(engine), base_env=env)

    def _engine_found(self, engine: str):
        """The student's own copies of ``engine`` on this computer. A test's
        overrides give a fake home and ``PATH``, so no test ever runs a real
        Claude Code or Codex."""
        from app.assistant.engine_install import find_installed
        overrides = self._engine_test_overrides or {}
        kwargs = {}
        if 'env' in overrides:
            kwargs['env'] = overrides['env']
            kwargs['base_env'] = overrides['env']
        if 'home' in overrides:
            kwargs['home'] = overrides['home']
            kwargs['system_locations'] = False
        if 'system' in overrides:
            kwargs['windows'] = overrides['system'] == 'windows'
        return find_installed(engine, self._engines_data_dir(), **kwargs)

    def _engine_context(self, engine: Optional[str] = None):
        """This profile's sign-in context, or ``None`` with no profile."""
        from app.assistant.engine_signin import SignInContext
        db = getattr(self, 'user_db', None)
        data_dir = self._engines_data_dir()
        if db is None or data_dir is None or self.master_db is None:
            return None
        overrides = dict(self._engine_test_overrides or {})
        overrides.pop('terminal_factory', None)
        runner = None
        if engine == "codex":
            status = self._engine_program_status("codex")
            if status.ok:
                runner = self._engine_runner(status.path)
        return SignInContext(app_data_dir=data_dir, profile_uuid=db.get_profile_uuid(),
                             device_id=self.master_db.get_device_id(),
                             keystore=self._assistant_keystore(), runner=runner,
                             **overrides)

    @staticmethod
    def _engine_runner(program: str):
        """Runs ``program <args>`` quietly, for ``codex logout``."""
        def run(args, env):
            import subprocess  # noqa: PLC0415
            from app.assistant.engine_install import _no_window  # noqa: PLC0415
            return subprocess.run([program, *args], env=env, timeout=60,
                                  stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL, **_no_window()).returncode
        return run

    def engine_setup_problem(self, kind: str):
        """The panel's setup code when a plan engine cannot run for this
        profile (``not_installed``, ``version_unsupported``,
        ``not_signed_in``, ``computer_signed_out``), else ``None``. Read by
        the panel's ``_setup_problem``."""
        from app.assistant.engine_install import ENGINE_FOR_PROVIDER
        from app.assistant.engine_signin import signin_status
        if kind == 'claude_plan' and self._claude_engine_test is not None:
            return None  # test mode's scripted engine needs no program or sign-in
        if kind == 'chatgpt_plan' and self._codex_engine_test is not None:
            return None
        engine = ENGINE_FOR_PROVIDER.get(kind)
        if engine is None or self._engines_data_dir() is None:
            return 'not_installed'
        status = self._engine_program_status(engine)
        if not status.ok:
            return status.code
        ctx = self._engine_context(engine)
        if ctx is None:
            return 'not_signed_in'
        return signin_status(ctx, engine)['problem']

    def engine_launch(self, kind: str):
        """On the GUI thread, at Send (#1193 Wave 3): the program, environment
        (with the sign-in) and options a plan engine starts with for this
        profile, from Wave 2's ``build_launch``. Raises ``SignInError`` with
        the panel's sentence when the profile cannot run it. The object holds
        the token: it is handed to the engine and never logged or returned."""
        from app.assistant.engine_install import ENGINE_FOR_PROVIDER
        from app.assistant.engine_signin import SignInError, build_launch
        db = getattr(self, 'user_db', None)
        settings = db.get_all_settings() if db is not None else {}
        model = settings.get('assistant_model') or None
        if kind == 'claude_plan' and self._claude_engine_test is not None:
            return self._claude_engine_test['launch'](model)
        if kind == 'chatgpt_plan' and self._codex_engine_test is not None:
            return self._codex_engine_test['launch'](model)
        engine = ENGINE_FOR_PROVIDER.get(kind)
        if engine is None:
            raise SignInError("That is not a plan WIMI can run.")
        status = self._engine_program_status(engine)
        if not status.ok:
            raise SignInError(status.message if getattr(status, 'message', None)
                              else "The plan's program is not ready on this computer.")
        ctx = self._engine_context(engine)
        if ctx is None:
            raise SignInError(NO_PROFILE)
        return build_launch(ctx, engine, str(status.path), model=model)

    def codex_engine_adapter(self):
        """The app-server the ChatGPT engine talks to: the real program
        (``None`` here), or test mode's scripted one
        (:meth:`setCodexEngineForTest`)."""
        test = self._codex_engine_test
        return test['adapter'] if test is not None else None

    def claude_engine_sdk(self):
        """The SDK the Claude engine talks to: the real one, or test mode's
        scripted stand-in (:meth:`setClaudeEngineForTest`)."""
        test = self._claude_engine_test
        return test['sdk'] if test is not None else None

    # -- who uses WIMI's downloaded program ----------------------------------

    def _engine_plan_users(self) -> Dict[str, str]:
        from app.assistant.engine_install import PLAN_USERS_KEY, decode_plan_users
        row = self.master_db.get_setting(PLAN_USERS_KEY) if self.master_db else None
        return decode_plan_users(row.setting_value if row else None)

    def engine_record_plan_use(self, kind: Optional[str]) -> None:
        """Record on the master side which plan, if any, the open profile now
        uses (``None`` for an API-key provider or none). Called wherever the
        provider is saved, and again whenever Settings reads the plans, so a
        record cannot stay wrong for the profile that is open."""
        from app.assistant.engine_install import PLAN_USERS_KEY
        db = getattr(self, 'user_db', None)
        if db is None or self.master_db is None:
            return
        user_id = getattr(db, 'user_id', None)
        if not isinstance(user_id, int):
            return
        users = self._engine_plan_users()
        value = kind if kind in PLAN_KINDS else None
        if users.get(user_id) == value:
            return
        if value is None:
            users.pop(user_id, None)
        else:
            users[user_id] = value
        self.master_db.set_setting(
            PLAN_USERS_KEY, json.dumps({str(k): v for k, v in sorted(users.items())}),
            setting_type='json',
            description="Which profile on this computer chose which assistant plan "
                        "(#1193): decides whether a downloaded engine is in use.")

    def _engine_download_users(self, engine: str):
        """The names of the profiles on this computer that use WIMI's
        downloaded ``engine``: those that chose its plan while the computer
        runs the download (not the student's own copy). Read from the master
        database only: no profile database is opened. A profile deleted or
        no longer registered here is not counted."""
        from app.assistant.engine_install import ENGINE_FOR_PROVIDER
        choice = self._engine_program_choice(engine)
        if choice is not None and choice.get('source') == 'installed':
            return []
        names = []
        for user_id, kind in sorted(self._engine_plan_users().items()):
            if ENGINE_FOR_PROVIDER.get(kind) != engine:
                continue
            try:
                user = self.master_db.get_user(user_id)
            except Exception:  # noqa: BLE001 - a profile gone for good is no user
                user = None
            if user is not None and user.account_status == 'active':
                names.append(user.display_name or user.username)
        return sorted(set(names))

    def _engine_remove_offer(self, engine: str) -> Optional[Dict[str, Any]]:
        from app.assistant.engine_install import ENGINE_LABELS, download_folder, pin_for
        if not download_folder(self._engines_data_dir(), engine).exists():
            return None
        pin = pin_for(engine)
        size = f", about {round(pin.installed_bytes / 1_000_000)} MB" if pin else ""
        label = ENGINE_LABELS[engine]
        in_use = self._engine_download_users(engine)
        return {
            'in_use_by': in_use,
            'confirm': (f"This deletes WIMI's own downloaded copy of {label} from this "
                        f"computer{size}. Your own installed copy of {label}, if you have "
                        f"one, and every sign-in stay as they are. WIMI can download it "
                        f"again later."),
            'refusal': (None if not in_use else
                        f"WIMI's copy of {label} is in use by {', '.join(in_use)}. In each "
                        f"of those profiles, choose another model in Settings, then WIMI, "
                        f"or use your own installed copy, then remove it."),
        }

    def assistant_engines_payload(self) -> Dict[str, Any]:
        """Settings -> WIMI's plan half. Never a token."""
        from app.assistant.engine_install import (
            ENGINE_FOR_PROVIDER, ENGINE_LABELS, downloaded_program, pin_for,
            supported_range_text,
        )
        from app.assistant.engine_signin import (
            PLAN_MODELS, PLAN_NAMES, PLAN_REASONING, signin_status,
        )
        data_dir = self._engines_data_dir()
        settings = self.user_db.get_all_settings() if self.user_db is not None else {}
        self.engine_record_plan_use(settings.get('assistant_provider'))
        out: Dict[str, Any] = {'engines': [], 'provider': settings.get('assistant_provider'),
                               'model': settings.get('assistant_model'),
                               # #1241: the plan uses this stored level, so its
                               # card shows it. None is *Model's default*.
                               'reasoning': settings.get('assistant_reasoning_effort')}
        downloads = self._engine_downloads or {}
        for kind, engine in ENGINE_FOR_PROVIDER.items():
            pin = pin_for(engine)
            status = self._engine_program_status(engine)
            try:
                found = [vars(f) for f in self._engine_found(engine)]
            except Exception as exc:  # noqa: BLE001 - detection never breaks the page
                logger.warning("engine detection failed: %s", type(exc).__name__)
                found = []
            ctx = self._engine_context(engine)
            out['engines'].append({
                'engine': engine, 'kind': kind, 'label': ENGINE_LABELS[engine],
                'plan': PLAN_NAMES[engine],
                'download': ({'version': pin.version,
                              'megabytes': round(pin.installed_bytes / 1_000_000)}
                             if pin else None),
                'downloaded': downloaded_program(data_dir, engine) is not None,
                'download_job': downloads[engine].report() if engine in downloads else None,
                'program': {'code': status.code, 'source': status.source,
                            'path': status.path, 'version': status.version},
                'found': found,
                'supported_range': supported_range_text(engine),
                'signin': signin_status(ctx, engine) if ctx is not None else None,
                'models': list(PLAN_MODELS[engine]),
                'reasoning_levels': list(PLAN_REASONING[engine]),
                'chosen': settings.get('assistant_provider') == kind,
                'remove_download': self._engine_remove_offer(engine),
            })
        return out

    def _engine_reply(self, extra: Optional[Dict[str, Any]] = None) -> str:
        data = self.assistant_engines_payload()
        if extra:
            data.update(extra)
        return serialize_response(True, data=data)

    def _engine_guard(self, engine: str, *, profile: bool = True) -> Optional[str]:
        if self._engine_name(engine) is None:
            return serialize_response(False, error="Choose Claude or ChatGPT first.")
        if profile and getattr(self, 'user_db', None) is None:
            return serialize_response(False, error=NO_PROFILE)
        if self._engines_data_dir() is None:
            return serialize_response(False, error=NO_DATA_DIR)
        return None

    # -- the program ------------------------------------------------------------

    @pyqtSlot(result=str)
    @instrumented_slot
    def getAssistantEngines(self) -> str:
        """The plan half of Settings -> WIMI: each engine's program, the
        copies found on this computer, and this profile's sign-in."""
        if getattr(self, 'user_db', None) is None:
            return serialize_response(False, error=NO_PROFILE)
        if self._engines_data_dir() is None:
            return serialize_response(False, error=NO_DATA_DIR)
        try:
            return self._engine_reply()
        except Exception as exc:  # noqa: BLE001
            logger.warning("getAssistantEngines: %s", type(exc).__name__)
            return serialize_response(False, error="The plan settings could not be read.")

    @pyqtSlot(str, result=str)
    @instrumented_slot
    def startAssistantEngineDownload(self, engine: str) -> str:
        """*Download*: WIMI's own copy, once for this computer."""
        from app.assistant.engine_install import downloaded_program, encode_choice, \
            pin_for, program_choice_key
        refused = self._engine_guard(engine)
        if refused:
            return refused
        if pin_for(engine) is None:
            return serialize_response(
                False, error="WIMI has no download of this program for this computer's "
                             "system. Install it yourself, then choose \"Use the one on "
                             "this computer\".")
        downloads = self._engine_downloads
        if downloads is None:
            downloads = self._engine_downloads = {}
        data_dir = self._engines_data_dir()
        if downloaded_program(data_dir, engine) is None:
            job = downloads.get(engine)
            if job is None or job.state != "running":
                downloads[engine] = _Download(data_dir, engine)
        self.master_db.set_setting(program_choice_key(engine), encode_choice("download"),
                                   setting_type='json',
                                   description="Which copy of this assistant engine "
                                               "this computer uses (#1193).")
        return self._engine_reply()

    @pyqtSlot(str, result=str)
    @instrumented_slot
    def cancelAssistantEngineDownload(self, engine: str) -> str:
        refused = self._engine_guard(engine)
        if refused:
            return refused
        job = (self._engine_downloads or {}).get(engine)
        if job is not None:
            job.cancel.set()
        return self._engine_reply()

    @pyqtSlot(str, str, result=str)
    @instrumented_slot
    def useInstalledAssistantEngine(self, engine: str, path: str) -> str:
        """*Use the one on this computer*: the student's own copy, by the path
        detection found. Refused outside the supported range, with its version."""
        from app.assistant.engine_install import encode_choice, program_choice_key
        refused = self._engine_guard(engine)
        if refused:
            return refused
        matches = [f for f in self._engine_found(engine) if f.path == path]
        if not matches:
            return serialize_response(
                False, error="WIMI did not find that copy on this computer any more. "
                             "Reopen Settings to look again.")
        if not matches[0].supported:
            return serialize_response(False, error=matches[0].reason)
        self.master_db.set_setting(program_choice_key(engine), encode_choice("installed", path),
                                   setting_type='json',
                                   description="Which copy of this assistant engine "
                                               "this computer uses (#1193).")
        return self._engine_reply()

    # -- choosing a plan ------------------------------------------------------------

    @pyqtSlot(str, str, result=str)
    @pyqtSlot(str, str, str, result=str)
    @instrumented_slot
    def chooseAssistantPlan(self, kind: str, model: str,
                            reasoning: Optional[str] = None) -> str:
        """Use a plan for this profile on this computer, with ``model`` from
        the list, typed (passed exactly as typed, N2), or empty for the
        engine's default.

        ``reasoning`` (#1241) is the card's Reasoning level: empty for
        *Model's default*, or one of that plan's ``PLAN_REASONING`` levels.
        The two-argument form, written before the card had the field, keeps
        the stored level. The plan engines read the one stored level
        (m045), which Settings could not change while a plan was chosen."""
        from app.assistant.engine_install import ENGINE_FOR_PROVIDER
        from app.assistant.engine_signin import PLAN_NAMES, PLAN_REASONING
        from database.exceptions import ValidationError
        if getattr(self, 'user_db', None) is None:
            return serialize_response(False, error=NO_PROFILE)
        if kind not in PLAN_KINDS:
            return serialize_response(False, error="Choose Claude or ChatGPT first.")
        model = model if (model or '').strip() else None
        fields: Dict[str, Any] = dict(assistant_provider=kind, assistant_model=model,
                                      assistant_endpoint=None)
        if reasoning is not None:
            level = (reasoning or '').strip() or None
            engine = ENGINE_FOR_PROVIDER[kind]
            if level is not None and level not in PLAN_REASONING[engine]:
                return serialize_response(
                    False, error=f"Choose a Reasoning level your {PLAN_NAMES[engine]} plan "
                                 f"takes: Model's default or one in the list.")
            fields['assistant_reasoning_effort'] = level
        try:
            self.user_db.update_device_settings(**fields)
        except ValidationError as exc:
            return serialize_response(False, error=str(exc))
        self.engine_record_plan_use(kind)
        return self._engine_reply()

    @pyqtSlot(str, bool, result=str)
    @instrumented_slot
    def removeAssistantEngineDownload(self, engine: str, confirmed: bool) -> str:
        """*Remove WIMI's copy*: delete WIMI's own downloaded program for
        ``engine``, only while no profile on this computer uses it (the
        plan's rule), and only once the student confirmed the sentence the
        page showed. Never the student's own installed copy, never a
        sign-in, never a profile's folder."""
        from app.assistant.engine_install import encode_choice, program_choice_key, \
            remove_download
        refused = self._engine_guard(engine)
        if refused:
            return refused
        offer = self._engine_remove_offer(engine)
        if offer is None:
            return serialize_response(False, error="WIMI has no downloaded copy of this "
                                                   "program on this computer.")
        job = (self._engine_downloads or {}).get(engine)
        if job is not None and job.state == "running":
            return serialize_response(False, error="A download is running. Cancel it first.")
        if offer['refusal']:
            return serialize_response(False, error=offer['refusal'])
        if not confirmed:
            return serialize_response(False, error=offer['confirm'])
        try:
            remove_download(self._engines_data_dir(), engine)
        except OSError as exc:
            logger.warning("engine download not removed: %s", type(exc).__name__)
            return serialize_response(False, error="WIMI could not delete its copy. Close "
                                                   "anything using it, then try again.")
        choice = self._engine_program_choice(engine)
        if choice is not None and choice.get('source') == 'download':
            self.master_db.set_setting(program_choice_key(engine), '', setting_type='json')
        (self._engine_downloads or {}).pop(engine, None)
        return self._engine_reply({'removed': engine})

    # -- the sign-in -------------------------------------------------------------------

    def _engine_flows_map(self) -> Dict[tuple, Any]:
        if self._engine_flows is None:
            self._engine_flows = {}
        return self._engine_flows

    def _engine_flow_key(self, engine: str) -> tuple:
        return (self.user_db.get_profile_uuid(), engine)

    @pyqtSlot(str, str, bool, result=str)
    @instrumented_slot
    def startAssistantEngineSignIn(self, engine: str, scope: str, device_code: bool) -> str:
        """*Sign this profile in separately* (``profile``) or *Sign this
        computer in through WIMI* (``computer``)."""
        from app.assistant.engine_signin import SignInError, start_sign_in
        refused = self._engine_guard(engine)
        if refused:
            return refused
        status = self._engine_program_status(engine)
        if not status.ok:
            return serialize_response(
                False, error="Get the program first: press Download, or Use the one on "
                             "this computer.")
        flows = self._engine_flows_map()
        key = self._engine_flow_key(engine)
        old = flows.pop(key, None)
        if old is not None:
            old.cancel()
        factory = (self._engine_test_overrides or {}).get('terminal_factory')
        try:
            flow = start_sign_in(self._engine_context(engine), engine, status.path, scope,
                                 device_code=bool(device_code), terminal_factory=factory)
        except SignInError as exc:
            return serialize_response(False, error=str(exc))
        flows[key] = flow
        return serialize_response(True, data=flow.state())

    @pyqtSlot(str, result=str)
    @instrumented_slot
    def pollAssistantEngineSignIn(self, engine: str) -> str:
        refused = self._engine_guard(engine)
        if refused:
            return refused
        flow = self._engine_flows_map().get(self._engine_flow_key(engine))
        if flow is None:
            return serialize_response(False, error="No sign-in is running.")
        return serialize_response(True, data=flow.state())

    @pyqtSlot(str, str, result=str)
    @instrumented_slot
    @redact_args(1)
    def sendAssistantEngineSignInCode(self, engine: str, code: str) -> str:
        """The code the sign-in page shows, if it shows one. Redacted from
        test mode's bridge log; never echoed."""
        from app.assistant.engine_signin import SignInError
        refused = self._engine_guard(engine)
        if refused:
            return refused
        flow = self._engine_flows_map().get(self._engine_flow_key(engine))
        if flow is None:
            return serialize_response(False, error="No sign-in is running. Start it again.")
        try:
            flow.submit_code(code)
        except SignInError as exc:
            return serialize_response(False, error=str(exc))
        return serialize_response(True, data=flow.state())

    @pyqtSlot(str, result=str)
    @instrumented_slot
    def cancelAssistantEngineSignIn(self, engine: str) -> str:
        refused = self._engine_guard(engine)
        if refused:
            return refused
        flow = self._engine_flows_map().get(self._engine_flow_key(engine))
        if flow is not None:
            flow.cancel()
        return serialize_response(True, data=flow.state() if flow else None)

    @pyqtSlot(str, result=str)
    @instrumented_slot
    def openAssistantEngineSignInLink(self, engine: str) -> str:
        """Open the running sign-in's link in the student's browser (the
        engine usually opens it itself; this is *Open the sign-in page*)."""
        refused = self._engine_guard(engine)
        if refused:
            return refused
        flow = self._engine_flows_map().get(self._engine_flow_key(engine))
        link = flow.state().get('link') if flow is not None else None
        if not link:
            return serialize_response(False, error="The sign-in page is not ready yet.")
        self._engine_open(link)
        return serialize_response(True, data={'opened': True})

    def _engine_open(self, url: str) -> None:
        opener = self._engine_open_url
        if opener is not None:
            opener(url)
            return
        from PyQt6.QtCore import QUrl  # noqa: PLC0415
        from PyQt6.QtGui import QDesktopServices  # noqa: PLC0415
        QDesktopServices.openUrl(QUrl(url))

    def _engine_signin_call(self, engine: str, action) -> str:
        from app.assistant.engine_signin import SignInError
        refused = self._engine_guard(engine)
        if refused:
            return refused
        try:
            result = action(self._engine_context(engine))
        except SignInError as exc:
            return serialize_response(False, error=str(exc))
        return self._engine_reply({'result': result})

    @pyqtSlot(str, result=str)
    @instrumented_slot
    def useComputerAssistantSignIn(self, engine: str) -> str:
        """*Use the sign-in already on this computer*."""
        from app.assistant.engine_signin import choose_computer
        return self._engine_signin_call(engine, lambda ctx: choose_computer(ctx, engine))

    @pyqtSlot(str, result=str)
    @instrumented_slot
    def stopUsingComputerAssistantSignIn(self, engine: str) -> str:
        """*Stop using this computer's sign-in*: this profile's choice only."""
        from app.assistant.engine_signin import stop_using_computer
        return self._engine_signin_call(engine, lambda ctx: stop_using_computer(ctx, engine))

    @pyqtSlot(str, result=str)
    @instrumented_slot
    def signOutAssistantEngineProfile(self, engine: str) -> str:
        """*Sign out* for a profile signed in separately."""
        from app.assistant.engine_signin import sign_out_profile
        return self._engine_signin_call(engine, lambda ctx: sign_out_profile(ctx, engine))

    @pyqtSlot(str, bool, result=str)
    @instrumented_slot
    def signOutAssistantEngineComputer(self, engine: str, confirmed: bool) -> str:
        """*Sign this computer out*: WIMI's own computer sign-in. Refused
        until the page has shown the every-profile warning and the student
        confirmed it (N6: any profile may press it)."""
        from app.assistant.engine_signin import LEFT_BEHIND_SENTENCE, sign_out_computer
        left: list = []
        reply = self._engine_signin_call(
            engine, lambda ctx: sign_out_computer(ctx, engine, confirmed=bool(confirmed),
                                                  left_behind=left))
        if not left:
            return reply
        # #1232: files still in use stayed behind. Say so; names never leave
        # Python (a count is enough to act on).
        payload = json.loads(reply)
        if payload.get('success'):
            payload['data']['left_behind'] = len(left)
            payload['data']['notice'] = LEFT_BEHIND_SENTENCE
            return serialize_response(True, data=payload['data'])
        return reply

    @pyqtSlot(str, result=str)
    @instrumented_slot
    def setAssistantEnginesForTest(self, params_json: str) -> str:
        """Test mode only: look for the student's own copies in a fake home
        and ``PATH`` (``{"home": ..., "path": ...}``), so a scenario drives
        fake engines and never finds or runs a real Claude Code or Codex.
        Refused outside test mode, like ``resizeWindowForTest``."""
        from app import test_mode
        if not test_mode.is_active():
            return serialize_response(
                False, error="setAssistantEnginesForTest is only available in test mode")
        from pathlib import Path
        try:
            params = json.loads(params_json or '{}')
        except ValueError:
            return serialize_response(False, error="unreadable parameters")
        self._engine_test_overrides = {
            'home': Path(params['home']), 'env': {'PATH': str(params['path'])},
            'keychain_has': lambda service: False,
        }
        return serialize_response(True, data={'set': True})

    @pyqtSlot(str, result=str)
    @instrumented_slot
    def setClaudeEngineForTest(self, params_json: str) -> str:
        """Test mode only (#1193 Wave 3): answer on the Claude plan with a
        scripted stand-in for the Claude Agent SDK
        (``app.assistant.engines.claude_scripted``), playing ``{"script":
        [...]}``, so a scenario drives the real panel, server and engine code
        without a program, a sign-in or Anthropic. Refused outside test mode."""
        from app import test_mode
        if not test_mode.is_active():
            return serialize_response(
                False, error="setClaudeEngineForTest is only available in test mode")
        try:
            params = json.loads(params_json or '{}')
        except ValueError:
            return serialize_response(False, error="unreadable parameters")
        self._claude_engine_test = scripted_claude_engine(params.get('script') or [],
                                                          self._engines_data_dir())
        return serialize_response(True, data={'set': True})

    @pyqtSlot(str, result=str)
    @instrumented_slot
    def setCodexEngineForTest(self, params_json: str) -> str:
        """Test mode only (#1193 Wave 4): answer on the ChatGPT plan with a
        scripted stand-in for Codex's app-server
        (``app.assistant.engines.codex_scripted``), playing ``{"script":
        [...]}`` and calling WIMI's real panel endpoint, so a scenario drives
        the real panel, endpoint, server and engine code without a program, a
        sign-in or OpenAI. Refused outside test mode."""
        from app import test_mode
        if not test_mode.is_active():
            return serialize_response(
                False, error="setCodexEngineForTest is only available in test mode")
        try:
            params = json.loads(params_json or '{}')
        except ValueError:
            return serialize_response(False, error="unreadable parameters")
        self._codex_engine_test = scripted_codex_engine(params.get('script') or [],
                                                        self._engines_data_dir())
        return serialize_response(True, data={'set': True})

    @pyqtSlot(str, str, result=str)
    @instrumented_slot
    def openAssistantProviderPage(self, engine: str, which: str) -> str:
        """Open one of the providers' pages (Q10), from the module's constants
        only: the page names which, never a URL."""
        from app.assistant.engine_signin import PROVIDER_LINKS
        url = PROVIDER_LINKS.get(engine, {}).get(which)
        if not url:
            return serialize_response(False, error="That page is not one WIMI links to.")
        self._engine_open(url)
        return serialize_response(True, data={'opened': which})
