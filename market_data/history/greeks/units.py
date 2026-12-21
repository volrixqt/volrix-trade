from __future__ import annotations

import re
from datetime import date, timedelta

INPUT_NAME = re.compile(r"greeks-in-[A-Za-z0-9]+\.parquet")


class UnitFailed(Exception):
    pass


def unit_days(start: date, end: date) -> list[date]:
    return [start + timedelta(days=n) for n in range((end - start).days + 1)]
