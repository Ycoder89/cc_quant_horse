"""#4 开盘驱动 — 开盘方向确认后的趋势跟踪"""
from __future__ import annotations
from typing import Optional
from core.events import Bar
from strategies.bases.trend_base import TrendBase
from strategies.bases import indicators


class OpeningDriveStrategy(TrendBase):
    strategy_id = "opening_drive"
    mechanism = "trend"

    def __init__(self, symbols, event_queue, params):
        super().__init__(symbols, event_queue, params)
        self._confirm_bars = params.get("confirm_bars", 3)

    @property
    def name(self):
        sym = self.symbols[0].lower() if self.symbols else "unknown"
        return f"opening_drive_{sym}_5min"

    def detect_trend(self, symbol, bars) -> Optional[str]:
        day_bars = self._day_bars.get(symbol, [])
        if len(day_bars) < self._confirm_bars:
            return None
        first_bars = day_bars[:self._confirm_bars]
        # 开盘连续上涨/下跌
        if all(b.close > b.open for b in first_bars):
            return "up"
        if all(b.close < b.open for b in first_bars):
            return "down"
        return None

    def detect_entry(self, symbol, bar, bars, trend) -> bool:
        day_bars = self._day_bars.get(symbol, [])
        if len(day_bars) < self._confirm_bars + 1:
            return False
        # 确认期后第一根bar即可入场
        return len(day_bars) <= self._confirm_bars + 3
