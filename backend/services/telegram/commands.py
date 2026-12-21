from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from urllib.parse import unquote

from core.scheduling.autologin import IST

from ...database.session import utcnow
from ...schemas.envelope import is_envelope, unwrap
from ..access.auth import INTERNAL_OWNER
from .alerts import LEVEL_MARKS, escape, shorten

CALL_TIMEOUT = 60
WRITE_DRAIN = 5.0
MAX_ROWS = 15
MAX_BUTTONS = 12
DETAIL_CHARS = 220
ACTIVE_STATES = ("running", "waiting", "starting", "stopping")
DOWN_STATES = ("crashed",)
STATE_MARKS = {
    "running": "🟢",
    "waiting": "🟢",
    "starting": "⏳",
    "stopping": "⏳",
    "crashed": "🔴",
    "stopped": "⚪",
}
SYMBOLS = {"INR": "₹", "USD": "$"}

READ_COMMANDS = [
    ("status", "P&L, strategies and problems at a glance"),
    ("strategies", "Strategies that run or hold legs"),
    ("problems", "What needs your attention"),
    ("accounts", "Broker accounts: login and P&L"),
    ("help", "What the bot can do"),
]
ACT_COMMANDS = [
    ("run", "Start a strategy"),
    ("stop", "Stop a strategy"),
    ("pause", "Pause new entries"),
    ("resume", "Resume new entries"),
    ("login", "Log in accounts that are logged out"),
    ("kill", "Kill switch: stop everything"),
]


log = logging.getLogger("volrix.telegram.commands")


class ApiFailed(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


@dataclass
class Choice:
    action: str
    args: dict[str, Any] = field(default_factory=dict)
    label: str = ""


@dataclass
class Reply:
    text: str
    choices: list[list[Choice]] = field(default_factory=list)
    cancel: bool = False


class Api:
    def __init__(self, app: Any):
        self.app = app
        self.writes: set[asyncio.Task] = set()

    def _track_write(self, task: asyncio.Task) -> None:
        self.writes.add(task)
        task.add_done_callback(self.writes.discard)

    @staticmethod
    def _consume_detached(task: asyncio.Task) -> None:
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            log.warning("Telegram write call failed after detach: %s", exc)

    async def close(self, grace: float = WRITE_DRAIN) -> None:
        pending = [task for task in self.writes if not task.done()]
        if pending and grace > 0:
            _, still = await asyncio.wait(pending, timeout=grace)
            pending = list(still)
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        self.writes.clear()

    async def call(self, method: str, path: str, body: Any = None) -> Any:
        raw_path, _, query_string = path.partition("?")
        raw_body = b"" if body is None else json.dumps(body, default=str, ensure_ascii=False).encode("utf-8")
        headers = [(b"host", b"volrix.internal")]
        if body is not None:
            headers.append((b"content-type", b"application/json"))
            headers.append((b"content-length", str(len(raw_body)).encode("ascii")))
        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": method.upper(),
            "scheme": "http",
            "path": unquote(raw_path),
            "raw_path": raw_path.encode("ascii"),
            "query_string": query_string.encode("ascii"),
            "root_path": "",
            "headers": headers,
            "client": ("127.0.0.1", 0),
            "server": ("volrix.internal", 80),
            INTERNAL_OWNER: True,
        }
        sent_request = False

        async def receive() -> dict[str, Any]:
            nonlocal sent_request
            if not sent_request:
                sent_request = True
                return {"type": "http.request", "body": raw_body, "more_body": False}
            return {"type": "http.disconnect"}

        status_code = 500
        chunks: list[bytes] = []

        async def send(message: dict[str, Any]) -> None:
            nonlocal status_code
            kind = message.get("type")
            if kind == "http.response.start":
                status_code = int(message["status"])
            elif kind == "http.response.body":
                chunk = message.get("body")
                if chunk:
                    chunks.append(chunk)

        if scope["method"] == "GET":
            try:
                await asyncio.wait_for(self.app(scope, receive, send), CALL_TIMEOUT)
            except TimeoutError:
                raise ApiFailed(f"The call took longer than {CALL_TIMEOUT} s.") from None
        else:
            task = asyncio.ensure_future(self.app(scope, receive, send))
            self._track_write(task)
            try:
                await asyncio.wait_for(asyncio.shield(task), CALL_TIMEOUT)
            except TimeoutError:
                task.add_done_callback(self._consume_detached)
                raise ApiFailed("Still running; check /status.") from None
            except asyncio.CancelledError:
                task.add_done_callback(self._consume_detached)
                raise
        content = b"".join(chunks)
        try:
            payload = json.loads(content) if content else {}
        except ValueError:
            payload = {"detail": content.decode("utf-8", errors="replace")[:300]}
        if status_code >= 400 or (is_envelope(payload) and payload.get("status") == "error"):
            raise ApiFailed(_detail(payload) or f"HTTP {status_code}")
        return unwrap(payload)

    async def summary(self) -> dict[str, Any]:
        payload = await self.call("GET", "/api/monitor/summary")
        return payload if isinstance(payload, dict) else {}


