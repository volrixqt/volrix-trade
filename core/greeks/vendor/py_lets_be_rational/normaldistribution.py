from __future__ import division
from math import fabs, sqrt, exp, log
from .numba_helper import maybe_jit
from .constants import DBL_MAX
from .constants import DBL_EPSILON
from .constants import ONE_OVER_SQRT_TWO_PI
from .constants import ONE_OVER_SQRT_TWO
from .erf_cody import erfc_cody

norm_cdf_asymptotic_expansion_first_threshold = -10.0
norm_cdf_asymptotic_expansion_second_threshold = -1 / sqrt(DBL_EPSILON)
split1 = 0.425
split2 = 5.0
const1 = 0.180625
const2 = 1.6
A0 = 3.3871328727963665
A1 = 133.14166789178438
A2 = 1971.5909503065513
A3 = 13731.69376550946
A4 = 45921.95393154987
A5 = 67265.7709270087
A6 = 33430.57558358813
A7 = 2509.0809287301227
B1 = 42.31333070160091
B2 = 687.1870074920579
B3 = 5394.196021424751
B4 = 21213.794301586597
B5 = 39307.89580009271
B6 = 28729.085735721943
B7 = 5226.495278852854
C0 = 1.4234371107496835
C1 = 4.630337846156546
C2 = 5.769497221460691
C3 = 3.6478483247632045
C4 = 1.2704582524523684
C5 = 0.2417807251774506
C6 = 0.022723844989269184
C7 = 0.0007745450142783414
D1 = 2.053191626637759
D2 = 1.6763848301838038
D3 = 0.6897673349851
D4 = 0.14810397642748008
D5 = 0.015198666563616457
D6 = 0.0005475938084995345
D7 = 1.0507500716444169e-09
E0 = 6.657904643501103
E1 = 5.463784911164114
E2 = 1.7848265399172913
E3 = 0.29656057182850487
E4 = 0.026532189526576124
E5 = 0.0012426609473880784
E6 = 2.7115555687434876e-05
E7 = 2.0103343992922881e-07
F1 = 0.599832206555888
F2 = 0.1369298809227358
F3 = 0.014875361290850615
F4 = 0.0007868691311456133
F5 = 1.8463183175100548e-05
F6 = 1.421511758316446e-07
F7 = 2.0442631033899397e-15


@maybe_jit(cache=True, nopython=True, nogil=True)
def norm_pdf(x):
    return ONE_OVER_SQRT_TWO_PI * exp(-0.5 * x * x)


@maybe_jit(cache=True)
def norm_cdf(z):
    if z <= norm_cdf_asymptotic_expansion_first_threshold:
        sum = 1
        if z >= norm_cdf_asymptotic_expansion_second_threshold:
            zsqr = z * z
            i = 1
            g = 1
            x = 0
            y = 0
            a = DBL_MAX
            lasta = a
            x = (4 * i - 3) / zsqr
            y = x * ((4 * i - 1) / zsqr)
            a = g * (x - y)
            sum -= a
            g *= y
            i += 1
            a = fabs(a)
            while lasta > a >= fabs(sum * DBL_EPSILON):
                lasta = a
                x = (4 * i - 3) / zsqr
                y = x * ((4 * i - 1) / zsqr)
                a = g * (x - y)
                sum -= a
                g *= y
                i += 1
                a = fabs(a)
        return -norm_pdf(z) * sum / z
    return 0.5 * erfc_cody(-z * ONE_OVER_SQRT_TWO)


@maybe_jit(cache=True, nopython=True, nogil=True)
def inverse_norm_cdf(u):
    if u <= 0:
        return log(u)
    if u >= 1:
        return log(1 - u)
    q = u - 0.5
    if fabs(q) <= split1:
        r = const1 - q * q
        return (
            q
            * (((((((A7 * r + A6) * r + A5) * r + A4) * r + A3) * r + A2) * r + A1) * r + A0)
            / (((((((B7 * r + B6) * r + B5) * r + B4) * r + B3) * r + B2) * r + B1) * r + 1.0)
        )
    else:
        r = u if q < 0.0 else 1.0 - u
        r = sqrt(-log(r))
        if r < split2:
            r -= const2
            ret = (((((((C7 * r + C6) * r + C5) * r + C4) * r + C3) * r + C2) * r + C1) * r + C0) / (
                ((((((D7 * r + D6) * r + D5) * r + D4) * r + D3) * r + D2) * r + D1) * r + 1.0
            )
        else:
            r -= split2
            ret = (((((((E7 * r + E6) * r + E5) * r + E4) * r + E3) * r + E2) * r + E1) * r + E0) / (
                ((((((F7 * r + F6) * r + F5) * r + F4) * r + F3) * r + F2) * r + F1) * r + 1.0
            )
        return -ret if q < 0.0 else ret
