"""Claude Code hook adapter."""

from .. import recall
from ._runner import run


def select(payload, store_dir):
    event = payload.get("hook_event_name")
    if event == "SessionStart":
        return recall.brief_records(store_dir=store_dir)

    tool = payload.get("tool_name")
    arguments = payload.get("tool_input") or {}
    if event == "PreToolUse":
        if tool == "Bash":
            return recall.for_command(arguments.get("command") or "", store_dir=store_dir)
        if tool in {"Edit", "Write", "MultiEdit"}:
            return recall.for_path(arguments.get("file_path") or "", cwd=payload.get("cwd"),
                                   store_dir=store_dir)
    if event == "PostToolUseFailure" and tool == "Bash" and not payload.get("is_interrupt"):
        return recall.for_error(payload.get("error") or "", arguments.get("command"), store_dir=store_dir)
    return []


def main():
    return run("claude", select)


if __name__ == "__main__":
    raise SystemExit(main())
