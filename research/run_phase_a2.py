"""
research/run_phase_a2.py — Phase A 第二轮：DualMom 行业扩展 + TQQQ 风控改进

用法：
    python research/run_phase_a2.py
"""

import warnings
warnings.filterwarnings("ignore")

import numpy as np
import pandas as pd
import yfinance as yf
from pathlib import Path

INITIAL_CAPITAL = 100_000
RESULTS_DIR = Path(__file__).parent.parent / "results" / "phase_a"


# ============================================================
# 工具函数（复用 phase_a）
# ============================================================

def download_data(tickers: list[str], start: str, end: str) -> dict[str, pd.DataFrame]:
    print(f"\n📥 下载数据: {', '.join(tickers)} ({start} ~ {end})")
    data = {}
    for t in tickers:
        df = yf.download(t, start=start, end=end, auto_adjust=True, progress=False)
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = df.columns.droplevel(1)
        if len(df) > 0:
            data[t] = df
            print(f"   {t}: {len(df)} bars, {df.index[0].date()} ~ {df.index[-1].date()}")
        else:
            print(f"   ⚠️ {t}: 无数据!")
    return data


def calc_metrics(equity_curve: pd.Series, name: str) -> dict:
    total_return = equity_curve.iloc[-1] / equity_curve.iloc[0] - 1
    years = (equity_curve.index[-1] - equity_curve.index[0]).days / 365.25
    annual_return = (1 + total_return) ** (1 / years) - 1 if years > 0 else 0
    peak = equity_curve.cummax()
    drawdown = (equity_curve - peak) / peak
    max_dd = drawdown.min()
    daily_returns = equity_curve.pct_change().dropna()
    sharpe = daily_returns.mean() / daily_returns.std() * np.sqrt(252) if daily_returns.std() > 0 else 0
    annual_vol = daily_returns.std() * np.sqrt(252)

    # Calmar ratio = 年化收益 / |最大回撤|
    calmar = annual_return / abs(max_dd) if max_dd != 0 else 0

    return {
        "策略": name,
        "总收益": f"{total_return:.1%}",
        "年化": f"{annual_return:.2%}",
        "MDD": f"{max_dd:.1%}",
        "夏普": f"{sharpe:.2f}",
        "Calmar": f"{calmar:.2f}",
        "波动率": f"{annual_vol:.1%}",
        "年数": f"{years:.1f}",
    }


def print_report(title: str, metrics_list: list[dict]):
    df = pd.DataFrame(metrics_list)
    print(f"\n{'=' * 100}")
    print(f"📊 {title}")
    print(f"{'=' * 100}")
    print(df.to_string(index=False))
    print(f"{'=' * 100}")


def buy_and_hold(data: dict[str, pd.DataFrame], ticker: str = "SPY") -> pd.Series:
    prices = data[ticker]["Close"]
    return INITIAL_CAPITAL * prices / prices.iloc[0]


# ============================================================
# Part 1: DualMom 行业 ETF 扩展
# ============================================================

