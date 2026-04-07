"""
data/historical_handler.py — 历史数据处理器（SQLite → Bar 流）

继承 core.DataHandler，从 SQLite 数据库读取历史 K 线，
逐步推送 DataEvent 到事件队列，驱动回测引擎。

数据库表名规则（与下载器保持一致）：
  期货连续合约: {symbol}_continuous_{timeframe_suffix}
    例：ES_continuous_1_min, ES_continuous_5_mins, ES_continuous_1_day
  股票/ETF:     {symbol}_{timeframe_suffix}
    例：SPY_1_day, QQQ_5_mins

用法：
    from data.historical_handler import HistoricalDataHandler
    handler = HistoricalDataHandler(
        symbols=["MES"], timeframe="1min",
        start="2025-01-01", end="2025-03-01",
        event_queue=q, config=settings,
    )
    while handler.stream_next():
        ...
"""
from __future__ import annotations

import logging
from collections import deque
from datetime import datetime
from queue import Queue
from typing import Optional

import pandas as pd
from sqlalchemy import create_engine, text

from core.data_handler import DataHandler
from core.events import Bar, DataEvent, TimeFrame

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# TimeFrame → 数据库表名后缀 映射
# 与下载器使用的 bar_size.replace(' ', '_') 保持一致
# ---------------------------------------------------------------------------
_TIMEFRAME_TO_TABLE_SUFFIX: dict[str, str] = {
    TimeFrame.MIN1.value:  "1_min",
    TimeFrame.MIN5.value:  "5_mins",
    TimeFrame.MIN15.value: "15_mins",
    TimeFrame.MIN30.value: "30_mins",
    TimeFrame.HOUR1.value: "1_hour",
    TimeFrame.DAILY.value: "1_day",
}


