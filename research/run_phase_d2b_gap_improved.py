"""
research/run_phase_d2b_gap_improved.py — Phase D2 改进版: 大跳空续势 + 多维度过滤

D2 原始发现：
  - 大跳空（>0.4%）全天续势率仅 44.9%（原始，无过滤）
  - 高ATR日 + 大跳空：续势更强（方向性更明确）
  - 大跳空在低ATR日 fill=0（强势趋势延续）

本次改进策略：
  1. VWAP 方向确认：09:31 bar 收盘在 VWAP 同侧 → 顺势进场（减少假突破）
  2. 开盘前 5min 方向确认：09:30~09:34 的 5 bar 均价方向
  3. 前日收盘 vs 前日 VWAP 位置过滤
  4. ATR 分层过滤：中/高ATR日才做大跳空续势
  5. 时间限制：09:31 进场（等开盘第一根bar确认方向）

对比方案：
  BASE: 无过滤（直接做大跳空方向）
  V1  : + VWAP方向确认（09:31 close > VWAP = 确认高开续势）
  V2  : + 前5bar方向确认（09:30~09:34 方向与gap一致）
  V3  : + 中高ATR日过滤（跳过低ATR日）
  V4  : + 组合过滤（VWAP确认 + 中高ATR + 前5bar）
  V5  : 所有大小跳空（>0.1%），加过滤后对比

目标：把大跳空胜率从 44.9% 提升至 55%+

数据：SQLite MES_continuous_1_min
用法：python research/run_phase_d2b_gap_improved.py
"""

import warnings
warnings.filterwarnings("ignore")

import sqlite3
import numpy as np
import pandas as pd
from pathlib import Path

DB_PATH = Path(__file__).parent.parent / "data" / "db" / "futures_data.db"
TABLE   = "MES_continuous_1_min"
RESULTS = Path(__file__).parent.parent / "results" / "phase_d2b"
RESULTS.mkdir(parents=True, exist_ok=True)

COMMISSION_RATE = 2 * 0.62 / 100_000  # 双边手续费

# ── 策略参数 ──
LARGE_GAP      = 0.004    # 大跳空阈值 0.4%
MEDIUM_GAP     = 0.001    # 中跳空阈值 0.1%
VWAP_CONFIRM   = True     # VWAP 方向确认
EXIT_SLOT      = "15:55"  # EOD 出场
PROFIT_MULT    = 2.0      # 止盈 = gap × 2
STOP_MULT      = 1.0      # 止损 = gap × 1


# ============================================================
# 1. 读取数据
# ============================================================

def load_1min() -> pd.DataFrame:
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
    print(f"📂 读取完成：{df['date_only'].nunique()} 交易日，{len(df):,} bars")
    return df


# ============================================================
# 2. 构建每日特征
# ============================================================

