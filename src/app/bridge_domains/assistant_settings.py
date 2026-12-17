"""Settings -> Assistant, and the panel's open/close slots (#984 Wave 6).

Kept apart from ``mcp_server.py``, the vendor-neutral MCP Server panel's
bridge: this one names providers, that one must not
(``tests/test_mcp_panel_is_client_agnostic.py``).

What is stored where:

* provider kind, model id and endpoint -- ``device_settings`` (m043),
  device-local, through ``update_device_settings``;
* whether the assistant may read the question bank page (#1078) --
  ``device_settings.bank_page_read_enabled`` (m052), through
  :meth:`setBankPageReadEnabled`, saved as the checkbox changes;
* whether the assistant may control the question bank pane (#1079) --
  ``device_settings.browser_control_enabled`` (m053), through
  :meth:`setBrowserControlEnabled`, saved as the checkbox changes;
* whether the assistant may read, and change, the student's Anki (#1203
  Wave 2) -- ``device_settings.assistant_anki_read_enabled`` and
  ``assistant_anki_change_enabled`` (m062), through
  :meth:`setAssistantAnkiReadEnabled` and :meth:`setAssistantAnkiChangeEnabled`,
  saved as the checkboxes change. Neither is ``mcp_write_enabled``, the
  MCP Server panel's "Let assistants make changes" (owner, Q8 on #1203);
* what the assistant remembers (#1089) -- ``assistant_memories`` (m054),
  profile data, listed, edited and deleted through
  :meth:`getAssistantMemories`, :meth:`updateAssistantMemory` and
  :meth:`deleteAssistantMemory` (Settings, Assistant, and each bank's
  section in Settings, Question Banks). The assistant writes them through
  its own panel, never through these slots;
* the key -- this computer's credential store (``app.assistant.keystore``),
  keyed by the profile's ``profile_uuid`` and the provider. Never a
  database, never a page: :meth:`getAssistantSettings` says only WHETHER a
  key is stored, and :meth:`setAssistantKey` is instrumented with its key
  argument redacted (``redact_args``), so even test mode's bridge log
  records ``<redacted>``.

These settings save through their own slots, not the settings page's flat
``data-field`` save: the key is no setting at all, and the three device
fields are validated together (a hosted provider with no key, a local one
with no address). The Self-assessment and Calendar panels' precedent.
"""
from __future__ import annotations

import json

from PyQt6.QtCore import pyqtSlot

from app.bridge_test_instrumentation import instrumented_slot, redact_args

from ..bridge_helpers import serialize_response

__all__ = ["AssistantSettingsBridgeMixin", "PANEL_NOT_AVAILABLE"]

#: What the panel slots answer with no window (a bridge in a test, or a
#: build without the view). Stable, like the pane's "browser pane not
#: available".
PANEL_NOT_AVAILABLE = "assistant panel not available"

_KEY_MAX = 512


