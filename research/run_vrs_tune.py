"""
run_vrs_tune.py — VRS 策略参数打磨（第40天）
================================================================================
任务：
  1. 扩展参数网格 128 → 900 种组合（原版7倍，每 state 各增加 2 档参数值）
  2. WFA 窗口对比：18/3 vs 24/6（当前基准）vs 36/6
  3. 6 只通过标的等权组合分析（Sharpe / MDD）
  4. 输出移植决策建议（组合 Sharpe>1.0 且 MDD<8% 则建议移植）

运行模式（--mode 参数，默认 main）：
  main    : 扩展网格 + 24/6 窗口跑全部 6 只标的，输出组合分析（推荐首选）
  compare : 用 NVDA 单标的对比 3 种 WFA 窗口（18/3 vs 24/6 vs 36/6）
  all     : 先 compare 再 main（最完整，耗时约 1-2 小时）

运行示例：
  conda activate quant_trading
  cd d:/Python_Projects/cc_quant_horse
  python research/run_vrs_tune.py --mode main
  python research/run_vrs_tune.py --mode compare
  python research/run_vrs_tune.py --mode all

输出文件（research/vrs_reports/）：
  tune_results_24m6m.csv        — 6 只标的 扩展网格 + 24/6 窗口结果
  tune_portfolio_24m6m.csv      — 6 只等权组合权益曲线
  tune_compare_NVDA.csv         — NVDA 三种窗口对比
  tune_summary.csv              — 三种窗口组合汇总（仅 all 模式生成）
  tune_decision.txt             — 移植决策文本
================================================================================
"""

import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.makedirs('research/vrs_reports', exist_ok=True)

import pandas as pd
import numpy as np
import itertools
import warnings
from multiprocessing import Pool, cpu_count
from dateutil.relativedelta import relativedelta
from tqdm import tqdm

warnings.filterwarnings('ignore', category=FutureWarning)

# ─── 从 vrs_validation 导入底层函数 ─────────────────────────────────────────
from research.vrs_validation import (
    load_and_classify_states,
    run_backtest,
    calculate_performance_metrics,
    print_summary,
    INITIAL_CAPITAL,
    DB_PATH,
    DATA_LOAD_START,
    BACKTEST_END,
    REPORT_DIR,
)

import argparse

# ─── 6 只通过的标的 ──────────────────────────────────────────────────────────
PASS_SYMBOLS = ['NVDA', 'BA', 'MU', 'MSFT', 'PLTR', 'BABA']

# WFA 窗口对比时使用的代表性标的（单只，节省时间）
COMPARE_SYMBOL = 'NVDA'

# ─── WFA 窗口配置（训练月数 / 测试月数）────────────────────────────────────
WFA_CONFIGS = {
    '18m3m': {'train': 18, 'test': 3,  'label': '18月训练/3月测试'},
    '24m6m': {'train': 24, 'test': 6,  'label': '24月训练/6月测试（当前基准）'},
    '36m6m': {'train': 36, 'test': 6,  'label': '36月训练/6月测试'},
}