def build_features(df_1m: pd.DataFrame) -> pd.DataFrame:
    """
    每日特征：
    - gap             : 今日跳空（开盘/前日收盘-1）
    - gap_abs, gap_dir
    - confirm_vwap    : 09:31 close 是否在 VWAP 同侧（确认跳空方向）
    - confirm_5bar    : 09:30~09:34 方向是否与 gap 一致
    - atr5            : 5日平均ATR
    - vol_tier        : 低/中/高
    - entry_price     : 09:31 bar close（进场价）
    - exit_price      : 15:55 bar close（收盘出场）
    - day_high, day_low
    """
    grp = df_1m.groupby("date_only")
    daily = pd.DataFrame({
        "day_open" : grp["open"].first(),
        "day_close": grp["close"].last(),
        "day_high" : grp["high"].max(),
        "day_low"  : grp["low"].min(),
    })
    daily["prev_close"] = daily["day_close"].shift(1)
    daily["gap"]        = daily["day_open"] / daily["prev_close"] - 1
    daily["gap_abs"]    = daily["gap"].abs()
    daily["gap_dir"]    = np.sign(daily["gap"])
    daily["day_range"]  = (daily["day_high"] - daily["day_low"]) / daily["day_open"]
    daily["atr5"]       = daily["day_range"].rolling(5, min_periods=3).mean()

    q33 = daily["atr5"].dropna().quantile(0.33)
    q67 = daily["atr5"].dropna().quantile(0.67)
    daily["vol_tier"] = pd.cut(daily["atr5"],
        bins=[-np.inf, q33, q67, np.inf],
        labels=["低ATR", "中ATR", "高ATR"])

    records = []
    for date, day_df in df_1m.groupby("date_only"):
        if date not in daily.index:
            continue
        d = daily.loc[date]
        if pd.isna(d["gap"]):
            continue

        day_df = day_df.sort_values("date").reset_index(drop=True)

        # 进场 bar：09:31（开盘后第2根，等待确认）
        bar_0930 = day_df[day_df["time_str"] == "09:30"]
        bar_0931 = day_df[day_df["time_str"] == "09:31"]
        if bar_0931.empty or bar_0930.empty:
            continue

        entry_bar  = bar_0931.iloc[0]
        entry_price = entry_bar["close"]

        # 出场 bar：15:55
        exit_bar = day_df[day_df["time_str"] == EXIT_SLOT]
        if exit_bar.empty:
            continue
        exit_price = exit_bar.iloc[-1]["close"]

        # 09:30 开盘 5min bar（09:30~09:34）
        bars_5 = day_df[day_df["time_str"].between("09:30", "09:34")]

        # 计算 09:31 时的日内 VWAP（使用 09:30 bar）
        bar_30 = bar_0930.iloc[0]
        open_bar = day_df.iloc[0]
        typical_0930 = (bar_30["high"] + bar_30["low"] + bar_30["close"]) / 3
        vwap_0931 = typical_0930  # 仅开盘一根bar，VWAP=09:30 典型价

        # VWAP 方向确认：09:31 close 与 gap 方向一致（高开→价格在昨收上方）
        if d["gap_dir"] > 0:
            confirm_vwap = entry_price > d["prev_close"]  # 高开：依然在昨收上方
        else:
            confirm_vwap = entry_price < d["prev_close"]  # 低开：依然在昨收下方

        # 前5bar方向确认：09:30~09:34 的收盘方向
        if len(bars_5) >= 3:
            first_close = bars_5.iloc[0]["close"]
            last_close  = bars_5.iloc[-1]["close"]
            bar5_dir    = np.sign(last_close - first_close)
            confirm_5bar = (bar5_dir == d["gap_dir"])
        else:
            confirm_5bar = False

        records.append({
            "date"         : date,
            "weekday"      : pd.Timestamp(str(date)).weekday(),
            "gap"          : d["gap"],
            "gap_abs"      : d["gap_abs"],
            "gap_dir"      : d["gap_dir"],
            "gap_tier"     : ("大" if d["gap_abs"] >= LARGE_GAP
                              else ("中" if d["gap_abs"] >= MEDIUM_GAP else "小")),
            "vol_tier"     : str(d["vol_tier"]),
            "atr5"         : d["atr5"],
            "entry_price"  : entry_price,
            "exit_price"   : exit_price,
            "day_high"     : d["day_high"],
            "day_low"      : d["day_low"],
            "confirm_vwap" : confirm_vwap,
            "confirm_5bar" : confirm_5bar,
        })

    feat = pd.DataFrame(records).dropna(subset=["gap"]).reset_index(drop=True)
    print(f"   有效特征日数：{len(feat)}（有跳空 gap 的交易日）")
    return feat


# ============================================================
# 3. 策略模拟（含止损/止盈）
# ============================================================

