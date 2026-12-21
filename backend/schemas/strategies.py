from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, WithJsonSchema

TIMEFRAMES = (1, 2, 3, 5, 10, 15, 20, 25, 30, 45, 60, 75, 120, 240)
SEGMENTS = ("NSE_FO", "BSE_FO", "MCX_FO", "NSE_EQ", "DELTA_FO")
PRODUCTS = ("auto", "INTRADAY", "CARRYFORWARD", "DELIVERY")
DAYS_BY = ("all", "days", "dte")
LEVELS_CHECKS = ("close", "tick", "broker")

SEGMENT_HELP = (
    "The market: NSE_FO (NSE F&O, e.g. NIFTY, BANKNIFTY, stocks), BSE_FO (SENSEX, BANKEX), MCX_FO (CRUDEOIL, "
    "GOLD…), NSE_EQ (NSE cash) or DELTA_FO (Delta Exchange: BTC, ETH). Leave it out and it follows the symbol "
    "(BTC and ETH are DELTA_FO)."
)
SYMBOL_HELP = "The underlying, e.g. NIFTY, BANKNIFTY, SENSEX, CRUDEOIL, a stock such as RELIANCE, or BTC or ETH."
TIMEFRAME_HELP = "Candle minutes: onCandleClose runs once per candle."
DAYS_BY_HELP = (
    "all: every trading day; days: the weekdays in trading_days (0 Monday … 6 Sunday); dte: the days to expiry "
    "in trading_days (0 is expiry day)."
)
PRODUCT_HELP = (
    "auto: INTRADAY for an intraday strategy, CARRYFORWARD otherwise (DELIVERY for NSE_EQ). Delta Exchange "
    "takes only auto or CARRYFORWARD."
)
LEVELS_CHECK_HELP = (
    "When stop-loss and target are checked. close (default): on the close of each closed 1-minute candle, and "
    "the exit goes out then. tick: on every price. broker: the main stop-loss also rests at the broker as a "
    "stop order that the broker triggers; the target and the other levels are checked on every price, and an "
    "account with no working stop order exits when the price crosses the stop. Left out, it follows "
    "params.sl_on_high_low and sl_order.enabled."
)
ACCOUNTS_HELP = (
    "The broker accounts it trades on (list_accounts), each with a lot multiplier. A BTC or ETH strategy "
    "(DELTA_FO) takes only Delta Exchange accounts and the Paper account; any other strategy takes any account "
    "but a Delta Exchange one. The Paper account simulates fills and places no real orders. Left out on create, "
    "the strategy gets the Paper account only."
)


def _maybe(values: tuple[str, ...], help: str) -> WithJsonSchema:
    return WithJsonSchema(
        {"anyOf": [{"type": "string", "enum": list(values)}, {"type": "null"}], "description": help}
    )


def _one_of(values: tuple[str, ...], help: str) -> WithJsonSchema:
    return WithJsonSchema({"type": "string", "enum": list(values), "description": help})


class NotFilledIn(BaseModel):
    after: int | None = Field(None, description="Seconds a LIMIT order may rest before the rule below acts.")
    reprice: int = 0
    then: Annotated[
        str | None, _maybe(("market", "cancel", "keep"), "After that: send it at market, cancel it, or keep it.")
    ] = None
    chase: float = 0
    chase_type: Annotated[str, _one_of(("%", "pts"), "chase in percent or points.")] = "%"


