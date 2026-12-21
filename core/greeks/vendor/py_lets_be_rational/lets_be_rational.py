from __future__ import division, print_function
from math import fabs, sqrt, log, exp
from .numba_helper import maybe_jit
from .exceptions import BelowIntrinsicException, AboveMaximumException
from .constants import *
from .rationalcubic import *
from .erf_cody import erfcx_cody
from .normaldistribution import inverse_norm_cdf
from .normaldistribution import norm_cdf
from .normaldistribution import norm_pdf

implied_volatility_maximum_iterations = 2
asymptotic_expansion_accuracy_threshold = -10
small_t_expansion_of_normalized_black_threshold = 2 * SIXTEENTH_ROOT_DBL_EPSILON


@maybe_jit(cache=True, nopython=True, nogil=True)
def _householder_factor(newton, halley, hh3):
    return (1 + 0.5 * halley * newton) / (1 + newton * (halley + hh3 * newton / 6))


@maybe_jit(cache=True)
def _compute_f_lower_map_and_first_two_derivatives(x, s):
    ax = fabs(x)
    z = SQRT_ONE_OVER_THREE * ax / s
    y = z * z
    s2 = s * s
    Phi = norm_cdf(-z)
    phi = norm_pdf(z)
    fpp = (
        PI_OVER_SIX
        * y
        / (s2 * s)
        * Phi
        * (8 * SQRT_THREE * s * ax + (3 * s2 * (s2 - 8) - 8 * x * x) * Phi / phi)
        * exp(2 * y + 0.25 * s2)
    )
    if _is_below_horizon(s):
        fp = 1
        f = 0
    else:
        Phi2 = Phi * Phi
        fp = TWO_PI * y * Phi2 * exp(y + 0.125 * s * s)
        if _is_below_horizon(x):
            f = 0
        else:
            f = TWO_PI_OVER_SQRT_TWENTY_SEVEN * ax * (Phi2 * Phi)
    return (f, fp, fpp)


@maybe_jit(cache=True)
def _compute_f_upper_map_and_first_two_derivatives(x, s):
    f = norm_cdf(-0.5 * s)
    if _is_below_horizon(x):
        fp = -0.5
        fpp = 0
    else:
        w = _square(x / s)
        fp = -0.5 * exp(0.5 * w)
        fpp = SQRT_PI_OVER_TWO * exp(w + 0.125 * s * s) * w / s
    return (f, fp, fpp)


@maybe_jit(cache=True, nopython=True, nogil=True)
def _square(x):
    return x * x


@maybe_jit(cache=True)
def _inverse_f_lower_map(x, f):
    return (
        0
        if _is_below_horizon(f)
        else fabs(
            x / (SQRT_THREE * inverse_norm_cdf(pow(f / (TWO_PI_OVER_SQRT_TWENTY_SEVEN * fabs(x)), 1.0 / 3.0)))
        )
    )


@maybe_jit(cache=True)
def _inverse_f_upper_map(f):
    return -2.0 * inverse_norm_cdf(f)


@maybe_jit(cache=True, nopython=True, nogil=True)
def _is_below_horizon(x):
    return fabs(x) < DENORMALIZATION_CUTOFF


@maybe_jit(cache=True)
def _normalized_black_call_using_norm_cdf(x, s):
    h = x / s
    t = 0.5 * s
    b_max = exp(0.5 * x)
    b = norm_cdf(h + t) * b_max - norm_cdf(h - t) / b_max
    return fabs(max(b, 0.0))


