"""Reading a web page someone else names: https and public addresses only, checked at every redirect."""

import asyncio
import ipaddress
import socket
import zlib
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any
from urllib.parse import urlsplit

import httpcore
import httpx

from wwft.employers import host
from wwft.messages import Message

MAX_HOPS = 5
# Why a page couldn't be read: network, a URL or host name httpx or IDNA refuses, a broken gzip body.
UNREAD = (httpx.HTTPError, httpx.InvalidURL, TimeoutError, socket.gaierror, UnicodeError, zlib.error)
_WBITS = {"gzip": 16 + zlib.MAX_WBITS, "deflate": zlib.MAX_WBITS}  # the encodings asked for


class Refused(Exception):
    """Why a page, or a hop on the way to it, is not read."""

    def __init__(self, reason: Message) -> None:
        super().__init__(reason.render())
        self.reason = reason


def _private(address: str) -> bool:
    ip = ipaddress.ip_address(address.split("%")[0])
    return not ip.is_global or ip.is_multicast or ip.is_reserved


def require_https(url: str) -> None:
    if urlsplit(url).scheme != "https":
        raise Refused(Message.of("verify.page_not_https", "Page {url} not read: not an https page.", url=url))


async def pin_public(url: str, pins: dict[str, str]) -> None:
    """Refuse a URL whose host has a private address; pin the host, as httpx connects to it, to its own."""
    name = httpx.URL(url).raw_host.decode("ascii")  # "münchen.example" as "xn--mnchen-3ya.example"
    found = await asyncio.get_running_loop().getaddrinfo(name, 443, type=socket.SOCK_STREAM)
    addresses = [str(info[4][0]) for info in found]
    if any(_private(address) for address in addresses):
        private = "Page {url} not read: {host} is not a public address."
        raise Refused(Message.of("verify.page_private", private, url=url, host=host(url)))
    pins[name] = addresses[0]


@asynccontextmanager
async def opened(
    url: str, check: Callable[[str], Awaitable[None]], get: Callable[[str], Awaitable[httpx.Response]]
) -> AsyncIterator[tuple[str, httpx.Response, bool]]:
    """Where the page was found, the page with its body unread and whether it moved, following at most
    MAX_HOPS redirects; `check` refuses a hop before `get` requests it."""
    for hop in range(MAX_HOPS + 1):
        await check(url)
        response = await get(url)
        try:
            if response.next_request is None:
                yield url, response, hop > 0
                return
            url = str(response.next_request.url)
        finally:
            await response.aclose()
    many = "Page {url} not read: over {hops} redirects."
    raise Refused(Message.of("verify.page_hops", many, url=url, hops=MAX_HOPS))


async def read_body(url: str, response: httpx.Response, limit: int) -> bytes:
    """The page's bytes, decompressed; refused past `limit`."""
    encoding = response.headers.get("content-encoding", "identity").lower()
    if encoding != "identity" and encoding not in _WBITS:
        unknown = "Page {url} not read: compressed in a format wwft can't read."
        raise Refused(Message.of("verify.page_encoding", unknown, url=url))
    inflate = zlib.decompressobj(_WBITS[encoding]) if encoding in _WBITS else None
    body = bytearray()
    async for chunk in response.aiter_raw():
        body += inflate.decompress(chunk, limit + 1 - len(body)) if inflate else chunk
        if len(body) > limit:
            large = "Page {url} not read: over {megabytes} MB."
            raise Refused(Message.of("verify.page_large", large, url=url, megabytes=limit // 1_000_000))
    return bytes(body)


class PinnedBackend(httpcore.AsyncNetworkBackend):
    """Connects to a host only at the address `pin_public` checked, so a second DNS answer can't
    move the request; TLS still checks the certificate against the host name."""

    def __init__(self, pins: dict[str, str]) -> None:
        self.pins = pins
        self.network = httpcore.AnyIOBackend()

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Any = None,
    ) -> httpcore.AsyncNetworkStream:
        if host not in self.pins:
            raise httpcore.ConnectError(f"{host} was not checked")
        return await self.network.connect_tcp(self.pins[host], port, timeout, local_address, socket_options)

    async def sleep(self, seconds: float) -> None:
        await self.network.sleep(seconds)


def pinned_transport(pins: dict[str, str]) -> httpx.AsyncHTTPTransport:
    transport = httpx.AsyncHTTPTransport()
    transport._pool = httpcore.AsyncConnectionPool(  # httpx takes no network backend of its own
        ssl_context=httpx.create_ssl_context(), network_backend=PinnedBackend(pins)
    )
    return transport
