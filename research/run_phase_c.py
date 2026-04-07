"""
research/run_phase_c.py — Phase C: PEAD 盈余漂移 + 配对交易

策略5: PEAD — 财报超预期后买入，持有 20~60 天
策略6: 配对交易 — 协整资产对，Z-score 均值回归

用法：
    python research/run_phase_c.py
"""
import warnings; warnings.filterwarnings("ignore")
import numpy as np, pandas as pd, yfinance as yf
from statsmodels.tsa.stattools import coint, adfuller
from pathlib import Path
from datetime import timedelta

CAPITAL = 100_000
RESULTS_DIR = Path(__file__).parent.parent / "results" / "phase_c"


def dl(tickers, start, end):
    data = {}
    for t in tickers:
        df = yf.download(t, start=start, end=end, auto_adjust=True, progress=False)
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = df.columns.droplevel(1)
        if len(df) > 0:
            data[t] = df
    return data


def calc_metrics(eq, name):
    if eq is None or len(eq) < 20:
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
        "策略": name, "总收益": f"{total:.1%}", "年化": f"{ann:+.2%}",
        "MDD": f"{mdd:.1%}", "夏普": f"{sharpe:.2f}", "Calmar": f"{calmar:.2f}",
        "波动率": f"{vol:.1%}", "年数": f"{yrs:.1f}",
    }


def print_report(title, metrics_list):
    df = pd.DataFrame(metrics_list)
    print(f"\n{'=' * 110}")
    print(f"📊 {title}")
    print(f"{'=' * 110}")
    print(df.to_string(index=False))
    print("=" * 110)


# ============================================================
# 策略5: PEAD 盈余漂移
# ============================================================

def get_earnings_data(ticker):
    """获取财报日期和 surprise 数据"""
    try:
        t = yf.Ticker(ticker)
        ed = t.earnings_dates
        if ed is None or len(ed) == 0:
            return None

        # 清理数据
        df = ed[["Reported EPS", "EPS Estimate", "Surprise(%)"]].copy()
        df = df.dropna(subset=["Reported EPS", "Surprise(%)"])
        df.index = df.index.tz_localize(None)  # 去掉时区
        df.index = df.index.normalize()  # 只保留日期

        # 去重（同一天可能有两条）
        df = df[~df.index.duplicated(keep="first")]
        return df.sort_index()
    except Exception as e:
        print(f"  ⚠️ {ticker} 财报获取失败: {e}")
        return None