@maybe_jit(cache=True, nopython=True, nogil=True)
def _asymptotic_expansion_of_normalized_black_call(h, t):
    e = t / h * (t / h)
    r = (h + t) * (h - t)
    q = h / r * (h / r)
    asymptotic_expansion_sum = 2.0 + q * (
        -6.0
        - 2.0 * e
        + 3.0
        * q
        * (
            10.0
            + e * (20.0 + 2.0 * e)
            + 5.0
            * q
            * (
                -14.0
                + e * (-70.0 + e * (-42.0 - 2.0 * e))
                + 7.0
                * q
                * (
                    18.0
                    + e * (168.0 + e * (252.0 + e * (72.0 + 2.0 * e)))
                    + 9.0
                    * q
                    * (
                        -22.0
                        + e * (-330.0 + e * (-924.0 + e * (-660.0 + e * (-110.0 - 2.0 * e))))
                        + 11.0
                        * q
                        * (
                            26.0
                            + e * (572.0 + e * (2574.0 + e * (3432.0 + e * (1430.0 + e * (156.0 + 2.0 * e)))))
                            + 13.0
                            * q
                            * (
                                -30.0
                                + e
                                * (
                                    -910.0
                                    + e
                                    * (
                                        -6006.0
                                        + e
                                        * (-12870.0 + e * (-10010.0 + e * (-2730.0 + e * (-210.0 - 2.0 * e))))
                                    )
                                )
                                + 15.0
                                * q
                                * (
                                    34.0
                                    + e
                                    * (
                                        1360.0
                                        + e
                                        * (
                                            12376.0
                                            + e
                                            * (
                                                38896.0
                                                + e
                                                * (
                                                    48620.0
                                                    + e * (24752.0 + e * (4760.0 + e * (272.0 + 2.0 * e)))
                                                )
                                            )
                                        )
                                    )
                                    + 17.0
                                    * q
                                    * (
                                        -38.0
                                        + e
                                        * (
                                            -1938.0
                                            + e
                                            * (
                                                -23256.0
                                                + e
                                                * (
                                                    -100776.0
                                                    + e
                                                    * (
                                                        -184756.0
                                                        + e
                                                        * (
                                                            -151164.0
                                                            + e
                                                            * (
                                                                -54264.0
                                                                + e * (-7752.0 + e * (-342.0 - 2.0 * e))
                                                            )
                                                        )
                                                    )
                                                )
                                            )
                                        )
                                        + 19.0
                                        * q
                                        * (
                                            42.0
                                            + e
                                            * (
                                                2660.0
                                                + e
                                                * (
                                                    40698.0
                                                    + e
                                                    * (
                                                        232560.0
                                                        + e
                                                        * (
                                                            587860.0
                                                            + e
                                                            * (
                                                                705432.0
                                                                + e
                                                                * (
                                                                    406980.0
                                                                    + e
                                                                    * (
                                                                        108528.0
                                                                        + e
                                                                        * (11970.0 + e * (420.0 + 2.0 * e))
                                                                    )
                                                                )
                                                            )
                                                        )
                                                    )
                                                )
                                            )
                                            + 21.0
                                            * q
                                            * (
                                                -46.0
                                                + e
                                                * (
                                                    -3542.0
                                                    + e
                                                    * (
                                                        -67298.0
                                                        + e
                                                        * (
                                                            -490314.0
                                                            + e
                                                            * (
                                                                -1634380.0
                                                                + e
                                                                * (
                                                                    -2704156.0
                                                                    + e
                                                                    * (
                                                                        -2288132.0
                                                                        + e
                                                                        * (
                                                                            -980628.0
                                                                            + e
                                                                            * (
                                                                                -201894.0
                                                                                + e
                                                                                * (
                                                                                    -17710.0
                                                                                    + e * (-506.0 - 2.0 * e)
                                                                                )
                                                                            )
                                                                        )
                                                                    )
                                                                )
                                                            )
                                                        )
                                                    )
                                                )
                                                + 23.0
                                                * q
                                                * (
                                                    50.0
                                                    + e
                                                    * (
                                                        4600.0
                                                        + e
                                                        * (
                                                            106260.0
                                                            + e
                                                            * (
                                                                961400.0
                                                                + e
                                                                * (
                                                                    4085950.0
                                                                    + e
                                                                    * (
                                                                        8914800.0
                                                                        + e
                                                                        * (
                                                                            10400600.0
                                                                            + e
                                                                            * (
                                                                                6537520.0
                                                                                + e
                                                                                * (
                                                                                    2163150.0
                                                                                    + e
                                                                                    * (
                                                                                        354200.0
                                                                                        + e
                                                                                        * (
                                                                                            25300.0
                                                                                            + e
                                                                                            * (
                                                                                                600.0
                                                                                                + 2.0 * e
                                                                                            )
                                                                                        )
                                                                                    )
                                                                                )
                                                                            )
                                                                        )
                                                                    )
                                                                )
                                                            )
                                                        )
                                                    )
                                                    + 25.0
                                                    * q
                                                    * (
                                                        -54.0
                                                        + e
                                                        * (
                                                            -5850.0
                                                            + e
                                                            * (
                                                                -161460.0
                                                                + e
                                                                * (
                                                                    -1776060.0
                                                                    + e
                                                                    * (
                                                                        -9373650.0
                                                                        + e
                                                                        * (
                                                                            -26075790.0
                                                                            + e
                                                                            * (
                                                                                -40116600.0
                                                                                + e
                                                                                * (
                                                                                    -34767720.0
                                                                                    + e
                                                                                    * (
                                                                                        -16872570.0
                                                                                        + e
                                                                                        * (
                                                                                            -4440150.0
                                                                                            + e
                                                                                            * (
                                                                                                -592020.0
                                                                                                + e
                                                                                                * (
                                                                                                    -35100.0
                                                                                                    + e
                                                                                                    * (
                                                                                                        -702.0
                                                                                                        - 2.0
                                                                                                        * e
                                                                                                    )
                                                                                                )
                                                                                            )
                                                                                        )
                                                                                    )
                                                                                )
                                                                            )
                                                                        )
                                                                    )
                                                                )
                                                            )
                                                        )
                                                        + 27.0
                                                        * q
                                                        * (
                                                            58.0
                                                            + e
                                                            * (
                                                                7308.0
                                                                + e
                                                                * (
                                                                    237510.0
                                                                    + e
                                                                    * (
                                                                        3121560.0
                                                                        + e
                                                                        * (
                                                                            20030010.0
                                                                            + e
                                                                            * (
                                                                                69194580.0
                                                                                + e
                                                                                * (
                                                                                    135727830.0
                                                                                    + e
                                                                                    * (
                                                                                        155117520.0
                                                                                        + e
                                                                                        * (
                                                                                            103791870.0
                                                                                            + e
                                                                                            * (
                                                                                                40060020.0
                                                                                                + e
                                                                                                * (
                                                                                                    8584290.0
                                                                                                    + e
                                                                                                    * (
                                                                                                        950040.0
                                                                                                        + e
                                                                                                        * (
                                                                                                            47502.0
                                                                                                            + e
                                                                                                            * (
                                                                                                                812.0
                                                                                                                + 2.0
                                                                                                                * e
                                                                                                            )
                                                                                                        )
                                                                                                    )
                                                                                                )
                                                                                            )
                                                                                        )
                                                                                    )
                                                                                )
                                                                            )
                                                                        )
                                                                    )
                                                                )
                                                            )
                                                            + 29.0
                                                            * q
                                                            * (
                                                                -62.0
                                                                + e
                                                                * (
                                                                    -8990.0
                                                                    + e
                                                                    * (
                                                                        -339822.0
                                                                        + e
                                                                        * (
                                                                            -5259150.0
                                                                            + e
                                                                            * (
                                                                                -40320150.0
                                                                                + e
                                                                                * (
                                                                                    -169344630.0
                                                                                    + e
                                                                                    * (
                                                                                        -412506150.0
                                                                                        + e
                                                                                        * (
                                                                                            -601080390.0
                                                                                            + e
                                                                                            * (
                                                                                                -530365050.0
                                                                                                + e
                                                                                                * (
                                                                                                    -282241050.0
                                                                                                    + e
                                                                                                    * (
                                                                                                        -88704330.0
                                                                                                        + e
                                                                                                        * (
                                                                                                            -15777450.0
                                                                                                            + e
                                                                                                            * (
                                                                                                                -1472562.0
                                                                                                                + e
                                                                                                                * (
                                                                                                                    -62930.0
                                                                                                                    + e
                                                                                                                    * (
                                                                                                                        -930.0
                                                                                                                        - 2.0
                                                                                                                        * e
                                                                                                                    )
                                                                                                                )
                                                                                                            )
                                                                                                        )
                                                                                                    )
                                                                                                )
                                                                                            )
                                                                                        )
                                                                                    )
                                                                                )
                                                                            )
                                                                        )
                                                                    )
                                                                )
                                                                + 31.0
                                                                * q
                                                                * (
                                                                    66.0
                                                                    + e
                                                                    * (
                                                                        10912.0
                                                                        + e
                                                                        * (
                                                                            474672.0
                                                                            + e
                                                                            * (
                                                                                8544096.0
                                                                                + e
                                                                                * (
                                                                                    77134200.0
                                                                                    + e
                                                                                    * (
                                                                                        387073440.0
                                                                                        + e
                                                                                        * (
                                                                                            1146332880.0
                                                                                            + e
                                                                                            * (
                                                                                                2074316640.0
                                                                                                + e
                                                                                                * (
                                                                                                    2333606220.0
                                                                                                    + e
                                                                                                    * (
                                                                                                        1637618400.0
                                                                                                        + e
                                                                                                        * (
                                                                                                            709634640.0
                                                                                                            + e
                                                                                                            * (
                                                                                                                185122080.0
                                                                                                                + e
                                                                                                                * (
                                                                                                                    27768312.0
                                                                                                                    + e
                                                                                                                    * (
                                                                                                                        2215136.0
                                                                                                                        + e
                                                                                                                        * (
                                                                                                                            81840.0
                                                                                                                            + e
                                                                                                                            * (
                                                                                                                                1056.0
                                                                                                                                + 2.0
                                                                                                                                * e
                                                                                                                            )
                                                                                                                        )
                                                                                                                    )
                                                                                                                )
                                                                                                            )
                                                                                                        )
                                                                                                    )
                                                                                                )
                                                                                            )
                                                                                        )
                                                                                    )
                                                                                )
                                                                            )
                                                                        )
                                                                    )
                                                                    + 33.0
                                                                    * (
                                                                        -70.0
                                                                        + e
                                                                        * (
                                                                            -13090.0
                                                                            + e
                                                                            * (
                                                                                -649264.0
                                                                                + e
                                                                                * (
                                                                                    -13449040.0
                                                                                    + e
                                                                                    * (
                                                                                        -141214920.0
                                                                                        + e
                                                                                        * (
                                                                                            -834451800.0
                                                                                            + e
                                                                                            * (
                                                                                                -2952675600.0
                                                                                                + e
                                                                                                * (
                                                                                                    -6495886320.0
                                                                                                    + e
                                                                                                    * (
                                                                                                        -9075135300.0
                                                                                                        + e
                                                                                                        * (
                                                                                                            -8119857900.0
                                                                                                            + e
                                                                                                            * (
                                                                                                                -4639918800.0
                                                                                                                + e
                                                                                                                * (
                                                                                                                    -1668903600.0
                                                                                                                    + e
                                                                                                                    * (
                                                                                                                        -367158792.0
                                                                                                                        + e
                                                                                                                        * (
                                                                                                                            -47071640.0
                                                                                                                            + e
                                                                                                                            * (
                                                                                                                                -3246320.0
                                                                                                                                + e
                                                                                                                                * (
                                                                                                                                    -104720.0
                                                                                                                                    + e
                                                                                                                                    * (
                                                                                                                                        -1190.0
                                                                                                                                        - 2.0
                                                                                                                                        * e
                                                                                                                                    )
                                                                                                                                )
                                                                                                                            )
                                                                                                                        )
                                                                                                                    )
                                                                                                                )
                                                                                                            )
                                                                                                        )
                                                                                                    )
                                                                                                )
                                                                                            )
                                                                                        )
                                                                                    )
                                                                                )
                                                                            )
                                                                        )
                                                                    )
                                                                    * q
                                                                )
                                                            )
                                                        )
                                                    )
                                                )
                                            )
                                        )
                                    )
                                )
                            )
                        )
                    )
                )
            )
        )
    )
    b = ONE_OVER_SQRT_TWO_PI * exp(-0.5 * (h * h + t * t)) * (t / r) * asymptotic_expansion_sum
    return fabs(max(b, 0.0))


