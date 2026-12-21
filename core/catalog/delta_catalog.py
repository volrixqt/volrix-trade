from __future__ import annotations

from bisect import bisect_left
from collections import Counter
from datetime import UTC, date, datetime
from decimal import Decimal

from .delta_products import EXCHANGE, IST, SEGMENT, DeltaProduct, DeltaProducts
from .instrument_catalog import (
    EXPIRY_RULES,
    KINDS,
    Chain,
    ChainRow,
    ExpiryInfo,
    Invalid,
    NotFound,
    Underlying,
    parse_strike,
)
from .instruments import Instrument

ALIASES = {"DELTA": SEGMENT, "DELTA_EXCHANGE": SEGMENT, "DELTA_FO": SEGMENT}
STRATEGY_UNDERLYINGS = ("BTC", "ETH")
UNDERLYING_KEYS = {"BTC": "DELTA_INDEX:1", "ETH": "DELTA_INDEX:2"}
OPTION_TYPES = ("CE", "PE")


def delta_segment(segment: str | None) -> bool:
    return (segment or "").strip().upper().replace(" ", "_") in ALIASES


def _name(value: str | None) -> str:
    name = (value or "").strip().upper()
    return name[:-3] if name.endswith("USD") and len(name) > 3 else name


class DeltaCatalog:
    def __init__(self, products: DeltaProducts, now: datetime | None = None):
        self.now = now or datetime.now(UTC)
        self.day = products.day
        self.products = [p for p in products.products.values() if p.state == "live" and self._open(p)]

    def _open(self, product: DeltaProduct) -> bool:
        return product.settlement_time is None or product.settlement_time > self.now

    def names(self) -> list[str]:
        found = {p.underlying for p in self.products}
        first = [name for name in STRATEGY_UNDERLYINGS if name in found]
        return first + sorted(found - set(first))

    def has(self, name: str | None) -> bool:
        return _name(name) in {p.underlying for p in self.products}

    def _of(self, name: str) -> list[DeltaProduct]:
        wanted = _name(name)
        if not wanted:
            raise Invalid("underlying", "Give an underlying, e.g. BTC.")
        found = [p for p in self.products if p.underlying == wanted]
        if not found:
            raise NotFound(
                f"No underlying {name.strip()} on Delta Exchange (DELTA_FO). "
                f"Listed: {', '.join(self.names()[:12])}. Strategies trade {' and '.join(STRATEGY_UNDERLYINGS)}."
            )
        return found

    def _perpetual(self, products: list[DeltaProduct]) -> DeltaProduct | None:
        return next((p for p in products if p.perpetual), None)

    def _infos(self, products: list[DeltaProduct], kind: str) -> list[ExpiryInfo]:
        wanted = OPTION_TYPES if kind == "OPT" else ("FUT",)
        dated = [p for p in products if p.instrument_type in wanted and p.expiry is not None]
        counts: Counter[date] = Counter(p.expiry for p in dated if p.instrument_type in OPTION_TYPES)
        days = sorted({p.expiry for p in dated if p.expiry is not None})
        last_of_month = {max(d for d in days if (d.year, d.month) == (day.year, day.month)) for day in days}
        futures = {p.expiry for p in dated if p.instrument_type == "FUT"}
        return [
            ExpiryInfo(
                expiry=day,
                days_to_expiry=(day - self.today).days,
                monthly=day in last_of_month,
                options=kind == "OPT",
                futures=day in futures,
                strike_count=len({p.strike for p in dated if p.expiry == day and p.strike is not None})
                if counts[day]
                else 0,
                lot_size=1,
            )
            for day in days
        ]

    @property
    def today(self) -> date:
        return self.now.astimezone(IST).date()

    def _expiries(self, products: list[DeltaProduct]) -> dict[str, list[ExpiryInfo]]:
        found = {kind: self._infos(products, kind) for kind in KINDS}
        return {kind: infos for kind, infos in found.items() if infos}

    def underlying(self, name: str) -> Underlying:
        products = self._of(name)
        expiries = self._expiries(products)
        days = sorted({info.expiry for infos in expiries.values() for info in infos})
        perpetual = self._perpetual(products)
        types = sorted({p.instrument_type for p in products}, key=("FUT", "CE", "PE").index)
        return Underlying(
            name=products[0].underlying,
            segment=SEGMENT,
            exchange=EXCHANGE,
            types=tuple(types),
            lot_size=1,
            nearest_expiry=days[0] if days else None,
            expiry_count=len(days),
            key=perpetual.key if perpetual else None,
            underlying_key=UNDERLYING_KEYS.get(products[0].underlying),
            expiries=expiries,
        )

    def list_underlyings(self, q: str | None = None) -> list[Underlying]:
        wanted = _name(q)
        names = [n for n in self.names() if not wanted or wanted in n]
        names.sort(key=lambda n: (0 if n == wanted else 1 if n.startswith(wanted) else 2) if wanted else 0)
        return [self.underlying(n) for n in names]

    def expiries(self, name: str, kind: str | None = None) -> list[ExpiryInfo]:
        item = self.underlying(name)
        if kind is None:
            merged: dict[date, ExpiryInfo] = {}
            for infos in item.expiries.values():
                for info in infos:
                    seen = merged.get(info.expiry)
                    merged[info.expiry] = (
                        info
                        if seen is None
                        else ExpiryInfo(
                            expiry=info.expiry,
                            days_to_expiry=info.days_to_expiry,
                            monthly=seen.monthly or info.monthly,
                            options=seen.options or info.options,
                            futures=seen.futures or info.futures,
                            strike_count=max(seen.strike_count, info.strike_count),
                            lot_size=1,
                        )
                    )
            return [merged[d] for d in sorted(merged)]
        if kind not in KINDS:
            raise Invalid("type", "Use OPT or FUT.")
        if kind not in item.expiries:
            label = "options" if kind == "OPT" else "dated futures (its perpetual is list_futures' first row)"
            raise NotFound(f"{item.name} has no {label} on Delta Exchange.")
        return list(item.expiries[kind])

    def pick_expiry(self, item: Underlying, kind: str, rule: str | date | None) -> ExpiryInfo:
        expiries = item.expiries.get(kind, [])
        label = "option" if kind == "OPT" else "futures"
        if not expiries:
            raise NotFound(f"{item.name} has no {label} contracts on Delta Exchange.")
        rule = rule or "nearest"
        if isinstance(rule, str):
            text = rule.strip().lower()
            if text in EXPIRY_RULES:
                pool = [e for e in expiries if e.monthly] if "monthly" in text else expiries
                index = 1 if text.startswith("next") else 0
                if len(pool) <= index:
                    raise NotFound(
                        f"{item.name} has no {text.replace('_', ' ')} {label} expiry on Delta Exchange."
                    )
                return pool[index]
            try:
                rule = date.fromisoformat(text)
            except ValueError:
                raise Invalid(
                    "expiry", "Use nearest, next, monthly, next_monthly or a date (YYYY-MM-DD)."
                ) from None
        for info in expiries:
            if info.expiry == rule:
                return info
        listed = ", ".join(e.expiry.isoformat() for e in expiries[:12])
        raise NotFound(
            f"No {label} expiry on {rule.isoformat()} for {item.name} on Delta Exchange. Expiries: {listed}."
        )

    def chain(self, name: str, expiry: str | date | None = None) -> Chain:
        item = self.underlying(name)
        info = self.pick_expiry(item, "OPT", expiry)
        rows: dict[Decimal, ChainRow] = {}
        for product in self._of(name):
            if (
                product.instrument_type not in OPTION_TYPES
                or product.expiry != info.expiry
                or product.strike is None
            ):
                continue
            row = rows.setdefault(product.strike, ChainRow(product.strike, None, None))
            if product.instrument_type == "CE":
                row.ce = product.instrument()
            else:
                row.pe = product.instrument()
        ordered = [rows[s] for s in sorted(rows)]
        gaps = Counter(b.strike - a.strike for a, b in zip(ordered, ordered[1:], strict=False))
        steps = sorted(gaps.items(), key=lambda t: (-t[1], t[0]))
        perpetual = self._perpetual(self._of(name))
        return Chain(
            day=self.today,
            underlying=item.name,
            segment=SEGMENT,
            exchange=EXCHANGE,
            expiry=info,
            brokers=("delta",),
            rows=ordered,
            strike_step=steps[0][0] if steps else None,
            strike_steps=steps,
            future=perpetual.instrument() if perpetual else None,
        )

    def futures(self, name: str) -> list[Instrument]:
        products = [p for p in self._of(name) if p.instrument_type == "FUT"]
        if not products:
            raise NotFound(f"{_name(name)} has no futures on Delta Exchange.")
        products.sort(key=lambda p: (0 if p.perpetual else 1, p.expiry or date.min))
        return [p.instrument() for p in products]

    def resolve(
        self,
        name: str,
        instrument_type: str,
        expiry: str | date | None = "nearest",
        strike: str | None = None,
    ) -> Instrument:
        kind = (instrument_type or "").strip().upper()
        if kind not in ("CE", "PE", "FUT"):
            raise Invalid("type", "Use CE, PE or FUT.")
        item = self.underlying(name)
        if kind == "FUT":
            if strike not in (None, ""):
                raise Invalid("strike", "Futures don't have a strike.")
            if expiry in (None, "", "nearest") or "FUT" not in item.expiries:
                return self.futures(name)[0]
            info = self.pick_expiry(item, "FUT", expiry)
            return next(
                p.instrument()
                for p in self._of(name)
                if p.instrument_type == "FUT" and p.expiry == info.expiry
            )
        if strike in (None, ""):
            raise Invalid("strike", "Options need a strike.")
        price = parse_strike(strike)
        info = self.pick_expiry(item, "OPT", expiry)
        strikes = sorted(
            {
                p.strike
                for p in self._of(name)
                if p.instrument_type == kind and p.expiry == info.expiry and p.strike
            }
        )
        for product in self._of(name):
            if product.instrument_type == kind and product.expiry == info.expiry and product.strike == price:
                return product.instrument()
        message = f"No {item.name} {price.normalize():f} {kind} expiring {info.expiry.isoformat()} on Delta Exchange."
        if strikes:
            i = bisect_left(strikes, price)
            near = strikes[max(0, i - 2) : i + 2]
            message += (
                f" {len(strikes)} strikes from {strikes[0].normalize():f} to {strikes[-1].normalize():f};"
                f" closest: {', '.join(f'{s.normalize():f}' for s in near)}."
            )
        raise NotFound(message)
