"""
data/replay_live_handler.py — 历史数据回放处理器（模拟实盘）

用于周末/节假日/离线测试：将 SQLite 历史数据逐 bar 以受控速度推送，
完全替代 IBLiveDataHandler，接口完全兼容，无需 IB 连接。

速度控制（speed 参数）：
  speed=1     → 真实时间（1min bar 每 60 秒推送一次）
  speed=60    → 60倍加速（1min bar 每 1 秒推送，默认）
  speed=300   → 300倍加速（1min bar 每 0.2 秒推送）
  speed=0     → 无延迟（尽快推送，用于快速验证）

工作流程：
  1. connect()：从 SQLite 加载 sim_date 的历史 K 线
     - 预热 bar（warmup_bars 根）→ 载入缓冲，供策略查询历史
     - 回放 bar → 进入回放队列，等待 stream_next() 逐一推送事件
  2. stream_next()：取出下一根 bar，按速度等待后推送 DataEvent
  3. disconnect()：停止回放

使用示例：
    handler = ReplayLiveDataHandler(
        symbols=["MES"], timeframe="1min",
        event_queue=queue, config=config,
        sim_date="2025-10-10",
        speed=60,       # 1 秒/bar
        warmup_bars=200,
    )
    handler.connect()
    # 之后接口与 IBLiveDataHandler 完全一致
"""
from __future__ import annotations

import datetime as _dt
import logging
import time
from collections import deque
from datetime import date as date_type, datetime, timezone
from queue import Queue
from typing import Optional

import pandas as pd
import pytz
from sqlalchemy import create_engine, text

from core.data_handler import DataHandler
from core.events import Bar, DataEvent, TimeFrame

logger = logging.getLogger(__name__)

ET = pytz.timezone("America/New_York")

# 时间框架 → 数据库表名后缀（与 HistoricalDataHandler 保持一致）
_TIMEFRAME_TO_SUFFIX: dict[str, str] = {
    TimeFrame.MIN1.value:  "1_min",
    TimeFrame.MIN5.value:  "5_mins",
    TimeFrame.MIN15.value: "15_mins",
    TimeFrame.HOUR1.value: "1_hour",
    TimeFrame.DAILY.value: "1_day",
}

# 时间框架 → 每 bar 秒数（用于速度控制）
_TIMEFRAME_TO_SECONDS: dict[str, float] = {
    TimeFrame.MIN1.value:  60.0,
    TimeFrame.MIN5.value:  300.0,
    TimeFrame.MIN15.value: 900.0,
    TimeFrame.HOUR1.value: 3600.0,
    TimeFrame.DAILY.value: 86400.0,
}


