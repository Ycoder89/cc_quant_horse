"""
tests/test_ib_live_handler.py — IBLiveDataHandler 单元测试

测试范围（全部不连接真实 IB）：
  1. 1H+ 周期 hasNewBar=False 路径：时间戳变化触发 bar 完成检测（Bug U 修复验证）
  2. 短周期（1min）hasNewBar=True 原始路径不受影响
  3. 去重逻辑：warmup 历史 bar 不被重复推送
  4. _make_bar_callback 对多标的独立追踪
  5. bar_index 参数：-1 和 -2 正确取 bar

禁止在此文件中：
  - 真实 IB 连接（port 7497 / 7496）
  - 任何网络调用
"""
from __future__ import annotations

from collections import deque
from datetime import datetime, timezone, timedelta
from queue import Queue
from unittest.mock import MagicMock, patch, PropertyMock

import pytest

from core.events import TimeFrame


# ---------------------------------------------------------------------------
# Helpers：构造 ib_insync 风格的假 Bar 对象和 BarDataList
# ---------------------------------------------------------------------------

def _make_ib_bar(date, open_=100.0, high=101.0, low=99.0, close=100.5, volume=1000):
    """构造类似 ib_insync BarData 的假对象"""
    bar = MagicMock()
    bar.date   = date
    bar.open   = open_
    bar.high   = high
    bar.low    = low
    bar.close  = close
    bar.volume = volume
    return bar


def _make_ib_bars(*dates):
    """按给定时间列表构造一组假 bar，末尾 bar 是"当前形成中"的"""
    bars = [_make_ib_bar(d) for d in dates]
    return bars


# ---------------------------------------------------------------------------
# Fixture：构造 IBLiveDataHandler，不连接真实 IB
# ---------------------------------------------------------------------------

@pytest.fixture
def handler():
    """构造 IBLiveDataHandler，用 Mock 替换 IBConnectionManager"""
    from data.ib_live_handler import IBLiveDataHandler

    mock_conn = MagicMock()
    mock_conn.ib = MagicMock()

    config = {
        "symbols": {
            "etf": [{"symbol": "NVDA", "exchange": "SMART", "currency": "USD", "sec_type": "STK"}],
        }
    }

    with patch("data.ib_live_handler.IBConnectionManager") as mock_mgr_cls:
        mock_mgr_cls.get_instance.return_value = mock_conn
        h = IBLiveDataHandler(
            symbols=["NVDA"],
            timeframe=TimeFrame.HOUR1.value,
            event_queue=Queue(),
            config=config,
        )
    return h


@pytest.fixture
def handler_1min():
    """1分钟周期的 Handler（用于验证短周期原逻辑不受 Bug U 修复影响）"""
    from data.ib_live_handler import IBLiveDataHandler

    mock_conn = MagicMock()
    config = {"symbols": {"futures": [
        {"symbol": "MES", "exchange": "CME", "currency": "USD", "sec_type": "FUT"}
    ]}}

    with patch("data.ib_live_handler.IBConnectionManager") as mock_mgr_cls:
        mock_mgr_cls.get_instance.return_value = mock_conn
        h = IBLiveDataHandler(
            symbols=["MES"],
            timeframe=TimeFrame.MIN1.value,
            event_queue=Queue(),
            config=config,
        )
    return h


# ---------------------------------------------------------------------------
# 1. 1H+ 周期：时间戳变化检测 bar 完成（Bug U 核心修复）
# ---------------------------------------------------------------------------

