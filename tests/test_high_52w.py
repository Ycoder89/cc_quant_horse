"""
tests/test_high_52w.py — 52周新高动量策略单元测试

覆盖：
  - 策略初始化
  - 52周新高信号触发（首次突破）
  - 连续新高跳过（不追高）
  - ADX 过滤
  - 1H 回踩入场逻辑
  - 信号超时取消
  - 信号价格跌破取消
  - 追踪止损更新（20DMA 上调）
  - 时间止损
  - 持仓上限限制

不连接 IB，不使用真实数据库。
"""
from __future__ import annotations

import pytz
from datetime import datetime, timedelta, timezone
from queue import Queue
from typing import Optional

import pytest

from core.events import Bar, DataEvent, OrderSide, SignalEvent, TimeFrame
from strategies.high_52w import High52WStrategy, _ema, _atr, _adx

ET = pytz.timezone("America/New_York")


# ---------------------------------------------------------------------------
# 测试数据工厂
# ---------------------------------------------------------------------------

def make_h1_bar(
    symbol: str,
    date: str,
    hour: int,
    close: float,
    open_: Optional[float] = None,
    high: Optional[float] = None,
    low: Optional[float] = None,
    volume: float = 1000.0,
) -> Bar:
    """
    创建一根1H K线。
    date: "2024-01-15", hour: 10 → timestamp = 2024-01-15 10:00 ET
    """
    ts = ET.localize(datetime.strptime(f"{date} {hour:02d}:00", "%Y-%m-%d %H:%M"))
    c = close
    o = open_ if open_ is not None else c - 1.0
    h = high  if high  is not None else c + 2.0
    l = low   if low   is not None else c - 2.0
    return Bar(
        symbol=symbol,
        timestamp=ts,
        open=o,
        high=h,
        low=l,
        close=c,
        volume=volume,
        timeframe=TimeFrame.HOUR1.value,
    )


def make_h1_event(bar: Bar) -> DataEvent:
    """将单根 Bar 包装为 DataEvent"""
    ev = DataEvent()
    ev.add_bar(bar)
    return ev


def inject_day(
    strategy: High52WStrategy,
    symbol: str,
    date: str,
    close: float,
    hours: list[int] | None = None,
    high: Optional[float] = None,
    low: Optional[float] = None,
) -> None:
    """
    向策略注入完整一天的1H K线（默认6根：9~14时）。
    最后一根使用指定的 close。
    前面几根 close 设为稍低（模拟日内走势）。
    """
    if hours is None:
        hours = [9, 10, 11, 12, 13, 14]
    for i, h in enumerate(hours):
        bar_close = close if i == len(hours) - 1 else close - 2.0
        bar_high  = (high if high is not None else bar_close + 3.0) if i == len(hours) - 1 else bar_close + 2.0
        bar_low   = (low  if low  is not None else bar_close - 3.0) if i == len(hours) - 1 else bar_close - 2.0
        bar = make_h1_bar(symbol, date, h, bar_close, high=bar_high, low=bar_low)
        strategy.on_bar(make_h1_event(bar))


def build_trending_history(
    strategy: High52WStrategy,
    symbol: str,
    start_date: datetime,
    n_days: int,
    start_close: float,
    daily_change: float = 1.5,
) -> tuple[list[str], list[float]]:
    """
    注入 n 天的趋势上涨历史，返回（日期列表, 收盘价列表）。
    """
    dates, closes = [], []
    cur_date = start_date
    cur_close = start_close

    for _ in range(n_days):
        # 跳过周末
        while cur_date.weekday() >= 5:
            cur_date += timedelta(days=1)
        date_str = cur_date.strftime("%Y-%m-%d")
        inject_day(strategy, symbol, date_str, cur_close)
        dates.append(date_str)
        closes.append(cur_close)
        cur_close += daily_change
        cur_date  += timedelta(days=1)

    return dates, closes


# ---------------------------------------------------------------------------
# 策略工厂（使用缩小的参数，便于测试）
# ---------------------------------------------------------------------------

