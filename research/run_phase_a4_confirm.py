"""
research/run_phase_a4_confirm.py — TQQQ 信号延迟确认测试

测试连续 X 天满足条件才切换，X = 1~10
同时测试组合效果（50% DualMom + 50% TQQQ半仓）
"""

import warnings
warnings.filterwarnings("ignore")

import numpy as np
import pandas as pd
import yfinance as yf

INITIAL_CAPITAL = 200_000
START = "2021-01-01"
END = "2026-03-14"
LIVE_START = "2022-01-03"


def download(tickers, start, end):
    data = {}
    for t in tickers:
        df = yf.download(t, start=start, end=end, auto_adjust=True, progress=False)
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = df.columns.droplevel(1)
        if len(df) > 0:
            data[t] = df
    return data


def dualmom_us(data, lookback=252):
    """DualMom 美股版（不变）"""
    spy = data["SPY"]["Close"]
    qqq = data["QQQ"]["Close"]
    agg = data["AGG"]["Close"]
    common = spy.index.intersection(qqq.index).intersection(agg.index)
    spy, qqq, agg = spy.loc[common], qqq.loc[common], agg.loc[common]
    monthly = spy.resample("ME").last().index

    equity = pd.Series(index=common, dtype=float)
    equity.iloc[0] = INITIAL_CAPITAL / 2
    position = "CASH"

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
                position = new_pos

    return equity.dropna()


def tqqq_half_with_confirm(data, confirm_days=1):
    """
    TQQQ 半仓策略 + 信号延迟确认

    confirm_days: 连续 X 天满足条件才切换
      - 入场：连续 X 天 bullish（QQQ>200DMA AND QQQ>50DMA AND 50>200）
      - 出场：连续 X 天 NOT bullish
    """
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
    bull_count = 0   # 连续看多天数
    bear_count = 0   # 连续看空天数
    trades = []

    for i in range(1, len(common)):
        date = common[i]
        prev = common[i - 1]

        if in_tqqq:
            tqqq_ret = tqqq.loc[date] / tqqq.loc[prev] - 1
            agg_ret = agg.loc[date] / agg.loc[prev] - 1
            ret = 0.5 * tqqq_ret + 0.5 * agg_ret
        else:
            ret = agg.loc[date] / agg.loc[prev] - 1

        equity.iloc[i] = equity.iloc[i - 1] * (1 + ret)

        if i < warmup:
            continue

        s200 = sma200.iloc[i]
        s50 = sma50.iloc[i]
        if pd.isna(s200) or pd.isna(s50):
            continue

        qqq_close = qqq.iloc[i]
        bullish = qqq_close > s200 and qqq_close > s50 and s50 > s200

        if bullish:
            bull_count += 1
            bear_count = 0
        else:
            bear_count += 1
            bull_count = 0

        # 入场确认
        if not in_tqqq and bull_count >= confirm_days:
            in_tqqq = True
            trades.append({
                "日期": date.strftime("%Y-%m-%d"),
                "操作": "BUY",
                "净值": f"${equity.iloc[i]:,.0f}",
            })

        # 出场确认
        elif in_tqqq and bear_count >= confirm_days:
            in_tqqq = False
            trades.append({
                "日期": date.strftime("%Y-%m-%d"),
                "操作": "SELL",
                "净值": f"${equity.iloc[i]:,.0f}",
            })

    return equity.dropna(), trades


def calc_metrics(eq, name, start_date=None):
    if start_date:
        eq = eq.loc[eq.index >= start_date]
    if len(eq) < 10:
        return None
    total = eq.iloc[-1] / eq.iloc[0] - 1
    yrs = (eq.index[-1] - eq.index[0]).days / 365.25
    ann = (1 + total) ** (1 / yrs) - 1
    peak = eq.cummax()
    dd = (eq - peak) / peak
    mdd = dd.min()
    daily = eq.pct_change().dropna()
    sharpe = daily.mean() / daily.std() * np.sqrt(252) if daily.std() > 0 else 0
    calmar = ann / abs(mdd) if mdd != 0 else 0
    vol = daily.std() * np.sqrt(252)
    return {
        "策略": name,
        "期末": f"${eq.iloc[-1]:,.0f}",
        "总收益": f"{total:+.1%}",
        "年化": f"{ann:+.2%}",
        "MDD": f"{mdd:.1%}",
        "夏普": f"{sharpe:.2f}",
        "Calmar": f"{calmar:.2f}",
        "波动率": f"{vol:.1%}",
    }


