"""
research/run_phase_a.py — Phase A 快速验证：Dual Momentum + 杠杆趋势跟踪

独立研究脚本，不依赖事件驱动框架。
用 yfinance 下载数据 + pandas 回测。

用法：
    python research/run_phase_a.py
"""

import warnings
warnings.filterwarnings("ignore")

import numpy as np
import pandas as pd
import yfinance as yf
from datetime import datetime
from pathlib import Path

# ============================================================
# 配置
# ============================================================
START_DATE = "2005-01-01"  # 尽量长的回测区间
END_DATE   = "2026-03-14"
INITIAL_CAPITAL = 100_000
RESULTS_DIR = Path(__file__).parent.parent / "results" / "phase_a"


# ============================================================
# 工具函数
# ============================================================

def download_data(tickers: list[str], start: str, end: str) -> dict[str, pd.DataFrame]:
    """用 yfinance 下载日线数据，返回 {ticker: DataFrame}"""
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
    """计算绩效指标"""
    total_return = equity_curve.iloc[-1] / equity_curve.iloc[0] - 1
    years = (equity_curve.index[-1] - equity_curve.index[0]).days / 365.25
    annual_return = (1 + total_return) ** (1 / years) - 1 if years > 0 else 0

    # 最大回撤
    peak = equity_curve.cummax()
    drawdown = (equity_curve - peak) / peak
    max_dd = drawdown.min()

    # 日收益率
    daily_returns = equity_curve.pct_change().dropna()
    sharpe = daily_returns.mean() / daily_returns.std() * np.sqrt(252) if daily_returns.std() > 0 else 0

    # 年化波动率
    annual_vol = daily_returns.std() * np.sqrt(252)

    return {
        "策略": name,
        "总收益": f"{total_return:.2%}",
        "年化收益": f"{annual_return:.2%}",
        "最大回撤": f"{max_dd:.2%}",
        "夏普比": f"{sharpe:.2f}",
        "年化波动率": f"{annual_vol:.2%}",
        "年数": f"{years:.1f}",
        "起止": f"{equity_curve.index[0].date()} ~ {equity_curve.index[-1].date()}",
    }


def print_report(metrics_list: list[dict]):
    """打印对比报告"""
    df = pd.DataFrame(metrics_list)
    print("\n" + "=" * 90)
    print("📊 Phase A 策略对比报告")
    print("=" * 90)
    print(df.to_string(index=False))
    print("=" * 90)


def print_trade_summary(trades: list[dict], name: str):
    """打印交易明细摘要"""
    if not trades:
        print(f"\n[{name}] 无交易记录")
        return
    df = pd.DataFrame(trades)
    total = len(df)
    if "pnl_pct" in df.columns:
        # pnl_pct 可能是字符串（如 "12.34%"），提取有值的行并转换为 float
        sell_df = df[df["pnl_pct"].notna() & (df["pnl_pct"] != "")].copy()
        if len(sell_df) > 0:
            sell_df["pnl_val"] = sell_df["pnl_pct"].apply(
                lambda x: float(str(x).strip("%")) / 100 if "%" in str(x) else float(x))
            n_trades = len(sell_df)
            wins = (sell_df["pnl_val"] > 0).sum()
            losses = n_trades - wins
            avg_win = sell_df.loc[sell_df["pnl_val"] > 0, "pnl_val"].mean() if wins > 0 else 0
            avg_loss = abs(sell_df.loc[sell_df["pnl_val"] <= 0, "pnl_val"].mean()) if losses > 0 else 0
            pf = (sell_df.loc[sell_df["pnl_val"] > 0, "pnl_val"].sum() /
                  abs(sell_df.loc[sell_df["pnl_val"] <= 0, "pnl_val"].sum())) if losses > 0 else float("inf")
            print(f"\n[{name}] 交易统计: {n_trades}笔平仓, 胜率={wins/n_trades:.1%}, "
                  f"均赢={avg_win:.2%}, 均亏={avg_loss:.2%}, PF={pf:.2f}")
        else:
            print(f"\n[{name}] 总记录: {total}笔（含开仓）")
    else:
        print(f"\n[{name}] 轮动次数: {total}")

    # 打印最近10笔
    print(df.tail(10).to_string(index=False))


# ============================================================
# 策略1: Dual Momentum (Antonacci)
# ============================================================