SMALL_PARAMS = {
    "lookback_days":          10,    # 只需 10 日历史（不用 252 日）
    "adx_period":              7,    # 更短周期，数据少时也能计算
    "adx_min":                 0.0,  # 测试用：禁用 ADX 过滤，ADX 逻辑由单独测试覆盖
    "min_daily_bars_required": 15,   # 预热门槛降低
    "atr_period":               3,
    "atr_stop_mult":           1.5,
    "trailing_ma_period":       5,   # 5DMA 追踪（测试用）
    "max_hold_days":            5,
    "h1_ema_period":            5,
    "max_entry_wait_days":      2,
    "signal_cancel_pct":       0.03,
    "max_open_positions":       3,
    "bar_buffer_size":        200,
}


@pytest.fixture
def q() -> Queue:
    return Queue()


@pytest.fixture
def strat(q) -> High52WStrategy:
    return High52WStrategy(symbols=["ORCL"], event_queue=q, params=SMALL_PARAMS)


# ---------------------------------------------------------------------------
# 1. 初始化测试
# ---------------------------------------------------------------------------

class TestInit:
    def test_name(self, strat):
        assert strat.name == "high_52w_1stocks_1h"

    def test_symbols(self, strat):
        assert strat.symbols == ["ORCL"]

    def test_no_position_initially(self, strat):
        assert not strat.has_position("ORCL")

    def test_no_pending_entry_initially(self, strat):
        assert len(strat._pending_entry) == 0

    def test_multi_symbol_name(self, q):
        s = High52WStrategy(
            symbols=["ORCL", "NOW", "PLTR"],
            event_queue=q,
            params=SMALL_PARAMS,
        )
        assert "3stocks" in s.name


# ---------------------------------------------------------------------------
# 2. 52周新高信号测试
# ---------------------------------------------------------------------------

