"""BreakoutBase 单元测试

新逻辑：ATR-based stops（不再用对面水平做止损）
"""
import pytest
from datetime import datetime, timedelta, timezone
from queue import Queue
from core.events import Bar, DataEvent, SignalEvent, OrderSide


def make_event(symbol, close, high, low, ts):
    bar = Bar(symbol, ts, close, high, low, close, 1000, "5min")
    evt = DataEvent()
    evt.add_bar(bar)
    return evt


class TestBreakoutBase:
    def _make_strategy(self, resistance=105.0, support=95.0):
        from strategies.bases.breakout_base import BreakoutBase

        class SimpleBreakout(BreakoutBase):
            strategy_id = "test_breakout"
            mechanism = "breakout"

            @property
            def name(self):
                return "test_breakout_spy_5min"

            def detect_level(self, symbol, bars):
                return resistance, support

            def confirm_breakout(self, bar, direction, level):
                return True

        q = Queue()
        params = {
            "time_start": "09:30", "time_end": "16:00",
            "force_close_time": "15:45",
            "tp_ratio": 2.0, "sl_ratio": 1.0,
            "bo_atr_stop_mult": 1.5,
            "bo_atr_period": 14,
            "bo_vol_confirm": False,
        }
        return SimpleBreakout(symbols=["SPY"], event_queue=q, params=params), q

    def _feed_bars(self, strat, n, close=100.0, high=101.0, low=99.0, start_min=0):
        """喂 n 根 bar 建立缓冲（需要 16+ 根来计算 ATR）"""
        base = datetime(2025, 6, 15, 14, 0, tzinfo=timezone.utc) + timedelta(minutes=start_min)
        for i in range(n):
            ts = base + timedelta(minutes=i * 5)
            strat.on_bar(make_event("SPY", close, high, low, ts))

    def _collect_signals(self, q):
        signals = []
        while not q.empty():
            signals.append(q.get())
        return [s for s in signals if hasattr(s, 'side')]

    def test_break_above_resistance_long(self):
        strat, q = self._make_strategy(resistance=105.0, support=95.0)
        strat.on_session_start("2025-06-15")
        self._feed_bars(strat, 18, close=100, high=101, low=99)
        # close=106 突破 resistance=105
        ts = datetime(2025, 6, 15, 15, 30, tzinfo=timezone.utc)
        strat.on_bar(make_event("SPY", 106, 107, 104, ts))
        sigs = self._collect_signals(q)
        buy = [s for s in sigs if s.side == OrderSide.BUY]
        assert len(buy) == 1
        # 止损应基于 ATR，不是 support=95
        assert buy[0].stop_loss > 95.0  # ATR-based stop 比 support 更近

    def test_break_below_support_short(self):
        strat, q = self._make_strategy(resistance=105.0, support=95.0)
        strat.on_session_start("2025-06-15")
        self._feed_bars(strat, 18, close=100, high=101, low=99)
        # close=94 跌破 support=95
        ts = datetime(2025, 6, 15, 15, 30, tzinfo=timezone.utc)
        strat.on_bar(make_event("SPY", 94, 96, 93, ts))
        sigs = self._collect_signals(q)
        sell = [s for s in sigs if s.side == OrderSide.SELL]
        assert len(sell) == 1
        # 止损应基于 ATR，不是 resistance=105
        assert sell[0].stop_loss < 105.0

    def test_no_break_no_signal(self):
        strat, q = self._make_strategy(resistance=105.0, support=95.0)
        strat.on_session_start("2025-06-15")
        self._feed_bars(strat, 25, close=100, high=101, low=99)
        sigs = self._collect_signals(q)
        assert len(sigs) == 0

    def test_atr_based_stop_distance(self):
        """验证止损距离 = ATR × bo_atr_stop_mult"""
        strat, q = self._make_strategy(resistance=105.0, support=95.0)
        strat.on_session_start("2025-06-15")
        # 喂 constant range bars: high=101, low=99 → TR=2 → ATR≈2
        self._feed_bars(strat, 18, close=100, high=101, low=99)
        ts = datetime(2025, 6, 15, 15, 30, tzinfo=timezone.utc)
        strat.on_bar(make_event("SPY", 106, 107, 104, ts))
        sigs = self._collect_signals(q)
        buy = [s for s in sigs if s.side == OrderSide.BUY]
        assert len(buy) == 1
        # ATR ≈ 2, mult=1.5, stop ≈ 106 - 3 = 103
        stop_dist = 106 - buy[0].stop_loss
        assert 2.0 < stop_dist < 5.0  # 合理范围

    def test_not_enough_bars_no_signal(self):
        """bar数不够计算ATR → 无信号"""
        strat, q = self._make_strategy(resistance=105.0, support=95.0)
        strat.on_session_start("2025-06-15")
        # 只喂5根bar（不够14+2=16根）
        self._feed_bars(strat, 5)
        ts = datetime(2025, 6, 15, 14, 25, tzinfo=timezone.utc)
        strat.on_bar(make_event("SPY", 106, 107, 104, ts))
        sigs = self._collect_signals(q)
        assert len(sigs) == 0
