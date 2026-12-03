"""Validation and persistence implementation for the JSONL store."""

from __future__ import annotations

import os
import re
import unicodedata
from pathlib import Path
from typing import Any
from datetime import date, datetime
import fcntl
import hashlib
import json
import subprocess
import sys
import tempfile

from .config import load_config

KINDS = ("fact", "decision", "gotcha", "procedure", "event", "state")
RECORD_HASH_SCHEMA = "record-json-v1"

IMMUTABLE_KINDS = frozenset(("fact", "decision", "gotcha", "procedure", "event"))

_ID_RE = re.compile(r"^MEM-(fact|decision|gotcha|procedure|event|state)-[0-9a-f]{8}$")

_STATE_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,79}$")

_SECRET_PATTERNS = tuple(re.compile(pattern, re.IGNORECASE) for pattern in (
    r"sk-[A-Za-z0-9]{20,}", r"(?:ghp_|gho_|github_pat_)[A-Za-z0-9_]{10,}",
    r"xox[abprs]-[A-Za-z0-9-]{10,}", r"AKIA[0-9A-Z]{16}",
    r"-----BEGIN .*PRIVATE KEY-----",
    r"\b(password|passwd|secret|token|api[_-]?key)\s*[:=]\s*\S{6,}",
))

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

class ValidationError(ValueError):
    pass


def _statement_key(statement: str) -> str:
    normalized = unicodedata.normalize("NFKC", statement).casefold()
    unpunctuated = "".join(char for char in normalized if not unicodedata.category(char).startswith("P"))
    return " ".join(unpunctuated.split())[:60]


def check_duplicate(current: dict, kind: str, statement: str) -> None:
    key = _statement_key(statement)
    for record in current.values():
        if (record["kind"] == kind and record["status"] == "active"
                and _statement_key(record["statement"]) == key):
            raise ValueError(f"near-duplicate of {record['id']}; use --allow-duplicate to proceed")


def canonical_record_json(record: dict[str, Any]) -> str:
    """Serialize the entire record with the record-json-v1 rules."""
    return json.dumps(record, sort_keys=True, ensure_ascii=False,
                         separators=(",", ":"), allow_nan=False)


def record_hash(record: dict[str, Any]) -> str:
    return text_hash(canonical_record_json(record))


