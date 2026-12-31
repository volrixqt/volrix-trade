from fastapi import APIRouter, Depends, Request

from ..schemas.software import SoftwareAction
from ..services.access.auth import session_owner
from ..services.system import software

router = APIRouter(prefix="/api/system/software", dependencies=[Depends(session_owner)])


@router.get("")
async def read_software():
    return await software.read_software()


@router.get("/warnings")
async def read_warnings(request: Request):
    return {"warnings": await software.concerns(request.app)}


@router.post("")
async def change_software(body: SoftwareAction):
    return await software.change_software(body)
