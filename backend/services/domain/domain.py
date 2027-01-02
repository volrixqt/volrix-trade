from __future__ import annotations

import asyncio
import socket
from typing import Any

import httpx
from fastapi import HTTPException, Query, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from ...config.settings import settings
from ...database.session import Db, utcnow
from ...database.updates import load_setting, save_setting
from ...exceptions.errors import FieldErrors
from ...schemas.addresses import INSIDE, inside_server
from ...schemas.domain import DomainIn
from ..accounts.network import detect_public_ip
from ..updates import post_update
from .address import KEY, clean, linked, public_url, remember, stored

ADDRESS_KEY = "public_address"
CADDY_TIMEOUT = httpx.Timeout(3.0)
HTTPS_TIMEOUT = httpx.Timeout(45.0, connect=10.0)
DNS_TIMEOUT = 5.0


def _view(value: dict[str, Any]) -> dict[str, Any]:
    domain = stored(value)
    return {
        "domain": domain,
        "url": f"https://{domain}" if domain else None,
        "linked_at": value.get("linked_at") if domain else None,
        "public_url": public_url(),
        "redirect_url": f"{public_url()}/connect/{{broker}}",
    }


async def read_domain(db: Db) -> dict[str, Any]:
    value = await load_setting(db, KEY)
    await db.commit()
    return _view(value)


async def change(db: AsyncSession, domain: str | None) -> dict[str, Any]:
    value = await load_setting(db, KEY)
    before = stored(value)
    if domain == before:
        return value
    if domain is None:
        value = {}
        title = f"Unlinked {before}"
        message = (
            f"Caddy stops serving https://{before} and won't renew its certificate. Broker redirect URLs "
            f"are back to {settings.public_url}/connect/<broker>."
        )
    else:
        value = {"domain": domain, "linked_at": utcnow().isoformat()}
        title = f"Linked {domain}" if before is None else f"Moved from {before} to {domain}"
        message = (
            f"Volrix Trade answers at https://{domain} once its DNS points at this server; Caddy gets "
            f"the certificate on the first visit. Broker redirect URLs are now "
            f"https://{domain}/connect/<broker>: update them in your brokers' API apps."
        )
    await save_setting(db, KEY, value)
    await save_setting(db, ADDRESS_KEY, {"url": f"https://{domain}" if domain else settings.public_url})
    await post_update(db, level="info", category="network", title=title, message=message)
    return value


async def announce_address(db: AsyncSession) -> None:
    current = public_url()
    before = (await load_setting(db, ADDRESS_KEY)).get("url")
    if before == current:
        return
    await save_setting(db, ADDRESS_KEY, {"url": current})
    if isinstance(before, str) and before:
        await post_update(
            db,
            level="info",
            category="network",
            title=f"Volrix Trade moved to {current}",
            message=(
                f"Broker redirect URLs are now {current}/connect/<broker>: update them in your brokers' API apps "
                "before their next login."
            ),
        )


async def link_domain(body: DomainIn, db: Db) -> dict[str, Any]:
    try:
        domain = clean(body.domain)
    except ValueError as exc:
        raise FieldErrors({"domain": str(exc)}) from None
    value = await change(db, domain)
    await db.commit()
    remember(domain)
    return _view(value)


async def unlink_domain(db: Db) -> dict[str, Any]:
    await change(db, None)
    await db.commit()
    remember(None)
    return _view({})


async def _caddy(domain: str | None) -> dict[str, Any]:
    try:
        async with httpx.AsyncClient(timeout=CADDY_TIMEOUT) as client:
            response = await client.get(
                f"{settings.caddy_url}/", headers={"host": domain or "volrix.invalid"}, follow_redirects=False
            )
    except httpx.HTTPError:
        return {
            "ok": False,
            "error": (
                "Caddy isn't running, so the domain can't be served. On the server, run the install command "
                "again and choose to open the app publicly."
            ),
        }
    if response.is_redirect and response.headers.get("location", "").startswith("https://"):
        return {"ok": True, "error": None}
    return {"ok": False, "error": f"Something other than Caddy answered on port 80 ({response.status_code})."}