def dual_momentum(data: dict[str, pd.DataFrame], lookback: int = 252,
                  rebalance_freq: str = "ME") -> tuple[pd.Series, list[dict]]:
    """
    Dual Momentum 策略

    规则：
    - 每月底检查
    - SPY 12个月回报 > 0 且 SPY > EFA → 持有 SPY
    - EFA 12个月回报 > 0 且 EFA > SPY → 持有 EFA
    - 否则 → 持有 AGG（债券）

    参数：
    - lookback: 动量回看天数（默认252=12个月）
    - rebalance_freq: 再平衡频率（ME=月末）
    """
    spy = data["SPY"]["Close"]
    efa = data["EFA"]["Close"]
    agg = data["AGG"]["Close"]

    # 对齐日期
    common_idx = spy.index.intersection(efa.index).intersection(agg.index)
    spy = spy.loc[common_idx]
    efa = efa.loc[common_idx]
    agg = agg.loc[common_idx]

    # 月末再平衡日期
    monthly = spy.resample(rebalance_freq).last().index

    # 初始化
    equity = pd.Series(index=common_idx, dtype=float)
    equity.iloc[0] = INITIAL_CAPITAL
    position = "CASH"  # SPY / EFA / AGG / CASH
    trades = []

    for i in range(1, len(common_idx)):
        date = common_idx[i]
        prev_date = common_idx[i - 1]

        # 日收益率（按持仓标的）
        if position == "SPY":
            daily_ret = spy.loc[date] / spy.loc[prev_date] - 1
        elif position == "EFA":
            daily_ret = efa.loc[date] / efa.loc[prev_date] - 1
        elif position == "AGG":
            daily_ret = agg.loc[date] / agg.loc[prev_date] - 1
        else:
            daily_ret = 0.0

        equity.iloc[i] = equity.iloc[i - 1] * (1 + daily_ret)

        # 月末再平衡检查
        if date in monthly and i >= lookback:
            spy_mom = spy.iloc[i] / spy.iloc[i - lookback] - 1
            efa_mom = efa.iloc[i] / efa.iloc[i - lookback] - 1

            if spy_mom > 0 and spy_mom > efa_mom:
                new_pos = "SPY"
            elif efa_mom > 0 and efa_mom > spy_mom:
                new_pos = "EFA"
            else:
                new_pos = "AGG"

            if new_pos != position:
                trades.append({
                    "date": date.strftime("%Y-%m-%d"),
                    "from": position,
                    "to": new_pos,
                    "spy_mom": f"{spy_mom:.2%}",
                    "efa_mom": f"{efa_mom:.2%}",
                    "equity": f"${equity.iloc[i]:,.0f}",
                })
                position = new_pos

    return equity.dropna(), trades


# ============================================================
# 策略1b: Dual Momentum 变体（SPY/QQQ/AGG）
# ============================================================

def dual_momentum_us(data: dict[str, pd.DataFrame], lookback: int = 252,
                     rebalance_freq: str = "ME") -> tuple[pd.Series, list[dict]]:
    """
    美股内部 Dual Momentum 变体

    SPY vs QQQ（两个最大的美股ETF），负动量切AGG
    理由：EFA 过去10年大幅跑输美股，这个变体在美股内部轮动
    """
    spy = data["SPY"]["Close"]
    qqq = data["QQQ"]["Close"]
    agg = data["AGG"]["Close"]

    common_idx = spy.index.intersection(qqq.index).intersection(agg.index)
    spy = spy.loc[common_idx]
    qqq = qqq.loc[common_idx]
    agg = agg.loc[common_idx]

    monthly = spy.resample(rebalance_freq).last().index

    equity = pd.Series(index=common_idx, dtype=float)
    equity.iloc[0] = INITIAL_CAPITAL
    position = "CASH"
    trades = []

    for i in range(1, len(common_idx)):
        date = common_idx[i]
        prev_date = common_idx[i - 1]

        if position == "SPY":
            daily_ret = spy.loc[date] / spy.loc[prev_date] - 1
        elif position == "QQQ":
            daily_ret = qqq.loc[date] / qqq.loc[prev_date] - 1
        elif position == "AGG":
            daily_ret = agg.loc[date] / agg.loc[prev_date] - 1
        else:
            daily_ret = 0.0

        equity.iloc[i] = equity.iloc[i - 1] * (1 + daily_ret)

        if date in monthly and i >= lookback:
            spy_mom = spy.iloc[i] / spy.iloc[i - lookback] - 1
            qqq_mom = qqq.iloc[i] / qqq.iloc[i - lookback] - 1

            # 选更强的美股 ETF，负动量切债券
            best_mom = max(spy_mom, qqq_mom)
            if best_mom <= 0:
                new_pos = "AGG"
            elif spy_mom >= qqq_mom:
                new_pos = "SPY"
            else:
                new_pos = "QQQ"

            if new_pos != position:
                trades.append({
                    "date": date.strftime("%Y-%m-%d"),
                    "from": position,
                    "to": new_pos,
                    "spy_mom": f"{spy_mom:.2%}",
                    "qqq_mom": f"{qqq_mom:.2%}",
                    "equity": f"${equity.iloc[i]:,.0f}",
                })
                position = new_pos

    return equity.dropna(), trades