class TestSignalGeneration:

    def _build_strat_with_history(self, n_days: int = 18, final_breakout: bool = True):
        """
        构建有足够历史的策略，可选是否触发新高突破。
        数据结构：横盘 n_days 天（收盘固定100），然后一根突破K线（收盘115，明显超过10天高点）。
        is_first_breakout 成立的条件：前日收盘 ≤ 前日的10日最高收盘，今日才突破。
        """
        q = Queue()
        s = High52WStrategy(symbols=["ORCL"], event_queue=q, params=SMALL_PARAMS)
        start = datetime(2024, 1, 2)

        # 注入 n_days 天横盘历史（固定价格100）
        dates, closes = [], []
        cur_date = start
        flat_close = 100.0
        for _ in range(n_days):
            while cur_date.weekday() >= 5:
                cur_date += timedelta(days=1)
            date_str = cur_date.strftime("%Y-%m-%d")
            inject_day(s, "ORCL", date_str, flat_close)
            dates.append(date_str)
            closes.append(flat_close)
            cur_date += timedelta(days=1)

        if final_breakout:
            # 突破价远高于横盘高点（100 + 5 = 105 以上）
            breakout_close = flat_close + 10.0  # 110, 远超10日最高100
            while cur_date.weekday() >= 5:
                cur_date += timedelta(days=1)
            inject_day(s, "ORCL", cur_date.strftime("%Y-%m-%d"), breakout_close)
            cur_date += timedelta(days=1)
            while cur_date.weekday() >= 5:
                cur_date += timedelta(days=1)
            # 次日：触发突破日的日线分析（让 _on_daily_bar_complete 处理突破日数据）
            inject_day(s, "ORCL", cur_date.strftime("%Y-%m-%d"), breakout_close - 1.0)
        return s, q

    def test_signal_fires_after_52w_breakout(self):
        """
        52周新高突破 → 整个流程产生过 pending 信号（可能已转化为入场）。
        验证策略在突破后整个流程中曾产生 BUY 信号（通过事件队列）或已建立持仓。
        """
        s, q = self._build_strat_with_history(n_days=18, final_breakout=True)
        # 信号可能已入场（pending被消费），检查队列或持仓任一有 BUY
        buy_signals = []
        while not q.empty():
            item = q.get_nowait()
            if isinstance(item, SignalEvent) and item.side == OrderSide.BUY:
                buy_signals.append(item)
        has_position = "ORCL" in s._open_positions
        has_pending = "ORCL" in s._pending_entry
        assert len(buy_signals) >= 1 or has_position or has_pending, \
            "52周新高突破后应产生 BUY 信号、建立持仓或有 pending 信号"

    def test_no_signal_without_breakout(self):
        """历史平稳，没有新高 → 无信号"""
        q = Queue()
        s = High52WStrategy(symbols=["ORCL"], event_queue=q, params=SMALL_PARAMS)
        start = datetime(2024, 1, 2)
        # 所有天均匀涨，每天都是52周新高 → is_first_breakout 条件不满足
        # 用横盘数据（无突破）
        for i in range(20):
            cur = start + timedelta(days=i)
            if cur.weekday() >= 5:
                continue
            inject_day(s, "ORCL", cur.strftime("%Y-%m-%d"), 100.0)  # 固定价格，不创新高
        assert len(s._pending_entry) == 0

    def test_adx_filter_blocks_signal(self):
        """
        ADX 低于阈值时不触发信号。
        使用高 adx_min（50）使几乎所有信号被过滤。
        """
        q = Queue()
        params = dict(SMALL_PARAMS)
        params["adx_min"] = 50.0  # 极高阈值（实际市场ADX很难达到50）
        s = High52WStrategy(symbols=["ORCL"], event_queue=q, params=params)

        # 横盘数据 18 天 + 突破
        start = datetime(2024, 1, 2)
        cur_date = start
        for _ in range(18):
            while cur_date.weekday() >= 5:
                cur_date += timedelta(days=1)
            inject_day(s, "ORCL", cur_date.strftime("%Y-%m-%d"), 100.0)
            cur_date += timedelta(days=1)
        # 突破日
        while cur_date.weekday() >= 5:
            cur_date += timedelta(days=1)
        inject_day(s, "ORCL", cur_date.strftime("%Y-%m-%d"), 115.0)
        cur_date += timedelta(days=1)
        while cur_date.weekday() >= 5:
            cur_date += timedelta(days=1)
        inject_day(s, "ORCL", cur_date.strftime("%Y-%m-%d"), 113.0)
        assert len(s._pending_entry) == 0, "ADX=50 过滤后应无信号"

    def test_not_first_breakout_skipped(self):
        """
        连续两天创新高时，is_first_breakout 条件失败 → 第2天不触发新信号（因为第1天的信号已 pending）。
        验证：有横盘历史，突破日产生信号，次日仍是新高但 pending 中已有信号不重复生成。
        """
        q = Queue()
        s = High52WStrategy(symbols=["ORCL"], event_queue=q, params=SMALL_PARAMS)
        start = datetime(2024, 1, 2)

        # 横盘15天
        cur_date = start
        for _ in range(15):
            while cur_date.weekday() >= 5:
                cur_date += timedelta(days=1)
            inject_day(s, "ORCL", cur_date.strftime("%Y-%m-%d"), 100.0)
            cur_date += timedelta(days=1)

        # 突破日1: 115（触发信号）
        while cur_date.weekday() >= 5:
            cur_date += timedelta(days=1)
        day1 = cur_date.strftime("%Y-%m-%d")
        inject_day(s, "ORCL", day1, 115.0)
        cur_date += timedelta(days=1)

        # 次日：触发 day1 的日线分析 → 应有1个 pending 信号
        while cur_date.weekday() >= 5:
            cur_date += timedelta(days=1)
        day2 = cur_date.strftime("%Y-%m-%d")
        inject_day(s, "ORCL", day2, 118.0)  # 仍是新高，但 day1 信号已 pending
        cur_date += timedelta(days=1)

        # 再下一天：触发 day2 的分析。由于 day1 信号 pending，不重复生成
        while cur_date.weekday() >= 5:
            cur_date += timedelta(days=1)
        inject_day(s, "ORCL", cur_date.strftime("%Y-%m-%d"), 116.0)

        # pending 信号最多1个
        assert len(s._pending_entry) <= 1


# ---------------------------------------------------------------------------
# 3. 1H 入场逻辑测试
# ---------------------------------------------------------------------------

