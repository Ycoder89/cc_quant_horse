"""#13 ATR通道突破 — 价格突破ATR通道"""
from __future__ import annotations
from core.events import Bar
from strategies.bases.breakout_base import BreakoutBase
from strategies.bases import indicators


class ATRBreakoutStrategy(BreakoutBase):
    strategy_id = "atr_breakout"
    mechanism = "breakout"

    def __init__(self, symbols, event_queue, params):
        super().__init__(symbols, event_queue, params)
        self._atr_period = params.get("atr_period", 14)
        self._atr_mult = params.get("atr_mult", 2.0)

    @property
    def name(self):
        sym = self.symbols[0].lower() if self.symbols else "unknown"
        return f"atr_breakout_{sym}_5min"

    def detect_level(self, symbol, bars):
        if len(bars) < self._atr_period + 2:
            return 0, 0
        current_atr = indicators.atr(bars, self._atr_period)
        closes = [b.close for b in bars]
        sma_vals = indicators.sma(closes, self._atr_period)
        mid = sma_vals[-1]
        if mid is None:
            return 0, 0
        return mid + self._atr_mult * current_atr, mid - self._atr_mult * current_atr
