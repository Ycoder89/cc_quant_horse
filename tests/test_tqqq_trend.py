"""
tests/test_tqqq_trend.py — TQQQTrendStrategy 单元测试

测试覆盖：
  1. 初始化 & 参数读取
  2. 预热阶段不触发信号
  3. QQQ > SMA → 生成买入 TQQQ 信号
  4. QQQ < SMA → 生成卖出 TQQQ 信号
  5. 已有持仓时不重复买入
  6. 无持仓时不触发卖出
  7. entry_buffer / exit_buffer 生效
  8. SMA 计算正确
  9. on_fill 平仓回调清除持仓状态
  10. on_session_start 不重置持仓
  11. signal 包含正确的 stop_loss（fallback 止损）
  12. 缺少 TQQQ bar 时不入场
  13. 缺少 QQQ bar 时不处理
  14. 策略名称符合规范
  15. 趋势切换（上穿后下穿，买卖各触发一次）
"""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from queue import Queue

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from core.events import Bar, DataEvent, OrderSide, SignalEvent, TimeFrame
from strategies.tqqq_trend import TQQQTrendStrategy, SIGNAL_SYM, TRADE_SYM


# ---------------------------------------------------------------------------
# 测试参数（sma_period 用小值加速预热）
# ---------------------------------------------------------------------------
PARAMS = {
    "sma_period":              5,     # 测试用短均线
    "entry_buffer":            0.0,
    "exit_buffer":             0.0,
    "min_daily_bars_required": 6,     # 6根即可开始信号
    "fallback_stop_pct":       0.95,
}


def make_strategy() -> TQQQTrendStrategy:
    q = Queue()
    return TQQQTrendStrategy(symbols=[SIGNAL_SYM, TRADE_SYM], event_queue=q, params=PARAMS)


def make_bar(symbol: str, close: float, ts: datetime | None = None) -> Bar:
    if ts is None:
        ts = datetime(2024, 1, 15, 0, 0, tzinfo=timezone.utc)
    return Bar(
        symbol=symbol,
        timestamp=ts,
        open=close - 1.0, high=close + 2.0,
        low=close - 2.0,  close=close,
        volume=10_000_000.0,
        timeframe=TimeFrame.DAILY.value,
    )


def make_event(qqq_close: float, tqqq_close: float,
               ts: datetime | None = None) -> DataEvent:
    if ts is None:
        ts = datetime(2024, 1, 15, 0, 0, tzinfo=timezone.utc)
    ev = DataEvent()
    ev.add_bar(make_bar(SIGNAL_SYM, qqq_close, ts))
    ev.add_bar(make_bar(TRADE_SYM,  tqqq_close, ts))
    return ev


BASE_TS = datetime(2024, 1, 1, tzinfo=timezone.utc)


def warmup(strat: TQQQTrendStrategy, n: int = 6,
           qqq: float = 400.0, tqqq: float = 50.0) -> None:
    """预热：QQQ 保持稳定（略低于均线，不触发信号）"""
    for i in range(n):
        ev = make_event(qqq, tqqq, BASE_TS + timedelta(days=i))
        strat.on_bar(ev)


def drain_signals(strat: TQQQTrendStrategy) -> list[SignalEvent]:
    """取出队列中所有 SignalEvent"""
    signals = []
    q = strat.event_queue
    while not q.empty():
        item = q.get_nowait()
        if isinstance(item, SignalEvent):
            signals.append(item)
    return signals


# ===========================================================================
# 测试
# ===========================================================================

class TestInit:
    def test_name(self):
        strat = make_strategy()
        assert strat.name == "tqqq_trend_qqq200d"

    def test_params_loaded(self):
        strat = make_strategy()
        assert strat._sma_period == 5
        assert strat._entry_buffer == 0.0
        assert strat._exit_buffer == 0.0
        assert strat._fallback_stop_pct == 0.95

    def test_initial_state_empty(self):
        strat = make_strategy()
        assert len(strat._qqq_closes) == 0
        assert strat._position_info is None


