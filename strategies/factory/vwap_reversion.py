"""#5 VWAP 均值回归 — 价格偏离VWAP后回归"""
from __future__ import annotations
from core.events import Bar
from strategies.bases.mean_reversion_base import MeanReversionBase
from strategies.bases import indicators


class VWAPReversionStrategy(MeanReversionBase):
    strategy_id = "vwap_reversion"
    mechanism = "mean_reversion"

    def __init__(self, symbols, event_queue, params):
        super().__init__(symbols, event_queue, params)
        self._std_mult = params.get("std_mult", 2.0)

    @property
    def name(self):
        sym = self.symbols[0].lower() if self.symbols else "unknown"
        return f"vwap_reversion_{sym}_5min"

    def compute_mean(self, symbol, bars):
        day_bars = self._day_bars.get(symbol, [])
        if not day_bars:
            return 0.0
        return indicators.vwap(day_bars)

    def compute_bands(self, symbol, bars):
        day_bars = self._day_bars.get(symbol, [])
        if not day_bars:
            return 0.0, 0.0
        v, std = indicators.vwap_std(day_bars)
        return v + self._std_mult * std, v - self._std_mult * std
