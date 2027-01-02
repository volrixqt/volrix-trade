import asyncio
import json
import subprocess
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
from release import launcher
from release.launcher import verify
from release.notes import notes
from release.package import build, shorten, sign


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
    images["updater"] = "local/updater@sha256:" + "0" * 64
    payload = build("v0.1.0", "0" * 40, images, "Synthetic")
    services = payload["compose"]["services"]
    assert payload["images"] == images and "updater" not in services
    assert not [m for m in services["backend"]["volumes"] if str(m).startswith("updater-")]
    assert not [name for name in payload["compose"]["volumes"] if name.startswith("updater-")]
    blob = sign(payload, key)
    assert verify(blob, key.public_key().public_bytes_raw().hex())["version"] == "v0.1.0"
    with pytest.raises(InvalidSignature):
        verify(blob, Ed25519PrivateKey.generate().public_key().public_bytes_raw().hex())


@pytest.mark.parametrize("interrupted", [False, True])
def test_only_the_previous_version_is_kept(tmp_path, monkeypatch, interrupted):
    names = [f"v0.1.{i}-{str(i) * 10}" for i in range(1, 5)]
    app = launcher.IMAGES + "runtime@sha256:"
    for name in names:
        (tmp_path / name).mkdir()
        services = {"backend": {"image": app + name}, "redis": {"image": "redis@sha256:" + name}}
        # The first and the last version share an image.
        services["frontend"] = {"image": app + ("shared" if name in (names[0], names[3]) else name)}
        (tmp_path / name / "compose.json").write_text(json.dumps({"services": services}))
    (tmp_path / "current").write_text(json.dumps(names[3]))
    (tmp_path / "previous").write_text(json.dumps(names[2]))
    if interrupted:
        (tmp_path / "transaction").write_text("{}")
    mine = [f"{launcher.PROJECT}-{name}-{key}" for name in names for key in ("app-data", "redis-data")]
    removed = []

    def docker(*args, **_):
        if args[:2] == ("volume", "ls"):
            return "\n".join([*mine, "volrix-live_app-data", launcher.PROJECT + "-mine"])
        removed.extend(args[2:] if args[0] == "volume" else args[1:])

    monkeypatch.setattr(launcher, "ROOT", tmp_path)
    monkeypatch.setattr(launcher, "docker", docker)
    launcher.tidy()
    left = {path.name for path in tmp_path.iterdir() if path.is_dir()}
    if interrupted:
        assert not removed and left == set(names)
    else:
        assert sorted(removed) == sorted([*mine[:4], app + names[0], app + names[1]])
        assert left == set(names[2:])


@pytest.fixture
def managed(tmp_path, monkeypatch):
    """A managed workspace with a Docker that only records what it is asked. `fail` raises on a command."""
    name = "v0.1.5-0123456789"
    (tmp_path / name).mkdir()
    (tmp_path / "current").write_text(json.dumps(name))
    state = {"calls": [], "answers": [], "caddy": False, "fail": None, "busy": []}

    def docker(*args, **_):
        line = " ".join(args).replace(str(tmp_path) + "/", "")
        state["calls"].append(line)
        if state["fail"] and state["fail"] in line:
            raise subprocess.CalledProcessError(2 if "--domain=" in line else 1, "docker")
        if args[0] == "ps":
            return "abc" if state["caddy"] else ""
        if "--domain=trade.example.com" in line:
            return "DOMAIN=trade.example.com\nSETUP_CODE=SYNTHETIC\n"
        return ""

    monkeypatch.setattr(launcher, "ROOT", tmp_path)
    monkeypatch.setattr(launcher, "docker", docker)
    monkeypatch.setattr(launcher, "public_ip", lambda: "192.0.2.1")
    monkeypatch.setattr(launcher, "busy_ports", lambda: state["busy"])
    monkeypatch.setattr(launcher, "ask", lambda _: state["answers"].pop(0) if state["answers"] else None)
    for key in ("VOLRIX_ACCESS", "VOLRIX_DOMAIN"):
        monkeypatch.delenv(key, raising=False)
    state.update(root=tmp_path, folder=tmp_path / name)
    return state


