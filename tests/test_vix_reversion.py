"""
tests/test_vix_reversion.py — VIXReversionStrategy 单元测试

测试覆盖：
  - 初始化 & 参数读取
  - VIX 信号生成（满足条件 / 不满足条件）
  - 入场逻辑（次日入场 / 超时取消）
  - 出场逻辑（时间止损 / VIX绝对水平出场 / 价格止损）
  - 持仓天数递增
  - on_fill 平仓清除
"""
from __future__ import annotations

import sys
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from queue import Queue
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from core.events import Bar, DataEvent, OrderSide, TimeFrame
from strategies.vix_reversion import VIXReversionStrategy, TRADE_SYM, SIGNAL_SYM


# ---------------------------------------------------------------------------
# 测试参数（小值，加快预热）
# ---------------------------------------------------------------------------
PARAMS = {
    "vix_spike_pct":           0.20,
    "vix_ma_period":           5,     # 测试用小窗口
    "vix_ma_mult":             1.2,
    "min_vix_level":           20.0,
    "min_daily_bars_required": 6,     # 快速预热
    "max_entry_wait_days":     2,
    "stop_pct":                0.03,
    "exit_vix_level":          0.0,   # 使用 VIX < MA20 出场
    "max_hold_days":           30,
}


def make_strategy() -> VIXReversionStrategy:
    q = Queue()
    return VIXReversionStrategy(symbols=["SPY", "VIX"], event_queue=q, params=PARAMS)


def make_bar(symbol: str, close: float, ts: datetime | None = None) -> Bar:
    if ts is None:
        ts = datetime(2024, 1, 15, 0, 0, tzinfo=timezone.utc)
    return Bar(
        symbol=symbol,
        timestamp=ts,
        open=close - 0.5, high=close + 1.0,
        low=close - 1.0,  close=close,
        volume=1_000_000.0,
        timeframe=TimeFrame.DAILY.value,
    )


def make_event(spy_close: float, vix_close: float, ts: datetime | None = None) -> DataEvent:
    if ts is None:
        ts = datetime(2024, 1, 15, 0, 0, tzinfo=timezone.utc)
    ev = DataEvent()
    ev.add_bar(make_bar(TRADE_SYM,  spy_close, ts))
    ev.add_bar(make_bar(SIGNAL_SYM, vix_close, ts))
    return ev


def warmup(strat: VIXReversionStrategy, n: int = 6,
           spy: float = 400.0, vix: float = 15.0) -> None:
    """填充历史（VIX 保持低位，不触发信号）"""
    from datetime import timedelta
    base = datetime(2024, 1, 1, tzinfo=timezone.utc)
    for i in range(n):
        ev = make_event(spy, vix, base + timedelta(days=i))
        strat.on_bar(ev)


# ===========================================================================
# TestInit
# ===========================================================================
class TestInit:
    def test_name(self):
        s = make_strategy()
        assert s.name == "vix_reversion_spy_daily"

    def test_params_loaded(self):
        s = make_strategy()
        assert s._vix_spike_pct == 0.20
        assert s._min_vix_level == 20.0
        assert s._max_hold_days == 30

    def test_initial_state_clean(self):
        s = make_strategy()
        assert not s._pending_entry
        assert s._position_info is None
        assert len(s._vix_history) == 0


# ===========================================================================
# TestWarmup
# ===========================================================================
class TestWarmup:
    def test_no_signal_during_warmup(self):
        """预热期间不应产生任何信号"""
        s = make_strategy()
        q: Queue = s.event_queue
        # 送少于 min_daily_bars_required 根 bar
        from datetime import timedelta
        base = datetime(2024, 1, 1, tzinfo=timezone.utc)
        for i in range(4):  # < 6
            ev = make_event(400.0, 15.0, base + timedelta(days=i))
            s.on_bar(ev)
        assert not s._pending_entry
        assert q.empty()

    def test_history_accumulates(self):
        s = make_strategy()
        warmup(s, 6, spy=400.0, vix=15.0)
        assert len(s._vix_history) == 6
        assert len(s._spy_history) == 6


