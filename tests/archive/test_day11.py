"""
test_day11.py — 第十一天优化测试

任务1：TrendMomentum 风险放大对比
  - 当前：max_risk_per_trade = 0.5%
  - 测试：max_risk_per_trade = 1.0%
  - 预期：年化 ~+2% → ~+4%，MDD 同比增加

任务2：SwingRevert 多标的扩展
  - 当前：SPY 15min（+0.44%/年）
  - 新增：QQQ 15min、IWM 15min
  - 目标：找出哪些标的也适合均值回归策略
"""
from __future__ import annotations

import copy
import sys
from pathlib import Path
from queue import Queue

import yaml

sys.path.insert(0, str(Path(__file__).parent))

# ============================================================
# 工具函数
# ============================================================

def load_yaml(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f)


def flatten_cfg(cfg: dict) -> dict:
    flat: dict = {}
    for key, value in cfg.items():
        if isinstance(value, dict):
            flat.update(value)
        else:
            flat[key] = value
    return flat


def build_config(risk_pct: float = 0.005) -> dict:
    """构建完整 config，支持覆盖单笔风险"""
    settings = load_yaml("config/settings.yaml")
    risk_raw  = load_yaml("config/risk.yaml")
    cfg = dict(settings)
    # 使用 risk_swing 节（中线策略）
    swing_risk = dict(risk_raw["risk_swing"])
    swing_risk["max_risk_per_trade"] = risk_pct
    cfg["risk"] = swing_risk
    cfg["contract_specs"] = risk_raw["contract_specs"]
    return cfg


def run_trend_momentum(
    symbols: list[str],
    start: str,
    end: str | None,
    risk_pct: float,
    strat_params: dict,
) -> dict:
    """运行单次 TrendMomentum 回测"""
    from data.historical_handler import HistoricalDataHandler
    from execution.simulated_execution import SimulatedExecutionHandler
    from risk.risk_manager import BasicRiskManager
    from portfolio.portfolio import BasicPortfolio
    from backtest.engine import BacktestEngine
    from strategies.trend_momentum import TrendMomentumStrategy

    config = build_config(risk_pct)
    queue  = Queue()

    dh = HistoricalDataHandler(
        symbols=symbols, timeframe=strat_params.get("timeframe", "1hour"),
        event_queue=queue, config=config, start=start, end=end, is_futures=False,
    )
    if dh.total_bars == 0:
        return {"error": "no_data"}

    exec_ = SimulatedExecutionHandler(queue, config, config["account"]["initial_equity"])
    exec_.connect()
    risk  = BasicRiskManager(queue, config, exec_)
    port  = BasicPortfolio(config["account"]["initial_equity"], config, risk, exec_)
    strat = TrendMomentumStrategy(symbols=symbols, event_queue=queue, params=strat_params)
    eng   = BacktestEngine(dh, [strat], risk, exec_, port, show_progress=False, allow_overnight=True)
    eng.run()
    return port.get_performance_stats()


def run_swing_revert(
    symbols: list[str],
    start: str,
    end: str | None,
    strat_params: dict,
) -> dict:
    """运行单次 SwingRevert 回测（支持多标的）"""
    from data.historical_handler import HistoricalDataHandler
    from execution.simulated_execution import SimulatedExecutionHandler
    from risk.risk_manager import BasicRiskManager
    from portfolio.portfolio import BasicPortfolio
    from backtest.engine import BacktestEngine
    from strategies.swing_revert import SwingRevertStrategy

    config = build_config(0.005)  # SwingRevert 保持 0.5% 风险
    queue  = Queue()

    dh = HistoricalDataHandler(
        symbols=symbols, timeframe=strat_params.get("timeframe", "15min"),
        event_queue=queue, config=config, start=start, end=end, is_futures=False,
    )
    if dh.total_bars == 0:
        return {"error": "no_data"}

    exec_ = SimulatedExecutionHandler(queue, config, config["account"]["initial_equity"])
    exec_.connect()
    risk  = BasicRiskManager(queue, config, exec_)
    port  = BasicPortfolio(config["account"]["initial_equity"], config, risk, exec_)
    strat = SwingRevertStrategy(symbols=symbols, event_queue=queue, params=strat_params)
    eng   = BacktestEngine(dh, [strat], risk, exec_, port, show_progress=False, allow_overnight=False)
    eng.run()
    return port.get_performance_stats()


def fmt_stats(s: dict) -> str:
    if "error" in s:
        return f"❌ {s['error']}"
    total  = s.get("total_return", 0) * 100
    annual = s.get("annualized_return", 0) * 100
    mdd    = s.get("max_drawdown", 0) * 100
    wr     = s.get("win_rate", 0) * 100
    pf     = s.get("profit_factor", 0)
    n      = s.get("total_trades", 0)
    return (f"总收益={total:+.2f}%  年化={annual:+.2f}%  "
            f"MDD={mdd:.2f}%  WR={wr:.1f}%  PF={pf:.2f}  笔数={n}")


# ============================================================
# 主程序
# ============================================================