def _detail(payload: Any) -> str:
    if not isinstance(payload, dict):
        return str(payload or "")[:300]
    detail = payload.get("detail") if payload.get("detail") is not None else payload.get("message")
    if isinstance(detail, list):
        detail = "; ".join(str(item.get("msg") if isinstance(item, dict) else item) for item in detail)
    elif isinstance(detail, dict):
        detail = detail.get("message") or detail.get("detail") or ""
    error = payload.get("error")
    if isinstance(error, dict) and error.get("said"):
        detail = f"{detail} {error['said']}".strip()
    return str(detail or "")[:300]


def b(text: Any) -> str:
    return f"<b>{escape(str(text))}</b>"


def amount(value: Any, currency: str) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        number = 0.0
    sign = "−" if number < 0 else ("+" if number > 0 else "")
    digits = 2 if currency == "USD" else 0
    return f"{sign}{SYMBOLS.get(currency, currency + ' ')}{abs(number):,.{digits}f}"


def money_text(money: Any, *, detail: bool = False) -> str:
    if not isinstance(money, dict) or not money:
        return "—"
    parts = []
    for currency, item in sorted(money.items()):
        if not isinstance(item, dict):
            continue
        text = amount(item.get("total"), currency)
        if detail:
            text += (
                f" (open {amount(item.get('open'), currency)}, booked {amount(item.get('booked'), currency)})"
            )
        if item.get("stale"):
            text += " ⚠️ old prices"
        parts.append(text)
    return " · ".join(parts) or "—"


def stamp(now: datetime | None = None) -> str:
    return (now or utcnow()).astimezone(IST).strftime("%H:%M IST")


def help_text(control: str) -> str:
    lines = ["<b>Volrix bot</b>", "Ask about this instance from here.", ""]
    lines += [f"/{name} · {text}" for name, text in READ_COMMANDS if name != "help"]
    if control == "act":
        lines += ["", "<b>Actions</b> (each asks you to confirm)"]
        lines += [f"/{name} · {text}" for name, text in ACT_COMMANDS]
        lines += [
            "",
            "Add an id or part of a name, like <code>/stop 12</code>, or send the command alone to pick.",
        ]
    else:
        lines += ["", "<i>Actions are off: the owner can allow them in Settings → Telegram.</i>"]
    return "\n".join(lines)


def strategies_of(summary: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        row for row in summary.get("strategies") or [] if isinstance(row, dict) and row.get("id") is not None
    ]


def is_active(row: dict[str, Any]) -> bool:
    return (
        row.get("state") in ACTIVE_STATES
        or row.get("state") in DOWN_STATES
        or bool(row.get("open_legs"))
        or bool(row.get("waiting_legs"))
        or bool(row.get("attention"))
    )


def issue_counts(issues: list[dict[str, Any]]) -> str:
    counts: dict[str, int] = {}
    for issue in issues:
        counts[issue.get("severity") or "info"] = counts.get(issue.get("severity") or "info", 0) + 1
    order = ("critical", "warning", "info")
    parts = [f"{LEVEL_MARKS.get(level, '')} {counts[level]} {level}" for level in order if counts.get(level)]
    return " · ".join(parts)


