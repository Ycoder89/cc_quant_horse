"""#3 ORB假突破 — 开盘区间假突破反转"""
from __future__ import annotations
from core.events import Bar
from strategies.bases.liquidity_base import LiquidityBase
from strategies.bases import indicators


class ORBFakeBreakStrategy(LiquidityBase):
    strategy_id = "orb_fake_break"
    mechanism = "liquidity"

    def __init__(self, symbols, event_queue, params):
        super().__init__(symbols, event_queue, params)
        self._or_minutes = params.get("or_minutes", 15)
        self._or_high: dict[str, float] = {}
        self._or_low: dict[str, float] = {}
        self._or_formed: dict[str, bool] = {s: False for s in symbols}

    @property
    def name(self):
        sym = self.symbols[0].lower() if self.symbols else "unknown"
        return f"orb_fake_break_{sym}_5min"

    def on_session_start(self, date):
        super().on_session_start(date)
        for s in self.symbols:
            self._or_formed[s] = False
            self._or_high[s] = 0
            self._or_low[s] = 0

    def detect_liquidity_level(self, symbol, bars):
        day_bars = self._day_bars.get(symbol, [])
        if not day_bars:
            return []
        if not self._or_formed.get(symbol, False):
            h, l = indicators.opening_range(day_bars, self._or_minutes)
            if len(day_bars) >= max(1, self._or_minutes // 5):
                elapsed = (day_bars[-1].timestamp - day_bars[0].timestamp).total_seconds() / 60
                if elapsed >= self._or_minutes:
                    self._or_formed[symbol] = True
                    self._or_high[symbol] = h
                    self._or_low[symbol] = l
        h = self._or_high.get(symbol, 0)
        l = self._or_low.get(symbol, 0)
        levels = []
        if h > 0:
            levels.append(h)
        if l > 0:
            levels.append(l)
        return levels

    def detect_sweep(self, bar, level, direction):
        # 向上假突破: high > level 但 close < level（回收）
        if direction == "up":
            return bar.high > level and bar.close < level
        # 向下假突破: low < level 但 close > level
        return bar.low < level and bar.close > level
