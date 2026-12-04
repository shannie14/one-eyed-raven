"""Load and validate the YAML config, plus an optional .env next to it."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml


class ConfigError(Exception):
    pass


@dataclass
class Config:
    path: Path
    raw: dict[str, Any]
    alerting: dict[str, Any] = field(default_factory=dict)
    email: dict[str, Any] = field(default_factory=dict)
    http: dict[str, Any] = field(default_factory=dict)
    regions: list[dict[str, Any]] = field(default_factory=list)
    categories: dict[str, dict[str, Any]] = field(default_factory=dict)
    exclusions: list[str] = field(default_factory=list)
    trusted_sources: list[dict[str, str]] = field(default_factory=list)
    google_news: dict[str, Any] = field(default_factory=dict)
    nws: dict[str, Any] = field(default_factory=dict)
    feeds: list[dict[str, Any]] = field(default_factory=list)
    database: Path | str = Path("incident_watch.db")

    @property
    def base_dir(self) -> Path:
        return self.path.parent


ALERTING_DEFAULTS = {
    "min_distinct_sources": 2,
    "require_trusted_sources": True,
    "cluster_window_hours": 6,
    "max_item_age_hours": 6,
    "update_after_new_sources": 3,
    "prune_days": 30,
}
HTTP_DEFAULTS = {
    "timeout_seconds": 20,
    "user_agent": "one-eyed-raven/0.1",
    "max_workers": 8,
}


def load_dotenv(path: Path) -> None:
    """Minimal .env loader: KEY=VALUE lines; existing env vars win."""
    if not path.is_file():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key.strip(), value)


def load_config(path: str | Path) -> Config:
    path = Path(path).expanduser().resolve()
    if not path.is_file():
        raise ConfigError(f"Config file not found: {path}")
    raw = yaml.safe_load(path.read_text()) or {}
    # A local .env (next to config.yaml) wins, then any shared env_file(s).
    load_dotenv(path.parent / ".env")
    env_files = raw.get("env_file") or []
    for f in [env_files] if isinstance(env_files, str) else env_files:
        p = Path(f).expanduser()
        p = p if p.is_absolute() else path.parent / p
        if not p.is_file():
            raise ConfigError(f"env_file not found: {p}")
        load_dotenv(p)

    cfg = Config(path=path, raw=raw)
    cfg.alerting = {**ALERTING_DEFAULTS, **(raw.get("alerting") or {})}
    cfg.email = raw.get("email") or {}
    cfg.http = {**HTTP_DEFAULTS, **(raw.get("http") or {})}
    cfg.regions = raw.get("regions") or []
    cfg.categories = raw.get("categories") or {}
    cfg.exclusions = raw.get("exclusions") or []
    cfg.trusted_sources = raw.get("trusted_sources") or []
    cfg.google_news = raw.get("google_news") or {}
    cfg.nws = raw.get("nws") or {}
    cfg.feeds = raw.get("feeds") or []

    database_url = os.environ.get("DATABASE_URL")
    if database_url:
        cfg.database = database_url
    else:
        db = Path(raw.get("database") or "incident_watch.db").expanduser()
        cfg.database = db if db.is_absolute() else (path.parent / db)

    _validate(cfg)
    return cfg


def _validate(cfg: Config) -> None:
    if not cfg.regions:
        raise ConfigError("At least one region is required.")
    for r in cfg.regions:
        if not r.get("name") or not r.get("aliases"):
            raise ConfigError(f"Region needs 'name' and 'aliases': {r}")
    if not cfg.categories:
        raise ConfigError("At least one category is required.")
    for key, c in cfg.categories.items():
        if not c.get("patterns"):
            raise ConfigError(f"Category '{key}' has no patterns.")
    for event, cat in (cfg.nws.get("events") or {}).items():
        if cat not in cfg.categories:
            raise ConfigError(f"NWS event '{event}' maps to unknown category '{cat}'.")
    if int(cfg.alerting["min_distinct_sources"]) < 1:
        raise ConfigError("alerting.min_distinct_sources must be >= 1")