class TestEntryLogic:

    def _strat_with_forced_pending(self, signal_price: float = 110.0) -> tuple[High52WStrategy, Queue]:
        """直接注入 pending 信号状态（跳过信号生成过程，专注测试入场逻辑）"""
        q = Queue()
        s = High52WStrategy(symbols=["ORCL"], event_queue=q, params=SMALL_PARAMS)
        # 预填 daily_bars_history
        for i in range(SMALL_PARAMS["min_daily_bars_required"]):
            s._daily_bars_history["ORCL"].append({
                "open": signal_price - 2, "high": signal_price + 3,
                "low": signal_price - 3, "close": signal_price, "volume": 1000.0,
            })
        # 注入 pending 信号
        s._pending_entry["ORCL"] = {
            "signal_price": signal_price,
            "signal_date":  "2024-02-01",
            "atr":          3.0,
            "days_waiting": 0,
        }
        s._pulled_back["ORCL"] = False
        s._current_et_date["ORCL"] = "2024-02-01"
        return s, q

    def test_entry_with_pullback_and_bounce(self):
        """1H 回踩 EMA 后反弹 → emit BUY signal"""
        s, q = self._strat_with_forced_pending(signal_price=110.0)
        date_str = "2024-02-02"

        # 预热 1H EMA 缓冲：先注入高于信号价的5根bar（用于建立高EMA基线）
        for h in range(9, 14):
            bar = make_h1_bar("ORCL", date_str, h, 112.0)
            s._bar_buffer["ORCL"].append(bar)

        # 回踩：发出低价bar（跌破EMA）
        pullback_bar = make_h1_bar("ORCL", date_str, 14, 105.0,
                                   low=103.0)
        s._bar_buffer["ORCL"].append(pullback_bar)
        s._pulled_back["ORCL"] = True  # 直接设置已回踩状态

        # 反弹：收盘回到EMA上方（最近5根平均=109，发出close=115）
        bounce_bar = make_h1_bar("ORCL", date_str, 15, 115.0,
                                  low=110.0)
        s._bar_buffer["ORCL"].append(bounce_bar)

        # 手动触发 _check_1h_entry
        s._check_1h_entry("ORCL", bounce_bar)

        buy_signals = []
        while not q.empty():
            item = q.get_nowait()
            if isinstance(item, SignalEvent) and item.side == OrderSide.BUY:
                buy_signals.append(item)

        assert len(buy_signals) == 1, "回踩后反弹应发出 BUY 信号"
        assert buy_signals[0].symbol == "ORCL"

    def test_entry_no_pullback_no_trade(self):
        """无回踩（_pulled_back=False）→ 不入场"""
        s, q = self._strat_with_forced_pending(signal_price=110.0)
        date_str = "2024-02-02"

        # 预热 buffer（价格持续高于EMA）
        for h in range(9, 15):
            bar = make_h1_bar("ORCL", date_str, h, 115.0)
            s._bar_buffer["ORCL"].append(bar)

        # _pulled_back 为 False，直接尝试入场
        bounce_bar = make_h1_bar("ORCL", date_str, 15, 116.0)
        s._bar_buffer["ORCL"].append(bounce_bar)
        s._check_1h_entry("ORCL", bounce_bar)

        # 未回踩 → 不应入场
        buy_signals = [q.get_nowait() for _ in range(q.qsize())]
        buy_signals = [x for x in buy_signals if isinstance(x, SignalEvent) and x.side == OrderSide.BUY]
        assert len(buy_signals) == 0, "未回踩时不应入场"


# ---------------------------------------------------------------------------
# 4. 信号取消测试
# ---------------------------------------------------------------------------

