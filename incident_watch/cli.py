"""Command-line interface."""
from __future__ import annotations

import argparse
import logging
import random
import sys
import time
from pathlib import Path

from . import __version__, notify, sources
from .classify import Classifier
from .config import ConfigError, load_config
from .engine import Engine
from .store import Store

DEFAULT_CONFIG = Path(__file__).resolve().parent.parent / "config.yaml"


def _setup_logging(verbose: int) -> None:
    level = logging.WARNING if verbose == 0 else logging.INFO if verbose == 1 else logging.DEBUG
    logging.basicConfig(level=level, format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")


def _print_stats(stats) -> None:
    print(f"fetched={stats.fetched} new={stats.new} matched={stats.matched} "
          f"alerts={len(stats.alerts)} feed_errors={len(stats.feed_errors)}")
    for e in stats.feed_errors:
        print(f"  ! {e}")
    for a in stats.alerts:
        print(f"  -> {a}")


def cmd_run(cfg, args) -> int:
    store = Store(cfg.database)
    try:
        stats = Engine(cfg, store).run_once(dry_run=args.dry_run)
    finally:
        store.close()
    _print_stats(stats)
    return 0


def cmd_watch(cfg, args) -> int:
    interval = max(60, args.interval)
    print(f"Watching {len(cfg.regions)} regions every ~{interval}s (Ctrl+C to stop)")
    while True:
        store = Store(cfg.database)
        try:
            stats = Engine(cfg, store).run_once(dry_run=args.dry_run)
            print(time.strftime("%Y-%m-%d %H:%M:%S"), end=" ")
            _print_stats(stats)
        except Exception:
            logging.exception("Run failed; will retry next interval")
        finally:
            store.close()
        try:
            time.sleep(interval + random.uniform(0, interval * 0.1))
        except KeyboardInterrupt:
            return 0


def cmd_test_email(cfg, args) -> int:
    notify.send_email(
        cfg,
        f"{cfg.email.get('subject_prefix', '[One-Eyed Raven]')} Test email",
        "If you can read this, One-Eyed Raven can send you alerts.",
    )
    print("Test email sent to", ", ".join(notify.email_settings(cfg)["to"]))
    return 0


def cmd_check_feeds(cfg, args) -> int:
    results = sorted(sources.fetch_all(cfg), key=lambda r: r.name)
    bad = 0
    for r in results:
        if r.error:
            bad += 1
            print(f"FAIL  {r.name:40s} {r.error}")
        else:
            print(f"ok    {r.name:40s} {len(r.items):4d} items")
    print(f"\n{len(results) - bad}/{len(results)} sources OK")
    return 1 if bad else 0


def cmd_test_match(cfg, args) -> int:
    clf = Classifier(cfg)
    text = args.text
    print("excluded:  ", clf.is_excluded(text))
    print("regions:   ", clf.regions_for(text) or "-")
    print("categories:", [clf.label(c) for c in clf.categories_for(text)] or "-")
    return 0


def cmd_recent(cfg, args) -> int:
    store = Store(cfg.database)
    eng = Engine(cfg, store)
    try:
        clusters = store.recent_clusters(args.hours)
        if not clusters:
            print(f"No incident candidates in the last {args.hours}h.")
        for c in clusters:
            n = eng.source_count(c.id)
            state = "ALERTED" if c.alerted_at else f"{n}/{eng.min_sources} sources"
            labels = ", ".join(eng.clf.label(x) for x in c.categories)
            print(f"#{c.id} [{state}] {c.region} — {labels} (last {c.last_seen.astimezone():%b %d %H:%M})")
            for it in store.cluster_items(c.id):
                flag = " " if it.trusted else "?"
                print(f"    {flag} {it.source_name}: {it.title}")
    finally:
        store.close()
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="one-eyed-raven",
                                description="Email alerts for corroborated large-scale incidents in your regions.")
    p.add_argument("--version", action="version", version=__version__)
    p.add_argument("-c", "--config", default=str(DEFAULT_CONFIG), help="path to config.yaml")
    p.add_argument("-v", "--verbose", action="count", default=0, help="-v info, -vv debug")
    sub = p.add_subparsers(dest="command", required=True)

    r = sub.add_parser("run", help="poll all sources once (for cron/launchd)")
    r.add_argument("--dry-run", action="store_true", help="print alerts instead of emailing; save nothing")
    r.set_defaults(func=cmd_run)

    w = sub.add_parser("watch", help="poll continuously")
    w.add_argument("--interval", type=int, default=300, help="seconds between polls (min 60)")
    w.add_argument("--dry-run", action="store_true")
    w.set_defaults(func=cmd_watch)

    sub.add_parser("test-email", help="send a test email").set_defaults(func=cmd_test_email)
    sub.add_parser("check-feeds", help="fetch every source and report status").set_defaults(func=cmd_check_feeds)

    t = sub.add_parser("test-match", help="show how a headline would be classified")
    t.add_argument("text")
    t.set_defaults(func=cmd_test_match)

    rc = sub.add_parser("recent", help="list recent incident candidates from the database")
    rc.add_argument("--hours", type=float, default=24)
    rc.set_defaults(func=cmd_recent)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    _setup_logging(args.verbose)
    try:
        cfg = load_config(args.config)
        return args.func(cfg, args)
    except ConfigError as e:
        print(f"Config error: {e}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
