"""
research/run_phase_b.py — Phase B: 行业动量轮动 + 隔夜溢价

策略3: 行业动量轮动 — 11行业ETF月度排序，持有Top N
策略4: 隔夜溢价 — 收盘买/开盘卖，赚取隔夜风险溢价
+ 与 Phase A 组合的相关性和叠加效果

用法：
    python research/run_phase_b.py
"""
import warnings; warnings.filterwarnings("ignore")
import numpy as np, pandas as pd, yfinance as yf
from pathlib import Path

CAPITAL = 100_000
RESULTS_DIR = Path(__file__).parent.parent / "results" / "phase_b"


def dl(tickers, start, end):
    data = {}
    for t in tickers:
        df = yf.download(t, start=start, end=end, auto_adjust=True, progress=False)
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = df.columns.droplevel(1)
        if len(df) > 0:
            data[t] = df
            print(f"   {t}: {len(df)} bars, {df.index[0].date()} ~ {df.index[-1].date()}")
    return data


def calc_metrics(eq, name):
    if len(eq) < 20:
        return {"策略": name, "总收益": "N/A"}
    total = eq.iloc[-1] / eq.iloc[0] - 1
    yrs = (eq.index[-1] - eq.index[0]).days / 365.25
    if yrs <= 0:
        return {"策略": name, "总收益": f"{total:.1%}"}
    ann = (1 + total) ** (1 / yrs) - 1
    peak = eq.cummax()
    mdd = ((eq - peak) / peak).min()
    daily = eq.pct_change().dropna()
    sharpe = daily.mean() / daily.std() * np.sqrt(252) if daily.std() > 0 else 0
    calmar = ann / abs(mdd) if mdd != 0 else 0
    vol = daily.std() * np.sqrt(252)
    return {
        "策略": name,
        "总收益": f"{total:.1%}",
        "年化": f"{ann:+.2%}",
        "MDD": f"{mdd:.1%}",
        "夏普": f"{sharpe:.2f}",
        "Calmar": f"{calmar:.2f}",
        "波动率": f"{vol:.1%}",
        "年数": f"{yrs:.1f}",
    }


def print_report(title, metrics_list):
    df = pd.DataFrame(metrics_list)
    print(f"\n{'=' * 110}")
    print(f"📊 {title}")
    print(f"{'=' * 110}")
    print(df.to_string(index=False))
    print("=" * 110)


# ============================================================
# 策略3: 行业动量轮动
# ============================================================

def sector_momentum(data, candidates, safe="AGG", lookback=252,
                    top_n=3, abs_filter=True):
    """
    行业动量轮动

    每月底按 lookback 天回报排序，等权持有 top_n 只。
    abs_filter: 只持正动量的，不足的部分切 safe_asset。
    """
    prices = pd.DataFrame({t: data[t]["Close"] for t in candidates + [safe]
                           if t in data}).dropna()
    if len(prices) < lookback + 50:
        return pd.Series(dtype=float), [], 0

    monthly = prices.resample("ME").last().index
    eq = pd.Series(index=prices.index, dtype=float)
    eq.iloc[0] = CAPITAL
    holdings = {}
    trades = 0

    for i in range(1, len(prices)):
        d, p = prices.index[i], prices.index[i - 1]
        daily_ret = sum(w * (prices[t].loc[d] / prices[t].loc[p] - 1)
                        for t, w in holdings.items()
                        if t in prices.columns and t != "CASH")
        eq.iloc[i] = eq.iloc[i - 1] * (1 + daily_ret)

        if d in monthly and i >= lookback:
            mom = {}
            for t in candidates:
                if t in prices.columns:
                    cur, prev = prices[t].iloc[i], prices[t].iloc[i - lookback]
                    if prev > 0:
                        mom[t] = cur / prev - 1

            sorted_mom = sorted(mom.items(), key=lambda x: x[1], reverse=True)
            new_h = {}
            filled = 0
            for ticker, m in sorted_mom:
                if filled >= top_n:
                    break
                if abs_filter and m <= 0:
                    break
                new_h[ticker] = 1.0 / top_n
                filled += 1

            remaining = 1.0 - sum(new_h.values())
            if remaining > 0.01:
                new_h[safe] = remaining

            if set(new_h.keys()) != set(holdings.keys()):
                trades += 1
            holdings = new_h

    return eq.dropna(), trades


