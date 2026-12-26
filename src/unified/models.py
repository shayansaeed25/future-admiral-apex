from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Any

import numpy as np

TF_SECONDS = {"1m": 60, "5m": 300, "15m": 900, "30m": 1800, "1h": 3600, "2h": 7200, "4h": 14400, "1d": 86400}


@dataclass
class Bars:
    """Closed candles only. ts is the candle open time in milliseconds."""
    symbol: str
    tf: str
    ts: np.ndarray
    o: np.ndarray
    h: np.ndarray
    l: np.ndarray
    c: np.ndarray
    v: np.ndarray

    def __len__(self) -> int:
        return len(self.c)

    def head(self, n: int) -> "Bars":
        """First n bars. Used to prove strategies never look into the future."""
        return Bars(self.symbol, self.tf, self.ts[:n], self.o[:n], self.h[:n], self.l[:n], self.c[:n], self.v[:n])

    @property
    def tf_ms(self) -> int:
        return TF_SECONDS[self.tf] * 1000

    def closed_at_ms(self, i: int) -> int:
        return int(self.ts[i]) + self.tf_ms


@dataclass
class Trade:
    side: int
    i_signal: int
    i_entry: int
    i_exit: int
    entry: float
    stop: float
    tp: float
    exit: float
    r: float
    reason: str
    ts_entry: int = 0
    ts_exit: int = 0


@dataclass
class Signal:
    key: str
    symbol: str
    tf: str
    strategy: str
    origin: str
    side: str            # "LONG" | "SHORT"
    entry: float
    stop: float
    tp: float
    atr: float
    bar_ts: int
    grade: str
    win_rate: float
    wilson: float
    profit_factor: float
    trades: int
    created_ms: int
    executed: bool = False
    order_info: dict[str, Any] = field(default_factory=dict)
    status: str = "open"   # open | tp | sl | expired
    result_r: float | None = None
    closed_ms: int | None = None
    tp1: float | None = None
    confluence: int = 0
    regime_score: float | None = None
    regime_label: str = ""
    meta: dict[str, Any] = field(default_factory=dict)   # free-form: {"manual": True} / {"tier": "A", "quality": 78, ...}

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @property
    def risk(self) -> float:
        return abs(self.entry - self.stop)

    @property
    def is_manual(self) -> bool:
        return is_manual(self.to_dict())


MANUAL_PREFIXES = ("MANUAL|", "CLOUD|")


def is_manual(rec: dict[str, Any]) -> bool:
    """True for desk / cloud-UI trades the user tracked by hand (never part of the engine's accuracy numbers)."""
    return str(rec.get("key", "")).startswith(MANUAL_PREFIXES) or rec.get("strategy") == "desk_manual" or bool((rec.get("meta") or {}).get("manual"))