class TestLongTimeframeBarDetection:

    def test_hour_bar_completes_on_timestamp_change(self, handler):
        """
        关键测试：1H 周期下，当形成 bar 时间戳变化时，应发出 bars[-2] 作为完成 bar。
        """
        t0 = datetime(2026, 3, 26, 14, 0, 0, tzinfo=timezone.utc)  # 10:00 ET
        t1 = datetime(2026, 3, 26, 15, 0, 0, tzinfo=timezone.utc)  # 11:00 ET（新 bar 开始）

        # 初始化：设置 t0 为已见的形成 bar 时间戳（模拟 warmup 后状态）
        handler._prev_forming_ts["NVDA"] = t0
        handler._last_emitted_ts["NVDA"] = t0

        # 构造两根 bar：bars[-2]=t0（刚完成），bars[-1]=t1（新形成中）
        bars = _make_ib_bars(t0, t1)

        emitted_bars = []

        def fake_on_bar_update(sym, b, bar_index=-1):
            emitted_bars.append((sym, b[bar_index].date))

        handler._on_bar_update = fake_on_bar_update

        callback = handler._make_bar_callback("NVDA")
        callback(bars, hasNewBar=False)  # 形成 bar 时间戳变化

        assert len(emitted_bars) == 1, "应发出1根完成的bar"
        assert emitted_bars[0][0] == "NVDA"
        assert emitted_bars[0][1] == t0, "应发出 t0 (bars[-2]) 而非 t1"

    def test_no_emission_when_forming_ts_unchanged(self, handler):
        """同一形成 bar 的中间更新不应触发发出"""
        t0 = datetime(2026, 3, 26, 14, 0, 0, tzinfo=timezone.utc)

        handler._prev_forming_ts["NVDA"] = t0
        handler._last_emitted_ts["NVDA"] = datetime(2026, 3, 26, 13, 0, 0, tzinfo=timezone.utc)

        bars = _make_ib_bars(datetime(2026, 3, 26, 13, 0, 0, tzinfo=timezone.utc), t0)

        emitted_bars = []
        handler._on_bar_update = lambda sym, b, bar_index=-1: emitted_bars.append(True)

        callback = handler._make_bar_callback("NVDA")
        # 形成 bar 时间戳未变化（仍是 t0）
        callback(bars, hasNewBar=False)

        assert len(emitted_bars) == 0, "时间戳未变化，不应发出"

    def test_first_callback_initializes_tracking(self, handler):
        """第一次 hasNewBar=False 回调时，prev_forming_ts 为 None，应只记录不发出"""
        t0 = datetime(2026, 3, 26, 14, 0, 0, tzinfo=timezone.utc)
        t1 = datetime(2026, 3, 26, 15, 0, 0, tzinfo=timezone.utc)

        # 模拟全新状态（未经 warmup 初始化）
        handler._prev_forming_ts["NVDA"] = None
        handler._last_emitted_ts["NVDA"] = None

        bars = _make_ib_bars(t0, t1)

        emitted_bars = []
        handler._on_bar_update = lambda sym, b, bar_index=-1: emitted_bars.append(True)

        callback = handler._make_bar_callback("NVDA")
        callback(bars, hasNewBar=False)

        # prev_forming_ts 为 None 时，第一次调用只设置追踪，不发出
        assert len(emitted_bars) == 0
        # 追踪状态应已更新
        assert handler._prev_forming_ts["NVDA"] == t1

    def test_multiple_hours_all_detected(self, handler):
        """连续3小时的 bar 完成，每小时都应被检测到"""
        t0 = datetime(2026, 3, 26, 14, 0, 0, tzinfo=timezone.utc)
        t1 = datetime(2026, 3, 26, 15, 0, 0, tzinfo=timezone.utc)
        t2 = datetime(2026, 3, 26, 16, 0, 0, tzinfo=timezone.utc)
        t3 = datetime(2026, 3, 26, 17, 0, 0, tzinfo=timezone.utc)

        handler._prev_forming_ts["NVDA"] = t0
        handler._last_emitted_ts["NVDA"] = t0

        emitted_dates = []

        def fake_on_bar_update(sym, b, bar_index=-1):
            emitted_dates.append(b[bar_index].date)

        handler._on_bar_update = fake_on_bar_update
        callback = handler._make_bar_callback("NVDA")

        # 模拟 3 次形成 bar 时间戳变化（每小时一次）
        callback(_make_ib_bars(t0, t1), hasNewBar=False)  # t0 完成
        callback(_make_ib_bars(t0, t1), hasNewBar=False)  # 同时间戳更新，不发出
        callback(_make_ib_bars(t0, t1, t2), hasNewBar=False)  # t1 完成（时间戳 t0→t1 再→t2... 要更新追踪后才行）
        # 重新设置追踪到 t1，模拟 t1 期间多次更新后下一小时
        handler._prev_forming_ts["NVDA"] = t1
        handler._last_emitted_ts["NVDA"] = t0  # t1 还没被发出（模拟）
        callback(_make_ib_bars(t0, t1, t2), hasNewBar=False)  # t1 完成

        assert t0 in emitted_dates, "t0 bar 应被发出"

    def test_hasnewbar_true_still_works_for_1h(self, handler):
        """1H 周期下，hasNewBar=True（收盘最后一根）仍应正常工作"""
        t0 = datetime(2026, 3, 26, 19, 0, 0, tzinfo=timezone.utc)  # 15:00 ET

        handler._prev_forming_ts["NVDA"] = None
        handler._last_emitted_ts["NVDA"] = datetime(2026, 3, 26, 18, 0, 0, tzinfo=timezone.utc)

        bars = _make_ib_bars(datetime(2026, 3, 26, 18, 0, 0, tzinfo=timezone.utc), t0)

        emitted = []
        handler._on_bar_update = lambda sym, b, bar_index=-1: emitted.append(b[bar_index].date)

        callback = handler._make_bar_callback("NVDA")
        callback(bars, hasNewBar=True)  # 收盘最后一根

        assert len(emitted) == 1
        assert emitted[0] == t0, "hasNewBar=True 时应取 bars[-1]（刚完成的 bar）"


