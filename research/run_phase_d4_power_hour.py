"""
research/run_phase_d4_power_hour.py — Phase D4: Power Hour 动量策略

核心逻辑（来自 D1 发现）：
  - 14:30 ET 时，若价格 > 日内 VWAP → 70.4% 概率收盘继续涨
  - 14:30 ET 时，若价格 < 日内 VWAP → 仅 51.4% 概率收盘继续跌（信号弱）

策略设计：
  - 进场：14:30 bar 收盘价，判断 close vs VWAP
  - 方向：close > VWAP → 做多；close < VWAP → 做空（或跳过）
  - 出场：15:55 bar 收盘（EOD 前平仓）
  - 止损（可选）：固定比例 / ATR 倍数 / 不止损

测试方案（6个变体）：
  V1: 双向（上方做多 + 下方做空），无止损
  V2: 仅做多，无止损
  V3: 仅做多 + 跳过周四
  V4: 仅做多 + 跳过周四 + 跳过大跳空日（>0.4%）
  V5: 仅做多 + ATR(14) 动态止损
  V6: 仅做多 + 跳过周四 + ATR(14) 止损 + VWAP 偏离度过滤（偏离 > 0.1% 才入场）

数据：SQLite MES_continuous_1_min
用法：python research/run_phase_d4_power_hour.py
"""

import warnings
warnings.filterwarnings("ignore")

import sqlite3
import numpy as np
import pandas as pd
from pathlib import Path

# ============================================================
# 配置
# ============================================================
DB_PATH  = Path(__file__).parent.parent / "data" / "db" / "futures_data.db"
TABLE    = "MES_continuous_1_min"
RESULTS  = Path(__file__).parent.parent / "results" / "phase_d4"
RESULTS.mkdir(parents=True, exist_ok=True)

COMMISSION_PER_SIDE = 0.62  # MES 单边手续费 $0.62（IB 标准）
MES_POINT_VALUE     = 5.0   # MES 每点 $5

ENTRY_SLOT  = "14:30"
EXIT_SLOT   = "15:55"
ATR_PERIOD  = 14            # ATR 计算周期（天）
VWAP_MIN_DEVIATION = 0.001  # V6 过滤：VWAP 偏离至少 0.1%


# ============================================================
# 1. 读取数据
# ============================================================

def load_1min() -> pd.DataFrame:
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
    df = df[(df["time_str"] >= "09:30") & (df["time_str"] <= "15:59")].copy()
    print(f"   {df['date_only'].nunique()} 交易日，{len(df):,} bars")
    return df


# ============================================================
# 2. 逐日计算 VWAP + 日内 ATR
# ============================================================

def build_daily_features(df: pd.DataFrame) -> pd.DataFrame:
    """
    逐日计算：
    - entry_price  : 14:30 bar 收盘价
    - exit_price   : 15:55 bar 收盘价
    - vwap_at_entry: 14:30 时的日内累计 VWAP
    - day_atr5     : 5日平均日内振幅（ATR 代理）
    - gap          : 当日开盘跳空幅度
    - prev_close   : 前日收盘价
    """
    records = []

    # 日线 ATR 预计算
    grp = df.groupby("date_only")
    daily_range = pd.DataFrame({
        "day_high" : grp["high"].max(),
        "day_low"  : grp["low"].min(),
        "day_open" : grp["open"].first(),
        "day_close": grp["close"].last(),
    })
    daily_range["range_pct"] = (daily_range["day_high"] - daily_range["day_low"]) / daily_range["day_open"]
    daily_range["atr5"]      = daily_range["range_pct"].rolling(5, min_periods=3).mean()
    daily_range["prev_close"] = daily_range["day_close"].shift(1)
    daily_range["gap"]       = daily_range["day_open"] / daily_range["prev_close"] - 1

    for date, day_df in df.groupby("date_only"):
        day_df = day_df.sort_values("date").reset_index(drop=True)

        # 进场bar（14:30）
        entry_bar = day_df[day_df["time_str"] == ENTRY_SLOT]
        if entry_bar.empty:
            continue
        entry_bar = entry_bar.iloc[-1]  # 取该时段最后一根

        # 出场bar（15:55）
        exit_bar = day_df[day_df["time_str"] == EXIT_SLOT]
        if exit_bar.empty:
            continue
        exit_bar = exit_bar.iloc[-1]

        # 计算 14:30 之前（含）的日内 VWAP
        entry_idx = entry_bar.name
        bars_for_vwap = day_df.loc[:entry_idx]
        typical  = (bars_for_vwap["high"] + bars_for_vwap["low"] + bars_for_vwap["close"]) / 3
        vol_sum  = bars_for_vwap["volume"].sum()
        if vol_sum <= 0:
            continue
        vwap = (typical * bars_for_vwap["volume"]).sum() / vol_sum

        entry_price = entry_bar["close"]
        exit_price  = exit_bar["close"]

        day_info = daily_range.loc[date] if date in daily_range.index else None
        if day_info is None or pd.isna(day_info["atr5"]):
            atr5 = daily_range["range_pct"].median()
        else:
            atr5 = day_info["atr5"]

        gap     = day_info["gap"] if day_info is not None and not pd.isna(day_info.get("gap", np.nan)) else 0
        weekday = day_df["weekday"].iloc[0]

        records.append({
            "date"        : date,
            "weekday"     : weekday,
            "entry_price" : entry_price,
            "exit_price"  : exit_price,
            "vwap"        : vwap,
            "above_vwap"  : entry_price > vwap,
            "vwap_dev"    : (entry_price - vwap) / vwap,   # 正=上方，负=下方
            "gap"         : gap,
            "gap_abs"     : abs(gap),
            "atr5"        : atr5,
        })

    features = pd.DataFrame(records)
    print(f"   有效 Power Hour 日数：{len(features)}")
    return features


