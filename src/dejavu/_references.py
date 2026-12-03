"""Inspect local references without making network requests."""

from __future__ import annotations

import re
from pathlib import Path

from ._persistence import _current_view
from .config import load_config

_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")


def record_path_refs(record: dict) -> list[str]:
    """Return explicit path references and exclude URLs and patterns."""
    paths = set((record.get("applies_to") or {}).get("paths", []))
    explicit = [record.get("ref"), *(record.get("refs") or [])]
    for value in explicit:
        if value and ("/" in value or Path(value).suffix):
            paths.add(value)
    return sorted(value for value in paths
                  if value and not _SCHEME.match(value) and not any(c in value for c in "*?[\x00"))


def suspect_records(store_dir: Path, root: Path | None = None, *, records=None) -> list[dict]:
    """Report active knowledge with local references that no longer resolve."""
    root = root if root is not None else load_config().reference_root
    if records is None:
        records = _current_view(store_dir).values()
    suspects = []
    for record in records:
        if record["status"] != "active" or record["kind"] == "event":
            continue
        missing = [path for path in record_path_refs(record) if not (root / path).exists()]
        if missing:
            suspects.append({"id": record["id"], "kind": record["kind"],
                             "reason": "path_missing", "paths": missing})
    return sorted(suspects, key=lambda item: item["id"])