def momentum_topN(data: dict[str, pd.DataFrame],
                  candidates: list[str],
                  safe_asset: str = "AGG",
                  lookback: int = 252,
                  top_n: int = 3,
                  rebalance_freq: str = "ME",
                  abs_filter: bool = True,
                  name: str = "") -> tuple[pd.Series, list[dict]]:
    """
    通用动量轮动策略

    每月底按 lookback 天回报排序，持有 top_n 只 ETF（等权）。
    abs_filter=True: 只持有正动量的，不足 top_n 的部分持 safe_asset。

    参数:
      candidates: 候选 ETF 列表
      safe_asset: 避险资产（AGG/TLT/CASH）
      lookback: 动量回看天数
      top_n: 持有最强的 N 只
      abs_filter: 是否要求绝对动量 > 0
    """
    # 提取收盘价并对齐
    available = [t for t in candidates + [safe_asset] if t in data]
    prices = pd.DataFrame({t: data[t]["Close"] for t in available})
    prices = prices.dropna()

    if len(prices) < lookback + 50:
        print(f"  ⚠️ 数据不足，跳过 {name}")
        return pd.Series(dtype=float), []

    monthly_dates = prices.resample(rebalance_freq).last().index

    equity = pd.Series(index=prices.index, dtype=float)
    equity.iloc[0] = INITIAL_CAPITAL
    holdings = {}  # {ticker: weight}
    trades = []

    for i in range(1, len(prices)):
        date = prices.index[i]
        prev_date = prices.index[i - 1]

        # 计算持仓日收益
        daily_ret = 0.0
        for ticker, weight in holdings.items():
            if ticker == "CASH":
                continue
            if ticker in prices.columns:
                r = prices[ticker].loc[date] / prices[ticker].loc[prev_date] - 1
                daily_ret += weight * r

        equity.iloc[i] = equity.iloc[i - 1] * (1 + daily_ret)

        # 月末再平衡
        if date in monthly_dates and i >= lookback:
            # 计算各候选的动量
            mom = {}
            for t in candidates:
                if t in prices.columns:
                    cur = prices[t].iloc[i]
                    prev = prices[t].iloc[i - lookback]
                    if prev > 0:
                        mom[t] = cur / prev - 1

            # 排序，选 top N
            sorted_mom = sorted(mom.items(), key=lambda x: x[1], reverse=True)

            new_holdings = {}
            slots_filled = 0
            for ticker, m in sorted_mom:
                if slots_filled >= top_n:
                    break
                if abs_filter and m <= 0:
                    break
                new_holdings[ticker] = 1.0 / top_n
                slots_filled += 1

            # 未满的仓位分配给 safe_asset
            remaining = 1.0 - sum(new_holdings.values())
            if remaining > 0.01:
                if safe_asset == "CASH":
                    new_holdings["CASH"] = remaining
                elif safe_asset in prices.columns:
                    new_holdings[safe_asset] = remaining

            if new_holdings != holdings:
                old_str = ",".join(f"{k}:{v:.0%}" for k, v in holdings.items()) or "空仓"
                new_str = ",".join(f"{k}:{v:.0%}" for k, v in new_holdings.items())
                trades.append({
                    "date": date.strftime("%Y-%m-%d"),
                    "from": old_str,
                    "to": new_str,
                    "equity": f"${equity.iloc[i]:,.0f}",
                })
                holdings = new_holdings

    return equity.dropna(), trades


def dual_mom_enhanced(data: dict[str, pd.DataFrame],
                      candidates: list[str],
                      safe_asset: str = "AGG",
                      lookback: int = 252,
                      rebalance_freq: str = "ME",
                      name: str = "") -> tuple[pd.Series, list[dict]]:
    """
    增强版 Dual Momentum：候选池中选最强的 1 只全仓持有。
    负动量时切 safe_asset。

    类似原版 DualMom 但候选池更大。
    """
    return momentum_topN(data, candidates, safe_asset, lookback,
                         top_n=1, rebalance_freq=rebalance_freq,
                         abs_filter=True, name=name)


