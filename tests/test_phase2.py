"""
tests/test_phase2.py — 阶段二核心组件测试

覆盖：
  - PositionSizer
  - BasicRiskManager（风控逻辑）
  - SimulatedExecutionHandler（模拟成交）
  - BacktestEngine（事件流完整性）
  - ORBStrategy（信号逻辑）

全部不连 IB，使用 MockDataHandler 和内存数据。
"""
from __future__ import annotations

from datetime import datetime, timezone, timedelta
from queue import Queue

import pytest

from core.events import (
    Bar, DataEvent, FillEvent, OrderEvent, OrderSide,
    OrderType, SignalEvent, TimeFrame,
)
from risk.position_sizer import size_by_risk
from tests.conftest import (
    MockExecutionHandler, MockDataHandler,
    make_bar, make_bar_series,
)


# ============================================================
# 最小化配置 fixture
# ============================================================

@pytest.fixture
def config() -> dict:
    return {
        "account": {"initial_equity": 100_000.0},
        "backtest": {
            "commission_per_contract": 2.05,
            "slippage_ticks": 1,
        },
        "risk": {
            "max_risk_per_trade":     0.005,
            "max_daily_loss":         0.06,
            "max_consecutive_losses": 2,
            "max_trades_per_day":     6,
        },
        "contract_specs": {
            "MES": {"tick_size": 0.25, "tick_value": 1.25,
                    "min_quantity": 1, "max_quantity": 20},
        },
        "symbols": {
            "futures": [{"symbol": "MES", "tick_size": 0.25,
                         "tick_value": 1.25, "min_quantity": 1, "max_quantity": 20}],
            "etf": [], "indices": [],
        },
    }


# ============================================================
# PositionSizer 测试
# ============================================================

class TestPositionSizer:
    def test_basic_sizing(self):
        # equity=100k, risk=0.5%, stop=4 ticks × $1.25=$5/tick
        # risk_budget = 500, stop_ticks=4, cost_per_ct = 4×1.25 + (2.05×2 + 1×1.25×2) = 5 + 6.6 = 11.6
        qty = size_by_risk(100_000, 0.005, 1.0, 0.25, 1.25, 2.05, 1)
        assert qty >= 1

    def test_zero_stop_returns_zero(self):
        assert size_by_risk(100_000, 0.005, 0, 0.25, 1.25, 2.05, 1) == 0

    def test_negative_stop_returns_zero(self):
        assert size_by_risk(100_000, 0.005, -1, 0.25, 1.25, 2.05, 1) == 0

    def test_max_qty_respected(self):
        # 极大 equity，结果应被 max_qty 截断
        qty = size_by_risk(10_000_000, 0.005, 1.0, 0.25, 1.25, 2.05, 1,
                           min_qty=1, max_qty=5)
        assert qty == 5

    def test_min_qty_respected(self):
        # 极小 equity 且风险预算不足一手时应返回 0（风控拒绝开仓）
        qty = size_by_risk(100, 0.005, 100, 0.25, 1.25, 2.05, 1,
                           min_qty=1, max_qty=10)
        assert qty == 0

    def test_min_qty_clamp(self):
        # equity 足以开仓但计算结果 < min_qty 时，应 clamp 到 min_qty
        qty = size_by_risk(50000, 0.005, 5, 0.25, 1.25, 2.05, 1,
                           min_qty=2, max_qty=10)
        assert qty >= 2


# ============================================================
# SimulatedExecutionHandler 测试
# ============================================================

class TestSimulatedExecution:
    def test_market_order_fills(self, config: dict):
        q      = Queue()
        exec_  = MockExecutionHandler(q)
        exec_.connect()
        order  = OrderEvent(symbol="MES", side=OrderSide.BUY,
                            quantity=2, order_type=OrderType.MARKET, strategy="test")
        exec_.execute_order(order)
        assert exec_.fill_count() == 1
        fill = exec_.last_fill()
        assert fill.symbol   == "MES"
        assert fill.quantity == 2
        assert fill.side     == OrderSide.BUY

    def test_fill_event_pushed_to_queue(self, config: dict):
        q     = Queue()
        exec_ = MockExecutionHandler(q)
        exec_.connect()
        order = OrderEvent(symbol="MES", side=OrderSide.BUY,
                           quantity=1, order_type=OrderType.MARKET, strategy="test")
        exec_.execute_order(order)
        assert not q.empty()
        event = q.get_nowait()
        assert isinstance(event, FillEvent)

    def test_position_tracking(self, config: dict):
        q     = Queue()
        exec_ = MockExecutionHandler(q)
        exec_.connect()
        exec_.execute_order(OrderEvent(symbol="MES", side=OrderSide.BUY,
                                       quantity=3, order_type=OrderType.MARKET, strategy="t"))
        assert exec_.get_positions().get("MES") == 3


# ============================================================
# BasicRiskManager 测试
# ============================================================

