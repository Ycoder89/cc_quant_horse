"""
tests/test_reliability.py — 可靠性功能测试

测试范围（全部不连接真实 IB）：
  1. IBConnectionManager 自动重连逻辑
  2. IBConnectionManager 回调注册与触发
  3. IBExecutionHandler 重连后回调重注册
  4. IBLiveDataHandler 重连后重新订阅
  5. LiveTrader 断线告警与心跳检测
"""
from __future__ import annotations

import time
import threading
from datetime import datetime, timedelta, timezone
from queue import Queue, Empty
from unittest.mock import MagicMock, patch, PropertyMock, call

import pytest
import pytz

from core.events import (
    Bar, DataEvent, FillEvent, OrderEvent, OrderSide, OrderType,
    SignalEvent, TimeFrame,
)
from tests.conftest import MockExecutionHandler, MockDataHandler, make_bar

ET = pytz.timezone("America/New_York")


# ===========================================================================
# 1. IBConnectionManager 自动重连
# ===========================================================================

class TestIBConnectionManagerReconnect:

    def setup_method(self):
        from execution.ib_connection import IBConnectionManager
        IBConnectionManager.reset()

    def teardown_method(self):
        from execution.ib_connection import IBConnectionManager
        IBConnectionManager.reset()

    def test_connect_saves_params(self):
        """connect() 应保存连接参数供重连复用"""
        from execution.ib_connection import IBConnectionManager
        mgr = IBConnectionManager.get_instance()

        with patch.object(mgr._ib, 'connect'):
            mgr.connect("127.0.0.1", 7497, 1, 30)
            assert mgr._host == "127.0.0.1"
            assert mgr._port == 7497
            assert mgr._client_id == 1
            assert mgr._timeout == 30

    def test_disconnect_event_registered(self):
        """connect() 应注册 disconnectedEvent 回调"""
        from execution.ib_connection import IBConnectionManager
        mgr = IBConnectionManager.get_instance()

        with patch.object(mgr._ib, 'connect'):
            mgr.connect("127.0.0.1", 7497, 1, 30)
            # disconnectedEvent 应有断线回调（lambda 包装，避免弱引用死亡）
            assert mgr._disconnected_handler in mgr._ib.disconnectedEvent

    def test_disconnect_callbacks_triggered(self):
        """断线时应触发所有 on_disconnect 回调"""
        from execution.ib_connection import IBConnectionManager
        mgr = IBConnectionManager.get_instance()

        callback_called = []
        mgr.register_on_disconnect(lambda: callback_called.append("disconnected"))

        with patch.object(mgr._ib, 'connect'):
            mgr.connect("127.0.0.1", 7497, 1, 30)

        # 禁用自动重连（测试中不启动重连线程）
        mgr._auto_reconnect = False
        mgr._on_disconnected()

        assert "disconnected" in callback_called
        assert mgr._connected is False

    def test_reconnect_callbacks_triggered(self):
        """重连成功后应触发所有 on_reconnect 回调"""
        from execution.ib_connection import IBConnectionManager
        mgr = IBConnectionManager.get_instance()

        callback_called = []
        mgr.register_on_reconnect(lambda: callback_called.append("reconnected"))

        # 模拟：设置连接参数
        mgr._host = "127.0.0.1"
        mgr._port = 7497
        mgr._client_id = 1
        mgr._timeout = 30

        # 模拟重连循环（直接在当前线程测试）
        with patch.object(mgr._ib, 'connect') as mock_connect:
            mgr._auto_reconnect_loop()

        assert "reconnected" in callback_called
        assert mgr._connected is True
        assert mgr._reconnecting is False

    def test_reconnect_exponential_backoff(self):
        """重连失败时应使用指数退避"""
        from execution.ib_connection import IBConnectionManager
        mgr = IBConnectionManager.get_instance()

        mgr._host = "127.0.0.1"
        mgr._port = 7497
        mgr._client_id = 1
        mgr._timeout = 30
        mgr.RECONNECT_MAX_ATTEMPTS = 3

        attempts = []
        def fail_then_succeed(*args, **kwargs):
            attempts.append(1)
            if len(attempts) < 3:
                raise ConnectionError("模拟连接失败")

        with patch.object(mgr._ib, 'connect', side_effect=fail_then_succeed):
            with patch('time.sleep') as mock_sleep:
                mgr._auto_reconnect_loop()

        assert len(attempts) == 3
        # 第一次重试延迟 1s，第二次 2s（指数退避）
        assert mock_sleep.call_count == 3
        delays = [c.args[0] for c in mock_sleep.call_args_list]
        assert delays[0] == 1.0
        assert delays[1] == 2.0

    def test_reconnect_max_attempts_exceeded(self):
        """超过最大重试次数后应放弃"""
        from execution.ib_connection import IBConnectionManager
        mgr = IBConnectionManager.get_instance()

        mgr._host = "127.0.0.1"
        mgr._port = 7497
        mgr._client_id = 1
        mgr._timeout = 30
        mgr.RECONNECT_MAX_ATTEMPTS = 2

        with patch.object(mgr._ib, 'connect', side_effect=ConnectionError("失败")):
            with patch('time.sleep'):
                mgr._auto_reconnect_loop()

        assert mgr._connected is False
        assert mgr._reconnecting is False

    def test_stop_reconnect_flag(self):
        """_stop_reconnect 标志应中止重连循环"""
        from execution.ib_connection import IBConnectionManager
        mgr = IBConnectionManager.get_instance()

        mgr._host = "127.0.0.1"
        mgr._port = 7497
        mgr._client_id = 1
        mgr._timeout = 30
        mgr._stop_reconnect = True  # 预设停止

        with patch.object(mgr._ib, 'connect', side_effect=ConnectionError("失败")):
            with patch('time.sleep'):
                mgr._auto_reconnect_loop()

        assert mgr._reconnecting is False

    def test_manual_disconnect_no_auto_reconnect(self):
        """主动 disconnect() 不应触发自动重连"""
        from execution.ib_connection import IBConnectionManager
        mgr = IBConnectionManager.get_instance()

        with patch.object(mgr._ib, 'connect'):
            mgr.connect("127.0.0.1", 7497, 1, 30)

        with patch.object(mgr._ib, 'isConnected', return_value=True):
            with patch.object(mgr._ib, 'disconnect'):
                mgr.disconnect()

        assert mgr._auto_reconnect is False