def pead_backtest(price_data, earnings_data, ticker,
                  surprise_threshold=5.0, hold_days=40,
                  gap_threshold=0.03, use_gap=False):
    """
    PEAD 回测

    两种模式:
    1. use_gap=False: 用 yfinance 的 Surprise(%) 字段
       - surprise > threshold → 买入, 持有 hold_days 天
    2. use_gap=True: 用财报次日跳空幅度作为代理
       - 财报次日开盘 gap > gap_threshold → 买入

    资金管理: 每笔交易分配 10% 资金，最多 5 笔同时持仓
    """
    if ticker not in price_data:
        return None, []

    prices = price_data[ticker]["Close"]
    opens = price_data[ticker]["Open"]

    trades = []
    active_positions = []  # [(entry_date, entry_price, exit_date)]
    equity = [CAPITAL]
    eq_dates = [prices.index[0]]

    for i in range(1, len(prices)):
        date = prices.index[i]

        # 平掉到期的仓位
        realized = 0
        still_active = []
        for pos in active_positions:
            if date >= pos["exit_date"]:
                exit_price = prices.loc[:pos["exit_date"]].iloc[-1]
                pnl = (exit_price / pos["entry_price"] - 1) * pos["alloc"]
                realized += pnl
                trades.append({
                    "ticker": ticker,
                    "entry": pos["entry_date"].strftime("%Y-%m-%d"),
                    "exit": date.strftime("%Y-%m-%d"),
                    "surprise": f"{pos['surprise']:.1f}%",
                    "pnl": f"{pnl/pos['alloc']:.2%}",
                    "hold": (date - pos["entry_date"]).days,
                })
            else:
                still_active.append(pos)
        active_positions = still_active

        # 持仓浮动盈亏
        unrealized = 0
        for pos in active_positions:
            ur = (prices.iloc[i] / pos["entry_price"] - 1) * pos["alloc"]
            unrealized += ur

        prev_eq = equity[-1]
        equity.append(prev_eq * (1 + realized))  # 简化：只计入已实现
        eq_dates.append(date)

        # 检查是否有财报事件
        if earnings_data is not None and not use_gap:
            # 模式1: 用 surprise 数据
            prev_date = prices.index[i - 1]
            matching = earnings_data.loc[
                (earnings_data.index >= prev_date) & (earnings_data.index <= date)]
            for ed_date, row in matching.iterrows():
                surprise = row["Surprise(%)"]
                if pd.notna(surprise) and surprise > surprise_threshold:
                    if len(active_positions) < 5:
                        alloc = 0.1 * equity[-1] / CAPITAL
                        exit_d = date + timedelta(days=hold_days)
                        active_positions.append({
                            "entry_date": date,
                            "entry_price": prices.iloc[i],
                            "exit_date": exit_d,
                            "alloc": alloc,
                            "surprise": surprise,
                        })

        elif use_gap:
            # 模式2: 用跳空幅度
            if i >= 2:
                gap = opens.iloc[i] / prices.iloc[i - 1] - 1
                if gap > gap_threshold and len(active_positions) < 5:
                    alloc = 0.1
                    exit_d = date + timedelta(days=hold_days)
                    active_positions.append({
                        "entry_date": date,
                        "entry_price": prices.iloc[i],
                        "exit_date": exit_d,
                        "alloc": alloc,
                        "surprise": gap * 100,
                    })

    eq_series = pd.Series(equity, index=eq_dates)
    return eq_series, trades


def pead_gap_multi(price_data, tickers, gap_threshold=0.03,
                   hold_days=40, max_positions=10):
    """
    多标的 PEAD 跳空策略

    扫描所有标的，跳空 > threshold 就买入，持有 hold_days 天。
    资金管理: 每笔 1/max_positions 的资金。
    """
    # 合并所有价格
    all_dates = set()
    for t in tickers:
        if t in price_data:
            all_dates.update(price_data[t].index)
    all_dates = sorted(all_dates)

    equity = [CAPITAL]
    eq_dates = [all_dates[0]]
    active = []  # [{ticker, entry_date, entry_price, exit_date, alloc}]
    trades = []
    alloc_per_trade = 1.0 / max_positions

    for i in range(1, len(all_dates)):
        date = all_dates[i]
        prev_date = all_dates[i - 1]

        # 平掉到期的仓位
        realized_pnl = 0
        still_active = []
        for pos in active:
            t = pos["ticker"]
            if t not in price_data:
                continue
            p = price_data[t]["Close"]
            if date >= pos["exit_date"]:
                # 取最近可用的价格
                avail = p.loc[:date]
                if len(avail) > 0:
                    exit_price = avail.iloc[-1]
                    pnl_pct = exit_price / pos["entry_price"] - 1
                    realized_pnl += pnl_pct * pos["alloc"]
                    trades.append({
                        "ticker": t,
                        "entry": pos["entry_date"].strftime("%Y-%m-%d"),
                        "exit": date.strftime("%Y-%m-%d"),
                        "gap": f"{pos['gap']:.1%}",
                        "pnl": f"{pnl_pct:+.2%}",
                        "hold": (date - pos["entry_date"]).days,
                    })
            else:
                still_active.append(pos)
        active = still_active

        equity.append(equity[-1] * (1 + realized_pnl))
        eq_dates.append(date)

        # 扫描所有标的的跳空
        if len(active) >= max_positions:
            continue

        for t in tickers:
            if len(active) >= max_positions:
                break
            if t not in price_data:
                continue
            p = price_data[t]
            if date not in p.index or prev_date not in p.index:
                continue

            gap = p["Open"].loc[date] / p["Close"].loc[prev_date] - 1
            if gap > gap_threshold:
                # 检查是否已持有该标的
                if any(pos["ticker"] == t for pos in active):
                    continue
                active.append({
                    "ticker": t,
                    "entry_date": date,
                    "entry_price": p["Close"].loc[date],
                    "exit_date": date + timedelta(days=hold_days),
                    "alloc": alloc_per_trade,
                    "gap": gap,
                })

    return pd.Series(equity, index=eq_dates), trades


