from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from ..database.session import Db
from ..schemas.telegram import TelegramChats, TelegramIn, TelegramOut, TelegramProbe, TelegramTestResult
from ..services.access.auth import current_user
from ..services.telegram import settings as telegram

router = APIRouter(prefix="/api/settings/telegram", dependencies=[Depends(current_user)])


@router.get("")
async def read_telegram(request: Request, db: Db) -> TelegramOut:
    return await telegram.read_telegram(request, db)


@router.put("")
async def save_telegram(body: TelegramIn, request: Request, db: Db) -> TelegramOut:
    return await telegram.save_telegram(body, request, db)


@router.post("/chats")
async def find_chats(body: TelegramProbe, request: Request, db: Db) -> TelegramChats:
    return await telegram.find_chats(body, request, db)


@router.post("/test")
async def send_test(body: TelegramProbe, request: Request, db: Db) -> TelegramTestResult:
    return await telegram.send_test(body, request, db)