@maybe_jit(cache=True)
def _small_t_expansion_of_normalized_black_call(h, t):
    a = 1 + h * (0.5 * SQRT_TWO_PI) * erfcx_cody(-ONE_OVER_SQRT_TWO * h)
    w = t * t
    h2 = h * h
    expansion = (
        2
        * t
        * (
            a
            + w
            * (
                (-1 + 3 * a + a * h2) / 6
                + w
                * (
                    (-7 + 15 * a + h2 * (-1 + 10 * a + a * h2)) / 120
                    + w
                    * (
                        (-57 + 105 * a + h2 * (-18 + 105 * a + h2 * (-1 + 21 * a + a * h2))) / 5040
                        + w
                        * (
                            (
                                -561
                                + 945 * a
                                + h2 * (-285 + 1260 * a + h2 * (-33 + 378 * a + h2 * (-1 + 36 * a + a * h2)))
                            )
                            / 362880
                            + w
                            * (
                                (
                                    -6555
                                    + 10395 * a
                                    + h2
                                    * (
                                        -4680
                                        + 17325 * a
                                        + h2
                                        * (
                                            -840
                                            + 6930 * a
                                            + h2 * (-52 + 990 * a + h2 * (-1 + 55 * a + a * h2))
                                        )
                                    )
                                )
                                / 39916800
                                + (
                                    -89055
                                    + 135135 * a
                                    + h2
                                    * (
                                        -82845
                                        + 270270 * a
                                        + h2
                                        * (
                                            -20370
                                            + 135135 * a
                                            + h2
                                            * (
                                                -1926
                                                + 25740 * a
                                                + h2 * (-75 + 2145 * a + h2 * (-1 + 78 * a + a * h2))
                                            )
                                        )
                                    )
                                )
                                * w
                                / 6227020800.0
                            )
                        )
                    )
                )
            )
        )
    )
    b = ONE_OVER_SQRT_TWO_PI * exp(-0.5 * (h * h + t * t)) * expansion
    return fabs(max(b, 0.0))


