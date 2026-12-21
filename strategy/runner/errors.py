from __future__ import annotations


class StartFailed(Exception):
    def __init__(self, reason: str, details: str = "") -> None:
        super().__init__(reason)
        self.reason = reason
        self.details = details


class StopRequested(Exception):
    pass
