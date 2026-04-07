"""
run_sanity_check.py — 策略快速健康检查（30天回测 + 信号审查）

目的：
    每次改动策略代码或配置后，运行本脚本验证基本功能正常，
    避免等到实盘才发现 bug。

功能：
    1. 对所有已配置策略，运行最近 N 个交易日的回测（默认 45 天）
    2. 输出每个策略的信号列表（时间/标的/方向/入场价/止损）供人工复核
    3. 输出简洁绩效摘要（信号数、胜率、最终权益）
    4. 可选：只跑指定策略（--strategy）

用法：
    conda activate quant_trading
    cd d:/Python_Projects/cc_quant_horse

    # 全策略快速检查（默认 45 天）
    python run_sanity_check.py

    # 仅检查 VWAP 策略，看近 60 天
    python run_sanity_check.py --strategy vwap --days 60

    # 显示每个信号的详细信息
    python run_sanity_check.py --verbose

    # 保存信号列表到 CSV
    python run_sanity_check.py --save-signals
"""
from __future__ import annotations

import argparse
import datetime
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
logger = logging.getLogger("sanity_check")
logger.setLevel(logging.INFO)

ROOT = Path(__file__).parent


# =============================================================================
# 策略配置表（每条记录对应一个策略实例）
# =============================================================================

STRATEGY_CONFIGS = [
    {
        "key":           "vwap",
        "display":       "VWAP均值回归 (MES 1min)",
        "strategy_name": "vwap_revert",
        "config_yaml":   "config/strategies/vwap_revert_opt.yaml",
        "symbols":       ["MES"],
        "timeframe":     "1min",
        "is_futures":    True,
        "allow_overnight": False,
        "risk_profile":  "risk",
    },
    {
        "key":           "orb_tsla",
        "display":       "ORB突破 (TSLA 5min)",
        "strategy_name": "orb",
        "config_yaml":   "config/strategies/orb_tsla.yaml",
        "symbols":       ["TSLA"],
        "timeframe":     "5min",
        "is_futures":    False,
        "allow_overnight": False,
        "risk_profile":  "risk",
    },
    {
        "key":           "trend_momentum",
        "display":       "TrendMomentum (云安全芯片 1H)",
        "strategy_name": "trend_momentum",
        "config_yaml":   "config/strategies/trend_momentum.yaml",
        "symbols":       None,          # 从 YAML stock_pool 读取
        "timeframe":     "1hour",
        "is_futures":    False,
        "allow_overnight": True,
        "risk_profile":  "swing",
        "extra_warmup_days": 80,        # EMA50 日线需要50个交易日warmup (~70日历天)
    },
    {
        "key":           "high_52w",
        "display":       "High52W (云安全芯片 1H)",
        "strategy_name": "high_52w",
        "config_yaml":   "config/strategies/high_52w.yaml",
        "symbols":       None,          # 从 YAML stock_pool 读取
        "timeframe":     "1hour",
        "is_futures":    False,
        "allow_overnight": True,
        "risk_profile":  "swing",
        "extra_warmup_days": 400,       # 252日线warmup需要~365日历天，额外补400天
    },
    {
        "key":           "swing_revert",
        "display":       "SwingRevert (SPY 15min)",
        "strategy_name": "swing_revert",
        "config_yaml":   "config/strategies/swing_revert.yaml",
        "symbols":       ["SPY"],
        "timeframe":     "15min",
        "is_futures":    False,
        "allow_overnight": False,
        "risk_profile":  "swing",
    },
    {
        "key":           "vix_reversion",
        "display":       "VIX恐慌回归 (SPY 日线)",
        "strategy_name": "vix_reversion",
        "config_yaml":   "config/strategies/vix_reversion.yaml",
        "symbols":       ["SPY", "VIX"],
        "timeframe":     "daily",
        "is_futures":    False,
        "allow_overnight": True,
        "risk_profile":  "risk",
        "allow_zero_signals": True,     # 事件驱动策略：45天内无VIX急刺是正常的
    },
    {
        "key":           "trend_cont_tsla",
        "display":       "TrendContinuation 尾盘趋势 (TSLA 5min)",
        "strategy_name": "trend_continuation_tsla",
        "config_yaml":   "config/strategies/trend_continuation_tsla_5min.yaml",
        "symbols":       ["TSLA"],
        "timeframe":     "5min",
        "is_futures":    False,
        "allow_overnight": False,
        "risk_profile":  "risk",
    },
    {
        "key":           "trend_cont_amd",
        "display":       "TrendContinuation 尾盘趋势 (AMD 5min)",
        "strategy_name": "trend_continuation_amd",
        "config_yaml":   "config/strategies/trend_continuation_amd_5min.yaml",
        "symbols":       ["AMD"],
        "timeframe":     "5min",
        "is_futures":    False,
        "allow_overnight": False,
        "risk_profile":  "risk",
    },
    {
        "key":           "vrs",
        "display":       "VRS 波动率状态切换 (5只股票 1H)",
        "strategy_name": "vrs",
        "config_yaml":   "config/strategies/vrs.yaml",
        "symbols":       None,          # 从 YAML stock_pool 读取
        "timeframe":     "1hour",
        "is_futures":    False,
        "allow_overnight": True,
        "risk_profile":  "swing",
        "extra_warmup_days": 80,        # 315根1H≈48交易日≈68日历天，额外补80天
    },
]