@pytest.mark.parametrize(
    "answers, env, caddy, expected",
    [
        ([], {}, False, None),  # Without a terminal, nothing changes.
        ([""], {}, False, None),
        (["2"], {}, False, None),
        (["1", "trade.example.com"], {}, False, ("public", "trade.example.com")),
        (["x", "1", ""], {}, False, ("public", "")),
        ([""], {}, True, None),
        (["2"], {}, True, ("local", "")),
        ([], {"VOLRIX_DOMAIN": "trade.example.com"}, False, ("public", "trade.example.com")),
        ([], {"VOLRIX_ACCESS": "public"}, False, ("public", "")),
        ([], {"VOLRIX_ACCESS": "local"}, True, ("local", "")),
    ],
)
def test_managed_choice(managed, monkeypatch, answers, env, caddy, expected):
    managed.update(answers=answers, caddy=caddy)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    assert launcher.choose() == expected


def test_managed_choice_refuses_conflicts_and_busy_ports(managed, monkeypatch):
    managed["busy"] = ["80"]
    monkeypatch.setenv("VOLRIX_ACCESS", "public")
    assert launcher.choose() is None
    monkeypatch.setenv("VOLRIX_ACCESS", "local")
    monkeypatch.setenv("VOLRIX_DOMAIN", "trade.example.com")
    with pytest.raises(SystemExit):
        launcher.choose()


def test_managed_public_then_local(managed, capsys):
    launcher.make_public(managed["folder"], "trade.example.com")
    shown = capsys.readouterr().out
    assert "https://trade.example.com" in shown and "SYNTHETIC" in shown
    saved = json.loads((managed["root"] / launcher.PUBLIC).read_text())
    assert saved["services"]["backend"]["environment"] == {"PUBLIC_URL": "http://192.0.2.1"}
    calls = managed["calls"]
    # The setup code is saved before Caddy opens the app to anyone.
    place = next(i for i, call in enumerate(calls) if "--domain=" in call)
    up = next(i for i, call in enumerate(calls) if " up -d" in call)
    assert place < up and "-f public.json --profile public up -d" in calls[up]

    calls.clear()
    launcher.compose(managed["folder"], "pull")  # An update keeps Caddy.
    assert "--profile public pull" in calls[0]

    calls.clear()
    launcher.make_local(managed["folder"])
    assert "rm -sf caddy" in calls[0] and "install --local" in calls[1]
    assert not (managed["root"] / launcher.PUBLIC).exists()
    assert "--profile" not in next(call for call in calls if " up -d" in call)


def test_managed_public_failures(managed):
    path = managed["root"] / launcher.PUBLIC
    managed["fail"] = "pull caddy"
    with pytest.raises(subprocess.CalledProcessError):
        launcher.make_public(managed["folder"], "")
    assert not path.exists() and not any("install --" in call for call in managed["calls"])

    managed["fail"] = "--domain=bad"
    with pytest.raises(SystemExit):
        launcher.make_public(managed["folder"], "bad")
    assert not path.exists()
    managed["answers"] = ["trade.example.com"]
    launcher.make_public(managed["folder"], "bad")
    assert path.exists()

    path.unlink()
    managed["calls"].clear()
    managed["fail"] = "--profile public up -d"
    with pytest.raises(subprocess.CalledProcessError):
        launcher.make_public(managed["folder"], "")
    assert not path.exists() and any("install --local" in call for call in managed["calls"])


def test_take_over(managed, monkeypatch):
    monkeypatch.setattr(launcher.time, "sleep", lambda _: None)
    handles = iter([None, None, "handle"])
    monkeypatch.setattr(launcher, "lock", lambda: next(handles))
    assert launcher.take_over() == "handle" and not (managed["root"] / "pause").exists()
    monkeypatch.setattr(launcher, "lock", lambda: None)
    with pytest.raises(SystemExit):
        launcher.take_over()
    assert not (managed["root"] / "pause").exists()


def test_release_notes():
    changelog = "# Changelog\n\n## Unreleased\n\n## [0.1.10](x) - day\n\nTen\n\n### Fixed\n\n- One\n\n## [0.1.1](x)\n\nFirst\n"
    assert notes(changelog, "v0.1.10") == "Ten\n\n### Fixed\n\n- One"
    assert notes(changelog, "v0.1.1") == "First"
    with pytest.raises(SystemExit):
        notes(changelog, "v0.1.2")
    long = shorten("Intro\n" + "\n- An entry" * 400)
    assert len(long) <= 3000 and long.endswith(
        "- An entry\n\nThe full list is on the release page on GitHub."
    )
    assert shorten("Short") == "Short"
