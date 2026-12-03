"""Select and format memory for delivery, independent of any hook protocol."""

from __future__ import annotations

import fnmatch
import json
import re
import subprocess
import sys
from datetime import date
from pathlib import PurePosixPath

from . import store
from ._mutations import pending_due
from ._persistence import _SECRET_PATTERNS, _current_view
from ._retrieval import currently_valid, injection_text
from .config import load_config, workspace_today

Record = dict[str, object]
SEMANTIC_TIMEOUT = 1.5
_COMMAND_KINDS = {"gotcha", "procedure", "fact"}
_DENIAL_TEXT = ("blocked by hook", "hook error", "pretooluse", "user declined",
                "auto mode classifier", "user doesn't want")


def _records(store_dir=None):
    return _current_view(store._resolve_dir(store_dir)).values()


def _anchors(record, key):
    return (record.get("applies_to") or {}).get(key) or []


def _command_score(command, pattern):
    if pattern.startswith("re:"):
        expression = pattern[3:]
        try:
            return 1000 + len(expression) if expression and re.search(expression, command) else 0
        except re.error:
            return 0
    wanted = pattern.split()
    if not wanted:
        return 0
    for segment in re.split(r"[\n;&|()]+", command):
        words = segment.split()
        for start in range(len(words) - len(wanted) + 1):
            if all(word == target or word.endswith("/" + target)
                   or (index == 0 and target.endswith("/" + word))
                   for index, (word, target) in enumerate(zip(words[start:], wanted))):
                return 100 * len(wanted) + len(pattern)
    return 0


def _sanitize_command(command: str) -> str:
    """Remove heredoc bodies and quoted argument contents from command anchors."""
    lines = []
    terminator = None
    for line in command.splitlines(keepends=True):
        if terminator is not None:
            if line.strip() != terminator:
                continue
            terminator = None
            continue
        lines.append(line)
        match = re.search(r"<<-?(?:'(\w+)'|\"(\w+)\"|(\w+))", line)
        if match:
            terminator = next(group for group in match.groups() if group is not None)

    def sanitize(text: str) -> str:
        output, substitutions = [], []
        quote = None
        executable = True
        keep_quote = False
        index = 0
        while index < len(text):
            char = text[index]
            if char == "\\" and quote != "'" and index + 1 < len(text):
                if quote is None or keep_quote:
                    output.append(text[index:index + 2])
                index += 2
                continue
            if quote != "'" and (text.startswith("$(", index) or char == "`"):
                backtick = char == "`"
                start = index + (1 if backtick else 2)
                end, depth, inner_quote = start, 1, None
                while end < len(text):
                    value = text[end]
                    if value == "\\":
                        end += 2
                        continue
                    if backtick and value == "`":
                        break
                    if not backtick:
                        if value in ("'", '"'):
                            inner_quote = None if inner_quote == value else value if inner_quote is None else inner_quote
                        if inner_quote is None:
                            depth += (value == "(") - (value == ")")
                            if depth == 0:
                                break
                    end += 1
                if end < len(text):
                    substitutions.append(sanitize(text[start:end]))
                    output.append("''")
                    index = end + 1
                    continue
            if char in ("'", '"') and quote in (None, char):
                if quote is None:
                    quote, keep_quote = char, executable
                    if not keep_quote:
                        output.append("''")
                else:
                    quote = None
                    executable = False
            elif quote is None or keep_quote:
                output.append(char)
                if quote is None:
                    if char in ";&|()\n":
                        executable = True
                    elif not char.isspace():
                        executable = False
            index += 1
        return "".join(output) + "".join("\n" + segment for segment in substitutions)

    return sanitize("".join(lines))


def for_command(cmd: str, *, store_dir=None) -> list[Record]:
    """Return active lessons with matching command anchors."""
    sanitized = _sanitize_command(cmd)
    hits = []
    for record in _records(store_dir):
        if record["kind"] not in _COMMAND_KINDS or not currently_valid(record):
            continue
        score = max((_command_score(cmd if p.startswith("re:") and ("'" in p or '"' in p)
                                    else sanitized, p)
                     for p in _anchors(record, "commands")), default=0)
        if score:
            hits.append((score, record))
    hits.sort(key=lambda hit: (hit[0], hit[1]["created_at"]), reverse=True)
    return [record for _, record in hits]


def _path_rank(path, pattern):
    pattern = pattern.removeprefix("edit:").replace("\\", "/").removeprefix("./")
    if not pattern:
        return None
    if not any(char in pattern for char in "*?["):
        if path == pattern or path.endswith("/" + pattern):
            return 0
        if path.startswith(pattern.rstrip("/") + "/"):
            return 1
    if fnmatch.fnmatchcase(path, pattern):
        return 2
    return None


