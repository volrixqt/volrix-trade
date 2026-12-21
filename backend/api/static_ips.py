from __future__ import annotations

from fastapi import APIRouter, Depends, Request, status

from ..database.session import Db
from ..schemas.static_ips import StaticIpCreate, StaticIpOut, StaticIpUpdate
from ..services.access.auth import current_user
from ..services.accounts import static_ips

router = APIRouter(prefix="/api", dependencies=[Depends(current_user)])


@router.get("/static-ips")
async def list_static_ips(db: Db) -> list[StaticIpOut]:
    return await static_ips.list_static_ips(db)


@router.post("/static-ips", status_code=status.HTTP_201_CREATED)
async def create_static_ip(body: StaticIpCreate, request: Request, db: Db) -> StaticIpOut:
    return await static_ips.create_static_ip(body, request, db)


@router.get("/static-ips/{static_ip_id}")
async def read_static_ip(static_ip_id: int, db: Db) -> StaticIpOut:
    return await static_ips.read_static_ip(static_ip_id, db)


@router.patch("/static-ips/{static_ip_id}")
async def update_static_ip(static_ip_id: int, body: StaticIpUpdate, request: Request, db: Db) -> StaticIpOut:
    return await static_ips.update_static_ip(static_ip_id, body, request, db)


@router.post("/static-ips/{static_ip_id}/check")
async def check_static_ip(static_ip_id: int, request: Request, db: Db) -> StaticIpOut:
    return await static_ips.check_static_ip(static_ip_id, request, db)


@router.delete("/static-ips/{static_ip_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_static_ip(static_ip_id: int, db: Db) -> None:
    return await static_ips.delete_static_ip(static_ip_id, db)
