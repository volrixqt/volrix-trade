import math
import sys

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

_NAN = float("nan")


def _pandas_series(data):
    pd = sys.modules.get("pandas")
    return pd is not None and isinstance(data, pd.Series)


def _array(data):
    if _pandas_series(data):
        if len(data) == 0:
            raise ValueError("Input data cannot be empty")
        return data.values.astype(np.float64)
    if isinstance(data, list):
        if not data:
            raise ValueError("Input data cannot be empty")
        return np.array(data, dtype=np.float64)
    if isinstance(data, np.ndarray):
        if data.size == 0:
            raise ValueError("Input data cannot be empty")
        return data.astype(np.float64)
    raise TypeError(f"Invalid input type: {type(data)}. Expected np.ndarray, pd.Series, or list")


def _arrays(*data):
    values = [_array(item) for item in data]
    lengths = [len(item) for item in values]
    if len(set(lengths)) > 1:
        raise ValueError(f"All arrays must have the same length. Got lengths: {lengths}")
    return values


def _output(source, results):
    if not _pandas_series(source):
        return results
    series = sys.modules["pandas"].Series
    if isinstance(results, tuple):
        return tuple(series(result, index=source.index) for result in results)
    return series(results, index=source.index)


def _check_period(period, length):
    if not isinstance(period, int):
        raise TypeError(f"Period must be an integer, got {type(period)}")
    if period <= 0:
        raise ValueError(f"Period must be positive, got {period}")
    if period > length:
        raise ValueError(f"Period ({period}) cannot be greater than data length ({length})")


def _first_clean_run(values, period):
    if period <= 0 or values.size < period:
        return -1
    if not np.isnan(values[:period]).any():
        return 0
    run = 0
    for i, value in enumerate(values.tolist()):
        run = 0 if value != value else run + 1
        if run == period:
            return i + 1 - period
    return -1


def _running_sums(values, period):
    n = values.size
    steps = np.empty(period + 2 * (n - period))
    steps[:period] = values[:period]
    steps[period::2] = values[period:]
    steps[period + 1 :: 2] = -values[: n - period]
    return np.cumsum(steps)[period - 1 :: 2]


def _sliding_mean(values, period):
    n = values.size
    out = np.full(n, np.nan)
    if period <= 0 or n < period:
        return out
    steps = np.concatenate((values[:period], values[period:] - values[: n - period]))
    out[period - 1 :] = np.cumsum(steps)[period - 1 :] / period
    return out


def _sliding_mean_from(values, start, period):
    out = np.full(values.size, np.nan)
    if start < values.size:
        out[start:] = _sliding_mean(values[start:], period)
    return out


def _window_nans(values, period):
    counts = np.concatenate(([0], np.cumsum(np.isnan(values), dtype=np.int64)))
    return counts[period:] - counts[:-period]


def _rolling_mean(values, period):
    out = np.full(values.size, np.nan)
    if period <= 0 or values.size < period:
        return out
    clean = np.where(np.isnan(values), 0.0, values)
    sums = _running_sums(clean, period)
    out[period - 1 :] = np.where(_window_nans(values, period) == 0, sums / period, np.nan)
    return out


def _rolling_std(values, period):
    out = np.full(values.size, np.nan)
    if period <= 0 or values.size < period:
        return out
    clean = np.where(np.isnan(values), 0.0, values)
    mean = _running_sums(clean, period) / period
    variance = _running_sums(clean * clean, period) / period - mean * mean
    std = np.sqrt(np.fmax(0.0, variance))
    out[period - 1 :] = np.where(_window_nans(values, period) == 0, std, np.nan)
    return out


def _window_mean_std(values, period):
    n = values.size
    mean = np.full(n, np.nan)
    std = np.full(n, np.nan)
    if period <= 0 or n < period:
        return mean, std
    windows = sliding_window_view(values, period)
    total = np.zeros(len(windows))
    for column in windows.T:
        total += column
    center = total / period
    squares = np.zeros(len(windows))
    for column in windows.T:
        deviation = column - center
        squares += deviation * deviation
    mean[period - 1 :] = center
    std[period - 1 :] = np.sqrt(squares / period)
    return mean, std


def _rolling_extreme(values, period, pick):
    out = np.full(values.size, np.nan)
    if period <= 0 or values.size < period:
        return out
    windows = sliding_window_view(values, period)
    result = windows[:, 0].copy()
    for column in windows.T[1:]:
        pick(result, column, out=result)
    out[period - 1 :] = result
    return out