def status_text(summary: dict[str, Any]) -> str:
    lines = [f"📊 <b>Volrix</b> · {stamp()}"]
    totals = summary.get("totals") or {}
    lines.append(f"Live P&amp;L: {b(money_text(totals.get('live')))}")
    if totals.get("live"):
        lines.append(f"<i>{escape(money_text(totals.get('live'), detail=True))}</i>")
    if totals.get("paper"):
        lines.append(f"Paper P&amp;L: {escape(money_text(totals.get('paper')))}")
    rows = strategies_of(summary)
    states: dict[str, int] = {}
    for row in rows:
        states[row.get("state") or "stopped"] = states.get(row.get("state") or "stopped", 0) + 1
    running = states.get("running", 0) + states.get("waiting", 0)
    parts = [f"{running} running"]
    parts += [f"{states[s]} {s}" for s in ("starting", "stopping", "crashed") if states.get(s)]
    lines.append(f"Strategies: {escape(' · '.join(parts))} of {len(rows)}")
    open_legs = sum(int(row.get("open_legs") or 0) for row in rows)
    lines.append(f"Open legs: {open_legs}")
    accounts = [a for a in summary.get("accounts") or [] if isinstance(a, dict) and a.get("mode") == "live"]
    logged_out = [a for a in accounts if not a.get("logged_in") and not a.get("disabled")]
    if accounts:
        text = f"{len(accounts) - len(logged_out)} of {len(accounts)} logged in"
        lines.append(f"Accounts: {escape(text)}" + (" → /accounts" if logged_out else ""))
    issues = [i for i in summary.get("issues") or [] if isinstance(i, dict)]
    lines.append(f"Problems: {issue_counts(issues)} → /problems" if issues else "Problems: none ✅")
    stream = summary.get("stream")
    if isinstance(stream, dict) and stream.get("market_open"):
        state = "running" if stream.get("running") else "not running ⚠️"
        lines.append(f"Data stream: {escape(state)}")
    return "\n".join(lines)


def strategies_text(summary: dict[str, Any]) -> str:
    rows = strategies_of(summary)
    shown = [row for row in rows if is_active(row)]
    if not shown:
        return f"No strategy is running or holding legs. ({len(rows)} in all.)\nSend /run to start one."
    lines = [f"<b>Strategies</b> · {len(shown)} active of {len(rows)}", ""]
    for row in shown[:MAX_ROWS]:
        state = row.get("state") or "stopped"
        mark = STATE_MARKS.get(state, "⚪")
        lines.append(f"{mark} {b(shorten(str(row.get('name') or ''), 60))} <code>#{row['id']}</code>")
        bits = [state.capitalize()]
        if row.get("entries_paused"):
            bits.append("entries paused")
        if row.get("open_legs"):
            bits.append(f"{row['open_legs']} open leg{'s' if row['open_legs'] != 1 else ''}")
        if row.get("attention"):
            bits.append(f"⚠️ {row['attention']} need attention")
        bits.append(money_text(row.get("money")))
        lines.append(f"   {escape(' · '.join(bits))}")
    if len(shown) > MAX_ROWS:
        lines.append(f"\n… and {len(shown) - MAX_ROWS} more on the website.")
    return "\n".join(lines)


def problems_text(summary: dict[str, Any]) -> str:
    issues = [i for i in summary.get("issues") or [] if isinstance(i, dict)]
    if not issues:
        return "✅ Nothing needs your attention."
    lines = [f"<b>Problems</b> · {issue_counts(issues)}", ""]
    for issue in issues[:10]:
        mark = LEVEL_MARKS.get(issue.get("severity") or "info", "⚪")
        lines.append(f"{mark} {b(shorten(str(issue.get('title') or ''), 120))}")
        detail = shorten(str(issue.get("detail") or "").strip(), DETAIL_CHARS)
        if detail:
            lines.append(escape(detail))
        lines.append("")
    if len(issues) > 10:
        lines.append(f"… and {len(issues) - 10} more on the dashboard.")
    return "\n".join(lines).rstrip()


def accounts_text(summary: dict[str, Any]) -> str:
    accounts = [a for a in summary.get("accounts") or [] if isinstance(a, dict)]
    if not accounts:
        return "No broker accounts yet."
    lines = ["<b>Accounts</b>", ""]
    for account in accounts[: MAX_ROWS * 2]:
        if account.get("disabled"):
            mark, state = "⚪", "orders off"
        elif account.get("logged_in"):
            mark, state = "🟢", "logged in"
        else:
            mark, state = "🔴", "logged out"
        bits = [state]
        if account.get("open_legs"):
            bits.append(f"{account['open_legs']} open legs")
        bits.append(money_text(account.get("money")))
        name = str(account.get("label") or "")
        if account.get("mode") == "paper":
            name += " (paper)"
        lines.append(f"{mark} {b(name)} · {escape(' · '.join(bits))}")
    return "\n".join(lines)