def run_pead():
    """PEAD 盈余漂移测试"""
    print("\n" + "█" * 70)
    print("█  策略5: PEAD 盈余漂移")
    print("█" * 70)

    # 大盘股池（有流动性+频繁财报关注）
    stock_pool = ["AAPL", "MSFT", "NVDA", "GOOG", "AMZN", "META", "TSLA",
                  "AVGO", "ORCL", "NOW", "AMD", "COST", "UNH", "WMT",
                  "PLTR", "NET", "FTNT", "SNOW"]

    print("\n📥 下载价格数据...")
    price_data = dl(stock_pool, "2019-01-01", "2026-03-14")
    print(f"   成功下载: {len(price_data)}/{len(stock_pool)} 只")

    # 获取财报数据
    print("\n📥 获取财报 surprise 数据...")
    earnings = {}
    for t in stock_pool:
        ed = get_earnings_data(t)
        if ed is not None and len(ed) > 0:
            earnings[t] = ed
            print(f"   {t}: {len(ed)} 季度, surprise范围: "
                  f"{ed['Surprise(%)'].min():.1f}% ~ {ed['Surprise(%)'].max():.1f}%")

    all_metrics = []

    # SPY 基准
    spy_data = dl(["SPY"], "2019-01-01", "2026-03-14")
    spy = spy_data["SPY"]["Close"]
    spy_bh = CAPITAL * spy / spy.iloc[0]
    all_metrics.append(calc_metrics(spy_bh, "SPY Buy&Hold"))

    # ============================================================
    # 方法A: 用 yfinance surprise 数据（单标的测试）
    # ============================================================
    print("\n--- 方法A: yfinance surprise > X% 后买入 ---")
    for ticker in ["AAPL", "MSFT", "NVDA", "META", "AMZN"]:
        if ticker in earnings and ticker in price_data:
            eq, trades = pead_backtest(price_data, earnings[ticker], ticker,
                                       surprise_threshold=3.0, hold_days=40)
            if eq is not None and len(trades) > 0:
                m = calc_metrics(eq, f"PEAD {ticker} S>3%")
                m["交易数"] = str(len(trades))
                wins = sum(1 for t in trades if float(t["pnl"].strip("%")) > 0)
                m["胜率"] = f"{wins/len(trades):.0%}" if trades else "N/A"
                all_metrics.append(m)
                # 打印交易
                print(f"\n  [{ticker}] {len(trades)}笔:")
                for t in trades:
                    print(f"    {t['entry']}→{t['exit']} surprise={t['surprise']} "
                          f"pnl={t['pnl']} hold={t['hold']}d")

    # ============================================================
    # 方法B: 跳空代理（更多数据，不依赖 earnings API）
    # ============================================================
    print("\n" + "-" * 60)
    print("--- 方法B: 跳空 > X% 作为财报事件代理 ---")
    print("-" * 60)

    # 单标的不同参数
    for gap_th in [0.03, 0.05, 0.07]:
        for hold in [20, 40, 60]:
            eq, trades = pead_gap_multi(price_data, stock_pool,
                                        gap_threshold=gap_th, hold_days=hold,
                                        max_positions=10)
            n = len(trades)
            if n > 0:
                wins = sum(1 for t in trades if float(t["pnl"].strip("%")) > 0)
                m = calc_metrics(eq, f"多标的 gap>{gap_th:.0%} hold={hold}d")
                m["交易数"] = str(n)
                m["胜率"] = f"{wins/n:.0%}"
                all_metrics.append(m)

    print_report("PEAD 盈余漂移", all_metrics)

    # 打印最优配置的交易明细
    # 找交易数 > 10 且收益最高的
    best = None
    for gap_th in [0.03, 0.05, 0.07]:
        for hold in [20, 40, 60]:
            eq, trades = pead_gap_multi(price_data, stock_pool,
                                        gap_threshold=gap_th, hold_days=hold)
            if len(trades) >= 10:
                total = eq.iloc[-1] / eq.iloc[0] - 1
                if best is None or total > best[0]:
                    best = (total, gap_th, hold, trades, eq)

    if best:
        _, gap, hold, trades, eq = best
        print(f"\n📋 最优配置: gap>{gap:.0%} hold={hold}d 交易明细 (最近20笔):")
        df_trades = pd.DataFrame(trades)
        print(df_trades.tail(20).to_string(index=False))

        # 按标的统计
        df_trades["pnl_val"] = df_trades["pnl"].apply(lambda x: float(x.strip("%")))
        by_ticker = df_trades.groupby("ticker").agg(
            n=("pnl_val", "count"),
            avg_pnl=("pnl_val", "mean"),
            win_rate=("pnl_val", lambda x: (x > 0).mean()),
        ).sort_values("n", ascending=False)
        print(f"\n📊 按标的统计:")
        print(by_ticker.to_string())

    return price_data, all_metrics


