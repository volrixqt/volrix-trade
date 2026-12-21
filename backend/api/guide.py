from __future__ import annotations

from fastapi import APIRouter, Depends

from ..schemas.guide import GuideOut
from ..services import guide
from ..services.access.auth import current_user

router = APIRouter(prefix="/api/guide", dependencies=[Depends(current_user)])


@router.get("/{topic}")
async def read_guide(topic: str) -> GuideOut:
    return await guide.read_guide(topic)
