"""#12 前日高低扫掠 — 价格突破前日高低点后回收"""
from __future__ import annotations
from core.events import Bar
from strategies.bases.liquidity_base import LiquidityBase
from strategies.bases import indicators


class PDHSweepStrategy(LiquidityBase):
    strategy_id = "pdh_sweep"
    mechanism = "liquidity"

    @property
    def name(self):
        sym = self.symbols[0].lower() if self.symbols else "unknown"
        return f"pdh_sweep_{sym}_5min"

    def detect_liquidity_level(self, symbol, bars):
        if len(bars) < 20:
            return []
        pdh, pdl = indicators.prev_day_high_low(bars)
        levels = []
        if pdh > 0:
            levels.append(pdh)
        if pdl > 0:
            levels.append(pdl)
        return levels

    def detect_sweep(self, bar, level, direction):
        if direction == "up":
            return bar.high > level and bar.close < level
        return bar.low < level and bar.close > level
