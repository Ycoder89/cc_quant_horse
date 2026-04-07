"""
tests/test_gap_fill.py — GapFillStrategy 单元测试

策略逻辑：
  - 开盘第一根 K 线（9:30 ET）：比较开盘价 vs 昨日收盘价
  - Gap Up（开盘 > 昨收 >= min_gap_pct）→ SELL 信号（做空，预期回落填补）
  - Gap Down（开盘 < 昨收 >= min_gap_pct）→ BUY 信号（做多，预期上涨填补）
  - 止盈：回补缺口 tp_fill_pct 比例
  - 止损：缺口方向延伸 stop_extend_pct 比例
  - 日内策略，EOD 强制平仓

测试覆盖（22项）：
  缺口检测逻辑：
    1.  Gap Up >= min_gap_pct → SELL 信号，止损/止盈正确
    2.  Gap Down >= min_gap_pct → BUY 信号，止损/止盈正确
    3.  缺口 < min_gap_pct → 不发信号
    4.  缺口 > max_gap_pct（极端跳空）→ 不发信号
    5.  缺口恰好等于 min_gap_pct → 发信号（边界值）
    6.  缺口恰好等于 max_gap_pct → 发信号（边界值，包含上限）
    7.  第一个交易日（无昨收）→ 不发信号

  信号时间限制：
    8.  9:30 ET 第一根 K 线发信号
    9.  9:30 之前的 bar（盘前）不触发缺口检测
    10. 每日只检测一次（第二根 bar 不再发信号）
    11. 已有持仓时不发新开仓信号

  止损/止盈触发：
    12. 多头（Gap Down）：low ≤ stop → SELL 止损
    13. 多头（Gap Down）：high ≥ tp → SELL 止盈
    14. 空头（Gap Up）：high ≥ stop → BUY 止损
    15. 空头（Gap Up）：low ≤ tp → BUY 止盈
    16. 止盈触发后持仓清零（不重复触发）

  日内状态管理：
    17. on_session_start() 重置日内状态（含持仓清零）
    18. on_session_start() 保存昨日收盘价（从 bar buffer 读取）
    19. on_fill() 更新内部持仓方向（多头 BUY → +1）
    20. on_fill() 更新内部持仓方向（空头 SELL → -1）

  no_new_entry_after 时间限制：
    21. 15:00 ET 之后不开新仓（即使有缺口也不触发）
    22. 15:00 ET 之前有缺口，已检测过不再重复发信号

不连接 IB，不使用真实数据库。
"""
from __future__ import annotations

from collections import deque
from datetime import datetime, timezone
from queue import Queue

import pytest
import pytz

from core.events import Bar, DataEvent, OrderSide, TimeFrame
from strategies.gap_fill import GapFillStrategy

ET = pytz.timezone("America/New_York")

# ---------------------------------------------------------------------------
# 默认测试参数（小数值便于验证）
# ---------------------------------------------------------------------------

DEFAULT_PARAMS = {
    "timeframe":          "5min",
    "min_gap_pct":         0.3,   # 0.3%
    "max_gap_pct":         3.0,   # 3.0%
    "tp_fill_pct":        75.0,   # 回补 75%
    "stop_extend_pct":    50.0,   # 延伸 50%
    "no_new_entry_after": "15:00",
}

SYMBOL = "SPY"


# ---------------------------------------------------------------------------
# 测试工具
# ---------------------------------------------------------------------------

def make_bar(
    close:  float,
    open_:  float = None,
    high:   float = None,
    low:    float = None,
    hour:   int   = 10,
    minute: int   = 0,
    date_:  str   = "2024-01-03",
    symbol: str   = SYMBOL,
) -> Bar:
    """构造一根 5 分钟 K 线（ET 时间 → UTC）"""
    open_ = open_ if open_ is not None else close
    high  = high  if high  is not None else close + 0.5
    low   = low   if low   is not None else close - 0.5
    dt_et = ET.localize(
        datetime.strptime(f"{date_} {hour:02d}:{minute:02d}:00", "%Y-%m-%d %H:%M:%S")
    )
    return Bar(
        symbol    = symbol,
        timestamp = dt_et.astimezone(pytz.utc),
        open      = open_,
        high      = high,
        low       = low,
        close     = close,
        volume    = 1_000_000.0,
        timeframe = TimeFrame.MIN5.value,
    )


