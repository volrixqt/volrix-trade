from __future__ import annotations

import math
from decimal import Decimal
from typing import Any

from core.trading.levels import nearest_level
from core.trading.orders import round_to_tick

SL_TYPES = ("val", "%", "fix", "mtm", "spot_%", "spot_val", "spot_fix")
TRAIL_TYPES = ("val", "%")
WAIT_TYPES = ("val-up", "val-down", "Fixval-up", "Fixval-down", "%val-up", "%val-down")
BUFFER_TYPES = ("%", "pts")
ORDER_STYLES = ("MARKET", "LIMIT")
NOT_FILLED_THEN = ("market", "cancel", "keep")
ENTRY_THEN = ("skip", "exit_leg", "stop_account", "squareoff_account")
EXIT_THEN = ("alert",)
RETRY_AS = ("same", "market")
LEVELS_FROM = ("close", "fill")
LEVELS_FROM_RENAMED = {"strategy": "close"}
LEGACY_STYLE_FIELDS = ("type", "buffer", "buffer_type", "timeout")
MAX_DELAY = 10
MAX_NOT_FILLED_AFTER = 300
MAX_REPRICE = 20
MAX_CHASE_PCT = 50
MAX_RETRIES = 5
MAX_RETRY_AFTER = 60
PAST_ENTRY_REMARK = "level was already past entry price"
MAX_TRAIL_STEPS = 100_000


class RuleInvalid(ValueError):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    value = float(value)
    return value if math.isfinite(value) else None


def spot_moves_up_for_profit(
    side: str, symbol: str | None, segment: str | None, option_type: str | None
) -> bool:
    symbol = symbol or ""
    if symbol.endswith(("CE", "PE")):
        is_put = symbol.endswith("PE")
    else:
        is_put = segment == "OPT" and option_type == "PE"
    return (side == "buy") != is_put


def sl_rules(sl: dict[str, Any]) -> list[tuple[str, float]]:
    if not sl.get("isSL"):
        return []
    configs = sl.get("SLs") or []
    if not configs and sl.get("SLon") and sl.get("SLvalue") is not None:
        configs = [{"SLon": sl["SLon"], "SLvalue": sl["SLvalue"]}]
    return [(str(c.get("SLon")), number(c.get("SLvalue"))) for c in configs]


def target_rules(target: dict[str, Any]) -> list[tuple[str, float]]:
    if not target.get("isTarget"):
        return []
    configs = target.get("targets") or []
    if not configs and target.get("targetOn") and target.get("targetValue") is not None:
        configs = [{"targetOn": target["targetOn"], "targetValue": target["targetValue"]}]
    return [(str(c.get("targetOn")), number(c.get("targetValue"))) for c in configs]


def _level(kind: str, value: float, spot: bool) -> dict[str, Any]:
    return {"type": kind, "value": value, "checkOn": "close" if spot else "hl", "isSpot": spot}


def sl_levels(
    sl: dict[str, Any], side: str, price: float, qty: float, entry_spot: float | None, spot_up: bool
) -> list[dict[str, Any]]:
    out = []
    sell = side == "sell"
    for kind, value in sl_rules(sl):
        if kind == "val":
            out.append(_level(kind, price + value if sell else price - value, False))
        elif kind == "fix":
            out.append(_level(kind, value, False))
        elif kind == "%":
            step = price * value / 100
            out.append(_level(kind, price + step if sell else price - step, False))
        elif kind == "mtm":
            loss = -value if value > 0 else value
            out.append(_level(kind, (loss / qty) + price if not sell else -((loss / qty) - price), False))
        elif kind == "spot_%" and entry_spot:
            level = entry_spot * (1 + value / 100) if not spot_up else entry_spot * (1 - value / 100)
            out.append(_level(kind, level, True))
        elif kind == "spot_val":
            out.append(_level(kind, value, True))
        elif kind == "spot_fix" and entry_spot:
            out.append(_level(kind, entry_spot + value if not spot_up else entry_spot - value, True))
    return out


