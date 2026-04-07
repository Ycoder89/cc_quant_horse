"""#9 动量爆发 — 短期动量突破前高"""
from __future__ import annotations
from core.events import Bar
from strategies.bases.breakout_base import BreakoutBase
from strategies.bases import indicators


class MomentumBurstStrategy(BreakoutBase):
    strategy_id = "momentum_burst"
    mechanism = "breakout"

    def __init__(self, symbols, event_queue, params):
        super().__init__(symbols, event_queue, params)
        self._lookback = params.get("lookback", 20)
        self._vol_mult = params.get("vol_mult", 1.5)

    @property
    def name(self):
        sym = self.symbols[0].lower() if self.symbols else "unknown"
        return f"momentum_burst_{sym}_5min"

    def detect_level(self, symbol, bars):
        if len(bars) < self._lookback:
            return 0, 0
        recent = bars[-self._lookback:]
        resistance = max(b.high for b in recent)
        support = min(b.low for b in recent)
        return resistance, support

    def confirm_breakout(self, bar, direction, level):
        all_bars = self.bars(bar.symbol) if hasattr(bar, 'symbol') else []
        if len(all_bars) < 10:
            return True
        return indicators.volume_spike(all_bars, 9, self._vol_mult)