def for_path(path: str, *, cwd: str | None = None, store_dir=None) -> list[Record]:
    """Return active gotchas matching an edit target."""
    return for_paths([path], cwd=cwd, store_dir=store_dir)


def for_paths(paths: list[str], *, cwd: str | None = None, store_dir=None) -> list[Record]:
    candidates = set()
    for path in paths:
        if not path:
            continue
        target = PurePosixPath(path.replace("\\", "/"))
        candidates.add(target.as_posix())
        if cwd:
            root = PurePosixPath(cwd)
            if target.is_absolute() and target.is_relative_to(root):
                candidates.add(target.relative_to(root).as_posix())
            elif not target.is_absolute():
                candidates.add((root / target).as_posix())
    hits = []
    for record in _records(store_dir):
        if record["kind"] != "gotcha" or not currently_valid(record):
            continue
        rank = min((rank for pattern in _anchors(record, "paths") for path in candidates
                    if (rank := _path_rank(path, pattern)) is not None), default=None)
        if rank is not None:
            hits.append((rank, record))
    hits.sort(key=lambda hit: hit[1]["created_at"], reverse=True)
    hits.sort(key=lambda hit: hit[0])
    return [record for _, record in hits]


def _semantic_hits(query, limit, store_dir):
    # A separate process lets us stop a stalled HTTP call or cache fill at the deadline.
    try:
        result = subprocess.run(
            [sys.executable, "-m", "dejavu.hooks._semantic"],
            input=json.dumps([query, limit, str(store_dir)]),
            text=True, capture_output=True, timeout=SEMANTIC_TIMEOUT, check=True,
        )
    except subprocess.TimeoutExpired:
        return []
    return json.loads(result.stdout)


def for_error(text: str, cmd: str | None = None, *, store_dir=None) -> list[Record]:
    """Recall lessons related to a failed shell command."""
    body = re.sub(r"\AExit code \d+[^\S\r\n]*(?:\r?\n|\Z)", "", text).strip()
    if not body or any(phrase in body.casefold() for phrase in _DENIAL_TEXT):
        return []
    config = load_config()
    directory = store._resolve_dir(store_dir)
    limit = config.hook_max_records
    if not limit or not config.hook_max_chars:
        return []
    # Redact before truncation so a cutoff cannot leave part of a detected secret.
    command = _sanitize_command(cmd) if cmd else ""
    for pattern in _SECRET_PATTERNS:
        body = pattern.sub("[redacted]", body)
        command = pattern.sub("[redacted]", command)
    query = body[:600] + "\n" + command[:300]
    semantic = _semantic_hits(query, limit * 3, directory) if config.embedder != "none" else []
    lexical = store.topk(query, k=limit * 3, min_score=0.15,
                         exclude_kinds=("event", "state"), store_dir=directory)
    by_id = {record["id"]: record for record in semantic}
    for _, record in lexical:
        by_id.setdefault(record["id"], record)
    return list(by_id.values())


def brief_records(*, store_dir=None) -> list[Record]:
    today = workspace_today()

    def order(record):
        key = record["key"]
        due = pending_due(record["statement"], today) if key.startswith("pending.") else None
        return (due is None, due or date.max, key)

    return sorted((record for record in _records(store_dir)
                   if record["kind"] == "state" and currently_valid(record)), key=order)


def session_brief() -> str:
    """Summarize current state, with dated pending items first."""
    config = load_config()
    return pack_injection(brief_records(), config.locale, config, brief=True)[0]


def pack_injection(records, locale, config, *, brief=False):
    """Return context and the exact records that fit its budget."""
    lines, ids, selected = [], [], []
    used = len("details: dejavu get")
    for record in records:
        if len(selected) >= config.hook_max_records:
            break
        record_id = record["id"]
        if brief:
            summary = " ".join((record.get("gist") or record["statement"][:140]).split())
            label = f"state {record['key']} {record_id}"
        else:
            summary = " ".join(injection_text(record, locale=locale).split())
            label = f"{record['kind']} {record_id}"
        line = f"- [{label}] {summary}"
        cost = len(line) + len(record_id) + 2
        if used + cost <= config.hook_max_chars:
            used += cost
            lines.append(line)
            ids.append(record_id)
            selected.append(record)
    if not selected:
        return "", []
    return "\n".join([*lines, "details: dejavu get " + " ".join(ids)]), selected


def format_injection(records: list[Record], locale: str) -> str:
    """Format compact record pointers within the configured delivery budget."""
    return pack_injection(records, locale, load_config())[0]
