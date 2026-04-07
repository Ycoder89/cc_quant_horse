"""
factory/report.py — 批量报告生成

输出：summary_table.csv, screening_report.txt, portfolio_result.csv
"""
from __future__ import annotations

import csv
import json
import logging
from pathlib import Path
from typing import Optional

from factory.batch_runner import BacktestResult
from factory.screener import ScreeningResult
from factory.portfolio_builder import PortfolioResult

logger = logging.getLogger(__name__)


class BatchReporter:
    """批量报告生成器"""

    def __init__(self, results_dir: str = "results/factory"):
        self.results_dir = Path(results_dir)
        self.results_dir.mkdir(parents=True, exist_ok=True)

    def generate_all(
        self,
        backtest_results: list[BacktestResult],
        screening_results: list[ScreeningResult],
        portfolio: Optional[PortfolioResult] = None,
        walk_forward: Optional[dict] = None,
    ) -> dict[str, str]:
        """生成所有报告，返回 {report_name: file_path}"""
        paths = {}

        paths["summary_csv"] = self._write_summary_csv(backtest_results)
        paths["screening_txt"] = self._write_screening_report(screening_results)

        if portfolio:
            paths["portfolio_csv"] = self._write_portfolio_csv(portfolio)

        if walk_forward:
            paths["walk_forward_csv"] = self._write_wf_csv(walk_forward)

        paths["results_json"] = self._write_results_json(backtest_results)

        logger.info("报告生成完成: %d 个文件", len(paths))
        for name, path in paths.items():
            logger.info("  %s: %s", name, path)
        return paths

    def _write_summary_csv(self, results: list[BacktestResult]) -> str:
        path = self.results_dir / "summary_table.csv"
        with open(path, "w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow([
                "strategy_id", "symbol", "mechanism", "trades", "win_rate",
                "expectancy", "profit_factor", "sharpe", "calmar",
                "max_drawdown", "total_return", "is_baseline",
            ])
            for r in results:
                if r.error:
                    continue
                writer.writerow([
                    r.strategy_id, r.symbol, r.mechanism, r.total_trades,
                    f"{r.win_rate:.3f}", f"{r.expectancy:.3f}",
                    f"{r.profit_factor:.3f}", f"{r.sharpe:.3f}",
                    f"{r.calmar:.3f}", f"{r.max_drawdown:.3f}",
                    f"{r.total_return:.3f}", r.is_baseline,
                ])
        return str(path)

    def _write_screening_report(self, screening: list[ScreeningResult]) -> str:
        from factory.screener import Screener
        path = self.results_dir / "screening_report.txt"
        screener = Screener()
        text = screener.summary(screening)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return str(path)

    def _write_portfolio_csv(self, portfolio: PortfolioResult) -> str:
        path = self.results_dir / "portfolio_result.csv"
        with open(path, "w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(["strategy", "weight"])
            for strat, weight in portfolio.weights.items():
                writer.writerow([strat, f"{weight:.4f}"])
            writer.writerow([])
            writer.writerow(["metric", "value"])
            writer.writerow(["combined_sharpe", f"{portfolio.combined_sharpe:.3f}"])
            writer.writerow(["combined_return", f"{portfolio.combined_return:.3f}"])
            writer.writerow(["max_correlation", f"{portfolio.max_correlation:.3f}"])
        return str(path)

    def _write_wf_csv(self, wf: dict) -> str:
        path = self.results_dir / "walk_forward.csv"
        with open(path, "w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(["strategy_symbol", "is_sharpe", "oos_sharpe", "ratio", "flagged"])
            for key, v in wf.items():
                writer.writerow([
                    key, f"{v['is_sharpe']:.3f}", f"{v['oos_sharpe']:.3f}",
                    f"{v['ratio']:.3f}", v["flagged"],
                ])
        return str(path)

    def _write_results_json(self, results: list[BacktestResult]) -> str:
        path = self.results_dir / "batch_results.json"
        data = []
        for r in results:
            data.append({
                "strategy_id": r.strategy_id,
                "symbol": r.symbol,
                "mechanism": r.mechanism,
                "total_trades": r.total_trades,
                "win_rate": r.win_rate,
                "expectancy": r.expectancy,
                "profit_factor": r.profit_factor,
                "sharpe": r.sharpe,
                "calmar": r.calmar,
                "max_drawdown": r.max_drawdown,
                "total_return": r.total_return,
                "is_baseline": r.is_baseline,
                "error": r.error,
            })
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        return str(path)
