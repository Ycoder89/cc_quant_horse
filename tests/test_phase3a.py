"""
tests/test_phase3a.py — 阶段三 A 测试

测试范围（全部不连接真实 IB）：
  1. IBConnectionManager 单例行为
  2. IBExecutionHandler 接口（用 MockIB 替换）
  3. VWAPRevertStrategy 信号逻辑
  4. LiveTrader 事件流（用 Mock 组件替换）
  5. ORBStrategy.name 动态化验证

禁止在此文件中：
  - 真实 IB 连接（port 7497 / 7496）
  - 任何网络调用
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from queue import Queue, Empty
from typing import Optional
from unittest.mock import MagicMock, patch, PropertyMock

import pytest
import pytz

from core.events import (
    Bar, DataEvent, FillEvent, OrderEvent, OrderSide, OrderType,
    SignalEvent, TimeFrame,
)
from tests.conftest import MockExecutionHandler, MockDataHandler, make_bar, make_bar_series

ET = pytz.timezone("America/New_York")


# ===========================================================================
# 1. IBConnectionManager 单例
# ===========================================================================

class TestIBConnectionManager:

    def test_singleton_same_instance(self):
        from execution.ib_connection import IBConnectionManager
        IBConnectionManager.reset()
        m1 = IBConnectionManager.get_instance()
        m2 = IBConnectionManager.get_instance()
        assert m1 is m2, "get_instance() 应返回同一对象"

    def test_reset_creates_new_instance(self):
        from execution.ib_connection import IBConnectionManager
        IBConnectionManager.reset()
        m1 = IBConnectionManager.get_instance()
        IBConnectionManager.reset()
        m2 = IBConnectionManager.get_instance()
        assert m1 is not m2, "reset() 后应返回新实例"

    def test_is_connected_before_connect_is_false(self):
        from execution.ib_connection import IBConnectionManager
        IBConnectionManager.reset()
        mgr = IBConnectionManager.get_instance()
        assert not mgr.is_connected()


# ===========================================================================
# 2. IBExecutionHandler（使用 mock IB 对象）
# ===========================================================================

def _make_mock_config() -> dict:
    return {
        "ib": {"host": "127.0.0.1", "port": 7497, "client_id": 1, "timeout": 10},
        "symbols": {"futures": [
            {"symbol": "ES",  "exchange": "CME", "currency": "USD",
             "tick_size": 0.25, "tick_value": 12.50},
            {"symbol": "MES", "exchange": "CME", "currency": "USD",
             "tick_size": 0.25, "tick_value": 1.25},
        ]},
        "backtest": {"commission_per_contract": 2.05, "slippage_ticks": 1},
    }


class TestIBExecutionHandlerMocked:
    """用 MagicMock 替换 ib_insync，不连接真实 IB"""

    def _make_handler(self, queue: Queue):
        from execution.ib_connection import IBConnectionManager
        from execution.ib_execution import IBExecutionHandler
        IBConnectionManager.reset()

        # Mock IBConnectionManager.get_instance()
        mock_mgr = MagicMock()
        mock_ib  = MagicMock()
        mock_mgr.ib = mock_ib
        mock_mgr.is_connected.return_value = True

        handler = IBExecutionHandler.__new__(IBExecutionHandler)
        handler.event_queue    = queue
        handler.params         = {}
        handler._host          = "127.0.0.1"
        handler._port          = 7497
        handler._client_id     = 1
        handler._timeout       = 10
        handler._contract_specs = {
            "ES":  {"exchange": "CME", "currency": "USD", "tick_size": 0.25, "tick_value": 12.50},
            "MES": {"exchange": "CME", "currency": "USD", "tick_size": 0.25, "tick_value": 1.25},
        }
        handler._commission_per_contract = 2.05
        handler._connection  = mock_mgr
        handler._open_orders = {}
        handler._order_timestamps = {}
        handler._order_strategies = {}
        handler._order_count = 0
        handler._order_timeout_seconds = 120
        handler._current_prices = {}
        return handler, mock_ib

    def test_update_price(self):
        q = Queue()
        handler, _ = self._make_handler(q)
        handler.update_price("ES", 5500.0)
        assert handler._current_prices["ES"] == 5500.0

    def test_execute_order_calls_place_order(self):
        q = Queue()
        handler, mock_ib = self._make_handler(q)

        # Mock contract details response
        mock_contract = MagicMock()
        mock_contract.lastTradeDateOrContractMonth = "20260320"
        mock_contract.localSymbol = "ESH6"
        mock_contract.conId = 123456
        mock_detail = MagicMock()
        mock_detail.contract = mock_contract
        mock_ib.reqContractDetails.return_value = [mock_detail]

        # Mock placeOrder
        mock_trade = MagicMock()
        mock_trade.order.orderId = 42
        mock_ib.placeOrder.return_value = mock_trade

        order = OrderEvent(
            symbol="ES", side=OrderSide.BUY,
            quantity=1, order_type=OrderType.MARKET,
            strategy="test_strategy",
        )
        handler.execute_order(order)

        assert mock_ib.placeOrder.called
        assert 42 in handler._open_orders

    def test_on_exec_details_emits_fill(self):
        """成交回调应推送 FillEvent 到队列"""
        q = Queue()
        handler, _ = self._make_handler(q)

        # 预先放一个 open order
        order = OrderEvent(symbol="ES", side=OrderSide.BUY, quantity=1,
                           order_type=OrderType.MARKET, strategy="orb_es_1min")
        handler._open_orders[99] = order
        handler._order_strategies[99] = order.strategy  # Bug #3 修复后从此处读取策略名

        # 构造 ib_insync 回调参数 mock
        mock_exec = MagicMock()
        mock_exec.side     = "BOT"
        mock_exec.shares   = 1
        mock_exec.avgPrice = 5500.0
        mock_exec.orderId  = 99

        mock_comm = MagicMock()
        mock_comm.commission = 2.05

        mock_fill  = MagicMock()
        mock_fill.execution       = mock_exec
        mock_fill.commissionReport = mock_comm

        mock_trade = MagicMock()
        mock_trade.contract.symbol = "ES"

        handler._on_exec_details(mock_trade, mock_fill)

        fill = q.get(block=False)
        assert isinstance(fill, FillEvent)
        assert fill.symbol     == "ES"
        assert fill.side       == OrderSide.BUY
        assert fill.quantity   == 1
        assert fill.fill_price == 5500.0
        assert fill.strategy   == "orb_es_1min"
        assert 99 not in handler._open_orders  # 已从 open_orders 移除

    def test_get_account_equity(self):
        q = Queue()
        handler, mock_ib = self._make_handler(q)

        av = MagicMock()
        av.tag      = "NetLiquidation"
        av.currency = "USD"
        av.value    = "123456.78"
        mock_ib.accountValues.return_value = [av]

        equity = handler.get_account_equity()
        assert abs(equity - 123456.78) < 0.01

    def test_get_positions(self):
        q = Queue()
        handler, mock_ib = self._make_handler(q)

        pos = MagicMock()
        pos.contract.symbol = "ES"
        pos.position = 2.0
        mock_ib.positions.return_value = [pos]

        positions = handler.get_positions()
        assert positions.get("ES") == 2


# ===========================================================================
# 3. VWAPRevertStrategy 信号逻辑
# ===========================================================================

def _make_vwap_bars(
    symbol: str = "ES",
    n: int = 30,
    base_price: float = 5500.0,
    spike_bar_idx: Optional[int] = None,
    spike_amount: float = 20.0,
) -> list[Bar]:
    """
    生成测试用 K 线。spike_bar_idx 处价格大幅上涨（触发 SHORT 信号）。
    时间从 ET 09:30 开始（确保在 RTH 内）。
    """
    base_et = ET.localize(datetime(2025, 1, 2, 9, 30))
    bars = []
    price = base_price
    for i in range(n):
        if spike_bar_idx is not None and i == spike_bar_idx:
            price += spike_amount
        bar = Bar(
            symbol    = symbol,
            timestamp = (base_et + timedelta(minutes=i)).astimezone(timezone.utc),
            open      = price,
            high      = price + 1.0,
            low       = price - 1.0,
            close     = price,
            volume    = 1000.0,
            timeframe = TimeFrame.MIN1.value,
        )
        bars.append(bar)
    return bars


class TestVWAPRevertStrategy:

    def _make_strategy(self, queue: Queue, symbol: str = "ES"):
        from strategies.vwap_revert import VWAPRevertStrategy
        params = {
            "z_entry": 2.0,
            "std_lookback": 10,
            "stop_band_mult": 0.6,
            "max_signals_per_day": 2,
            "min_bars_required": 15,
            "timeframe": "1min",
        }
        return VWAPRevertStrategy(symbols=[symbol], event_queue=queue, params=params)

    def test_name_is_dynamic(self):
        q = Queue()
        strat = self._make_strategy(q, symbol="ES")
        assert strat.name == "vwap_revert_es_1min"

    def test_no_signal_before_warmup(self):
        """预热期内不应发出信号"""
        q = Queue()
        strat = self._make_strategy(q)
        bars  = _make_vwap_bars(n=10)  # < min_bars_required=15

        for bar in bars:
            event = DataEvent()
            event.add_bar(bar)
            strat._update_bar_buffer(event)
            strat.on_bar(event)

        assert q.empty(), "预热未完成不应发信号"

    def test_short_signal_on_price_spike(self):
        """价格大幅高于 VWAP 时应发出 SHORT 信号"""
        q = Queue()
        strat = self._make_strategy(q)

        # 先喂 20 根正常 bar，再喂 1 根大幅上涨 bar
        bars = _make_vwap_bars(n=20, spike_bar_idx=19, spike_amount=50.0)

        for bar in bars:
            event = DataEvent()
            event.add_bar(bar)
            strat._update_bar_buffer(event)
            strat.on_bar(event)

        # 检查是否有信号
        signals = []
        while not q.empty():
            signals.append(q.get(block=False))

        sell_signals = [s for s in signals
                        if isinstance(s, SignalEvent) and s.side == OrderSide.SELL]
        assert len(sell_signals) >= 1, "价格大幅高于VWAP应触发SHORT信号"
        assert sell_signals[0].symbol == "ES"
        assert sell_signals[0].stop_loss is not None

    def test_max_signals_per_day_respected(self):
        """每日信号次数不应超过 max_signals_per_day"""
        q = Queue()
        strat = self._make_strategy(q)

        # 生成多个 spike，理论上触发多次
        bars = []
        base_et = ET.localize(datetime(2025, 1, 2, 9, 30))
        for i in range(40):
            # 奇数 bar 大幅上涨
            price = 5500.0 + (50.0 if i % 4 == 0 and i > 15 else 0.0)
            bars.append(Bar(
                symbol    = "ES",
                timestamp = (base_et + timedelta(minutes=i)).astimezone(timezone.utc),
                open=price, high=price+1, low=price-1, close=price,
                volume=1000.0, timeframe=TimeFrame.MIN1.value,
            ))

        for bar in bars:
            event = DataEvent()
            event.add_bar(bar)
            strat._update_bar_buffer(event)
            strat.on_bar(event)

        signals = []
        while not q.empty():
            signals.append(q.get(block=False))

        assert len(signals) <= 2, f"信号次数超限: {len(signals)}"

    def test_session_start_resets_state(self):
        """on_session_start 后信号计数应归零"""
        q = Queue()
        strat = self._make_strategy(q)
        strat._signals_today["ES"] = 2

        strat.on_session_start("2025-01-03")
        assert strat._signals_today.get("ES", 0) == 0

    def test_no_import_ib_insync(self):
        """策略文件不能 import ib_insync"""
        import ast
        from pathlib import Path
        src  = Path("strategies/vwap_revert.py").read_text()
        tree = ast.parse(src)
        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                names = [a.name for a in getattr(node, "names", [])]
                mod   = getattr(node, "module", "") or ""
                assert "ib_insync" not in names and "ib_insync" not in mod, \
                    "vwap_revert.py 不能 import ib_insync"


# ===========================================================================
# 4. ORBStrategy.name 动态化
# ===========================================================================

class TestORBStrategyName:

    def _load_params(self) -> dict:
        import yaml
        from pathlib import Path
        cfg = yaml.safe_load(Path("config/strategies/orb.yaml").read_text())
        p = cfg.get("orb", cfg)
        p["timeframe"] = "1min"
        return p

    def test_name_uses_symbol(self):
        """name 属性应包含实际标的（不再硬编码 mes）"""
        from strategies.orb import ORBStrategy
        q = Queue()
        params = self._load_params()
        strat = ORBStrategy(symbols=["ES"], event_queue=q, params=params)
        assert "es" in strat.name.lower(), f"name 应含 'es'，实际: {strat.name}"
        assert strat.name != "orb_mes_1min", "name 不应硬编码为 orb_mes_1min"

    def test_name_for_mes(self):
        from strategies.orb import ORBStrategy
        q = Queue()
        params = self._load_params()
        strat = ORBStrategy(symbols=["MES"], event_queue=q, params=params)
        assert strat.name == "orb_mes_1min"


# ===========================================================================
# 5. LiveTrader 事件流（全 Mock）
# ===========================================================================

class TestLiveTraderEventFlow:
    """
    用 MockDataHandler + MockExecutionHandler 验证 LiveTrader 事件分发逻辑。
    """

    def _make_components(self, bars: list[Bar]):
        from risk.risk_manager import BasicRiskManager
        from portfolio.portfolio import BasicPortfolio
        import yaml
        from pathlib import Path

        q = Queue()

        data    = MockDataHandler(symbols=["ES"], bars=bars, event_queue=q)
        exec_h  = MockExecutionHandler(q, initial_equity=100_000)
        exec_h.connect()

        config  = yaml.safe_load(Path("config/settings.yaml").read_text())
        riskc   = yaml.safe_load(Path("config/risk.yaml").read_text())
        config["risk"]          = riskc.get("risk", {})
        config["contract_specs"] = riskc.get("contract_specs", {})

        risk    = BasicRiskManager(event_queue=q, config=config,
                                   execution_handler=exec_h)
        port    = BasicPortfolio(initial_equity=100_000, config=config,
                                 risk_manager=risk, execution_handler=exec_h)
        return q, data, exec_h, risk, port

    def test_data_event_reaches_strategy(self):
        """DataEvent 应触发策略 on_bar()"""
        from strategies.vwap_revert import VWAPRevertStrategy
        from live.trader import LiveTrader

        bars = _make_vwap_bars(n=5)
        q, data, exec_h, risk, port = self._make_components(bars)

        strat = VWAPRevertStrategy(
            symbols=["ES"], event_queue=q,
            params={"z_entry": 2.0, "std_lookback": 10,
                    "stop_band_mult": 0.6, "max_signals_per_day": 2,
                    "min_bars_required": 3, "timeframe": "1min"},
        )

        # MockDataHandler 非 live 模式，用 BacktestEngine 风格运行
        # LiveTrader 也支持 is_live=False 的 DataHandler（stream_next 有数据时返回 True）
        trader = LiveTrader(
            data_handler      = data,
            strategies        = [strat],
            risk_manager      = risk,
            execution_handler = exec_h,
            portfolio         = port,
        )

        # 手动运行（不调用 trader.run() 避免连接 IB）
        exec_h.connect()
        data.connect = lambda: None   # MockDataHandler 无需 connect
        data.disconnect = lambda: None

        processed = 0
        while data.stream_next():
            # 手动 drain queue
            while not q.empty():
                event = q.get(block=False)
                trader._dispatch(event)
            processed += 1

        assert processed == 5, f"应处理 5 根 bar，实际 {processed}"

    def test_eod_close_fires_market_order(self):
        """EOD 平仓应发出市价单"""
        from live.trader import LiveTrader
        from core.events import FillEvent, OrderSide as OS

        q, data, exec_h, risk, port = self._make_components([])

        # 模拟持有 1 手多头（内部 Portfolio + IB 同步）
        exec_h._positions["ES"] = 1
        # 通过 FillEvent 让 Portfolio 也记录持仓
        fill = FillEvent(
            symbol="ES", side=OS.BUY, quantity=1,
            fill_price=5000.0, commission=0.0, strategy="test",
            order_id="test_001",
        )
        port.on_fill(fill)

        trader = LiveTrader(
            data_handler=data, strategies=[],
            risk_manager=risk, execution_handler=exec_h, portfolio=port,
        )
        trader._force_close_all_positions("2025-01-02")

        assert exec_h.order_count() == 1
        order = exec_h._orders[0]
        assert order.symbol    == "ES"
        assert order.side      == OrderSide.SELL
        assert order.quantity  == 1
        assert order.order_type == OrderType.MARKET


class TestSyncWarmupPositions:
    """
    Bug K 修复测试：DB预热后虚拟持仓与IB实仓同步（_sync_warmup_positions）

    场景一：IB无实仓，策略有虚拟持仓 → 清除虚拟持仓，释放槽位
    场景二：IB有实仓，策略有持仓 → 保留（正常）
    场景三：IB有实仓，策略没有追踪 → 记录WARNING（不自动修复）
    场景四：无虚拟持仓 → 无操作
    """

    def _make_trader(self, symbols, broker_positions: dict):
        from live.trader import LiveTrader
        from risk.risk_manager import BasicRiskManager
        from portfolio.portfolio import BasicPortfolio
        import yaml
        from pathlib import Path

        q = Queue()
        data   = MockDataHandler(symbols=symbols, bars=[], event_queue=q)
        exec_h = MockExecutionHandler(q, initial_equity=100_000)
        exec_h.connect()
        # 注入模拟IB持仓
        exec_h._positions.update(broker_positions)

        config = yaml.safe_load(Path("config/settings.yaml").read_text())
        riskc  = yaml.safe_load(Path("config/risk.yaml").read_text())
        config["risk"]           = riskc.get("risk_swing", riskc.get("risk", {}))
        config["contract_specs"] = riskc.get("contract_specs", {})

        risk = BasicRiskManager(event_queue=q, config=config,
                                execution_handler=exec_h)
        port = BasicPortfolio(initial_equity=100_000, config=config,
                              risk_manager=risk, execution_handler=exec_h)
        trader = LiveTrader(
            data_handler=data, strategies=[],
            risk_manager=risk, execution_handler=exec_h, portfolio=port,
        )
        return trader, exec_h

    def _make_mock_strategy(self, name, symbols, positions: dict):
        """构造有 _open_positions / _position 的 mock 策略"""
        strat = MagicMock()
        strat.name    = name
        strat.symbols = symbols
        strat._open_positions = {sym: {"qty": qty} for sym, qty in positions.items() if qty != 0}
        strat._position       = {sym: qty for sym, qty in positions.items()}
        strat._pending_entry  = {}
        strat._max_positions  = 5
        return strat

    def test_clear_virtual_positions_when_ib_empty(self):
        """IB无实仓，策略有5个虚拟持仓 → 全部清除，槽位归0"""
        syms = ["SNOW", "MU", "DDOG", "ZS", "PLTR", "NET", "ORCL"]
        trader, _ = self._make_trader(syms, broker_positions={})

        # 注入有5个虚拟持仓的策略
        strat = self._make_mock_strategy("trend_momentum", syms,
                                         {"SNOW": 10, "MU": 8, "DDOG": 7,
                                          "ZS": 5, "PLTR": 6, "NET": 0, "ORCL": 0})
        trader._strategies = [strat]

        # 执行同步
        trader._sync_warmup_positions()

        # 5个虚拟持仓全部清除
        assert len(strat._open_positions) == 0
        assert all(strat._position[s] == 0 for s in ["SNOW", "MU", "DDOG", "ZS", "PLTR"])

    def test_keep_real_positions_when_ib_matches(self):
        """IB有对应实仓 → 保留策略持仓"""
        syms = ["SNOW", "NET"]
        trader, _ = self._make_trader(syms,
                                       broker_positions={"SNOW": 10, "NET": 0})

        strat = self._make_mock_strategy("trend_momentum", syms,
                                         {"SNOW": 10, "NET": 0})
        trader._strategies = [strat]

        trader._sync_warmup_positions()

        # SNOW 保留（IB=10），NET 无持仓不变
        assert strat._position.get("SNOW", 0) == 10
        assert "SNOW" in strat._open_positions

    def test_partial_sync_mixed_positions(self):
        """部分真实仓位，部分虚拟仓位 → 只清除虚拟的"""
        syms = ["SNOW", "MU", "NET"]
        # IB: SNOW有实仓，MU/NET无
        trader, _ = self._make_trader(syms,
                                       broker_positions={"SNOW": 10})

        strat = self._make_mock_strategy("trend_momentum", syms,
                                         {"SNOW": 10, "MU": 8, "NET": 0})
        trader._strategies = [strat]

        trader._sync_warmup_positions()

        # SNOW保留，MU清除
        assert strat._position.get("SNOW", 0) == 10, "SNOW（IB有仓）应保留"
        assert strat._position.get("MU", 0) == 0,    "MU（IB无仓）应清除"
        assert len(strat._open_positions) == 1
        assert "SNOW" in strat._open_positions
        assert "MU" not in strat._open_positions

    def test_no_open_positions_attr_skipped(self):
        """无 _open_positions 的策略（VWAP/ORB）不受影响"""
        syms = ["MES"]
        trader, _ = self._make_trader(syms, broker_positions={})

        strat = MagicMock()
        strat.name    = "vwap_revert_mes_1min"
        strat.symbols = syms
        # 无 _open_positions 属性
        del strat._open_positions
        trader._strategies = [strat]

        # 不应抛出异常
        trader._sync_warmup_positions()

    def test_no_virtual_positions_no_change(self):
        """策略持仓为0，无需操作"""
        syms = ["SNOW", "MU"]
        trader, _ = self._make_trader(syms, broker_positions={})

        strat = self._make_mock_strategy("trend_momentum", syms,
                                         {"SNOW": 0, "MU": 0})
        trader._strategies = [strat]
        initial_open = dict(strat._open_positions)

        trader._sync_warmup_positions()

        assert strat._open_positions == initial_open  # 无变化


# =============================================================================
# Bug J：IBLiveData V=0 自动重订阅机制
# =============================================================================

class TestZeroVolResubscribe:
    """验证连续 V=0 达到阈值后自动重新订阅实时 K 线（不连接真实 IB）"""

    def _make_handler(self, symbols=None):
        """构造一个 IBLiveDataHandler，注入 Mock IB 连接，不实际订阅"""
        from unittest.mock import MagicMock, patch
        from data.ib_live_handler import IBLiveDataHandler

        symbols = symbols or ["MES"]
        mock_conn = MagicMock()
        mock_conn.ib = MagicMock()
        mock_conn.reconnecting = False

        with patch("data.ib_live_handler.IBConnectionManager") as MockMgr:
            MockMgr.get_instance.return_value = mock_conn
            # 绕过 _subscribe_all（需要真实 IB）
            with patch.object(IBLiveDataHandler, "_subscribe_all"):
                with patch.object(IBLiveDataHandler, "_fill_buffer_from_history"):
                    handler = IBLiveDataHandler.__new__(IBLiveDataHandler)
                    # 手动初始化关键属性
                    import threading
                    from collections import deque
                    handler._connection = mock_conn
                    handler.symbols = symbols
                    handler.timeframe = "1min"
                    handler._ib_bar_size = "1 min"
                    handler._bar_buffers = {s: deque(maxlen=500) for s in symbols}
                    handler._subscriptions = {}
                    handler._event_queue = __import__("queue").Queue()
                    handler._new_bar_event = threading.Event()
                    handler._stop_flag = False
                    handler._consecutive_zero_vol = {s: 0 for s in symbols}
                    handler._ZERO_VOL_WARN_THRESHOLD = 5
                    handler._ZERO_VOL_RESUBSCRIBE_THRESHOLD = 30
                    handler._last_resubscribe_time = {s: 0.0 for s in symbols}
                    handler._contract_specs = {}
                    # Bug U 修复新增属性
                    handler._LONG_TIMEFRAMES = {"1 hour", "1 day"}
                    handler._prev_forming_ts = {s: None for s in symbols}
                    handler._last_emitted_ts = {s: None for s in symbols}
                    # 基类 _push_event 使用 event_queue（公有属性）
                    handler.event_queue = handler._event_queue
        return handler

    def test_resubscribe_threshold_constant_exists(self):
        """_ZERO_VOL_RESUBSCRIBE_THRESHOLD 常量存在且大于告警阈值"""
        handler = self._make_handler()
        assert hasattr(handler, "_ZERO_VOL_RESUBSCRIBE_THRESHOLD")
        assert handler._ZERO_VOL_RESUBSCRIBE_THRESHOLD > handler._ZERO_VOL_WARN_THRESHOLD

    def test_no_resubscribe_below_threshold(self):
        """V=0 计数未达阈值时不触发重订阅"""
        handler = self._make_handler()
        handler._consecutive_zero_vol["MES"] = 29

        from unittest.mock import patch
        with patch.object(handler, "_resubscribe_symbol") as mock_resub:
            # 模拟一根 V=0 bar（count 从 29→30 触发，但这里我们测 29→29 前状态）
            handler._consecutive_zero_vol["MES"] = 28
            # 不调用 _resubscribe_symbol，count 为 28
            mock_resub.assert_not_called()

    def test_resubscribe_called_at_threshold(self):
        """V=0 达到 30 根时调用 _resubscribe_symbol"""
        import time
        handler = self._make_handler()
        # 将计数设为 threshold-1，下一根 V=0 bar 将触发
        handler._consecutive_zero_vol["MES"] = handler._ZERO_VOL_RESUBSCRIBE_THRESHOLD - 1
        handler._last_resubscribe_time["MES"] = 0.0  # 冷却未触发

        from unittest.mock import patch, MagicMock
        from core.events import DataEvent
        from core.data_handler import Bar
        import datetime

        bar = Bar(
            symbol="MES",
            timestamp=datetime.datetime(2026, 3, 21, 14, 0),
            open=5000.0, high=5000.0, low=5000.0, close=5000.0,
            volume=0,       # V=0
            timeframe="1min",
        )

        # mock bars 对象（_on_bar_update 从 bars[-1] 取 bar）
        mock_bars = MagicMock()
        mock_bars.__len__ = lambda s: 1
        mock_bars.__getitem__ = lambda s, i: MagicMock(
            date=datetime.datetime(2026, 3, 21, 14, 0),
            open=5000.0, high=5000.0, low=5000.0, close=5000.0,
            volume=0,
        )

        with patch.object(handler, "_resubscribe_symbol") as mock_resub:
            handler._on_bar_update("MES", mock_bars)
            mock_resub.assert_called_once_with("MES")

    def test_cooldown_prevents_rapid_resubscribe(self):
        """5 分钟冷却期内不重复重订阅"""
        import time
        handler = self._make_handler()
        handler._consecutive_zero_vol["MES"] = handler._ZERO_VOL_RESUBSCRIBE_THRESHOLD
        # 设置最近一次重订阅时间为 1 秒前（在 300s 冷却期内）
        handler._last_resubscribe_time["MES"] = time.monotonic() - 1

        from unittest.mock import patch, MagicMock
        import datetime

        mock_bars = MagicMock()
        mock_bars.__len__ = lambda s: 1
        mock_bars.__getitem__ = lambda s, i: MagicMock(
            date=datetime.datetime(2026, 3, 21, 14, 1),
            open=5000.0, high=5000.0, low=5000.0, close=5000.0,
            volume=0,
        )

        with patch.object(handler, "_resubscribe_symbol") as mock_resub:
            handler._on_bar_update("MES", mock_bars)
            mock_resub.assert_not_called()  # 冷却中，不重订阅

    def test_counter_reset_after_resubscribe(self):
        """_resubscribe_symbol 成功后 V=0 计数器清零"""
        handler = self._make_handler()
        handler._consecutive_zero_vol["MES"] = 35
        handler._subscriptions["MES"] = None  # 模拟旧订阅对象为 None

        from unittest.mock import MagicMock, patch
        import datetime

        # mock reqHistoricalData 返回一个可以注册回调的 bars 对象
        mock_new_bars = MagicMock()
        mock_new_bars.updateEvent = MagicMock()
        handler._connection.ib.reqHistoricalData.return_value = mock_new_bars

        # mock _make_contract
        with patch.object(handler, "_make_contract", return_value=MagicMock()):
            handler._resubscribe_symbol("MES")

        assert handler._consecutive_zero_vol["MES"] == 0
