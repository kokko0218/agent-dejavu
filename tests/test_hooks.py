from concurrent.futures import ThreadPoolExecutor
import json
import os
import subprocess
import sys
import time

import pytest

from dejavu import recall, store


def add(statement, **fields):
    result = store.add("gotcha", statement, **fields)
    assert result["ok"], result
    return result["record"]


def hook(provider, payload):
    raw = payload if isinstance(payload, str) else json.dumps(payload)
    result = subprocess.run([sys.executable, "-m", f"dejavu.hooks.{provider}"],
                            input=raw, capture_output=True, text=True, timeout=5)
    assert result.returncode == 0, result.stderr
    assert not result.stderr
    if result.stdout:
        decoded = json.loads(result.stdout)
        assert set(decoded) == {"hookSpecificOutput"}
        output = decoded["hookSpecificOutput"]
        assert set(output) == {"hookEventName", "additionalContext"}
        assert output["hookEventName"] == payload["hook_event_name"]
        return output["additionalContext"]
    return ""


def cli(*args):
    return subprocess.run([sys.executable, "-m", "dejavu.cli", *args],
                          capture_output=True, text=True, timeout=5)


def event(name, tool=None, tool_input=None, **extra):
    return {"hook_event_name": name, "session_id": "session-test", "cwd": "/work/project",
            "tool_name": tool, "tool_input": tool_input, **extra}


def test_commands():
    general = add("Use a quoted selection expression.", command=["pytest -k", "re:("])
    exact = add("Use parentheses for grouping.", command=[r"re:(?:^|[ /])pytest\s+-k\s+foo\b"])
    assert [row["id"] for row in recall.for_command("pytest -k foo bar")] == [
        exact["id"], general["id"]]
    for cmd in ("not-pytest -k foo", "pytest -v -k foo", "pytest && -k foo",
                "echo 'pytest -k foo'", "cat <<EOF\npytest -k foo\nEOF"):
        assert not recall.for_command(cmd)
    assert recall.for_command("cd tests && './bin/pytest' -k bar") == [general]
    assert recall.for_command('echo "$(pytest -k bar)"') == [general]
    add("Retired troubleshooting advice.", command=["python -m pytest"], valid_until="2000-01-01")
    assert not recall.for_command("python -m pytest")


def test_paths():
    glob = add("Use a new migration.", path=["src/migrations/*.py"])
    exact = add("Preserve the initial schema.", path=["edit:src/migrations/initial.py"])
    store.add("fact", "An unrelated fact.", path=["src/migrations/*.py"])
    assert recall.for_path("/work/project/src/migrations/initial.py", cwd="/work/project") == [exact, glob]
    assert recall.for_path("src/migrations/new.py") == [glob]
    assert not recall.for_path("src/migrations/notes.txt")


def test_error_recall(monkeypatch):
    lesson = add("An ImportError for widgets means the editable install is missing.",
                 no_applies_to="Matches an error")
    assert recall.for_error("Exit code 1\nImportError: widgets") == [lesson]
    assert not recall.for_error("Exit code 1")
    assert not recall.for_error("Blocked by hook: ImportError widgets")
    monkeypatch.setenv("DEJAVU_EMBEDDER", "fake")

    def time_out(*args, **kwargs):
        assert kwargs["timeout"] == 1.5
        assert "ImportError" in kwargs["input"]
        raise subprocess.TimeoutExpired(args[0], kwargs["timeout"])

    monkeypatch.setattr(recall.subprocess, "run", time_out)
    assert recall.for_error("ImportError: widgets") == [lesson]


