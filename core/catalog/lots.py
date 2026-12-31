from __future__ import annotations

MCX = "MCX_FO"
# Commodities quoted in a different unit from their lot: (exchange lot, rupees per lot for a 1 point move).
# GOLD is a 1 kg lot quoted per 10 g, so 1 point is 100 rupees. Every other contract is worth its lot size.
MCX_LOTS: dict[str, tuple[int, int]] = {
    "ALUMINI": (1, 1000),
    "ALUMINIUM": (5, 5000),
    "COTTONOIL": (5, 500),
    "GOLD": (1, 100),
    "GOLDGUINEA": (8, 1),
    "GOLDM": (100, 10),
    "GOLDTEN": (10, 1),
    "KAPAS": (4, 200),
    "LEAD": (5, 5000),
    "LEADMINI": (1, 1000),
    "SILVER100": (100, 10),
    "SUNOIL": (5, 500),
    "ZINC": (5, 5000),
    "ZINCMINI": (1, 1000),
}


def lot_value(segment: str, name: str | None, lot_size: int) -> int:
    """Rupees one lot gains or loses for a 1 point move. Broker order quantities use the lot size, not this."""
    known = MCX_LOTS.get((name or "").strip().upper()) if segment == MCX else None
    if known is None:
        return lot_size
    lot, value = known
    return max(lot_size * value // lot, 1)


def display_root(display: str | None) -> str:
    return (display or "").partition(" ")[0].upper()


def saved_lot_value(instrument: str, display: str | None, lot_size: int | float) -> int | float:
    """The lot value of a leg saved by a version that used the exchange lot size; anything else is unchanged."""
    known = MCX_LOTS.get(display_root(display)) if instrument.startswith(f"{MCX}:") else None
    return known[1] if known is not None and lot_size == known[0] else lot_size
