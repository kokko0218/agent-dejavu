"""Command-line interface for the standalone memory store."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import timedelta
from pathlib import Path

from . import semantic, store
from ._persistence import CLOSE_REASON_FORMS, KINDS, STATE_ITEM_KINDS
from ._retrieval import DEFAULT_TOPK_MIN_SCORE, injection_text
from .config import load_config, workspace_today
from .locale import messages


def _non_empty_reason(value):
    if not value.strip():
        raise argparse.ArgumentTypeError(messages()["reason"])
    return value


def _from_json_allowed_keys(add: bool) -> set[str]:
    parser = build_parser()
    subcommands = next(action.choices for action in parser._actions if action.choices is not None)
    command_parser = subcommands["add" if add else "supersede"]
    excluded = {"format", "from_json", "help", "allow_duplicate"}
    return {"command" if action.dest == "command_patterns" else action.dest for action in command_parser._actions
            if action.option_strings and action.dest not in excluded
            and not action.dest.startswith("clear_")}


def _merge_json_input(args: argparse.Namespace, *, add: bool) -> str | None:
    """Fill omitted CLI fields from a JSON object without invoking a shell."""
    filename = getattr(args, "from_json", None)
    if filename is not None:
        try:
            if filename == "-":
                values = json.load(sys.stdin)
            else:
                with open(filename, encoding="utf-8") as stream:
                    values = json.load(stream)
        except (OSError, ValueError) as exc:
            return f"--from-json: {exc}"
        if not isinstance(values, dict):
            return "--from-json must contain a JSON object"
        allowed = _from_json_allowed_keys(add)
        unknown = set(values) - allowed
        if unknown:
            return f"--from-json unknown key(s): {sorted(unknown)}"
        for key, value in values.items():
            key = "command_patterns" if key == "command" else key
            if getattr(args, key, None) not in (None, []):
                continue
            if key in ("path", "command_patterns", "refs"):
                if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
                    return f"--from-json {key} must be a list of strings"
            elif not isinstance(value, str):
                return f"--from-json {key} must be a string"
            if key == "kind" and value not in KINDS:
                return f"invalid kind: {value!r}"
            if key == "no_applies_to" and not value.strip():
                return "reason must not be empty"
            setattr(args, key, value)
    if add:
        missing = [f"--{key}" for key in ("kind", "statement") if getattr(args, key) is None]
        if missing:
            return f"the following arguments are required: {', '.join(missing)}"
    if getattr(args, "clear_applies_to", False) and (args.path or args.command_patterns):
        return "--clear-applies-to cannot be combined with --path or --command"
    return None


def _limited_records(records, args):
    limit = getattr(args, "limit", 100)
    if getattr(args, "all", False) or len(records) <= limit:
        return records
    print(messages()["truncated"].format(limit=limit, total=len(records)), file=sys.stderr)
    return records[:limit]


def _non_negative_limit(value):
    number = int(value)
    if number < 0:
        raise argparse.ArgumentTypeError("limit must be non-negative")
    return number


def _print_field_result(args, result):
    if not result.get("ok", True):
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return

    def field_text(record):
        value = record.get(args.field, "")
        return (json.dumps(value, ensure_ascii=False, separators=(",", ":"))
                if isinstance(value, (list, dict)) else str(value))

    if args.command == "get":
        print(field_text(result.get("record") or {}))
        return
    for record in result["records"]:
        print(f"{record['id']}\t{field_text(record)}")


def _retrieval_arguments(parser):
    limits = parser.add_mutually_exclusive_group()
    limits.add_argument("--limit", "--k", "-k", type=_non_negative_limit, default=100)
    limits.add_argument("--all", action="store_true")
    formats = parser.add_mutually_exclusive_group()
    formats.add_argument("--format", choices=("json", "jsonl", "text", "compact", "records"), default="json")
    formats.add_argument("--json", dest="format", action="store_const", const="json")


def _add_source_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--source-task")
    parser.add_argument("--source-run")
    parser.add_argument("--source-url")


def _add_parser(sub) -> argparse.ArgumentParser:
    add_p = sub.add_parser("add", help="Add a record (default JSON: {ok, record}).")
    add_p.add_argument("--kind", choices=KINDS)
    add_p.add_argument("--statement")
    add_p.add_argument("--rationale")
    add_p.add_argument("--path", action="append", default=[])
    add_p.add_argument("--command", dest="command_patterns", action="append", default=[])
    add_p.add_argument("--no-applies-to", metavar="REASON", type=_non_empty_reason)
    _add_source_options(add_p)
    add_p.add_argument("--verified-at")
    add_p.add_argument("--valid-until")
    add_p.add_argument("--applies-when")
    add_p.add_argument("--not-when")
    add_p.add_argument("--allow-duplicate", action="store_true", help="Allow a duplicate statement.")
    add_p.add_argument("--format", choices=("json", "records"), default="json")
    return add_p


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="dejavu", description=messages()["description"])
    parser.add_argument("--store-dir", default=str(load_config().store_dir))
    sub = parser.add_subparsers(dest="command", required=True)

    add_p = _add_parser(sub)

    sup_p = sub.add_parser("supersede", help="Replace a record (default JSON: {ok, record}).")
    sup_p.add_argument("old_id")
    sup_p.add_argument("--if-statement-sha256", metavar="HEX")
    sup_p.add_argument("--statement")
    sup_p.add_argument("--clear-gist", action="store_true")
    sup_p.add_argument("--clear-detail", action="store_true")
    sup_p.add_argument("--clear-applies-to", action="store_true")
    sup_p.add_argument("--rationale")
    sup_p.add_argument("--path", action="append", default=[])
    sup_p.add_argument("--command", dest="command_patterns", action="append", default=[])
    sup_p.add_argument("--no-applies-to", metavar="REASON", type=_non_empty_reason)
    sup_p.add_argument("--verified-at")
    sup_p.add_argument("--valid-until")
    sup_p.add_argument("--clear-valid-until", action="store_true")
    applies_when_group = sup_p.add_mutually_exclusive_group()
    applies_when_group.add_argument("--applies-when")
    applies_when_group.add_argument("--clear-applies-when", action="store_true")
    not_when_group = sup_p.add_mutually_exclusive_group()
    not_when_group.add_argument("--not-when")
    not_when_group.add_argument("--clear-not-when", action="store_true")
    _add_source_options(sup_p)
    sup_p.add_argument("--format", choices=("json", "records"), default="json")

    for record_parser in (add_p, sup_p):
        record_parser.add_argument("--ref", dest="refs", action="append", default=[])
        record_parser.add_argument("--from-json", metavar="PATH")
        record_parser.add_argument("--gist")
        record_parser.add_argument("--detail")

    _configure_reads(sub)
    _configure_state(sub)
    hooks = sub.add_parser("hooks", help="Configure and check coding agent hooks.")
    hook_commands = hooks.add_subparsers(dest="hook_command", required=True)
    hook_commands.add_parser("print-config").add_argument("provider", choices=("claude", "codex"))
    hook_commands.add_parser("doctor")
    return parser


def _print_command_result(args, result) -> None:
    if getattr(args, "format", None) in ("records", "jsonl"):
        if not result.get("ok", True):
            print(json.dumps(result, ensure_ascii=False, indent=2), file=sys.stderr)
        else:
            if args.command == "topk":
                records = [dict(hit["record"], score=hit["score"]) for hit in result["records"]]
            elif args.command in ("query", "list"):
                records = result["records"]
            else:
                record = result.get("record")
                records = [record] if record is not None else []
            for record in records:
                print(json.dumps(record, ensure_ascii=False, separators=(",", ":")))
    elif getattr(args, "field", None) is not None:
        _print_field_result(args, result)
    elif result.get("ok") and args.command in ("topk", "query", "list", "search") and args.format in ("compact", "text"):
        for hit in result["records"]:
            # topk hits wrap the record with a score; query returns records directly.
            record = hit.get("record", hit)
            statement = injection_text(record) if args.format == "compact" else " ".join(record["statement"].split())[:300]
            print(f"- [{record['kind']} {record['id']}] {statement}")
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2))


def _configure_state(sub):
    set_p = sub.add_parser("set")
    set_p.add_argument("key")
    set_p.add_argument("value")
    set_p.add_argument("--compact", action="store_true")
    rationale_group = set_p.add_mutually_exclusive_group()
    rationale_group.add_argument("--rationale")
    rationale_group.add_argument("--clear-rationale", action="store_true")
    set_p.add_argument("--clear-source", action="store_true")
    set_p.add_argument("--gist")
    set_p.add_argument("--allow-long", metavar="REASON", type=_non_empty_reason)
    set_p.add_argument("--no-due", type=_non_empty_reason)
    set_p.add_argument("--source-task")
    set_p.add_argument("--source-run")
    set_p.add_argument("--source-url")
    set_p.add_argument("--valid-until")
    set_p.add_argument("--item-kind", choices=STATE_ITEM_KINDS)
    set_p.add_argument("--evidence", action="append")
    set_p.add_argument("--origin")
    close_group = set_p.add_mutually_exclusive_group()
    close_group.add_argument("--close-when")
    close_group.add_argument("--clear-close-when", action="store_true")
    for field in ("ref", "project"):
        group = set_p.add_mutually_exclusive_group()
        group.add_argument(f"--{field}")
        group.add_argument(f"--clear-{field}", action="store_true")
    set_p.add_argument("--if-statement-sha256", metavar="HEX")

    set_p.add_argument("--refs", action="append")
    for command in ("get", "history", "unset"):
        help_text = "Get a record (default JSON: {ok, record})." if command == "get" else None
        state_p = sub.add_parser(command, help=help_text)
        if command == "get":
            state_p.add_argument("key", nargs="+")
            state_p.add_argument("--compact", action="store_true")
            state_p.add_argument("--field")
            state_p.add_argument("--format", choices=("json", "records"), default="json")
        else:
            state_p.add_argument("key")
        if command == "unset":
            state_p.add_argument("--if-statement-sha256", metavar="HEX")
            state_p.add_argument("--reason", required=True, metavar=f"{{{CLOSE_REASON_FORMS}}}")


def _configure_reads(sub):
    query = sub.add_parser("query", help="Find records by text or path.")
    query.add_argument("text")
    query.add_argument("--path")
    listing = sub.add_parser("list", help="List current records.")
    listing.add_argument("--kind", choices=KINDS)
    listing.add_argument("--include-deprecated", action="store_true")
    for parser in (query, listing):
        parser.add_argument("--field")
        _retrieval_arguments(parser)

    ranking = sub.add_parser("topk", help="Rank active records by lexical relevance.")
    ranking.add_argument("text")
    ranking.add_argument("--k", type=_non_negative_limit, default=3)
    ranking.add_argument("--min-score", type=float, default=DEFAULT_TOPK_MIN_SCORE)
    ranking.add_argument("--format", choices=("compact", "json", "records"), default="compact")
    search = sub.add_parser("search", help="Rank active records by semantic and lexical relevance.")
    search.add_argument("query")
    search.add_argument("-k", "--k", type=_non_negative_limit, default=6)
    search.add_argument("--json", dest="format", action="store_const", const="json", default="text")
    sub.add_parser("index", help="Cache embeddings for new or changed records.")
    sub.add_parser("validate", help="Check JSONL schema and record consistency.")
    sub.add_parser("suspect", help="Find unresolved local references.")
    expired = sub.add_parser("expired", help="List expired records.")
    expired.add_argument("--include-inactive", action="store_true")
    stale = sub.add_parser("stale", help="List active records older than the given age.")
    stale.add_argument("--days", type=_non_negative_limit, default=90)


def _dispatch(args):
    command = args.command
    directory = {"store_dir": args.store_dir}
    if command in ("add", "supersede"):
        if error := _merge_json_input(args, add=command == "add"):
            return {"ok": False, "error": error}
        fields = {key: value for key, value in vars(args).items()
                  if key not in ("command", "command_patterns", "format", "from_json", "old_id",
                                 "statement", "kind", "store_dir")}
        fields["command"] = args.command_patterns
        if not fields.get("refs"):
            fields["refs"] = None
        if command == "add":
            return store.add(args.kind, args.statement, **directory, **fields)
        return store.supersede(args.old_id, args.statement, **directory, **fields)
    if command == "set":
        options = {key: value for key, value in vars(args).items()
                   if key not in ("command", "store_dir", "key", "value", "compact")}
        return store.set_state(args.key, args.value, **directory, **options)
    if command == "unset":
        return store.unset_state(args.key, reason=args.reason, **directory,
                                 if_statement_sha256=args.if_statement_sha256)
    if command == "get":
        return store.get(args.key[0], **directory)
    if command == "history":
        return store.history(args.key, **directory)
    if command in ("query", "list"):
        if command == "query":
            result = store.query(args.text, path=args.path, **directory)
        else:
            result = store.list_records(kind=args.kind, include_deprecated=args.include_deprecated, **directory)
        result["records"] = _limited_records(result["records"], args)
        return result
    if command == "search":
        result = semantic.search(args.query, k=args.k, **directory)
        if warning := result.pop("warning", None):
            print(warning, file=sys.stderr)
        return result
    if command == "hooks":
        from .hooks import setup

        if args.hook_command == "print-config":
            return setup.print_config(args.provider)
        return setup.doctor(args.store_dir)
    if command == "index":
        try:
            return semantic.index(**directory)
        except semantic.EmbeddingUnavailable as exc:
            return {"ok": False, "error": str(exc)}
    if command == "topk":
        hits = store.topk(args.text, k=args.k, min_score=args.min_score, **directory)
        return {"ok": True, "records": [{"score": score, "record": record} for score, record in hits]}
    if command in ("stale", "expired"):
        today = workspace_today()
        records = store.list_records(include_deprecated=getattr(args, "include_inactive", False),
                                     **directory)["records"]
        if command == "expired":
            records = [row for row in records if row.get("valid_until") and row["valid_until"] < today.isoformat()]
        else:
            cutoff = (today - timedelta(days=args.days)).isoformat()
            records = [row for row in records if row["verified_at"] < cutoff]
        return {"ok": True, "records": records}
    return getattr(store, command)(**directory)


def _print_get_rows(args):
    view = store._current_view(Path(args.store_dir))
    missing = False
    flatten = str.maketrans("\t\r\n", "   ")
    for key in args.key:
        result = store._get(key, view)
        key = key.translate(flatten)
        if record := result.get("record"):
            expiry = record.get("valid_until") or "-"
            gist = (record.get("gist") or record["statement"])[:120].translate(flatten)
            print(f"{key}\t{record['status']}\t{expiry}\t{gist}")
        else:
            print(f"{key}\tMISSING\t-\t-")
            missing = True
    return int(missing)


def main(argv: list[str] | None = None) -> int:
    try:
        parser = build_parser()
        args = parser.parse_args(argv)
        if args.command == "get" and (len(args.key) > 1 or args.compact):
            return _print_get_rows(args)
        result = _dispatch(args)
    except (ValueError, TypeError, OSError) as exc:
        result = {"ok": False, "error": str(exc)}
        if "args" not in locals():
            print(json.dumps(result, ensure_ascii=False), file=sys.stderr)
            return 1
    if args.command == "set" and args.compact and result.get("ok"):
        record = result["record"]
        print(f"OK id={record['id']} key={record['key']}")
    else:
        _print_command_result(args, result)
    if result.get("status") == "conflict_skipped":
        return 3
    return int(not result.get("ok", True))


if __name__ == "__main__":
    raise SystemExit(main())
