"""Test-only proposal operations (#984 Wave 1).

Wave 1 ships the proposal store with no operation a student can create.
These exist so the store, the review page and undo can be exercised end to
end. They are registered only by tests and by a process started with
``--test-mode`` (which ``app.cli`` refuses in a release build, #144), so a
student's WIMI never offers them.

Each one applies through an existing public mixin method, as a real
operation must:

* ``test.create_source`` -- ``create_question_source``; undone by
  ``delete_question_source``.
* ``test.set_source_url`` -- ``update_question_source``; undone by setting
  the old URL back.
* ``test.archive_subject`` -- ``delete_subject_subtree``; undone by
  ``restore_subject_delete_batch`` (#37), so an undo of an archive goes
  through restore and nothing else.
* ``test.fail`` -- raises inside apply, to prove a failure part-way through
  an accept leaves nothing half-applied.
"""
from __future__ import annotations

from . import proposal_ops
from .exceptions import ValidationError
from .proposal_ops import Op, digest

__all__ = ["TEST_OPERATIONS", "register_test_ops", "unregister_test_ops"]


def _text(payload, key, label, *, required=True, limit=200):
    value = payload.get(key)
    if value is None and not required:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ValidationError(f"{label} is required.")
    value = value.strip()
    if len(value) > limit:
        raise ValidationError(f"{label} is longer than {limit} characters.")
    return value


def _url(payload):
    url = payload.get("url")
    if url in (None, ""):
        return None
    if not isinstance(url, str) or not url.lower().startswith(("http://", "https://")):
        raise ValidationError("The address must start with http:// or https://.")
    return url


def _source_row(db, source_id):
    return db.fetchone(
        "SELECT id, source_name, url, is_active FROM question_sources"
        " WHERE id = ? AND user_id = ?", (source_id, db.user_id))


# -- test.create_source -------------------------------------------------------

def _create_validate(db, payload):
    return {"name": _text(payload, "name", "A name"), "url": _url(payload)}


def _create_describe(db, payload):
    return {
        "sentence": f"Add a question bank called {payload['name']}.",
        "fields": [
            {"key": "name", "label": "Name", "value": payload["name"],
             "kind": "text", "editable": True},
            {"key": "url", "label": "Address", "value": payload.get("url"),
             "kind": "text", "editable": True},
        ],
    }


def _create_fingerprint(db, payload):
    row = db.fetchone(
        "SELECT COUNT(*) AS n FROM question_sources WHERE user_id = ?"
        " AND source_name = ? AND is_active = 1", (db.user_id, payload["name"]))
    return digest("create_source", payload["name"], row["n"])


def _create_apply(db, payload, _dependency):
    source = db.create_question_source(payload["name"], url=payload.get("url"))
    return {"source_id": source.id}


def _source_state(db, payload, result):
    row = _source_row(db, result["source_id"])
    return digest("source", dict(row) if row else None)


def _create_inverse(db, _before, result):
    db.delete_question_source(result["source_id"])


# -- test.set_source_url ------------------------------------------------------

def _seturl_validate(db, payload):
    try:
        source_id = int(payload.get("source_id"))
    except (TypeError, ValueError):
        raise ValidationError("source_id must be a question bank's id.") from None
    if _source_row(db, source_id) is None:
        raise ValidationError(f"There is no question bank {source_id}.")
    url = _url(payload)
    if url is None:
        raise ValidationError("An address is required.")
    return {"source_id": source_id, "url": url}


def _seturl_describe(db, payload):
    row = _source_row(db, payload["source_id"])
    return {
        "sentence": f"Change the address of {row['source_name']}.",
        "fields": [
            {"key": "current", "label": "Address now", "value": row["url"],
             "kind": "text", "editable": False},
            {"key": "url", "label": "New address", "value": payload["url"],
             "kind": "text", "editable": True},
        ],
    }


def _seturl_fingerprint(db, payload):
    row = _source_row(db, payload["source_id"])
    return digest("source", dict(row) if row else None)


