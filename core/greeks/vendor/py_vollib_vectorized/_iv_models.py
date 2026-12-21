from .util.jit_helper import maybe_jit
import numpy as np
from .. import py_lets_be_rational
from ..py_lets_be_rational.lets_be_rational import (
    DENORMALIZATION_CUTOFF,
    DBL_MIN,
    DBL_MAX,
    normalised_black_call,
    normalised_vega,
    DBL_EPSILON,
    SQRT_DBL_MAX,
)

implied_volatility_maximum_iterations = 2


def forward_price(S, t, r):
    return S / np.exp(-r * t)


@maybe_jit()
def implied_volatility_from_a_transformed_rational_guess(price, F, K, T, q):
    return implied_volatility_from_a_transformed_rational_guess_with_limited_iterations(
        price, F, K, T, q, implied_volatility_maximum_iterations
    )


@maybe_jit()
def implied_volatility_from_a_transformed_rational_guess_with_limited_iterations(
    prices, Fs, strikes, ttes, qs, N
):
    ivs = []
    for idx, (K, F, q, price, T) in enumerate(zip(strikes, Fs, qs, prices, ttes)):
        intrinsic = np.abs(max(K - F if q < 0 else F - K, 0.0))
        x = np.log(F / K)
        if q * x > 0:
            price = np.abs(max(price - intrinsic, 0.0))
            q = -q
        iv = (
            _unchecked_normalised_implied_volatility_from_a_transformed_rational_guess_with_limited_iterations(
                price / (np.sqrt(F) * np.sqrt(K)), x, q, N
            )
            / np.sqrt(T)
        )
        ivs.append(iv)
    return ivs


