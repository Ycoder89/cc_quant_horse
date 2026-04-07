"""
data/download/stock_downloader.py — 股票/ETF/指数历史数据下载器

从 Interactive Brokers 下载 SPY / QQQ / IWM 等 ETF 及 VIX / SPX 等指数历史数据，
存入 SQLite 数据库。支持增量更新（只下载缺失的部分）。

迁移自：ref_wenfeng_quant_2026/data/data_handler/stock_download_manager.py
主要改动：
  - 所有路径、参数从 config/settings.yaml 读取，代码零硬编码
  - 使用标准 logging 替换 print()
  - 标的分组（ETF / Index）改从 settings.yaml 的 symbols 节读取

运行方式：
    python run_download.py --type stocks

数据库表名规则：
    {symbol}_{bar_size.replace(' ', '_')}
    例：SPY_1_day, QQQ_5_mins, VIX_1_day
"""
from __future__ import annotations

import logging
import math
import os
from datetime import datetime, timedelta, timezone
from typing import Literal

import pandas as pd
from sqlalchemy import create_engine, text
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

logger = logging.getLogger(__name__)

SecType = Literal["STK", "IND", "CRYPTO"]


class StockDownloader:
    """
    股票/ETF/指数数据下载器。

    Args:
        config: settings.yaml 解析后的字典（由 run_download.py 传入）
    """

    def __init__(self, config: dict) -> None:
        self._cfg = config
        ib_cfg    = config["ib"]
        db_cfg    = config["database"]

        self.host      = ib_cfg["host"]
        self.port      = ib_cfg["port"]
        self.client_id = ib_cfg.get("client_id", 2)   # 与期货下载器使用不同 client_id
        self.timeout   = ib_cfg.get("timeout", 30)

        db_path = db_cfg["stocks_path"]
        os.makedirs(os.path.dirname(db_path) if os.path.dirname(db_path) else ".", exist_ok=True)
        self._engine = create_engine(f"sqlite:///{db_path}", echo=False)
        logger.info("[StockDownloader] 数据库: %s", db_path)

        # 从 config 读取下载任务
        dl_cfg              = config["download"]["stocks"]
        self._bar_sizes     = dl_cfg.get("timeframes", ["1 day", "5 mins"])
        self._etf_symbols   = [s["symbol"] for s in config["symbols"].get("etf", [])]
        self._index_symbols = [s["symbol"] for s in config["symbols"].get("indices", [])]

        self._ib = None

    # ------------------------------------------------------------------
    # 连接管理
    # ------------------------------------------------------------------

    def connect(self) -> None:
        from ib_insync import IB
        self._ib = IB()
        logger.info("[StockDownloader] 连接 %s:%s (clientId=%s)",
                    self.host, self.port, self.client_id)
        self._ib.connect(self.host, self.port,
                         clientId=self.client_id, timeout=self.timeout)
        logger.info("[StockDownloader] 连接成功")

    def disconnect(self) -> None:
        if self._ib and self._ib.isConnected():
            self._ib.disconnect()
            logger.info("[StockDownloader] 连接已断开")

    # ------------------------------------------------------------------
    # 主入口
    # ------------------------------------------------------------------

    def run(
        self,
        symbols: list[str] | None = None,
        bar_sizes: list[str] | None = None,
        duration: str = "2 Y",
        use_rth: bool = True,
        force_full: bool = False,
    ) -> None:
        """
        下载指定标的数据。

        Args:
            symbols:   覆盖配置标的，None 表示下载 config 中 etf + indices 全部
            bar_sizes: 覆盖配置的 K 线周期
            duration:  历史深度，例："2 Y", "200 D"
            use_rth:   是否只下载常规交易时间（ETF 建议 True，Index 建议 False）
            force_full: True = 强制全量下载（忽略已有数据，用于填补历史缺口）
        """
        _bar_sizes = bar_sizes or self._bar_sizes

        if force_full:
            logger.info("[StockDownloader] 强制全量模式（gap-fill），深度=%s", duration)

        # 分组下载：ETF 和 指数 使用不同合约类型
        if symbols:
            # 从 config 查找每个标的的 sec_type（VIX/SPX 等指数不能用 STK）
            sym_cfg_map: dict[str, dict] = {}
            for s in self._cfg["symbols"].get("etf", []):
                sym_cfg_map[s["symbol"]] = s
            for s in self._cfg["symbols"].get("indices", []):
                sym_cfg_map[s["symbol"]] = s
            # 按 sec_type 分组
            stk_syms = [s for s in symbols if sym_cfg_map.get(s, {}).get("sec_type", "STK") != "IND"]
            ind_syms = [s for s in symbols if sym_cfg_map.get(s, {}).get("sec_type", "STK") == "IND"]
            jobs = []
            if stk_syms:
                jobs.append(("STK", stk_syms, use_rth))
            if ind_syms:
                jobs.append(("IND", ind_syms, False))   # 指数全天候
        else:
            jobs = [
                ("STK", self._etf_symbols,   True),   # ETF：只下载 RTH
                ("IND", self._index_symbols, False),  # 指数：全天候
            ]

        for sec_type, sym_list, _use_rth in jobs:
            if not sym_list:
                continue
            for sym in sym_list:
                for bar_size in _bar_sizes:
                    self._download_symbol(
                        symbol=sym,
                        sec_type=sec_type,
                        bar_size=bar_size,
                        duration=duration,
                        use_rth=_use_rth,
                        force_full=force_full,
                    )

    # ------------------------------------------------------------------
    # 单标的下载
    # ------------------------------------------------------------------

    def _download_symbol(
        self,
        symbol: str,
        sec_type: SecType,
        bar_size: str,
        duration: str,
        use_rth: bool,
        force_full: bool = False,
    ) -> None:
        """下载单个标的的指定 K 线周期数据（增量或全量）"""
        from ib_insync import Stock, Index, Crypto

        table_name = f"{symbol}_{bar_size.replace(' ', '_')}"
        logger.info("[StockDownloader] 处理: %s | %s | RTH=%s | 表: %s",
                    symbol, bar_size, use_rth, table_name)

        # 构建合约
        exchange = "SMART"
        currency = "USD"
        if sec_type == "STK":
            contract = Stock(symbol, exchange, currency)
        elif sec_type == "IND":
            # 常见指数交易所
            _index_exchange = {
                "VIX": "CBOE", "VVIX": "CBOE", "SKEW": "CBOE",
                "SPX": "CBOE", "NDX": "NASDAQ", "RUT": "RUSSELL",
                "INDU": "NYSE",
            }
            contract = Index(symbol, _index_exchange.get(symbol, "CBOE"), currency)
        elif sec_type == "CRYPTO":
            contract = Crypto(symbol, exchange, currency)
        else:
            logger.warning("[StockDownloader] 未知 sec_type: %s，跳过 %s", sec_type, symbol)
            return

        try:
            self._ib.qualifyContracts(contract)
        except Exception as e:
            logger.warning("[StockDownloader] 合约验证失败 %s: %s", symbol, e)
            return

        # 判断增量还是全量
        latest = self._get_latest_timestamp(table_name)

        if force_full:
            # 强制全量：从当前时间向历史下载 duration 深度（自动跳过已有数据）
            logger.info("[StockDownloader] 强制全量下载 %s | %s | 深度=%s", symbol, bar_size, duration)
            self._full_download(contract, table_name, bar_size, duration, use_rth)
        elif latest:
            self._incremental_update(contract, table_name, bar_size, use_rth, latest)
        else:
            logger.info("[StockDownloader] 无现有数据，全量下载 %s", duration)
            self._full_download(contract, table_name, bar_size, duration, use_rth)

    # ------------------------------------------------------------------
    # 全量下载（分块）
    # ------------------------------------------------------------------

    def _full_download(
        self,
        contract,
        table_name: str,
        bar_size: str,
        duration: str,
        use_rth: bool,
    ) -> None:
        from ib_insync import util

        bar_size_td    = self._barsize_to_timedelta(bar_size)
        chunk_duration = self._chunk_duration(bar_size_td)
        duration_td    = self._duration_to_timedelta(duration)
        stop_at        = datetime.now(timezone.utc) - duration_td
        current_end    = datetime.now(timezone.utc)

        while current_end > stop_at:
            end_str = current_end.strftime("%Y%m%d %H:%M:%S UTC")
            logger.info("[StockDownloader] 下载块，截止: %s", current_end.date())

            try:
                bars = self._ib.reqHistoricalData(
                    contract,
                    endDateTime=end_str,
                    durationStr=chunk_duration,
                    barSizeSetting=bar_size,
                    whatToShow="TRADES",
                    useRTH=use_rth,
                    formatDate=2,
                    keepUpToDate=False,
                )
            except Exception as e:
                logger.error("[StockDownloader] 请求失败: %s", e)
                break

            if not bars:
                logger.info("[StockDownloader] IB 无更多历史数据")
                break

            df = util.df(bars)
            if df is None or df.empty:
                break

            self._save_to_db(df, table_name)
            chunk_start = df["date"].min()

            chunk_start_ts = pd.to_datetime(chunk_start, utc=True)
            if chunk_start_ts >= pd.to_datetime(current_end, utc=True):
                break

            current_end = chunk_start_ts.to_pydatetime()
            if current_end <= stop_at:
                break

            logger.debug("[StockDownloader] 等待 2 秒...")
            self._ib.sleep(2)

    # ------------------------------------------------------------------
    # 增量更新
    # ------------------------------------------------------------------

    def _incremental_update(
        self,
        contract,
        table_name: str,
        bar_size: str,
        use_rth: bool,
        latest: datetime,
    ) -> None:
        now_utc = datetime.now(timezone.utc)
        delta   = (now_utc - latest).total_seconds()

        if delta < 60:
            logger.info("[StockDownloader] %s 数据已是最新，跳过", table_name)
            return

        days = math.ceil(delta / 86400)
        duration_str = f"{days} D"

        logger.info("[StockDownloader] 增量更新 %s，补充 %s（分块下载）", table_name, duration_str)
        # 使用分块下载，确保大时间跨度（如数月）不遗漏数据
        self._full_download(contract, table_name, bar_size, duration_str, use_rth)

    # ------------------------------------------------------------------
    # 数据库操作
    # ------------------------------------------------------------------

    def _save_to_db(self, df: pd.DataFrame, table_name: str) -> None:
        if df.empty:
            return

        df = df.copy()
        df["date"] = pd.to_datetime(df["date"])
        if df["date"].dt.tz is None:
            df["date"] = df["date"].dt.tz_localize("UTC")
        else:
            df["date"] = df["date"].dt.tz_convert("UTC")

        cols = [c for c in ["date", "open", "high", "low", "close", "volume", "average", "barCount"] if c in df.columns]
        df = df[cols]

        try:
            with self._engine.begin() as conn:
                conn.execute(text(
                    f'CREATE TABLE IF NOT EXISTS "{table_name}" '
                    f'(date DATETIME PRIMARY KEY, open REAL, high REAL, '
                    f'low REAL, close REAL, volume REAL, average REAL, barCount INTEGER)'
                ))
                conn.execute(text(
                    f'CREATE UNIQUE INDEX IF NOT EXISTS "idx_{table_name}_date" '
                    f'ON "{table_name}" (date)'
                ))
                # 使用 upsert（ON CONFLICT DO NOTHING）写入，彻底避免重复主键报错
                df.to_sql(table_name, conn, if_exists="append", index=False,
                          method=self._upsert_method)
                logger.info("[StockDownloader] 写入 %d 条数据到 %s", len(df), table_name)
        except Exception as e:
            logger.error("[StockDownloader] 数据库写入失败 (%s): %s", table_name, e)

    def _get_latest_timestamp(self, table_name: str) -> datetime | None:
        try:
            with self._engine.connect() as conn:
                result = conn.execute(
                    text("SELECT name FROM sqlite_master WHERE type='table' AND name=:name"),
                    {"name": table_name},
                ).fetchone()
                if result is None:
                    return None
                val = pd.read_sql(
                    f'SELECT MAX(date) FROM "{table_name}"', conn
                ).iloc[0, 0]
                return pd.to_datetime(val, utc=True).to_pydatetime() if pd.notna(val) else None
        except Exception:
            return None

    def display_db_summary(self) -> None:
        """打印数据库中所有表的概览"""
        print(f"\n{'='*72}")
        print("股票/ETF/指数数据库统计")
        print(f"{'='*72}")
        try:
            with self._engine.connect() as conn:
                tables = pd.read_sql(
                    "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name",
                    conn,
                )["name"].tolist()
                for tbl in tables:
                    res = conn.execute(
                        text(f'SELECT COUNT(*), MIN(date), MAX(date) FROM "{tbl}"')
                    ).fetchone()
                    d_min = res[1][:10] if res[1] else "N/A"
                    d_max = res[2][:10] if res[2] else "N/A"
                    print(f"  {tbl:<35} {res[0]:>8} 条  {d_min} ~ {d_max}")
        except Exception as e:
            print(f"  ❌ 读取失败: {e}")
        print(f"{'='*72}\n")

    # ------------------------------------------------------------------
    # 工具函数
    # ------------------------------------------------------------------

    @staticmethod
    def _upsert_method(table, conn, keys, data_iter):
        """pandas to_sql 的 upsert 回调：重复主键时忽略（与 FuturesDownloader 一致）"""
        data = [dict(zip(keys, row)) for row in data_iter]
        stmt = sqlite_insert(table.table).values(data)
        stmt = stmt.on_conflict_do_nothing(index_elements=["date"])
        conn.execute(stmt)

    @staticmethod
    def _barsize_to_timedelta(bar_size: str) -> timedelta:
        try:
            val, unit = bar_size.split()
            val = int(val)
            if "min"  in unit: return timedelta(minutes=val)
            if "hour" in unit: return timedelta(hours=val)
            if "day"  in unit: return timedelta(days=val)
            if "week" in unit: return timedelta(weeks=val)
        except Exception:
            pass
        return timedelta.max

    @staticmethod
    def _chunk_duration(bar_size_td: timedelta) -> str:
        if bar_size_td <= timedelta(minutes=1):  return "5 D"
        if bar_size_td <= timedelta(minutes=5):  return "20 D"
        if bar_size_td <= timedelta(minutes=15): return "60 D"
        if bar_size_td <= timedelta(hours=1):    return "150 D"
        return "350 D"

    @staticmethod
    def _duration_to_timedelta(duration: str) -> timedelta:
        try:
            val, unit = duration.split()
            val = int(val)
            u = unit.upper()[0]
            if u == "S": return timedelta(seconds=val)
            if u == "D": return timedelta(days=val)
            if u == "W": return timedelta(weeks=val)
            if u == "M": return timedelta(days=val * 30)
            if u == "Y": return timedelta(days=val * 365)
        except Exception:
            pass
        return timedelta(days=365)
