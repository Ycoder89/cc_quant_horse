"""
tests/test_phase4.py — 阶段四：监控与运营模块测试

覆盖：
  - TradeLogger:   SQLite 读写、信号/订单/成交记录、每日快照
  - Dashboard:     看板渲染（不崩溃即可）
  - DailyReporter: 每日报告生成
  - AlertManager:  告警去重、session 重置
  - LiveTrader 集成: 监控组件正确注入和调用

不连 IB，不发送真实邮件。
"""
from __future__ import annotations

import os
import sqlite3
import tempfile
from datetime import datetime, timezone
from queue import Queue

import pytest

from core.events import (
    Bar, DataEvent, FillEvent, OrderEvent, OrderSide, OrderType, SignalEvent,
)
from tests.conftest import MockExecutionHandler, make_bar


# ---------------------------------------------------------------------------
# 通用 fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def tmp_db_path():
    """临时 SQLite 数据库路径"""
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
        path = f.name
    yield path
    if os.path.exists(path):
        os.remove(path)


@pytest.fixture
def test_config(tmp_db_path):
    """包含监控配置的测试 config"""
    return {
        "monitoring": {
            "trade_log_db": tmp_db_path,
            "dashboard_enabled": True,
            "dashboard_refresh_bars": 1,
            "daily_reports_dir": tempfile.mkdtemp(),
            "alert": {
                "enabled": False,  # 测试不发邮件
            },
        },
        "account": {
            "initial_equity": 100_000,
            "mode": "paper",
        },
        "symbols": {
            "futures": [
                {
                    "symbol": "MES",
                    "exchange": "CME",
                    "currency": "USD",
                    "multiplier": 5,
                    "tick_size": 0.25,
                    "tick_value": 1.25,
                },
            ],
        },
        "contract_specs": {
            "MES": {
                "tick_size": 0.25,
                "tick_value": 1.25,
                "min_quantity": 1,
                "max_quantity": 20,
            },
        },
        "risk": {
            "max_risk_per_trade": 0.005,
            "max_daily_loss": 0.06,
            "max_consecutive_losses": 2,
            "max_trades_per_day": 6,
        },
        "backtest": {
            "commission_per_contract": 2.05,
            "slippage_ticks": 1,
        },
    }


@pytest.fixture
def sample_signal():
    return SignalEvent(
        symbol="MES",
        side=OrderSide.BUY,
        strength=1.0,
        strategy="orb_mes_1min",
        stop_loss=5490.0,
        take_profit=5510.0,
    )


@pytest.fixture
def sample_order():
    return OrderEvent(
        symbol="MES",
        side=OrderSide.BUY,
        quantity=2,
        order_type=OrderType.MARKET,
        strategy="orb_mes_1min",
    )


@pytest.fixture
def sample_fill():
    return FillEvent(
        symbol="MES",
        side=OrderSide.BUY,
        quantity=2,
        fill_price=5500.0,
        commission=4.10,
        strategy="orb_mes_1min",
        order_id="ib_001",
    )


# ===========================================================================
# TradeLogger 测试
# ===========================================================================

class TestTradeLogger:
    """结构化交易日志测试"""

    def test_create_tables(self, test_config):
        from monitoring.trade_logger import TradeLogger
        tl = TradeLogger(test_config)
        # 验证表存在
        conn = sqlite3.connect(test_config["monitoring"]["trade_log_db"])
        tables = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()]
        conn.close()
        tl.close()
        assert "signals" in tables
        assert "orders" in tables
        assert "fills" in tables
        assert "daily_equity" in tables

    def test_log_signal(self, test_config, sample_signal):
        from monitoring.trade_logger import TradeLogger
        tl = TradeLogger(test_config)
        tl.log_signal(sample_signal)
        rows = tl.get_today_signals(sample_signal.timestamp.strftime("%Y-%m-%d"))
        tl.close()
        assert len(rows) == 1
        assert rows[0]["symbol"] == "MES"
        assert rows[0]["side"] == "BUY"
        assert rows[0]["strategy"] == "orb_mes_1min"

    def test_log_order(self, test_config, sample_order):
        from monitoring.trade_logger import TradeLogger
        tl = TradeLogger(test_config)
        tl.log_order(sample_order)
        # 直接查询验证
        conn = sqlite3.connect(test_config["monitoring"]["trade_log_db"])
        count = conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
        conn.close()
        tl.close()
        assert count == 1

    def test_log_fill(self, test_config, sample_fill):
        from monitoring.trade_logger import TradeLogger
        tl = TradeLogger(test_config)
        tl.log_fill(sample_fill, realized_pnl=25.0)
        today = sample_fill.timestamp.strftime("%Y-%m-%d")
        rows = tl.get_today_fills(today)
        tl.close()
        assert len(rows) == 1
        assert rows[0]["fill_price"] == 5500.0
        assert rows[0]["realized_pnl"] == 25.0

    def test_log_daily_equity(self, test_config):
        from monitoring.trade_logger import TradeLogger
        tl = TradeLogger(test_config)
        tl.log_daily_equity("2026-03-14", 100500.0, 100000.0, 500.0, 3, 2, 1)
        history = tl.get_equity_history(30)
        tl.close()
        assert len(history) == 1
        assert history[0]["date"] == "2026-03-14"
        assert history[0]["equity"] == 100500.0
        assert history[0]["daily_pnl"] == 500.0

    def test_daily_equity_upsert(self, test_config):
        """同一天重复写入应覆盖"""
        from monitoring.trade_logger import TradeLogger
        tl = TradeLogger(test_config)
        tl.log_daily_equity("2026-03-14", 100500.0, 100000.0, 500.0)
        tl.log_daily_equity("2026-03-14", 100800.0, 100000.0, 800.0)
        history = tl.get_equity_history(30)
        tl.close()
        assert len(history) == 1
        assert history[0]["equity"] == 100800.0

    def test_multiple_fills(self, test_config, sample_fill):
        """记录多笔成交"""
        from monitoring.trade_logger import TradeLogger
        tl = TradeLogger(test_config)
        tl.log_fill(sample_fill, 10.0)
        tl.log_fill(sample_fill, -5.0)
        tl.log_fill(sample_fill, 20.0)
        today = sample_fill.timestamp.strftime("%Y-%m-%d")
        rows = tl.get_today_fills(today)
        tl.close()
        assert len(rows) == 3


