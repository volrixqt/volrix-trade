from __future__ import annotations


def variables_key(strategy_id: int | str) -> str:
    return f"strategy:vars:{strategy_id}"


def continue_key(strategy_id: int | str) -> str:
    return f"strategy:continue:{strategy_id}"