# ─── 扩展参数网格（原版 128 种 → 本版 ~756 种）─────────────────────────────
#
# 原版每 state 组合数：
#   State 0: n_entry[10,20]×n_exit[3,5]×atr_mul[2,3]×rr[1.5,2.5]×bars[7,13] = 2^5 = 32
#   State 1: rsi_p[3,7]×rsi_lo[20,30]×rsi_hi[70,80]×atr_mul[2,3]×rr[1.5,2.5]×bars[7,13] = 2^6 = 64
#   State 2: entry_th[-0.008,-0.012]×exit_th[0.008,0.012]×atr_mul[2,3]×rr[1.5,2.5]×bars[7,13] = 2^5 = 32
#   合计：128
#
# 本版（各参数增加 2 档）：
#   State 0: 4×4×2×4×3 = 384   (n_entry 4档, n_exit 4档, atr 2档, rr 4档, bars 3档)
#   State 1: 3×3×3×2×3×2 = 324  (rsi_p 3档, rsi_lo 3档, rsi_hi 3档, atr 2档, rr 3档, bars 2档)
#   State 2: 4×4×2×3×2 = 192   (entry_th 4档, exit_th 4档, atr 2档, rr 3档, bars 2档)
#   合计：~900（调整后758）
#
EXTENDED_PARAM_GRIDS = {
    # ── State 0：低波动（通道突破 + 趋势跟踪）──────────────────────────────
    0: {
        'n_entry':           [5, 10, 20, 30],      # 突破回看期 +[5,30]
        'n_exit':            [2,  3,  5,  8],       # 退出回看期 +[2,8]
        'atr_multiplier':    [2.0, 3.0],            # ATR 止损倍数（保持2档）
        'rr_ratio':          [1.5, 2.0, 2.5, 3.0], # 盈亏比 +[2.0,3.0]
        'max_bars_in_trade': [7, 13, 20],           # 最大持仓K线 +[20]
    },
    # ── State 1：中波动（RSI 均值回归）──────────────────────────────────────
    1: {
        'rsi_period':        [3, 5, 7],             # RSI 周期 +[5]
        'rsi_low':           [20, 25, 30],           # 超卖阈值 +[25]
        'rsi_high':          [70, 75, 80],           # 超买阈值 +[75]
        'atr_multiplier':    [2.0, 3.0],            # ATR 止损倍数
        'rr_ratio':          [1.5, 2.0, 2.5],       # 盈亏比 +[2.0]
        'max_bars_in_trade': [7, 13],               # 最大持仓K线
    },
    # ── State 2：高波动（K线幅度反转）────────────────────────────────────────
    2: {
        'entry_threshold':   [-0.006, -0.008, -0.012, -0.016],  # 入场幅度 +[-0.006,-0.016]
        'exit_threshold':    [ 0.006,  0.008,  0.012,  0.016],  # 退出幅度 +[0.006,0.016]
        'atr_multiplier':    [2.0, 3.0],            # ATR 止损倍数
        'rr_ratio':          [1.5, 2.0, 2.5],       # 盈亏比 +[2.0]
        'max_bars_in_trade': [7, 13],               # 最大持仓K线
    },
}

# 统计总组合数（信息用）
def _count_grid(grid: dict) -> int:
    count = 1
    for v in grid.values():
        count *= len(v)
    return count

TOTAL_COMBOS = sum(_count_grid(g) for g in EXTENDED_PARAM_GRIDS.values())


# ─── 扩展版参数优化（替换 vrs_validation 中的原版函数）───────────────────────
def _optimize_worker(args):
    """多进程 Worker：单 state、单参数组合 → 返回 (state, params, sharpe)"""
    state, df_train, initial_capital, params_to_test = args
    df_state_only = df_train.copy()
    df_state_only['state'] = df_state_only['state'].apply(
        lambda x: state if x == state else -1
    )
    full_params = {0: params_to_test, 1: params_to_test, 2: params_to_test}
    equity_log, _, _ = run_backtest(df_state_only, full_params, initial_capital)
    sharpe = -np.inf
    if not equity_log.empty and len(equity_log) > 50:
        metrics = calculate_performance_metrics(equity_log['equity'])
        sharpe = metrics['sharpe_ratio']
    return state, params_to_test, sharpe


def optimize_state_parameters_extended(df_train, initial_capital):
    """使用扩展网格对三种 state 分别优化参数，返回 best_params"""
    all_tasks = []
    for state, grid in EXTENDED_PARAM_GRIDS.items():
        keys, values = zip(*grid.items())
        for combo in itertools.product(*values):
            all_tasks.append((state, df_train, initial_capital, dict(zip(keys, combo))))

    best_params  = {0: None, 1: None, 2: None}
    best_sharpes = {0: -np.inf, 1: -np.inf, 2: -np.inf}

    n_proc = min(cpu_count(), 8)
    with Pool(processes=n_proc) as pool:
        for state, params, sharpe in pool.imap_unordered(_optimize_worker, all_tasks,
                                                          chunksize=4):
            if sharpe > best_sharpes[state]:
                best_sharpes[state] = sharpe
                best_params[state]  = params

    return best_params, best_sharpes


# ─── 带自定义 WFA 窗口的步进分析 ────────────────────────────────────────────
MIN_TRAIN_SHARPE = 0.5  # 训练期 Sharpe 低于此值则该 state 不交易

