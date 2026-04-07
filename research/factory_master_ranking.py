"""
工厂扩展扫描 Master Ranking 分析脚本
合并多时间框架（1H / 5min）工厂扫描结果，生成综合 Sharpe 排名表

使用方式：
  python research/factory_master_ranking.py
"""
import json
import pandas as pd
from pathlib import Path
from datetime import date


def load_batch_results(results_dir: str, timeframe: str) -> pd.DataFrame:
    """加载 batch_results.json 转为 DataFrame"""
    path = Path(results_dir) / "batch_results.json"
    if not path.exists():
        print(f"[WARN] {path} 不存在，跳过")
        return pd.DataFrame()
    with open(path) as f:
        data = json.load(f)
    rows = []
    for r in data:
        if r.get("error"):
            continue
        rows.append({
            "timeframe": timeframe,
            "strategy_id": r["strategy_id"],
            "mechanism": r["mechanism"],
            "symbol": r["symbol"],
            "trades": r["total_trades"],
            "win_rate": round(r["win_rate"], 4),
            "sharpe": round(r["sharpe"], 3),
            "calmar": round(r.get("calmar", 0), 3),
            "expectancy": round(r["expectancy"], 3),
            "profit_factor": round(r["profit_factor"], 3),
            "max_dd": round(r["max_drawdown"], 3),
            "total_return": round(r["total_return"], 4),
            "is_baseline": r.get("is_baseline", False),
            "rank_score": round(
                r["sharpe"] * 0.4
                + r["expectancy"] * 0.3
                + r.get("calmar", 0) * 0.3,
                3,
            ),
        })
    return pd.DataFrame(rows)


def main():
    today = date.today().strftime("%Y-%m-%d")
    scans = [
        ("results/factory_1h_expanded",   "1H_wf"),       # IS 2024-01~2025-09, WF 验证
        ("results/factory_1h_full",        "1H_full"),     # 全历史 2022-2026, 无 WF 分割
        ("results/factory_1h_longonly",    "1H_longonly"), # 高Beta 2022-2026, 只做多
        ("results/factory_5min_expanded",  "5min"),        # 5min 全量
    ]

    dfs = []
    for results_dir, tf in scans:
        df = load_batch_results(results_dir, tf)
        if not df.empty:
            dfs.append(df)
            print(f"[{tf}] 加载 {len(df)} 条结果（含 baseline）")

    if not dfs:
        print("无结果可合并。请先运行工厂扫描。")
        return

    master = pd.concat(dfs, ignore_index=True)
    total = len(master)

    # ── 筛选标准 ──────────────────────────────────────────────
    passing = master[
        (master["sharpe"] >= 0.5)
        & (master["trades"] >= 100)
        & (master["max_dd"] <= 0.20)
    ].copy()
    passing = passing.sort_values("rank_score", ascending=False)

    out_path = f"results/factory_master_ranking_{today}.csv"
    passing.to_csv(out_path, index=False)

    # ── Top 30 排名表 ──────────────────────────────────────────
    print(f"\n{'='*90}")
    print(f"  Master Ranking  |  通过筛选：{len(passing)}/{total}  |  输出：{out_path}")
    print(f"{'='*90}")
    print(f"{'TF':12} {'Strategy':30} {'Symbol':7} {'Sharpe':7} {'Exp':6} {'WR%':6} {'Trades':7} {'MDD%':6} {'Score':7}")
    print("-" * 90)
    for _, row in passing.head(30).iterrows():
        baseline_mark = " *" if row["is_baseline"] else ""
        print(
            f"{row['timeframe']:12} {row['strategy_id']+baseline_mark:30} {row['symbol']:7} "
            f"{row['sharpe']:7.3f} {row['expectancy']:6.3f} {row['win_rate']:6.1%} "
            f"{int(row['trades']):7} {row['max_dd']:6.1%} {row['rank_score']:7.3f}"
        )
    print("（* = baseline 策略）")

    # ── 各机制通过数 ───────────────────────────────────────────
    print("\n=== 各机制 × 时间框架 通过数 ===")
    pivot = passing.groupby(["mechanism", "timeframe"]).size().unstack(fill_value=0)
    print(pivot.to_string())

    # ── 各标的最佳 1H 策略 ─────────────────────────────────────
    print("\n=== 各标的最佳 1H 策略（Top 25）===")
    is_1h = passing["timeframe"].str.startswith("1H")
    best_1h = passing[is_1h].sort_values("rank_score", ascending=False)
    best_per_sym = (
        best_1h.groupby("symbol")
        .first()
        .reset_index()
        .sort_values("sharpe", ascending=False)
    )
    for _, row in best_per_sym.head(25).iterrows():
        print(
            f"  {row['symbol']:8} × {row['strategy_id']:30}  "
            f"Sharpe={row['sharpe']:.3f}  WR={row['win_rate']:.1%}  Trades={int(row['trades'])}"
        )

    # ── 新发现（之前未扫描标的） ───────────────────────────────
    previously_scanned = {"TSLA", "NVDA", "AAPL", "QQQ", "SPY"}
    new_symbols = best_per_sym[~best_per_sym["symbol"].isin(previously_scanned)]
    if not new_symbols.empty:
        print("\n=== 新发现（首次扫描标的）===")
        for _, row in new_symbols.sort_values("sharpe", ascending=False).head(15).iterrows():
            print(
                f"  {row['symbol']:8} × {row['strategy_id']:30}  Sharpe={row['sharpe']:.3f}"
            )

    # ── Paper Testing 候选名单 ─────────────────────────────────
    print("\n=== Paper Testing 候选名单 ===")
    is_1h_mask = passing["timeframe"].str.startswith("1H")
    p1 = passing[is_1h_mask & (passing["sharpe"] >= 1.2)]
    p2 = passing[is_1h_mask & (passing["sharpe"] >= 0.8) & (passing["sharpe"] < 1.2)]
    p3 = passing[passing["timeframe"] == "5min"]
    print(f"\n  [P1] 立即候选（1H Sharpe ≥ 1.2）: {len(p1)} 个")
    for _, row in p1.sort_values("sharpe", ascending=False).head(10).iterrows():
        print(f"       {row['symbol']:8} × {row['strategy_id']:30}  Sharpe={row['sharpe']:.3f}")
    print(f"\n  [P2] 次级候选（1H Sharpe 0.8-1.2）: {len(p2)} 个")
    for _, row in p2.sort_values("sharpe", ascending=False).head(8).iterrows():
        print(f"       {row['symbol']:8} × {row['strategy_id']:30}  Sharpe={row['sharpe']:.3f}")
    print(f"\n  [P3] 5min 候选（5min Sharpe ≥ 0.8）: {len(p3)} 个")
    for _, row in p3.sort_values("sharpe", ascending=False).head(8).iterrows():
        print(f"       {row['symbol']:8} × {row['strategy_id']:30}  Sharpe={row['sharpe']:.3f}")

    print(f"\n完整结果已保存至 {out_path}")


if __name__ == "__main__":
    main()
