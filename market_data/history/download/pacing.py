from __future__ import annotations

import asyncio
from collections.abc import Callable

from brokers.shared.quotes import Pacer


class Gate:
    def __init__(self, pacer: Pacer) -> None:
        self.pacer = pacer
        self.urgent = 0
        self.clear = asyncio.Event()
        self.clear.set()

    async def acquire(self, urgent: bool) -> None:
        if not urgent:
            while self.urgent:
                await self.clear.wait()
            await self.pacer.acquire()
            return
        self.urgent += 1
        self.clear.clear()
        try:
            await self.pacer.acquire()
        finally:
            self.urgent -= 1
            if not self.urgent:
                self.clear.set()


class Lane:
    def __init__(self, gate: Gate, urgent: bool) -> None:
        self.gate = gate
        self.urgent = urgent
        self.calls = 0

    async def acquire(self) -> None:
        await self.gate.acquire(self.urgent)
        self.calls += 1


class SharedPacers:
    def __init__(self, make: Callable[[str], Pacer]) -> None:
        self.make = make
        self.gates: dict[tuple[str, int], Gate] = {}

    def gate(self, broker: str, account_id: int) -> Gate:
        found = self.gates.get((broker, account_id))
        if found is None:
            found = self.gates[(broker, account_id)] = Gate(self.make(broker))
        return found

    def lane(self, broker: str, account_id: int, urgent: bool = False) -> Lane:
        return Lane(self.gate(broker, account_id), urgent)

    def normal(self, broker: str, account_id: int = 0) -> Lane:
        return self.lane(broker, account_id)

    def first(self, broker: str, account_id: int = 0) -> Lane:
        return self.lane(broker, account_id, urgent=True)
