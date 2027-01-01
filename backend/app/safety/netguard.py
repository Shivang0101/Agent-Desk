"""Outbound HTTP to addresses we did not choose, without letting them point back at us.

An agent can be told to fetch any URL, and a connector's URL comes from a person. The request leaves
from inside our network, so an unguarded fetch could be aimed at the credentials endpoint of the
container (169.254.170.2), the database, or an internal service. This is called server-side request
forgery (SSRF).

Checking the URL first is not enough: the name can resolve to a public address when checked and a
private one a moment later. So the check happens when the connection is made. We look up the name,
refuse if any answer is not a public address, and connect to the exact address that was checked. The
certificate is still verified against the name, and redirects are never followed automatically.
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import httpcore
import httpx

if TYPE_CHECKING:
    import httpx2

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address
Resolver = Callable[[str, int], Awaitable[list[str]]]
_NAT64 = ipaddress.ip_network("64:ff9b::/96")
_NAT64_LOCAL = ipaddress.ip_network("64:ff9b:1::/48")


class BlockedDestination(Exception):
    pass


def is_public(value: str | IPAddress) -> bool:
    ip = ipaddress.ip_address(value) if isinstance(value, str) else value
    if isinstance(ip, ipaddress.IPv6Address):
        if ip in _NAT64_LOCAL:
            return False
        # Several IPv6 forms carry an IPv4 address inside; judge them by that address.
        inner = ip.ipv4_mapped or ip.sixtofour or (ip.teredo[1] if ip.teredo else None)
        if ip in _NAT64:
            inner = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
        if inner is not None:
            return is_public(inner)
    return bool(ip.is_global) and not (ip.is_multicast or ip.is_reserved or ip.is_unspecified)


def host_of(url: str) -> str:
    return (urlsplit(url).hostname or "").lower()


def check_url(url: str, *, allow_http: bool = False, allow_private: bool = False) -> str:
    """Early, friendly checks for when a URL is saved. The one that protects us is at connect time."""
    parts = urlsplit(url)
    if parts.scheme != "https" and not ((allow_http or allow_private) and parts.scheme == "http"):
        raise BlockedDestination("the address must use https")
    if parts.username or parts.password:
        raise BlockedDestination("the address must not contain a user name or password")
    if not parts.hostname:
        raise BlockedDestination("the address has no host")
    try:
        port = parts.port
    except ValueError:
        raise BlockedDestination("the port is not valid") from None
    if not allow_private:
        if port not in (None, 443, 8443, 80 if allow_http else 443):
            raise BlockedDestination(f"port {port} is not allowed")
        try:
            public = is_public(parts.hostname)
        except ValueError:
            public = not (
                parts.hostname.lower() == "localhost"
                or parts.hostname.lower().endswith((".localhost", ".internal", ".local"))
            )
        if not public:
            raise BlockedDestination("the address points inside a private network")
    return url


async def _resolve(host: str, port: int) -> list[str]:
    infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(str(i[4][0]) for i in infos))


def _backend(core: Any, allow_private: bool, resolver: Resolver) -> Any:
    class Pinned(core.AsyncNetworkBackend):  # type: ignore[misc,name-defined]
        def __init__(self) -> None:
            self.inner = core.AnyIOBackend()

        async def connect_tcp(
            self,
            host: str,
            port: int,
            timeout: float | None = None,
            local_address: str | None = None,
            socket_options: Any = None,
        ) -> Any:
            try:
                addresses = [str(ipaddress.ip_address(host.strip("[]")))]
            except ValueError:
                try:
                    addresses = await asyncio.wait_for(resolver(host, port), timeout=5)
                except (OSError, TimeoutError) as e:
                    raise core.ConnectError(f"could not find {host}") from e
            if not addresses:
                raise core.ConnectError(f"could not find {host}")
            if not allow_private and any(not is_public(a) for a in addresses):
                raise BlockedDestination(f"{host} points inside a private network")
            return await self.inner.connect_tcp(
                addresses[0], port, timeout=timeout, local_address=local_address, socket_options=socket_options
            )

        async def connect_unix_socket(self, *args: Any, **kwargs: Any) -> Any:
            raise BlockedDestination("unix sockets are not allowed")

        async def sleep(self, seconds: float) -> None:
            await self.inner.sleep(seconds)

    return Pinned()


def _client(http: Any, core: Any, allow_private: bool, resolver: Resolver, **kwargs: Any) -> Any:
    # trust_env=False: a proxy would look names up itself and skip the check.
    transport = http.AsyncHTTPTransport(trust_env=False)
    transport._pool = core.AsyncConnectionPool(  # neither library has a public hook for the network backend
        ssl_context=http.create_ssl_context(),
        max_connections=50,
        max_keepalive_connections=10,
        keepalive_expiry=5,
        network_backend=_backend(core, allow_private, resolver),
    )
    return http.AsyncClient(transport=transport, follow_redirects=False, trust_env=False, **kwargs)


def guarded_client(
    *, allow_private: bool = False, resolver: Resolver = _resolve, **kwargs: Any
) -> httpx.AsyncClient:
    kwargs.setdefault("timeout", httpx.Timeout(20, connect=5))
    return _client(httpx, httpcore, allow_private, resolver, **kwargs)


def guarded_mcp_client(
    *, allow_private: bool = False, resolver: Resolver = _resolve, **kwargs: Any
) -> httpx2.AsyncClient:
    """The same for the MCP library, which uses httpx2."""
    import httpcore2
    import httpx2

    kwargs.setdefault("timeout", httpx2.Timeout(30, read=120))
    return _client(httpx2, httpcore2, allow_private, resolver, **kwargs)
