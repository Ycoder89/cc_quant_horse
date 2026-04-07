"""
research/run_phase_d3_mtf_vwap.py — Phase D3: MTF VWAP（时段过滤 + 日线方向）

研究假设（来自 D1 发现）：
  - 10:30 AC(1)=-0.064、13:30 AC(1)=-0.042、15:30 AC(1)=-0.047 是均值回归最强时段
  - 在这些时段内产生的 VWAP 偏离信号，理论上质量更高
  - 日线 MA20 方向可作为多空偏向过滤（只做与趋势反向的均值回归）

验证方案（6个变体）：
  BASE : 基准 VWAP（无时段过滤，无方向过滤）
  V1   : 仅在 MR 时段（10:30~11:00, 13:30~14:00, 15:30~15:45）开新仓
  V2   : 避开 MR 时段（对照组：非均值回归时段）
  V3   : 日线 MA20 向上时只做多均值回归，MA20 向下时只做空
  V4   : MR 时段 + MA20 方向（双重过滤）
  V5   : 仅在 10:30 时段（最强 MR，AC=-0.064）

VWAP 策略模拟逻辑（简化版，忽略 Regime 过滤以单独评估 TOD 效果）：
  - 进场：|Z-score| >= 2.0，价格偏高做空/偏低做多
  - 止盈：价格回到 VWAP（Z-score ≈ 0）
  - 止损：偏离 3.0 × 滚动标准差（stop_band_mult=3.0）
  - 最多 2 次信号/天，EOD 强制平仓（15:55）
  - Z-score 的滚动标准差：30 bars 窗口

数据：SQLite MES_continuous_1_min
用法：python research/run_phase_d3_mtf_vwap.py
"""

import warnings
warnings.filterwarnings("ignore")

import sqlite3
import numpy as np
import pandas as pd
from pathlib import Path
from collections import deque

DB_PATH = Path(__file__).parent.parent / "data" / "db" / "futures_data.db"
TABLE   = "MES_continuous_1_min"
RESULTS = Path(__file__).parent.parent / "results" / "phase_d3"
RESULTS.mkdir(parents=True, exist_ok=True)

# ── 策略参数（与实盘配置对齐）──
Z_ENTRY       = 2.0
STD_LOOKBACK  = 30
STOP_MULT     = 3.0
MAX_SIGNALS   = 2
MIN_BARS      = 25
EOD_EXIT      = "15:55"
NO_ENTRY_AFTER = "15:45"

# ── MR 时段定义（D1 均值回归最强时段）──
MR_SLOTS = [
    ("10:30", "11:00"),
    ("13:30", "14:00"),
    ("15:30", "15:45"),
]

# ── 日线 MA20 数据库 ──
DB_STOCKS = Path(__file__).parent.parent / "data" / "db" / "stocks_data.db"


# ============================================================
# 1. 读取数据
# ============================================================

def load_data():
    print(f"\n📂 读取 {TABLE}...")
    con = sqlite3.connect(DB_PATH)
    df = pd.read_sql(f"""
        SELECT date, open, high, low, close, volume
        FROM {TABLE}
        ORDER BY date
    """, con, parse_dates=["date"])
    con.close()
    df["time_str"]  = df["date"].dt.strftime("%H:%M")
    df["date_only"] = df["date"].dt.date
    df["weekday"]   = df["date"].dt.weekday
    # RTH only
    df = df[(df["time_str"] >= "09:30") & (df["time_str"] <= "15:59")].copy()
    df = df.reset_index(drop=True)
    print(f"   {df['date_only'].nunique()} 交易日，{len(df):,} bars")
    return df


def load_spy_ma20():
    """
    读取 SPY 日线数据，计算 MA20，用于日线趋势方向
    返回 {date: direction}，direction=1(多/MA20上升), -1(空/MA20下降), 0(中性)
    """
    try:
        con = sqlite3.connect(DB_STOCKS)
        spy = pd.read_sql("SELECT date, close FROM SPY_1_day ORDER BY date",
                          con, parse_dates=["date"])
        con.close()
        spy["date_only"] = spy["date"].dt.date
        spy["ma20"] = spy["close"].rolling(20).mean()
        spy["ma20_prev"] = spy["ma20"].shift(1)
        spy["direction"] = np.where(spy["ma20"] > spy["ma20_prev"], 1,
                                    np.where(spy["ma20"] < spy["ma20_prev"], -1, 0))
        # 用前日方向（避免未来数据）
        spy["prev_direction"] = spy["direction"].shift(1).fillna(0).astype(int)
        return dict(zip(spy["date_only"], spy["prev_direction"]))
    except Exception as e:
        print(f"   ⚠️ 无法读取 SPY MA20: {e}，跳过 MA20 过滤变体")
        return {}