def _seturl_capture(db, payload):
    row = _source_row(db, payload["source_id"])
    return {"url": row["url"]}


def _seturl_apply(db, payload, _dependency):
    db.update_question_source(payload["source_id"], url=payload["url"])
    return {"source_id": payload["source_id"]}


def _seturl_inverse(db, before, result):
    db.update_question_source(result["source_id"], url=before["url"])


# -- test.archive_subject -----------------------------------------------------

def _subject(db, node_id):
    return db.fetchone(
        "SELECT id, name, status, deleted_batch_id FROM subject_nodes"
        " WHERE id = ?", (node_id,))


def _archive_validate(db, payload):
    try:
        node_id = int(payload.get("node_id"))
    except (TypeError, ValueError):
        raise ValidationError("node_id must be a subject's id.") from None
    row = _subject(db, node_id)
    if row is None or row["status"] != "active":
        raise ValidationError(f"There is no active subject {node_id}.")
    return {"node_id": node_id}


def _archive_describe(db, payload):
    row = _subject(db, payload["node_id"])
    return {"sentence": f"Archive the subject {row['name']}.", "fields": [
        {"key": "name", "label": "Subject", "value": row["name"],
         "kind": "text", "editable": False}]}


def _archive_fingerprint(db, payload):
    row = _subject(db, payload["node_id"])
    return digest("subject", dict(row) if row else None)


def _archive_apply(db, payload, _dependency):
    result = db.delete_subject_subtree(payload["node_id"])
    return {"batch_id": result["batch_id"],
            "archived": [a["id"] for a in result["archived"]]}


def _archive_state(db, payload, result):
    rows = [dict(_subject(db, i) or {}) for i in result["archived"]]
    return digest("archived", rows)


def _archive_inverse(db, _before, result):
    db.restore_subject_delete_batch(result["batch_id"])


# -- test.fail ----------------------------------------------------------------

def _fail_apply(db, payload, _dependency):
    raise RuntimeError("This test operation fails on purpose.")


TEST_OPERATIONS = (
    Op(name="test.create_source", target_kind="question_source",
       title="New question bank", validate=_create_validate,
       describe=_create_describe, fingerprint=_create_fingerprint,
       capture=lambda db, p: None, apply=_create_apply,
       applied_state=_source_state, inverse=_create_inverse, test_only=True,
       marks=lambda db, p, r: [("question_source", r["source_id"], None)]),
    Op(name="test.set_source_url", target_kind="question_source",
       title="Question bank address", validate=_seturl_validate,
       describe=_seturl_describe, fingerprint=_seturl_fingerprint,
       capture=_seturl_capture, apply=_seturl_apply,
       applied_state=_source_state, inverse=_seturl_inverse,
       target_key="source_id", test_only=True,
       marks=lambda db, p, r: [("question_source", r["source_id"], "url")]),
    Op(name="test.archive_subject", target_kind="subject",
       title="Archive a subject", validate=_archive_validate,
       describe=_archive_describe, fingerprint=_archive_fingerprint,
       capture=lambda db, p: None, apply=_archive_apply,
       applied_state=_archive_state, inverse=_archive_inverse,
       target_key="node_id", test_only=True,
       marks=lambda db, p, r: [("subject", p["node_id"], None)], asks_first=True),
    Op(name="test.fail", target_kind="nothing", title="Fails on purpose",
       validate=lambda db, p: dict(p),
       describe=lambda db, p: {"sentence": "Fail on purpose.", "fields": []},
       fingerprint=lambda db, p: digest("fail"), capture=lambda db, p: None,
       apply=_fail_apply, applied_state=lambda db, p, r: digest("fail"),
       inverse=lambda db, b, r: None, test_only=True,
       marks=lambda db, p, r: []),
)


def register_test_ops() -> None:
    for op in TEST_OPERATIONS:
        proposal_ops.register(op)


def unregister_test_ops() -> None:
    for op in TEST_OPERATIONS:
        proposal_ops.unregister(op.name)