def run_sector_momentum():
    """行业动量轮动全面测试"""
    print("\n" + "█" * 70)
    print("█  策略3: 行业动量轮动")
    print("█" * 70)

    tickers = (["SPY", "QQQ", "AGG", "TLT"] +
               ["XLK", "XLF", "XLE", "XLV", "XLI", "XLC", "XLY", "XLP", "XLU", "XLRE", "XLB"])
    data = dl(tickers, "2005-01-01", "2026-03-14")

    all_sectors = ["XLK", "XLF", "XLE", "XLV", "XLI", "XLC", "XLY", "XLP", "XLU", "XLRE", "XLB"]
    # XLC 从2018才有，XLRE从2015，用能对齐的子集
    sectors_long = ["XLK", "XLF", "XLE", "XLV", "XLI", "XLY", "XLP", "XLU", "XLB"]  # 9个，2005起
    sectors_full = all_sectors  # 11个，2018起

    all_metrics = []

    # SPY 基准
    spy = data["SPY"]["Close"]
    spy_bh = CAPITAL * spy / spy.iloc[0]
    all_metrics.append(calc_metrics(spy_bh, "SPY Buy&Hold"))

    # ---- 长区间测试（9行业，2005-2026）----
    print("\n--- 长区间: 9行业 (2006~2026, ~20年) ---")

    configs = [
        ("9行业 Top1 12M", sectors_long, "AGG", 252, 1, True),
        ("9行业 Top2 12M", sectors_long, "AGG", 252, 2, True),
        ("9行业 Top3 12M", sectors_long, "AGG", 252, 3, True),
        ("9行业 Top3 6M", sectors_long, "AGG", 126, 3, True),
        ("9行业 Top3 9M", sectors_long, "AGG", 189, 3, True),
        ("9行业 Top3 12M 无过滤", sectors_long, "AGG", 252, 3, False),
        ("9行业 Top3 12M TLT避险", sectors_long, "TLT", 252, 3, True),
        ("9行业 Top2 12M TLT避险", sectors_long, "TLT", 252, 2, True),
        ("9行业+SPY+QQQ Top3", sectors_long + ["SPY", "QQQ"], "AGG", 252, 3, True),
        ("9行业+SPY+QQQ Top2", sectors_long + ["SPY", "QQQ"], "AGG", 252, 2, True),
        ("9行业+SPY+QQQ Top1", sectors_long + ["SPY", "QQQ"], "AGG", 252, 1, True),
    ]

    equities = {}
    for label, pool, safe, lb, topn, af in configs:
        eq, trades = sector_momentum(data, pool, safe, lb, topn, af)
        m = calc_metrics(eq, label)
        m["轮动次数"] = str(trades)
        all_metrics.append(m)
        equities[label] = eq

    print_report("行业动量轮动", all_metrics)

    # 年度明细
    print("\n📅 年度收益（关键策略 vs SPY）")
    yearly = pd.DataFrame()
    key_strats = ["SPY Buy&Hold", "9行业 Top3 12M", "9行业 Top2 12M TLT避险",
                  "9行业+SPY+QQQ Top3"]
    for name in key_strats:
        if name == "SPY Buy&Hold":
            eq = spy_bh
        else:
            eq = equities.get(name)
        if eq is None or len(eq) < 20:
            continue
        ann = eq.resample("YE").last().pct_change().dropna()
        ann.index = ann.index.year
        last_yr = eq.index[-1].year
        sub = eq.loc[eq.index.year == last_yr]
        if len(sub) >= 2:
            ann.loc[last_yr] = sub.iloc[-1] / sub.iloc[0] - 1
        yearly[name[:15]] = ann

    print(yearly.map(lambda x: f"{x:+.1%}" if pd.notna(x) else "").to_string())

    return data, equities