# ============================================================
# 2. 向量化 VWAP + Z-score 预计算
# ============================================================

def precompute_vwap_zscore(df: pd.DataFrame) -> pd.DataFrame:
    """
    逐日计算累计 VWAP 和 Z-score（close 偏离 VWAP 的滚动标准差归一化）
    """
    df = df.copy()
    df["vwap"]   = np.nan
    df["z_score"] = np.nan
    df["dev"]    = np.nan

    for date, day_idx in df.groupby("date_only").groups.items():
        day = df.loc[day_idx].sort_index()
        if len(day) < MIN_BARS:
            continue

        typical   = (day["high"] + day["low"] + day["close"]) / 3
        cum_vol   = day["volume"].cumsum()
        cum_tvol  = (typical * day["volume"]).cumsum()
        vwap_vals = cum_tvol / cum_vol.replace(0, np.nan)

        dev_vals  = day["close"] - vwap_vals

        # 滚动标准差（30 bars），min_periods=10
        std_vals  = dev_vals.rolling(STD_LOOKBACK, min_periods=10).std()
        z_vals    = dev_vals / std_vals.replace(0, np.nan)

        df.loc[day_idx, "vwap"]    = vwap_vals.values
        df.loc[day_idx, "dev"]     = dev_vals.values
        df.loc[day_idx, "z_score"] = z_vals.values

    return df


# ============================================================
# 3. 时段过滤辅助
# ============================================================

def in_mr_slot(time_str: str) -> bool:
    """判断是否在 MR 均值回归时段"""
    for start, end in MR_SLOTS:
        if start <= time_str <= end:
            return True
    return False


# ============================================================
# 4. 逐日逐bar 回测模拟
# ============================================================

