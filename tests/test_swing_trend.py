"""
tests/test_swing_trend.py — SwingTrendStrategy 单元测试

覆盖 22 项测试：
  15m聚合(2), EMA交叉(2), Swing检测(3), 入场确认(3),
  持仓管理(3), 移动止损(2), on_fill(2), EOD(2),
  趋势反转(2), 完整生命周期(1)

不连接 IB，不使用真实数据库。
"""
from __future__ import annotations

from datetime import datetime, timedelta
from queue import Queue

import pytest
import pytz

from core.events import Bar, DataEvent, SignalEvent, OrderSide, TimeFrame
from strategies.swing_trend import SwingTrendStrategy, State

ET = pytz.timezone("America/New_York")

# ---------------------------------------------------------------------------
# 辅助函数
# ---------------------------------------------------------------------------

def make_5m_bar(symbol, dt_et, o, h, l, c, volume=100.0):
    ts = ET.localize(dt_et) if dt_et.tzinfo is None else dt_et
    return Bar(
        symbol=symbol, timestamp=ts, open=o, high=h, low=l,
        close=c, volume=volume, timeframe=TimeFrame.MIN5.value,
    )


def make_strategy(symbols=None, params_override=None):
    q = Queue()
    symbols = symbols or ["MNQ"]
    params = {
        "name": "swing_trend", "symbols": ["MNQ"], "timeframe": "5min",
        "bar_buffer_size": 1000, "ema_fast": 8, "ema_slow": 21,
        "lookback": 2, "confirm": 1, "max_wait_bars": 30,
        "max_entries_per_direction": 1, "stop_buffer_ticks": 5,
        "first_target_r": 1.5, "first_exit_pct": 0.5,
        "trailing_swing_bars": 5, "trade_start": "09:30",
        "trade_end": "15:30", "force_close": "15:45",
        "midday_pause_start": "12:00", "midday_pause_end": "14:00",
        "min_hold_bars": 4, "tick_size": 0.25,
    }
    if params_override:
        params.update(params_override)
    return SwingTrendStrategy(symbols=symbols, event_queue=q, params=params), q


def feed_bars(strat, bars):
    for bar in bars:
        event = DataEvent()
        event.bars = {bar.symbol: bar}
        strat.on_bar(event)


def drain_signals(q):
    """从队列中取出所有信号。"""
    signals = []
    while not q.empty():
        signals.append(q.get_nowait())
    return signals


def make_15m_window_bars(symbol, base_dt, o, h, l, c, count=3):
    """生成一个 15m 窗口内的 count 根 5m bars。"""
    bars = []
    step = (c - o) / max(count - 1, 1)
    for i in range(count):
        dt = base_dt + timedelta(minutes=5 * i)
        price = o + step * i
        bars.append(make_5m_bar(
            symbol, dt,
            o=price, h=max(price, h), l=min(price, l), c=price,
            volume=100.0,
        ))
    # 确保最后一根close正确
    bars[-1] = make_5m_bar(symbol, bars[-1].timestamp, bars[-1].open, h, l, c, 100.0)
    return bars


def gen_trending_bars(symbol, start_dt, n_windows, start_price, delta_per_window, bars_per_window=3):
    """生成 n_windows 个 15m 窗口的趋势数据。

    delta_per_window: 正=上涨，负=下跌。
    每个窗口产出 bars_per_window 根 5m bar。
    """
    all_bars = []
    price = start_price
    dt = start_dt
    for _ in range(n_windows):
        o = price
        c = price + delta_per_window
        h = max(o, c) + abs(delta_per_window) * 0.1
        l = min(o, c) - abs(delta_per_window) * 0.1
        window_bars = make_15m_window_bars(symbol, dt, o, h, l, c, bars_per_window)
        all_bars.extend(window_bars)
        price = c
        dt = dt + timedelta(minutes=15)
    return all_bars, price


# ===========================================================================
# 15m 聚合测试
# ===========================================================================

class Test15mAggregation:
    def test_three_5m_bars_make_one_15m(self):
        """3根5m bar 聚合为1根15m bar，OHLCV正确。"""
        strat, q = make_strategy()
        base = datetime(2026, 3, 26, 10, 0)
        bars = [
            make_5m_bar("MNQ", base, 100, 105, 99, 103),
            make_5m_bar("MNQ", base + timedelta(minutes=5), 103, 107, 101, 106),
            make_5m_bar("MNQ", base + timedelta(minutes=10), 106, 108, 104, 105),
        ]
        # 喂完3根（同窗口内），触发下一个窗口来完成聚合
        feed_bars(strat, bars)
        # 此时还没完成（同一窗口）。发一根新窗口 bar 触发完成
        next_bar = make_5m_bar("MNQ", base + timedelta(minutes=15), 105, 106, 104, 105)
        feed_bars(strat, [next_bar])

        assert len(strat._bars_15m["MNQ"]) == 1
        b15 = strat._bars_15m["MNQ"][0]
        assert b15.open == 100
        assert b15.high == 108
        assert b15.low == 99
        assert b15.close == 105
        assert b15.volume == 300.0

    def test_incomplete_15m_bar_skipped(self):
        """<2 根 5m bar 不更新 EMA。"""
        strat, q = make_strategy()
        base = datetime(2026, 3, 26, 10, 0)
        # 只放1根在窗口里
        bars = [
            make_5m_bar("MNQ", base, 100, 102, 99, 101),
        ]
        feed_bars(strat, bars)
        # 触发新窗口（完成上一根只有1根的15m bar → 应跳过）
        next_bar = make_5m_bar("MNQ", base + timedelta(minutes=15), 101, 103, 100, 102)
        feed_bars(strat, [next_bar])

        assert len(strat._bars_15m["MNQ"]) == 0
        assert strat._ema_bar_count["MNQ"] == 0


