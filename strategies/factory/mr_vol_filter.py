"""#18 均值回归+波动率过滤 — 布林带回归，仅在低波动时交易"""
from __future__ import annotations
from core.events import Bar
from strategies.bases.mean_reversion_base import MeanReversionBase
from strategies.bases import indicators


class MRVolFilterStrategy(MeanReversionBase):
    strategy_id = "mr_vol_filter"
    mechanism = "mean_reversion"

    def __init__(self, symbols, event_queue, params):
        super().__init__(symbols, event_queue, params)
        self._bb_period = params.get("bb_period", 20)
        self._bb_mult = params.get("bb_mult", 2.0)
        self._atr_period = params.get("atr_period", 14)
        self._vol_percentile_max = params.get("vol_percentile_max", 0.5)

    @property
    def name(self):
        sym = self.symbols[0].lower() if self.symbols else "unknown"
        return f"mr_vol_filter_{sym}_5min"

    def compute_mean(self, symbol, bars):
        closes = [b.close for b in bars]
        s = indicators.sma(closes, self._bb_period)
        return s[-1] if s[-1] is not None else 0.0

    def compute_bands(self, symbol, bars):
        closes = [b.close for b in bars]
        if len(closes) < self._bb_period:
            return 0.0, 0.0
        upper, mid, lower = indicators.bollinger_bands(closes, self._bb_period, self._bb_mult)
        u, l = upper[-1], lower[-1]
        if u is None or l is None:
            return 0.0, 0.0
        # 波动率过滤: 仅低波动时交易
        if len(bars) > self._atr_period + 50:
            pct = indicators.atr_percentile(bars, self._atr_period, 50)
            if pct > self._vol_percentile_max:
                return 0.0, 0.0  # 高波动，不交易
        return u, l