def find_strategies(rows: list[dict[str, Any]], wanted: str) -> list[dict[str, Any]]:
    wanted = wanted.strip().lstrip("#")
    if not wanted:
        return rows
    if wanted.isdigit():
        exact = [row for row in rows if str(row.get("id")) == wanted]
        if exact:
            return exact
    needle = wanted.casefold()
    return [row for row in rows if needle in str(row.get("name") or "").casefold()]


def name_of(row: dict[str, Any]) -> str:
    return str(row.get("name") or f"Strategy {row.get('id')}")


def pick(
    rows: list[dict[str, Any]], action: str, prompt: str, *, none: str, extra: list[Choice] | None = None
) -> Reply:
    if not rows and not extra:
        return Reply(none)
    choices = [[choice] for choice in extra or []]
    for row in rows[:MAX_BUTTONS]:
        label = shorten(f"{STATE_MARKS.get(row.get('state') or 'stopped', '')} {name_of(row)}", 48)
        choices.append([Choice(action, {"id": int(row["id"]), "name": name_of(row)}, label)])
    text = prompt
    if len(rows) > MAX_BUTTONS:
        text += f"\n<i>Showing {MAX_BUTTONS} of {len(rows)}: add part of the name to narrow it.</i>"
    return Reply(text, choices, cancel=True)


def ask_strategy(summary: dict[str, Any], command: str, wanted: str) -> Reply:
    rows = strategies_of(summary)
    if command == "run":
        pool = [row for row in rows if row.get("state") in ("stopped", "crashed", None)]
        none = "Every strategy is already running."
    elif command == "stop":
        pool = [row for row in rows if row.get("state") in ACTIVE_STATES]
        none = "No strategy is running."
    else:
        pool = [row for row in rows if row.get("state") in ACTIVE_STATES]
        pool = [row for row in pool if bool(row.get("entries_paused")) == (command == "resume")]
        none = (
            "No running strategy has entries paused."
            if command == "resume"
            else "No running strategy takes entries."
        )
    found = find_strategies(pool if not wanted else rows, wanted)
    if wanted and not found:
        return Reply(f"No strategy matches {b(wanted)}. Send /strategies for the list.")
    if len(found) == 1 and wanted:
        return confirm_strategy(command, found[0])
    verb = {"run": "start", "stop": "stop", "pause": "pause entries of", "resume": "resume entries of"}[
        command
    ]
    extra = None
    if command in ("pause", "resume") and not wanted:
        everything = "⏸ Every strategy" if command == "pause" else "▶️ Every strategy"
        extra = [Choice(f"ask_{command}_all", {}, everything)]
    return pick(found, f"ask_{command}", f"Which strategy should I {verb}?", none=none, extra=extra)


def confirm_strategy(command: str, row: dict[str, Any]) -> Reply:
    args = {"id": int(row["id"]), "name": name_of(row)}
    name = b(name_of(row))
    if command == "run":
        live = row.get("kind") in ("live", "live_paper") or row.get("mode") == "live"
        warning = "\n⚠️ It trades real money on its live accounts." if live else ""
        return Reply(f"Start {name}?{warning}", [[Choice("run", args, "▶️ Start")]], cancel=True)
    if command == "stop":
        legs = int(row.get("open_legs") or 0)
        text = f"Stop {name}?"
        if legs:
            text += f"\nIt holds {legs} open leg{'s' if legs != 1 else ''}. Keep them protected by their stops, or exit them at market."
        choices = [[Choice("stop", args, "⏹ Stop, keep legs")]]
        if legs:
            choices.append([Choice("stop", {**args, "squareoff": True}, "⏹ Stop and exit legs")])
        return Reply(text, choices, cancel=True)
    paused = command == "pause"
    verb = "Pause" if paused else "Resume"
    note = "\nOpen legs keep their stops, targets and exits." if paused else ""
    return Reply(
        f"{verb} new entries of {name}?{note}",
        [[Choice(command, args, f"{'⏸' if paused else '▶️'} {verb}")]],
        cancel=True,
    )


