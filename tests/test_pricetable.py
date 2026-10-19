import os
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from conftest import make_zip, write_addon

from pyminion.core import pricetable
from pyminion.core.installer import AddonsLockedError
from pyminion.core.pricetable import (
    PRICE_TABLE_FILES,
    price_table_due,
    ttc_folder,
    update_price_table,
)
from pyminion.core.safezip import UnsafeZipError, extract_files
from pyminion.net.ttc import TtcError

LOOKUPS = {f"ItemLookUpTable_{lang}.lua": f"-- {lang}" for lang in ("EN", "DE")}


def price_zip(tmp_path: Path, region: str, **extra: str) -> bytes:
    table = {"us": "PriceTableNA.lua", "eu": "PriceTableEU.lua"}[region]
    files = {**LOOKUPS, table: f"-- prices {region}", **extra}
    return make_zip(tmp_path / f"{region}-src.zip", files).read_bytes()


def client(zips: dict[str, bytes], seen: list[str] | None = None) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        region = request.url.host.split(".")[0]
        if seen is not None:
            seen.append(str(request.url))
        if request.url.path == "/download/PriceTable" and region in zips:
            return httpx.Response(200, content=zips[region])
        return httpx.Response(404)

    return httpx.Client(transport=httpx.MockTransport(handler))


@pytest.fixture
def addons(tmp_path: Path) -> Path:
    root = tmp_path / "AddOns"
    write_addon(root, "TamrielTradeCentre", Title="Tamriel Trade Centre")
    (root / "TamrielTradeCentre" / "PriceTableNA.lua").write_text("-- old prices")
    (root / "TamrielTradeCentre" / "TamrielTradeCentre.lua").write_text("-- TTC code")
    return root


def ttc_files(addons: Path) -> dict[str, str]:
    folder = addons / "TamrielTradeCentre"
    return {p.name: p.read_text() for p in folder.iterdir() if p.suffix == ".lua"}


def test_installs_price_table(tmp_path: Path, addons: Path) -> None:
    seen: list[str] = []
    result = update_price_table(addons, ("us",), client({"us": price_zip(tmp_path, "us")}, seen))
    assert seen == ["https://us.tamrieltradecentre.com/download/PriceTable"]
    assert result.files == ("ItemLookUpTable_DE.lua", "ItemLookUpTable_EN.lua", "PriceTableNA.lua")
    files = ttc_files(addons)
    assert files["PriceTableNA.lua"] == "-- prices us"
    assert files["ItemLookUpTable_DE.lua"] == "-- DE"
    assert files["TamrielTradeCentre.lua"] == "-- TTC code"  # the add-on itself is left alone
    assert (addons / "TamrielTradeCentre" / "TamrielTradeCentre.txt").exists()
    assert not list((addons / "TamrielTradeCentre").glob(".pyminion-ttc-*"))  # staging removed


def test_both_regions(tmp_path: Path, addons: Path) -> None:
    zips = {"us": price_zip(tmp_path, "us"), "eu": price_zip(tmp_path, "eu")}
    update_price_table(addons, ("us", "eu"), client(zips))
    files = ttc_files(addons)
    assert files["PriceTableNA.lua"] == "-- prices us"
    assert files["PriceTableEU.lua"] == "-- prices eu"


def test_ignores_unexpected_files(tmp_path: Path, addons: Path) -> None:
    zips = {"us": price_zip(tmp_path, "us", **{"TamrielTradeCentre.lua": "evil", "x.dll": "x"})}
    update_price_table(addons, ("us",), client(zips))
    assert ttc_files(addons)["TamrielTradeCentre.lua"] == "-- TTC code"  # not overwritten
    assert not (addons / "TamrielTradeCentre" / "x.dll").exists()


@pytest.mark.parametrize(
    ("served", "message"),
    [
        (None, "could not download"),
        (b"not a zip", "damaged"),
        ("eu", "doesn't contain PriceTableNA.lua"),  # the EU zip served for the US
    ],
)
def test_failures_change_nothing(tmp_path: Path, addons: Path, served, message) -> None:
    zips = {}
    if isinstance(served, bytes):
        zips["us"] = served
    elif served == "eu":
        zips["us"] = price_zip(tmp_path, "eu")
    before = ttc_files(addons)
    with pytest.raises(TtcError, match=message):
        update_price_table(addons, ("us",), client(zips))
    assert ttc_files(addons) == before
    assert not list((addons / "TamrielTradeCentre").glob(".pyminion-ttc-*"))