@maybe_jit(cache=True)
def _normalised_black_call_using_erfcx(h, t):
    b = (
        0.5
        * exp(-0.5 * (h * h + t * t))
        * (erfcx_cody(-ONE_OVER_SQRT_TWO * (h + t)) - erfcx_cody(-ONE_OVER_SQRT_TWO * (h - t)))
    )
    return fabs(max(b, 0.0))


def _unchecked_normalised_implied_volatility_from_a_transformed_rational_guess_with_limited_iterations(
    beta, x, q, N
):
    if q * x > 0:
        beta = fabs(max(beta - _normalised_intrinsic(x, q), 0.0))
        q = -q
    if q < 0:
        x = -x
        q = -q
    if beta <= 0:
        return 0
    if beta < DENORMALIZATION_CUTOFF:
        return 0
    b_max = exp(0.5 * x)
    if beta >= b_max:
        raise AboveMaximumException
    iterations = 0
    direction_reversal_count = 0
    f = -DBL_MAX
    s = -DBL_MAX
    ds = s
    ds_previous = 0
    s_left = DBL_MIN
    s_right = DBL_MAX
    s_c = sqrt(fabs(2 * x))
    b_c = normalised_black_call(x, s_c)
    v_c = normalised_vega(x, s_c)
    if beta < b_c:
        s_l = s_c - b_c / v_c
        b_l = normalised_black_call(x, s_l)
        if beta < b_l:
            f_lower_map_l, d_f_lower_map_l_d_beta, d2_f_lower_map_l_d_beta2 = (
                _compute_f_lower_map_and_first_two_derivatives(x, s_l)
            )
            r_ll = convex_rational_cubic_control_parameter_to_fit_second_derivative_at_right_side(
                0.0, b_l, 0.0, f_lower_map_l, 1.0, d_f_lower_map_l_d_beta, d2_f_lower_map_l_d_beta2, True
            )
            f = rational_cubic_interpolation(
                beta, 0.0, b_l, 0.0, f_lower_map_l, 1.0, d_f_lower_map_l_d_beta, r_ll
            )
            if not f > 0:
                t = beta / b_l
                f = (f_lower_map_l * t + b_l * (1 - t)) * t
            s = _inverse_f_lower_map(x, f)
            s_right = s_l
            while iterations < N and fabs(ds) > DBL_EPSILON * s:
                if ds * ds_previous < 0:
                    direction_reversal_count += 1
                if iterations > 0 and (3 == direction_reversal_count or not (s > s_left and s < s_right)):
                    s = 0.5 * (s_left + s_right)
                    if s_right - s_left <= DBL_EPSILON * s:
                        break
                    direction_reversal_count = 0
                    ds = 0
                ds_previous = ds
                b = normalised_black_call(x, s)
                bp = normalised_vega(x, s)
                if b > beta and s < s_right:
                    s_right = s
                elif b < beta and s > s_left:
                    s_left = s
                if b <= 0 or bp <= 0:
                    ds = 0.5 * (s_left + s_right) - s
                else:
                    ln_b = log(b)
                    ln_beta = log(beta)
                    bpob = bp / b
                    h = x / s
                    b_halley = h * h / s - s / 4
                    newton = (ln_beta - ln_b) * ln_b / ln_beta / bpob
                    halley = b_halley - bpob * (1 + 2 / ln_b)
                    b_hh3 = b_halley * b_halley - 3 * _square(h / s) - 0.25
                    hh3 = (
                        b_hh3
                        + 2 * _square(bpob) * (1 + 3 / ln_b * (1 + 1 / ln_b))
                        - 3 * b_halley * bpob * (1 + 2 / ln_b)
                    )
                    ds = newton * _householder_factor(newton, halley, hh3)
                ds = max(-0.5 * s, ds)
                s += ds
                iterations += 1
            return s
        else:
            v_l = normalised_vega(x, s_l)
            r_lm = convex_rational_cubic_control_parameter_to_fit_second_derivative_at_right_side(
                b_l, b_c, s_l, s_c, 1 / v_l, 1 / v_c, 0.0, False
            )
            s = rational_cubic_interpolation(beta, b_l, b_c, s_l, s_c, 1 / v_l, 1 / v_c, r_lm)
            s_left = s_l
            s_right = s_c
    else:
        s_h = s_c + (b_max - b_c) / v_c if v_c > DBL_MIN else s_c
        b_h = normalised_black_call(x, s_h)
        if beta <= b_h:
            v_h = normalised_vega(x, s_h)
            r_hm = convex_rational_cubic_control_parameter_to_fit_second_derivative_at_left_side(
                b_c, b_h, s_c, s_h, 1 / v_c, 1 / v_h, 0.0, False
            )
            s = rational_cubic_interpolation(beta, b_c, b_h, s_c, s_h, 1 / v_c, 1 / v_h, r_hm)
            s_left = s_c
            s_right = s_h
        else:
            f_upper_map_h, d_f_upper_map_h_d_beta, d2_f_upper_map_h_d_beta2 = (
                _compute_f_upper_map_and_first_two_derivatives(x, s_h)
            )
            if d2_f_upper_map_h_d_beta2 > -SQRT_DBL_MAX < SQRT_DBL_MAX:
                r_hh = convex_rational_cubic_control_parameter_to_fit_second_derivative_at_left_side(
                    b_h,
                    b_max,
                    f_upper_map_h,
                    0.0,
                    d_f_upper_map_h_d_beta,
                    -0.5,
                    d2_f_upper_map_h_d_beta2,
                    True,
                )
                f = rational_cubic_interpolation(
                    beta, b_h, b_max, f_upper_map_h, 0.0, d_f_upper_map_h_d_beta, -0.5, r_hh
                )
            if f <= 0:
                h = b_max - b_h
                t = (beta - b_h) / h
                f = (f_upper_map_h * (1 - t) + 0.5 * h * t) * (1 - t)
            s = _inverse_f_upper_map(f)
            s_left = s_h
            if beta > 0.5 * b_max:
                while iterations < N and fabs(ds) > DBL_EPSILON * s:
                    if ds * ds_previous < 0:
                        direction_reversal_count += 1
                    if iterations > 0 and (3 == direction_reversal_count or not (s > s_left and s < s_right)):
                        s = 0.5 * (s_left + s_right)
                    if s_right - s_left <= DBL_EPSILON * s:
                        break
                    direction_reversal_count = 0
                    ds = 0
                    ds_previous = ds
                    b = normalised_black_call(x, s)
                    bp = normalised_vega(x, s)
                    if b > beta and s < s_right:
                        s_right = s
                    elif b < beta and s > s_left:
                        s_left = s
                    if b >= b_max or bp <= DBL_MIN:
                        ds = 0.5 * (s_left + s_right) - s
                    else:
                        b_max_minus_b = b_max - b
                        g = log((b_max - beta) / b_max_minus_b)
                        gp = bp / b_max_minus_b
                        b_halley = _square(x / s) / s - s / 4
                        b_hh3 = b_halley * b_halley - 3 * _square(x / (s * s)) - 0.25
                        newton = -g / gp
                        halley = b_halley + gp
                        hh3 = b_hh3 + gp * (2 * gp + 3 * b_halley)
                        ds = newton * _householder_factor(newton, halley, hh3)
                    ds = max(-0.5 * s, ds)
                    s += ds
                    iterations += 1
                return s
    while iterations < N and fabs(ds) > DBL_EPSILON * s:
        if ds * ds_previous < 0:
            direction_reversal_count += 1
        if iterations > 0 and (3 == direction_reversal_count or not (s > s_left and s < s_right)):
            s = 0.5 * (s_left + s_right)
            if s_right - s_left <= DBL_EPSILON * s:
                break
            direction_reversal_count = 0
            ds = 0
        ds_previous = ds
        b = normalised_black_call(x, s)
        bp = normalised_vega(x, s)
        if b > beta and s < s_right:
            s_right = s
        elif b < beta and s > s_left:
            s_left = s
        newton = (beta - b) / bp
        halley = _square(x / s) / s - s / 4
        hh3 = halley * halley - 3 * _square(x / (s * s)) - 0.25
        ds = max(-0.5 * s, newton * _householder_factor(newton, halley, hh3))
        s += ds
        iterations += 1
    return s


