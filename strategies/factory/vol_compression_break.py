"""#14 波动压缩突破 — ATR百分位低位后的突破"""
from __future__ import annotations
from core.events import Bar
from strategies.bases.breakout_base import BreakoutBase
from strategies.bases import indicators


class VolCompressionStrategy(BreakoutBase):
    strategy_id = "vol_compression_break"
    mechanism = "breakout"

    def __init__(self, symbols, event_queue, params):
        super().__init__(symbols, event_queue, params)
        self._atr_period = params.get("atr_period", 14)
        self._lookback = params.get("compression_lookback", 50)
        self._percentile_threshold = params.get("compression_percentile", 0.25)
        self._range_bars = params.get("range_bars", 10)

    @property
    def name(self):
        sym = self.symbols[0].lower() if self.symbols else "unknown"
        return f"vol_compression_break_{sym}_5min"

    def detect_level(self, symbol, bars):
        if len(bars) < self._lookback:
            return 0, 0
        # 只在波动压缩时才返回有效水平
        pct = indicators.atr_percentile(bars, self._atr_period, self._lookback)
        if pct > self._percentile_threshold:
            return 0, 0  # 波动未压缩，不交易
        recent = bars[-self._range_bars:]
        return max(b.high for b in recent), min(b.low for b in recent)
