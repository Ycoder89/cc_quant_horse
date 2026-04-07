"""#2 ORB+放量确认 — 开盘区间突破需成交量放大"""
from __future__ import annotations
from core.events import Bar
from strategies.bases.breakout_base import BreakoutBase
from strategies.bases import indicators


class ORBVolumeStrategy(BreakoutBase):
    strategy_id = "orb_volume"
    mechanism = "breakout"

    def __init__(self, symbols, event_queue, params):
        super().__init__(symbols, event_queue, params)
        self._or_minutes = params.get("or_minutes", 15)
        self._vol_mult = params.get("vol_mult", 1.5)
        self._or_high: dict[str, float] = {}
        self._or_low: dict[str, float] = {}
        self._or_formed: dict[str, bool] = {s: False for s in symbols}

    @property
    def name(self):
        sym = self.symbols[0].lower() if self.symbols else "unknown"
        return f"orb_volume_{sym}_5min"

    def on_session_start(self, date):
        super().on_session_start(date)
        for s in self.symbols:
            self._or_formed[s] = False
            self._or_high[s] = 0
            self._or_low[s] = 0

    def detect_level(self, symbol, bars):
        day_bars = self._day_bars.get(symbol, [])
        if not day_bars:
            return 0, 0
        if not self._or_formed.get(symbol, False):
            h, l = indicators.opening_range(day_bars, self._or_minutes)
            elapsed = (day_bars[-1].timestamp - day_bars[0].timestamp).total_seconds() / 60 if len(day_bars) > 1 else 0
            if elapsed >= self._or_minutes:
                self._or_formed[symbol] = True
                self._or_high[symbol] = h
                self._or_low[symbol] = l
        return self._or_high.get(symbol, 0), self._or_low.get(symbol, 0)

    def confirm_breakout(self, bar, direction, level):
        all_bars = self.bars(bar.symbol) if hasattr(bar, 'symbol') else []
        if len(all_bars) < 10:
            return True
        return indicators.volume_ratio(all_bars, 9) >= self._vol_mult