# ===========================================================================
# EMA 交叉测试
# ===========================================================================

class TestEMACrossover:
    def test_ema_golden_cross_to_trend_confirmed(self):
        """EMA 金叉 → TREND_CONFIRMED 方向=多。"""
        strat, q = make_strategy(params_override={"ema_fast": 3, "ema_slow": 5})
        sym = "MNQ"

        # 先下跌 10 个窗口让 EMA fast < slow
        base = datetime(2026, 3, 26, 9, 30)
        bars, price = gen_trending_bars(sym, base, 10, 21000, -5.0)
        feed_bars(strat, bars)

        # 再上涨 8 个窗口让 EMA fast 上穿 slow
        next_dt = base + timedelta(minutes=15 * 10)
        bars2, price2 = gen_trending_bars(sym, next_dt, 8, price, 10.0)
        feed_bars(strat, bars2)

        assert strat._state[sym] == State.TREND_CONFIRMED
        assert strat._trend_dir[sym] == 1

    def test_ema_death_cross_to_trend_confirmed_short(self):
        """EMA 死叉 → TREND_CONFIRMED 方向=空。"""
        strat, q = make_strategy(params_override={"ema_fast": 3, "ema_slow": 5})
        sym = "MNQ"

        # 先上涨让 EMA fast > slow
        base = datetime(2026, 3, 26, 9, 30)
        bars, price = gen_trending_bars(sym, base, 10, 20000, 5.0)
        feed_bars(strat, bars)

        # 再下跌让 EMA fast 下穿 slow
        next_dt = base + timedelta(minutes=15 * 10)
        bars2, price2 = gen_trending_bars(sym, next_dt, 8, price, -10.0)
        feed_bars(strat, bars2)

        assert strat._state[sym] == State.TREND_CONFIRMED
        assert strat._trend_dir[sym] == -1


# ===========================================================================
# Swing 检测测试
# ===========================================================================

class TestSwingDetection:
    def test_swing_low_detected(self):
        """swing low 检测 → PULLBACK_DETECTED。"""
        strat, q = make_strategy()
        sym = "MNQ"
        # 手动设置状态
        strat._state[sym] = State.TREND_CONFIRMED
        strat._trend_dir[sym] = 1
        strat._ema_bar_count[sym] = 25  # 标记 EMA 已预热

        base = datetime(2026, 3, 26, 10, 0)
        # lookback=2, confirm=1: 需要前2根low>candidate.low, 后1根low>candidate.low
        bars = [
            make_5m_bar(sym, base, 100, 102, 99, 101),                              # bar0: low=99
            make_5m_bar(sym, base + timedelta(minutes=5), 101, 103, 98, 100),       # bar1: low=98
            make_5m_bar(sym, base + timedelta(minutes=10), 100, 102, 95, 97),       # bar2: low=95 ← candidate
            make_5m_bar(sym, base + timedelta(minutes=15), 97, 101, 96, 100),       # bar3: low=96 (confirm)
        ]
        feed_bars(strat, bars)

        assert strat._state[sym] == State.PULLBACK_DETECTED
        assert strat._swing_bar[sym] is not None
        assert strat._swing_bar[sym].low == 95

    def test_swing_high_detected(self):
        """swing high 检测 → PULLBACK_DETECTED。"""
        strat, q = make_strategy()
        sym = "MNQ"
        strat._state[sym] = State.TREND_CONFIRMED
        strat._trend_dir[sym] = -1
        strat._ema_bar_count[sym] = 25

        base = datetime(2026, 3, 26, 10, 0)
        bars = [
            make_5m_bar(sym, base, 100, 102, 99, 101),                              # high=102
            make_5m_bar(sym, base + timedelta(minutes=5), 101, 104, 100, 103),      # high=104
            make_5m_bar(sym, base + timedelta(minutes=10), 103, 108, 102, 106),     # high=108 ← candidate
            make_5m_bar(sym, base + timedelta(minutes=15), 106, 107, 103, 105),     # high=107 (confirm)
        ]
        feed_bars(strat, bars)

        assert strat._state[sym] == State.PULLBACK_DETECTED
        assert strat._swing_bar[sym].high == 108

    def test_timeout_back_to_idle(self):
        """超时 → IDLE。"""
        strat, q = make_strategy(params_override={"max_wait_bars": 3})
        sym = "MNQ"
        strat._state[sym] = State.TREND_CONFIRMED
        strat._trend_dir[sym] = 1
        strat._ema_bar_count[sym] = 25

        base = datetime(2026, 3, 26, 10, 0)
        # 喂 5 根不形成 swing 的 bar（同价位）
        bars = [
            make_5m_bar(sym, base + timedelta(minutes=5 * i), 100, 101, 99, 100)
            for i in range(5)
        ]
        feed_bars(strat, bars)

        assert strat._state[sym] == State.IDLE


# ===========================================================================
# 入场确认测试
# ===========================================================================