# ============================================================
# 策略4: 隔夜溢价 (Overnight Edge)
# ============================================================

def overnight_edge(data, ticker="SPY", vix_filter=None, day_filter=None):
    """
    隔夜溢价策略

    规则：每天收盘买入，次日开盘卖出。
    vix_filter: VIX < threshold 才开仓（None=不过滤）
    day_filter: 只在特定星期几开仓（如 [0,1,2,3,4] 全部，[3,4] 仅周四五）

    需要 Open 和 Close 数据。
    """
    df = data[ticker][["Open", "Close"]].copy()
    if "VIX" in data and vix_filter is not None:
        vix = data["VIX"]["Close"]
        df = df.join(vix.rename("VIX"), how="left")
        df["VIX"] = df["VIX"].ffill()

    eq = [CAPITAL]
    trades = 0

    for i in range(1, len(df)):
        prev_close = df["Close"].iloc[i - 1]
        today_open = df["Open"].iloc[i]

        # 隔夜收益 = 今天开盘 / 昨天收盘 - 1
        overnight_ret = today_open / prev_close - 1

        # 过滤条件
        enter = True
        if vix_filter is not None and "VIX" in df.columns:
            prev_vix = df["VIX"].iloc[i - 1]
            if pd.notna(prev_vix) and prev_vix > vix_filter:
                enter = False

        if day_filter is not None:
            # 昨天买入，所以检查昨天是星期几
            if df.index[i - 1].dayofweek not in day_filter:
                enter = False

        if enter:
            eq.append(eq[-1] * (1 + overnight_ret))
            trades += 1
        else:
            eq.append(eq[-1])

    equity = pd.Series(eq, index=df.index)
    return equity, trades


def overnight_intraday_split(data, ticker="SPY"):
    """分解日收益为隔夜+日内两部分"""
    df = data[ticker][["Open", "Close"]].copy()
    overnight = []  # close_t-1 -> open_t
    intraday = []   # open_t -> close_t

    for i in range(1, len(df)):
        on_ret = df["Open"].iloc[i] / df["Close"].iloc[i - 1] - 1
        id_ret = df["Close"].iloc[i] / df["Open"].iloc[i] - 1
        overnight.append(on_ret)
        intraday.append(id_ret)

    return (pd.Series(overnight, index=df.index[1:]),
            pd.Series(intraday, index=df.index[1:]))