async def _resolve(domain: str) -> list[str]:
    loop = asyncio.get_running_loop()
    infos = await asyncio.wait_for(loop.getaddrinfo(domain, 443, type=socket.SOCK_STREAM), DNS_TIMEOUT)
    return sorted({str(info[4][0]) for info in infos})


async def _dns(domain: str, server_ip: str | None) -> dict[str, Any]:
    target = server_ip or "this server's public IP"
    try:
        addresses = await _resolve(domain)
    except (OSError, TimeoutError):
        addresses = []
    if not addresses:
        return {
            "ok": False,
            "addresses": [],
            "error": f"{domain} doesn't resolve yet. Add an A record for it pointing at {target}.",
        }
    inside = next((address for address in addresses if inside_server(address)), None)
    if inside is not None:
        return {
            "ok": False,
            "addresses": addresses,
            "inside": True,
            "error": (
                f"{domain} points at {inside}, {INSIDE}, so it wasn't opened. Add an A record for it "
                f"pointing at {target}."
            ),
        }
    if server_ip is None:
        return {"ok": None, "addresses": addresses, "error": "Couldn't detect this server's public IP to compare."}
    if server_ip in addresses:
        return {"ok": True, "addresses": addresses, "error": None}
    return {
        "ok": False,
        "addresses": addresses,
        "error": (
            f"{domain} points at {', '.join(addresses)}, not at this server ({server_ip}). Change its A record, "
            "or ignore this if it goes through a proxy such as Cloudflare."
        ),
    }


async def _https(domain: str) -> dict[str, Any]:
    url = f"https://{domain}/healthz"
    try:
        async with httpx.AsyncClient(timeout=HTTPS_TIMEOUT) as client:
            response = await client.get(url, follow_redirects=False)
    except httpx.TimeoutException:
        return {"ok": False, "error": f"https://{domain} didn't answer in time."}
    except httpx.HTTPError as exc:
        text = str(exc)
        if "CERTIFICATE_VERIFY_FAILED" in text or "certificate" in text.lower():
            return {
                "ok": False,
                "error": "No valid certificate yet. Caddy gets one once DNS points here and ports 80 and 443 are open.",
            }
        if "internal error" in text.lower() or "handshake" in text.lower():
            return {
                "ok": False,
                "error": "Caddy couldn't get a certificate yet. Check that DNS points here and ports 80 and 443 are open.",
            }
        return {"ok": False, "error": f"Couldn't reach https://{domain} from this server ({type(exc).__name__})."}
    if response.is_success:
        return {"ok": True, "error": None}
    return {"ok": False, "error": f"https://{domain} answered {response.status_code}."}


async def check_domain(db: Db) -> dict[str, Any]:
    value = await load_setting(db, KEY)
    await db.commit()
    domain = stored(value)
    server_ip = await detect_public_ip()
    if domain is None:
        return {
            "domain": None,
            "server_ip": server_ip,
            "caddy": await _caddy(None),
            "dns": None,
            "https": None,
            "ready": False,
            "checked_at": utcnow().isoformat(),
        }
    caddy, dns = await asyncio.gather(_caddy(domain), _dns(domain, server_ip))
    inside = dns.pop("inside", False)
    https = await _https(domain) if caddy["ok"] and dns["addresses"] and not inside else None
    return {
        "domain": domain,
        "server_ip": server_ip,
        "caddy": caddy,
        "dns": dns,
        "https": https,
        "ready": bool(https and https["ok"]),
        "checked_at": utcnow().isoformat(),
    }


async def caddy_ask(request: Request, domain: str = Query("", max_length=300)) -> dict[str, bool]:
    if request.headers.get("x-forwarded-for") or request.headers.get("x-forwarded-host"):
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    current = linked()
    if current is None or domain.strip().rstrip(".").lower() != current:
        raise HTTPException(status.HTTP_403_FORBIDDEN)
    return {"ok": True}
