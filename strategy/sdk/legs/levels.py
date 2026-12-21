from __future__ import annotations

from operator import add, gt, lt, sub

STOP_KEYS = ("isSL", "SLs", "SLon", "SLvalue")
TARGET_KEYS = ("isTarget", "targets", "targetOn", "targetValue")
PREMIUM_KINDS = ("val", "fix", "%", "mtm")
SPOT_KINDS = ("spot_%", "spot_val", "spot_fix")
WAIT_MODES = ("val-up", "val-down", "Fixval-up", "Fixval-down", "%val-up", "%val-down")
SHIFTS = {"up": add, "down": sub}


def spot_moves_up_for_profit(side, segment, option_type, symbol):
    symbol = symbol or ""
    if symbol.endswith(("CE", "PE")):
        put = symbol.endswith("PE")
    else:
        put = segment == "OPT" and option_type == "PE"
    return (side == "buy") != put


def _configured_rules(config, keys):
    _, many, kind_key, value_key = keys
    rules = list(config.get(many) or [])
    if rules or not (config.get(kind_key) and config.get(value_key) is not None):
        return rules
    return [{kind_key: config[kind_key], value_key: config[value_key]}]


def _premium_level(kind, value, price, side, qty, stop):
    if kind == "fix":
        return value
    if kind == "mtm":
        if stop and value > 0:
            value = value * -1
        per_unit = value / qty
        if side == "buy":
            return per_unit + price
        return -(per_unit - price)
    shift = add if side == ("sell" if stop else "buy") else sub
    if kind == "%":
        return shift(price, price * value / 100)
    return shift(price, value)


def _spot_level(kind, value, entry_spot, up_for_profit, stop):
    if kind == "spot_val":
        return value
    shift = add if bool(up_for_profit) != stop else sub
    if kind == "spot_%":
        return entry_spot * shift(1, value / 100)
    return shift(entry_spot, value)


def _levels(config, keys, price, side, qty, entry_spot, up_for_profit):
    if not config or not config.get(keys[0]):
        return []
    stop = keys is STOP_KEYS
    found = []
    for rule in _configured_rules(config, keys):
        kind, value = rule[keys[2]], rule[keys[3]]
        if kind in PREMIUM_KINDS:
            level, check, spot = _premium_level(kind, value, price, side, qty, stop), "hl", False
        elif kind in SPOT_KINDS and (kind == "spot_val" or entry_spot):
            level, check, spot = _spot_level(kind, value, entry_spot, up_for_profit, stop), "close", True
        else:
            continue
        found.append({"type": kind, "value": level, "checkOn": check, "isSpot": spot})
    return found


def sl_levels(config, price, side, qty, entry_spot=None, up_for_profit=True):
    return _levels(config, STOP_KEYS, price, side, qty, entry_spot, up_for_profit)


def target_levels(config, price, side, qty, entry_spot=None, up_for_profit=True):
    return _levels(config, TARGET_KEYS, price, side, qty, entry_spot, up_for_profit)


def primary_sl_index(levels, side):
    candidates = [index for index, level in enumerate(levels) if not level.get("isSpot")]
    if not candidates:
        return None
    beats = gt if side == "buy" else lt
    chosen, best = candidates[0], levels[candidates[0]]["value"]
    for index in candidates[1:]:
        value = levels[index]["value"]
        if beats(value, best):
            chosen, best = index, value
    return chosen


def wait_trigger(config, price):
    mode = config.get("wtOn")
    amount = config.get("wtVal") or 0
    if mode not in WAIT_MODES:
        return {"direction": "up", "value": price}
    base, direction = mode.rsplit("-", 1)
    if base == "Fixval":
        return {"direction": direction, "value": amount}
    offset = price * amount / 100 if base == "%val" else amount
    return {"direction": direction, "value": SHIFTS[direction](price, offset)}


def split_levels(levels):
    on_range, on_close = [], []
    for index, level in enumerate(levels):
        check = level.get("checkOn")
        if check == "hl":
            on_range.append((index, level))
        elif check == "close":
            on_close.append((index, level))
    return on_range, on_close