def _ema(values, period):
    alpha = 2.0 / (period + 1.0)
    keep = 1.0 - alpha
    out = np.full(values.size, np.nan)
    present = ~np.isnan(values)
    if not present.any():
        return out
    first = int(present.argmax())
    data = values.tolist()
    previous = data[first]
    smoothed = [previous]
    for value in data[first + 1 :]:
        if value == value:
            previous = alpha * value + keep * previous
            smoothed.append(previous)
        else:
            smoothed.append(_NAN)
    out[first:] = smoothed
    return out


def _wilder(values, period):
    out = np.full(values.size, np.nan)
    first = _first_clean_run(values, period)
    if period <= 0 or first < 0:
        return out
    data = values.tolist()
    total = 0.0
    for value in data[first : first + period]:
        total += value
    start = first + period - 1
    previous = total / period
    smoothed = [previous]
    weight = period - 1
    for value in data[start + 1 :]:
        if value == value:
            previous = (previous * weight + value) / period
        smoothed.append(previous)
    out[start:] = smoothed
    return out


def _true_range(high, low, close):
    out = np.empty(high.size)
    out[0] = high[0] - low[0]
    out[1:] = np.maximum(
        np.maximum(high[1:] - low[1:], np.abs(high[1:] - close[:-1])), np.abs(low[1:] - close[:-1])
    )
    return out


def _seeded_wilder(values, period):
    out = np.full(values.size, np.nan)
    if period <= 0 or values.size < period:
        return out
    data = values.tolist()
    total = 0.0
    for value in data[:period]:
        total += value
    previous = total / period
    smoothed = [previous]
    weight = period - 1
    for value in data[period:]:
        previous = (previous * weight + value) / period
        smoothed.append(previous)
    out[period - 1 :] = smoothed
    return out


def _directional_range(high, low, close):
    out = np.empty(high.size)
    out[0] = high[0] - low[0]
    span = high[1:] - low[1:]
    up = np.abs(high[1:] - close[:-1])
    down = np.abs(low[1:] - close[:-1])
    widest = np.where(span > up, span, up)
    out[1:] = np.where(widest > down, widest, down)
    return out


def _rsi(values, period):
    n = values.size
    out = np.full(n, np.nan)
    if period <= 0 or n < period + 1:
        return out
    first = _first_clean_run(values, period + 1)
    if first < 0:
        return out
    deltas = np.diff(values)
    gains = np.where(deltas > 0, deltas, 0.0)
    losses = np.where(deltas < 0, -deltas, 0.0)
    gain = gains[first : first + period].mean()
    loss = losses[first : first + period].mean()
    start = first + period
    missing = np.isnan(deltas[start:])
    average_gains, average_losses = [gain], [loss]
    weight = period - 1
    for up, down, skip in zip(gains[start:].tolist(), losses[start:].tolist(), missing.tolist(), strict=True):
        if not skip:
            gain = (gain * weight + up) / period
            loss = (loss * weight + down) / period
        average_gains.append(gain)
        average_losses.append(loss)
    gain, loss = np.array(average_gains), np.array(average_losses)
    with np.errstate(invalid="ignore", divide="ignore"):
        strength = np.where(loss == 0, 100.0, 100.0 - 100.0 / (1.0 + gain / loss))
    strength[1:][missing] = np.nan
    out[start:] = strength
    return out


def _supertrend(high, low, close, period, multiplier):
    n = close.size
    trend = [_NAN] * n
    direction = [_NAN] * n
    first = period - 1
    if first < 0 or first >= n:
        return np.array(trend), np.array(direction)
    atr = _wilder(_true_range(high, low, close), period)
    middle = (high + low) / 2.0
    upper = (middle + multiplier * atr).tolist()
    lower = (middle - multiplier * atr).tolist()
    closes = close.tolist()
    final_upper, final_lower = upper[first], lower[first]
    trend[first], direction[first] = final_upper, 1.0
    for i in range(first + 1, n):
        previous_close = closes[i - 1]
        was_upper = trend[i - 1] == final_upper
        if lower[i] > final_lower or previous_close < final_lower:
            final_lower = lower[i]
        if upper[i] < final_upper or previous_close > final_upper:
            final_upper = upper[i]
        if was_upper:
            side = -1.0 if closes[i] > final_upper else 1.0
        else:
            side = 1.0 if closes[i] < final_lower else -1.0
        direction[i] = side
        trend[i] = final_lower if side == -1.0 else final_upper
    return np.array(trend), np.array(direction)


