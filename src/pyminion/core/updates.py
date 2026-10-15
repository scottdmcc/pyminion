"""Update status of tracked add-ons."""

from enum import StrEnum

from pyminion.core.versions import version_is_older
from pyminion.net.esoui import CatalogEntry


class Status(StrEnum):
    UPDATE_AVAILABLE = "Update available"
    VERSION_DIFFERS = "Version differs"  # installed version unknown or doesn't match ESOUI
    UP_TO_DATE = "Up to date"
    NOT_INSTALLED = "Not installed"
    NOT_ON_ESOUI = "Not on ESOUI"
    NEEDS_MATCH = "Needs match"
    UNMANAGED = "Unmanaged"


def tracked_status(
    *,
    installed: bool,
    installed_version: str,
    installed_date_ms: int | None,
    latest: CatalogEntry | None,
    latest_denylisted: bool,
) -> Status:
    if latest is None:
        return Status.NOT_ON_ESOUI
    if not installed:
        return Status.NOT_INSTALLED
    if latest_denylisted:
        return Status.UP_TO_DATE  # the user rolled back from this version; wait for the next one
    if installed_date_ms is None:
        # Not installed by PyMinion, and the version on disk doesn't match ESOUI's.
        if version_is_older(installed_version, latest.version):
            return Status.UPDATE_AVAILABLE
        return Status.VERSION_DIFFERS
    if latest.date_ms > installed_date_ms:
        return Status.UPDATE_AVAILABLE
    return Status.UP_TO_DATE
