"""WIMI Preferences database operations.

**User-level only.** m021 (#126) moved the machine-local settings out of
``user_preferences`` into ``device_settings`` — the pane's remembered
geometry, AnkiConnect's host/port and the MCP server's port — because
they are *wrong* on another machine rather than merely different there.
``update_preferences`` refuses one by name rather than writing a column
nothing reads; see ``DEVICE_LOCAL_SETTING_FIELDS`` in
``database/device_local.py`` for the list and the reasoning.

The legacy columns are still on the table. m021 leaves them rather than
rebuilding a table of real user data for columns that, once nothing
reads them, are inert — so this guard, plus their absence from the
``UserPreferences`` dataclass, is what actually keeps them unread.
"""

from typing import Optional

from ..base_db import DatabaseIntegrityError
from ..exceptions import ValidationError, PreferenceError
from ..models import UserPreferences
from ..device_local import DEVICE_LOCAL_SETTING_FIELDS
from app_logging import ErrorCategory


#: The range (a ``(min, max)`` tuple) or the allowed values (a list) of
#: each preference ``update_preferences`` validates. One definition: the
#: MCP server's ``get_settings_schema`` (#984 Wave 2) reports these, so a
#: value it says is allowed is one the write path accepts.
PREFERENCE_CONSTRAINTS = {
    'font_size_scale': (0.5, 3.0),
    'default_session_duration_minutes': (15, 480),
    'default_break_interval_minutes': (5, 60),
    'default_long_break_minutes': (10, 60),
    'dashboard_auto_refresh_seconds': (30, 3600),
    'calendar_time_slot_minutes': [15, 30, 60],
    'child_subject_weight_inheritance_fraction': (0.1, 1.0),
    'entry_review_items_per_page': (10, 100),
    'anki_cache_refresh_interval_minutes': (1, 1440),
    'backup_frequency_hours': (1, 168),
    'backup_retention_days': (7, 365),
    'realtime_update_delay_ms': (100, 5000),
    'ui_density': ['compact', 'comfortable', 'spacious'],
    'analytics_detail_level': ['summary', 'detailed', 'advanced'],
    'long_break_interval_rounds': (2, 10),
    'timer_display_size': ['normal', 'large'],
    # 'source' opens pane_default_source_id; a dangling id there
    # degrades to blank rather than erroring, so it is not
    # validated against the sources table here.
    'pane_open_mode': ['last', 'source', 'blank'],
    'pane_shortcut_opens': ['current', 'new'],
    'anki_display_mode': ['card', 'note'],
    'anki_auto_refresh': [True, False],
}


#: The preferences an assistant may PROPOSE changing (#984 T3.5): the
#: settings the Settings page saves (its ``data-field`` controls, which
#: ``tests/test_settings_defaults_cover_the_page.py`` parses), stored in
#: ``user_preferences`` so they travel with the profile, with the page's
#: virtual ``font_size_base_px`` as the ``font_size_scale`` it stores.
#: Left out on purpose, each refused with its own sentence by
#: :meth:`PreferencesMixin.validate_preference_changes`: every device-local
#: field and the write switch (#126: they name this computer), any assistant
#: or provider key, ``tour_seen_steps`` (a record of what the student has
#: been shown), ``efficiency_show_confidence_band`` (#146: the score it
#: drew was retired, so the setting does nothing), and the backup controls,
#: which sit under Coming Soon and do nothing (#174).
#: A test holds this set to the page, so a new Settings control is either
#: added here or refused with a reason.
PREFERENCE_PROPOSABLE_FIELDS = frozenset({
    'analytics_detail_level', 'calendar_default_view',
    'dashboard_auto_refresh_seconds', 'default_break_interval_minutes',
    'default_long_break_minutes', 'default_session_duration_minutes',
    'entry_review_default_sort_field',
    'entry_review_items_per_page', 'font_family', 'font_size_scale',
    'hotkey_timer_end_round', 'hotkey_timer_new_round',
    'hotkey_timer_pause_resume', 'long_break_interval_rounds',
    'manual_break_control', 'pane_default_source_id', 'pane_open_mode',
    'pane_shortcut_opens', 'primary_color_hex',
    'secondary_color_hex', 'show_animations', 'show_mistake_patterns',
    'show_performance_trends', 'show_subject_breakdown', 'show_time_analytics',
    'show_weekend_in_calendar', 'stt_priming_enabled', 'theme_name',
    'timer_display_size', 'ui_density',
})