@maybe_jit()
def _unchecked_normalised_implied_volatility_from_a_transformed_rational_guess_with_limited_iterations(
    beta, x, q, N
):
    if q * x > 0:
        beta = np.abs(max(beta - py_lets_be_rational.lets_be_rational._normalised_intrinsic(x, q), 0.0))
        q = -q
    if q < 0:
        x = -x
        q = -q
    if beta <= 0:
        return 0
    if beta < DENORMALIZATION_CUTOFF:
        return 0
    b_max = np.exp(0.5 * x)
    iterations = 0
    direction_reversal_count = 0
    f = -DBL_MAX
    s = -DBL_MAX
    ds = s
    ds_previous = 0
    s_left = DBL_MIN
    s_right = DBL_MAX
    s_c = np.sqrt(np.abs(2 * x))
    b_c = normalised_black_call(x, s_c)
    v_c = normalised_vega(x, s_c)
    if beta < b_c:
        s_l = s_c - b_c / v_c
        b_l = normalised_black_call(x, s_l)
        if beta < b_l:
            f_lower_map_l, d_f_lower_map_l_d_beta, d2_f_lower_map_l_d_beta2 = (
                py_lets_be_rational.lets_be_rational._compute_f_lower_map_and_first_two_derivatives(x, s_l)
            )
            r_ll = py_lets_be_rational.lets_be_rational.convex_rational_cubic_control_parameter_to_fit_second_derivative_at_right_side(
                0.0, b_l, 0.0, f_lower_map_l, 1.0, d_f_lower_map_l_d_beta, d2_f_lower_map_l_d_beta2, True
            )
            f = py_lets_be_rational.lets_be_rational.rational_cubic_interpolation(
                beta, 0.0, b_l, 0.0, f_lower_map_l, 1.0, d_f_lower_map_l_d_beta, r_ll
            )
            if not f > 0:
                t = beta / b_l
                f = (f_lower_map_l * t + b_l * (1 - t)) * t
            s = py_lets_be_rational.lets_be_rational._inverse_f_lower_map(x, f)
            s_right = s_l
            while iterations < N and np.abs(ds) > DBL_EPSILON * s:
                if ds * ds_previous < 0:
                    direction_reversal_count += 1
                if iterations > 0 and (3 == direction_reversal_count or not (s > s_left and s < s_right)):
                    s = 0.5 * (s_left + s_right)
                    if s_right - s_left <= DBL_EPSILON * s:
                        break
                    direction_reversal_count = 0
                    ds = 0
                ds_previous = ds
                b = py_lets_be_rational.lets_be_rational.normalised_black_call(x, s)
                bp = py_lets_be_rational.lets_be_rational.normalised_vega(x, s)
                if b > beta and s < s_right:
                    s_right = s
                elif b < beta and s > s_left:
                    s_left = s
                if b <= 0 or bp <= 0:
                    ds = 0.5 * (s_left + s_right) - s
                else:
                    ln_b = np.log(b)
                    ln_beta = np.log(beta)
                    bpob = bp / b
                    h = x / s
                    b_halley = h * h / s - s / 4
                    newton = (ln_beta - ln_b) * ln_b / ln_beta / bpob
                    halley = b_halley - bpob * (1 + 2 / ln_b)
                    b_hh3 = (
                        b_halley * b_halley - 3 * py_lets_be_rational.lets_be_rational._square(h / s) - 0.25
                    )
                    hh3 = (
                        b_hh3
                        + 2
                        * py_lets_be_rational.lets_be_rational._square(bpob)
                        * (1 + 3 / ln_b * (1 + 1 / ln_b))
                        - 3 * b_halley * bpob * (1 + 2 / ln_b)
                    )
                    ds = newton * py_lets_be_rational.lets_be_rational._householder_factor(
                        newton, halley, hh3
                    )
                ds = max(-0.5 * s, ds)
                s += ds
                iterations += 1
            return s
        else:
            v_l = py_lets_be_rational.lets_be_rational.normalised_vega(x, s_l)
            r_lm = py_lets_be_rational.lets_be_rational.convex_rational_cubic_control_parameter_to_fit_second_derivative_at_right_side(
                b_l, b_c, s_l, s_c, 1 / v_l, 1 / v_c, 0.0, False
            )
            s = py_lets_be_rational.lets_be_rational.rational_cubic_interpolation(
                beta, b_l, b_c, s_l, s_c, 1 / v_l, 1 / v_c, r_lm
            )
            s_left = s_l
            s_right = s_c
    else:
        s_h = s_c + (b_max - b_c) / v_c if v_c > DBL_MIN else s_c
        b_h = py_lets_be_rational.lets_be_rational.normalised_black_call(x, s_h)
        if beta <= b_h:
            v_h = py_lets_be_rational.lets_be_rational.normalised_vega(x, s_h)
            r_hm = py_lets_be_rational.lets_be_rational.convex_rational_cubic_control_parameter_to_fit_second_derivative_at_left_side(
                b_c, b_h, s_c, s_h, 1 / v_c, 1 / v_h, 0.0, False
            )
            s = py_lets_be_rational.lets_be_rational.rational_cubic_interpolation(
                beta, b_c, b_h, s_c, s_h, 1 / v_c, 1 / v_h, r_hm
            )
            s_left = s_c
            s_right = s_h
        else:
            f_upper_map_h, d_f_upper_map_h_d_beta, d2_f_upper_map_h_d_beta2 = (
                py_lets_be_rational.lets_be_rational._compute_f_upper_map_and_first_two_derivatives(x, s_h)
            )
            if d2_f_upper_map_h_d_beta2 > -SQRT_DBL_MAX < SQRT_DBL_MAX:
                r_hh = py_lets_be_rational.lets_be_rational.convex_rational_cubic_control_parameter_to_fit_second_derivative_at_left_side(
                    b_h,
                    b_max,
                    f_upper_map_h,
                    0.0,
                    d_f_upper_map_h_d_beta,
                    -0.5,
                    d2_f_upper_map_h_d_beta2,
                    True,
                )
                f = py_lets_be_rational.lets_be_rational.rational_cubic_interpolation(
                    beta, b_h, b_max, f_upper_map_h, 0.0, d_f_upper_map_h_d_beta, -0.5, r_hh
                )
            if f <= 0:
                h = b_max - b_h
                t = (beta - b_h) / h
                f = (f_upper_map_h * (1 - t) + 0.5 * h * t) * (1 - t)
            s = py_lets_be_rational.lets_be_rational._inverse_f_upper_map(f)
            s_left = s_h
            if beta > 0.5 * b_max:
                while iterations < N and np.abs(ds) > DBL_EPSILON * s:
                    if ds * ds_previous < 0:
                        direction_reversal_count += 1
                    if iterations > 0 and (3 == direction_reversal_count or not (s > s_left and s < s_right)):
                        s = 0.5 * (s_left + s_right)
                    if s_right - s_left <= DBL_EPSILON * s:
                        break
                    direction_reversal_count = 0
                    ds = 0
                    ds_previous = ds
                    b = py_lets_be_rational.lets_be_rational.normalised_black_call(x, s)
                    bp = py_lets_be_rational.lets_be_rational.normalised_vega(x, s)
                    if b > beta and s < s_right:
                        s_right = s
                    elif b < beta and s > s_left:
                        s_left = s
                    if b >= b_max or bp <= DBL_MIN:
                        ds = 0.5 * (s_left + s_right) - s
                    else:
                        b_max_minus_b = b_max - b
                        g = np.log((b_max - beta) / b_max_minus_b)
                        gp = bp / b_max_minus_b
                        b_halley = py_lets_be_rational.lets_be_rational._square(x / s) / s - s / 4
                        b_hh3 = (
                            b_halley * b_halley
                            - 3 * py_lets_be_rational.lets_be_rational._square(x / (s * s))
                            - 0.25
                        )
                        newton = -g / gp
                        halley = b_halley + gp
                        hh3 = b_hh3 + gp * (2 * gp + 3 * b_halley)
                        ds = newton * py_lets_be_rational.lets_be_rational._householder_factor(
                            newton, halley, hh3
                        )
                    ds = max(-0.5 * s, ds)
                    s += ds
                    iterations += 1
                return s
    while iterations < N and np.abs(ds) > DBL_EPSILON * s:
        if ds * ds_previous < 0:
            direction_reversal_count += 1
        if iterations > 0 and (3 == direction_reversal_count or not (s > s_left and s < s_right)):
            s = 0.5 * (s_left + s_right)
            if s_right - s_left <= DBL_EPSILON * s:
                break
            direction_reversal_count = 0
            ds = 0
        ds_previous = ds
        b = py_lets_be_rational.lets_be_rational.normalised_black_call(x, s)
        bp = py_lets_be_rational.lets_be_rational.normalised_vega(x, s)
        if b > beta and s < s_right:
            s_right = s
        elif b < beta and s > s_left:
            s_left = s
        newton = (beta - b) / bp
        halley = py_lets_be_rational.lets_be_rational._square(x / s) / s - s / 4
        hh3 = halley * halley - 3 * py_lets_be_rational.lets_be_rational._square(x / (s * s)) - 0.25
        ds = max(
            -0.5 * s, newton * py_lets_be_rational.lets_be_rational._householder_factor(newton, halley, hh3)
        )
        s += ds
        iterations += 1
    return s