# ===========================================================================
# Dashboard 测试
# ===========================================================================

class TestDashboard:
    """终端看板测试（验证不崩溃即可）"""

    def test_build_lines(self, test_config):
        from monitoring.dashboard import Dashboard
        from risk.risk_manager import BasicRiskManager
        from portfolio.portfolio import BasicPortfolio

        queue = Queue()
        risk_mgr = BasicRiskManager(queue, test_config)
        portfolio = BasicPortfolio(100_000, test_config)

        dash = Dashboard(portfolio, risk_mgr, test_config)
        bar = make_bar(symbol="MES", close=5500.0)
        bars = {"MES": bar}

        # 渲染应该不崩溃
        lines = dash._build_lines()
        assert len(lines) > 10
        assert any("持仓" in line for line in lines)
        assert any("盈亏" in line for line in lines)
        assert any("风控" in line for line in lines)

    def test_update_no_crash(self, test_config):
        from monitoring.dashboard import Dashboard
        from risk.risk_manager import BasicRiskManager
        from portfolio.portfolio import BasicPortfolio

        queue = Queue()
        risk_mgr = BasicRiskManager(queue, test_config)
        portfolio = BasicPortfolio(100_000, test_config)

        # 禁用看板避免清屏干扰测试输出
        test_config["monitoring"]["dashboard_enabled"] = False
        dash = Dashboard(portfolio, risk_mgr, test_config)

        bar = make_bar(symbol="MES", close=5500.0)
        dash.update({"MES": bar}, 1)
        # 没有异常就算通过

    def test_with_position(self, test_config):
        from monitoring.dashboard import Dashboard
        from risk.risk_manager import BasicRiskManager
        from portfolio.portfolio import BasicPortfolio
        from core.portfolio import Position

        queue = Queue()
        risk_mgr = BasicRiskManager(queue, test_config)
        portfolio = BasicPortfolio(100_000, test_config)

        # 模拟持仓
        portfolio._positions["MES"] = Position(
            symbol="MES", quantity=2, avg_price=5490.0,
            unrealized_pnl=25.0,
        )

        dash = Dashboard(portfolio, risk_mgr, test_config)
        lines = dash._build_lines()
        # 应该显示 MES 持仓
        assert any("MES" in line and "多" in line for line in lines)


# ===========================================================================
# DailyReporter 测试
# ===========================================================================

class TestDailyReporter:
    """每日报告测试"""

    def test_generate_report(self, test_config, sample_fill):
        from monitoring.trade_logger import TradeLogger
        from monitoring.daily_report import DailyReporter
        from portfolio.portfolio import BasicPortfolio

        tl = TradeLogger(test_config)
        portfolio = BasicPortfolio(100_000, test_config)

        # 先记录一笔成交
        tl.log_fill(sample_fill, realized_pnl=50.0)
        today = sample_fill.timestamp.strftime("%Y-%m-%d")

        reporter = DailyReporter(tl, portfolio, test_config)
        csv_path = reporter.generate(today)

        # 验证 CSV 文件生成
        assert csv_path != ""
        assert os.path.exists(csv_path)

        # 验证每日快照已记录
        history = tl.get_equity_history(1)
        assert len(history) == 1
        tl.close()

    def test_generate_no_fills(self, test_config):
        """无成交时也应正常运行"""
        from monitoring.trade_logger import TradeLogger
        from monitoring.daily_report import DailyReporter
        from portfolio.portfolio import BasicPortfolio

        tl = TradeLogger(test_config)
        portfolio = BasicPortfolio(100_000, test_config)

        reporter = DailyReporter(tl, portfolio, test_config)
        csv_path = reporter.generate("2026-03-14")
        # 无成交时不生成 CSV
        assert csv_path == ""
        tl.close()


