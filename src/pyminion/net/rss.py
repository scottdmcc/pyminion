"""The user's ESOUI favorites RSS feed. Only the add-on IDs in item links are used."""

import re
import xml.etree.ElementTree as ET  # noqa: S405 (only for the ParseError type; parsing uses defusedxml)

import httpx
from defusedxml import DefusedXmlException
from defusedxml.ElementTree import fromstring

from pyminion.net import http

RSS_MAX_BYTES = 2 * 1024 * 1024
MAX_ITEMS = 5000

# Add-on page links: .../downloads/info1234-Name.html or .../downloads/fileinfo.php?id=1234.
# The link is never fetched (the ID is looked up in the catalog), so http:// is accepted too.
_ADDON_LINK = re.compile(
    r"https?://(?:www\.)?esoui\.com/downloads/"
    r"(?:info(\d{1,9})-[^\s/?#]*\.html|fileinfo\.php\?(?:[^\s#]*&)?id=(\d{1,9}))(?:[&#][^\s]*)?",
    re.IGNORECASE,
)


class RssError(Exception):
    """The feed could not be fetched or parsed."""


def addon_uid(link: str) -> int | None:
    match = _ADDON_LINK.fullmatch(link.strip())
    if match is None:
        return None
    return int(match.group(1) or match.group(2))


def parse_favorites(data: bytes) -> list[int]:
    """Add-on IDs linked from the feed's items, in feed order, without duplicates.

    Accepts RSS 2.0 (<item><link>) and Atom (<entry><link href>). Everything else in the feed
    (titles, descriptions) is ignored. defusedxml refuses entity declarations and external
    references, so entity expansion attacks fail.
    """
    try:
        root = fromstring(data)
    except (DefusedXmlException, ET.ParseError) as exc:
        raise RssError(f"the favorites feed is not valid RSS: {exc}") from exc
    uids: dict[int, None] = {}
    for element in root.iter():
        tag = element.tag.rsplit("}", 1)[-1] if isinstance(element.tag, str) else ""
        if tag not in ("item", "entry"):
            continue
        for child in element:
            child_tag = child.tag.rsplit("}", 1)[-1] if isinstance(child.tag, str) else ""
            if child_tag != "link":
                continue
            uid = addon_uid(child.get("href") or child.text or "")
            if uid is not None:
                uids[uid] = None
                break
        if len(uids) >= MAX_ITEMS:
            break
    return list(uids)


def fetch_favorites(client: httpx.Client, url: str) -> list[int]:
    try:
        response = http.get(client, url, max_bytes=RSS_MAX_BYTES)
    except (httpx.HTTPError, http.DisallowedURLError, http.ResponseTooLargeError) as exc:
        raise RssError(f"could not download the favorites feed: {exc}") from exc
    return parse_favorites(response.content)
