from __future__ import annotations

from typing import Any

from fastapi import Request
from fastapi.concurrency import run_in_threadpool
from sqlalchemy.ext.asyncio import AsyncSession

from brokers.shared.base import BrokerError

from ...database import strategies as queries
from ...exceptions.errors import FieldErrors
from ...models import Strategy, StrategyAccount
from ...schemas.strategies import AccountIn, StrategyIn
from ..accounts.accounts_clients import broker_client
from ..accounts.static_ips import account_route
from .code_check import check_in_thread
from .spec import (
    account_error,
    asked_levels_check,
    clean_accounts,
    clean_class_name,
    clean_description,
    clean_execution,
    clean_name,
    clean_params,
    code_error,
    leverage_over,
    link_leverage_errors,
    merge_execution,
    merge_params,
    new_params,
    normal_execution,
    perpetual_symbol,
    product_error,
    with_levels_check,
)
from .strategies_read import _broker_accounts, _links, paper_account_id


async def _validate(
    db: AsyncSession, body: StrategyIn, strategy: Strategy | None, request: Request
) -> tuple[dict[str, Any], list[AccountIn] | None]:
    errors: dict[str, str] = {}
    values: dict[str, Any] = {}
    if strategy is None or body.name is not None:
        values["name"] = clean_name(body.name, errors)
        if "name" not in errors:
            other = await queries.strategy_id_by_name(db, values["name"])
            if other is not None and (strategy is None or other != strategy.id):
                errors["name"] = "You already have a strategy with this name."
    if strategy is None or body.description is not None:
        values["description"] = clean_description(body.description, errors)
    if strategy is None or body.autorun is not None:
        values["autorun"] = body.autorun is not False
    if strategy is None or "class_name" in body.model_fields_set:
        values["class_name"] = clean_class_name(body.class_name, errors)
    code = body.code if strategy is None or body.code is not None else strategy.code
    problem = await run_in_threadpool(code_error, code) if code else code_error(code)
    if strategy is None or body.code is not None:
        if problem:
            errors["code"] = problem
        values["code"] = code or ""
    class_name = (
        values["class_name"] if "class_name" in values else (strategy.class_name if strategy else None)
    )
    detected = (await check_in_thread(code, class_name)).detected if code and not problem else {}
    multi = bool(detected.get("multi"))
    if strategy is None:
        values["params"] = clean_params(new_params(body.params, detected), errors, multi)
    elif body.params is not None or (body.code is not None and multi):
        values["params"] = clean_params(merge_params(strategy.params or {}, body.params), errors, multi)
    if strategy is None or body.execution is not None:
        stored = strategy.execution if strategy is not None else {}
        values["execution"] = clean_execution(merge_execution(stored or {}, body.execution), errors)
    if strategy is None or body.params is not None or body.execution is not None:
        _settle_levels_check(body, strategy, values)
    accounts = None
    if strategy is None and body.accounts is None:
        paper = await paper_account_id(db)
        if paper is not None:
            body.accounts = [AccountIn(account_id=paper)]
    if strategy is None or body.accounts is not None:
        known = set(await queries.broker_account_ids(db))
        accounts = clean_accounts(body.accounts or [], known, errors)
    if strategy is None or any(x is not None for x in (body.params, body.execution, body.accounts)):
        await _check_exchange(db, strategy, values, accounts, errors)
    if accounts and not errors:
        await _check_link_leverage(request, db, strategy, values, accounts, errors)
    if errors:
        raise FieldErrors(errors)
    return values, accounts


def _settle_levels_check(body: StrategyIn, strategy: Strategy | None, values: dict[str, Any]) -> None:
    stored_params = (strategy.params if strategy is not None else None) or {}
    stored_execution = (strategy.execution if strategy is not None else None) or {}
    params = values.get("params", stored_params)
    execution = values.get("execution") or normal_execution(stored_execution)
    choice = asked_levels_check(body, params, execution)
    params, execution = with_levels_check(params, execution, choice)
    if "params" in values or params != stored_params:
        values["params"] = params
    if "execution" in values or execution != stored_execution:
        values["execution"] = execution


async def _check_exchange(
    db: AsyncSession,
    strategy: Strategy | None,
    values: dict[str, Any],
    accounts: list[AccountIn] | None,
    errors: dict[str, str],
) -> None:
    if "params.symbol" in errors or "params.segment" in errors:
        return
    params = values["params"] if "params" in values else (strategy.params if strategy else {}) or {}
    if "execution.product" not in errors:
        execution = values["execution"] if "execution" in values else normal_execution(strategy.execution)
        problem = product_error(params, execution)
        if problem:
            errors["execution.product"] = problem
    if "accounts" in errors:
        return
    if accounts is not None:
        wanted = [item.account_id for item in accounts]
    elif strategy is not None:
        wanted = [link.account_id for link in (await _links(db, [strategy.id]))[strategy.id]]
    else:
        wanted = []
    brokers = await _broker_accounts(db)
    problem = account_error(params, [(brokers[i].label, brokers[i].broker) for i in wanted if i in brokers])
    if problem:
        errors["accounts"] = problem


async def _check_link_leverage(
    request: Request,
    db: AsyncSession,
    strategy: Strategy | None,
    values: dict[str, Any],
    accounts: list[AccountIn],
    errors: dict[str, str],
) -> None:
    if all(item.leverage is None for item in accounts):
        return
    params = values["params"] if "params" in values else (strategy.params if strategy else {}) or {}
    brokers = await _broker_accounts(db)
    errors.update(link_leverage_errors(params, accounts, {i: a.broker for i, a in brokers.items()}))
    if errors:
        return
    symbol = perpetual_symbol(params)
    first = next(item for item in accounts if item.leverage is not None)
    account = brokers[first.account_id]
    try:
        client = broker_client(request, account.broker, await account_route(request, db, account))
        limits = await client.leverage_limits(symbol)
    except BrokerError as exc:
        index = accounts.index(first)
        errors[f"accounts.{index}.leverage"] = (
            f"Couldn't read {symbol}'s maximum leverage from Delta: {exc.message}"
        )
        return
    for index, item in enumerate(accounts):
        problem = leverage_over(item.leverage, limits.maximum, symbol)
        if problem:
            errors[f"accounts.{index}.leverage"] = problem


def _same_accounts(stored: list[StrategyAccount], wanted: list[AccountIn]) -> bool:
    return [(a.account_id, a.multiplier, a.leverage, a.enabled) for a in stored] == [
        (a.account_id, a.multiplier, a.leverage, a.enabled) for a in wanted
    ]


async def _save_accounts(db: AsyncSession, strategy_id: int, accounts: list[AccountIn]) -> None:
    await queries.delete_links(db, strategy_id)
    await db.flush()
    for position, item in enumerate(accounts):
        queries.add_link(
            db,
            StrategyAccount(
                strategy_id=strategy_id,
                account_id=item.account_id,
                multiplier=item.multiplier,
                leverage=item.leverage,
                enabled=item.enabled,
                position=position,
            ),
        )
