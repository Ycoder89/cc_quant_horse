"""
tests/test_vwap_optimize.py — VWAP 降风险优化测试（第19-20天）

测试覆盖：
  1. 新参数解析（entry_window_start, vix_filter_threshold, vix_daily_closes）
  2. 时段过滤：entry_window_start 之前的 K 线不产生信号
  3. VIX 过滤：前日 VIX > 阈值时当日不产生新信号
  4. 组合过滤：时段 + VIX 同时生效
  5. 过滤不影响已有持仓的止损/止盈检查
  6. 向下兼容：默认参数（entry_window_start=09:30, threshold=None）行为不变
  7. VIX 数据加载函数的正确性（load_vix_prev_day_closes）
"""
from __future__ import annotations

import sqlite3
import tempfile
from datetime import datetime, time
from queue import Queue

import pytest
import pytz

from strategies.vwap_revert import VWAPRevertStrategy
from core.events import Bar, DataEvent, OrderSide, TimeFrame

ET = pytz.timezone("America/New_York")

# =============================================================================
# 辅助：构造测试用 Bar
# =============================================================================

def make_bar(
    symbol: str,
    et_hour: int,
    et_minute: int,
    close: float,
    high: float | None = None,
    low: float | None = None,
    vwap_ref: float = 5000.0,
    date_str: str = "2025-06-01",
) -> Bar:
    """创建指定 ET 时间的测试 Bar"""
    dt_et = ET.localize(
        datetime.strptime(f"{date_str} {et_hour:02d}:{et_minute:02d}:00", "%Y-%m-%d %H:%M:%S")
    )
    dt_utc = dt_et.astimezone(pytz.utc)
    h = high  if high  is not None else close + 2
    l = low   if low   is not None else close - 2
    return Bar(
        symbol    = symbol,
        timestamp = dt_utc,
        open      = close,
        high      = h,
        low       = l,
        close     = close,
        volume    = 100,
    )


def make_strategy(
    symbol: str = "MES",
    entry_window_start: str = "09:30",
    vix_filter_threshold: float | None = None,
    vix_daily_closes: dict | None = None,
    z_entry: float = 0.5,   # 很低的阈值，确保易触发信号
    max_signals_per_day: int = 5,
    min_bars_required: int = 5,
) -> tuple[VWAPRevertStrategy, Queue]:
    queue = Queue()
    params = {
        "timeframe":            "1min",
        "z_entry":              z_entry,
        "std_lookback":         5,
        "stop_band_mult":       3.0,
        "max_signals_per_day":  max_signals_per_day,
        "min_bars_required":    min_bars_required,
        "entry_window_start":   entry_window_start,
        "vix_filter_threshold": vix_filter_threshold,
        "vix_daily_closes":     vix_daily_closes or {},
    }
    strat = VWAPRevertStrategy(symbols=[symbol], event_queue=queue, params=params)
    return strat, queue


def collect_signals(queue: Queue) -> list:
    """从事件队列中收集所有 SignalEvent"""
    from core.events import SignalEvent
    signals = []
    while not queue.empty():
        ev = queue.get_nowait()
        if isinstance(ev, SignalEvent):
            signals.append(ev)
    return signals


def push_bars_and_collect(
    strat: VWAPRevertStrategy,
    queue: Queue,
    bars: list[Bar],
    symbol: str = "MES",
    date_str: str = "2025-06-01",
) -> list:
    """推送 K 线序列，返回收集到的信号列表"""
    strat.on_session_start(date_str)
    for bar in bars:
        ev = DataEvent(bars={symbol: bar})
        strat.on_bar(ev)
    return collect_signals(queue)


# =============================================================================
# 1. 参数解析
# =============================================================================