class RetryIn(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    retries: int = 0
    after: int = 2
    as_: Annotated[str, _one_of(("same", "market"), "Retry as the same order or at market.")] = Field(
        "same", alias="as"
    )
    then: Annotated[
        str | None,
        _maybe(
            ("skip", "exit_leg", "stop_account", "squareoff_account", "alert"),
            "When retries run out: an entry order skips, exits the leg, stops the account or squares it off; an "
            "exit order only alerts.",
        ),
    ] = None


class OrderStyleIn(BaseModel):
    type: Annotated[str, _one_of(("MARKET", "LIMIT"), "MARKET (default) or LIMIT at the price ± buffer; a negative buffer places a passive LIMIT away from the market.")] = "MARKET"
    buffer: float = 0
    buffer_type: Annotated[str, _one_of(("%", "pts"), "buffer in percent or points.")] = "%"
    delay: int = 0
    timeout: int | None = None
    not_filled: NotFilledIn = Field(default_factory=NotFilledIn)
    rejected: RetryIn = Field(default_factory=RetryIn)
    cancelled: RetryIn = Field(default_factory=RetryIn)


class StopOrderIn(BaseModel):
    enabled: bool = Field(False, description="Older form of levels_check: true is broker.")


class ParamsIn(BaseModel):
    symbol: str = Field("", description=SYMBOL_HELP)
    symbols: list[str] = Field(
        default_factory=list, description="A MultiStrategy's underlyings, e.g. NIFTY and SENSEX. Not on Delta."
    )
    segment: Annotated[
        str | None,
        WithJsonSchema(
            {"anyOf": [{"type": "string", "enum": list(SEGMENTS)}, {"type": "null"}], "description": SEGMENT_HELP}
        ),
    ] = None
    timeframe: Annotated[
        int, WithJsonSchema({"type": "integer", "enum": list(TIMEFRAMES), "description": TIMEFRAME_HELP})
    ] = 1
    intraday: bool = Field(True, description="Square off at the session's end; false keeps legs overnight.")
    sl_on_high_low: bool = Field(
        False,
        description="Older form of execution.levels_check: false is close, true is tick (broker with "
        "execution.sl_order.enabled). levels_check wins when both are sent.",
    )
    wt_on_pos: bool = True
    trading_days_by: Annotated[
        str, WithJsonSchema({"type": "string", "enum": list(DAYS_BY), "description": DAYS_BY_HELP})
    ] = "all"
    trading_days: list[int] = Field(default_factory=list)
    wait_for_greeks: bool = False
    extra: dict[str, Any] = Field(default_factory=dict)


class ExecutionIn(BaseModel):
    mode: str | None = None
    product: Annotated[
        str, WithJsonSchema({"type": "string", "enum": list(PRODUCTS), "description": PRODUCT_HELP})
    ] = "auto"
    entry_order: OrderStyleIn = Field(default_factory=OrderStyleIn)
    exit_order: OrderStyleIn = Field(default_factory=OrderStyleIn)
    sl_order: StopOrderIn = Field(default_factory=StopOrderIn)
    levels_check: Annotated[str | None, _maybe(LEVELS_CHECKS, LEVELS_CHECK_HELP)] = None
    levels_from: Annotated[
        str,
        _one_of(
            ("close", "fill"),
            "Base of the stop, target and trailing: close (default) is the close of the leg's last closed "
            "1-minute candle when it enters (the signal candle), fill is each account's own fill price.",
        ),
    ] = "close"
    hedge_first: bool = Field(
        False,
        description="When legs enter together, send the BUY legs first and hold each SELL leg's entry in an "
        "account until that account's BUY legs fill (at most 2 s), so the broker gives the hedge margin.",
    )


class AccountIn(BaseModel):
    account_id: int = Field(description="A broker account id from list_accounts.")
    multiplier: int = Field(1, description="Lots per strategy lot on this account.")
    leverage: str | float | int | None = Field(None, description="Delta Exchange accounts only, e.g. 10.")
    enabled: bool = True


class StrategyIn(BaseModel):
    name: str | None = Field(None, description="Up to 80 characters.")
    description: str | None = Field(None, description="Up to 2000 characters.")
    code: str | None = Field(
        None, description="Python: one class extending Strategy (get_guide topic strategy_code). Check it first."
    )
    class_name: str | None = Field(None, description="The strategy class in code, when it has more than one.")
    params: ParamsIn | None = None
    execution: ExecutionIn | None = None
    accounts: list[AccountIn] | None = Field(None, description=ACCOUNTS_HELP)
    autorun: bool | None = None


class StrategyAccountOut(BaseModel):
    account_id: int
    label: str
    broker: str
    multiplier: int
    leverage: str | None = None
    enabled: bool
    connected: bool


class CheckOut(BaseModel):
    ok: bool
    class_name: str | None
    errors: list[str]
    warnings: list[str]


class LegCounts(BaseModel):
    open: int
    waiting: int
    attention: int


class PnlOut(BaseModel):
    open: float | None
    booked: float
    total: float | None


class SessionOut(BaseModel):
    start: datetime
    end: datetime


class StrategyOut(BaseModel):
    id: int
    name: str
    description: str
    class_name: str | None
    params: dict[str, Any]
    execution: dict[str, Any]
    kind: Literal["paper", "live", "live_paper", "none"]
    state: str
    state_message: str | None
    desired_state: Literal["running", "stopped"]
    autorun: bool = True
    next_session: SessionOut | None = None
    entries_paused: bool = False
    run_id: str | None
    last_candle: str | None
    started_at: datetime | None
    stopped_at: datetime | None
    created_at: datetime
    updated_at: datetime
    accounts: list[StrategyAccountOut]
    check: CheckOut
    legs: LegCounts
    currency: Literal["INR", "USD"]
    pnl: PnlOut
    pnl_usd: PnlOut | None


class MinuteTiming(BaseModel):
    minute: int
    received_ms: int | None = None
    started_ms: int | None = None
    done_ms: int | None = None
    stages: list[tuple[str, int, int]] = []
    legs: list[tuple[str, int, int]] = []


class StrategyDetail(StrategyOut):
    code: str
    timings: list[MinuteTiming] | None = None


class RunOut(BaseModel):
    run_id: str
    mode: str
    state: str
    message: str | None
    started_at: datetime
    ended_at: datetime | None


class CheckIn(BaseModel):
    code: str = Field("", description="Python: one class extending Strategy (get_guide topic strategy_code).")
    class_name: str | None = Field(None, description="The strategy class, when the code has more than one.")


class StartIn(BaseModel):
    fresh: bool = False


class StopIn(BaseModel):
    squareoff: bool = False


class ExitIn(BaseModel):
    remark: str | None = None


class PartialExitIn(BaseModel):
    lots: int
    remark: str | None = None


class ModifyIn(BaseModel):
    what: Literal["SL", "target"]
    value: float
    index: int = 0
    force: bool = False


class RiskIn(BaseModel):
    sl: dict[str, Any] | None = Field(
        None,
        description=(
            'Stop-loss rule: {"isSL": true, "SLon": "val"|"%"|"fix"|"mtm"|"spot_%"|"spot_val"|"spot_fix", '
            '"SLvalue": number} or {"isSL": true, "SLs": [{"SLon": ..., "SLvalue": ...}]}; '
            '{"isSL": false} turns it off.'
        ),
    )
    target: dict[str, Any] | None = Field(
        None,
        description=(
            'Target rule: {"isTarget": true, "targetOn": "val"|"%"|"fix"|"mtm"|"spot_%"|"spot_val"|"spot_fix", '
            '"targetValue": number} or {"isTarget": true, "targets": [{"targetOn": ..., "targetValue": ...}]}; '
            '{"isTarget": false} turns it off.'
        ),
    )
    trail: dict[str, Any] | None = Field(
        None,
        description=(
            'Trailing stop rule: {"isTrailSL": true, "trailSLon": "val"|"%", "trailSL_X": number, '
            '"trailSL_Y": number} (move stop by trailSL_Y per trailSL_X favorable move); '
            '{"isTrailSL": false} turns it off.'
        ),
    )


class FlatIn(BaseModel):
    price: float | None = None
