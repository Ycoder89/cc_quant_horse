"""
run_regime_experiment.py — 市场状态过滤（MarketRegime）回测对比实验（第26天）

目的：
    验证加入 MarketRegimeClassifier 状态过滤后，VWAP 和 ORB 策略的绩效变化。
    预期效果：信号数减少，但信号质量提升（MDD 改善，PF 提升）。

实验设计：

    VWAP MES（2025-02~2026-03）：
      方案 A：基准（无过滤）
      方案 B：VIX 过滤（前日 VIX > 25，已知最优，作为对照）
      方案 C：VIX 过滤 + Regime 过滤（跳过 TRENDING_UP/DOWN/PANIC）
      方案 D：仅 Regime 过滤（纯状态过滤，独立测试有效性）

    ORB TSLA（2020-2025）：
      方案 A：基准（long_only）
      方案 B：long_only + Regime 过滤（跳过 TRENDING_DOWN + PANIC）

用法：
    conda activate quant_trading
    cd d:/Python_Projects/cc_quant_horse

    # 查看市场状态分布（不运行回测）
    python run_regime_experiment.py --show-regimes-only

    # 运行 VWAP 实验（默认）
    python run_regime_experiment.py --strategy vwap

    # 运行 ORB 实验
    python run_regime_experiment.py --strategy orb

    # 两者都运行
    python run_regime_experiment.py --strategy all

    # 自定义日期（VWAP 数据从 2025-02-03 开始）
    python run_regime_experiment.py --strategy vwap --start 2025-02-03 --end 2026-03-01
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
logger = logging.getLogger("regime_experiment")
logger.setLevel(logging.INFO)


# =============================================================================
# 工具函数
# =============================================================================

def load_yaml(path: str) -> dict:
    p = Path(path)
    if not p.exists():
        logger.error("找不到配置文件: %s", p)
        sys.exit(1)
    with open(p, encoding="utf-8") as f:
        return yaml.safe_load(f)


def flatten_config(cfg: dict) -> dict:
    flat: dict = {}
    for key, value in cfg.items():
        if isinstance(value, dict):
            flat.update(value)
        else:
            flat[key] = value
    return flat


def build_system_config(settings_path: str, risk_path: str, risk_profile: str = "risk") -> dict:
    settings = load_yaml(settings_path)
    risk_cfg  = load_yaml(risk_path)
    merged    = dict(settings)
    merged["risk"]           = risk_cfg.get("risk", {})
    merged["contract_specs"] = risk_cfg.get("contract_specs", {})
    if risk_profile == "swing" and "risk_swing" in risk_cfg:
        merged["risk"] = risk_cfg["risk_swing"]
    return merged


def calc_metrics(portfolio) -> dict:
    """从 portfolio 对象提取绩效指标"""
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
        "total_ret": total_ret, "ann_ret": ann_ret, "mdd": mdd,
        "n_trades":  n_trades,  "wr": wr,           "pf":  pf,
    }


# =============================================================================
# MarketRegime 分布展示
# =============================================================================

def show_regime_distribution(stocks_db: str, start: str, end: Optional[str]) -> dict[str, str]:
    """计算并展示市场状态分布，返回 prev_day_map 供策略使用"""
    from data.market_regime import MarketRegimeClassifier

    logger.info("计算 MarketRegime 分布（%s ~ %s）...", start, end or "最新")
    clf     = MarketRegimeClassifier(stocks_db_path=stocks_db)
    regimes = clf.compute(start="2021-01-01", end=end)   # 从2021开始保证预热
    # 只显示指定起始日期之后的
    filtered = {d: r for d, r in regimes.items() if d >= start[:10]}

    print(f"\n=== MarketRegime 分布  ({start} ~ {end or '最新'}) ===")
    clf.print_summary(filtered)

    return clf.prev_day_map(regimes)   # 返回完整 prev_day_map（含 start 前的预热数据）


# =============================================================================
# VWAP 回测
# =============================================================================

def run_vwap_backtest(strat_params: dict, config: dict, start: str, end: Optional[str],
                      symbol: str = "MES") -> Optional[object]:
    from data.historical_handler import HistoricalDataHandler
    from execution.simulated_execution import SimulatedExecutionHandler
    from risk.risk_manager import BasicRiskManager
    from portfolio.portfolio import BasicPortfolio
    from backtest.engine import BacktestEngine
    from strategies.vwap_revert import VWAPRevertStrategy

    queue = Queue()
    data_handler = HistoricalDataHandler(
        symbols=[ symbol], timeframe="1min", event_queue=queue, config=config,
        start=start, end=end, is_futures=True,
    )
    if data_handler.total_bars == 0:
        logger.error("无 %s 1min 数据，请先下载", symbol)
        return None

    execution = SimulatedExecutionHandler(queue, config, config["account"]["initial_equity"])
    execution.connect()
    risk_mgr  = BasicRiskManager(queue, config, execution)
    portfolio = BasicPortfolio(config["account"]["initial_equity"], config, risk_mgr, execution)
    strategy  = VWAPRevertStrategy([symbol], queue, strat_params)
    engine    = BacktestEngine(data_handler, [strategy], risk_mgr, execution, portfolio,
                               show_progress=False, allow_overnight=False)
    engine.run()
    return portfolio


def run_vwap_experiment(args, config: dict, stocks_db: str, regime_prev_map: dict[str, str]) -> None:
    """运行 VWAP 4方案对比"""
    from run_vwap_optimize import load_vix_prev_day_closes

    base_params = flatten_config(load_yaml("config/strategies/vwap_revert.yaml"))

    # 加载 VIX 数据
    vix_map = load_vix_prev_day_closes(stocks_db, "2013-01-01", args.end or "2030-01-01")

    variants = [
        {
            "label":  "A: 基准（无过滤）",
            "params": {**base_params, "vix_filter_threshold": None, "vix_daily_closes": {},
                       "regime_daily_map": {}, "entry_window_start": "09:30"},
        },
        {
            "label":  "B: VIX 过滤（threshold=25，已知最优）",
            "params": {**base_params, "vix_filter_threshold": 25.0, "vix_daily_closes": vix_map,
                       "regime_daily_map": {}, "entry_window_start": "09:30"},
        },
        {
            "label":  "C: Regime 过滤（仅状态过滤）",
            "params": {**base_params, "vix_filter_threshold": None, "vix_daily_closes": {},
                       "regime_daily_map": regime_prev_map,
                       "regime_skip_regimes": ["TRENDING_UP", "TRENDING_DOWN", "PANIC"],
                       "entry_window_start": "09:30"},
        },
        {
            "label":  "D: VIX + Regime 双重过滤",
            "params": {**base_params, "vix_filter_threshold": 25.0, "vix_daily_closes": vix_map,
                       "regime_daily_map": regime_prev_map,
                       "regime_skip_regimes": ["TRENDING_UP", "TRENDING_DOWN", "PANIC"],
                       "entry_window_start": "09:30"},
        },
    ]

    results = []
    for v in variants:
        print(f"  ▶ {v['label']} ...", end="", flush=True)
        portfolio = run_vwap_backtest(v["params"], config, args.vwap_start, args.end, args.symbol)
        if portfolio is None:
            results.append({"label": v["label"], "error": True})
            print("  ❌ 无数据")
            continue
        m = calc_metrics(portfolio)
        m["label"] = v["label"]
        results.append(m)
        print(f"  年化={m['ann_ret']*100:+.2f}%  MDD={m['mdd']*100:.2f}%  交易={m['n_trades']}笔")

    _print_table(results, f"VWAP {args.symbol}（{args.vwap_start} ~ {args.end or '最新'}）",
                 mdd_target=8.0)


# =============================================================================
# ORB 回测
# =============================================================================

def run_orb_backtest(strat_params: dict, config: dict, start: str, end: Optional[str]) -> Optional[object]:
    from data.historical_handler import HistoricalDataHandler
    from execution.simulated_execution import SimulatedExecutionHandler
    from risk.risk_manager import BasicRiskManager
    from portfolio.portfolio import BasicPortfolio
    from backtest.engine import BacktestEngine
    from strategies.orb import ORBStrategy

    queue = Queue()
    data_handler = HistoricalDataHandler(
        symbols=["TSLA"], timeframe="5min", event_queue=queue, config=config,
        start=start, end=end, is_futures=False,
    )
    if data_handler.total_bars == 0:
        logger.error("无 TSLA 5min 数据，请先下载")
        return None

    execution = SimulatedExecutionHandler(queue, config, config["account"]["initial_equity"])
    execution.connect()
    risk_mgr  = BasicRiskManager(queue, config, execution)
    portfolio = BasicPortfolio(config["account"]["initial_equity"], config, risk_mgr, execution)
    strategy  = ORBStrategy(["TSLA"], queue, strat_params)
    engine    = BacktestEngine(data_handler, [strategy], risk_mgr, execution, portfolio,
                               show_progress=False, allow_overnight=False)
    engine.run()
    return portfolio


def run_orb_experiment(args, config: dict, regime_prev_map: dict[str, str]) -> None:
    """运行 ORB TSLA 方案对比"""
    base_params = flatten_config(load_yaml("config/strategies/orb_tsla.yaml"))

    variants = [
        {
            "label":  "A: 基准（long_only，无状态过滤）",
            "params": {**base_params, "regime_daily_map": {}, "skip_regimes": []},
        },
        {
            "label":  "B: Regime 过滤（跳过 TRENDING_DOWN + PANIC）",
            "params": {**base_params,
                       "regime_daily_map": regime_prev_map,
                       "skip_regimes": ["TRENDING_DOWN", "PANIC"]},
        },
        {
            "label":  "C: Regime 过滤（仅跳过 PANIC）",
            "params": {**base_params,
                       "regime_daily_map": regime_prev_map,
                       "skip_regimes": ["PANIC"]},
        },
    ]

    results = []
    for v in variants:
        print(f"  ▶ {v['label']} ...", end="", flush=True)
        portfolio = run_orb_backtest(v["params"], config, args.orb_start, args.end)
        if portfolio is None:
            results.append({"label": v["label"], "error": True})
            print("  ❌ 无数据")
            continue
        m = calc_metrics(portfolio)
        m["label"] = v["label"]
        results.append(m)
        print(f"  年化={m['ann_ret']*100:+.2f}%  MDD={m['mdd']*100:.2f}%  交易={m['n_trades']}笔")

    _print_table(results, f"ORB TSLA（{args.orb_start} ~ {args.end or '最新'}）",
                 mdd_target=5.0)


# =============================================================================
# 打印对比表
# =============================================================================

def _print_table(results: list[dict], title: str, mdd_target: float = 8.0) -> None:
    print(f"\n{'='*76}")
    print(f"  {title}")
    print(f"{'='*76}")
    print(f"  {'方案':<46} {'总收益':>7} {'年化':>7} {'MDD':>7} {'交易':>5} {'WR':>6} {'PF':>5}")
    print(f"  {'-'*74}")

    for r in results:
        if r.get("error"):
            print(f"  {r['label']:<46} {'ERROR':>7}")
            continue
        ret  = r["total_ret"] * 100
        ann  = r["ann_ret"]   * 100
        mdd  = r["mdd"]       * 100
        nt   = r["n_trades"]
        wr   = r["wr"]        * 100
        pf   = r["pf"]
        flag = " ✅" if mdd < mdd_target else (" ⚠️" if mdd < mdd_target * 1.5 else " ❌")
        print(f"  {r['label']:<46} {ret:>6.2f}% {ann:>6.2f}% {mdd:>6.2f}%{flag} {nt:>5} {wr:>5.1f}% {pf:>5.2f}")

    print(f"{'='*76}")

    # 推荐方案
    valid = [r for r in results if not r.get("error") and r.get("total_ret", -1) > 0]
    if valid:
        best_ann = max(valid, key=lambda r: r["ann_ret"])
        best_mdd = min(valid, key=lambda r: r["mdd"])
        print(f"\n  最高年化：{best_ann['label']} → {best_ann['ann_ret']*100:+.2f}%/年")
        print(f"  最低 MDD：{best_mdd['label']} → MDD={best_mdd['mdd']*100:.2f}%")
    print()


# =============================================================================
# 主函数
# =============================================================================

def main() -> None:
    parser = argparse.ArgumentParser(description="MarketRegime 过滤对比实验")
    parser.add_argument("--strategy", default="all",
                        choices=["vwap", "orb", "all"],
                        help="运行的实验（默认 all：VWAP + ORB）")
    parser.add_argument("--show-regimes-only", action="store_true",
                        help="只展示市场状态分布，不运行回测")
    parser.add_argument("--vwap-start", default="2025-02-03",
                        help="VWAP 回测起始日期（默认 2025-02-03，MES 数据最早）")
    parser.add_argument("--orb-start",  default="2020-01-02",
                        help="ORB 回测起始日期（默认 2020-01-02，TSLA 5min 最早）")
    parser.add_argument("--end",        default=None,
                        help="回测结束日期（默认最新）")
    parser.add_argument("--symbol",     default="MES",
                        help="VWAP 期货标的（默认 MES）")
    parser.add_argument("--settings",   default="config/settings.yaml")
    parser.add_argument("--risk-config", default="config/risk.yaml")
    args = parser.parse_args()

    config    = build_system_config(args.settings, args.risk_config, risk_profile="risk")
    stocks_db = config.get("data", {}).get("stocks_db_path", "data/db/stocks_data.db")

    # ---- 1. 显示 Regime 分布 ----
    regime_prev_map = show_regime_distribution(
        stocks_db, start="2020-01-01", end=args.end
    )

    if args.show_regimes_only:
        print("（仅展示分布，不运行回测。去掉 --show-regimes-only 可运行完整实验）")
        return

    # ---- 2. VWAP 实验 ----
    if args.strategy in ("vwap", "all"):
        print(f"\n{'#'*50}")
        print(f"# VWAP 均值回归 MES — Regime 过滤实验")
        print(f"{'#'*50}")
        run_vwap_experiment(args, config, stocks_db, regime_prev_map)

    # ---- 3. ORB 实验 ----
    if args.strategy in ("orb", "all"):
        print(f"\n{'#'*50}")
        print(f"# ORB TSLA — Regime 过滤实验")
        print(f"{'#'*50}")
        run_orb_experiment(args, config, regime_prev_map)


if __name__ == "__main__":
    main()
