"""MechanismBase 单元测试 — regime/time/EOD/R-exit"""
import pytest
from datetime import datetime, time, timezone
from queue import Queue
from core.events import Bar, DataEvent, SignalEvent, OrderSide, TimeFrame


def make_event(symbol="SPY", close=100.0, ts=None, volume=1000.0):
    if ts is None:
        ts = datetime(2025, 6, 15, 10, 0, tzinfo=timezone.utc)
    bar = Bar(symbol, ts, close, close+1, close-1, close, volume, "5min")
    evt = DataEvent()
    evt.add_bar(bar)
    return evt


class TestRegimeFilter:
    def _make_strategy(self, allowed_regimes, regime_map):
        from strategies.bases.mechanism_base import MechanismBase
        class DummyStrat(MechanismBase):
            strategy_id = "dummy_test"
            mechanism = "breakout"
            @property
            def name(self):
                return "dummy_test_spy_5min"
            def _generate_signal(self, symbol, bar, bars):
                return SignalEvent(symbol=symbol, side=OrderSide.BUY,
                                  stop_loss=bar.close - 2)
        q = Queue()
        params = {
            "allowed_regimes": allowed_regimes,
            "regime_daily_map": regime_map,
            "time_start": "09:30",
            "time_end": "16:00",
            "force_close_time": "15:45",
        }
        return DummyStrat(symbols=["SPY"], event_queue=q, params=params), q

    def test_regime_allowed_emits_signal(self):
        strat, q = self._make_strategy(
            ["TRENDING_UP"], {"2025-06-15": "TRENDING_UP"}
        )
        strat.on_session_start("2025-06-15")
        event = make_event(ts=datetime(2025, 6, 15, 14, 30, tzinfo=timezone.utc))
        strat.on_bar(event)
        signals = []
        while not q.empty():
            signals.append(q.get())
        assert any(s.type.value == "SIGNAL" for s in signals)

    def test_regime_blocked_no_signal(self):
        strat, q = self._make_strategy(
            ["RANGING"], {"2025-06-15": "TRENDING_UP"}
        )
        strat.on_session_start("2025-06-15")
        event = make_event(ts=datetime(2025, 6, 15, 14, 30, tzinfo=timezone.utc))
        strat.on_bar(event)
        signals = []
        while not q.empty():
            signals.append(q.get())
        assert not any(s.type.value == "SIGNAL" for s in signals)

    def test_no_regime_map_allows_all(self):
        strat, q = self._make_strategy(["TRENDING_UP"], {})
        strat.on_session_start("2025-06-15")
        event = make_event(ts=datetime(2025, 6, 15, 14, 30, tzinfo=timezone.utc))
        strat.on_bar(event)
        signals = []
        while not q.empty():
            signals.append(q.get())
        # 无 regime 数据时默认放行
        assert any(s.type.value == "SIGNAL" for s in signals)


class TestTimeFilter:
    def _make_strategy(self, time_start, time_end):
        from strategies.bases.mechanism_base import MechanismBase
        class DummyStrat(MechanismBase):
            strategy_id = "dummy_test"
            mechanism = "breakout"
            @property
            def name(self):
                return "dummy_test_spy_5min"
            def _generate_signal(self, symbol, bar, bars):
                return SignalEvent(symbol=symbol, side=OrderSide.BUY,
                                  stop_loss=bar.close - 2)
        q = Queue()
        params = {
            "time_start": time_start,
            "time_end": time_end,
            "force_close_time": "15:45",
        }
        return DummyStrat(symbols=["SPY"], event_queue=q, params=params), q

    def test_within_window_emits(self):
        strat, q = self._make_strategy("10:00", "14:00")
        strat.on_session_start("2025-06-15")
        event = make_event(ts=datetime(2025, 6, 15, 16, 0, tzinfo=timezone.utc))  # 12:00 ET
        strat.on_bar(event)
        signals = []
        while not q.empty():
            signals.append(q.get())
        assert any(s.type.value == "SIGNAL" for s in signals)

    def test_outside_window_no_signal(self):
        strat, q = self._make_strategy("10:00", "11:00")
        strat.on_session_start("2025-06-15")
        # 15:00 ET = 19:00 UTC (EDT offset = -4)
        event = make_event(ts=datetime(2025, 6, 15, 19, 0, tzinfo=timezone.utc))
        strat.on_bar(event)
        signals = []
        while not q.empty():
            signals.append(q.get())
        signal_events = [s for s in signals if s.type.value == "SIGNAL"]
        assert len(signal_events) == 0


class TestEODClose:
    def _make_positioned_strategy(self):
        from strategies.bases.mechanism_base import MechanismBase
        class DummyStrat(MechanismBase):
            strategy_id = "dummy_test"
            mechanism = "breakout"
            @property
            def name(self):
                return "dummy_test_spy_5min"
            def _generate_signal(self, symbol, bar, bars):
                return None  # 不主动发信号
        q = Queue()
        params = {
            "time_start": "09:30",
            "time_end": "16:00",
            "force_close_time": "15:45",
        }
        strat = DummyStrat(symbols=["SPY"], event_queue=q, params=params)
        strat._position["SPY"] = 1  # 模拟持有多头
        return strat, q

    def test_eod_emits_close_signal(self):
        strat, q = self._make_positioned_strategy()
        strat.on_session_start("2025-06-15")
        # 15:45 ET = 19:45 UTC (EDT)
        event = make_event(ts=datetime(2025, 6, 15, 19, 45, tzinfo=timezone.utc))
        strat.on_bar(event)
        signals = []
        while not q.empty():
            signals.append(q.get())
        close_signals = [s for s in signals if s.type.value == "SIGNAL" and s.side == OrderSide.SELL]
        assert len(close_signals) >= 1


class TestRMultiple:
    def test_calc_take_profit_long(self):
        from strategies.bases.mechanism_base import MechanismBase
        class DummyStrat(MechanismBase):
            strategy_id = "dummy_test"
            mechanism = "breakout"
            @property
            def name(self):
                return "dummy_test_spy_5min"
            def _generate_signal(self, symbol, bar, bars):
                return None
        q = Queue()
        params = {"tp_ratio": 2.0, "time_start": "09:30", "time_end": "16:00", "force_close_time": "15:45"}
        strat = DummyStrat(symbols=["SPY"], event_queue=q, params=params)
        # entry=100, stop=98 → R=2, TP = 100 + 2*2 = 104
        tp = strat.calc_take_profit(100.0, 98.0, OrderSide.BUY)
        assert abs(tp - 104.0) < 0.01

    def test_calc_take_profit_short(self):
        from strategies.bases.mechanism_base import MechanismBase
        class DummyStrat(MechanismBase):
            strategy_id = "dummy_test"
            mechanism = "breakout"
            @property
            def name(self):
                return "dummy_test_spy_5min"
            def _generate_signal(self, symbol, bar, bars):
                return None
        q = Queue()
        params = {"tp_ratio": 2.0, "time_start": "09:30", "time_end": "16:00", "force_close_time": "15:45"}
        strat = DummyStrat(symbols=["SPY"], event_queue=q, params=params)
        # entry=100, stop=102 → R=2, TP = 100 - 2*2 = 96
        tp = strat.calc_take_profit(100.0, 102.0, OrderSide.SELL)
        assert abs(tp - 96.0) < 0.01
