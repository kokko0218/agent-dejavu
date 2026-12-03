"""Record mutations and state transitions."""

from __future__ import annotations

import argparse
import hashlib
import re
import secrets
import sys
from datetime import date, datetime, timezone
from hashlib import sha256
from pathlib import Path
from typing import Any

from ._persistence import (
    KINDS, ValidationError, _STATE_KEY_RE, _append_records, _current_view,
    _find_record, check_duplicate, close_reason_error,
)
from .config import workspace_today


def _today():
    return workspace_today().isoformat()


def _now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _state_input_error(args):
    if not isinstance(args.key, str) or not _STATE_KEY_RE.fullmatch(args.key):
        return "key must match ^[a-z0-9][a-z0-9_.-]{0,79}$"
    if not isinstance(args.value, str):
        return "statement must be a string"
    if len(args.value) > 140 and args.gist is None and not args.allow_long:
        return f"statement is {len(args.value)} chars (>140); pass --gist SUMMARY or --allow-long REASON"
    return None


_PENDING_DUE_RE = re.compile(
    r"(?:\bdue(?::[ \t]*|[ \t]+)|\bactive-until-)(\d{4}-\d{2}-\d{2})(?=$|[\s:|;,)、。])",
    re.IGNORECASE,
)


def pending_due(text: str, today: date) -> date | None:
    """Return an explicitly marked deadline or a future yearless date."""
    match = _PENDING_DUE_RE.search(text)
    if match:
        try:
            return date.fromisoformat(match.group(1))
        except ValueError:
            return None
    if not re.fullmatch(r"\d{1,2}/\d{1,2}", text):
        return None
    try:
        month, day = map(int, text.split("/"))
        candidate = date(today.year, month, day)
    except ValueError:
        return None
    return candidate if candidate >= today else None


def _waiver_rationale(rationale: str | None, reason: str | None) -> str | None:
    if reason is None:
        return rationale
    return f"{rationale}\n\napplies_to_waiver: {reason}" if rationale else f"applies_to_waiver: {reason}"


def _applies_to_result(result: dict[str, Any], reason: str | None) -> dict[str, Any]:
    record = result["record"]
    applies_to = record.get("applies_to") or {}
    if (record["kind"] in ("fact", "gotcha", "procedure") and reason is None
            and not (applies_to.get("paths") or applies_to.get("commands"))):
        warning = "applies_to missing: add --path/--command or pass --no-applies-to with a reason"
        result["warnings"] = [warning]
        print(warning, file=sys.stderr)
    return result


def _writer_args(store_dir: Path, fields: dict[str, Any]) -> argparse.Namespace:
    """Library fields use the CLI's underscore-separated option names."""
    defaults = dict.fromkeys((
        "kind", "statement", "rationale", "no_applies_to", "source_task",
        "source_run", "source_url", "verified_at", "valid_until", "gist", "detail",
        "applies_when", "not_when", "refs",
    ))
    defaults.update(path=[], command=[],
                    clear_gist=False, clear_detail=False, clear_applies_to=False,
                    clear_applies_when=False, clear_not_when=False)
    defaults.update(fields)
    defaults["store_dir"] = store_dir
    return argparse.Namespace(**defaults)


def _check_preassigned(store: Path, record: dict, assigned: str | None) -> None:
    if assigned is None:
        return
    if not isinstance(assigned, str) or not re.fullmatch(r"MEM-" + re.escape(record["kind"]) + r"-[0-9a-f]{8}", assigned):
        raise ValidationError("invalid preassigned record id or kind mismatch")
    if _find_record(store, assigned) is not None:
        raise ValidationError("preassigned record id already exists")


def add_record(store_dir: Path, fields: dict[str, Any], record_id: str | None = None) -> dict[str, Any]:
    """Append knowledge with duplicate detection.

    Fields have the same names and semantics as CLI options (using underscores).
    record_id optionally reserves a caller-selected normal ID, checked under lock.
    """
    args = _writer_args(store_dir, fields)
    args.record_id = record_id
    try:
        return _add_record(args)
    except ValidationError as exc:
        if record_id is None:
            raise
        return {"ok": False, "error": str(exc)}