def main():
    print("=" * 70)
    print("第十一天优化测试")
    print("=" * 70)

    # ── 加载 TrendMomentum 参数 ──────────────────────────────────────────
    tm_strat_cfg = flatten_cfg(load_yaml("config/strategies/trend_momentum.yaml"))
    tm_symbols   = tm_strat_cfg.get("stock_pool", [])
    TM_START, TM_END = "2021-01-01", "2025-12-31"

    # ── 加载 SwingRevert 参数 ────────────────────────────────────────────
    sr_strat_cfg = flatten_cfg(load_yaml("config/strategies/swing_revert.yaml"))
    SR_START, SR_END = "2020-01-01", "2025-12-31"

    # ================================================================
    # 测试一：TrendMomentum 风险放大
    # ================================================================
    print("\n" + "─" * 70)
    print("【测试一】TrendMomentum 风险放大（0.5% vs 1.0%）")
    print(f"标的：{tm_symbols}")
    print(f"区间：{TM_START} ~ {TM_END}")
    print("─" * 70)

    print("\n▶ 运行 0.5% 风险（基准）...", flush=True)
    r_05 = run_trend_momentum(tm_symbols, TM_START, TM_END, 0.005, tm_strat_cfg)
    print(f"  0.5%: {fmt_stats(r_05)}")

    print("\n▶ 运行 1.0% 风险...", flush=True)
    r_10 = run_trend_momentum(tm_symbols, TM_START, TM_END, 0.010, tm_strat_cfg)
    print(f"  1.0%: {fmt_stats(r_10)}")

    if "error" not in r_05 and "error" not in r_10:
        ann_05 = r_05.get("annualized_return", 0) * 100
        ann_10 = r_10.get("annualized_return", 0) * 100
        mdd_05 = r_05.get("max_drawdown", 0) * 100
        mdd_10 = r_10.get("max_drawdown", 0) * 100
        print(f"\n  增益：年化 {ann_05:+.2f}% → {ann_10:+.2f}% ({ann_10-ann_05:+.2f}%p)")
        print(f"  代价：MDD {mdd_05:.2f}% → {mdd_10:.2f}% ({mdd_10-mdd_05:+.2f}%p)")
        ratio = ann_10 / ann_05 if ann_05 != 0 else float("inf")
        print(f"  倍数：年化倍数 = {ratio:.2f}x（理论值 = 2.0x）")

    # ================================================================
    # 测试二：SwingRevert 多标的扩展
    # ================================================================
    print("\n" + "─" * 70)
    print("【测试二】SwingRevert 多标的扩展（SPY / QQQ / IWM）")
    print(f"参数：BB({sr_strat_cfg.get('bb_period',12)},{sr_strat_cfg.get('bb_std',2.0)}) "
          f"RSI({sr_strat_cfg.get('rsi_period',12)}) "
          f"ATR止损={sr_strat_cfg.get('atr_stop_mult',1.5)}× "
          f"TP={sr_strat_cfg.get('tp_rr_ratio',3.0)}:1 "
          f"趋势过滤={sr_strat_cfg.get('trend_filter_period',50)}")
    print(f"区间：{SR_START} ~ {SR_END}")
    print("─" * 70)

    results_sr = {}
    for sym in ["SPY", "QQQ", "IWM"]:
        print(f"\n▶ 运行 {sym}...", flush=True)
        r = run_swing_revert([sym], SR_START, SR_END, sr_strat_cfg)
        results_sr[sym] = r
        print(f"  {sym}: {fmt_stats(r)}")

    # 三标的组合（共享资金池）
    print("\n▶ 运行 SPY+QQQ+IWM 组合...", flush=True)
    r_all = run_swing_revert(["SPY", "QQQ", "IWM"], SR_START, SR_END, sr_strat_cfg)
    results_sr["SPY+QQQ+IWM"] = r_all
    print(f"  组合: {fmt_stats(r_all)}")

    # ── 汇总 ────────────────────────────────────────────────────────
    print("\n" + "=" * 70)
    print("【汇总】SwingRevert 各标的对比")
    print("─" * 70)
    print(f"  {'标的':<14} {'总收益':>8} {'年化':>8} {'MDD':>8} {'WR':>7} {'PF':>6} {'笔数':>6}")
    print("  " + "-" * 62)
    for label, s in results_sr.items():
        if "error" in s:
            print(f"  {label:<14} ❌ {s['error']}")
            continue
        total  = s.get("total_return", 0) * 100
        annual = s.get("annualized_return", 0) * 100
        mdd    = s.get("max_drawdown", 0) * 100
        wr     = s.get("win_rate", 0) * 100
        pf     = s.get("profit_factor", 0)
        n      = s.get("total_trades", 0)
        print(f"  {label:<14} {total:>+7.2f}% {annual:>+7.2f}% {mdd:>7.2f}% "
              f"{wr:>6.1f}% {pf:>5.2f} {n:>6}")

    print("\n✅ 第十一天测试完成")


if __name__ == "__main__":
    main()
