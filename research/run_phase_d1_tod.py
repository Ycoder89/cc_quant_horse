"""
research/run_phase_d1_tod.py — Phase D1: 时间分段回报分析 (Time-of-Day Analysis)

目标：
1. 分析 MES 1min 每个30分钟时段的回报统计（均值、方差、方向性）
2. 识别"强趋势时段" vs "均值回归时段"（自相关系数）
3. 分析星期几效应
4. 分析低/高波动日（用 ATR 分层）各时段的行为差异
5. 输出"策略适配热力图"：哪个时段适合 ORB、VWAP、Power Hour

数据：SQLite data/db/futures_data.db → MES_continuous_1_min
用法：python research/run_phase_d1_tod.py

"""

import warnings
warnings.filterwarnings("ignore")

import sqlite3
import numpy as np
import pandas as pd
from pathlib import Path


def autocorr_lag(series: pd.Series, lag: int = 1) -> float:
    """
    手动计算自相关（纯 Python/pandas 实现，避免 numpy.corrcoef MKL 崩溃问题）
    使用 pandas.Series.corr 替代 numpy.corrcoef，稳定性更好
    """
    s = series.dropna().reset_index(drop=True)
    if len(s) <= lag + 1:
        return float("nan")
    x = s.iloc[:-lag]
    y = s.iloc[lag:].reset_index(drop=True)
    std_x = x.std()
    std_y = y.std()
    if std_x == 0 or std_y == 0:
        return 0.0
    cov = ((x - x.mean()) * (y - y.mean())).mean()
    return float(cov / (std_x * std_y))

# ============================================================
# 配置
# ============================================================
DB_PATH   = Path(__file__).parent.parent / "data" / "db" / "futures_data.db"
TABLE     = "MES_continuous_1_min"
RESULTS   = Path(__file__).parent.parent / "results" / "phase_d1"
RESULTS.mkdir(parents=True, exist_ok=True)

# 美东时间时段定义（UTC-5，夏令时 UTC-4，这里用数据库存储时间判断）
# MES 正式交易时段 9:30~16:00 ET
SESSION_START = "09:30"
SESSION_END   = "16:00"

# 30min 时段标签（ET）
SLOT_LABELS = [
    "09:30", "10:00", "10:30", "11:00", "11:30",
    "12:00", "12:30", "13:00", "13:30", "14:00",
    "14:30", "15:00", "15:30",
]


# ============================================================
# 1. 读取数据
# ============================================================

def load_mes_1min() -> pd.DataFrame:
    print(f"\n📂 读取 {TABLE} from {DB_PATH}")
    con = sqlite3.connect(DB_PATH)
    df = pd.read_sql(f"""
        SELECT date, open, high, low, close, volume
        FROM {TABLE}
        ORDER BY date
    """, con, parse_dates=["date"])
    con.close()

    # 过滤正式交易时段
    df["time_str"] = df["date"].dt.strftime("%H:%M")
    df = df[(df["time_str"] >= SESSION_START) & (df["time_str"] < SESSION_END)].copy()

    df["date_only"] = df["date"].dt.date
    df["weekday"]   = df["date"].dt.weekday   # 0=Mon, 4=Fri
    df["hour"]      = df["date"].dt.hour
    df["minute"]    = df["date"].dt.minute

    # 每根 bar 收益率
    df["ret"] = df["close"] / df["open"] - 1

    # 30min 时段分配
    df["slot"] = df["date"].dt.floor("30min").dt.strftime("%H:%M")

    print(f"   数据范围：{df['date'].iloc[0]} ~ {df['date'].iloc[-1]}")
    print(f"   总 bars：{len(df):,}，交易日：{df['date_only'].nunique()}")
    return df


# ============================================================
# 2. 日线统计（用于波动分层）
# ============================================================

def compute_daily_stats(df: pd.DataFrame) -> pd.DataFrame:
    """计算每日 ATR、日内振幅、方向"""
    grp = df.groupby("date_only")
    daily = pd.DataFrame({
        "day_high"  : grp["high"].max(),
        "day_low"   : grp["low"].min(),
        "day_open"  : grp["open"].first(),
        "day_close" : grp["close"].last(),
        "bar_count" : grp["close"].count(),
    })
    daily["day_range_pct"] = (daily["day_high"] - daily["day_low"]) / daily["day_open"]
    daily["day_ret"]       = daily["day_close"] / daily["day_open"] - 1
    # 用日内振幅分位数分层
    q33 = daily["day_range_pct"].quantile(0.33)
    q67 = daily["day_range_pct"].quantile(0.67)
    daily["vol_tier"] = pd.cut(
        daily["day_range_pct"],
        bins=[-np.inf, q33, q67, np.inf],
        labels=["低波动", "中波动", "高波动"]
    )
    return daily


