from __future__ import annotations

from dataclasses import dataclass

import numpy as np


@dataclass(slots=True)
class Greeks:
    iv: np.ndarray
    delta: np.ndarray
    gamma: np.ndarray
    theta: np.ndarray
    vega: np.ndarray

    @classmethod
    def empty(cls, size: int) -> Greeks:
        return cls(*(np.full(size, np.nan) for _ in range(5)))