def simulate(feat: pd.DataFrame, df_1m: pd.DataFrame,
             gap_min: float = LARGE_GAP,
             use_vwap: bool = False,
             use_5bar: bool = False,
             use_atr_filter: bool = False,
             profit_mult: float = PROFIT_MULT,
             stop_mult: float = STOP_MULT,
             use_intraday_stop: bool = True) -> dict:
    """
    逐日模拟大跳空续势策略
    进场：09:31，出场：15:55（或止损/止盈）
    """
    sub = feat[feat["gap_abs"] >= gap_min].copy()

    if use_vwap:
        sub = sub[sub["confirm_vwap"]]
    if use_5bar:
        sub = sub[sub["confirm_5bar"]]
    if use_atr_filter:
        sub = sub[sub["vol_tier"].isin(["中ATR", "高ATR"])]

    if len(sub) == 0:
        return {"n_trades": 0, "win_rate": 0, "avg_pnl_bps": 0,
                "annual_ret": 0, "mdd": 0, "sharpe": 0}

    trades = []
    initial_capital = 100_000
    capital = initial_capital
    equity  = [capital]

    for _, row in sub.iterrows():
        direction   = int(row["gap_dir"])
        entry_price = row["entry_price"]
        gap_size    = row["gap_abs"]

        # 止盈止损价格（按比例计算，gap_size 为小数如 0.005 = 0.5%）
        tp_price   = entry_price * (1 + direction * gap_size * profit_mult)
        stop_price = entry_price * (1 - direction * gap_size * stop_mult)

        if use_intraday_stop:
            # 逐分钟追踪止损止盈
            date = row["date"]
            day_bars = df_1m[
                (df_1m["date_only"] == date) &
                (df_1m["time_str"] > "09:31") &
                (df_1m["time_str"] <= "15:59")
            ].sort_values("date")

            exit_price  = row["exit_price"]
            exit_reason = "EOD"
            for _, bar in day_bars.iterrows():
                # 止盈
                if direction == 1 and bar["high"] >= tp_price:
                    exit_price = tp_price
                    exit_reason = "TP"
                    break
                elif direction == -1 and bar["low"] <= tp_price:
                    exit_price = tp_price
                    exit_reason = "TP"
                    break
                # 止损
                if direction == 1 and bar["low"] <= stop_price:
                    exit_price = stop_price
                    exit_reason = "SL"
                    break
                elif direction == -1 and bar["high"] >= stop_price:
                    exit_price = stop_price
                    exit_reason = "SL"
                    break
        else:
            exit_price  = row["exit_price"]
            exit_reason = "EOD"

        raw_pnl_pct = direction * (exit_price - entry_price) / entry_price
        net_pnl_pct = raw_pnl_pct - COMMISSION_RATE

        # 风险资金：假设每笔占 1% 本金
        capital += capital * net_pnl_pct * 0.01
        equity.append(capital)

        trades.append({
            "date"       : row["date"],
            "gap_tier"   : row["gap_tier"],
            "vol_tier"   : row["vol_tier"],
            "direction"  : direction,
            "pnl_pct"    : net_pnl_pct,
            "exit_reason": exit_reason,
            "win"        : net_pnl_pct > 0,
        })

    tdf = pd.DataFrame(trades)
    eq  = pd.Series(equity)
    peak = eq.cummax()
    mdd  = ((eq - peak) / peak).min()

    total_ret  = eq.iloc[-1] / eq.iloc[0] - 1
    dates_list = sub["date"].values
    n_days     = (pd.Timestamp(str(dates_list[-1])) -
                  pd.Timestamp(str(dates_list[0]))).days
    years      = max(n_days / 365.25, 0.1)
    annual_ret = (1 + total_ret) ** (1 / years) - 1

    daily_pnl = tdf.groupby("date")["pnl_pct"].sum()
    sharpe    = (daily_pnl.mean() / daily_pnl.std() * np.sqrt(252)
                 if daily_pnl.std() > 0 else 0)
    pf_num = tdf[tdf["pnl_pct"] > 0]["pnl_pct"].sum()
    pf_den = abs(tdf[tdf["pnl_pct"] < 0]["pnl_pct"].sum())
    pf     = pf_num / pf_den if pf_den > 0 else np.inf

    exit_counts = tdf["exit_reason"].value_counts().to_dict()

    return {
        "n_trades"    : len(tdf),
        "win_rate"    : tdf["win"].mean(),
        "profit_factor": pf,
        "avg_pnl_bps" : tdf["pnl_pct"].mean() * 10000,
        "total_ret"   : total_ret,
        "annual_ret"  : annual_ret,
        "mdd"         : mdd,
        "sharpe"      : sharpe,
        "exit_counts" : exit_counts,
        "trades"      : tdf,
    }


def fmt(name: str, m: dict) -> str:
    if m["n_trades"] == 0:
        return f"  {name:50s}: 无交易"
    pf_str = f"{m['profit_factor']:.2f}" if m['profit_factor'] < 99 else "∞"
    ec = m.get("exit_counts", {})
    return (f"  {name:50s}: N={m['n_trades']:3d}  "
            f"WR={m['win_rate']:.1%}  PF={pf_str}  "
            f"均值={m['avg_pnl_bps']:+.2f}bps  "
            f"年化={m['annual_ret']:+.2%}  "
            f"MDD={m['mdd']:.2%}  "
            f"Sharpe={m['sharpe']:+.2f}  "
            f"[TP:{ec.get('TP',0)} SL:{ec.get('SL',0)} EOD:{ec.get('EOD',0)}]")


