# -*- coding: utf-8 -*-
"""
vrs_validation.py — 波动率状态切换策略验证脚本
================================================================================
目的：用 cc_quant_horse 的 stocks_data.db 验证原策略在延伸区间（含2025-2026熊市）
      的表现，评估是否值得移植到事件驱动架构。

修改说明（相对于原始稳定基准版）：
  1. DB_PATH → cc_quant_horse stocks_data.db
  2. BACKTEST_END → 2026-03-20（延伸至最新数据）
  3. SYMBOLS_TO_TEST → 优先验证 NVDA（关键标的），以及其他候选标的
  4. REPORT_DIR → research/vrs_reports/
  其余逻辑（WFA、状态划分、回测引擎、参数网格）原封不动。
================================================================================
"""

import pandas as pd
import numpy as np
import talib
from sqlalchemy import create_engine
import os
SKIP_CHARTS = True  # Windows 环境 plt.subplots 会崩溃，跳过图表
from tqdm import tqdm
import itertools
import warnings
from dateutil.relativedelta import relativedelta
from multiprocessing import Pool, cpu_count

warnings.filterwarnings('ignore', category=FutureWarning)

# --- 1. 配置区 ---
# ★ 修改1：数据库路径 → cc_quant_horse stocks_data.db
DB_PATH = 'data/db/stocks_data.db'
TABLE_SUFFIX = '_1_hour'

# ★ 修改2：测试标的（NVDA 为关键验证对象；后续可扩展）
SYMBOLS_TO_TEST = ['NVDA', 'MSFT', 'TSLA', 'AAPL', 'GOOG']

# ★ 修改3：回测终止延伸至 2026-03-20（含 2025-2026 熊市）
DATA_LOAD_START  = '2021-01-01'
BACKTEST_END     = '2026-03-20'
REPORT_DIR       = 'research/vrs_reports'

# -- 回测参数（与原版相同）--
INITIAL_CAPITAL      = 100000.0
RISK_PER_TRADE_PCT   = 0.02
COMMISSION_PER_TRADE = 1.0
SLIPPAGE_PCT         = 0.0005

# -- WFA 参数（与原版相同）--
ENABLE_WALK_FORWARD  = True
TRAIN_PERIOD_MONTHS  = 24
TEST_PERIOD_MONTHS   = 6

# -- 策略开关（与原版相同）--
ENABLE_TREND_FILTER  = True
TRADE_DIRECTION      = 'long_only'

# -- 状态划分参数（与原版相同，适配1小时线）--
VOL_STATE_LOOKBACK   = 315
VOL_ATR_PERIOD       = 5
TREND_EMA_PERIOD     = 50


# --- 2. 数据加载与状态划分（原版逻辑，原封不动）---

def load_and_classify_states(symbol, db_path, start_date, end_date):
    engine = create_engine(f'sqlite:///{db_path}')
    table_name = f"{symbol}{TABLE_SUFFIX}"
    preload_start = (pd.to_datetime(start_date) - pd.Timedelta(days=90)).strftime('%Y-%m-%d')
    query = f"SELECT * FROM \"{table_name}\" WHERE date >= '{preload_start}' AND date <= '{end_date}'"
    df = pd.read_sql(query, engine, index_col='date', parse_dates=['date'])

    if df.empty:
        raise ValueError(f"未能从数据库加载 {symbol} 的1小时数据。")

    df['atr']       = talib.ATR(df['high'], df['low'], df['close'], timeperiod=VOL_ATR_PERIOD)
    df['atr_pct']   = (df['atr'] / df['close']) * 100
    df['trend_ema'] = talib.EMA(df['close'], timeperiod=TREND_EMA_PERIOD)
    df.dropna(inplace=True)

    df['low_vol_threshold']  = df['atr_pct'].rolling(window=VOL_STATE_LOOKBACK, min_periods=100).quantile(0.33).shift(1)
    df['high_vol_threshold'] = df['atr_pct'].rolling(window=VOL_STATE_LOOKBACK, min_periods=100).quantile(0.66).shift(1)
    df.dropna(inplace=True)

    conditions = [
        df['atr_pct'] < df['low_vol_threshold'],
        (df['atr_pct'] >= df['low_vol_threshold']) & (df['atr_pct'] < df['high_vol_threshold'])
    ]
    df['state'] = np.select(conditions, [0, 1], default=2)
    return df