def run_dualmom_sector():
    """DualMom 行业 ETF 扩展实验"""
    print("\n" + "█" * 70)
    print("█  Part 1: DualMom 行业 ETF 扩展")
    print("█" * 70)

    # 11 行业 ETF + 主要指数 ETF + 安全资产
    tickers = [
        # 基准
        "SPY", "QQQ",
        # 11 行业 ETF
        "XLK",  # 科技
        "XLF",  # 金融
        "XLE",  # 能源
        "XLV",  # 医疗
        "XLI",  # 工业
        "XLC",  # 通信
        "XLY",  # 消费非必需
        "XLP",  # 消费必需
        "XLU",  # 公用事业
        "XLRE", # 房地产
        "XLB",  # 材料
        # 安全资产
        "AGG", "TLT",
    ]

    data = download_data(tickers, "2005-01-01", "2026-03-14")
    all_metrics = []

    # 基准
    spy_bh = buy_and_hold(data, "SPY")
    all_metrics.append(calc_metrics(spy_bh, "SPY Buy&Hold"))

    # ---- 实验 1: 原版 DualMom 美股（SPY/QQQ/AGG）复现 ----
    eq, _ = dual_mom_enhanced(data, ["SPY", "QQQ"], "AGG", 252, name="DM美股基准")
    all_metrics.append(calc_metrics(eq, "DM 美股 SPY/QQQ (基准)"))

    # ---- 实验 2: SPY/QQQ + 行业 ETF，选1只最强 ----
    sector_pool = ["SPY", "QQQ", "XLK", "XLF", "XLE", "XLV", "XLI", "XLC", "XLY"]
    eq, trades = dual_mom_enhanced(data, sector_pool, "AGG", 252, name="DM行业Top1")
    all_metrics.append(calc_metrics(eq, "DM 行业Top1 (9只选1)"))

    # ---- 实验 3: 行业 ETF Top3 等权 ----
    eq3, trades3 = momentum_topN(data, sector_pool, "AGG", 252, top_n=3, name="Mom行业Top3")
    all_metrics.append(calc_metrics(eq3, "Mom 行业Top3 (9只选3)"))

    # ---- 实验 4: 行业 Top3 + 6个月回看 ----
    eq4, _ = momentum_topN(data, sector_pool, "AGG", 126, top_n=3, name="Mom行业Top3-6M")
    all_metrics.append(calc_metrics(eq4, "Mom 行业Top3 6M回看"))

    # ---- 实验 5: 全11行业 Top3 ----
    all_sectors = ["XLK", "XLF", "XLE", "XLV", "XLI", "XLC", "XLY", "XLP", "XLU", "XLRE", "XLB"]
    eq5, _ = momentum_topN(data, all_sectors, "AGG", 252, top_n=3, name="纯行业Top3")
    all_metrics.append(calc_metrics(eq5, "纯行业Top3 (11选3)"))

    # ---- 实验 6: SPY/QQQ + 行业 Top2 + TLT避险 ----
    eq6, _ = momentum_topN(data, sector_pool, "TLT", 252, top_n=2, name="行业Top2+TLT")
    all_metrics.append(calc_metrics(eq6, "行业Top2 TLT避险"))

    # ---- 实验 7: 行业 Top3 无绝对动量过滤 ----
    eq7, _ = momentum_topN(data, sector_pool, "AGG", 252, top_n=3,
                           abs_filter=False, name="Top3无过滤")
    all_metrics.append(calc_metrics(eq7, "行业Top3 无绝对过滤"))

    # ---- 实验 8: 双层动量 — 先选指数(SPY>QQQ?)，再选行业 Top2 ----
    # 这是个组合策略：50% 最强指数 + 50% 最强行业
    eq8, _ = run_layered_momentum(data, sector_pool)
    if eq8 is not None and len(eq8) > 0:
        all_metrics.append(calc_metrics(eq8, "双层 50%指数+50%行业Top2"))

    print_report("DualMom 行业 ETF 扩展对比", all_metrics)

    # 年度对比
    print("\n📅 年度收益（关键策略 vs SPY）")
    yearly = pd.DataFrame()
    for name_label, eq_series in [("SPY_BH", spy_bh), ("DM美股", eq),
                                   ("行业Top3", eq3), ("行业Top3_6M", eq4)]:
        annual = eq_series.resample("YE").last().pct_change().dropna()
        annual.index = annual.index.year
        yearly[name_label] = annual
    print(yearly.map(lambda x: f"{x:+.1%}" if pd.notna(x) else "").to_string())

    return data, all_metrics