class AssistantSettingsBridgeMixin:
    """Bridge mixin for the assistant's settings and panel visibility."""

    #: Set by MainWindow; a test may set a ``KeyStore`` built on a fake.
    _assistant_keystore_instance = None
    #: The panel's view controller, attached by MainWindow.
    _assistant_panel_controller = None

    def _assistant_keystore(self):
        if self._assistant_keystore_instance is None:
            from app.assistant.keystore import KeyStore
            self._assistant_keystore_instance = KeyStore()
        return self._assistant_keystore_instance

    def _assistant_profile_uuid(self):
        db = getattr(self, 'user_db', None)
        return None if db is None else db.get_profile_uuid()

    def assistant_settings_payload(self) -> dict:
        """The Settings section's state, also read by the panel. Never a key."""
        from app.assistant.keystore import NO_STORE_MESSAGE
        from app.assistant.providers import (
            DEFAULT_HOSTED_BASE_URL, DEFAULT_LOCAL_BASE_URL, PROVIDER_KINDS,
        )
        from app.bridge_domains.assistant_panel import anki_changes_on
        db = self.user_db
        settings = db.get_all_settings()
        store = self._assistant_keystore()
        available = store.available()
        uuid = db.get_profile_uuid()
        keys = {kind: (available and kind in ('anthropic', 'openai') and store.has(uuid, kind))
                for kind in PROVIDER_KINDS}
        # A local server may take a key too (some do); say whether one is kept.
        keys['local'] = bool(available and store.has(uuid, 'local'))
        provider = settings.get('assistant_provider')
        return {
            'provider': provider,
            'model': settings.get('assistant_model'),
            'endpoint': settings.get('assistant_endpoint'),
            # None is "Model's default": nothing is sent (#1020).
            'reasoning': settings.get('assistant_reasoning_effort'),
            'key_stored': bool(provider and keys.get(provider)),
            'keys_stored': keys,
            'credential_store': available,
            'credential_store_message': None if available else NO_STORE_MESSAGE,
            'providers': list(PROVIDER_KINDS),
            'default_endpoints': {'openai': DEFAULT_HOSTED_BASE_URL,
                                  'local': DEFAULT_LOCAL_BASE_URL},
            'write_enabled': db.is_mcp_write_enabled(),
            # #1078: whether the assistant may read the question bank page.
            'bank_read_enabled': db.is_bank_page_read_enabled(),
            # #1079: whether the assistant may control the question bank pane.
            'browser_control_enabled': db.is_browser_control_enabled(),
            # #1203 Wave 2: the assistant's two Anki switches (m062).
            'anki_read_enabled': db.is_assistant_anki_read_enabled(),
            'anki_change_enabled': db.is_assistant_anki_change_enabled(),
            # #1258: both on, so an assistant can change Anki whatever
            # "Let assistants make changes" says; the notice names it.
            'anki_changes_on': anki_changes_on(db),
            # #1095: steps WIMI may take in one turn, travels with the profile.
            'step_limit': db.get_assistant_step_limit(),
            'step_limit_default': db.ASSISTANT_STEP_LIMIT_DEFAULT,
            'step_limit_range': list(db.ASSISTANT_STEP_LIMIT_RANGE),
            # #1095: when the repetition guard ends a turn; 0 is never.
            'repeat_stop': db.get_assistant_repeat_stop(),
            'repeat_stop_default': db.ASSISTANT_REPEAT_STOP_DEFAULT,
            'repeat_stop_min': db.ASSISTANT_REPEAT_STOP_MIN,
        }

    @pyqtSlot(result=str)
    @instrumented_slot
    def getAssistantSettings(self) -> str:
        """Settings -> Assistant's state: provider, model, endpoint, and
        whether a key is stored -- never the key."""
        if self.user_db is None:
            return serialize_response(False, error="No profile is open.")
        try:
            return serialize_response(True, data=self.assistant_settings_payload())
        except Exception as exc:  # noqa: BLE001
            self._log_error_safe('getAssistantSettings', exc)
            return serialize_response(False, error="The assistant settings could not be read.")

    @pyqtSlot(str, result=str)
    @instrumented_slot
    def saveAssistantSettings(self, params_json: str) -> str:
        """Save provider, model, endpoint and reasoning level (this computer only).

        ``reasoning`` (#1020) is ``null`` for *Model's default* (nothing is
        sent with a request) or one of ``REASONING_LEVELS``; ``none`` is
        refused for Anthropic with a sentence."""
        from database.exceptions import ValidationError
        if self.user_db is None:
            return serialize_response(False, error="No profile is open.")
        try:
            params = json.loads(params_json or '{}')
        except ValueError:
            return serialize_response(False, error="The settings could not be read.")
        provider = params.get('provider') or None
        model = (params.get('model') or '').strip() or None
        endpoint = (params.get('endpoint') or '').strip() or None
        # Reasoning (#1020). An absent key keeps what is stored, so a caller
        # written before the setting existed cannot reset it.
        reasoning_given = 'reasoning' in params
        reasoning = params.get('reasoning') or None
        plan = provider in ("claude_plan", "chatgpt_plan")
        if provider is not None and model is None and not plan:
            return serialize_response(
                False, error="Type the name of the model to use, as your provider names it.")
        if plan:
            endpoint = None
        if provider == 'local' and endpoint is None:
            return serialize_response(
                False, error="Type the address of the model server on this computer.")
        if provider == 'anthropic':
            endpoint = None
        try:
            before = self.user_db.get_device_settings()
            fields = dict(assistant_provider=provider, assistant_model=model,
                          assistant_endpoint=endpoint)
            if reasoning_given:
                fields['assistant_reasoning_effort'] = reasoning
            elif provider == 'anthropic' and before.assistant_reasoning_effort == 'none':
                # Off has no Claude equivalent; a provider change from an
                # OpenAI-compatible server carries the stored Off with it.
                fields['assistant_reasoning_effort'] = None
            # Find related topics' disclosure named the provider it sends to
            # (#1007 decision 4, m044). A different provider or address is a
            # different recipient the student has not been told about.
            if (before.assistant_provider, before.assistant_endpoint) != (provider, endpoint):
                fields['relations_disclosure_seen'] = 0
            self.user_db.update_device_settings(**fields)
        except ValidationError as exc:
            return serialize_response(False, error=str(exc))
        # #1193 Wave 2: which plan this profile uses, on the master side.
        record = getattr(self, 'engine_record_plan_use', None)
        if callable(record):
            record(provider)
        return serialize_response(True, data=self.assistant_settings_payload())

    @pyqtSlot(bool, result=str)
    @instrumented_slot
    def setBankPageReadEnabled(self, enabled: bool) -> str:
        """Let the in-app assistant read the question bank page, or stop it
        (#1078, owner 2026-11-21: "behind its own switch, off until you turn
        it on"). This computer only (m052). The student's own control in
        Settings, Assistant: no MCP or screen tool reaches this slot, and the
        field is refused as a proposal (``PREFERENCE_REFUSALS``)."""
        if self.user_db is None:
            return serialize_response(False, error="No profile is open.")
        self.user_db.update_device_settings(bank_page_read_enabled=1 if enabled else 0)
        return serialize_response(True, data=self.assistant_settings_payload())

    @pyqtSlot(bool, result=str)
    @instrumented_slot
    def setBrowserControlEnabled(self, enabled: bool) -> str:
        """Let the in-app assistant navigate, click and type in the question
        bank pane, or stop it (#1079, owner 2026-11-21: its own switch, off
        by default). This computer only (m053). The student's own control in
        Settings, Assistant; the assistant panel's message bar has the same
        switch on its own object. No MCP or screen tool reaches either, and
        the field is refused as a proposal (``PREFERENCE_REFUSALS``)."""
        if self.user_db is None:
            return serialize_response(False, error="No profile is open.")
        self.user_db.update_device_settings(browser_control_enabled=1 if enabled else 0)
        return serialize_response(True, data=self.assistant_settings_payload())

    @pyqtSlot(bool, result=str)
    @instrumented_slot
    def setAssistantAnkiReadEnabled(self, enabled: bool) -> str:
        """Let an assistant read the student's Anki, or stop it (#1203, owner's
        Q8: two switches of their own, "No existing switch"). This computer
        only (m062). The student's own control in Settings, Assistant: no MCP
        or screen tool reaches this slot, and the field is refused as a
        proposal (``PREFERENCE_REFUSALS``). Turning reading off leaves the
        change switch as it is; a change needs both, so it stops changes too."""
        if self.user_db is None:
            return serialize_response(False, error="No profile is open.")
        self.user_db.update_device_settings(
            assistant_anki_read_enabled=1 if enabled else 0)
        self._tell_panel_switches_changed()
        return serialize_response(True, data=self.assistant_settings_payload())

    @pyqtSlot(bool, result=str)
    @instrumented_slot
    def setAssistantAnkiChangeEnabled(self, enabled: bool) -> str:
        """Let an assistant change the student's Anki, or stop it (#1203,
        owner's Q8). This computer only (m062). Turning it on is refused while
        reading Anki is off, because a change starts with a read; the page
        draws this switch disabled then. "Let assistants make changes"
        (``mcp_write_enabled``) neither covers nor is covered by it."""
        if self.user_db is None:
            return serialize_response(False, error="No profile is open.")
        if enabled and not self.user_db.is_assistant_anki_read_enabled():
            return serialize_response(
                False, error="Turn on \"Let WIMI read your Anki cards\" first: "
                             "WIMI reads a card before it changes it.")
        self.user_db.update_device_settings(
            assistant_anki_change_enabled=1 if enabled else 0)
        self._tell_panel_switches_changed()
        return serialize_response(True, data=self.assistant_settings_payload())

    # -- folders an assistant may read images from (#1153 Wave 4) -----------

    def _trust_image_folder(self, folder: str) -> dict:
        """Trust ``folder`` for image files on this computer: the ONE write
        path, called on the GUI thread only from the student's own press on
        *Allow, and trust this folder* (the panel's
        ``answerFileReadConfirmation``, or the activity bar through
        ``OutsideActivity.trust_folder``), with the folder of the waiting
        prompt. ``{"ok": True, "folders": [...]}`` or ``{"ok": False,
        "message": <sentence>}``."""
        from database.exceptions import ValidationError
        db = getattr(self, 'user_db', None)
        if db is None:
            return {"ok": False, "message": "No profile is open."}
        try:
            folders = db.add_trusted_image_folder(
                folder, app_data_dir=self._mcp_app_data_dir())
        except ValidationError as exc:
            return {"ok": False, "message": str(exc)}
        except Exception as exc:  # noqa: BLE001 - the press must get an answer
            self._log_error_safe('trust image folder', exc)
            return {"ok": False, "message": "WIMI could not save that folder."}
        return {"ok": True, "folders": folders}

    @pyqtSlot(result=str)
    @instrumented_slot
    def getTrustedImageFolders(self) -> str:
        """The folders on this computer the student trusted for image files
        (#1153 Wave 4), for Settings, Assistant. There is no slot to add
        one: trust is given at the moment an assistant asks."""
        if self.user_db is None:
            return serialize_response(False, error="No profile is open.")
        return serialize_response(True, data={
            'folders': self.user_db.get_trusted_image_folders()})

    @pyqtSlot(str, result=str)
    @instrumented_slot
    def removeTrustedImageFolder(self, folder: str) -> str:
        """Stop trusting one folder (#1153 Wave 4): an assistant asks again
        before it reads a file there. Settings, Assistant's Remove."""
        if self.user_db is None:
            return serialize_response(False, error="No profile is open.")
        folders = self.user_db.remove_trusted_image_folder(str(folder or ''))
        return serialize_response(True, data={'folders': folders})

    @pyqtSlot(str, result=str)
    @instrumented_slot
    def setAssistantStepLimit(self, value: str) -> str:
        """How many steps WIMI may take in one turn before it stops and
        offers Continue (#1095, owner 2026-11-22: "5 to 500, 50 as
        default"). Taken as the text the student typed, so every refusal is
        a sentence and nothing is clamped. In the profile (m055); the panel
        reads it when each turn starts. No MCP or screen tool reaches this
        slot, and the field is refused as a proposal
        (``PREFERENCE_REFUSALS``)."""
        from database.exceptions import ValidationError
        if self.user_db is None:
            return serialize_response(False, error="No profile is open.")
        low, high = self.user_db.ASSISTANT_STEP_LIMIT_RANGE
        text = (value or '').strip()
        if not text.isdigit():
            return serialize_response(False, error=(
                f"Type a whole number of steps from {low} to {high}."))
        try:
            self.user_db.set_assistant_step_limit(int(text))
        except ValidationError as exc:
            return serialize_response(False, error=str(exc))
        return serialize_response(True, data=self.assistant_settings_payload())

    @pyqtSlot(str, result=str)
    @instrumented_slot
    def setAssistantRepeatStop(self, value: str) -> str:
        """When the repetition guard ends a turn (#1095 scope addition,
        owner 2026-11-22: "Stop at N (whatever number user wants) or have no
        stop at all"): the text typed, a whole number of 2 or more, or
        ``0`` (the page's "Never stop for repeated steps"). Every refusal is
        a sentence. In the profile (m055); read when each turn starts. No
        MCP or screen tool reaches it (``PREFERENCE_REFUSALS``)."""
        from database.exceptions import ValidationError
        if self.user_db is None:
            return serialize_response(False, error="No profile is open.")
        low = self.user_db.ASSISTANT_REPEAT_STOP_MIN
        text = (value or '').strip()
        if not text.isdigit():
            return serialize_response(False, error=(
                f"Type a whole number of repeats, {low} or more."))
        try:
            self.user_db.set_assistant_repeat_stop(int(text))
        except ValidationError as exc:
            return serialize_response(False, error=str(exc))
        return serialize_response(True, data=self.assistant_settings_payload())

    # -- what the assistant remembers (#1089) --------------------------------

    @pyqtSlot(str, result=str)
    @instrumented_slot
    def getAssistantMemories(self, filter_json: str) -> str:
        """The assistant's memories, general first, then by exam, then by
        bank. ``filter_json`` may name ``scope`` and a ``bank_id`` or
        ``exam_id`` (Settings, Question Banks asks for one bank's)."""
        from database.exceptions import ValidationError
        if self.user_db is None:
            return serialize_response(False, error="No profile is open.")
        try:
            wanted = json.loads(filter_json or "{}") or {}
        except ValueError:
            wanted = {}
        if not isinstance(wanted, dict):
            wanted = {}

        def as_id(value):
            return value if isinstance(value, int) and not isinstance(value, bool) else None
        try:
            # #1117: Settings lists the memories waiting for an answer too,
            # with Allow and Don't (``status``, ``pending_text``).
            memories = self.user_db.list_assistant_memories(
                wanted.get("scope") or None, bank_id=as_id(wanted.get("bank_id")),
                exam_id=as_id(wanted.get("exam_id")), include_pending=True)
        except ValidationError as exc:
            return serialize_response(False, error=str(exc))
        from database.domains.assistant_memories import MAX_PER_SCOPE, MAX_TEXT_CHARS
        db = self.user_db
        exams = db.fetchall("SELECT id, exam_name AS name FROM exam_contexts"
                            " WHERE user_id = ? AND is_active = 1 ORDER BY exam_name, id",
                            (db.user_id,))
        banks = db.fetchall("SELECT id, source_name AS name FROM question_sources"
                            " WHERE user_id = ? AND is_active = 1 ORDER BY source_name, id",
                            (db.user_id,))
        return serialize_response(True, data={
            "memories": memories, "max_text_chars": MAX_TEXT_CHARS,
            "max_per_scope": MAX_PER_SCOPE, "exams": exams, "banks": banks})

    @pyqtSlot(str, result=str)
    @instrumented_slot
    def addAssistantMemory(self, params_json: str) -> str:
        """A memory the student adds by hand (#1089, owner 2026-11-21:
        "yes" to adding by hand): ``{scope, text, exam_id?, bank_id?}``,
        under the assistant's own rules (500 characters, 20 per scope, no
        key, password or token)."""
        from database.exceptions import ValidationError
        if self.user_db is None:
            return serialize_response(False, error="No profile is open.")
        try:
            params = json.loads(params_json or "{}") or {}
        except ValueError:
            params = {}
        if not isinstance(params, dict):
            params = {}
        try:
            row = self.user_db.add_assistant_memory(
                params.get("scope"), params.get("text"),
                bank_id=params.get("bank_id"), exam_id=params.get("exam_id"))
        except ValidationError as exc:
            return serialize_response(False, error=str(exc))
        return serialize_response(True, data={"memory": row})

    @pyqtSlot(int, str, result=str)
    @instrumented_slot
    def updateAssistantMemory(self, memory_id: int, text: str) -> str:
        """The student's edit of one memory, under the assistant's own rules
        (500 characters, no key, password or token)."""
        from database.exceptions import ValidationError
        if self.user_db is None:
            return serialize_response(False, error="No profile is open.")
        try:
            row = self.user_db.update_assistant_memory(int(memory_id), text)
        except ValidationError as exc:
            return serialize_response(False, error=str(exc))
        return serialize_response(True, data={"memory": row})

    def _answer_pending_memory(self, memory_id: int, allow: bool) -> dict:
        """The student's Allow or Don't on a memory waiting for an answer
        (#1117), from Settings or the panel, applied on this (GUI) thread to
        the open profile. A prompt still asking about the same memory (in
        the panel, or on the pane's bar for an outside client) is then
        ended with the same answer, so the tool waiting on it replies as if
        it had been answered there."""
        from app.assistant.memory_ops import resolve_memory
        if self.user_db is None:
            return {"ok": False, "code": "no_profile", "message": "No profile is open."}
        result = resolve_memory(self.user_db, int(memory_id), bool(allow))
        if result.get("ok") or result.get("code") == "not_allowed":
            self._release_memory_prompts(int(memory_id), "allow" if allow else "deny")
        return result

    def _release_memory_prompts(self, memory_id: int, outcome: str) -> None:
        """End any prompt still asking about ``memory_id``, in the panel or
        on the pane's bar, with ``outcome`` (#1117)."""
        driver = getattr(self, '_screen_driver', None)
        confirmations = getattr(driver, 'confirmations', None)
        if confirmations is not None:
            confirmations.release(
                lambda info: info.get("action") == "remember"
                and info.get("memory_id") == memory_id, outcome)
        outside = getattr(driver, 'outside', None)
        if outside is not None:
            outside.release_memory_prompts(outcome, memory_id=memory_id)

    @pyqtSlot(int, bool, result=str)
    @instrumented_slot
    def answerAssistantMemory(self, memory_id: int, allow: bool) -> str:
        """Settings' Allow or Don't on a memory waiting for an answer
        (#1117, owner decision 7). Only a press the page saw as the
        student's (``event.isTrusted``) sends it. Allow puts the memory (or
        the edit) in use; Don't deletes the memory (or drops the edit)."""
        result = self._answer_pending_memory(memory_id, allow)
        if not result.get("ok") and result.get("code") != "not_allowed":
            return serialize_response(False, error=result.get("message"))
        return serialize_response(True, data={"allowed": bool(allow),
                                              "memory": result.get("memory")})

    @pyqtSlot(int, result=str)
    @instrumented_slot
    def deleteAssistantMemory(self, memory_id: int) -> str:
        """Delete one memory for good."""
        if self.user_db is None:
            return serialize_response(False, error="No profile is open.")
        row = self.user_db.delete_assistant_memory(int(memory_id))
        if row is None:
            return serialize_response(False, error="That memory is no longer in this profile.")
        if (row.get("status") == "pending" or row.get("pending_text") is not None
                or row.get("pending_forget")):
            # Deleting a memory the panel is still asking about is a Don't.
            self._release_memory_prompts(row["id"], "deny")
        return serialize_response(True, data={"deleted": row["id"]})

    @pyqtSlot(str, str, result=str)
    @instrumented_slot
    @redact_args(1)
    def setAssistantKey(self, provider: str, key: str) -> str:
        """Keep ``key`` for ``provider`` in this computer's credential store.

        The key argument is redacted from test mode's bridge log
        (``redact_args``); the reply never contains it, and nothing here
        logs it."""
        from app.assistant.keystore import KeyStoreError
        from app.assistant.providers import PLAN_KINDS, PROVIDER_KINDS
        if self.user_db is None:
            return serialize_response(False, error="No profile is open.")
        if provider not in PROVIDER_KINDS:
            return serialize_response(False, error="Choose a provider first.")
        if provider in PLAN_KINDS:
            # A plan signs in through Settings, WIMI's plan section; its
            # sign-in shares this account name, so a key here would replace it.
            return serialize_response(
                False, error="A Claude or ChatGPT plan takes no key: sign in under "
                             "\"Your Claude or ChatGPT plan\" instead.")
        key = (key or '').strip()
        if not key:
            return serialize_response(False, error="Paste the key first.")
        if len(key) > _KEY_MAX or any(c.isspace() for c in key):
            return serialize_response(
                False, error="That does not look like a key: it has spaces in "
                             "it or is far too long. Paste only the key.")
        try:
            self._assistant_keystore().set(self._assistant_profile_uuid(), provider, key)
        except KeyStoreError as exc:
            return serialize_response(False, error=str(exc))
        return serialize_response(True, data=self.assistant_settings_payload())

    @pyqtSlot(str, result=str)
    @instrumented_slot
    def removeAssistantKey(self, provider: str) -> str:
        """Remove this profile's key for ``provider`` from the credential store."""
        from app.assistant.keystore import KeyStoreError
        if self.user_db is None:
            return serialize_response(False, error="No profile is open.")
        try:
            removed = self._assistant_keystore().delete(
                self._assistant_profile_uuid(), provider)
        except KeyStoreError as exc:
            return serialize_response(False, error=str(exc))
        data = self.assistant_settings_payload()
        data['removed'] = removed
        return serialize_response(True, data=data)

    # -- the panel's visibility -------------------------------------------

    @pyqtSlot(result=str)
    @instrumented_slot
    def openAssistantPanel(self) -> str:
        """Show the assistant panel in the right-hand slot."""
        controller = self._assistant_panel_controller
        if controller is None:
            return serialize_response(False, error=PANEL_NOT_AVAILABLE)
        return serialize_response(True, data=controller.open_panel())

    @pyqtSlot(result=str)
    @instrumented_slot
    def closeAssistantPanel(self) -> str:
        """Hide the assistant panel. The conversation is kept until the
        profile changes or WIMI closes."""
        controller = self._assistant_panel_controller
        if controller is None:
            return serialize_response(False, error=PANEL_NOT_AVAILABLE)
        return serialize_response(True, data=controller.close_panel())

    @pyqtSlot(result=str)
    @instrumented_slot
    def getAssistantPanelStatus(self) -> str:
        """Whether the panel is open, and the widths of the app view and
        the panel in this window's pixels."""
        controller = self._assistant_panel_controller
        if controller is None:
            return serialize_response(False, error=PANEL_NOT_AVAILABLE)
        return serialize_response(True, data=controller.get_status())

    @pyqtSlot(str, bool, result=str)
    @instrumented_slot
    def answerReviewDialog(self, request_id: str, opened: bool) -> str:
        """The main view's page answering the assistant panel's Review
        proposals press (#1077): ``opened`` true when it is showing the
        dialog, false when the controller should open the proposals page
        instead. An answer for a request that is no longer open is
        ignored."""
        controller = self._assistant_panel_controller
        if controller is None:
            return serialize_response(False, error=PANEL_NOT_AVAILABLE)
        taken = controller.review_answered(str(request_id or ''), bool(opened))
        return serialize_response(True, data={'taken': taken})

    @pyqtSlot(int, int, result=str)
    @instrumented_slot
    def resizeWindowForTest(self, width: int, height: int) -> str:
        """Test mode only: resize WIMI's window, so a scenario can measure
        layout at the 1130x689 reference viewport rather than the size an
        offscreen display grants. Refused outside test mode."""
        from app import test_mode
        if not test_mode.is_active():
            return serialize_response(False, error="resizeWindowForTest is only available in test mode")
        controller = self._assistant_panel_controller
        window = getattr(controller, 'window', None)
        if window is None:
            return serialize_response(False, error=PANEL_NOT_AVAILABLE)
        window.resize(int(width), int(height))
        return serialize_response(True, data=controller.get_status())

    def _tell_panel_switches_changed(self) -> None:
        """The panel's "Changing things is off" notice names Anki while an
        assistant can change it (#1258), so an Anki switch changed here
        reaches the panel at once, not on its next focus."""
        controller = self._assistant_panel_controller
        bridge = getattr(controller, 'bridge', None)
        tell = getattr(bridge, 'switches_changed', None)
        if tell is None:
            return
        try:
            tell()
        except Exception as exc:  # noqa: BLE001 - the switch is saved either way
            self._log_error_safe('assistant panel switches', exc)

    def _log_error_safe(self, where: str, exc: BaseException) -> None:
        logger = getattr(self, 'error_logger', None)
        if logger is not None:
            try:
                logger.error(f"{where} failed: {type(exc).__name__}")
            except Exception:  # noqa: BLE001
                pass