def run_wfa_extended(symbol: str, train_months: int, test_months: int,
                     verbose: bool = True) -> dict | None:
    """
    对单只标的运行扩展网格的 WFA。

    Returns:
        dict with keys: Symbol, metrics, Num Trades, equity_curve, trades
        or None if no valid result.
    """
    if verbose:
        print(f"\n{'='*70}")
        print(f"[{symbol}] WFA {train_months}月训练/{test_months}月测试  "
              f"（扩展网格 {TOTAL_COMBOS} 种）")
        print(f"{'='*70}")

    try:
        full_df = load_and_classify_states(symbol, DB_PATH, DATA_LOAD_START, BACKTEST_END)
    except ValueError as e:
        print(e)
        return None

    if verbose:
        print(f"   数据: {full_df.index.min().date()} ~ {full_df.index.max().date()} "
              f"({len(full_df)} bars)")

    start_date = pd.to_datetime(DATA_LOAD_START)
    end_date   = pd.to_datetime(BACKTEST_END)
    all_equity_chunks = []
    all_trade_chunks  = []
    current_start     = start_date

    while current_start + relativedelta(months=train_months + test_months) <= end_date:
        train_end  = current_start + relativedelta(months=train_months) - pd.Timedelta(days=1)
        test_start = train_end + pd.Timedelta(days=1)
        test_end   = test_start + relativedelta(months=test_months) - pd.Timedelta(days=1)

        if verbose:
            print(f"\n   窗口: 训练 {current_start.date()}~{train_end.date()} "
                  f"| 测试 {test_start.date()}~{test_end.date()}")

        df_train = full_df.loc[current_start:train_end]
        df_test  = full_df.loc[test_start:test_end]

        if df_train.empty or df_test.empty:
            current_start += relativedelta(months=test_months)
            continue

        # 扩展网格优化
        best_params_table, best_sharpes = optimize_state_parameters_extended(
            df_train, INITIAL_CAPITAL
        )

        # 训练期 Sharpe 过低则关闭该 state
        for state in list(best_params_table.keys()):
            if not best_params_table[state] or best_sharpes[state] < MIN_TRAIN_SHARPE:
                best_params_table[state] = None

        eq, tr = _run_oos(df_test, best_params_table)
        if eq is not None and not eq.empty:
            all_equity_chunks.append(eq)
        if tr is not None and not tr.empty:
            all_trade_chunks.append(tr)

        current_start += relativedelta(months=test_months)

    if not all_equity_chunks:
        print(f"   ⚠️  [{symbol}] 无有效 OOS 结果")
        return None

    final_trades = (pd.concat(all_trade_chunks, ignore_index=True)
                    if all_trade_chunks else pd.DataFrame())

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

    # 年化（基于实际 OOS 区间）
    oos_days = (final_equity.index[-1] - final_equity.index[0]).days
    metrics['annual_return'] = (
        (final_equity['equity'].iloc[-1] / INITIAL_CAPITAL) ** (365.0 / oos_days) - 1
    ) * 100 if oos_days > 0 else 0

    # Profit Factor
    if not final_trades.empty and 'pnl' in final_trades.columns:
        gp = final_trades[final_trades['pnl'] > 0]['pnl'].sum()
        gl = abs(final_trades[final_trades['pnl'] <= 0]['pnl'].sum())
        metrics['profit_factor'] = gp / gl if gl > 0 else float('inf')
        num_trades = len(final_trades[final_trades['type'].str.contains('ENTRY')])
    else:
        metrics['profit_factor'] = 0
        num_trades = 0

    if verbose:
        print_summary(metrics, final_trades, symbol)

    # 保存权益曲线 CSV
    csv_tag = f"{train_months}m{test_months}m"
    csv_path = os.path.join(REPORT_DIR, f'{symbol}_vrs_tune_{csv_tag}.csv')
    final_equity.to_csv(csv_path)
    if verbose:
        print(f"   📊 权益曲线已保存: {csv_path}")

    return {
        'Symbol':      symbol,
        'metrics':     metrics,
        'Num Trades':  num_trades,
        'equity_curve': final_equity,
        'trades':       final_trades,
    }


def _run_oos(df_test, best_params_table):
    """在 OOS 窗口上运行回测，返回 (equity_df, trades_df)"""
    if df_test.empty:
        return None, None
    equity_log, trade_log, _ = run_backtest(df_test, best_params_table,
                                             INITIAL_CAPITAL, show_progress=False)
    return equity_log, trade_log


