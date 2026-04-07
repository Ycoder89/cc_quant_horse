"""LiquidityBase 单元测试"""
import pytest
from datetime import datetime, timezone
from queue import Queue
from core.events import Bar, DataEvent, SignalEvent, OrderSide


def make_event(symbol, close, high, low, ts):
    bar = Bar(symbol, ts, close, high, low, close, 1000, "5min")
    evt = DataEvent()
    evt.add_bar(bar)
    return evt


class TestLiquidityBase:
    def _make_strategy(self, levels=None, sweep_up=False, sweep_down=False):
        from strategies.bases.liquidity_base import LiquidityBase
        _levels = levels or [105.0]

        class SimpleSweep(LiquidityBase):
            strategy_id = "test_sweep"
            mechanism = "liquidity"

            @property
            def name(self):
                return "test_sweep_spy_5min"

            def detect_liquidity_level(self, symbol, bars):
                return _levels

            def detect_sweep(self, bar, level, direction):
                if direction == "up":
                    return sweep_up
                return sweep_down

        q = Queue()
        params = {
            "time_start": "09:30", "time_end": "16:00",
            "force_close_time": "15:45",
            "sl_ratio": 1.0, "tp_ratio": 2.0,
        }
        return SimpleSweep(symbols=["SPY"], event_queue=q, params=params), q

    def test_sweep_up_short(self):
        """向上扫掉流动性后回收 → 做空"""
        strat, q = self._make_strategy(levels=[105.0], sweep_up=True)
        strat.on_session_start("2025-06-15")
        for i in range(5):
            ts = datetime(2025, 6, 15, 14, i*5, tzinfo=timezone.utc)
            strat.on_bar(make_event("SPY", 100, 101, 99, ts))
        # high=106 > level=105, sweep=True → 做空
        ts = datetime(2025, 6, 15, 14, 25, tzinfo=timezone.utc)
        strat.on_bar(make_event("SPY", 103, 106, 102, ts))
        signals = []
        while not q.empty():
            signals.append(q.get())
        sell = [s for s in signals if hasattr(s, 'side') and s.side == OrderSide.SELL]
        assert len(sell) == 1

    def test_sweep_down_long(self):
        """向下扫掉流动性后回收 → 做多"""
        strat, q = self._make_strategy(levels=[95.0], sweep_down=True)
        strat.on_session_start("2025-06-15")
        for i in range(5):
            ts = datetime(2025, 6, 15, 14, i*5, tzinfo=timezone.utc)
            strat.on_bar(make_event("SPY", 100, 101, 99, ts))
        # low=94 < level=95, sweep=True → 做多
        ts = datetime(2025, 6, 15, 14, 25, tzinfo=timezone.utc)
        strat.on_bar(make_event("SPY", 97, 98, 94, ts))
        signals = []
        while not q.empty():
            signals.append(q.get())
        buy = [s for s in signals if hasattr(s, 'side') and s.side == OrderSide.BUY]
        assert len(buy) == 1

    def test_no_sweep_no_signal(self):
        """价格未触及水平 → 无信号"""
        strat, q = self._make_strategy(levels=[105.0], sweep_up=False, sweep_down=False)
        strat.on_session_start("2025-06-15")
        for i in range(10):
            ts = datetime(2025, 6, 15, 14, i*5, tzinfo=timezone.utc)
            strat.on_bar(make_event("SPY", 100, 101, 99, ts))
        signals = []
        while not q.empty():
            signals.append(q.get())
        assert len([s for s in signals if hasattr(s, 'side')]) == 0

    def test_no_duplicate_sweep(self):
        strat, q = self._make_strategy(levels=[105.0], sweep_up=True)
        strat.on_session_start("2025-06-15")
        for i in range(5):
            ts = datetime(2025, 6, 15, 14, i*5, tzinfo=timezone.utc)
            strat.on_bar(make_event("SPY", 100, 101, 99, ts))
        # 两次 sweep
        for i in range(2):
            ts = datetime(2025, 6, 15, 14, (5+i)*5, tzinfo=timezone.utc)
            strat.on_bar(make_event("SPY", 103, 106, 102, ts))
        signals = []
        while not q.empty():
            signals.append(q.get())
        sell = [s for s in signals if hasattr(s, 'side') and s.side == OrderSide.SELL]
        assert len(sell) == 1
