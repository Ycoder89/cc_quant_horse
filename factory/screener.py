"""
factory/screener.py — 3层筛选系统

Layer 1: 硬性阈值（trades >= 100, WR > 30%, max_dd < 20%）
Layer 2: 质量过滤（expectancy > 0.2R, PF > 1.2, Sharpe > 0.5）
Layer 3: 过拟合检测（WR > 85% + Sharpe > 3.0 → 标记可疑）
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Optional

from factory.batch_runner import BacktestResult

logger = logging.getLogger(__name__)


@dataclass
class ScreeningResult:
    """筛选后的策略结果"""
    strategy_id: str
    symbol: str
    mechanism: str
    # 原始指标
    total_trades: int
    win_rate: float
    expectancy: float
    profit_factor: float
    sharpe: float
    calmar: float
    max_drawdown: float
    total_return: float
    # 筛选结果
    passed_layer1: bool = False
    passed_layer2: bool = False
    overfit_flag: bool = False
    rank_score: float = 0.0
    is_baseline: bool = False


class Screener:
    """3层策略筛选器"""

    def __init__(
        self,
        min_trades: int = 100,
        min_win_rate: float = 0.30,
        max_drawdown: float = 0.20,
        min_expectancy: float = 0.2,
        min_profit_factor: float = 1.2,
        min_sharpe: float = 0.5,
        overfit_wr_threshold: float = 0.85,
        overfit_sharpe_threshold: float = 3.0,
    ):
        self.min_trades = min_trades
        self.min_win_rate = min_win_rate
        self.max_drawdown = max_drawdown
        self.min_expectancy = min_expectancy
        self.min_profit_factor = min_profit_factor
        self.min_sharpe = min_sharpe
        self.overfit_wr = overfit_wr_threshold
        self.overfit_sharpe = overfit_sharpe_threshold

    def screen(self, results: list[BacktestResult]) -> list[ScreeningResult]:
        """对所有回测结果进行3层筛选，返回按 rank_score 降序排列的结果"""
        screened = []
        for r in results:
            if r.error is not None:
                continue
            sr = ScreeningResult(
                strategy_id=r.strategy_id,
                symbol=r.symbol,
                mechanism=r.mechanism,
                total_trades=r.total_trades,
                win_rate=r.win_rate,
                expectancy=r.expectancy,
                profit_factor=r.profit_factor,
                sharpe=r.sharpe,
                calmar=r.calmar,
                max_drawdown=r.max_drawdown,
                total_return=r.total_return,
                is_baseline=r.is_baseline,
            )

            # Layer 1: 硬性阈值
            sr.passed_layer1 = (
                r.total_trades >= self.min_trades
                and r.win_rate >= self.min_win_rate
                and r.max_drawdown <= self.max_drawdown
            )

            # Layer 2: 质量过滤（仅对通过 Layer 1 的策略）
            if sr.passed_layer1:
                sr.passed_layer2 = (
                    r.expectancy >= self.min_expectancy
                    and r.profit_factor >= self.min_profit_factor
                    and r.sharpe >= self.min_sharpe
                )

            # Layer 3: 过拟合检测
            if r.win_rate > self.overfit_wr and r.sharpe > self.overfit_sharpe:
                sr.overfit_flag = True

            # 综合评分 = Sharpe * 0.4 + Expectancy * 0.3 + Calmar * 0.3
            sr.rank_score = (
                r.sharpe * 0.4
                + r.expectancy * 0.3
                + r.calmar * 0.3
            )

            screened.append(sr)

        # 按 rank_score 降序排列
        screened.sort(key=lambda x: x.rank_score, reverse=True)

        passed = sum(1 for s in screened if s.passed_layer2)
        flagged = sum(1 for s in screened if s.overfit_flag)
        logger.info("筛选完成: %d 输入, %d 通过L1+L2, %d 过拟合标记", len(screened), passed, flagged)

        return screened

    def summary(self, screened: list[ScreeningResult]) -> str:
        """生成文本摘要"""
        lines = ["=== 策略工厂筛选报告 ===", ""]
        passed = [s for s in screened if s.passed_layer2 and not s.overfit_flag]
        flagged = [s for s in screened if s.overfit_flag]
        rejected = [s for s in screened if not s.passed_layer1]

        lines.append(f"总计: {len(screened)} 策略")
        lines.append(f"通过: {len(passed)} | 过拟合标记: {len(flagged)} | 淘汰: {len(rejected)}")
        lines.append("")

        if passed:
            lines.append("--- 通过筛选（按评分排序）---")
            for s in passed:
                lines.append(
                    f"  {s.strategy_id:25s} {s.symbol:5s} "
                    f"trades={s.total_trades:4d} WR={s.win_rate:.1%} "
                    f"Sharpe={s.sharpe:.2f} Exp={s.expectancy:.2f} "
                    f"Score={s.rank_score:.2f}"
                )

        if flagged:
            lines.append("")
            lines.append("--- 过拟合标记（需人工审查）---")
            for s in flagged:
                lines.append(
                    f"  {s.strategy_id:25s} {s.symbol:5s} "
                    f"WR={s.win_rate:.1%} Sharpe={s.sharpe:.2f} [OVERFIT]"
                )

        return "\n".join(lines)

    # ------------------------------------------------------------------
    # Walk-Forward Validation
    # ------------------------------------------------------------------

    def walk_forward_check(
        self, is_results: list[BacktestResult], oos_results: list[BacktestResult],
        degradation_threshold: float = 2.0,
    ) -> dict[str, dict]:
        """
        比较 IS（样本内）与 OOS（样本外）指标，标记降级严重的策略。

        Args:
            is_results: 样本内回测结果
            oos_results: 样本外回测结果
            degradation_threshold: IS/OOS Sharpe 比值超过此值则标记

        Returns:
            {strategy_id: {"is_sharpe", "oos_sharpe", "ratio", "flagged"}}
        """
        is_map = {(r.strategy_id, r.symbol): r for r in is_results}
        oos_map = {(r.strategy_id, r.symbol): r for r in oos_results}

        wf_results = {}
        for key, is_r in is_map.items():
            oos_r = oos_map.get(key)
            if oos_r is None:
                continue
            sid = is_r.strategy_id
            is_sharpe = is_r.sharpe
            oos_sharpe = oos_r.sharpe if oos_r.sharpe != 0 else 0.001
            ratio = is_sharpe / oos_sharpe if oos_sharpe > 0 else float('inf')

            wf_results[f"{sid}_{is_r.symbol}"] = {
                "strategy_id": sid,
                "symbol": is_r.symbol,
                "is_sharpe": is_sharpe,
                "oos_sharpe": oos_r.sharpe,
                "ratio": ratio,
                "flagged": ratio > degradation_threshold or oos_sharpe <= 0,
            }

        flagged = sum(1 for v in wf_results.values() if v["flagged"])
        logger.info("Walk-Forward: %d 策略, %d 标记降级", len(wf_results), flagged)
        return wf_results
