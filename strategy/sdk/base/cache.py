import uuid
from functools import wraps

DAY_PREFIX = "day_"
MINUTE_PREFIX = "min_"


def _candle_of(args):
    if not args:
        return None
    return getattr(getattr(args[0], "_data", None), "_currentCandle", None)


class CacheManager:
    def __init__(self):
        self._values = {}
        self._candles = {}
        self.dayFunc = []
        self.nameIDX = {}

    def cache(self, func):
        @wraps(func)
        def wrapper(*args, **kwargs):
            by_day = func.__name__ in self.dayFunc
            key = kwargs.get("idx")
            name = kwargs["name"]
            if key is None:
                kwargs["idx"] = (DAY_PREFIX if by_day else MINUTE_PREFIX) + uuid.uuid4().hex
                result = func(*args, **kwargs)
                self.nameIDX[name] = kwargs["idx"]
                return result
            daily = by_day or (isinstance(key, str) and key.startswith(DAY_PREFIX))
            if key in self._values and (daily or self._candles.get(key) == _candle_of(args)):
                return self._values[key]
            result = func(*args, **kwargs)
            self._values[key] = result
            if not daily:
                self._candles[key] = _candle_of(args)
            self.nameIDX[name] = key
            return result

        return wrapper

    def reset_day(self):
        self._values = {}
        self._candles = {}

    def reset_min(self):
        for key in self._candles:
            self._values.pop(key, None)
        self._candles = {}

    def reset_key(self, name):
        key = self.nameIDX.get(name)
        if key is not None and key in self._values:
            self._values.pop(key)
            self._candles.pop(key, None)

    def getCache(self):
        return self._values


CM = CacheManager()