class ReplayLiveDataHandler(DataHandler):
    """
    历史数据回放处理器 — 模拟实盘数据流。

    接口与 IBLiveDataHandler 完全兼容（相同的 connect/disconnect/stream_next/
    get_latest_bars/is_live 方法），可直接替换而无需修改策略或 LiveTrader。

    is_live() 返回 True，策略的日内逻辑（EOD 检测、session_start 等）
    均按实盘方式运行，但时间基准来自历史 bar 的时间戳，而非系统时钟。
    """

    MAX_BARS_BUFFER = 500

    def __init__(
        self,
        symbols: list[str],
        timeframe: str,
        event_queue: Queue,
        config: dict,
        sim_date: str | None = None,    # "YYYY-MM-DD"，None=自动从数据库找最近有数据的日期
        speed: float = 60.0,             # 速度倍数（0=无延迟）
        warmup_bars: int = 200,          # 预热 bar 数（载入缓冲但不推送事件）
        is_futures: bool = True,         # True=期货库，False=股票库
        table_name_override: dict[str, str] | None = None,
    ) -> None:
        super().__init__(symbols, timeframe, event_queue)

        self._config          = config
        self._speed           = speed
        self._warmup_bars     = warmup_bars
        self._is_futures      = is_futures
        self._table_overrides = table_name_override or {}
        self._stop_flag       = False

        # 每 bar 的时间间隔（秒），用于速度控制
        self._bar_interval = _TIMEFRAME_TO_SECONDS.get(timeframe, 60.0)

        # 建立数据库连接
        db_key  = "futures_path" if is_futures else "stocks_path"
        db_path = config["database"][db_key]
        self._engine = create_engine(f"sqlite:///{db_path}", echo=False)

        # 回放日期（在 connect() 中最终确定）
        self._sim_date_str: str | None = sim_date
        self._sim_date: date_type | None = None

        # K 线缓冲（用于 get_latest_bars 查询）
        self._bar_buffers: dict[str, deque[Bar]] = {
            s: deque(maxlen=self.MAX_BARS_BUFFER) for s in symbols
        }

        # 回放队列（按时间顺序排列的 Bar，等待 stream_next 逐一推送）
        self._replay_queue: deque[Bar] = deque()

        # 统计信息
        self._replayed_count = 0
        self._total_replay   = 0

    # ------------------------------------------------------------------
    # DataHandler 接口实现（与 IBLiveDataHandler 完全兼容）
    # ------------------------------------------------------------------

    def connect(self) -> None:
        """加载 sim_date 的历史数据，准备回放队列（替代 IB 连接和订阅）"""
        # 1. 确定回放日期
        if self._sim_date_str:
            self._sim_date = date_type.fromisoformat(self._sim_date_str)
        else:
            self._sim_date = self._find_latest_available_date()

        speed_desc = f"{self._speed}x" if self._speed > 0 else "无延迟"
        logger.info(
            "[ReplayHandler] 回放日期: %s | 速度: %s | 预热: %d bar",
            self._sim_date, speed_desc, self._warmup_bars,
        )

        # 2. 加载预热 bar（回放日期之前的历史数据，预填充缓冲）
        self._load_warmup_bars()

        # 3. 加载回放 bar（sim_date 当天的所有 bar）
        self._load_replay_bars()

        self._total_replay = len(self._replay_queue)
        logger.info(
            "[ReplayHandler] 准备就绪 | 回放队列: %d bar | 缓冲预热: %d bar",
            self._total_replay,
            max(len(buf) for buf in self._bar_buffers.values()) if self._bar_buffers else 0,
        )

    def stream_next(self) -> bool:
        """
        推送下一根 bar，按速度控制节奏。
        回放完成后返回 False，触发 LiveTrader 停止。
        """
        if self._stop_flag:
            return False

        if not self._replay_queue:
            logger.info("[ReplayHandler] 回放完成 | 共推送 %d bar", self._replayed_count)
            return False

        # 速度控制：speed=0 表示无延迟
        if self._speed > 0:
            time.sleep(self._bar_interval / self._speed)

        bar = self._replay_queue.popleft()

        # 更新缓冲（供策略的 get_latest_bars 查询）
        self._bar_buffers[bar.symbol].append(bar)

        # 推送 DataEvent 到事件队列
        event = DataEvent()
        event.add_bar(bar)
        self._push_event(event)

        self._replayed_count += 1
        remaining = len(self._replay_queue)

        bar_et = bar.timestamp.astimezone(ET)
        logger.debug(
            "[ReplayHandler] 推送 %s %s | O=%.2f H=%.2f L=%.2f C=%.2f | 进度: %d/%d",
            bar.symbol, bar_et.strftime("%H:%M ET"),
            bar.open, bar.high, bar.low, bar.close,
            self._replayed_count, self._total_replay,
        )

        # 每 30 bar 打印一次进度（INFO 级别）
        if self._replayed_count % 30 == 0:
            pct = self._replayed_count / max(self._total_replay, 1) * 100
            logger.info(
                "[ReplayHandler] 回放进度 %.1f%% | 已推 %d/%d bar | 剩余 %d | "
                "当前时间 %s ET",
                pct, self._replayed_count, self._total_replay, remaining,
                bar_et.strftime("%H:%M:%S"),
            )

        return True

    def get_latest_bars(self, symbol: str, n: int = 1) -> list[Bar]:
        buf = list(self._bar_buffers.get(symbol, deque()))
        return buf[-n:] if n <= len(buf) else buf

    def get_latest_bar(self, symbol: str) -> Optional[Bar]:
        buf = self._bar_buffers.get(symbol, deque())
        return buf[-1] if buf else None

    def is_live(self) -> bool:
        """返回 True，让策略和 LiveTrader 以为是实盘环境"""
        return True

    def disconnect(self) -> None:
        """停止回放"""
        self._stop_flag = True
        logger.info(
            "[ReplayHandler] 已停止 | 共推送 %d/%d bar",
            self._replayed_count, self._total_replay,
        )

    # ------------------------------------------------------------------
    # 属性
    # ------------------------------------------------------------------

    @property
    def sim_date(self) -> date_type | None:
        """回放日期（connect() 后确定）"""
        return self._sim_date

    @property
    def progress(self) -> float:
        """回放进度 0.0 ~ 1.0"""
        if self._total_replay == 0:
            return 1.0
        return self._replayed_count / self._total_replay

    # ------------------------------------------------------------------
    # 内部：数据库操作
    # ------------------------------------------------------------------

    def _rth_utc_range(self, day: date_type) -> tuple[str, str]:
        """
        给定一个 ET 交易日，返回对应 RTH 时段的 UTC 时间字符串（无时区后缀）。
        格式："%Y-%m-%d %H:%M:%S"，可直接用于 SQLite 字符串比较。

        RTH: 09:30 ET ~ 16:05 ET（含 EOD 小缓冲）
        自动处理夏令时（EDT UTC-4）和冬令时（EST UTC-5）。
        """
        import pytz as _pytz
        rth_start_et = ET.localize(_dt.datetime(day.year, day.month, day.day, 9, 30, 0))
        rth_end_et   = ET.localize(_dt.datetime(day.year, day.month, day.day, 16, 5, 0))
        start_utc = rth_start_et.astimezone(_pytz.UTC)
        end_utc   = rth_end_et.astimezone(_pytz.UTC)
        return (
            start_utc.strftime("%Y-%m-%d %H:%M:%S"),
            end_utc.strftime("%Y-%m-%d %H:%M:%S"),
        )

    def _build_table_name(self, symbol: str) -> str:
        """构建数据库表名（与 HistoricalDataHandler 规则一致）"""
        if symbol in self._table_overrides:
            return self._table_overrides[symbol]

        suffix = _TIMEFRAME_TO_SUFFIX.get(self.timeframe)
        if not suffix:
            raise ValueError(
                f"未知时间框架 '{self.timeframe}'，"
                f"支持的值: {list(_TIMEFRAME_TO_SUFFIX.keys())}"
            )

        if self._is_futures:
            return f"{symbol}_continuous_{suffix}"
        else:
            return f"{symbol}_{suffix}"

    def _find_latest_available_date(self) -> date_type:
        """从数据库自动找最近有完整数据的交易日"""
        symbol = self.symbols[0]
        table  = self._build_table_name(symbol)

        try:
            with self._engine.connect() as conn:
                row = conn.execute(
                    text(f'SELECT MAX(date) FROM "{table}"')
                ).fetchone()
                if row and row[0]:
                    # 数据库存储 UTC 时间（无时区后缀），直接解析
                    latest_utc  = _dt.datetime.strptime(row[0][:19], "%Y-%m-%d %H:%M:%S")
                    # 转为 ET 以确定"哪一天"
                    import pytz
                    latest_utc_aware = pytz.UTC.localize(latest_utc)
                    latest_date = latest_utc_aware.astimezone(ET).date()
                    return self._find_last_full_trading_day(table, latest_date)
        except Exception as e:
            logger.warning("[ReplayHandler] 自动检测日期失败: %s，兜底使用最近日期", e)

        return date_type(2025, 10, 31)

    def _find_last_full_trading_day(
        self, table: str, start_from: date_type
    ) -> date_type:
        """从 start_from 向前找最近一个 RTH 内至少有 20 根 bar 的工作日"""
        for days_back in range(10):
            candidate = start_from - _dt.timedelta(days=days_back)
            if candidate.weekday() >= 5:  # 跳过周末
                continue

            # 使用 ET 时区计算 RTH 的 UTC 时间范围（无时区后缀，用于 SQLite 字符串比较）
            rth_start_str, rth_end_str = self._rth_utc_range(candidate)

            try:
                with self._engine.connect() as conn:
                    row = conn.execute(
                        text(
                            f'SELECT COUNT(*) FROM "{table}" '
                            f'WHERE date >= :s AND date < :e'
                        ),
                        {"s": rth_start_str, "e": rth_end_str},
                    ).fetchone()
                    count = row[0] if row else 0
                    if count >= 20:
                        logger.info(
                            "[ReplayHandler] 自动选择回放日期: %s（RTH 含 %d 根 bar）",
                            candidate, count,
                        )
                        return candidate
            except Exception:
                pass

        return start_from  # 兜底

    def _load_warmup_bars(self) -> None:
        """
        加载预热 bar（sim_date 之前的历史数据），填入缓冲但不推送事件。
        目的：让策略在回放开始前已有足够的历史 K 线来计算指标。
        """
        if self._warmup_bars <= 0 or self._sim_date is None:
            return

        # 截止到当日 RTH 开始前（09:00 ET），使用 SQLite 兼容的纯 UTC 字符串
        cutoff_str, _ = self._rth_utc_range(self._sim_date)  # 取 RTH 开始时间
        # 提前 30 分钟作为预热截止，避免与回放区间重叠
        cutoff_dt  = _dt.datetime.strptime(cutoff_str, "%Y-%m-%d %H:%M:%S")
        cutoff_str = (cutoff_dt - _dt.timedelta(minutes=30)).strftime("%Y-%m-%d %H:%M:%S")

        for symbol in self.symbols:
            table = self._build_table_name(symbol)
            try:
                with self._engine.connect() as conn:
                    df = pd.read_sql(
                        text(
                            f'SELECT date, open, high, low, close, volume '
                            f'FROM "{table}" '
                            f'WHERE date < :cutoff '
                            f'ORDER BY date DESC LIMIT :n'
                        ),
                        conn,
                        params={"cutoff": cutoff_str, "n": self._warmup_bars},
                        parse_dates=["date"],
                    )
                if df.empty:
                    logger.info("[ReplayHandler] 预热: %s 无历史数据", symbol)
                    continue

                df["date"] = pd.to_datetime(df["date"], utc=True)
                df = df.sort_values("date")  # 升序排列

                for _, row in df.iterrows():
                    bar = self._row_to_bar(symbol, row, self.timeframe)
                    self._bar_buffers[symbol].append(bar)

                logger.info(
                    "[ReplayHandler] 预热加载: %s | %d 根 bar（最近至 %s UTC）",
                    symbol, len(df),
                    df["date"].max().strftime("%Y-%m-%d %H:%M") if not df.empty else "无",
                )
            except Exception as e:
                logger.error("[ReplayHandler] 预热加载失败 %s: %s", symbol, e)

    def _load_replay_bars(self) -> None:
        """
        加载 sim_date 当天 RTH + 少量 pre/post-market bar 到回放队列。

        关键：数据库存储 UTC 时间（无时区后缀字符串），查询时需使用
        相同格式（"%Y-%m-%d %H:%M:%S"），避免带时区后缀的字符串比较失效。

        加载范围：sim_date 08:30 ET ~ sim_date 16:15 ET（含 RTH 及小缓冲）
        等价于：RTH UTC 开始前 1h ~ RTH UTC 结束后 15min
        """
        if self._sim_date is None:
            return

        # 使用 ET 时区计算 UTC 范围（纯字符串，无时区后缀）
        rth_start_str, rth_end_str = self._rth_utc_range(self._sim_date)

        # 回放从 RTH 开始前 60 分钟（让策略有时间处理 session_start）
        # 到 RTH 结束后 15 分钟
        rth_start_dt = _dt.datetime.strptime(rth_start_str, "%Y-%m-%d %H:%M:%S")
        rth_end_dt   = _dt.datetime.strptime(rth_end_str, "%Y-%m-%d %H:%M:%S")
        sim_start_str = (rth_start_dt - _dt.timedelta(hours=1)).strftime("%Y-%m-%d %H:%M:%S")
        sim_end_str   = (rth_end_dt + _dt.timedelta(minutes=15)).strftime("%Y-%m-%d %H:%M:%S")

        all_bars: list[Bar] = []

        for symbol in self.symbols:
            table = self._build_table_name(symbol)
            try:
                with self._engine.connect() as conn:
                    df = pd.read_sql(
                        text(
                            f'SELECT date, open, high, low, close, volume '
                            f'FROM "{table}" '
                            f'WHERE date >= :start AND date < :end '
                            f'ORDER BY date ASC'
                        ),
                        conn,
                        params={
                            "start": sim_start_str,
                            "end":   sim_end_str,
                        },
                        parse_dates=["date"],
                    )
                if df.empty:
                    logger.warning(
                        "[ReplayHandler] %s 在 %s 无数据，请确认数据库已下载该日数据",
                        symbol, self._sim_date,
                    )
                    continue

                df["date"] = pd.to_datetime(df["date"], utc=True)

                for _, row in df.iterrows():
                    all_bars.append(self._row_to_bar(symbol, row, self.timeframe))

                logger.info(
                    "[ReplayHandler] 回放加载: %s | %d 根 bar (%s)",
                    symbol, len(df), self._sim_date,
                )
            except Exception as e:
                logger.error("[ReplayHandler] 回放加载失败 %s: %s", symbol, e)

        # 多标的时按时间戳合并排序
        all_bars.sort(key=lambda b: b.timestamp)
        self._replay_queue = deque(all_bars)

    @staticmethod
    def _row_to_bar(symbol: str, row: pd.Series, timeframe: str) -> Bar:
        """
        将 DataFrame 行转换为 Bar 对象。

        注意：数据库存储 UTC 时间（无时区后缀）。pd.read_sql + parse_dates
        会将其解析为 naive datetime。pd.to_datetime(..., utc=True) 会补全 UTC。
        这里确保时间戳始终携带 UTC 时区信息。
        """
        ts = row["date"]
        if hasattr(ts, "to_pydatetime"):
            ts = ts.to_pydatetime()
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)

        return Bar(
            symbol    = symbol,
            timestamp = ts,
            open      = float(row["open"]),
            high      = float(row["high"]),
            low       = float(row["low"]),
            close     = float(row["close"]),
            volume    = float(row.get("volume", 0.0)),
            timeframe = timeframe,
        )
