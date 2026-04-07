"""
tests/test_reconcile_auto_sync.py — 持仓对账自动修复 + 预热优化 + 持仓恢复测试

测试范围（不连接真实 IB）：
1. Portfolio.force_sync_position() 基本功能
2. LiveTrader._reconcile_positions() 连续计数与自动修复逻辑
3. 孤儿仓位告警升级（不自动认领）
4. 双方持仓不同时自动同步
5. 一致时重置连续计数
6. Strategy._warmup_mode 预热静默
7. LiveTrader._try_recover_position() 持仓恢复
"""
from __future__ import annotations

from datetime import datetime, timezone
from queue import Queue
from unittest.mock import MagicMock, patch

import pytest

from core.events import Bar, FillEvent, OrderSide, TimeFrame
from core.strategy import Strategy
from portfolio.portfolio import BasicPortfolio
from tests.conftest import MockExecutionHandler


# ---------------------------------------------------------------------------
# 辅助工厂
# ---------------------------------------------------------------------------

def _make_config():
    return {
        "symbols": {
            "futures": [
                {"symbol": "MES", "exchange": "CME", "currency": "USD",
                 "multiplier": 5, "tick_size": 0.25, "tick_value": 1.25},
            ],
        },
    }


def _make_portfolio(initial_equity: float = 100_000.0) -> BasicPortfolio:
    return BasicPortfolio(initial_equity, _make_config())


def _make_fill(symbol: str, side: OrderSide, qty: int, price: float) -> FillEvent:
    return FillEvent(
        symbol=symbol, side=side, quantity=qty,
        fill_price=price, commission=0.0,
        strategy="test_strategy", order_id="test_001",
    )


# ---------------------------------------------------------------------------
# 1. Portfolio.force_sync_position()
# ---------------------------------------------------------------------------

class TestForceSync:

    def test_sync_to_zero(self):
        """内部有仓 → 强制归零"""
        p = _make_portfolio()
        p.on_fill(_make_fill("MES", OrderSide.SELL, 2, 6600.0))
        assert p.get_internal_positions()["MES"] == -2
        p.force_sync_position("MES", 0)
        assert p.get_internal_positions() == {}

    def test_sync_to_different_qty(self):
        """内部持仓不同 → 同步为 IB 数量"""
        p = _make_portfolio()
        p.on_fill(_make_fill("MES", OrderSide.BUY, 3, 6600.0))
        p.force_sync_position("MES", 1)
        assert p.get_internal_positions()["MES"] == 1

    def test_sync_nonexistent_to_zero(self):
        """不存在的标的归零 → 无异常"""
        p = _make_portfolio()
        p.force_sync_position("AAPL", 0)
        assert p.get_internal_positions() == {}

    def test_sync_nonexistent_to_nonzero(self):
        """不存在的标的设为非零 → 创建新 Position"""
        p = _make_portfolio()
        p.force_sync_position("AAPL", 5)
        assert p.get_internal_positions()["AAPL"] == 5

    def test_unrealized_pnl_zeroed_on_close(self):
        """归零时 unrealized_pnl 也归零"""
        p = _make_portfolio()
        p.on_fill(_make_fill("MES", OrderSide.BUY, 2, 6600.0))
        pos = p.get_position("MES")
        pos.unrealized_pnl = 150.0
        p.force_sync_position("MES", 0)
        assert pos.unrealized_pnl == 0.0


# ---------------------------------------------------------------------------
# 2. LiveTrader._reconcile_positions() 自动修复
# ---------------------------------------------------------------------------

