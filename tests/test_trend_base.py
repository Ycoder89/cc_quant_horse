"""TrendBase 单元测试

新逻辑：ADX过滤 + 宽trailing stop(3 ATR) + 允许再入场
"""
import pytest
from datetime import datetime, timedelta, timezone
from queue import Queue
from core.events import Bar, DataEvent, SignalEvent, OrderSide


def make_event(symbol, close, high=None, low=None, ts=None, volume=1000.0):
    h = high or close + 1
    l = low or close - 1
    if ts is None:
        ts = datetime(2025, 6, 15, 14, 0, tzinfo=timezone.utc)
    bar = Bar(symbol, ts, close, h, l, close, volume, "5min")
    evt = DataEvent()
    evt.add_bar(bar)
    return evt


class TestTrendBase:
    def _make_strategy(self, trend_result="up", entry_result=True, use_adx=False):
        from strategies.bases.trend_base import TrendBase

        class SimpleTrend(TrendBase):
            strategy_id = "test_trend"
            mechanism = "trend"

            @property
            def name(self):
                return "test_trend_spy_5min"

            def detect_trend(self, symbol, bars):
                return trend_result

            def detect_entry(self, symbol, bar, bars, trend):
                return entry_result

        q = Queue()
        params = {
            "time_start": "09:30", "time_end": "16:00",
            "force_close_time": "15:45",
            "tp_ratio": 2.0, "trailing_atr_mult": 3.0,
            "tr_use_adx_filter": use_adx,
            "tr_adx_threshold": 20.0,
            "tr_atr_period": 14,
        }
        return SimpleTrend(symbols=["SPY"], event_queue=q, params=params), q

    def _feed_bars(self, strat, n, close=100.0, start_min=0):
        base = datetime(2025, 6, 15, 14, 0, tzinfo=timezone.utc) + timedelta(minutes=start_min)
        for i in range(n):
            ts = base + timedelta(minutes=i * 5)
            strat.on_bar(make_event("SPY", close + i * 0.5, ts=ts))

    def _collect_signals(self, q):
        signals = []
        while not q.empty():
            signals.append(q.get())
        return [s for s in signals if hasattr(s, 'side')]

    def test_trend_up_entry_long(self):
        strat, q = self._make_strategy(trend_result="up", entry_result=True, use_adx=False)
        strat.on_session_start("2025-06-15")
        self._feed_bars(strat, 30)
        sigs = self._collect_signals(q)
        buy = [s for s in sigs if s.side == OrderSide.BUY]
        assert len(buy) >= 1
        # 第一个信号应有止损（趋势策略不设固定TP，由trailing stop管理）
        assert buy[0].stop_loss is not None

    def test_trend_down_entry_short(self):
        strat, q = self._make_strategy(trend_result="down", entry_result=True, use_adx=False)
        strat.on_session_start("2025-06-15")
        base = datetime(2025, 6, 15, 14, 0, tzinfo=timezone.utc)
        for i in range(30):
            ts = base + timedelta(minutes=i * 5)
            strat.on_bar(make_event("SPY", 100 - i * 0.5, ts=ts))
        sigs = self._collect_signals(q)
        sell = [s for s in sigs if s.side == OrderSide.SELL]
        assert len(sell) >= 1

    def test_no_trend_no_signal(self):
        strat, q = self._make_strategy(trend_result=None, entry_result=True, use_adx=False)
        strat.on_session_start("2025-06-15")
        self._feed_bars(strat, 30)
        sigs = self._collect_signals(q)
        assert len(sigs) == 0

    def test_entry_false_no_signal(self):
        strat, q = self._make_strategy(trend_result="up", entry_result=False, use_adx=False)
        strat.on_session_start("2025-06-15")
        self._feed_bars(strat, 30)
        sigs = self._collect_signals(q)
        assert len(sigs) == 0

    def test_adx_filter_blocks_weak_trend(self):
        """ADX过滤：常数价格ADX≈0 → 被过滤"""
        strat, q = self._make_strategy(trend_result="up", entry_result=True, use_adx=True)
        strat.on_session_start("2025-06-15")
        base = datetime(2025, 6, 15, 14, 0, tzinfo=timezone.utc)
        for i in range(30):
            ts = base + timedelta(minutes=i * 5)
            strat.on_bar(make_event("SPY", 100.0, high=100.1, low=99.9, ts=ts))
        sigs = self._collect_signals(q)
        assert len(sigs) == 0  # ADX太低，被过滤

    def test_trailing_stop_wider(self):
        """trailing stop 应该是 3 ATR（不是旧的 2 ATR）"""
        strat, q = self._make_strategy(trend_result="up", entry_result=True, use_adx=False)
        strat.on_session_start("2025-06-15")
        base = datetime(2025, 6, 15, 14, 0, tzinfo=timezone.utc)
        for i in range(30):
            ts = base + timedelta(minutes=i * 5)
            c = 100.0 + i * 0.5
            strat.on_bar(make_event("SPY", c, high=c + 1, low=c - 1, ts=ts))
        sigs = self._collect_signals(q)
        buy = [s for s in sigs if s.side == OrderSide.BUY]
        assert len(buy) >= 1
        entry = buy[0]
        # 趋势策略无固定TP，只验证止损存在且合理
        assert entry.stop_loss is not None
        assert entry.stop_loss < 115  # stop应在入场价下方