def confirm_all(command: str) -> Reply:
    paused = command == "pause"
    text = (
        "Pause new entries of every strategy?\nOpen legs keep their stops, targets and exits."
        if paused
        else "Resume new entries of every strategy?"
    )
    label = "⏸ Pause all entries" if paused else "▶️ Resume all entries"
    return Reply(text, [[Choice(f"{command}_all", {}, label)]], cancel=True)


def ask_login(summary: dict[str, Any]) -> Reply:
    accounts = [
        a
        for a in summary.get("accounts") or []
        if isinstance(a, dict)
        and a.get("mode") == "live"
        and not a.get("logged_in")
        and not a.get("disabled")
    ]
    if not accounts:
        return Reply("✅ Every live account is logged in.")
    names = ", ".join(str(a.get("label") or a.get("account_id")) for a in accounts)
    ids = [int(a["account_id"]) for a in accounts if a.get("account_id") is not None]
    return Reply(
        f"Log in {len(ids)} account{'s' if len(ids) != 1 else ''}: {escape(names)}?\n"
        "<i>Accounts that need a login on the broker's page are skipped.</i>",
        [[Choice("login", {"ids": ids}, "🔑 Log in")]],
        cancel=True,
    )


def kill_plan_text(plan: dict[str, Any]) -> str:
    stop = plan.get("stop") or []
    disable = plan.get("disable") or []
    exits = plan.get("exits") or []
    lines = ["🛑 <b>Kill switch</b> on every account", ""]
    if not stop and not disable and not exits:
        return "Nothing is running and no leg is open: the kill switch has nothing to do."
    if stop:
        names = ", ".join(shorten(str(row.get("name") or ""), 40) for row in stop[:8])
        more = f" and {len(stop) - 8} more" if len(stop) > 8 else ""
        lines.append(f"Stops {len(stop)} strateg{'ies' if len(stop) != 1 else 'y'}: {escape(names + more)}")
    if disable:
        lines.append(f"Turns off entries for {len(disable)} more on these accounts")
    lines.append(f"Open legs: {len(exits)}")
    lines += [
        "",
        "<b>Stop and exit</b> exits every open leg at market.",
        "<b>Stop only</b> leaves legs on their stops.",
    ]
    return "\n".join(lines)


def ask_kill(plan: dict[str, Any]) -> Reply:
    text = kill_plan_text(plan)
    if not (plan.get("stop") or plan.get("disable") or plan.get("exits")):
        return Reply(text)
    choices = []
    if plan.get("exits"):
        choices.append([Choice("kill", {"action": "stop_squareoff"}, "🛑 Stop and exit all legs")])
    choices.append([Choice("kill", {"action": "stop"}, "⏹ Stop only, keep legs")])
    return Reply(text, choices, cancel=True)


def kill_result_text(payload: dict[str, Any]) -> str:
    result = payload.get("result") if isinstance(payload.get("result"), dict) else {}
    lines = ["🛑 <b>Kill switch done</b>"]
    lines.append(f"Stopped {result.get('stopped', 0)} · entries off for {result.get('disabled', 0)}")
    if payload.get("action") == "stop_squareoff":
        lines.append(f"Exits sent: {result.get('exits_sent', 0)} of {result.get('exits_requested', 0)}")
    failures = result.get("failures") or []
    for failure in failures[:5]:
        if isinstance(failure, dict):
            lines.append(
                f"⚠️ {escape(shorten(str(failure.get('what') or ''), 60))}: {escape(shorten(str(failure.get('message') or ''), 160))}"
            )
    if len(failures) > 5:
        lines.append(f"… and {len(failures) - 5} more problems: check the dashboard.")
    return "\n".join(lines)


def login_result_text(payload: dict[str, Any]) -> str:
    lines = [
        f"🔑 <b>Login</b> · {payload.get('done', 0)} done · {payload.get('skipped', 0)} skipped · {payload.get('failed', 0)} failed"
    ]
    for row in (payload.get("results") or [])[:MAX_ROWS]:
        if not isinstance(row, dict):
            continue
        mark = {"done": "🟢", "skipped": "⚪", "failed": "🔴"}.get(row.get("outcome"), "⚪")
        message = shorten(str(row.get("message") or ""), 140)
        lines.append(f"{mark} {b(row.get('label') or row.get('account_id'))}: {escape(message)}")
    return "\n".join(lines)


