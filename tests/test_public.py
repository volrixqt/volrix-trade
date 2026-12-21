import json
from datetime import date, datetime, time
from decimal import Decimal

import pytest

from backend.main import app
from backend.mcp.chat import visible
from backend.services.performance.metrics import Report
from brokers.paper.exchange import COMPLETE, REJECTED, Market, Ticket, admit
from core.scheduling.market_calendar import BSE_FO, IST, NSE_FO, Calendar


@pytest.mark.parametrize("segment", [NSE_FO, BSE_FO])
def test_regular_calendar(segment):
    calendar = Calendar()
    assert calendar.regular(segment, date(2025, 1, 6)).sessions[-1].end == time(15, 45)
    assert not calendar.regular(segment, date(2025, 1, 5)).open


def test_tool_discovery():
    tools = visible(app, "act")
    names = {tool["name"] for tool in tools}
    assert len(names) == len(tools)
    assert {"get_guide", "get_overview", "create_strategy"} <= names
    reads = {tool["name"] for tool in visible(app, "read")}
    assert "get_guide" in reads
    assert "create_strategy" not in reads
    assert reads < names
    assert json.loads(json.dumps(tools))[0]["name"] == tools[0]["name"]


@pytest.mark.parametrize("is_open,expected", [(True, COMPLETE), (False, REJECTED)])
def test_paper_market(is_open, expected):
    stamp = datetime(2025, 1, 6, 10, tzinfo=IST)
    market = Market(stamp, stamp.date(), is_open, "Closed", None, Decimal("100"))
    ticket = Ticket("EXAMPLE", "BUY", 1, "MARKET", "DAY", False, None, None)
    admit(ticket, market)
    assert ticket.status == expected
    assert ticket.filled_qty == int(is_open)


def test_report_recovery():
    trades = [
        {"exitDate": date(2025, 1, day), "exitTime": time(day), "pnl": pnl}
        for day, pnl in [(6, 10), (7, -4), (8, 5)]
    ]
    report = Report(trades)
    assert [row["drawdown"] for row in report.drawdown_series()] == [0, -4, 0]
    assert report.drawdown_periods()[0]["timeForRecovery"] == 1
