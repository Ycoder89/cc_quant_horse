"""
data/download/futures_downloader.py — 期货连续合约历史数据下载器

从 Interactive Brokers 下载 ES / MES / NQ / MNQ 等指数期货历史数据，
自动构建"连续合约"并存入 SQLite 数据库。

迁移自：ref_wenfeng_quant_2026/data/data_handler/future_download_manager.py
主要改动：
  - 所有路径、参数从 config/settings.yaml 读取，代码零硬编码
  - 使用标准 logging 替换 print()
  - IB 连接参数统一从配置读取

运行方式：
    python run_download.py --type futures

数据库表名规则：
    {symbol}_continuous_{bar_size.replace(' ', '_')}
    例：ES_continuous_1_min, MES_continuous_5_mins, ES_continuous_1_day
"""
from __future__ import annotations

import logging
import os
from datetime import datetime, timedelta, timezone

import pandas as pd
from sqlalchemy import create_engine, text
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

logger = logging.getLogger(__name__)


class FuturesDownloader:
    """
    期货连续合约数据下载器。

    Args:
        config: settings.yaml 解析后的字典（由 run_download.py 传入）
    """

    def __init__(self, config: dict) -> None:
        self._cfg = config
        ib_cfg    = config["ib"]
        db_cfg    = config["database"]
        dl_cfg    = config["download"]["futures"]

        self.host      = ib_cfg["host"]
        self.port      = ib_cfg["port"]
        self.client_id = ib_cfg.get("client_id", 20)  # 下载器使用独立 client_id
        self.timeout   = ib_cfg.get("timeout", 30)

        db_path = db_cfg["futures_path"]
        os.makedirs(os.path.dirname(db_path) if os.path.dirname(db_path) else ".", exist_ok=True)
        self._engine = create_engine(f"sqlite:///{db_path}", echo=False)
        logger.info("[FuturesDownloader] 数据库: %s", db_path)

        self._bar_sizes  = dl_cfg.get("timeframes", ["1 min", "5 mins", "1 day"])
        self._symbols_cfg = dl_cfg.get("symbols", ["ES", "MES"])
        self._active_months_before = dl_cfg.get("active_months_before_expiry", 90)

        # IB 连接对象（懒加载）
        self._ib = None

    # ------------------------------------------------------------------
    # 连接管理
    # ------------------------------------------------------------------

    def connect(self) -> None:
        from ib_insync import IB
        self._ib = IB()
        logger.info("[FuturesDownloader] 连接 %s:%s (clientId=%s)",
                    self.host, self.port, self.client_id)
        self._ib.connect(self.host, self.port,
                         clientId=self.client_id, timeout=self.timeout)
        logger.info("[FuturesDownloader] 连接成功")

    def disconnect(self) -> None:
        if self._ib and self._ib.isConnected():
            self._ib.disconnect()
            logger.info("[FuturesDownloader] 连接已断开")

    # ------------------------------------------------------------------
    # 主入口
    # ------------------------------------------------------------------

    def run(
        self,
        symbols: list[str] | None = None,
        bar_sizes: list[str] | None = None,
        start_date: str | None = None,
    ) -> None:
        """
        下载指定标的的连续合约数据。

        Args:
            symbols:   覆盖配置中的标的列表，None 表示使用 config
            bar_sizes: 覆盖配置中的 K 线周期，None 表示使用 config
            start_date: 连续合约数据起始日期，None 表示使用 "2024-01-01"
        """
        _symbols   = symbols   or self._symbols_cfg
        _bar_sizes = bar_sizes or self._bar_sizes
        _start     = start_date or "2024-01-01"

        if self.show_db_stats:
            self.display_db_summary()

        for symbol in _symbols:
            contract_chain = self._build_contract_chain(symbol, _start)
            for bar_size in _bar_sizes:
                table_name = f"{symbol}_continuous_{bar_size.replace(' ', '_')}"
                logger.info("[FuturesDownloader] 开始更新表: %s", table_name)
                self._update_continuous_table(contract_chain, bar_size, table_name, _start)

        if self.show_db_stats:
            logger.info("[FuturesDownloader] 所有任务完成，生成最终报告...")
            self.display_db_summary()

    # 是否显示数据库统计（可在 run_download.py 中配置）
    show_db_stats: bool = True

    # ------------------------------------------------------------------
    # 合约链构建
    # ------------------------------------------------------------------

    def _build_contract_chain(self, symbol: str, start_date_str: str) -> list[dict]:
        """
        根据起始日期生成季度合约链。
        每个合约的活跃期：到期月份前第 3 个月第 15 日 ~ 到期月份第 14 日。
        """
        chain = []
        start_date   = datetime.strptime(start_date_str, "%Y-%m-%d")
        current_date = datetime.now()

        for year in range(start_date.year, current_date.year + 2):
            for month in [3, 6, 9, 12]:
                expiry_month  = datetime(year, month, 1)
                active_start  = (expiry_month - pd.DateOffset(months=3)).replace(day=15)
                active_end    = expiry_month.replace(day=14)

                if active_end >= start_date and active_start <= current_date:
                    chain.append({
                        "symbol":       symbol,
                        "expiry":       f"{year}{month:02d}",
                        "active_start": active_start.strftime("%Y-%m-%d"),
                        "active_end":   active_end.strftime("%Y-%m-%d"),
                    })

        logger.info("[FuturesDownloader] %s 合约链: %d 个合约 (%s ~ %s)",
                    symbol, len(chain), chain[0]["expiry"], chain[-1]["expiry"])
        return chain

    # ------------------------------------------------------------------
    # 连续合约表更新
    # ------------------------------------------------------------------

    def _update_continuous_table(
        self,
        contract_chain: list[dict],
        bar_size: str,
        table_name: str,
        continuous_start: str,
    ) -> None:
        """遍历合约链，增量更新连续合约表"""
        from ib_insync import Future

        exchange = self._cfg["symbols"]["futures"][0].get("exchange", "CME")
        # 取配置中第一个期货标的的交易所，实际可按 symbol 查找
        # 简化处理：ES/MES/NQ/MNQ 均在 CME
        exchange = "CME"

        overall_start = datetime.strptime(continuous_start, "%Y-%m-%d").replace(tzinfo=timezone.utc)

        for contract_info in contract_chain:
            symbol = contract_info["symbol"]
            expiry = contract_info["expiry"]
            logger.info("[FuturesDownloader] 处理合约: %s %s (%s)", symbol, expiry, bar_size)

            # 检查数据库是否已覆盖该合约活跃期
            contract_active_end = datetime.strptime(
                contract_info["active_end"], "%Y-%m-%d"
            ).replace(tzinfo=timezone.utc)
            db_latest = self._get_latest_timestamp(table_name)
            if db_latest and db_latest > contract_active_end:
                logger.debug("[FuturesDownloader] 跳过旧合约 %s %s，数据已覆盖", symbol, expiry)
                continue

            # 验证合约
            contract = Future(symbol, expiry, exchange)
            qualified = self._ib.qualifyContracts(contract)
            if not qualified:
                logger.info("[FuturesDownloader] 无法验证合约 %s %s，跳过", symbol, expiry)
                continue
            logger.info("[FuturesDownloader] 合约验证成功: %s", qualified[0].localSymbol)

            # 从当前时间向历史方向下载，直到 db_latest（增量）或 overall_start（全量）
            # 注意：始终从 NOW 开始向历史下载，确保最新数据被覆盖
            stop = db_latest if (db_latest and db_latest > overall_start) else overall_start

            self._download_chunked(
                contract=qualified[0],
                start_from=datetime.now(timezone.utc),
                stop_at=stop,
                bar_size=bar_size,
                table_name=table_name,
            )

    # ------------------------------------------------------------------
    # 分块下载（核心逻辑，保留自旧版）
    # ------------------------------------------------------------------

    def _download_chunked(
        self,
        contract,
        start_from: datetime,
        stop_at: datetime,
        bar_size: str,
        table_name: str,
    ) -> None:
        """从 start_from 向历史方向分块下载，直到 stop_at"""
        bar_size_td     = self._barsize_to_timedelta(bar_size)
        chunk_duration  = self._chunk_duration(bar_size_td)
        current_end     = start_from

        while current_end > stop_at:
            end_str = current_end.strftime("%Y%m%d %H:%M:%S UTC")
            logger.info("[FuturesDownloader] 下载数据块，截止: %s", current_end.date())

            try:
                bars = self._ib.reqHistoricalData(
                    contract,
                    endDateTime=end_str,
                    durationStr=chunk_duration,
                    barSizeSetting=bar_size,
                    whatToShow="TRADES",
                    useRTH=False,
                    formatDate=2,
                    keepUpToDate=False,
                )
            except Exception as e:
                logger.error("[FuturesDownloader] 请求数据块出错: %s", e)
                break

            if not bars:
                logger.info("[FuturesDownloader] IB 无更多历史数据")
                break

            from ib_insync import util
            df = util.df(bars)
            if df is None or df.empty:
                break

            # 裁剪早于目标起始日期的数据
            df["date"] = pd.to_datetime(df["date"], utc=True)
            df = df[df["date"] >= stop_at]
            if df.empty:
                logger.info("[FuturesDownloader] 数据块已超出目标日期，完成")
                break

            self._save_to_db(df, table_name)

            chunk_start = pd.to_datetime(df["date"].iloc[0], utc=True)
            if chunk_start >= current_end:
                logger.info("[FuturesDownloader] 已到可获取数据最早时间点")
                break

            current_end = chunk_start.to_pydatetime()
            if current_end <= stop_at:
                logger.info("[FuturesDownloader] 已达到目标历史深度")
                break

            logger.debug("[FuturesDownloader] 等待 2 秒...")
            self._ib.sleep(2)

    # ------------------------------------------------------------------
    # 数据库操作
    # ------------------------------------------------------------------

    def _save_to_db(self, df: pd.DataFrame, table_name: str) -> None:
        """使用 upsert（ON CONFLICT DO NOTHING）写入数据，防止重复"""
        if df.empty:
            return

        # 统一时区为 UTC
        df = df.copy()
        df["date"] = pd.to_datetime(df["date"])
        if df["date"].dt.tz is None:
            df["date"] = df["date"].dt.tz_localize("UTC")
        else:
            df["date"] = df["date"].dt.tz_convert("UTC")

        # 只保留需要的列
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
                df.to_sql(table_name, conn, if_exists="append", index=False,
                          method=self._upsert_method)
                logger.info("[FuturesDownloader] 写入 %d 条数据到 %s", len(df), table_name)
        except Exception as e:
            logger.error("[FuturesDownloader] 数据库写入失败 (%s): %s", table_name, e)

    @staticmethod
    def _upsert_method(table, conn, keys, data_iter):
        """pandas to_sql 的 upsert 回调：重复主键时忽略"""
        data = [dict(zip(keys, row)) for row in data_iter]
        stmt = sqlite_insert(table.table).values(data)
        stmt = stmt.on_conflict_do_nothing(index_elements=["date"])
        conn.execute(stmt)

    def _get_latest_timestamp(self, table_name: str) -> datetime | None:
        """查询数据库中指定表的最新时间戳"""
        try:
            with self._engine.connect() as conn:
                result = conn.execute(
                    text("SELECT name FROM sqlite_master WHERE type='table' AND name=:name"),
                    {"name": table_name},
                ).fetchone()
                if result is None:
                    return None
                max_date = pd.read_sql(
                    f'SELECT MAX(date) FROM "{table_name}"', conn
                ).iloc[0, 0]
                return pd.to_datetime(max_date, utc=True).to_pydatetime() if pd.notna(max_date) else None
        except Exception:
            return None

    def display_db_summary(self) -> None:
        """打印数据库中所有连续合约表的概览"""
        print(f"\n{'='*72}")
        print("期货数据库统计")
        print(f"{'='*72}")
        try:
            with self._engine.connect() as conn:
                tables = pd.read_sql(
                    "SELECT name FROM sqlite_master "
                    "WHERE type='table' AND name LIKE '%_continuous_%' "
                    "ORDER BY name DESC",
                    conn,
                )["name"].tolist()

                if not tables:
                    print("  尚无数据，请先运行下载任务。")
                else:
                    for tbl in tables:
                        res = conn.execute(
                            text(f'SELECT COUNT(*), MIN(date), MAX(date) FROM "{tbl}"')
                        ).fetchone()
                        count = res[0]
                        d_min = res[1][:10] if res[1] else "N/A"
                        d_max = res[2][:10] if res[2] else "N/A"
                        print(f"  {tbl:<45} {count:>8} 条  {d_min} ~ {d_max}")
        except Exception as e:
            print(f"  ❌ 读取失败: {e}")
        print(f"{'='*72}\n")

    # ------------------------------------------------------------------
    # 工具函数
    # ------------------------------------------------------------------

    @staticmethod
    def _barsize_to_timedelta(bar_size: str) -> timedelta:
        try:
            val, unit = bar_size.split()
            val = int(val)
            if "sec"  in unit: return timedelta(seconds=val)
            if "min"  in unit: return timedelta(minutes=val)
            if "hour" in unit: return timedelta(hours=val)
            if "day"  in unit: return timedelta(days=val)
            if "week" in unit: return timedelta(weeks=val)
        except Exception:
            pass
        return timedelta(days=3650)

    @staticmethod
    def _chunk_duration(bar_size_td: timedelta) -> str:
        if bar_size_td <= timedelta(minutes=1):  return "10 D"
        if bar_size_td <= timedelta(minutes=30): return "30 D"
        return "1 M"
