import json
import sqlite3

import pytest

from pyminion.db.repo import (
    load_categories,
    replace_catalog,
    replace_categories,
    search_catalog,
    track,
)
from pyminion.net.esoui import CatalogEntry, CatalogError, parse_categories


def entry(uid: int, name: str, author="someone", cat=1, downloads=10) -> CatalogEntry:
    return CatalogEntry(uid, name, author, "1.0", 1000, cat, "https://x", (name,), downloads, 0)


@pytest.fixture
def db(conn: sqlite3.Connection) -> sqlite3.Connection:
    replace_catalog(
        conn,
        [
            entry(1, "LibAddonMenu-2.0", "sirinsidiator", cat=53, downloads=900),
            entry(2, "AddonSelector", "Baertram", downloads=50),
            entry(3, "Votan's Minimap", "votan", downloads=300),
            entry(4, "Map Pins", "Hoft", downloads=100),
            entry(5, "MapPins Addon", "x", downloads=5),
            entry(6, 'Quote "Thing" OR NEAR(*)', "q"),
            entry(7, "100% Lua_test", "y"),
        ],
    )
    return conn


def names(hits) -> list[str]:
    return [h.entry.name for h in hits]


def test_substring_match_anywhere_in_name(db: sqlite3.Connection) -> None:
    # The trigram index matches inside words, which plain FTS can't ("LibAddonMenu").
    assert names(search_catalog(db, "addonmenu")) == ["LibAddonMenu-2.0"]
    # Names starting with the text come first, then the most downloaded.
    hits = names(search_catalog(db, "ADDON"))
    assert hits == ["AddonSelector", "LibAddonMenu-2.0", "MapPins Addon"]


def test_every_word_must_match_and_authors_count(db: sqlite3.Connection) -> None:
    assert names(search_catalog(db, "map pins")) == ["Map Pins", "MapPins Addon"]
    assert names(search_catalog(db, "baertram")) == ["AddonSelector"]
    assert names(search_catalog(db, "votan map")) == ["Votan's Minimap"]
    # A name match beats an author-only match, however popular.
    assert names(search_catalog(db, "sirin")) == ["LibAddonMenu-2.0"]
    replace_catalog(db, [entry(1, "Popular", "Pinner", downloads=999), entry(2, "Pins", "x")])
    assert names(search_catalog(db, "pin")) == ["Pins", "Popular"]


def test_short_terms_use_like(db: sqlite3.Connection) -> None:
    assert names(search_catalog(db, "lu")) == ["100% Lua_test"]
    assert names(search_catalog(db, "%")) == ["100% Lua_test"]  # % and _ are literal
    assert names(search_catalog(db, "_t")) == ["100% Lua_test"]
    assert search_catalog(db, "x_") == []


def test_query_syntax_is_literal(db: sqlite3.Connection) -> None:
    assert names(search_catalog(db, '"Thing"')) == ['Quote "Thing" OR NEAR(*)']
    assert names(search_catalog(db, "NEAR(*)")) == ['Quote "Thing" OR NEAR(*)']
    assert search_catalog(db, "OR AND NOT") == []


def test_empty_query_lists_by_downloads_with_filters(db: sqlite3.Connection) -> None:
    assert names(search_catalog(db, ""))[:2] == ["LibAddonMenu-2.0", "Votan's Minimap"]
    assert names(search_catalog(db, "", libraries_only=True)) == ["LibAddonMenu-2.0"]
    assert names(search_catalog(db, "", category_id=53)) == ["LibAddonMenu-2.0"]
    assert len(search_catalog(db, "", limit=2)) == 3  # one extra shows there are more


def test_tracked_state_and_hide_tracked(db: sqlite3.Connection) -> None:
    track(db, [2], "watch", "search")
    track(db, [3], "install", "scan")
    with db:
        db.execute("INSERT INTO installed_dir (dir_name, uid) VALUES ('Votan''s Minimap', 3)")
    hits = {h.entry.uid: h for h in search_catalog(db, "")}
    assert (hits[2].mode, hits[2].installed) == ("watch", False)
    assert (hits[3].mode, hits[3].installed) == ("install", True)
    assert hits[1].mode is None
    assert {2, 3}.isdisjoint(h.entry.uid for h in search_catalog(db, "", hide_tracked=True))
    track(db, [2], "download_only", "search")  # switches the mode of a tracked add-on
    row = db.execute("SELECT mode, source FROM tracked WHERE uid = 2").fetchone()
    assert tuple(row) == ("download_only", "search")


def test_index_follows_catalog_replacement(db: sqlite3.Connection) -> None:
    replace_catalog(db, [entry(9, "Brand New")])
    assert names(search_catalog(db, "brand")) == ["Brand New"]
    assert search_catalog(db, "addon") == []


def test_categories(db: sqlite3.Connection) -> None:
    data = json.dumps(
        [
            {"UICATID": "53", "UICATTitle": "Libraries"},
            {"UICATID": "1", "UICATTitle": "Action &amp; Bars"},
            {"UICATID": "99", "UICATTitle": "Empty"},
            {"UICATID": "x", "UICATTitle": "bad"},
            "junk",
        ]
    ).encode()
    categories = parse_categories(data)
    assert categories == {53: "Libraries", 1: "Action & Bars", 99: "Empty"}
    replace_categories(db, categories)
    assert load_categories(db) == {1: "Action & Bars", 53: "Libraries"}  # only used ones
    with pytest.raises(CatalogError):
        parse_categories(b"{}")
