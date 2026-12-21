from __future__ import annotations

import argparse
import asyncio
import gzip
import importlib
import json
import logging
import os

import nats

from brokers.shared.capabilities import INDEX_CODES
from core.catalog.instrument_catalog import Catalog
from core.catalog.instruments import current_dir
from core.marketdata import plan as plans
from core.marketdata.plan import StreamPlan
from core.marketdata.ticks import TickBatch
from core.messaging.messaging import STREAM_PLAN, encode, nats_url
from core.security import credentials

from ..connectors import CONNECTORS, Connector, ConnectorOptions, Subscription
from ..nats.access import NatsAccess

log = logging.getLogger("volrix.stream.probe")


class Collector:
    def __init__(self, out, show: int) -> None:
        self.out = out
        self.show = show
        self.ticks = 0
        self.keys: dict[str, int] = {}
        self.fields: dict[str, int] = {}

    def put(self, batch: TickBatch) -> bool:
        for tick in batch.ticks:
            data = tick.to_dict()
            self.ticks += 1
            self.keys[tick.key] = self.keys.get(tick.key, 0) + 1
            for name, value in data.items():
                if value is not None:
                    self.fields[name] = self.fields.get(name, 0) + 1
            if self.out is not None:
                self.out.write(json.dumps(data, separators=(",", ":")) + "\n")
            if self.keys[tick.key] <= self.show:
                print(json.dumps(data, separators=(",", ":")), flush=True)
        return True


def connector_class(broker: str):
    if broker in CONNECTORS:
        return CONNECTORS[broker]
    try:
        module = importlib.import_module(f"market_data.stream.connectors.{broker}")
    except ModuleNotFoundError:
        return None
    for value in vars(module).values():
        if isinstance(value, type) and issubclass(value, Connector) and value.broker == broker:
            return value
    return None


def subscriptions(catalog: Catalog, broker: str, keys: list[str]) -> tuple[list[Subscription], list[str]]:
    found = catalog.get_many(keys)
    out, missing = [], []
    for key in keys:
        instrument = found.get(key)
        mapped = instrument.brokers.get(broker) if instrument else None
        code = INDEX_CODES.get(broker, {}).get(key)
        if mapped is not None:
            out.append(
                Subscription(
                    key,
                    str(mapped.token),
                    str(mapped.exchange),
                    str(mapped.symbol),
                    int(mapped.lot_size or 0),
                )
            )
        elif instrument is not None and code is not None:
            out.append(Subscription(key, str(code[2]), code[0], instrument.display_name or instrument.symbol))
        else:
            missing.append(key)
    return out, missing


async def plan_keys(nc, primaries: set[int]) -> list[str]:
    reply = await nc.request(STREAM_PLAN, encode({"quotes": True}), timeout=90)
    data = plans.unpack(reply.data)
    if not data.get("ok"):
        raise SystemExit(data.get("error") or "The backend couldn't build the stream plan.")
    return [item.key for item in StreamPlan.from_payload(data).instruments if item.primary in primaries]


async def run(args) -> int:
    nc = await nats.connect(
        nats_url(), name="stream-probe", connect_timeout=5, **credentials.nats_options()
    )
    access = NatsAccess(nc)
    try:
        account = await access(args.account)
        factory = connector_class(account.broker)
        if factory is None:
            print(f"No stream connector for {account.broker}.")
            return 2
        if factory.exclusive_socket and not args.force:
            print(
                f"{account.broker} allows one market-data connection per account, so probing it "
                "disconnects the stream service. Stop the stream first, or pass --force."
            )
            return 2
        folder = current_dir(os.environ.get("DATA_DIR", "data"))
        if folder is None:
            print("Instrument lists haven't been downloaded yet.")
            return 2
        if args.keys.lower().startswith("plan:"):
            primaries = {int(part) for part in args.keys[5:].split(",") if part.strip()}
            keys = await plan_keys(nc, primaries)
            print(f"{len(keys)} instrument(s) of account(s) {sorted(primaries)} in the stream plan")
        else:
            keys = [k.strip().upper() for k in args.keys.split(",") if k.strip()]
        items, missing = subscriptions(Catalog.open(folder), account.broker, keys)
        if missing:
            print(f"Not listed at {account.broker}: {', '.join(missing)}")
        if not items:
            return 2
        out = gzip.open(args.out, "wt") if args.out else None
        collector = Collector(out, args.show)
        connector = factory(
            args.account, 1, access, collector, ConnectorOptions(open_interest=not args.no_oi)
        )
        await connector.subscribe(items)
        await connector.start()
        try:
            await asyncio.sleep(args.seconds)
        finally:
            health = connector.health()
            await connector.stop()
            if out is not None:
                out.close()
        silent = [key for key in keys if key not in collector.keys and key not in missing]
        print(
            json.dumps(
                {
                    "broker": account.broker,
                    "state": health.state,
                    "error": health.error,
                    "reconnects": health.reconnects,
                    "subscribed": len(items),
                    "ticks": collector.ticks,
                    "instruments_with_ticks": len(collector.keys),
                    "without_ticks": silent[:20],
                    "fields_seen": collector.fields,
                },
                indent=1,
            )
        )
        return 0 if collector.ticks else 1
    finally:
        await nc.close()


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m market_data.stream.tools.probe")
    parser.add_argument("account", type=int)
    parser.add_argument("keys")
    parser.add_argument("--seconds", type=float, default=20)
    parser.add_argument("--show", type=int, default=2)
    parser.add_argument("--out")
    parser.add_argument("--no-oi", action="store_true")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    raise SystemExit(asyncio.run(run(args)))


if __name__ == "__main__":
    main()