def run_layered_momentum(data, sector_pool):
    """双层动量：50%持最强指数ETF，50%持最强行业ETF"""
    indices = ["SPY", "QQQ"]
    sectors = [s for s in sector_pool if s not in indices]

    available = [t for t in indices + sectors + ["AGG"] if t in data]
    prices = pd.DataFrame({t: data[t]["Close"] for t in available}).dropna()

    lookback = 252
    monthly_dates = prices.resample("ME").last().index

    equity = pd.Series(index=prices.index, dtype=float)
    equity.iloc[0] = INITIAL_CAPITAL
    holdings = {}

    for i in range(1, len(prices)):
        date = prices.index[i]
        prev_date = prices.index[i - 1]

        daily_ret = 0.0
        for ticker, weight in holdings.items():
            if ticker == "CASH" or ticker not in prices.columns:
                continue
            r = prices[ticker].loc[date] / prices[ticker].loc[prev_date] - 1
            daily_ret += weight * r

        equity.iloc[i] = equity.iloc[i - 1] * (1 + daily_ret)

        if date in monthly_dates and i >= lookback:
            mom = {}
            for t in available:
                if t != "AGG":
                    cur = prices[t].iloc[i]
                    prev = prices[t].iloc[i - lookback]
                    if prev > 0:
                        mom[t] = cur / prev - 1

            new_h = {}

            # 50% → 最强指数
            idx_mom = {t: mom[t] for t in indices if t in mom}
            best_idx = max(idx_mom, key=idx_mom.get) if idx_mom else None
            if best_idx and idx_mom[best_idx] > 0:
                new_h[best_idx] = 0.5
            else:
                new_h["AGG"] = new_h.get("AGG", 0) + 0.5

            # 50% → 最强行业 Top2（各25%）
            sec_mom = {t: mom[t] for t in sectors if t in mom}
            sorted_sec = sorted(sec_mom.items(), key=lambda x: x[1], reverse=True)
            sec_filled = 0
            for t, m in sorted_sec:
                if sec_filled >= 2:
                    break
                if m > 0:
                    new_h[t] = 0.25
                    sec_filled += 1
            remaining = 0.5 - sec_filled * 0.25
            if remaining > 0.01:
                new_h["AGG"] = new_h.get("AGG", 0) + remaining

            holdings = new_h

    return equity.dropna(), []


# ============================================================
# Part 2: TQQQ 风控改进
# ============================================================