#: The choices the Settings page's selects offer, for the proposable
#: fields ``PREFERENCE_CONSTRAINTS`` does not already bound (#984 review of
#: PR #1002). Checked for a PROPOSAL only, not in ``update_preferences``:
#: the page's Reset posts the stored default ``answered_incorrectly_date``,
#: which no select offers. The sort field is the joined ``<base>_<dir>``
#: the entry browser reads (#504), the way ``settings.js``'s
#: ``_onSortChange`` stores it.
PREFERENCE_PROPOSAL_CHOICES = {
    'entry_review_default_sort_field': ['date_asc', 'date_desc',
                                        'difficulty_asc', 'difficulty_desc'],
    'calendar_default_view': ['week', 'month'],
    'theme_name': ['default', 'midnight', 'warm_study', 'forest', 'nord',
                   'high_contrast'],
    'font_family': ['system', 'sans', 'serif', 'mono'],
}

#: Why a preference that is not proposable is refused, by name.
PREFERENCE_REFUSALS = {
    'entry_review_default_sort_direction': (
        "The entry browser reads its direction from the sort field, so propose "
        "entry_review_default_sort_field as, for example, 'date_asc'"),
    'mcp_write_enabled': ("Whether assistants may propose changes is yours to "
                          "switch, in Settings, and no assistant can propose it"),
    'bank_page_read_enabled': ("Whether WIMI may read the question bank "
                               "page is yours to switch, in Settings, WIMI, and "
                               "no assistant can propose it"),
    'browser_control_enabled': ("Whether WIMI may control the question bank "
                                "page is yours to switch, in Settings, WIMI, or in "
                                "WIMI's panel, and no assistant can propose it"),
    'assistant_anki_read_enabled': ("Whether WIMI may read your Anki cards is "
                                    "yours to switch, in Settings, WIMI, and no "
                                    "assistant can propose it"),
    'assistant_anki_change_enabled': ("Whether WIMI may change your Anki cards "
                                      "is yours to switch, in Settings, WIMI, "
                                      "and no assistant can propose it"),
    'assistant_image_folders': ("Which folders WIMI may read images from "
                                "without asking is yours to choose, when WIMI "
                                "asks, and no assistant can propose it"),
    'tour_seen_steps': "Which tips you have been shown is a record WIMI keeps, not a setting",
    'include_correct_by_view': "Each card's Include correct answers switch is set on the card",
    'weight_card_view': "Which view the weight card opens on is set on the card",
    'assistant_step_limit': ("How many steps WIMI may take before it stops "
                             "and asks you is yours to set, in Settings, WIMI, "
                             "and no assistant can propose it"),
    'assistant_repeat_stop': ("When WIMI stops for repeating the same step is "
                              "yours to set, in Settings, WIMI, and no "
                              "assistant can propose it"),
    'loop_question_cap': ("How many questions a loop run takes is chosen "
                          "when you start a run, and no assistant can propose it"),
    'loop_pause_seconds': ("The pause between pages in a loop run is chosen "
                           "when you start a run, and no assistant can propose it"),
    'efficiency_show_confidence_band': ("The efficiency score was retired from WIMI, "
                                        "so its old setting does nothing"),
    'stt_show_first_use_notice': "Whether WIMI has shown you the dictation notice is a record, not a setting",
    'auto_backup_enabled': "Automatic backups are not built yet, so the setting does nothing",
    'backup_frequency_hours': "Automatic backups are not built yet, so the setting does nothing",
    'backup_retention_days': "Automatic backups are not built yet, so the setting does nothing",
}

