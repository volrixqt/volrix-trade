from __future__ import annotations

import traceback
from concurrent.futures import Future
from datetime import date
from typing import Any

from strategy.runner.constants import SQUAREOFF_REMARK
from strategy.runner.errors import StartFailed, StopRequested
from strategy.runner.times import snapshot_day

LEG_WAIT = 3.0
SYNC_WAIT = 30.0


class LegSyncMixin:
    def call_legs_at_start(self, op: str, **fields: Any) -> dict[str, Any]:
        waiting = False
        while True:
            if self.stop_requested:
                raise StopRequested
            try:
                return self.legs.call(op, **fields)
            except self.sdk.LegUnavailable as exc:
                if not waiting:
                    waiting = True
                    self.events.log(f"Waiting for the leg handler: {exc}", "warning")
                    self.set_state("starting", "Waiting for the leg handler")
            except self.sdk.LegError as exc:
                raise StartFailed(f"The leg handler refused {op}: {exc}") from None
            deadline = self.monotonic() + LEG_WAIT
            while self.monotonic() < deadline and not self.stop_requested:
                self.sleep(0.1)

    def sync_snapshots(
        self, label: str, sync: Future | None = None, refresh: bool = False
    ) -> list[dict[str, Any]] | None:
        try:
            try:
                reply = sync.result(SYNC_WAIT) if sync is not None else None
            except TimeoutError:
                sync.cancel()
                reply = None
            if reply is None or refresh:
                reply = self.legs.call("sync", strategy_id=self.strategy_id)
        except self.sdk.LegUnavailable as exc:
            self.events.log(f"Skipped {label}: {exc}. No decisions on stale leg state.", "error")
            return None
        except self.sdk.LegError as exc:
            self.events.log(f"Skipped {label}: the leg handler refused sync ({exc}).", "error")
            return None
        snapshots = reply.get("legs") or []
        try:
            self.strategy._sync_legs(snapshots)
        except Exception:
            self.events.log(
                f"Skipped {label}: updating the legs failed:\n{traceback.format_exc()}",
                "error",
                keep_tail=True,
            )
            return None
        return snapshots

    def archive_earlier(self, snapshots: list[dict[str, Any]], day: date) -> None:
        uids = []
        for snapshot in snapshots:
            closed_on = snapshot_day(snapshot)
            if snapshot.get("final") and snapshot.get("uid") and closed_on is not None and closed_on < day:
                uids.append(snapshot["uid"])
        if not uids:
            return
        try:
            self.legs.call("archive", strategy_id=self.strategy_id, uids=uids)
        except (self.sdk.LegUnavailable, self.sdk.LegError) as exc:
            self.events.log(f"Couldn't archive the closed legs of earlier days: {exc}", "warning")
            return
        self.events.log(f"Archived {len(uids)} closed leg(s) from earlier days.")

    def squareoff_rest(self) -> None:
        try:
            reply = self.legs.call(
                "squareoff", strategy_id=self.strategy_id, remark=SQUAREOFF_REMARK, reason="squareoff"
            )
        except (self.sdk.LegUnavailable, self.sdk.LegError) as exc:
            self.events.log(f"The leg handler couldn't square off this strategy's legs: {exc}", "error")
            return
        count = len(reply.get("legs") or [])
        self.events.log(f"The leg handler squared off this strategy's legs ({count} were open or waiting).")
