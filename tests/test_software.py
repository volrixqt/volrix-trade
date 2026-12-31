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
        {"action": "settings", "mode": "automatic"},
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


def test_source_updater(tmp_path, monkeypatch):
    state = tmp_path / "state.json"
    monkeypatch.setattr(software, "STATUS", state)
    monkeypatch.setattr(software, "INBOX", tmp_path)
    monkeypatch.setattr(software, "VERSION", None)
    found = dict(updated=time.time(), latest="v9.0.0", phase="available", ready=True, id="test")
    state.write_text(json.dumps(found))
    assert software.snapshot()["managed"] and software.snapshot()["source"]
    with pytest.raises(HTTPException):
        asyncio.run(software.change_software(SoftwareAction(action="settings", mode="manual")))
    assert not (tmp_path / "request").exists()
    asyncio.run(software.change_software(SoftwareAction(action="install", version="v9.0.0")))
    assert json.loads((tmp_path / "request").read_text())["action"] == "install"
    state.write_text(json.dumps({**found, "updated": time.time() - 300}))
    assert software.snapshot() == {"managed": False}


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
    "case, warning",
    [
        ("strategy", "A strategy is"),
        ("leg", "open leg"),
        ("order", "isn't finished"),
        ("test", "isn't finished"),
        ("logged_out", "Not signed in, so not checked: Kite."),
        ("expired", "Not signed in, so not checked: Kite."),
        ("error", "Not answering, so not checked: Kite."),
        ("position", "Open positions: Kite."),
        ("pending", "Orders still pending at the broker: Kite."),
        ("mismatch", "don't match the broker: Kite."),
        ("ok", None),
    ],
)
def test_warnings(monkeypatch, case, warning):
    activity = tuple(case == k for k in ["strategy", "leg", "order", "test"])
    monkeypatch.setattr(software, "activity", AsyncMock(return_value=activity))
    account = SimpleNamespace(id=1, label="Kite")
    monkeypatch.setattr(software.book, "_all", AsyncMock(return_value=[account]))
    snapshot = SimpleNamespace(
        state=case if case in ("logged_out", "expired", "error") else "ok",
        fetched_at=datetime.now(UTC),
        positions=[SimpleNamespace(net_qty=int(case == "position"))],
        orders=[SimpleNamespace(status="PENDING" if case == "pending" else "EXECUTED", pending_qty=0)],
    )
    monkeypatch.setattr(software.book, "_ask", AsyncMock(return_value=(snapshot, None)))
    report = SimpleNamespace(
        account_id=1, state="ok", positions_compared=True, problems=int(case == "mismatch")
    )
    monkeypatch.setattr(software.reconcile, "reconcile_all", AsyncMock(return_value=[report]))
    found = asyncio.run(software.concerns(object()))
    assert len(found) == (warning is not None) and (not warning or warning in found[0])


@pytest.mark.parametrize(
    "accepted, automatic, approved",
    [(["Open"], False, True), ([], False, False), (["Other"], False, False), (["Open"], True, False)],
)
def test_approval(tmp_path, monkeypatch, accepted, automatic, approved):
    """An update goes ahead only with the warnings its owner saw."""
    state = tmp_path / "state.json"
    monkeypatch.setattr(software, "STATUS", state)
    monkeypatch.setattr(software, "INBOX", tmp_path)
    monkeypatch.setattr(software, "VERSION", "v1.0.0")
    monkeypatch.setattr(software, "concerns", AsyncMock(return_value=["Open"]))
    found = dict(updated=time.time(), latest="v1.0.1", phase="available", ready=True, id="a")
    state.write_text(json.dumps({**found, "automatic": automatic}))
    app = SimpleNamespace(state=SimpleNamespace(software_writes=0, upgrade_until=0))

    sent, send = asyncio.Event(), software.send

    def record(name, message):
        send(name, message)
        if name == "approval":
            sent.set()

    monkeypatch.setattr(software, "send", record)

    async def run():
        await software.change_software(SoftwareAction(action="install", version="v1.0.1", accepted=accepted))
        assert "accepted" not in json.loads((tmp_path / "request").read_text())
        state.write_text(json.dumps({**found, "automatic": automatic, "phase": "verifying", "id": "b"}))
        task = asyncio.create_task(software.watch(app))
        await sent.wait()
        task.cancel()

    asyncio.run(asyncio.wait_for(run(), 5))
    assert (json.loads((tmp_path / "approval").read_text())["error"] == "") == approved
    assert bool(app.state.upgrade_until) == approved
