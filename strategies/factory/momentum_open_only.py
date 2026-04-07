"""#17 开盘动量 — 仅在开盘首30分钟交易动量"""
from __future__ import annotations
from core.events import Bar
from strategies.bases.breakout_base import BreakoutBase
from strategies.bases import indicators


class MomentumOpenOnlyStrategy(BreakoutBase):
    strategy_id = "momentum_open_only"
    mechanism = "breakout"

    def __init__(self, symbols, event_queue, params):
        super().__init__(symbols, event_queue, params)
        self._gap_threshold = params.get("gap_threshold", 0.005)

    @property
    def name(self):
        sym = self.symbols[0].lower() if self.symbols else "unknown"
        return f"momentum_open_only_{sym}_5min"

    def detect_level(self, symbol, bars):
        day_bars = self._day_bars.get(symbol, [])
        if len(day_bars) < 2 or len(bars) < 20:
            return 0, 0
        # 用前一日收盘和今日开盘构建水平
        pdh, pdl = indicators.prev_day_high_low(bars)
        if pdh <= 0:
            return 0, 0
        return pdh, pdl

    def confirm_breakout(self, bar, direction, level):
        # 仅在早盘前6根bar（30分钟）内确认
        day_bars = self._day_bars.get(bar.symbol, [])
        return len(day_bars) <= 6