def _stochastic_k(close, highest, lowest, period):
    out = np.full(close.size, np.nan)
    span = highest - lowest
    with np.errstate(invalid="ignore", divide="ignore"):
        ratio = 100.0 * (close - lowest) / span
    out[period - 1 :] = np.where(highest != lowest, ratio, 50.0)[period - 1 :]
    return out


def _nan_window(values, period, reduce):
    n = values.size
    out = np.full(n, np.nan)
    if period <= 0 or n < period:
        return out
    windows = sliding_window_view(values, period)
    if reduce in (np.fmax, np.fmin):
        result = windows[:, 0].copy()
        for column in windows.T[1:]:
            reduce(result, column, out=result)
        out[period - 1 :] = result
        return out
    total = np.zeros(len(windows))
    count = np.zeros(len(windows))
    for column in windows.T:
        valid = ~np.isnan(column)
        total += np.where(valid, column, 0.0)
        count += valid
    with np.errstate(invalid="ignore", divide="ignore"):
        out[period - 1 :] = np.where(count > 0, total / count, np.nan)
    return out


def _cci(high, low, close, period):
    n = close.size
    out = np.full(n, np.nan)
    if period <= 0 or n < period:
        return out
    typical = (high + low + close) / 3.0
    mean = _running_sums(typical, period) / period
    windows = sliding_window_view(typical, period)
    deviation = np.zeros(len(windows))
    for column in windows.T:
        deviation += np.abs(column - mean)
    deviation /= period
    with np.errstate(invalid="ignore", divide="ignore"):
        ratio = (typical[period - 1 :] - mean) / (0.015 * deviation)
    out[period - 1 :] = np.where(deviation != 0.0, ratio, 0.0)
    return out


def _psar(high, low, acceleration, maximum):
    n = high.size
    highs, lows = high.tolist(), low.tolist()
    sar = [0.0] * n
    sar[0] = lows[0]
    rising = True
    factor = acceleration
    extreme = highs[0]
    for i in range(1, n):
        value = sar[i - 1] + factor * (extreme - sar[i - 1])
        if rising:
            if lows[i] <= value:
                rising = False
                value = extreme
                extreme = lows[i]
                factor = acceleration
            else:
                if highs[i] > extreme:
                    extreme = highs[i]
                    factor = min(factor + acceleration, maximum)
                value = min(value, lows[i - 1], lows[i - 2]) if i >= 2 else min(value, lows[i - 1])
        elif highs[i] >= value:
            rising = True
            value = extreme
            extreme = highs[i]
            factor = acceleration
        else:
            if lows[i] < extreme:
                extreme = lows[i]
                factor = min(factor + acceleration, maximum)
            value = max(value, highs[i - 1], highs[i - 2]) if i >= 2 else max(value, highs[i - 1])
        sar[i] = value
    return np.array(sar)


def _fisher(values, length):
    n = values.size
    fish = np.full(n, np.nan)
    trigger = np.full(n, np.nan)
    if length <= 0 or n < length:
        return fish, trigger
    windows = sliding_window_view(values, length)
    top = windows[:, 0].copy()
    bottom = windows[:, 0].copy()
    for column in windows.T[1:]:
        top = np.where(column > top, column, top)
        bottom = np.where(column < bottom, column, bottom)
    with np.errstate(invalid="ignore", divide="ignore"):
        position = ((values[length - 1 :] - bottom) / (top - bottom) - 0.5).tolist()
    log = math.log
    value = 0.0
    previous = 0.0
    smoothed = []
    for moves, level in zip((top != bottom).tolist(), position, strict=True):
        if moves:
            value = 0.66 * level + 0.67 * value
            if value > 0.99:
                value = 0.999
            elif value < -0.99:
                value = -0.999
            previous = 0.5 * log((1 + value) / (1 - value)) + 0.5 * previous
        smoothed.append(previous)
    fish[length - 1 :] = smoothed
    trigger[length - 1] = 0.0
    trigger[length:] = fish[length - 1 : -1]
    return fish, trigger


