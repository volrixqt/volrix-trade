from decimal import ROUND_HALF_UP, Decimal


def index_option_tick(underlying: str | None, segment: str | None, tick: float | None) -> float | None:
    if segment == "OPT" and (underlying or "").startswith(("NSE_INDEX:", "BSE_INDEX:")):
        return tick if tick is not None else 0.05
    return None


def nearest_level(value: float, tick: float | None) -> float:
    if not tick:
        return value
    step = Decimal(str(tick))
    units = Decimal(format(value, ".15g")) / step
    return float(units.to_integral_value(rounding=ROUND_HALF_UP) * step)


def round_levels(stops: list[dict], targets: list[dict], tick: float | None) -> None:
    if tick:
        for level in stops + targets:
            if not level["isSpot"]:
                level["value"] = nearest_level(level["value"], tick)
