import fcntl
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

import dejavu
from dejavu import _persistence
from dejavu.cli import main


def test_original_disk_format(tmp_path):
    ledger = tmp_path / "records"
    ledger.mkdir()
    row = {
        "id": "MEM-gotcha-f00dcafe", "kind": "gotcha", "statement": "Quote globs passed to a tool.",
        "rationale": "The shell may expand them first.", "applies_to": {"commands": ["find *"]},
        "source": {"run_id": "example-run", "note": "Checked with a scratch shell"},
        "verified_at": "2025-09-02", "valid_until": None, "supersedes": None,
        "status": "active", "created_at": "2025-09-02T10:00:00Z",
        "gist": "Quote tool globs.", "detail": "Use single quotes to preserve the literal pattern.",
        "applies_when": "The utility expects a pattern",
    }
    path = ledger / "gotcha.jsonl"
    path.write_text(json.dumps(row) + "\n")
    assert dejavu.get(row["id"])["record"] == row
    assert dejavu.query("quote")["records"] == [row]
    assert dejavu.validate() == {"ok": True, "errors": []}


@pytest.mark.parametrize("field,value", [
    ("id", "MEM-fact-12345678\n"), ("kind", "unknown"), ("verified_at", "2026-02-30"),
    ("valid_until", "2026-13-01"), ("created_at", "2026-03-01T00:00:00"),
    ("status", "pending"), ("statement", "x" * 601), ("gist", "two\nlines"),
    ("refs", ["ok", 42]), ("ref", "https://example.test/docs"), ("unknown", 1),
])
def test_schema_validation(field, value):
    row = dejavu.add("fact", "SQLite supports savepoints.")["record"]
    with pytest.raises(dejavu.ValidationError):
        dejavu.validate_record(dict(row, **{field: value}))


def test_state_history_and_idempotence():
    key = "build.profile"
    first = dejavu.set_state(key, "debug", ref="https://example.test/build", refs=["build notes"])
    assert first["record"]["id"] == "MEM-state-" + hashlib.sha256(key.encode()).hexdigest()[:8]
    assert dejavu.set_state(key, "debug")["unchanged"]
    changed = dejavu.set_state(key, "release", ref="/project/build.ini")
    assert changed["record"]["ref"] == "/project/build.ini"
    assert changed["record"]["refs"] == ["build notes"]
    expected = hashlib.sha256(b"debug").hexdigest()
    assert dejavu.unset_state(key, reason="done:obsolete", if_statement_sha256=expected)["status"] == "conflict_skipped"
    assert dejavu.unset_state(key, reason="done:obsolete")["ok"]
    assert dejavu.get(key)["record"]["closed_reason"] == "done:obsolete"
    assert dejavu.set_state(key, "debug", clear_ref=True)["record"]["ref"] is None
    assert [row["status"] for row in dejavu.history(key)["records"]] == [
        "active", "active", "deprecated", "active",
    ]


def test_supersede_inherits_metadata_and_links_versions():
    previous = dejavu.add("procedure", "Build a wheel with the build module.",
                          path=["src/*"], command=["python -m build"], refs=["packaging notes"],
                          gist="Build a wheel.")["record"]
    result = dejavu.supersede(previous["id"], "Build only a wheel.", command=["python -m build --wheel"])
    current = result["record"]
    assert current["supersedes"] == previous["id"]
    assert current["applies_to"] == {"paths": ["src/*"], "commands": ["python -m build --wheel"]}
    assert current["refs"] == ["packaging notes"]
    assert current["gist"] == previous["gist"]
    assert "superseded by" in dejavu.get(previous["id"])["warning"]
    assert not dejavu.supersede(previous["id"], "Second replacement.")["ok"]
    assert len(dejavu.history(previous["id"])["records"]) == 2
    assert dejavu.validate()["ok"]


def test_path_and_lexical_ranking():
    relevant = dejavu.add("gotcha", "Quote pytest filters with spaces.", path=["tests/*"])["record"]
    dejavu.add("fact", "Pytest collects test methods by name.")
    dejavu.add("event", "The lint job finished.")
    assert dejavu.query("unmatched", path="tests/sample.py")["records"] == [relevant]
    assert dejavu.topk("pytest filters spaces", k=1)[0][1] == relevant
    assert dejavu.topk("unmatched identifier") == []
    assert dejavu.topk("lint", min_score=0.1, exclude_kinds=("event",)) == []
    assert dejavu.topk("pytest filters", k=0) == []


def test_cjk_ranking():
    relevant = dejavu.add("gotcha", "型検査の設定を確認する。")["record"]
    dejavu.add("fact", "画像変換には別の設定が必要です。")
    assert dejavu.topk("型検査。設定", k=1)[0][1] == relevant


