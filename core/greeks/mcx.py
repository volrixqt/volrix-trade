from __future__ import annotations

import math

import llvmlite.binding as llvm
import numpy as np
from numba import njit, types
from numba.extending import get_cython_function_address

from .values import Greeks

ERF_SYMBOL = "volrix_scipy_erf"
SQRT_TWO = math.sqrt(2.0)
SQRT_TWO_PI = math.sqrt(2.0 * math.pi)
LOW = 1e-6
HIGH = 5.0
EXPANSIONS = 8
STEPS = 80
SLACK = 1e-9

llvm.add_symbol(ERF_SYMBOL, get_cython_function_address("scipy.special.cython_special", "__pyx_fuse_1erf"))
_erf = types.ExternalFunction(ERF_SYMBOL, types.float64(types.float64, types.intc))


def _compile(function):
    try:
        return njit(cache=True, nogil=True)(function)
    except RuntimeError:
        return njit(cache=False, nogil=True)(function)


@_compile
def _cdf(value):
    return 0.5 * (1.0 + _erf(value / SQRT_TWO, 0))


@_compile
def _pdf(value):
    return math.exp(-0.5 * value * value) / SQRT_TWO_PI


@_compile
def _price(call, forward, strike, tte, sigma):
    if not (forward > 0 and strike > 0 and tte > 0 and sigma > 0):
        return math.nan
    root = math.sqrt(tte)
    d1 = (math.log(forward / strike) + 0.5 * (sigma * sigma) * tte) / (sigma * root)
    d2 = d1 - sigma * root
    if call:
        return forward * _cdf(d1) - strike * _cdf(d2)
    return strike * _cdf(-d2) - forward * _cdf(-d1)


@_compile
def _volatility(call, price, forward, strike, tte):
    if not (price > 0 and forward > 0 and strike > 0 and tte > 0 and math.isfinite(price)):
        return math.nan
    if price >= (forward if call else strike):
        return math.nan
    intrinsic = forward - strike if call else strike - forward
    if intrinsic < 0:
        intrinsic = 0.0
    if not price >= intrinsic - SLACK:
        return math.nan
    low, high = LOW, HIGH
    top = _price(call, forward, strike, tte, high)
    for _ in range(EXPANSIONS):
        if not top < price:
            break
        high *= 2.0
        top = _price(call, forward, strike, tte, high)
    if not (math.isfinite(top) and top >= price):
        return math.nan
    for _ in range(STEPS):
        mid = (low + high) / 2.0
        if mid == low or mid == high:
            break
        if _price(call, forward, strike, tte, mid) < price:
            low = mid
        else:
            high = mid
    return (low + high) / 2.0


@_compile
def _solve(price, forward, strike, tte, flag, iv, delta, gamma, theta, vega):
    for at in range(price.size):
        call = flag[at] > 0
        f, k, t = forward[at], strike[at], tte[at]
        sigma = _volatility(call, price[at], f, k, t)
        iv[at] = sigma
        if not (f > 0 and k > 0 and t > 0 and sigma > 0 and math.isfinite(sigma)):
            delta[at] = gamma[at] = theta[at] = vega[at] = math.nan
            continue
        root = math.sqrt(t)
        d1 = (math.log(f / k) + 0.5 * (sigma * sigma) * t) / (sigma * root)
        density = _pdf(d1)
        cumulative = _cdf(d1)
        delta[at] = cumulative if call else cumulative - 1.0
        gamma[at] = density / (f * sigma * root)
        vega[at] = f * density * root / 100.0
        theta[at] = -(f * density * sigma) / (2.0 * root) / 365.0


def calculate(price, forward, strike, t, flag) -> Greeks:
    price, forward, strike, t, flag = (
        np.ascontiguousarray(v, dtype=np.float64) for v in (price, forward, strike, t, flag)
    )
    out = Greeks.empty(price.size)
    if price.size:
        _solve(price, forward, strike, t, flag, out.iv, out.delta, out.gamma, out.theta, out.vega)
    return out


def warm_up() -> None:
    calculate([100.0, 95.0], [5005.0, 5005.0], [5000.0, 5000.0], [0.0372, 0.0372], [1.0, -1.0])