_SECRET_WORDS = ('secret', 'token', 'password', 'api_key', 'apikey', 'assistant', 'provider')
_HEX = __import__('re').compile(r'#[0-9a-fA-F]{6}')


def check_preference_value(field: str, value):
    """The range or choice ``update_preferences`` enforces for ``field``,
    or a ``ValidationError``. One definition, so a proposal and a save are
    refused alike."""
    constraint = PREFERENCE_CONSTRAINTS.get(field)
    if isinstance(constraint, tuple):
        min_val, max_val = constraint
        try:
            ok = min_val <= value <= max_val
        except TypeError:
            ok = False
        if not ok:
            raise ValidationError(f"{field} must be between {min_val} and {max_val}")
    elif isinstance(constraint, list):
        if value not in constraint:
            raise ValidationError(f"{field} must be one of {constraint}")
    return value


class PreferencesMixin:
    """Mixin for preferences operations. Composed into UserDatabase."""

    def get_preferences(self) -> Optional[UserPreferences]:
        """Get user preferences, create defaults if not exists"""
        row = self.fetchone(
            "SELECT * FROM user_preferences WHERE user_id = ?",
            (self.user_id,)
        )

        if not row:
            # Create default preferences
            return self.create_default_preferences()

        return UserPreferences.from_db_row(row)

    def create_default_preferences(self) -> UserPreferences:
        """Create default user preferences"""
        try:
            with self.transaction():
                # The column DEFAULTs are m001's and cannot change without
                # rebuilding the table, so a default that moved since is
                # stated here (#504).
                self.execute("""
                    INSERT INTO user_preferences
                        (user_id, analytics_detail_level, manual_break_control)
                    VALUES (?, ?, ?)
                """, (self.user_id, UserPreferences.analytics_detail_level,
                      UserPreferences.manual_break_control))

                if self.error_logger:
                    self.error_logger.debug(
                        f"Created default preferences for user {self.username}",
                        category=ErrorCategory.DATABASE
                    )

            return self.get_preferences()

        except DatabaseIntegrityError as e:
            # Preferences already exist
            return self.get_preferences()

    def update_preferences(self, **kwargs) -> UserPreferences:
        """
        Update user preferences.

        Args:
            **kwargs: Preference fields to update

        Returns:
            Updated UserPreferences object
        """
        # Ensure preferences exist
        prefs = self.get_preferences()

        # Build update query
        updates = []
        params = []

        validated_fields = PREFERENCE_CONSTRAINTS

        for field, value in kwargs.items():
            if field in DEVICE_LOCAL_SETTING_FIELDS:
                # Loud, not silent. The column may still exist on this
                # table (m021 does not drop it), so writing it would
                # succeed and then be ignored forever by the code that
                # reads device_settings instead.
                raise ValidationError(
                    f"'{field}' is a device-local setting and does not travel "
                    f"with a profile — write it through "
                    f"update_device_settings() (or update_settings(), which "
                    f"routes each field to the right store)."
                )
            if field == 'weight_card_view':
                # #831 Wave 3: the card's own switch writes it.
                raise ValidationError(
                    "'weight_card_view' is set on the weight card "
                    "through set_weight_card_view()")
            if field == 'assistant_step_limit':
                # #1095: Settings, Assistant saves it through its own slot.
                raise ValidationError(
                    "'assistant_step_limit' is set in Settings, Assistant "
                    "through set_assistant_step_limit()")
            if field == 'assistant_repeat_stop':
                # #1095: Settings, Assistant saves it through its own slot.
                raise ValidationError(
                    "'assistant_repeat_stop' is set in Settings, Assistant "
                    "through set_assistant_repeat_stop()")
            if field in ('loop_question_cap', 'loop_pause_seconds'):
                # #1102: remembered from the run dialog through its own
                # writer, never from Settings' flat save.
                raise ValidationError(
                    f"'{field}' is remembered from a loop run "
                    f"through set_{field}()")
            if field == 'include_correct_by_view':
                # #831: written one view at a time, never as a whole map
                # from a flat save that might carry a stale copy.
                raise ValidationError(
                    "'include_correct_by_view' is set one view at a time "
                    "through set_include_correct_for_view()")
            # Validate if needed
            if field in validated_fields:
                check_preference_value(field, value)

            updates.append(f"{field} = ?")
            params.append(value)

        if not updates:
            return prefs

        # Add timestamp update
        updates.append("updated_at = CURRENT_TIMESTAMP")
        params.append(self.user_id)

        query = f"""
            UPDATE user_preferences
            SET {', '.join(updates)}
            WHERE user_id = ?
        """

        with self.transaction():
            self.execute(query, tuple(params))

        return self.get_preferences()

    def validate_preference_changes(self, changes) -> dict:
        """The preferences an assistant proposes to change, checked and
        normalised (#984 T3.5), or a ``ValidationError`` naming the first
        one refused and why.

        Called when the proposal is filed AND again when it is accepted,
        because :meth:`update_preferences` writes each keyword's NAME into
        its SQL: a key that is not a known column must never reach it.
        """
        import dataclasses
        import typing
        if not isinstance(changes, dict) or not changes:
            raise ValidationError("Name at least one setting to change")
        hints = typing.get_type_hints(UserPreferences)
        known = {f.name for f in dataclasses.fields(UserPreferences)}
        out = {}
        for field, value in changes.items():
            if not isinstance(field, str):
                raise ValidationError(f"{field!r} is not a setting")
            if field not in PREFERENCE_PROPOSABLE_FIELDS:
                if field in PREFERENCE_REFUSALS:
                    raise ValidationError(f"'{field}': {PREFERENCE_REFUSALS[field]}")
                if field in DEVICE_LOCAL_SETTING_FIELDS:
                    raise ValidationError(
                        f"'{field}' belongs to this computer, not to your profile, "
                        f"so an assistant cannot propose it")
                if any(word in field.lower() for word in _SECRET_WORDS):
                    raise ValidationError(f"'{field}' is not a setting an assistant can propose")
                if field in known:
                    raise ValidationError(f"'{field}' is not a setting an assistant can propose")
                raise ValidationError(f"WIMI has no setting called '{field}'")
            hint = hints.get(field)
            args = [a for a in typing.get_args(hint) if a is not type(None)]
            base = args[0] if args else hint
            nullable = type(None) in typing.get_args(hint)
            if value is None:
                if not nullable:
                    raise ValidationError(f"'{field}' cannot be empty")
            elif base is bool:
                if not isinstance(value, bool):
                    raise ValidationError(f"'{field}' is on or off (true or false)")
            elif base is int:
                if isinstance(value, bool) or not isinstance(value, int):
                    raise ValidationError(f"'{field}' must be a whole number")
            elif base is float:
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    raise ValidationError(f"'{field}' must be a number")
                value = float(value)
            elif base is str:
                if not isinstance(value, str):
                    raise ValidationError(f"'{field}' must be text")
                value = value.strip()
                if len(value) > 200:
                    raise ValidationError(f"'{field}' is at most 200 characters")
            if field.endswith('_color_hex') and value is not None and not _HEX.fullmatch(value):
                raise ValidationError(f"'{field}' is a color written #rrggbb")
            if field == 'pane_default_source_id' and value is not None:
                row = self.fetchone(
                    "SELECT id FROM question_sources WHERE id = ? AND user_id = ?"
                    " AND is_active = 1", (value, self.user_id))
                if row is None:
                    raise ValidationError(f"Question bank {value} is not one of this profile's banks")
            check_preference_value(field, value)
            choices = PREFERENCE_PROPOSAL_CHOICES.get(field)
            if choices is not None and value not in choices:
                raise ValidationError(f"'{field}' must be one of {choices}")
            out[field] = value
        return out

    # ------------------------------------------------------------------
    # First-run tour (#430, m031)
    #
    # Which tour steps this student has been shown, as ``page:anchor`` keys.
    # A list rather than a per-page flag because a step is shown only once
    # its target is on screen (owner, 2026-10-09). On a true first run the
    # dashboard can point at one of its five steps, and the rest wait for a
    # later visit. Deliberately not a ``UserPreferences`` field, so the
    # Settings page's bulk save can never rewrite it; these three methods
    # are the only readers and writers.
    # ------------------------------------------------------------------

    #: A key is ``page:anchor``, and both halves are short identifiers.
    TOUR_STEP_KEY_MAX = 200

    def get_tour_seen_steps(self) -> list:
        """The step keys this student has been shown, in the order shown."""
        import json
        self.get_preferences()  # ensures the row exists
        row = self.fetchone(
            "SELECT tour_seen_steps FROM user_preferences WHERE user_id = ?",
            (self.user_id,))
        try:
            keys = json.loads(row['tour_seen_steps'] or '[]') if row else []
        except (TypeError, ValueError):
            # A value no WIMI wrote (#593 refuses a foreign schema, not a
            # foreign value). Treated as "shown nothing", which costs the
            # student one replay rather than costing the tour.
            return []
        return [k for k in keys if isinstance(k, str)]

    def mark_tour_steps_seen(self, keys) -> list:
        """Record steps as shown, keeping order and refusing duplicates."""
        import json
        clean = []
        for key in keys or []:
            if not isinstance(key, str) or ':' not in key \
                    or len(key) > self.TOUR_STEP_KEY_MAX:
                raise ValidationError(
                    f"A tour step key is 'page:anchor', got {key!r}")
            clean.append(key)
        seen = self.get_tour_seen_steps()
        merged = seen + [k for k in dict.fromkeys(clean) if k not in seen]
        with self.transaction():
            self.execute(
                "UPDATE user_preferences SET tour_seen_steps = ? "
                "WHERE user_id = ?", (json.dumps(merged), self.user_id))
        return merged

    # ------------------------------------------------------------------
    # #831: each mistake view's *Include correct answers* switch, remembered
    # per view in ``user_preferences.include_correct_by_view`` (m048), a
    # JSON object of view key -> boolean. Off the ``UserPreferences``
    # dataclass like ``tour_seen_steps``, so a Settings save cannot rewrite
    # it; these two methods are its only reader and writer. User-level, not
    # device-local: a view choice names no machine (#126).
    # ------------------------------------------------------------------

    #: The views that carry the switch (#831 Wave 1's inventory, as the
    #: owner settled it: the deep dive has one switch for the whole page, and
    #: the overview stat grid follows ``analytics.by_subject``).
    INCLUDE_CORRECT_VIEWS = frozenset({
        'analytics.by_subject', 'analytics.by_mistake_type',
        'analytics.difficulty_distribution', 'analytics.difficulty_time',
        'analytics.source_comparison', 'analytics.weight',
        'analytics.dimension_summary', 'analytics.cross_dimension',
        'analytics.recommendations', 'analytics.patterns',
        'dashboard.preview', 'deep_dive', 'entry_detail.related_topics',
    })

    def get_include_correct_by_view(self) -> dict:
        """Each view's switch, ``{view_key: bool}``; a view not in it is off.

        A value no WIMI wrote reads as ``{}`` (every switch off), as
        :meth:`get_tour_seen_steps` reads a bad list: #593 refuses a foreign
        schema, not a foreign value. Unknown keys and non-boolean values are
        dropped.
        """
        import json
        self.get_preferences()  # ensures the row exists
        row = self.fetchone(
            "SELECT include_correct_by_view FROM user_preferences WHERE user_id = ?",
            (self.user_id,))
        try:
            stored = json.loads(row['include_correct_by_view'] or '{}') if row else {}
        except (TypeError, ValueError):
            return {}
        if not isinstance(stored, dict):
            return {}
        return {k: v for k, v in stored.items()
                if k in self.INCLUDE_CORRECT_VIEWS and isinstance(v, bool)}

    def set_include_correct_for_view(self, view_key, on) -> dict:
        """Remember one view's switch; returns the whole map."""
        if view_key not in self.INCLUDE_CORRECT_VIEWS:
            raise ValidationError(f"There is no view {view_key!r} with that switch")
        if not isinstance(on, bool):
            raise ValidationError(
                f"The Include correct answers switch is on or off, not {on!r}")
        stored = self._include_correct_store()
        stored[view_key] = on
        self._write_include_correct_store(stored)
        return self.get_include_correct_by_view()

    # The entry browser's Result filter (#831 Wave 2, owner: defaults to
    # Mistakes and is remembered). It has three values, not a switch's two,
    # so it is one string key in the same store, beside the switches and
    # read by neither of their methods.
    ENTRY_BROWSER_RESULT_KEY = 'entry_browser.result'
    ENTRY_BROWSER_RESULTS = ('mistakes', 'all', 'correct')

    def _include_correct_store(self) -> dict:
        """The stored object as it is, every key kept; ``{}`` when unreadable."""
        import json
        self.get_preferences()  # ensures the row exists
        row = self.fetchone(
            "SELECT include_correct_by_view FROM user_preferences WHERE user_id = ?",
            (self.user_id,))
        try:
            stored = json.loads(row['include_correct_by_view'] or '{}') if row else {}
        except (TypeError, ValueError):
            return {}
        return stored if isinstance(stored, dict) else {}

    def _write_include_correct_store(self, stored: dict) -> None:
        import json
        keep = {k: v for k, v in stored.items()
                if (k in self.INCLUDE_CORRECT_VIEWS and isinstance(v, bool))
                or (k == self.ENTRY_BROWSER_RESULT_KEY and v in self.ENTRY_BROWSER_RESULTS)}
        with self.transaction():
            self.execute(
                "UPDATE user_preferences SET include_correct_by_view = ? "
                "WHERE user_id = ?", (json.dumps(keep, sort_keys=True), self.user_id))

    def get_entry_browser_result(self) -> str:
        """``'mistakes'`` (the default), ``'all'`` or ``'correct'``."""
        value = self._include_correct_store().get(self.ENTRY_BROWSER_RESULT_KEY)
        return value if value in self.ENTRY_BROWSER_RESULTS else 'mistakes'

    def set_entry_browser_result(self, value) -> str:
        if value not in self.ENTRY_BROWSER_RESULTS:
            raise ValidationError(
                "The Result filter is mistakes, all or correct, not " + repr(value))
        stored = self._include_correct_store()
        stored[self.ENTRY_BROWSER_RESULT_KEY] = value
        self._write_include_correct_store(stored)
        return value

    # ------------------------------------------------------------------
    # #831 Wave 3: which view the weight card opens on, in
    # ``user_preferences.weight_card_view`` (m049). NULL is "not chosen", and
    # the card then follows the owner's rule (By mistakes until a new session
    # exists on the exam, Points lost after). Off the dataclass like
    # ``include_correct_by_view``; these two methods are its reader and writer.
    # ------------------------------------------------------------------

    WEIGHT_CARD_VIEWS = ('points_lost', 'by_mistakes')

    def get_weight_card_view(self):
        """The remembered view, or None when the student has not chosen.
        A value no WIMI wrote reads as None, as a bad switch map reads as {}."""
        self.get_preferences()  # ensures the row exists
        row = self.fetchone(
            "SELECT weight_card_view FROM user_preferences WHERE user_id = ?",
            (self.user_id,))
        value = row['weight_card_view'] if row else None
        return value if value in self.WEIGHT_CARD_VIEWS else None

    def set_weight_card_view(self, view):
        """Remember the weight card's view; returns it."""
        if view not in self.WEIGHT_CARD_VIEWS:
            raise ValidationError(
                f"The weight card shows 'points_lost' or 'by_mistakes', not {view!r}")
        self.get_preferences()
        with self.transaction():
            self.execute(
                "UPDATE user_preferences SET weight_card_view = ? WHERE user_id = ?",
                (view, self.user_id))
        return view

    # ------------------------------------------------------------------
    # #1095: how many steps (model replies) WIMI may take in one turn
    # before it stops and offers Continue, in
    # ``user_preferences.assistant_step_limit`` (m055). NULL means the
    # default. Off the dataclass like ``weight_card_view``; these two
    # methods are its reader and writer. The owner's range and default are
    # #1095 comment 14725: "5 to 500, 50 as default".
    # ------------------------------------------------------------------

    ASSISTANT_STEP_LIMIT_DEFAULT = 50
    ASSISTANT_STEP_LIMIT_RANGE = (5, 500)

    @classmethod
    def check_assistant_step_limit(cls, value) -> int:
        """``value`` as a step limit, or a ``ValidationError`` saying why
        not. Never clamped: a number outside the range is refused."""
        low, high = cls.ASSISTANT_STEP_LIMIT_RANGE
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValidationError(
                f"The number of steps must be a whole number from {low} to {high}.")
        if not low <= value <= high:
            raise ValidationError(
                f"The number of steps must be from {low} to {high}, not {value}.")
        return value

    def get_assistant_step_limit(self) -> int:
        """The limit the student chose, or the default. A stored value no
        WIMI wrote (outside the range, or not a whole number) reads as the
        default, as a bad switch map reads as {}."""
        self.get_preferences()  # ensures the row exists
        row = self.fetchone(
            "SELECT assistant_step_limit FROM user_preferences WHERE user_id = ?",
            (self.user_id,))
        value = row['assistant_step_limit'] if row else None
        try:
            return self.check_assistant_step_limit(value)
        except ValidationError:
            return self.ASSISTANT_STEP_LIMIT_DEFAULT

    def set_assistant_step_limit(self, value) -> int:
        """Remember the step limit; ``None`` goes back to the default.
        Returns the limit now in force."""
        if value is not None:
            value = self.check_assistant_step_limit(value)
        self.get_preferences()
        with self.transaction():
            self.execute(
                "UPDATE user_preferences SET assistant_step_limit = ? WHERE user_id = ?",
                (value, self.user_id))
        return self.get_assistant_step_limit()

    # #1095 scope addition: when the repetition guard ends a turn, in
    # ``user_preferences.assistant_repeat_stop`` (m055). NULL is the default
    # (5, ``app.assistant.guard.STOP_AT``), 0 is never, otherwise a whole
    # number of 2 or more with no upper limit. Owner, 2026-11-22: "Stop at N
    # (whatever number user wants) or have no stop at all".

    ASSISTANT_REPEAT_STOP_DEFAULT = 5
    ASSISTANT_REPEAT_STOP_NEVER = 0
    ASSISTANT_REPEAT_STOP_MIN = 2

    @classmethod
    def check_assistant_repeat_stop(cls, value) -> int:
        """``value`` as a repeat stop (0 for never), or a ``ValidationError``."""
        low = cls.ASSISTANT_REPEAT_STOP_MIN
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValidationError(
                f"The number of repeats must be a whole number of {low} or more.")
        if value != cls.ASSISTANT_REPEAT_STOP_NEVER and value < low:
            raise ValidationError(
                f"The number of repeats must be {low} or more, not {value}. "
                "To never stop for repeated steps, check Never stop for repeated steps.")
        return value

    def get_assistant_repeat_stop(self) -> int:
        """The stop the student chose (0 for never), or the default. A
        stored value no WIMI wrote reads as the default."""
        self.get_preferences()
        row = self.fetchone(
            "SELECT assistant_repeat_stop FROM user_preferences WHERE user_id = ?",
            (self.user_id,))
        value = row['assistant_repeat_stop'] if row else None
        try:
            return self.check_assistant_repeat_stop(value)
        except ValidationError:
            return self.ASSISTANT_REPEAT_STOP_DEFAULT

    def set_assistant_repeat_stop(self, value) -> int:
        """Remember the repeat stop (0 for never); ``None`` goes back to the
        default. Returns the stop now in force."""
        if value is not None:
            value = self.check_assistant_repeat_stop(value)
        self.get_preferences()
        with self.transaction():
            self.execute(
                "UPDATE user_preferences SET assistant_repeat_stop = ? WHERE user_id = ?",
                (value, self.user_id))
        return self.get_assistant_repeat_stop()

    # ------------------------------------------------------------------
    # #1102 decision 5: a loop run's question cap and the pause between
    # pages, remembered between runs in ``user_preferences.loop_question_cap``
    # and ``loop_pause_seconds`` (m059). NULL means the default. Off the
    # dataclass like ``assistant_step_limit`` (m055), so Settings' flat save
    # cannot write them; the run dialog remembers what a run started with.
    # Owner, #1102 comment 15264: "40 questions and a 3 s pause, remembered
    # between runs". Ranges from the approved plan.
    # ------------------------------------------------------------------

    LOOP_QUESTION_CAP_DEFAULT = 40
    LOOP_QUESTION_CAP_RANGE = (1, 200)
    LOOP_PAUSE_SECONDS_DEFAULT = 3
    LOOP_PAUSE_SECONDS_RANGE = (1, 30)

    @classmethod
    def check_loop_question_cap(cls, value) -> int:
        """``value`` as a run's question cap, or a ``ValidationError``.
        Never clamped: a number outside the range is refused."""
        low, high = cls.LOOP_QUESTION_CAP_RANGE
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValidationError(
                f"The number of questions must be a whole number from {low} to {high}.")
        if not low <= value <= high:
            raise ValidationError(
                f"The number of questions must be from {low} to {high}, not {value}.")
        return value

    @classmethod
    def check_loop_pause_seconds(cls, value) -> int:
        """``value`` as a run's pause between pages in seconds, or a
        ``ValidationError``. Never clamped."""
        low, high = cls.LOOP_PAUSE_SECONDS_RANGE
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValidationError(
                f"The pause must be a whole number of seconds from {low} to {high}.")
        if not low <= value <= high:
            raise ValidationError(
                f"The pause must be from {low} to {high} seconds, not {value}.")
        return value

    def get_loop_question_cap(self) -> int:
        """The cap the last run started with, or the default. A stored value
        no WIMI wrote reads as the default."""
        self.get_preferences()
        row = self.fetchone(
            "SELECT loop_question_cap FROM user_preferences WHERE user_id = ?",
            (self.user_id,))
        value = row['loop_question_cap'] if row else None
        try:
            return self.check_loop_question_cap(value)
        except ValidationError:
            return self.LOOP_QUESTION_CAP_DEFAULT

    def set_loop_question_cap(self, value) -> int:
        """Remember the question cap; ``None`` goes back to the default.
        Returns the cap now in force."""
        if value is not None:
            value = self.check_loop_question_cap(value)
        self.get_preferences()
        with self.transaction():
            self.execute(
                "UPDATE user_preferences SET loop_question_cap = ? WHERE user_id = ?",
                (value, self.user_id))
        return self.get_loop_question_cap()

    def get_loop_pause_seconds(self) -> int:
        """The pause the last run started with, or the default. A stored
        value no WIMI wrote reads as the default."""
        self.get_preferences()
        row = self.fetchone(
            "SELECT loop_pause_seconds FROM user_preferences WHERE user_id = ?",
            (self.user_id,))
        value = row['loop_pause_seconds'] if row else None
        try:
            return self.check_loop_pause_seconds(value)
        except ValidationError:
            return self.LOOP_PAUSE_SECONDS_DEFAULT

    def set_loop_pause_seconds(self, value) -> int:
        """Remember the pause; ``None`` goes back to the default. Returns
        the pause now in force."""
        if value is not None:
            value = self.check_loop_pause_seconds(value)
        self.get_preferences()
        with self.transaction():
            self.execute(
                "UPDATE user_preferences SET loop_pause_seconds = ? WHERE user_id = ?",
                (value, self.user_id))
        return self.get_loop_pause_seconds()

    def reset_tour_seen_steps(self) -> None:
        """Replay: forget every step shown, so each shows again when it can."""
        self.get_preferences()
        with self.transaction():
            self.execute(
                "UPDATE user_preferences SET tour_seen_steps = '[]' "
                "WHERE user_id = ?", (self.user_id,))