def run_overnight():
    """隔夜溢价全面测试"""
    print("\n" + "█" * 70)
    print("█  策略4: 隔夜溢价 (Overnight Edge)")
    print("█" * 70)

    tickers = ["SPY", "QQQ", "IWM", "VIX"]
    data = dl(tickers, "2005-01-01", "2026-03-14")

    all_metrics = []

    # SPY 基准
    spy = data["SPY"]["Close"]
    spy_bh = CAPITAL * spy / spy.iloc[0]
    all_metrics.append(calc_metrics(spy_bh, "SPY Buy&Hold"))

    # ---- 分解收益来源 ----
    print("\n--- 收益来源分解 ---")
    for ticker in ["SPY", "QQQ", "IWM"]:
        on_ret, id_ret = overnight_intraday_split(data, ticker)
        on_cum = (1 + on_ret).cumprod()
        id_cum = (1 + id_ret).cumprod()
        yrs = (on_ret.index[-1] - on_ret.index[0]).days / 365.25
        on_ann = on_cum.iloc[-1] ** (1/yrs) - 1
        id_ann = id_cum.iloc[-1] ** (1/yrs) - 1
        print(f"  {ticker}: 隔夜累计={on_cum.iloc[-1]:.2f}x (年化{on_ann:+.1%}) | "
              f"日内累计={id_cum.iloc[-1]:.2f}x (年化{id_ann:+.1%})")

    # ---- SPY 隔夜策略变体 ----
    print("\n--- SPY 隔夜策略 ---")
    configs_spy = [
        ("SPY 隔夜 无过滤", "SPY", None, None),
        ("SPY 隔夜 VIX<25", "SPY", 25, None),
        ("SPY 隔夜 VIX<20", "SPY", 20, None),
        ("SPY 隔夜 VIX<30", "SPY", 30, None),
        ("SPY 隔夜 仅周一~四买入", "SPY", None, [0, 1, 2, 3]),
        ("SPY 隔夜 仅周四五买入", "SPY", None, [3, 4]),
        ("SPY 隔夜 VIX<25+周一~四", "SPY", 25, [0, 1, 2, 3]),
    ]

    overnight_equities = {}
    for label, ticker, vf, df_ in configs_spy:
        eq, trades = overnight_edge(data, ticker, vf, df_)
        m = calc_metrics(eq, label)
        m["交易天数"] = str(trades)
        all_metrics.append(m)
        overnight_equities[label] = eq

    # ---- QQQ 隔夜 ----
    print("\n--- QQQ 隔夜策略 ---")
    configs_qqq = [
        ("QQQ 隔夜 无过滤", "QQQ", None, None),
        ("QQQ 隔夜 VIX<25", "QQQ", 25, None),
    ]
    for label, ticker, vf, df_ in configs_qqq:
        eq, trades = overnight_edge(data, ticker, vf, df_)
        m = calc_metrics(eq, label)
        m["交易天数"] = str(trades)
        all_metrics.append(m)
        overnight_equities[label] = eq

    # ---- 反向：日内策略 (开盘买收盘卖) ----
    print("\n--- 日内部分（开盘买收盘卖，作为对照）---")
    for ticker in ["SPY", "QQQ"]:
        df_t = data[ticker][["Open", "Close"]].copy()
        eq_id = [CAPITAL]
        for i in range(len(df_t)):
            intra_ret = df_t["Close"].iloc[i] / df_t["Open"].iloc[i] - 1
            eq_id.append(eq_id[-1] * (1 + intra_ret))
        eq_id_s = pd.Series(eq_id[1:], index=df_t.index)
        # 补上初始值
        eq_id_s = pd.concat([pd.Series([CAPITAL], index=[df_t.index[0] - pd.Timedelta(days=1)]),
                              eq_id_s])
        m = calc_metrics(eq_id_s, f"{ticker} 日内(开盘买收盘卖)")
        all_metrics.append(m)

    print_report("隔夜溢价策略", all_metrics)

    # 年度明细
    print("\n📅 年度收益（隔夜 vs SPY）")
    yearly = pd.DataFrame()
    for name in ["SPY Buy&Hold", "SPY 隔夜 无过滤", "SPY 隔夜 VIX<25", "QQQ 隔夜 无过滤"]:
        if name == "SPY Buy&Hold":
            eq = spy_bh
        else:
            eq = overnight_equities.get(name)
        if eq is None:
            continue
        ann = eq.resample("YE").last().pct_change().dropna()
        ann.index = ann.index.year
        last_yr = eq.index[-1].year
        sub = eq.loc[eq.index.year == last_yr]
        if len(sub) >= 2:
            ann.loc[last_yr] = sub.iloc[-1] / sub.iloc[0] - 1
        yearly[name[:18]] = ann

    print(yearly.map(lambda x: f"{x:+.1%}" if pd.notna(x) else "").to_string())

    return data, overnight_equities


# ============================================================
# Part 3: 与 Phase A 组合的相关性和叠加效果
# ============================================================