# =============================================================================
# 配置加载工具
# =============================================================================

def load_yaml(path: str) -> dict:
    p = ROOT / path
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


def build_system_config(risk_profile: str = "risk") -> dict:
    settings = load_yaml("config/settings.yaml")
    risk_cfg  = load_yaml("config/risk.yaml")
    merged    = dict(settings)
    merged["risk"]           = risk_cfg.get("risk", {})
    merged["contract_specs"] = risk_cfg.get("contract_specs", {})
    # 覆盖风控配置节
    if risk_profile == "swing" and "risk_swing" in risk_cfg:
        merged["risk"] = risk_cfg["risk_swing"]
    return merged


# =============================================================================
# 策略工厂
# =============================================================================

def build_strategy(name: str, symbols: list[str], queue: Queue, params: dict):
    if name == "vwap_revert":
        from strategies.vwap_revert import VWAPRevertStrategy
        return VWAPRevertStrategy(symbols=symbols, event_queue=queue, params=params)
    if name == "orb":
        from strategies.orb import ORBStrategy
        return ORBStrategy(symbols=symbols, event_queue=queue, params=params)
    if name == "trend_momentum":
        from strategies.trend_momentum import TrendMomentumStrategy
        return TrendMomentumStrategy(symbols=symbols, event_queue=queue, params=params)
    if name == "high_52w":
        from strategies.high_52w import High52WStrategy
        return High52WStrategy(symbols=symbols, event_queue=queue, params=params)
    if name == "swing_revert":
        from strategies.swing_revert import SwingRevertStrategy
        return SwingRevertStrategy(symbols=symbols, event_queue=queue, params=params)
    if name == "vix_reversion":
        from strategies.vix_reversion import VIXReversionStrategy
        return VIXReversionStrategy(symbols=symbols, event_queue=queue, params=params)
    if name in ("trend_continuation", "trend_continuation_tsla", "trend_continuation_amd"):
        from strategies.trend_continuation import TrendContinuationStrategy
        return TrendContinuationStrategy(symbols=symbols, event_queue=queue, params=params)
    if name == "vrs":
        from strategies.vrs import VolatilityRegimeSwitchingStrategy
        return VolatilityRegimeSwitchingStrategy(symbols=symbols, event_queue=queue, params=params)
    raise ValueError(f"未知策略: {name}")


# =============================================================================
# 单策略回测
# =============================================================================