# ============================================================
# 3. 策略回测核心
# ============================================================

def simulate_strategy(features: pd.DataFrame,
                      long_only: bool = True,
                      skip_thursday: bool = False,
                      skip_large_gap: bool = False,
                      large_gap_threshold: float = 0.004,
                      use_atr_stop: bool = False,
                      atr_stop_mult: float = 1.5,
                      min_vwap_dev: float = 0.0,
                      df_1min: pd.DataFrame = None) -> dict:
    """
    逐日模拟 Power Hour 策略，返回绩效字典
    当 use_atr_stop=True 时需要 df_1min 逐分钟数据用于追踪止损
    """
    results = []
    initial_capital = 100_000

    for _, row in features.iterrows():
        # ---- 过滤条件 ----
        if skip_thursday and row["weekday"] == 3:
            continue
        if skip_large_gap and row["gap_abs"] > large_gap_threshold:
            continue
        if abs(row["vwap_dev"]) < min_vwap_dev:
            continue  # VWAP 偏离太小，不确定性高

        # ---- 方向判断 ----
        if row["above_vwap"]:
            direction = 1   # 做多
        elif not long_only:
            direction = -1  # 做空
        else:
            continue        # 仅做多时跳过

        entry = row["entry_price"]
        exit_ = row["exit_price"]

        # ---- 止损计算 ----
        if use_atr_stop and df_1min is not None:
            # 在 14:30~15:55 逐分钟追踪止损
            date = row["date"]
            day_bars = df_1min[
                (df_1min["date_only"] == date) &
                (df_1min["time_str"] >= "14:30") &
                (df_1min["time_str"] <= "15:59")
            ].sort_values("date")

            stop_level = entry - direction * row["atr5"] * entry * atr_stop_mult
            stopped = False
            for _, bar in day_bars.iterrows():
                if direction == 1 and bar["low"] <= stop_level:
                    exit_ = stop_level
                    stopped = True
                    break
                elif direction == -1 and bar["high"] >= stop_level:
                    exit_ = stop_level
                    stopped = True
                    break

        # ---- P&L ----
        raw_pnl_pts = direction * (exit_ - entry)           # 点数
        raw_pnl_pct = raw_pnl_pts / entry                   # 百分比（相对价格）
        commission  = 2 * COMMISSION_PER_SIDE / initial_capital  # 双边手续费占本金比例

        results.append({
            "date"      : row["date"],
            "weekday"   : row["weekday"],
            "direction" : direction,
            "entry"     : entry,
            "exit"      : exit_,
            "above_vwap": row["above_vwap"],
            "vwap_dev"  : row["vwap_dev"],
            "gap_abs"   : row["gap_abs"],
            "pnl_pct"   : raw_pnl_pct - commission,
            "win"       : raw_pnl_pct > 0,
        })

    if not results:
        return {"n_trades": 0, "total_ret": 0, "annual_ret": 0, "mdd": 0,
                "win_rate": 0, "sharpe": 0, "avg_pnl_bps": 0}

    trade_df = pd.DataFrame(results)
    trade_df = trade_df.sort_values("date").reset_index(drop=True)

    # 权益曲线（每笔交易用本金的一定比例）
    # 假设每笔交易占用资金 = 1 MES 合约（$5 × price ≈ $27,500），风险资金约 1%
    capital = initial_capital
    equity = [capital]
    for _, t in trade_df.iterrows():
        # 用本金的 0.5% 风险（与 risk.yaml 对齐），实际盈亏按比例缩放
        trade_pnl = capital * t["pnl_pct"] * 0.01  # 缩放：每笔不超过本金1%
        capital += trade_pnl
        equity.append(capital)

    eq = pd.Series(equity)
    peak = eq.cummax()
    dd   = (eq - peak) / peak
    mdd  = dd.min()

    total_ret  = eq.iloc[-1] / eq.iloc[0] - 1
    n_days     = (pd.Timestamp(str(trade_df["date"].max())) -
                  pd.Timestamp(str(trade_df["date"].min()))).days
    years      = max(n_days / 365.25, 0.1)
    annual_ret = (1 + total_ret) ** (1 / years) - 1

    daily_pnl  = trade_df["pnl_pct"]
    sharpe     = (daily_pnl.mean() / daily_pnl.std() * np.sqrt(252)
                  if daily_pnl.std() > 0 else 0)

    return {
        "n_trades"    : len(trade_df),
        "win_rate"    : trade_df["win"].mean(),
        "avg_pnl_bps" : daily_pnl.mean() * 10000,
        "total_ret"   : total_ret,
        "annual_ret"  : annual_ret,
        "mdd"         : mdd,
        "sharpe"      : sharpe,
        "trade_df"    : trade_df,
        "equity"      : eq,
    }


