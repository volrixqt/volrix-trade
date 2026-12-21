from __future__ import annotations

import contextvars
import copy
import hashlib
from functools import lru_cache
from typing import Any

from fastapi.concurrency import run_in_threadpool

from core.strategies import strategy_code
from core.strategies.strategy_code import MAX_CODE_BYTES, CodeCheck
from core.strategies.strategy_outline import outline

from .spec import TOO_DEEP

TOO_LARGE = "The code is larger than 400 kB."
NO_OUTLINE: dict[str, Any] = {"class_name": None, "inputs": [], "legs": [], "init": False}


CACHE_MAXSIZE = 128
_PENDING_CODE: contextvars.ContextVar[str] = contextvars.ContextVar("code_check_code")


class _UncachedResult(Exception):
    def __init__(self, result: CodeCheck):
        super().__init__()
        self.result = result


@lru_cache(maxsize=CACHE_MAXSIZE)
def _check_cached(digest: str, class_name: str | None, checker: Any) -> CodeCheck:
    result = checker(_PENDING_CODE.get(), class_name)
    if not result.ok or TOO_DEEP in result.errors:
        raise _UncachedResult(result)
    return result


def _copy_check(found: CodeCheck) -> CodeCheck:
    return CodeCheck(
        ok=found.ok,
        class_name=found.class_name,
        classes=list(found.classes),
        errors=list(found.errors),
        warnings=list(found.warnings),
        detected=copy.deepcopy(found.detected),
    )


def check(code: str, class_name: str | None = None) -> CodeCheck:
    if code and len(code) > MAX_CODE_BYTES:
        return CodeCheck(ok=False, errors=[TOO_LARGE])
    digest = hashlib.sha256(code.encode("utf-8", errors="surrogatepass")).hexdigest()
    token = _PENDING_CODE.set(code)
    try:
        found = _check_cached(digest, class_name, strategy_code.check)
    except _UncachedResult as exc:
        found = exc.result
    except (RecursionError, MemoryError):
        return CodeCheck(ok=False, errors=[TOO_DEEP])
    finally:
        _PENDING_CODE.reset(token)
    return _copy_check(found)


def report(code: str, class_name: str | None = None) -> dict[str, Any]:
    result = check(code, class_name)
    try:
        shape = outline(code, class_name) if result.class_name else dict(NO_OUTLINE)
    except (RecursionError, MemoryError):
        shape = dict(NO_OUTLINE)
    return {**result.to_dict(), "outline": shape}


async def check_in_thread(code: str, class_name: str | None = None) -> CodeCheck:
    return await run_in_threadpool(check, code, class_name)


async def report_in_thread(code: str, class_name: str | None = None) -> dict[str, Any]:
    return await run_in_threadpool(report, code, class_name)
