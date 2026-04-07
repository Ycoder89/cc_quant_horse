"""MeanReversionBase 单元测试

新逻辑：反转确认模式
- 前一根 bar 收盘在带外 + 当前 bar 收回带内 → 入场
- RSI 过滤（可选）
"""
import pytest
from datetime import datetime, timedelta, timezone
from queue import Queue
from core.events import Bar, DataEvent, SignalEvent, OrderSide


def make_event(symbol, close, high=None, low=None, ts=None):
    h = high or close + 1
    l = low or close - 1
    if ts is None:
        ts = datetime(2025, 6, 15, 14, 0, tzinfo=timezone.utc)
    bar = Bar(symbol, ts, close, h, l, close, 1000, "5min")
    evt = DataEvent()
    evt.add_bar(bar)
    return evt


class TestMeanReversionBase:
    def _make_strategy(self, mean=100.0, upper=105.0, lower=95.0, use_rsi=False):
        from strategies.bases.mean_reversion_base import MeanReversionBase

        class SimpleMR(MeanReversionBase):
            strategy_id = "test_mr"
            mechanism = "mean_reversion"

            @property
            def name(self):
                return "test_mr_spy_5min"

            def compute_mean(self, symbol, bars):
                return mean

            def compute_bands(self, symbol, bars):
                return upper, lower

        q = Queue()
        params = {
            "time_start": "09:30", "time_end": "16:00",
            "force_close_time": "15:45",
            "sl_ratio": 1.0,
            "mr_use_rsi_filter": use_rsi,
        }
        return SimpleMR(symbols=["SPY"], event_queue=q, params=params), q

    def _feed_bars(self, strat, n, close=100.0, start_min=0):
        """喂 n 根 close=close 的 bar 建立缓冲"""
        base = datetime(2025, 6, 15, 14, 0, tzinfo=timezone.utc) + timedelta(minutes=start_min)
        for i in range(n):
            ts = base + timedelta(minutes=i * 5)
            strat.on_bar(make_event("SPY", close, ts=ts))

    def _collect_signals(self, q):
        signals = []
        while not q.empty():
            signals.append(q.get())
        return [s for s in signals if hasattr(s, 'side')]

    def test_reversal_below_lower_long(self):
        """反转确认：前bar在下轨外 → 当前bar回到带内 → 做多"""
        strat, q = self._make_strategy(mean=100.0, upper=105.0, lower=95.0)
        strat.on_session_start("2025-06-15")
        # 建立20根缓冲
        self._feed_bars(strat, 20, close=100.0)
        # bar 21: close=93 < lower=95（带外）— 不入场
        ts1 = datetime(2025, 6, 15, 15, 40, tzinfo=timezone.utc)
        strat.on_bar(make_event("SPY", 93, ts=ts1))
        sigs = self._collect_signals(q)
        assert len(sigs) == 0  # 仅在带外，不入场

        # bar 22: close=96 >= lower=95（回到带内）— 确认反转，做多
        ts2 = datetime(2025, 6, 15, 15, 45, tzinfo=timezone.utc)
        strat.on_bar(make_event("SPY", 96, ts=ts2))
        sigs = self._collect_signals(q)
        buy = [s for s in sigs if s.side == OrderSide.BUY]
        assert len(buy) == 1
        assert buy[0].take_profit == 100.0  # TP = mean

    def test_reversal_above_upper_short(self):
        """反转确认：前bar在上轨外 → 当前bar回到带内 → 做空"""
        strat, q = self._make_strategy(mean=100.0, upper=105.0, lower=95.0)
        strat.on_session_start("2025-06-15")
        self._feed_bars(strat, 20, close=100.0)
        # bar 21: close=107 > upper=105（带外）
        ts1 = datetime(2025, 6, 15, 15, 40, tzinfo=timezone.utc)
        strat.on_bar(make_event("SPY", 107, ts=ts1))
        sigs = self._collect_signals(q)
        assert len(sigs) == 0

        # bar 22: close=104 <= upper=105（回到带内）— 做空
        ts2 = datetime(2025, 6, 15, 15, 45, tzinfo=timezone.utc)
        strat.on_bar(make_event("SPY", 104, ts=ts2))
        sigs = self._collect_signals(q)
        sell = [s for s in sigs if s.side == OrderSide.SELL]
        assert len(sell) == 1
        assert sell[0].take_profit == 100.0

    def test_within_bands_no_signal(self):
        """价格始终在带内 → 无信号"""
        strat, q = self._make_strategy(mean=100.0, upper=105.0, lower=95.0)
        strat.on_session_start("2025-06-15")
        self._feed_bars(strat, 25, close=100.0)
        sigs = self._collect_signals(q)
        assert len(sigs) == 0

    def test_outside_band_no_reversal_no_signal(self):
        """价格跌破下轨但不回归 → 无信号"""
        strat, q = self._make_strategy(mean=100.0, upper=105.0, lower=95.0)
        strat.on_session_start("2025-06-15")
        self._feed_bars(strat, 20, close=100.0)
        # 连续两根都在带外
        ts1 = datetime(2025, 6, 15, 15, 40, tzinfo=timezone.utc)
        strat.on_bar(make_event("SPY", 93, ts=ts1))
        ts2 = datetime(2025, 6, 15, 15, 45, tzinfo=timezone.utc)
        strat.on_bar(make_event("SPY", 92, ts=ts2))
        sigs = self._collect_signals(q)
        assert len(sigs) == 0

    def test_first_bar_no_prev_no_signal(self):
        """第一根bar没有prev状态 → 无信号"""
        strat, q = self._make_strategy(mean=100.0, upper=105.0, lower=95.0)
        strat.on_session_start("2025-06-15")
        # 只喂20根normal bar + 1根带外 → prev有值但不在带外
        self._feed_bars(strat, 20, close=100.0)
        # 直接回到带内（prev没在带外）
        ts = datetime(2025, 6, 15, 15, 40, tzinfo=timezone.utc)
        strat.on_bar(make_event("SPY", 96, ts=ts))
        sigs = self._collect_signals(q)
        assert len(sigs) == 0