def simulate_vwap(df: pd.DataFrame, ma20_map: dict,
                  tod_filter: str = "none",
                  direction_filter: bool = False) -> dict:
    """
    tod_filter: "none"=不过滤, "mr_only"=只在MR时段, "non_mr"=避开MR时段, "10:30_only"=只在10:30时段
    direction_filter: True=用MA20方向过滤（只做顺MA20方向的均值回归）
    """
    initial_capital = 100_000
    commission_rate = 2 * 0.62 / initial_capital  # 双边手续费

    trades = []
    equity_curve = [initial_capital]
    capital = initial_capital

    for date, day_idx in df.groupby("date_only").groups.items():
        day = df.loc[day_idx].sort_index().reset_index(drop=True)
        if len(day) < MIN_BARS:
            continue

        # MA20 方向（前日）
        ma20_dir = ma20_map.get(date, 0) if direction_filter else 0

        signals_today = 0
        position    = 0      # 0=无仓, 1=多, -1=空
        entry_price = None
        stop_price  = None
        tp_price    = None   # VWAP 止盈

        for i, row in day.iterrows():
            t = row["time_str"]

            # EOD 强制平仓
            if t >= EOD_EXIT and position != 0:
                exit_price = row["close"]
                pnl = position * (exit_price - entry_price) / entry_price - commission_rate
                trades.append({"date": date, "pnl": pnl, "exit_reason": "EOD"})
                capital += capital * pnl * 0.005
                equity_curve.append(capital)
                position = 0
                entry_price = None
                continue

            if t >= EOD_EXIT:
                continue

            z = row["z_score"]
            vwap = row["vwap"]

            if pd.isna(z) or pd.isna(vwap):
                continue

            # ── 持仓管理（止损 + 止盈） ──
            if position != 0:
                # 止损判断
                if position == 1 and row["low"] <= stop_price:
                    exit_price = stop_price
                    pnl = (exit_price - entry_price) / entry_price - commission_rate
                    trades.append({"date": date, "pnl": pnl, "exit_reason": "SL"})
                    capital += capital * pnl * 0.005
                    equity_curve.append(capital)
                    position = 0
                    entry_price = None
                    continue
                elif position == -1 and row["high"] >= stop_price:
                    exit_price = stop_price
                    pnl = (-1) * (exit_price - entry_price) / entry_price - commission_rate
                    trades.append({"date": date, "pnl": pnl, "exit_reason": "SL"})
                    capital += capital * pnl * 0.005
                    equity_curve.append(capital)
                    position = 0
                    entry_price = None
                    continue

                # 止盈判断（价格穿越 VWAP）
                tp_hit = (position == 1 and row["high"] >= vwap) or \
                         (position == -1 and row["low"] <= vwap)
                if tp_hit:
                    exit_price = vwap
                    pnl = position * (exit_price - entry_price) / entry_price - commission_rate
                    trades.append({"date": date, "pnl": pnl, "exit_reason": "TP"})
                    capital += capital * pnl * 0.005
                    equity_curve.append(capital)
                    position = 0
                    entry_price = None
                    continue

            # ── 入场条件检查 ──
            if position != 0:
                continue
            if t > NO_ENTRY_AFTER:
                continue
            if signals_today >= MAX_SIGNALS:
                continue
            if pd.isna(z) or abs(z) < Z_ENTRY:
                continue

            # ── TOD 过滤 ──
            is_mr = in_mr_slot(t)
            if tod_filter == "mr_only" and not is_mr:
                continue
            if tod_filter == "non_mr" and is_mr:
                continue
            if tod_filter == "10:30_only" and not t.startswith("10:3"):
                continue

            # ── 方向判断 ──
            raw_direction = -1 if z > 0 else 1   # 价格偏高做空，偏低做多

            # MA20 方向过滤：只做与日线趋势同向的均值回归
            # MA20 向上（多头趋势）：只做多（从 VWAP 下方反弹做多）
            # MA20 向下（空头趋势）：只做空（从 VWAP 上方回落做空）
            if direction_filter and ma20_dir != 0:
                if ma20_dir == 1 and raw_direction != 1:
                    continue   # 趋势多头期，只做多
                if ma20_dir == -1 and raw_direction != -1:
                    continue   # 趋势空头期，只做空

            # ── 入场 ──
            position = raw_direction
            entry_price = row["close"]

            # 计算止损位
            std_dev = abs(row["dev"]) / abs(z) if abs(z) > 0 else 0.001 * entry_price
            stop_price = entry_price - position * STOP_MULT * std_dev

            signals_today += 1

    # ── 绩效计算 ──
    if not trades:
        return {"n_trades": 0, "win_rate": 0, "avg_pnl_bps": 0,
                "total_ret": 0, "annual_ret": 0, "mdd": 0, "sharpe": 0}

    tdf = pd.DataFrame(trades)
    eq  = pd.Series(equity_curve)
    peak = eq.cummax()
    mdd  = ((eq - peak) / peak).min()

    total_ret  = eq.iloc[-1] / eq.iloc[0] - 1
    dates_list = df["date_only"].unique()
    n_days     = (pd.Timestamp(str(dates_list[-1])) - pd.Timestamp(str(dates_list[0]))).days
    years      = max(n_days / 365.25, 0.1)
    annual_ret = (1 + total_ret) ** (1 / years) - 1

    daily_pnl = tdf.groupby("date")["pnl"].sum()
    sharpe    = (daily_pnl.mean() / daily_pnl.std() * np.sqrt(252)
                 if daily_pnl.std() > 0 else 0)

    exit_counts = tdf["exit_reason"].value_counts().to_dict()
    win_rate    = (tdf["pnl"] > 0).mean()
    profit_factor = (tdf[tdf["pnl"] > 0]["pnl"].sum() /
                     abs(tdf[tdf["pnl"] < 0]["pnl"].sum())
                     if tdf[tdf["pnl"] < 0]["pnl"].sum() != 0 else np.inf)

    return {
        "n_trades"    : len(tdf),
        "win_rate"    : win_rate,
        "profit_factor": profit_factor,
        "avg_pnl_bps" : tdf["pnl"].mean() * 10000,
        "total_ret"   : total_ret,
        "annual_ret"  : annual_ret,
        "mdd"         : mdd,
        "sharpe"      : sharpe,
        "exit_counts" : exit_counts,
        "equity"      : eq,
        "trades"      : tdf,
    }


# ============================================================
# 5. 格式化输出
# ============================================================

