from __future__ import annotations

from fastapi import APIRouter, Depends, Request, status
from fastapi.responses import JSONResponse

from ..database.session import Db
from ..schemas.streams import (
    CatalogOut,
    CustomIn,
    CustomPatch,
    OrderIn,
    PreviewIn,
    PreviewOut,
    SelectionIn,
    SelectionOut,
    SelectionPatch,
    UniverseDetail,
    UniverseOut,
    UniversesOut,
)
from ..services.access.auth import current_user
from ..services.streams import streams, streams_catalog, streams_preview, streams_universes

router = APIRouter(prefix="/api/streams", dependencies=[Depends(current_user)])


@router.get("/selections")
async def list_selections(db: Db) -> list[SelectionOut]:
    return await streams.list_selections(db)


@router.post("/selections", status_code=status.HTTP_201_CREATED, response_model=SelectionOut)
async def create_selection(body: SelectionIn, request: Request, db: Db) -> SelectionOut | JSONResponse:
    return await streams.create_selection(body, request, db)


@router.patch("/selections/{selection_id}", response_model=SelectionOut)
async def update_selection(
    selection_id: int, body: SelectionPatch, request: Request, db: Db
) -> SelectionOut | JSONResponse:
    return await streams.update_selection(selection_id, body, request, db)


@router.delete("/selections/{selection_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_selection(selection_id: int, request: Request, db: Db) -> None:
    return await streams.delete_selection(selection_id, request, db)


@router.post("/selections/order")
async def order_selections(body: OrderIn, request: Request, db: Db) -> list[SelectionOut]:
    return await streams.order_selections(body, request, db)


@router.get("/catalog")
async def stream_catalog(db: Db) -> CatalogOut:
    return await streams_catalog.stream_catalog(db)


@router.get("/universes")
async def list_universes(request: Request, db: Db) -> UniversesOut:
    return await streams_universes.list_universes(request, db)


@router.post("/universes/refresh")
async def refresh_universes(request: Request, db: Db) -> UniversesOut:
    return await streams_universes.refresh_universes(request, db)


@router.get("/universes/{key}")
async def read_universe(key: str, db: Db) -> UniverseDetail:
    return await streams_universes.read_universe(key, db)


@router.post("/universes", status_code=status.HTTP_201_CREATED)
async def create_universe(body: CustomIn, request: Request, db: Db) -> UniverseOut:
    return await streams_universes.create_universe(body, request, db)


@router.patch("/universes/{key}")
async def update_universe(key: str, body: CustomPatch, request: Request, db: Db) -> UniverseOut:
    return await streams_universes.update_universe(key, body, request, db)


@router.delete("/universes/{key}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_universe(key: str, request: Request, db: Db) -> None:
    return await streams_universes.delete_universe(key, request, db)


@router.post("/preview")
async def preview(body: PreviewIn, request: Request, db: Db) -> PreviewOut:
    return await streams_preview.preview(body, request, db)
