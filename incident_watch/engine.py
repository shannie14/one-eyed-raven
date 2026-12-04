"""One polling pass: fetch -> classify -> cluster -> corroborate -> alert."""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from . import notify, sources
from .classify import Classifier, jaccard, tokens
from .config import Config
from .store import Store

log = logging.getLogger(__name__)

SIMILARITY_THRESHOLD = 0.25


@dataclass
class RunStats:
    fetched: int = 0
    new: int = 0
    matched: int = 0
    feed_errors: list[str] = field(default_factory=list)
    alerts: list[str] = field(default_factory=list)


class Engine:
    def __init__(self, cfg: Config, store: Store):
        self.cfg = cfg
        self.store = store
        self.clf = Classifier(cfg)
        self.trusted_domains = [t["domain"].lower() for t in cfg.trusted_sources]
        a = cfg.alerting
        self.min_sources = int(a["min_distinct_sources"])
        self.require_trusted = bool(a["require_trusted_sources"])
        self.window = timedelta(hours=float(a["cluster_window_hours"]))
        self.max_age = timedelta(hours=float(a["max_item_age_hours"]))
        self.update_after = int(a["update_after_new_sources"])

    def is_trusted(self, domain: str) -> bool:
        d = domain.lower()
        return any(d == t or d.endswith("." + t) for t in self.trusted_domains)

    # ---------------------------------------------------------------------
    def classify(self, item: sources.Item) -> tuple[list[str], list[str]]:
        """Return (regions, categories); empty lists mean 'not relevant'."""
        text = item.text
        if self.clf.is_excluded(item.title):
            return [], []
        categories = list(dict.fromkeys(item.category_hint + self.clf.categories_for(text)))
        if not categories:
            return [], []
        regions = self.clf.regions_for(text)
        if not regions and item.region_hint and item.trust_region_hint:
            if not self.clf.region_excluded(item.region_hint, text):
                regions = [item.region_hint]
        return regions, categories

    def assign_cluster(self, region: str, categories: list[str], item: sources.Item) -> int:
        toks = tokens(item.title)
        best, best_score = None, -1.0
        for c in self.store.open_clusters(region, item.published - self.window):
            if abs(item.published - c.last_seen) > self.window and abs(item.published - c.first_seen) > self.window:
                continue
            overlap = bool(set(categories) & set(c.categories))
            sim = jaccard(toks, c.tokens)
            if not overlap and sim < SIMILARITY_THRESHOLD:
                continue
            score = sim + (1.0 if overlap else 0.0)
            if score > best_score:
                best, best_score = c, score
        if best is None:
            return self.store.create_cluster(region, categories, toks, item.published)
        self.store.extend_cluster(best, categories, toks, item.published)
        return best.id

    def source_count(self, cluster_id: int) -> int:
        items = self.store.cluster_items(cluster_id)
        domains = {i.source_domain for i in items if i.trusted or not self.require_trusted}
        return len(domains)

    # ---------------------------------------------------------------------
    def run_once(self, *, dry_run: bool = False) -> RunStats:
        stats = RunStats()
        now = datetime.now(timezone.utc)
        results = sources.fetch_all(self.cfg)
        touched: set[int] = set()

        for res in results:
            if res.error:
                stats.feed_errors.append(f"{res.name}: {res.error}")
            for item in res.items:
                stats.fetched += 1
                if self.store.has_item(item.uid):
                    continue
                stats.new += 1
                trusted = self.is_trusted(item.source_domain)
                if now - item.published > self.max_age:
                    self.store.add_item(item, status="ignored", trusted=trusted, regions=[], categories=[])
                    continue
                regions, categories = self.classify(item)
                if not regions:
                    self.store.add_item(item, status="ignored", trusted=trusted, regions=[], categories=[])
                    continue
                stats.matched += 1
                self.store.add_item(item, status="matched", trusted=trusted, regions=regions, categories=categories)
                log.info("Match [%s] %s | %s (%s)", ",".join(regions), ",".join(categories),
                         item.title, item.source_domain)
                for region in regions:
                    cid = self.assign_cluster(region, categories, item)
                    self.store.link_item(cid, item.uid)
                    touched.add(cid)

        for cid in sorted(touched):
            self._maybe_alert(cid, dry_run, stats)

        self.store.prune(int(self.cfg.alerting["prune_days"]))
        if dry_run:
            self.store.conn.rollback()  # dry runs leave no trace, so they can be repeated
        else:
            self.store.commit()
        return stats

    def _maybe_alert(self, cid: int, dry_run: bool, stats: RunStats) -> None:
        cluster = self.store.get_cluster(cid)
        count = self.source_count(cid)
        if cluster.alerted_at is None:
            if count < self.min_sources:
                log.debug("Cluster %d (%s) has %d/%d sources; waiting", cid, cluster.region, count, self.min_sources)
                return
            kind = "initial"
        elif self.update_after > 0 and count >= cluster.alerted_sources + self.update_after:
            kind = "update"
        else:
            return

        items = self.store.cluster_items(cid)
        subject, text, html_body = notify.render_alert(
            kind=kind,
            region=cluster.region,
            labels=[self.clf.label(c) for c in cluster.categories],
            items=items,
            trusted_count=count,
            prefix=self.cfg.email.get("subject_prefix", "[One-Eyed Raven]"),
        )
        if dry_run:
            print("=" * 72)
            print("DRY RUN — would email:", subject)
            print(text)
        else:
            try:
                notify.send_email(self.cfg, subject, text, html_body)
            except Exception as e:  # leave un-alerted so the next run retries
                log.error("Failed to send alert for cluster %d: %s", cid, e)
                return
            log.info("Sent %s alert: %s", kind, subject)
        self.store.mark_alerted(cid, count, subject, kind, dry_run)
        stats.alerts.append(subject)