def _fractal_side(values, periods, beyond):
    n = values.size
    marks = np.zeros(n, dtype=bool)
    reach = periods + 4
    if n <= 2 * periods:
        return marks
    centers = np.arange(periods, n - periods)
    level = values[centers]
    padded = np.concatenate((values, np.full(reach, np.nan)))
    inside = np.concatenate((np.ones(n, dtype=bool), np.zeros(reach, dtype=bool)))

    def at(offset):
        return padded[centers + offset], inside[centers + offset]

    left = np.ones(len(centers), dtype=bool)
    for offset in range(1, periods + 1):
        left &= ~beyond(values[centers - offset], level, True)

    def reaches(offset):
        neighbour, ok = at(offset)
        return ok & beyond(neighbour, level, True)

    def passes(offset):
        neighbour, ok = at(offset)
        return ok & beyond(neighbour, level, False)

    right = np.zeros(len(centers), dtype=bool)
    for shift in range(5):
        flag = np.ones(len(centers), dtype=bool)
        for step in range(1, shift + 1):
            flag &= ~passes(step)
        for offset in range(1, periods + 1):
            flag &= ~reaches(offset + shift)
        right |= flag
    marks[centers] = left & right
    return marks


def _above(neighbour, level, inclusive):
    return neighbour >= level if inclusive else neighbour > level


def _below(neighbour, level, inclusive):
    return neighbour <= level if inclusive else neighbour < level


def sma(data, period):
    values = _array(data)
    _check_period(period, len(values))
    if not _finite(values):
        return _output(data, _exact_sma(values, period))
    return _output(data, _rolling_mean(values, period))


def ema(data, period):
    values = _array(data)
    _check_period(period, len(values))
    if not _finite(values):
        return _output(data, _exact_ema(values, int(period)))
    return _output(data, _ema(values, int(period)))


def supertrend(high, low, close, period=10, multiplier=3.0):
    high_values, low_values, close_values = _arrays(high, low, close)
    _check_period(period, len(close_values))
    if multiplier <= 0:
        raise ValueError(f"Multiplier must be positive, got {multiplier}")
    if _finite(high_values, low_values, close_values):
        result = _supertrend(high_values, low_values, close_values, int(period), float(multiplier))
    else:
        result = _exact_supertrend(high_values, low_values, close_values, int(period), float(multiplier))
    return _output(high, result)


def rsi(data, period=14):
    values = _array(data)
    _check_period(period, len(values))
    if not _finite(values):
        return _output(data, _exact_rsi(values, int(period)))
    return _output(data, _rsi(values, int(period)))


def macd(data, fast_period=12, slow_period=26, signal_period=9):
    values = _array(data)
    if fast_period <= 0 or slow_period <= 0 or signal_period <= 0:
        raise ValueError("All periods must be positive")
    if fast_period >= slow_period:
        raise ValueError("Fast period must be less than slow period")
    smooth = _ema if _finite(values) else _exact_ema
    line = smooth(values, int(fast_period)) - smooth(values, int(slow_period))
    signal = smooth(line, int(signal_period))
    return _output(data, (line, signal, line - signal))


def bbands(data, period=20, std_dev=2.0):
    values = _array(data)
    _check_period(period, len(values))
    if std_dev <= 0:
        raise ValueError(f"Standard deviation multiplier must be positive, got {std_dev}")
    if _finite(values):
        middle = _rolling_mean(values, period)
        spread = std_dev * _rolling_std(values, period)
    else:
        middle = _exact_sma(values, period)
        spread = std_dev * _exact_stdev(values, period)
    return _output(data, (middle + spread, middle, middle - spread))


def bollinger_width_percent(data, period=20, std_dev=2.0):
    values = _array(data)
    _check_period(period, len(values))
    if isinstance(data, np.ndarray) and data.ndim == 1:
        mean = np.full(values.size, np.nan)
        std = np.full(values.size, np.nan)
        windows = sliding_window_view(values, period)
        center = windows.mean(axis=1)
        mean[period - 1 :] = center
        std[period - 1 :] = np.sqrt(np.mean((windows - center[:, None]) ** 2, axis=1))
        upper, lower = mean + std * std_dev, mean - std * std_dev
        width = np.zeros_like(values)
        np.divide(upper - lower, mean, out=width, where=mean != 0)
        percent = np.full_like(values, 0.5)
        np.divide(values - lower, upper - lower, out=percent, where=upper != lower)
        return width, percent
    mean, std = _window_mean_std(values, int(period))
    nans = np.concatenate((np.zeros(period - 1, dtype=bool), _window_nans(values, int(period)) > 0))
    mean[nans] = np.nan
    std[nans] = np.nan
    upper, lower = mean + std * std_dev, mean - std * std_dev
    with np.errstate(invalid="ignore", divide="ignore"):
        width = (upper - lower) / mean
        percent = (values - lower) / (upper - lower)
    width[~np.isnan(mean) & (mean == 0)] = 0.0
    percent[~np.isnan(upper) & (upper == lower)] = 0.5
    return _output(data, width), _output(data, percent)


