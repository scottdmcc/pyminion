"""ESOUI / MMOUI v3 API (unofficial; the API Minion uses). Every field is validated here."""

import html
import json
import logging
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from pyminion.net import http
from pyminion.paths import is_safe_dir_name

log = logging.getLogger(__name__)

API_BASE = "https://api.mmoui.com/v3/game/ESO/"
FILELIST_URL = API_BASE + "filelist.json"
FILELIST_MAX_BYTES = 32 * 1024 * 1024

# gameconfig.json "AddOnLibraries". Hard-coded until we fetch gameconfig.
LIBRARY_CATEGORY_IDS = frozenset({53})

_INFO_URL = re.compile(r"https://www\.esoui\.com/downloads/info(\d+)-[^\s/?#]*\.html")
_MAX_TEXT = 300


class CatalogError(Exception):
    """The catalog could not be fetched or parsed."""


@dataclass(frozen=True)
class CatalogEntry:
    uid: int
    name: str
    author: str
    version: str
    date_ms: int
    category_id: int | None
    info_url: str
    dirs: tuple[str, ...]
    downloads: int
    favorites: int

    @property
    def is_library(self) -> bool:
        return self.category_id in LIBRARY_CATEGORY_IDS


def _text(value: Any) -> str:
    if not isinstance(value, str):
        raise TypeError("expected a string")
    return html.unescape(value).strip()[:_MAX_TEXT]


def _int(value: Any) -> int:
    # The API sends most numbers as strings ("6319226") and dates as ints.
    if isinstance(value, bool):
        raise TypeError("expected an integer")
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.isdigit():
        return int(value)
    raise TypeError(f"expected an integer, got {value!r}")


def parse_entry(raw: Any) -> CatalogEntry:
    if not isinstance(raw, dict):
        raise TypeError("entry is not an object")
    uid = _int(raw["UID"])
    info_url = raw["UIFileInfoURL"]
    match = _INFO_URL.fullmatch(info_url) if isinstance(info_url, str) else None
    if match is None or int(match.group(1)) != uid:
        raise ValueError(f"unexpected info URL {info_url!r}")
    raw_dirs = raw.get("UIDir") or []
    if not isinstance(raw_dirs, list):
        raise TypeError("UIDir is not a list")
    dirs = tuple(d for d in raw_dirs if isinstance(d, str) and is_safe_dir_name(d))
    category = raw.get("UICATID")
    return CatalogEntry(
        uid=uid,
        name=_text(raw["UIName"]),
        author=_text(raw["UIAuthorName"]),
        version=_text(raw["UIVersion"]),
        date_ms=_int(raw["UIDate"]),
        category_id=None if category is None else _int(category),
        info_url=info_url,
        dirs=tuple(dict.fromkeys(dirs)),
        downloads=_int(raw.get("UIDownloadTotal") or 0),
        favorites=_int(raw.get("UIFavoriteTotal") or 0),
    )


def parse_filelist(data: bytes) -> list[CatalogEntry]:
    """Parse filelist.json. Malformed entries are skipped; a malformed document raises."""
    try:
        raw = json.loads(data)
    except ValueError as exc:
        raise CatalogError(f"filelist is not valid JSON: {exc}") from exc
    if not isinstance(raw, list):
        raise CatalogError("filelist is not a JSON array")
    entries: dict[int, CatalogEntry] = {}
    skipped = 0
    for item in raw:
        try:
            entry = parse_entry(item)
        except (KeyError, TypeError, ValueError):
            skipped += 1
            continue
        entries[entry.uid] = entry
    if skipped:
        log.warning("Skipped %d malformed catalog entries", skipped)
    if not entries:
        raise CatalogError("filelist contains no usable entries")
    return list(entries.values())


@dataclass(frozen=True)
class CatalogFetch:
    entries: list[CatalogEntry]
    from_cache: bool
    error: str | None = None  # why the network fetch failed, when falling back to the cache


def fetch_filelist(client: httpx.Client, cache_path: Path) -> CatalogFetch:
    """Download the catalog, caching the raw JSON. Falls back to the cache if the download fails."""
    try:
        data = http.get(client, FILELIST_URL, max_bytes=FILELIST_MAX_BYTES).content
        entries = parse_filelist(data)
    except (httpx.HTTPError, http.ResponseTooLargeError, CatalogError) as exc:
        log.warning("Catalog download failed: %s", exc)
        if not cache_path.is_file():
            raise CatalogError(f"could not download the ESOUI catalog: {exc}") from exc
        return CatalogFetch(
            parse_filelist(cache_path.read_bytes()), from_cache=True, error=str(exc)
        )
    _write_atomic(cache_path, data)
    return CatalogFetch(entries, from_cache=False)


def _write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