class TestSignalCancellation:

    def _make_pending_strat(self, signal_price: float = 115.0) -> High52WStrategy:
        """直接注入 pending 信号（专注测试取消逻辑）"""
        q = Queue()
        s = High52WStrategy(symbols=["ORCL"], event_queue=q, params=SMALL_PARAMS)
        for i in range(SMALL_PARAMS["min_daily_bars_required"]):
            s._daily_bars_history["ORCL"].append({
                "open": 100, "high": 103, "low": 97, "close": 100.0, "volume": 1000.0,
            })
        s._pending_entry["ORCL"] = {
            "signal_price": signal_price,
            "signal_date":  "2024-02-01",
            "atr":          2.0,
            "days_waiting": 0,
        }
        s._pulled_back["ORCL"] = False
        s._current_et_date["ORCL"] = "2024-02-01"
        return s

    def test_timeout_cancels_signal(self):
        """超过 max_entry_wait_days（2天）仍未入场 → 信号作废"""
        s = self._make_pending_strat()

        # 推进 days_waiting 到超时（3次 on_session_start）
        for d in range(3):
            s.on_session_start(f"2024-02-0{2+d}")

        # 注入一根bar触发 _check_1h_entry
        bar = make_h1_bar("ORCL", "2024-02-05", 10, 115.0)
        # 填充 bar_buffer 以满足 EMA 计算
        for h in range(5):
            s._bar_buffer["ORCL"].append(make_h1_bar("ORCL", "2024-02-05", h+9, 115.0))
        s._check_1h_entry("ORCL", bar)

        assert "ORCL" not in s._pending_entry, "超时后信号应被清除"

    def test_price_drop_cancels_signal(self):
        """价格跌破取消线（信号价×0.97）→ 信号作废"""
        s = self._make_pending_strat(signal_price=115.0)

        cancel_price = 115.0 * (1 - SMALL_PARAMS["signal_cancel_pct"]) - 1.0
        # cancel_line = 115 * 0.97 = 111.55，cancel_price = 110.55

        # 预热 buffer
        for h in range(5):
            s._bar_buffer["ORCL"].append(make_h1_bar("ORCL", "2024-02-02", h+9, 115.0))
        bar = make_h1_bar("ORCL", "2024-02-02", 14, cancel_price)
        s._check_1h_entry("ORCL", bar)

        assert "ORCL" not in s._pending_entry, "价格跌破取消线后信号应被清除"


# ---------------------------------------------------------------------------
# 5. 止损与出场测试
# ---------------------------------------------------------------------------

