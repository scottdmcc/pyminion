"""User settings, stored as JSON values in the `setting` table."""

import json
import logging
import sqlite3
from collections.abc import Callable
from dataclasses import asdict, dataclass, fields, replace
from enum import StrEnum
from pathlib import Path
from typing import Any, Self
from urllib.parse import urlsplit

from pyminion.paths import default_addons_dir, default_archive_dir

log = logging.getLogger(__name__)

MIN_VERSIONS_TO_KEEP = 1
MAX_VERSIONS_TO_KEEP = 20
RSS_HOSTS = frozenset({"www.esoui.com", "esoui.com"})


class Theme(StrEnum):
    AUTO = "auto"
    LIGHT = "light"
    DARK = "dark"


class TtcRegion(StrEnum):
    US = "us"
    EU = "eu"
    BOTH = "both"

    @property
    def regions(self) -> tuple[str, ...]:
        """The price table regions to download ('us' = North America, 'eu' = Europe)."""
        return ("us", "eu") if self is TtcRegion.BOTH else (self.value,)


@dataclass(frozen=True)
class Settings:
    addons_dir: Path
    archive_dir: Path
    rss_url: str = ""
    versions_to_keep: int = 3
    theme: Theme = Theme.AUTO
    ttc_region: TtcRegion = TtcRegion.US
    ttc_auto_update: bool = True  # refresh the TTC price table daily if TTC is installed

    @classmethod
    def defaults(cls) -> Self:
        return cls(addons_dir=default_addons_dir(), archive_dir=default_archive_dir())

    def validate(self) -> list[str]:
        """Human-readable problems with these settings; empty if they are usable."""
        errors = []
        if self.rss_url and not is_valid_rss_url(self.rss_url):
            hosts = " or ".join(sorted(RSS_HOSTS))
            errors.append(f"The RSS feed URL must be an https:// link on {hosts}.")
        for label, path in (("AddOns", self.addons_dir), ("Downloads", self.archive_dir)):
            if not path.is_absolute():
                errors.append(f"The {label} folder must be a full (absolute) path.")
        if self.addons_dir.is_absolute() and self.archive_dir.is_absolute():
            addons, archive = self.addons_dir.resolve(), self.archive_dir.resolve()
            if archive.is_relative_to(addons) or addons.is_relative_to(archive):
                errors.append(
                    "The Downloads folder and the AddOns folder must be separate; "
                    "neither may be inside the other."
                )
        if not MIN_VERSIONS_TO_KEEP <= self.versions_to_keep <= MAX_VERSIONS_TO_KEEP:
            errors.append(
                f"Versions to keep must be between {MIN_VERSIONS_TO_KEEP} "
                f"and {MAX_VERSIONS_TO_KEEP}."
            )
        return errors


def is_valid_rss_url(url: str) -> bool:
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return parts.scheme == "https" and parts.hostname in RSS_HOSTS and not parts.username


def _decode_path(value: Any) -> Path:
    if not isinstance(value, str) or not value:
        raise ValueError("expected a non-empty path string")
    return Path(value).expanduser()


def _decode_rss_url(value: Any) -> str:
    if not isinstance(value, str) or (value and not is_valid_rss_url(value)):
        raise ValueError("expected an ESOUI https URL")
    return value


def _decode_versions(value: Any) -> int:
    if type(value) is not int or not MIN_VERSIONS_TO_KEEP <= value <= MAX_VERSIONS_TO_KEEP:
        raise ValueError("expected an integer in range")
    return value


def _decode_bool(value: Any) -> bool:
    if type(value) is not bool:
        raise ValueError("expected true or false")
    return value


_DECODERS: dict[str, Callable[[Any], Any]] = {
    "addons_dir": _decode_path,
    "archive_dir": _decode_path,
    "rss_url": _decode_rss_url,
    "versions_to_keep": _decode_versions,
    "theme": Theme,
    "ttc_region": TtcRegion,
    "ttc_auto_update": _decode_bool,
}


class SettingsStore:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def load(self) -> Settings:
        """Stored settings over defaults. Missing or invalid stored values fall back to defaults."""
        stored = {row["key"]: row["value"] for row in self._conn.execute("SELECT * FROM setting")}
        values = {}
        for field in fields(Settings):
            raw = stored.get(field.name)
            if raw is None:
                continue
            try:
                values[field.name] = _DECODERS[field.name](json.loads(raw))
            except (ValueError, TypeError):
                log.warning("Ignoring invalid stored setting %s=%r", field.name, raw)
        return replace(Settings.defaults(), **values)

    def save(self, settings: Settings) -> None:
        rows = [(key, json.dumps(_encode(value))) for key, value in asdict(settings).items()]
        with self._conn:
            self._conn.executemany(
                "INSERT INTO setting (key, value) VALUES (?, ?) "
                "ON CONFLICT (key) DO UPDATE SET value = excluded.value",
                rows,
            )


def _encode(value: Any) -> Any:
    return str(value) if isinstance(value, Path) else value
