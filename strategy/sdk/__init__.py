from strategy.sdk.legs.client import FakeLegClient, LegClient, LegError, LegUnavailable

__all__ = [
    "FakeLegClient",
    "LegClient",
    "LegError",
    "LegHandler",
    "LegUnavailable",
    "MultiStrategy",
    "Strategy",
]


def __getattr__(name):
    if name == "Strategy":
        from strategy.sdk.base.strategy import Strategy

        return Strategy
    if name == "MultiStrategy":
        from strategy.sdk.base.multi import MultiStrategy

        return MultiStrategy
    if name == "LegHandler":
        from strategy.sdk.legs.leg import LegHandler

        return LegHandler
    raise AttributeError(f"module 'strategy.sdk' has no attribute {name!r}")