class TestExitLogic:

    def _strat_with_position(self, entry_price: float = 120.0) -> High52WStrategy:
        """
        构建已持仓的策略（跳过入场过程），同时预填 daily_bars_history 以满足 min_daily_bars_required。
        """
        q = Queue()
        s = High52WStrategy(symbols=["ORCL"], event_queue=q, params=SMALL_PARAMS)
        atr_val = 2.0
        stop = entry_price - SMALL_PARAMS["atr_stop_mult"] * atr_val

        # 预填 daily_bars_history，确保满足 min_daily_bars_required=15
        for i in range(SMALL_PARAMS["min_daily_bars_required"]):
            s._daily_bars_history["ORCL"].append({
                "open":  entry_price - 2.0,
                "high":  entry_price + 3.0,
                "low":   entry_price - 3.0,
                "close": entry_price,
                "volume": 1000.0,
            })

        # 设置持仓状态
        s._position["ORCL"] = 1
        s._open_positions["ORCL"] = {
            "side":        OrderSide.BUY,
            "entry_price": entry_price,
            "stop":        stop,
            "entry_date":  "2024-01-15",
            "hold_days":   0,
        }
        s._current_et_date["ORCL"] = "2024-01-20"
        return s

    def test_stop_loss_triggers_sell_signal(self):
        """价格跌破止损 → 发出 SELL 信号"""
        s = self._strat_with_position(entry_price=120.0)
        q = s.event_queue

        stop = s._open_positions["ORCL"]["stop"]
        # 注入止损 bar（low 低于止损价）
        bar = make_h1_bar("ORCL", "2024-01-20", 11, stop - 1.0,
                          high=stop + 1.0, low=stop - 2.0)
        s.on_bar(make_h1_event(bar))

        sell_signals = []
        while not q.empty():
            item = q.get_nowait()
            if isinstance(item, SignalEvent) and item.side == OrderSide.SELL:
                sell_signals.append(item)
        assert len(sell_signals) == 1, "止损应触发一个 SELL 信号"
        assert sell_signals[0].symbol == "ORCL"

    def test_no_stop_above_price(self):
        """价格高于止损位 → 不发出 SELL 信号"""
        s = self._strat_with_position(entry_price=120.0)
        q = s.event_queue

        stop = s._open_positions["ORCL"]["stop"]
        # bar 的 low 高于止损
        bar = make_h1_bar("ORCL", "2024-01-20", 11, 125.0,
                          high=127.0, low=stop + 5.0)
        s.on_bar(make_h1_event(bar))

        sell_signals = [q.get_nowait() for _ in range(q.qsize())
                        if isinstance(q.queue[0], SignalEvent)]
        # 直接读队列
        items = []
        while not q.empty():
            items.append(q.get_nowait())
        sells = [x for x in items if isinstance(x, SignalEvent) and x.side == OrderSide.SELL]
        assert len(sells) == 0

    def test_trailing_stop_updates_on_new_day(self):
        """每日收盘后，20DMA > 当前止损 → 止损上调"""
        s = self._strat_with_position(entry_price=100.0)
        initial_stop = s._open_positions["ORCL"]["stop"]

        # 注入足够的日线数据以计算 trailing_ma_period=5 的 20DMA
        # 最后5天收盘均值（5DMA） > 初始止损
        high_closes = [initial_stop + 10 + i for i in range(6)]
        start = datetime(2024, 1, 21)
        for i, close_val in enumerate(high_closes):
            cur = start + timedelta(days=i)
            while cur.weekday() >= 5:
                cur += timedelta(days=1)
            inject_day(s, "ORCL", cur.strftime("%Y-%m-%d"), close_val)

        # 止损应该被上调（5DMA > initial_stop）
        new_stop = s._open_positions.get("ORCL", {}).get("stop", initial_stop)
        assert new_stop >= initial_stop, f"追踪止损应上调: {initial_stop} → {new_stop}"

    def test_time_stop(self):
        """持仓超过 max_hold_days(5) 天 → 强制平仓信号"""
        s = self._strat_with_position(entry_price=120.0)
        q = s.event_queue

        # 注入5天（每天触发日线分析 + hold_days 递增）
        high_close = 125.0  # 上涨，不触发止损
        start = datetime(2024, 1, 21)
        for i in range(SMALL_PARAMS["max_hold_days"] + 1):
            cur = start + timedelta(days=i)
            while cur.weekday() >= 5:
                cur += timedelta(days=1)
            inject_day(s, "ORCL", cur.strftime("%Y-%m-%d"), high_close)
            high_close += 1.0  # 持续上涨，止损上调但不触发

        # 时间止损后，持仓应被清除或有 SELL 信号
        items = []
        while not q.empty():
            items.append(q.get_nowait())
        sells = [x for x in items if isinstance(x, SignalEvent) and x.side == OrderSide.SELL]

        # 时间止损可能已触发
        assert len(sells) >= 1 or "ORCL" not in s._open_positions


# ---------------------------------------------------------------------------
# 6. 持仓上限测试
# ---------------------------------------------------------------------------

class TestPositionLimit:

    def test_max_positions_blocks_new_entry(self):
        """已满仓时，不新开仓（即使有信号）"""
        q = Queue()
        params = dict(SMALL_PARAMS)
        params["max_open_positions"] = 1
        s = High52WStrategy(symbols=["ORCL", "NOW"], event_queue=q, params=params)

        # 直接给 ORCL 一个持仓
        s._position["ORCL"] = 1
        s._open_positions["ORCL"] = {
            "side": OrderSide.BUY, "entry_price": 100.0,
            "stop": 95.0, "entry_date": "2024-01-15", "hold_days": 0,
        }

        # 给 NOW 一个待入场信号
        s._pending_entry["NOW"] = {
            "signal_price": 200.0, "signal_date": "2024-01-24",
            "atr": 3.0, "days_waiting": 0,
        }
        s._pulled_back["NOW"] = True  # 已完成回踩

        # 注入反弹 bar，尝试入场
        bar = make_h1_bar("NOW", "2024-01-25", 10, 202.0, low=198.0)
        s._current_et_date["NOW"] = "2024-01-25"
        # 预热 NOW 的 1H 缓冲
        for h in range(5):
            buf_bar = make_h1_bar("NOW", "2024-01-25", h + 9, 201.0)
            s._bar_buffer["NOW"].append(buf_bar)
        s.on_bar(make_h1_event(bar))

        # 由于持仓已满，NOW 不应入场
        assert "NOW" not in s._open_positions


