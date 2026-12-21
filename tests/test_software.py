import asyncio
import json
import time
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from backend.schemas.software import SoftwareAction
from backend.services.system import software


@pytest.mark.parametrize(
    "value",
    [
        {"action": "other"},
        {"action": "install", "url": "example"},
        {"action": "settings", "hour": 24},
    ],
)
def test_invalid_action(value):
    with pytest.raises(ValidationError):
        SoftwareAction(**value)


def test_source_install(monkeypatch):
    monkeypatch.setattr(software, "VERSION", None)
    assert software.snapshot() == {"managed": False}
    with pytest.raises(HTTPException):
        asyncio.run(software.change_software(SoftwareAction(action="install")))


def test_owner_queue(tmp_path, monkeypatch):
    state = tmp_path / "state.json"
    monkeypatch.setattr(software, "STATUS", state)
    monkeypatch.setattr(software, "INBOX", tmp_path)
    monkeypatch.setattr(software, "VERSION", "v1.0.0")
    state.write_text(
        json.dumps(dict(updated=time.time(), latest="v1.0.1", phase="available", ready=True, id="test"))
    )
    with pytest.raises(HTTPException):
        asyncio.run(software.change_software(SoftwareAction(action="install", version="v1.0.2")))
    action = SoftwareAction(action="install", version="v1.0.1")
    asyncio.run(software.change_software(action))
    assert json.loads((tmp_path / "request").read_text())["id"] == "test"
    with pytest.raises(HTTPException):
        asyncio.run(software.change_software(action))


@pytest.mark.parametrize(
    "case",
    [
        "strategy",
        "leg",
        "order",
        "test",
        "live",
        "expired",
        "position",
        "pending",
        "mismatch",
        "late",
        "ok",
    ],
)
def test_guard(monkeypatch, case):
    activity = tuple(case == k for k in ["strategy", "leg", "order", "test", "live"])
    monkeypatch.setattr(
        software, "activity", AsyncMock(side_effect=[activity, (case == "late", *activity[1:])])
    )
    monkeypatch.setattr(software.book, "_all", AsyncMock(return_value=[object()]))
    snapshot = SimpleNamespace(
        state="expired" if case == "expired" else "ok",
        fetched_at=datetime.now(UTC),
        positions=[SimpleNamespace(net_qty=int(case == "position"))],
        orders=[SimpleNamespace(status="PENDING" if case == "pending" else "EXECUTED", pending_qty=0)],
    )
    monkeypatch.setattr(software.book, "_ask", AsyncMock(return_value=(snapshot, None)))
    report = SimpleNamespace(state="ok", positions_compared=True, problems=int(case == "mismatch"))
    monkeypatch.setattr(software.reconcile, "reconcile_all", AsyncMock(return_value=[report]))
    assert bool(asyncio.run(software.blockers(object(), True))) == (case != "ok")