# ============================================================
# 策略6: 配对交易
# ============================================================

def find_cointegrated_pairs(data, tickers, p_threshold=0.05):
    """找到所有协整的资产对"""
    prices = pd.DataFrame({t: data[t]["Close"] for t in tickers if t in data}).dropna()
    n = len(prices.columns)
    pairs = []

    print(f"\n📊 协整检验 ({n} 标的, {n*(n-1)//2} 对):")
    for i in range(n):
        for j in range(i + 1, n):
            t1, t2 = prices.columns[i], prices.columns[j]
            try:
                _, p_value, _ = coint(prices[t1], prices[t2])
                if p_value < p_threshold:
                    # 计算 spread 的 half-life
                    spread = prices[t1] - (prices[t1].corr(prices[t2]) *
                                            prices[t1].std() / prices[t2].std()) * prices[t2]
                    spread_diff = spread.diff().dropna()
                    spread_lag = spread.shift(1).dropna()
                    aligned = pd.concat([spread_diff, spread_lag], axis=1).dropna()
                    if len(aligned) > 10:
                        beta = np.polyfit(aligned.iloc[:, 1], aligned.iloc[:, 0], 1)[0]
                        half_life = -np.log(2) / beta if beta < 0 else 999

                        pairs.append({
                            "pair": f"{t1}/{t2}",
                            "p_value": p_value,
                            "half_life": half_life,
                            "corr": prices[t1].corr(prices[t2]),
                        })
                        print(f"  ✅ {t1}/{t2}: p={p_value:.4f}, "
                              f"half-life={half_life:.0f}d, corr={prices[t1].corr(prices[t2]):.2f}")
            except Exception:
                pass

    return sorted(pairs, key=lambda x: x["p_value"])