def make_event(bar: Bar) -> DataEvent:
    ev = DataEvent()
    ev.add_bar(bar)
    return ev


def make_strategy(
    params: dict = None,
    symbols: list[str] = None,
) -> tuple[GapFillStrategy, Queue]:
    q = Queue()
    p = {**DEFAULT_PARAMS, **(params or {})}
    s = symbols or [SYMBOL]
    return GapFillStrategy(symbols=s, event_queue=q, params=p), q


def flush_signals(q: Queue) -> list:
    events = []
    while not q.empty():
        events.append(q.get_nowait())
    return events


def inject_prev_close(strategy: GapFillStrategy, symbol: str, prev_close: float) -> None:
    """在 bar buffer 中注入昨日收盘 bar，模拟已有历史数据"""
    bar = make_bar(
        close=prev_close,
        hour=15, minute=55,
        date_="2024-01-02",  # 昨日
        symbol=symbol,
    )
    strategy._bar_buffer[symbol].append(bar)


# ===========================================================================
# 测试 1-7：缺口检测逻辑
# ===========================================================================

class TestGapDetection:

    def test_gap_up_sell_signal(self):
        """1. Gap Up >= min_gap_pct → SELL 信号，止损/止盈方向正确"""
        strat, q = make_strategy()
        inject_prev_close(strat, SYMBOL, 400.0)
        strat.on_session_start("2024-01-03")

        # 开盘价 402.0（缺口 +0.5%，超过 0.3% 阈值）
        bar = make_bar(close=402.0, open_=402.0, hour=9, minute=30)
        strat.on_bar(make_event(bar))

        sigs = flush_signals(q)
        assert len(sigs) == 1
        sig = sigs[0]
        assert sig.side == OrderSide.SELL
        # 止盈应低于开盘价（回落方向）
        assert sig.take_profit < 402.0
        # 止损应高于开盘价（继续上涨则止损）
        assert sig.stop_loss > 402.0

    def test_gap_down_buy_signal(self):
        """2. Gap Down >= min_gap_pct → BUY 信号，止损/止盈方向正确"""
        strat, q = make_strategy()
        inject_prev_close(strat, SYMBOL, 400.0)
        strat.on_session_start("2024-01-03")

        # 开盘价 398.0（缺口 -0.5%，超过 0.3% 阈值）
        bar = make_bar(close=398.0, open_=398.0, hour=9, minute=30)
        strat.on_bar(make_event(bar))

        sigs = flush_signals(q)
        assert len(sigs) == 1
        sig = sigs[0]
        assert sig.side == OrderSide.BUY
        # 止盈应高于开盘价（上涨方向）
        assert sig.take_profit > 398.0
        # 止损应低于开盘价（继续下跌则止损）
        assert sig.stop_loss < 398.0

    def test_gap_too_small_no_signal(self):
        """3. 缺口 < min_gap_pct → 不发信号"""
        strat, q = make_strategy()
        inject_prev_close(strat, SYMBOL, 400.0)
        strat.on_session_start("2024-01-03")

        # 缺口 0.2%（< 0.3% 阈值）
        bar = make_bar(close=400.8, open_=400.8, hour=9, minute=30)
        strat.on_bar(make_event(bar))

        sigs = flush_signals(q)
        assert len(sigs) == 0

    def test_gap_too_large_no_signal(self):
        """4. 缺口 > max_gap_pct（极端跳空）→ 不发信号"""
        strat, q = make_strategy()
        inject_prev_close(strat, SYMBOL, 400.0)
        strat.on_session_start("2024-01-03")

        # 缺口 +5.0%（> 3.0% 上限）
        bar = make_bar(close=420.0, open_=420.0, hour=9, minute=30)
        strat.on_bar(make_event(bar))

        sigs = flush_signals(q)
        assert len(sigs) == 0

    def test_gap_exactly_min_triggers(self):
        """5. 缺口略超 min_gap_pct → 发信号（浮点安全：使用 0.31% 避免精度问题）"""
        strat, q = make_strategy()
        inject_prev_close(strat, SYMBOL, 400.0)
        strat.on_session_start("2024-01-03")

        # 缺口 0.31%（> 0.30% 阈值），确保浮点无误差
        bar = make_bar(close=401.24, open_=401.24, hour=9, minute=30)
        strat.on_bar(make_event(bar))

        sigs = flush_signals(q)
        assert len(sigs) == 1

    def test_gap_exactly_max_triggers(self):
        """6. 缺口恰好等于 max_gap_pct → 仍发信号（未超过上限）"""
        strat, q = make_strategy()
        inject_prev_close(strat, SYMBOL, 400.0)
        strat.on_session_start("2024-01-03")

        # 缺口恰好 3.0% = 12 点（等于上限，应该发信号）
        bar = make_bar(close=412.0, open_=412.0, hour=9, minute=30)
        strat.on_bar(make_event(bar))

        sigs = flush_signals(q)
        assert len(sigs) == 1

    def test_first_day_no_prev_close(self):
        """7. 第一个交易日（buffer 无历史 bar）→ 不发信号"""
        strat, q = make_strategy()
        # 不注入昨日收盘价
        strat.on_session_start("2024-01-03")

        bar = make_bar(close=402.0, open_=402.0, hour=9, minute=30)
        strat.on_bar(make_event(bar))

        sigs = flush_signals(q)
        assert len(sigs) == 0


