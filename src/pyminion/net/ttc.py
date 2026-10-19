"""Tamriel Trade Centre price table download.

`https://{us|eu}.tamrieltradecentre.com/download/PriceTable` serves `PriceTable.zip`: loose files
`PriceTableNA.lua` (us) or `PriceTableEU.lua` (eu) plus `ItemLookUpTable_*.lua`, all meant for
`AddOns/TamrielTradeCentre/`. The server sends no ETag or Last-Modified and answers HEAD with 404,
so there's no cheap "has it changed?" check; callers limit how often they download.
"""

from pathlib import Path

import httpx

from pyminion.net import http

PRICE_TABLE_URL = "https://{region}.tamrieltradecentre.com/download/PriceTable"
PRICE_TABLE_MAX_BYTES = 64 * 1024 * 1024  # about 3.5 MB in 2026
REGIONS = ("us", "eu")


class TtcError(Exception):
    """The price table could not be downloaded or installed."""


def download_price_table(client: httpx.Client, region: str, dest: Path) -> int:
    """Stream the price table zip for `region` ('us' or 'eu') to `dest`. Returns its size."""
    if region not in REGIONS:
        raise ValueError(f"unknown TTC region {region!r}")
    url = PRICE_TABLE_URL.format(region=region)
    try:
        with open(dest, "xb") as f:
            return http.download(client, url, f.write, max_bytes=PRICE_TABLE_MAX_BYTES)
    except (httpx.HTTPError, http.DisallowedURLError, http.ResponseTooLargeError) as exc:
        raise TtcError(f"could not download the {region.upper()} price table: {exc}") from exc
