"""
research/run_phase_d2_gap.py — Phase D2: 开盘跳空类型化分析

目标：
1. 按跳空大小分类（小/中/大），分别统计 gap-fill vs. gap-continuation 概率
2. 在不同波动状态（低/高 ATR 日）下跳空行为是否有差异
3. 寻找"可交易的跳空类型"：什么条件下 gap-fill 胜率 > 60%？
4. 形成可编码的交易规则（阈值、止损、持仓时间）

数据：SQLite MES_continuous_1_min + MES 日线（用于ATR）

策略假设（待验证）：
  - 小跳空（<0.1%）：随机游走，不可交易
  - 中跳空（0.1%~0.5%）：gap-fill 概率高，均值回归机会
  - 大跳空（>0.5%）：continuation 概率高，顺势机会
  加入过滤条件：周几、日内时段、VIX 高低

用法：python research/run_phase_d2_gap.py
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
TABLE_1M = "MES_continuous_1_min"
RESULTS  = Path(__file__).parent.parent / "results" / "phase_d2"
RESULTS.mkdir(parents=True, exist_ok=True)

# 跳空分类阈值（绝对值）
GAP_THRESHOLDS = {
    "超小(<0.05%)": (0, 0.0005),
    "小(0.05~0.15%)": (0.0005, 0.0015),
    "中(0.15~0.40%)": (0.0015, 0.0040),
    "大(>0.40%)": (0.0040, np.inf),
}

# 开盘时段定义（09:30 ET）
OPEN_SLOT  = "09:30"
FILL_WINDOWS = [30, 60, 120, 240]  # 分钟，gap-fill 判断窗口

# ============================================================
# 1. 读取 1min 数据
# ============================================================

def load_1min() -> pd.DataFrame:
    print(f"\n📂 读取 {TABLE_1M} ...")
    con = sqlite3.connect(DB_PATH)
    df = pd.read_sql(f"""
        SELECT date, open, high, low, close, volume
        FROM {TABLE_1M}
        ORDER BY date
    """, con, parse_dates=["date"])
    con.close()

    df["time_str"]  = df["date"].dt.strftime("%H:%M")
    df["date_only"] = df["date"].dt.date
    df["weekday"]   = df["date"].dt.weekday  # 0=Mon, 4=Fri

    # 只保留正式交易时段 9:30~16:00
    df = df[(df["time_str"] >= "09:30") & (df["time_str"] < "16:00")].copy()

    print(f"   范围：{df['date'].iloc[0]} ~ {df['date'].iloc[-1]}")
    print(f"   {df['date_only'].nunique()} 交易日，{len(df):,} bars")
    return df


# ============================================================
# 2. 构建日线视图
# ============================================================

def build_daily(df: pd.DataFrame) -> pd.DataFrame:
    """
    每个交易日的日线 OHLCV，以及跳空计算
    gap = 今日开盘 / 昨日收盘 - 1
    """
    grp = df.groupby("date_only")
    daily = pd.DataFrame({
        "day_open"  : grp["open"].first(),
        "day_close" : grp["close"].last(),
        "day_high"  : grp["high"].max(),
        "day_low"   : grp["low"].min(),
        "bar_count" : grp["close"].count(),
    })
    daily["prev_close"] = daily["day_close"].shift(1)
    daily["gap"]        = daily["day_open"] / daily["prev_close"] - 1
    daily["gap_abs"]    = daily["gap"].abs()
    daily["gap_dir"]    = np.sign(daily["gap"])  # +1=高开，-1=低开，0=平开
    daily["day_range"]  = (daily["day_high"] - daily["day_low"]) / daily["day_open"]
    daily["day_ret"]    = daily["day_close"] / daily["day_open"] - 1
    daily = daily.dropna(subset=["gap"])

    # ATR 用日内振幅近似（True Range 需要前日收盘，这里用 day_range）
    daily["atr5"] = daily["day_range"].rolling(5).mean()
    q33 = daily["atr5"].dropna().quantile(0.33)
    q67 = daily["atr5"].dropna().quantile(0.67)
    daily["vol_tier"] = pd.cut(
        daily["atr5"],
        bins=[-np.inf, q33, q67, np.inf],
        labels=["低ATR", "中ATR", "高ATR"]
    )

    # 跳空分类
    def classify_gap(row):
        g = row["gap_abs"]
        for label, (lo, hi) in GAP_THRESHOLDS.items():
            if lo <= g < hi:
                return label
        return "大(>0.40%)"

    daily["gap_tier"] = daily.apply(classify_gap, axis=1)

    print(f"\n📊 日线统计（{len(daily)} 天）：")
    print(f"   平均跳空幅度：{daily['gap_abs'].mean()*100:.3f}%")
    print(f"   高开天数：{(daily['gap'] > 0).sum()}（{(daily['gap']>0).mean():.1%}）")
    print(f"   低开天数：{(daily['gap'] < 0).sum()}（{(daily['gap']<0).mean():.1%}）")
    print(f"\n   跳空类型分布：")
    print(daily["gap_tier"].value_counts().to_string())

    return daily


# ============================================================
# 3. Gap-Fill 判断
# ============================================================

def compute_gap_fill(df_1m: pd.DataFrame, daily: pd.DataFrame) -> pd.DataFrame:
    """
    对每个有效跳空的交易日，判断是否在指定时间窗口内 gap-fill
    gap-fill 定义：
      - 高开（gap>0）：当日某时刻价格触及前日收盘价（即 low <= prev_close）
      - 低开（gap<0）：当日某时刻价格触及前日收盘价（即 high >= prev_close）
    返回每日的 gap-fill 信息
    """
    daily = daily.copy()
    results = []

    for date, row in daily.iterrows():
        if pd.isna(row["gap"]) or row["gap_abs"] < 0.0001:
            continue

        prev_close = row["prev_close"]
        gap_dir    = row["gap_dir"]

        # 当日所有 bars（09:30~16:00）
        day_bars = df_1m[df_1m["date_only"] == date].sort_values("date").reset_index(drop=True)
        if len(day_bars) < 5:
            continue

        # 记录每个时间窗口是否 fill
        fill_windows_result = {}
        for win in FILL_WINDOWS:
            sub = day_bars.iloc[:win]
            if gap_dir > 0:  # 高开 → fill 条件：low <= prev_close
                filled = (sub["low"] <= prev_close).any()
            else:  # 低开 → fill 条件：high >= prev_close
                filled = (sub["high"] >= prev_close).any()
            fill_windows_result[f"fill_{win}m"] = filled

        # 全天是否 fill
        if gap_dir > 0:
            fill_all_day = (day_bars["low"] <= prev_close).any()
        else:
            fill_all_day = (day_bars["high"] >= prev_close).any()

        # 全天最大延伸（continuation 方向）
        if gap_dir > 0:
            max_ext = (day_bars["high"].max() - row["day_open"]) / row["day_open"]
        else:
            max_ext = (row["day_open"] - day_bars["low"].min()) / row["day_open"]

        results.append({
            "date"       : date,
            "gap"        : row["gap"],
            "gap_abs"    : row["gap_abs"],
            "gap_dir"    : gap_dir,
            "gap_tier"   : row["gap_tier"],
            "vol_tier"   : row["vol_tier"],
            "weekday"    : pd.Timestamp(str(date)).weekday(),
            "fill_all"   : fill_all_day,
            "max_ext_pct": round(max_ext * 100, 3),
            "day_ret"    : row["day_ret"],
            **fill_windows_result,
        })

    return pd.DataFrame(results)


# ============================================================
# 4. 统计分析
# ============================================================

def analyze_gap_fill(gf: pd.DataFrame) -> None:

    day_names = {0: "周一", 1: "周二", 2: "周三", 3: "周四", 4: "周五"}
    gf["weekday_name"] = gf["weekday"].map(day_names)

    # --- 4.1 按跳空大小 ---
    print("\n【1】按跳空大小 → gap-fill 概率 & 续势延伸")
    print("=" * 70)
    tier_order = list(GAP_THRESHOLDS.keys())
    for tier in tier_order:
        sub = gf[gf["gap_tier"] == tier]
        if len(sub) == 0:
            continue
        print(f"\n  {tier}（N={len(sub)}）：")
        print(f"    全天 fill 率：{sub['fill_all'].mean():.1%}")
        for win in FILL_WINDOWS:
            col = f"fill_{win}m"
            print(f"    {win:3d}min 内 fill：{sub[col].mean():.1%}", end="  ")
        print()
        print(f"    平均最大续势延伸：{sub['max_ext_pct'].mean():.3f}%")
        print(f"    平均日收益（顺跳空方向）：{(sub['gap_dir'] * sub['day_ret']).mean()*100:.3f}%")

    # --- 4.2 高开 vs 低开 ---
    print("\n\n【2】高开 vs 低开 fill 率对比")
    print("=" * 70)
    for direction, label in [(1, "高开"), (-1, "低开")]:
        sub = gf[gf["gap_dir"] == direction]
        print(f"  {label}（N={len(sub)}）：全天fill率={sub['fill_all'].mean():.1%}，"
              f"30min={sub['fill_30m'].mean():.1%}，60min={sub['fill_60m'].mean():.1%}")

    # --- 4.3 波动率分层 ---
    print("\n\n【3】波动率分层（ATR5）下的 gap 行为")
    print("=" * 70)
    for vol in ["低ATR", "中ATR", "高ATR"]:
        sub = gf[gf["vol_tier"] == vol]
        if len(sub) == 0:
            continue
        print(f"\n  {vol}（N={len(sub)}）：")
        for tier in tier_order:
            t_sub = sub[sub["gap_tier"] == tier]
            if len(t_sub) > 3:
                print(f"    {tier}: fill_all={t_sub['fill_all'].mean():.1%}，"
                      f"30min={t_sub['fill_30m'].mean():.1%}，N={len(t_sub)}")

    # --- 4.4 星期几效应 ---
    print("\n\n【4】星期几效应（不同跳空大小的 fill 率）")
    print("=" * 70)
    wd_table = gf.groupby(["weekday_name", "gap_tier"])["fill_all"].mean().unstack()
    wd_order = ["周一", "周二", "周三", "周四", "周五"]
    wd_table = wd_table.reindex([w for w in wd_order if w in wd_table.index])
    print(wd_table.round(3).to_string())

    # --- 4.5 可交易机会识别 ---
    print("\n\n【5】可交易机会识别（gap-fill 胜率 > 60% 的条件组合）")
    print("=" * 70)
    hits = []
    for tier in tier_order:
        for vol in ["低ATR", "中ATR", "高ATR"]:
            for direction, dlabel in [(1, "高开"), (-1, "低开")]:
                sub = gf[
                    (gf["gap_tier"] == tier) &
                    (gf["vol_tier"] == vol) &
                    (gf["gap_dir"] == direction)
                ]
                if len(sub) < 10:
                    continue
                fill_30 = sub["fill_30m"].mean()
                fill_60 = sub["fill_60m"].mean()
                fill_all = sub["fill_all"].mean()
                max_ext  = sub["max_ext_pct"].mean()
                if fill_60 > 0.60:
                    hits.append({
                        "跳空类型": tier,
                        "波动状态": vol,
                        "方向": dlabel,
                        "N": len(sub),
                        "30min填充率": round(fill_30, 3),
                        "60min填充率": round(fill_60, 3),
                        "全天填充率": round(fill_all, 3),
                        "均值续势延伸%": round(max_ext, 3),
                        "可交易?": "✅" if fill_60 > 0.65 else "⚠️",
                    })
    if hits:
        hit_df = pd.DataFrame(hits).sort_values("60min填充率", ascending=False)
        print(hit_df.to_string(index=False))
    else:
        print("  未找到 60min fill 率 > 60% 的条件组合（可能数据样本不足）")

    # --- 4.6 续势 vs 回归策略绩效模拟 ---
    print("\n\n【6】简单策略模拟（每日1笔，忽略手续费）")
    print("=" * 70)

    # 策略 A：gap-fill 策略（中跳空，顺均值回归）
    strat_a = gf[gf["gap_tier"].str.contains("中")]
    # 做空高开跳空（若fill则盈利），做多低开跳空（若fill则盈利）
    strat_a = strat_a.copy()
    strat_a["signal"] = -strat_a["gap_dir"]  # 高开做空，低开做多
    # 盈利估计：fill 则赚 gap_abs（止盈=gap），不fill则跟随day_ret（方向相反）
    strat_a["pnl"] = np.where(
        strat_a["fill_60m"],
        strat_a["gap_abs"],  # 填充了，赚 gap 幅度
        -strat_a["gap_abs"] * 0.5  # 没填充，止损（假设止损=0.5倍gap）
    )
    total_a = strat_a["pnl"].sum()
    n_a = len(strat_a)
    wr_a = strat_a["fill_60m"].mean()
    print(f"\n  策略A（中跳空gap-fill，60min内止盈）：")
    print(f"    交易日数：{n_a}，胜率：{wr_a:.1%}，理论总P&L：{total_a*100:.2f}%")
    print(f"    年化估计：约{total_a/max(n_a,1)*252*100:.2f}%（若每日均有信号）")

    # 策略 B：大跳空续势策略
    strat_b = gf[gf["gap_tier"] == "大(>0.40%)"].copy()
    strat_b["pnl"] = strat_b["gap_dir"] * strat_b["day_ret"]  # 顺跳空方向
    total_b = strat_b["pnl"].sum()
    n_b = len(strat_b)
    print(f"\n  策略B（大跳空续势，持有全天）：")
    print(f"    交易日数：{n_b}，平均日P&L：{strat_b['pnl'].mean()*100:.3f}%")
    print(f"    胜率（顺势日）：{(strat_b['pnl']>0).mean():.1%}")
    print(f"    年化估计：约{total_b/max(n_b,1)*252*100:.2f}%（若每日均有信号）")


# ============================================================
# 5. 策略规则草稿
# ============================================================

def print_tradeable_rules(gf: pd.DataFrame) -> None:
    print("\n" + "=" * 70)
    print("【可编码的策略规则草稿】")
    print("=" * 70)

    # 根据统计自动生成推荐阈值（示例）
    mid_fill = gf[gf["gap_tier"].str.contains("中")]["fill_60m"].mean()
    large_cont = gf[gf["gap_tier"] == "大(>0.40%)"]
    cont_wr = (large_cont["gap_dir"] * large_cont["day_ret"] > 0).mean()

    print(f"""
  【规则1: Gap-Fill 反转】（适用于中等跳空）
    进场：开盘 09:30，若 |gap| ∈ [0.15%, 0.40%]
    方向：反方向（高开做空，低开做多）
    止盈：前日收盘价（gap全回）
    止损：1.0×gap 幅度（若继续延伸则止损）
    过滤：高ATR日慎用（趋势延续概率高）
    统计胜率（60min）：{mid_fill:.1%}
    参考评估：{'✅ 值得回测' if mid_fill > 0.55 else '⚠️ 胜率偏低，需加过滤'}

  【规则2: 大跳空续势】（适用于大跳空日）
    进场：开盘确认方向（09:31 bar 收盘顺跳空方向）
    方向：顺跳空方向
    止盈：ATR 的 2倍
    止损：开盘前10min最低/高点
    统计顺势胜率（全天）：{cont_wr:.1%}
    参考评估：{'✅ 值得回测' if cont_wr > 0.55 else '⚠️ 胜率偏低，需加过滤'}

  【规则3: 条件组合（加过滤后效果更佳）】
    VIX < 20（低波动期）→ gap-fill 策略效果好
    VIX > 25（高波动期）→ 大跳空续势更可靠，fill 策略失效
    → 建议与 MarketRegimeClassifier 联动
    """)


# ============================================================
# 主程序
# ============================================================

def main():
    print("=" * 70)
    print("Phase D2: MES 开盘跳空类型化分析")
    print("=" * 70)

    df_1m  = load_1min()
    daily  = build_daily(df_1m)

    print("\n⏳ 计算每日 gap-fill 状态（需要遍历每个交易日）...")
    gf = compute_gap_fill(df_1m, daily)
    print(f"✅ 完成，有效跳空天数：{len(gf)}")

    analyze_gap_fill(gf)
    print_tradeable_rules(gf)

    # 保存结果
    gf.to_csv(RESULTS / "gap_fill_detail.csv", index=False, encoding="utf-8-sig")
    print(f"\n✅ 详细结果已保存至 {RESULTS}/gap_fill_detail.csv")

    print("\n" + "=" * 70)
    print("【Phase D2 结论建议】")
    print("=" * 70)
    print("""
  完成后建议：
  1. 若中跳空 60min fill率 > 65% → 可开发 GapFill 日内策略（新增 strategies/gap_fill.py）
  2. 若大跳空续势胜率 > 58% → 可改进现有 ORB 策略（开盘确认后追势）
  3. 将 gap 大小注入现有 VWAP 策略：大跳空日暂停 VWAP 均值回归
  4. 与 D1 时段分析结合：特定时段 + 特定跳空 = 精准入场规则
  """)


if __name__ == "__main__":
    main()