# ============================================================
# 3. 时段统计核心
# ============================================================

def slot_stats(df: pd.DataFrame, label: str = "全样本") -> pd.DataFrame:
    """
    按30min时段计算统计指标，返回 DataFrame
    指标：
      mean_ret     均值回报（bps）
      std_ret      回报标准差（bps）
      win_rate     方向性（涨占比）
      sharpe_slot  槽位 Sharpe（mean/std）
      autocorr1    相邻bar的lag-1自相关（>0趋势，<0均值回归）
      avg_range    平均 bar 振幅（close-open/open）
    """
    results = []
    for slot in SLOT_LABELS:
        sub = df[df["slot"] == slot]["ret"]
        if len(sub) < 10:
            continue
        mean_bps  = sub.mean() * 10000
        std_bps   = sub.std()  * 10000
        win_rate  = (sub > 0).mean()
        sharpe    = mean_bps / std_bps if std_bps > 0 else 0
        ac1       = autocorr_lag(sub, 1)
        n         = len(sub)
        results.append({
            "时段": slot,
            "均值回报(bps)": round(mean_bps, 2),
            "波动率(bps)": round(std_bps, 2),
            "上涨比例": round(win_rate, 3),
            "时段Sharpe": round(sharpe, 3),
            "自相关lag1": round(ac1, 3),
            "样本数": n,
        })
    return pd.DataFrame(results)


# ============================================================
# 4. 星期几效应
# ============================================================

def weekday_stats(df: pd.DataFrame) -> pd.DataFrame:
    """按星期几计算各时段均值回报热力图"""
    day_names = {0: "周一", 1: "周二", 2: "周三", 3: "周四", 4: "周五"}
    df["weekday_name"] = df["weekday"].map(day_names)

    pivot = df.pivot_table(
        values="ret",
        index="slot",
        columns="weekday_name",
        aggfunc="mean"
    ) * 10000  # bps

    # 按时段顺序排列
    pivot = pivot.reindex([s for s in SLOT_LABELS if s in pivot.index])
    cols_order = ["周一", "周二", "周三", "周四", "周五"]
    pivot = pivot[[c for c in cols_order if c in pivot.columns]]
    return pivot.round(2)


# ============================================================
# 5. 波动分层下的时段行为
# ============================================================

def vol_tier_stats(df: pd.DataFrame, daily: pd.DataFrame) -> dict:
    """
    高/低波动日下，各时段均值回报对比
    返回 {tier_label: slot_stats_df}
    """
    df2 = df.merge(daily[["vol_tier"]], left_on="date_only", right_index=True, how="left")
    tiers = {}
    for tier in ["低波动", "中波动", "高波动"]:
        sub = df2[df2["vol_tier"] == tier]
        if len(sub) > 0:
            tiers[tier] = slot_stats(sub, label=tier)
    return tiers


# ============================================================
# 6. 时段内自相关详解（识别趋势 vs 均值回归时段）
# ============================================================

def autocorr_profile(df: pd.DataFrame) -> pd.DataFrame:
    """
    对每个时段，计算 bar 级别 lag-1、lag-2、lag-3 自相关
    自相关 < -0.05 → 均值回归  → VWAP/BB 策略有效
    自相关 > +0.05 → 趋势延续  → 动量/突破策略有效
    """
    records = []
    for slot in SLOT_LABELS:
        sub = df[df["slot"] == slot]["ret"].dropna()
        if len(sub) < 20:
            continue
        ac1 = autocorr_lag(sub, 1)
        ac2 = autocorr_lag(sub, 2)
        ac3 = autocorr_lag(sub, 3)
        tendency = "均值回归" if ac1 < -0.03 else ("趋势" if ac1 > 0.03 else "中性")
        records.append({
            "时段": slot,
            "AC(1)": round(ac1, 3),
            "AC(2)": round(ac2, 3),
            "AC(3)": round(ac3, 3),
            "市场性质": tendency,
        })
    return pd.DataFrame(records)