def stochastic(high, low, close, k_period=14, smooth_k=3, d_period=3):
    high_values, low_values, close_values = _arrays(high, low, close)
    _check_period(k_period, len(close_values))
    if d_period <= 0:
        raise ValueError(f"d_period must be positive, got {d_period}")
    if smooth_k <= 0:
        raise ValueError(f"smooth_k must be positive, got {smooth_k}")
    if not _finite(high_values, low_values, close_values):
        highest = _exact_highest(high_values, k_period)
        lowest = _exact_lowest(low_values, k_period)
        result = _exact_stochastic(close_values, k_period, smooth_k, d_period, highest, lowest)
        return _output(high, result)
    highest = _rolling_extreme(high_values, k_period, np.maximum)
    lowest = _rolling_extreme(low_values, k_period, np.minimum)
    fast = _stochastic_k(close_values, highest, lowest, k_period)
    slow = _sliding_mean_from(fast, k_period - 1, smooth_k)
    signal = _sliding_mean_from(slow, k_period + smooth_k - 2, d_period)
    return _output(high, (slow, signal))


def stochrsi(data, rsi_period=14, stoch_period=14, k_period=3, d_period=3):
    values = _array(data)
    _check_period(rsi_period + stoch_period, len(values))
    strength = _rsi(values, int(rsi_period)) if _finite(values) else _exact_rsi(values, int(rsi_period))
    top = _nan_window(strength, int(stoch_period), np.fmax)
    bottom = _nan_window(strength, int(stoch_period), np.fmin)
    with np.errstate(invalid="ignore", divide="ignore"):
        ratio = (strength - bottom) / (top - bottom) * 100
    stoch = np.where(np.isnan(top), np.nan, np.where(top != bottom, ratio, 50.0))
    k = _nan_window(stoch, int(k_period), np.mean)
    return _output(data, (k, _nan_window(k, int(d_period), np.mean)))


def adx(high, low, close, period=14):
    high_values, low_values, close_values = _arrays(high, low, close)
    _check_period(period, len(close_values))
    if not _finite(high_values, low_values, close_values):
        return _output(high, _exact_adx(high_values, low_values, close_values, period))
    n = close_values.size
    plus_move = np.zeros(n)
    minus_move = np.zeros(n)
    up = high_values[1:] - high_values[:-1]
    down = low_values[:-1] - low_values[1:]
    plus_move[1:] = np.where((up > down) & (up > 0), up, 0.0)
    minus_move[1:] = np.where((down > up) & (down > 0), down, 0.0)
    true_range = _seeded_wilder(_directional_range(high_values, low_values, close_values), period)
    plus = _seeded_wilder(plus_move, period)
    minus = _seeded_wilder(minus_move, period)
    ready = np.zeros(n, dtype=bool)
    ready[period - 1 :] = True
    ready &= ~np.isnan(true_range) & (true_range > 0)
    with np.errstate(invalid="ignore", divide="ignore"):
        di_plus = np.where(ready, plus / true_range * 100, np.nan)
        di_minus = np.where(ready, minus / true_range * 100, np.nan)
        total = di_plus + di_minus
        dx = np.where(ready & (total > 0), np.abs(di_plus - di_minus) / total * 100, np.nan)
    return _output(high, (di_plus, di_minus, _exact_ema_wilder(dx, period)))


def cci(high, low, close, period=20):
    high_values, low_values, close_values = _arrays(high, low, close)
    _check_period(period, len(close_values))
    with np.errstate(invalid="ignore", over="ignore"):
        return _output(high, _cci(high_values, low_values, close_values, period))


def psar(high, low, acceleration=0.02, maximum=0.2):
    high_values, low_values = _arrays(high, low)
    if acceleration <= 0 or maximum <= 0:
        raise ValueError("Acceleration and maximum must be positive")
    if acceleration > maximum:
        raise ValueError("Acceleration cannot be greater than maximum")
    return _output(high, _psar(high_values, low_values, float(acceleration), float(maximum)))