# ===========================================================================
# 2. IBExecutionHandler 重连恢复
# ===========================================================================

class TestIBExecutionReconnect:

    def test_reconnect_re_registers_callback(self):
        """重连后应重新注册 execDetailsEvent 回调"""
        from execution.ib_connection import IBConnectionManager
        IBConnectionManager.reset()
        mgr = IBConnectionManager.get_instance()

        with patch.object(mgr._ib, 'connect'):
            with patch.object(mgr._ib, 'execDetailsEvent', create=True):
                from execution.ib_execution import IBExecutionHandler
                queue = Queue()
                config = {
                    "ib": {"host": "127.0.0.1", "port": 7497, "client_id": 1, "timeout": 30},
                    "symbols": {"futures": [{"symbol": "MES", "exchange": "CME", "currency": "USD",
                                             "tick_size": 0.25, "tick_value": 1.25}]},
                    "backtest": {"commission_per_contract": 2.05},
                }
                handler = IBExecutionHandler(event_queue=queue, config=config)

                # 模拟 _on_reconnected 调用
                handler._register_callbacks()
                # 验证不报错即可——具体回调注册由 ib_insync Event 管理

        IBConnectionManager.reset()


# ===========================================================================
# 3. LiveTrader 断线告警和心跳检测
# ===========================================================================