# ============================================================
# 7. 开盘时段专项（ORB 分析基础）
# ============================================================

def opening_range_analysis(df: pd.DataFrame) -> pd.DataFrame:
    """
    对每个交易日，统计：
    - 开盘前30min（09:30~10:00）的 OR 高低点
    - 当日 10:00~16:00 突破率（是否突破 OR 上沿/下沿）
    - 突破后的平均持续幅度
    """
    records = []
    for date, day_df in df.groupby("date_only"):
        day_df = day_df.sort_values("date")
        or_df  = day_df[day_df["slot"] == "09:30"]
        rest   = day_df[day_df["slot"] > "09:30"]
        if len(or_df) == 0 or len(rest) == 0:
            continue
        or_high = or_df["high"].max()
        or_low  = or_df["low"].min()
        or_size = (or_high - or_low) / or_df["open"].iloc[0]

        break_up   = (rest["high"] > or_high).any()
        break_down = (rest["low"] < or_low).any()

        # 突破后平均延伸（收盘 vs 突破点）
        if break_up:
            ext_up = (rest["close"].max() - or_high) / or_high
        else:
            ext_up = 0
        if break_down:
            ext_dn = (or_low - rest["close"].min()) / or_low
        else:
            ext_dn = 0

        records.append({
            "date"        : date,
            "or_size_pct" : round(or_size * 100, 3),
            "break_up"    : break_up,
            "break_down"  : break_down,
            "both_break"  : break_up and break_down,
            "ext_up_pct"  : round(ext_up * 100, 3),
            "ext_dn_pct"  : round(ext_dn * 100, 3),
        })

    orb_df = pd.DataFrame(records)
    # OR 大小分层
    orb_df["or_tier"] = pd.qcut(orb_df["or_size_pct"], q=3, labels=["小OR", "中OR", "大OR"])
    return orb_df


# ============================================================
# 8. Power Hour 分析（14:30~16:00）
# ============================================================

def power_hour_analysis(df: pd.DataFrame, daily: pd.DataFrame) -> pd.DataFrame:
    """
    分析 14:30~16:00 的日内趋势持续性
    判断逻辑：
    - 14:30 时的 VWAP 偏离方向 = 日内方向
    - 若持续至 16:00，做顺方向胜率如何？
    """
    df2 = df.copy()

    # 计算每根 bar 的日内累计 VWAP
    def calc_vwap(grp):
        grp = grp.sort_values("date")
        typical = (grp["high"] + grp["low"] + grp["close"]) / 3
        grp["cum_vol"]    = grp["volume"].cumsum()
        grp["cum_tp_vol"] = (typical * grp["volume"]).cumsum()
        grp["vwap"]       = grp["cum_tp_vol"] / grp["cum_vol"]
        return grp

    df2 = df2.groupby("date_only", group_keys=False).apply(calc_vwap)

    # 筛选 14:30 时段
    ph_start = df2[df2["slot"] == "14:30"].copy()
    ph_start = ph_start.merge(daily[["day_close", "day_open"]], left_on="date_only", right_index=True, how="left")

    # 判断 14:30 时 VWAP 偏离方向
    ph_start["above_vwap"] = ph_start["close"] > ph_start["vwap"]
    ph_start["day_ret"]    = ph_start["day_close"] / ph_start["day_open"] - 1

    # 统计：14:30 时在 VWAP 上方 → 日内趋势是否持续到收盘
    above = ph_start[ph_start["above_vwap"]]
    below = ph_start[~ph_start["above_vwap"]]

    summary = {
        "14:30在VWAP上方_样本": len(above),
        "14:30在VWAP上方_日内继续涨概率": round((above["day_ret"] > 0).mean(), 3),
        "14:30在VWAP上方_平均日收益": round(above["day_ret"].mean() * 100, 3),
        "14:30在VWAP下方_样本": len(below),
        "14:30在VWAP下方_日内继续跌概率": round((below["day_ret"] < 0).mean(), 3),
        "14:30在VWAP下方_平均日收益": round(below["day_ret"].mean() * 100, 3),
    }
    return summary, ph_start


# ============================================================
# 9. 策略适配评分（汇总为策略推荐矩阵）
# ============================================================