def target_levels(
    target: dict[str, Any], side: str, price: float, qty: float, entry_spot: float | None, spot_up: bool
) -> list[dict[str, Any]]:
    out = []
    buy = side == "buy"
    for kind, value in target_rules(target):
        if kind == "val":
            out.append(_level(kind, price + value if buy else price - value, False))
        elif kind == "fix":
            out.append(_level(kind, value, False))
        elif kind == "%":
            step = price * value / 100
            out.append(_level(kind, price + step if buy else price - step, False))
        elif kind == "mtm":
            out.append(_level(kind, (value / qty) + price if buy else -((value / qty) - price), False))
        elif kind == "spot_%" and entry_spot:
            level = entry_spot * (1 + value / 100) if spot_up else entry_spot * (1 - value / 100)
            out.append(_level(kind, level, True))
        elif kind == "spot_val":
            out.append(_level(kind, value, True))
        elif kind == "spot_fix" and entry_spot:
            out.append(_level(kind, entry_spot + value if spot_up else entry_spot - value, True))
    return out


def flag_past_entry(levels: list[dict[str, Any]], entry_price: float, side: str, kind: str) -> int:
    flagged = 0
    stop = kind == "SL"
    for level in levels:
        if level.get("isSpot") or level.get("value") is None:
            continue
        if (side == "sell") == stop:
            past = level["value"] <= entry_price
        else:
            past = level["value"] >= entry_price
        if past:
            level["pastEntry"] = True
            flagged += 1
    return flagged


def exit_remark(label: str, level: dict[str, Any]) -> str:
    remark = f"{label} ({level.get('type', 'unknown')})"
    if level.get("pastEntry"):
        remark += f" - {PAST_ENTRY_REMARK}"
    return remark


def primary_sl(levels: list[dict[str, Any]], side: str) -> int | None:
    options = [(index, level) for index, level in enumerate(levels) if not level.get("isSpot")]
    if not options:
        return None
    pick = max if side == "buy" else min
    return pick(options, key=lambda item: item[1]["value"])[0]


def trail_step(trail: dict[str, Any], side: str, ref: float, stop: float) -> tuple[float, float]:
    x = number(trail.get("trailSL_X")) or 0.0
    y = number(trail.get("trailSL_Y")) or 0.0
    by_value = trail.get("trailSLon") == "val"
    if side == "buy":
        if by_value:
            return ref + x, stop + y
        return ref * (1 + x / 100), stop * (1 + y / 100)
    if by_value:
        return ref - x, stop - y
    return ref * (1 - x / 100), stop * (1 - y / 100)


def trailing_active(trail: dict[str, Any]) -> bool:
    if not trail.get("isTrailSL") or trail.get("trailSLon") not in TRAIL_TYPES:
        return False
    x = number(trail.get("trailSL_X"))
    return x is not None and x > 0


def trail(
    trail_rule: dict[str, Any],
    side: str,
    stop: float,
    entry_price: float,
    trail_ref: float,
    price: float,
    tick: float | None = None,
) -> tuple[float, float | None]:
    if not trailing_active(trail_rule):
        return trail_ref, None
    ref = trail_ref
    if ref == entry_price:
        ref, _ = trail_step(trail_rule, side, ref, stop)
    when, to = ref, stop
    crossed = (lambda p, w: p >= w) if side == "buy" else (lambda p, w: p <= w)
    if not crossed(price, when):
        return ref, None
    steps = 0
    while crossed(price, when) and steps < MAX_TRAIL_STEPS:
        after, moved = trail_step(trail_rule, side, when, to)
        if crossed(nearest_level(moved, tick), price):
            break
        when, to = after, moved
        steps += 1
    if not steps:
        return ref, None
    return when, to