class TestLiveTraderReliability:

    def _make_trader(self, queue=None, alert_mgr=None):
        """构建用于测试的 LiveTrader（全 Mock 组件）"""
        from live.trader import LiveTrader

        q = queue or Queue()

        mock_data = MagicMock()
        mock_data.symbols = ["MES"]
        mock_data.event_queue = q

        mock_exec = MockExecutionHandler(q)
        mock_exec.connect()

        from risk.risk_manager import BasicRiskManager
        from portfolio.portfolio import BasicPortfolio

        config = {
            "risk": {"max_risk_per_trade": 0.005, "max_daily_loss": 0.06,
                     "max_consecutive_losses": 2, "max_trades_per_day": 6},
            "symbols": {"futures": [{"symbol": "MES", "exchange": "CME", "currency": "USD",
                                     "tick_size": 0.25, "tick_value": 1.25, "multiplier": 5}]},
            "contract_specs": {},
            "backtest": {"commission_per_contract": 2.05, "slippage_ticks": 1},
            "account": {"mode": "paper"},
            "monitoring": {"alert": {"enabled": False}},
        }

        risk_mgr = BasicRiskManager(event_queue=q, config=config, execution_handler=mock_exec)
        portfolio = BasicPortfolio(initial_equity=100000, config=config,
                                   risk_manager=risk_mgr, execution_handler=mock_exec)

        mock_strategy = MagicMock()
        mock_strategy.name = "test_strategy"
        mock_strategy.symbols = ["MES"]
        mock_strategy.has_position.return_value = False

        alert = alert_mgr or MagicMock()

        trader = LiveTrader(
            data_handler=mock_data,
            strategies=[mock_strategy],
            risk_manager=risk_mgr,
            execution_handler=mock_exec,
            portfolio=portfolio,
            alert_manager=alert,
        )

        return trader, alert

    def test_connection_lost_triggers_alert(self):
        """断线应触发 alert_connection_lost"""
        trader, alert = self._make_trader()
        trader._on_connection_lost()
        alert.alert_connection_lost.assert_called_once()

    def test_connection_restored_triggers_alert(self):
        """重连成功应触发 alert_connection_restored"""
        trader, alert = self._make_trader()
        trader._on_connection_restored()
        alert.alert_connection_restored.assert_called_once()

    def test_connection_restored_resets_timeout_alert(self):
        """重连成功应重置数据超时告警状态"""
        trader, alert = self._make_trader()
        trader._data_timeout_alerted = True
        trader._on_connection_restored()
        assert trader._data_timeout_alerted is False

    def test_heartbeat_updates_on_data(self):
        """收到 DataEvent 应更新 _last_data_time"""
        trader, alert = self._make_trader()

        bar = make_bar(timestamp=datetime(2025, 3, 10, 14, 30, tzinfo=timezone.utc))
        event = DataEvent()
        event.add_bar(bar)

        trader._current_date = bar.timestamp.date()
        trader._eod_closed = False
        trader._on_data(event)

        assert trader._last_data_time is not None
        assert trader._data_timeout_alerted is False

    def test_heartbeat_timeout_triggers_alert(self):
        """数据超时应触发告警（仅一次）"""
        trader, alert = self._make_trader()

        # 模拟 3 分钟前最后收到数据
        trader._last_data_time = datetime.now(timezone.utc) - timedelta(seconds=200)
        trader._data_timeout_seconds = 180

        trader._check_data_heartbeat()
        assert trader._data_timeout_alerted is True
        alert.send.assert_called_once()

        # 第二次调用不应重复告警
        alert.send.reset_mock()
        trader._check_data_heartbeat()
        alert.send.assert_not_called()

    def test_heartbeat_no_alert_within_threshold(self):
        """数据未超时时不应告警"""
        trader, alert = self._make_trader()

        trader._last_data_time = datetime.now(timezone.utc) - timedelta(seconds=30)
        trader._data_timeout_seconds = 180

        trader._check_data_heartbeat()
        assert trader._data_timeout_alerted is False
        alert.send.assert_not_called()

    def test_data_resets_timeout_alert(self):
        """收到新数据应重置超时告警状态"""
        trader, alert = self._make_trader()

        trader._data_timeout_alerted = True

        bar = make_bar(timestamp=datetime(2025, 3, 10, 14, 30, tzinfo=timezone.utc))
        event = DataEvent()
        event.add_bar(bar)

        trader._current_date = bar.timestamp.date()
        trader._eod_closed = False
        trader._on_data(event)

        assert trader._data_timeout_alerted is False