def dualmom_us(data, lookback=252):
    spy, qqq, agg = data["SPY"]["Close"], data["QQQ"]["Close"], data["AGG"]["Close"]
    ci = spy.index.intersection(qqq.index).intersection(agg.index)
    s, q, a = spy.loc[ci], qqq.loc[ci], agg.loc[ci]
    monthly = s.resample("ME").last().index
    eq = pd.Series(index=ci, dtype=float); eq.iloc[0] = CAPITAL
    pos = "CASH"
    for i in range(1, len(ci)):
        d, p = ci[i], ci[i-1]
        r = {"SPY": s.loc[d]/s.loc[p]-1, "QQQ": q.loc[d]/q.loc[p]-1,
             "AGG": a.loc[d]/a.loc[p]-1}.get(pos, 0)
        eq.iloc[i] = eq.iloc[i-1] * (1+r)
        if d in monthly and i >= lookback:
            sm, qm = s.iloc[i]/s.iloc[i-lookback]-1, q.iloc[i]/q.iloc[i-lookback]-1
            best = max(sm, qm)
            np_ = "AGG" if best <= 0 else ("SPY" if sm >= qm else "QQQ")
            if np_ != pos:
                pos = np_
    return eq.dropna()


def tqqq_half_x2(data):
    qqq, tqqq, agg = data["QQQ"]["Close"], data["TQQQ"]["Close"], data["AGG"]["Close"]
    ci = qqq.index.intersection(tqqq.index).intersection(agg.index)
    q, t, a = qqq.loc[ci], tqqq.loc[ci], agg.loc[ci]
    s200, s50 = q.rolling(200).mean(), q.rolling(50).mean()
    eq = pd.Series(index=ci, dtype=float); eq.iloc[0] = CAPITAL
    in_t = False; bc = brc = 0
    for i in range(1, len(ci)):
        d, p = ci[i], ci[i-1]
        if in_t:
            r = 0.5*(t.loc[d]/t.loc[p]-1) + 0.5*(a.loc[d]/a.loc[p]-1)
        else:
            r = a.loc[d]/a.loc[p]-1
        eq.iloc[i] = eq.iloc[i-1] * (1+r)
        if i < 210: continue
        sv, sf = s200.iloc[i], s50.iloc[i]
        if pd.isna(sv) or pd.isna(sf): continue
        qc = q.iloc[i]
        bull = qc > sv and qc > sf and sf > sv
        if bull: bc += 1; brc = 0
        else: brc += 1; bc = 0
        if not in_t and bc >= 2: in_t = True
        elif in_t and brc >= 2: in_t = False
    return eq.dropna()


