"""
backtest/reporter.py — 回测报告生成

输出：
  1. results/{strategy_name}_trades.csv  — 逐笔成交记录
  2. results/{strategy_name}_equity.csv  — 权益曲线数据
  3. results/{strategy_name}_equity.png  — 权益曲线图
  4. 终端打印绩效摘要
"""
from __future__ import annotations

import logging
import os
from datetime import datetime

from core.portfolio import Portfolio

logger = logging.getLogger(__name__)


class BacktestReporter:

    def __init__(self, results_dir: str = "results") -> None:
        self._dir = results_dir
        os.makedirs(results_dir, exist_ok=True)

    def generate(self, portfolio: Portfolio, strategy_name: str) -> dict[str, str]:
        """
        生成完整报告，返回输出文件路径字典。
        """
        ts   = datetime.now().strftime("%Y%m%d_%H%M%S")
        base = f"{strategy_name}_{ts}"

        paths = {
            "trades": self._write_trades(portfolio, base),
            "equity_csv": self._write_equity_csv(portfolio, base),
            "equity_png": self._write_equity_png(portfolio, base),
        }

        self._print_summary(portfolio, strategy_name)
        return paths

    # ------------------------------------------------------------------

    def _write_trades(self, portfolio: Portfolio, base: str) -> str:
        import pandas as pd
        fills = portfolio.get_all_fills()
        if not fills:
            logger.warning("[Reporter] 无成交记录")
            return ""
        rows = [
            {
                "timestamp":  f.timestamp,
                "symbol":     f.symbol,
                "side":       f.side.value,
                "quantity":   f.quantity,
                "fill_price": f.fill_price,
                "commission": f.commission,
                "strategy":   f.strategy,
                "order_id":   f.order_id,
            }
            for f in fills
        ]
        path = os.path.join(self._dir, f"{base}_trades.csv")
        pd.DataFrame(rows).to_csv(path, index=False)
        logger.info("[Reporter] 成交记录: %s", path)
        return path

    def _write_equity_csv(self, portfolio: Portfolio, base: str) -> str:
        import pandas as pd
        curve = portfolio.get_equity_curve()
        if not curve:
            return ""
        rows = [
            {
                "timestamp": p.timestamp,
                "equity":    p.equity,
                "cash":      p.cash,
                "daily_pnl": p.daily_pnl,
            }
            for p in curve
        ]
        path = os.path.join(self._dir, f"{base}_equity.csv")
        pd.DataFrame(rows).to_csv(path, index=False)
        logger.info("[Reporter] 权益曲线CSV: %s", path)
        return path

    def _write_equity_png(self, portfolio: Portfolio, base: str) -> str:
        try:
            import matplotlib
            matplotlib.use("Agg")
            # Windows 上使用支持中文的字体，避免 CJK 字符缺失警告
            import matplotlib.font_manager as fm
            _cjk_fonts = ["Microsoft YaHei", "SimHei", "PingFang SC", "WenQuanYi Micro Hei"]
            _available  = {f.name for f in fm.fontManager.ttflist}
            _chosen     = next((f for f in _cjk_fonts if f in _available), None)
            if _chosen:
                matplotlib.rcParams["font.family"] = [_chosen, "DejaVu Sans"]
            import matplotlib.pyplot as plt
            import matplotlib.dates as mdates
        except ImportError:
            logger.warning("[Reporter] matplotlib 未安装，跳过图表生成")
            return ""

        curve = portfolio.get_equity_curve()
        if not curve:
            return ""

        timestamps = [p.timestamp for p in curve]
        equities   = [p.equity   for p in curve]

        fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(14, 8),
                                        gridspec_kw={"height_ratios": [3, 1]})
        fig.suptitle(f"回测权益曲线 — {base}", fontsize=13)

        # 权益曲线
        ax1.plot(timestamps, equities, color="#2196F3", linewidth=1.2)
        ax1.axhline(portfolio.initial_equity, color="gray", linestyle="--",
                    linewidth=0.8, label="初始净值")
        ax1.fill_between(timestamps, portfolio.initial_equity, equities,
                          where=[e >= portfolio.initial_equity for e in equities],
                          alpha=0.15, color="green")
        ax1.fill_between(timestamps, portfolio.initial_equity, equities,
                          where=[e < portfolio.initial_equity for e in equities],
                          alpha=0.15, color="red")
        ax1.set_ylabel("账户净值 (USD)")
        ax1.legend()
        ax1.xaxis.set_major_formatter(mdates.DateFormatter("%Y-%m"))
        ax1.tick_params(axis="x", rotation=30)

        # 回撤曲线
        peak = equities[0]
        drawdowns = []
        for eq in equities:
            peak = max(peak, eq)
            drawdowns.append((peak - eq) / peak * 100 if peak > 0 else 0)

        ax2.fill_between(timestamps, 0, [-d for d in drawdowns],
                          color="red", alpha=0.4)
        ax2.set_ylabel("回撤 (%)")
        ax2.set_xlabel("日期")
        ax2.xaxis.set_major_formatter(mdates.DateFormatter("%Y-%m"))
        ax2.tick_params(axis="x", rotation=30)

        plt.tight_layout()
        path = os.path.join(self._dir, f"{base}_equity.png")
        plt.savefig(path, dpi=150)
        plt.close()
        logger.info("[Reporter] 权益曲线PNG: %s", path)
        return path

    def _print_summary(self, portfolio: Portfolio, strategy_name: str) -> None:
        stats = portfolio.get_performance_stats()
        print(f"\n{'='*55}")
        print(f"  回测结果 — {strategy_name}")
        print(f"{'='*55}")
        print(f"  初始净值   : ${portfolio.initial_equity:>12,.2f}")
        print(f"  最终净值   : ${stats.get('final_equity', 0):>12,.2f}")
        print(f"  总收益率   : {stats.get('total_return', 0)*100:>11.2f}%")
        print(f"  年化夏普   : {stats.get('sharpe_ratio', 0):>12.3f}")
        print(f"  最大回撤   : {stats.get('max_drawdown', 0)*100:>11.2f}%")
        print(f"  胜率       : {stats.get('win_rate', 0)*100:>11.2f}%")
        print(f"  盈亏比     : {stats.get('profit_factor', 0):>12.3f}")
        print(f"  平均盈亏   : ${stats.get('avg_trade_pnl', 0):>12.2f}")
        print(f"  完整交易数 : {stats.get('total_trades', 0):>12}")
        print(f"  总成交笔数 : {stats.get('total_fills', 0):>12}")
        print(f"{'='*55}\n")
