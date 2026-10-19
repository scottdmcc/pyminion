"""Install the Tamriel Trade Centre price table into the TTC add-on's folder."""

import logging
import os
import re
import shutil
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx

from pyminion.core.installer import AddonsLockedError
from pyminion.core.safezip import UnsafeZipError, extract_files
from pyminion.net.ttc import TtcError, download_price_table

log = logging.getLogger(__name__)

TTC_DIR = "TamrielTradeCentre"
TTC_MANIFEST = "TamrielTradeCentre.txt"
UPDATE_INTERVAL = timedelta(hours=24)
STAGING_PREFIX = ".pyminion-ttc-"
# The only files written: PriceTable[NA|EU].lua and ItemLookUpTable_XX.lua
PRICE_TABLE_FILES = re.compile(r"(?:PriceTable(?:NA|EU)?|ItemLookUpTable_[A-Z]{2})\.lua")
REGION_FILES = {"us": "PriceTableNA.lua", "eu": "PriceTableEU.lua"}


@dataclass(frozen=True)
class PriceTableResult:
    regions: tuple[str, ...]
    files: tuple[str, ...]


def ttc_folder(addons_dir: Path) -> Path | None:
    """The installed TTC add-on folder, or None. A symlinked folder is never written into."""
    folder = addons_dir / TTC_DIR
    if folder.is_symlink() or not (folder / TTC_MANIFEST).is_file():
        return None
    return folder


def price_table_due(
    last_update: str | None, last_regions: str | None, regions: tuple[str, ...], now: datetime
) -> bool:
    """True if the last update is over a day old (or unknown), or was for other regions."""
    if last_regions != ",".join(regions):
        return True
    try:
        then = datetime.fromisoformat(last_update or "")
    except ValueError:
        return True
    return now - then >= UPDATE_INTERVAL or then > now


def update_price_table(
    addons_dir: Path, regions: tuple[str, ...], client: httpx.Client
) -> PriceTableResult:
    """Download the price table for each region, then move its files into the TTC folder.

    Everything is downloaded and checked before anything in the folder changes. Files are staged
    in a hidden folder inside the TTC folder so each replacement is a same-volume rename.
    """
    folder = ttc_folder(addons_dir)
    if folder is None:
        raise TtcError("Tamriel Trade Centre isn't installed.")
    for leftover in folder.glob(f"{STAGING_PREFIX}*"):  # from an interrupted update
        if leftover.is_dir() and not leftover.is_symlink():
            shutil.rmtree(leftover, ignore_errors=True)
    staging = folder / f"{STAGING_PREFIX}{uuid.uuid4().hex[:8]}"
    staging.mkdir()
    try:
        files: dict[str, Path] = {}
        for region in regions:
            zip_path = staging / f"{region}.zip"
            download_price_table(client, region, zip_path)
            out = staging / region
            out.mkdir()
            try:
                names = extract_files(zip_path, out, PRICE_TABLE_FILES)
            except UnsafeZipError as exc:
                raise TtcError(f"the {region.upper()} price table is damaged: {exc}") from exc
            if REGION_FILES[region] not in names:
                raise TtcError(
                    f"the {region.upper()} price table download doesn't contain "
                    f"{REGION_FILES[region]}."
                )
            files.update({name: out / name for name in names})
        for name, src in sorted(files.items()):
            try:
                os.replace(src, folder / name)
            except PermissionError as exc:
                raise AddonsLockedError(
                    f"{name} is in use or not writable. If ESO is running, exit it and try again."
                ) from exc
        log.info("Installed TTC price table (%s): %s", ",".join(regions), ", ".join(files))
        return PriceTableResult(regions, tuple(sorted(files)))
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def now_utc() -> datetime:
    return datetime.now(UTC)