def test_expiry_in_lexical_recall(monkeypatch):
    from datetime import date
    from dejavu import _retrieval

    monkeypatch.setattr(_retrieval, "workspace_today", lambda: date(2026, 4, 2))
    expired = dejavu.add("fact", "Compiler diagnostic changed.", valid_until="2026-04-01")["record"]
    valid = dejavu.add("fact", "Compiler diagnostics include column numbers.", valid_until="2026-04-02")["record"]
    assert [row for _, row in dejavu.topk("compiler diagnostic diagnostics", min_score=0.1)] == [valid]
    assert expired in dejavu.query("Compiler")["records"]


@pytest.mark.parametrize("lang,markers", [
    ("en", ("Works when:", "Doesn't work when:", "(provisional)", "(needs verification)")),
    ("ja", ("効く:", "効かない:", "(仮)", "(要確認)")),
])
def test_locale_markers(lang, markers, monkeypatch, capsys):
    monkeypatch.setenv("DEJAVU_LOCALE", lang)
    row = dejavu.add("gotcha", "Check the linker flags.", gist="Linker check.",
                     applies_when="Debug build", not_when="Static build",
                     verified_at="2000-01-01", valid_until="2099-01-01", source_run="memory-learn:example")["record"]
    text = dejavu.injection_text(row)
    assert text.startswith("Linker check.")
    assert all(marker in text for marker in markers)
    assert main(["get", "missing"]) == 1
    label = "Record not found" if lang == "en" else "レコードが見つかりません"
    assert label in capsys.readouterr().out


@pytest.mark.parametrize("field", ["statement", "gist", "rationale", "detail", "applies_when", "refs"])
def test_secret_filter_rejects_writes(tmp_path, field):
    sample = "token=" + "q" * 24
    options = {"statement": "Use the standard CLI."}
    options[field] = [sample] if field == "refs" else sample
    with pytest.raises(dejavu.ValidationError, match=field):
        dejavu.add("gotcha", **options)
    assert not list(tmp_path.rglob("*.jsonl"))


def test_no_secret_in_supersede_or_state():
    original = dejavu.add("fact", "Use a workspace.")["record"]
    sample = "ghp_" + "x" * 30
    assert not dejavu.supersede(original["id"], rationale=sample)["ok"]
    assert len(dejavu.history(original["id"])["records"]) == 1
    with pytest.raises(dejavu.ValidationError, match="ref"):
        dejavu.set_state("sample.path", "Use a workspace.", ref=sample)


def test_concurrent_state_writes_are_serialized():
    values = [f"configuration {index}" for index in range(18)]
    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(lambda value: dejavu.set_state("sample.option", value), values))
    assert sorted(row["statement"] for row in dejavu.history("sample.option")["records"]) == sorted(values)
    assert dejavu.validate()["ok"]


def test_state_update_reads_after_lock(tmp_path, monkeypatch):
    dejavu.set_state("sample.key", "initial", ref="first.md")
    actual_flock = fcntl.flock
    intercepted = False

    def flock(stream, flags):
        nonlocal intercepted
        if flags == fcntl.LOCK_EX and not intercepted:
            intercepted = True
            dejavu.set_state("sample.key", "interleaved", ref="second.md")
        return actual_flock(stream, flags)

    monkeypatch.setattr(fcntl, "flock", flock)
    result = dejavu.set_state("sample.key", "final")
    assert result["record"]["ref"] == "second.md"
    assert len(dejavu.history("sample.key")["records"]) == 3


@pytest.mark.parametrize("tail", ["", '{"broken"'])
def test_append_with_unterminated_line(tmp_path, tail):
    old = dejavu.add("fact", "The worker supports retries.")["record"]
    ledger = tmp_path / "records/fact.jsonl"
    ledger.write_text(json.dumps(old) + ("\n" + tail if tail else ""))
    if tail:
        assert dejavu.get(old["id"])["ok"]
        with pytest.raises(dejavu.ValidationError, match="invalid JSON tail"):
            dejavu.add("fact", "The cache has a timeout.")
    else:
        assert dejavu.add("fact", "The cache has a timeout.")["ok"]
        assert len(ledger.read_text().splitlines()) == 2


def test_failed_supersession_leaves_prior_row(tmp_path, monkeypatch):
    previous = dejavu.add("fact", "The worker uses a queue.")["record"]
    path = tmp_path / "records/fact.jsonl"
    initial = path.read_bytes()

    def fail(*args):
        raise OSError("replace failed")

    monkeypatch.setattr(_persistence.os, "replace", fail)
    with pytest.raises(OSError, match="replace failed"):
        dejavu.supersede(previous["id"], "The worker uses two queues.")
    assert path.read_bytes() == initial
    assert not list(path.parent.glob(".fact.*"))


