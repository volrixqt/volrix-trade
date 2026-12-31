from __future__ import annotations

from typing import Any

from fastapi import Request

from ...database.session import SessionLocal
from ...schemas.telemetry import InstallCountIn, TelemetryIn
from ..updates import post_update
from .installs import InstallCount
from .service import Telemetry


def telemetry(request: Request) -> Telemetry:
    found = getattr(request.app.state, "telemetry", None)
    if found is None:
        found = request.app.state.telemetry = Telemetry(request.app)
    return found


def install_count(request: Request) -> InstallCount:
    found = getattr(request.app.state, "install_count", None)
    if found is None:
        found = request.app.state.install_count = InstallCount(request.app.version)
    return found


async def _status(request: Request) -> dict[str, Any]:
    return {**await telemetry(request).status(), "install_count": await install_count(request).status()}


async def _note(title: str, message: str) -> None:
    async with SessionLocal() as db:
        await post_update(db, level="info", category="system", title=title, message=message)
        await db.commit()


async def read_telemetry(request: Request) -> dict[str, Any]:
    return await _status(request)


async def save_telemetry(body: TelemetryIn, request: Request) -> dict[str, Any]:
    service = telemetry(request)
    before = await service.status()
    await service.set_enabled(body.enabled)
    if before["enabled"] != body.enabled:
        await _note(
            "Usage statistics turned on" if body.enabled else "Usage statistics turned off",
            "Anonymous broker speed and usage statistics are sent once an hour."
            if body.enabled
            else "No more reports are sent, and the counts and unsent reports were cleared.",
        )
    return await _status(request)


async def save_install_count(body: InstallCountIn, request: Request) -> dict[str, Any]:
    await install_count(request).set_enabled(body.enabled)
    return await _status(request)


async def reset_telemetry_id(request: Request) -> dict[str, Any]:
    await telemetry(request).reset_id()
    return await _status(request)
