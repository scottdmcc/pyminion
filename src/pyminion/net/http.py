"""Hardened HTTP access: HTTPS only, host allowlist on every hop, timeouts, response size caps."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit

import httpx

from pyminion import __version__

ALLOWED_HOSTS = frozenset(
    {
        "api.mmoui.com",
        "cdn.mmoui.com",
        "cdn-eso.mmoui.com",
        "www.esoui.com",
        "esoui.com",
        "cdn.esoui.com",
        "us.tamrieltradecentre.com",  # price tables (net/ttc.py)
        "eu.tamrieltradecentre.com",
    }
)
MAX_REDIRECTS = 5
_TIMEOUT = httpx.Timeout(30.0, connect=10.0)


class DisallowedURLError(ValueError):
    """The URL is not HTTPS or its host is not on the allowlist."""


class ResponseTooLargeError(Exception):
    """The response body exceeded the caller's size cap."""


@dataclass(frozen=True)
class Response:
    url: str
    status_code: int
    headers: httpx.Headers
    content: bytes


def is_allowed_url(url: str, hosts: frozenset[str] = ALLOWED_HOSTS) -> bool:
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return False
    return (
        parts.scheme == "https"
        and parts.hostname in hosts
        and port in (None, 443)
        and not parts.username
        and not parts.password
    )


def check_url(url: str) -> None:
    if not is_allowed_url(url):
        raise DisallowedURLError(f"refusing to fetch {url!r}")


def make_client() -> httpx.Client:
    # Redirects are followed manually in get() so every hop is checked against the allowlist.
    return httpx.Client(
        follow_redirects=False,
        timeout=_TIMEOUT,
        headers={"User-Agent": f"PyMinion/{__version__}"},
    )


@contextmanager
def _open(client: httpx.Client, url: str) -> Iterator[httpx.Response]:
    """Stream a GET, following redirects only to allowlisted URLs. Raises for non-2xx."""
    for _ in range(MAX_REDIRECTS + 1):
        check_url(url)
        with client.stream("GET", url) as response:
            if response.is_redirect:
                url = urljoin(url, response.headers["Location"])
                continue
            response.raise_for_status()
            yield response
            return
    raise httpx.TooManyRedirects(f"more than {MAX_REDIRECTS} redirects", request=None)


def _capped_chunks(response: httpx.Response, max_bytes: int) -> Iterator[bytes]:
    declared = response.headers.get("Content-Length")
    if declared and declared.isdigit() and int(declared) > max_bytes:
        raise ResponseTooLargeError(f"{response.url} declares {declared} bytes")
    total = 0
    for chunk in response.iter_bytes():
        total += len(chunk)
        if total > max_bytes:
            raise ResponseTooLargeError(f"{response.url} exceeded {max_bytes} bytes")
        yield chunk


def get(client: httpx.Client, url: str, *, max_bytes: int) -> Response:
    """GET `url` into memory. Raises for non-2xx, disallowed URLs, or bodies larger than
    `max_bytes` (measured after decompression)."""
    with _open(client, url) as response:
        content = b"".join(_capped_chunks(response, max_bytes))
        return Response(str(response.url), response.status_code, response.headers, content)


def download(
    client: httpx.Client, url: str, sink: Callable[[bytes], object], *, max_bytes: int
) -> int:
    """Stream `url` into `sink` chunk by chunk, with the same checks as get(). Returns the size."""
    total = 0
    with _open(client, url) as response:
        for chunk in _capped_chunks(response, max_bytes):
            sink(chunk)
            total += len(chunk)
    return total