# ===========================================================================
# TestSignal
# ===========================================================================
class TestSignal:
    def test_signal_fires_on_vix_spike(self):
        """VIX 涨幅>20% 且绝对水平>20 → 触发 pending_entry"""
        s = make_strategy()
        warmup(s, 6, spy=400.0, vix=15.0)  # VIX MA ≈ 15

        # VIX 从 15 → 35 (+133%)，高于 MA×1.2=18，高于 min_vix=20
        from datetime import timedelta
        ts = datetime(2024, 1, 10, tzinfo=timezone.utc)
        ev = make_event(400.0, 35.0, ts)
        s.on_bar(ev)

        assert s._pending_entry is True

    def test_signal_requires_min_vix_level(self):
        """VIX 涨幅够但绝对水平低于 min_vix → 不触发"""
        p = dict(PARAMS)
        p["min_vix_level"] = 25.0   # 要求 VIX ≥ 25
        s = VIXReversionStrategy(symbols=["SPY", "VIX"], event_queue=Queue(), params=p)
        warmup(s, 6, spy=400.0, vix=15.0)  # 预热 VIX=15

        # VIX 从 15 → 20 (+33%)，低于 min_vix=25
        from datetime import timedelta
        ts = datetime(2024, 1, 10, tzinfo=timezone.utc)
        ev = make_event(400.0, 20.0, ts)
        s.on_bar(ev)

        assert s._pending_entry is False

    def test_no_signal_if_spike_too_small(self):
        """VIX 仅涨 10%（< spike_pct=20%）→ 不触发"""
        s = make_strategy()
        warmup(s, 6, spy=400.0, vix=20.0)  # VIX 预热在 20

        from datetime import timedelta
        ts = datetime(2024, 1, 10, tzinfo=timezone.utc)
        ev = make_event(400.0, 22.0, ts)  # 仅 +10%
        s.on_bar(ev)

        assert s._pending_entry is False


# ===========================================================================
# TestEntry
# ===========================================================================
class TestEntry:
    def _with_pending(self) -> VIXReversionStrategy:
        """返回已设置 _pending_entry=True 的策略"""
        s = make_strategy()
        warmup(s, 6, spy=400.0, vix=15.0)
        # 手动注入 pending 状态（模拟信号已触发）
        s._pending_entry = True
        s._entry_wait    = 0
        return s

    def test_buy_signal_emitted_on_pending(self):
        """pending_entry=True 时，下一根 bar 应发出 BUY 信号"""
        s = self._with_pending()

        signals = []
        original_emit = s.emit_signal
        s.emit_signal = lambda sig: signals.append(sig)  # 捕获信号

        from datetime import timedelta
        ts = datetime(2024, 1, 15, tzinfo=timezone.utc)
        ev = make_event(410.0, 28.0, ts)  # 次日 bar
        s.on_bar(ev)

        assert len(signals) == 1
        sig = signals[0]
        assert sig.symbol == TRADE_SYM
        assert sig.side == OrderSide.BUY

    def test_entry_cancelled_after_max_wait(self):
        """等待超过 max_entry_wait_days 后取消信号"""
        s = self._with_pending()
        s._entry_wait = PARAMS["max_entry_wait_days"]  # 已到达上限

        signals = []
        s.emit_signal = lambda sig: signals.append(sig)

        from datetime import timedelta
        ts = datetime(2024, 1, 15, tzinfo=timezone.utc)
        ev = make_event(410.0, 28.0, ts)
        s.on_bar(ev)

        assert len(signals) == 0
        assert s._pending_entry is False

    def test_stop_price_calculated(self):
        """入场信号的 stop_loss 应为 spy_close × (1 - stop_pct)"""
        s = self._with_pending()

        signals = []
        s.emit_signal = lambda sig: signals.append(sig)

        from datetime import timedelta
        ts = datetime(2024, 1, 15, tzinfo=timezone.utc)
        ev = make_event(400.0, 28.0, ts)
        s.on_bar(ev)

        assert len(signals) == 1
        expected_stop = 400.0 * (1 - PARAMS["stop_pct"])
        assert abs(signals[0].stop_loss - expected_stop) < 0.01