class TestParameterParsing:

    def test_default_params_backward_compatible(self):
        """默认参数不改变原有行为：entry_window_start=09:30，无 VIX 过滤"""
        queue = Queue()
        strat = VWAPRevertStrategy(
            symbols     = ["MES"],
            event_queue = queue,
            params      = {"timeframe": "1min"},
        )
        assert strat._entry_window_start == time(9, 30)
        assert strat._vix_filter_threshold is None
        assert strat._vix_daily_closes == {}

    def test_custom_entry_window_parsed(self):
        strat, _ = make_strategy(entry_window_start="10:00")
        assert strat._entry_window_start == time(10, 0)

    def test_custom_entry_window_1030(self):
        strat, _ = make_strategy(entry_window_start="10:30")
        assert strat._entry_window_start == time(10, 30)

    def test_vix_threshold_parsed(self):
        strat, _ = make_strategy(vix_filter_threshold=25.0)
        assert strat._vix_filter_threshold == 25.0

    def test_vix_daily_closes_injected(self):
        vix_data = {"2025-06-01": 18.5, "2025-06-02": 27.3}
        strat, _ = make_strategy(vix_daily_closes=vix_data)
        assert strat._vix_daily_closes["2025-06-01"] == 18.5

    def test_vix_filter_inactive_at_init(self):
        """初始状态 VIX 过滤未激活"""
        strat, _ = make_strategy(vix_filter_threshold=25.0)
        assert strat._vix_filter_active is False


# =============================================================================
# 2. 时段过滤
# =============================================================================

class TestSessionFilter:

    def _make_big_z_bars(self, date_str: str, from_hour: int = 9, from_min: int = 30) -> list[Bar]:
        """
        生成一系列偏离 VWAP 的 K 线，使 Z-score 足够大触发信号。
        前 5 根平稳（预热），之后 close 急跌造成大负 Z-score。
        """
        bars = []
        # 预热 5 根：价格在 5000 附近平稳（不偏离）
        for i in range(5):
            t = from_min + i
            h = from_hour + t // 60
            m = t % 60
            bars.append(make_bar("MES", h, m, 5000.0, date_str=date_str))
        # 之后：价格大幅下跌，形成负 Z-score
        for i in range(5, 10):
            t = from_min + i
            h = from_hour + t // 60
            m = t % 60
            bars.append(make_bar("MES", h, m, 4985.0, low=4983.0, date_str=date_str))
        return bars

    def test_no_signal_before_entry_window(self):
        """10:00 之前的 K 线（09:30-09:59）不产生信号"""
        strat, queue = make_strategy(
            entry_window_start="10:00",
            z_entry=0.3,
            min_bars_required=3,
        )
        # 全部 K 线在 09:30-09:45 区间（entry_window_start 之前）
        bars = self._make_big_z_bars("2025-06-01", from_hour=9, from_min=30)
        signals = push_bars_and_collect(strat, queue, bars, date_str="2025-06-01")
        assert len(signals) == 0, f"预期无信号，但收到 {len(signals)} 个"

    def test_signal_after_entry_window(self):
        """10:00 之后的 K 线可以产生信号"""
        strat, queue = make_strategy(
            entry_window_start="10:00",
            z_entry=0.3,
            min_bars_required=3,
        )
        # K 线从 10:00 开始
        bars = self._make_big_z_bars("2025-06-01", from_hour=10, from_min=0)
        signals = push_bars_and_collect(strat, queue, bars, date_str="2025-06-01")
        assert len(signals) > 0, "预期 10:00 之后有信号，但未收到"

    def test_default_no_session_filter(self):
        """默认 entry_window_start=09:30，09:30 后即可产生信号"""
        strat, queue = make_strategy(
            entry_window_start="09:30",
            z_entry=0.3,
            min_bars_required=3,
        )
        bars = self._make_big_z_bars("2025-06-01", from_hour=9, from_min=35)
        signals = push_bars_and_collect(strat, queue, bars, date_str="2025-06-01")
        assert len(signals) > 0, "默认配置下 09:35 后应可产生信号"


# =============================================================================
# 3. VIX 过滤
# =============================================================================