# ===========================================================================
# 测试 8-11：信号时间限制
# ===========================================================================

class TestSignalTiming:

    def test_signal_fires_at_930_open(self):
        """8. 9:30 ET 第一根 K 线触发缺口检测"""
        strat, q = make_strategy()
        inject_prev_close(strat, SYMBOL, 400.0)
        strat.on_session_start("2024-01-03")

        bar = make_bar(close=402.0, open_=402.0, hour=9, minute=30)
        strat.on_bar(make_event(bar))

        sigs = flush_signals(q)
        assert len(sigs) == 1

    def test_premarket_bar_no_signal(self):
        """9. 9:30 之前的盘前 bar 不触发缺口检测"""
        strat, q = make_strategy()
        inject_prev_close(strat, SYMBOL, 400.0)
        strat.on_session_start("2024-01-03")

        # 9:00 ET 盘前 bar
        bar = make_bar(close=402.0, open_=402.0, hour=9, minute=0)
        strat.on_bar(make_event(bar))

        sigs = flush_signals(q)
        assert len(sigs) == 0

    def test_gap_checked_only_once(self):
        """10. 每日只检测一次缺口（第二根 bar 不重复检测）"""
        strat, q = make_strategy()
        inject_prev_close(strat, SYMBOL, 400.0)
        strat.on_session_start("2024-01-03")

        # 第一根 9:30 bar（缺口过小，不发信号）
        bar1 = make_bar(close=400.1, open_=400.1, hour=9, minute=30)
        strat.on_bar(make_event(bar1))
        flush_signals(q)

        # 第二根 9:35 bar（缺口大，但检测已做过）
        bar2 = make_bar(close=403.0, open_=403.0, hour=9, minute=35)
        strat.on_bar(make_event(bar2))

        sigs = flush_signals(q)
        assert len(sigs) == 0  # 不重复检测

    def test_no_new_entry_with_position(self):
        """11. 已有持仓时，即使是新的缺口方向也不发信号（转为检查出场）"""
        strat, q = make_strategy()
        inject_prev_close(strat, SYMBOL, 400.0)
        strat.on_session_start("2024-01-03")

        # 入场
        bar = make_bar(close=402.0, open_=402.0, hour=9, minute=30)
        strat.on_bar(make_event(bar))
        flush_signals(q)
        strat.on_fill(SYMBOL, OrderSide.SELL, 1)

        # 持仓中，尝试发第二个信号
        bar2 = make_bar(close=401.0, hour=9, minute=35)
        strat.on_bar(make_event(bar2))

        sigs = flush_signals(q)
        # 没有止损/止盈触发，只可能有出场信号，但价格变化不触发止损止盈
        # 所以不应有新开仓信号
        assert not any(s.side == OrderSide.SELL for s in sigs if s.stop_loss is not None)


# ===========================================================================
# 测试 12-16：止损/止盈触发
# ===========================================================================