def test_budget_and_locale(tmp_path):
    record = add("Original statement.", gist="Short gist.", command=["pytest"],
                 verified_at="2000-01-01", valid_until="9999-01-01", source_run="memory-learn:demo")
    other = add("Another statement.", command=["pytest"])
    en = recall.format_injection([record], "en")
    ja = recall.format_injection([record], "ja")
    assert "Short gist." in en and "Original statement" not in en
    assert "(provisional)" in en and "(needs verification)" in en
    assert "(仮)" in ja and "(要確認)" in ja
    config = tmp_path / "dejavu.json"
    config.write_text(json.dumps({"hook_max_records": 1, "hook_max_chars": len(en)}))
    assert recall.format_injection([record, other], "en") == en
    config.write_text(json.dumps({"hook_max_records": 3, "hook_max_chars": len(en) - 1}))
    assert record["id"] not in recall.format_injection([record, other], "en")
    assert other["id"] in recall.format_injection([record, other], "en")


@pytest.mark.parametrize("provider,source", [
    ("claude", "startup"), ("codex", "startup"), ("codex", "resume"), ("codex", "compact"),
])
def test_session_brief_and_changed_record(provider, source):
    store.set_state("aaa.normal", "x" * 150, allow_long="legacy long value")
    store.set_state("pending.future", "Due: 2099-01-01 | Review the migration.",
                    gist="Review the migration.")
    store.set_state("pending.earlier", "Due: 2098-01-01 | Review the fixtures.")
    brief = recall.session_brief()
    assert brief.index("pending.earlier") < brief.index("pending.future") < brief.index("aaa.normal")
    assert "x" * 140 in brief and "x" * 141 not in brief
    assert "Due: 2099" not in brief
    payload = event("SessionStart", source=source)
    assert hook(provider, payload) == brief
    assert not hook(provider, payload)
    store.set_state("pending.future", "Due: 2099-02-01 | Review the rollback.")
    assert "Review the rollback." in hook(provider, payload)
    assert not hook(provider, payload)


@pytest.mark.parametrize("provider", ["claude", "codex"])
def test_command_hook(provider, tmp_path):
    lesson = add("Quote the selection expression.", command=["pytest -k"])
    payload = event("PreToolUse", "Bash", {"command": "pytest -k foo bar", "description": "Run tests"})
    assert lesson["id"] in hook(provider, payload)
    assert not hook(provider, payload)
    for path in (tmp_path / "runtime/sessions").iterdir():
        if path.suffix == ".json" or path.name == ".pruned":
            expired = time.time() - 8 * 86400
            os.utime(path, (expired, expired))
    assert lesson["id"] in hook(provider, payload)


@pytest.mark.parametrize("provider,tool,arguments", [
    ("claude", "Edit", {"file_path": "/work/project/src/config.py", "old_string": "old", "new_string": "new"}),
    ("claude", "Write", {"file_path": "src/config.py", "content": "new"}),
    ("claude", "MultiEdit", {"file_path": "src/config.py", "edits": []}),
    ("codex", "Edit", {"file_path": "src/config.py"}),
    ("codex", "Write", {"file_path": "src/config.py"}),
    ("codex", "ApplyPatch", {"command": "*** Begin Patch\n*** Add File: src/config.py\n+new\n*** End Patch"}),
    ("codex", "apply_patch", "*** Begin Patch\n*** Update File: old.py\n*** Move to: src/config.py\n*** End Patch"),
])
def test_edit_hook(provider, tool, arguments):
    lesson = add("Keep the config compatible.", path=["src/*.py"])
    payload = event("PreToolUse", tool, arguments)
    assert lesson["id"] in hook(provider, payload)
    assert not hook(provider, payload)


def test_failure_hook(monkeypatch):
    lesson = add("ImportError widgets requires an editable install.", no_applies_to="Error recall")
    monkeypatch.setenv("DEJAVU_EMBEDDER", "fake")
    payload = event("PostToolUseFailure", "Bash", {"command": "pytest -q"},
                    error="Exit code 1\nImportError: widgets", is_interrupt=False)
    assert not hook("claude", {**payload, "is_interrupt": True})
    assert lesson["id"] in hook("claude", payload)
    assert not hook("claude", payload)
    assert not hook("codex", payload)