def wait_trigger(wait: dict[str, Any], price: float) -> dict[str, Any]:
    kind = wait.get("wtOn")
    value = number(wait.get("wtVal")) or 0.0
    if kind == "val-up":
        return {"direction": "up", "value": price + value}
    if kind == "val-down":
        return {"direction": "down", "value": price - value}
    if kind == "Fixval-up":
        return {"direction": "up", "value": value}
    if kind == "Fixval-down":
        return {"direction": "down", "value": value}
    if kind == "%val-up":
        return {"direction": "up", "value": price + (price * value / 100)}
    if kind == "%val-down":
        return {"direction": "down", "value": price - (price * value / 100)}
    raise RuleInvalid(f"Unknown wait type {kind!r}; use one of {', '.join(WAIT_TYPES)}.")


def wait_crossed(trigger: dict[str, Any], price: float) -> bool:
    if trigger["direction"] == "up":
        return price >= trigger["value"]
    return price <= trigger["value"]


def limit_base(side: str, quote: float | None, last: float | None) -> float | None:
    if quote is None:
        return last
    if last is None:
        return quote
    return max(quote, last) if side == "BUY" else min(quote, last)


def passive_base(side: str, quote: float | None, last: float | None) -> float | None:
    if quote is None:
        return last
    if last is None:
        return quote
    return min(quote, last) if side == "BUY" else max(quote, last)


def limit_price(side: str, price: float, buffer: float, buffer_type: str, tick: float) -> Decimal:
    base = Decimal(str(price))
    pad = Decimal(str(buffer or 0))
    delta = base * pad / 100 if buffer_type == "%" else pad
    raw = base + delta if side == "BUY" else base - delta
    step = Decimal(str(tick)) if tick and tick > 0 else Decimal("0.05")
    value = round_to_tick(raw, step, up=side == "BUY")
    return value if value > 0 else step


def _rule_value(config: dict[str, Any], key: str, label: str) -> None:
    if number(config.get(key)) is None:
        raise RuleInvalid(f"The {label} value must be a number.")


def check_sl(sl: Any) -> dict[str, Any]:
    if sl is None:
        return {"isSL": False}
    if not isinstance(sl, dict):
        raise RuleInvalid("The stop-loss must be an object.")
    if sl.get("isSL"):
        configs = sl.get("SLs") or (
            [{"SLon": sl.get("SLon"), "SLvalue": sl.get("SLvalue")}] if sl.get("SLon") else []
        )
        if not isinstance(configs, list):
            raise RuleInvalid("SLs must be a list.")
        for config in configs:
            if not isinstance(config, dict) or config.get("SLon") not in SL_TYPES:
                raise RuleInvalid(f"Each stop-loss needs SLon, one of {', '.join(SL_TYPES)}.")
            _rule_value(config, "SLvalue", "stop-loss")
    return sl


def check_target(target: Any) -> dict[str, Any]:
    if target is None:
        return {"isTarget": False}
    if not isinstance(target, dict):
        raise RuleInvalid("The target must be an object.")
    if target.get("isTarget"):
        configs = target.get("targets") or (
            [{"targetOn": target.get("targetOn"), "targetValue": target.get("targetValue")}]
            if target.get("targetOn")
            else []
        )
        if not isinstance(configs, list):
            raise RuleInvalid("targets must be a list.")
        for config in configs:
            if not isinstance(config, dict) or config.get("targetOn") not in SL_TYPES:
                raise RuleInvalid(f"Each target needs targetOn, one of {', '.join(SL_TYPES)}.")
            _rule_value(config, "targetValue", "target")
    return target


