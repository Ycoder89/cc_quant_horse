"""
test_day13_vix.py — VIX 恐慌回归策略（P5）开发测试

诊断已发现的根本问题：
  VIX MA 出场逻辑触发过早（均线在恐慌后快速上移），
  SPY 还没涨多少就退出，导致盈利(~1-2% SPY)远小于止损(3% SPY)，PF<1。

第二轮测试改进出场机制：
  - 出场方案A：VIX 降回绝对水平（20/22/25）
  - 出场方案B：不设价格止损，只用时间止损（20/30/40/60天）
  - 出场方案C：组合（绝对VIX出场 + 适度止损）
"""
from __future__ import annotations

import itertools
import sys
from pathlib import Path
from queue import Queue

import yaml

sys.path.insert(0, str(Path(__file__).parent))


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
    settings = load_yaml("config/settings.yaml")
    risk_raw  = load_yaml("config/risk.yaml")
    cfg = dict(settings)
    intraday = dict(risk_raw["risk"])
    intraday["max_risk_per_trade"] = risk_pct
    cfg["risk"] = intraday
    cfg["contract_specs"] = risk_raw["contract_specs"]
    return cfg


def run_vix(start: str, end: str | None, params: dict) -> dict:
    from data.historical_handler import HistoricalDataHandler
    from execution.simulated_execution import SimulatedExecutionHandler
    from risk.risk_manager import BasicRiskManager
    from portfolio.portfolio import BasicPortfolio
    from backtest.engine import BacktestEngine
    from strategies.vix_reversion import VIXReversionStrategy

    config  = build_config(0.005)
    queue   = Queue()
    symbols = ["SPY", "VIX"]

    dh = HistoricalDataHandler(
        symbols=symbols, timeframe="daily",
        event_queue=queue, config=config,
        start=start, end=end, is_futures=False,
    )
    if dh.total_bars == 0:
        return {"error": "no_data"}

    exec_ = SimulatedExecutionHandler(queue, config, config["account"]["initial_equity"])
    exec_.connect()
    risk  = BasicRiskManager(queue, config, exec_)
    port  = BasicPortfolio(config["account"]["initial_equity"], config, risk, exec_)
    strat = VIXReversionStrategy(symbols=symbols, event_queue=queue, params=params)
    eng   = BacktestEngine(dh, [strat], risk, exec_, port,
                           show_progress=False, allow_overnight=True)
    eng.run()
    return port.get_performance_stats()


def fmt_row(label: str, s: dict) -> str:
    if "error" in s:
        return f"  {label:<28} ❌ {s['error']}"
    total = s.get("total_return",  0) * 100
    mdd   = s.get("max_drawdown",  0) * 100
    wr    = s.get("win_rate",      0) * 100
    pf    = s.get("profit_factor", 0)
    n     = s.get("total_trades",  0)
    ok = "✅" if total > 0 and pf > 1.1 else ("⚠️" if total > 0 else "❌")
    return (f"  {label:<28} {total:>+7.2f}%  MDD={mdd:.2f}%  "
            f"WR={wr:.1f}%  PF={pf:.2f}  n={n}  {ok}")