class TestEntryConfirmation:
    def test_long_entry_on_breakout(self):
        """做多入场确认：收盘 > swing bar high → BUY 信号。"""
        strat, q = make_strategy()
        sym = "MNQ"
        strat._state[sym] = State.PULLBACK_DETECTED
        strat._trend_dir[sym] = 1
        strat._ema_bar_count[sym] = 25
        # 设置 swing bar
        swing_bar = make_5m_bar(sym, datetime(2026, 3, 26, 10, 0), 100, 103, 95, 98)
        strat._swing_bar[sym] = swing_bar

        # 在交易窗口内，收盘 > 103（swing high）
        entry_bar = make_5m_bar(sym, datetime(2026, 3, 26, 10, 30), 101, 106, 100, 105)
        feed_bars(strat, [entry_bar])

        signals = drain_signals(q)
        assert len(signals) == 1
        assert signals[0].side == OrderSide.BUY
        assert signals[0].symbol == sym
        assert strat._state[sym] == State.POSITIONED

    def test_short_entry_on_breakdown(self):
        """做空入场确认：收盘 < swing bar low → SELL 信号。"""
        strat, q = make_strategy()
        sym = "MNQ"
        strat._state[sym] = State.PULLBACK_DETECTED
        strat._trend_dir[sym] = -1
        strat._ema_bar_count[sym] = 25
        swing_bar = make_5m_bar(sym, datetime(2026, 3, 26, 10, 0), 105, 108, 100, 102)
        strat._swing_bar[sym] = swing_bar

        # 收盘 < 100（swing low）
        entry_bar = make_5m_bar(sym, datetime(2026, 3, 26, 10, 30), 101, 102, 97, 98)
        feed_bars(strat, [entry_bar])

        signals = drain_signals(q)
        assert len(signals) == 1
        assert signals[0].side == OrderSide.SELL
        assert strat._state[sym] == State.POSITIONED

    def test_no_entry_outside_trade_window(self):
        """交易窗口外不入场（15:30 后）。"""
        strat, q = make_strategy()
        sym = "MNQ"
        strat._state[sym] = State.PULLBACK_DETECTED
        strat._trend_dir[sym] = 1
        strat._ema_bar_count[sym] = 25
        swing_bar = make_5m_bar(sym, datetime(2026, 3, 26, 10, 0), 100, 103, 95, 98)
        strat._swing_bar[sym] = swing_bar

        # 15:35 — 超出交易窗口
        entry_bar = make_5m_bar(sym, datetime(2026, 3, 26, 15, 35), 101, 106, 100, 105)
        feed_bars(strat, [entry_bar])

        signals = drain_signals(q)
        assert len(signals) == 0
        assert strat._state[sym] == State.PULLBACK_DETECTED


# ===========================================================================
# 持仓管理测试
# ===========================================================================

class TestPositioned:
    def test_stop_loss_triggers_close(self):
        """做多止损：low <= stop → 全平（min_hold_bars 之后）。"""
        strat, q = make_strategy()
        sym = "MNQ"
        strat._state[sym] = State.POSITIONED
        strat._trend_dir[sym] = 1
        strat._position[sym] = 2
        strat._entry_price[sym] = 100.0
        strat._stop_price[sym] = 95.0
        strat._tp_price[sym] = 107.5
        strat._trailing_stop[sym] = 95.0
        strat._ema_bar_count[sym] = 25
        strat._bars_since_entry[sym] = 10  # 已过 min_hold_bars

        # bar.low 触及止损
        bar = make_5m_bar(sym, datetime(2026, 3, 26, 11, 0), 99, 99, 94, 95)
        feed_bars(strat, [bar])

        signals = drain_signals(q)
        assert len(signals) == 1
        assert signals[0].side == OrderSide.SELL
        assert signals[0].close_qty is None  # 全平

    def test_first_target_triggers_partial_close(self):
        """第一目标部分平仓：high >= tp → 平50%。"""
        strat, q = make_strategy()
        sym = "MNQ"
        strat._state[sym] = State.POSITIONED
        strat._trend_dir[sym] = 1
        strat._position[sym] = 4
        strat._entry_price[sym] = 100.0
        strat._stop_price[sym] = 95.0
        strat._tp_price[sym] = 107.5
        strat._trailing_stop[sym] = 95.0
        strat._first_target_hit[sym] = False
        strat._ema_bar_count[sym] = 25

        # bar.high 触及 tp
        bar = make_5m_bar(sym, datetime(2026, 3, 26, 11, 0), 105, 108, 104, 107)
        feed_bars(strat, [bar])

        signals = drain_signals(q)
        assert len(signals) == 1
        assert signals[0].side == OrderSide.SELL
        assert signals[0].close_qty == 2  # 50% of 4
        assert strat._first_target_hit[sym] is True

    def test_short_stop_loss(self):
        """做空止损：high >= stop → 全平（min_hold_bars 之后）。"""
        strat, q = make_strategy()
        sym = "MNQ"
        strat._state[sym] = State.POSITIONED
        strat._trend_dir[sym] = -1
        strat._position[sym] = -2
        strat._entry_price[sym] = 100.0
        strat._stop_price[sym] = 105.0
        strat._tp_price[sym] = 92.5
        strat._trailing_stop[sym] = 105.0
        strat._ema_bar_count[sym] = 25
        strat._bars_since_entry[sym] = 10  # 已过 min_hold_bars

        bar = make_5m_bar(sym, datetime(2026, 3, 26, 11, 0), 103, 106, 102, 105)
        feed_bars(strat, [bar])

        signals = drain_signals(q)
        assert len(signals) == 1
        assert signals[0].side == OrderSide.BUY


# ===========================================================================
# 移动止损测试
# ===========================================================================

class TestTrailing:
    def test_trailing_stop_tightens(self):
        """移动止损只收紧不放松。"""
        strat, q = make_strategy()
        sym = "MNQ"
        strat._state[sym] = State.TRAILING
        strat._trend_dir[sym] = 1
        strat._position[sym] = 2
        strat._trailing_stop[sym] = 95.0
        strat._ema_bar_count[sym] = 25

        base = datetime(2026, 3, 26, 11, 0)
        # 喂 5 根上涨 bar，最低 low 也在 98 以上
        bars = [
            make_5m_bar(sym, base + timedelta(minutes=5 * i), 100 + i, 102 + i, 99 + i, 101 + i)
            for i in range(5)
        ]
        feed_bars(strat, bars)

        # 移动止损应该已经从 95 收紧到更高
        assert strat._trailing_stop[sym] > 95.0

    def test_trailing_stop_triggers_exit(self):
        """移动止损触发全平。"""
        strat, q = make_strategy()
        sym = "MNQ"
        strat._state[sym] = State.TRAILING
        strat._trend_dir[sym] = 1
        strat._position[sym] = 2
        strat._trailing_stop[sym] = 100.0
        strat._ema_bar_count[sym] = 25

        # 先喂几根高于止损的 bar（填充 bar_buffer）
        base = datetime(2026, 3, 26, 11, 0)
        bars = [
            make_5m_bar(sym, base + timedelta(minutes=5 * i), 102, 104, 101, 103)
            for i in range(5)
        ]
        feed_bars(strat, bars)
        drain_signals(q)  # 清空

        # 喂一根低于止损的 bar
        stop_bar = make_5m_bar(sym, base + timedelta(minutes=25), 101, 101, 99, 99)
        feed_bars(strat, [stop_bar])

        signals = drain_signals(q)
        assert len(signals) == 1
        assert signals[0].side == OrderSide.SELL