def strategy_fit_matrix(slot_df: pd.DataFrame, autocorr_df: pd.DataFrame) -> pd.DataFrame:
    """
    综合时段统计，输出策略适配评分：
    - ORB 适配：上涨比例 > 0.52 且 AC(1) > 0（趋势性）且时段在 09:30~10:30
    - VWAP 适配：AC(1) < -0.03（均值回归）
    - Power Hour 适配：14:30~15:30 时段，上涨比例稳定
    - 避开：波动率极低的中场时段（11:00~13:30）
    """
    merged = slot_df.merge(autocorr_df[["时段", "AC(1)", "市场性质"]], on="时段", how="left")

    def score_orb(row):
        if row["时段"] not in ["09:30", "10:00"]:
            return ""
        s = 0
        if row["AC(1)"] > 0.02:    s += 2
        if row["上涨比例"] > 0.51: s += 1
        if row["时段Sharpe"] > 0:  s += 1
        return "⭐" * s if s > 0 else "❌"

    def score_vwap(row):
        s = 0
        if row["AC(1)"] < -0.03:   s += 2
        if abs(row["均值回报(bps)"]) < 0.5: s += 1  # 均值接近0是均值回归的好兆头
        return "⭐" * s if s > 0 else "❌"

    def score_power_hour(row):
        if row["时段"] not in ["14:30", "15:00", "15:30"]:
            return ""
        s = 0
        if abs(row["上涨比例"] - 0.5) > 0.02:  s += 2  # 有方向偏差
        if abs(row["时段Sharpe"]) > 0.05:        s += 1
        return "⭐" * s if s > 0 else "❌"

    merged["ORB适配"]       = merged.apply(score_orb, axis=1)
    merged["VWAP适配"]      = merged.apply(score_vwap, axis=1)
    merged["Power Hour适配"] = merged.apply(score_power_hour, axis=1)

    return merged


# ============================================================
# 主程序
# ============================================================

