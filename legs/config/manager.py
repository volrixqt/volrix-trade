from core.trading import protection

REPLY_TTL_MS = 10 * 60 * 1000
TRAIL_EVENT_MS = 1000
CANCEL_RETRY_MS = 15_000
CANCEL_SENDS = 8
FORGET_AFTER_MS = 24 * 3600 * 1000
FORGET_EVERY_MS = 60 * 1000
ALERT_COOLDOWN = 24 * 3600
CATEGORY = "strategies"
DEFAULT_EXIT_REMARK = "square off req"
WAIT_CANCELLED = "Wait cancelled"
STALE_MS = 60_000
QUOTE_FRESH_MS = 15_000
STOP_CANCEL_WARN_MS = 10_000
STOP_CANCEL_STUCK_MS = 30_000
STOP_CONFIRM_MS = 5_000
MAX_STOP_CHANGES = 20
STOP_MODIFY_MS = 1000
ENGINE_SILENT_MS = 15_000
STOP_MARKET_CHASE = 10.0
CHASE_GAP_MS = 1000
ACCOUNT_STOPS = ("stop_account", "squareoff_account")
CHASE_EVERY_MS = int(protection.CHASE_EVERY * 1000)
STOP_MARKET_REFUSED = ("BSE_EQ", "BSE_FO")
PENDING_NOTE_MS = 500
DIRECT_PREFIX = "order-"
NO_PRICE_MS = 30_000
ORPHAN_EVERY_MS = 5 * 60_000
NO_PRICE_CHECK_MS = 1000
ADD_MANY_MAX = 50
LIMIT_CONFIRM_MS = 1000
LIMIT_PRICE_WAIT_MS = 10_000
LIMIT_MAX_SPREAD = 0.2
LIMIT_HEDGE_WARN_MS = 30_000
LIMIT_CANCEL_WAIT_MS = 3000
CALENDAR_WAIT_MS = 2 * 60_000
CLOSE_WAIT_MS = 2 * 60_000
NEW_LEG_OPS = ("add", "add_many", "reenter")
DROP_REASONS = {
    "exit": "the leg was exited before it was due",
    "flat": "the account was marked flat by hand",
    "manual": "replaced by an order sent by hand",
    "kill": "the account was stopped",
}
CLOSE_CARRY_MS = 90_000
LEVELS_CLOSE_MS = 2 * 60_000
HEDGE_WAIT_MS = 2_000
HEDGE_NOT_FILLED = "Not sent: its hedge wasn't filled."
HEDGE_ENDED = "rejected, cancelled or already exited"
