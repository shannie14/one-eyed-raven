"""Protected HTTP endpoint for Vercel scheduled polling."""
from __future__ import annotations

import hmac
import logging
import os
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request

from .config import load_config
from .engine import Engine
from .notify import email_settings
from .store import Store

log = logging.getLogger(__name__)
app = FastAPI()


@app.get("/api/cron")
def run_scheduled_check(request: Request) -> dict:
    secret = os.environ.get("CRON_SECRET")
    if not secret:
        raise HTTPException(status_code=500, detail="CRON_SECRET is not configured")
    if not hmac.compare_digest(request.headers.get("authorization", ""), f"Bearer {secret}"):
        raise HTTPException(status_code=401, detail="Unauthorized")

    database_url = os.environ.get("DATABASE_URL")
    if not database_url or not database_url.startswith(("postgres://", "postgresql://")):
        raise HTTPException(status_code=500, detail="DATABASE_URL must be a Neon PostgreSQL connection string")

    cfg = load_config(Path(__file__).resolve().parent.parent / "config.yaml")
    email = email_settings(cfg)
    if not all((email["host"], email["user"], email["password"], email["to"])):
        raise HTTPException(status_code=500, detail="SMTP environment settings are incomplete")

    store = Store(cfg.database)
    try:
        stats = Engine(cfg, store).run_once()
    finally:
        store.close()

    for error in stats.feed_errors:
        log.warning("Source failed: %s", error)

    return {
        "fetched": stats.fetched,
        "new": stats.new,
        "matched": stats.matched,
        "alerts": len(stats.alerts),
        "feed_errors": stats.feed_errors,
    }
