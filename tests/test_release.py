import asyncio
from datetime import datetime
from unittest.mock import AsyncMock

import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from backend.services.telemetry import service
from core.marketdata.ticks import Tick
from core.scheduling.market_calendar import IST
from core.telemetry.counters import Recorder
from core.telemetry.wire import answer_collect
from core.trading.levels import nearest_level, round_levels
from market_data.stream.candles.builder import CandleBuilder, Result
from market_data.stream.candles.clock import SessionClock
from market_data.stream.config.candles import CLOCK_CLOSE_MS
from release.launcher import verify
from release.package import build, sign


def test_opt_in_and_withdrawal(monkeypatch):
    async def exercise():
        saved = {"telemetry": {"enabled": True}, "telemetry_outbox": {"pending": ["old"]}}

        async def store(db, key, value):
            saved[key] = value

        async def load(db, key):
            return saved.get(key, {})

        monkeypatch.setattr(service, "load_setting", load)
        monkeypatch.setattr(service, "save_setting", store)
        recorder = Recorder()
        post = AsyncMock()
        collect = AsyncMock(return_value=[])
        telemetry = service.Telemetry(
            None, recorder=recorder, collect=collect, post=post, sessions=lambda: AsyncMock()
        )
        assert not telemetry.on({})
        assert not telemetry.on({"enabled": True, "opt_in": "false"})
        assert not recorder.enabled
        recorder.call("paper", "login", 0.1)
        assert not recorder.hours
        await telemetry.tick()
        assert not (await telemetry.status())["enabled"]
        assert not telemetry.outbox.pending
        collect.assert_not_awaited()
        post.assert_not_awaited()
        await telemetry.set_enabled(True)
        assert (await telemetry.status())["enabled"] and recorder.enabled
        recorder.call("paper", "login", 0.1)
        assert recorder.hours
        await telemetry.set_enabled(False)
        assert not recorder.hours and not recorder.enabled
        assert not (await telemetry.status())["enabled"]
        assert not answer_collect({"enabled": "false"}, "test", recorder)["hours"]
        assert not recorder.enabled

    asyncio.run(exercise())


def test_index_option_levels():
    assert nearest_level(65.725, 0.05) == 65.75
    stops = [{"value": 10.023, "isSpot": False}]
    targets = [{"value": 65.7475, "isSpot": False}, {"value": 1234.567, "isSpot": True}]
    round_levels(stops, targets, 0.05)
    assert stops[0]["value"] == 10
    assert [item["value"] for item in targets] == [65.75, 1234.567]


@pytest.mark.parametrize("exchange, delay", [("NSE", 500), ("BSE", 600)])
def test_candle_inputs(exchange, delay):
    assert CLOCK_CLOSE_MS[exchange] == delay
    builder = CandleBuilder(SessionClock())
    start = int(datetime(2025, 1, 6, 9, 15, tzinfo=IST).timestamp() * 1000)
    for segment in ("FO", "INDEX"):
        key = f"{exchange}_{segment}:1"
        for i, (price, volume) in enumerate([(100, 0), (120, 5), (150, 5), (110, 10)]):
            ts = start + i * 1000
            builder.on_tick(
                Tick(key, ts, ts, ts, price, volume=volume if segment == "FO" else None), Result()
            )
        bar = builder.state(key).candle
        assert (bar.open, bar.high, bar.low, bar.close) == (
            (120, 120, 110, 110) if segment == "FO" else (100, 150, 100, 110)
        )


def test_signed_manifest():
    key = Ed25519PrivateKey.generate()
    images = {
        target: "local/" + target + "@sha256:" + "0" * 64
        for target in ("runtime", "strategy", "greeks", "frontend")
    }
    payload = build("v0.1.0", "0" * 40, images, "Synthetic")
    blob = sign(payload, key)
    assert verify(blob, key.public_key().public_bytes_raw().hex())["version"] == "v0.1.0"
    with pytest.raises(InvalidSignature):
        verify(blob, Ed25519PrivateKey.generate().public_key().public_bytes_raw().hex())
