from __future__ import division
from math import floor, fabs, exp
from .numba_helper import maybe_jit


@maybe_jit(cache=True, nopython=True, nogil=True)
def d_int(x):
    return floor(x) if x > 0 else -floor(-x)


A = (3.1611237438705655, 113.86415415105016, 377.485237685302, 3209.3775891384694, 0.18577770618460315)
B = (23.601290952344122, 244.02463793444417, 1282.6165260773723, 2844.236833439171)
C = (
    0.5641884969886701,
    8.883149794388377,
    66.11919063714163,
    298.6351381974001,
    881.952221241769,
    1712.0476126340707,
    2051.0783778260716,
    1230.3393547979972,
    2.1531153547440383e-08,
)
D = (
    15.744926110709835,
    117.6939508913125,
    537.1811018620099,
    1621.3895745666903,
    3290.7992357334597,
    4362.619090143247,
    3439.3676741437216,
    1230.3393548037495,
)
P = (
    0.30532663496123236,
    0.36034489994980445,
    0.12578172611122926,
    0.016083785148742275,
    0.0006587491615298378,
    0.016315387137302097,
)
Q = (2.568520192289822, 1.8729528499234604, 0.5279051029514285, 0.06051834131244132, 0.0023352049762686918)
ZERO = 0.0
HALF = 0.5
ONE = 1.0
TWO = 2.0
FOUR = 4.0
SQRPI = 0.5641895835477563
THRESH = 0.46875
SIXTEEN = 16.0
XINF = 1.79e308
XNEG = -26.628
XSMALL = 1.11e-16
XBIG = 26.543
XHUGE = 67100000.0
XMAX = 2.53e307


@maybe_jit(cache=True)
def calerf(x, jint):
    y = fabs(x)
    if y <= THRESH:
        ysq = ZERO
        if y > XSMALL:
            ysq = y * y
        xnum = A[4] * ysq
        xden = ysq
        for i__ in range(0, 3):
            xnum = (xnum + A[i__]) * ysq
            xden = (xden + B[i__]) * ysq
        result = x * (xnum + A[3]) / (xden + B[3])
        if jint != 0:
            result = ONE - result
        if jint == 2:
            result *= exp(ysq)
        return result
    elif y <= FOUR:
        xnum = C[8] * y
        xden = y
        for i__ in range(0, 7):
            xnum = (xnum + C[i__]) * y
            xden = (xden + D[i__]) * y
        result = (xnum + C[7]) / (xden + D[7])
        if jint != 2:
            d__1 = y * SIXTEEN
            ysq = d_int(d__1) / SIXTEEN
            _del = (y - ysq) * (y + ysq)
            d__1 = exp(-ysq * ysq) * exp(-_del)
            result *= d__1
    else:
        result = ZERO
        if y >= XBIG:
            if jint != 2 or y >= XMAX:
                return fix_up_for_negative_argument_erf_etc(jint, result, x)
            if y >= XHUGE:
                result = SQRPI / y
                return fix_up_for_negative_argument_erf_etc(jint, result, x)
        ysq = ONE / (y * y)
        xnum = P[5] * ysq
        xden = ysq
        for i__ in range(0, 4):
            xnum = (xnum + P[i__]) * ysq
            xden = (xden + Q[i__]) * ysq
        result = ysq * (xnum + P[4]) / (xden + Q[4])
        result = (SQRPI - result) / y
        if jint != 2:
            d__1 = y * SIXTEEN
            ysq = d_int(d__1) / SIXTEEN
            _del = (y - ysq) * (y + ysq)
            d__1 = exp(-ysq * ysq) * exp(-_del)
            result *= d__1
    return fix_up_for_negative_argument_erf_etc(jint, result, x)


@maybe_jit(cache=True, nopython=True, nogil=True)
def fix_up_for_negative_argument_erf_etc(jint, result, x):
    if jint == 0:
        result = HALF - result + HALF
        if x < ZERO:
            result = -result
    elif jint == 1:
        if x < ZERO:
            result = TWO - result
    elif x < ZERO:
        if x < XNEG:
            result = XINF
        else:
            d__1 = x * SIXTEEN
            ysq = d_int(d__1) / SIXTEEN
            _del = (x - ysq) * (x + ysq)
            y = exp(ysq * ysq) * exp(_del)
            result = y + y - result
    return result


@maybe_jit(cache=True)
def erf_cody(x):
    return calerf(x, 0)


@maybe_jit(cache=True)
def erfc_cody(x):
    return calerf(x, 1)


@maybe_jit(cache=True)
def erfcx_cody(x):
    return calerf(x, 2)
