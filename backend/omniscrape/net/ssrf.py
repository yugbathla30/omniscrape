"""Decides which hosts, addresses and ports may be contacted. Everything that opens a connection asks this guard.

`check_url` is a cheap early check of a URL. `resolve` is the one that counts: it is called at connect time, and callers
connect to exactly the addresses it returns, so a name can't point somewhere else between the check and the connection.
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import socket
from collections.abc import Awaitable, Callable, Iterable

from omniscrape.enums import ErrorClass
from omniscrape.errors import FetchError, SsrfError
from omniscrape.net.urls import canonical_host

log = logging.getLogger(__name__)

Resolver = Callable[[str, int], Awaitable[Iterable[str]]]
IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address

DEFAULT_PORTS = (80, 443, 8080, 8443)
_NO_SUCH_NAME = {socket.EAI_NONAME, getattr(socket, "EAI_NODATA", socket.EAI_NONAME)}

# Listed here instead of relying on ipaddress.is_global, whose answers changed between Python releases.
_BLOCKED_V4 = tuple(
    ipaddress.IPv4Network(network)
    for network in (
        "0.0.0.0/8",  # this network, unspecified
        "10.0.0.0/8",  # private
        "100.64.0.0/10",  # carrier-grade NAT, also Alibaba Cloud metadata (100.100.100.200)
        "127.0.0.0/8",  # loopback
        "168.63.129.16/32",  # Azure platform endpoint, on a public address
        "169.254.0.0/16",  # link-local, cloud metadata
        "172.16.0.0/12",  # private
        "192.0.0.0/24",  # protocol assignments, also Oracle Cloud metadata (192.0.0.192)
        "192.0.2.0/24",  # documentation
        "192.31.196.0/24",  # AS112
        "192.52.193.0/24",  # AMT relays
        "192.88.99.0/24",  # 6to4 relays
        "192.168.0.0/16",  # private
        "192.175.48.0/24",  # AS112
        "198.18.0.0/15",  # benchmarking
        "198.51.100.0/24",  # documentation
        "203.0.113.0/24",  # documentation
        "224.0.0.0/4",  # multicast
        "240.0.0.0/4",  # reserved, broadcast
    )
)
# Only 2000::/3 is handed out for public use. That leaves out loopback, unique local (with AWS metadata at fd00:ec2::254),
# link-local, multicast, and the IPv4-mapped and IPv4-compatible forms, which no public DNS record has a reason to use.
_PUBLIC_V6 = ipaddress.IPv6Network("2000::/3")
_BLOCKED_V6 = tuple(
    ipaddress.IPv6Network(network)
    for network in (
        "2001::/23",  # protocol assignments: Teredo, benchmarking, ORCHID
        "2001:db8::/32",  # documentation
        "2002::/16",  # 6to4, which can carry any IPv4 address
        "2620:4f:8000::/48",  # AS112
        "3ffe::/16",  # former 6bone
        "3fff::/20",  # documentation
    )
)
# Networks without IPv4 reach IPv4 sites through this prefix, so the address inside decides.
_NAT64 = ipaddress.IPv6Network("64:ff9b::/96")

# Refused even for allow-listed names: no test site lives here, but credentials do.
_METADATA = frozenset(
    ipaddress.ip_address(address)
    for address in (
        "169.254.169.254",
        "169.254.170.2",
        "169.254.170.23",
        "100.100.100.200",
        "168.63.129.16",
        "192.0.0.192",
        "fd00:ec2::254",
        "fd00:ec2::23",
        "fd20:ce::254",
    )
)

_LOCAL_SUFFIXES = (
    ".arpa",
    ".corp",
    ".home",
    ".internal",  # metadata.google.internal among others
    ".intranet",
    ".lan",
    ".local",
    ".localdomain",
    ".localhost",
    ".private",
    ".svc",
)


def is_public_address(address: IPAddress) -> bool:
    if isinstance(address, ipaddress.IPv4Address):
        return not any(address in network for network in _BLOCKED_V4)
    if address in _NAT64:
        return is_public_address(_low_v4(address))
    return address.scope_id is None and address in _PUBLIC_V6 and not any(address in n for n in _BLOCKED_V6)


def _is_metadata(address: IPAddress) -> bool:
    if isinstance(address, ipaddress.IPv6Address) and (address.ipv4_mapped or address in _NAT64):
        address = _low_v4(address)
    return address in _METADATA


def _low_v4(address: ipaddress.IPv6Address) -> ipaddress.IPv4Address:
    return ipaddress.IPv4Address(int(address) & 0xFFFFFFFF)


async def system_resolver(host: str, port: int) -> list[str]:
    found = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return [str(sockaddr[0]) for *_, sockaddr in found]


class UnknownHostError(FetchError):
    """The name doesn't exist. Unlike a DNS server that is down, trying again doesn't help."""

    def __init__(self, host: str):
        super().__init__(f"{host} did not resolve", ErrorClass.DNS)


class SsrfGuard:
    """Refuses private, local, reserved and metadata destinations.

    `allow_hosts` takes "host" or "host:port" entries that are exempt from the name, address and port checks. The exemption
    follows the name in the URL: allowing "localhost" doesn't allow another name that resolves to 127.0.0.1.
    """

    def __init__(
        self,
        allow_hosts: Iterable[str] = (),
        allowed_ports: Iterable[int] = DEFAULT_PORTS,
        resolver: Resolver | None = None,
    ):
        self._allowed_ports = frozenset(allowed_ports)
        self._resolver = resolver or system_resolver
        self._exempt = {self._exemption(entry) for entry in allow_hosts if entry.strip()}

    @staticmethod
    def _exemption(entry: str) -> tuple[str, int | None]:
        host, port = _split_host_port(entry.strip())
        canonical = _canonical(host)
        if canonical is None or (port and not port.isdigit()):
            raise ValueError(f"Not a host or host:port: {entry!r}")
        return canonical, int(port) if port else None

    def check_url(self, url: str) -> None:
        """Scheme, credentials in the URL, port, literal addresses and blocked names. Doesn't resolve anything."""
        head = url.strip().partition("#")[0].partition("?")[0]
        scheme, separator, rest = head.partition("://")
        if not separator or scheme.lower() not in ("http", "https"):
            raise SsrfError("Only http and https addresses can be fetched", url=url)
        authority = rest.partition("/")[0]
        # Parsers disagree about these, so whatever reads the URL after this check could see another host.
        if "\\" in authority or any(c < " " for c in url.strip()):
            raise SsrfError("The address contains characters that are not allowed", url=url)
        if "@" in authority:
            raise SsrfError(
                "Addresses with a user name or password are not fetched. Add a credential instead", url=url
            )
        host, port = _split_host_port(authority)
        if port and not (port.isascii() and port.isdigit() and len(port) <= 5):
            raise SsrfError("The port is not valid", url=url)
        try:
            self._check_authority(host, int(port) if port else 443 if scheme.lower() == "https" else 80)
        except SsrfError as exc:
            exc.url = url
            raise

    def is_exempt(self, host: str, port: int) -> bool:
        canonical = _canonical(host)
        return (canonical, None) in self._exempt or (canonical, port) in self._exempt

    async def resolve(self, host: str, port: int) -> list[str]:
        """Addresses that may be connected to for this host and port. If any address is bad, all are refused."""
        host, exempt = self._check_authority(host, port)
        literal = _parse_ip(host)
        if literal is not None:
            return [str(literal)]
        try:
            found = list(dict.fromkeys(await self._resolver(host, port)))
        except UnicodeError as exc:
            raise UnknownHostError(host) from exc
        except OSError as exc:
            if isinstance(exc, socket.gaierror) and exc.errno in _NO_SUCH_NAME:
                raise UnknownHostError(host) from exc
            raise FetchError(f"{host} could not be looked up", ErrorClass.DNS) from exc
        if not found:
            raise UnknownHostError(host)
        for text in found:
            address = _parse_ip(text)
            if address is None or _is_metadata(address) or not (exempt or is_public_address(address)):
                # The address stays out of the message, or people could map an internal network by its names.
                log.warning("Refused %s: it resolves to %s", host, text)
                raise SsrfError(
                    f"{host} resolves to a private or reserved address. Bots only visit public websites"
                )
        return found

    def _check_authority(self, host: str, port: int) -> tuple[str, bool]:
        """(canonical host without brackets, exempt)."""
        canonical = _canonical(host)
        if canonical is None:
            raise SsrfError("The host name is not valid")
        address = _parse_ip(canonical)
        if self.is_exempt(canonical, port):
            if address is not None and _is_metadata(address):
                raise SsrfError(f"{canonical} is a cloud metadata address")
            return canonical, True
        if address is not None:
            if not is_public_address(address):
                raise SsrfError(
                    f"{canonical} is a private or reserved address. Bots only visit public websites"
                )
        elif "." not in canonical or canonical.endswith(_LOCAL_SUFFIXES):
            raise SsrfError(f"{canonical} is a name on the local network. Bots only visit public websites")
        if port not in self._allowed_ports:
            raise SsrfError(f"Port {port} is not allowed")
        return canonical, False


def _split_host_port(authority: str) -> tuple[str, str]:
    if authority.startswith("["):
        host, _, rest = authority.partition("]")
        # Anything but ":port" after the bracket makes the port invalid.
        return host + "]", rest.removeprefix(":") if rest.startswith(":") or not rest else "invalid"
    if authority.count(":") > 1:  # a bare IPv6 address, as in httpcore or allow_hosts
        return authority, ""
    host, _, port = authority.partition(":")
    return host, port


def _canonical(host: str) -> str | None:
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    canonical = canonical_host(host)
    return canonical.strip("[]") if canonical else None


def _parse_ip(text: str) -> IPAddress | None:
    try:
        return ipaddress.ip_address(text)
    except ValueError:
        return None