def run_one_strategy(cfg: dict, start: str, end: Optional[str]) -> Optional[dict]:
    """
    运行单个策略的回测，返回检查结果字典。
    失败时返回 None 并打印错误。
    """
    from data.historical_handler import HistoricalDataHandler
    from execution.simulated_execution import SimulatedExecutionHandler
    from risk.risk_manager import BasicRiskManager
    from portfolio.portfolio import BasicPortfolio
    from backtest.engine import BacktestEngine

    strat_params = flatten_config(load_yaml(cfg["config_yaml"]))
    system_cfg   = build_system_config(cfg["risk_profile"])

    # 股票池策略从 YAML 读取标的
    symbols = cfg["symbols"]
    if symbols is None:
        symbols = strat_params.get("stock_pool", [])
        if not symbols:
            logger.warning("[%s] 未找到 stock_pool，跳过", cfg["key"])
            return None

    queue = Queue()

    try:
        data_handler = HistoricalDataHandler(
            symbols    = symbols,
            timeframe  = cfg["timeframe"],
            event_queue = queue,
            config     = system_cfg,
            start      = start,
            end        = end,
            is_futures = cfg["is_futures"],
        )
    except Exception as e:
        return {"key": cfg["key"], "display": cfg["display"], "error": str(e)}

    if data_handler.total_bars == 0:
        return {
            "key": cfg["key"], "display": cfg["display"],
            "error": f"无数据（{symbols}，{cfg['timeframe']}，{start}~{end}）"
        }

    execution = SimulatedExecutionHandler(
        event_queue    = queue,
        config         = system_cfg,
        initial_equity = system_cfg["account"]["initial_equity"],
    )
    execution.connect()

    risk_mgr  = BasicRiskManager(
        event_queue       = queue,
        config            = system_cfg,
        execution_handler = execution,
    )
    portfolio = BasicPortfolio(
        initial_equity    = system_cfg["account"]["initial_equity"],
        config            = system_cfg,
        risk_manager      = risk_mgr,
        execution_handler = execution,
    )

    # 捕获信号（在事件队列上打 monkey patch）
    captured_signals = []
    _orig_put = queue.put

    def _capturing_put(item):
        from core.events import SignalEvent
        if isinstance(item, SignalEvent) and item.strategy and not item.strategy.startswith("eod"):
            captured_signals.append({
                "time":     str(item.timestamp)[:19],
                "symbol":   item.symbol,
                "side":     item.side.value,
                "strategy": item.strategy,
                "stop":     f"{item.stop_loss:.2f}" if item.stop_loss else "N/A",
                "tp":       f"{item.take_profit:.2f}" if item.take_profit else "N/A",
            })
        _orig_put(item)

    queue.put = _capturing_put

    strategy = build_strategy(
        cfg["strategy_name"], symbols, queue, strat_params
    )
    engine = BacktestEngine(
        data_handler      = data_handler,
        strategies        = [strategy],
        risk_manager      = risk_mgr,
        execution_handler = execution,
        portfolio         = portfolio,
        show_progress     = False,
        allow_overnight   = cfg["allow_overnight"],
    )

    try:
        engine.run()
    except Exception as e:
        return {"key": cfg["key"], "display": cfg["display"], "error": str(e)}

    # 恢复队列
    queue.put = _orig_put

    stats = portfolio.get_performance_stats()
    curve = portfolio.get_equity_curve()
    final_equity = curve[-1].equity if curve else system_cfg["account"]["initial_equity"]

    return {
        "key":               cfg["key"],
        "display":           cfg["display"],
        "error":             None,
        "n_bars":            data_handler.total_bars,
        "n_signals":         len(captured_signals),
        "n_trades":          stats.get("total_trades", 0),
        "win_rate":          stats.get("win_rate", 0.0),
        "total_return":      stats.get("total_return", 0.0),
        "final_equity":      final_equity,
        "signals":           captured_signals,
        "allow_zero_signals": cfg.get("allow_zero_signals", False),
    }


# =============================================================================
# 结果打印
# =============================================================================