class HistoricalDataHandler(DataHandler):
    """
    从 SQLite 历史数据库读取 K 线，用于回测。

    支持两种表结构：
      1. 期货连续合约表（futures_data.db）：{symbol}_continuous_{suffix}
      2. 股票/ETF 表（stocks_data.db）：{symbol}_{suffix}

    使用 is_futures 参数区分，也可通过 table_name_override 手动指定表名。
    """

    def __init__(
        self,
        symbols: list[str],
        timeframe: str,
        event_queue: Queue,
        config: dict,
        start: str | datetime,
        end: str | datetime | None = None,
        is_futures: bool = True,
        table_name_override: dict[str, str] | None = None,
        bar_buffer_size: int = 500,
    ) -> None:
        """
        Args:
            symbols:              标的列表，例：["MES"] 或 ["SPY", "QQQ"]
            timeframe:            时间框架，使用 TimeFrame 枚举值，例："1min"
            event_queue:          事件队列
            config:               settings.yaml 解析后的字典
            start:                回测起始日期，例："2024-01-01"
            end:                  回测结束日期，None 表示到最新数据
            is_futures:           True=从期货数据库读取，False=从股票数据库读取
            table_name_override:  手动指定表名，例：{"MES": "ES_continuous_1_min"}
            bar_buffer_size:      每个标的保留的历史 K 线缓冲长度
        """
        super().__init__(symbols, timeframe, event_queue)

        self._config       = config
        self._start        = pd.Timestamp(start, tz="UTC") if isinstance(start, str) else pd.Timestamp(start, tz="UTC")
        self._end          = pd.Timestamp(end, tz="UTC") if end and isinstance(end, str) else (pd.Timestamp(end, tz="UTC") if end else None)
        self._is_futures   = is_futures
        self._table_overrides = table_name_override or {}

        # 建立数据库连接
        db_key   = "futures_path" if is_futures else "stocks_path"
        db_path  = config["database"][db_key]
        self._engine = create_engine(f"sqlite:///{db_path}", echo=False)
        logger.info("[HistoricalHandler] 数据库: %s", db_path)

        # 预加载所有标的数据
        self._data: dict[str, pd.DataFrame] = {}
        for symbol in symbols:
            self._data[symbol] = self._load_symbol(symbol)

        # 合并所有标的的时间轴并去重排序，构建回放游标
        if self._data:
            all_timestamps = sorted(set(
                ts for df in self._data.values() for ts in df.index
            ))
        else:
            all_timestamps = []

        self._timeline: list[pd.Timestamp] = all_timestamps
        self._cursor: int = 0

        # 每个标的的 K 线历史缓冲（用于策略查询）
        self._bar_buffer: dict[str, deque[Bar]] = {
            s: deque(maxlen=bar_buffer_size) for s in symbols
        }

        logger.info(
            "[HistoricalHandler] 加载完成 | 标的: %s | 时间框架: %s | "
            "数据区间: %s ~ %s | 共 %d 个时间步",
            symbols, timeframe,
            all_timestamps[0] if all_timestamps else "无",
            all_timestamps[-1] if all_timestamps else "无",
            len(all_timestamps),
        )

    # ------------------------------------------------------------------
    # DataHandler 接口实现
    # ------------------------------------------------------------------

    def stream_next(self) -> bool:
        """
        推送下一个时间步的 DataEvent。
        返回 False 表示数据已耗尽（回测结束）。
        """
        if self._cursor >= len(self._timeline):
            return False

        ts = self._timeline[self._cursor]
        self._cursor += 1

        event = DataEvent()
        for symbol in self.symbols:
            df = self._data.get(symbol)
            if df is None or ts not in df.index:
                continue
            row = df.loc[ts]
            bar = Bar(
                symbol=symbol,
                timestamp=ts.to_pydatetime(),
                open=float(row["open"]),
                high=float(row["high"]),
                low=float(row["low"]),
                close=float(row["close"]),
                volume=float(row.get("volume", 0.0)),
                timeframe=self.timeframe,
            )
            self._bar_buffer[symbol].append(bar)
            event.add_bar(bar)

        if event.bars:
            self._push_event(event)
        return True

    def get_latest_bars(self, symbol: str, n: int = 1) -> list[Bar]:
        buf = list(self._bar_buffer.get(symbol, []))
        return buf[-n:]

    def get_latest_bar(self, symbol: str) -> Optional[Bar]:
        buf = self._bar_buffer.get(symbol)
        return buf[-1] if buf else None

    def is_live(self) -> bool:
        return False

    def get_bar_range(
        self,
        symbol: str,
        start: datetime,
        end: datetime,
    ) -> list[Bar]:
        """直接从数据库查询指定区间的 K 线（用于回测前的独立数据查询）"""
        df = self._data.get(symbol)
        if df is None:
            return []
        start_ts = pd.Timestamp(start, tz="UTC")
        end_ts   = pd.Timestamp(end, tz="UTC")
        subset   = df.loc[start_ts:end_ts]
        return [
            Bar(
                symbol=symbol,
                timestamp=ts.to_pydatetime(),
                open=float(row["open"]),
                high=float(row["high"]),
                low=float(row["low"]),
                close=float(row["close"]),
                volume=float(row.get("volume", 0.0)),
                timeframe=self.timeframe,
            )
            for ts, row in subset.iterrows()
        ]

    # ------------------------------------------------------------------
    # 属性
    # ------------------------------------------------------------------

    @property
    def total_bars(self) -> int:
        return len(self._timeline)

    @property
    def progress(self) -> float:
        """回测进度 0.0 ~ 1.0"""
        if not self._timeline:
            return 1.0
        return self._cursor / len(self._timeline)

    # ------------------------------------------------------------------
    # 内部方法
    # ------------------------------------------------------------------

    def _build_table_name(self, symbol: str) -> str:
        """
        根据标的名称和时间框架构建数据库表名。
        期货：{symbol}_continuous_{suffix}，例 ES_continuous_1_min
        股票：{symbol}_{suffix}，例 SPY_1_day
        """
        if symbol in self._table_overrides:
            return self._table_overrides[symbol]

        suffix = _TIMEFRAME_TO_TABLE_SUFFIX.get(self.timeframe)
        if not suffix:
            raise ValueError(
                f"未知时间框架 '{self.timeframe}'，"
                f"支持的值：{list(_TIMEFRAME_TO_TABLE_SUFFIX.keys())}"
            )

        if self._is_futures:
            return f"{symbol}_continuous_{suffix}"
        else:
            return f"{symbol}_{suffix}"

    def _load_symbol(self, symbol: str) -> pd.DataFrame:
        """
        从数据库加载指定标的、指定时间区间的 K 线，返回以时间戳为索引的 DataFrame。
        数据库字段：date, open, high, low, close, volume, average, barCount
        """
        table_name = self._build_table_name(symbol)
        logger.info("[HistoricalHandler] 加载 %s，表名: %s", symbol, table_name)

        # 构建 SQL 查询
        where_clauses = ["date >= :start"]
        params: dict = {"start": self._start.isoformat()}
        if self._end:
            where_clauses.append("date <= :end")
            params["end"] = self._end.isoformat()

        query = text(
            f'SELECT date, open, high, low, close, volume '
            f'FROM "{table_name}" '
            f'WHERE {" AND ".join(where_clauses)} '
            f'ORDER BY date ASC'
        )

        try:
            with self._engine.connect() as conn:
                # 检查表是否存在
                check = conn.execute(
                    text("SELECT name FROM sqlite_master WHERE type='table' AND name=:name"),
                    {"name": table_name},
                ).fetchone()
                if check is None:
                    logger.warning(
                        "[HistoricalHandler] 表 '%s' 不存在，%s 将无数据。"
                        "请先运行下载器。",
                        table_name, symbol,
                    )
                    return pd.DataFrame()

                df = pd.read_sql(query, conn, params=params, parse_dates=["date"])

        except Exception as e:
            logger.error("[HistoricalHandler] 读取 %s 失败: %s", table_name, e)
            return pd.DataFrame()

        if df.empty:
            logger.warning(
                "[HistoricalHandler] %s (%s) 在指定区间内无数据: %s ~ %s",
                symbol, table_name, self._start.date(), self._end.date() if self._end else "最新",
            )
            return df

        # 统一时区为 UTC，设置为索引
        df["date"] = pd.to_datetime(df["date"], utc=True)
        df = df.set_index("date").sort_index()
        df = df[~df.index.duplicated(keep="last")]  # 去重，保留最新值

        logger.info(
            "[HistoricalHandler] %s 加载 %d 条 K 线 (%s ~ %s)",
            symbol, len(df),
            df.index[0].strftime("%Y-%m-%d"),
            df.index[-1].strftime("%Y-%m-%d"),
        )
        return df

    def db_summary(self) -> None:
        """打印数据库中所有期货连续合约表的数据概览（调试用）"""
        print(f"\n{'='*70}")
        print(f"数据库统计 — {'期货' if self._is_futures else '股票'}")
        print(f"{'='*70}")
        try:
            with self._engine.connect() as conn:
                if self._is_futures:
                    query = text(
                        "SELECT name FROM sqlite_master "
                        "WHERE type='table' AND name LIKE '%_continuous_%' "
                        "ORDER BY name"
                    )
                else:
                    query = text(
                        "SELECT name FROM sqlite_master "
                        "WHERE type='table' ORDER BY name"
                    )
                tables = [row[0] for row in conn.execute(query)]

                for tbl in tables:
                    res = conn.execute(
                        text(f'SELECT COUNT(*), MIN(date), MAX(date) FROM "{tbl}"')
                    ).fetchone()
                    print(f"  {tbl:<40} {res[0]:>8} 条  {res[1][:10]} ~ {res[2][:10]}")
        except Exception as e:
            print(f"  ❌ 读取失败: {e}")
        print(f"{'='*70}\n")
