# Changelog

## 0.3.0 (unreleased)

- Added Claude Code and Codex CLI hooks for command and edit recall, session briefs, and Claude Bash failure recall.
- Added configurable delivery budgets, per-session deduplication, and a deadline for semantic failure recall.
- Added `dejavu-hook`, `dejavu hooks print-config`, and `dejavu hooks doctor`.

## 0.2.0

- Added hybrid semantic search, incremental embedding caches, and lexical fallback.
- Added Ollama, OpenAI-compatible, and offline hashing providers with an optional NumPy extra.
- Added `dejavu index`, `dejavu search`, and the `dejavu-mcp` stdio server.

## 0.1.0

- Added a local JSONL store with schema validation, lock-protected writes, and record history.
- Added the Python API and `dejavu` CLI with lexical recall and keyed state.
- Added JSON and optional TOML configuration, English and Japanese recall markers, and opt-in Git commits.