def pairs_trade_backtest(data, ticker1, ticker2,
                         z_entry=2.0, z_exit=0.0, lookback=60,
                         max_hold=30):
    """
    配对交易回测

    规则:
    - 计算价差 spread = log(P1) - beta * log(P2)
    - Z-score = (spread - mean) / std，滚动 lookback 天
    - Z > +z_entry → 做空价差（空T1买T2）
    - Z < -z_entry → 做多价差（买T1空T2）
    - |Z| < z_exit → 平仓
    - 持仓超过 max_hold 天 → 强制平仓
    """
    p1 = data[ticker1]["Close"]
    p2 = data[ticker2]["Close"]
    common = p1.index.intersection(p2.index)
    p1, p2 = p1.loc[common], p2.loc[common]

    # 对数价格
    log1, log2 = np.log(p1), np.log(p2)

    # 滚动 beta
    equity = pd.Series(index=common, dtype=float)
    equity.iloc[0] = CAPITAL
    position = 0  # +1=多价差, -1=空价差, 0=空仓
    entry_idx = 0
    trades = []

    for i in range(lookback, len(common)):
        d = common[i]

        # 滚动计算 spread
        window_l1 = log1.iloc[i - lookback:i + 1]
        window_l2 = log2.iloc[i - lookback:i + 1]
        beta = np.cov(window_l1, window_l2)[0, 1] / np.var(window_l2)
        spread = log1.iloc[i] - beta * log2.iloc[i]

        # 滚动 Z-score
        spread_history = log1.iloc[i - lookback:i + 1] - beta * log2.iloc[i - lookback:i + 1]
        z = (spread - spread_history.mean()) / spread_history.std() if spread_history.std() > 0 else 0

        # 日收益（配对交易收益 = 价差变动方向 * 仓位方向）
        if i > lookback and position != 0:
            r1 = p1.iloc[i] / p1.iloc[i - 1] - 1
            r2 = p2.iloc[i] / p2.iloc[i - 1] - 1
            pair_ret = position * (r1 - beta * r2) * 0.5  # 半仓对冲
            equity.iloc[i] = equity.iloc[i - 1] * (1 + pair_ret)
        else:
            equity.iloc[i] = equity.iloc[i - 1] if i > 0 else CAPITAL

        # 交易逻辑
        hold_days = i - entry_idx if position != 0 else 0

        if position == 0:
            if z > z_entry:
                position = -1  # 空价差
                entry_idx = i
            elif z < -z_entry:
                position = +1  # 多价差
                entry_idx = i
        else:
            close_pos = False
            reason = ""
            if position == +1 and z >= -z_exit:
                close_pos = True; reason = "Z回归"
            elif position == -1 and z <= z_exit:
                close_pos = True; reason = "Z回归"
            elif hold_days >= max_hold:
                close_pos = True; reason = "超时"
            elif position == +1 and z < -(z_entry + 1):
                close_pos = True; reason = "止损"
            elif position == -1 and z > (z_entry + 1):
                close_pos = True; reason = "止损"

            if close_pos:
                pnl = equity.iloc[i] / equity.iloc[entry_idx] - 1 if entry_idx > 0 else 0
                trades.append({
                    "entry": common[entry_idx].strftime("%Y-%m-%d"),
                    "exit": d.strftime("%Y-%m-%d"),
                    "side": "多" if position == +1 else "空",
                    "hold": hold_days,
                    "pnl": f"{pnl:+.2%}",
                    "reason": reason,
                })
                position = 0

    # 填充前面 lookback 期
    for i in range(lookback):
        equity.iloc[i] = CAPITAL

    return equity, trades