# --- 3. 核心回测逻辑（原版逻辑，原封不动）---

def run_backtest(df, params, initial_capital, show_progress=False):
    cash = initial_capital
    position = 0.0
    equity_log = []
    trade_log = []
    equity_by_state = {0: [initial_capital], 1: [initial_capital], 2: [initial_capital]}
    last_equity_by_state = {k: v[0] for k, v in equity_by_state.items()}

    atr_stop = 0.0
    take_profit_price = 0.0
    bars_in_trade = 0
    entry_price = 0.0
    active_trade_state = -1

    iterator = tqdm(range(1, len(df)), desc="Backtesting") if show_progress else range(1, len(df))

    for i in iterator:
        prev_bar = df.iloc[i-1]
        bar      = df.iloc[i]
        current_state = prev_bar['state']
        equity = cash + position * bar.close
        equity_log.append({'date': bar.name, 'equity': equity})

        if position != 0:
            bars_in_trade += 1

        for state in [0, 1, 2]:
            if state == current_state:
                last_equity_by_state[state] = equity
            equity_by_state[state].append(last_equity_by_state[state])

        exit_reason = None
        exit_price  = 0.0
        max_bars    = 99999
        if position != 0 and active_trade_state != -1 and params[active_trade_state]:
            max_bars = params[active_trade_state].get('max_bars_in_trade', 99999)

        if position > 0:
            if bar.low <= atr_stop:               exit_price, exit_reason = atr_stop, "ATR_SL"
            elif bar.high >= take_profit_price:   exit_price, exit_reason = take_profit_price, "TP"
            elif bars_in_trade >= max_bars:       exit_price, exit_reason = bar.close, "TIME_EXIT"
        elif position < 0:
            if bar.high >= atr_stop:              exit_price, exit_reason = atr_stop, "ATR_SL"
            elif bar.low <= take_profit_price:    exit_price, exit_reason = take_profit_price, "TP"
            elif bars_in_trade >= max_bars:       exit_price, exit_reason = bar.close, "TIME_EXIT"

        if exit_reason:
            if position > 0:
                ep = exit_price * (1 - SLIPPAGE_PCT)
                pnl = (ep - entry_price) * position
                cash += position * ep - COMMISSION_PER_TRADE
                trade_log.append({'date': bar.name, 'type': f'EXIT_LONG_{exit_reason}', 'price': ep, 'qty': position, 'pnl': pnl})
            else:
                ep = exit_price * (1 + SLIPPAGE_PCT)
                pnl = (entry_price - ep) * abs(position)
                cash -= (abs(position) * ep + COMMISSION_PER_TRADE)
                trade_log.append({'date': bar.name, 'type': f'EXIT_SHORT_{exit_reason}', 'price': ep, 'qty': abs(position), 'pnl': pnl})
            position = 0; bars_in_trade = 0; active_trade_state = -1
            continue

        if ENABLE_TREND_FILTER:
            can_go_long  = bar.close > bar.trend_ema and TRADE_DIRECTION in ['both', 'long_only']
            can_go_short = bar.close < bar.trend_ema and TRADE_DIRECTION in ['both', 'short_only']
        else:
            can_go_long  = TRADE_DIRECTION in ['both', 'long_only']
            can_go_short = TRADE_DIRECTION in ['both', 'short_only']

        # --- State 0: 趋势跟踪（通道突破）---
        if current_state == 0:
            p = params[0]
            if not p or i < max(p.get('n_entry', 1), p.get('n_exit', 1)): continue
            if position == 0:
                if can_go_long and bar.high >= df['high'].iloc[i-p['n_entry']:i].max():
                    risk = bar.atr * p['atr_multiplier']
                    dr   = equity * RISK_PER_TRADE_PCT
                    if risk > 0:
                        qty = dr / risk
                        ep  = bar.close * (1 + SLIPPAGE_PCT)
                        if cash >= qty * ep + COMMISSION_PER_TRADE:
                            entry_price = ep; position = qty
                            cash -= qty * ep + COMMISSION_PER_TRADE
                            atr_stop = ep - risk
                            take_profit_price = ep + risk * p.get('rr_ratio', 1.5)
                            bars_in_trade = 0; active_trade_state = 0
                            trade_log.append({'date': bar.name, 'type': 'ENTRY_LONG', 'price': ep, 'qty': qty})
                            continue
                if can_go_short and bar.low <= df['low'].iloc[i-p['n_entry']:i].min():
                    risk = bar.atr * p['atr_multiplier']
                    dr   = equity * RISK_PER_TRADE_PCT
                    if risk > 0:
                        qty = dr / risk
                        ep  = bar.close * (1 - SLIPPAGE_PCT)
                        cash += qty * ep - COMMISSION_PER_TRADE
                        entry_price = ep; position = -qty
                        atr_stop = ep + risk
                        take_profit_price = ep - risk * p.get('rr_ratio', 1.5)
                        bars_in_trade = 0; active_trade_state = 0
                        trade_log.append({'date': bar.name, 'type': 'ENTRY_SHORT', 'price': ep, 'qty': qty})
                        continue
            elif position > 0:
                if bar.low <= df['low'].iloc[i-p['n_exit']:i].min():
                    ep  = bar.close * (1 - SLIPPAGE_PCT)
                    pnl = (ep - entry_price) * position
                    cash += position * ep - COMMISSION_PER_TRADE
                    trade_log.append({'date': bar.name, 'type': 'EXIT_LONG', 'price': ep, 'qty': position, 'pnl': pnl})
                    position = 0; bars_in_trade = 0
                else:
                    atr_stop = max(atr_stop, bar.close - bar.atr * p['atr_multiplier'])
            elif position < 0:
                if bar.high >= df['high'].iloc[i-p['n_exit']:i].max():
                    ep  = bar.close * (1 + SLIPPAGE_PCT)
                    pnl = (entry_price - ep) * abs(position)
                    cash -= abs(position) * ep + COMMISSION_PER_TRADE
                    trade_log.append({'date': bar.name, 'type': 'EXIT_SHORT', 'price': ep, 'qty': abs(position), 'pnl': pnl})
                    position = 0; bars_in_trade = 0
                else:
                    atr_stop = min(atr_stop, bar.close + bar.atr * p['atr_multiplier'])

        # --- State 1: 均值回归（RSI）---
        elif current_state == 1:
            p = params[1]
            if not p: continue
            rsi = talib.RSI(df['close'].iloc[:i+1], timeperiod=p['rsi_period']).iloc[-1]
            if position == 0:
                if can_go_long and rsi < p['rsi_low']:
                    risk = bar.atr * p['atr_multiplier']
                    dr   = equity * RISK_PER_TRADE_PCT
                    if risk > 0:
                        qty = dr / risk
                        ep  = bar.close * (1 + SLIPPAGE_PCT)
                        if cash >= qty * ep + COMMISSION_PER_TRADE:
                            entry_price = ep; position = qty
                            cash -= qty * ep + COMMISSION_PER_TRADE
                            atr_stop = ep - risk
                            take_profit_price = ep + risk * p.get('rr_ratio', 1.5)
                            bars_in_trade = 0; active_trade_state = 1
                            trade_log.append({'date': bar.name, 'type': 'ENTRY_LONG', 'price': ep, 'qty': qty})
                            continue
                if can_go_short and rsi > p['rsi_high']:
                    risk = bar.atr * p['atr_multiplier']
                    dr   = equity * RISK_PER_TRADE_PCT
                    if risk > 0:
                        qty = dr / risk
                        ep  = bar.close * (1 - SLIPPAGE_PCT)
                        cash += qty * ep - COMMISSION_PER_TRADE
                        entry_price = ep; position = -qty
                        atr_stop = ep + risk
                        take_profit_price = ep - risk * p.get('rr_ratio', 1.5)
                        bars_in_trade = 0; active_trade_state = 1
                        trade_log.append({'date': bar.name, 'type': 'ENTRY_SHORT', 'price': ep, 'qty': qty})
                        continue
            elif position > 0:
                if rsi > p['rsi_high']:
                    ep  = bar.close * (1 - SLIPPAGE_PCT)
                    pnl = (ep - entry_price) * position
                    cash += position * ep - COMMISSION_PER_TRADE
                    trade_log.append({'date': bar.name, 'type': 'EXIT_LONG', 'price': ep, 'qty': position, 'pnl': pnl})
                    position = 0; bars_in_trade = 0
                else:
                    atr_stop = max(atr_stop, bar.close - bar.atr * p['atr_multiplier'])
            elif position < 0:
                if rsi < p['rsi_low']:
                    ep  = bar.close * (1 + SLIPPAGE_PCT)
                    pnl = (entry_price - ep) * abs(position)
                    cash -= abs(position) * ep + COMMISSION_PER_TRADE
                    trade_log.append({'date': bar.name, 'type': 'EXIT_SHORT', 'price': ep, 'qty': abs(position), 'pnl': pnl})
                    position = 0; bars_in_trade = 0
                else:
                    atr_stop = min(atr_stop, bar.close + bar.atr * p['atr_multiplier'])

        # --- State 2: 日内反转（K线幅度）---
        elif current_state == 2:
            p = params[2]
            if not p: continue
            bar_return = (bar.close / bar.open) - 1
            if position == 0:
                if can_go_long and bar_return < p['entry_threshold']:
                    risk = bar.atr * p['atr_multiplier']
                    dr   = equity * RISK_PER_TRADE_PCT
                    if risk > 0:
                        qty = dr / risk
                        ep  = bar.close * (1 + SLIPPAGE_PCT)
                        if cash >= qty * ep + COMMISSION_PER_TRADE:
                            entry_price = ep; position = qty
                            cash -= qty * ep + COMMISSION_PER_TRADE
                            atr_stop = ep - risk
                            take_profit_price = ep + risk * p.get('rr_ratio', 1.5)
                            bars_in_trade = 0; active_trade_state = 2
                            trade_log.append({'date': bar.name, 'type': 'ENTRY_LONG', 'price': ep, 'qty': qty})
                            continue
                if can_go_short and bar_return > abs(p['entry_threshold']):
                    risk = bar.atr * p['atr_multiplier']
                    dr   = equity * RISK_PER_TRADE_PCT
                    if risk > 0:
                        qty = dr / risk
                        ep  = bar.close * (1 - SLIPPAGE_PCT)
                        cash += qty * ep - COMMISSION_PER_TRADE
                        entry_price = ep; position = -qty
                        atr_stop = ep + risk
                        take_profit_price = ep - risk * p.get('rr_ratio', 1.5)
                        bars_in_trade = 0; active_trade_state = 2
                        trade_log.append({'date': bar.name, 'type': 'ENTRY_SHORT', 'price': ep, 'qty': qty})
                        continue
            elif position > 0:
                if (bar.close / entry_price - 1) > p['exit_threshold']:
                    ep  = bar.close * (1 - SLIPPAGE_PCT)
                    pnl = (ep - entry_price) * position
                    cash += position * ep - COMMISSION_PER_TRADE
                    trade_log.append({'date': bar.name, 'type': 'EXIT_LONG', 'price': ep, 'qty': position, 'pnl': pnl})
                    position = 0; bars_in_trade = 0
                else:
                    atr_stop = max(atr_stop, bar.close - bar.atr * p['atr_multiplier'])
            elif position < 0:
                if (bar.close / entry_price - 1) < -p['exit_threshold']:
                    ep  = bar.close * (1 + SLIPPAGE_PCT)
                    pnl = (entry_price - ep) * abs(position)
                    cash -= abs(position) * ep + COMMISSION_PER_TRADE
                    trade_log.append({'date': bar.name, 'type': 'EXIT_SHORT', 'price': ep, 'qty': abs(position), 'pnl': pnl})
                    position = 0; bars_in_trade = 0
                else:
                    atr_stop = min(atr_stop, bar.close + bar.atr * p['atr_multiplier'])

    equity_df = pd.DataFrame(equity_log).set_index('date')
    trades_df = pd.DataFrame(trade_log)
    equity_by_state_df = pd.DataFrame({k: v[1:] for k, v in equity_by_state.items()}, index=df.index[1:])
    return equity_df, trades_df, equity_by_state_df


