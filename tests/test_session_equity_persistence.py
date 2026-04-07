"""
tests/test_session_equity_persistence.py — 收盘净值持久化 + _day_start_equity 还原测试

Bug T 修复验证：
  终端重启后 _day_start_equity 被还原为上次收盘净值，而非 initial_equity($100,000)
  确保监控面板 today_pnl 显示正确（今日 PnL，而非累计 PnL）

测试范围：
1. _save_close_equity() / _load_close_equity() 基本读写
2. 文件不存在时 _load_close_equity() 返回 None（不崩溃）
3. _on_new_session() 调用后 _day_start_equity 被正确还原
4. 无 heartbeat_path 时不写文件，不崩溃
5. 文件损坏时优雅降级，_day_start_equity 使用 current_equity()
"""
from __future__ import annotations

import json
import tempfile
from pathlib import Path
from queue import Queue
from unittest.mock import MagicMock

import pytest

from core.events import FillEvent, OrderSide
from portfolio.portfolio import BasicPortfolio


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


def _make_fill(side: OrderSide, qty: int, price: float,
               strategy: str = "vwap_revert_mes_1min") -> FillEvent:
    return FillEvent(
        symbol="MES", side=side, quantity=qty,
        fill_price=price, commission=0.0,
        strategy=strategy, order_id="test_001",
    )


def _make_trader(heartbeat_path: str | None = None):
    """构造最小化 LiveTrader，不启动主循环。"""
    from live.trader import LiveTrader

    q = Queue()
    mock_data = MagicMock()
    mock_data.symbols = ["MES"]
    mock_data.event_queue = q

    mock_exec = MagicMock()
    mock_exec.get_positions.return_value = {}

    portfolio = BasicPortfolio(100_000.0, _make_config())
    mock_risk = MagicMock()
    mock_strategy = MagicMock()
    mock_strategy.symbols = ["MES"]
    mock_strategy._position = {"MES": 0}
    mock_strategy.name = "vwap_revert_mes_1min"

    trader = LiveTrader(
        data_handler=mock_data,
        strategies=[mock_strategy],
        risk_manager=mock_risk,
        execution_handler=mock_exec,
        portfolio=portfolio,
        heartbeat_path=heartbeat_path,
    )
    return trader, portfolio


# ---------------------------------------------------------------------------
# 1. 基本读写
# ---------------------------------------------------------------------------

class TestSaveLoadCloseEquity:

    def test_save_creates_file(self, tmp_path):
        hb = str(tmp_path / "heartbeat_vwap.json")
        trader, portfolio = _make_trader(hb)

        # 模拟累计 PnL -$222（代表 8 天运行后的真实状态）
        portfolio._realized_pnl_total = -222.0
        assert portfolio.current_equity() == pytest.approx(99_778.0)

        trader._save_close_equity()

        equity_file = tmp_path / "session_equity_vwap.json"
        assert equity_file.exists()
        data = json.loads(equity_file.read_text())
        assert data["equity"] == pytest.approx(99_778.0)

    def test_load_returns_saved_value(self, tmp_path):
        hb = str(tmp_path / "heartbeat_vwap.json")
        trader, portfolio = _make_trader(hb)

        portfolio._realized_pnl_total = -222.0
        trader._save_close_equity()

        loaded = trader._load_close_equity()
        assert loaded == pytest.approx(99_778.0)

    def test_load_returns_none_if_no_file(self, tmp_path):
        hb = str(tmp_path / "heartbeat_vwap.json")
        trader, _ = _make_trader(hb)

        result = trader._load_close_equity()
        assert result is None


# ---------------------------------------------------------------------------
# 2. 无 heartbeat_path 时安全降级
# ---------------------------------------------------------------------------

class TestNoHeartbeatPath:

    def test_save_no_path_does_not_raise(self):
        trader, portfolio = _make_trader(heartbeat_path=None)
        trader._save_close_equity()  # 不应抛异常

    def test_load_no_path_returns_none(self):
        trader, _ = _make_trader(heartbeat_path=None)
        assert trader._load_close_equity() is None

    def test_on_new_session_no_path_does_not_raise(self):
        """无 heartbeat_path 时 _on_new_session 正常运行"""
        trader, _ = _make_trader(heartbeat_path=None)
        trader._on_new_session("2026-03-26")  # 不应抛异常


# ---------------------------------------------------------------------------
# 3. _on_new_session 正确还原 _day_start_equity
# ---------------------------------------------------------------------------