class TestVIXFilter:

    def _make_signal_bars(self, date_str: str) -> list[Bar]:
        """生成能触发信号的 K 线（10:00-10:30 区间）"""
        bars = []
        for i in range(5):
            bars.append(make_bar("MES", 10, i, 5000.0, date_str=date_str))
        for i in range(5, 10):
            bars.append(make_bar("MES", 10, i, 4985.0, low=4983.0, date_str=date_str))
        return bars

    def test_vix_filter_blocks_entry_on_high_vix_day(self):
        """前日 VIX > 阈值时，当日不产生信号"""
        vix_data = {"2025-06-02": 30.0}  # 前日（06-01）VIX=30 > 25
        strat, queue = make_strategy(
            vix_filter_threshold=25.0,
            vix_daily_closes=vix_data,
            z_entry=0.3,
            min_bars_required=3,
        )
        bars = self._make_signal_bars("2025-06-02")
        signals = push_bars_and_collect(strat, queue, bars, date_str="2025-06-02")
        assert len(signals) == 0, f"VIX={30}>{25}，预期无信号，但收到 {len(signals)} 个"

    def test_vix_filter_allows_entry_on_low_vix_day(self):
        """前日 VIX < 阈值时，正常产生信号"""
        vix_data = {"2025-06-02": 18.0}  # 前日 VIX=18 < 25
        strat, queue = make_strategy(
            vix_filter_threshold=25.0,
            vix_daily_closes=vix_data,
            z_entry=0.3,
            min_bars_required=3,
        )
        bars = self._make_signal_bars("2025-06-02")
        signals = push_bars_and_collect(strat, queue, bars, date_str="2025-06-02")
        assert len(signals) > 0, "VIX=18<25，预期有信号，但未收到"

    def test_vix_filter_exact_threshold(self):
        """VIX 恰好等于阈值时不过滤（> 不包含等于）"""
        vix_data = {"2025-06-02": 25.0}  # 恰好等于阈值
        strat, queue = make_strategy(
            vix_filter_threshold=25.0,
            vix_daily_closes=vix_data,
            z_entry=0.3,
            min_bars_required=3,
        )
        bars = self._make_signal_bars("2025-06-02")
        signals = push_bars_and_collect(strat, queue, bars, date_str="2025-06-02")
        assert len(signals) > 0, "VIX=25 等于阈值，不应触发过滤"

    def test_vix_filter_missing_date_no_block(self):
        """VIX 数据中无当日记录时，不激活过滤（安全降级）"""
        vix_data = {}  # 空数据
        strat, queue = make_strategy(
            vix_filter_threshold=25.0,
            vix_daily_closes=vix_data,
            z_entry=0.3,
            min_bars_required=3,
        )
        bars = self._make_signal_bars("2025-06-02")
        signals = push_bars_and_collect(strat, queue, bars, date_str="2025-06-02")
        assert len(signals) > 0, "VIX 数据缺失时不应过滤"

    def test_vix_filter_disabled_when_threshold_none(self):
        """threshold=None 时完全不激活 VIX 过滤"""
        vix_data = {"2025-06-02": 50.0}  # 即使 VIX 很高
        strat, queue = make_strategy(
            vix_filter_threshold=None,
            vix_daily_closes=vix_data,
            z_entry=0.3,
            min_bars_required=3,
        )
        strat.on_session_start("2025-06-02")
        assert strat._vix_filter_active is False

    def test_vix_filter_active_flag_set_on_session_start(self):
        """on_session_start 时根据前日 VIX 正确设置 _vix_filter_active"""
        vix_data = {"2025-06-02": 28.0}
        strat, _ = make_strategy(
            vix_filter_threshold=25.0,
            vix_daily_closes=vix_data,
        )
        strat.on_session_start("2025-06-02")
        assert strat._vix_filter_active is True

    def test_vix_filter_reset_each_day(self):
        """VIX 过滤状态在新交易日重置"""
        vix_data = {
            "2025-06-02": 28.0,  # 高 VIX，激活过滤
            "2025-06-03": 15.0,  # 低 VIX，不激活
        }
        strat, _ = make_strategy(vix_filter_threshold=25.0, vix_daily_closes=vix_data)

        strat.on_session_start("2025-06-02")
        assert strat._vix_filter_active is True

        strat.on_session_start("2025-06-03")
        assert strat._vix_filter_active is False