# ============================================================
# 4. 详细分析
# ============================================================

def detail_analysis(features: pd.DataFrame) -> None:
    """Power Hour 统计深挖"""

    day_names = {0: "周一", 1: "周二", 2: "周三", 3: "周四", 4: "周五"}
    features["weekday_name"] = features["weekday"].map(day_names)

    # 计算实际 14:30→15:55 收益（不考虑方向）
    features["ph_ret"]     = (features["exit_price"] - features["entry_price"]) / features["entry_price"]
    features["long_ret"]   = features["ph_ret"]
    features["short_ret"]  = -features["ph_ret"]

    # 做多收益（仅 above VWAP 时）
    features["long_signal_ret"] = features.apply(
        lambda r: r["long_ret"] if r["above_vwap"] else np.nan, axis=1)
    # 做空收益（仅 below VWAP 时）
    features["short_signal_ret"] = features.apply(
        lambda r: r["short_ret"] if not r["above_vwap"] else np.nan, axis=1)

    print("\n【VWAP 偏离程度分析（做多方向）】")
    features["dev_tier"] = pd.cut(features["vwap_dev"],
        bins=[-np.inf, -0.002, 0, 0.001, 0.002, 0.003, np.inf],
        labels=["<-0.2%（下方）", "-0.2%~0（下方）", "0~0.1%", "0.1~0.2%", "0.2~0.3%", ">0.3%"])
    tier_stats = features.groupby("dev_tier", observed=True).agg(
        n=("date", "count"),
        win_rate=("long_signal_ret", lambda x: (x.dropna() > 0).mean()),
        avg_ret=("long_signal_ret", lambda x: x.dropna().mean() * 10000),
    ).reset_index()
    print(tier_stats.to_string(index=False))

    print("\n【星期几 × VWAP位置 × Power Hour 胜率】")
    wd_table = features.groupby(["weekday_name", "above_vwap"])["ph_ret"].agg(
        win_rate=lambda x: (x > 0).mean(),
        avg_bps=lambda x: x.mean() * 10000,
        n="count"
    ).reset_index()
    wd_table["方向"] = wd_table["above_vwap"].map({True: "做多(上方)", False: "做空(下方)"})
    wd_table = wd_table.drop("above_vwap", axis=1)
    wd_order = ["周一", "周二", "周三", "周四", "周五"]
    wd_table["weekday_name"] = pd.Categorical(wd_table["weekday_name"], categories=wd_order, ordered=True)
    wd_table = wd_table.sort_values(["weekday_name", "方向"])
    print(wd_table[["weekday_name", "方向", "win_rate", "avg_bps", "n"]].to_string(index=False))

    print("\n【跳空大小 vs Power Hour 做多收益】")
    features["gap_tier"] = pd.cut(features["gap_abs"],
        bins=[-np.inf, 0.0005, 0.0015, 0.004, np.inf],
        labels=["超小<0.05%", "小0.05~0.15%", "中0.15~0.4%", "大>0.4%"])
    gap_stats = features[features["above_vwap"]].groupby("gap_tier", observed=True)["ph_ret"].agg(
        n="count",
        win_rate=lambda x: (x > 0).mean(),
        avg_bps=lambda x: x.mean() * 10000,
    )
    print(gap_stats.to_string())

    print("\n【ATR 分层 vs Power Hour 做多收益】")
    q33 = features["atr5"].quantile(0.33)
    q67 = features["atr5"].quantile(0.67)
    features["atr_tier"] = pd.cut(features["atr5"],
        bins=[-np.inf, q33, q67, np.inf],
        labels=["低ATR", "中ATR", "高ATR"])
    atr_stats = features[features["above_vwap"]].groupby("atr_tier", observed=True)["ph_ret"].agg(
        n="count",
        win_rate=lambda x: (x > 0).mean(),
        avg_bps=lambda x: x.mean() * 10000,
    )
    print(atr_stats.to_string())


