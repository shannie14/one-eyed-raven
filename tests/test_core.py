from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from incident_watch import engine as engine_mod
from incident_watch.classify import Classifier
from incident_watch.config import load_config
from incident_watch.engine import Engine
from incident_watch.sources import FeedResult, Item
from incident_watch.store import Store
from incident_watch.vercel_app import run_scheduled_check

CONFIG = Path(__file__).resolve().parent.parent / "config.yaml"


@pytest.fixture(scope="module")
def cfg():
    return load_config(CONFIG)


@pytest.fixture(scope="module")
def clf(cfg):
    return Classifier(cfg)


@pytest.mark.parametrize("text,region,category", [
    ("Brooklyn House Fire Kills Six People", "Brooklyn, NY", "mass_casualty"),
    ("5-alarm fire tears through Bushwick buildings", "Brooklyn, NY", "major_fire"),
    ("Gunman opens fire at Auburn Hills mall", "Auburn Hills, MI", "active_threat"),
    ("Lake Orion schools on lockdown after threat", "Lake Orion, MI", "active_threat"),
    ("Fire destroys several businesses in Port Austin", "Port Austin, MI", "major_fire"),
    ("Explosion rocks building in Astoria, Queens", "Queens, NY", "explosion_collapse"),
    ("Partial building collapse in Harlem; residents evacuated", "Manhattan, NY", "explosion_collapse"),
    ("Shots fired, 4 people shot in Times Square", "Manhattan, NY", "mass_casualty"),
])
def test_positive_matches(clf, text, region, category):
    assert not clf.is_excluded(text)
    assert region in clf.regions_for(text)
    assert category in clf.categories_for(text)


@pytest.mark.parametrize("text", [
    "Brooklyn Nets star on fire in win over Knicks",
    "Drag queens host brunch in Midtown",
    "Manhattan Beach house fire injures one",
    "Fire breaks out at Manhattan, Kansas apartment, 3 injured",
])
def test_region_exclusions(clf, text):
    assert clf.regions_for(text) == []


@pytest.mark.parametrize("text", [
    "Brooklyn man sentenced for 2019 mass shooting",
    "Remembering the Queens explosion 10 years later",
    "FDNY holds active shooter drill in Manhattan",
])
def test_noise_exclusions(clf, text):
    assert clf.is_excluded(text)


@pytest.mark.parametrize("text", [
    "One person shot in Brooklyn overnight",
    "Two-alarm fire damages Queens home",
    "Brooklyn restaurant opens new location",
])
def test_routine_incidents_not_flagged(clf, text):
    assert clf.categories_for(text) == []


def _item(title, domain, minutes_ago=10, hint=None):
    return Item(
        title=title, link=f"https://{domain}/x", summary="",
        published=datetime.now(timezone.utc) - timedelta(minutes=minutes_ago),
        source_name=domain, source_domain=domain, feed_name="test",
        region_hint=hint, trust_region_hint=hint is not None,
    )


def _run(cfg, store, items, monkeypatch, sent):
    monkeypatch.setattr(engine_mod.sources, "fetch_all", lambda c: [FeedResult("t", "", items)])
    monkeypatch.setattr(engine_mod.notify, "send_email", lambda c, s, t, h=None: sent.append(s))
    return Engine(cfg, store).run_once()


def test_requires_two_trusted_sources(cfg, tmp_path, monkeypatch):
    store = Store(tmp_path / "t.db")
    sent = []
    # One trusted + one untrusted: no alert.
    _run(cfg, store, [
        _item("5-alarm fire engulfs Bushwick buildings", "pix11.com"),
        _item("Huge blaze in Bushwick, Brooklyn", "randomblog.example"),
    ], monkeypatch, sent)
    assert sent == []
    # Second trusted outlet arrives on the next poll: alert once.
    _run(cfg, store, [_item("Massive fire in Bushwick, Brooklyn destroys homes", "nbcnewyork.com")], monkeypatch, sent)
    assert len(sent) == 1 and "Brooklyn, NY" in sent[0]
    # Same items again: no duplicate alert.
    _run(cfg, store, [_item("Massive fire in Bushwick, Brooklyn destroys homes", "nbcnewyork.com")], monkeypatch, sent)
    assert len(sent) == 1


def test_same_outlet_twice_does_not_corroborate(cfg, tmp_path, monkeypatch):
    store = Store(tmp_path / "t.db")
    sent = []
    _run(cfg, store, [
        _item("Gunman opens fire in Auburn Hills", "wxyz.com"),
        _item("Active shooter reported in Auburn Hills, police say", "wxyz.com"),
    ], monkeypatch, sent)
    assert sent == []


def test_old_items_ignored(cfg, tmp_path, monkeypatch):
    store = Store(tmp_path / "t.db")
    sent = []
    _run(cfg, store, [
        _item("Gunman opens fire in Auburn Hills", "wxyz.com", minutes_ago=60 * 24),
        _item("Active shooter in Auburn Hills", "fox2detroit.com", minutes_ago=60 * 24),
    ], monkeypatch, sent)
    assert sent == []


def test_database_url_overrides_sqlite_config(monkeypatch):
    database_url = "postgresql://user:pass@example.neon.tech/db?sslmode=require"
    monkeypatch.setenv("DATABASE_URL", database_url)

    assert load_config(CONFIG).database == database_url


def test_scheduled_endpoint_rejects_invalid_cron_secret(monkeypatch):
    monkeypatch.setenv("CRON_SECRET", "expected-secret")

    with pytest.raises(HTTPException) as error:
        run_scheduled_check(SimpleNamespace(headers={"authorization": "Bearer wrong-secret"}))

    assert error.value.status_code == 401


def test_different_regions_do_not_merge(cfg, tmp_path, monkeypatch):
    store = Store(tmp_path / "t.db")
    sent = []
    _run(cfg, store, [
        _item("Gunman opens fire in Auburn Hills", "wxyz.com"),
        _item("Gunman opens fire in Lake Orion", "fox2detroit.com"),
    ], monkeypatch, sent)
    assert sent == []
