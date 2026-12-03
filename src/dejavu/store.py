"""Public operations for the append-only memory store."""

from __future__ import annotations

import fnmatch
import json
from pathlib import Path

from . import _mutations
from ._persistence import (
    IMMUTABLE_KINDS, ValidationError, _ID_RE, _current_view, _immutable_update_error,
    _iter_store_files, _read_all_records, validate_record,
)
from ._references import suspect_records
from ._retrieval import DEFAULT_TOPK_MIN_SCORE, _created_at_sort_key, injection_text, topk as _topk
from .config import load_config
from .locale import messages

__all__ = [
    "ValidationError", "add", "get", "history", "injection_text", "list_records", "query",
    "set_state", "supersede", "suspect", "topk", "unset_state", "validate", "validate_record",
]


def _resolve_dir(store_dir):
    return Path(store_dir).expanduser() if store_dir is not None else load_config().store_dir


def add(kind: str, statement: str, *, store_dir=None, record_id=None, **fields) -> dict:
    """Append a knowledge record. Use set_state for keyed state."""
    return _mutations.add_record(_resolve_dir(store_dir), dict(fields, kind=kind, statement=statement), record_id)


def supersede(old_id: str, statement=None, *, store_dir=None, record_id=None, **fields) -> dict:
    """Replace a record, inheriting omitted fields."""
    return _mutations.supersede_record(_resolve_dir(store_dir), old_id, dict(fields, statement=statement), record_id)


def set_state(key: str, statement: str, *, store_dir=None, **options) -> dict:
    """Set or reopen a state key, keeping its deterministic ID."""
    return _mutations.set_state(_resolve_dir(store_dir), key, statement, **options)


def unset_state(key: str, *, reason: str, store_dir=None, if_statement_sha256=None) -> dict:
    """Deprecate an active state key."""
    return _mutations.unset_state(_resolve_dir(store_dir), key, reason=reason,
                                  if_statement_sha256=if_statement_sha256)


def _lookup_id(key):
    return key if _ID_RE.fullmatch(key) else _mutations._state_id(key)


def _get(key, view):
    record = view.get(_lookup_id(key))
    if record is None:
        return {"ok": False, "error": messages()["not_found"].format(key=key)}
    result = {"ok": True, "record": record}
    if record["status"] != "active":
        reason = record.get("closed_reason") or record.get("rationale") or ""
        warning = f"record is {record['status']}: {reason}"
        successor = next((row for row in view.values() if row.get("supersedes") == record["id"]), None)
        if successor:
            warning += f"; superseded by {successor['id']}"
        result["warning"] = warning
    return result


def get(key: str, *, store_dir=None) -> dict:
    """Read the latest row for a state key or record ID."""
    return _get(key, _current_view(_resolve_dir(store_dir)))


def history(key: str, *, store_dir=None) -> dict:
    """Read all rows for a state key or record ID in append order."""
    record_id = _lookup_id(key)
    return {"ok": True, "records": [record for _, _, record in _read_all_records(_resolve_dir(store_dir))
                                     if record["id"] == record_id]}


def list_records(*, store_dir=None, kind=None, include_deprecated=False) -> dict:
    """List the latest version of each record in creation order."""
    records = [dict(row, gist=row.get("gist")) for row in _current_view(_resolve_dir(store_dir)).values()
               if (kind is None or row["kind"] == kind) and (include_deprecated or row["status"] == "active")]
    keys = {key for row in records for key in row}
    for row in records:
        for key in sorted(keys):
            row.setdefault(key, None)
    return {"ok": True, "records": sorted(records, key=_created_at_sort_key)}


def query(text: str, *, store_dir=None, path: str | None = None) -> dict:
    """Find active rows by substring or matching path pattern."""
    needle = text.lower()
    records = []
    for record in _current_view(_resolve_dir(store_dir)).values():
        if record["status"] != "active":
            continue
        haystack = " ".join(record.get(key) or "" for key in ("key", "statement", "rationale")).lower()
        patterns = (record.get("applies_to") or {}).get("paths", [])
        if needle in haystack or (path and any(fnmatch.fnmatch(path, pattern) for pattern in patterns)):
            records.append(record)
    return {"ok": True, "records": sorted(records, key=_created_at_sort_key)}


def topk(text: str, *, store_dir=None, k=3, min_score=DEFAULT_TOPK_MIN_SCORE, exclude_kinds=()):
    """Return (score, record) pairs ranked by lexical relevance."""
    return _topk(_resolve_dir(store_dir), text, k=k, min_score=min_score, exclude_kinds=exclude_kinds)


def suspect(*, store_dir=None, root=None) -> dict:
    """List active records with unresolved local references."""
    return {"ok": True, "records": suspect_records(_resolve_dir(store_dir), Path(root) if root is not None else None)}


def validate(store_dir: Path | None = None) -> dict[str, Any]:
    store_dir = _resolve_dir(store_dir)
    errors: list[dict] = []
    latest: dict[str, dict] = {}
    locations: dict[str, tuple[Path, int]] = {}
    for path in _iter_store_files(store_dir):
        with open(path, "r", encoding="utf-8") as fh:
            for lineno, raw in enumerate(fh, start=1):
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    record = json.loads(raw)
                    validate_record(record)
                    previous = latest.get(record["id"])
                    if previous is not None and record["kind"] in IMMUTABLE_KINDS and _immutable_update_error(previous, record):
                        raise ValidationError(f"immutable record id reused with different content: {record['id']}")
                    latest[record["id"]] = record
                    locations[record["id"]] = (path, lineno)
                except (json.JSONDecodeError, ValidationError) as exc:
                    errors.append({"file": str(path), "line": lineno, "error": str(exc)})
    for record in latest.values():
        predecessor = latest.get(record.get("supersedes"))
        if (record["status"] == "active" and predecessor is not None
                and predecessor["status"] == "active"):
            path, lineno = locations[record["id"]]
            errors.append({"file": str(path), "line": lineno,
                           "error": f"both active: {predecessor['id']} superseded by {record['id']}"})
    return {"ok": not errors, "errors": errors}