def _add_record(args: argparse.Namespace) -> dict[str, Any]:
    if not isinstance(args.kind, str) or args.kind not in KINDS:
        raise ValidationError("invalid kind")
    if args.kind == "state":
        return {"ok": False, "error": "state records must be written with 'set'"}
    rationale = _waiver_rationale(args.rationale, args.no_applies_to)
    store_dir = Path(args.store_dir)
    applies_to = None
    if args.path or args.command:
        applies_to = {}
        if args.path:
            applies_to["paths"] = list(args.path)
        if args.command:
            applies_to["commands"] = list(args.command)

    source = None
    if args.source_task or args.source_run or args.source_url:
        source = {}
        if args.source_task:
            source["task_id"] = args.source_task
        if args.source_run:
            source["run_id"] = args.source_run
        if args.source_url:
            source["url"] = args.source_url

    record = {
        "id": getattr(args, "record_id", None) or f"MEM-{args.kind}-{secrets.token_hex(4)}",
        "kind": args.kind,
        "statement": args.statement,
        "rationale": rationale,
        "applies_to": applies_to,
        "source": source,
        "verified_at": args.verified_at or _today(),
        "valid_until": args.valid_until,
        "supersedes": None,
        "status": "active",
        "created_at": _now_iso(),
    }
    record.update({field: getattr(args, field) for field in ("gist", "detail", "applies_when", "not_when")
                   if getattr(args, field) is not None})
    if args.refs is not None:
        record["refs"] = args.refs

    def precheck(store):
        _check_preassigned(store, record, record["id"])
        if not getattr(args, "allow_duplicate", False):
            check_duplicate(_current_view(store), record["kind"], record["statement"])

    _append_records(store_dir, [record], precheck)
    return _applies_to_result({"ok": True, "record": record}, args.no_applies_to)


def supersede_record(store_dir: Path, old_id: str, fields: dict[str, Any],
                     record_id: str | None = None) -> dict[str, Any]:
    """Replace a knowledge record and deprecate its predecessor."""
    args = _writer_args(store_dir, fields)
    args.old_id = old_id
    args.record_id = record_id
    try:
        old = _find_record(Path(store_dir), old_id)
        if old is not None:
            _check_preassigned(Path(store_dir), old, record_id)
        return _supersede_record(args)
    except ValidationError as exc:
        return {"ok": False, "error": str(exc)}


def statement_conflict(record, expected):
    if expected is None:
        return {}
    if record and record["status"] == "active" and sha256(record["statement"].encode()).hexdigest() == expected.lower():
        return {}
    return {"ok": False, "status": "conflict_skipped",
            "error": "precondition_failed", "detail": "statement_sha256"}


def _supersede_record(args: argparse.Namespace) -> dict[str, Any]:
    if getattr(args, "clear_valid_until", False) and args.valid_until is not None:
        return {"ok": False, "error": "--clear-valid-until cannot be combined with --valid-until"}
    if getattr(args, "clear_applies_when", False) and args.applies_when is not None:
        return {"ok": False, "error": "--clear-applies-when cannot be combined with --applies-when"}
    if getattr(args, "clear_not_when", False) and args.not_when is not None:
        return {"ok": False, "error": "--clear-not-when cannot be combined with --not-when"}
    clear_applies_to = getattr(args, "clear_applies_to", False)
    if clear_applies_to and (args.path or args.command):
        return {"ok": False, "error": "--clear-applies-to cannot be combined with --path or --command"}
    if clear_applies_to and not args.no_applies_to:
        return {"ok": False, "error": "--clear-applies-to requires --no-applies-to REASON"}
    store_dir = Path(args.store_dir)
    old = _find_record(store_dir, args.old_id)
    if old is None:
        return {"ok": False, "error": f"record not found: {args.old_id}"}
    if old["kind"] == "state":
        return {"ok": False, "error": "state records must be updated with 'set'"}
    rationale = args.rationale if args.rationale is not None else old.get("rationale")
    rationale = _waiver_rationale(rationale, args.no_applies_to)
    statement = args.statement if args.statement is not None else old["statement"]
    def inherited(field):
        value = getattr(args, field)
        return old.get(field) if value is None and not getattr(args, f"clear_{field}", False) else value

    gist, detail, applies_when, not_when = map(inherited, ("gist", "detail", "applies_when", "not_when"))
    applies_to = old.get("applies_to")
    if args.path or args.command:
        applies_to = dict(applies_to or {})
        if args.path:
            applies_to["paths"] = list(args.path)
        if args.command:
            applies_to["commands"] = list(args.command)

    new_record = {
        "id": getattr(args, "record_id", None) or f"MEM-{old['kind']}-{secrets.token_hex(4)}",
        "kind": old["kind"],
        "statement": statement,
        "rationale": rationale,
        "applies_to": applies_to,
        "source": old.get("source"),
        "verified_at": args.verified_at or _today(),
        "valid_until": (None if getattr(args, "clear_valid_until", False) else
                        args.valid_until if args.valid_until is not None else old.get("valid_until")),
        "supersedes": old["id"],
        "status": "active",
        "created_at": _now_iso(),
    }
    new_record.update({field: value for field, value in (
        ("gist", gist), ("detail", detail),
        ("applies_when", applies_when), ("not_when", not_when)
    ) if value is not None})
    source_updates = {
        field: value for field, value in (
            ("task_id", args.source_task), ("run_id", args.source_run), ("url", args.source_url),
        ) if value
    }
    if source_updates:
        new_record["source"] = dict(old.get("source") or {}, **source_updates)
    refs = args.refs if args.refs is not None else old.get("refs")
    if refs is not None:
        new_record["refs"] = refs
    if clear_applies_to:
        new_record.pop("applies_to")

    return _append_supersession(args, old, new_record)