# ============================================================
# 策略2: 杠杆趋势跟踪（改进版：50+200 DMA 双重过滤）
# ============================================================

def leveraged_trend(data: dict[str, pd.DataFrame],
                    sma_long: int = 200, sma_short: int = 50,
                    mode: str = "dual") -> tuple[pd.Series, list[dict]]:
    """
    杠杆趋势跟踪策略

    模式：
    - "single_200": QQQ > 200DMA → 持有 TQQQ（原始版本）
    - "dual":       QQQ > 200DMA AND 50DMA > 200DMA → 持有 TQQQ（金叉确认）
    - "conservative": QQQ > 200DMA AND QQQ > 50DMA AND 50DMA > 200DMA

    出场统一用 QQQ < 200DMA（不等 50DMA 死叉，避免迟钝）
    """
    qqq = data["QQQ"]["Close"]
    tqqq = data["TQQQ"]["Close"]

    common_idx = qqq.index.intersection(tqqq.index)
    qqq = qqq.loc[common_idx]
    tqqq = tqqq.loc[common_idx]

    # 计算均线
    sma200 = qqq.rolling(sma_long).mean()
    sma50 = qqq.rolling(sma_short).mean()

    warmup = max(sma_long, sma_short) + 10
    equity = pd.Series(index=common_idx, dtype=float)
    equity.iloc[0] = INITIAL_CAPITAL
    in_position = False
    entry_price = 0.0
    trades = []

    for i in range(1, len(common_idx)):
        date = common_idx[i]
        prev_date = common_idx[i - 1]

        # 持仓日收益
        if in_position:
            daily_ret = tqqq.loc[date] / tqqq.loc[prev_date] - 1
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

        # 入场条件
        if not in_position:
            if mode == "single_200":
                enter = qqq_close > s200
            elif mode == "dual":
                enter = qqq_close > s200 and s50 > s200
            elif mode == "conservative":
                enter = qqq_close > s200 and qqq_close > s50 and s50 > s200
            else:
                enter = False

            if enter:
                in_position = True
                entry_price = tqqq.iloc[i]
                trades.append({
                    "date": date.strftime("%Y-%m-%d"),
                    "action": "BUY",
                    "tqqq_price": f"${tqqq.iloc[i]:.2f}",
                    "qqq": f"${qqq_close:.2f}",
                    "sma200": f"${s200:.2f}",
                    "sma50": f"${s50:.2f}",
                })

        # 出场条件：QQQ 跌破 200DMA
        elif in_position:
            if qqq_close < s200:
                pnl = tqqq.iloc[i] / entry_price - 1
                trades.append({
                    "date": date.strftime("%Y-%m-%d"),
                    "action": "SELL",
                    "tqqq_price": f"${tqqq.iloc[i]:.2f}",
                    "qqq": f"${qqq_close:.2f}",
                    "sma200": f"${s200:.2f}",
                    "sma50": f"${s50:.2f}",
                    "pnl_pct": f"{pnl:.2%}",
                })
                in_position = False

    return equity.dropna(), trades


# ============================================================
# 策略2b: 杠杆趋势跟踪（熊市反手做空 / 持有现金+债券）
# ============================================================