def run_pairs():
    """配对交易测试"""
    print("\n" + "█" * 70)
    print("█  策略6: 配对交易 (Statistical Arbitrage)")
    print("█" * 70)

    # 候选资产对（精简，减少计算量）
    etf_tickers = ["SPY", "QQQ", "IWM", "XLK", "XLF", "XLE", "TLT"]
    stock_tickers = ["AAPL", "MSFT", "GOOG", "AMZN", "META", "NVDA", "AMD"]

    print("\n📥 下载数据...")
    all_tickers = list(set(etf_tickers + stock_tickers))
    data = dl(all_tickers, "2015-01-01", "2026-03-14")

    all_metrics = []
    spy = data["SPY"]["Close"]
    spy_bh = CAPITAL * spy / spy.iloc[0]
    all_metrics.append(calc_metrics(spy_bh, "SPY Buy&Hold"))

    # ---- 协整检验: ETF 对 ----
    print("\n--- ETF 配对 ---")
    etf_pairs = find_cointegrated_pairs(data, etf_tickers)

    # ---- 协整检验: 科技股对 ----
    print("\n--- 科技股配对 ---")
    stock_pairs = find_cointegrated_pairs(data, stock_tickers)

    # ---- 回测所有协整对 ----
    all_pairs = etf_pairs + stock_pairs
    if not all_pairs:
        print("\n⚠️ 未找到显著协整对!")
    else:
        print(f"\n📈 回测 {len(all_pairs)} 个协整对:")

    pair_equities = {}
    for pair_info in all_pairs:
        t1, t2 = pair_info["pair"].split("/")
        if t1 not in data or t2 not in data:
            continue

        # 测试不同参数（精简）
        for z_entry in [2.0]:
            for lookback in [60]:
                label = f"{t1}/{t2} z={z_entry} lb={lookback}"
                eq, trades = pairs_trade_backtest(
                    data, t1, t2, z_entry=z_entry, z_exit=0.0,
                    lookback=lookback, max_hold=30)
                if len(trades) >= 5:
                    m = calc_metrics(eq, label)
                    wins = sum(1 for t in trades if float(t["pnl"].strip("%")) > 0)
                    m["交易数"] = str(len(trades))
                    m["胜率"] = f"{wins/len(trades):.0%}"
                    all_metrics.append(m)
                    pair_equities[label] = eq

    print_report("配对交易", all_metrics)

    # 打印最佳对的交易明细
    if pair_equities:
        # 找夏普最高的
        best_label = max(pair_equities, key=lambda k: float(
            [m for m in all_metrics if m["策略"] == k][0].get("夏普", "0")))

        best_pair = best_label.split(" ")[0]
        t1, t2 = best_pair.split("/")
        z = float(best_label.split("z=")[1].split(" ")[0])
        lb = int(best_label.split("lb=")[1])

        _, best_trades = pairs_trade_backtest(data, t1, t2, z_entry=z, lookback=lb)
        print(f"\n📋 最优配对 {best_label} 交易明细:")
        print(pd.DataFrame(best_trades).to_string(index=False))

    return data, pair_equities, all_metrics


# ============================================================
# Part 3: 综合对比
# ============================================================

def run_summary():
    """Phase A+B+C 综合对比"""
    print("\n" + "█" * 70)
    print("█  综合对比: Phase A + B + C")
    print("█" * 70)

    print("""
    ┌──────────────────────────────────────────────────────────────┐
    │  策略                │ 年化    │ MDD    │ 夏普 │ 状态        │
    ├──────────────────────┼─────────┼────────┼──────┼─────────────┤
    │  Phase A (确定)                                              │
    │  DualMom 美股        │ 13-15%  │ -28%   │ 0.79 │ ✅ 纳入     │
    │  TQQQ 半仓 X=2       │ 18-19%  │ -30%   │ 0.88 │ ✅ 纳入     │
    │  组合 50/50           │ 14%     │ -23%   │ 0.89 │ ✅ 推荐     │
    ├──────────────────────┼─────────┼────────┼──────┼─────────────┤
    │  Phase B (排除)                                              │
    │  行业轮动 Top3        │ 10.8%   │ -30%   │ 0.70 │ ❌ 无超额    │
    │  隔夜溢价 QQQ         │ 11.0%   │ -27%   │ 0.90 │ ⚠️ 交易太频 │
    ├──────────────────────┼─────────┼────────┼──────┼─────────────┤
    │  Phase C (下方测试)                                          │
    │  PEAD 盈余漂移        │  ?      │  ?     │  ?   │ 待测        │
    │  配对交易              │  ?      │  ?     │  ?   │ 待测        │
    └──────────────────────────────────────────────────────────────┘
    """)


# ============================================================
# Main
# ============================================================

def main():
    print("=" * 70)
    print("🔬 Phase C: PEAD 盈余漂移 + 配对交易")
    print("=" * 70)

    run_summary()

    _, pead_metrics = run_pead()
    _, pair_eq, pairs_metrics = run_pairs()

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    all_m = pead_metrics + pairs_metrics
    pd.DataFrame(all_m).to_csv(RESULTS_DIR / "phase_c_results.csv",
                               index=False, encoding="utf-8-sig")
    print(f"\n💾 结果已保存: {RESULTS_DIR / 'phase_c_results.csv'}")


if __name__ == "__main__":
    main()