@pytest.mark.parametrize("provider", ["claude", "codex"])
@pytest.mark.parametrize("raw", ["{not json", "[]"])
def test_malformed_input(provider, raw, tmp_path, monkeypatch):
    runtime = tmp_path / "other-runtime"
    monkeypatch.setenv("DEJAVU_RUNTIME_DIR", str(runtime))
    assert not hook(provider, raw)
    assert "Traceback" in (runtime / "hook-errors.log").read_text()


@pytest.mark.parametrize("provider", ["claude", "codex"])
@pytest.mark.parametrize("variable,value", [("DEJAVU_HOOKS", "off"), ("DEJAVU_HOOKS_QUIET", "1")])
def test_opt_out(provider, variable, value, tmp_path, monkeypatch):
    add("Quote the selection.", command=["pytest"])
    monkeypatch.setenv(variable, value)
    assert not hook(provider, event("PreToolUse", "Bash", {"command": "pytest -q"}))
    assert not (tmp_path / "runtime").exists()


@pytest.mark.parametrize("provider", ["claude", "codex"])
def test_print_config(provider):
    result = cli("hooks", "print-config", provider)
    assert result.returncode == 0
    hooks = json.loads(result.stdout)["hooks"]
    assert "/" not in result.stdout
    assert set(hooks) == ({"SessionStart", "PreToolUse", "PostToolUseFailure"}
                          if provider == "claude" else {"SessionStart", "PreToolUse"})
    for entries in hooks.values():
        assert entries[0]["hooks"][0]["command"] == f"dejavu-hook {provider}"


def test_doctor_and_cli_anchors(tmp_path, monkeypatch):
    result = cli("add", "--kind", "gotcha", "--statement", "Quote test selection arguments.",
                 "--gist", "Quote test arguments.", "--command", "pytest -k", "--command",
                 "python -m pytest", "--path", "tests/*.py", "--path", "scripts/run-tests")
    assert result.returncode == 0, result.stdout
    record = json.loads(result.stdout)["record"]
    assert record["gist"] == "Quote test arguments."
    assert record["applies_to"] == {"commands": ["pytest -k", "python -m pytest"],
                                    "paths": ["tests/*.py", "scripts/run-tests"]}
    assert cli("add", "--kind", "gotcha", "--statement", "A different lesson.", "--gist",
               "x" * 141).returncode == 1
    monkeypatch.setenv("DEJAVU_EMBEDDER", "fake")
    runtime = tmp_path / "runtime"
    result = cli("hooks", "doctor")
    assert result.returncode == 0, result.stdout
    assert set(json.loads(result.stdout)["checks"]) == {
        "store_readable", "embedder_reachable", "runtime_writable", "pre_tool_use"}
    assert not list(runtime.iterdir())
    runtime.rmdir()
    runtime.write_text("occupied")
    result = cli("hooks", "doctor")
    assert result.returncode == 1
    assert not json.loads(result.stdout)["checks"]["runtime_writable"]["ok"]


def test_concurrent_hooks_deliver_once():
    record = add("Quote test expressions.", command=["pytest"])
    payload = event("PreToolUse", "Bash", {"command": "pytest -q"})
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: hook("claude", payload), range(4)))
    assert sum(record["id"] in output for output in results) == 1


def test_only_delivered_records_are_marked_seen(tmp_path):
    (tmp_path / "dejavu.json").write_text('{"hook_max_records": 1}')
    general = add("Quote the expression.", command=["pytest"])
    specific = add("Use the test marker.", command=["pytest -m"])
    payload = event("PreToolUse", "Bash", {"command": "pytest -m integration"})
    assert specific["id"] in hook("claude", payload)
    assert general["id"] in hook("claude", payload)
    assert not hook("claude", payload)


def test_dedupes_across_command_and_edit_hooks():
    add("Keep fixture names stable.", command=["pytest"], path=["tests/*.py"])
    assert hook("claude", event("PreToolUse", "Bash", {"command": "pytest"}))
    assert not hook("claude", event("PreToolUse", "Edit", {"file_path": "tests/test_config.py"}))
