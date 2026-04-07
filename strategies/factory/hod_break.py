"""#10 日内新高突破 — 突破当日最高点"""
from __future__ import annotations
from core.events import Bar
from strategies.bases.breakout_base import BreakoutBase
from strategies.bases import indicators


class HODBreakStrategy(BreakoutBase):
    strategy_id = "hod_break"
    mechanism = "breakout"

    def __init__(self, symbols, event_queue, params):
        super().__init__(symbols, event_queue, params)
        self._min_bars = params.get("min_bars_before_break", 12)

    @property
    def name(self):
        sym = self.symbols[0].lower() if self.symbols else "unknown"
        return f"hod_break_{sym}_5min"

    def detect_level(self, symbol, bars):
        day_bars = self._day_bars.get(symbol, [])
        if len(day_bars) < self._min_bars:
            return 0, 0
        # 用当前 bar 之前的 day_bars 计算 HOD/LOD
        prev_bars = day_bars[:-1] if len(day_bars) > 1 else day_bars
        hod = indicators.high_of_day(prev_bars)
        lod = indicators.low_of_day(prev_bars)
        return hod, lod