# ===========================================================================
# on_fill 测试
# ===========================================================================

class TestOnFill:
    def test_partial_fill_positioned_to_trailing(self):
        """部分平仓 → TRAILING。"""
        strat, q = make_strategy()
        sym = "MNQ"
        strat._state[sym] = State.POSITIONED
        strat._position[sym] = 4

        # 模拟部分平仓成交
        strat.on_fill(sym, OrderSide.SELL, 2)

        assert strat._position[sym] == 2
        assert strat._state[sym] == State.TRAILING

    def test_full_close_back_to_idle(self):
        """全平 → IDLE。"""
        strat, q = make_strategy()
        sym = "MNQ"
        strat._state[sym] = State.POSITIONED
        strat._position[sym] = 2
        strat._trend_dir[sym] = 1

        strat.on_fill(sym, OrderSide.SELL, 2)

        assert strat._position[sym] == 0
        assert strat._state[sym] == State.IDLE


# ===========================================================================
# EOD 强平测试
# ===========================================================================

class TestEODForceClose:
    def test_force_close_at_1545(self):
        """15:45 ET 强平。"""
        strat, q = make_strategy()
        sym = "MNQ"
        strat._state[sym] = State.POSITIONED
        strat._trend_dir[sym] = 1
        strat._position[sym] = 2
        strat._ema_bar_count[sym] = 25

        bar = make_5m_bar(sym, datetime(2026, 3, 26, 15, 45), 100, 101, 99, 100)
        feed_bars(strat, [bar])

        signals = drain_signals(q)
        assert len(signals) == 1
        assert signals[0].side == OrderSide.SELL

    def test_no_new_entry_after_trade_end(self):
        """15:30 后不开新仓。"""
        strat, q = make_strategy()
        sym = "MNQ"
        strat._state[sym] = State.PULLBACK_DETECTED
        strat._trend_dir[sym] = 1
        strat._ema_bar_count[sym] = 25
        swing_bar = make_5m_bar(sym, datetime(2026, 3, 26, 14, 0), 100, 103, 95, 98)
        strat._swing_bar[sym] = swing_bar

        # 15:30 bar — 刚好等于 trade_end，不应入场
        bar = make_5m_bar(sym, datetime(2026, 3, 26, 15, 30), 101, 106, 100, 105)
        feed_bars(strat, [bar])

        signals = drain_signals(q)
        assert len(signals) == 0


# ===========================================================================
# 午间暂停测试
# ===========================================================================

class TestMiddayPause:
    def test_no_entry_during_midday_pause(self):
        """12:00-14:00 ET 不开新仓。"""
        strat, q = make_strategy()
        sym = "MNQ"
        strat._state[sym] = State.PULLBACK_DETECTED
        strat._trend_dir[sym] = 1
        strat._ema_bar_count[sym] = 25
        swing_bar = make_5m_bar(sym, datetime(2026, 3, 26, 10, 0), 100, 103, 95, 98)
        strat._swing_bar[sym] = swing_bar

        # 12:30 — 午间暂停
        entry_bar = make_5m_bar(sym, datetime(2026, 3, 26, 12, 30), 101, 106, 100, 105)
        feed_bars(strat, [entry_bar])

        signals = drain_signals(q)
        assert len(signals) == 0
        assert strat._state[sym] == State.PULLBACK_DETECTED

    def test_entry_allowed_after_midday_pause(self):
        """14:00 后可以入场。"""
        strat, q = make_strategy()
        sym = "MNQ"
        strat._state[sym] = State.PULLBACK_DETECTED
        strat._trend_dir[sym] = 1
        strat._ema_bar_count[sym] = 25
        swing_bar = make_5m_bar(sym, datetime(2026, 3, 26, 10, 0), 100, 103, 95, 98)
        strat._swing_bar[sym] = swing_bar

        # 14:05 — 午间暂停结束
        entry_bar = make_5m_bar(sym, datetime(2026, 3, 26, 14, 5), 101, 106, 100, 105)
        feed_bars(strat, [entry_bar])

        signals = drain_signals(q)
        assert len(signals) == 1
        assert signals[0].side == OrderSide.BUY


# ===========================================================================
# 最短持仓时间测试
# ===========================================================================

