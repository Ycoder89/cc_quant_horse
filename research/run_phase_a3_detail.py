"""
research/run_phase_a3_detail.py — 组合推荐方案详细分析

$200,000 起步，2022-01-01 至今
50% DualMom美股(SPY/QQQ/AGG) + 50% TQQQ半仓(保守三条件)
"""

import warnings
warnings.filterwarnings("ignore")

import numpy as np
import pandas as pd
import yfinance as yf

INITIAL_CAPITAL = 200_000
START = "2021-01-01"  # 多取1年做预热（252天回看）
END = "2026-03-14"
LIVE_START = "2022-01-03"  # 实际计算起点


def download(tickers, start, end):
    data = {}
    for t in tickers:
        df = yf.download(t, start=start, end=end, auto_adjust=True, progress=False)
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = df.columns.droplevel(1)
        if len(df) > 0:
            data[t] = df
    return data


# ============================================================
# DualMom 美股 — 详细版（记录每次操作）
# ============================================================
def dualmom_us_detailed(data, lookback=252):
    spy = data["SPY"]["Close"]
    qqq = data["QQQ"]["Close"]
    agg = data["AGG"]["Close"]
    common = spy.index.intersection(qqq.index).intersection(agg.index)
    spy, qqq, agg = spy.loc[common], qqq.loc[common], agg.loc[common]
    monthly = spy.resample("ME").last().index

    equity = pd.Series(index=common, dtype=float)
    equity.iloc[0] = INITIAL_CAPITAL / 2  # 50% 配给这个策略
    position = "CASH"
    trades = []

    for i in range(1, len(common)):
        date = common[i]
        prev = common[i - 1]
        if position == "SPY":
            ret = spy.loc[date] / spy.loc[prev] - 1
        elif position == "QQQ":
            ret = qqq.loc[date] / qqq.loc[prev] - 1
        elif position == "AGG":
            ret = agg.loc[date] / agg.loc[prev] - 1
        else:
            ret = 0.0
        equity.iloc[i] = equity.iloc[i - 1] * (1 + ret)

        if date in monthly and i >= lookback:
            spy_mom = spy.iloc[i] / spy.iloc[i - lookback] - 1
            qqq_mom = qqq.iloc[i] / qqq.iloc[i - lookback] - 1
            best = max(spy_mom, qqq_mom)
            if best <= 0:
                new_pos = "AGG"
            elif spy_mom >= qqq_mom:
                new_pos = "SPY"
            else:
                new_pos = "QQQ"

            if new_pos != position:
                trades.append({
                    "日期": date.strftime("%Y-%m-%d"),
                    "操作": f"{position} → {new_pos}",
                    "SPY动量": f"{spy_mom:+.1%}",
                    "QQQ动量": f"{qqq_mom:+.1%}",
                    "该策略净值": f"${equity.iloc[i]:,.0f}",
                })
                position = new_pos

    return equity.dropna(), trades, position


# ============================================================
# TQQQ 半仓 — 详细版
# ============================================================
def tqqq_half_detailed(data):
    qqq = data["QQQ"]["Close"]
    tqqq = data["TQQQ"]["Close"]
    agg = data["AGG"]["Close"]
    common = qqq.index.intersection(tqqq.index).intersection(agg.index)
    qqq, tqqq, agg = qqq.loc[common], tqqq.loc[common], agg.loc[common]

    sma200 = qqq.rolling(200).mean()
    sma50 = qqq.rolling(50).mean()
    warmup = 210

    equity = pd.Series(index=common, dtype=float)
    equity.iloc[0] = INITIAL_CAPITAL / 2
    in_tqqq = False
    trades = []

    for i in range(1, len(common)):
        date = common[i]
        prev = common[i - 1]

        # 半仓：50% TQQQ（或现金）+ 50% AGG
        if in_tqqq:
            tqqq_ret = tqqq.loc[date] / tqqq.loc[prev] - 1
            agg_ret = agg.loc[date] / agg.loc[prev] - 1
            ret = 0.5 * tqqq_ret + 0.5 * agg_ret
        else:
            agg_ret = agg.loc[date] / agg.loc[prev] - 1
            ret = agg_ret  # 非持仓期全部 AGG

        equity.iloc[i] = equity.iloc[i - 1] * (1 + ret)

        if i < warmup:
            continue

        s200 = sma200.iloc[i]
        s50 = sma50.iloc[i]
        if pd.isna(s200) or pd.isna(s50):
            continue

        qqq_close = qqq.iloc[i]
        bullish = qqq_close > s200 and qqq_close > s50 and s50 > s200

        if bullish and not in_tqqq:
            in_tqqq = True
            trades.append({
                "日期": date.strftime("%Y-%m-%d"),
                "操作": "买入 TQQQ（50%仓位）",
                "QQQ": f"${qqq_close:.2f}",
                "200DMA": f"${s200:.2f}",
                "50DMA": f"${s50:.2f}",
                "该策略净值": f"${equity.iloc[i]:,.0f}",
            })
        elif not bullish and in_tqqq:
            in_tqqq = False
            trades.append({
                "日期": date.strftime("%Y-%m-%d"),
                "操作": "卖出 TQQQ → 全部AGG",
                "QQQ": f"${qqq_close:.2f}",
                "200DMA": f"${s200:.2f}",
                "50DMA": f"${s50:.2f}",
                "该策略净值": f"${equity.iloc[i]:,.0f}",
            })

    return equity.dropna(), trades, in_tqqq