# --- 4. 参数优化（原版逻辑，原封不动）---

def _optimize_worker(args):
    state, df_train, initial_capital, params_to_test = args
    df_state_only = df_train.copy()
    df_state_only['state'] = df_state_only['state'].apply(lambda x: state if x == state else -1)
    full_params = {0: params_to_test, 1: params_to_test, 2: params_to_test}
    equity_log, _, _ = run_backtest(df_state_only, full_params, initial_capital)
    sharpe = -np.inf
    if not equity_log.empty and len(equity_log) > 50:
        metrics = calculate_performance_metrics(equity_log['equity'])
        sharpe = metrics['sharpe_ratio']
    return state, params_to_test, sharpe

def optimize_state_parameters(df_train, initial_capital):
    param_grids = {
        0: {'n_entry': [10, 20], 'n_exit': [3, 5], 'atr_multiplier': [2.0, 3.0], 'rr_ratio': [1.5, 2.5], 'max_bars_in_trade': [7, 13]},
        1: {'rsi_period': [3, 7], 'rsi_low': [20, 30], 'rsi_high': [70, 80], 'atr_multiplier': [2.0, 3.0], 'rr_ratio': [1.5, 2.5], 'max_bars_in_trade': [7, 13]},
        2: {'entry_threshold': [-0.008, -0.012], 'exit_threshold': [0.008, 0.012], 'atr_multiplier': [2.0, 3.0], 'rr_ratio': [1.5, 2.5], 'max_bars_in_trade': [7, 13]}
    }
    all_tasks = []
    for state, grid in param_grids.items():
        keys, values = zip(*grid.items())
        for combo in itertools.product(*values):
            all_tasks.append((state, df_train, initial_capital, dict(zip(keys, combo))))

    best_params = {0: None, 1: None, 2: None}
    best_sharpes = {0: -np.inf, 1: -np.inf, 2: -np.inf}

    with Pool(processes=min(cpu_count(), 8)) as pool:
        for state, params, sharpe in tqdm(
            pool.imap_unordered(_optimize_worker, all_tasks),
            total=len(all_tasks), desc="Optimizing"
        ):
            if sharpe > best_sharpes[state]:
                best_sharpes[state] = sharpe
                best_params[state]  = params
    return best_params, best_sharpes


