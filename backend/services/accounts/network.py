import asyncio
import ipaddress
import socket
import time
from dataclasses import dataclass

import httpx
from fastapi import HTTPException, status

from brokers.network.http import http_client
from brokers.network.route import Route
from brokers.shared.base import RouteFailed

from ...config.settings import settings
from ...schemas.addresses import inside_server
from ...schemas.network import PublicIp

DNS_TIMEOUT = 5.0
CACHE_SECONDS = 600
FAILED_CACHE_SECONDS = 60
TIMEOUT = httpx.Timeout(8.0, connect=5.0)
# Some proxies only connect to brokers, so they refuse the IP services. These brokers' own addresses answer
# with the IP they see, without a login.
BROKER_TRACES = (
    "https://api.kite.trade/cdn-cgi/trace",
    "https://api.upstox.com/cdn-cgi/trace",
    "https://api-t1.fyers.in/cdn-cgi/trace",
)

_cache: dict[str, tuple[float, str | None]] = {}


@dataclass(frozen=True)
class IpProbe:
    ip: str | None
    latency_ms: int | None
    error: str | None


async def addresses_of(host: str) -> list[str]:
    try:
        return [str(ipaddress.ip_address(host))]
    except ValueError:
        pass
    loop = asyncio.get_running_loop()
    try:
        found = await asyncio.wait_for(loop.getaddrinfo(host, None, type=socket.SOCK_STREAM), DNS_TIMEOUT)
    except (OSError, TimeoutError):
        return []
    return sorted({str(info[4][0]) for info in found})


async def inside_address(host: str) -> str | None:
    return next((address for address in await addresses_of(host) if inside_server(address)), None)


def _seen_ip(text: str) -> str:
    traced = next((line[3:] for line in text.splitlines() if line.startswith("ip=")), None)
    return (traced or text).strip()


async def probe_public_ip(route: Route | None = None) -> IpProbe:
    async with http_client(None, route, timeout=TIMEOUT) as client:
        urls = list(settings.public_ip_urls)
        failed: str | None = None
        while urls:
            url = urls.pop(0)
            started = time.monotonic()
            try:
                response = await client.get(url)
                if not response.is_success:
                    continue
                address = ipaddress.ip_address(_seen_ip(response.text))
            except RouteFailed as exc:
                if route is None or exc.message == route.failure(route.refused):
                    return IpProbe(None, None, exc.message)
                if failed is None:
                    # An IPv6-only proxy can't reach the IPv4 services; the last one has both.
                    failed = exc.message
                    urls = [*urls[-1:], *(() if exc.transient else BROKER_TRACES)]
                continue
            except (httpx.HTTPError, ValueError):
                continue
            if address.is_global:
                return IpProbe(str(address), round((time.monotonic() - started) * 1000), None)
    if failed is not None:
        return IpProbe(None, None, failed)
    if route is None:
        return IpProbe(None, None, "Couldn't detect this server's public IP.")
    return IpProbe(None, None, route.failure("no IP check service answered through it"))


async def detect_public_ip() -> str | None:
    cached = _cache.get("ip")
    if cached:
        age = time.monotonic() - cached[0]
        if age < (CACHE_SECONDS if cached[1] else FAILED_CACHE_SECONDS):
            return cached[1]
    probe = await probe_public_ip()
    _cache["ip"] = (time.monotonic(), probe.ip)
    return probe.ip


async def public_ip() -> PublicIp:
    ip = await detect_public_ip()
    if not ip:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Couldn't detect this server's public IP. Check its internet connection.",
        )
    return PublicIp(ip=ip)
