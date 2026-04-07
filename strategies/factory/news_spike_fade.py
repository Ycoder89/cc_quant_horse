"""#20 放量脉冲消退 — 突然放量后价格回归均值"""
from __future__ import annotations
from core.events import Bar
from strategies.bases.mean_reversion_base import MeanReversionBase
from strategies.bases import indicators


class NewsSpikeeFadeStrategy(MeanReversionBase):
    strategy_id = "news_spike_fade"
    mechanism = "mean_reversion"

    def __init__(self, symbols, event_queue, params):
        super().__init__(symbols, event_queue, params)
        self._vol_spike_mult = params.get("vol_spike_mult", 3.0)
        self._atr_mult = params.get("atr_band_mult", 2.0)
        self._atr_period = params.get("atr_period", 14)

    @property
    def name(self):
        sym = self.symbols[0].lower() if self.symbols else "unknown"
        return f"news_spike_fade_{sym}_5min"

    def compute_mean(self, symbol, bars):
        closes = [b.close for b in bars]
        s = indicators.sma(closes, 20)
        return s[-1] if len(closes) >= 20 and s[-1] is not None else 0.0

    def compute_bands(self, symbol, bars):
        if len(bars) < self._atr_period + 2:
            return 0.0, 0.0
        # 仅在放量时返回有效bands
        if not indicators.volume_spike(bars, 9, self._vol_spike_mult):
            return 0.0, 0.0
        mean = self.compute_mean(symbol, bars)
        if mean <= 0:
            return 0.0, 0.0
        current_atr = indicators.atr(bars, self._atr_period)
        return mean + self._atr_mult * current_atr, mean - self._atr_mult * current_atr