def fmt(name: str, m: dict) -> str:
    if m["n_trades"] == 0:
        return f"  {name:45s}: 无交易"
    pf = m.get('profit_factor', 0)
    pf_str = f"{pf:.2f}" if pf < 99 else "∞"
    exits = m.get("exit_counts", {})
    return (f"  {name:45s}: N={m['n_trades']:3d}  "
            f"WR={m['win_rate']:.1%}  PF={pf_str}  "
            f"均值={m['avg_pnl_bps']:+.2f}bps  "
            f"年化={m['annual_ret']:+.2%}  "
            f"MDD={m['mdd']:.2%}  "
            f"Sharpe={m['sharpe']:+.2f}  "
            f"[TP:{exits.get('TP',0)} SL:{exits.get('SL',0)} EOD:{exits.get('EOD',0)}]")


# ============================================================
# 主程序
# ============================================================

def main():
    print("=" * 80)
    print("Phase D3: MTF VWAP — 时段过滤 + 日线方向对比研究")
    print("=" * 80)

    df      = load_data()
    ma20    = load_spy_ma20()
    has_ma20 = len(ma20) > 0

    print("\n⏳ 预计算 VWAP 和 Z-score（约需 30 秒）...")
    df = precompute_vwap_zscore(df)
    print(f"   完成。有效 Z-score bars：{df['z_score'].notna().sum():,}")

    # ── 信号分布分析 ──
    print("\n" + "=" * 80)
    print("【信号分布：哪个时段产生了最多 VWAP 信号？】")
    print("=" * 80)
    signals = df[df["z_score"].abs() >= Z_ENTRY].copy()
    signals["slot"] = signals["date"].dt.floor("30min").dt.strftime("%H:%M")
    slot_counts = signals.groupby("slot").agg(
        count=("z_score", "count"),
        avg_z=("z_score", lambda x: x.abs().mean()),
        pct_long=("z_score", lambda x: (x < 0).mean()),  # z<0 → 价格低 → 做多
    ).reset_index()
    slot_counts["is_mr"] = slot_counts["slot"].apply(in_mr_slot)
    print(slot_counts.to_string(index=False))

    # ── 6 个变体回测 ──
    print("\n" + "=" * 80)
    print("【6 个变体回测结果（约需 2~3 分钟）】")
    print("=" * 80)

    variants = {}
    configs = [
        ("BASE 基准（无过滤）",           "none",       False),
        ("V1 仅MR时段(10:30/13:30/15:30)", "mr_only",   False),
        ("V2 非MR时段（对照）",           "non_mr",     False),
        ("V3 MA20方向过滤",               "none",       True),
        ("V4 MR时段 + MA20方向",          "mr_only",    True),
        ("V5 仅10:30时段（最强MR）",       "10:30_only", False),
    ]

    for name, tod, dir_f in configs:
        if dir_f and not has_ma20:
            print(f"  {name:45s}: 跳过（无 SPY MA20 数据）")
            continue
        print(f"  运行 {name}...", end="", flush=True)
        m = simulate_vwap(df, ma20, tod_filter=tod, direction_filter=dir_f)
        variants[name] = m
        print(f"\r{fmt(name, m)}")

    # ── 结果比较 ──
    print("\n" + "=" * 80)
    print("【关键对比：MR时段 vs 非MR时段 vs 基准】")
    print("=" * 80)
    base = variants.get("BASE 基准（无过滤）", {})
    v1   = variants.get("V1 仅MR时段(10:30/13:30/15:30)", {})
    v2   = variants.get("V2 非MR时段（对照）", {})
    v4   = variants.get("V4 MR时段 + MA20方向", {})

    if base and v1 and v2:
        base_wr  = base.get("win_rate", 0)
        v1_wr    = v1.get("win_rate", 0)
        v2_wr    = v2.get("win_rate", 0)
        base_ann = base.get("annual_ret", 0)
        v1_ann   = v1.get("annual_ret", 0)
        v2_ann   = v2.get("annual_ret", 0)

        print(f"""
  胜率对比：
    BASE（全时段）：{base_wr:.1%}
    V1（仅MR时段）：{v1_wr:.1%}  {'↑ MR时段质量更高 ✅' if v1_wr > base_wr else '↓ MR时段质量未改善'}
    V2（非MR时段）：{v2_wr:.1%}  {'↑ 非MR意外更好' if v2_wr > base_wr else '↓ 非MR时段质量低（符合预期）'}

  年化收益对比：
    BASE：{base_ann:+.2%}
    V1：{v1_ann:+.2%}  (增量：{v1_ann-base_ann:+.2%})
    V2：{v2_ann:+.2%}  (增量：{v2_ann-base_ann:+.2%})
  """)

    # ── 最优变体逐年分析 ──
    best_name = max(variants, key=lambda k: variants[k].get("annual_ret", -999))
    best_m    = variants[best_name]
    if best_m.get("trades") is not None:
        tdf = best_m["trades"].copy()
        tdf["year"] = pd.to_datetime([str(d) for d in tdf["date"]]).year
        print(f"\n【最优变体：{best_name}】逐年绩效：")
        for yr, grp in tdf.groupby("year"):
            print(f"  {yr}: N={len(grp):3d}  WR={grp['win'].mean() if 'win' in grp.columns else (grp['pnl']>0).mean():.1%}  "
                  f"总收益={grp['pnl'].sum()*100:+.3f}%")

    # ── 与实盘 VWAP+Regime 对比 ──
    print("\n" + "=" * 80)
    print("【与实盘配置对比（供参考）】")
    print("=" * 80)
    print(f"""
  当前实盘 VWAP+Regime：年化 +3.59%，MDD=2.54%，WR=50.2%（事件驱动回测）
  本脚本基准（简化版）： 年化 {base.get('annual_ret', 0):+.2%}，MDD={base.get('mdd', 0):.2%}，WR={base.get('win_rate', 0):.1%}

  注意：简化版与实盘配置的差异来源：
    1. Regime 过滤（实盘有，本脚本无）→ 实盘减少了约40%交易量
    2. 手续费模型差异
    3. 滑点（实盘有，本脚本无）
    → 本脚本结果仅供 TOD 过滤效果对比，绝对收益数字参考意义有限
  """)

    # ── 参数敏感性：MR 时段窗口宽度 ──
    print("\n" + "=" * 80)
    print("【参数敏感性：MR 时段窗口宽度（针对10:30时段，±N分钟）】")
    print("=" * 80)
    global MR_SLOTS
    for window_label, slots in [
        ("10:30 仅1bar(10:30)",         [("10:30", "10:31")]),
        ("10:30 ±15min(10:15~10:45)",   [("10:15", "10:45")]),
        ("10:30 ±30min(10:00~11:00)",   [("10:00", "11:00")]),
        ("全3个MR时段（标准）",           [("10:30","11:00"),("13:30","14:00"),("15:30","15:45")]),
    ]:
        old_slots = MR_SLOTS
        MR_SLOTS  = slots
        m = simulate_vwap(df, ma20, tod_filter="mr_only", direction_filter=False)
        MR_SLOTS  = old_slots
        print(fmt(window_label, m))

    # ── 保存 ──
    for name, m in variants.items():
        if m.get("trades") is not None:
            safe_name = name.replace(" ", "_").replace("(", "").replace(")", "").replace("/", "-")[:30]
            m["trades"].to_csv(RESULTS / f"trades_{safe_name}.csv", index=False, encoding="utf-8-sig")

    print(f"\n✅ 结果保存至 {RESULTS}/")

    # ── 核心结论 ──
    print("\n" + "=" * 80)
    print("【Phase D3 核心结论】")
    print("=" * 80)
    best_ann = best_m.get('annual_ret', 0)
    base_ann = base.get('annual_ret', 0)
    if best_ann > base_ann + 0.005:
        rec = f"✅ TOD 过滤有效，推荐将 '{best_name}' 的逻辑写入 VWAPRevertStrategy"
    else:
        rec = "⚠️ TOD 过滤改善有限，维持现有 VWAP+Regime 配置"
    print(f"""
  最优变体：{best_name}
    年化：{best_ann:+.2%}  vs  BASE：{base_ann:+.2%}
    改善幅度：{best_ann-base_ann:+.2%}

  推荐：{rec}

  后续行动：
    - 若 MR时段过滤有效（V1>BASE）→ 在 VWAPRevertStrategy 增加 tod_filter_windows 参数
    - 若 MA20方向过滤有效（V3>BASE）→ 在 config/strategies/vwap_revert_opt.yaml 增加 ma20_filter 配置
    - 若均无效 → 维持现状，专注数据量（等 2年 MES 数据）
  """)


if __name__ == "__main__":
    main()