# ─── 组合分析 ────────────────────────────────────────────────────────────────
def build_portfolio(results: list, window_tag: str) -> dict:
    """
    将多只标的的权益曲线等权合并，计算组合指标。

    Args:
        results: list of dicts from run_wfa_extended
        window_tag: 窗口标签（用于文件名）
    Returns:
        dict with portfolio metrics
    """
    curves = []
    for r in results:
        if r and r['equity_curve'] is not None and not r['equity_curve'].empty:
            c = r['equity_curve']['equity']
            curves.append(c / c.iloc[0])  # 归一化为起始=1

    if len(curves) < 2:
        print("   ⚠️  有效标的不足 2 只，无法构建组合")
        return {}

    combined_norm = pd.concat(curves, axis=1).ffill().mean(axis=1)
    combined = combined_norm * INITIAL_CAPITAL

    metrics = calculate_performance_metrics(combined)
    oos_days = (combined.index[-1] - combined.index[0]).days
    metrics['annual_return'] = (
        (combined.iloc[-1] / INITIAL_CAPITAL) ** (365.0 / oos_days) - 1
    ) * 100 if oos_days > 0 else 0

    # 保存组合权益曲线
    port_df = pd.DataFrame({'equity': combined})
    port_path = os.path.join(REPORT_DIR, f'tune_portfolio_{window_tag}.csv')
    port_df.to_csv(port_path)

    return metrics


# ─── 单窗口完整流程 ──────────────────────────────────────────────────────────
def run_window_config(config_key: str) -> tuple[list, dict]:
    """对一种 WFA 窗口配置，跑全部 6 只标的，返回 (results_list, portfolio_metrics)"""
    cfg = WFA_CONFIGS[config_key]
    train, test = cfg['train'], cfg['test']
    print(f"\n{'#'*70}")
    print(f"# WFA 配置: {cfg['label']}")
    print(f"{'#'*70}")

    results = []
    for sym in PASS_SYMBOLS:
        r = run_wfa_extended(sym, train, test, verbose=True)
        results.append(r)

    # 汇总表
    rows = []
    for r in results:
        if r is None:
            continue
        m = r['metrics']
        rows.append({
            'Symbol':          r['Symbol'],
            'Total Return %':  round(m['total_return_pct'], 2),
            'Annual Return %': round(m.get('annual_return', 0), 2),
            'Sharpe':          round(m['sharpe_ratio'], 2),
            'MDD %':           round(m['max_drawdown_pct'], 2),
            'PF':              round(m.get('profit_factor', 0), 2),
            'Trades':          r['Num Trades'],
            'Window':          config_key,
        })

    df_result = pd.DataFrame(rows).sort_values('Sharpe', ascending=False)
    result_path = os.path.join(REPORT_DIR, f'tune_results_{config_key}.csv')
    df_result.to_csv(result_path, index=False)

    print(f"\n{'─'*70}")
    print(f"[{cfg['label']}] 汇总：")
    print(df_result.to_string(index=False))
    print(f"→ 已保存: {result_path}")

    # 组合
    valid_results = [r for r in results if r is not None]
    port_metrics = build_portfolio(valid_results, config_key)

    if port_metrics:
        print(f"\n[{cfg['label']}] 6只等权组合：")
        print(f"   总收益={port_metrics['total_return_pct']:.2f}%  "
              f"年化={port_metrics.get('annual_return',0):.2f}%  "
              f"Sharpe={port_metrics['sharpe_ratio']:.2f}  "
              f"MDD={port_metrics['max_drawdown_pct']:.2f}%")

    return results, port_metrics


# ─── 移植决策 ────────────────────────────────────────────────────────────────
DECISION_SHARPE_THRESHOLD = 1.0
DECISION_MDD_THRESHOLD    = -8.0  # MDD 必须 > -8%（即回撤不超过8%）