def donchian(high, low, period=20):
    high_values, low_values = _arrays(high, low)
    _check_period(period, len(high_values))
    if _finite(high_values, low_values):
        upper = _rolling_extreme(high_values, period, np.maximum)
        lower = _rolling_extreme(low_values, period, np.minimum)
    else:
        upper = _exact_highest(high_values, period)
        lower = _exact_lowest(low_values, period)
    return _output(high, (upper, (upper + lower) / 2.0, lower))


def williams_r(high, low, close, period=14):
    high_values, low_values, close_values = _arrays(high, low, close)
    _check_period(period, len(close_values))
    if not _finite(high_values, low_values, close_values):
        return _output(
            high,
            _exact_williams(
                close_values, period, _exact_highest(high_values, period), _exact_lowest(low_values, period)
            ),
        )
    highest = _rolling_extreme(high_values, period, np.maximum)
    lowest = _rolling_extreme(low_values, period, np.minimum)
    out = np.full(close_values.size, np.nan)
    with np.errstate(invalid="ignore", divide="ignore"):
        ratio = -100.0 * (highest - close_values) / (highest - lowest)
    out[period - 1 :] = np.where(highest != lowest, ratio, -50.0)[period - 1 :]
    return _output(high, out)


def fisher(high, low, length=9):
    high_values, low_values = _arrays(high, low)
    _check_period(length, len(high_values))
    middle = (high_values + low_values) / 2.0
    if not _finite(middle):
        return _output(high, _exact_fisher(middle, int(length)))
    return _output(high, _fisher(middle, int(length)))


def fractals(high, low, periods=2):
    high_values, low_values = _arrays(high, low)
    if periods < 2:
        raise ValueError(f"Periods must be at least 2, got {periods}")
    periods = int(periods)
    up = _fractal_side(high_values, periods, _above)
    down = _fractal_side(low_values, periods, _below)
    return _output(high, (up, down))


def atr(high, low, close, period=14):
    high_values, low_values, close_values = _arrays(high, low, close)
    _check_period(period, len(close_values))
    if not _finite(high_values, low_values, close_values):
        return _output(high, _exact_atr(high_values, low_values, close_values, period))
    return _output(high, _wilder(_true_range(high_values, low_values, close_values), period))


def _sma_seeded_ema(values, period):
    out = np.full(values.size, np.nan)
    data = values.tolist()
    total = 0.0
    for value in data[:period]:
        total += value
    previous = total / period
    smoothed = [previous]
    alpha = 2.0 / (period + 1)
    keep = 1 - alpha
    for value in data[period:]:
        previous = alpha * value + keep * previous
        smoothed.append(previous)
    out[period - 1 :] = smoothed
    return out


def _first_greatest_range(high, low, close):
    out = np.empty(high.size)
    out[0] = high[0] - low[0]
    widest = high[1:] - low[1:]
    for side in (np.abs(high[1:] - close[:-1]), np.abs(low[1:] - close[:-1])):
        widest = np.where(side > widest, side, widest)
    out[1:] = widest
    return out


def keltner(high, low, close, ema_period=20, atr_period=10, multiplier=2.0):
    high_values, low_values, close_values = _arrays(high, low, close)
    _check_period(ema_period, len(close_values))
    _check_period(atr_period, len(close_values))
    if multiplier <= 0:
        raise ValueError(f"Multiplier must be positive, got {multiplier}")
    middle = _sma_seeded_ema(close_values, ema_period)
    average = _seeded_wilder(_first_greatest_range(high_values, low_values, close_values), atr_period)
    upper = np.where(np.isnan(average), np.nan, middle + multiplier * average)
    lower = np.where(np.isnan(average), np.nan, middle - multiplier * average)
    return _output(high, (upper, middle, lower))


def _finite(*values):
    return all(bool(np.isfinite(item).all()) for item in values)


def _exact_sma(values, period):
    data = values.tolist()
    n = len(data)
    out = [_NAN] * n
    if n < period:
        return np.array(out)
    total = 0.0
    for value in data[:period]:
        total += value
    out[period - 1] = total / period
    for i in range(period, n):
        total = total + data[i] - data[i - period]
        out[i] = total / period
    return np.array(out)


