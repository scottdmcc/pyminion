import httpx
import pytest

from pyminion.net import http


@pytest.mark.parametrize(
    "url",
    ["https://api.mmoui.com/v3/x.json", "https://www.esoui.com/downloads/info7-X.html"],
)
def test_allowed_urls(url: str) -> None:
    assert http.is_allowed_url(url)


@pytest.mark.parametrize(
    "url",
    [
        "http://api.mmoui.com/x",
        "https://evil.example/x",
        "https://api.mmoui.com.evil.example/x",
        "https://user:pw@api.mmoui.com/x",
        "https://api.mmoui.com:8443/x",
        "file:///etc/passwd",
        "https://[::1",
    ],
)
def test_disallowed_urls(url: str) -> None:
    assert not http.is_allowed_url(url)


def client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_get_follows_allowed_redirect() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/start":
            return httpx.Response(302, headers={"Location": "/end"})
        return httpx.Response(200, content=b"ok")

    response = http.get(client(handler), "https://api.mmoui.com/start", max_bytes=10)
    assert response.content == b"ok"
    assert response.url == "https://api.mmoui.com/end"


def test_get_refuses_redirect_off_allowlist() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": "https://evil.example/x"})

    with pytest.raises(http.DisallowedURLError):
        http.get(client(handler), "https://api.mmoui.com/start", max_bytes=10)


def test_get_refuses_redirect_loop() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": "/again"})

    with pytest.raises(httpx.TooManyRedirects):
        http.get(client(handler), "https://api.mmoui.com/start", max_bytes=10)


def test_get_enforces_size_cap() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"x" * 100)

    with pytest.raises(http.ResponseTooLargeError):
        http.get(client(handler), "https://api.mmoui.com/big", max_bytes=10)


def test_get_raises_for_http_errors() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500)

    with pytest.raises(httpx.HTTPStatusError):
        http.get(client(handler), "https://api.mmoui.com/x", max_bytes=10)