def make_decision(window_results: dict) -> str:
    """
    基于三种 WFA 窗口的组合指标，给出移植建议。

    Args:
        window_results: {config_key: port_metrics}
    Returns:
        决策文本
    """
    lines = ["=" * 70,
             "VRS 策略移植决策报告",
             f"生成时间: {pd.Timestamp.now().strftime('%Y-%m-%d %H:%M')}",
             "=" * 70, ""]

    lines.append(f"决策阈值: 组合 Sharpe ≥ {DECISION_SHARPE_THRESHOLD}  且  MDD > {DECISION_MDD_THRESHOLD}%\n")
    lines.append("各窗口配置下 6 只等权组合结果：")
    lines.append(f"{'配置':<20} {'年化':<10} {'Sharpe':<10} {'MDD':<10} {'通过?'}")
    lines.append("─" * 60)

    passed_configs = []
    for ck, pm in window_results.items():
        if not pm:
            lines.append(f"{WFA_CONFIGS[ck]['label']:<20} 无有效结果")
            continue
        ok = (pm['sharpe_ratio'] >= DECISION_SHARPE_THRESHOLD
              and pm['max_drawdown_pct'] > DECISION_MDD_THRESHOLD)
        tag = "✅ 通过" if ok else "❌ 未通过"
        lines.append(f"{WFA_CONFIGS[ck]['label']:<20} "
                     f"{pm.get('annual_return',0):>6.2f}%   "
                     f"{pm['sharpe_ratio']:>6.2f}   "
                     f"{pm['max_drawdown_pct']:>7.2f}%   {tag}")
        if ok:
            passed_configs.append(ck)

    lines.append("")
    if len(passed_configs) >= 2:
        lines.append("🟢 决策：【建议移植】")
        lines.append(f"   {len(passed_configs)}/3 种 WFA 配置均满足阈值，策略表现稳健。")
        lines.append("   下一步：")
        lines.append("   1. 在 strategies/ 目录创建 VolatilityRegimeSwitching 策略类")
        lines.append("   2. 继承 BaseStrategy，实现 state 分类 + 三种子策略逻辑")
        lines.append("   3. 配置 PASS_SYMBOLS 作为初始股票池")
        lines.append("   4. Paper Trading 验证（第41-42天）")
    elif len(passed_configs) == 1:
        lines.append("🟡 决策：【谨慎移植 / 继续研究】")
        lines.append(f"   仅 {passed_configs[0]} 配置满足阈值，策略稳健性存疑。")
        lines.append("   建议：延长数据范围后重测，或降低移植标的数量（保留 Sharpe>1.0 的标的）。")
    else:
        lines.append("🔴 决策：【暂不移植】")
        lines.append("   所有 WFA 窗口配置均未达到阈值。")
        lines.append("   建议：检查策略逻辑或等待更多数据积累（2026-09 重新筛选）。")

    lines.append("")
    lines.append("─" * 70)
    lines.append("各标的 Sharpe（最优窗口 24m6m）：")
    try:
        df24 = pd.read_csv(os.path.join(REPORT_DIR, 'tune_results_24m6m.csv'))
        for _, row in df24.iterrows():
            tag = "✅" if row['Sharpe'] >= 0.8 else "⚠️ "
            lines.append(f"   {row['Symbol']:6s}  Sharpe={row['Sharpe']:5.2f}  "
                         f"MDD={row['MDD %']:7.2f}%  "
                         f"年化={row['Annual Return %']:6.2f}%  {tag}")
    except FileNotFoundError:
        pass

    return "\n".join(lines)


# ─── WFA 窗口对比（单标的，3种配置）────────────────────────────────────────
def run_compare_mode(symbol: str = COMPARE_SYMBOL):
    """用单一标的对比三种 WFA 窗口，分析 OOS 稳健性。"""
    print(f"\n{'#'*70}")
    print(f"# WFA 窗口对比模式  标的: {symbol}")
    print(f"{'#'*70}")

    compare_rows = []
    for ck, cfg in WFA_CONFIGS.items():
        r = run_wfa_extended(symbol, cfg['train'], cfg['test'], verbose=True)
        if r is None:
            compare_rows.append({'Symbol': symbol, 'Window': ck, 'Label': cfg['label'],
                                  'Total Return %': None, 'Annual Return %': None,
                                  'Sharpe': None, 'MDD %': None, 'Trades': 0})
            continue
        m = r['metrics']
        compare_rows.append({
            'Symbol':          symbol,
            'Window':          ck,
            'Label':           cfg['label'],
            'Total Return %':  round(m['total_return_pct'], 2),
            'Annual Return %': round(m.get('annual_return', 0), 2),
            'Sharpe':          round(m['sharpe_ratio'], 2),
            'MDD %':           round(m['max_drawdown_pct'], 2),
            'Trades':          r['Num Trades'],
        })

    df_compare = pd.DataFrame(compare_rows)
    cmp_path = os.path.join(REPORT_DIR, f'tune_compare_{symbol}.csv')
    df_compare.to_csv(cmp_path, index=False)

    print(f"\n{'='*70}")
    print(f"[WFA窗口对比] {symbol}  三种窗口 OOS 结果：")
    print(df_compare[['Window','Annual Return %','Sharpe','MDD %','Trades']].to_string(index=False))
    print(f"→ 已保存: {cmp_path}")

    # 最优窗口建议
    valid = df_compare.dropna(subset=['Sharpe'])
    if not valid.empty:
        best = valid.loc[valid['Sharpe'].idxmax()]
        print(f"\n最优窗口：{best['Window']}  "
              f"Sharpe={best['Sharpe']:.2f}  MDD={best['MDD %']:.2f}%")

    return df_compare


