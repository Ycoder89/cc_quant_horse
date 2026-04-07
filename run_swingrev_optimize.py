"""
run_swingrev_optimize.py — SwingRevert SPY 回报提升优化（第21天）

目标：年化 +0.78%（2021-2025）→ >+2%，MDD 维持 <4%
方法：对比 6 种参数组合方案

  方案 A：基准（当前配置，risk_swing=1%，tp=3.0，双向）
  方案 B：仅做多（long_only=True）
  方案 C：放宽入场（bb_std=1.8，更多信号）
  方案 D：仅做多 + 放宽入场
  方案 E：深度超卖（rsi_oversold=25，更高质量做多信号）
  方案 F：最优组合（long_only + bb_std=1.8 + rsi_oversold=25）

分析区间：2020-01-01 ~ 2025-01-01（全区间）
比较区间：2021-01-01 ~ 2025-01-01（组合分析公共区间）

用法：
    conda activate quant_trading
    cd d:/Python_Projects/cc_quant_horse
    python run_swingrev_optimize.py
    python run_swingrev_optimize.py --start 2020-01-01 --end 2025-01-01
"""
from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path
from queue import Queue
from typing import Optional

import yaml

logging.basicConfig(
    level=logging.WARNING,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%H:%M:%S",
    handlers=[logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger("swingrev_optimize")
logger.setLevel(logging.INFO)


# =============================================================================
# 配置加载
# =============================================================================

def load_yaml(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f)


def flatten_config(cfg: dict) -> dict:
    flat: dict = {}
    for key, value in cfg.items():
        if isinstance(value, dict):
            flat.update(value)
        else:
            flat[key] = value
    return flat


def build_system_config(settings_path: str, risk_path: str, risk_profile: str = "swing") -> dict:
    settings = load_yaml(settings_path)
    risk_cfg  = load_yaml(risk_path)
    _profile_map = {"risk": "risk", "swing": "risk_swing", "etf_trend": "risk_etf_trend"}
    risk_key  = _profile_map.get(risk_profile, "risk")
    merged = dict(settings)
    merged["risk"]           = risk_cfg.get(risk_key, risk_cfg.get("risk", {}))
    merged["contract_specs"] = risk_cfg.get("contract_specs", {})
    return merged


# =============================================================================
# 单次回测
# =============================================================================

def run_swingrev_backtest(
    strat_params: dict,
    config: dict,
    start: str,
    end: Optional[str],
    symbol: str = "SPY",
) -> Optional[object]:
    from data.historical_handler import HistoricalDataHandler
    from execution.simulated_execution import SimulatedExecutionHandler
    from risk.risk_manager import BasicRiskManager
    from portfolio.portfolio import BasicPortfolio
    from backtest.engine import BacktestEngine
    from strategies.swing_revert import SwingRevertStrategy

    queue = Queue()

    data_handler = HistoricalDataHandler(
        symbols     = [symbol],
        timeframe   = "15min",
        event_queue = queue,
        config      = config,
        start       = start,
        end         = end,
        is_futures  = False,
    )
    if data_handler.total_bars == 0:
        logger.error("没有 %s 15min 数据，请先下载", symbol)
        return None

    execution = SimulatedExecutionHandler(
        event_queue    = queue,
        config         = config,
        initial_equity = config["account"]["initial_equity"],
    )
    execution.connect()

    risk_mgr = BasicRiskManager(
        event_queue       = queue,
        config            = config,
        execution_handler = execution,
    )
    portfolio = BasicPortfolio(
        initial_equity    = config["account"]["initial_equity"],
        config            = config,
        risk_manager      = risk_mgr,
        execution_handler = execution,
    )
    strategy = SwingRevertStrategy(
        symbols     = [symbol],
        event_queue = queue,
        params      = strat_params,
    )
    engine = BacktestEngine(
        data_handler      = data_handler,
        strategies        = [strategy],
        risk_manager      = risk_mgr,
        execution_handler = execution,
        portfolio         = portfolio,
        show_progress     = False,
        allow_overnight   = False,
    )
    engine.run()
    return portfolio


# =============================================================================
# 绩效计算
# =============================================================================

def calc_metrics(portfolio) -> dict:
    curve = portfolio.get_equity_curve()
    if not curve:
        return {}

    stats     = portfolio.get_performance_stats()
    total_ret = stats.get("total_return", 0.0)
    mdd       = stats.get("max_drawdown", 0.0)
    n_trades  = stats.get("total_trades", 0)
    wr        = stats.get("win_rate", 0.0)
    pf        = stats.get("profit_factor", 0.0)

    ts_list = [ep.timestamp for ep in curve]
    t0, t1  = ts_list[0], ts_list[-1]
    days    = (t1.date() - t0.date()).days if hasattr(t0, "date") else (t1 - t0).days
    years   = max(days / 365.0, 1 / 365.0)
    ann_ret = (1 + total_ret) ** (1 / years) - 1

    return {
        "total_ret": total_ret,
        "ann_ret":   ann_ret,
        "mdd":       mdd,
        "n_trades":  n_trades,
        "wr":        wr,
        "pf":        pf,
    }


# =============================================================================
# 主函数
# =============================================================================

def main() -> None:
    parser = argparse.ArgumentParser(description="SwingRevert SPY 回报提升优化")
    parser.add_argument("--start",       default="2020-01-01")
    parser.add_argument("--end",         default="2025-01-01")
    parser.add_argument("--symbol",      default="SPY")
    parser.add_argument("--settings",    default="config/settings.yaml")
    parser.add_argument("--risk-config", default="config/risk.yaml")
    parser.add_argument("--strat-config",default="config/strategies/swing_revert.yaml")
    args = parser.parse_args()

    config       = build_system_config(args.settings, args.risk_config, "swing")
    base_params  = flatten_config(load_yaml(args.strat_config))

    # ---- 6 种方案 ----
    variants = [
        {
            "label": "A: 基准（双向，tp=3.0）",
            "params": {**base_params, "long_only": False},
        },
        {
            "label": "B: 仅做多（long_only）",
            "params": {**base_params, "long_only": True},
        },
        {
            "label": "C: 放宽入场（bb_std=1.8）",
            "params": {**base_params, "long_only": False, "bb_std": 1.8},
        },
        {
            "label": "D: 仅做多 + bb_std=1.8",
            "params": {**base_params, "long_only": True, "bb_std": 1.8},
        },
        {
            "label": "E: 深超卖（rsi_oversold=25）",
            "params": {**base_params, "long_only": True, "rsi_oversold": 25.0},
        },
        {
            "label": "F: 最优组合（long_only+bb1.8+rsi25）",
            "params": {**base_params, "long_only": True, "bb_std": 1.8, "rsi_oversold": 25.0},
        },
    ]

    results = []
    for v in variants:
        label  = v["label"]
        params = v["params"]
        logger.info("运行方案 %s ...", label)
        portfolio = run_swingrev_backtest(
            strat_params = params,
            config       = config,
            start        = args.start,
            end          = args.end,
            symbol       = args.symbol,
        )
        if portfolio is None:
            results.append({"label": label, "error": True})
            continue
        m = calc_metrics(portfolio)
        m["label"] = label
        results.append(m)
        logger.info(
            "  完成 | 总收益=%.2f%% | 年化=%.2f%% | MDD=%.2f%% | 交易=%d笔 | WR=%.1f%% | PF=%.2f",
            m["total_ret"] * 100, m["ann_ret"] * 100,
            m["mdd"] * 100, m["n_trades"],
            m["wr"] * 100, m["pf"],
        )

    _print_comparison(results, args.symbol, args.start, args.end)


def _print_comparison(results: list[dict], symbol: str, start: str, end: str) -> None:
    end_str = end or "最新"
    print()
    print("=" * 84)
    print(f"  SwingRevert {symbol} 回报提升优化    区间: {start} ~ {end_str}")
    print("=" * 84)
    header = f"  {'方案':<42} {'总收益':>7} {'年化':>7} {'MDD':>7} {'交易':>5} {'WR':>6} {'PF':>5}"
    print(header)
    print("  " + "-" * 80)

    for r in results:
        if r.get("error"):
            print(f"  {r['label']:<42} {'ERROR':>7}")
            continue
        total_ret = r["total_ret"] * 100
        ann_ret   = r["ann_ret"] * 100
        mdd       = r["mdd"] * 100
        n_trades  = r["n_trades"]
        wr        = r["wr"] * 100
        pf        = r["pf"]
        label     = r["label"]
        ann_flag  = " ✅" if ann_ret >= 2.0 else (" ⚠️" if ann_ret >= 1.0 else "")
        mdd_flag  = " ✅" if mdd < 4.0 else ""
        print(
            f"  {label:<42} {total_ret:>6.2f}% {ann_ret:>6.2f}%{ann_flag:<3} "
            f"{mdd:>6.2f}%{mdd_flag:<3} {n_trades:>5} {wr:>5.1f}% {pf:>5.2f}"
        )

    print("=" * 84)
    print()
    print("  目标：年化 ≥ 2.0%（✅），MDD < 4.0%（✅）")
    print()

    valid = [r for r in results if not r.get("error") and r.get("ann_ret", -1) >= 2.0]
    if valid:
        best = max(valid, key=lambda r: r["ann_ret"] / max(r["mdd"], 0.001))
        print(f"  推荐方案：{best['label']}")
        print(f"    年化={best['ann_ret']*100:.2f}% ✅  MDD={best['mdd']*100:.2f}%  交易={best['n_trades']}笔")
    else:
        valid_pos = [r for r in results if not r.get("error") and r.get("total_ret", -1) > 0]
        if valid_pos:
            best = max(valid_pos, key=lambda r: r["ann_ret"])
            print(f"  最佳方案（未达年化目标）：{best['label']}")
            print(f"    年化={best['ann_ret']*100:.2f}%  MDD={best['mdd']*100:.2f}%")
    print()


if __name__ == "__main__":
    main()