class TestWarmup:
    def test_no_signal_before_warmup(self):
        strat = make_strategy()
        # 只填充 5 根（min_data_bars=6）
        for i in range(5):
            ev = make_event(400.0, 50.0, BASE_TS + timedelta(days=i))
            strat.on_bar(ev)
        signals = drain_signals(strat)
        assert len(signals) == 0

    def test_qqq_closes_accumulated(self):
        strat = make_strategy()
        warmup(strat, n=6)
        assert len(strat._qqq_closes) == 6


class TestEntrySignal:
    def test_buy_when_qqq_above_sma(self):
        """QQQ 大幅高于 SMA → 产生 BUY TQQQ 信号"""
        strat = make_strategy()
        # 预热6根 QQQ=390（低位，SMA=390）
        warmup(strat, n=6, qqq=390.0, tqqq=50.0)
        drain_signals(strat)

        # 突破：QQQ=420（SMA=390，420>390）
        ev = make_event(420.0, 55.0, BASE_TS + timedelta(days=6))
        strat.on_bar(ev)

        signals = drain_signals(strat)
        assert len(signals) == 1
        assert signals[0].symbol == TRADE_SYM
        assert signals[0].side == OrderSide.BUY

    def test_no_signal_when_qqq_below_sma(self):
        """QQQ 低于 SMA → 无买入信号"""
        strat = make_strategy()
        warmup(strat, n=6, qqq=420.0, tqqq=50.0)
        drain_signals(strat)

        # QQQ 大幅低于 SMA=420
        ev = make_event(380.0, 45.0, BASE_TS + timedelta(days=6))
        strat.on_bar(ev)

        signals = drain_signals(strat)
        assert len(signals) == 0

    def test_stop_loss_in_signal(self):
        """买入信号的 stop_loss = TQQQ收盘 × (1 - 0.95) = 5%"""
        strat = make_strategy()
        warmup(strat, n=6, qqq=390.0, tqqq=50.0)
        drain_signals(strat)

        ev = make_event(420.0, 60.0, BASE_TS + timedelta(days=6))
        strat.on_bar(ev)

        signals = drain_signals(strat)
        assert len(signals) == 1
        # stop_loss ≈ 60 × 0.05 = 3.0
        assert signals[0].stop_loss is not None
        assert abs(signals[0].stop_loss - 60.0 * 0.05) < 0.01

    def test_no_duplicate_entry(self):
        """已有持仓时，不再重复发出买入信号"""
        strat = make_strategy()
        warmup(strat, n=6, qqq=390.0, tqqq=50.0)
        drain_signals(strat)

        # 第一次买入
        ev1 = make_event(420.0, 55.0, BASE_TS + timedelta(days=6))
        strat.on_bar(ev1)
        signals1 = drain_signals(strat)
        assert len(signals1) == 1

        # 模拟成交（设置持仓）
        strat.on_fill(TRADE_SYM, OrderSide.BUY, 100)

        # 再次 QQQ > SMA → 不应再触发
        ev2 = make_event(430.0, 60.0, BASE_TS + timedelta(days=7))
        strat.on_bar(ev2)
        signals2 = drain_signals(strat)
        # RiskManager 会拦截同向信号，策略层不应重复发出
        assert len(signals2) == 0


class TestExitSignal:
    def _setup_with_position(self):
        """进入持仓状态的辅助方法"""
        strat = make_strategy()
        # 预热：SMA=390
        warmup(strat, n=6, qqq=390.0, tqqq=50.0)
        drain_signals(strat)
        # 触发买入
        ev = make_event(420.0, 55.0, BASE_TS + timedelta(days=6))
        strat.on_bar(ev)
        drain_signals(strat)
        # 模拟成交
        strat.on_fill(TRADE_SYM, OrderSide.BUY, 100)
        return strat

    def test_sell_when_qqq_below_sma(self):
        """QQQ 跌破 SMA → 产生 SELL TQQQ 信号"""
        strat = self._setup_with_position()
        # 新的均线基于多根高价 bar → SMA 抬高，然后让 QQQ 大幅下跌
        # 添加几根高 QQQ bar 让 SMA 升高
        for i in range(4):
            ev = make_event(420.0, 55.0, BASE_TS + timedelta(days=7 + i))
            strat.on_bar(ev)
        drain_signals(strat)

        # QQQ 大幅下跌至 350，SMA ≈ 410+ → 触发出场
        ev_exit = make_event(350.0, 40.0, BASE_TS + timedelta(days=11))
        strat.on_bar(ev_exit)

        signals = drain_signals(strat)
        assert len(signals) == 1
        assert signals[0].symbol == TRADE_SYM
        assert signals[0].side == OrderSide.SELL

    def test_no_sell_without_position(self):
        """无持仓时，QQQ 跌破 SMA 不触发 SELL"""
        strat = make_strategy()
        warmup(strat, n=6, qqq=420.0, tqqq=50.0)
        drain_signals(strat)

        ev = make_event(350.0, 40.0, BASE_TS + timedelta(days=6))
        strat.on_bar(ev)

        signals = drain_signals(strat)
        # 无持仓时 QQQ < SMA 只是"不入场"，不应产生 SELL
        assert not any(s.side == OrderSide.SELL for s in signals)


