from __future__ import annotations

import contextvars

current_context = contextvars.ContextVar("current_context", default="data")
indicator_requirements = contextvars.ContextVar("indicator_requirements", default=None)

DIRECT_PREFIX = "order-"
DEFAULT_ORDER = {"type": "MARKET", "buffer": 0, "buffer_type": "%"}
PREMIUM_PICKS = {"premium near": "near", "premium above": ">", "premium below": "<"}
DELTA_PICKS = {"delta near": "near", "delta above": ">", "delta below": "<"}
ORDER_ARGS = ("price", "remark", "tag", "candle", "tf", "multiplier")
MCX_ORDER_ARGS = ("multiplier", "price", "remark", "tag", "candle", "tf")
QUARTERLY_RESULTS = "Quarterly results are for Stock F&O strategies."
