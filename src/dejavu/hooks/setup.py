"""Generate provider configuration and check hook prerequisites."""

from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from .. import store
from ..config import load_config
from .._persistence import jsonl_line
from ..embedders import configured_embedder, EmbeddingUnavailable
from . import claude
from ._runner import respond


def print_config(provider):
    command = {"type": "command", "command": f"dejavu-hook {provider}", "timeout": 5}
    events = {
        "SessionStart": "startup|resume|compact" if provider == "codex" else None,
        "PreToolUse": ("Bash|Edit|Write|ApplyPatch|apply_patch" if provider == "codex"
                       else "Bash|Edit|Write|MultiEdit"),
    }
    if provider == "claude":
        events["PostToolUseFailure"] = "Bash"
    hooks = {}
    for event, matcher in events.items():
        entry = {"hooks": [command]}
        if matcher:
            entry["matcher"] = matcher
        hooks[event] = [entry]
    return {"hooks": hooks}


def doctor(store_dir):
    config = load_config()
    checks = {}

    def check(name, operation):
        try:
            operation()
        except (OSError, ValueError, EmbeddingUnavailable) as exc:
            checks[name] = {"ok": False, "error": str(exc)}
        else:
            checks[name] = {"ok": True}

    def check_store():
        if not Path(store_dir).is_dir():
            raise ValueError(f"Store directory does not exist: {store_dir}")
        if not store.validate(Path(store_dir))["ok"]:
            raise ValueError("Store has invalid records. Run dejavu validate for details.")

    def check_embedder():
        embedder, _, _ = configured_embedder(config)
        embedder.embed(["dejavu hooks doctor"])

    def simulate(directory):
        records_dir = directory / "records"
        records_dir.mkdir()
        now = datetime.now(timezone.utc)
        record = {
            "id": "MEM-gotcha-00000001", "kind": "gotcha", "status": "active",
            "statement": "Quote pytest selection expressions containing spaces.",
            "verified_at": now.date().isoformat(), "created_at": now.isoformat(),
            "applies_to": {"commands": ["pytest -k"]},
        }
        (records_dir / "gotcha.jsonl").write_text(jsonl_line(record), encoding="utf-8")
        payload = {"hook_event_name": "PreToolUse", "tool_name": "Bash",
                   "tool_input": {"command": "pytest -k foo bar"}, "session_id": "doctor"}
        output = []
        respond("claude", payload, claude.select, replace(config, runtime_dir=directory),
                output.append, store_dir=records_dir)
        if not output or record["id"] not in output[0]["hookSpecificOutput"]["additionalContext"]:
            raise ValueError("Sample hook did not deliver the record. Check the hook budgets.")

    check("store_readable", check_store)
    if config.embedder != "none":
        check("embedder_reachable", check_embedder)
    try:
        config.runtime_dir.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=config.runtime_dir) as temporary:
            checks["runtime_writable"] = {"ok": True}
            check("pre_tool_use", lambda: simulate(Path(temporary)))
    except OSError as exc:
        checks["runtime_writable"] = {"ok": False, "error": str(exc)}
        checks.setdefault("pre_tool_use", {"ok": False, "error": "Runtime directory unavailable"})
    return {"ok": all(result["ok"] for result in checks.values()), "checks": checks}