def _exact_stdev(values, period):
    data = values.tolist()
    n = len(data)
    out = [_NAN] * n
    if n < period:
        return np.array(out)
    total = 0.0
    squares = 0.0
    for value in data[:period]:
        total += value
        squares += value * value
    mean = total / period
    out[period - 1] = math.sqrt(max(0.0, squares / period - mean * mean))
    for i in range(period, n):
        old, new = data[i - period], data[i]
        total = total + new - old
        squares = squares + new * new - old * old
        mean = total / period
        variance = squares / period - mean * mean
        out[i] = math.sqrt(max(0.0, variance))
    return np.array(out)


def _exact_ema(values, period):
    data = values.tolist()
    alpha = 2.0 / (period + 1)
    previous = data[0]
    out = [previous]
    for value in data[1:]:
        previous = alpha * value + (1 - alpha) * previous
        out.append(previous)
    return np.array(out)


def _exact_rsi(values, period):
    n = values.size
    out = [_NAN] * n
    if n < period + 1:
        return np.array(out)
    deltas = np.diff(values)
    gains = np.where(deltas > 0, deltas, 0.0)
    losses = np.where(deltas < 0, -deltas, 0.0)
    gain = np.mean(gains[:period])
    loss = np.mean(losses[:period])
    out[period] = 100.0 if loss == 0 else 100.0 - 100.0 / (1.0 + gain / loss)
    ups, downs = gains.tolist(), losses.tolist()
    weight = period - 1
    for i in range(period, n - 1):
        gain = (gain * weight + ups[i]) / period
        loss = (loss * weight + downs[i]) / period
        out[i + 1] = 100.0 if loss == 0 else 100.0 - 100.0 / (1.0 + gain / loss)
    return np.array(out, dtype=np.float64)


def _exact_true_range(high, low, close):
    highs, lows, closes = high.tolist(), low.tolist(), close.tolist()
    out = [highs[0] - lows[0]]
    for i in range(1, len(highs)):
        out.append(max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]), abs(lows[i] - closes[i - 1])))
    return out


def _exact_atr(high, low, close, period):
    ranges = _exact_true_range(high, low, close)
    n = len(ranges)
    out = [_NAN] * n
    if n >= period:
        total = 0.0
        for value in ranges[:period]:
            total += value
        previous = out[period - 1] = total / period
        for i in range(period, n):
            previous = out[i] = (previous * (period - 1) + ranges[i]) / period
    return np.array(out)


def _exact_supertrend(high, low, close, period, multiplier):
    n = close.size
    trend = [_NAN] * n
    direction = [_NAN] * n
    first = period - 1
    if first < 0 or first >= n:
        return np.array(trend), np.array(direction)
    atr = _exact_atr(high, low, close, period)
    middle = (high + low) / 2.0
    with np.errstate(invalid="ignore", over="ignore"):
        upper = (middle + multiplier * atr).tolist()
        lower = (middle - multiplier * atr).tolist()
    closes = close.tolist()
    final_upper = [_NAN] * n
    final_lower = [_NAN] * n
    final_upper[first], final_lower[first] = upper[first], lower[first]
    direction[first] = 1.0
    trend[first] = final_upper[first]
    for i in range(first + 1, n):
        if lower[i] > final_lower[i - 1] or closes[i - 1] < final_lower[i - 1]:
            final_lower[i] = lower[i]
        else:
            final_lower[i] = final_lower[i - 1]
        if upper[i] < final_upper[i - 1] or closes[i - 1] > final_upper[i - 1]:
            final_upper[i] = upper[i]
        else:
            final_upper[i] = final_upper[i - 1]
        if trend[i - 1] == final_upper[i - 1]:
            side = -1.0 if closes[i] > final_upper[i] else 1.0
        else:
            side = 1.0 if closes[i] < final_lower[i] else -1.0
        direction[i] = side
        trend[i] = final_lower[i] if side == -1.0 else final_upper[i]
    return np.array(trend), np.array(direction)


def _exact_extreme(values, period, keep):
    data = values.tolist()
    n = len(data)
    out = [_NAN] * n
    window = []
    for i, value in enumerate(data):
        while window and window[0][0] <= i - period:
            window.pop(0)
        while window and keep(window[-1][1], value):
            window.pop()
        window.append((i, value))
        if i >= period - 1:
            out[i] = window[0][1]
    return np.array(out)


def _exact_highest(values, period):
    return _exact_extreme(values, period, lambda kept, value: kept <= value)


def _exact_lowest(values, period):
    return _exact_extreme(values, period, lambda kept, value: kept >= value)