def tqqq_improved(data: dict[str, pd.DataFrame],
                  sma_long: int = 200, sma_short: int = 50,
                  allocation: float = 1.0,
                  max_drawdown_exit: float = 0.0,
                  trailing_stop: float = 0.0,
                  bear_asset: str = "CASH",
                  name: str = "") -> tuple[pd.Series, list[dict]]:
    """
    TQQQ 改进版

    新增风控：
    - allocation: 资金分配比例（0.5 = 半仓TQQQ，半仓现金）
    - max_drawdown_exit: 持仓回撤止损（如 0.15 = 从入场跌15%平仓）
    - trailing_stop: 追踪止损（如 0.15 = 从最高点回撤15%平仓）
    - bear_asset: 非持仓期持有的资产（CASH/TLT/AGG）
    """
    qqq = data["QQQ"]["Close"]
    tqqq = data["TQQQ"]["Close"]
    common_idx = qqq.index.intersection(tqqq.index)

    if bear_asset in data and bear_asset not in ("CASH",):
        bear_prices = data[bear_asset]["Close"]
        common_idx = common_idx.intersection(bear_prices.index)
        bear_prices = bear_prices.loc[common_idx]
    else:
        bear_prices = None

    qqq = qqq.loc[common_idx]
    tqqq = tqqq.loc[common_idx]

    sma200 = qqq.rolling(sma_long).mean()
    sma50 = qqq.rolling(sma_short).mean()

    warmup = sma_long + 10
    equity = pd.Series(index=common_idx, dtype=float)
    equity.iloc[0] = INITIAL_CAPITAL
    in_tqqq = False
    entry_price = 0.0
    peak_since_entry = 0.0
    trades = []

    for i in range(1, len(common_idx)):
        date = common_idx[i]
        prev_date = common_idx[i - 1]

        # 日收益
        if in_tqqq:
            tqqq_ret = tqqq.loc[date] / tqqq.loc[prev_date] - 1
            if bear_prices is not None:
                bear_ret = bear_prices.loc[date] / bear_prices.loc[prev_date] - 1
                daily_ret = allocation * tqqq_ret + (1 - allocation) * bear_ret
            else:
                daily_ret = allocation * tqqq_ret
        else:
            if bear_prices is not None:
                daily_ret = bear_prices.loc[date] / bear_prices.loc[prev_date] - 1
            else:
                daily_ret = 0.0

        equity.iloc[i] = equity.iloc[i - 1] * (1 + daily_ret)

        if i < warmup:
            continue

        qqq_close = qqq.iloc[i]
        s200 = sma200.iloc[i]
        s50 = sma50.iloc[i]
        if pd.isna(s200) or pd.isna(s50):
            continue

        tqqq_price = tqqq.iloc[i]

        # ---- 持仓中：检查风控出场 ----
        if in_tqqq:
            peak_since_entry = max(peak_since_entry, tqqq_price)

            # 检查固定止损
            if max_drawdown_exit > 0:
                dd_from_entry = (tqqq_price - entry_price) / entry_price
                if dd_from_entry <= -max_drawdown_exit:
                    trades.append({"date": str(date.date()), "action": "STOP_LOSS",
                                   "reason": f"入场跌{dd_from_entry:.1%}",
                                   "tqqq": f"${tqqq_price:.2f}"})
                    in_tqqq = False
                    continue

            # 检查追踪止损
            if trailing_stop > 0:
                dd_from_peak = (tqqq_price - peak_since_entry) / peak_since_entry
                if dd_from_peak <= -trailing_stop:
                    trades.append({"date": str(date.date()), "action": "TRAIL_STOP",
                                   "reason": f"峰值回撤{dd_from_peak:.1%}",
                                   "tqqq": f"${tqqq_price:.2f}"})
                    in_tqqq = False
                    continue

            # 趋势反转出场
            if qqq_close < s200:
                trades.append({"date": str(date.date()), "action": "TREND_EXIT",
                               "reason": "QQQ<200DMA", "tqqq": f"${tqqq_price:.2f}"})
                in_tqqq = False

        # ---- 空仓：检查入场 ----
        else:
            # 保守三条件入场
            if qqq_close > s200 and qqq_close > s50 and s50 > s200:
                in_tqqq = True
                entry_price = tqqq_price
                peak_since_entry = tqqq_price
                trades.append({"date": str(date.date()), "action": "BUY",
                               "reason": "三条件满足", "tqqq": f"${tqqq_price:.2f}"})

    return equity.dropna(), trades