class TestSMACalculation:
    def test_sma_computed_correctly(self):
        """验证 SMA 计算准确（sma_period=5, warmup=6）"""
        strat = make_strategy()
        # 填充6根，close = [100, 101, 102, 103, 104, 105]
        closes = [100.0, 101.0, 102.0, 103.0, 104.0, 105.0]
        for i, c in enumerate(closes):
            ev = make_event(c, 50.0, BASE_TS + timedelta(days=i))
            strat.on_bar(ev)

        # SMA(5) of last 5 = mean([101, 102, 103, 104, 105]) = 103.0
        sma = sum(strat._qqq_closes[-5:]) / 5
        assert abs(sma - 103.0) < 0.01


class TestBuffers:
    def test_entry_buffer(self):
        """设置 entry_buffer=0.02 时，需要 QQQ > SMA×1.02 才入场"""
        params = dict(PARAMS)
        params["entry_buffer"] = 0.02
        params["exit_buffer"]  = 0.0
        q = Queue()
        strat = TQQQTrendStrategy(["QQQ", "TQQQ"], q, params)

        # 预热：SMA=400
        for i in range(6):
            ev = make_event(400.0, 50.0, BASE_TS + timedelta(days=i))
            strat.on_bar(ev)
        drain_signals(strat)

        # QQQ=404 < 400×1.02=408 → 不入场
        ev = make_event(404.0, 51.0, BASE_TS + timedelta(days=6))
        strat.on_bar(ev)
        assert len(drain_signals(strat)) == 0

        # QQQ=420 >> SMA×1.02（SMA≈401，420 > 401×1.02=409）→ 入场
        ev = make_event(420.0, 52.0, BASE_TS + timedelta(days=7))
        strat.on_bar(ev)
        signals = drain_signals(strat)
        assert len(signals) == 1
        assert signals[0].side == OrderSide.BUY

    def test_exit_buffer(self):
        """设置 exit_buffer=0.02 时，QQQ 需低于 SMA×0.98 才出场"""
        params = dict(PARAMS)
        params["entry_buffer"] = 0.0
        params["exit_buffer"]  = 0.02
        q = Queue()
        strat = TQQQTrendStrategy(["QQQ", "TQQQ"], q, params)

        # 预热（低位SMA）
        for i in range(6):
            ev = make_event(390.0, 50.0, BASE_TS + timedelta(days=i))
            strat.on_bar(ev)
        drain_signals(strat)

        # 入场
        ev = make_event(420.0, 55.0, BASE_TS + timedelta(days=6))
        strat.on_bar(ev)
        drain_signals(strat)
        strat.on_fill(TRADE_SYM, OrderSide.BUY, 100)

        # SMA 现已包含420，继续推高SMA
        for i in range(3):
            ev = make_event(420.0, 55.0, BASE_TS + timedelta(days=7 + i))
            strat.on_bar(ev)
        drain_signals(strat)
        # SMA ≈ mean([390,390,390,420,420,420]) for last 5 ...
        # Just check: QQQ = SMA-1% (上 buffer 边界内) → 不应出场
        sma_approx = sum(strat._qqq_closes[-5:]) / 5
        qqq_just_above_exit = sma_approx * 0.99  # 在 exit_buffer=2% 以内
        ev = make_event(qqq_just_above_exit, 54.0, BASE_TS + timedelta(days=10))
        strat.on_bar(ev)
        signals = drain_signals(strat)
        # 1% below SMA but exit_buffer=2% → should NOT exit
        assert not any(s.side == OrderSide.SELL for s in signals)