class TestReconcileAutoSync:
    """测试 LiveTrader 的持仓对账自动修复逻辑。"""

    def _make_trader(self, symbols=None, ib_positions=None):
        """构造最小化 LiveTrader 用于对账测试（不启动主循环）。"""
        from live.trader import LiveTrader

        q = Queue()
        symbols = symbols or ["MES"]
        ib_positions = ib_positions or {}

        mock_data = MagicMock()
        mock_data.symbols = symbols
        mock_data.event_queue = q

        mock_exec = MagicMock()
        mock_exec.get_positions.return_value = ib_positions

        portfolio = _make_portfolio()
        mock_risk = MagicMock()

        # 创建简单策略 mock
        mock_strategy = MagicMock()
        mock_strategy.symbols = symbols
        mock_strategy._position = {s: 0 for s in symbols}

        trader = LiveTrader(
            data_handler=mock_data,
            strategies=[mock_strategy],
            risk_manager=mock_risk,
            execution_handler=mock_exec,
            portfolio=portfolio,
        )
        return trader, portfolio, mock_strategy, mock_exec

    def test_streak_increments(self):
        """差异时连续计数递增"""
        trader, portfolio, _, mock_exec = self._make_trader(
            ib_positions={"MES": -2}
        )
        # 内部无仓，IB 有 -2
        trader._reconcile_positions()
        assert trader._reconcile_streak.get("MES") == 1

        trader._reconcile_positions()
        assert trader._reconcile_streak.get("MES") == 2

    def test_streak_resets_on_match(self):
        """一致后连续计数清零"""
        trader, portfolio, _, mock_exec = self._make_trader(
            ib_positions={"MES": -2}
        )
        trader._reconcile_positions()
        trader._reconcile_positions()
        assert trader._reconcile_streak.get("MES") == 2

        # 现在 IB 也归零
        mock_exec.get_positions.return_value = {}
        trader._reconcile_positions()
        assert trader._reconcile_streak == {}

    def test_orphan_position_not_auto_claimed(self):
        """孤儿仓位（内部=0, IB≠0）不自动认领，告警升级"""
        trader, portfolio, strategy, _ = self._make_trader(
            ib_positions={"MES": -2}
        )
        # 触发3次到达阈值
        for _ in range(3):
            trader._reconcile_positions()

        # 内部持仓仍为0（不自动认领）
        assert portfolio.get_internal_positions() == {}
        assert strategy._position["MES"] == 0

    def test_auto_sync_internal_to_zero(self):
        """内部有仓 + IB=0 → 自动清零"""
        trader, portfolio, strategy, mock_exec = self._make_trader(
            ib_positions={}  # IB 无仓
        )
        # 手动给 Portfolio 加仓位（模拟 Fill 丢失场景）
        portfolio.on_fill(_make_fill("MES", OrderSide.BUY, 2, 6600.0))
        strategy._position["MES"] = 2
        assert portfolio.get_internal_positions()["MES"] == 2

        # 前两次只告警
        trader._reconcile_positions()
        trader._reconcile_positions()
        assert portfolio.get_internal_positions()["MES"] == 2

        # 第三次触发自动修复
        trader._reconcile_positions()
        assert portfolio.get_internal_positions() == {}
        assert strategy._position["MES"] == 0

    def test_auto_sync_qty_mismatch(self):
        """双方都有仓但数量不同 → 同步为 IB"""
        trader, portfolio, strategy, mock_exec = self._make_trader(
            ib_positions={"MES": 1}
        )
        portfolio.on_fill(_make_fill("MES", OrderSide.BUY, 3, 6600.0))
        strategy._position["MES"] = 3

        for _ in range(3):
            trader._reconcile_positions()

        assert portfolio.get_internal_positions()["MES"] == 1
        assert strategy._position["MES"] == 1

    def test_eod_closed_skips_reconcile(self):
        """EOD 后跳过对账"""
        trader, portfolio, _, _ = self._make_trader(ib_positions={"MES": -2})
        trader._eod_closed = True
        trader._reconcile_positions()
        assert trader._reconcile_streak == {}

    def test_multi_symbol_independent_streaks(self):
        """多标的独立计数"""
        trader, portfolio, strategy, mock_exec = self._make_trader(
            symbols=["MES", "SPY"],
            ib_positions={"MES": -2}  # 只有 MES 不一致
        )
        strategy.symbols = ["MES", "SPY"]
        strategy._position = {"MES": 0, "SPY": 0}

        trader._reconcile_positions()
        assert trader._reconcile_streak.get("MES") == 1
        assert "SPY" not in trader._reconcile_streak

    def test_streak_cleared_after_auto_sync(self):
        """自动修复后 streak 清零，不会重复触发"""
        trader, portfolio, strategy, mock_exec = self._make_trader(
            ib_positions={}
        )
        portfolio.on_fill(_make_fill("MES", OrderSide.BUY, 2, 6600.0))
        strategy._position["MES"] = 2

        for _ in range(3):
            trader._reconcile_positions()

        # 修复后 streak 已清除
        assert "MES" not in trader._reconcile_streak
        # 第4次对账不应再触发修复（已经一致了）
        trader._reconcile_positions()
        assert trader._reconcile_streak == {}


# ---------------------------------------------------------------------------
# 3. Strategy._warmup_mode 预热静默
# ---------------------------------------------------------------------------

class TestWarmupMode:
    """测试预热模式下 emit_signal 静默跳过。"""

    def test_warmup_mode_skips_signal(self):
        """预热模式下 emit_signal 不发送信号到队列"""
        from queue import Queue
        from core.events import SignalEvent, OrderSide

        q = Queue()

        class SimpleStrategy(Strategy):
            @property
            def name(self):
                return "test_strat"

            def on_bar(self, event):
                pass

        strat = SimpleStrategy(["MES"], q, {})
        signal = SignalEvent(
            symbol="MES", side=OrderSide.BUY, strength=1.0,
            strategy="test", stop_loss=6600.0,
        )

        # 正常模式：信号进入队列
        strat.emit_signal(signal)
        assert not q.empty()
        q.get()

        # 预热模式：信号被跳过
        strat._warmup_mode = True
        strat.emit_signal(signal)
        assert q.empty()

        # 关闭预热模式后恢复
        strat._warmup_mode = False
        strat.emit_signal(signal)
        assert not q.empty()

    def test_warmup_mode_default_false(self):
        """默认 _warmup_mode = False"""
        from queue import Queue

        class SimpleStrategy(Strategy):
            @property
            def name(self):
                return "test"

            def on_bar(self, event):
                pass

        strat = SimpleStrategy(["MES"], Queue(), {})
        assert strat._warmup_mode is False