async def answer(api: Api, command: str, argument: str, control: str) -> Reply:
    if command in ("start", "help"):
        return Reply(help_text(control))
    if command in ("status", "strategies", "problems", "accounts"):
        summary = await api.summary()
        render = {
            "status": status_text,
            "strategies": strategies_text,
            "problems": problems_text,
            "accounts": accounts_text,
        }[command]
        return Reply(render(summary))
    if command in {name for name, _ in ACT_COMMANDS}:
        if control != "act":
            return Reply("Actions are off for this bot. The owner can allow them in Settings → Telegram.")
        if command == "kill":
            plan = await api.call(
                "POST",
                "/api/monitor/kill-switch",
                {"action": "stop_squareoff", "account_ids": [], "confirm": False},
            )
            return ask_kill(plan if isinstance(plan, dict) else {})
        summary = await api.summary()
        if command == "login":
            return ask_login(summary)
        return ask_strategy(summary, command, argument)
    return Reply(f"I don't know /{escape(command)}. Send /help for the list.")


async def follow(api: Api, choice: Choice) -> Reply:
    if choice.action.startswith("ask_") and choice.action.endswith("_all"):
        return confirm_all(choice.action.removeprefix("ask_").removesuffix("_all"))
    if choice.action.startswith("ask_"):
        command = choice.action.removeprefix("ask_")
        summary = await api.summary()
        found = [row for row in strategies_of(summary) if row.get("id") == choice.args.get("id")]
        if not found:
            return Reply("That strategy is gone. Send /strategies for the list.")
        return confirm_strategy(command, found[0])
    return await act(api, choice)


async def act(api: Api, choice: Choice) -> Reply:
    args = choice.args
    name = b(args.get("name") or "")
    if choice.action == "run":
        await api.call("POST", f"/api/strategies/{int(args['id'])}/start", {"fresh": False})
        return Reply(f"▶️ Starting {name}. It waits for its market if it's closed.")
    if choice.action == "stop":
        squareoff = bool(args.get("squareoff"))
        await api.call("POST", f"/api/strategies/{int(args['id'])}/stop", {"squareoff": squareoff})
        tail = " and exiting its legs" if squareoff else "; its open legs keep their stops"
        return Reply(f"⏹ Stopping {name}{tail}.")
    if choice.action in ("pause", "resume"):
        paused = choice.action == "pause"
        await api.call("POST", f"/api/strategies/{int(args['id'])}/entries", {"paused": paused})
        return Reply(f"{'⏸ Paused' if paused else '▶️ Resumed'} new entries of {name}.")
    if choice.action in ("pause_all", "resume_all"):
        paused = choice.action == "pause_all"
        await api.call("POST", "/api/monitor/entries", {"paused": paused})
        return Reply(
            "⏸ Paused new entries of every strategy."
            if paused
            else "▶️ Resumed new entries of every strategy."
        )
    if choice.action == "login":
        result = await api.call(
            "POST", "/api/accounts/bulk", {"action": "login", "account_ids": list(args["ids"])}
        )
        return Reply(login_result_text(result if isinstance(result, dict) else {}))
    if choice.action == "kill":
        result = await api.call(
            "POST", "/api/monitor/kill-switch", {"action": args["action"], "account_ids": [], "confirm": True}
        )
        return Reply(kill_result_text(result if isinstance(result, dict) else {}))
    return Reply("I don't know that action.")


def describe(choice: Choice) -> str:
    args = choice.args
    name = str(args.get("name") or "")
    return {
        "run": f"Start {name}",
        "stop": f"Stop {name}" + (" and exit its legs" if args.get("squareoff") else ""),
        "pause": f"Pause entries of {name}",
        "resume": f"Resume entries of {name}",
        "pause_all": "Pause entries of every strategy",
        "resume_all": "Resume entries of every strategy",
        "login": f"Log in {len(args.get('ids') or [])} accounts",
        "kill": "Kill switch: "
        + ("stop and exit every leg" if args.get("action") == "stop_squareoff" else "stop every strategy"),
    }.get(choice.action, choice.action)