class TestExitLogic:

    def _setup_short_position(self) -> tuple[GapFillStrategy, Queue]:
        """建立空头持仓（Gap Up 做空）"""
        # prev_close=400, open=402（缺口 +0.5%）
        # gap_size = 2.0
        # tp_fill_pct=75% → tp = 402 - 2.0 * 0.75 = 400.5
        # stop_extend_pct=50% → stop = 402 + 2.0 * 0.50 = 403.0
        strat, q = make_strategy()
        inject_prev_close(strat, SYMBOL, 400.0)
        strat.on_session_start("2024-01-03")
        bar = make_bar(close=402.0, open_=402.0, hour=9, minute=30)
        strat.on_bar(make_event(bar))
        flush_signals(q)
        strat.on_fill(SYMBOL, OrderSide.SELL, 1)
        return strat, q

    def _setup_long_position(self) -> tuple[GapFillStrategy, Queue]:
        """建立多头持仓（Gap Down 做多）"""
        # prev_close=400, open=398（缺口 -0.5%）
        # gap_size = 2.0
        # tp = 398 + 2.0 * 0.75 = 399.5
        # stop = 398 - 2.0 * 0.50 = 397.0
        strat, q = make_strategy()
        inject_prev_close(strat, SYMBOL, 400.0)
        strat.on_session_start("2024-01-03")
        bar = make_bar(close=398.0, open_=398.0, hour=9, minute=30)
        strat.on_bar(make_event(bar))
        flush_signals(q)
        strat.on_fill(SYMBOL, OrderSide.BUY, 1)
        return strat, q

    def test_long_stop_loss(self):
        """12. 多头：low ≤ stop → SELL 止损（平多头发 SELL 信号）"""
        strat, q = self._setup_long_position()
        # stop = 397.0，触发 low=396.5
        bar = make_bar(close=396.8, low=396.5, high=398.5, hour=10, minute=0)
        strat.on_bar(make_event(bar))

        sigs = flush_signals(q)
        assert len(sigs) == 1
        assert sigs[0].side == OrderSide.SELL  # 平多 → SELL
        # 止损触发后持仓状态由策略清零
        assert strat._open_stop[SYMBOL] is None

    def test_long_take_profit(self):
        """13. 多头：high ≥ tp → SELL 止盈（平多头发 SELL 信号）"""
        strat, q = self._setup_long_position()
        # tp = 399.5，触发 high=399.8
        bar = make_bar(close=399.6, high=399.8, low=398.0, hour=10, minute=0)
        strat.on_bar(make_event(bar))

        sigs = flush_signals(q)
        assert len(sigs) == 1
        assert sigs[0].side == OrderSide.SELL  # 平多 → SELL

    def test_short_stop_loss(self):
        """14. 空头：high ≥ stop → BUY 止损"""
        strat, q = self._setup_short_position()
        # stop = 403.0，触发 high=403.5
        bar = make_bar(close=403.2, high=403.5, low=401.5, hour=10, minute=0)
        strat.on_bar(make_event(bar))

        sigs = flush_signals(q)
        assert len(sigs) == 1
        assert sigs[0].side == OrderSide.BUY  # 平空 → BUY
        assert strat._open_stop[SYMBOL] is None

    def test_short_take_profit(self):
        """15. 空头：low ≤ tp → BUY 止盈"""
        strat, q = self._setup_short_position()
        # tp = 400.5，触发 low=400.3
        bar = make_bar(close=400.6, low=400.3, high=402.0, hour=10, minute=0)
        strat.on_bar(make_event(bar))

        sigs = flush_signals(q)
        assert len(sigs) == 1
        assert sigs[0].side == OrderSide.BUY  # 平空 → BUY

    def test_exit_clears_stop_tp(self):
        """16. 止盈触发后止损止盈清零（不重复触发）"""
        strat, q = self._setup_short_position()
        # 止盈触发
        bar = make_bar(close=400.4, low=400.3, high=401.0, hour=10, minute=0)
        strat.on_bar(make_event(bar))
        flush_signals(q)

        assert strat._open_stop[SYMBOL] is None
        assert strat._open_tp[SYMBOL] is None

        # 再来一根 bar，不应再触发任何信号
        strat.on_fill(SYMBOL, OrderSide.BUY, 1)  # 回调模拟平仓
        bar2 = make_bar(close=400.0, low=399.0, high=401.0, hour=10, minute=5)
        strat.on_bar(make_event(bar2))
        sigs = flush_signals(q)
        assert len(sigs) == 0