# ---------------------------------------------------------------------------
# 4. LiveTrader._try_recover_position() 持仓恢复
# ---------------------------------------------------------------------------

class TestPositionRecovery:
    """测试启动时从 trade_log.db 恢复 IB 持仓。"""

    def _make_trader_with_logger(self, ib_positions=None):
        """构造带 mock trade_logger 的 LiveTrader。"""
        from live.trader import LiveTrader
        import sqlite3

        q = Queue()
        symbols = ["MES"]

        mock_data = MagicMock()
        mock_data.symbols = symbols
        mock_data.event_queue = q

        mock_exec = MagicMock()
        mock_exec.get_positions.return_value = ib_positions or {}

        portfolio = _make_portfolio()
        mock_risk = MagicMock()

        mock_strategy = MagicMock()
        mock_strategy.symbols = symbols
        mock_strategy._position = {"MES": 0}
        mock_strategy._open_positions = {}
        mock_strategy.name = "vwap_revert_mes_1min"

        # 创建内存 SQLite 模拟 trade_logger
        mock_logger = MagicMock()
        conn = sqlite3.connect(":memory:")
        conn.executescript("""
            CREATE TABLE fills (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT, symbol TEXT, side TEXT,
                quantity INTEGER, fill_price REAL,
                commission REAL, strategy TEXT,
                order_id TEXT, realized_pnl REAL
            );
        """)
        mock_logger._conn = conn

        trader = LiveTrader(
            data_handler=mock_data,
            strategies=[mock_strategy],
            risk_manager=mock_risk,
            execution_handler=mock_exec,
            portfolio=portfolio,
            trade_logger=mock_logger,
        )
        return trader, portfolio, mock_strategy, conn

    def test_recover_from_db(self):
        """DB有匹配开仓记录 → 恢复成功"""
        trader, portfolio, strategy, conn = self._make_trader_with_logger(
            ib_positions={"MES": -2}
        )
        # 插入开仓记录
        conn.execute(
            "INSERT INTO fills (timestamp, symbol, side, quantity, fill_price, "
            "commission, strategy, order_id, realized_pnl) VALUES "
            "(?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("2026-03-24T14:10:05", "MES", "SELL", 2, 6609.75,
             0.0, "vwap_revert_mes_1min", "59", 0.0),
        )
        conn.commit()

        result = trader._try_recover_position(strategy, "MES", -2)
        assert result is True
        assert portfolio.get_internal_positions()["MES"] == -2
        assert strategy._position["MES"] == -2

    def test_no_db_record(self):
        """DB无记录 → 恢复失败"""
        trader, portfolio, strategy, _ = self._make_trader_with_logger(
            ib_positions={"MES": -2}
        )
        result = trader._try_recover_position(strategy, "MES", -2)
        assert result is False
        assert portfolio.get_internal_positions() == {}

    def test_direction_mismatch(self):
        """DB记录方向不匹配 → 恢复失败"""
        trader, portfolio, strategy, conn = self._make_trader_with_logger(
            ib_positions={"MES": 2}  # IB 多头
        )
        # 但 DB 最近一笔是 SELL（空头开仓）
        conn.execute(
            "INSERT INTO fills (timestamp, symbol, side, quantity, fill_price, "
            "commission, strategy, order_id, realized_pnl) VALUES "
            "(?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("2026-03-24T14:10:05", "MES", "SELL", 2, 6609.75,
             0.0, "vwap_revert_mes_1min", "59", 0.0),
        )
        conn.commit()

        result = trader._try_recover_position(strategy, "MES", 2)
        assert result is False

    def test_no_trade_logger(self):
        """无 trade_logger → 恢复失败"""
        from live.trader import LiveTrader

        q = Queue()
        mock_data = MagicMock()
        mock_data.symbols = ["MES"]
        mock_data.event_queue = q

        trader = LiveTrader(
            data_handler=mock_data,
            strategies=[MagicMock()],
            risk_manager=MagicMock(),
            execution_handler=MagicMock(),
            portfolio=_make_portfolio(),
        )
        mock_strat = MagicMock()
        mock_strat.name = "test"
        result = trader._try_recover_position(mock_strat, "MES", -2)
        assert result is False