def run_combined():
    """与 Phase A 组合的相关性分析"""
    print("\n" + "█" * 70)
    print("█  Part 3: 组合相关性 + 叠加效果")
    print("█" * 70)

    tickers = ["SPY", "QQQ", "AGG", "TQQQ", "VIX",
               "XLK", "XLF", "XLE", "XLV", "XLI", "XLY", "XLP", "XLU", "XLB"]
    data = dl(tickers, "2010-01-01", "2026-03-14")

    # Phase A 策略
    eq_dm = dualmom_us(data)
    eq_tqqq = tqqq_half_x2(data)

    # Phase B 策略
    sectors = ["XLK", "XLF", "XLE", "XLV", "XLI", "XLY", "XLP", "XLU", "XLB"]
    eq_sec, _ = sector_momentum(data, sectors, "AGG", 252, 3, True)
    eq_on, _ = overnight_edge(data, "SPY", 25, None)

    # SPY
    spy = data["SPY"]["Close"]
    spy_bh = CAPITAL * spy / spy.iloc[0]

    # 对齐所有
    strats = {
        "SPY_BH": spy_bh,
        "DualMom": eq_dm,
        "TQQQ半仓": eq_tqqq,
        "行业Top3": eq_sec,
        "隔夜SPY": eq_on,
    }

    # 统一到最短的公共区间
    common = spy_bh.index
    for eq in strats.values():
        common = common.intersection(eq.index)

    # 日收益率
    returns = pd.DataFrame()
    for name, eq in strats.items():
        returns[name] = eq.loc[common].pct_change()
    returns = returns.dropna()

    # 相关性矩阵
    corr = returns.corr()
    print("\n📊 策略日收益率相关性矩阵:")
    print(corr.map(lambda x: f"{x:.2f}").to_string())

    # ---- 组合测试 ----
    all_metrics = [calc_metrics(spy_bh.loc[common], "SPY Buy&Hold")]

    # Phase A 组合（50/50 DualMom + TQQQ）
    eq_a = (eq_dm.loc[common] + eq_tqqq.loc[common]) / 2
    eq_a = eq_a / eq_a.iloc[0] * CAPITAL
    all_metrics.append(calc_metrics(eq_a, "Phase A: 50%DM+50%TQQQ"))

    # Phase B 候选
    all_metrics.append(calc_metrics(eq_sec.loc[common], "行业Top3 单独"))
    all_metrics.append(calc_metrics(eq_on.loc[common], "隔夜SPY VIX<25 单独"))

    # 3策略组合: 1/3 DualMom + 1/3 TQQQ + 1/3 行业
    eq_3a = (eq_dm.loc[common] + eq_tqqq.loc[common] + eq_sec.loc[common]) / 3
    eq_3a = eq_3a / eq_3a.iloc[0] * CAPITAL
    all_metrics.append(calc_metrics(eq_3a, "3策略: 1/3 DM+TQQQ+行业"))

    # 3策略: 1/3 DualMom + 1/3 TQQQ + 1/3 隔夜
    eq_3b = (eq_dm.loc[common] + eq_tqqq.loc[common] + eq_on.loc[common]) / 3
    eq_3b = eq_3b / eq_3b.iloc[0] * CAPITAL
    all_metrics.append(calc_metrics(eq_3b, "3策略: 1/3 DM+TQQQ+隔夜"))

    # 4策略: 25% each
    eq_4 = (eq_dm.loc[common] + eq_tqqq.loc[common] +
            eq_sec.loc[common] + eq_on.loc[common]) / 4
    eq_4 = eq_4 / eq_4.iloc[0] * CAPITAL
    all_metrics.append(calc_metrics(eq_4, "4策略: 25%×4"))

    # 40% DM + 30% TQQQ + 20% 行业 + 10% 隔夜
    eq_w = (0.4 * eq_dm.loc[common] + 0.3 * eq_tqqq.loc[common] +
            0.2 * eq_sec.loc[common] + 0.1 * eq_on.loc[common])
    eq_w = eq_w / eq_w.iloc[0] * CAPITAL
    all_metrics.append(calc_metrics(eq_w, "加权: 40DM+30TQ+20行业+10夜"))

    # Phase A + 隔夜叠加 (50% PhaseA组合 + 50% 隔夜)
    eq_a_on = (eq_a + eq_on.loc[common] / eq_on.loc[common].iloc[0] * CAPITAL) / 2
    eq_a_on = eq_a_on / eq_a_on.iloc[0] * CAPITAL
    all_metrics.append(calc_metrics(eq_a_on, "50%PhaseA + 50%隔夜"))

    print_report("组合叠加效果 (2010-2026)", all_metrics)

    # 年度收益
    print("\n📅 年度收益")
    yearly = pd.DataFrame()
    key = {"SPY": spy_bh.loc[common], "PhaseA": eq_a,
           "行业Top3": eq_sec.loc[common],
           "隔夜SPY": eq_on.loc[common],
           "4策略25%": eq_4}
    for name, eq in key.items():
        ann = eq.resample("YE").last().pct_change().dropna()
        ann.index = ann.index.year
        last_yr = eq.index[-1].year
        sub = eq.loc[eq.index.year == last_yr]
        if len(sub) >= 2:
            ann.loc[last_yr] = sub.iloc[-1] / sub.iloc[0] - 1
        yearly[name] = ann
    print(yearly.map(lambda x: f"{x:+.1%}" if pd.notna(x) else "").to_string())


# ============================================================
# Main
# ============================================================

def main():
    print("=" * 70)
    print("🔬 Phase B: 行业动量轮动 + 隔夜溢价")
    print("=" * 70)

    data1, eq_sectors = run_sector_momentum()
    data2, eq_overnight = run_overnight()
    run_combined()

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    print(f"\n💾 结果目录: {RESULTS_DIR}")


if __name__ == "__main__":
    main()