def test_second_region_failure_changes_nothing(tmp_path: Path, addons: Path) -> None:
    before = ttc_files(addons)
    with pytest.raises(TtcError):
        update_price_table(addons, ("us", "eu"), client({"us": price_zip(tmp_path, "us")}))
    assert ttc_files(addons) == before


def test_requires_ttc(tmp_path: Path) -> None:
    root = tmp_path / "AddOns"
    root.mkdir()
    assert ttc_folder(root) is None
    with pytest.raises(TtcError, match="isn't installed"):
        update_price_table(root, ("us",), client({}))


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_symlinked_folder_refused(tmp_path: Path) -> None:
    real = tmp_path / "elsewhere" / "TamrielTradeCentre"
    write_addon(tmp_path / "elsewhere", "TamrielTradeCentre")
    root = tmp_path / "AddOns"
    root.mkdir()
    (root / "TamrielTradeCentre").symlink_to(real, target_is_directory=True)
    assert ttc_folder(root) is None


def test_locked_file(tmp_path: Path, addons: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def locked(src, dst):
        raise PermissionError("in use")

    monkeypatch.setattr(pricetable.os, "replace", locked)
    with pytest.raises(AddonsLockedError, match="exit it"):
        update_price_table(addons, ("us",), client({"us": price_zip(tmp_path, "us")}))


def test_leftover_staging_removed(tmp_path: Path, addons: Path) -> None:
    leftover = addons / "TamrielTradeCentre" / ".pyminion-ttc-dead"
    leftover.mkdir()
    (leftover / "PriceTableNA.lua").write_text("half")
    update_price_table(addons, ("us",), client({"us": price_zip(tmp_path, "us")}))
    assert not leftover.exists()


def test_price_table_due() -> None:
    now = datetime(2026, 10, 17, 12, tzinfo=UTC)
    recent = (now - timedelta(hours=23)).isoformat()
    old = (now - timedelta(hours=25)).isoformat()
    assert not price_table_due(recent, "us", ("us",), now)
    assert price_table_due(old, "us", ("us",), now)
    assert price_table_due(recent, "us", ("us", "eu"), now)  # region changed
    assert price_table_due(None, None, ("us",), now)
    assert price_table_due("garbage", "us", ("us",), now)
    assert price_table_due((now + timedelta(days=2)).isoformat(), "us", ("us",), now)  # clock


# --- extract_files ------------------------------------------------------------------------------


def test_extract_files_only_writes_allowed_names(tmp_path: Path) -> None:
    zip_path = make_zip(
        tmp_path / "a.zip",
        {"PriceTableNA.lua": "p", "Sub/PriceTableNA.lua": "nested", "readme.txt": "r", "D/": b""},
    )
    out = tmp_path / "out"
    out.mkdir()
    assert extract_files(zip_path, out, PRICE_TABLE_FILES) == ["PriceTableNA.lua"]
    assert [p.name for p in out.iterdir()] == ["PriceTableNA.lua"]


def test_extract_files_rejects_duplicates(tmp_path: Path) -> None:
    # Two names that are the same file on case-insensitive disks (macOS, Windows).
    files = {"PriceTableNA.lua": "a", "pricetablena.lua": "b"}
    out = tmp_path / "out"
    out.mkdir()
    pattern = re.compile(r"(?i:pricetablena)\.lua")
    with pytest.raises(UnsafeZipError, match="duplicate"):
        extract_files(make_zip(tmp_path / "a.zip", files), out, pattern)


def test_extract_files_rejects_links(tmp_path: Path) -> None:
    out = tmp_path / "out"
    out.mkdir()
    zip_path = make_zip(tmp_path / "a.zip", {}, links={"PriceTableNA.lua": "/etc/passwd"})
    with pytest.raises(UnsafeZipError, match="link"):
        extract_files(zip_path, out, PRICE_TABLE_FILES)


def test_extract_files_rejects_bombs(tmp_path: Path) -> None:
    out = tmp_path / "out"
    out.mkdir()
    zip_path = make_zip(tmp_path / "a.zip", {"PriceTableNA.lua": b"\0" * (8 * 1024 * 1024)})
    with pytest.raises(UnsafeZipError, match="compression ratio"):
        extract_files(zip_path, out, PRICE_TABLE_FILES)
