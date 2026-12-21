WT, AP, NP, DONE = "WT", "AP", "NP", "DONE"
OPEN_STATES = (AP, NP)
EXIT_REASONS = (
    "sl",
    "target",
    "strategy",
    "manual",
    "squareoff",
    "expiry",
    "session",
    "rejected",
    "cancelled",
)
CALLER_REASONS = ("strategy", "manual", "squareoff", "expiry", "session")
SAFETY_REASONS = ("expiry", "session")
SCHEDULED = "SCHEDULED"
STOP = "stop"
EXIT_SIDE = ("exit", STOP)
USD_SEGMENTS = ("DELTA_FO", "DELTA_INDEX")
CURRENCIES = ("INR", "USD")
CURRENCY_SIGNS = {"INR": "₹", "USD": "$"}
AMOUNT_DIGITS = {"INR": 2, "USD": 4}