class TestOnNewSessionRestoresEquity:

    def test_day_start_equity_restored_from_file(self, tmp_path):
        """
        核心 Bug T 验证：
        - 昨日收盘净值 $99,778（已持久化）
        - 终端重启后 portfolio._realized_pnl_total = 0（已被清零）
        - _on_new_session 后 _day_start_equity 应还原为 $99,778，而非 $100,000
        """
        hb = str(tmp_path / "heartbeat_vwap.json")
        equity_file = tmp_path / "session_equity_vwap.json"

        # 模拟昨日已保存的收盘净值文件
        equity_file.write_text(json.dumps({"equity": 99_778.0, "ts": "2026-03-25T21:00:00"}),
                               encoding="utf-8")

        # 新建 trader（模拟重启后 portfolio 从零开始）
        trader, portfolio = _make_trader(hb)
        assert portfolio.current_equity() == pytest.approx(100_000.0)  # 重启后初始值

        trader._on_new_session("2026-03-26")

        # _day_start_equity 应被还原为昨日收盘净值
        assert portfolio._day_start_equity == pytest.approx(99_778.0)

    def test_day_start_equity_uses_current_when_no_file(self, tmp_path):
        """无持久化文件时（首次启动），_day_start_equity = current_equity()"""
        hb = str(tmp_path / "heartbeat_vwap.json")
        trader, portfolio = _make_trader(hb)

        # 模拟 7 天内已有一些 PnL（terminal 未重启过）
        portfolio._realized_pnl_total = 50.0

        trader._on_new_session("2026-03-26")

        # 无文件：使用 current_equity = $100,050
        assert portfolio._day_start_equity == pytest.approx(100_050.0)

    def test_today_pnl_correct_after_restore(self, tmp_path):
        """
        端到端验证：还原后 today_pnl 显示正确
        场景：终端重启后 IB 回放历史成交，_realized_pnl_total = -222（历史累计亏损）
              _on_new_session 还原 _day_start_equity = $99,778（昨日收盘）
              今日交易 -$7.50，today_pnl 应为 -$7.50（不是 -$222）

        注意：测试须先模拟"IB 回放历史成交"让 portfolio 达到昨日收盘状态，
              再调用 _on_new_session，才能正确验证 today_pnl 计算。
        """
        hb = str(tmp_path / "heartbeat_vwap.json")
        equity_file = tmp_path / "session_equity_vwap.json"
        equity_file.write_text(json.dumps({"equity": 99_778.0, "ts": "2026-03-25T21:00:00"}),
                               encoding="utf-8")

        trader, portfolio = _make_trader(hb)

        # 模拟 IB 回放历史成交：历史累计亏损 -$222（portfolio 恢复到昨日收盘状态）
        portfolio._realized_pnl_total = -222.0
        assert portfolio.current_equity() == pytest.approx(99_778.0)

        trader._on_new_session("2026-03-26")

        # _day_start_equity 从文件还原 = $99,778（= current_equity，符合预期）
        assert portfolio._day_start_equity == pytest.approx(99_778.0)

        # 模拟今日 VWAP 的两笔交易净 -$7.50
        portfolio._realized_pnl_total += -7.50

        today_pnl = portfolio.current_equity() - portfolio._day_start_equity
        assert today_pnl == pytest.approx(-7.50)


# ---------------------------------------------------------------------------
# 4. 文件损坏时优雅降级
# ---------------------------------------------------------------------------

class TestCorruptedEquityFile:

    def test_corrupted_file_falls_back_gracefully(self, tmp_path):
        """文件内容损坏时 _load_close_equity 返回 None，不崩溃"""
        hb = str(tmp_path / "heartbeat_vwap.json")
        equity_file = tmp_path / "session_equity_vwap.json"
        equity_file.write_text("不是有效的 JSON 内容 {{{ broken", encoding="utf-8")

        trader, portfolio = _make_trader(hb)
        result = trader._load_close_equity()
        assert result is None

    def test_on_new_session_with_corrupted_file(self, tmp_path):
        """文件损坏时 _on_new_session 不崩溃，使用 current_equity() 作为 _day_start_equity"""
        hb = str(tmp_path / "heartbeat_vwap.json")
        equity_file = tmp_path / "session_equity_vwap.json"
        equity_file.write_text("{broken json", encoding="utf-8")

        trader, portfolio = _make_trader(hb)
        trader._on_new_session("2026-03-26")

        # 降级：使用 current_equity = initial $100,000
        assert portfolio._day_start_equity == pytest.approx(100_000.0)
