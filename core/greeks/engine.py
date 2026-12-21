from __future__ import annotations

import sys

import numpy as np

from .values import Greeks
from .vendor.py_vollib_vectorized._iv_models import implied_volatility_from_a_transformed_rational_guess
from .vendor.py_vollib_vectorized._numerical_greeks import (
    numerical_delta_black,
    numerical_gamma_black_scholes,
    numerical_theta_black,
    numerical_vega_black,
)

FLOAT_MAX = sys.float_info.max
CALL = 1.0
PUT = -1.0


def _array(values) -> np.ndarray:
    return np.ascontiguousarray(values, dtype=np.float64)


def implied_volatility(
    price: np.ndarray, forward: np.ndarray, strike: np.ndarray, t: np.ndarray, flag: np.ndarray
) -> np.ndarray:
    puts, calls = flag < 0, flag > 0
    intrinsic = np.zeros(strike.shape)
    intrinsic[puts] = (strike - forward)[puts]
    intrinsic[calls] = (forward - strike)[calls]
    intrinsic = np.abs(np.maximum(intrinsic, 0.0))
    ceiling = np.zeros(strike.shape)
    ceiling[puts] = strike[puts]
    ceiling[calls] = forward[calls]
    below_intrinsic = price < intrinsic
    above_ceiling = price >= ceiling
    sigma = _array(implied_volatility_from_a_transformed_rational_guess(price, forward, strike, t, flag))
    above_float = sigma == FLOAT_MAX
    below_float = np.zeros(sigma.shape, dtype=bool) if above_float.any() else sigma == -FLOAT_MAX
    sigma[below_intrinsic | above_ceiling | above_float | below_float] = np.nan
    return sigma


def calculate(price, forward, strike, t, flag) -> Greeks:
    price, forward, strike, t, flag = (_array(v) for v in (price, forward, strike, t, flag))
    if not price.size:
        return Greeks.empty(0)
    rate = np.zeros(price.shape)
    with np.errstate(all="ignore"):
        sigma = implied_volatility(price, forward, strike, t, flag)
        delta = _array(numerical_delta_black(flag, forward, strike, t, rate, sigma))
        theta = _array(numerical_theta_black(flag, forward, strike, t, rate, sigma))
        gamma = _array(numerical_gamma_black_scholes(flag, forward, strike, t, rate, sigma, rate))
        vega = _array(numerical_vega_black(flag, forward, strike, t, rate, sigma))
    return Greeks(sigma, delta, gamma, theta, vega)


def warm_up() -> None:
    calculate([174.5, 206.15], [23768.35, 23768.35], [23800.0, 23800.0], [0.0144, 0.0144], [CALL, PUT])
