from __future__ import annotations

import argparse
import sys
from pathlib import Path

from ...config.settings import settings
from ...database.strategies_code_report import stored
from .code_check import check


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m backend.services.strategies.code_report",
        description="List stored strategies that the strategy code check refuses (read-only).",
    )
    parser.add_argument("--database", type=Path, default=settings.database_path)
    args = parser.parse_args(argv)
    refused = 0
    for strategy_id, name, code, class_name, desired in stored(args.database):
        result = check(code, class_name)
        if result.ok:
            continue
        refused += 1
        print(f"Strategy {strategy_id} ({name}, {desired or 'stopped'}):")
        for error in result.errors:
            print(f"  {error}")
    print(f"{refused} stored strategy(ies) would be refused.", file=sys.stderr)
    return 1 if refused else 0


if __name__ == "__main__":
    raise SystemExit(main())
