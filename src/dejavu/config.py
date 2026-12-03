"""Resolve settings from environment variables, a config file, and defaults."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import date, datetime, timezone
from importlib import import_module
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


@dataclass(frozen=True)
class Config:
    home: Path
    store_dir: Path
    metrics_dir: Path
    context_dir: Path
    reference_root: Path
    tz: str | None
    locale: str
    auto_commit: bool
    cache_dir: Path
    runtime_dir: Path
    hook_max_records: int = 3
    hook_max_chars: int = 1200
    embedder: str = "none"
    embed_model: str | None = None
    embed_base_url: str | None = None
    ollama_autostart: bool = False
    min_store_size: int = 20
    search_min_score: float = 2.5
    bm25_weight: float = 0.2
    bm25_z_cap: float = 6.0
    hub_alpha: float = 0.25


def _read_config(path):
    if path is None:
        return {}
    if path.suffix.lower() == ".json":
        data = json.loads(path.read_text(encoding="utf-8"))
    elif path.suffix.lower() == ".toml":
        try:
            reader = import_module("tomllib")
        except ModuleNotFoundError:
            try:
                reader = import_module("tomli")
            except ModuleNotFoundError as exc:
                raise ValueError(f"Cannot read {path}: install agent-dejavu[toml] or use JSON") from exc
        with path.open("rb") as stream:
            data = reader.load(stream)
    else:
        raise ValueError(f"Unsupported config format: {path}")
    if not isinstance(data, dict):
        raise ValueError(f"Config must contain an object: {path}")
    return data


def default_home() -> Path:
    xdg = os.environ.get("XDG_DATA_HOME")
    return Path(xdg).expanduser() / "dejavu" if xdg else Path.home() / ".local/share/dejavu"


def load_config() -> Config:
    """Read current settings. A missing tz uses the system local zone."""
    env_home = os.environ.get("DEJAVU_HOME")
    home = Path(env_home).expanduser() if env_home else default_home()
    explicit = os.environ.get("DEJAVU_CONFIG")
    path = Path(explicit).expanduser() if explicit else next(
        (home / name for name in ("dejavu.toml", "dejavu.json") if (home / name).is_file()), None
    )
    data = _read_config(path)
    if not env_home and "home" in data:
        home = default_home() / Path(data["home"]).expanduser()

    def location(key, default):
        override = os.environ.get("DEJAVU_" + key.upper()) if key != "context_dir" else None
        return Path(override).expanduser() if override else home / Path(data.get(key, default)).expanduser()

    def hook_limit(key, default):
        value = data.get(key, default)
        if type(value) is not int or value < 0:
            raise ValueError(f"{key} must be a nonnegative integer")
        return value

    commit_override = os.environ.get("DEJAVU_AUTO_COMMIT")
    return Config(
        home=home,
        cache_dir=location("cache_dir", "cache"),
        runtime_dir=location("runtime_dir", "runtime"),
        hook_max_records=hook_limit("hook_max_records", 3),
        hook_max_chars=hook_limit("hook_max_chars", 1200),
        embedder=os.environ.get("DEJAVU_EMBEDDER") or data.get("embedder", "none"),
        embed_model=os.environ.get("DEJAVU_EMBED_MODEL") or data.get("embed_model"),
        embed_base_url=os.environ.get("DEJAVU_EMBED_BASE_URL") or data.get("embed_base_url"),
        ollama_autostart=data.get("ollama_autostart") is True,
        min_store_size=data.get("min_store_size", 20),
        search_min_score=data.get("search_min_score", 2.5),
        bm25_weight=data.get("bm25_weight", 0.2),
        bm25_z_cap=data.get("bm25_z_cap", 6.0),
        hub_alpha=data.get("hub_alpha", 0.25),
        store_dir=location("store_dir", "records"),
        metrics_dir=location("metrics_dir", "metrics"),
        context_dir=location("context_dir", "context"),
        reference_root=location("reference_root", "."),
        tz=os.environ.get("DEJAVU_TZ") or data.get("tz"),
        locale=os.environ.get("DEJAVU_LOCALE") or data.get("locale", "en"),
        auto_commit=commit_override == "1" if commit_override is not None else data.get("auto_commit") is True,
    )


def workspace_today() -> date:
    zone = load_config().tz
    try:
        if zone:
            return datetime.now(ZoneInfo(zone)).date()
        return datetime.now().astimezone().date()
    except (ZoneInfoNotFoundError, ValueError, OSError, OverflowError):
        return datetime.now(timezone.utc).date()
