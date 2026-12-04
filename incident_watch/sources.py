"""Fetch items from public sources: Google News RSS, outlet RSS, NWS alerts."""
from __future__ import annotations

import calendar
import hashlib
import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable
from urllib.parse import quote_plus, urlparse

import feedparser
import requests

from .classify import clean_text
from .config import Config

log = logging.getLogger(__name__)


@dataclass
class Item:
    title: str
    link: str
    summary: str
    published: datetime
    source_name: str
    source_domain: str
    feed_name: str
    region_hint: str | None = None
    trust_region_hint: bool = False
    category_hint: list[str] = field(default_factory=list)

    @property
    def text(self) -> str:
        return f"{self.title}. {self.summary[:400]}"

    @property
    def uid(self) -> str:
        # Same outlet + same headline = same item, even if seen via Google News and directly.
        key = f"{self.source_domain}|{self.title.lower().strip()}"
        return hashlib.sha1(key.encode()).hexdigest()


@dataclass
class FeedResult:
    name: str
    url: str
    items: list[Item]
    error: str | None = None


def normalize_domain(url_or_host: str) -> str:
    host = urlparse(url_or_host).netloc if "//" in url_or_host else url_or_host
    host = host.lower().split(":")[0]
    return host[4:] if host.startswith("www.") else host


def _entry_time(entry) -> datetime:
    for attr in ("published_parsed", "updated_parsed"):
        t = getattr(entry, attr, None) or entry.get(attr)
        if t:
            return datetime.fromtimestamp(calendar.timegm(t), tz=timezone.utc)
    return datetime.now(timezone.utc)


def google_news_url(region: dict, keywords: list[str]) -> str:
    terms = region.get("search_terms") or [region["name"]]
    q = "(" + " OR ".join(f'"{t}"' for t in terms) + ")"
    if keywords:
        q += " (" + " OR ".join(keywords) + ")"
    q += " when:1d"
    return f"https://news.google.com/rss/search?q={quote_plus(q)}&hl=en-US&gl=US&ceid=US:en"


def nws_url(region: dict) -> str:
    return f"https://api.weather.gov/alerts/active?point={region['lat']},{region['lon']}"


def _get(session: requests.Session, url: str, timeout: float, accept: str | None = None) -> requests.Response:
    headers = {"Accept": accept} if accept else {}
    resp = session.get(url, timeout=timeout, headers=headers)
    resp.raise_for_status()
    return resp


def fetch_rss(session, timeout, name, url, *, google=False, region_hint=None, trust_hint=False) -> FeedResult:
    try:
        resp = _get(session, url, timeout)
    except requests.RequestException as e:
        return FeedResult(name, url, [], error=str(e))
    parsed = feedparser.parse(resp.content)
    if parsed.bozo and not parsed.entries:
        return FeedResult(name, url, [], error=f"unparseable feed: {parsed.get('bozo_exception')}")

    feed_domain = normalize_domain(url)
    items = []
    for e in parsed.entries:
        title = clean_text(e.get("title"))
        link = e.get("link", "")
        if not title:
            continue
        if google:
            src = e.get("source") or {}
            source_name = src.get("title") or "Unknown"
            source_domain = normalize_domain(src.get("href") or "") or "news.google.com"
            suffix = f" - {source_name}"
            if title.endswith(suffix):
                title = title[: -len(suffix)].strip()
            summary = ""  # Google's description only repeats the headline
        else:
            source_name = name
            source_domain = normalize_domain(link) if link else feed_domain
            summary = clean_text(e.get("summary") or e.get("description"))
        items.append(
            Item(
                title=title,
                link=link,
                summary=summary,
                published=_entry_time(e),
                source_name=source_name,
                source_domain=source_domain,
                feed_name=name,
                region_hint=region_hint,
                trust_region_hint=trust_hint,
            )
        )
    return FeedResult(name, url, items)


def fetch_nws(session, timeout, region: dict, events: dict[str, str]) -> FeedResult:
    name = f"NWS {region['name']}"
    url = nws_url(region)
    try:
        data = _get(session, url, timeout, accept="application/geo+json").json()
    except (requests.RequestException, ValueError) as e:
        return FeedResult(name, url, [], error=str(e))
    items = []
    for feat in data.get("features", []):
        p = feat.get("properties", {})
        event = p.get("event", "")
        if event not in events:
            continue
        sent = p.get("sent") or p.get("effective")
        try:
            published = datetime.fromisoformat(sent).astimezone(timezone.utc) if sent else datetime.now(timezone.utc)
        except ValueError:
            published = datetime.now(timezone.utc)
        items.append(
            Item(
                title=clean_text(p.get("headline") or event),
                link=p.get("@id") or feat.get("id") or url,
                summary=clean_text(p.get("description"))[:600],
                published=published,
                source_name="National Weather Service",
                source_domain="weather.gov",
                feed_name=name,
                region_hint=region["name"],
                trust_region_hint=True,
                category_hint=[events[event]],
            )
        )
    return FeedResult(name, url, items)


def build_jobs(cfg: Config, session: requests.Session) -> list[tuple[str, Callable[[], FeedResult]]]:
    timeout = float(cfg.http["timeout_seconds"])
    jobs: list[tuple[str, Callable[[], FeedResult]]] = []

    if cfg.google_news.get("enabled", True):
        kws = cfg.google_news.get("keywords") or []
        trust = bool(cfg.google_news.get("trust_query_region", True))
        for r in cfg.regions:
            url = google_news_url(r, kws)
            jobs.append((f"Google News: {r['name']}",
                         lambda url=url, r=r: fetch_rss(session, timeout, f"Google News: {r['name']}", url,
                                                        google=True, region_hint=r["name"], trust_hint=trust)))

    if cfg.nws.get("enabled", True):
        events = cfg.nws.get("events") or {}
        for r in cfg.regions:
            if "lat" in r and "lon" in r:
                jobs.append((f"NWS {r['name']}", lambda r=r: fetch_nws(session, timeout, r, events)))

    for f in cfg.feeds:
        jobs.append((f["name"], lambda f=f: fetch_rss(session, timeout, f["name"], f["url"])))
    return jobs


def make_session(cfg: Config) -> requests.Session:
    s = requests.Session()
    s.headers["User-Agent"] = cfg.http["user_agent"]
    return s


def fetch_all(cfg: Config) -> list[FeedResult]:
    session = make_session(cfg)
    jobs = build_jobs(cfg, session)
    results: list[FeedResult] = []
    with ThreadPoolExecutor(max_workers=int(cfg.http["max_workers"])) as pool:
        futures = {pool.submit(fn): name for name, fn in jobs}
        for fut in as_completed(futures):
            try:
                res = fut.result()
            except Exception as e:  # never let one source kill the run
                res = FeedResult(futures[fut], "", [], error=f"{type(e).__name__}: {e}")
            if res.error:
                log.warning("Source failed: %s (%s)", res.name, res.error)
            else:
                log.debug("Fetched %d items from %s", len(res.items), res.name)
            results.append(res)
    return results
