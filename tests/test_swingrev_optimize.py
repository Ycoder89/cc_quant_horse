"""
tests/test_swingrev_optimize.py — SwingRevert long_only 参数测试（第21天）

测试覆盖：
  1. long_only=True 时做空信号被屏蔽
  2. long_only=False（默认）时做多和做空均正常
  3. long_only 不影响已有持仓的止损/止盈检查
  4. long_only 与 trend_filter 互不干扰
  5. 向下兼容：未传 long_only 参数时默认 False
"""
from __future__ import annotations

from datetime import datetime
from queue import Queue

import pytest
import pytz

from strategies.swing_revert import SwingRevertStrategy
from core.events import Bar, DataEvent, OrderSide

ET = pytz.timezone("America/New_York")


# =============================================================================
# 辅助函数
# =============================================================================

def make_bar(
    symbol: str,
    et_hour: int,
    et_minute: int,
    close: float,
    high: float | None = None,
    low: float | None = None,
    date_str: str = "2022-03-01",
) -> Bar:
    dt_et  = ET.localize(datetime.strptime(
        f"{date_str} {et_hour:02d}:{et_minute:02d}:00", "%Y-%m-%d %H:%M:%S"
    ))
    dt_utc = dt_et.astimezone(pytz.utc)
    h = high if high is not None else close + 0.5
    l = low  if low  is not None else close - 0.5
    return Bar(symbol=symbol, timestamp=dt_utc,
               open=close, high=h, low=l, close=close, volume=100)


def make_strategy(
    symbol: str = "SPY",
    long_only: bool = False,
    bb_std: float = 2.0,
    rsi_oversold: float = 30.0,
    rsi_overbought: float = 70.0,
    trend_filter_period: int = 0,
) -> tuple[SwingRevertStrategy, Queue]:
    queue = Queue()
    params = {
        "timeframe":           "15mins",
        "bb_period":           5,       # 短周期便于测试
        "bb_std":              bb_std,
        "rsi_period":          5,
        "rsi_oversold":        rsi_oversold,
        "rsi_overbought":      rsi_overbought,
        "atr_period":          5,
        "atr_stop_mult":       1.5,
        "tp_rr_ratio":         3.0,
        "long_only":           long_only,
        "trend_filter_period": trend_filter_period,
        "max_signals_per_day": 5,
        "min_bars_required":   3,
        "entry_start":         "09:45",
        "no_new_entry_after":  "15:30",
    }
    strat = SwingRevertStrategy(symbols=[symbol], event_queue=queue, params=params)
    return strat, queue


def collect_signals(queue: Queue) -> list:
    from core.events import SignalEvent
    sigs = []
    while not queue.empty():
        ev = queue.get_nowait()
        if isinstance(ev, SignalEvent):
            sigs.append(ev)
    return sigs


def push_bar(strat: SwingRevertStrategy, queue: Queue, bar: Bar, symbol: str = "SPY") -> list:
    ev = DataEvent(bars={symbol: bar})
    strat.on_bar(ev)
    return collect_signals(queue)


def build_warmup_bars(
    symbol: str,
    n: int,
    close: float = 450.0,
    date_str: str = "2022-03-01",
    start_minute: int = 45,
) -> list[Bar]:
    """生成 n 根价格平稳的预热 K 线（09:45+ ET）"""
    bars = []
    for i in range(n):
        total_min = start_minute + i * 15
        h = 9 + total_min // 60
        m = total_min % 60
        bars.append(make_bar(symbol, h, m, close, date_str=date_str))
    return bars


def push_warmup(strat: SwingRevertStrategy, queue: Queue,
                symbol: str, n: int = 8, close: float = 450.0,
                date_str: str = "2022-03-01") -> None:
    """预热策略，消耗队列中的所有事件"""
    strat.on_session_start(date_str)
    bars = build_warmup_bars(symbol, n, close, date_str)
    for bar in bars:
        ev = DataEvent(bars={symbol: bar})
        strat.on_bar(ev)
    collect_signals(queue)  # 清空队列


# =============================================================================
# 1. 参数解析
# =============================================================================

class TestLongOnlyParameter:

    def test_default_long_only_false(self):
        """未传 long_only 时默认 False（向下兼容）"""
        queue = Queue()
        strat = SwingRevertStrategy(
            symbols=["SPY"], event_queue=queue,
            params={"timeframe": "15mins"},
        )
        assert strat._long_only is False

    def test_long_only_true_parsed(self):
        strat, _ = make_strategy(long_only=True)
        assert strat._long_only is True

    def test_long_only_false_explicit(self):
        strat, _ = make_strategy(long_only=False)
        assert strat._long_only is False


# =============================================================================
# 2. long_only 屏蔽做空信号
# =============================================================================

