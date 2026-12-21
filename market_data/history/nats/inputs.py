from __future__ import annotations

import asyncio
import logging
import time

from core.marketdata.plan_inputs import PlanInputs
from core.marketdata.settings import MarketDataSettings
from core.messaging.messaging import HISTORY_INPUTS, decode, encode
from core.scheduling.market_calendar import Calendar

from ..config.store import INPUTS_RETRY, INPUTS_TIMEOUT

log = logging.getLogger("volrix.history")


class InputsUnavailable(Exception):
    pass


class InputsMixin:
    async def fetch_inputs(self, patience: float = 0.0) -> PlanInputs:
        deadline = time.monotonic() + patience
        while True:
            try:
                reply = await self.nc.request(HISTORY_INPUTS, encode({}), timeout=INPUTS_TIMEOUT)
                data = decode(reply.data)
                break
            except Exception as exc:
                if time.monotonic() + INPUTS_RETRY > deadline:
                    raise InputsUnavailable(
                        f"The backend didn't send the plan inputs ({type(exc).__name__})."
                    ) from None
                log.info("Waiting for the backend's plan inputs (%s)", type(exc).__name__)
                await asyncio.sleep(INPUTS_RETRY)
        if not data.get("ok"):
            raise InputsUnavailable(data.get("error") or "The backend couldn't read the plan inputs.")
        try:
            inputs = PlanInputs.from_dict(data)
        except (KeyError, TypeError, ValueError) as exc:
            raise InputsUnavailable(f"The plan inputs were malformed ({type(exc).__name__}).") from None
        self.inputs = inputs
        self.inputs_stale = False
        return inputs

    async def settings(self) -> MarketDataSettings:
        if self.inputs is None or self.inputs_stale:
            try:
                await self.fetch_inputs()
            except InputsUnavailable as exc:
                log.warning("%s", exc)
        return self.inputs.settings if self.inputs is not None else MarketDataSettings()

    def settings_changed(self) -> None:
        self.inputs_stale = True

    def calendar_of(self, inputs: PlanInputs) -> Calendar:
        if inputs.calendar:
            try:
                return Calendar.from_snapshot(inputs.calendar)
            except (KeyError, TypeError, ValueError):
                log.warning("Ignored a malformed calendar in the plan inputs")
        return self.calendar()
