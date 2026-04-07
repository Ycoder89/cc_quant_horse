"""
monitoring/trade_logger.py — 结构化交易日志

将每笔 Signal、Order、Fill 事件写入 SQLite 数据库，
支持事后分析和每日报告生成。

表结构：
  - signals:  策略发出的所有信号
  - orders:   风控通过后的订单
  - fills:    实际成交记录
  - daily_equity: 每日收盘权益快照

用法：
    trade_logger = TradeLogger(config)
    trade_logger.log_signal(signal_event)
    trade_logger.log_order(order_event)
    trade_logger.log_fill(fill_event, realized_pnl)
    trade_logger.log_daily_equity(date_str, equity, daily_pnl, ...)
"""
from __future__ import annotations

import logging
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from core.events import FillEvent, OrderEvent, SignalEvent

logger = logging.getLogger(__name__)

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS signals (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp   TEXT    NOT NULL,
    symbol      TEXT    NOT NULL,
    side        TEXT    NOT NULL,
    strategy    TEXT    NOT NULL,
    strength    REAL    DEFAULT 1.0,
    stop_loss   REAL,
    take_profit REAL,
    timeframe   TEXT
);

CREATE TABLE IF NOT EXISTS orders (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp   TEXT    NOT NULL,
    symbol      TEXT    NOT NULL,
    side        TEXT    NOT NULL,
    quantity    INTEGER NOT NULL,
    order_type  TEXT    NOT NULL,
    limit_price REAL,
    stop_price  REAL,
    strategy    TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS fills (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp    TEXT    NOT NULL,
    symbol       TEXT    NOT NULL,
    side         TEXT    NOT NULL,
    quantity     INTEGER NOT NULL,
    fill_price   REAL    NOT NULL,
    commission   REAL    DEFAULT 0.0,
    strategy     TEXT    NOT NULL,
    order_id     TEXT,
    realized_pnl REAL    DEFAULT 0.0
);

CREATE TABLE IF NOT EXISTS daily_equity (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    date         TEXT    NOT NULL UNIQUE,
    equity       REAL    NOT NULL,
    cash         REAL    NOT NULL,
    daily_pnl    REAL    NOT NULL,
    total_trades INTEGER DEFAULT 0,
    wins         INTEGER DEFAULT 0,
    losses       INTEGER DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_signals_date ON signals(timestamp);
CREATE INDEX IF NOT EXISTS idx_fills_date   ON fills(timestamp);
CREATE INDEX IF NOT EXISTS idx_daily_date   ON daily_equity(date);
"""


class TradeLogger:
    """结构化交易日志，写入 SQLite。"""

    def __init__(self, config: dict) -> None:
        db_path = config.get("monitoring", {}).get(
            "trade_log_db", "data/db/trade_log.db"
        )
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._db_path = db_path
        self._conn: Optional[sqlite3.Connection] = None
        self._connect()

    def _connect(self) -> None:
        # timeout=15：等待最多 15 秒获取写锁，而非立即抛出 OperationalError
        self._conn = sqlite3.connect(self._db_path, check_same_thread=False, timeout=15)
        # WAL 模式：允许多进程并发读，写锁粒度更细，8 终端共写时不易互阻
        self._conn.execute("PRAGMA journal_mode=WAL;")
        # busy_timeout：额外保障，与 sqlite3.connect(timeout) 双重覆盖
        self._conn.execute("PRAGMA busy_timeout=15000;")
        self._conn.executescript(_SCHEMA_SQL)
        self._conn.commit()
        logger.info("[TradeLogger] 已连接(WAL): %s", self._db_path)

    def close(self) -> None:
        if self._conn:
            self._conn.close()
            self._conn = None

    # ------------------------------------------------------------------
    # 事件记录
    # ------------------------------------------------------------------

    def log_signal(self, signal: SignalEvent) -> None:
        """记录策略信号"""
        try:
            self._conn.execute(
                "INSERT INTO signals (timestamp, symbol, side, strategy, "
                "strength, stop_loss, take_profit, timeframe) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    signal.timestamp.isoformat(),
                    signal.symbol,
                    signal.side.value,
                    signal.strategy,
                    signal.strength,
                    signal.stop_loss,
                    signal.take_profit,
                    signal.timeframe,
                ),
            )
            self._conn.commit()
        except Exception as e:
            logger.error("[TradeLogger] 记录信号失败: %s", e)

    def log_order(self, order: OrderEvent) -> None:
        """记录风控通过后的订单"""
        try:
            self._conn.execute(
                "INSERT INTO orders (timestamp, symbol, side, quantity, "
                "order_type, limit_price, stop_price, strategy) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    order.timestamp.isoformat(),
                    order.symbol,
                    order.side.value,
                    order.quantity,
                    order.order_type.value,
                    order.limit_price,
                    order.stop_price,
                    order.strategy,
                ),
            )
            self._conn.commit()
        except Exception as e:
            logger.error("[TradeLogger] 记录订单失败: %s", e)

    def log_fill(self, fill: FillEvent, realized_pnl: float = 0.0) -> None:
        """记录成交"""
        try:
            self._conn.execute(
                "INSERT INTO fills (timestamp, symbol, side, quantity, "
                "fill_price, commission, strategy, order_id, realized_pnl) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    fill.timestamp.isoformat(),
                    fill.symbol,
                    fill.side.value,
                    fill.quantity,
                    fill.fill_price,
                    fill.commission,
                    fill.strategy,
                    fill.order_id,
                    realized_pnl,
                ),
            )
            self._conn.commit()
        except Exception as e:
            logger.error("[TradeLogger] 记录成交失败: %s", e)

    def log_daily_equity(
        self,
        date_str: str,
        equity: float,
        cash: float,
        daily_pnl: float,
        total_trades: int = 0,
        wins: int = 0,
        losses: int = 0,
    ) -> None:
        """记录每日收盘权益快照（多终端安全版）。

        多终端共享同一 DB 时，同一日期可能被多个终端写入。
        策略：equity/daily_pnl 直接用传入值（已从 fills 表全量计算），
        total_trades/wins/losses 取传入值与已有值的最大值（防止被清零终端覆盖）。
        """
        try:
            # 先读已有记录
            row = self._conn.execute(
                "SELECT total_trades, wins, losses FROM daily_equity WHERE date = ?",
                (date_str,),
            ).fetchone()
            if row:
                total_trades = max(total_trades, row[0])
                wins         = max(wins,         row[1])
                losses       = max(losses,        row[2])

            self._conn.execute(
                "INSERT OR REPLACE INTO daily_equity "
                "(date, equity, cash, daily_pnl, total_trades, wins, losses) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (date_str, equity, cash, daily_pnl, total_trades, wins, losses),
            )
            self._conn.commit()
            logger.info(
                "[TradeLogger] 每日快照: %s | equity=%.2f | pnl=%.2f",
                date_str, equity, daily_pnl,
            )
        except Exception as e:
            logger.error("[TradeLogger] 记录每日快照失败: %s", e)

    def get_total_realized_pnl(self) -> float:
        """查询所有历史成交的累计已实现 PnL（供多终端权益计算使用）"""
        try:
            row = self._conn.execute(
                "SELECT COALESCE(SUM(realized_pnl), 0.0) FROM fills"
            ).fetchone()
            return float(row[0]) if row else 0.0
        except Exception as e:
            logger.error("[TradeLogger] 查询累计PnL失败: %s", e)
            return 0.0

    # ------------------------------------------------------------------
    # 查询接口（供 DailyReporter 和 Dashboard 使用）
    # ------------------------------------------------------------------

    def get_today_fills(self, date_str: str) -> list[dict]:
        """查询某日所有成交"""
        cursor = self._conn.execute(
            "SELECT timestamp, symbol, side, quantity, fill_price, "
            "commission, strategy, order_id, realized_pnl "
            "FROM fills WHERE timestamp LIKE ? ORDER BY timestamp",
            (f"{date_str}%",),
        )
        cols = [d[0] for d in cursor.description]
        return [dict(zip(cols, row)) for row in cursor.fetchall()]

    def get_today_signals(self, date_str: str) -> list[dict]:
        """查询某日所有信号"""
        cursor = self._conn.execute(
            "SELECT timestamp, symbol, side, strategy, strength, stop_loss "
            "FROM signals WHERE timestamp LIKE ? ORDER BY timestamp",
            (f"{date_str}%",),
        )
        cols = [d[0] for d in cursor.description]
        return [dict(zip(cols, row)) for row in cursor.fetchall()]

    def get_equity_history(self, days: int = 30) -> list[dict]:
        """查询最近 N 天权益历史"""
        cursor = self._conn.execute(
            "SELECT date, equity, cash, daily_pnl, total_trades, wins, losses "
            "FROM daily_equity ORDER BY date DESC LIMIT ?",
            (days,),
        )
        cols = [d[0] for d in cursor.description]
        return [dict(zip(cols, row)) for row in cursor.fetchall()]