class TestMinHoldBars:
    def test_stop_loss_blocked_during_hold_period(self):
        """min_hold_bars 内不触发止损。"""
        strat, q = make_strategy(params_override={"min_hold_bars": 4})
        sym = "MNQ"
        strat._state[sym] = State.POSITIONED
        strat._trend_dir[sym] = 1
        strat._position[sym] = 2
        strat._entry_price[sym] = 100.0
        strat._stop_price[sym] = 95.0
        strat._tp_price[sym] = 107.5
        strat._trailing_stop[sym] = 95.0
        strat._ema_bar_count[sym] = 25
        strat._bars_since_entry[sym] = 0  # 刚入场

        # 第1根bar触及止损 — 应被 min_hold_bars 保护
        bar = make_5m_bar(sym, datetime(2026, 3, 26, 11, 0), 99, 99, 94, 95)
        feed_bars(strat, [bar])

        signals = drain_signals(q)
        assert len(signals) == 0  # 不触发止损
        assert strat._state[sym] == State.POSITIONED

    def test_stop_loss_active_after_hold_period(self):
        """min_hold_bars 后正常触发止损。"""
        strat, q = make_strategy(params_override={"min_hold_bars": 4})
        sym = "MNQ"
        strat._state[sym] = State.POSITIONED
        strat._trend_dir[sym] = 1
        strat._position[sym] = 2
        strat._entry_price[sym] = 100.0
        strat._stop_price[sym] = 95.0
        strat._tp_price[sym] = 107.5
        strat._trailing_stop[sym] = 95.0
        strat._ema_bar_count[sym] = 25
        strat._bars_since_entry[sym] = 4  # 已过 hold 期

        bar = make_5m_bar(sym, datetime(2026, 3, 26, 11, 0), 99, 99, 94, 95)
        feed_bars(strat, [bar])

        signals = drain_signals(q)
        assert len(signals) == 1
        assert signals[0].side == OrderSide.SELL

    def test_trend_reversal_ignores_hold_period(self):
        """趋势反转不受 min_hold_bars 限制。"""
        strat, q = make_strategy(params_override={"min_hold_bars": 4})
        sym = "MNQ"
        strat._state[sym] = State.POSITIONED
        strat._trend_dir[sym] = 1
        strat._position[sym] = 2
        strat._ema_bar_count[sym] = 25
        strat._stop_price[sym] = 90.0
        strat._bars_since_entry[sym] = 0  # 刚入场

        # 设置 EMA 死叉
        strat._ema_fast_prev[sym] = 101.0
        strat._ema_slow_prev[sym] = 100.0
        strat._ema_fast[sym] = 99.0
        strat._ema_slow[sym] = 100.0

        bar = make_5m_bar(sym, datetime(2026, 3, 26, 11, 0), 99, 100, 98, 99)
        feed_bars(strat, [bar])

        signals = drain_signals(q)
        assert len(signals) == 1  # 趋势反转立即退出
        # 反转后 EMA 已是死叉（fast=99 < slow=100） → 直接进入 TREND_CONFIRMED(空)
        assert strat._state[sym] == State.TREND_CONFIRMED
        assert strat._trend_dir[sym] == -1


# ===========================================================================
# 趋势反转测试
# ===========================================================================

class TestTrendReversal:
    def test_reversal_closes_position(self):
        """趋势反转（EMA反向交叉）→ 全平回 IDLE。"""
        strat, q = make_strategy()
        sym = "MNQ"
        strat._state[sym] = State.POSITIONED
        strat._trend_dir[sym] = 1
        strat._position[sym] = 2
        strat._ema_bar_count[sym] = 25
        strat._stop_price[sym] = 90.0
        strat._bars_since_entry[sym] = 10

        # 设置 EMA 使得刚发生死叉
        strat._ema_fast_prev[sym] = 101.0
        strat._ema_slow_prev[sym] = 100.0
        strat._ema_fast[sym] = 99.0
        strat._ema_slow[sym] = 100.0

        bar = make_5m_bar(sym, datetime(2026, 3, 26, 11, 0), 99, 100, 98, 99)
        feed_bars(strat, [bar])

        signals = drain_signals(q)
        assert len(signals) == 1
        assert signals[0].side == OrderSide.SELL
        # 反转后 EMA 已是死叉（fast=99 < slow=100） → 直接进入 TREND_CONFIRMED(空)，不回 IDLE
        assert strat._state[sym] == State.TREND_CONFIRMED
        assert strat._trend_dir[sym] == -1

    def test_direction_limit_per_day(self):
        """方向限制：同方向最多入场 max_entries_per_direction 次。"""
        strat, q = make_strategy(params_override={"max_entries_per_direction": 1})
        sym = "MNQ"
        strat._entries_long[sym] = 1  # 已用完多头额度
        strat._ema_bar_count[sym] = 25

        # 设置 EMA 金叉条件
        strat._ema_fast_prev[sym] = 99.0
        strat._ema_slow_prev[sym] = 100.0
        strat._ema_fast[sym] = 101.0
        strat._ema_slow[sym] = 100.0
        strat._state[sym] = State.IDLE

        bar = make_5m_bar(sym, datetime(2026, 3, 26, 10, 0), 101, 102, 100, 101)
        feed_bars(strat, [bar])

        # 不应进入 TREND_CONFIRMED
        assert strat._state[sym] == State.IDLE


# ===========================================================================
# 完整生命周期测试
# ===========================================================================

