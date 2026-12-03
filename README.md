# agent-dejavu

**Give coding agents a memory for mistakes they’ve already made.** Save a lesson
once, then let agent-dejavu remind Claude Code or Codex when it’s about to run a
matching command or edit a matching file. Claude Code can also recall lessons
after a shell failure. Your records live in local JSONL files. The package
supports Python 3.9 or newer on macOS and Linux.

## How it works

1. Record the lesson with `dejavu add`. Give it a short `--gist` and put the full explanation in `--statement`.
2. Anchor it to a command with `--command` or to an edit target with `--path`. Repeat either flag for multiple anchors.
3. A hook injects the gist and a record ID before a matching command or edit, or after a relevant Bash error in Claude Code. At session start, the hook can also surface active state and dated pending items.

Command anchors match consecutive tokens. Use `re:` for a regular expression.
Path anchors accept globs such as `src/migrations/*.py`.

## Claude Code setup

1. Install the package.

   ```sh
   pip install agent-dejavu
   ```

2. Generate the settings and paste the `hooks` block into `.claude/settings.json`. Merge it with any existing hooks.

   ```sh
   dejavu hooks print-config claude
   ```

3. Add a lesson.

   ```sh
   dejavu add --kind gotcha --command 'pytest -k' \
     --gist 'Quote pytest -k expressions containing spaces.' \
     --statement 'Pass the entire pytest -k selection as one argument. Without quotes, pytest treats trailing words as file paths.'
   ```

## Codex CLI setup

With agent-dejavu installed and `dejavu-hook` on PATH, run
`dejavu hooks print-config codex`. Paste the generated JSON into
`~/.codex/hooks.json` or the project’s `.codex/hooks.json`, merging any existing
hooks. Start Codex and review and trust the hooks through `/hooks`.
See the [Codex hooks guide](https://learn.chatgpt.com/docs/hooks) for config discovery and trust.

## Example session

```text
Agent proposes: pytest -k foo bar
Hook context:
  - [gotcha MEM-gotcha-00000001] Quote pytest -k expressions containing spaces.
  details: dejavu get MEM-gotcha-00000001
Agent revises: pytest -k 'foo and bar'
```

For an edit reminder, record a gotcha with a path anchor.

```sh
dejavu add --kind gotcha --path 'src/migrations/*.py' \
  --gist 'Create a new migration for schema changes.' \
  --statement 'Keep applied migrations intact. Add a new migration so existing databases receive the change.'
```

Run `dejavu hooks doctor` to check the store, runtime directory, configured
embedder, and Bash delivery. Try the synthetic examples with
`dejavu --store-dir examples/records list`.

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
| `cache_dir` | `cache` under home | `DEJAVU_CACHE_DIR` |
| `runtime_dir` | `runtime` under home | `DEJAVU_RUNTIME_DIR` |
| `hook_max_records` | `3` | |
| `hook_max_chars` | `1200` | |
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

## Semantic search

`dejavu search QUERY [-k N] [--json]` combines embeddings with BM25 to rank
active, unexpired records. It uses lexical ranking and writes a warning to
stderr when embeddings are disabled or unavailable. `--json` emits an object
with a `records` array of scored hits. Run `dejavu index` to warm the cache and
see how many vectors were added or reused. Searches also fill missing entries.

With Ollama installed, start `ollama serve` in a terminal, then run:

```sh
ollama pull nomic-embed-text
export DEJAVU_EMBEDDER=ollama
dejavu index
dejavu search 'pytest selection expression'
```

Ollama uses `http://127.0.0.1:11434` and `nomic-embed-text` by default. To let
dejavu attempt to launch a local server after a refused connection, set
`ollama_autostart` to `true` in the config file. The next invocation can use
the server once it is ready.

For an OpenAI-compatible provider, set `DEJAVU_EMBEDDER=openai` and supply
`DEJAVU_EMBED_API_KEY` or `OPENAI_API_KEY` in the environment. The defaults are
`https://api.openai.com` and `text-embedding-3-small`. Set
`DEJAVU_EMBED_BASE_URL` and `DEJAVU_EMBED_MODEL` for another compatible endpoint.
The provider receives record text for indexing and the query text for search.

Try the deterministic token-hashing demo offline:

```sh
DEJAVU_EMBEDDER=fake dejavu --store-dir examples/records search 'pytest selection expression'
```

| Config key | Default | Environment override |
| --- | --- | --- |
| `embedder` | `none` | `DEJAVU_EMBEDDER` |
| `embed_model` | Provider default | `DEJAVU_EMBED_MODEL` |
| `embed_base_url` | Provider default | `DEJAVU_EMBED_BASE_URL` |
| `ollama_autostart` | `false` | |
| `min_store_size` | `20` | |
| `search_min_score` | `2.5` | |
| `bm25_weight` | `0.2` | |
| `bm25_z_cap` | `6.0` | |
| `hub_alpha` | `0.25` | |

Below `min_store_size`, search combines raw cosine and BM25 scores. Larger
stores use z-scores and apply `search_min_score` (set it to `0` to disable the
floor). Install `agent-dejavu[semantic]` for the optional NumPy hub penalty,
which downweights records that frequently appear among sampled neighbors.

## MCP server

Install the package and make sure `dejavu-mcp` is on your client's PATH. The
server uses newline-delimited JSON-RPC over stdio and inherits the same
configuration as the CLI. It exposes `memory_search` with `query` and optional
`k`, and `memory_get` with an `id` that can also be a state key.

Register with Claude Code:

```sh
claude mcp add dejavu -- dejavu-mcp
```

For clients that use an MCP JSON configuration:

```json
{
  "mcpServers": {
    "dejavu": {
      "command": "dejavu-mcp",
      "args": []
    }
  }
}
```

## FAQ

**Where does my data go?** Records, hook session state, and hook error logs stay
on disk. Default recall runs locally. When you configure a remote embedding
provider, it receives record text and lookup queries, including relevant
command and error text for Claude Bash failure recall.

**Can I disable hooks?** Set `DEJAVU_HOOKS=off` in the agent’s environment or
remove the hook entries. Set `DEJAVU_HOOKS_QUIET=1` in a worker or sub-agent
environment to suppress delivery there.

**Why did a reminder stop appearing?** A record version is delivered once per
session. Editing the record permits another delivery. Session state expires
after seven days of inactivity.

License: MIT.