# =============================================================================
# 4. 过滤不影响已有持仓的退出检查
# =============================================================================

class TestFilterDoesNotBlockExits:

    def test_stop_loss_checked_during_vix_filter(self):
        """VIX 过滤激活时，已有持仓的止损检查仍然执行"""
        from core.events import SignalEvent

        vix_data = {"2025-06-02": 30.0}  # 高 VIX，激活过滤
        strat, queue = make_strategy(
            vix_filter_threshold=25.0,
            vix_daily_closes=vix_data,
            z_entry=0.3,
            min_bars_required=3,
        )

        # 模拟已有多头持仓
        strat.on_session_start("2025-06-02")
        strat._position["MES"] = 1       # 强制注入持仓状态
        strat._open_stop["MES"] = 4990.0
        strat._open_tp["MES"]   = 5010.0

        # 推一根低价 bar，触发止损（low < stop=4990）
        bar = make_bar("MES", 10, 10, 4988.0, low=4985.0, date_str="2025-06-02")
        ev = DataEvent(bars={"MES": bar})
        strat.on_bar(ev)

        signals = collect_signals(queue)
        assert len(signals) == 1, "VIX 过滤不应阻止止损信号"
        assert signals[0].side == OrderSide.SELL

    def test_stop_loss_checked_during_session_filter(self):
        """时段过滤（09:30-09:59）时，已有持仓的止损检查仍然执行"""
        from core.events import SignalEvent

        strat, queue = make_strategy(
            entry_window_start="10:00",  # 10:00 之前不开新仓
            z_entry=0.3,
            min_bars_required=3,
        )

        strat.on_session_start("2025-06-02")
        strat._position["MES"] = 1
        strat._open_stop["MES"] = 4990.0
        strat._open_tp["MES"]   = 5010.0

        # 09:40 的 bar，在 entry_window_start 之前，但应检查止损
        bar = make_bar("MES", 9, 40, 4988.0, low=4985.0, date_str="2025-06-02")
        ev = DataEvent(bars={"MES": bar})
        strat.on_bar(ev)

        signals = collect_signals(queue)
        assert len(signals) == 1, "时段过滤不应阻止止损信号"
        assert signals[0].side == OrderSide.SELL


# =============================================================================
# 5. load_vix_prev_day_closes 函数测试
# =============================================================================

class TestLoadVIXPrevDayCloses:

    def _create_temp_vix_db(self, rows: list[tuple]) -> str:
        """创建临时 SQLite 数据库，返回路径"""
        tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        tmp.close()
        conn = sqlite3.connect(tmp.name)
        conn.execute(
            "CREATE TABLE VIX_1_day (date TEXT, open REAL, high REAL, low REAL, close REAL)"
        )
        conn.executemany(
            "INSERT INTO VIX_1_day VALUES (?,?,?,?,?)", rows
        )
        conn.commit()
        conn.close()
        return tmp.name

    def test_prev_day_mapping_correct(self):
        """验证前日映射：key=当天，value=前一天 VIX 收盘"""
        from run_vwap_optimize import load_vix_prev_day_closes

        rows = [
            ("2025-06-01 00:00:00", 15.0, 16.0, 14.0, 15.5),
            ("2025-06-02 00:00:00", 20.0, 21.0, 19.0, 20.5),
            ("2025-06-03 00:00:00", 25.0, 26.0, 24.0, 25.5),
        ]
        db_path = self._create_temp_vix_db(rows)
        result = load_vix_prev_day_closes(db_path, "2025-01-01", "2026-01-01")

        # 2025-06-02 的前日收盘应为 15.5（2025-06-01）
        assert abs(result["2025-06-02"] - 15.5) < 1e-6
        # 2025-06-03 的前日收盘应为 20.5（2025-06-02）
        assert abs(result["2025-06-03"] - 20.5) < 1e-6
        # 第一天没有前日数据，不应出现在 result 中
        assert "2025-06-01" not in result

    def test_empty_db_returns_empty_dict(self):
        from run_vwap_optimize import load_vix_prev_day_closes
        db_path = self._create_temp_vix_db([])
        result = load_vix_prev_day_closes(db_path, "2025-01-01", "2026-01-01")
        assert result == {}

    def test_single_row_returns_empty_dict(self):
        from run_vwap_optimize import load_vix_prev_day_closes
        rows = [("2025-06-01 00:00:00", 15.0, 16.0, 14.0, 15.5)]
        db_path = self._create_temp_vix_db(rows)
        result = load_vix_prev_day_closes(db_path, "2025-01-01", "2026-01-01")
        assert result == {}  # 只有一条记录，无前日可映射

    def test_date_format_normalized_to_yyyy_mm_dd(self):
        """datetime 字段应被截断为 YYYY-MM-DD 格式"""
        from run_vwap_optimize import load_vix_prev_day_closes

        rows = [
            ("2025-06-01 00:00:00.000000", 15.0, 16.0, 14.0, 15.0),
            ("2025-06-02 00:00:00.000000", 20.0, 21.0, 19.0, 20.0),
        ]
        db_path = self._create_temp_vix_db(rows)
        result = load_vix_prev_day_closes(db_path, "2025-01-01", "2026-01-01")
        assert "2025-06-02" in result