def run_tqqq_improved():
    """TQQQ 风控改进实验"""
    print("\n" + "█" * 70)
    print("█  Part 2: TQQQ 杠杆趋势跟踪 — 风控改进")
    print("█" * 70)

    tickers = ["SPY", "QQQ", "TQQQ", "TLT", "AGG"]
    data = download_data(tickers, "2010-02-11", "2026-03-14")
    all_metrics = []

    # 基准
    spy_bh = buy_and_hold(data, "SPY")
    qqq_bh = buy_and_hold(data, "QQQ")
    all_metrics.append(calc_metrics(spy_bh, "SPY Buy&Hold"))
    all_metrics.append(calc_metrics(qqq_bh, "QQQ Buy&Hold"))

    # ---- 基准: 保守三条件 100%仓位（Phase A 最优）----
    eq0, t0 = tqqq_improved(data, allocation=1.0, name="TQQQ 100%基准")
    all_metrics.append(calc_metrics(eq0, "TQQQ 100% 基准"))

    # ============================================================
    # A. 半仓模式
    # ============================================================
    print("\n--- A. 半仓模式 ---")

    # A1: 50% TQQQ + 50% 现金
    eq_a1, _ = tqqq_improved(data, allocation=0.5, bear_asset="CASH")
    all_metrics.append(calc_metrics(eq_a1, "A1: 50%TQQQ+50%现金"))

    # A2: 50% TQQQ + 50% TLT
    eq_a2, _ = tqqq_improved(data, allocation=0.5, bear_asset="TLT")
    all_metrics.append(calc_metrics(eq_a2, "A2: 50%TQQQ+50%TLT"))

    # A3: 50% TQQQ + 50% AGG
    eq_a3, _ = tqqq_improved(data, allocation=0.5, bear_asset="AGG")
    all_metrics.append(calc_metrics(eq_a3, "A3: 50%TQQQ+50%AGG"))

    # A4: 70% TQQQ + 30% 现金
    eq_a4, _ = tqqq_improved(data, allocation=0.7, bear_asset="CASH")
    all_metrics.append(calc_metrics(eq_a4, "A4: 70%TQQQ+30%现金"))

    # A5: 30% TQQQ + 70% 现金（极保守）
    eq_a5, _ = tqqq_improved(data, allocation=0.3, bear_asset="CASH")
    all_metrics.append(calc_metrics(eq_a5, "A5: 30%TQQQ+70%现金"))

    # ============================================================
    # B. 快速止损
    # ============================================================
    print("\n--- B. 快速止损 ---")

    # B1: 15% 固定止损
    eq_b1, t_b1 = tqqq_improved(data, allocation=1.0, max_drawdown_exit=0.15)
    all_metrics.append(calc_metrics(eq_b1, "B1: 100% + 15%止损"))

    # B2: 20% 固定止损
    eq_b2, _ = tqqq_improved(data, allocation=1.0, max_drawdown_exit=0.20)
    all_metrics.append(calc_metrics(eq_b2, "B2: 100% + 20%止损"))

    # B3: 25% 固定止损
    eq_b3, _ = tqqq_improved(data, allocation=1.0, max_drawdown_exit=0.25)
    all_metrics.append(calc_metrics(eq_b3, "B3: 100% + 25%止损"))

    # ============================================================
    # C. 追踪止损
    # ============================================================
    print("\n--- C. 追踪止损 ---")

    # C1: 15% 追踪止损
    eq_c1, t_c1 = tqqq_improved(data, allocation=1.0, trailing_stop=0.15)
    all_metrics.append(calc_metrics(eq_c1, "C1: 100% + 15%追踪"))

    # C2: 20% 追踪止损
    eq_c2, _ = tqqq_improved(data, allocation=1.0, trailing_stop=0.20)
    all_metrics.append(calc_metrics(eq_c2, "C2: 100% + 20%追踪"))

    # C3: 25% 追踪止损
    eq_c3, _ = tqqq_improved(data, allocation=1.0, trailing_stop=0.25)
    all_metrics.append(calc_metrics(eq_c3, "C3: 100% + 25%追踪"))

    # C4: 30% 追踪止损
    eq_c4, _ = tqqq_improved(data, allocation=1.0, trailing_stop=0.30)
    all_metrics.append(calc_metrics(eq_c4, "C4: 100% + 30%追踪"))

    # ============================================================
    # D. 组合方案（半仓 + 止损）
    # ============================================================
    print("\n--- D. 组合方案 ---")

    # D1: 50%仓位 + 20%追踪止损
    eq_d1, _ = tqqq_improved(data, allocation=0.5, trailing_stop=0.20)
    all_metrics.append(calc_metrics(eq_d1, "D1: 50%+20%追踪"))

    # D2: 70%仓位 + 20%追踪止损
    eq_d2, _ = tqqq_improved(data, allocation=0.7, trailing_stop=0.20)
    all_metrics.append(calc_metrics(eq_d2, "D2: 70%+20%追踪"))

    # D3: 50%仓位 + 15%固定止损
    eq_d3, _ = tqqq_improved(data, allocation=0.5, max_drawdown_exit=0.15)
    all_metrics.append(calc_metrics(eq_d3, "D3: 50%+15%固定止损"))

    # D4: 50%TQQQ+50%TLT + 20%追踪
    eq_d4, _ = tqqq_improved(data, allocation=0.5, bear_asset="TLT", trailing_stop=0.20)
    all_metrics.append(calc_metrics(eq_d4, "D4: 50%TQQQ/TLT+20%追踪"))

    # ============================================================
    # E. 非持仓期资产变体（全仓TQQQ时，非持仓期持TLT/AGG/现金）
    # ============================================================
    print("\n--- E. 非持仓期资产 ---")

    # E1: 趋势内100%TQQQ，趋势外100%TLT
    eq_e1, _ = tqqq_risk_off(data, bear_asset="TLT")
    all_metrics.append(calc_metrics(eq_e1, "E1: 牛TQQQ/熊TLT"))

    # E2: 趋势内100%TQQQ，趋势外100%AGG
    eq_e2, _ = tqqq_risk_off(data, bear_asset="AGG")
    all_metrics.append(calc_metrics(eq_e2, "E2: 牛TQQQ/熊AGG"))

    print_report("TQQQ 风控改进对比", all_metrics)

    # ---- 打印关键止损交易记录 ----
    if t_b1:
        stops = [t for t in t_b1 if t["action"] in ("STOP_LOSS", "TRAIL_STOP")]
        if stops:
            print(f"\n📋 B1(15%止损) 触发记录: {len(stops)}次")
            for s in stops[-10:]:
                print(f"   {s['date']} | {s['action']} | {s['reason']} | TQQQ={s['tqqq']}")

    if t_c1:
        stops = [t for t in t_c1 if t["action"] in ("STOP_LOSS", "TRAIL_STOP")]
        if stops:
            print(f"\n📋 C1(15%追踪) 触发记录: {len(stops)}次")
            for s in stops[-10:]:
                print(f"   {s['date']} | {s['action']} | {s['reason']} | TQQQ={s['tqqq']}")

    # ---- 年度收益 ----
    print("\n📅 年度收益（关键方案 vs 基准）")
    yearly = pd.DataFrame()
    for label, eq_s in [("SPY_BH", spy_bh), ("TQQQ基准", eq0),
                         ("50%仓位", eq_a1), ("20%追踪", eq_c2),
                         ("50%+20%追踪", eq_d1), ("牛TQQQ/熊TLT", eq_e1)]:
        annual = eq_s.resample("YE").last().pct_change().dropna()
        annual.index = annual.index.year
        yearly[label] = annual
    print(yearly.map(lambda x: f"{x:+.1%}" if pd.notna(x) else "").to_string())

    return data, all_metrics


