from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request

from ..schemas.telemetry import InstallCountIn, TelemetryIn
from ..services.access.auth import current_user
from ..services.telemetry import telemetry

router = APIRouter(prefix="/api/settings/telemetry", dependencies=[Depends(current_user)])


@router.get("")
async def read_telemetry(request: Request) -> dict[str, Any]:
    return await telemetry.read_telemetry(request)


@router.put("")
async def save_telemetry(body: TelemetryIn, request: Request) -> dict[str, Any]:
    return await telemetry.save_telemetry(body, request)


@router.put("/install")
async def save_install_count(body: InstallCountIn, request: Request) -> dict[str, Any]:
    return await telemetry.save_install_count(body, request)


@router.post("/reset-id")
async def reset_telemetry_id(request: Request) -> dict[str, Any]:
    return await telemetry.reset_telemetry_id(request)
