"""
test_day12.py — 第十二天优化测试

任务1：SwingRevert SPY 风险放大（0.5% → 1%）
  - 当前：MDD=0.98% 极低，有大量空间提高风险
  - 预期：总收益 2x，MDD ~2%

任务2：ORB 多标的扩展（COIN / AMD / NVDA）
  - 对标：TSLA ORB long_only（+4.8%/年，MDD=3.64%）
  - 使用相同 TSLA 参数（已调优：orb_window=45min, buffer=18%, long_only=True）
  - 目标：找到第2/3个有效标的
"""
from __future__ import annotations

import sys
from pathlib import Path
from queue import Queue

import yaml

sys.path.insert(0, str(Path(__file__).parent))


# ──────────────────────────────────────────────────────────
# 工具函数
# ──────────────────────────────────────────────────────────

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


def build_intraday_config(risk_pct: float = 0.005) -> dict:
    """构建日内策略 config（使用 risk 节，非 swing）"""
    settings = load_yaml("config/settings.yaml")
    risk_raw  = load_yaml("config/risk.yaml")
    cfg = dict(settings)
    intraday_risk = dict(risk_raw["risk"])
    intraday_risk["max_risk_per_trade"] = risk_pct
    cfg["risk"] = intraday_risk
    cfg["contract_specs"] = risk_raw["contract_specs"]
    return cfg


def run_swing_revert(symbols, start, end, strat_params, risk_pct=0.005) -> dict:
    from data.historical_handler import HistoricalDataHandler
    from execution.simulated_execution import SimulatedExecutionHandler
    from risk.risk_manager import BasicRiskManager
    from portfolio.portfolio import BasicPortfolio
    from backtest.engine import BacktestEngine
    from strategies.swing_revert import SwingRevertStrategy

    config = build_intraday_config(risk_pct)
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


def run_orb(symbol: str, start: str, end: str | None, strat_params: dict) -> dict:
    from data.historical_handler import HistoricalDataHandler
    from execution.simulated_execution import SimulatedExecutionHandler
    from risk.risk_manager import BasicRiskManager
    from portfolio.portfolio import BasicPortfolio
    from backtest.engine import BacktestEngine
    from strategies.orb import ORBStrategy

    config = build_intraday_config(0.005)  # ORB 保持 0.5% 风险
    queue  = Queue()
    dh = HistoricalDataHandler(
        symbols=[symbol], timeframe=strat_params.get("timeframe", "5min"),
        event_queue=queue, config=config, start=start, end=end, is_futures=False,
    )
    if dh.total_bars == 0:
        return {"error": "no_data"}

    exec_ = SimulatedExecutionHandler(queue, config, config["account"]["initial_equity"])
    exec_.connect()
    risk  = BasicRiskManager(queue, config, exec_)
    port  = BasicPortfolio(config["account"]["initial_equity"], config, risk, exec_)
    strat = ORBStrategy(symbols=[symbol], event_queue=queue, params=strat_params)
    eng   = BacktestEngine(dh, [strat], risk, exec_, port, show_progress=False, allow_overnight=False)
    eng.run()
    return port.get_performance_stats()


def fmt(s: dict) -> str:
    if "error" in s:
        return f"❌ {s['error']}"
    total = s.get("total_return", 0) * 100
    mdd   = s.get("max_drawdown", 0) * 100
    wr    = s.get("win_rate", 0) * 100
    pf    = s.get("profit_factor", 0)
    n     = s.get("total_trades", 0)
    return f"总收益={total:+.2f}%  MDD={mdd:.2f}%  WR={wr:.1f}%  PF={pf:.2f}  笔数={n}"


# ──────────────────────────────────────────────────────────
# 主程序
# ──────────────────────────────────────────────────────────

def main():
    print("=" * 70)
    print("第十二天优化测试")
    print("=" * 70)

    SR_START, SR_END   = "2020-01-01", "2025-12-31"
    ORB_START, ORB_END = "2020-01-01", "2025-12-31"

    sr_params  = flatten_cfg(load_yaml("config/strategies/swing_revert.yaml"))
    orb_params = flatten_cfg(load_yaml("config/strategies/orb_tsla.yaml"))

    # ============================================================
    # 测试一：SwingRevert SPY 风险放大
    # ============================================================
    print("\n" + "─" * 70)
    print("【测试一】SwingRevert SPY 风险放大（0.5% vs 1.0%）")
    print(f"区间：{SR_START} ~ {SR_END}")
    print("─" * 70)

    print("\n▶ 运行 SPY 0.5% 风险（基准）...", flush=True)
    r_sr_05 = run_swing_revert(["SPY"], SR_START, SR_END, sr_params, risk_pct=0.005)
    print(f"  SPY 0.5%: {fmt(r_sr_05)}")

    print("\n▶ 运行 SPY 1.0% 风险...", flush=True)
    r_sr_10 = run_swing_revert(["SPY"], SR_START, SR_END, sr_params, risk_pct=0.010)
    print(f"  SPY 1.0%: {fmt(r_sr_10)}")

    if "error" not in r_sr_05 and "error" not in r_sr_10:
        t05 = r_sr_05.get("total_return", 0) * 100
        t10 = r_sr_10.get("total_return", 0) * 100
        m05 = r_sr_05.get("max_drawdown", 0) * 100
        m10 = r_sr_10.get("max_drawdown", 0) * 100
        print(f"\n  增益：总收益 {t05:+.2f}% → {t10:+.2f}% ({t10/t05:.2f}x 倍数)")
        print(f"  代价：MDD {m05:.2f}% → {m10:.2f}%")

    # ============================================================
    # 测试二：ORB 多标的扩展
    # ============================================================
    print("\n" + "─" * 70)
    print("【测试二】ORB 多标的扩展（TSLA 基准 vs COIN / AMD / NVDA）")
    print(f"参数：ORB窗口=45min, buffer=18%, long_only=True, stop=0.8×, TP=3.0×R")
    print(f"区间：{ORB_START} ~ {ORB_END}")
    print("─" * 70)

    orb_symbols = ["TSLA", "COIN", "AMD", "NVDA", "SMCI"]
    orb_results = {}

    for sym in orb_symbols:
        print(f"\n▶ 运行 ORB {sym}...", flush=True)
        r = run_orb(sym, ORB_START, ORB_END, orb_params)
        orb_results[sym] = r
        print(f"  {sym}: {fmt(r)}")

    # ── 汇总表 ──────────────────────────────────────────────────
    print("\n" + "=" * 70)
    print("【汇总】ORB 各标的对比")
    print("─" * 70)
    print(f"  {'标的':<8} {'总收益':>8} {'MDD':>8} {'WR':>7} {'PF':>6} {'笔数':>6}  判断")
    print("  " + "-" * 62)
    for sym, s in orb_results.items():
        if "error" in s:
            print(f"  {sym:<8} ❌ {s['error']}")
            continue
        total = s.get("total_return", 0) * 100
        mdd   = s.get("max_drawdown", 0) * 100
        wr    = s.get("win_rate", 0) * 100
        pf    = s.get("profit_factor", 0)
        n     = s.get("total_trades", 0)
        ok = "✅" if total > 0 and pf > 1.1 else ("⚠️" if total > 0 else "❌")
        print(f"  {sym:<8} {total:>+7.2f}% {mdd:>7.2f}% {wr:>6.1f}% {pf:>5.2f} {n:>6}  {ok}")

    print("\n✅ 第十二天测试完成")


if __name__ == "__main__":
    main()