def check_trail(rule: Any) -> dict[str, Any]:
    if rule is None:
        return {"isTrailSL": False, "trailSLon": "val", "trailSL_X": 0, "trailSL_Y": 0}
    if not isinstance(rule, dict):
        raise RuleInvalid("The trailing stop must be an object.")
    if rule.get("isTrailSL"):
        if rule.get("trailSLon") not in TRAIL_TYPES:
            raise RuleInvalid("trailSLon must be val or %.")
        for key in ("trailSL_X", "trailSL_Y"):
            value = number(rule.get(key))
            if value is None or value < 0:
                raise RuleInvalid(f"{key} must be a number of at least 0.")
    return rule


def check_wait(wait: Any) -> dict[str, Any]:
    if wait is None:
        return {"isWT": False, "wtOn": "val-up", "wtVal": 0}
    if not isinstance(wait, dict):
        raise RuleInvalid("The wait trade must be an object.")
    if wait.get("isWT"):
        if wait.get("wtOn") not in WAIT_TYPES:
            raise RuleInvalid(f"wtOn must be one of {', '.join(WAIT_TYPES)}.")
        _rule_value(wait, "wtVal", "wait")
    return wait


def _part(style: dict[str, Any], name: str, label: str) -> dict[str, Any]:
    value = style.get(name)
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise RuleInvalid(f"The {label} order's {name} settings must be an object.")
    return value


def _seconds(value: Any, default: float, low: float, high: float, what: str) -> float:
    if value is None:
        return default
    seconds = number(value)
    if seconds is None or not low <= seconds <= high:
        raise RuleInvalid(f"{what} must be from {low:g} to {high:g} seconds.")
    return seconds


def _count(value: Any, default: int, high: int, what: str) -> int:
    if value is None:
        return default
    count = number(value)
    if count is None or not count.is_integer() or not 0 <= count <= high:
        raise RuleInvalid(f"{what} must be a whole number from 0 to {high}.")
    return int(count)


def _choice(value: Any, default: str, allowed: tuple[str, ...], what: str) -> str:
    if value is None:
        return default
    if value not in allowed:
        options = allowed[0] if len(allowed) == 1 else f"{', '.join(allowed[:-1])} or {allowed[-1]}"
        raise RuleInvalid(f"{what} must be {options}.")
    return value


def _retry_rule(style: dict[str, Any], name: str, label: str) -> dict[str, Any]:
    part = _part(style, name, label)
    what = f"The {label} order's {name}"
    allowed = ENTRY_THEN if label == "entry" else EXIT_THEN
    return {
        "retries": _count(part.get("retries"), 0, MAX_RETRIES, f"{what}.retries"),
        "after": _seconds(part.get("after"), 2, 1, MAX_RETRY_AFTER, f"{what}.after"),
        "as": _choice(part.get("as"), "same", RETRY_AS, f"{what}.as"),
        "then": _choice(part.get("then"), allowed[0], allowed, f"{what}.then"),
    }


def _chase_rule(not_filled: dict[str, Any], label: str) -> dict[str, Any]:
    raw = not_filled.get("chase")
    chase = number(raw if raw is not None else 0)
    if chase is None or chase < 0:
        raise RuleInvalid(f"The {label} order's not_filled.chase must be a number of at least 0.")
    chase_type = not_filled.get("chase_type") or "%"
    if chase_type not in BUFFER_TYPES:
        raise RuleInvalid(f"The {label} order's not_filled.chase_type must be % or pts.")
    if chase_type == "%" and chase > MAX_CHASE_PCT:
        raise RuleInvalid(f"The {label} order's not_filled.chase must be at most {MAX_CHASE_PCT:g} %.")
    return {"chase": chase, "chase_type": chase_type} if chase > 0 else {}


PASSIVE_LIMIT = 50


