from __future__ import annotations

import argparse
import asyncio
import json
import sys

from ...database import domain as queries
from ...database.session import SessionLocal, engine, utcnow
from ...database.updates import load_setting
from ...models import OWNER_ID, Setting
from ..access.auth import SETUP_CODE_KEY, new_setup_code, normal_setup_code
from ..access.security import hash_token
from .address import KEY, clean, stored
from .domain import change


async def run(public: bool, domain: str | None = None) -> list[str]:
    lines: list[str] = []
    async with SessionLocal() as db:
        if not public:
            domain = None
        elif domain is None:
            domain = stored(await load_setting(db, KEY))
        await change(db, domain)
        await queries.delete_setting(db, SETUP_CODE_KEY)
        if public:
            if domain is not None:
                lines.append(f"DOMAIN={domain}")
            owner = await queries.user_exists(db, OWNER_ID)
            if not owner:
                code = new_setup_code()
                value = {"hash": hash_token(normal_setup_code(code)), "created_at": utcnow().isoformat()}
                queries.add_setting(db, Setting(key=SETUP_CODE_KEY, value=json.dumps(value), updated_at=utcnow()))
                lines.append(f"SETUP_CODE={code}")
        await db.commit()
    await engine.dispose()
    return lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m backend.services.domain.install",
        description=(
            "Choose where Volrix Trade answers: publicly at this server's address and your own domain, "
            "or only on this machine."
        ),
    )
    where = parser.add_mutually_exclusive_group(required=True)
    where.add_argument(
        "--public", action="store_true", help="serve the app at this server's address, keeping any linked domain"
    )
    where.add_argument("--domain", help="serve the app publicly and at this domain or subdomain over HTTPS")
    where.add_argument("--local", action="store_true", help="serve the app only on this machine")
    args = parser.parse_args(argv)
    domain = None
    if args.domain is not None:
        try:
            domain = clean(args.domain)
        except ValueError as exc:
            print(exc, file=sys.stderr)
            return 2
    for line in asyncio.run(run(not args.local, domain)):
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
