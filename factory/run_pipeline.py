"""
factory/run_pipeline.py — 一键策略工厂全流程

用法：
    python -m factory.run_pipeline --symbols SPY,QQQ --start 2020-03-01
    python -m factory.run_pipeline --symbols SPY --start 2024-01-01 --end 2025-01-01

全流程：
    1. Registry 发现策略（20 factory + 3 baselines）
    2. BatchRunner 批量回测
    3. Screener 3层筛选
    4. Walk-Forward 检验（可选，需 --wf-split）
    5. PortfolioBuilder 组合构建
    6. BatchReporter 报告生成
"""
from __future__ import annotations

import argparse
import logging
import sys

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%H:%M:%S",
    handlers=[logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger("run_pipeline")


def main() -> None:
    parser = argparse.ArgumentParser(description="策略工厂全流程")
    parser.add_argument("--symbols", required=True,
                        help="标的列表（逗号分隔），例：SPY,QQQ")
    parser.add_argument("--start", required=True,
                        help="回测起始日期，例：2020-03-01")
    parser.add_argument("--end", default=None,
                        help="回测结束日期（默认到最新）")
    parser.add_argument("--results-dir", default="results/factory",
                        help="输出目录")
    parser.add_argument("--wf-split", default=None,
                        help="Walk-Forward 分割日期，例：2025-01-01（之前为IS，之后为OOS）")
    parser.add_argument("--max-portfolio", type=int, default=5,
                        help="组合最大策略数（默认5）")
    parser.add_argument("--max-corr", type=float, default=0.3,
                        help="组合最大相关性（默认0.3）")
    parser.add_argument("--strategy-ids", default=None,
                        help="仅运行指定策略（逗号分隔），用于调试")
    parser.add_argument("--relaxed-risk", action="store_true",
                        help="放宽风控（无连续亏损限制，无日内交易次数限制）")
    parser.add_argument("--zero-commission", action="store_true",
                        help="零佣金模式（看纯策略 alpha）")
    parser.add_argument("--long-only", action="store_true",
                        help="只做多模式（在长期牛市标的上消除空头亏损）")
    parser.add_argument("--cooldown-bars", type=int, default=0,
                        help="交易冷却期（bar数，默认0不冷却）")
    parser.add_argument("--timeframe", default=None,
                        help="覆盖所有策略的时间周期（如 15min, 1hour）")
    args = parser.parse_args()

    symbols = [s.strip() for s in args.symbols.split(",") if s.strip()]
    strategy_ids = [s.strip() for s in args.strategy_ids.split(",") if s.strip()] if args.strategy_ids else None

    # ---- Step 1: Registry ----
    from factory.registry import StrategyRegistry
    registry = StrategyRegistry()
    count = registry.discover()
    logger.info("Step 1: 发现 %d 个工厂策略", count)

    # 注册 baselines
    registry.register_baseline(
        "swing_revert_baseline", "mean_reversion",
        "SwingRevertStrategy", "strategies.swing_revert",
        "config/strategies/swing_revert.yaml",
    )
    registry.register_baseline(
        "trend_continuation_baseline", "trend",
        "TrendContinuationStrategy", "strategies.trend_continuation",
        "config/strategies/trend_continuation.yaml",
    )
    registry.register_baseline(
        "swing_trend_baseline", "trend",
        "SwingTrendStrategy", "strategies.swing_trend",
        "config/strategies/swing_trend.yaml",
    )
    logger.info("Step 1: 注册 3 个 baseline，总计 %d 个策略", len(registry))

    # ---- Step 2: Batch Runner ----
    from factory.batch_runner import BatchRunner
    runner = BatchRunner(
        registry=registry,
        symbols=symbols,
        start=args.start,
        end=args.wf_split or args.end,
        relaxed_risk=args.relaxed_risk,
        zero_commission=args.zero_commission,
        long_only=args.long_only,
        cooldown_bars=args.cooldown_bars,
        timeframe_override=args.timeframe,
    )
    logger.info("Step 2: 开始批量回测 (%d 策略 × %d 标的)", len(registry), len(symbols))
    results = runner.run_all(strategy_ids=strategy_ids)
    valid = [r for r in results if r.error is None]
    logger.info("Step 2: 完成，%d/%d 有效结果", len(valid), len(results))

    # ---- Step 3: Screener ----
    from factory.screener import Screener
    screener = Screener()
    screening = screener.screen(results)
    logger.info("Step 3: 筛选完成")
    print(screener.summary(screening))

    # ---- Step 4: Walk-Forward (可选) ----
    wf_results = None
    if args.wf_split:
        logger.info("Step 4: Walk-Forward 检验 (IS → %s, OOS %s → %s)",
                    args.wf_split, args.wf_split, args.end or "最新")
        oos_runner = BatchRunner(
            registry=registry,
            symbols=symbols,
            start=args.wf_split,
            end=args.end,
            relaxed_risk=args.relaxed_risk,
            zero_commission=args.zero_commission,
            long_only=args.long_only,
            cooldown_bars=args.cooldown_bars,
            timeframe_override=args.timeframe,
        )
        oos_results = oos_runner.run_all(strategy_ids=strategy_ids)
        wf_results = screener.walk_forward_check(results, oos_results)
        flagged = sum(1 for v in wf_results.values() if v["flagged"])
        logger.info("Step 4: WF 完成 — %d 策略, %d 标记降级", len(wf_results), flagged)
    else:
        logger.info("Step 4: 跳过 Walk-Forward（未指定 --wf-split）")

    # ---- Step 5: Portfolio Builder ----
    from factory.portfolio_builder import PortfolioBuilder
    builder = PortfolioBuilder(
        max_strategies=args.max_portfolio,
        max_correlation=args.max_corr,
    )
    portfolio = builder.build(valid)
    logger.info("Step 5: 组合构建完成")
    print(builder.summary(portfolio))

    # ---- Step 6: Reports ----
    from factory.report import BatchReporter
    reporter = BatchReporter(results_dir=args.results_dir)
    paths = reporter.generate_all(
        backtest_results=results,
        screening_results=screening,
        portfolio=portfolio,
        walk_forward=wf_results,
    )
    logger.info("Step 6: 报告生成完成")
    for name, path in paths.items():
        logger.info("  %s → %s", name, path)

    logger.info("=== 策略工厂全流程完成 ===")


if __name__ == "__main__":
    main()