def _append_supersession(args, old, new_record):
    deprecated_old = dict(old)
    deprecated_old["status"] = "deprecated"
    deprecated_old["created_at"] = _now_iso()

    records = [new_record, deprecated_old]
    conflict = {}

    def precheck(store: Path) -> None:
        view = _current_view(store)
        conflict.update(statement_conflict(view.get(old["id"]),
                                           getattr(args, "if_statement_sha256", None)))
        if conflict:
            records.clear()
            return
        _check_preassigned(store, new_record, new_record["id"])
        if (view.get(old["id"]) or {}).get("status") != "active":
            raise ValidationError(f"record is not active: {old['id']}")
        for record in view.values():
            if record.get("supersedes") == old["id"]:
                raise ValidationError(f"already superseded by {record['id']}")

    try:
        _append_records(Path(args.store_dir), records, precheck)
    except ValidationError as exc:
        return {"ok": False, "error": str(exc)}

    if conflict:
        return conflict
    return _applies_to_result(
        {"ok": True, "record": new_record, "deprecated": deprecated_old}, args.no_applies_to,
    )


def _state_id(key: str) -> str:
    return f"MEM-state-{hashlib.sha256(key.encode('utf-8')).hexdigest()[:8]}"


def _state_valid_until(args) -> str | None:
    if args.valid_until is not None:
        return args.valid_until
    deadline = pending_due(args.value, date.fromisoformat(_today()))
    leading_deadline = args.value.startswith(("due ", "due\t", "due:", "active-until-"))
    if deadline is not None and leading_deadline:
        return deadline.isoformat()
    return None


def _warn_dropped_state_fields(args, current, valid_until) -> None:
    if current and current.get("gist") and args.gist is None:
        print(f"WARNING: set {args.key}: previous gist dropped; pass --gist to keep a summary", file=sys.stderr)
    if current and current.get("valid_until") is not None and valid_until is None:
        print(f"WARNING: set {args.key}: previous valid_until {current['valid_until']} dropped; "
              "pass --valid-until to keep it", file=sys.stderr)


def _state_references(args, current) -> dict:
    values = {}
    for field in ("ref", "project"):
        value = getattr(args, field)
        if getattr(args, f"clear_{field}"):
            values[field] = None
        elif value is not None:
            values[field] = value
        elif current and field in current:
            values[field] = current[field]
    return values


def _state_source(args, current):
    if args.clear_source:
        return None
    source = {}
    for arg_name, source_name in (("source_task", "task_id"), ("source_run", "run_id"), ("source_url", "url")):
        value = getattr(args, arg_name)
        if value is not None:
            source[source_name] = value
    if source:
        return source
    return current.get("source") if current else None


def _state_rationale(args, current):
    if args.clear_rationale:
        return None
    if args.rationale is not None:
        return args.rationale
    return current.get("rationale") if current else None


def _apply_no_due(record, no_due: str) -> None:
    prefix = "no-due: " + no_due
    rationale = record["rationale"]
    if not rationale or (rationale != prefix and not rationale.startswith(prefix + " | ")):
        record["rationale"] = prefix + (" | " + rationale if rationale else "")


def _apply_close_when(record, args, current) -> None:
    close_when = args.close_when if args.close_when is not None else (current or {}).get("close_when")
    if close_when is not None:
        record["close_when"] = close_when


def _state_record(args, record_id, current, valid_until) -> dict:
    record = {
        "id": record_id,
        "kind": "state",
        "key": args.key,
        "statement": args.value,
        "rationale": _state_rationale(args, current),
        "source": _state_source(args, current),
        "verified_at": _today(),
        "valid_until": valid_until,
        "supersedes": None,
        "status": "active",
        "created_at": _now_iso(),
        **_state_references(args, current),
    }
    if args.no_due:
        _apply_no_due(record, args.no_due)
    if args.gist is not None:
        record["gist"] = args.gist
    if not args.clear_close_when:
        _apply_close_when(record, args, current)
    for field in ("item_kind", "evidence", "origin", "refs"):
        value = getattr(args, field)
        if value is None:
            value = (current or {}).get(field)
        if value is not None:
            record[field] = value
    return record


