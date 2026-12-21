from fastapi import APIRouter, Depends

from ..schemas.network import PublicIp
from ..services.access.auth import current_user
from ..services.accounts import network

router = APIRouter(prefix="/api", dependencies=[Depends(current_user)])


@router.get("/network/public-ip")
async def public_ip() -> PublicIp:
    return await network.public_ip()