# --- 5. 性能评估（原版逻辑，原封不动）---

def calculate_performance_metrics(equity_curve: pd.Series):
    if equity_curve.empty or len(equity_curve) < 2 or equity_curve.iloc[0] == 0 or (equity_curve == equity_curve.iloc[0]).all():
        return {'total_return_pct': 0, 'sharpe_ratio': 0, 'max_drawdown_pct': 0, 'calmar_ratio': 0, 'profit_factor': 0}
    total_return = (equity_curve.iloc[-1] / equity_curve.iloc[0] - 1) * 100
    returns = equity_curve.pct_change().dropna()
    sharpe_ratio = (returns.mean() / returns.std()) * np.sqrt(6.5 * 252) if returns.std() != 0 else 0
    peak = equity_curve.expanding(min_periods=1).max()
    drawdown = (equity_curve - peak) / peak
    max_drawdown = drawdown.min() * 100
    days = (equity_curve.index[-1] - equity_curve.index[0]).days
    annual_return = ((equity_curve.iloc[-1] / equity_curve.iloc[0]) ** (365.0 / days) - 1) * 100 if days > 0 else 0
    calmar_ratio = annual_return / abs(max_drawdown) if max_drawdown != 0 else 0
    return {'total_return_pct': total_return, 'sharpe_ratio': sharpe_ratio,
            'max_drawdown_pct': max_drawdown, 'calmar_ratio': calmar_ratio}

