"""
tests/test_production_safety.py — 生产安全功能测试

测试范围（全部不连接真实 IB）：
  1. 持仓对账（Portfolio.reconcile_positions）
  2. 订单超时处理（IBExecutionHandler.check_stale_orders）
  3. 日志轮转配置
  4. 市场日历（节假日、半日交易、浮动假期）
  5. LiveTrader 集成（对账调用、超时检查、节假日启动拦截）
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone, time as dtime
from queue import Queue
from unittest.mock import MagicMock, patch

import pytest
import pytz

from core.events import (
    Bar, DataEvent, FillEvent, OrderEvent, OrderSide, OrderType,
    SignalEvent, TimeFrame,
)
from tests.conftest import MockExecutionHandler, make_bar

ET = pytz.timezone("America/New_York")


# ===========================================================================
# 1. 持仓对账
# ===========================================================================

class TestPositionReconciliation:

    def _make_portfolio(self):
        from portfolio.portfolio import BasicPortfolio
        config = {
            "symbols": {"futures": [{"symbol": "MES", "exchange": "CME", "currency": "USD",
                                     "tick_size": 0.25, "tick_value": 1.25, "multiplier": 5}]},
            "contract_specs": {},
        }
        return BasicPortfolio(initial_equity=100000, config=config)

    def test_empty_positions_match(self):
        """空持仓对账应一致"""
        portfolio = self._make_portfolio()
        discrepancies = portfolio.reconcile_positions({})
        assert discrepancies == []

    def test_matching_positions(self):
        """相同持仓对账应一致"""
        portfolio = self._make_portfolio()
        # 模拟持仓
        fill = FillEvent(symbol="MES", side=OrderSide.BUY, quantity=2,
                         fill_price=5000.0, commission=2.05, strategy="test")
        portfolio.on_fill(fill)

        discrepancies = portfolio.reconcile_positions({"MES": 2})
        assert discrepancies == []

    def test_position_mismatch(self):
        """持仓不一致应返回差异"""
        portfolio = self._make_portfolio()
        fill = FillEvent(symbol="MES", side=OrderSide.BUY, quantity=2,
                         fill_price=5000.0, commission=2.05, strategy="test")
        portfolio.on_fill(fill)

        discrepancies = portfolio.reconcile_positions({"MES": 3})
        assert len(discrepancies) == 1
        assert "MES" in discrepancies[0]
        assert "内部=2" in discrepancies[0]
        assert "IB=3" in discrepancies[0]

    def test_broker_has_extra_position(self):
        """经纪商有额外持仓（Portfolio 无）"""
        portfolio = self._make_portfolio()
        discrepancies = portfolio.reconcile_positions({"ES": 1})
        assert len(discrepancies) == 1
        assert "ES" in discrepancies[0]

    def test_portfolio_has_extra_position(self):
        """Portfolio 有持仓但经纪商无"""
        portfolio = self._make_portfolio()
        fill = FillEvent(symbol="MES", side=OrderSide.BUY, quantity=1,
                         fill_price=5000.0, commission=2.05, strategy="test")
        portfolio.on_fill(fill)

        discrepancies = portfolio.reconcile_positions({})
        assert len(discrepancies) == 1

    def test_get_internal_positions(self):
        """get_internal_positions 应返回非零持仓"""
        portfolio = self._make_portfolio()
        fill = FillEvent(symbol="MES", side=OrderSide.BUY, quantity=3,
                         fill_price=5000.0, commission=2.05, strategy="test")
        portfolio.on_fill(fill)

        positions = portfolio.get_internal_positions()
        assert positions == {"MES": 3}

    def test_get_internal_positions_excludes_zero(self):
        """持仓归零后不应出现在快照中"""
        portfolio = self._make_portfolio()
        # 开仓再平仓
        portfolio.on_fill(FillEvent(symbol="MES", side=OrderSide.BUY, quantity=1,
                                    fill_price=5000.0, commission=2.05, strategy="test"))
        portfolio.on_fill(FillEvent(symbol="MES", side=OrderSide.SELL, quantity=1,
                                    fill_price=5010.0, commission=2.05, strategy="test"))

        positions = portfolio.get_internal_positions()
        assert positions == {}


# ===========================================================================
# 2. 订单超时
# ===========================================================================

class TestOrderTimeout:

    def test_check_stale_orders_empty(self):
        """无未成交订单时应返回空列表"""
        from execution.ib_connection import IBConnectionManager
        IBConnectionManager.reset()
        mgr = IBConnectionManager.get_instance()

        with patch.object(mgr._ib, 'connect'):
            from execution.ib_execution import IBExecutionHandler
            q = Queue()
            config = {
                "ib": {"host": "127.0.0.1", "port": 7497, "client_id": 1, "timeout": 30},
                "symbols": {"futures": [{"symbol": "MES", "exchange": "CME", "currency": "USD",
                                         "tick_size": 0.25, "tick_value": 1.25}]},
                "backtest": {"commission_per_contract": 2.05},
            }
            handler = IBExecutionHandler(event_queue=q, config=config)
            stale = handler.check_stale_orders()
            assert stale == []

        IBConnectionManager.reset()

    def test_check_stale_orders_detects_timeout(self):
        """应检测超时订单"""
        from execution.ib_connection import IBConnectionManager
        IBConnectionManager.reset()
        mgr = IBConnectionManager.get_instance()

        with patch.object(mgr._ib, 'connect'):
            from execution.ib_execution import IBExecutionHandler
            q = Queue()
            config = {
                "ib": {"host": "127.0.0.1", "port": 7497, "client_id": 1, "timeout": 30},
                "symbols": {"futures": [{"symbol": "MES", "exchange": "CME", "currency": "USD",
                                         "tick_size": 0.25, "tick_value": 1.25}]},
                "backtest": {"commission_per_contract": 2.05},
            }
            handler = IBExecutionHandler(event_queue=q, config=config)
            handler._order_timeout_seconds = 60

            # 模拟一个 3 分钟前的订单
            order = OrderEvent(symbol="MES", side=OrderSide.BUY, quantity=1,
                               order_type=OrderType.MARKET, strategy="test")
            handler._open_orders[100] = order
            handler._order_timestamps[100] = datetime.now(timezone.utc) - timedelta(seconds=200)

            with patch.object(handler, 'cancel_order', return_value=True):
                stale = handler.check_stale_orders()

            assert len(stale) == 1
            assert stale[0]["order_id"] == 100
            assert stale[0]["symbol"] == "MES"
            # 订单应从 open_orders 中移除
            assert 100 not in handler._open_orders

        IBConnectionManager.reset()

    def test_fresh_orders_not_stale(self):
        """新订单不应被标记为超时"""
        from execution.ib_connection import IBConnectionManager
        IBConnectionManager.reset()
        mgr = IBConnectionManager.get_instance()

        with patch.object(mgr._ib, 'connect'):
            from execution.ib_execution import IBExecutionHandler
            q = Queue()
            config = {
                "ib": {"host": "127.0.0.1", "port": 7497, "client_id": 1, "timeout": 30},
                "symbols": {"futures": [{"symbol": "MES", "exchange": "CME", "currency": "USD",
                                         "tick_size": 0.25, "tick_value": 1.25}]},
                "backtest": {"commission_per_contract": 2.05},
            }
            handler = IBExecutionHandler(event_queue=q, config=config)

            order = OrderEvent(symbol="MES", side=OrderSide.BUY, quantity=1,
                               order_type=OrderType.MARKET, strategy="test")
            handler._open_orders[200] = order
            handler._order_timestamps[200] = datetime.now(timezone.utc)  # 刚下的

            stale = handler.check_stale_orders()
            assert stale == []
            assert 200 in handler._open_orders

        IBConnectionManager.reset()


# ===========================================================================
# 3. 市场日历
# ===========================================================================

class TestMarketCalendar:

    def setup_method(self):
        from data.market_calendar import MarketCalendar
        self.cal = MarketCalendar()

    def test_weekday_is_trading_day(self):
        """普通工作日应为交易日"""
        assert self.cal.is_trading_day(date(2026, 3, 10))  # Tuesday

    def test_weekend_not_trading_day(self):
        """周末不是交易日"""
        assert not self.cal.is_trading_day(date(2026, 3, 14))  # Saturday
        assert not self.cal.is_trading_day(date(2026, 3, 15))  # Sunday

    def test_christmas_not_trading_day(self):
        """圣诞节（12/25）不是交易日"""
        assert not self.cal.is_trading_day(date(2026, 12, 25))  # Friday

    def test_new_years_day(self):
        """元旦不是交易日"""
        assert not self.cal.is_trading_day(date(2026, 1, 1))  # Thursday

    def test_thanksgiving(self):
        """感恩节（11月第4个周四）不是交易日"""
        assert not self.cal.is_trading_day(date(2026, 11, 26))  # Thanksgiving 2026

    def test_mlk_day(self):
        """Martin Luther King Jr. Day 不是交易日"""
        assert not self.cal.is_trading_day(date(2026, 1, 19))  # 3rd Monday

    def test_good_friday(self):
        """Good Friday 不是交易日"""
        # 2026 Easter is April 5, Good Friday is April 3
        assert not self.cal.is_trading_day(date(2026, 4, 3))

    def test_independence_day_observed(self):
        """独立日周末顺延"""
        # 2026-07-04 is Saturday → observed Friday 07-03
        assert not self.cal.is_trading_day(date(2026, 7, 3))

    def test_thanksgiving_eve_early_close(self):
        """感恩节前一天应为半日交易"""
        # 2026 Thanksgiving = Nov 26 (Thu), eve = Nov 25 (Wed)
        assert self.cal.is_early_close(date(2026, 11, 25))
        assert self.cal.get_early_close_time(date(2026, 11, 25)) == dtime(13, 0)

    def test_christmas_eve_early_close(self):
        """圣诞节前一天应为半日交易（若为工作日）"""
        # 2026-12-24 is Thursday, 12-25 is Friday (holiday)
        assert self.cal.is_early_close(date(2026, 12, 24))

    def test_normal_day_not_early_close(self):
        """普通交易日不是半日交易"""
        assert not self.cal.is_early_close(date(2026, 3, 10))
        assert self.cal.get_early_close_time(date(2026, 3, 10)) is None

    def test_get_holidays_returns_sorted(self):
        """get_holidays 应返回排序的假期列表"""
        holidays = self.cal.get_holidays(2026)
        assert len(holidays) >= 9  # 至少 9 个假期
        assert holidays == sorted(holidays)

    def test_next_trading_day_skips_weekend(self):
        """next_trading_day 应跳过周末"""
        # 2026-03-13 is Friday, next trading day = Monday 03-16
        assert self.cal.next_trading_day(date(2026, 3, 13)) == date(2026, 3, 16)

    def test_next_trading_day_skips_holiday(self):
        """next_trading_day 应跳过假期"""
        # 2026-12-24 (Thu early close) is still trading, 12-25 (Fri) is Christmas
        # next trading day after 12-24 = 12-28 (Mon)
        assert self.cal.next_trading_day(date(2026, 12, 25)) == date(2026, 12, 28)

    def test_memorial_day(self):
        """Memorial Day（5月最后一个周一）不是交易日"""
        assert not self.cal.is_trading_day(date(2026, 5, 25))  # Last Monday of May 2026

    def test_labor_day(self):
        """Labor Day（9月第1个周一）不是交易日"""
        assert not self.cal.is_trading_day(date(2026, 9, 7))  # 1st Monday of Sep 2026


# ===========================================================================
# 4. LiveTrader 集成
# ===========================================================================

class TestLiveTraderProductionSafety:

    def _make_trader(self):
        from live.trader import LiveTrader

        q = Queue()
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

        alert = MagicMock()

        trader = LiveTrader(
            data_handler=mock_data,
            strategies=[mock_strategy],
            risk_manager=risk_mgr,
            execution_handler=mock_exec,
            portfolio=portfolio,
            alert_manager=alert,
        )

        return trader, alert, mock_exec

    def test_reconcile_detects_mismatch(self):
        """LiveTrader._reconcile_positions 应检测并告警持仓差异"""
        trader, alert, mock_exec = self._make_trader()

        # 模拟 IB 有持仓但 Portfolio 无
        mock_exec._positions["MES"] = 2

        trader._reconcile_positions()
        alert.send.assert_called_once()
        assert "持仓对账异常" in alert.send.call_args[0][0]

    def test_reconcile_no_alert_when_matched(self):
        """持仓一致时不应告警"""
        trader, alert, mock_exec = self._make_trader()
        trader._reconcile_positions()
        alert.send.assert_not_called()

    def test_stale_order_check_no_crash(self):
        """订单超时检查不应崩溃（MockExecutionHandler 无 check_stale_orders）"""
        trader, alert, mock_exec = self._make_trader()
        # MockExecutionHandler 没有 check_stale_orders，应静默跳过
        trader._check_stale_orders()

    def test_holiday_blocks_startup(self):
        """节假日启动应直接返回"""
        trader, alert, mock_exec = self._make_trader()

        # Mock 当前时间为圣诞节
        with patch('live.trader.datetime') as mock_dt:
            mock_dt.now.return_value = datetime(2026, 12, 25, 9, 0, tzinfo=ET)
            mock_dt.side_effect = lambda *a, **k: datetime(*a, **k)
            trader.run()

        # 不应调用 connect
        mock_exec._connected = True  # 已在 setup 中 connected
        # run() 应直接返回（非交易日）
        trader._data.connect.assert_not_called()