# ===========================================================================
# 测试 17-20：日内状态管理
# ===========================================================================

class TestSessionManagement:

    def test_session_start_resets_state(self):
        """17. on_session_start() 重置日内状态"""
        strat, q = make_strategy()
        inject_prev_close(strat, SYMBOL, 400.0)
        strat.on_session_start("2024-01-03")

        # 入场
        bar = make_bar(close=402.0, open_=402.0, hour=9, minute=30)
        strat.on_bar(make_event(bar))
        flush_signals(q)
        strat.on_fill(SYMBOL, OrderSide.SELL, 1)

        # 验证状态已设置
        assert strat._signal_fired[SYMBOL] is True
        assert strat._gap_checked[SYMBOL] is True

        # 新交易日：先加一根昨收 bar 到 buffer，再触发 on_session_start
        inject_prev_close(strat, SYMBOL, 402.0)  # 注入新的昨收
        strat.on_session_start("2024-01-04")

        # 日内状态应重置
        assert strat._signal_fired[SYMBOL] is False
        assert strat._gap_checked[SYMBOL] is False
        assert strat._position[SYMBOL] == 0
        assert strat._open_stop[SYMBOL] is None

    def test_session_start_saves_prev_close(self):
        """18. on_session_start() 从 bar buffer 正确读取昨日收盘价"""
        strat, q = make_strategy()
        prev_close = 405.50
        inject_prev_close(strat, SYMBOL, prev_close)
        strat.on_session_start("2024-01-03")

        assert strat._prev_close[SYMBOL] == pytest.approx(prev_close)

    def test_on_fill_updates_long_position(self):
        """19. on_fill() BUY 更新持仓为 +1（多头）"""
        strat, q = make_strategy()
        assert strat._position[SYMBOL] == 0
        strat.on_fill(SYMBOL, OrderSide.BUY, 1)
        assert strat._position[SYMBOL] == 1

    def test_on_fill_updates_short_position(self):
        """20. on_fill() SELL 更新持仓为 -1（空头）"""
        strat, q = make_strategy()
        assert strat._position[SYMBOL] == 0
        strat.on_fill(SYMBOL, OrderSide.SELL, 1)
        assert strat._position[SYMBOL] == -1


# ===========================================================================
# 测试 21-22：no_new_entry_after 时间限制
# ===========================================================================

class TestTimeFilter:

    def test_no_entry_after_time_limit(self):
        """21. 15:00 ET 之后不开新仓（即使有缺口也跳过）"""
        strat, q = make_strategy()
        inject_prev_close(strat, SYMBOL, 400.0)
        strat.on_session_start("2024-01-03")

        # 15:05 ET — 超过 15:00 禁止开仓时间
        bar = make_bar(close=402.0, open_=402.0, hour=15, minute=5)
        strat.on_bar(make_event(bar))

        sigs = flush_signals(q)
        assert len(sigs) == 0

    def test_gap_checked_flag_prevents_re_entry(self):
        """22. 缺口检测标志位防止重复入场（已检测即使有更大缺口也不入场）"""
        strat, q = make_strategy()
        inject_prev_close(strat, SYMBOL, 400.0)
        strat.on_session_start("2024-01-03")

        # 第一根 9:30 bar：缺口在范围内，检测并发信号
        bar1 = make_bar(close=401.5, open_=401.5, hour=9, minute=30)
        strat.on_bar(make_event(bar1))
        sigs1 = flush_signals(q)
        assert len(sigs1) == 1
        strat.on_fill(SYMBOL, OrderSide.SELL, 1)

        # 平仓
        strat._position[SYMBOL] = 0
        strat._signal_fired[SYMBOL] = True  # 模拟已发信号

        # 之后更大的缺口 bar — signal_fired=True，不再发
        bar2 = make_bar(close=405.0, open_=405.0, hour=10, minute=0)
        strat.on_bar(make_event(bar2))
        sigs2 = flush_signals(q)
        assert len(sigs2) == 0