def print_results(results: list[dict], verbose: bool, save_signals: bool) -> None:
    print("\n" + "=" * 72)
    print("  策略健康检查报告")
    print("=" * 72)

    all_ok = True
    for r in results:
        if r.get("error"):
            all_ok = False
            print(f"\n❌  {r['display']}")
            print(f"    错误: {r['error']}")
            continue

        n_sig   = r["n_signals"]
        n_trade = r["n_trades"]
        wr      = r["win_rate"] * 100
        ret     = r["total_return"] * 100
        allow_zero = r.get("allow_zero_signals", False)
        status  = "✅" if (n_sig > 0 or allow_zero) else "⚠️ "

        if n_sig == 0 and not allow_zero:
            all_ok = False

        print(f"\n{status} {r['display']}")
        print(f"    数据: {r['n_bars']:,} 根K线 | 信号: {n_sig} 个 | 成交: {n_trade} 笔 | "
              f"胜率: {wr:.0f}% | 收益: {ret:+.2f}%")

        if verbose and r["signals"]:
            print(f"    --- 前5个信号 ---")
            for s in r["signals"][:5]:
                print(f"    {s['time']}  {s['side']:<4}  {s['symbol']:<6}  "
                      f"stop={s['stop']}  tp={s['tp']}  [{s['strategy']}]")

        if save_signals and r["signals"]:
            _save_signals_csv(r["key"], r["signals"])

    print("\n" + "=" * 72)
    if all_ok:
        print("  ✅  所有策略检查通过（均有信号产生）")
    else:
        print("  ⚠️   部分策略异常，请检查数据或配置")
    print("=" * 72 + "\n")


def _save_signals_csv(key: str, signals: list[dict]) -> None:
    import csv
    out_dir = ROOT / "results" / "sanity_check"
    out_dir.mkdir(parents=True, exist_ok=True)
    today = datetime.date.today().isoformat()
    out_path = out_dir / f"{today}_{key}_signals.csv"
    with open(out_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=["time", "symbol", "side", "strategy", "stop", "tp"])
        writer.writeheader()
        writer.writerows(signals)
    print(f"    📁 信号已保存: {out_path.relative_to(ROOT)}")


# =============================================================================
# 主函数
# =============================================================================

def main() -> None:
    parser = argparse.ArgumentParser(
        description="策略快速健康检查（修改代码后运行，确认信号逻辑正常）"
    )
    parser.add_argument("--days",     type=int, default=45,
                        help="回测天数（默认45天，即约1.5个月历史数据）")
    parser.add_argument("--strategy", default=None,
                        choices=[c["key"] for c in STRATEGY_CONFIGS],
                        help="只检查指定策略（默认检查全部）")
    parser.add_argument("--verbose",  action="store_true",
                        help="显示每个策略的前5个信号详情")
    parser.add_argument("--save-signals", action="store_true",
                        help="将信号列表保存为 CSV（results/sanity_check/）")
    args = parser.parse_args()

    # 计算起始日期（向前多取10天余量，保证预热数据充足）
    end_dt   = datetime.date.today()
    start_dt = end_dt - datetime.timedelta(days=args.days + 10)
    start    = start_dt.isoformat()
    end      = end_dt.isoformat()

    print(f"\n🔍 策略健康检查  |  范围: {start} ~ {end}  |  天数: {args.days}天")

    # 筛选要检查的策略
    targets = STRATEGY_CONFIGS
    if args.strategy:
        targets = [c for c in STRATEGY_CONFIGS if c["key"] == args.strategy]

    results = []
    for cfg in targets:
        print(f"\n  ▶  运行 {cfg['display']} ...", end="", flush=True)
        # 有些策略需要额外 warmup 数据（如 High52W 需要 252 日线）
        extra = cfg.get("extra_warmup_days", 0)
        cfg_start = (end_dt - datetime.timedelta(days=args.days + 10 + extra)).isoformat() if extra else start
        r = run_one_strategy(cfg, cfg_start, end)
        if r is None:
            r = {"key": cfg["key"], "display": cfg["display"], "error": "运行失败"}
        status = "✅" if not r.get("error") and r.get("n_signals", 0) > 0 else "❌"
        print(f"  {status}")
        results.append(r)

    print_results(results, verbose=args.verbose, save_signals=args.save_signals)


if __name__ == "__main__":
    main()
