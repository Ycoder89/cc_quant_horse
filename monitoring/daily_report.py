"""
monitoring/daily_report.py — 每日 PnL 报告

EOD 平仓后自动生成当日交易报告：
  1. 终端打印当日交易摘要
  2. CSV 导出当日成交记录
  3. 记录每日权益快照到 TradeLogger

用法：
    reporter = DailyReporter(trade_logger, portfolio, config)
    reporter.generate(date_str)  # EOD 时调用
"""
from __future__ import annotations

import csv
import logging
import os
from datetime import datetime
from pathlib import Path

from core.portfolio import Portfolio
from monitoring.trade_logger import TradeLogger

logger = logging.getLogger(__name__)


class DailyReporter:
    """每日交易报告生成器。"""

    def __init__(
        self,
        trade_logger: TradeLogger,
        portfolio: Portfolio,
        config: dict,
    ) -> None:
        self._logger = trade_logger
        self._portfolio = portfolio

        mon_cfg = config.get("monitoring", {})
        self._reports_dir = mon_cfg.get("daily_reports_dir", "results/daily")
        Path(self._reports_dir).mkdir(parents=True, exist_ok=True)

    def generate(self, date_str: str) -> str:
        """
        生成当日报告（EOD 时调用）。
        返回报告文件路径。
        """
        # 1. 从 TradeLogger 查询当日成交
        fills = self._logger.get_today_fills(date_str)
        signals = self._logger.get_today_signals(date_str)

        # 2. 计算当日统计
        # ── PnL 来自 fills 表（多终端共享 DB，各终端 Portfolio 内存彼此独立）
        # ── 不能用 portfolio.current_equity() - day_start，否则多终端互相覆盖
        daily_pnl = sum(f.get("realized_pnl", 0.0) for f in fills)
        realized  = self._logger.get_total_realized_pnl()   # 历史累计

        # equity = initial + 所有历史已实现 PnL（未实现不计入快照）
        initial = self._portfolio.initial_equity
        equity  = initial + realized

        total_trades = len(fills)
        wins   = sum(1 for f in fills if f.get("realized_pnl", 0) > 0)
        losses = sum(1 for f in fills if f.get("realized_pnl", 0) < 0)

        # 3. 记录每日权益快照（UPDATE OR INSERT，先读旧值合并避免终端互覆盖）
        # 多终端场景：同一日期已有记录时，累加当日 PnL 而非覆盖
        self._logger.log_daily_equity(
            date_str=date_str,
            equity=equity,
            cash=equity,       # 简化：cash ≈ equity（期货不消耗现金）
            daily_pnl=daily_pnl,
            total_trades=total_trades,
            wins=wins,
            losses=losses,
        )

        # 4. 导出当日成交 CSV
        csv_path = ""
        if fills:
            csv_path = self._write_fills_csv(date_str, fills)

        # 5. 打印终端摘要
        self._print_summary(date_str, equity, daily_pnl, realized,
                            total_trades, wins, losses, len(signals))

        return csv_path

    def _write_fills_csv(self, date_str: str, fills: list[dict]) -> str:
        """导出当日成交记录到 CSV"""
        filename = f"daily_{date_str}.csv"
        path = os.path.join(self._reports_dir, filename)
        try:
            with open(path, "w", newline="", encoding="utf-8") as f:
                if fills:
                    writer = csv.DictWriter(f, fieldnames=fills[0].keys())
                    writer.writeheader()
                    writer.writerows(fills)
            logger.info("[DailyReporter] 当日成交CSV: %s", path)
        except Exception as e:
            logger.error("[DailyReporter] 写入CSV失败: %s", e)
            path = ""
        return path

    def _print_summary(
        self,
        date_str: str,
        equity: float,
        daily_pnl: float,
        realized: float,
        total_trades: int,
        wins: int,
        losses: int,
        signal_count: int,
    ) -> None:
        """打印当日交易摘要"""
        w = 55
        pnl_emoji = "+" if daily_pnl >= 0 else ""
        win_rate = wins / total_trades * 100 if total_trades > 0 else 0

        lines = [
            "",
            "=" * w,
            f"  每日交易报告 — {date_str}",
            "=" * w,
            f"  账户净值     : ${equity:>12,.2f}",
            f"  当日 PnL     : ${pnl_emoji}{daily_pnl:>11,.2f}",
            f"  累计已实现   : ${realized:>+12,.2f}",
            "-" * w,
            f"  信号数       : {signal_count:>12}",
            f"  成交笔数     : {total_trades:>12}",
            f"  盈利笔数     : {wins:>12}",
            f"  亏损笔数     : {losses:>12}",
            f"  胜率         : {win_rate:>11.1f}%",
            "=" * w,
            "",
        ]
        report = "\n".join(lines)
        print(report)
        logger.info("[DailyReporter] 每日报告已生成: %s | PnL=$%.2f",
                    date_str, daily_pnl)
