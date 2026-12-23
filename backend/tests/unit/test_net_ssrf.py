"""What the SSRF guard refuses, by URL and by resolved address."""

from __future__ import annotations

import ipaddress
import socket

import pytest

from omniscrape.enums import ErrorClass
from omniscrape.errors import FetchError, SsrfError
from omniscrape.net.ssrf import SsrfGuard, is_public_address

PUBLIC = "93.184.216.34"

BAD_ADDRESSES = {
    "loopback": ["127.0.0.1", "127.255.0.9", "::1"],
    "unspecified": ["0.0.0.0", "0.1.2.3", "::"],
    "private": ["10.0.0.1", "172.16.0.1", "172.31.255.255", "192.168.1.1", "fc00::1", "fd12:3456::1"],
    "link-local": ["169.254.1.1", "fe80::1", "fe80::1%eth0", "fec0::1"],
    "cgnat": ["100.64.0.1", "100.127.255.255"],
    "multicast": ["224.0.0.1", "239.1.1.1", "ff02::1", "ff0e::1"],
    "reserved": ["240.0.0.1", "255.255.255.255", "192.0.0.8", "192.88.99.1", "4000::1", "3ffe::1", "100::1"],
    "benchmarking": ["198.18.0.1", "198.19.255.255", "2001:2::1"],
    "documentation": ["192.0.2.1", "198.51.100.1", "203.0.113.1", "2001:db8::1", "3fff::1"],
    "metadata": [
        "169.254.169.254",
        "100.100.100.200",
        "168.63.129.16",
        "192.0.0.192",
        "fd00:ec2::254",
        "fd20:ce::254",
    ],
    "ipv4-mapped": ["::ffff:127.0.0.1", "::ffff:10.0.0.1", "::ffff:169.254.169.254"],
    "ipv4-compatible": ["::127.0.0.1", "::10.0.0.1"],
    "nat64": ["64:ff9b::127.0.0.1", "64:ff9b::a00:1", "64:ff9b::169.254.169.254", "64:ff9b:1::1"],
    "6to4": ["2002:7f00:1::1", "2002:a00:1::1", "2002:c0a8:101::"],
    "teredo": ["2001:0:4136:e378:8000:63bf:80ff:fffe", "2001::7f00:1"],
}
GOOD_ADDRESSES = [
    PUBLIC,
    "1.1.1.1",
    "100.63.255.255",
    "100.128.0.1",
    "172.15.0.1",
    "172.32.0.1",
    "198.17.0.1",
    "223.255.255.255",
    "2606:4700:4700::1111",
    "2001:4860:4860::8888",
    "2a00:1450:4001::1",
    f"64:ff9b::{PUBLIC}",
]


def resolver(*addresses: str):
    async def resolve(host: str, port: int) -> list[str]:
        return list(addresses)

    return resolve


@pytest.mark.parametrize("address", [a for group in BAD_ADDRESSES.values() for a in group])
async def test_bad_addresses(address):
    assert not is_public_address(ipaddress.ip_address(address))
    with pytest.raises(SsrfError) as caught:
        await SsrfGuard(resolver=resolver(address)).resolve("site.example.com", 443)
    assert caught.value.error_class is ErrorClass.SSRF_BLOCKED
    assert address not in str(caught.value), "the message must not reveal what an internal name resolves to"
    with pytest.raises(SsrfError):
        await SsrfGuard().resolve(address, 443)
    if "%" not in address:
        with pytest.raises(SsrfError):
            SsrfGuard().check_url(f"http://[{address}]/" if ":" in address else f"http://{address}/")


@pytest.mark.parametrize("address", GOOD_ADDRESSES)
async def test_public_addresses(address):
    guard = SsrfGuard(resolver=resolver(address))
    guard.check_url(f"https://[{address}]/" if ":" in address else f"https://{address}/")
    assert await guard.resolve("site.example.com", 443) == [address]
    assert [ipaddress.ip_address(a) for a in await guard.resolve(address, 443)] == [
        ipaddress.ip_address(address)
    ]


@pytest.mark.parametrize(
    "host",
    [
        "2130706433",
        "0x7f000001",
        "0x7F.0.0.1",
        "017700000001",
        "0177.0.0.1",
        "127.1",
        "127.0.1",
        "0",
        "１２７.0.0.1",
        "127.0.0.1.",
        "0xa9fea9fe",
        "169.254.43518",
        "[0:0:0:0:0:ffff:7f00:1]",
        "[::ffff:169.254.169.254]",
        "[0000::1]",
    ],
)
async def test_odd_spellings(host):
    with pytest.raises(SsrfError):
        SsrfGuard().check_url(f"http://{host}/")
    with pytest.raises(SsrfError):
        await SsrfGuard(resolver=resolver(PUBLIC)).resolve(host, 80)