def _exact_stochastic(close, k_period, smooth_k, d_period, highest, lowest):
    closes, tops, bottoms = close.tolist(), highest.tolist(), lowest.tolist()
    n = len(closes)
    fast = [_NAN] * n
    start = k_period - 1
    for i in range(start, n):
        if tops[i] != bottoms[i]:
            fast[i] = 100.0 * (closes[i] - bottoms[i]) / (tops[i] - bottoms[i])
        else:
            fast[i] = 50.0
    slow = [_NAN] * n
    slow_start = start + smooth_k - 1
    if slow_start < n:
        total = 0.0
        for j in range(start, start + smooth_k):
            total += fast[j]
        slow[slow_start] = total / smooth_k
        for i in range(slow_start + 1, n):
            total += fast[i] - fast[i - smooth_k]
            slow[i] = total / smooth_k
    signal = [_NAN] * n
    signal_start = slow_start + d_period - 1
    if signal_start < n:
        total = 0.0
        for j in range(slow_start, slow_start + d_period):
            total += slow[j]
        signal[signal_start] = total / d_period
        for i in range(signal_start + 1, n):
            total += slow[i] - slow[i - d_period]
            signal[i] = total / d_period
    return np.array(slow), np.array(signal)


def _exact_ema_wilder(values, period):
    data = values.tolist() if isinstance(values, np.ndarray) else list(values)
    n = len(data)
    out = [_NAN] * n
    first = 0
    while first < n and data[first] != data[first]:
        first += 1
    if first + period > n:
        return np.array(out)
    total = 0.0
    for value in data[first : first + period]:
        if value != value:
            return np.array([_NAN] * n)
        total += value
    start = first + period - 1
    previous = out[start] = total / period
    for i in range(start + 1, n):
        value = data[i]
        if value == value:
            previous = (previous * (period - 1) + value) / period
        out[i] = previous
    return np.array(out)


def _exact_adx(high, low, close, period):
    highs, lows, closes = high.tolist(), low.tolist(), close.tolist()
    n = len(highs)
    ranges = [highs[0] - lows[0]]
    plus_moves = [0.0]
    minus_moves = [0.0]
    for i in range(1, n):
        ranges.append(max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]), abs(lows[i] - closes[i - 1])))
        up = highs[i] - highs[i - 1]
        down = lows[i - 1] - lows[i]
        plus_moves.append(up if up > down and up > 0 else 0.0)
        minus_moves.append(down if down > up and down > 0 else 0.0)
    average = _exact_ema_wilder(ranges, period).tolist()
    plus = _exact_ema_wilder(plus_moves, period).tolist()
    minus = _exact_ema_wilder(minus_moves, period).tolist()
    di_plus = [_NAN] * n
    di_minus = [_NAN] * n
    dx = [_NAN] * n
    for i in range(period - 1, n):
        if average[i] == average[i] and average[i] > 0:
            di_plus[i] = (plus[i] / average[i]) * 100
            di_minus[i] = (minus[i] / average[i]) * 100
            total = di_plus[i] + di_minus[i]
            if total > 0:
                dx[i] = abs(di_plus[i] - di_minus[i]) / total * 100
    return np.array(di_plus), np.array(di_minus), _exact_ema_wilder(dx, period)


def _exact_williams(close, period, highest, lowest):
    closes, tops, bottoms = close.tolist(), highest.tolist(), lowest.tolist()
    out = [_NAN] * len(closes)
    for i in range(period - 1, len(closes)):
        if tops[i] != bottoms[i]:
            out[i] = -100.0 * (tops[i] - closes[i]) / (tops[i] - bottoms[i])
        else:
            out[i] = -50.0
    return np.array(out)


def _exact_fisher(values, length):
    n = values.size
    fish = [_NAN] * n
    trigger = [_NAN] * n
    data = values.tolist()
    value = 0.0
    previous = 0.0
    for i in range(length - 1, n):
        window = values[i - length + 1 : i + 1]
        top = float(np.max(window))
        bottom = float(np.min(window))
        if top != bottom:
            level = 0.66 * ((data[i] - bottom) / (top - bottom) - 0.5) + 0.67 * value
            if level > 0.99:
                value = 0.999
            elif level < -0.99:
                value = -0.999
            else:
                value = level
            fish[i] = 0.5 * math.log((1 + value) / (1 - value)) + 0.5 * previous
            previous = fish[i]
        else:
            fish[i] = previous
        trigger[i] = fish[i - 1] if i > length - 1 else 0.0
    return np.array(fish), np.array(trigger)