class TestFullLifecycle:
    def test_full_long_cycle(self):
        """完整多头生命周期：IDLE → TREND → PULLBACK → POSITIONED → TRAILING → IDLE。"""
        strat, q = make_strategy(params_override={
            "ema_fast": 3, "ema_slow": 5,
            "lookback": 2, "confirm": 1,
            "first_exit_pct": 0.5,
            "trailing_swing_bars": 3,
        })
        sym = "MNQ"
        base = datetime(2026, 3, 26, 9, 30)

        # 阶段1：下跌让 EMA fast < slow
        bars, price = gen_trending_bars(sym, base, 10, 21000, -5.0)
        feed_bars(strat, bars)
        assert strat._state[sym] == State.IDLE

        # 阶段2：上涨触发金叉 → TREND_CONFIRMED
        next_dt = base + timedelta(minutes=15 * 10)
        bars2, price2 = gen_trending_bars(sym, next_dt, 8, price, 10.0)
        feed_bars(strat, bars2)

        # 应该至少到了 TREND_CONFIRMED 或更进一步
        assert strat._state[sym] in (
            State.TREND_CONFIRMED, State.PULLBACK_DETECTED, State.POSITIONED
        )

        if strat._state[sym] == State.TREND_CONFIRMED:
            # 阶段3：制造 swing low → PULLBACK_DETECTED
            t = next_dt + timedelta(minutes=15 * 8)
            swing_bars = [
                make_5m_bar(sym, t, price2, price2 + 2, price2 - 1, price2 + 1),
                make_5m_bar(sym, t + timedelta(minutes=5), price2 + 1, price2 + 3, price2 - 2, price2),
                make_5m_bar(sym, t + timedelta(minutes=10), price2, price2 + 2, price2 - 5, price2 - 3),  # swing low
                make_5m_bar(sym, t + timedelta(minutes=15), price2 - 3, price2, price2 - 4, price2 - 2),  # confirm
            ]
            feed_bars(strat, swing_bars)
            t = t + timedelta(minutes=20)
        else:
            t = next_dt + timedelta(minutes=15 * 8)

        if strat._state[sym] == State.PULLBACK_DETECTED:
            # 阶段4：突破入场 → POSITIONED
            swing = strat._swing_bar[sym]
            entry_bar = make_5m_bar(
                sym, t, swing.high + 1, swing.high + 5, swing.high, swing.high + 3,
            )
            feed_bars(strat, [entry_bar])
            t = t + timedelta(minutes=5)

        if strat._state[sym] == State.POSITIONED:
            signals = drain_signals(q)
            # 模拟开仓成交
            buy_signals = [s for s in signals if s.side == OrderSide.BUY]
            if buy_signals:
                strat._position[sym] = 4

            # 阶段5：触发第一目标 → 部分平仓
            tp = strat._tp_price[sym]
            if tp is not None:
                tp_bar = make_5m_bar(sym, t, tp - 1, tp + 2, tp - 2, tp + 1)
                feed_bars(strat, [tp_bar])
                partial_signals = drain_signals(q)
                if partial_signals:
                    # 模拟部分平仓成交
                    strat.on_fill(sym, OrderSide.SELL, 2)

                if strat._state[sym] == State.TRAILING:
                    # 阶段6：移动止损触发 → IDLE
                    t = t + timedelta(minutes=5)
                    ts = strat._trailing_stop[sym]
                    # 先喂几根在止损上方的 bar
                    for i in range(3):
                        safe_bar = make_5m_bar(
                            sym, t + timedelta(minutes=5 * i),
                            tp + 1, tp + 3, tp, tp + 2,
                        )
                        feed_bars(strat, [safe_bar])

                    drain_signals(q)
                    ts_final = strat._trailing_stop[sym]
                    # 喂一根跌破止损的 bar
                    crash_bar = make_5m_bar(
                        sym, t + timedelta(minutes=15),
                        tp, tp, ts_final - 2 if ts_final else tp - 10, ts_final - 1 if ts_final else tp - 9,
                    )
                    feed_bars(strat, [crash_bar])
                    exit_signals = drain_signals(q)
                    assert len(exit_signals) >= 1

        # 最终确认能回到 IDLE（通过 on_fill 或趋势反转）
        # 如果还持仓，手动全平
        if strat.has_position(sym):
            pos = strat._position[sym]
            side = OrderSide.SELL if pos > 0 else OrderSide.BUY
            strat.on_fill(sym, side, abs(pos))

        assert strat._state[sym] == State.IDLE


# ===========================================================================
# session_start 既有趋势测试（Bug Fix：强趋势日无交叉导致全天 IDLE）
# ===========================================================================

class TestSessionStartExistingTrend:
    def _build_strat_with_existing_ema(self, fast_val, slow_val, bar_count=21):
        """构造 EMA 已处于特定状态的策略。"""
        strat, q = make_strategy(params_override={"ema_fast": 3, "ema_slow": 5})
        sym = "MNQ"
        strat._ema_fast[sym] = fast_val
        strat._ema_slow[sym] = slow_val
        strat._ema_fast_prev[sym] = fast_val
        strat._ema_slow_prev[sym] = slow_val
        strat._ema_bar_count[sym] = bar_count  # 已预热
        return strat, q, sym

    def test_session_start_existing_bearish_ema_enters_trend_confirmed_short(self):
        """既有死叉（fast < slow）时 session_start 应直接进入 TREND_CONFIRMED 方向=空。

        场景：强下跌日，EMA 在盘前已处于 fast < slow 状态，
        盘中没有新交叉 → 以前全天 IDLE，现在应直接开始找 swing high。
        """
        strat, q, sym = self._build_strat_with_existing_ema(
            fast_val=20000.0, slow_val=20100.0  # fast < slow = 死叉
        )
        strat.on_session_start("2026-03-27")

        assert strat._state[sym] == State.TREND_CONFIRMED
        assert strat._trend_dir[sym] == -1

    def test_session_start_existing_bullish_ema_enters_trend_confirmed_long(self):
        """既有金叉（fast > slow）时 session_start 应直接进入 TREND_CONFIRMED 方向=多。"""
        strat, q, sym = self._build_strat_with_existing_ema(
            fast_val=20200.0, slow_val=20100.0  # fast > slow = 金叉
        )
        strat.on_session_start("2026-03-27")

        assert strat._state[sym] == State.TREND_CONFIRMED
        assert strat._trend_dir[sym] == 1

    def test_session_start_flat_ema_stays_idle(self):
        """EMA fast == slow 时（无趋势）session_start 保持 IDLE。"""
        strat, q, sym = self._build_strat_with_existing_ema(
            fast_val=20000.0, slow_val=20000.0  # fast == slow = 无方向
        )
        strat.on_session_start("2026-03-27")

        assert strat._state[sym] == State.IDLE

    def test_session_start_unwarmed_ema_stays_idle(self):
        """EMA 未预热时 session_start 保持 IDLE（不应该提前进入趋势确认）。"""
        strat, q, sym = self._build_strat_with_existing_ema(
            fast_val=20000.0, slow_val=20100.0, bar_count=3  # 未预热
        )
        strat.on_session_start("2026-03-27")

        assert strat._state[sym] == State.IDLE

    def test_session_start_second_day_bearish_resets_and_reenters(self):
        """第二天开盘，EMA 依然死叉，应重置后重新进入 TREND_CONFIRMED。"""
        strat, q, sym = self._build_strat_with_existing_ema(
            fast_val=19900.0, slow_val=20050.0
        )
        # 模拟第一天已有持仓、状态等
        strat._state[sym] = State.POSITIONED
        strat._position[sym] = -2
        strat._entries_short[sym] = 1

        strat.on_session_start("2026-03-28")

        # 持仓应重置（由 on_session_start 处理）
        assert strat._position[sym] == 0
        assert strat._entries_short[sym] == 0
        # EMA 仍是死叉 → 进入 TREND_CONFIRMED 空头
        assert strat._state[sym] == State.TREND_CONFIRMED
        assert strat._trend_dir[sym] == -1


