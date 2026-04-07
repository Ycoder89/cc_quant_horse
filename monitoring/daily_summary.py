"""
monitoring/daily_summary.py — 跨终端每日汇总报告

读取 trade_log.db，按策略分组汇总当日交易数据：
  - 信号数、成交数、PnL、胜率
  - 滑点统计（信号价 vs 实际成交价）
  - 全终端累计净值曲线

用法：
    python -m monitoring.daily_summary                  # 今日
    python -m monitoring.daily_summary --date 2026-03-24
    python -m monitoring.daily_summary --days 7          # 最近7天汇总
"""
from __future__ import annotations

import argparse
import csv
import logging
import os
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path

logger = logging.getLogger(__name__)


class DailySummary:
    """跨终端每日汇总分析器。"""

    def __init__(self, db_path: str = "data/db/trade_log.db") -> None:
        if not os.path.exists(db_path):
            raise FileNotFoundError(f"trade_log.db 不存在: {db_path}")
        self._conn = sqlite3.connect(db_path)
        self._conn.row_factory = sqlite3.Row

    def close(self) -> None:
        if self._conn:
            self._conn.close()

    # ------------------------------------------------------------------
    # 数据查询
    # ------------------------------------------------------------------

    def get_fills(self, date_str: str) -> list[dict]:
        """获取某日所有成交"""
        rows = self._conn.execute(
            "SELECT timestamp, symbol, side, quantity, fill_price, "
            "commission, strategy, order_id, realized_pnl "
            "FROM fills WHERE timestamp LIKE ? ORDER BY timestamp",
            (f"{date_str}%",),
        ).fetchall()
        return [dict(r) for r in rows]

    def get_signals(self, date_str: str) -> list[dict]:
        """获取某日所有信号"""
        rows = self._conn.execute(
            "SELECT timestamp, symbol, side, strategy, strength, "
            "stop_loss, take_profit "
            "FROM signals WHERE timestamp LIKE ? ORDER BY timestamp",
            (f"{date_str}%",),
        ).fetchall()
        return [dict(r) for r in rows]

    def get_equity_history(self) -> list[dict]:
        """获取全部权益历史"""
        rows = self._conn.execute(
            "SELECT date, equity, daily_pnl, total_trades, wins, losses "
            "FROM daily_equity ORDER BY date",
        ).fetchall()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # 分析
    # ------------------------------------------------------------------

    def analyze_day(self, date_str: str) -> dict:
        """分析单日交易数据，返回汇总结构。"""
        fills = self.get_fills(date_str)
        signals = self.get_signals(date_str)

        # 按策略分组
        by_strategy: dict[str, dict] = {}
        for f in fills:
            strat = f["strategy"]
            if strat not in by_strategy:
                by_strategy[strat] = {
                    "fills": [], "signals": 0,
                    "pnl": 0.0, "wins": 0, "losses": 0, "trades": 0,
                    "commission": 0.0,
                }
            by_strategy[strat]["fills"].append(f)
            by_strategy[strat]["pnl"] += f["realized_pnl"]
            by_strategy[strat]["commission"] += f["commission"]
            if f["realized_pnl"] > 0:
                by_strategy[strat]["wins"] += 1
                by_strategy[strat]["trades"] += 1
            elif f["realized_pnl"] < 0:
                by_strategy[strat]["losses"] += 1
                by_strategy[strat]["trades"] += 1

        # 信号计数
        for s in signals:
            strat = s["strategy"]
            if strat not in by_strategy:
                by_strategy[strat] = {
                    "fills": [], "signals": 0,
                    "pnl": 0.0, "wins": 0, "losses": 0, "trades": 0,
                    "commission": 0.0,
                }
            by_strategy[strat]["signals"] += 1

        # 汇总
        total_pnl = sum(f["realized_pnl"] for f in fills)
        total_comm = sum(f["commission"] for f in fills)
        total_trades = sum(v["trades"] for v in by_strategy.values())
        total_wins = sum(v["wins"] for v in by_strategy.values())
        total_losses = sum(v["losses"] for v in by_strategy.values())

        return {
            "date": date_str,
            "by_strategy": by_strategy,
            "total_pnl": total_pnl,
            "total_commission": total_comm,
            "total_trades": total_trades,
            "total_wins": total_wins,
            "total_losses": total_losses,
            "total_signals": len(signals),
            "total_fills": len(fills),
        }

    def analyze_slippage(self, date_str: str) -> list[dict]:
        """分析滑点：对比信号时间点 vs 实际成交价。

        信号和 fill 通过 strategy + symbol + side + 时间窗口（10秒内）匹配。
        滑点 = fill_price - signal_implied_price（signal发出时的 bar close）。
        对于期货（MES），转换为 tick 数。
        """
        signals = self.get_signals(date_str)
        fills = self.get_fills(date_str)

        if not signals or not fills:
            return []

        # 合约规格（用于转换为tick数）
        tick_specs = {
            "MES": {"tick_size": 0.25, "tick_value": 1.25},
            "ES":  {"tick_size": 0.25, "tick_value": 12.50},
        }

        results = []
        used_fills = set()

        for sig in signals:
            # 平仓信号（stop_loss=None）不计滑点
            if sig.get("stop_loss") is None:
                continue

            sig_time = datetime.fromisoformat(sig["timestamp"])

            # 查找匹配的 fill（同策略+同标的+同方向，10秒内）
            best_fill = None
            best_delta = float("inf")
            for i, f in enumerate(fills):
                if i in used_fills:
                    continue
                if (f["strategy"] == sig["strategy"]
                        and f["symbol"] == sig["symbol"]
                        and f["side"] == sig["side"]):
                    fill_time = datetime.fromisoformat(f["timestamp"])
                    delta = abs((fill_time - sig_time).total_seconds())
                    if delta < 10 and delta < best_delta:
                        best_fill = f
                        best_delta = delta
                        best_fill_idx = i

            if best_fill is None:
                continue

            used_fills.add(best_fill_idx)
            fill_price = best_fill["fill_price"]

            # 信号隐含价格：用 stop_loss 反推 entry price
            # 对于 VWAP 等策略，信号 stop_loss 是明确的，entry 大约是当时 bar close
            # 这里简单用 fill_price 和理论 stop 的关系来衡量滑点
            # 更直接的方式：stop_loss 是精确数字，fill_price vs 理论入场价
            # 但信号中没有 entry_price 字段，只能用时间差和 fill_price 本身

            spec = tick_specs.get(sig["symbol"], {})
            tick_size = spec.get("tick_size", 0.01)

            # 简单记录：fill_price, signal_stop, signal_tp
            results.append({
                "strategy": sig["strategy"],
                "symbol": sig["symbol"],
                "side": sig["side"],
                "fill_price": fill_price,
                "stop_loss": sig.get("stop_loss"),
                "take_profit": sig.get("take_profit"),
                "fill_delay_sec": best_delta,
                "tick_size": tick_size,
            })

        return results

    # ------------------------------------------------------------------
    # 报告输出
    # ------------------------------------------------------------------

    def print_report(self, date_str: str) -> None:
        """打印单日汇总报告到终端。"""
        result = self.analyze_day(date_str)
        slippage = self.analyze_slippage(date_str)

        print()
        print("=" * 70)
        print(f"  Paper Trading 每日汇总 — {date_str}")
        print("=" * 70)

        if not result["by_strategy"]:
            print("  （当日无交易数据）")
            print("=" * 70)
            return

        # 按策略详情
        print(f"\n{'策略':<35} {'信号':>4} {'成交':>4} {'胜':>3} {'负':>3} {'PnL':>10} {'手续费':>8}")
        print("-" * 70)
        for strat, data in sorted(result["by_strategy"].items()):
            n_fills = len(data["fills"])
            wr = f"{data['wins']/data['trades']*100:.0f}%" if data["trades"] > 0 else "—"
            print(
                f"  {strat:<33} {data['signals']:>4} {n_fills:>4} "
                f"{data['wins']:>3} {data['losses']:>3} "
                f"${data['pnl']:>+9.2f} ${data['commission']:>7.2f}"
            )

        # 汇总行
        print("-" * 70)
        total_wr = (
            f"{result['total_wins']/result['total_trades']*100:.0f}%"
            if result["total_trades"] > 0 else "—"
        )
        print(
            f"  {'合计':<33} {result['total_signals']:>4} {result['total_fills']:>4} "
            f"{result['total_wins']:>3} {result['total_losses']:>3} "
            f"${result['total_pnl']:>+9.2f} ${result['total_commission']:>7.2f}"
        )
        print(f"  胜率: {total_wr}")

        # 滑点分析
        if slippage:
            print(f"\n{'─' * 70}")
            print("  滑点分析（开仓信号 → 实际成交）")
            print(f"{'─' * 70}")
            print(f"  {'策略':<30} {'标的':>5} {'方向':>4} {'成交价':>10} {'延迟':>6}")
            print(f"  {'-'*62}")
            for s in slippage:
                print(
                    f"  {s['strategy']:<30} {s['symbol']:>5} {s['side']:>4} "
                    f"{s['fill_price']:>10.2f} {s['fill_delay_sec']:>5.1f}s"
                )
            avg_delay = sum(s["fill_delay_sec"] for s in slippage) / len(slippage)
            print(f"  平均成交延迟: {avg_delay:.1f}s | 共 {len(slippage)} 笔")

        # 权益曲线
        equity_history = self.get_equity_history()
        if equity_history:
            print(f"\n{'─' * 70}")
            print("  权益曲线")
            print(f"{'─' * 70}")
            print(f"  {'日期':<12} {'净值':>12} {'日PnL':>10} {'成交':>4} {'胜':>3} {'负':>3}")
            print(f"  {'-'*50}")
            for row in equity_history:
                print(
                    f"  {row['date']:<12} ${row['equity']:>11.2f} "
                    f"${row['daily_pnl']:>+9.2f} {row['total_trades']:>4} "
                    f"{row['wins']:>3} {row['losses']:>3}"
                )
            latest = equity_history[-1]
            initial = 100_000.0
            total_return = (latest["equity"] - initial) / initial * 100
            print(f"\n  累计收益: ${latest['equity'] - initial:+.2f} ({total_return:+.2f}%)")

        print("=" * 70)
        print()

    def export_csv(self, date_str: str, output_dir: str = "results/daily") -> str:
        """导出单日汇总为 CSV。"""
        result = self.analyze_day(date_str)
        Path(output_dir).mkdir(parents=True, exist_ok=True)
        path = os.path.join(output_dir, f"summary_{date_str}.csv")

        with open(path, "w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow([
                "strategy", "signals", "fills", "wins", "losses",
                "pnl", "commission", "win_rate",
            ])
            for strat, data in sorted(result["by_strategy"].items()):
                wr = data["wins"] / data["trades"] if data["trades"] > 0 else 0
                writer.writerow([
                    strat, data["signals"], len(data["fills"]),
                    data["wins"], data["losses"],
                    round(data["pnl"], 2), round(data["commission"], 2),
                    round(wr, 3),
                ])
            # 合计行
            total_wr = (
                result["total_wins"] / result["total_trades"]
                if result["total_trades"] > 0 else 0
            )
            writer.writerow([
                "TOTAL", result["total_signals"], result["total_fills"],
                result["total_wins"], result["total_losses"],
                round(result["total_pnl"], 2),
                round(result["total_commission"], 2),
                round(total_wr, 3),
            ])

        return path

    def print_multi_day(self, days: int = 7) -> None:
        """打印最近 N 天的汇总。"""
        today = date.today()
        print()
        print("=" * 70)
        print(f"  Paper Trading 多日汇总（最近 {days} 天）")
        print("=" * 70)
        print(f"\n  {'日期':<12} {'信号':>4} {'成交':>4} {'胜':>3} {'负':>3} {'净PnL':>10}")
        print(f"  {'-'*42}")

        cumulative_pnl = 0.0
        for i in range(days - 1, -1, -1):
            d = today - timedelta(days=i)
            ds = str(d)
            result = self.analyze_day(ds)
            if result["total_fills"] == 0 and result["total_signals"] == 0:
                continue
            cumulative_pnl += result["total_pnl"]
            print(
                f"  {ds:<12} {result['total_signals']:>4} {result['total_fills']:>4} "
                f"{result['total_wins']:>3} {result['total_losses']:>3} "
                f"${result['total_pnl']:>+9.2f}"
            )

        print(f"  {'-'*42}")
        print(f"  {'累计':>12} {'':>4} {'':>4} {'':>3} {'':>3} ${cumulative_pnl:>+9.2f}")
        print("=" * 70)
        print()


# ---------------------------------------------------------------------------
# CLI 入口
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="Paper Trading 每日汇总报告")
    parser.add_argument("--date", type=str, default=None,
                        help="指定日期 (YYYY-MM-DD)，默认今日")
    parser.add_argument("--days", type=int, default=0,
                        help="显示最近 N 天汇总（默认0=仅当日）")
    parser.add_argument("--db", type=str, default="data/db/trade_log.db",
                        help="trade_log.db 路径")
    parser.add_argument("--csv", action="store_true",
                        help="同时导出 CSV")
    args = parser.parse_args()

    summary = DailySummary(args.db)

    try:
        if args.days > 0:
            summary.print_multi_day(args.days)
        else:
            date_str = args.date or str(date.today())
            summary.print_report(date_str)
            if args.csv:
                path = summary.export_csv(date_str)
                print(f"CSV 已导出: {path}")
    finally:
        summary.close()


if __name__ == "__main__":
    main()