def main():
    print("=" * 70)
    print("Phase D1: MES 时间分段回报分析")
    print("=" * 70)

    # 1. 加载数据
    df = load_mes_1min()

    # 2. 日线统计
    daily = compute_daily_stats(df)
    print(f"\n📊 日线统计（{len(daily)} 个交易日）：")
    print(f"   日内振幅中位数：{daily['day_range_pct'].median()*100:.2f}%")
    print(f"   低波动日（<33%分位）阈值：{daily['day_range_pct'].quantile(0.33)*100:.2f}%")
    print(f"   高波动日（>67%分位）阈值：{daily['day_range_pct'].quantile(0.67)*100:.2f}%")
    print(f"   平均日收益：{daily['day_ret'].mean()*100:.3f}%")

    # 3. 全样本时段统计
    print("\n" + "=" * 70)
    print("【1】全样本时段统计（30min 分段）")
    print("=" * 70)
    slot_df = slot_stats(df, "全样本")
    print(slot_df.to_string(index=False))

    # 4. 自相关分析
    print("\n" + "=" * 70)
    print("【2】时段自相关分析（识别趋势 vs 均值回归）")
    print("注：AC(1) < -0.03 → 均值回归 | AC(1) > +0.03 → 趋势延续")
    print("=" * 70)
    ac_df = autocorr_profile(df)
    print(ac_df.to_string(index=False))

    # 5. 星期几效应
    print("\n" + "=" * 70)
    print("【3】星期几效应热力图（均值回报 bps，行=时段，列=星期几）")
    print("=" * 70)
    wd_df = weekday_stats(df)
    print(wd_df.to_string())

    # 6. 波动分层
    print("\n" + "=" * 70)
    print("【4】波动分层下的时段行为对比")
    print("=" * 70)
    tier_stats = vol_tier_stats(df, daily)
    for tier, t_df in tier_stats.items():
        print(f"\n--- {tier} ---")
        print(t_df[["时段", "均值回报(bps)", "上涨比例", "时段Sharpe", "自相关lag1"]].to_string(index=False))

    # 7. ORB 分析
    print("\n" + "=" * 70)
    print("【5】开盘区间（ORB）基础统计")
    print("=" * 70)
    orb_df = opening_range_analysis(df)
    print(f"总交易日：{len(orb_df)}")
    print(f"  OR 平均大小：{orb_df['or_size_pct'].mean():.3f}%")
    print(f"  OR 中位数：{orb_df['or_size_pct'].median():.3f}%")
    print(f"\n  突破上沿概率：{orb_df['break_up'].mean():.1%}")
    print(f"  突破下沿概率：{orb_df['break_down'].mean():.1%}")
    print(f"  双向突破概率（假突破风险）：{orb_df['both_break'].mean():.1%}")
    print(f"\n  突破后平均上延：{orb_df[orb_df['break_up']]['ext_up_pct'].mean():.3f}%")
    print(f"  突破后平均下延：{orb_df[orb_df['break_down']]['ext_dn_pct'].mean():.3f}%")

    print(f"\n  按 OR 大小分层：")
    for tier in ["小OR", "中OR", "大OR"]:
        sub = orb_df[orb_df["or_tier"] == tier]
        print(f"    {tier}（N={len(sub)}, 均值{sub['or_size_pct'].mean():.3f}%）："
              f"  上突破率={sub['break_up'].mean():.1%}，"
              f"  下突破率={sub['break_down'].mean():.1%}，"
              f"  双向={sub['both_break'].mean():.1%}")

    # 8. Power Hour 分析
    print("\n" + "=" * 70)
    print("【6】Power Hour 分析（14:30 VWAP 位置 → 收盘方向预测）")
    print("=" * 70)
    ph_summary, _ = power_hour_analysis(df, daily)
    for k, v in ph_summary.items():
        print(f"  {k}: {v}")

    # 9. 策略适配矩阵
    print("\n" + "=" * 70)
    print("【7】策略适配推荐矩阵")
    print("=" * 70)
    fit_df = strategy_fit_matrix(slot_df, ac_df)
    cols = ["时段", "均值回报(bps)", "上涨比例", "时段Sharpe", "市场性质", "ORB适配", "VWAP适配", "Power Hour适配"]
    print(fit_df[cols].to_string(index=False))

    # 10. 保存结果
    slot_df.to_csv(RESULTS / "slot_stats.csv", index=False, encoding="utf-8-sig")
    ac_df.to_csv(RESULTS   / "autocorr_profile.csv", index=False, encoding="utf-8-sig")
    wd_df.to_csv(RESULTS   / "weekday_heatmap.csv", encoding="utf-8-sig")
    orb_df.to_csv(RESULTS  / "orb_analysis.csv", index=False, encoding="utf-8-sig")
    fit_df.to_csv(RESULTS  / "strategy_fit_matrix.csv", index=False, encoding="utf-8-sig")

    print(f"\n✅ 结果已保存至 {RESULTS}/")

    # 11. 核心结论输出
    print("\n" + "=" * 70)
    print("【核心结论摘要】")
    print("=" * 70)

    vwap_slots = ac_df[ac_df["市场性质"] == "均值回归"]["时段"].tolist()
    trend_slots = ac_df[ac_df["市场性质"] == "趋势"]["时段"].tolist()
    best_slots  = slot_df.nlargest(3, "时段Sharpe")[["时段", "时段Sharpe"]].values.tolist()
    worst_slots = slot_df.nsmallest(3, "时段Sharpe")[["时段", "时段Sharpe"]].values.tolist()

    print(f"\n📈 均值回归时段（VWAP策略优先）：{vwap_slots}")
    print(f"📈 趋势性时段（突破/动量策略优先）：{trend_slots}")
    print(f"\n🏆 最佳 Sharpe 时段：{[f'{s}({r:.3f})' for s,r in best_slots]}")
    print(f"⚠️  最差 Sharpe 时段（建议避开或减仓）：{[f'{s}({r:.3f})' for s,r in worst_slots]}")

    # 星期几建议
    wd_mean = wd_df.mean()
    best_day  = wd_mean.idxmax()
    worst_day = wd_mean.idxmin()
    print(f"\n📅 最佳交易日：{best_day}（均值回报最高）")
    print(f"📅 最差交易日：{worst_day}（均值回报最低）")

    print("\n💡 建议：")
    print("  - VWAP 策略应重点在均值回归时段交易，中场可降低仓位或跳过")
    print("  - ORB 策略应在开盘30min快速判断突破有效性，假突破时段需警惕")
    print("  - Power Hour（14:30~16:00）研究见【6】，趋势延续则有顺势做单机会")


if __name__ == "__main__":
    main()