# ===========================================================================
# 平仓后自动重入趋势测试（优化：强趋势日连续多次入场）
# ===========================================================================

class TestReenterTrendAfterClose:
    """平仓后若 EMA 仍在趋势中，应直接回到 TREND_CONFIRMED 而非 IDLE。"""

    def _make_strat_in_positioned(self, direction, entries_so_far=1):
        """构造一个已持仓的策略，EMA 仍处于趋势状态。"""
        strat, q = make_strategy(params_override={
            "ema_fast": 3, "ema_slow": 5,
            "max_entries_per_direction": 10,
        })
        sym = "MNQ"
        # 设置 EMA：方向=空（fast < slow）
        if direction == -1:
            strat._ema_fast[sym] = 20000.0
            strat._ema_slow[sym] = 20100.0
            strat._entries_short[sym] = entries_so_far
        else:
            strat._ema_fast[sym] = 20200.0
            strat._ema_slow[sym] = 20100.0
            strat._entries_long[sym] = entries_so_far
        strat._ema_fast_prev[sym] = strat._ema_fast[sym]
        strat._ema_slow_prev[sym] = strat._ema_slow[sym]
        strat._ema_bar_count[sym] = 21  # 已预热
        strat._trend_dir[sym] = direction
        strat._state[sym] = State.POSITIONED
        strat._position[sym] = direction  # 1手持仓
        strat._entry_price[sym] = 20050.0
        strat._stop_price[sym] = 20200.0 if direction == -1 else 19900.0
        strat._tp_price[sym] = 19900.0 if direction == -1 else 20200.0
        strat._trailing_stop[sym] = strat._stop_price[sym]
        return strat, q, sym

    def test_to_idle_rerenter_trend_short(self):
        """空头平仓后 EMA 仍死叉 → 直接回 TREND_CONFIRMED(空)，不回 IDLE。"""
        strat, q, sym = self._make_strat_in_positioned(-1, entries_so_far=1)

        strat._to_idle(sym)

        assert strat._state[sym] == State.TREND_CONFIRMED
        assert strat._trend_dir[sym] == -1

    def test_to_idle_reenter_trend_long(self):
        """多头平仓后 EMA 仍金叉 → 直接回 TREND_CONFIRMED(多)。"""
        strat, q, sym = self._make_strat_in_positioned(1, entries_so_far=1)

        strat._to_idle(sym)

        assert strat._state[sym] == State.TREND_CONFIRMED
        assert strat._trend_dir[sym] == 1

    def test_to_idle_stays_idle_when_limit_reached(self):
        """平仓后方向次数已满（entries == max） → 保持 IDLE，不进入 TREND_CONFIRMED。"""
        strat, q, sym = self._make_strat_in_positioned(-1, entries_so_far=10)
        # 已达到 max_entries_per_direction=10
        strat._entries_short[sym] = 10

        strat._to_idle(sym)

        assert strat._state[sym] == State.IDLE

    def test_to_idle_stays_idle_when_ema_flat(self):
        """平仓后 EMA fast == slow（无趋势） → 保持 IDLE。"""
        strat, q, sym = self._make_strat_in_positioned(-1)
        strat._ema_fast[sym] = 20000.0
        strat._ema_slow[sym] = 20000.0  # 平

        strat._to_idle(sym)

        assert strat._state[sym] == State.IDLE

    def test_to_idle_stays_idle_when_ema_not_ready(self):
        """平仓后 EMA 未预热 → 保持 IDLE。"""
        strat, q, sym = self._make_strat_in_positioned(-1)
        strat._ema_bar_count[sym] = 2  # 未预热

        strat._to_idle(sym)

        assert strat._state[sym] == State.IDLE

    def test_multiple_reentries_in_downtrend(self):
        """强下跌日模拟：平仓后连续重入，累计多次空头入场。"""
        strat, q = make_strategy(params_override={
            "ema_fast": 3, "ema_slow": 5,
            "max_entries_per_direction": 10,
            "max_wait_bars": 30,
        })
        sym = "MNQ"
        # 模拟 EMA 已处于死叉状态
        strat._ema_fast[sym] = 20000.0
        strat._ema_slow[sym] = 20100.0
        strat._ema_fast_prev[sym] = 20000.0
        strat._ema_slow_prev[sym] = 20100.0
        strat._ema_bar_count[sym] = 21

        # 第一次：session_start → TREND_CONFIRMED(空)
        strat.on_session_start("2026-03-27")
        assert strat._state[sym] == State.TREND_CONFIRMED
        assert strat._trend_dir[sym] == -1
        assert strat._entries_short[sym] == 0

        # 模拟入场 + 平仓3次
        for i in range(1, 4):
            strat._entries_short[sym] = i - 1  # 入场前计数
            strat._state[sym] = State.POSITIONED
            strat._position[sym] = -1

            # 模拟平仓（on_fill → _to_idle → _try_reenter_trend）
            strat._position[sym] = 0
            strat._entries_short[sym] = i  # 本次入场已计数
            strat._to_idle(sym)

            # 每次平仓后应重新进入 TREND_CONFIRMED
            assert strat._state[sym] == State.TREND_CONFIRMED, f"第{i}次平仓后应为TREND_CONFIRMED"
            assert strat._trend_dir[sym] == -1