def test_suspect_paths_are_local(tmp_path):
    row = dejavu.add("fact", "The interface has a test module.", path=["tests/sample.py", "src/*"],
                     refs=["https://example.test/docs", "free-form label"])["record"]
    matches = dejavu.suspect()["records"]
    assert [(hit["id"], hit["paths"]) for hit in matches] == [(row["id"], ["tests/sample.py"])]
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/sample.py").touch()
    assert dejavu.suspect()["records"] == []


def test_cli_round_trip(capsys, monkeypatch):
    def run(*args):
        assert main(list(args)) == 0
        return json.loads(capsys.readouterr().out)

    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({
        "kind": "gotcha", "statement": "Quote the expression.", "command": ["pytest -k *"],
    })))
    record = run("add", "--from-json", "-")["record"]
    assert record["applies_to"] == {"commands": ["pytest -k *"]}
    assert run("query", "quote")["records"] == [record]
    result = run("supersede", record["id"], "--statement", "Quote the entire expression.")
    assert result["record"]["supersedes"] == record["id"]
    state = run("set", "runner.mode", "fast", "--ref", "https://example.test/runner")["record"]
    assert run("get", "runner.mode")["record"] == state
    assert run("history", "runner.mode")["records"] == [state]
    assert run("unset", "runner.mode", "--reason", "expired")["record"]["status"] == "deprecated"
    assert run("validate")["ok"]


@pytest.mark.skipif(shutil.which("git") is None, reason="git is optional")
@pytest.mark.parametrize("enable_with", ["config", "environment"])
def test_auto_commit_opt_in(tmp_path, monkeypatch, enable_with):
    def git(*args):
        return subprocess.run(["git", "-C", str(tmp_path), *args], capture_output=True, text=True, check=True).stdout.strip()

    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    git("init", "-q")
    git("config", "user.email", "tests@example.test")
    git("config", "user.name", "Test Writer")
    (tmp_path / "unrelated.txt").write_text("staged separately")
    git("add", "unrelated.txt")
    dejavu.add("fact", "The release contains source files.")
    assert git("diff", "--cached", "--name-only") == "unrelated.txt"
    if enable_with == "environment":
        monkeypatch.setenv("DEJAVU_AUTO_COMMIT", "1")
    else:
        (tmp_path / "dejavu.json").write_text('{"auto_commit": true}')
    dejavu.add("fact", "The release also contains a wheel.")
    assert git("show", "--pretty=format:", "--name-only", "HEAD") == "records/fact.jsonl"
    assert git("diff", "--cached", "--name-only") == "unrelated.txt"


def test_examples_are_valid():
    directory = Path(__file__).resolve().parents[1] / "examples/records"
    assert dejavu.validate(directory)["ok"]
    rows = dejavu.list_records(store_dir=directory)["records"]
    assert 8 <= len(rows) <= 15
    assert {row["kind"] for row in rows} >= {"fact", "gotcha", "procedure", "event", "state"}


def test_cli_precondition_conflict_exits_three(capsys):
    assert main(["set", "sample.key", "original"]) == 0
    capsys.readouterr()
    assert main(["set", "sample.key", "changed", "--if-statement-sha256", "0" * 64]) == 3
    assert json.loads(capsys.readouterr().out)["status"] == "conflict_skipped"
    assert len(dejavu.history("sample.key")["records"]) == 1


def test_state_cli_and_api_parity(tmp_path, capsys, monkeypatch):
    from dejavu import _mutations

    monkeypatch.setattr(_mutations, "_now_iso", lambda: "2026-11-01T00:00:00+00:00")
    cli_dir, api_dir = tmp_path / "cli", tmp_path / "api"
    cases = [
        (["due 2099-12-31 | Publish the docs", "--close-when", "Docs are live"],
         {"close_when": "Docs are live"}),
        (["Publish the docs after review", "--clear-close-when"], {"clear_close_when": True}),
    ]
    for arguments, options in cases:
        assert main(["--store-dir", str(cli_dir), "set", "docs.release", *arguments]) == 0
        cli_result = json.loads(capsys.readouterr().out)
        api_result = dejavu.set_state("docs.release", arguments[0], store_dir=api_dir, **options)
        assert cli_result == api_result
    assert (cli_dir / "state.jsonl").read_bytes() == (api_dir / "state.jsonl").read_bytes()