# ===========================================================================
# TestExit
# ===========================================================================
class TestExit:
    def _with_position(self, entry: float = 400.0) -> VIXReversionStrategy:
        """返回已有多头持仓的策略"""
        s = make_strategy()
        warmup(s, 6, spy=entry, vix=15.0)
        # 手动注入持仓状态
        s._position[TRADE_SYM]  = 1
        s._position_info = {
            "entry_price": entry,
            "stop":        entry * (1 - PARAMS["stop_pct"]),
            "hold_days":   0,
        }
        return s

    def test_stop_loss_exit(self):
        """SPY 收盘低于止损价 → 发出 SELL 信号"""
        s = self._with_position(400.0)
        stop_price = s._position_info["stop"]  # ≈ 388

        signals = []
        s.emit_signal = lambda sig: signals.append(sig)

        from datetime import timedelta
        ts = datetime(2024, 1, 20, tzinfo=timezone.utc)
        spy_below_stop = stop_price - 1.0
        ev = make_event(spy_below_stop, 25.0, ts)
        s.on_bar(ev)

        assert any(sig.side == OrderSide.SELL for sig in signals)

    def test_vix_ma_exit(self):
        """VIX 回落至20日均线以下 → SELL（exit_vix_level=0 模式）"""
        s = self._with_position(400.0)
        # 填充 VIX history，使 MA5 = 20（高于当前 VIX=18）
        for _ in range(5):
            s._vix_history.append({"open": 20, "high": 22, "low": 18, "close": 20.0})

        signals = []
        s.emit_signal = lambda sig: signals.append(sig)

        from datetime import timedelta
        ts = datetime(2024, 1, 20, tzinfo=timezone.utc)
        # VIX=18 < MA5=20 → 触发出场
        ev = make_event(410.0, 18.0, ts)
        s.on_bar(ev)

        assert any(sig.side == OrderSide.SELL for sig in signals)

    def test_time_stop_exit(self):
        """持仓天数达到 max_hold_days → SELL"""
        s = self._with_position(400.0)
        s._position_info["hold_days"] = PARAMS["max_hold_days"]

        signals = []
        s.emit_signal = lambda sig: signals.append(sig)

        from datetime import timedelta
        ts = datetime(2024, 1, 20, tzinfo=timezone.utc)
        # SPY 未止损，VIX 未回归 → 只有时间止损会触发
        # 构造 VIX 仍高于均线的场景
        s._vix_history = [{"open": 35, "high": 38, "low": 33, "close": 36.0}] * 10
        ev = make_event(420.0, 36.0, ts)
        s.on_bar(ev)

        assert any(sig.side == OrderSide.SELL for sig in signals)

    def test_no_exit_when_conditions_not_met(self):
        """持仓未满 + VIX 仍高 + SPY 未止损 → 不出场"""
        s = self._with_position(400.0)
        s._position_info["hold_days"] = 5  # 仅5天
        # 填充高 VIX history，使均线高于当前 VIX
        s._vix_history = [{"open": 35, "high": 38, "low": 33, "close": 36.0}] * 10

        signals = []
        s.emit_signal = lambda sig: signals.append(sig)

        from datetime import timedelta
        ts = datetime(2024, 1, 20, tzinfo=timezone.utc)
        # SPY=410 (未止损), VIX=36 > MA5≈36 (略高于均线)
        ev = make_event(410.0, 37.0, ts)
        s.on_bar(ev)

        # 不应该有 SELL 信号
        sell_sigs = [sig for sig in signals if sig.side == OrderSide.SELL]
        assert len(sell_sigs) == 0


# ===========================================================================
# TestHoldDays
# ===========================================================================
class TestHoldDays:
    def test_hold_days_increments_on_session_start(self):
        """on_session_start 每天递增持仓天数"""
        s = make_strategy()
        s._position_info = {"entry_price": 400.0, "stop": 388.0, "hold_days": 0}

        s.on_session_start("2024-01-15")
        assert s._position_info["hold_days"] == 1

        s.on_session_start("2024-01-16")
        assert s._position_info["hold_days"] == 2

    def test_hold_days_not_incremented_without_position(self):
        """没有持仓时，on_session_start 不应更改任何状态"""
        s = make_strategy()
        assert s._position_info is None
        s.on_session_start("2024-01-15")  # 不报错
        assert s._position_info is None


# ===========================================================================
# TestOnFill
# ===========================================================================
class TestOnFill:
    def test_position_info_cleared_on_sell_fill(self):
        """SELL fill 且无持仓后 → _position_info 清除"""
        s = make_strategy()
        s._position[TRADE_SYM] = 50   # 持有50股，卖出后变为0
        s._position_info = {"entry_price": 400.0, "stop": 388.0, "hold_days": 10}

        s.on_fill(TRADE_SYM, OrderSide.SELL, 50)
        assert s._position_info is None

    def test_position_info_kept_on_buy_fill(self):
        """BUY fill（开仓） → _position_info 保留"""
        s = make_strategy()
        s._position[TRADE_SYM] = 1    # 开仓后
        s._position_info = {"entry_price": 400.0, "stop": 388.0, "hold_days": 0}

        s.on_fill(TRADE_SYM, OrderSide.BUY, 50)
        assert s._position_info is not None   # 不清除


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