def leveraged_trend_with_hedge(data: dict[str, pd.DataFrame],
                               sma_long: int = 200, sma_short: int = 50,
                               bear_asset: str = "CASH") -> tuple[pd.Series, list[dict]]:
    """
    改进版：牛市持 TQQQ，熊市持 TLT（长期国债）或现金

    bear_asset: "CASH" / "TLT"
    """
    qqq = data["QQQ"]["Close"]
    tqqq = data["TQQQ"]["Close"]

    common_idx = qqq.index.intersection(tqqq.index)
    if bear_asset == "TLT" and "TLT" in data:
        tlt = data["TLT"]["Close"]
        common_idx = common_idx.intersection(tlt.index)
        tlt = tlt.loc[common_idx]

    qqq = qqq.loc[common_idx]
    tqqq = tqqq.loc[common_idx]

    sma200 = qqq.rolling(sma_long).mean()
    sma50 = qqq.rolling(sma_short).mean()

    warmup = sma_long + 10
    equity = pd.Series(index=common_idx, dtype=float)
    equity.iloc[0] = INITIAL_CAPITAL
    state = "CASH"  # TQQQ / TLT / CASH
    trades = []

    for i in range(1, len(common_idx)):
        date = common_idx[i]
        prev_date = common_idx[i - 1]

        if state == "TQQQ":
            daily_ret = tqqq.loc[date] / tqqq.loc[prev_date] - 1
        elif state == "TLT" and bear_asset == "TLT":
            daily_ret = tlt.loc[date] / tlt.loc[prev_date] - 1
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

        # 趋势判断
        bullish = qqq_close > s200 and s50 > s200

        if bullish and state != "TQQQ":
            new_state = "TQQQ"
        elif not bullish and state == "TQQQ":
            new_state = bear_asset
        else:
            continue

        if new_state != state:
            trades.append({
                "date": date.strftime("%Y-%m-%d"),
                "from": state,
                "to": new_state,
                "qqq": f"${qqq_close:.2f}",
                "sma200": f"${s200:.2f}",
                "sma50": f"${s50:.2f}",
                "equity": f"${equity.iloc[i]:,.0f}",
            })
            state = new_state

    return equity.dropna(), trades


# ============================================================
# 基准: SPY Buy & Hold
# ============================================================

def buy_and_hold(data: dict[str, pd.DataFrame], ticker: str = "SPY") -> pd.Series:
    """SPY / QQQ buy-and-hold 基准"""
    prices = data[ticker]["Close"]
    equity = INITIAL_CAPITAL * prices / prices.iloc[0]
    equity.name = ticker
    return equity


# ============================================================
# 主流程
# ============================================================

