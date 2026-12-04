"""Persistent state: seen items, incident clusters, and alert history."""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
    uid           TEXT PRIMARY KEY,
    title         TEXT NOT NULL,
    link          TEXT,
    source_name   TEXT,
    source_domain TEXT,
    trusted       INTEGER NOT NULL DEFAULT 0,
    feed_name     TEXT,
    published_at  TEXT NOT NULL,
    fetched_at    TEXT NOT NULL,
    status        TEXT NOT NULL,        -- matched | ignored
    regions       TEXT,                 -- JSON list
    categories    TEXT                  -- JSON list
);
CREATE INDEX IF NOT EXISTS idx_items_published ON items(published_at);

CREATE TABLE IF NOT EXISTS clusters (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    region           TEXT NOT NULL,
    categories       TEXT NOT NULL,     -- JSON list (union of members)
    tokens           TEXT NOT NULL,     -- JSON list (union of headline tokens)
    first_seen       TEXT NOT NULL,
    last_seen        TEXT NOT NULL,
    alerted_at       TEXT,
    alerted_sources  INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_clusters_region ON clusters(region, last_seen);

CREATE TABLE IF NOT EXISTS cluster_items (
    cluster_id INTEGER NOT NULL REFERENCES clusters(id) ON DELETE CASCADE,
    item_uid   TEXT NOT NULL REFERENCES items(uid) ON DELETE CASCADE,
    PRIMARY KEY (cluster_id, item_uid)
);

CREATE TABLE IF NOT EXISTS alerts (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    cluster_id INTEGER NOT NULL,
    sent_at    TEXT NOT NULL,
    kind       TEXT NOT NULL,           -- initial | update
    subject    TEXT NOT NULL,
    dry_run    INTEGER NOT NULL DEFAULT 0
);
"""

POSTGRES_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS items (
        uid TEXT PRIMARY KEY,
        title TEXT NOT NULL,
        link TEXT,
        source_name TEXT,
        source_domain TEXT,
        trusted INTEGER NOT NULL DEFAULT 0,
        feed_name TEXT,
        published_at TEXT NOT NULL,
        fetched_at TEXT NOT NULL,
        status TEXT NOT NULL,
        regions TEXT,
        categories TEXT
    )""",
    "CREATE INDEX IF NOT EXISTS idx_items_published ON items(published_at)",
    """CREATE TABLE IF NOT EXISTS clusters (
        id BIGSERIAL PRIMARY KEY,
        region TEXT NOT NULL,
        categories TEXT NOT NULL,
        tokens TEXT NOT NULL,
        first_seen TEXT NOT NULL,
        last_seen TEXT NOT NULL,
        alerted_at TEXT,
        alerted_sources INTEGER NOT NULL DEFAULT 0
    )""",
    "CREATE INDEX IF NOT EXISTS idx_clusters_region ON clusters(region, last_seen)",
    """CREATE TABLE IF NOT EXISTS cluster_items (
        cluster_id BIGINT NOT NULL REFERENCES clusters(id) ON DELETE CASCADE,
        item_uid TEXT NOT NULL REFERENCES items(uid) ON DELETE CASCADE,
        PRIMARY KEY (cluster_id, item_uid)
    )""",
    """CREATE TABLE IF NOT EXISTS alerts (
        id BIGSERIAL PRIMARY KEY,
        cluster_id BIGINT NOT NULL,
        sent_at TEXT NOT NULL,
        kind TEXT NOT NULL,
        subject TEXT NOT NULL,
        dry_run INTEGER NOT NULL DEFAULT 0
    )""",
)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def parse_iso(s: str) -> datetime:
    return datetime.fromisoformat(s)


@dataclass
class Cluster:
    id: int
    region: str
    categories: list[str]
    tokens: set[str]
    first_seen: datetime
    last_seen: datetime
    alerted_at: datetime | None
    alerted_sources: int


@dataclass
class ClusterItem:
    title: str
    link: str
    source_name: str
    source_domain: str
    trusted: bool
    published_at: datetime