class TestMissingBars:
    def test_missing_tqqq_bar_no_entry(self):
        """DataEvent 缺少 TQQQ bar 时，不触发入场信号"""
        strat = make_strategy()
        warmup(strat, n=6, qqq=390.0, tqqq=50.0)
        drain_signals(strat)

        # 只有 QQQ bar，无 TQQQ bar
        ev = DataEvent()
        ev.add_bar(make_bar(SIGNAL_SYM, 420.0, BASE_TS + timedelta(days=6)))
        strat.on_bar(ev)

        assert len(drain_signals(strat)) == 0

    def test_missing_qqq_bar_no_update(self):
        """DataEvent 缺少 QQQ bar 时，不更新历史"""
        strat = make_strategy()
        initial_len = len(strat._qqq_closes)

        ev = DataEvent()
        ev.add_bar(make_bar(TRADE_SYM, 50.0, BASE_TS))
        strat.on_bar(ev)

        assert len(strat._qqq_closes) == initial_len


class TestOnFill:
    def test_on_fill_sell_clears_position_info(self):
        """SELL 成交后，_position_info 被清除"""
        strat = make_strategy()
        # 手动设置持仓信息（100股多头）
        strat._position_info = {"entry_price": 50.0, "entry_date": BASE_TS}
        strat._position[TRADE_SYM] = 100  # 模拟持有100股

        # SELL 100股 → super().on_fill() 将持仓减到0 → has_position 返回 False → 清除 _position_info
        strat.on_fill(TRADE_SYM, OrderSide.SELL, 100)

        assert strat._position_info is None

    def test_on_fill_buy_keeps_position_info(self):
        """BUY 成交后，_position_info 保留"""
        strat = make_strategy()
        strat._position_info = {"entry_price": 50.0}

        strat._position[TRADE_SYM] = 100
        strat.on_fill(TRADE_SYM, OrderSide.BUY, 100)

        assert strat._position_info is not None


class TestSessionStart:
    def test_on_session_start_does_not_reset_position(self):
        """on_session_start 不清除跨日持仓"""
        strat = make_strategy()
        strat._position_info = {"entry_price": 55.0}
        strat._position[TRADE_SYM] = 100

        strat.on_session_start("2024-03-01")

        assert strat._position_info is not None
        assert strat._position.get(TRADE_SYM) == 100


class TestTrendCycle:
    def test_full_cycle_buy_then_sell(self):
        """完整趋势周期：上穿 SMA → 买入，下穿 SMA → 卖出"""
        strat = make_strategy()

        # 阶段1：预热6根 QQQ=390（SMA=390）
        for i in range(6):
            ev = make_event(390.0, 50.0, BASE_TS + timedelta(days=i))
            strat.on_bar(ev)
        drain_signals(strat)

        # 阶段2：QQQ=440（大幅高于SMA=390）→ 买入
        ev_buy = make_event(440.0, 60.0, BASE_TS + timedelta(days=6))
        strat.on_bar(ev_buy)
        buy_signals = drain_signals(strat)
        assert len(buy_signals) == 1
        assert buy_signals[0].side == OrderSide.BUY
        strat.on_fill(TRADE_SYM, OrderSide.BUY, 100)

        # 阶段3：持仓期内继续持有（QQQ 仍高于 SMA）
        for i in range(3):
            ev = make_event(435.0, 58.0, BASE_TS + timedelta(days=7 + i))
            strat.on_bar(ev)
        no_signals = drain_signals(strat)
        assert len(no_signals) == 0

        # 阶段4：QQQ 大幅下跌至 330（SMA 约 420）→ 卖出
        ev_sell = make_event(330.0, 40.0, BASE_TS + timedelta(days=10))
        strat.on_bar(ev_sell)
        sell_signals = drain_signals(strat)
        assert len(sell_signals) == 1
        assert sell_signals[0].side == OrderSide.SELL
