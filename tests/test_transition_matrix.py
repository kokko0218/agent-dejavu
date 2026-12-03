"""Exhaustive CLI transition oracle; all stores and side effects are temporary."""

import hashlib
import itertools
import json

import pytest

from dejavu import ValidationError
from dejavu._persistence import _append_record
from dejavu.cli import main

COMMANDS = ("supersede", "set", "suspect", "unset")
PRIOR_STATES = ("absent", "active", "deprecated", "active_with_successor")
KINDS = ("state", "fact", "gotcha")
STATUSES = ("active", "deprecated", "superseded", "pending", "", "missing")
KEY = "test.matrix"
STAMP = "2026-01-01T00:00:00+00:00"

# Columns follow PRIOR_STATES. Each tuple contains the exit code, target status,
# and whether the ledger changed.
A = (0, "active", True)
D = (0, "deprecated", True)
R0 = (1, None, False)
RA = (1, "active", False)
RD = (1, "deprecated", False)
N0 = (0, None, False)
NA = (0, "active", False)
ND = (0, "deprecated", False)

STATE_ROWS = {
    "set": (A, A, A, A),
    "unset": (R0, D, RD, D),
    "supersede": (R0, RA, RD, RA),
    "suspect": (N0, NA, ND, NA),
}
KNOWLEDGE_ROWS = {
    "supersede": (R0, D, RD, RA),
    "set": (R0, RA, RD, RA),
    "unset": (R0, RA, RD, RA),
    "suspect": (N0, NA, ND, NA),
}


CASES = list(itertools.product(COMMANDS, PRIOR_STATES, KINDS))
VALIDATION_CASES = list(itertools.product(STATUSES, KINDS))


@pytest.fixture
def isolated(tmp_path):
    store = tmp_path / "records"
    store.mkdir()
    return store


def record(kind):
    suffix = hashlib.sha256(KEY.encode()).hexdigest()[:8] if kind == "state" else "12345678"
    value = {
        "id": f"MEM-{kind}-{suffix}", "kind": kind, "statement": "Use a local test fixture.",
        "status": "active", "verified_at": "2026-01-01", "created_at": STAMP,
        "supersedes": None,
    }
    if kind == "state":
        value["key"] = KEY
    return value


def seed(store, kind, prior):
    target = record(kind)
    rows = []
    if prior != "absent":
        rows.append(dict(target, status="deprecated" if prior == "deprecated" else "active"))
    if prior == "active_with_successor":
        successor = dict(target, id=f"MEM-{kind}-abcdef01", supersedes=target["id"],
                         created_at="2026-01-02T00:00:00+00:00")
        if kind == "state":
            successor["key"] = "test.successor"
            suffix = hashlib.sha256(successor["key"].encode()).hexdigest()[:8]
            successor["id"] = f"MEM-state-{suffix}"
        rows.append(successor)
    path = store / f"{kind}.jsonl"
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))
    return target["id"]


def arguments(command, kind, target):
    address = KEY if kind == "state" else target
    options = {
        "supersede": [target, "--statement", "Use a generated test fixture."],
        "set": [address, "Use a generated test fixture.", "--no-due", "No scheduled date"],
        "suspect": [],
        "unset": [address, "--reason", "done:matrix"],
    }
    return [command, *options[command]]


def snapshot(store):
    return {path.name: path.read_bytes() for path in store.glob("*.jsonl")}


def stored_status(store, target):
    # Independent append-only fold (not _current_view or get, which filter status).
    status = None
    for path in store.glob("*.jsonl"):
        for line in path.read_text().splitlines():
            row = json.loads(line)
            if row["id"] == target:
                status = row["status"]
    return status


@pytest.mark.parametrize("command,prior,kind", CASES)
def test_transition_matrix(isolated, capsys, command, prior, kind):
    target = seed(isolated, kind, prior)
    before = snapshot(isolated)
    code = main(["--store-dir", str(isolated), *arguments(command, kind, target)])
    output = json.loads(capsys.readouterr().out)
    rows = STATE_ROWS if kind == "state" else KNOWLEDGE_ROWS
    expected = rows[command][PRIOR_STATES.index(prior)]
    after = snapshot(isolated)
    assert (code, stored_status(isolated, target), before != after) == expected
    assert output["ok"] == (code == 0)
    if command == "supersede" and code == 0:
        assert output["record"]["status"] == "active"
        assert output["record"]["supersedes"] == target
        assert stored_status(isolated, output["record"]["id"]) == "active"


@pytest.mark.parametrize("status,kind", VALIDATION_CASES)
def test_persistence_status_matrix(isolated, status, kind):
    value = record(kind)
    if kind == "state":
        value["close_when"] = "matrix fixture closes"
    if status == "missing":
        del value["status"]
    else:
        value["status"] = status
    before = snapshot(isolated)
    # _memory_store_persistence.py:24 docstring: memory-record-v1 schema;
    # :29 requires status, :141-142 permits only active/deprecated.
    # Explicit allowed literals are a schema oracle, not production constants.
    if status in ("active", "deprecated"):
        _append_record(isolated, value)
        assert stored_status(isolated, value["id"]) == status
        assert snapshot(isolated) != before
    else:
        with pytest.raises(ValidationError, match="status"):
            _append_record(isolated, value)
        assert stored_status(isolated, value["id"]) is None
        assert snapshot(isolated) == before


def test_unset_requires_reason_exits_two(isolated, capsys):
    seed(isolated, "state", "active")
    with pytest.raises(SystemExit) as exc:
        main(["--store-dir", str(isolated), "unset", KEY])
    assert exc.value.code == 2
    assert "--reason" in capsys.readouterr().err