def print_summary(metrics, trade_log_df, symbol=''):
    tag = f" [{symbol}]" if symbol else ""
    print(f"\n--- 回测结果总结{tag} ---")
    print(f"  - 总回报率:    {metrics['total_return_pct']:.2f}%")
    print(f"  - 年化回报率:  {metrics.get('annual_return', metrics['total_return_pct']/3):.2f}%")
    print(f"  - 夏普比率:    {metrics['sharpe_ratio']:.2f}")
    print(f"  - 最大回撤:    {metrics['max_drawdown_pct']:.2f}%")
    print(f"  - 卡玛比率:    {metrics.get('calmar_ratio', 0):.2f}")
    if not trade_log_df.empty:
        entries = trade_log_df[trade_log_df['type'].str.contains('ENTRY')]
        exits_with_pnl = trade_log_df[trade_log_df.get('pnl', pd.Series(dtype=float)).notna() if 'pnl' in trade_log_df.columns else trade_log_df.index.isin([])]
        if 'pnl' in trade_log_df.columns:
            wins = trade_log_df[trade_log_df['pnl'] > 0]
            losses = trade_log_df[trade_log_df['pnl'] <= 0]
            wr = len(wins) / len(entries) * 100 if len(entries) > 0 else 0
            gp = wins['pnl'].sum()
            gl = abs(losses['pnl'].sum())
            pf = gp / gl if gl > 0 else float('inf')
            print(f"  - 总交易次数:  {len(entries)}")
            print(f"  - 胜率:        {wr:.2f}%")
            print(f"  - 盈亏因子:    {pf:.2f}")


