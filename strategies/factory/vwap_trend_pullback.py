"""#7 VWAP趋势回踩 — VWAP方向确认趋势，回踩VWAP入场"""
from __future__ import annotations
from typing import Optional
from core.events import Bar
from strategies.bases.trend_base import TrendBase
from strategies.bases import indicators


class VWAPTrendPullbackStrategy(TrendBase):
    strategy_id = "vwap_trend_pullback"
    mechanism = "trend"

    def __init__(self, symbols, event_queue, params):
        super().__init__(symbols, event_queue, params)
        self._pullback_tolerance = params.get("pullback_tolerance", 0.002)

    @property
    def name(self):
        sym = self.symbols[0].lower() if self.symbols else "unknown"
        return f"vwap_trend_pullback_{sym}_5min"

    def detect_trend(self, symbol, bars) -> Optional[str]:
        day_bars = self._day_bars.get(symbol, [])
        if len(day_bars) < 10:
            return None
        v = indicators.vwap(day_bars)
        closes = [b.close for b in day_bars]
        ema_fast = indicators.ema(closes, 9)
        f = ema_fast[-1]
        if f is None:
            return None
        if f > v and bars[-1].close > v:
            return "up"
        if f < v and bars[-1].close < v:
            return "down"
        return None

    def detect_entry(self, symbol, bar, bars, trend) -> bool:
        day_bars = self._day_bars.get(symbol, [])
        if not day_bars:
            return False
        v = indicators.vwap(day_bars)
        tol = v * self._pullback_tolerance
        if trend == "up":
            return abs(bar.low - v) <= tol or (bar.low < v < bar.close)
        else:
            return abs(bar.high - v) <= tol or (bar.high > v > bar.close)
