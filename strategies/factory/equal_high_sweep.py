"""#11 等高点扫掠 — 检测双顶/双底水平被扫掉后反转"""
from __future__ import annotations
from core.events import Bar
from strategies.bases.liquidity_base import LiquidityBase
from strategies.bases import indicators


class EqualHighSweepStrategy(LiquidityBase):
    strategy_id = "equal_high_sweep"
    mechanism = "liquidity"

    def __init__(self, symbols, event_queue, params):
        super().__init__(symbols, event_queue, params)
        self._tolerance = params.get("equal_tolerance", 0.002)
        self._lookback = params.get("lookback", 30)

    @property
    def name(self):
        sym = self.symbols[0].lower() if self.symbols else "unknown"
        return f"equal_high_sweep_{sym}_5min"

    def detect_liquidity_level(self, symbol, bars):
        if len(bars) < self._lookback:
            return []
        recent = bars[-self._lookback:]
        highs = [b.high for b in recent]
        lows = [b.low for b in recent]
        eq_highs = indicators.equal_levels(highs, self._tolerance)
        eq_lows = indicators.equal_levels(lows, self._tolerance)
        return eq_highs + eq_lows

    def detect_sweep(self, bar, level, direction):
        if direction == "up":
            return bar.high > level and bar.close < level
        return bar.low < level and bar.close > level