# --- 6. WFA 主逻辑（原版逻辑，原封不动）---

def run_single_period_backtest_from_slice(df_train, df_test, symbol):
    if df_train.empty or df_test.empty:
        return None, None
    best_params_table, best_sharpes = optimize_state_parameters(df_train, INITIAL_CAPITAL)
    MIN_SHARPE = 0.5
    for state in list(best_params_table.keys()):
        if not best_params_table[state] or best_sharpes[state] < MIN_SHARPE:
            best_params_table[state] = None
    equity_log, trade_log, _ = run_backtest(df_test, best_params_table, INITIAL_CAPITAL, show_progress=False)
    return equity_log, trade_log

def run_walk_forward_for_symbol(symbol):
    print(f"\n{'='*80}")
    print(f"🚶 开始对 {symbol} 进行步进分析 (WFA: {TRAIN_PERIOD_MONTHS}月训练 / {TEST_PERIOD_MONTHS}月测试)")
    print(f"{'='*80}")
    try:
        full_df = load_and_classify_states(symbol, DB_PATH, DATA_LOAD_START, BACKTEST_END)
    except ValueError as e:
        print(e); return None

    print(f"   数据区间: {full_df.index.min().date()} ~ {full_df.index.max().date()} ({len(full_df)} bars)")

    start_date = pd.to_datetime(DATA_LOAD_START)
    end_date   = pd.to_datetime(BACKTEST_END)
    all_equity_chunks = []
    all_trade_chunks  = []
    current_start = start_date

    while current_start + relativedelta(months=TRAIN_PERIOD_MONTHS + TEST_PERIOD_MONTHS) <= end_date:
        train_end  = current_start + relativedelta(months=TRAIN_PERIOD_MONTHS) - pd.Timedelta(days=1)
        test_start = train_end + pd.Timedelta(days=1)
        test_end   = test_start + relativedelta(months=TEST_PERIOD_MONTHS) - pd.Timedelta(days=1)
        print(f"\n   窗口: 训练 {current_start.date()}~{train_end.date()} | 测试 {test_start.date()}~{test_end.date()}")

        df_train = full_df.loc[current_start:train_end]
        df_test  = full_df.loc[test_start:test_end]

        eq, tr = run_single_period_backtest_from_slice(df_train, df_test, symbol)
        if eq is not None and not eq.empty:
            all_equity_chunks.append(eq)
        if tr is not None and not tr.empty:
            all_trade_chunks.append(tr)

        current_start += relativedelta(months=TEST_PERIOD_MONTHS)

    if not all_equity_chunks:
        print(f"   ⚠️  {symbol} WFA 无有效结果"); return None

    final_trades = pd.concat(all_trade_chunks, ignore_index=True) if all_trade_chunks else pd.DataFrame()

    # 连续化权益曲线
    last_eq = INITIAL_CAPITAL
    rebased = []
    for curve in all_equity_chunks:
        rc = curve['equity'] * (last_eq / curve['equity'].iloc[0])
        last_eq = rc.iloc[-1]
        rebased.append(rc)
    final_equity = pd.DataFrame(pd.concat(rebased)).rename(columns={0: 'equity'})
    if 'equity' not in final_equity.columns:
        final_equity.columns = ['equity']

    metrics = calculate_performance_metrics(final_equity['equity'])

    # 计算年化（基于实际OOS区间）
    oos_days = (final_equity.index[-1] - final_equity.index[0]).days
    metrics['annual_return'] = ((final_equity['equity'].iloc[-1] / INITIAL_CAPITAL) ** (365.0 / oos_days) - 1) * 100 if oos_days > 0 else 0

    # Profit Factor
    if not final_trades.empty and 'pnl' in final_trades.columns:
        gp = final_trades[final_trades['pnl'] > 0]['pnl'].sum()
        gl = abs(final_trades[final_trades['pnl'] <= 0]['pnl'].sum())
        metrics['profit_factor'] = gp / gl if gl > 0 else float('inf')
        num_trades = len(final_trades[final_trades['type'].str.contains('ENTRY')])
    else:
        metrics['profit_factor'] = 0; num_trades = 0

    print_summary(metrics, final_trades, symbol)

    # 保存权益曲线数据（跳过 matplotlib，直接存 CSV）
    os.makedirs(REPORT_DIR, exist_ok=True)
    csv_path = os.path.join(REPORT_DIR, f'{symbol}_vrs_wfa_equity.csv')
    final_equity.to_csv(csv_path)
    print(f"   📊 权益曲线数据已保存: {csv_path}")

    return {
        'Symbol': f"{symbol}_WFA",
        'metrics': metrics,
        'Num Trades': num_trades,
        'equity_curve': final_equity,
        'trades': final_trades
    }


