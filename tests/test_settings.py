import json
import sqlite3
from dataclasses import replace
from pathlib import Path

import pytest

from pyminion.settings import Settings, SettingsStore, Theme, TtcRegion, is_valid_rss_url


def make(tmp_path: Path, **overrides) -> Settings:
    base = Settings(addons_dir=tmp_path / "AddOns", archive_dir=tmp_path / "archive")
    return replace(base, **overrides)


def test_defaults_when_nothing_stored(conn: sqlite3.Connection) -> None:
    assert SettingsStore(conn).load() == Settings.defaults()


def test_roundtrip(conn: sqlite3.Connection, tmp_path: Path) -> None:
    store = SettingsStore(conn)
    settings = make(
        tmp_path,
        rss_url="https://www.esoui.com/feed.xml",
        versions_to_keep=5,
        theme=Theme.DARK,
        ttc_region=TtcRegion.EU,
    )
    store.save(settings)
    assert store.load() == settings


def test_invalid_stored_values_fall_back(conn: sqlite3.Connection, tmp_path: Path) -> None:
    store = SettingsStore(conn)
    store.save(make(tmp_path, theme=Theme.DARK))
    bad = {
        "versions_to_keep": 999,
        "theme": "purple",
        "rss_url": "http://evil.example/feed",
        "addons_dir": 42,
    }
    with conn:
        for key, value in bad.items():
            conn.execute("UPDATE setting SET value = ? WHERE key = ?", (json.dumps(value), key))
        conn.execute("UPDATE setting SET value = 'not json' WHERE key = 'ttc_region'")
    loaded = store.load()
    defaults = Settings.defaults()
    assert loaded.versions_to_keep == defaults.versions_to_keep
    assert loaded.theme == defaults.theme
    assert loaded.rss_url == defaults.rss_url
    assert loaded.addons_dir == defaults.addons_dir
    assert loaded.ttc_region == defaults.ttc_region
    assert loaded.archive_dir == tmp_path / "archive"


def test_valid_settings(tmp_path: Path) -> None:
    assert make(tmp_path).validate() == []


@pytest.mark.parametrize(
    "url",
    [
        "https://www.esoui.com/downloads/rss.php?x=1",
        "https://esoui.com/feed",
    ],
)
def test_valid_rss_urls(url: str) -> None:
    assert is_valid_rss_url(url)


@pytest.mark.parametrize(
    "url",
    [
        "http://www.esoui.com/feed",
        "https://evil.example/feed",
        "https://www.esoui.com.evil.example/feed",
        "https://user@www.esoui.com/feed",
        "file:///etc/passwd",
        "https://[bad",
    ],
)
def test_invalid_rss_urls(url: str) -> None:
    assert not is_valid_rss_url(url)


def test_archive_inside_addons_rejected(tmp_path: Path) -> None:
    settings = make(tmp_path, archive_dir=tmp_path / "AddOns" / "zips")
    assert any("separate" in error for error in settings.validate())


def test_addons_inside_archive_rejected(tmp_path: Path) -> None:
    settings = make(tmp_path, addons_dir=tmp_path / "archive" / "AddOns")
    assert any("separate" in error for error in settings.validate())


def test_relative_paths_rejected(tmp_path: Path) -> None:
    settings = make(tmp_path, addons_dir=Path("AddOns"))
    assert any("absolute" in error for error in settings.validate())


def test_versions_out_of_range_rejected(tmp_path: Path) -> None:
    assert make(tmp_path, versions_to_keep=0).validate()
    assert make(tmp_path, versions_to_keep=21).validate()


def test_ttc_settings_roundtrip(conn: sqlite3.Connection, tmp_path: Path) -> None:
    store = SettingsStore(conn)
    store.save(make(tmp_path, ttc_region=TtcRegion.BOTH, ttc_auto_update=False))
    loaded = store.load()
    assert (loaded.ttc_region, loaded.ttc_auto_update) == (TtcRegion.BOTH, False)
    assert loaded.ttc_region.regions == ("us", "eu")
    assert TtcRegion.EU.regions == ("eu",)
    with conn:
        conn.execute("UPDATE setting SET value = '1' WHERE key = 'ttc_auto_update'")
    assert store.load().ttc_auto_update is True  # not a JSON boolean: back to the default