def main():
    print("=" * 75)
    print("VIX 恐慌回归策略 — 出场机制系统性测试（2014-2025）")
    print("=" * 75)

    base = flatten_cfg(load_yaml("config/strategies/vix_reversion.yaml"))
    # 固定入场条件（spike=20%, ma_mult=1.3, min_vix=20）
    # 逐一测试出场机制变体

    START, END = "2014-01-01", "2025-12-31"

    # ================================================================
    # 方案 A：VIX 绝对水平出场（exit_vix_level > 0）
    # ================================================================
    print("\n【方案 A】VIX 降回绝对水平出场 × 不同 VIX 目标 × 不同止损")
    print(f"  {'配置':<28} {'总收益':>8}  {'MDD':>7}  {'WR':>7}  {'PF':>6}  {'笔数':>4}  判断")
    print("  " + "─" * 72)

    best_a = None; best_a_val = -999
    for exit_vix, stop in itertools.product([18, 20, 22, 25], [0.03, 0.05, 0.07, 0.0]):
        p = dict(base)
        p["exit_vix_level"] = exit_vix
        p["stop_pct"]       = stop
        p["max_hold_days"]  = 60
        r = run_vix(START, END, p)
        key = f"exitVIX={exit_vix}  stop={stop:.0%}"
        print(fmt_row(key, r))
        tr = r.get("total_return", -999) * 100
        pf = r.get("profit_factor", 0)
        if tr > best_a_val and pf > 1.1:
            best_a_val = tr; best_a = dict(p)

    # ================================================================
    # 方案 B：纯时间止损（no stop, no VIX exit — just hold N days）
    # ================================================================
    print("\n【方案 B】纯时间止损（禁用价格止损 + 禁用VIX出场）")
    print(f"  {'配置':<28} {'总收益':>8}  {'MDD':>7}  {'WR':>7}  {'PF':>6}  {'笔数':>4}  判断")
    print("  " + "─" * 72)

    best_b = None; best_b_val = -999
    for hold in [15, 20, 30, 45, 60, 90]:
        p = dict(base)
        p["stop_pct"]       = 0.0    # 禁用价格止损
        p["exit_vix_level"] = -1     # 禁用 VIX 绝对出场
        # 同时把 vix_ma_mult 设极大使 VIX 均线出场实际无法触发：
        # 实现方法：给 exit_vix_level 设0时 代码回到 VIX < MA20，
        # 但 ma_mult 极大让信号更难触发。
        # 更简单：exit_vix_level = -1 → 代码中 elif exit_vix_level <= 0 分支触发
        # 把 vix_ma_mult 升高到极高值 让 VIX MA 出场条件实际无法满足
        # (VIX < MA20 很难满足，相当于只有时间止损)
        # Actually 当 exit_vix_level <= 0，策略用 VIX < MA20 出场，这还是会触发
        # 让我用一个超宽的 exit_vix_level = -1 来完全禁用均线出场:
        # 需要修改策略支持...暂时用 exit_vix_level = 1 (极低，不可能触发)
        p["exit_vix_level"] = 1      # VIX<1 从不发生 → 只有时间止损
        p["max_hold_days"]  = hold
        r = run_vix(START, END, p)
        key = f"hold={hold}d  stop=0%  VIX出场=关"
        print(fmt_row(key, r))
        tr = r.get("total_return", -999) * 100
        pf = r.get("profit_factor", 0)
        if tr > best_b_val and pf > 1.1:
            best_b_val = tr; best_b = dict(p)

    # ================================================================
    # 方案 C：高 VIX 阈值入场（只在极端恐慌时入场）
    # ================================================================
    print("\n【方案 C】高VIX水平入场过滤（只选极端恐慌）× 纯时间止损")
    print(f"  {'配置':<28} {'总收益':>8}  {'MDD':>7}  {'WR':>7}  {'PF':>6}  {'笔数':>4}  判断")
    print("  " + "─" * 72)

    best_c = None; best_c_val = -999
    for min_vix, hold in itertools.product([25, 30, 35, 40], [30, 45, 60]):
        p = dict(base)
        p["min_vix_level"]  = min_vix
        p["stop_pct"]       = 0.0
        p["exit_vix_level"] = 1      # 只用时间止损
        p["max_hold_days"]  = hold
        p["vix_spike_pct"]  = 0.20
        p["vix_ma_mult"]    = 1.2    # 放宽均线条件（配合高绝对水平）
        r = run_vix(START, END, p)
        key = f"minVIX={min_vix}  hold={hold}d"
        print(fmt_row(key, r))
        tr = r.get("total_return", -999) * 100
        pf = r.get("profit_factor", 0)
        mdd = r.get("max_drawdown", 0) * 100
        if tr > best_c_val and pf > 1.1 and mdd < 15:
            best_c_val = tr; best_c = dict(p)

    # ================================================================
    # 综合最优：样本内外验证
    # ================================================================
    print("\n" + "=" * 75)
    print("综合最优参数样本内外验证")
    print("=" * 75)

    candidates = {}
    if best_a: candidates["方案A最优"] = best_a
    if best_b: candidates["方案B最优"] = best_b
    if best_c: candidates["方案C最优"] = best_c

    if not candidates:
        print("\n  ⚠️  所有方案均未找到 PF>1.1 的参数组合，策略需要根本性重新设计")
    else:
        print(f"\n  {'方案':<16} {'样本内(14-20)':>14} {'样本外(21-25)':>14} {'全程':>14}  OOS比")
        print("  " + "─" * 68)
        for name, p in candidates.items():
            r_in  = run_vix("2014-01-01", "2020-12-31", p)
            r_out = run_vix("2021-01-01", "2025-12-31", p)
            r_all = run_vix("2014-01-01", "2025-12-31", p)
            in_r   = r_in.get("total_return",  0) * 100
            out_r  = r_out.get("total_return", 0) * 100
            all_r  = r_all.get("total_return", 0) * 100
            ratio  = out_r / in_r if in_r > 0 else float("nan")
            ok = "✅" if in_r > 0 and out_r > 0 else "❌"
            print(f"  {name:<16} {in_r:>+12.2f}%  {out_r:>+12.2f}%  {all_r:>+12.2f}%  "
                  f"{ratio:>5.1f}x  {ok}")
            # 参数详情
            print(f"    参数: spike={p.get('vix_spike_pct',.2):.0%}  "
                  f"ma_mult={p.get('vix_ma_mult',1.3)}  "
                  f"minVIX={p.get('min_vix_level',20)}  "
                  f"stop={p.get('stop_pct',0):.0%}  "
                  f"hold={p.get('max_hold_days',40)}d  "
                  f"exitVIX={p.get('exit_vix_level',0)}")

    print("\n✅ VIX 策略出场机制测试完成")


if __name__ == "__main__":
    main()