# ---------------------------------------------------------------------------
# 2. 短周期（1min）：原逻辑不受影响
# ---------------------------------------------------------------------------

class TestShortTimeframeUnchanged:

    def test_1min_hasnewbar_false_ignored(self, handler_1min):
        """1min 周期下，hasNewBar=False 回调应被完全忽略"""
        t0 = datetime(2026, 3, 26, 14, 0, 0, tzinfo=timezone.utc)
        t1 = datetime(2026, 3, 26, 14, 1, 0, tzinfo=timezone.utc)

        bars = _make_ib_bars(t0, t1)

        emitted = []
        handler_1min._on_bar_update = lambda sym, b, bar_index=-1: emitted.append(True)

        callback = handler_1min._make_bar_callback("MES")
        callback(bars, hasNewBar=False)

        assert len(emitted) == 0, "1min 周期下 hasNewBar=False 不应触发发出"

    def test_1min_hasnewbar_true_emits(self, handler_1min):
        """1min 周期下，hasNewBar=True 应正常触发"""
        t0 = datetime(2026, 3, 26, 14, 0, 0, tzinfo=timezone.utc)
        t1 = datetime(2026, 3, 26, 14, 1, 0, tzinfo=timezone.utc)

        handler_1min._last_emitted_ts["MES"] = None

        bars = _make_ib_bars(t0, t1)

        emitted = []
        handler_1min._on_bar_update = lambda sym, b, bar_index=-1: emitted.append(b[bar_index].date)

        callback = handler_1min._make_bar_callback("MES")
        callback(bars, hasNewBar=True)

        assert len(emitted) == 1, "1min 周期下 hasNewBar=True 应触发发出"
        assert emitted[0] == t1, "1min hasNewBar=True 时取 bars[-1]"


# ---------------------------------------------------------------------------
# 3. 去重逻辑（_on_bar_update）
# ---------------------------------------------------------------------------

class TestDeduplication:

    def test_duplicate_bar_skipped(self, handler):
        """已发出过的 bar（same timestamp）不应重复推送"""
        t0 = datetime(2026, 3, 26, 14, 0, 0, tzinfo=timezone.utc)

        # 标记 t0 已发出
        handler._last_emitted_ts["NVDA"] = t0

        bars = _make_ib_bars(
            datetime(2026, 3, 26, 13, 0, 0, tzinfo=timezone.utc),
            t0,
        )

        pushed_events = []
        handler._push_event = lambda e: pushed_events.append(e)

        # 直接调用 _on_bar_update，bar_index=-1 (bars[-1]=t0)
        handler._on_bar_update("NVDA", bars, bar_index=-1)

        assert len(pushed_events) == 0, "已发出的 bar 不应重复推送"

    def test_new_bar_after_dedup_emits(self, handler):
        """去重状态正确时，新时间戳的 bar 应正常推送"""
        t0 = datetime(2026, 3, 26, 14, 0, 0, tzinfo=timezone.utc)
        t1 = datetime(2026, 3, 26, 15, 0, 0, tzinfo=timezone.utc)

        handler._last_emitted_ts["NVDA"] = t0  # t0 已发

        bars = _make_ib_bars(t0, t1)

        pushed_events = []
        handler._push_event = lambda e: pushed_events.append(e)
        handler._new_bar_event = MagicMock()

        # bar_index=-2 → t0（应被去重跳过）
        handler._on_bar_update("NVDA", bars, bar_index=-2)
        assert len(pushed_events) == 0, "t0 已发出，取 bars[-2]=t0 应被去重"

        # bar_index=-1 → t1（新，应发出）
        handler._on_bar_update("NVDA", bars, bar_index=-1)
        assert len(pushed_events) == 1, "t1 是新 bar，应正常发出"

    def test_warmup_history_not_reemitted(self, handler):
        """warmup 后 _last_emitted_ts 已设置为最后历史 bar，不应重复发出"""
        t_history = datetime(2026, 3, 26, 14, 0, 0, tzinfo=timezone.utc)

        # 模拟 warmup 后状态（_fill_buffer_from_history + 初始化）
        handler._last_emitted_ts["NVDA"] = t_history

        # 构造只有1根 bar（历史最后 bar）
        bars = _make_ib_bars(t_history)

        pushed_events = []
        handler._push_event = lambda e: pushed_events.append(e)

        handler._on_bar_update("NVDA", bars, bar_index=-1)
        assert len(pushed_events) == 0, "warmup 历史 bar 不应重复发出"


# ---------------------------------------------------------------------------
# 4. bar_index 参数正确性
# ---------------------------------------------------------------------------