class Store:
    def __init__(self, path: Path | str):
        self._postgres = isinstance(path, str) and path.startswith(("postgres://", "postgresql://"))
        if self._postgres:
            import psycopg
            from psycopg.rows import dict_row

            self.conn = psycopg.connect(path, row_factory=dict_row)
            for statement in POSTGRES_SCHEMA:
                self.conn.execute(statement)
            return

        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path))
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.executescript(SCHEMA)

    def _execute(self, query: str, params: tuple = ()):
        if self._postgres:
            query = query.replace("?", "%s")
        return self.conn.execute(query, params)

    def close(self) -> None:
        self.conn.close()

    def commit(self) -> None:
        self.conn.commit()

    # -- items -------------------------------------------------------------
    def has_item(self, uid: str) -> bool:
        return self._execute("SELECT 1 FROM items WHERE uid = ?", (uid,)).fetchone() is not None

    def add_item(self, item, *, status: str, trusted: bool, regions: list[str], categories: list[str]) -> None:
        self._execute(
            """INSERT INTO items
               (uid, title, link, source_name, source_domain, trusted, feed_name,
                published_at, fetched_at, status, regions, categories)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING""",
            (item.uid, item.title, item.link, item.source_name, item.source_domain, int(trusted),
             item.feed_name, iso(item.published), iso(datetime.now(timezone.utc)), status,
             json.dumps(regions), json.dumps(categories)),
        )

    # -- clusters ----------------------------------------------------------
    def _row_to_cluster(self, row) -> Cluster:
        return Cluster(
            id=row["id"],
            region=row["region"],
            categories=json.loads(row["categories"]),
            tokens=set(json.loads(row["tokens"])),
            first_seen=parse_iso(row["first_seen"]),
            last_seen=parse_iso(row["last_seen"]),
            alerted_at=parse_iso(row["alerted_at"]) if row["alerted_at"] else None,
            alerted_sources=row["alerted_sources"],
        )

    def open_clusters(self, region: str, since: datetime) -> list[Cluster]:
        rows = self._execute(
            "SELECT * FROM clusters WHERE region = ? AND last_seen >= ? ORDER BY last_seen DESC",
            (region, iso(since)),
        ).fetchall()
        return [self._row_to_cluster(r) for r in rows]

    def get_cluster(self, cluster_id: int) -> Cluster:
        row = self._execute("SELECT * FROM clusters WHERE id = ?", (cluster_id,)).fetchone()
        return self._row_to_cluster(row)

    def create_cluster(self, region: str, categories: list[str], tokens: set[str], seen: datetime) -> int:
        query = """INSERT INTO clusters (region, categories, tokens, first_seen, last_seen)
                   VALUES (?,?,?,?,?)"""
        if self._postgres:
            query += " RETURNING id"
        cur = self._execute(
            query,
            (region, json.dumps(sorted(set(categories))), json.dumps(sorted(tokens)), iso(seen), iso(seen)),
        )
        if self._postgres:
            return int(cur.fetchone()["id"])
        return int(cur.lastrowid)

    def extend_cluster(self, c: Cluster, categories: list[str], tokens: set[str], seen: datetime) -> None:
        cats = sorted(set(c.categories) | set(categories))
        toks = sorted(c.tokens | tokens)
        first = min(c.first_seen, seen)
        last = max(c.last_seen, seen)
        self._execute(
            "UPDATE clusters SET categories=?, tokens=?, first_seen=?, last_seen=? WHERE id=?",
            (json.dumps(cats), json.dumps(toks), iso(first), iso(last), c.id),
        )

    def link_item(self, cluster_id: int, uid: str) -> None:
        self._execute(
            "INSERT INTO cluster_items (cluster_id, item_uid) VALUES (?,?) ON CONFLICT DO NOTHING",
            (cluster_id, uid),
        )

    def cluster_items(self, cluster_id: int) -> list[ClusterItem]:
        rows = self._execute(
            """SELECT i.* FROM items i JOIN cluster_items ci ON ci.item_uid = i.uid
               WHERE ci.cluster_id = ? ORDER BY i.published_at ASC""",
            (cluster_id,),
        ).fetchall()
        return [
            ClusterItem(r["title"], r["link"], r["source_name"], r["source_domain"], bool(r["trusted"]),
                        parse_iso(r["published_at"]))
            for r in rows
        ]

    def mark_alerted(self, cluster_id: int, sources: int, subject: str, kind: str, dry_run: bool) -> None:
        now = iso(datetime.now(timezone.utc))
        self._execute(
            "UPDATE clusters SET alerted_at = COALESCE(alerted_at, ?), alerted_sources = ? WHERE id = ?",
            (now, sources, cluster_id),
        )
        self._execute(
            "INSERT INTO alerts (cluster_id, sent_at, kind, subject, dry_run) VALUES (?,?,?,?,?)",
            (cluster_id, now, kind, subject, int(dry_run)),
        )

    def recent_clusters(self, hours: float) -> list[Cluster]:
        since = iso(datetime.now(timezone.utc) - timedelta(hours=hours))
        rows = self._execute(
            "SELECT * FROM clusters WHERE last_seen >= ? ORDER BY last_seen DESC", (since,)
        ).fetchall()
        return [self._row_to_cluster(r) for r in rows]

    def prune(self, days: int) -> None:
        cutoff = iso(datetime.now(timezone.utc) - timedelta(days=days))
        self._execute("DELETE FROM clusters WHERE last_seen < ?", (cutoff,))
        self._execute(
            "DELETE FROM items WHERE fetched_at < ? AND uid NOT IN (SELECT item_uid FROM cluster_items)",
            (cutoff,),
        )