class TestBasicRiskManager:
    def _make_rm(self, config: dict, queue: Queue):
        from execution.simulated_execution import SimulatedExecutionHandler
        from risk.risk_manager import BasicRiskManager

        exec_ = SimulatedExecutionHandler(queue, config, initial_equity=100_000)
        exec_.connect()
        exec_.update_price("MES", 5000.0)

        rm = BasicRiskManager(queue, config, execution_handler=exec_)
        return rm, exec_

    def test_valid_signal_produces_order(self, config: dict):
        q    = Queue()
        rm, _ = self._make_rm(config, q)
        sig  = SignalEvent(symbol="MES", side=OrderSide.BUY,
                           stop_loss=4990.0, strategy="orb")
        rm.on_signal(sig)
        # 队列中应有一个 OrderEvent
        assert not q.empty()
        event = q.get_nowait()
        assert isinstance(event, OrderEvent)
        assert event.quantity >= 1

    def test_daily_trade_limit_blocks(self, config: dict):
        q    = Queue()
        rm, _ = self._make_rm(config, q)
        # 消耗完每日交易次数
        rm.state.daily_trades = 6
        sig = SignalEvent(symbol="MES", side=OrderSide.BUY,
                          stop_loss=4990.0, strategy="orb")
        rm.on_signal(sig)
        assert q.empty()  # 被拦截

    def test_consecutive_loss_blocks(self, config: dict):
        q    = Queue()
        rm, _ = self._make_rm(config, q)
        rm.state.consecutive_losses = 2
        sig = SignalEvent(symbol="MES", side=OrderSide.BUY,
                          stop_loss=4990.0, strategy="orb")
        rm.on_signal(sig)
        assert q.empty()

    def test_daily_loss_limit_blocks(self, config: dict):
        q    = Queue()
        rm, exec_ = self._make_rm(config, q)
        # 模拟日内亏损超过 6%
        rm.state.daily_pnl = -7000.0  # > 6% × 100k
        sig = SignalEvent(symbol="MES", side=OrderSide.BUY,
                          stop_loss=4990.0, strategy="orb")
        rm.on_signal(sig)
        assert q.empty()

    def test_session_reset(self, config: dict):
        q    = Queue()
        rm, _ = self._make_rm(config, q)
        rm.state.daily_trades       = 6
        rm.state.consecutive_losses = 2
        rm.state.daily_pnl          = -7000.0
        rm.on_session_start("2025-01-03")
        assert rm.state.daily_trades       == 0
        assert rm.state.consecutive_losses == 0
        assert rm.state.daily_pnl          == 0.0


# ============================================================
# BacktestEngine 事件流测试
# ============================================================

class TestBacktestEngine:
    def _build_engine(self, config: dict, bars: list[Bar]):
        from execution.simulated_execution import SimulatedExecutionHandler
        from risk.risk_manager import BasicRiskManager
        from portfolio.portfolio import BasicPortfolio
        from backtest.engine import BacktestEngine
        from strategies.orb import ORBStrategy

        q     = Queue()
        data  = MockDataHandler(symbols=["MES"], bars=bars, event_queue=q)

        exec_ = SimulatedExecutionHandler(q, config, initial_equity=100_000)
        exec_.connect()

        rm    = BasicRiskManager(q, config, execution_handler=exec_)
        port  = BasicPortfolio(100_000, config,
                               risk_manager=rm, execution_handler=exec_)

        orb_params = {
            "orb_window_minutes": 15,
            "breakout_buffer_pct": 0.05,
            "volume_filter_enabled": False,  # 测试时关闭成交量过滤
            "partial_tp_risk_ratio": 1.5,
            "stop_style": "midline_or_fraction",
            "stop_fraction_width": 0.5,
            "timeframe": "1min",
        }
        strat = ORBStrategy(["MES"], q, orb_params)

        engine = BacktestEngine(
            data_handler      = data,
            strategies        = [strat],
            risk_manager      = rm,
            execution_handler = exec_,
            portfolio         = port,
            show_progress     = False,
        )
        return engine, port, exec_

    def test_engine_runs_without_error(self, config: dict):
        bars   = make_bar_series(symbol="MES", n=100)
        engine, port, _ = self._build_engine(config, bars)
        engine.run()  # 不报错即通过

    def test_equity_curve_populated(self, config: dict):
        bars   = make_bar_series(symbol="MES", n=100)
        engine, port, _ = self._build_engine(config, bars)
        engine.run()
        assert len(port.get_equity_curve()) > 0

    def test_all_bars_processed(self, config: dict):
        bars   = make_bar_series(symbol="MES", n=50)
        engine, port, _ = self._build_engine(config, bars)
        engine.run()
        assert engine._bar_count == 50


# ============================================================
# ORBStrategy 信号逻辑测试
# ============================================================