def main():
    print("=" * 70)
    print("🔬 Phase A 策略快速验证")
    print("   Dual Momentum + 杠杆趋势跟踪")
    print("=" * 70)

    # ---- 下载数据 ----
    tickers = ["SPY", "QQQ", "EFA", "AGG", "TQQQ", "TLT"]
    data = download_data(tickers, START_DATE, END_DATE)

    missing = [t for t in tickers if t not in data]
    if missing:
        print(f"\n❌ 缺失数据: {missing}，无法继续")
        return

    # ---- 基准 ----
    spy_bh = buy_and_hold(data, "SPY")
    qqq_bh = buy_and_hold(data, "QQQ")

    all_metrics = []
    all_metrics.append(calc_metrics(spy_bh, "SPY Buy&Hold（基准）"))
    all_metrics.append(calc_metrics(qqq_bh, "QQQ Buy&Hold（参考）"))

    # ============================================================
    # 策略1: Dual Momentum 经典版（SPY/EFA/AGG）
    # ============================================================
    print("\n" + "-" * 60)
    print("📈 策略1: Dual Momentum 经典版（SPY/EFA/AGG）")
    print("-" * 60)
    eq1, trades1 = dual_momentum(data, lookback=252)
    m1 = calc_metrics(eq1, "DualMom 经典 (SPY/EFA/AGG)")
    all_metrics.append(m1)
    print_trade_summary(trades1, "DualMom 经典")

    # ---- 变体：6个月回看 ----
    eq1b, trades1b = dual_momentum(data, lookback=126)
    m1b = calc_metrics(eq1b, "DualMom 经典 6M回看")
    all_metrics.append(m1b)

    # ============================================================
    # 策略1b: Dual Momentum 美股版（SPY/QQQ/AGG）
    # ============================================================
    print("\n" + "-" * 60)
    print("📈 策略1b: Dual Momentum 美股版（SPY/QQQ/AGG）")
    print("-" * 60)
    eq1c, trades1c = dual_momentum_us(data, lookback=252)
    m1c = calc_metrics(eq1c, "DualMom 美股 (SPY/QQQ/AGG)")
    all_metrics.append(m1c)
    print_trade_summary(trades1c, "DualMom 美股")

    eq1d, trades1d = dual_momentum_us(data, lookback=126)
    m1d = calc_metrics(eq1d, "DualMom 美股 6M回看")
    all_metrics.append(m1d)

    # ============================================================
    # 策略2: 杠杆趋势跟踪
    # ============================================================
    print("\n" + "-" * 60)
    print("📈 策略2: 杠杆趋势跟踪（TQQQ）")
    print("-" * 60)

    # 2a: 单 200DMA（原始版本，作为基准）
    eq2a, trades2a = leveraged_trend(data, mode="single_200")
    m2a = calc_metrics(eq2a, "TQQQ 单200DMA")
    all_metrics.append(m2a)

    # 2b: 双重过滤（50+200 DMA，金叉确认）
    eq2b, trades2b = leveraged_trend(data, mode="dual")
    m2b = calc_metrics(eq2b, "TQQQ 双DMA（50+200）")
    all_metrics.append(m2b)
    print_trade_summary(trades2b, "TQQQ 双DMA")

    # 2c: 保守版（QQQ > 200 AND QQQ > 50 AND 50 > 200）
    eq2c, trades2c = leveraged_trend(data, mode="conservative")
    m2c = calc_metrics(eq2c, "TQQQ 保守三条件")
    all_metrics.append(m2c)

    # 2d: 双DMA + 熊市持现金
    eq2d, trades2d = leveraged_trend_with_hedge(data, bear_asset="CASH")
    m2d = calc_metrics(eq2d, "TQQQ 双DMA+现金")
    all_metrics.append(m2d)

    # 2e: 双DMA + 熊市持 TLT
    eq2e, trades2e = leveraged_trend_with_hedge(data, bear_asset="TLT")
    m2e = calc_metrics(eq2e, "TQQQ 双DMA+TLT对冲")
    all_metrics.append(m2e)
    print_trade_summary(trades2e, "TQQQ 双DMA+TLT")

    # ============================================================
    # 汇总报告
    # ============================================================
    print_report(all_metrics)

    # ---- 保存结果 ----
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    df_metrics = pd.DataFrame(all_metrics)
    csv_path = RESULTS_DIR / "phase_a_results.csv"
    df_metrics.to_csv(csv_path, index=False, encoding="utf-8-sig")
    print(f"\n💾 结果已保存: {csv_path}")

    # ---- 保存权益曲线（供后续画图）----
    equity_df = pd.DataFrame({
        "SPY_BH": spy_bh,
        "QQQ_BH": qqq_bh,
        "DualMom_Classic": eq1,
        "DualMom_US": eq1c,
        "TQQQ_200DMA": eq2a,
        "TQQQ_DualDMA": eq2b,
        "TQQQ_DualDMA_TLT": eq2e,
    })
    eq_path = RESULTS_DIR / "phase_a_equity_curves.csv"
    equity_df.to_csv(eq_path)
    print(f"💾 权益曲线已保存: {eq_path}")

    # ---- 年度明细 ----
    print("\n" + "=" * 90)
    print("📅 年度收益明细（关键策略 vs SPY）")
    print("=" * 90)

    yearly_compare = pd.DataFrame()
    for name, eq in [("SPY_BH", spy_bh), ("DualMom经典", eq1),
                     ("DualMom美股", eq1c), ("TQQQ_双DMA", eq2b),
                     ("TQQQ+TLT", eq2e)]:
        annual = eq.resample("YE").last().pct_change().dropna()
        annual.index = annual.index.year
        yearly_compare[name] = annual

    print(yearly_compare.map(lambda x: f"{x:.2%}" if pd.notna(x) else "").to_string())

    # ---- 关键结论 ----
    print("\n" + "=" * 90)
    print("🔑 关键发现")
    print("=" * 90)

    best = max(all_metrics[2:], key=lambda m: float(m["年化收益"].strip("%")) / 100)
    print(f"  最佳策略: {best['策略']}")
    print(f"  年化收益: {best['年化收益']}")
    print(f"  最大回撤: {best['最大回撤']}")
    print(f"  夏普比率: {best['夏普比']}")

    spy_annual = float(all_metrics[0]["年化收益"].strip("%"))
    best_annual = float(best["年化收益"].strip("%"))
    if best_annual > spy_annual:
        print(f"\n  ✅ 跑赢大盘 {best_annual - spy_annual:.2f}% / 年")
    else:
        print(f"\n  ❌ 未跑赢大盘，差距 {spy_annual - best_annual:.2f}% / 年")


if __name__ == "__main__":
    main()