def text_hash(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def resolve_record_versions(store_dir, pairs):
    """Resolve exact historical versions, preserving the first matching row."""
    resolved = dict.fromkeys(pairs)
    for _path, _lineno, record in _read_all_records(store_dir):
        try:
            pair = (record["id"], record_hash(record))
        except ValueError:
            continue
        if pair in resolved and resolved[pair] is None:
            resolved[pair] = record
    return resolved


def resolve_record_version(store_dir, record_id: str, record_hash: str):
    pair = (record_id, record_hash)
    return resolve_record_versions(store_dir, [pair])[pair]


STATE_ITEM_KINDS = ("todo", "defect", "followup", "handoff")
CLOSE_REASON_FORMS = "fixed:<7-40 hex sha>, invalid:<text>, duplicate:<state key>, wontfix:<text>, done:<text>, expired"


def close_reason_error(reason):
    if reason == "expired":
        return None
    if isinstance(reason, str):
        kind, _, detail = reason.partition(":")
        if kind == "fixed" and re.fullmatch(r"[0-9a-fA-F]{7,40}", detail):
            return None
        if kind == "duplicate" and _STATE_KEY_RE.fullmatch(detail):
            return None
        if kind in ("invalid", "wontfix", "done") and detail.strip():
            return None
    return f"--reason must be one of: {CLOSE_REASON_FORMS}"


def _relative_path(value):
    return (isinstance(value, str) and bool(value.strip()) and not Path(value).is_absolute()
            and ".." not in value.split("/") and not re.search(r"[\\:\x00-\x1f]", value))


def _valid_evidence(value):
    if not isinstance(value, str) or len(value) > 200:
        return False
    path, _, location = value.partition(":")
    if not _relative_path(path):
        return False
    if ":" not in value:
        return True
    if not re.fullmatch(r"[1-9][0-9]*(?:-[1-9][0-9]*)?", location):
        return False
    start, _, end = location.partition("-")
    return not end or int(start) <= int(end)


def _validate_record_conditions(record):
    if "close_when" in record:
        if record["kind"] != "state":
            raise ValidationError("close_when is only allowed for state records")
        _validate_text_field("close_when", record["close_when"], 140)

    for field in ("applies_when", "not_when"):
        if field in record:
            if record["kind"] not in ("gotcha", "procedure"):
                raise ValidationError(f"{field} is only allowed for gotcha and procedure records")
            _validate_text_field(field, record[field], 100)
    _validate_item_fields(record)


def _validate_item_fields(record):
    fields = ("item_kind", "evidence", "origin", "closed_reason")
    if record["kind"] != "state" and any(field in record for field in fields):
        raise ValidationError("item metadata is only allowed for state records")
    if "item_kind" in record and record["item_kind"] not in STATE_ITEM_KINDS:
        raise ValidationError("item_kind must be todo, defect, followup or handoff")
    if "evidence" in record:
        evidence = record["evidence"]
        if not isinstance(evidence, list) or len(evidence) > 5 or not all(map(_valid_evidence, evidence)):
            raise ValidationError("evidence must contain up to 5 paths, path:line, path:a-b or SHAs (200 chars each)")
    if "origin" in record and not isinstance(record["origin"], str):
        raise ValidationError("origin must be a string")
    if "closed_reason" in record:
        if record["status"] != "deprecated":
            raise ValidationError("closed_reason requires deprecated state")
        if error := close_reason_error(record["closed_reason"]):
            raise ValidationError(error)


def validate_record(record: dict[str, Any]) -> None:
    """Validate a record against the memory-record-v1 schema, stdlib only."""
    if not isinstance(record, dict):
        raise ValidationError("record must be a JSON object")
    required = ("id", "kind", "statement", "verified_at", "status", "created_at")
    for field_name in required:
        if field_name not in record or record[field_name] is None:
            raise ValidationError(f"missing required field: {field_name}")

    allowed_fields = {
        "id", "kind", "statement", "rationale", "applies_to", "source",
        "verified_at", "valid_until", "supersedes", "status", "created_at", "key",
        "ref", "project", "gist", "detail", "close_when", "applies_when", "not_when",
        "item_kind", "evidence", "origin", "closed_reason", "refs",
    }
    extra = set(record) - allowed_fields
    if extra:
        raise ValidationError(f"unknown field(s): {sorted(extra)}")

    if not isinstance(record["id"], str) or not _ID_RE.fullmatch(record["id"]):
        raise ValidationError(f"invalid id: {record.get('id')!r}")

    if record["kind"] not in KINDS:
        raise ValidationError(f"invalid kind: {record.get('kind')!r}")

    if record["id"].split("-")[1] != record["kind"]:
        raise ValidationError("id kind segment does not match kind field")

    key = record.get("key")
    if record["kind"] == "state":
        if not isinstance(key, str) or not _STATE_KEY_RE.fullmatch(key):
            raise ValidationError("state records require a valid key")
        expected_id = f"MEM-state-{hashlib.sha256(key.encode('utf-8')).hexdigest()[:8]}"
        if record["id"] != expected_id:
            raise ValidationError("state id must be deterministic from key")
    elif "key" in record:
        raise ValidationError("key is only allowed for state records")

    _validate_record_conditions(record)

    for field, limit in (("gist", 140), ("detail", 4000)):
        if field in record:
            if record["kind"] == "state" and field == "detail":
                raise ValidationError(f"{field} is not allowed for state records")
            _validate_text_field(field, record[field], limit)

    for field in ("ref", "project"):
        if field not in record:
            continue
        if record["kind"] != "state":
            raise ValidationError(f"{field} is only allowed for state records")
        value = record[field]
        if value is None:
            continue
        if not isinstance(value, str):
            raise ValidationError(f"{field} must be a string or null")
    if "refs" in record and (not isinstance(record["refs"], list)
                             or not all(isinstance(ref, str) for ref in record["refs"])):
        raise ValidationError("refs must be a list of strings")

    statement = record["statement"]
    if not isinstance(statement, str) or not (1 <= len(statement) <= 600):
        raise ValidationError("statement must be a string of length 1..600")

    rationale = record.get("rationale")
    if rationale is not None and not isinstance(rationale, str):
        raise ValidationError("rationale must be a string or null")

    applies_to = record.get("applies_to")
    if applies_to is not None:
        if not isinstance(applies_to, dict) or set(applies_to) - {"paths", "commands"}:
            raise ValidationError("applies_to must only contain paths/commands")
        for key in ("paths", "commands"):
            if key in applies_to:
                value = applies_to[key]
                if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
                    raise ValidationError(f"applies_to.{key} must be a list of strings")

    source = record.get("source")
    if source is not None:
        if not isinstance(source, dict) or not source:
            raise ValidationError("source must be a non-empty object when present")
        if set(source) - {"task_id", "run_id", "url", "note"}:
            raise ValidationError("source has unknown field(s)")
        if not all(isinstance(v, str) for v in source.values()):
            raise ValidationError("source values must be strings")

    if not isinstance(record["verified_at"], str) or not _DATE_RE.fullmatch(record["verified_at"]):
        raise ValidationError("verified_at must be YYYY-MM-DD")

    valid_until = record.get("valid_until")
    if valid_until is not None and (not isinstance(valid_until, str) or not _DATE_RE.fullmatch(valid_until)):
        raise ValidationError("valid_until must be YYYY-MM-DD or null")
    for field in ("verified_at", "valid_until"):
        if record.get(field) is not None:
            try:
                date.fromisoformat(record[field])
            except ValueError as exc:
                raise ValidationError(f"{field} must be a valid YYYY-MM-DD date") from exc

    supersedes = record.get("supersedes")
    if supersedes is not None and (not isinstance(supersedes, str) or not _ID_RE.fullmatch(supersedes)):
        raise ValidationError("supersedes must be a valid record id or null")

    if record["status"] not in ("active", "deprecated"):
        raise ValidationError(f"invalid status: {record.get('status')!r}")

    created_at = record["created_at"]
    if not isinstance(created_at, str) or not re.fullmatch(
            r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(\+00:00|Z)", created_at):
        raise ValidationError("created_at must be a UTC ISO datetime")
    try:
        datetime.fromisoformat(created_at.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValidationError(f"created_at is not a valid ISO datetime: {exc}") from exc


def _store_path(store_dir: Path, kind: str) -> Path:
    return store_dir / f"{kind}.jsonl"


def _lock_path(store_dir: Path) -> Path:
    return store_dir / ".lock"


def _append_record(store_dir: Path, record: dict[str, Any]) -> None:
    _append_records(store_dir, [record])


def _check_append_cycle(record, graph):
    """Reject cycles that reach this new row."""
    current = record.get("supersedes")
    seen = set()
    while current is not None and current not in seen:
        if current == record["id"]:
            raise ValidationError("append_rejected:supersedes_cycle: cycle reaches new record")
        seen.add(current)
        current = graph.get(current, {}).get("supersedes")


def _check_append_transition(record, view):
    kind = record["kind"]
    previous = view.get(record["id"])
    # Keyed state is intentionally reopenable through cmd_set after cmd_unset.
    if (kind != "state" and previous is not None
            and previous.get("status") != "active" and record["status"] == "active"):
        raise ValidationError("append_rejected:reactivation: retired knowledge cannot become active")
    target_id = record.get("supersedes")
    # Status-only re-appends preserve the existing predecessor link.
    if target_id is not None and (previous is None or previous.get("supersedes") != target_id):
        target = view.get(target_id)
        if target is None:
            raise ValidationError(f"append_rejected:supersedes_missing: {target_id}")
        if target.get("kind") != kind:
            raise ValidationError(f"append_rejected:supersedes_kind: {target_id}")


def _check_append_transitions(records, view):
    graph = dict(view)
    graph.update((record["id"], record) for record in records)
    for record in records:
        previous = view.get(record["id"])
        if previous is None or previous.get("supersedes") != record.get("supersedes"):
            _check_append_cycle(record, graph)
    current = dict(view)
    for record in records:
        _check_append_transition(record, current)
        current[record["id"]] = record


def _group_append_records(records, view):
    grouped = {}
    _check_append_transitions(records, view)
    for record in records:
        if record["kind"] in IMMUTABLE_KINDS:
            previous = view.get(record["id"])
            if previous is not None and _immutable_update_error(previous, record):
                raise ValidationError(f"immutable record id already exists with different content: {record['id']}")
        view[record["id"]] = record
        grouped.setdefault(record["kind"], []).append(record)
    return grouped


def _append_records(store_dir: Path, records: list[dict[str, Any]], precheck=None) -> None:
    """Append under one lock; precheck may validate or populate records while locked."""
    for record in records:
        validate_record(record)
    auto_commit = load_config().auto_commit
    store_dir.mkdir(parents=True, exist_ok=True)
    lock_file = _lock_path(store_dir)
    with open(lock_file, "a", encoding="utf-8") as lock_fh:
        fcntl.flock(lock_fh, fcntl.LOCK_EX)
        try:
            if precheck is not None:
                precheck(store_dir)
            for record in records:
                validate_record(record)
                _reject_secrets(record)
            grouped = _group_append_records(records, _current_view(store_dir))
            for kind, batch in grouped.items():
                path = _store_path(store_dir, kind)
                payload = "".join(jsonl_line(record, sort_keys=True)
                                  for record in batch)
                existing = path.read_bytes() if path.exists() else b""
                if existing and not existing.endswith(b"\n"):
                    lineno = existing.count(b"\n") + 1
                    try:
                        json.loads(existing.rsplit(b"\n", 1)[-1])
                    except (ValueError, UnicodeDecodeError) as exc:
                        raise ValidationError(f"{path}:{lineno}: invalid JSON tail; append refused") from exc
                    payload = "\n" + payload
                if len(batch) == 1:
                    with open(path, "a", encoding="utf-8") as fh:
                        fh.write(payload)
                        fh.flush()
                        os.fsync(fh.fileno())
                    continue
                temp_path = None
                try:
                    with tempfile.NamedTemporaryFile(mode="wb", dir=store_dir,
                                                     prefix=f".{kind}.", delete=False) as fh:
                        temp_path = Path(fh.name)
                        if path.exists():
                            # NamedTemporaryFile is 0600; keep the ledger's original mode.
                            os.chmod(fh.fileno(), path.stat().st_mode & 0o777)
                            fh.write(existing)
                        fh.write(payload.encode("utf-8"))
                        fh.flush()
                        os.fsync(fh.fileno())
                    os.replace(temp_path, path)
                    directory_fd = os.open(store_dir, os.O_RDONLY)
                    try:
                        os.fsync(directory_fd)
                    finally:
                        os.close(directory_fd)
                finally:
                    if temp_path is not None:
                        temp_path.unlink(missing_ok=True)
            if grouped and auto_commit:
                _commit_store(store_dir, grouped)
        finally:
            fcntl.flock(lock_fh, fcntl.LOCK_UN)


def _immutable_update_error(previous: dict[str, Any], candidate: dict[str, Any]) -> bool:
    fields = set(previous) | set(candidate)
    ignored_fields = {"status", "created_at"}
    if previous.get("status") == "active" and candidate.get("status") == "deprecated":
        ignored_fields.add("rationale")
    return any(previous.get(field) != candidate.get(field) for field in fields - ignored_fields)


def _validate_text_field(field: str, value: Any, limit: int) -> None:
    if not isinstance(value, str) or not (1 <= len(value) <= limit):
        raise ValidationError(f"{field} must be a string of length 1..{limit}")
    if field == "gist" and any(char in value for char in "\n\r\v\f\x1c\x1d\x1e\x85\u2028\u2029"):
        raise ValidationError("gist must not contain a newline")


def _iter_store_files(store_dir: Path):
    if not store_dir.exists():
        return
    for kind in KINDS:
        path = _store_path(store_dir, kind)
        if path.exists():
            yield path


def jsonl_line(value: Any, **kwargs: Any) -> str:
    """One JSONL line; escapes U+0085/U+2028/U+2029 so str.splitlines() readers keep it whole."""
    text = json.dumps(value, ensure_ascii=False, **kwargs)
    return text.replace("\x85", "\\u0085").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029") + "\n"


def _read_all_records(store_dir: Path) -> list[tuple[Path, int, dict[str, Any]]]:
    entries: list[tuple[Path, int, dict[str, Any]]] = []
    for path in _iter_store_files(store_dir):
        with open(path, "r", encoding="utf-8") as fh:
            for lineno, raw in enumerate(fh, start=1):
                if not raw.strip():
                    continue
                try:
                    record = json.loads(raw)
                except json.JSONDecodeError as exc:
                    if not raw.endswith("\n"):
                        print(f"warning: {path}:{lineno}: skipping torn JSON tail", file=sys.stderr)
                        continue
                    raise ValidationError(f"{path}:{lineno}: invalid JSON: {exc.msg}") from exc
                if not isinstance(record, dict) or not isinstance(record.get("id"), str):
                    raise ValidationError(f"{path}:{lineno}: expected a record object with an id")
                entries.append((path, lineno, record))
    return entries


def _current_view(store_dir: Path) -> dict[str, dict[str, Any]]:
    """Return the current state per record id: last write wins."""
    current: dict[str, dict[str, Any]] = {}
    for _path, _lineno, record in _read_all_records(store_dir):
        current[record["id"]] = record
    return current


def _find_record(store_dir: Path, record_id: str) -> dict[str, Any] | None:
    return _current_view(store_dir).get(record_id)


def _reject_secrets(record: dict[str, Any]) -> None:
    def strings(value):
        if isinstance(value, str):
            yield value
        elif isinstance(value, dict):
            for item in value.values():
                yield from strings(item)
        elif isinstance(value, list):
            for item in value:
                yield from strings(item)

    for field, value in record.items():
        if any(pattern.search(item) for item in strings(value) for pattern in _SECRET_PATTERNS):
            raise ValidationError(f"{field} appears to contain a secret; remove it before writing")


def _commit_store(store_dir: Path, kinds) -> None:
    """Commit only the ledgers changed by this write, excluding other staged files."""
    def git(*args):
        return subprocess.run(
            ["git", "-C", str(store_dir.resolve()), *args],
            capture_output=True, text=True, check=False,
        )

    paths = [f"{kind}.jsonl" for kind in kinds]
    try:
        if git("rev-parse", "--is-inside-work-tree").stdout.strip() != "true":
            return
        result = git("add", "--", *paths)
        if result.returncode == 0:
            result = git("commit", "--only", "-m", "Update agent-dejavu records", "--", *paths)
        if result.returncode:
            print(f"warning: records written but git commit failed: {result.stderr.strip()}", file=sys.stderr)
    except OSError as exc:
        print(f"warning: records written but git is unavailable: {exc}", file=sys.stderr)