def _related_state_keys(store_dir, key: str) -> list:
    key_parts = key.split(".")
    if len(key_parts) < 2:
        return []
    prefix = tuple(key_parts[:2])
    active_keys = set()
    for rec in _current_view(store_dir).values():
        if rec.get("kind") != "state" or rec.get("status") != "active":
            continue
        other_key = rec.get("key")
        if not other_key or other_key == key:
            continue
        other_parts = other_key.split(".")
        if len(other_parts) >= 2 and tuple(other_parts[:2]) == prefix:
            active_keys.add(other_key)
    return sorted(active_keys)[:3]


def _state_unchanged(current, record) -> bool:
    automatic_fields = {"created_at", "verified_at"}
    return all(current.get(field) == record.get(field)
               for field in (set(current) | set(record)) - automatic_fields)


def _prepare_state_write(store_dir, args, record_id, records, result) -> None:
    """Runs under the append lock: decide between a rule error, an unchanged no-op and a new row."""
    current = _find_record(store_dir, record_id)
    valid_until = _state_valid_until(args)
    _warn_dropped_state_fields(args, current, valid_until)
    record = _state_record(args, record_id, current, valid_until)
    had_active = current is not None and current.get("status") == "active"
    if not had_active:
        related = _related_state_keys(store_dir, args.key)
        if related:
            result["related_keys"] = related
    if current and _state_unchanged(current, record):
        result.update(ok=True, record=current, unchanged=True)
        return
    records.append(record)
    result.update(ok=True, record=record, unchanged=False)


def _state_write_output(args, result) -> dict:
    record = result["record"]
    if len(record["statement"]) > 140:
        print(f"warning: state_over_140: {args.key}", file=sys.stderr)
    out = {"ok": True, "record": record, "unchanged": False}
    if "related_keys" in result:
        out["related_keys"] = result["related_keys"]
    return out


def _set_state(args) -> dict:
    error = _state_input_error(args)
    if error:
        return {"ok": False, "error": error}
    store_dir = Path(args.store_dir)
    record_id = _state_id(args.key)
    records = []
    result = {}

    def prepare(store):
        expected = getattr(args, "if_statement_sha256", None)
        if expected is not None:
            result.update(statement_conflict(_find_record(store, record_id), expected))
            if result:
                return
        _prepare_state_write(store, args, record_id, records, result)

    _append_records(store_dir, records, precheck=prepare)
    if "error" in result or result["unchanged"]:
        return result
    return _state_write_output(args, result)


def set_state(store_dir, key: str, statement: str, *,  # noqa: PLR0913
              rationale=None, clear_rationale=False, clear_source=False, gist=None,
              allow_long=None, no_due=None, source_task=None, source_run=None,
              source_url=None, valid_until=None, close_when=None, clear_close_when=False,
              ref=None, clear_ref=False, project=None, clear_project=False,
              item_kind=None, evidence=None, origin=None, refs=None, if_statement_sha256=None) -> dict:
    """Write keyed state under the append lock; state-rule violations return {ok: False, error}.

    Schema refusals from the append path still raise ValidationError, as the CLI always has.
    Keyword options mirror the `set` CLI flags (underscored).
    """
    args = argparse.Namespace(
        store_dir=store_dir,
        key=key,
        value=statement,
        rationale=rationale,
        clear_rationale=clear_rationale,
        clear_source=clear_source,
        gist=gist,
        allow_long=allow_long,
        no_due=no_due,
        source_task=source_task,
        source_run=source_run,
        source_url=source_url,
        valid_until=valid_until,
        close_when=close_when,
        clear_close_when=clear_close_when,
        ref=ref,
        clear_ref=clear_ref,
        project=project,
        clear_project=clear_project,
        item_kind=item_kind,
        evidence=evidence,
        origin=origin,
        refs=refs,
        if_statement_sha256=if_statement_sha256,
    )
    return _set_state(args)


def _unset_state(args) -> dict:
    if error := close_reason_error(args.reason):
        return {"ok": False, "error": error}
    store_dir = Path(args.store_dir)
    records = []
    result = {}

    def prepare(store):
        record = _find_record(store, _state_id(args.key))
        result.update(statement_conflict(record, getattr(args, "if_statement_sha256", None)))
        if result:
            return
        if record is None or record["status"] != "active":
            result.update(ok=False, error=f"active state not found: {args.key}")
            return
        deprecated = dict(record, status="deprecated", created_at=_now_iso(), closed_reason=args.reason)
        records.append(deprecated)
        result.update(ok=True, record=deprecated)

    _append_records(store_dir, records, precheck=prepare)
    return result


def unset_state(store_dir, key: str, *, reason: str, if_statement_sha256=None) -> dict:
    """Deprecate an active state key under the append lock."""
    return _unset_state(argparse.Namespace(
        store_dir=store_dir, key=key, reason=reason, if_statement_sha256=if_statement_sha256,
    ))
