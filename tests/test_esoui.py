import json
from pathlib import Path

import httpx
import pytest
from conftest import catalog_json

from pyminion.net.esoui import CatalogError, fetch_filelist, parse_entry, parse_filelist

RAW = json.loads(
    catalog_json({"uid": 7, "name": "Lib &amp; Co", "dirs": ["LibA", "../evil", "", "LibA"]})
)[0]


def test_parse_entry_normalizes() -> None:
    entry = parse_entry(RAW)
    assert entry.uid == 7
    assert entry.name == "Lib & Co"
    assert entry.dirs == ("LibA",)  # unsafe and duplicate folder names dropped
    assert entry.downloads == 10


def test_parse_entry_library_category() -> None:
    assert parse_entry({**RAW, "UICATID": "53"}).is_library
    assert not parse_entry(RAW).is_library


@pytest.mark.parametrize(
    "change",
    [
        {"UIFileInfoURL": "https://evil.example/downloads/info7-X.html"},
        {"UIFileInfoURL": "https://www.esoui.com/downloads/info8-X.html"},  # uid mismatch
        {"UID": "abc"},
        {"UIDate": "soon"},
        {"UIName": None},
        {"UIDir": "LibA"},
    ],
)
def test_parse_entry_rejects_bad_fields(change: dict) -> None:
    with pytest.raises((KeyError, TypeError, ValueError)):
        parse_entry({**RAW, **change})


def test_parse_filelist_skips_bad_entries() -> None:
    data = json.dumps([RAW, {"UID": "x"}, "junk"]).encode()
    assert [e.uid for e in parse_filelist(data)] == [7]


@pytest.mark.parametrize("data", [b"not json", b"{}", b"[]", b'["junk"]'])
def test_parse_filelist_rejects_bad_documents(data: bytes) -> None:
    with pytest.raises(CatalogError):
        parse_filelist(data)


def mock_client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_fetch_writes_cache(tmp_path: Path) -> None:
    body = catalog_json({"uid": 1, "name": "A", "dirs": ["A"]})
    cache = tmp_path / "cache" / "filelist.json"
    result = fetch_filelist(mock_client(lambda r: httpx.Response(200, content=body)), cache)
    assert not result.from_cache
    assert [e.uid for e in result.entries] == [1]
    assert cache.read_bytes() == body


def test_fetch_falls_back_to_cache(tmp_path: Path) -> None:
    cache = tmp_path / "filelist.json"
    cache.write_bytes(catalog_json({"uid": 2, "name": "B", "dirs": ["B"]}))
    result = fetch_filelist(mock_client(lambda r: httpx.Response(503)), cache)
    assert result.from_cache
    assert result.error
    assert [e.uid for e in result.entries] == [2]


def test_fetch_rejects_garbage_and_keeps_cache(tmp_path: Path) -> None:
    cache = tmp_path / "filelist.json"
    good = catalog_json({"uid": 2, "name": "B", "dirs": ["B"]})
    cache.write_bytes(good)
    result = fetch_filelist(mock_client(lambda r: httpx.Response(200, content=b"<html>")), cache)
    assert result.from_cache
    assert cache.read_bytes() == good


def test_fetch_without_cache_raises(tmp_path: Path) -> None:
    with pytest.raises(CatalogError):
        fetch_filelist(mock_client(lambda r: httpx.Response(503)), tmp_path / "filelist.json")
