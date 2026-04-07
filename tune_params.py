"""
tune_params.py — 策略参数扫描工具

用法：
    python tune_params.py --strategy vwap_revert --symbol MES --start 2025-06-01 --end 2026-03-01
    python tune_params.py --strategy orb --symbol MES --start 2025-06-01 --end 2026-03-01

自动扫描预定义的参数组合，输出对比表格，找出最优参数。
"""
from __future__ import annotations

import argparse
import copy
import itertools
import logging
import sys
from pathlib import Path
from queue import Queue

import yaml

logging.basicConfig(
    level=logging.WARNING,  # 扫描时只显示警告以上
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%H:%M:%S",
    handlers=[logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger("tune_params")
logger.setLevel(logging.INFO)


# =========================================================================
# 参数网格定义
# =========================================================================

VWAP_GRID = {
    "stop_band_mult": [0.6, 1.0, 1.5, 2.0, 3.0, 4.0],
    "z_entry":        [1.5, 2.0, 2.5],
    "std_lookback":   [15, 20, 30],
}

ORB_GRID = {
    "orb_window_minutes":    [15, 30, 45],
    "partial_tp_risk_ratio": [1.5, 2.0, 2.5],
    "breakout_buffer_pct":   [0.05, 0.08, 0.12],
    "stop_fraction_width":   [0.4, 0.5, 0.6],
}

# ORB 股票版：更宽止损/止盈，适合高波动标的
ORB_STOCK_GRID = {
    "orb_window_minutes":    [15, 30, 45],
    "partial_tp_risk_ratio": [2.0, 3.0, 4.0],
    "breakout_buffer_pct":   [0.08, 0.12, 0.18],
    "stop_fraction_width":   [0.6, 0.8, 1.0],
}

SWING_REVERT_GRID = {
    "rsi_oversold":    [20, 25, 30],
    "rsi_overbought":  [70, 75, 80],
    "tp_rr_ratio":     [2.0, 3.0, 4.0],
    "bb_std":          [1.8, 2.0, 2.2],
}

# TrendMomentum 网格：探索 ADX 阈值、止损倍数、持仓天数上限
# adx_min 越小 → 信号更多但质量下降；越大 → 信号更少但更强趋势
# atr_stop_mult：日线 ATR 止损倍数，越大止损越宽（抗波动）
# max_hold_days：时间止损，超过天数强制平仓
TREND_MOMENTUM_GRID = {
    "adx_min":       [15, 20, 25, 30],
    "atr_stop_mult": [1.0, 1.5, 2.0],
    "max_hold_days": [7, 10, 15],
}

# Gap Fill 网格：探索最优盈亏比设置
# 核心问题：盘内填充率 ~37%，需要 R:R > 1.70 才能盈利
# tp_fill/stop_extend = R:R 比值：
#   40/40=1.0（亏）, 50/33=1.5（盈亏线）, 60/30=2.0（正期望）, 75/25=3.0（高期望但低胜率）
GAP_FILL_GRID = {
    "tp_fill_pct":      [40.0, 50.0, 60.0, 75.0, 90.0],
    "stop_extend_pct":  [25.0, 33.0, 40.0, 50.0],
    "min_gap_pct":      [0.2, 0.3, 0.5],
}


def load_yaml(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f)


def flatten_strategy_config(cfg: dict) -> dict:
    flat: dict = {}
    for key, value in cfg.items():
        if isinstance(value, dict):
            flat.update(value)
        else:
            flat[key] = value
    return flat


def run_trend_momentum_single(
    symbols: list[str],
    start: str,
    end: str | None,
    config: dict,
    strat_params: dict,
) -> dict:
    """
    运行单次 TrendMomentum 多标的回测，返回绩效指标 dict。
    专用函数，处理多标的、允许跨日持仓、股票数据库等特殊需求。
    """
    from data.historical_handler import HistoricalDataHandler
    from execution.simulated_execution import SimulatedExecutionHandler
    from risk.risk_manager import BasicRiskManager
    from portfolio.portfolio import BasicPortfolio
    from backtest.engine import BacktestEngine
    from strategies.trend_momentum import TrendMomentumStrategy

    queue = Queue()

    data_handler = HistoricalDataHandler(
        symbols=symbols,
        timeframe=strat_params.get("timeframe", "1hour"),
        event_queue=queue,
        config=config,
        start=start,
        end=end,
        is_futures=False,  # 股票
    )

    if data_handler.total_bars == 0:
        return {"error": "no_data"}

    execution = SimulatedExecutionHandler(
        event_queue=queue,
        config=config,
        initial_equity=config["account"]["initial_equity"],
    )
    execution.connect()

    risk_mgr = BasicRiskManager(
        event_queue=queue,
        config=config,
        execution_handler=execution,
    )

    portfolio = BasicPortfolio(
        initial_equity=config["account"]["initial_equity"],
        config=config,
        risk_manager=risk_mgr,
        execution_handler=execution,
    )

    strategy = TrendMomentumStrategy(symbols=symbols, event_queue=queue, params=strat_params)

    engine = BacktestEngine(
        data_handler=data_handler,
        strategies=[strategy],
        risk_manager=risk_mgr,
        execution_handler=execution,
        portfolio=portfolio,
        show_progress=False,
        allow_overnight=True,  # 中线策略：允许跨日持仓
    )

    engine.run()
    return portfolio.get_performance_stats()


def run_single_backtest(
    strategy_name: str,
    symbol: str,
    start: str,
    end: str | None,
    config: dict,
    strat_params: dict,
) -> dict:
    """运行单次回测，返回绩效指标 dict"""
    from data.historical_handler import HistoricalDataHandler
    from execution.simulated_execution import SimulatedExecutionHandler
    from risk.risk_manager import BasicRiskManager
    from portfolio.portfolio import BasicPortfolio
    from backtest.engine import BacktestEngine

    queue = Queue()
    symbols = [symbol]

    data_handler = HistoricalDataHandler(
        symbols=symbols,
        timeframe=strat_params.get("timeframe", "1min"),
        event_queue=queue,
        config=config,
        start=start,
        end=end,
        is_futures=strat_params.get("_is_futures", True),
    )

    if data_handler.total_bars == 0:
        return {"error": "no_data"}

    execution = SimulatedExecutionHandler(
        event_queue=queue,
        config=config,
        initial_equity=config["account"]["initial_equity"],
    )
    execution.connect()

    risk_mgr = BasicRiskManager(
        event_queue=queue,
        config=config,
        execution_handler=execution,
    )

    portfolio = BasicPortfolio(
        initial_equity=config["account"]["initial_equity"],
        config=config,
        risk_manager=risk_mgr,
        execution_handler=execution,
    )

    # 构建策略
    if strategy_name == "orb":
        from strategies.orb import ORBStrategy
        strategy = ORBStrategy(symbols=symbols, event_queue=queue, params=strat_params)
    elif strategy_name == "vwap_revert":
        from strategies.vwap_revert import VWAPRevertStrategy
        strategy = VWAPRevertStrategy(symbols=symbols, event_queue=queue, params=strat_params)
    elif strategy_name == "swing_revert":
        from strategies.swing_revert import SwingRevertStrategy
        strategy = SwingRevertStrategy(symbols=symbols, event_queue=queue, params=strat_params)
    elif strategy_name == "gap_fill":
        from strategies.gap_fill import GapFillStrategy
        strategy = GapFillStrategy(symbols=symbols, event_queue=queue, params=strat_params)
    else:
        return {"error": f"unknown_strategy: {strategy_name}"}

    engine = BacktestEngine(
        data_handler=data_handler,
        strategies=[strategy],
        risk_manager=risk_mgr,
        execution_handler=execution,
        portfolio=portfolio,
        show_progress=False,
    )

    engine.run()
    return portfolio.get_performance_stats()


def run_grid_search(
    strategy_name: str,
    symbol: str,
    start: str,
    end: str | None,
    config: dict,
    base_params: dict,
    grid: dict,
    symbols: list[str] | None = None,
) -> list[dict]:
    """
    网格搜索，返回所有结果。
    trend_momentum 时传入 symbols（多标的列表），其余策略传入 symbol（单标的）。
    """
    keys = list(grid.keys())
    values = list(grid.values())
    combos = list(itertools.product(*values))
    total = len(combos)

    if strategy_name == "trend_momentum":
        logger.info("策略=%s | 标的数=%d | 参数网格: %s | 总组合数: %d",
                    strategy_name, len(symbols or []), keys, total)
    else:
        logger.info("策略=%s | 参数网格: %s | 总组合数: %d", strategy_name, keys, total)

    results = []
    for i, combo in enumerate(combos, 1):
        # 复制基准参数，覆盖当前组合
        params = dict(base_params)
        param_dict = {}
        for k, v in zip(keys, combo):
            params[k] = v
            param_dict[k] = v

        logger.info("[%d/%d] %s", i, total, param_dict)

        try:
            if strategy_name == "trend_momentum":
                stats = run_trend_momentum_single(symbols or [], start, end, config, params)
            else:
                stats = run_single_backtest(strategy_name, symbol, start, end, config, params)
        except Exception as e:
            logger.error("  回测出错: %s", e)
            stats = {"error": str(e)}

        result = {**param_dict, **stats}
        results.append(result)

        # 实时打印核心指标
        if "error" not in stats:
            logger.info(
                "  → 收益=%.2f%% MDD=%.2f%% 胜率=%.1f%% PF=%.2f 交易=%d",
                stats.get("total_return", 0) * 100,
                stats.get("max_drawdown", 0) * 100,
                stats.get("win_rate", 0) * 100,
                stats.get("profit_factor", 0),
                stats.get("total_trades", 0),
            )

    return results


def print_results_table(results: list[dict], grid_keys: list[str]) -> None:
    """打印结果排行表（按总收益排序）"""
    valid = [r for r in results if "error" not in r]
    if not valid:
        logger.warning("没有有效结果")
        return

    valid.sort(key=lambda r: r.get("total_return", -999), reverse=True)

    # 表头
    header_parts = grid_keys + ["收益%", "MDD%", "胜率%", "PF", "Sharpe", "交易数", "均PnL"]
    header = " | ".join(f"{h:>10}" for h in header_parts)
    print("\n" + "=" * len(header))
    print(header)
    print("-" * len(header))

    for r in valid:
        parts = []
        for k in grid_keys:
            parts.append(f"{r[k]:>10}")
        parts.append(f"{r.get('total_return', 0) * 100:>10.2f}")
        parts.append(f"{r.get('max_drawdown', 0) * 100:>10.2f}")
        parts.append(f"{r.get('win_rate', 0) * 100:>10.1f}")
        parts.append(f"{r.get('profit_factor', 0):>10.2f}")
        parts.append(f"{r.get('sharpe_ratio', 0):>10.3f}")
        parts.append(f"{r.get('total_trades', 0):>10d}")
        parts.append(f"{r.get('avg_trade_pnl', 0):>10.2f}")
        print(" | ".join(parts))

    print("=" * len(header))

    # 最优参数
    best = valid[0]
    print(f"\n🏆 最优参数组合:")
    for k in grid_keys:
        print(f"  {k} = {best[k]}")
    print(f"  总收益 = {best.get('total_return', 0) * 100:.2f}%")
    print(f"  最大回撤 = {best.get('max_drawdown', 0) * 100:.2f}%")
    print(f"  胜率 = {best.get('win_rate', 0) * 100:.1f}%")
    print(f"  盈亏比 = {best.get('profit_factor', 0):.2f}")


def main() -> None:
    parser = argparse.ArgumentParser(description="策略参数扫描工具")
    parser.add_argument("--strategy", required=True,
                        choices=["orb", "vwap_revert", "swing_revert", "gap_fill", "trend_momentum"])
    parser.add_argument("--symbol", default="MES")
    parser.add_argument("--symbols", default=None,
                        help="多标的列表（逗号分隔），trend_momentum 专用。留空则从 YAML stock_pool 读取")
    parser.add_argument("--start", default="2025-06-01")
    parser.add_argument("--end", default="2026-03-01")
    parser.add_argument("--is-stocks", action="store_true", help="从股票数据库读取")
    parser.add_argument("--timeframe", default=None, help="覆盖策略 timeframe，例：5min, 15min")
    parser.add_argument("--config", default="config/settings.yaml")
    parser.add_argument("--risk-config", default="config/risk.yaml")
    args = parser.parse_args()

    # 加载配置
    settings = load_yaml(args.config)
    risk_cfg = load_yaml(args.risk_config)
    config = dict(settings)
    config["contract_specs"] = risk_cfg.get("contract_specs", {})

    # trend_momentum 使用 risk_swing 风控配置节
    if args.strategy == "trend_momentum":
        if "risk_swing" not in risk_cfg:
            logger.error("config/risk.yaml 缺少 risk_swing 节，trend_momentum 需要此配置")
            return
        config["risk"] = risk_cfg.get("risk_swing", {})
    else:
        config["risk"] = risk_cfg.get("risk", {})

    strat_cfg = load_yaml(f"config/strategies/{args.strategy}.yaml")
    base_params = flatten_strategy_config(strat_cfg)

    # 注入运行时标志
    base_params["_is_futures"] = not args.is_stocks
    if args.timeframe:
        base_params["timeframe"] = args.timeframe
        logger.info("时间框架覆盖: %s", args.timeframe)

    # trend_momentum 的标的列表
    trend_symbols: list[str] = []
    if args.strategy == "trend_momentum":
        if args.symbols:
            trend_symbols = [s.strip() for s in args.symbols.split(",") if s.strip()]
        else:
            trend_symbols = base_params.get("stock_pool", [])
        if not trend_symbols:
            logger.error("trend_momentum 需要 --symbols 参数或 stock_pool 配置项")
            return
        logger.info("TrendMomentum 标的池: %d 只 | %s...", len(trend_symbols), trend_symbols[:5])

    # 选择参数网格
    if args.strategy == "vwap_revert":
        grid = VWAP_GRID
    elif args.strategy == "swing_revert":
        grid = SWING_REVERT_GRID
    elif args.strategy == "gap_fill":
        grid = GAP_FILL_GRID
    elif args.strategy == "trend_momentum":
        grid = TREND_MOMENTUM_GRID
    elif args.is_stocks:
        grid = ORB_STOCK_GRID
    else:
        grid = ORB_GRID

    grid_keys = list(grid.keys())

    results = run_grid_search(
        strategy_name=args.strategy,
        symbol=args.symbol,
        start=args.start,
        end=args.end,
        config=config,
        base_params=base_params,
        grid=grid,
        symbols=trend_symbols if args.strategy == "trend_momentum" else None,
    )

    print_results_table(results, grid_keys)

    # 保存结果到 CSV
    import csv
    if args.strategy == "trend_momentum":
        out_label = f"trend_momentum_{len(trend_symbols)}stocks"
    else:
        out_label = f"{args.strategy}_{args.symbol}"
    out_path = Path(f"results/tune_{out_label}.csv")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if results:
        fieldnames = list(results[0].keys())
        with open(out_path, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(results)
        logger.info("结果已保存: %s", out_path)


if __name__ == "__main__":
    main()