@pytest.mark.parametrize(
    "host",
    [
        "localhost",
        "LOCALHOST.",
        "app.localhost",
        "printer",
        "printer.local",
        "metadata",
        "metadata.google.internal",
        "db.corp",
        "nas.lan",
        "router.home.arpa",
        "api.default.svc",
        "api.default.svc.cluster.local",
    ],
)
async def test_local_names(host):
    guard = SsrfGuard(resolver=resolver(PUBLIC))
    with pytest.raises(SsrfError):
        guard.check_url(f"https://{host}/")
    with pytest.raises(SsrfError):
        await guard.resolve(host, 443)


@pytest.mark.parametrize(
    "url",
    [
        "",
        "example.com",
        "//example.com/",
        "ftp://example.com/",
        "file:///etc/passwd",
        "gopher://example.com/",
        "javascript:alert(1)",
        "http:/example.com",
        "https://user@example.com/",
        "https://user:secret@example.com/",
        "https://@example.com/",
        "https://example.com\\@127.0.0.1/",
        "https://example.com:22/",
        "https://example.com:6379/",
        "https://example.com:0/",
        "https://example.com:99999/",
        "https://example.com:x/",
        "https://[::1]x:80/",
        "https:///path",
        "https://exa mple.com/",
        "https://exa\tmple.com/",
        "https://example.com/\r\nHost: evil",
    ],
)
def test_bad_urls(url):
    with pytest.raises(SsrfError) as caught:
        SsrfGuard().check_url(url)
    assert caught.value.url == url


def test_good_urls():
    guard = SsrfGuard()
    for url in (
        "https://example.com",
        "HTTP://Example.com:8080/a@b?u=http://x:y@z/#f",
        "https://bücher.example:8443/",
    ):
        guard.check_url(url)
    SsrfGuard(allowed_ports=[9999]).check_url("http://example.com:9999/")
    with pytest.raises(SsrfError):
        SsrfGuard(allowed_ports=[9999]).check_url("http://example.com/")


async def test_one_bad_address_refuses_all():
    for addresses in ((PUBLIC, "10.0.0.1"), ("10.0.0.1", PUBLIC), (PUBLIC, "::1"), (PUBLIC, "nonsense")):
        with pytest.raises(SsrfError):
            await SsrfGuard(resolver=resolver(*addresses)).resolve("example.com", 443)
    guard = SsrfGuard(resolver=resolver(PUBLIC, "1.1.1.1", PUBLIC))
    assert await guard.resolve("example.com", 443) == [PUBLIC, "1.1.1.1"]


async def test_names_that_do_not_resolve():
    async def failing(host: str, port: int) -> list[str]:
        raise socket.gaierror(socket.EAI_NONAME, "unknown")

    for broken in (failing, resolver()):
        with pytest.raises(FetchError) as caught:
            await SsrfGuard(resolver=broken).resolve("missing.example.com", 443)
        assert caught.value.error_class is ErrorClass.DNS


async def test_system_resolver():
    assert "127.0.0.1" in await SsrfGuard(allow_hosts=["localhost"]).resolve("localhost", 80)


async def test_allowed_hosts_are_exempt_by_name_only():
    guard = SsrfGuard(
        allow_hosts=["demo-site", "127.0.0.1:9000", "[::1]:9000"], resolver=resolver("127.0.0.1")
    )
    guard.check_url("http://demo-site:1234/")
    guard.check_url("http://127.0.0.1:9000/")
    guard.check_url("http://0x7f.1:9000/")
    guard.check_url("http://[::1]:9000/")
    assert await guard.resolve("Demo-Site", 1234) == ["127.0.0.1"]
    assert await guard.resolve("127.0.0.1", 9000) == ["127.0.0.1"]
    for host, port in (
        ("127.0.0.1", 80),
        ("127.0.0.1", 9001),
        ("other.example.com", 80),
        ("::1", 80),
        ("sub.demo-site", 80),
    ):
        with pytest.raises(SsrfError):
            await guard.resolve(host, port)
    for url in ("http://user@demo-site/", "ftp://demo-site/"):
        with pytest.raises(SsrfError):
            guard.check_url(url)


async def test_metadata_is_refused_even_for_allowed_hosts():
    for address in ("169.254.169.254", "::ffff:169.254.169.254", "fd00:ec2::254"):
        guard = SsrfGuard(allow_hosts=["demo-site", address], resolver=resolver(address))
        for host in ("demo-site", address):
            with pytest.raises(SsrfError):
                await guard.resolve(host, 80)


def test_unusable_allow_list_entries_are_reported():
    with pytest.raises(ValueError, match="demo site"):
        SsrfGuard(allow_hosts=["demo site"])
    with pytest.raises(ValueError, match="demo:http"):
        SsrfGuard(allow_hosts=["demo:http"])
