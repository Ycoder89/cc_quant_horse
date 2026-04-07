"""
tests/test_core_events.py — core/events.py 基础测试

验收标准：pytest tests/ 全部通过，无需 IB 连接
"""
from datetime import datetime
from core.events import (
    Bar, DataEvent, SignalEvent, OrderEvent, FillEvent,
    EventType, OrderSide, OrderType, TimeFrame,
)
from tests.conftest import make_bar, make_bar_series


class TestBar:
    def test_bar_creation(self):
        bar = make_bar()
        assert bar.symbol == "MES"
        assert bar.high >= bar.low
        assert bar.timeframe == TimeFrame.MIN1.value

    def test_bar_range(self):
        bar = make_bar(high=5010, low=4990)
        assert bar.range == 20.0

    def test_bar_body(self):
        bar = make_bar(open=5000, close=5005)
        assert bar.body == 5.0

    def test_bar_repr(self):
        bar = make_bar()
        assert "MES" in repr(bar)
        assert "1min" in repr(bar)


class TestDataEvent:
    def test_add_bar(self):
        event = DataEvent()
        bar = make_bar(symbol="MES")
        event.add_bar(bar)
        assert "MES" in event.bars
        assert event.bars["MES"] == bar

    def test_event_type(self):
        event = DataEvent()
        assert event.type == EventType.DATA


class TestSignalEvent:
    def test_defaults(self):
        sig = SignalEvent(symbol="MES", side=OrderSide.BUY, strategy="orb")
        assert sig.type == EventType.SIGNAL
        assert sig.strength == 1.0
        assert sig.stop_loss is None

    def test_with_stop_loss(self):
        sig = SignalEvent(symbol="MES", side=OrderSide.BUY, stop_loss=4980.0)
        assert sig.stop_loss == 4980.0


class TestFillEvent:
    def test_net_cost_buy(self):
        fill = FillEvent(symbol="MES", side=OrderSide.BUY,
                         quantity=2, fill_price=5000.0, commission=4.10)
        # 买入：2 × 5000 + 4.10 = 10004.10
        assert fill.net_cost == 10004.10

    def test_net_cost_sell(self):
        fill = FillEvent(symbol="MES", side=OrderSide.SELL,
                         quantity=2, fill_price=5000.0, commission=4.10)
        # 卖出：-2 × 5000 + 4.10 = -9995.90
        assert fill.net_cost == -9995.90


class TestBarSeries:
    def test_series_length(self):
        bars = make_bar_series(n=50)
        assert len(bars) == 50

    def test_series_timestamps_monotonic(self):
        bars = make_bar_series(n=10)
        for i in range(1, len(bars)):
            assert bars[i].timestamp > bars[i - 1].timestamp