def check_style(style: Any, label: str) -> dict[str, Any]:
    if style is None:
        style = {}
    if not isinstance(style, dict):
        raise RuleInvalid(f"The {label} order style must be an object.")
    kind = str(style.get("type") or "MARKET").upper()
    if kind not in ORDER_STYLES:
        raise RuleInvalid(f"The {label} order type must be MARKET or LIMIT.")
    buffer = number(style.get("buffer") if style.get("buffer") is not None else 0)
    buffer_type = style.get("buffer_type") or "%"
    if buffer_type not in BUFFER_TYPES:
        raise RuleInvalid(f"The {label} order buffer type must be % or pts.")
    if buffer is None or (buffer_type == "%" and buffer < -PASSIVE_LIMIT):
        raise RuleInvalid(f"The {label} order buffer must be a number of at least -{PASSIVE_LIMIT:g}%.")
    delay = _seconds(style.get("delay"), 0, 0, MAX_DELAY, f"The {label} order delay")
    not_filled = _part(style, "not_filled", label)
    after = not_filled.get("after")
    timeout = style.get("timeout")
    if timeout is not None and (after is None or after == timeout):
        after = number(timeout)
        if after is None or after < 0:
            raise RuleInvalid(f"The {label} order timeout must be a number of seconds.")
    else:
        after = _seconds(after, 10, 1, MAX_NOT_FILLED_AFTER, f"The {label} order's not_filled.after")
    then = "cancel" if label == "entry" else "market"
    return {
        **style,
        "type": kind,
        "buffer": buffer,
        "buffer_type": buffer_type,
        "delay": delay,
        "timeout": after,
        "not_filled": {
            "after": after,
            "reprice": _count(
                not_filled.get("reprice"), 0, MAX_REPRICE, f"The {label} order's not_filled.reprice"
            ),
            "then": _choice(
                not_filled.get("then"), then, NOT_FILLED_THEN, f"The {label} order's not_filled.then"
            ),
            **_chase_rule(not_filled, label),
        },
        "rejected": _retry_rule(style, "rejected", label),
        "cancelled": _retry_rule(style, "cancelled", label),
    }


def order_style(style: Any, label: str) -> dict[str, Any]:
    try:
        return check_style(style, label)
    except RuleInvalid:
        pass
    if isinstance(style, dict):
        try:
            return check_style({k: style.get(k) for k in LEGACY_STYLE_FIELDS}, label)
        except RuleInvalid:
            pass
    return check_style(None, label)


def _flag(value: Any, default: bool, what: str) -> bool:
    if value is None:
        return default
    if not isinstance(value, bool):
        raise RuleInvalid(f"{what} must be true or false.")
    return value


def check_sl_order(data: Any) -> dict[str, Any]:
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise RuleInvalid("The stop-loss order settings must be an object.")
    return {"enabled": _flag(data.get("enabled"), False, "The stop-loss order's enabled")}


def sl_order_settings(data: Any) -> dict[str, Any]:
    try:
        return check_sl_order(data)
    except RuleInvalid:
        return check_sl_order(None)


def stop_prices(
    side: str, level: float, buffer: float, buffer_type: str, tick: float, market: bool = False
) -> tuple[Decimal, Decimal | None] | None:
    value = number(level)
    if value is None or value <= 0:
        return None
    step = Decimal(str(tick)) if tick and tick > 0 else Decimal("0.05")
    buy = side == "BUY"
    trigger = round_to_tick(Decimal(str(value)), step, up=not buy)
    if trigger <= 0:
        return None
    if market:
        return trigger, None
    limit = limit_price(side, trigger, buffer, buffer_type, step)
    if buy and limit < trigger:
        limit = trigger
    if not buy and limit > trigger:
        limit = trigger
    return trigger, limit


def stop_crossed(side: str, price: float, trigger: float) -> bool:
    return price >= trigger if side == "BUY" else price <= trigger


def stop_jumped(side: str, price: float, limit: float) -> bool:
    return price > limit if side == "BUY" else price < limit


def check_levels_from(value: Any) -> str:
    if value is None:
        return "close"
    value = LEVELS_FROM_RENAMED.get(value, value)
    if value not in LEVELS_FROM:
        raise RuleInvalid("execution.levels_from must be close or fill.")
    return value