def normalised_implied_volatility_from_a_transformed_rational_guess_with_limited_iterations(beta, x, q, N):
    if q * x > 0:
        beta -= _normalised_intrinsic(x, q)
        q = -q
    if beta < 0:
        raise BelowIntrinsicException
    return _unchecked_normalised_implied_volatility_from_a_transformed_rational_guess_with_limited_iterations(
        beta, x, q, N
    )


def implied_volatility_from_a_transformed_rational_guess_with_limited_iterations(price, F, K, T, q, N):
    intrinsic = fabs(max(K - F if q < 0 else F - K, 0.0))
    if price < intrinsic:
        raise BelowIntrinsicException
    max_price = K if q < 0 else F
    if price >= max_price:
        raise AboveMaximumException
    x = log(F / K)
    if q * x > 0:
        price = fabs(max(price - intrinsic, 0.0))
        q = -q
    return _unchecked_normalised_implied_volatility_from_a_transformed_rational_guess_with_limited_iterations(
        price / (sqrt(F) * sqrt(K)), x, q, N
    ) / sqrt(T)


def normalised_implied_volatility_from_a_transformed_rational_guess(beta, x, q):
    return normalised_implied_volatility_from_a_transformed_rational_guess_with_limited_iterations(
        beta, x, q, implied_volatility_maximum_iterations
    )