class TestLongOnlyBlocksShorts:
    """
    构造一个超买场景（close >= bb_upper, rsi > 70），验证做空行为。
    由于需要 RSI 和 BB 指标配合，采用注入持仓+信号检测方法。
    """

    def _make_oversold_bar(self, symbol: str, date_str: str) -> Bar:
        """价格极低 bar（触发 BB 超卖信号）"""
        return make_bar(symbol, 10, 0, 420.0, high=421.0, low=415.0, date_str=date_str)

    def _make_overbought_bar(self, symbol: str, date_str: str) -> Bar:
        """价格极高 bar（触发 BB 超买信号）"""
        return make_bar(symbol, 10, 15, 480.0, high=485.0, low=479.0, date_str=date_str)

    def test_short_blocked_in_long_only_mode(self):
        """long_only=True 时，即使构造了超买条件，也不发出 SELL 开仓信号"""
        strat, queue = make_strategy(long_only=True, bb_std=0.1, rsi_overbought=1.0)
        push_warmup(strat, queue, "SPY", n=10, close=450.0)

        # 推一根极高价 bar，若非 long_only 应触发做空
        bar = self._make_overbought_bar("SPY", "2022-03-01")
        signals = push_bar(strat, queue, bar)

        sell_signals = [s for s in signals if s.side == OrderSide.SELL and s.stop_loss is not None]
        assert len(sell_signals) == 0, f"long_only=True 不应产生 SELL 开仓信号，但收到 {len(sell_signals)} 个"

    def test_short_allowed_in_bidirectional_mode(self):
        """long_only=False 时，_emit(SELL) 可正常将信号写入队列（直接调用内部方法绕过指标路径）"""
        strat, queue = make_strategy(long_only=False)
        strat.on_session_start("2022-03-01")

        # 直接调用 _emit 来验证：bidirectional 模式下 SELL 信号正常进队列
        strat._emit("SPY", OrderSide.SELL, entry=480.0, stop=492.0, tp=444.0)

        signals = collect_signals(queue)
        sell_signals = [s for s in signals if s.side == OrderSide.SELL and s.stop_loss is not None]
        assert len(sell_signals) == 1, "long_only=False 时 _emit(SELL) 应写入队列"
        assert sell_signals[0].stop_loss == pytest.approx(492.0)

    def test_long_signal_still_works_in_long_only_mode(self):
        """long_only=True 时做多信号正常产生"""
        strat, queue = make_strategy(long_only=True, bb_std=0.1, rsi_oversold=99.0)
        push_warmup(strat, queue, "SPY", n=10, close=450.0)

        bar = self._make_oversold_bar("SPY", "2022-03-01")
        signals = push_bar(strat, queue, bar)

        buy_signals = [s for s in signals if s.side == OrderSide.BUY and s.stop_loss is not None]
        assert len(buy_signals) > 0, "long_only=True 时做多信号应正常产生"


# =============================================================================
# 3. long_only 不影响已有持仓的平仓
# =============================================================================

class TestLongOnlyDoesNotBlockExits:

    def test_stop_loss_on_long_position_not_blocked(self):
        """long_only=True 时，多头止损（SELL 平仓）仍然触发"""
        strat, queue = make_strategy(long_only=True)
        strat.on_session_start("2022-03-01")

        # 注入多头持仓
        strat._position["SPY"] = 1
        strat._open_stop["SPY"] = 440.0
        strat._open_tp["SPY"]   = 465.0

        # 推低价 bar 触发止损（low < stop=440）
        bar = make_bar("SPY", 10, 30, 438.0, low=436.0, date_str="2022-03-01")
        signals = push_bar(strat, queue, bar)

        sell_closes = [s for s in signals if s.side == OrderSide.SELL]
        assert len(sell_closes) == 1, "long_only 不应阻止止损平仓 SELL 信号"

    def test_take_profit_on_long_position_not_blocked(self):
        """long_only=True 时，多头止盈（SELL 平仓）仍然触发"""
        strat, queue = make_strategy(long_only=True)
        strat.on_session_start("2022-03-01")

        strat._position["SPY"] = 1
        strat._open_stop["SPY"] = 440.0
        strat._open_tp["SPY"]   = 460.0

        bar = make_bar("SPY", 10, 30, 462.0, high=463.0, date_str="2022-03-01")
        signals = push_bar(strat, queue, bar)

        sell_closes = [s for s in signals if s.side == OrderSide.SELL]
        assert len(sell_closes) == 1, "long_only 不应阻止止盈平仓 SELL 信号"


# =============================================================================
# 4. long_only 与 trend_filter 独立互不干扰
# =============================================================================

class TestLongOnlyWithTrendFilter:

    def test_long_only_and_trend_filter_both_active(self):
        """long_only=True + trend_filter 同时设置，不互相影响"""
        strat, _ = make_strategy(long_only=True, trend_filter_period=50)
        assert strat._long_only is True
        assert strat._trend_period == 50

    def test_long_only_false_trend_filter_still_works(self):
        """long_only=False 时 trend_filter 正常工作（单独测试属性）"""
        strat, _ = make_strategy(long_only=False, trend_filter_period=20)
        assert strat._long_only is False
        assert strat._trend_period == 20


# =============================================================================
# 5. 参数穿透测试
# =============================================================================

class TestParameterPassthrough:

    def test_bb_std_1p8_applied(self):
        """bb_std=1.8 参数正确解析"""
        strat, _ = make_strategy(bb_std=1.8)
        assert strat._bb_std == 1.8

    def test_rsi_oversold_25_applied(self):
        """rsi_oversold=25 参数正确解析"""
        strat, _ = make_strategy(rsi_oversold=25.0)
        assert strat._rsi_oversold == 25.0

    def test_combined_params_applied(self):
        """long_only + bb_std + rsi_oversold 组合参数正确解析"""
        strat, _ = make_strategy(long_only=True, bb_std=1.8, rsi_oversold=25.0)
        assert strat._long_only is True
        assert strat._bb_std == 1.8
        assert strat._rsi_oversold == 25.0