# ============================================================
# 5. 格式化输出绩效
# ============================================================

def print_metrics(name: str, m: dict) -> None:
    if m["n_trades"] == 0:
        print(f"  {name}: 无交易")
        return
    print(f"  {name:45s}: N={m['n_trades']:3d}  "
          f"WR={m['win_rate']:.1%}  "
          f"均值={m['avg_pnl_bps']:+.2f}bps  "
          f"年化={m['annual_ret']:+.2%}  "
          f"MDD={m['mdd']:.2%}  "
          f"Sharpe={m['sharpe']:+.2f}")


# ============================================================
# 主程序
# ============================================================

def main():
    print("=" * 70)
    print("Phase D4: Power Hour 动量策略回测")
    print("=" * 70)

    df_1m    = load_1min()
    features = build_daily_features(df_1m)

    # ── 详细统计 ──
    print("\n" + "=" * 70)
    print("【基础统计：14:30 VWAP 位置分布】")
    print("=" * 70)
    above = features["above_vwap"]
    print(f"  在 VWAP 上方：{above.sum()} 天（{above.mean():.1%}）")
    print(f"  在 VWAP 下方：{(~above).sum()} 天（{(~above).mean():.1%}）")

    above_df   = features[above]
    below_df   = features[~above]
    ph_above   = (above_df["exit_price"] - above_df["entry_price"]) / above_df["entry_price"]
    ph_below   = (below_df["exit_price"] - below_df["entry_price"]) / below_df["entry_price"]

    print(f"\n  【做多组（上方）】")
    print(f"    Power Hour 上涨概率：{(ph_above > 0).mean():.1%}")
    print(f"    平均 14:30→15:55 收益：{ph_above.mean()*10000:.2f} bps")
    print(f"    标准差：{ph_above.std()*10000:.2f} bps")

    print(f"\n  【做空组（下方）】")
    print(f"    Power Hour 下跌概率（做空顺势）：{(ph_below < 0).mean():.1%}")
    print(f"    平均做空收益：{(-ph_below.mean())*10000:.2f} bps（正=顺势盈利）")
    print(f"    标准差：{ph_below.std()*10000:.2f} bps")

    # ── 详细分析 ──
    print("\n" + "=" * 70)
    print("【深入分析】")
    print("=" * 70)
    detail_analysis(features)

    # ── 6 个变体回测 ──
    print("\n" + "=" * 70)
    print("【6 个策略变体回测结果】")
    print("=" * 70)

    variants = {
        "V1 双向（上多下空）": simulate_strategy(features, long_only=False),
        "V2 仅做多": simulate_strategy(features, long_only=True),
        "V3 仅做多 + 跳过周四": simulate_strategy(features, long_only=True, skip_thursday=True),
        "V4 仅做多 + 跳过周四 + 跳过大跳空": simulate_strategy(
            features, long_only=True, skip_thursday=True, skip_large_gap=True),
        "V5 仅做多 + ATR止损x1.5": simulate_strategy(
            features, long_only=True, use_atr_stop=True, atr_stop_mult=1.5, df_1min=df_1m),
        "V6 仅做多 + 跳过周四 + ATR止损 + 偏离>0.1%": simulate_strategy(
            features, long_only=True, skip_thursday=True, use_atr_stop=True,
            atr_stop_mult=1.5, min_vwap_dev=VWAP_MIN_DEVIATION, df_1min=df_1m),
    }

    best_annual = -999
    best_name   = ""
    for name, m in variants.items():
        print_metrics(name, m)
        if m.get("annual_ret", -999) > best_annual:
            best_annual = m["annual_ret"]
            best_name   = name

    print(f"\n  🏆 最优变体：{best_name}（年化 {best_annual:+.2%}）")

    # ── 最优变体逐年分析 ──
    best_m = variants[best_name]
    if best_m.get("trade_df") is not None:
        tdf = best_m["trade_df"].copy()
        tdf["year"] = pd.to_datetime([str(d) for d in tdf["date"]]).year
        print(f"\n  【{best_name}】逐年绩效：")
        for yr, grp in tdf.groupby("year"):
            yr_wr = grp["win"].mean()
            yr_ret = grp["pnl_pct"].sum() * 100
            print(f"    {yr}: N={len(grp):3d}  WR={yr_wr:.1%}  总收益={yr_ret:+.2f}%")

    # ── 参数敏感性：VWAP 偏离阈值 ──
    print("\n" + "=" * 70)
    print("【参数敏感性：VWAP 偏离阈值对做多胜率的影响】")
    print("=" * 70)
    thresholds = [0, 0.0005, 0.001, 0.0015, 0.002, 0.003, 0.005]
    print(f"  {'偏离阈值':>12}  {'N':>5}  {'胜率':>7}  {'均值(bps)':>10}")
    for th in thresholds:
        sub = features[features["above_vwap"] & (features["vwap_dev"] >= th)]
        if len(sub) == 0:
            continue
        ph = (sub["exit_price"] - sub["entry_price"]) / sub["entry_price"]
        wr = (ph > 0).mean()
        avg = ph.mean() * 10000
        print(f"  >{th*100:.2f}%{' ':>8}  {len(sub):>5}  {wr:>7.1%}  {avg:>+10.2f}")

    # ── 参数敏感性：ATR 止损倍数 ──
    print("\n" + "=" * 70)
    print("【参数敏感性：ATR 止损倍数（仅做多）】")
    print("=" * 70)
    for mult in [1.0, 1.5, 2.0, 3.0, 999]:
        label = f"ATR×{mult}" if mult < 999 else "无止损"
        m = simulate_strategy(features, long_only=True, use_atr_stop=(mult < 999),
                              atr_stop_mult=mult, df_1min=df_1m)
        print_metrics(label, m)

    # ── 保存结果 ──
    features.to_csv(RESULTS / "features.csv", index=False, encoding="utf-8-sig")
    if best_m.get("trade_df") is not None:
        best_m["trade_df"].to_csv(RESULTS / "best_trades.csv", index=False, encoding="utf-8-sig")

    print(f"\n✅ 结果保存至 {RESULTS}/")

    # ── 核心结论 ──
    print("\n" + "=" * 70)
    print("【Phase D4 核心结论】")
    print("=" * 70)
    v2 = variants["V2 仅做多"]
    v3 = variants["V3 仅做多 + 跳过周四"]
    print(f"""
  做多（上方 VWAP）：
    14:30→15:55 上涨概率：{(ph_above > 0).mean():.1%}
    平均收益：{ph_above.mean()*10000:.2f} bps
    年化（V2仅做多）：{v2.get('annual_ret', 0):+.2%}，MDD={v2.get('mdd', 0):.2%}

  做空（下方 VWAP）：
    下跌概率（顺势）：{(ph_below < 0).mean():.1%}  ← 信号弱，不推荐

  过滤效果（跳过周四）：
    年化（V3）：{v3.get('annual_ret', 0):+.2%}，MDD={v3.get('mdd', 0):.2%}

  推荐策略配置：{best_name}
    → 若年化 > 3% 且 MDD < 5%：可编码进框架（strategies/power_hour.py）
    → 若 Sharpe > 0.5：可与现有组合叠加（低相关性）
  """)


if __name__ == "__main__":
    main()
