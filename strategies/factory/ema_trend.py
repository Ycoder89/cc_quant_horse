"""#8 EMA趋势 — 多均线排列趋势跟踪"""
from __future__ import annotations
from typing import Optional
from core.events import Bar
from strategies.bases.trend_base import TrendBase
from strategies.bases import indicators


class EMATrendStrategy(TrendBase):
    strategy_id = "ema_trend"
    mechanism = "trend"

    def __init__(self, symbols, event_queue, params):
        super().__init__(symbols, event_queue, params)
        self._fast = params.get("ema_fast", 9)
        self._mid = params.get("ema_mid", 21)
        self._slow = params.get("ema_slow", 50)
        self._pullback_pct = params.get("pullback_pct", 0.002)

    @property
    def name(self):
        sym = self.symbols[0].lower() if self.symbols else "unknown"
        return f"ema_trend_{sym}_5min"

    def detect_trend(self, symbol, bars) -> Optional[str]:
        closes = [b.close for b in bars]
        if len(closes) < self._slow:
            return None
        fast = indicators.ema(closes, self._fast)
        mid = indicators.ema(closes, self._mid)
        slow = indicators.ema(closes, self._slow)
        f, m, s = fast[-1], mid[-1], slow[-1]
        if f is None or m is None or s is None:
            return None
        if f > m > s:
            return "up"
        if f < m < s:
            return "down"
        return None

    def detect_entry(self, symbol, bar, bars, trend) -> bool:
        closes = [b.close for b in bars]
        fast = indicators.ema(closes, self._fast)
        f = fast[-1]
        if f is None:
            return False
        # 价格回踩快线附近
        if trend == "up":
            return bar.close <= f * (1 + self._pullback_pct)
        else:
            return bar.close >= f * (1 - self._pullback_pct)
