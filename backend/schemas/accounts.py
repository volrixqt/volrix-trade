from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from brokers import BROKERS
from core.scheduling.autologin import format_time, parse_login_time

from .static_ips import StaticIpBrief


class SessionOut(BaseModel):
    status: Literal["active", "expired", "logged_out"]
    expires_at: datetime | None
    last_login_at: datetime | None


class ScheduledLoginOut(BaseModel):
    next_run: datetime | None
    last_date: date | None
    last_at: datetime | None
    last_status: str | None
    last_message: str | None


class LimitHitOut(BaseModel):
    kind: Literal["max_loss", "max_profit"]
    day: str
    at: datetime
    pnl: float
    limit: float
    moved: bool = False
    currency: str
    count_from: Literal["today", "entry"] = "today"


class LimitsOut(BaseModel):
    account_id: int
    currency: str
    max_loss: float | None
    max_profit: float | None
    count_from: Literal["today", "entry"]
    today_stop: float | None
    today_target: float | None
    pnl: float | None
    pnl_today: float | None
    pnl_entry: float | None
    estimated: list[str]
    watching: bool
    hit: LimitHitOut | None
    closing: bool
    not_closed: list[str]


class LimitsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_loss: float | None
    max_profit: float | None
    currency: Literal["INR", "USD"] | None = Field(
        None, description="The currency of these amounts. Leave it out for the one get_account_limits shows"
    )
    count_from: Literal["today", "entry"] | None = Field(
        None, description="How positions held since an earlier day count; leave out to keep the saved choice"
    )
    today_stop: float | None = Field(
        None,
        description="For today only: the P&L at which to stop, in place of the max loss. Negative for a loss, positive "
        "to protect a profit. null removes it; leave out to keep it",
    )
    today_target: float | None = Field(
        None,
        description="For today only: the P&L at which to close, in place of the max target. null removes it; leave out "
        "to keep it",
    )


class AccountOut(BaseModel):
    id: int
    broker: str
    broker_name: str
    label: str
    static_ip_id: int | None
    static_ip: StaticIpBrief | None
    server_ip: str | None
    login_method: str | None
    redirect_login: bool
    code_login: bool
    auto_login_enabled: bool
    auto_login_time: str
    scheduled_login: ScheduledLoginOut
    credentials_set: dict[str, bool]
    credentials_error: str | None
    client_id: str | None
    user_name: str | None
    session: SessionOut
    last_error: str | None
    disabled: bool
    limit_hit: LimitHitOut | None
    leverage: dict[str, str]
    redirect_url: str
    created_at: datetime
    updated_at: datetime


class BrokerFieldOut(BaseModel):
    key: str
    label: str
    group: str
    secret: bool
    help: str
    placeholder: str


class BrokerStreamOut(BaseModel):
    connections: int
    per_connection: int
    total: int
    unit: str
    verified: bool
    recommended: bool
    caution: str
    oi: str
    mcx: bool


class LoginMethodOut(BaseModel):
    id: str
    name: str
    summary: str
    console_help: str
    auto_login_help: str
    fields: list[str]
    redirect_login: bool
    code_login: bool


class BrokerOut(BaseModel):
    id: str
    name: str
    fields: list[BrokerFieldOut]
    console_url: str
    console_help: str
    redirect_help: str
    redirect_url: str
    redirect_login: bool
    test_orders: bool
    auto_login_help: str
    default_test_symbol: str
    simulated: bool
    stream: BrokerStreamOut | None = None
    login_methods: list[LoginMethodOut] = []


def _clean_label(value: str) -> str:
    label = " ".join(value.split())
    if not label:
        raise ValueError("Enter a name for this account.")
    if len(label) > 80:
        raise ValueError("Use at most 80 characters.")
    return label


def _clean_login_time(value: str | None) -> str | None:
    if value is None:
        return None
    return format_time(parse_login_time(value))


class AccountCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    broker: str
    label: str
    static_ip_id: int | None = None
    login_method: str | None = None
    auto_login_enabled: bool = False
    auto_login_time: str | None = None
    credentials: dict[str, str] = {}

    @field_validator("broker")
    @classmethod
    def check_broker(cls, value: str) -> str:
        if value not in BROKERS:
            raise ValueError("Choose one of the supported brokers.")
        return value

    clean_label = field_validator("label")(_clean_label)
    clean_login_time = field_validator("auto_login_time")(_clean_login_time)


class AccountUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str | None = None
    static_ip_id: int | None = None
    login_method: str | None = None
    auto_login_enabled: bool | None = None
    auto_login_time: str | None = None
    credentials: dict[str, str] = {}
    force: bool = False

    @field_validator("label")
    @classmethod
    def check_label(cls, value: str | None) -> str | None:
        return None if value is None else _clean_label(value)

    clean_login_time = field_validator("auto_login_time")(_clean_login_time)


class RevealedCredentials(BaseModel):
    credentials: dict[str, str]


class LoginUrl(BaseModel):
    url: str


class LoginCallback(BaseModel):
    broker: str
    params: dict[str, str]


class LoginPaste(BaseModel):
    url: str


class CodeLoginStart(BaseModel):
    model_config = ConfigDict(extra="forbid")

    password: str = Field(default="", max_length=256)


class CodeLoginSend(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str = Field(min_length=1, max_length=256)


class CodeLoginFinish(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str = Field(min_length=1, max_length=256)
    method: str = Field(min_length=1, max_length=32)
    code: str = Field(max_length=32)


class CodeMethodOut(BaseModel):
    id: str
    label: str
    hint: str
    sent: bool


class CodeChallengeOut(BaseModel):
    request_id: str
    method: str
    methods: list[CodeMethodOut]


class LeverageProductOut(BaseModel):
    symbol: str
    product_id: int | None
    setting: str | None
    current: str | None
    order_margin: str | None
    minimum: str
    maximum: str | None
    high: bool
    error: str | None


class LeverageOut(BaseModel):
    account_id: int
    high_above: str
    products: list[LeverageProductOut]
    warning: str | None = None


class LeverageUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    leverage: dict[str, str | float | int | None]
