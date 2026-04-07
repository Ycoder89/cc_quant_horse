"""#15 趋势+VWAP过滤 — EMA趋势方向 + VWAP确认"""
from __future__ import annotations
from typing import Optional
from core.events import Bar
from strategies.bases.trend_base import TrendBase
from strategies.bases import indicators


class TrendVWAPFilterStrategy(TrendBase):
    strategy_id = "trend_vwap_filter"
    mechanism = "hybrid"

    def __init__(self, symbols, event_queue, params):
        super().__init__(symbols, event_queue, params)
        self._fast = params.get("ema_fast", 9)
        self._slow = params.get("ema_slow", 21)

    @property
    def name(self):
        sym = self.symbols[0].lower() if self.symbols else "unknown"
        return f"trend_vwap_filter_{sym}_5min"

    def detect_trend(self, symbol, bars) -> Optional[str]:
        closes = [b.close for b in bars]
        if len(closes) < self._slow:
            return None
        fast = indicators.ema(closes, self._fast)
        slow = indicators.ema(closes, self._slow)
        f, s = fast[-1], slow[-1]
        if f is None or s is None:
            return None
        if f > s:
            return "up"
        if f < s:
            return "down"
        return None

    def detect_entry(self, symbol, bar, bars, trend) -> bool:
        day_bars = self._day_bars.get(symbol, [])
        if not day_bars:
            return False
        v = indicators.vwap(day_bars)
        if v <= 0:
            return False
        if trend == "up":
            return bar.close > v
        else:
            return bar.close < v