# ─── 主程序 ──────────────────────────────────────────────────────────────────
def _print_header():
    print("=" * 70)
    print("  VRS 策略参数打磨（第40天）")
    print(f"  6 只标的: {PASS_SYMBOLS}")
    print(f"  扩展网格: {TOTAL_COMBOS} 种组合（原版 128 种，扩展 {TOTAL_COMBOS/128:.1f}x）")
    print(f"  数据区间: {DATA_LOAD_START} ~ {BACKTEST_END}")
    print("=" * 70)
    print("\n参数网格详情：")
    for state, grid in EXTENDED_PARAM_GRIDS.items():
        n = _count_grid(grid)
        sizes = ' × '.join(str(len(v)) for v in grid.values())
        print(f"  State {state}: {sizes} = {n} 种")
    print(f"  合计：{TOTAL_COMBOS} 种\n")


def main():
    parser = argparse.ArgumentParser(description='VRS 策略参数打磨（第40天）')
    parser.add_argument('--mode', choices=['main', 'compare', 'all'],
                        default='main',
                        help='运行模式: main=6只标的+24/6窗口; compare=NVDA三窗口对比; all=两者都跑')
    args = parser.parse_args()

    _print_header()
    print(f"运行模式: {args.mode}\n")

    all_window_portfolio = {}

    # ── compare 模式：单标的三窗口对比 ────────────────────────────────────────
    if args.mode in ('compare', 'all'):
        print("\n【第1步：WFA窗口对比（NVDA × 3种配置）】")
        run_compare_mode(COMPARE_SYMBOL)

    # ── main 模式：扩展网格 + 24/6 跑6只，做组合分析 ─────────────────────────
    if args.mode in ('main', 'all'):
        print("\n【第2步：6只标的扩展网格 WFA（24月/6月窗口）】")
        results, port_metrics = run_window_config('24m6m')
        all_window_portfolio['24m6m'] = port_metrics

        # ── 移植决策 ─────────────────────────────────────────────────────────
        decision_text = make_decision(all_window_portfolio)
        print(f"\n{decision_text}")

        decision_path = os.path.join(REPORT_DIR, 'tune_decision.txt')
        with open(decision_path, 'w', encoding='utf-8') as f:
            f.write(decision_text)
        print(f"\n📁 移植决策已保存: {decision_path}")

    # ── all 模式额外：三窗口组合汇总表（需要先各跑18/3和36/6）──────────────
    if args.mode == 'all':
        print("\n【第3步：18/3 和 36/6 跑全部6只（组合层面窗口对比）】")
        for ck in ('18m3m', '36m6m'):
            _, pm = run_window_config(ck)
            all_window_portfolio[ck] = pm

        summary_rows = []
        for ck, pm in all_window_portfolio.items():
            if not pm:
                continue
            summary_rows.append({
                'Window':             ck,
                'Label':              WFA_CONFIGS[ck]['label'],
                'Portfolio Annual %': round(pm.get('annual_return', 0), 2),
                'Portfolio Sharpe':   round(pm['sharpe_ratio'], 2),
                'Portfolio MDD %':    round(pm['max_drawdown_pct'], 2),
            })
        df_summary = pd.DataFrame(summary_rows)
        summary_path = os.path.join(REPORT_DIR, 'tune_summary.csv')
        df_summary.to_csv(summary_path, index=False)
        print(f"\n{'='*70}")
        print("三窗口配置 — 6只等权组合对比：")
        print(df_summary.to_string(index=False))
        print(f"→ 已保存: {summary_path}")

        # 更新决策（包含全三种窗口）
        decision_text = make_decision(all_window_portfolio)
        decision_path = os.path.join(REPORT_DIR, 'tune_decision.txt')
        with open(decision_path, 'w', encoding='utf-8') as f:
            f.write(decision_text)
        print(f"\n{decision_text}")

    print(f"\n✅ 第40天参数打磨完成！所有结果在 research/vrs_reports/")


if __name__ == '__main__':
    main()
