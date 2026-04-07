"""
research/run_phase_a5_freq.py — DualMom 检查频率对比：月度 vs 双周 vs 周度
"""
import warnings; warnings.filterwarnings("ignore")
import numpy as np, pandas as pd, yfinance as yf

CAPITAL = 200_000
START, END, LIVE = "2021-01-01", "2026-03-14", "2022-01-03"
LONG_START_DL, LONG_START = "2009-01-01", "2010-02-11"


def dl(tickers, start, end):
    data = {}
    for t in tickers:
        df = yf.download(t, start=start, end=end, auto_adjust=True, progress=False)
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = df.columns.droplevel(1)
        if len(df) > 0:
            data[t] = df
    return data


def dualmom(spy, qqq, agg, freq="ME", lookback=252):
    """返回 equity, trade_count(LIVE之后), trade_list"""
    ci = spy.index.intersection(qqq.index).intersection(agg.index)
    s, q, a = spy.loc[ci], qqq.loc[ci], agg.loc[ci]
    rebal = s.resample(freq).last().index

    eq = pd.Series(index=ci, dtype=float)
    eq.iloc[0] = CAPITAL / 2
    pos = "CASH"
    trades = 0
    trade_list = []

    for i in range(1, len(ci)):
        d, p = ci[i], ci[i - 1]
        r = {"SPY": s.loc[d]/s.loc[p]-1, "QQQ": q.loc[d]/q.loc[p]-1,
             "AGG": a.loc[d]/a.loc[p]-1}.get(pos, 0)
        eq.iloc[i] = eq.iloc[i - 1] * (1 + r)

        if d in rebal and i >= lookback:
            sm = s.iloc[i] / s.iloc[i - lookback] - 1
            qm = q.iloc[i] / q.iloc[i - lookback] - 1
            best = max(sm, qm)
            np_ = "AGG" if best <= 0 else ("SPY" if sm >= qm else "QQQ")
            if np_ != pos:
                if str(d.date()) >= LIVE:
                    trades += 1
                    trade_list.append(f"  {d.date()} {pos}->{np_}")
                pos = np_

    return eq.dropna(), trades, trade_list


def tqqq_half(qqq_prices, tqqq_prices, agg_prices, confirm=2):
    ci = qqq_prices.index.intersection(tqqq_prices.index).intersection(agg_prices.index)
    q, t, a = qqq_prices.loc[ci], tqqq_prices.loc[ci], agg_prices.loc[ci]
    s200, s50 = q.rolling(200).mean(), q.rolling(50).mean()

    eq = pd.Series(index=ci, dtype=float)
    eq.iloc[0] = CAPITAL / 2
    in_t = False
    bc = brc = 0
    trades = 0

    for i in range(1, len(ci)):
        d, p = ci[i], ci[i - 1]
        if in_t:
            r = 0.5 * (t.loc[d]/t.loc[p]-1) + 0.5 * (a.loc[d]/a.loc[p]-1)
        else:
            r = a.loc[d] / a.loc[p] - 1
        eq.iloc[i] = eq.iloc[i - 1] * (1 + r)

        if i < 210:
            continue
        sv, sf = s200.iloc[i], s50.iloc[i]
        if pd.isna(sv) or pd.isna(sf):
            continue
        qc = q.iloc[i]
        bull = qc > sv and qc > sf and sf > sv
        if bull:
            bc += 1; brc = 0
        else:
            brc += 1; bc = 0
        if not in_t and bc >= confirm:
            in_t = True
            if str(d.date()) >= LIVE:
                trades += 1
        elif in_t and brc >= confirm:
            in_t = False
            if str(d.date()) >= LIVE:
                trades += 1

    return eq.dropna(), trades


def metrics(eq, start_date):
    eq = eq.loc[eq.index >= start_date]
    if len(eq) < 10:
        return None
    total = eq.iloc[-1] / eq.iloc[0] - 1
    yrs = (eq.index[-1] - eq.index[0]).days / 365.25
    ann = (1 + total) ** (1 / yrs) - 1
    peak = eq.cummax()
    mdd = ((eq - peak) / peak).min()
    daily = eq.pct_change().dropna()
    sharpe = daily.mean() / daily.std() * np.sqrt(252) if daily.std() > 0 else 0
    calmar = ann / abs(mdd) if mdd != 0 else 0
    return {"ev": eq.iloc[-1], "total": total, "ann": ann, "mdd": mdd,
            "sharpe": sharpe, "calmar": calmar}


def print_row(label, m, dm_t, tq_t, yrs):
    total_t = dm_t + tq_t
    print(f"{label:<35s} ${m['ev']:>10,.0f} {m['total']:>+7.1%} {m['ann']:>+7.2%} "
          f"{m['mdd']:>6.1%} {m['sharpe']:>5.2f} {m['calmar']:>7.2f} "
          f"{dm_t:>4d} {tq_t:>4d} {total_t/yrs:>6.1f}")


