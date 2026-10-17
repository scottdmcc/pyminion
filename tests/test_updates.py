from pyminion.core.updates import Status, tracked_status
from pyminion.net.esoui import CatalogEntry

LATEST = CatalogEntry(1, "A", "a", "2.0", 2_000, 1, "https://x", ("A",), 0, 0)


def status(**kwargs) -> Status:
    args = {
        "installed": True,
        "installed_version": "1.0",
        "installed_date_ms": 1_000,
        "latest": LATEST,
        "latest_denylisted": False,
    }
    return tracked_status(**{**args, **kwargs})


def test_statuses() -> None:
    assert status() is Status.UPDATE_AVAILABLE
    assert status(installed_date_ms=2_000) is Status.UP_TO_DATE
    assert status(installed_date_ms=None) is Status.UPDATE_AVAILABLE  # 1.0 < 2.0
    assert status(installed_date_ms=None, installed_version="") is Status.VERSION_DIFFERS
    assert status(installed_date_ms=None, installed_version="3.0") is Status.VERSION_DIFFERS
    assert status(latest_denylisted=True) is Status.ROLLED_BACK
    assert status(installed=False) is Status.NOT_INSTALLED
    assert status(latest=None) is Status.NOT_ON_ESOUI


def test_download_only_statuses() -> None:
    assert status(mode="download_only") is Status.NOT_DOWNLOADED
    assert status(mode="download_only", latest_archived=True) is Status.DOWNLOADED
    assert status(mode="download_only", installed=False) is Status.NOT_DOWNLOADED
    assert status(mode="watch") is Status.UPDATE_AVAILABLE
