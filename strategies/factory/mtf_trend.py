"""#19 多时间框架趋势 — 5min入场，内部聚合15min判断趋势"""
from __future__ import annotations
from typing import Optional
from core.events import Bar
from strategies.bases.trend_base import TrendBase
from strategies.bases import indicators


class MTFTrendStrategy(TrendBase):
    strategy_id = "mtf_trend"
    mechanism = "trend"

    def __init__(self, symbols, event_queue, params):
        super().__init__(symbols, event_queue, params)
        self._htf_bars_count = params.get("htf_aggregate", 3)  # 3×5min = 15min
        self._ema_fast = params.get("ema_fast", 9)
        self._ema_slow = params.get("ema_slow", 21)

    @property
    def name(self):
        sym = self.symbols[0].lower() if self.symbols else "unknown"
        return f"mtf_trend_{sym}_5min"

    def _aggregate_htf(self, bars: list[Bar]) -> list[Bar]:
        """将5min bar聚合为15min bar"""
        n = self._htf_bars_count
        if len(bars) < n:
            return []
        result = []
        for i in range(0, len(bars) - n + 1, n):
            chunk = bars[i:i+n]
            agg = Bar(
                symbol=chunk[0].symbol,
                timestamp=chunk[0].timestamp,
                open=chunk[0].open,
                high=max(b.high for b in chunk),
                low=min(b.low for b in chunk),
                close=chunk[-1].close,
                volume=sum(b.volume for b in chunk),
                timeframe="15min",
            )
            result.append(agg)
        return result

    def detect_trend(self, symbol, bars) -> Optional[str]:
        htf = self._aggregate_htf(bars)
        if len(htf) < self._ema_slow:
            return None
        closes = [b.close for b in htf]
        fast = indicators.ema(closes, self._ema_fast)
        slow = indicators.ema(closes, self._ema_slow)
        f, s = fast[-1], slow[-1]
        if f is None or s is None:
            return None
        if f > s:
            return "up"
        if f < s:
            return "down"
        return None

    def detect_entry(self, symbol, bar, bars, trend) -> bool:
        # 5min 级别回踩入场
        closes = [b.close for b in bars]
        if len(closes) < self._ema_fast:
            return False
        fast = indicators.ema(closes, self._ema_fast)
        f = fast[-1]
        if f is None:
            return False
        if trend == "up":
            return bar.close <= f * 1.002
        else:
            return bar.close >= f * 0.998