def implied_volatility_from_a_transformed_rational_guess(price, F, K, T, q):
    return implied_volatility_from_a_transformed_rational_guess_with_limited_iterations(
        price, F, K, T, q, implied_volatility_maximum_iterations
    )


@maybe_jit(cache=True)
def normalised_vega(x, s):
    ax = fabs(x)
    if ax <= 0:
        return ONE_OVER_SQRT_TWO_PI * exp(-0.125 * s * s)
    else:
        return (
            0
            if s <= 0 or s <= ax * SQRT_DBL_MIN
            else ONE_OVER_SQRT_TWO_PI * exp(-0.5 * (_square(x / s) + _square(0.5 * s)))
        )


@maybe_jit(cache=True, nopython=True, nogil=True)
def _normalised_intrinsic(x, q):
    if q * x <= 0:
        return 0
    x2 = x * x
    if x2 < 98 * FOURTH_ROOT_DBL_EPSILON:
        return fabs(
            max(
                (-1 if q < 0 else 1)
                * x
                * (
                    1
                    + x2 * (1.0 / 24.0 + x2 * (1.0 / 1920.0 + x2 * (1.0 / 322560.0 + 1.0 / 92897280.0 * x2)))
                ),
                0.0,
            )
        )
    b_max = exp(0.5 * x)
    one_over_b_max = 1 / b_max
    return fabs(max((-1 if q < 0 else 1) * (b_max - one_over_b_max), 0.0))