def tqqq_risk_off(data, bear_asset="TLT"):
    """趋势内100%TQQQ，趋势外100%避险资产"""
    qqq = data["QQQ"]["Close"]
    tqqq = data["TQQQ"]["Close"]
    bear = data[bear_asset]["Close"]

    common_idx = qqq.index.intersection(tqqq.index).intersection(bear.index)
    qqq = qqq.loc[common_idx]
    tqqq = tqqq.loc[common_idx]
    bear = bear.loc[common_idx]

    sma200 = qqq.rolling(200).mean()
    sma50 = qqq.rolling(50).mean()

    warmup = 210
    equity = pd.Series(index=common_idx, dtype=float)
    equity.iloc[0] = INITIAL_CAPITAL
    in_tqqq = False
    trades = []

    for i in range(1, len(common_idx)):
        date = common_idx[i]
        prev_date = common_idx[i - 1]

        if in_tqqq:
            daily_ret = tqqq.loc[date] / tqqq.loc[prev_date] - 1
        else:
            daily_ret = bear.loc[date] / bear.loc[prev_date] - 1

        equity.iloc[i] = equity.iloc[i - 1] * (1 + daily_ret)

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
            trades.append({"date": str(date.date()), "to": "TQQQ"})
        elif not bullish and in_tqqq:
            in_tqqq = False
            trades.append({"date": str(date.date()), "to": bear_asset})

    return equity.dropna(), trades


# ============================================================
# Part 3: 最终组合模拟
# ============================================================