# ===========================================================================
# 开盘偏差过滤测试
# ===========================================================================

class TestSessionBiasFilter:
    """T9 开盘偏差过滤：强趋势日压制反向入场。"""

    def _make_strat_with_filter(self, pct=0.5):
        """创建启用偏差过滤的策略实例。"""
        return make_strategy(params_override={"session_bias_suppress_pct": pct})

    def test_short_suppressed_when_session_bias_up(self):
        """开盘偏差 +0.6% 时，空头入场信号被压制。"""
        strat, q = self._make_strat_with_filter(pct=0.5)
        sym = "MNQ"
        open_price = 24000.0

        strat._state[sym] = State.PULLBACK_DETECTED
        strat._trend_dir[sym] = -1
        strat._ema_bar_count[sym] = 25
        strat._session_open_price[sym] = open_price
        # swing_bar.low=24180（空头：close < swing.low 触发入场）
        swing_bar = make_5m_bar(sym, datetime(2026, 4, 1, 10, 0),
                                 24200, 24250, 24180, 24190)
        strat._swing_bar[sym] = swing_bar

        # bar.close=24144 < swing.low=24180 → 满足空头触发条件
        # 偏差 = (24144 - 24000) / 24000 = +0.60% > 0.5% → 应被压制
        bar = make_5m_bar(sym, datetime(2026, 4, 1, 10, 5),
                          24140, 24150, 24130, 24144)
        feed_bars(strat, [bar])

        signals = drain_signals(q)
        sell_signals = [s for s in signals if s.side == OrderSide.SELL]
        assert len(sell_signals) == 0, "开盘上涨偏差 +0.6% 时，空头信号应被压制"

    def test_long_suppressed_when_session_bias_down(self):
        """开盘偏差 -0.6% 时，多头入场信号被压制。"""
        strat, q = self._make_strat_with_filter(pct=0.5)
        sym = "MNQ"
        open_price = 24000.0

        strat._state[sym] = State.PULLBACK_DETECTED
        strat._trend_dir[sym] = 1
        strat._ema_bar_count[sym] = 25
        strat._session_open_price[sym] = open_price
        # swing_bar.high=23850（多头：close > swing.high 触发入场）
        swing_bar = make_5m_bar(sym, datetime(2026, 4, 1, 10, 0),
                                 23800, 23850, 23780, 23820)
        strat._swing_bar[sym] = swing_bar

        # bar.close=23856 > swing.high=23850 → 满足多头触发条件
        # 偏差 = (23856 - 24000) / 24000 = -0.60% < -0.5% → 应被压制
        bar = make_5m_bar(sym, datetime(2026, 4, 1, 10, 5),
                          23850, 23860, 23840, 23856)
        feed_bars(strat, [bar])

        signals = drain_signals(q)
        buy_signals = [s for s in signals if s.side == OrderSide.BUY]
        assert len(buy_signals) == 0, "开盘下跌偏差 -0.6% 时，多头信号应被压制"

    def test_bias_filter_disabled_when_pct_zero(self):
        """pct=0 时过滤器完全禁用，信号正常发出。"""
        strat, q = self._make_strat_with_filter(pct=0.0)
        sym = "MNQ"
        open_price = 24000.0

        strat._state[sym] = State.PULLBACK_DETECTED
        strat._trend_dir[sym] = -1
        strat._ema_bar_count[sym] = 25
        strat._session_open_price[sym] = open_price
        swing_bar = make_5m_bar(sym, datetime(2026, 4, 1, 10, 0),
                                 24200, 24250, 24180, 24190)
        strat._swing_bar[sym] = swing_bar

        # 偏差 +0.6%，但 pct=0 → 不过滤
        bar = make_5m_bar(sym, datetime(2026, 4, 1, 10, 5),
                          24140, 24150, 24130, 24144)
        feed_bars(strat, [bar])

        signals = drain_signals(q)
        sell_signals = [s for s in signals if s.side == OrderSide.SELL]
        assert len(sell_signals) == 1, "pct=0 时过滤器禁用，空头信号应正常发出"

    def test_session_open_price_resets_on_session_start(self):
        """on_session_start 后 _session_open_price 重置为 None。"""
        strat, _ = self._make_strat_with_filter()
        sym = "MNQ"
        strat._session_open_price[sym] = 24000.0

        strat.on_session_start("2026-04-02")

        assert strat._session_open_price[sym] is None

    def test_session_open_price_captured_on_first_rth_bar(self):
        """9:30 ET 后第一根 bar 设置开盘价，后续 bar 不覆盖。"""
        strat, _ = self._make_strat_with_filter()
        sym = "MNQ"
        assert strat._session_open_price[sym] is None

        # 第一根 9:30 bar → 应捕捉 open=24100
        bar1 = make_5m_bar(sym, datetime(2026, 4, 2, 9, 30),
                            24100, 24120, 24090, 24110)
        feed_bars(strat, [bar1])
        assert strat._session_open_price[sym] == 24100.0

        # 第二根 bar → 不应覆盖
        bar2 = make_5m_bar(sym, datetime(2026, 4, 2, 9, 35),
                            24200, 24220, 24190, 24210)
        feed_bars(strat, [bar2])
        assert strat._session_open_price[sym] == 24100.0, \
            "第二根 bar 不应覆盖已捕捉的开盘价"
