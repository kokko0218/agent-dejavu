"""Codex CLI hook adapter."""

import os
import re

from .. import recall
from ._runner import run

_SESSION_SOURCES = {"startup", "resume", "compact"}
_PATH_KEYS = {"file_path", "path", "filename", "target", "target_path"}
_PATCH_PATH = re.compile(r"^\*\*\* (?:(?:Update|Add|Delete) File|Move to):[ \t]*([^\r\n]+)", re.MULTILINE)


def _paths(value, key=""):
    if isinstance(value, dict):
        for child_key, child in value.items():
            yield from _paths(child, child_key)
    elif isinstance(value, list):
        for child in value:
            yield from _paths(child, key)
    elif key in _PATH_KEYS and isinstance(value, str):
        yield value


def select(payload, store_dir):
    event = payload.get("hook_event_name")
    if event == "SessionStart" and payload.get("source") in _SESSION_SOURCES:
        return recall.brief_records(store_dir=store_dir)
    if event != "PreToolUse":
        return []

    arguments = payload.get("tool_input") or {}
    tool = payload.get("tool_name") or ""
    if tool == "Bash":
        return recall.for_command(arguments.get("command") or "", store_dir=store_dir)
    normalized = tool.lower().replace("_", "")
    if normalized not in {"edit", "write", "applypatch"}:
        return []
    paths = list(_paths(arguments))
    if normalized == "applypatch":
        patch = arguments if isinstance(arguments, str) else "\n".join(
            value for value in arguments.values() if isinstance(value, str)
        )
        paths.extend(_PATCH_PATH.findall(patch))
    return recall.for_paths(paths, cwd=payload.get("cwd"), store_dir=store_dir)


def main():
    if os.environ.get("CODEX_TASK_ID"):
        return 0
    return run("codex", select)


if __name__ == "__main__":
    raise SystemExit(main())
