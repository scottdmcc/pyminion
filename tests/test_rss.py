import httpx
import pytest

from pyminion.net.rss import RssError, addon_uid, fetch_favorites, parse_favorites

RSS = b"""<?xml version="1.0" encoding="ISO-8859-1"?>
<rss version="2.0"><channel><title>Favorites</title>
  <link>https://www.esoui.com</link>
  <item><title>Foo &amp; Bar</title><link>https://www.esoui.com/downloads/info7-FooBar.html</link></item>
  <item><title>Lib</title><link>http://esoui.com/downloads/fileinfo.php?id=42</link></item>
  <item><title>Again</title><link>https://www.esoui.com/downloads/info7-FooBar.html#info</link></item>
  <item><title>Elsewhere</title><link>https://evil.example/downloads/info9-X.html</link></item>
  <item><title>No link</title></item>
</channel></rss>"""

ATOM = b"""<feed xmlns="http://www.w3.org/2005/Atom"><title>f</title>
  <entry><title>A</title><link href="https://www.esoui.com/downloads/info3-A.html"/></entry>
</feed>"""


def test_parse_rss() -> None:
    assert parse_favorites(RSS) == [7, 42]  # channel link ignored, duplicates and others dropped


def test_parse_atom() -> None:
    assert parse_favorites(ATOM) == [3]


@pytest.mark.parametrize(
    ("link", "uid"),
    [
        ("https://www.esoui.com/downloads/info1245-LibAddonMenu-2.0.html", 1245),
        ("  https://www.esoui.com/downloads/fileinfo.php?s=abc&id=12  ", 12),
        ("https://www.esoui.com.evil.example/downloads/info1-X.html", None),
        ("https://www.esoui.com/downloads/info1-X.html/../../x", None),
        ("javascript:alert(1)", None),
        ("", None),
    ],
)
def test_addon_uid(link: str, uid: int | None) -> None:
    assert addon_uid(link) == uid


def test_rejects_entity_expansion() -> None:
    bomb = b"""<?xml version="1.0"?>
<!DOCTYPE rss [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;">]>
<rss><channel><item><link>&b;</link></item></channel></rss>"""
    with pytest.raises(RssError):
        parse_favorites(bomb)


def test_rejects_external_entities() -> None:
    xxe = b"""<?xml version="1.0"?>
<!DOCTYPE rss [<!ENTITY x SYSTEM "file:///etc/passwd">]>
<rss><channel><item><link>&x;</link></item></channel></rss>"""
    with pytest.raises(RssError):
        parse_favorites(xxe)


def test_rejects_garbage() -> None:
    with pytest.raises(RssError):
        parse_favorites(b"<html><body>Not found")


def test_fetch_favorites() -> None:
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, content=RSS)))
    assert fetch_favorites(client, "https://www.esoui.com/rss.php?u=1") == [7, 42]
    with pytest.raises(RssError, match="refusing"):
        fetch_favorites(client, "https://evil.example/rss")
