"""Developer tools: a checkout and a test build only (#984 answer 10).

``build_server`` registers these only when ``ctx.dev_tools`` is true,
which is ``app.cli.test_mode_allowed()``: never in a release build.
"""
from __future__ import annotations

from pathlib import Path

from mcp_tools._common import call


def register(mcp, ctx) -> None:
    @mcp.tool()
    def verify_mixin_decomposition() -> str:
        """Verify that all mixin methods are accessible on UserDatabase.

        Tests that the class composition is working by checking key methods
        from each domain mixin exist and are callable.
        """
        def read(db):
            # #790: a hand-kept map here drifted to eight mixins short. The list is
            # now DERIVED from the composed class, so it cannot drift, and each mixin
            # reports every public method it contributes. The sample-method checks
            # that used to live here are kept for the mixins they named, as a
            # second, independent assertion that composition still exposes them.
            from database.user_db import UserDatabase
            import inspect
            checks = {}
            for base in UserDatabase.__bases__:
                if base.__name__ == "BaseDatabase":
                    continue
                public = sorted(
                    name for name, member in vars(base).items()
                    if callable(member) and not name.startswith("_")
                )
                checks[base.__name__] = public
            samples = {
                "SharedHelpersMixin": ["_build_subject_path", "_entry_to_dict", "_subject_with_dimension", "_get_descendant_node_ids"],
                "SchemaMigrationMixin": ["_ensure_phase2_schema", "_ensure_phase4_schema", "_ensure_phase7_schema"],
                "PreferencesMixin": ["get_preferences", "update_preferences"],
                "ExamContextMixin": ["create_exam_context", "get_exam_analytics_config"],
                "HierarchyMixin": ["create_subject_node", "get_subject_hierarchy", "set_explicit_edge_weight"],
                "TagsMixin": ["create_tag", "get_tag_hierarchy", "seed_default_tags"],
                "SessionsMixin": ["create_review_session", "get_review_sessions"],
                "TimerMixin": ["create_timer_round", "pause_round_timer"],
                "SourcesMixin": ["create_question_source", "get_question_sources"],
                "EntriesMixin": ["create_question_entry", "get_entries_paginated", "search_subjects"],
                "MediaMixin": ["add_entry_media", "search_media"],
                "NotesMixin": ["add_entry_note", "update_entry_note"],
                "AnalyticsMixin": ["get_analytics_overview", "get_subject_analytics", "get_study_streak"],
                "AdvancedAnalyticsMixin": ["get_subject_deep_dive", "get_source_comparison"],
                "GoalsMixin": ["get_user_goals", "set_weekly_goal"],
                "DimensionsMixin": ["create_dimension", "exam_uses_dimensions", "get_cross_dimension_performance"],
                "AliasesMixin": ["create_subject_alias", "check_alias_conflicts"],
                "ImportExportMixin": ["get_saved_delimiters", "get_import_mapping_profiles"],
                "CalendarMixin": ["create_planned_session", "get_calendar_range"],
            }
            for mixin_name, methods in samples.items():
                checks.setdefault(mixin_name, [])
                checks[mixin_name] = sorted(set(checks[mixin_name]) | set(methods))

            results = {}
            all_ok = True
            for mixin_name, methods in checks.items():
                mixin_ok = True
                missing = []
                for method_name in methods:
                    if not hasattr(db, method_name) or not callable(getattr(db, method_name)):
                        missing.append(method_name)
                        mixin_ok = False
                        all_ok = False
                results[mixin_name] = {"ok": mixin_ok, "missing": missing} if not mixin_ok else "OK"

            return {
                "all_ok": all_ok,
                "user": db.username,
                "mixins": results,
            }
        return call(ctx, read)

    @mcp.tool()
    def get_database_stats() -> str:
        """Table row counts and the database file's size."""
        def read(db):
            stats = {}
            for t in db.fetchall(
                    "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"):
                name = t['name']
                try:
                    row = db.fetchone(f"SELECT COUNT(*) as cnt FROM [{name}]")
                    stats[name] = row['cnt'] if row else 0
                except Exception:
                    stats[name] = "error"
            db_path = Path(db.db_path)
            return {
                "user": db.username,
                "file_size_bytes": db_path.stat().st_size if db_path.exists() else None,
                "tables": stats,
            }
        return call(ctx, read)