# =============================================================================
# 6. 组合过滤
# =============================================================================

class TestCombinedFilter:

    def _make_bars_at_10(self, date_str: str) -> list[Bar]:
        bars = []
        for i in range(5):
            bars.append(make_bar("MES", 10, i, 5000.0, date_str=date_str))
        for i in range(5, 10):
            bars.append(make_bar("MES", 10, i, 4985.0, low=4983.0, date_str=date_str))
        return bars

    def test_combined_both_filters_block(self):
        """高 VIX + 早于时段：两个条件都满足时不产生信号"""
        vix_data = {"2025-06-02": 30.0}
        strat, queue = make_strategy(
            entry_window_start="11:00",  # 非常晚的时段
            vix_filter_threshold=25.0,
            vix_daily_closes=vix_data,
            z_entry=0.3,
            min_bars_required=3,
        )
        bars = self._make_bars_at_10("2025-06-02")  # 在 10:00，早于 11:00
        signals = push_bars_and_collect(strat, queue, bars, date_str="2025-06-02")
        assert len(signals) == 0

    def test_combined_only_vix_blocks(self):
        """时段满足但 VIX 高：VIX 过滤阻止信号"""
        vix_data = {"2025-06-02": 30.0}
        strat, queue = make_strategy(
            entry_window_start="10:00",  # 满足时段
            vix_filter_threshold=25.0,
            vix_daily_closes=vix_data,
            z_entry=0.3,
            min_bars_required=3,
        )
        bars = self._make_bars_at_10("2025-06-02")
        signals = push_bars_and_collect(strat, queue, bars, date_str="2025-06-02")
        assert len(signals) == 0

    def test_combined_only_session_blocks(self):
        """VIX 低但时段不满足：时段过滤阻止信号"""
        vix_data = {"2025-06-02": 15.0}
        strat, queue = make_strategy(
            entry_window_start="11:00",  # 11:00 才开仓
            vix_filter_threshold=25.0,
            vix_daily_closes=vix_data,
            z_entry=0.3,
            min_bars_required=3,
        )
        bars = self._make_bars_at_10("2025-06-02")  # 在 10:00，早于 11:00
        signals = push_bars_and_collect(strat, queue, bars, date_str="2025-06-02")
        assert len(signals) == 0

    def test_combined_both_pass_allows_signal(self):
        """VIX 低 + 时段满足：正常产生信号"""
        vix_data = {"2025-06-02": 15.0}
        strat, queue = make_strategy(
            entry_window_start="10:00",
            vix_filter_threshold=25.0,
            vix_daily_closes=vix_data,
            z_entry=0.3,
            min_bars_required=3,
        )
        bars = self._make_bars_at_10("2025-06-02")
        signals = push_bars_and_collect(strat, queue, bars, date_str="2025-06-02")
        assert len(signals) > 0