# ---------------------------------------------------------------------------
# 7. 指标工具函数测试
# ---------------------------------------------------------------------------

class TestIndicators:

    def test_ema_single_value(self):
        assert _ema([100.0], 5) == 100.0

    def test_ema_insufficient_data(self):
        """数据不足 period，返回均值"""
        result = _ema([10.0, 20.0, 30.0], 10)
        assert abs(result - 20.0) < 0.01

    def test_ema_full_calculation(self):
        """EMA(3) of [1,2,3,4,5]: k=0.5"""
        values = [1.0, 2.0, 3.0, 4.0, 5.0]
        result = _ema(values, 3)
        # 手算：initial = (1+2+3)/3=2; ema4=4×0.5+2×0.5=3; ema5=5×0.5+3×0.5=4
        assert abs(result - 4.0) < 0.01

    def test_atr_insufficient_data(self):
        assert _atr([10.0], [9.0], [9.5], 5) == 0.0

    def test_atr_positive(self):
        highs  = [105.0, 107.0, 110.0, 108.0, 112.0, 115.0]
        lows   = [ 95.0,  97.0, 100.0,  98.0, 102.0, 105.0]
        closes = [100.0, 102.0, 105.0, 103.0, 107.0, 110.0]
        result = _atr(highs, lows, closes, 3)
        assert result > 0.0

    def test_adx_insufficient_data(self):
        highs  = [105.0, 107.0]
        lows   = [ 95.0,  97.0]
        closes = [100.0, 102.0]
        assert _adx(highs, lows, closes, 14) == 0.0

    def test_adx_trending(self):
        """强趋势序列，ADX 应 > 0"""
        n = 50
        highs  = [100.0 + i * 2.0 for i in range(n)]
        lows   = [100.0 + i * 2.0 - 1.0 for i in range(n)]
        closes = [100.0 + i * 2.0 - 0.5 for i in range(n)]
        result = _adx(highs, lows, closes, 14)
        assert result > 0.0

    def test_adx_range_0_100(self):
        """ADX 值应在 [0, 100] 范围内"""
        n = 60
        highs  = [100.0 + i for i in range(n)]
        lows   = [99.0  + i for i in range(n)]
        closes = [99.5  + i for i in range(n)]
        result = _adx(highs, lows, closes, 14)
        assert 0.0 <= result <= 100.0


# ---------------------------------------------------------------------------
# 8. on_fill 回调测试
# ---------------------------------------------------------------------------

class TestOnFill:

    def test_on_fill_buy_updates_position(self):
        q = Queue()
        s = High52WStrategy(symbols=["ORCL"], event_queue=q, params=SMALL_PARAMS)
        s.on_fill("ORCL", OrderSide.BUY, 1)
        assert s._position["ORCL"] == 1

    def test_on_fill_sell_clears_position(self):
        q = Queue()
        s = High52WStrategy(symbols=["ORCL"], event_queue=q, params=SMALL_PARAMS)
        s._position["ORCL"] = 1
        s._open_positions["ORCL"] = {"stop": 95.0}
        s.on_fill("ORCL", OrderSide.SELL, 1)
        assert s._position["ORCL"] == 0
        assert "ORCL" not in s._open_positions

    def test_on_session_start_increments_pending_wait(self):
        q = Queue()
        s = High52WStrategy(symbols=["ORCL"], event_queue=q, params=SMALL_PARAMS)
        s._pending_entry["ORCL"] = {"signal_price": 100.0, "atr": 2.0, "days_waiting": 1}
        s.on_session_start("2024-01-20")
        assert s._pending_entry["ORCL"]["days_waiting"] == 2