class TestORBStrategy:
    def _make_strategy(self, queue: Queue) -> "ORBStrategy":
        from strategies.orb import ORBStrategy
        params = {
            "orb_window_minutes": 15,
            "breakout_buffer_pct": 0.0,   # 无缓冲，便于测试
            "volume_filter_enabled": False,
            "partial_tp_risk_ratio": 1.5,
            "stop_style": "midline_or_fraction",
            "stop_fraction_width": 0.5,
            "timeframe": "1min",
        }
        return ORBStrategy(["MES"], queue, params)

    def _make_et_bar(self, hour: int, minute: int,
                     close: float, high: float = None, low: float = None,
                     volume: float = 1000.0) -> Bar:
        """创建美东时间指定时刻的 K 线"""
        import pytz
        ET = pytz.timezone("America/New_York")
        ts = ET.localize(datetime(2025, 1, 2, hour, minute, 0))
        return Bar(
            symbol="MES", timestamp=ts,
            open=close - 1, high=high or close + 2,
            low=low or close - 2, close=close,
            volume=volume, timeframe="1min",
        )

    def test_no_signal_during_orb_window(self):
        q    = Queue()
        strat = self._make_strategy(q)
        # 09:30 ~ 09:44 是建立区间期，不发信号
        for minute in range(30, 45):
            bar = self._make_et_bar(9, minute, close=5000.0,
                                    high=5010.0, low=4990.0)
            event = DataEvent()
            event.add_bar(bar)
            strat._update_bar_buffer(event)
            strat.on_bar(event)
        assert q.empty()

    def test_long_signal_on_upside_breakout(self):
        q     = Queue()
        strat = self._make_strategy(q)

        # 建立区间：9:30~9:44，High=5010，Low=4990
        for minute in range(30, 45):
            bar = self._make_et_bar(9, minute, close=5000.0,
                                    high=5010.0, low=4990.0)
            event = DataEvent()
            event.add_bar(bar)
            strat._update_bar_buffer(event)
            strat.on_bar(event)

        # 9:45 突破高点
        bar = self._make_et_bar(9, 45, close=5015.0, high=5020.0, low=5010.0)
        event = DataEvent()
        event.add_bar(bar)
        strat._update_bar_buffer(event)
        strat.on_bar(event)

        assert not q.empty()
        sig: SignalEvent = q.get_nowait()
        assert sig.side == OrderSide.BUY
        assert sig.stop_loss < 5015.0
        assert sig.take_profit > 5015.0

    def test_short_signal_on_downside_breakout(self):
        q     = Queue()
        strat = self._make_strategy(q)

        for minute in range(30, 45):
            bar = self._make_et_bar(9, minute, close=5000.0,
                                    high=5010.0, low=4990.0)
            event = DataEvent()
            event.add_bar(bar)
            strat._update_bar_buffer(event)
            strat.on_bar(event)

        # 9:45 跌破低点
        bar = self._make_et_bar(9, 45, close=4985.0, high=4992.0, low=4980.0)
        event = DataEvent()
        event.add_bar(bar)
        strat._update_bar_buffer(event)
        strat.on_bar(event)

        assert not q.empty()
        sig: SignalEvent = q.get_nowait()
        assert sig.side == OrderSide.SELL
        assert sig.stop_loss > 4985.0

    def test_only_one_signal_per_day(self):
        q     = Queue()
        strat = self._make_strategy(q)

        for minute in range(30, 45):
            bar = self._make_et_bar(9, minute, close=5000.0,
                                    high=5010.0, low=4990.0)
            event = DataEvent()
            event.add_bar(bar)
            strat._update_bar_buffer(event)
            strat.on_bar(event)

        # 连续两根突破 K 线
        for minute in [45, 46]:
            bar = self._make_et_bar(9, minute, close=5015.0)
            event = DataEvent()
            event.add_bar(bar)
            strat._update_bar_buffer(event)
            strat.on_bar(event)

        signals = []
        while not q.empty():
            signals.append(q.get_nowait())
        assert len(signals) == 1  # 只有一个信号

    def test_no_signal_after_no_entry_time(self):
        q     = Queue()
        strat = self._make_strategy(q)

        for minute in range(30, 45):
            bar = self._make_et_bar(9, minute, close=5000.0,
                                    high=5010.0, low=4990.0)
            event = DataEvent()
            event.add_bar(bar)
            strat._update_bar_buffer(event)
            strat.on_bar(event)

        # 15:46 之后不开仓
        bar = self._make_et_bar(15, 46, close=5015.0)
        event = DataEvent()
        event.add_bar(bar)
        strat._update_bar_buffer(event)
        strat.on_bar(event)

        assert q.empty()

    def test_session_reset(self):
        q     = Queue()
        strat = self._make_strategy(q)
        strat._orb_formed    = True
        strat._signal_fired  = True
        strat.on_session_start("2025-01-03")
        assert strat._orb_formed   is False
        assert strat._signal_fired is False