@maybe_jit(cache=True)
def _normalised_intrinsic_call(x):
    return _normalised_intrinsic(x, 1)


@maybe_jit(cache=True)
def normalised_black_call(x, s):
    if x > 0:
        return _normalised_intrinsic_call(x) + normalised_black_call(-x, s)
    ax = fabs(x)
    if s <= ax * DENORMALIZATION_CUTOFF:
        return _normalised_intrinsic_call(x)
    if x < s * asymptotic_expansion_accuracy_threshold and 0.5 * s * s + x < s * (
        small_t_expansion_of_normalized_black_threshold + asymptotic_expansion_accuracy_threshold
    ):
        return _asymptotic_expansion_of_normalized_black_call(x / s, 0.5 * s)
    if 0.5 * s < small_t_expansion_of_normalized_black_threshold:
        return _small_t_expansion_of_normalized_black_call(x / s, 0.5 * s)
    if x + 0.5 * s * s > s * 0.85:
        return _normalized_black_call_using_norm_cdf(x, s)
    return _normalised_black_call_using_erfcx(x / s, 0.5 * s)


@maybe_jit(cache=True)
def normalised_black(x, s, q):
    return normalised_black_call(-x if q < 0 else x, s)


@maybe_jit(cache=True)
def black(F, K, sigma, T, q):
    intrinsic = fabs(max(K - F if q < 0 else F - K, 0.0))
    if q * (F - K) > 0:
        return intrinsic + black(F, K, sigma, T, -q)
    return max(intrinsic, sqrt(F) * sqrt(K) * normalised_black(log(F / K), sigma * sqrt(T), q))