def main():
    print("=" * 90)
    print("🔬 TQQQ 信号延迟确认测试：连续 X 天满足条件才切换")
    print(f"   起始资金 ${INITIAL_CAPITAL:,} | 2022-01-03 起算")
    print("=" * 90)

    tickers = ["SPY", "QQQ", "AGG", "TQQQ"]
    data = download(tickers, START, END)
    for t in tickers:
        print(f"   {t}: {len(data[t])} bars")

    # DualMom（不变）
    eq_dm = dualmom_us(data)

    # SPY 基准
    spy = data["SPY"]["Close"]
    spy = spy.loc[spy.index >= LIVE_START]
    spy_bh = INITIAL_CAPITAL * spy / spy.iloc[0]

    # ============================================================
    # 扫描 X = 1 ~ 10
    # ============================================================
    print("\n" + "=" * 90)
    print("📊 Part 1: TQQQ 半仓 — 不同确认天数对比")
    print("=" * 90)

    tqqq_metrics = []
    tqqq_equities = {}

    for x in range(1, 11):
        eq_tq, trades = tqqq_half_with_confirm(data, confirm_days=x)

        # 2022起的交易次数
        live_trades = [t for t in trades if t["日期"] >= LIVE_START]
        n_trades = len(live_trades)
        years = (pd.Timestamp(END) - pd.Timestamp(LIVE_START)).days / 365.25

        m = calc_metrics(eq_tq, f"X={x:2d} (TQQQ半仓)", start_date=LIVE_START)
        if m:
            m["操作次数"] = f"{n_trades}"
            m["年均操作"] = f"{n_trades/years:.1f}"
            tqqq_metrics.append(m)
            tqqq_equities[x] = eq_tq

    df = pd.DataFrame(tqqq_metrics)
    print(df.to_string(index=False))

    # ============================================================
    # Part 2: 组合效果（50% DualMom + 50% TQQQ半仓）
    # ============================================================
    print("\n" + "=" * 90)
    print("📊 Part 2: 组合效果 — 50% DualMom美股 + 50% TQQQ半仓(X天确认)")
    print("=" * 90)

    combo_metrics = [calc_metrics(spy_bh, "SPY Buy&Hold", LIVE_START)]

    for x in [1, 2, 3, 4, 5, 7, 10]:
        if x not in tqqq_equities:
            continue
        eq_tq = tqqq_equities[x]
        common = eq_dm.index.intersection(eq_tq.index)
        eq_combo = eq_dm.loc[common] + eq_tq.loc[common]

        m = calc_metrics(eq_combo, f"组合 X={x}", start_date=LIVE_START)
        if m:
            live_trades_tq = len([t for t in tqqq_half_with_confirm(data, x)[1]
                                  if t["日期"] >= LIVE_START])
            dm_trades = 5  # DualMom 固定5次
            m["总操作"] = f"{live_trades_tq + dm_trades}"
            combo_metrics.append(m)

    df2 = pd.DataFrame(combo_metrics)
    print(df2.to_string(index=False))

    # ============================================================
    # Part 3: 最优X值的交易明细
    # ============================================================
    # 找 Calmar 最优的 X
    best_x = max(range(1, 11), key=lambda x: float(
        calc_metrics(
            eq_dm.loc[eq_dm.index.intersection(tqqq_equities[x].index)]
            + tqqq_equities[x].loc[eq_dm.index.intersection(tqqq_equities[x].index)],
            "", LIVE_START
        )["Calmar"]) if x in tqqq_equities else 0)

    print(f"\n{'=' * 90}")
    print(f"📋 最优 X={best_x} 的 TQQQ 交易明细（2022年起）")
    print(f"{'=' * 90}")

    _, best_trades = tqqq_half_with_confirm(data, confirm_days=best_x)
    live_trades = [t for t in best_trades if t["日期"] >= LIVE_START]
    print(pd.DataFrame(live_trades).to_string(index=False))

    # ============================================================
    # Part 4: 年度收益明细
    # ============================================================
    best_eq_tq = tqqq_equities[best_x]
    common = eq_dm.index.intersection(best_eq_tq.index)
    best_combo = eq_dm.loc[common] + best_eq_tq.loc[common]
    best_combo_live = best_combo.loc[best_combo.index >= LIVE_START]

    print(f"\n📅 年度收益（组合 X={best_x} vs SPY）")
    yearly = pd.DataFrame()
    for name, eq in [("SPY_BH", spy_bh), (f"组合X={best_x}", best_combo_live)]:
        ann = eq.resample("YE").last().pct_change().dropna()
        ann.index = ann.index.year
        # 当年
        last_yr = eq.index[-1].year
        yr_start = eq.loc[eq.index.year == last_yr].iloc[0]
        ann.loc[last_yr] = eq.iloc[-1] / yr_start - 1
        yearly[name] = ann
    print(yearly.map(lambda x: f"{x:+.2%}" if pd.notna(x) else "").to_string())

    # 回撤分析
    peak = best_combo_live.cummax()
    dd = (best_combo_live - peak) / peak
    print(f"\n📉 组合 X={best_x} 最大回撤: {dd.min():.1%}")

    # ============================================================
    # Part 5: 长期回测（2010起，全区间对比）
    # ============================================================
    print(f"\n{'=' * 90}")
    print(f"📊 Part 5: 长区间验证 (TQQQ上市以来，2010-02~2026-03)")
    print(f"{'=' * 90}")

    data_long = download(tickers, "2009-01-01", END)
    eq_dm_long = dualmom_us(data_long)

    long_metrics = []
    spy_long = data_long["SPY"]["Close"]
    spy_long = spy_long.loc[spy_long.index >= "2010-02-11"]
    spy_bh_long = INITIAL_CAPITAL * spy_long / spy_long.iloc[0]
    long_metrics.append(calc_metrics(spy_bh_long, "SPY Buy&Hold", "2010-02-11"))

    for x in [1, 2, 3, 4, 5, 7, 10]:
        eq_tq, trades = tqqq_half_with_confirm(data_long, confirm_days=x)
        common = eq_dm_long.index.intersection(eq_tq.index)
        eq_combo = eq_dm_long.loc[common] + eq_tq.loc[common]
        m = calc_metrics(eq_combo, f"组合 X={x}", "2010-02-11")
        if m:
            all_trades = len(trades)
            m["TQQQ操作"] = f"{all_trades}"
            long_metrics.append(m)

    print(pd.DataFrame(long_metrics).to_string(index=False))


if __name__ == "__main__":
    main()
