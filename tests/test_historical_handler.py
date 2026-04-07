"""
tests/test_historical_handler.py — HistoricalDataHandler 单元测试

测试策略：
  - 使用临时 SQLite 数据库（pytest tmp_path），不依赖真实数据
  - 不连接 IB
  - 验证：K线加载、DataEvent 推送、缓冲查询、多标的、边界条件
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from queue import Queue

import pandas as pd
import pytest

from core.events import Bar, DataEvent, EventType, TimeFrame
from data.historical_handler import HistoricalDataHandler, _TIMEFRAME_TO_TABLE_SUFFIX


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

def _make_config(futures_db: str, stocks_db: str) -> dict:
    """构造最小化 settings.yaml 配置字典"""
    return {
        "database": {
            "futures_path": futures_db,
            "stocks_path": stocks_db,
        },
        "symbols": {
            "futures": [{"symbol": "MES", "tick_size": 0.25, "tick_value": 1.25}],
            "etf": [{"symbol": "SPY"}],
            "indices": [],
        },
    }


def _write_bars_to_sqlite(db_path: str, table_name: str, n: int = 50) -> list[dict]:
    """向临时数据库写入 n 根测试 K 线，返回写入的数据列表"""
    rows = []
    base_ts = datetime(2025, 1, 2, 9, 30, 0, tzinfo=timezone.utc)
    price = 5000.0
    for i in range(n):
        ts = base_ts.replace(minute=base_ts.minute + i) if i < 30 else base_ts.replace(hour=base_ts.hour + i // 30, minute=(i % 30) * 2)
        rows.append({
            "date":     ts.isoformat(),
            "open":     price,
            "high":     price + 5,
            "low":      price - 5,
            "close":    price + 1,
            "volume":   1000.0,
            "average":  price + 0.5,
            "barCount": 100,
        })
        price += 1

    con = sqlite3.connect(db_path)
    df  = pd.DataFrame(rows)
    df.to_sql(table_name, con, if_exists="replace", index=False)
    con.execute(f'CREATE UNIQUE INDEX IF NOT EXISTS idx_date ON "{table_name}" (date)')
    con.commit()
    con.close()
    return rows


@pytest.fixture
def futures_db(tmp_path: Path) -> str:
    """临时期货数据库，含 MES_continuous_1_min 表"""
    db_path    = str(tmp_path / "futures_data.db")
    table_name = "MES_continuous_1_min"
    _write_bars_to_sqlite(db_path, table_name, n=60)
    return db_path


@pytest.fixture
def stocks_db(tmp_path: Path) -> str:
    """临时股票数据库，含 SPY_1_day 表"""
    db_path    = str(tmp_path / "stocks_data.db")
    table_name = "SPY_1_day"
    _write_bars_to_sqlite(db_path, table_name, n=30)
    return db_path


@pytest.fixture
def futures_handler(futures_db: str, tmp_path: Path) -> HistoricalDataHandler:
    config = _make_config(futures_db, str(tmp_path / "stocks_data.db"))
    return HistoricalDataHandler(
        symbols=["MES"],
        timeframe=TimeFrame.MIN1.value,
        event_queue=Queue(),
        config=config,
        start="2025-01-01",
        end="2025-12-31",
        is_futures=True,
    )


# ---------------------------------------------------------------------------
# 测试：基础属性
# ---------------------------------------------------------------------------

class TestHistoricalHandlerBasics:
    def test_is_not_live(self, futures_handler: HistoricalDataHandler):
        assert futures_handler.is_live() is False

    def test_total_bars_positive(self, futures_handler: HistoricalDataHandler):
        assert futures_handler.total_bars > 0

    def test_symbols_set(self, futures_handler: HistoricalDataHandler):
        assert "MES" in futures_handler.symbols

    def test_timeframe_set(self, futures_handler: HistoricalDataHandler):
        assert futures_handler.timeframe == TimeFrame.MIN1.value


# ---------------------------------------------------------------------------
# 测试：K线流推送
# ---------------------------------------------------------------------------

class TestStreamNext:
    def test_stream_next_returns_true_initially(self, futures_handler: HistoricalDataHandler):
        assert futures_handler.stream_next() is True

    def test_stream_exhausts_data(self, futures_handler: HistoricalDataHandler):
        count = 0
        while futures_handler.stream_next():
            count += 1
        assert count == futures_handler.total_bars
        assert futures_handler.stream_next() is False

    def test_events_pushed_to_queue(self, futures_db: str, tmp_path: Path):
        q = Queue()
        config = _make_config(futures_db, str(tmp_path / "stocks_data.db"))
        handler = HistoricalDataHandler(
            symbols=["MES"], timeframe=TimeFrame.MIN1.value,
            event_queue=q, config=config,
            start="2025-01-01", is_futures=True,
        )
        handler.stream_next()
        assert not q.empty()

    def test_event_type_is_data(self, futures_db: str, tmp_path: Path):
        q = Queue()
        config = _make_config(futures_db, str(tmp_path / "stocks_data.db"))
        handler = HistoricalDataHandler(
            symbols=["MES"], timeframe=TimeFrame.MIN1.value,
            event_queue=q, config=config,
            start="2025-01-01", is_futures=True,
        )
        handler.stream_next()
        event: DataEvent = q.get_nowait()
        assert event.type == EventType.DATA

    def test_event_contains_mes_bar(self, futures_db: str, tmp_path: Path):
        q = Queue()
        config = _make_config(futures_db, str(tmp_path / "stocks_data.db"))
        handler = HistoricalDataHandler(
            symbols=["MES"], timeframe=TimeFrame.MIN1.value,
            event_queue=q, config=config,
            start="2025-01-01", is_futures=True,
        )
        handler.stream_next()
        event: DataEvent = q.get_nowait()
        assert "MES" in event.bars

    def test_bar_fields_correct(self, futures_db: str, tmp_path: Path):
        q = Queue()
        config = _make_config(futures_db, str(tmp_path / "stocks_data.db"))
        handler = HistoricalDataHandler(
            symbols=["MES"], timeframe=TimeFrame.MIN1.value,
            event_queue=q, config=config,
            start="2025-01-01", is_futures=True,
        )
        handler.stream_next()
        bar: Bar = q.get_nowait().bars["MES"]
        assert bar.symbol == "MES"
        assert bar.high >= bar.low
        assert bar.volume > 0
        assert bar.timeframe == TimeFrame.MIN1.value


# ---------------------------------------------------------------------------
# 测试：K线缓冲查询
# ---------------------------------------------------------------------------

class TestBarBuffer:
    def test_get_latest_bar_none_before_stream(self, futures_handler: HistoricalDataHandler):
        assert futures_handler.get_latest_bar("MES") is None

    def test_get_latest_bar_after_stream(self, futures_handler: HistoricalDataHandler):
        futures_handler.stream_next()
        bar = futures_handler.get_latest_bar("MES")
        assert bar is not None
        assert isinstance(bar, Bar)

    def test_get_latest_bars_n(self, futures_handler: HistoricalDataHandler):
        for _ in range(5):
            futures_handler.stream_next()
        bars = futures_handler.get_latest_bars("MES", n=3)
        assert len(bars) == 3

    def test_bars_chronological_order(self, futures_handler: HistoricalDataHandler):
        for _ in range(10):
            futures_handler.stream_next()
        bars = futures_handler.get_latest_bars("MES", n=10)
        for i in range(1, len(bars)):
            assert bars[i].timestamp >= bars[i - 1].timestamp


# ---------------------------------------------------------------------------
# 测试：边界条件
# ---------------------------------------------------------------------------

class TestEdgeCases:
    def test_nonexistent_table_returns_empty(self, tmp_path: Path):
        """表不存在时，不抛异常，返回空数据"""
        db_path = str(tmp_path / "empty.db")
        open(db_path, "w").close()  # 创建空数据库
        config = _make_config(db_path, db_path)
        handler = HistoricalDataHandler(
            symbols=["MES"], timeframe=TimeFrame.MIN1.value,
            event_queue=Queue(), config=config,
            start="2025-01-01", is_futures=True,
        )
        assert handler.total_bars == 0
        assert handler.stream_next() is False

    def test_unknown_symbol_no_data(self, futures_db: str, tmp_path: Path):
        """不存在的标的不触发异常，total_bars == 0"""
        config = _make_config(futures_db, str(tmp_path / "stocks_data.db"))
        handler = HistoricalDataHandler(
            symbols=["ZZZ"], timeframe=TimeFrame.MIN1.value,
            event_queue=Queue(), config=config,
            start="2025-01-01", is_futures=True,
        )
        assert handler.total_bars == 0


# ---------------------------------------------------------------------------
# 测试：表名构建
# ---------------------------------------------------------------------------

class TestTableNameBuilding:
    def test_futures_table_name(self, futures_db: str, tmp_path: Path):
        config  = _make_config(futures_db, str(tmp_path / "stocks_data.db"))
        handler = HistoricalDataHandler(
            symbols=["MES"], timeframe=TimeFrame.MIN1.value,
            event_queue=Queue(), config=config,
            start="2025-01-01", is_futures=True,
        )
        assert handler._build_table_name("MES") == "MES_continuous_1_min"

    def test_futures_5min_table_name(self, futures_db: str, tmp_path: Path):
        config  = _make_config(futures_db, str(tmp_path / "stocks_data.db"))
        handler = HistoricalDataHandler(
            symbols=["ES"], timeframe=TimeFrame.MIN5.value,
            event_queue=Queue(), config=config,
            start="2025-01-01", is_futures=True,
        )
        assert handler._build_table_name("ES") == "ES_continuous_5_mins"

    def test_stock_table_name(self, stocks_db: str, tmp_path: Path):
        config  = _make_config(str(tmp_path / "futures_data.db"), stocks_db)
        handler = HistoricalDataHandler(
            symbols=["SPY"], timeframe=TimeFrame.DAILY.value,
            event_queue=Queue(), config=config,
            start="2025-01-01", is_futures=False,
        )
        assert handler._build_table_name("SPY") == "SPY_1_day"

    def test_table_name_override(self, futures_db: str, tmp_path: Path):
        config  = _make_config(futures_db, str(tmp_path / "stocks_data.db"))
        handler = HistoricalDataHandler(
            symbols=["MES"], timeframe=TimeFrame.MIN1.value,
            event_queue=Queue(), config=config,
            start="2025-01-01", is_futures=True,
            table_name_override={"MES": "custom_table"},
        )
        assert handler._build_table_name("MES") == "custom_table"


# ---------------------------------------------------------------------------
# 测试：时间框架映射完整性
# ---------------------------------------------------------------------------

class TestTimeframeMapping:
    def test_all_timeframes_have_suffix(self):
        for tf in TimeFrame:
            assert tf.value in _TIMEFRAME_TO_TABLE_SUFFIX, \
                f"TimeFrame.{tf.name} 缺少表名后缀映射"
