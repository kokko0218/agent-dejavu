"""Share hook input, failure handling, and context delivery."""

import json
import os
from pathlib import Path
import sys
import traceback

from .. import recall
from ..config import default_home, load_config
from .state import deliver


def respond(provider, payload, select, config, emit, *, store_dir=None):
    if not isinstance(payload, dict):
        raise ValueError("Hook payload must be a JSON object")
    event = payload.get("hook_event_name")
    records = select(payload, store_dir)
    if not records:
        return

    def pack(candidates):
        return recall.pack_injection(candidates, config.locale, config, brief=event == "SessionStart")

    def output(context):
        emit({"hookSpecificOutput": {"hookEventName": event, "additionalContext": context}})

    deliver(config.runtime_dir, provider, payload.get("session_id"), records, pack, output)


def _log_error(config):
    trace = traceback.format_exc()
    try:
        if config is None:
            home = Path(os.environ.get("DEJAVU_HOME") or default_home()).expanduser()
            directory = Path(os.environ.get("DEJAVU_RUNTIME_DIR") or home / "runtime").expanduser()
        else:
            directory = config.runtime_dir
        directory.mkdir(parents=True, exist_ok=True)
        with (directory / "hook-errors.log").open("a", encoding="utf-8") as stream:
            stream.write(trace)
    except (OSError, ValueError):
        pass


def run(provider, select):
    if os.environ.get("DEJAVU_HOOKS", "").lower() == "off" or os.environ.get("DEJAVU_HOOKS_QUIET") == "1":
        return 0
    config = None
    try:
        config = load_config()
        payload = json.load(sys.stdin)
        respond(provider, payload, select, config,
                lambda output: print(json.dumps(output, ensure_ascii=True), flush=True))
    except Exception:
        _log_error(config)
    return 0