# ===========================================================================
# AlertManager 测试
# ===========================================================================

class TestAlertManager:
    """告警系统测试"""

    def test_dedup(self, test_config):
        """同类告警只发一次"""
        from monitoring.alert import AlertManager

        am = AlertManager(test_config)
        am.send("测试告警", "第一次")
        am.send("测试告警", "第二次（应被去重）")
        assert len(am._sent_today) == 1

    def test_session_reset(self, test_config):
        """新交易日重置去重"""
        from monitoring.alert import AlertManager

        am = AlertManager(test_config)
        am.send("测试告警", "第一次")
        assert len(am._sent_today) == 1

        am.on_session_start("2026-03-15")
        assert len(am._sent_today) == 0

    def test_alert_methods_no_crash(self, test_config):
        """所有预定义告警方法不崩溃"""
        from monitoring.alert import AlertManager

        am = AlertManager(test_config)
        am.alert_connection_lost("详情")
        am.alert_connection_restored()
        am.alert_consecutive_losses(2, -500.0)
        am.alert_daily_loss_limit(-6000.0, 6000.0)
        am.alert_eod_close(1, "2026-03-14")
        am.alert_system_error("test error")

    def test_subject_prefix_contains_mode(self, test_config):
        """告警主题应包含 PAPER 标识"""
        from monitoring.alert import AlertManager

        am = AlertManager(test_config)
        assert "PAPER" in am._subject_prefix


# ===========================================================================
# LiveTrader 监控集成测试
# ===========================================================================

class TestLiveTraderMonitoring:
    """验证 LiveTrader 正确调用监控组件"""

    def test_init_with_monitoring(self, test_config):
        """LiveTrader 接受监控组件"""
        from live.trader import LiveTrader
        from monitoring.trade_logger import TradeLogger
        from monitoring.dashboard import Dashboard
        from monitoring.daily_report import DailyReporter
        from monitoring.alert import AlertManager
        from risk.risk_manager import BasicRiskManager
        from portfolio.portfolio import BasicPortfolio

        queue = Queue()
        from tests.conftest import MockExecutionHandler, MockDataHandler, make_bar_series
        mock_data = MockDataHandler(["MES"], make_bar_series(n=10), queue)
        mock_exec = MockExecutionHandler(queue)

        risk_mgr = BasicRiskManager(queue, test_config, mock_exec)
        portfolio = BasicPortfolio(100_000, test_config, risk_mgr, mock_exec)

        tl = TradeLogger(test_config)
        am = AlertManager(test_config)
        dash = Dashboard(portfolio, risk_mgr, test_config)
        test_config["monitoring"]["dashboard_enabled"] = False
        dr = DailyReporter(tl, portfolio, test_config)

        trader = LiveTrader(
            data_handler=mock_data,
            strategies=[],
            risk_manager=risk_mgr,
            execution_handler=mock_exec,
            portfolio=portfolio,
            trade_logger=tl,
            dashboard=dash,
            daily_reporter=dr,
            alert_manager=am,
        )
        assert trader._trade_logger is tl
        assert trader._dashboard is dash
        assert trader._daily_reporter is dr
        assert trader._alert is am
        tl.close()

    def test_init_without_monitoring(self, test_config):
        """LiveTrader 无监控组件时也不崩溃"""
        from live.trader import LiveTrader
        from risk.risk_manager import BasicRiskManager
        from portfolio.portfolio import BasicPortfolio

        queue = Queue()
        from tests.conftest import MockExecutionHandler, MockDataHandler, make_bar_series
        mock_data = MockDataHandler(["MES"], make_bar_series(n=10), queue)
        mock_exec = MockExecutionHandler(queue)

        risk_mgr = BasicRiskManager(queue, test_config, mock_exec)
        portfolio = BasicPortfolio(100_000, test_config, risk_mgr, mock_exec)

        trader = LiveTrader(
            data_handler=mock_data,
            strategies=[],
            risk_manager=risk_mgr,
            execution_handler=mock_exec,
            portfolio=portfolio,
        )
        assert trader._trade_logger is None
        assert trader._dashboard is None