# --- 7. 主程序 ---

def main():
    print("=" * 80)
    print("  VRS 波动率状态切换策略 — 验证回测")
    print(f"  数据库: {DB_PATH}")
    print(f"  测试标的: {SYMBOLS_TO_TEST}")
    print(f"  区间: {DATA_LOAD_START} ~ {BACKTEST_END}")
    print(f"  WFA: {TRAIN_PERIOD_MONTHS}月训练 / {TEST_PERIOD_MONTHS}月测试")
    print("=" * 80)

    all_results = []
    for symbol in SYMBOLS_TO_TEST:
        res = run_walk_forward_for_symbol(symbol)
        if res:
            all_results.append(res)

    if not all_results:
        print("所有标的均无结果"); return

    print("\n\n" + "=" * 80)
    print("🎉 验证回测完成！汇总报告")
    print("=" * 80)

    rows = []
    for res in all_results:
        m = res['metrics']
        rows.append({
            'Symbol':          res['Symbol'],
            'Total Return %':  round(m['total_return_pct'], 2),
            'Annual Return %': round(m.get('annual_return', 0), 2),
            'Sharpe':          round(m['sharpe_ratio'], 2),
            'Calmar':          round(m.get('calmar_ratio', 0), 2),
            'MDD %':           round(m['max_drawdown_pct'], 2),
            'PF':              round(m.get('profit_factor', 0), 2),
            'Trades':          res['Num Trades'],
        })

    df_report = pd.DataFrame(rows).sort_values('Sharpe', ascending=False).reset_index(drop=True)
    print(df_report.to_string(index=False))

    os.makedirs(REPORT_DIR, exist_ok=True)
    report_path = os.path.join(REPORT_DIR, 'vrs_validation_report.csv')
    df_report.to_csv(report_path, index=False)
    print(f"\n✅ 报告已保存: {report_path}")

    # 构建组合（Sharpe > 0.8 的标的等权合并）
    winners = [r for r in all_results if r['metrics']['sharpe_ratio'] > 0.8]
    if len(winners) >= 2:
        print(f"\n📈 优胜者组合（Sharpe > 0.8，共 {len(winners)} 只）")
        curves = []
        for w in winners:
            c = w['equity_curve']['equity']
            curves.append(c / c.iloc[0])
        combined = pd.concat(curves, axis=1).ffill().mean(axis=1) * INITIAL_CAPITAL
        pm = calculate_performance_metrics(combined)
        oos_days = (combined.index[-1] - combined.index[0]).days
        pm['annual_return'] = ((combined.iloc[-1] / INITIAL_CAPITAL) ** (365.0 / oos_days) - 1) * 100 if oos_days > 0 else 0
        all_trades = pd.concat([w['trades'] for w in winners], ignore_index=True)
        print_summary(pm, all_trades, "组合")


if __name__ == "__main__":
    main()