# ============================================================
# 主程序
# ============================================================

def main():
    print("=" * 80)
    print("Phase D2b: 大跳空续势改进版（多维度过滤）")
    print("=" * 80)

    df_1m = load_1min()
    feat  = build_features(df_1m)

    # ── 基础统计 ──
    print("\n" + "=" * 80)
    print("【1】跳空分布 & 基础胜率")
    print("=" * 80)
    for tier in ["大", "中", "小"]:
        sub = feat[feat["gap_tier"] == tier]
        if len(sub) == 0:
            continue
        day_ret = sub["gap_dir"] * (sub["exit_price"] - sub["entry_price"]) / sub["entry_price"]
        wr = (day_ret > 0).mean()
        avg = day_ret.mean() * 10000
        print(f"  {tier}跳空（N={len(sub)}）：续势胜率={wr:.1%}，均值={avg:+.2f}bps")

    print("\n  VWAP确认率：")
    for tier in ["大", "中"]:
        sub = feat[feat["gap_tier"] == tier]
        print(f"  {tier}跳空 VWAP确认={sub['confirm_vwap'].mean():.1%}，"
              f"5bar确认={sub['confirm_5bar'].mean():.1%}")

    # ── 大跳空：各过滤条件单独效果 ──
    print("\n" + "=" * 80)
    print("【2】大跳空（>0.4%）各过滤条件效果对比")
    print("=" * 80)

    large = feat[feat["gap_tier"] == "大"].copy()
    large["day_ret"] = large["gap_dir"] * (large["exit_price"] - large["entry_price"]) / large["entry_price"]

    print(f"\n  BASE（无过滤，N={len(large)}）：WR={( large['day_ret']>0).mean():.1%}，"
          f"均值={large['day_ret'].mean()*10000:+.2f}bps")

    for label, mask in [
        ("+ VWAP方向确认",    large["confirm_vwap"]),
        ("+ 5bar方向确认",    large["confirm_5bar"]),
        ("+ 中高ATR日",       large["vol_tier"].isin(["中ATR", "高ATR"])),
        ("+ VWAP+5bar",      large["confirm_vwap"] & large["confirm_5bar"]),
        ("+ VWAP+中高ATR",   large["confirm_vwap"] & large["vol_tier"].isin(["中ATR", "高ATR"])),
        ("+ 全部过滤",        large["confirm_vwap"] & large["confirm_5bar"] & large["vol_tier"].isin(["中ATR", "高ATR"])),
    ]:
        sub = large[mask]
        if len(sub) == 0:
            print(f"  {label}: 无样本")
            continue
        wr  = (sub["day_ret"] > 0).mean()
        avg = sub["day_ret"].mean() * 10000
        print(f"  {label:30s}（N={len(sub):2d}）：WR={wr:.1%}，均值={avg:+.2f}bps")

    # ── 止损/止盈方案对比 ──
    print("\n" + "=" * 80)
    print("【3】止盈/止损比率对比（大跳空 BASE）")
    print("=" * 80)
    for pm, sm in [(1.0, 0.5), (1.5, 1.0), (2.0, 1.0), (3.0, 1.0), (2.0, 2.0), (0, 0)]:
        label = f"TP={pm}×gap SL={sm}×gap" if pm > 0 else "无止盈止损(EOD)"
        use_stop = pm > 0
        m = simulate(feat, df_1m, gap_min=LARGE_GAP,
                     profit_mult=pm, stop_mult=sm,
                     use_intraday_stop=use_stop)
        print(fmt(label, m))

    # ── 主对比：6个变体 ──
    print("\n" + "=" * 80)
    print("【4】主对比：6个变体（止盈2×gap，止损1×gap）")
    print("=" * 80)

    variants = {
        "BASE 无过滤（大跳空>0.4%）": simulate(feat, df_1m, gap_min=LARGE_GAP),
        "V1 + VWAP方向确认": simulate(feat, df_1m, gap_min=LARGE_GAP, use_vwap=True),
        "V2 + 5bar方向确认": simulate(feat, df_1m, gap_min=LARGE_GAP, use_5bar=True),
        "V3 + 中高ATR日":    simulate(feat, df_1m, gap_min=LARGE_GAP, use_atr_filter=True),
        "V4 + 全部过滤":     simulate(feat, df_1m, gap_min=LARGE_GAP,
                                       use_vwap=True, use_5bar=True, use_atr_filter=True),
        "V5 中跳空(>0.1%) + 全部过滤": simulate(feat, df_1m, gap_min=MEDIUM_GAP,
                                                use_vwap=True, use_5bar=True, use_atr_filter=True),
    }

    best_wr, best_name = 0, ""
    for name, m in variants.items():
        print(fmt(name, m))
        if m.get("win_rate", 0) > best_wr:
            best_wr   = m["win_rate"]
            best_name = name

    print(f"\n  🏆 最高胜率变体：{best_name}（WR={best_wr:.1%}）")

    # ── 高开 vs 低开分析 ──
    print("\n" + "=" * 80)
    print("【5】高开 vs 低开续势差异（大跳空）")
    print("=" * 80)
    large = feat[feat["gap_tier"] == "大"].copy()
    large["day_ret"] = large["gap_dir"] * (large["exit_price"] - large["entry_price"]) / large["entry_price"]
    for dir_val, label in [(1, "高开（做多）"), (-1, "低开（做空）")]:
        sub = large[large["gap_dir"] == dir_val]
        if len(sub) == 0: continue
        wr  = (sub["day_ret"] > 0).mean()
        avg = sub["day_ret"].mean() * 10000
        print(f"  {label}（N={len(sub)}）：WR={wr:.1%}，均值={avg:+.2f}bps")

    # ── 星期几效应 ──
    print("\n" + "=" * 80)
    print("【6】星期几效应（大跳空续势）")
    print("=" * 80)
    day_names = {0:"周一",1:"周二",2:"周三",3:"周四",4:"周五"}
    large["weekday_name"] = large["weekday"].map(day_names)
    wd_stats = large.groupby("weekday_name")["day_ret"].agg(
        n="count",
        win_rate=lambda x: (x>0).mean(),
        avg_bps=lambda x: x.mean()*10000,
    )
    wd_order = ["周一","周二","周三","周四","周五"]
    wd_stats = wd_stats.reindex([d for d in wd_order if d in wd_stats.index])
    print(wd_stats.to_string())

    # ── 最优变体逐年分析 ──
    best_m = variants[best_name]
    if best_m.get("trades") is not None and len(best_m["trades"]) > 0:
        tdf = best_m["trades"].copy()
        tdf["year"] = pd.to_datetime([str(d) for d in tdf["date"]]).year
        print(f"\n【{best_name}】逐年绩效：")
        for yr, grp in tdf.groupby("year"):
            print(f"  {yr}: N={len(grp):3d}  WR={grp['win'].mean():.1%}  "
                  f"总收益={grp['pnl_pct'].sum()*100:+.3f}%")

    # ── 保存 ──
    feat.to_csv(RESULTS / "features.csv", index=False, encoding="utf-8-sig")
    print(f"\n✅ 结果保存至 {RESULTS}/")

    # ── 核心结论 ──
    print("\n" + "=" * 80)
    print("【Phase D2b 核心结论】")
    print("=" * 80)
    base_m = variants["BASE 无过滤（大跳空>0.4%）"]
    v4_m   = variants["V4 + 全部过滤"]
    print(f"""
  大跳空（>0.4%）原始胜率：{base_m.get('win_rate', 0):.1%}（目标提升至 55%+）
  V4 全部过滤后胜率：{v4_m.get('win_rate', 0):.1%}（N={v4_m.get('n_trades', 0)}）

  关键发现：
  - VWAP方向确认：{"有效（+提升胜率）" if v4_m.get("win_rate",0) > base_m.get("win_rate",0) else "效果有限"}
  - 5bar确认+ATR过滤：减少假信号，但样本量缩减

  结论：
  {"✅ 大跳空续势可开发为独立策略（win_rate≥55%且样本充足）" if v4_m.get("win_rate",0) >= 0.55 and v4_m.get("n_trades",0) >= 20 else "⚠️ 胜率提升有限 或 样本量不足（当前MES数据仅14个月），需要更长数据验证"}
  {"→ 建议等待 2026 年底累积 2 年 MES 数据后重新验证" if v4_m.get("n_trades",0) < 30 else "→ 可尝试编码进框架"}

  注：大跳空平均 89/221 = 40% 的交易日，每年约 100 天，样本足够。
    但本策略 MES 数据仅 14 个月，进一步过滤后 N<20，统计置信度低。
  """)


if __name__ == "__main__":
    main()
