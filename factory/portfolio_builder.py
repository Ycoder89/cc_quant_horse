"""
factory/portfolio_builder.py — 策略组合构建器

基于相关性分析 + 贪心选择，构建低相关性策略组合。
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Optional

from factory.batch_runner import BacktestResult

logger = logging.getLogger(__name__)


@dataclass
class PortfolioResult:
    """组合构建结果"""
    selected_strategies: list[str] = field(default_factory=list)
    weights: dict[str, float] = field(default_factory=dict)
    combined_sharpe: float = 0.0
    combined_return: float = 0.0
    max_correlation: float = 0.0
    mechanism_diversity: dict[str, int] = field(default_factory=dict)


class PortfolioBuilder:
    """策略组合构建器"""

    def __init__(
        self,
        max_strategies: int = 5,
        max_correlation: float = 0.3,
        min_mechanisms: int = 2,
    ):
        self.max_strategies = max_strategies
        self.max_correlation = max_correlation
        self.min_mechanisms = min_mechanisms

    def build(self, results: list[BacktestResult]) -> PortfolioResult:
        """从回测结果中选择低相关性策略组合"""
        # 过滤有效结果
        valid = [r for r in results if r.error is None and len(r.daily_returns) > 10]
        if not valid:
            logger.warning("无有效回测结果可构建组合")
            return PortfolioResult()

        # 按 Sharpe 降序排列
        valid.sort(key=lambda r: r.sharpe, reverse=True)

        # 计算相关性矩阵
        corr_matrix = self._compute_correlations(valid)

        # 贪心选择
        selected = []
        selected_indices = []

        for i, r in enumerate(valid):
            if len(selected) >= self.max_strategies:
                break

            # 检查与已选策略的相关性
            too_correlated = False
            for j in selected_indices:
                if abs(corr_matrix[i][j]) > self.max_correlation:
                    too_correlated = True
                    break

            if not too_correlated:
                selected.append(r)
                selected_indices.append(i)

        if not selected:
            # 如果无策略满足相关性要求，选 Sharpe 最高的
            selected = valid[:1]

        # 构建结果
        portfolio = PortfolioResult()
        portfolio.selected_strategies = [f"{r.strategy_id}_{r.symbol}" for r in selected]

        # 等权重
        w = 1.0 / len(selected)
        for r in selected:
            key = f"{r.strategy_id}_{r.symbol}"
            portfolio.weights[key] = w

        # 机制多样性
        mechanism_counts: dict[str, int] = {}
        for r in selected:
            mechanism_counts[r.mechanism] = mechanism_counts.get(r.mechanism, 0) + 1
        portfolio.mechanism_diversity = mechanism_counts

        # 合并指标
        if selected:
            portfolio.combined_sharpe = sum(r.sharpe for r in selected) / len(selected)
            portfolio.combined_return = sum(r.total_return for r in selected) / len(selected)

            # 最大相关性
            max_corr = 0.0
            for i, si in enumerate(selected_indices):
                for j, sj in enumerate(selected_indices):
                    if i != j:
                        max_corr = max(max_corr, abs(corr_matrix[si][sj]))
            portfolio.max_correlation = max_corr

        logger.info("组合构建: 选中 %d 策略, 覆盖 %d 种机制, 最大相关性 %.2f",
                    len(selected), len(mechanism_counts), portfolio.max_correlation)
        return portfolio

    def _compute_correlations(self, results: list[BacktestResult]) -> list[list[float]]:
        """计算日收益相关性矩阵"""
        n = len(results)
        matrix = [[0.0] * n for _ in range(n)]

        for i in range(n):
            matrix[i][i] = 1.0
            for j in range(i + 1, n):
                corr = self._pearson(results[i].daily_returns, results[j].daily_returns)
                matrix[i][j] = corr
                matrix[j][i] = corr

        return matrix

    @staticmethod
    def _pearson(x: list[float], y: list[float]) -> float:
        """Pearson 相关系数"""
        n = min(len(x), len(y))
        if n < 5:
            return 0.0
        x, y = x[:n], y[:n]
        mean_x = sum(x) / n
        mean_y = sum(y) / n
        cov = sum((x[i] - mean_x) * (y[i] - mean_y) for i in range(n)) / n
        std_x = (sum((xi - mean_x) ** 2 for xi in x) / n) ** 0.5
        std_y = (sum((yi - mean_y) ** 2 for yi in y) / n) ** 0.5
        if std_x == 0 or std_y == 0:
            return 0.0
        return cov / (std_x * std_y)

    def summary(self, portfolio: PortfolioResult) -> str:
        """生成组合摘要"""
        lines = ["=== 策略组合构建结果 ===", ""]
        lines.append(f"选中策略: {len(portfolio.selected_strategies)}")
        lines.append(f"平均 Sharpe: {portfolio.combined_sharpe:.2f}")
        lines.append(f"平均回报: {portfolio.combined_return:.1%}")
        lines.append(f"最大相关性: {portfolio.max_correlation:.2f}")
        lines.append(f"机制分布: {portfolio.mechanism_diversity}")
        lines.append("")
        lines.append("策略权重:")
        for strat, weight in portfolio.weights.items():
            lines.append(f"  {strat:30s} {weight:.1%}")
        return "\n".join(lines)