def run_combined():
    """最佳方案组合测试"""
    print("\n" + "█" * 70)
    print("█  Part 3: 组合方案")
    print("█" * 70)

    tickers = ["SPY", "QQQ", "TQQQ", "AGG", "TLT",
               "XLK", "XLF", "XLE", "XLV", "XLI", "XLC", "XLY"]
    data = download_data(tickers, "2010-02-11", "2026-03-14")

    spy_bh = buy_and_hold(data, "SPY")
    all_metrics = [calc_metrics(spy_bh, "SPY Buy&Hold")]

    # DualMom 美股版
    eq_dm, _ = dual_mom_enhanced(data, ["SPY", "QQQ"], "AGG", 252)
    all_metrics.append(calc_metrics(eq_dm, "DualMom 美股"))

    # 行业 Top3
    sector_pool = ["SPY", "QQQ", "XLK", "XLF", "XLE", "XLV", "XLI", "XLC", "XLY"]
    eq_sec, _ = momentum_topN(data, sector_pool, "AGG", 252, top_n=3)
    all_metrics.append(calc_metrics(eq_sec, "行业Mom Top3"))

    # TQQQ 最优风控版（从 Part 2 选出的最佳方案）
    # 先跑几个候选，取 Calmar 最优的
    tqqq_candidates = [
        ("TQQQ 100%基准", dict(allocation=1.0)),
        ("TQQQ 50%仓位", dict(allocation=0.5)),
        ("TQQQ 70%+20%追踪", dict(allocation=0.7, trailing_stop=0.20)),
        ("TQQQ 50%+20%追踪", dict(allocation=0.5, trailing_stop=0.20)),
        ("牛TQQQ/熊TLT", None),  # 特殊处理
    ]

    tqqq_results = {}
    for name, params in tqqq_candidates:
        if params is None:
            eq, _ = tqqq_risk_off(data, "TLT")
        else:
            eq, _ = tqqq_improved(data, **params)
        tqqq_results[name] = eq
        all_metrics.append(calc_metrics(eq, name))

    # ---- 50/50 组合 ----
    # DualMom + TQQQ各50%
    for tqqq_name, tqqq_eq in tqqq_results.items():
        common = eq_dm.index.intersection(tqqq_eq.index)
        if len(common) < 100:
            continue
        combined = (eq_dm.loc[common] + tqqq_eq.loc[common]) / 2
        # 重新归一化到初始资金
        combined = combined / combined.iloc[0] * INITIAL_CAPITAL
        m = calc_metrics(combined, f"50/50: DM + {tqqq_name}")
        all_metrics.append(m)

    # 行业Mom + TQQQ各50%
    for tqqq_name in ["TQQQ 50%仓位", "TQQQ 50%+20%追踪"]:
        tqqq_eq = tqqq_results[tqqq_name]
        common = eq_sec.index.intersection(tqqq_eq.index)
        if len(common) < 100:
            continue
        combined = (eq_sec.loc[common] + tqqq_eq.loc[common]) / 2
        combined = combined / combined.iloc[0] * INITIAL_CAPITAL
        m = calc_metrics(combined, f"50/50: 行业Mom + {tqqq_name}")
        all_metrics.append(m)

    print_report("组合方案对比", all_metrics)


# ============================================================
# 主流程
# ============================================================

def main():
    print("=" * 70)
    print("🔬 Phase A-2: DualMom 行业扩展 + TQQQ 风控改进")
    print("=" * 70)

    data1, metrics1 = run_dualmom_sector()
    data2, metrics2 = run_tqqq_improved()
    run_combined()

    # 保存
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    all_m = metrics1 + metrics2
    df = pd.DataFrame(all_m)
    df.to_csv(RESULTS_DIR / "phase_a2_results.csv", index=False, encoding="utf-8-sig")
    print(f"\n💾 全部结果已保存: {RESULTS_DIR / 'phase_a2_results.csv'}")


if __name__ == "__main__":
    main()