def main():
    tickers = ["SPY", "QQQ", "AGG", "TQQQ"]

    # ============================================================
    # Part 1: 2022-now ($200k)
    # ============================================================
    print("=" * 110)
    print("Part 1: $200,000 起步 2022-01-03 至今 — DualMom 检查频率对比")
    print("=" * 110)

    data = dl(tickers, START, END)
    spy, qqq, agg, tqqq = [data[t]["Close"] for t in tickers]
    yrs = (pd.Timestamp(END) - pd.Timestamp(LIVE)).days / 365.25

    # TQQQ part (fixed: X=2)
    eq_tq, tq_trades = tqqq_half(qqq, tqqq, agg, confirm=2)

    # SPY baseline
    spy_live = spy.loc[spy.index >= LIVE]
    spy_bh = CAPITAL * spy_live / spy_live.iloc[0]
    m_spy = metrics(spy_bh, LIVE)

    header = (f"{'策略':<35s} {'期末':>11s} {'总收益':>7s} {'年化':>7s} "
              f"{'MDD':>6s} {'夏普':>5s} {'Calmar':>7s} {'DM':>4s} {'TQ':>4s} {'次/年':>6s}")
    print(header)
    print("-" * 110)
    print(f"{'SPY Buy&Hold':<35s} ${m_spy['ev']:>10,.0f} {m_spy['total']:>+7.1%} {m_spy['ann']:>+7.2%} "
          f"{m_spy['mdd']:>6.1%} {m_spy['sharpe']:>5.2f} {m_spy['calmar']:>7.2f} "
          f"{'—':>4s} {'—':>4s} {'—':>6s}")

    configs = [
        ("月度 ME 12M (基准)", "ME", 252),
        ("双周 2W-FRI 12M", "2W-FRI", 252),
        ("周度 W-FRI 12M", "W-FRI", 252),
        ("周度 W-FRI 9M回看", "W-FRI", 189),
        ("周度 W-FRI 6M回看", "W-FRI", 126),
        ("周度 W-FRI 3M回看", "W-FRI", 63),
        ("月度 ME 6M回看", "ME", 126),
        ("双周 2W-FRI 6M回看", "2W-FRI", 126),
    ]

    for label, freq, lb in configs:
        eq_dm, dm_t, _ = dualmom(spy, qqq, agg, freq, lb)
        common = eq_dm.index.intersection(eq_tq.index)
        combo = eq_dm.loc[common] + eq_tq.loc[common]
        m = metrics(combo, LIVE)
        if m:
            print_row(label, m, dm_t, tq_trades, yrs)

    # ============================================================
    # Part 2: 最优方案的交易明细
    # ============================================================
    # 周度 12M
    eq_dm_w, _, trades_w = dualmom(spy, qqq, agg, "W-FRI", 252)
    print(f"\n周度 WE 12M 的 DualMom 操作明细 (2022起):")
    for t in trades_w:
        print(t)

    # 双周 12M
    eq_dm_2w, _, trades_2w = dualmom(spy, qqq, agg, "2W-FRI", 252)
    print(f"\n双周 2WE 12M 的 DualMom 操作明细 (2022起):")
    for t in trades_2w:
        print(t)

    # ============================================================
    # Part 3: 年度收益对比
    # ============================================================
    print("\n" + "=" * 80)
    print("年度收益对比")
    print("=" * 80)

    best_configs = [
        ("月度基准", "ME", 252),
        ("双周", "2W-FRI", 252),
        ("周度", "W-FRI", 252),
        ("周度9M", "W-FRI", 189),
    ]

    yearly = pd.DataFrame()
    yearly["SPY"] = spy_bh.resample("YE").last().pct_change().dropna()
    yearly.index = yearly.index.year
    # Current year
    for yr in [2026]:
        sub = spy_bh.loc[spy_bh.index.year == yr]
        if len(sub) >= 2:
            yearly.loc[yr, "SPY"] = sub.iloc[-1] / sub.iloc[0] - 1

    for label, freq, lb in best_configs:
        eq_dm, _, _ = dualmom(spy, qqq, agg, freq, lb)
        common = eq_dm.index.intersection(eq_tq.index)
        combo = eq_dm.loc[common] + eq_tq.loc[common]
        combo_live = combo.loc[combo.index >= LIVE]

        ann = combo_live.resample("YE").last().pct_change().dropna()
        ann.index = ann.index.year
        for yr in [2026]:
            sub = combo_live.loc[combo_live.index.year == yr]
            if len(sub) >= 2:
                ann.loc[yr] = sub.iloc[-1] / sub.iloc[0] - 1
        yearly[label] = ann

    print(yearly.map(lambda x: f"{x:+.2%}" if pd.notna(x) else "").to_string())

    # ============================================================
    # Part 4: 长期验证 (2010+)
    # ============================================================
    print("\n" + "=" * 110)
    print("Part 4: 长期验证 2010-02 ~ 2026-03 (16年)")
    print("=" * 110)

    data2 = dl(tickers, LONG_START_DL, END)
    spy2, qqq2, agg2, tqqq2 = [data2[t]["Close"] for t in tickers]

    eq_tq2, _ = tqqq_half(qqq2, tqqq2, agg2, confirm=2)

    spy_bh2 = CAPITAL * spy2.loc[spy2.index >= LONG_START] / spy2.loc[spy2.index >= LONG_START].iloc[0]
    m2 = metrics(spy_bh2, LONG_START)
    print(f"{'SPY Buy&Hold':<35s} ${m2['ev']:>10,.0f} {m2['total']:>+8.1%} {m2['ann']:>+7.2%} "
          f"{m2['mdd']:>6.1%} {m2['sharpe']:>5.2f} {m2['calmar']:>7.2f}")

    long_configs = [
        ("月度 ME 12M (基准)", "ME", 252),
        ("双周 2WE 12M", "2W-FRI", 252),
        ("周度 WE 12M", "W-FRI", 252),
        ("周度 WE 9M回看", "W-FRI", 189),
    ]

    for label, freq, lb in long_configs:
        eq_dm2, _, _ = dualmom(spy2, qqq2, agg2, freq, lb)
        common = eq_dm2.index.intersection(eq_tq2.index)
        combo = eq_dm2.loc[common] + eq_tq2.loc[common]
        m = metrics(combo, LONG_START)
        if m:
            print(f"{label:<35s} ${m['ev']:>10,.0f} {m['total']:>+8.1%} {m['ann']:>+7.2%} "
                  f"{m['mdd']:>6.1%} {m['sharpe']:>5.2f} {m['calmar']:>7.2f}")


if __name__ == "__main__":
    main()
