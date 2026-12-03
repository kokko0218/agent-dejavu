# agent-dejavu

Déjà vu for your coding agents — they remember a mistake right before repeating it.

When a coding agent starts a new session, it can repeat a mistake you already
diagnosed together. Save the lesson as a short record and retrieve it when the
same command, file, or symptom comes up again. Records live in local JSONL files.
The package uses Python 3.9 or newer on macOS and Linux.

## 60-second quickstart

From the repository root:

```sh
pip install -e .
dejavu add --kind gotcha --statement 'Quote a pytest -k expression with spaces.' --command 'pytest -k *'
dejavu query pytest
dejavu set test.runner 'Use python -m pytest from the project root.'
dejavu get test.runner
```

Use `dejavu topk 'pytest selection expression'` for ranked lexical recall, or
`dejavu query example --path src/example.py` to match text or a path pattern.
Use `dejavu supersede RECORD_ID --statement 'Updated lesson'` to replace a
record while retaining its history. Use `dejavu history KEY_OR_ID` to read old
rows and `dejavu validate` to check the store. Most commands emit JSON. Use
`--format records` on list and query to stream bare JSONL.
Try the synthetic examples with `dejavu --store-dir examples/records list`.

## Record kinds

| Kind | Purpose |
| --- | --- |
| `fact` | A reusable observation |
| `gotcha` | A pitfall and how to avoid it |
| `procedure` | A repeatable method |
| `event` | A dated historical observation |
| `state` | A current value addressed by a stable key |
| `decision` | A decision recorded as standalone knowledge |

Knowledge rows keep their original content when superseded. State rows share a
deterministic ID across updates. Use `dejavu unset KEY --reason 'done:finished'`
to deprecate a state key. Setting it again reopens it.

## JSONL schema

Each kind has its own `<kind>.jsonl` ledger. The latest row for an ID is its current version.

| Field | Meaning |
| --- | --- |
| `id`, `kind` | Required. IDs use `MEM-<kind>-<8hex>`. State IDs use the first eight hex digits of the SHA-256 of the key. |
| `statement` | Required. 1–600 characters. Long state values need a gist or explicit waiver. |
| `status` | Required. `active` or `deprecated`. |
| `verified_at`, `created_at` | Required. Calendar date and UTC timestamp, respectively. |
| `valid_until` | Optional date. Ranked recall includes the record through that date. |
| `supersedes` | Optional predecessor ID. |
| `rationale`, `gist`, `detail` | Optional explanation, single-line summary (140 chars), and additional details (4,000 chars, knowledge only). |
| `applies_to` | Optional object with lists of `paths` and `commands`. |
| `source` | Optional object with string values for `task_id`, `run_id`, `url`, or `note`. |
| `refs` | Optional list of free-form reference strings. |
| `applies_when`, `not_when` | Optional applicability conditions for gotchas and procedures. |
| `key`, `ref`, `project`, `close_when` | State key (required for state) and optional reference, project, and closing condition. |
| `item_kind`, `evidence`, `origin`, `closed_reason` | Optional state metadata. Closing reasons accompany deprecated rows. |

Writes reject text matching common secret patterns. Ranked recall supports
English terms, technical identifiers, and CJK bigrams.

## Config

The data directory is `DEJAVU_HOME`, then `$XDG_DATA_HOME/dejavu`, then
`~/.local/share/dejavu`. Set `DEJAVU_CONFIG` to select a file explicitly.
Otherwise the package checks `dejavu.toml` and then `dejavu.json` in the data
directory. JSON works with the standard library. Install `agent-dejavu[toml]`
for TOML support on Python 3.9 and 3.10.

| Config key | Default | Environment override |
| --- | --- | --- |
| `home` | Data directory resolved above | `DEJAVU_HOME` |
| `store_dir` | `records` under home | `DEJAVU_STORE_DIR` |
| `metrics_dir` | `metrics` under home | `DEJAVU_METRICS_DIR` |
| `context_dir` | `context` under home | |
| `reference_root` | Home | `DEJAVU_REFERENCE_ROOT` |
| `tz` | System local time, with UTC fallback | `DEJAVU_TZ` |
| `locale` | `en` | `DEJAVU_LOCALE` (use `ja` for Japanese recall markers) |
| `auto_commit` | `false` | `DEJAVU_AUTO_COMMIT=1` |

Relative directory paths in config are based on home. The global
`--store-dir PATH` flag selects a store for a single invocation.
Set `auto_commit` to true to commit changed ledgers when the store is in a Git
working tree. For local path checks with `dejavu suspect`, set
`DEJAVU_REFERENCE_ROOT` to the project root.

## Roadmap

- Semantic search with embeddings
- Claude Code and Codex hooks
- MCP server

License: MIT.