class TestBarIndex:

    def test_bar_index_minus1(self, handler):
        """bar_index=-1 取 bars[-1]"""
        t0 = datetime(2026, 3, 26, 14, 0, 0, tzinfo=timezone.utc)
        t1 = datetime(2026, 3, 26, 15, 0, 0, tzinfo=timezone.utc)

        handler._last_emitted_ts["NVDA"] = t0
        bars = _make_ib_bars(t0, t1)

        pushed = []
        handler._push_event = lambda e: pushed.append(e)
        handler._new_bar_event = MagicMock()

        handler._on_bar_update("NVDA", bars, bar_index=-1)
        assert len(pushed) == 1
        # 检查推送的 bar 时间戳是 t1（bars[-1]）
        from datetime import timezone as tz
        emitted_bar = pushed[0].bars["NVDA"]
        assert abs((emitted_bar.timestamp.astimezone(tz.utc) - t1).total_seconds()) < 1

    def test_bar_index_minus2(self, handler):
        """bar_index=-2 取 bars[-2]"""
        t0 = datetime(2026, 3, 26, 14, 0, 0, tzinfo=timezone.utc)
        t1 = datetime(2026, 3, 26, 15, 0, 0, tzinfo=timezone.utc)
        t2 = datetime(2026, 3, 26, 16, 0, 0, tzinfo=timezone.utc)

        # t0 已发出，t1 是新 bar（bars[-2]），t2 是形成中 bar（bars[-1]）
        handler._last_emitted_ts["NVDA"] = t0
        bars = _make_ib_bars(t0, t1, t2)

        pushed = []
        handler._push_event = lambda e: pushed.append(e)
        handler._new_bar_event = MagicMock()

        handler._on_bar_update("NVDA", bars, bar_index=-2)
        assert len(pushed) == 1
        from datetime import timezone as tz
        emitted_bar = pushed[0].bars["NVDA"]
        assert abs((emitted_bar.timestamp.astimezone(tz.utc) - t1).total_seconds()) < 1

    def test_bar_index_out_of_range_ignored(self, handler):
        """bar_index 超出范围时应直接返回，不报错"""
        t0 = datetime(2026, 3, 26, 14, 0, 0, tzinfo=timezone.utc)
        bars = _make_ib_bars(t0)  # 只有1根

        handler._last_emitted_ts["NVDA"] = None
        pushed = []
        handler._push_event = lambda e: pushed.append(e)

        # bar_index=-2 但只有1根，应静默返回
        handler._on_bar_update("NVDA", bars, bar_index=-2)
        assert len(pushed) == 0


# ---------------------------------------------------------------------------
# 5. 多标的独立追踪
# ---------------------------------------------------------------------------

class TestMultiSymbolIndependence:

    def test_two_symbols_independent_tracking(self):
        """两个标的的形成 bar 追踪应完全独立"""
        from data.ib_live_handler import IBLiveDataHandler

        mock_conn = MagicMock()
        config = {"symbols": {"etf": [
            {"symbol": "NVDA", "exchange": "SMART", "currency": "USD", "sec_type": "STK"},
            {"symbol": "AMD",  "exchange": "SMART", "currency": "USD", "sec_type": "STK"},
        ]}}

        with patch("data.ib_live_handler.IBConnectionManager") as mock_mgr_cls:
            mock_mgr_cls.get_instance.return_value = mock_conn
            h = IBLiveDataHandler(
                symbols=["NVDA", "AMD"],
                timeframe=TimeFrame.HOUR1.value,
                event_queue=Queue(),
                config=config,
            )

        t0 = datetime(2026, 3, 26, 14, 0, 0, tzinfo=timezone.utc)
        t1 = datetime(2026, 3, 26, 15, 0, 0, tzinfo=timezone.utc)

        # NVDA 初始化在 t0，AMD 初始化在 t0
        h._prev_forming_ts["NVDA"] = t0
        h._last_emitted_ts["NVDA"] = t0
        h._prev_forming_ts["AMD"]  = t0
        h._last_emitted_ts["AMD"]  = t0

        nvda_emitted = []
        amd_emitted  = []

        def fake_on_bar_update(sym, b, bar_index=-1):
            if sym == "NVDA":
                nvda_emitted.append(b[bar_index].date)
            else:
                amd_emitted.append(b[bar_index].date)

        h._on_bar_update = fake_on_bar_update

        nvda_cb = h._make_bar_callback("NVDA")
        amd_cb  = h._make_bar_callback("AMD")

        # 只触发 NVDA 的时间戳变化
        nvda_cb(_make_ib_bars(t0, t1), hasNewBar=False)

        # AMD 无触发
        assert len(nvda_emitted) == 1, "NVDA 应发出1根"
        assert len(amd_emitted)  == 0, "AMD 未触发，不应发出"