def main():
    print("=" * 80)
    print(f"📊 组合详细分析: 50% DualMom美股 + 50% TQQQ半仓")
    print(f"   起始资金: ${INITIAL_CAPITAL:,}  |  起算日: {LIVE_START}")
    print("=" * 80)

    tickers = ["SPY", "QQQ", "AGG", "TQQQ"]
    data = download(tickers, START, END)
    for t in tickers:
        print(f"   {t}: {len(data[t])} bars, {data[t].index[0].date()} ~ {data[t].index[-1].date()}")

    # ---- 运行两个子策略 ----
    eq_dm, trades_dm, dm_pos = dualmom_us_detailed(data)
    eq_tqqq, trades_tqqq, tqqq_pos = tqqq_half_detailed(data)

    # ---- 合成组合权益 ----
    common = eq_dm.index.intersection(eq_tqqq.index)
    eq_combined = eq_dm.loc[common] + eq_tqqq.loc[common]

    # 截取到 LIVE_START 之后
    live_mask = common >= LIVE_START
    eq_live = eq_combined.loc[live_mask]
    eq_dm_live = eq_dm.loc[live_mask]
    eq_tqqq_live = eq_tqqq.loc[live_mask]

    # SPY 基准
    spy_prices = data["SPY"]["Close"].loc[data["SPY"]["Close"].index >= LIVE_START]
    spy_bh = INITIAL_CAPITAL * spy_prices / spy_prices.iloc[0]

    # ============================================================
    # 操作记录
    # ============================================================
    print("\n" + "=" * 80)
    print("📋 DualMom 美股 操作记录（2022年起）")
    print("=" * 80)
    dm_live_trades = [t for t in trades_dm if t["日期"] >= LIVE_START]
    if dm_live_trades:
        df_dm = pd.DataFrame(dm_live_trades)
        print(df_dm.to_string(index=False))
        print(f"\n   总操作次数: {len(dm_live_trades)} 次")
        years = (pd.Timestamp(END) - pd.Timestamp(LIVE_START)).days / 365.25
        print(f"   年均操作: {len(dm_live_trades)/years:.1f} 次/年")
    print(f"   当前持仓: {dm_pos}")

    print("\n" + "=" * 80)
    print("📋 TQQQ 半仓 操作记录（2022年起）")
    print("=" * 80)
    tqqq_live_trades = [t for t in trades_tqqq if t["日期"] >= LIVE_START]
    if tqqq_live_trades:
        df_tq = pd.DataFrame(tqqq_live_trades)
        print(df_tq.to_string(index=False))
        print(f"\n   总操作次数: {len(tqqq_live_trades)} 次")
        years = (pd.Timestamp(END) - pd.Timestamp(LIVE_START)).days / 365.25
        print(f"   年均操作: {len(tqqq_live_trades)/years:.1f} 次/年")
    print(f"   当前持仓: {'50%TQQQ+50%AGG' if tqqq_pos else '100%AGG'}")

    total_trades = len(dm_live_trades) + len(tqqq_live_trades)
    print(f"\n   📌 组合总操作次数: {total_trades} 次 ({total_trades/years:.1f} 次/年)")

    # ============================================================
    # 绩效
    # ============================================================
    print("\n" + "=" * 80)
    print("💰 绩效汇总（2022-01-03 至今）")
    print("=" * 80)

    def metrics(eq, name):
        total = eq.iloc[-1] / eq.iloc[0] - 1
        yrs = (eq.index[-1] - eq.index[0]).days / 365.25
        ann = (1 + total) ** (1 / yrs) - 1
        peak = eq.cummax()
        dd = (eq - peak) / peak
        mdd = dd.min()
        daily = eq.pct_change().dropna()
        sharpe = daily.mean() / daily.std() * np.sqrt(252)
        calmar = ann / abs(mdd) if mdd != 0 else 0
        vol = daily.std() * np.sqrt(252)
        return {
            "策略": name,
            "期末净值": f"${eq.iloc[-1]:,.0f}",
            "总收益": f"{total:+.2%}",
            "年化": f"{ann:+.2%}",
            "MDD": f"{mdd:.1%}",
            "夏普": f"{sharpe:.2f}",
            "Calmar": f"{calmar:.2f}",
            "波动率": f"{vol:.1%}",
        }

    results = [
        metrics(spy_bh, "SPY Buy&Hold（基准）"),
        metrics(eq_dm_live, "DualMom 美股（50%资金）"),
        metrics(eq_tqqq_live, "TQQQ 半仓（50%资金）"),
        metrics(eq_live, "📌 组合合计"),
    ]
    print(pd.DataFrame(results).to_string(index=False))

    # ---- 年度收益 ----
    print("\n📅 年度收益")
    yearly = pd.DataFrame()
    for name, eq in [("SPY_BH", spy_bh), ("DualMom", eq_dm_live),
                      ("TQQQ半仓", eq_tqqq_live), ("组合", eq_live)]:
        ann = eq.resample("YE").last().pct_change().dropna()
        ann.index = ann.index.year
        yearly[name] = ann
    # 加上当前年份（未满年）
    for name, eq in [("SPY_BH", spy_bh), ("DualMom", eq_dm_live),
                      ("TQQQ半仓", eq_tqqq_live), ("组合", eq_live)]:
        last_year = eq.index[-1].year
        year_start = eq.loc[eq.index.year == last_year].iloc[0]
        year_end = eq.iloc[-1]
        yearly.loc[last_year, name] = year_end / year_start - 1

    print(yearly.map(lambda x: f"{x:+.2%}" if pd.notna(x) else "").to_string())

    # ---- 月度收益热力图（文字版）----
    print("\n📅 月度收益（组合）")
    monthly_ret = eq_live.resample("ME").last().pct_change().dropna()
    monthly_df = pd.DataFrame({
        "年": monthly_ret.index.year,
        "月": monthly_ret.index.month,
        "收益": monthly_ret.values,
    })
    pivot = monthly_df.pivot_table(index="年", columns="月", values="收益")
    pivot.columns = [f"{m}月" for m in pivot.columns]
    print(pivot.map(lambda x: f"{x:+.1%}" if pd.notna(x) else "    ").to_string())

    # ---- 回撤分析 ----
    print("\n📉 最大回撤 Top 5")
    peak = eq_live.cummax()
    dd = (eq_live - peak) / peak

    # 找回撤区间
    in_dd = False
    dd_periods = []
    for i in range(len(dd)):
        if dd.iloc[i] < -0.01 and not in_dd:
            dd_start = dd.index[i]
            in_dd = True
            dd_low = dd.iloc[i]
            dd_low_date = dd.index[i]
        elif in_dd:
            if dd.iloc[i] < dd_low:
                dd_low = dd.iloc[i]
                dd_low_date = dd.index[i]
            if dd.iloc[i] >= 0 or i == len(dd) - 1:
                dd_periods.append({
                    "起始": dd_start.strftime("%Y-%m-%d"),
                    "谷底": dd_low_date.strftime("%Y-%m-%d"),
                    "恢复": dd.index[i].strftime("%Y-%m-%d") if dd.iloc[i] >= 0 else "未恢复",
                    "深度": f"{dd_low:.1%}",
                    "天数": (dd.index[i] - dd_start).days,
                })
                in_dd = False

    dd_df = pd.DataFrame(dd_periods)
    dd_df["深度值"] = dd_df["深度"].apply(lambda x: float(x.strip("%")) / 100)
    dd_df = dd_df.sort_values("深度值").head(5).drop(columns=["深度值"])
    print(dd_df.to_string(index=False))


if __name__ == "__main__":
    main()
