"""
run_vrs_validation.py — VRS 策略大池筛选脚本
================================================================================
用途：
  1. 对数据库中所有候选股票运行 VRS WFA 验证
  2. 输出通过筛选的标的列表（Sharpe ≥ 0.8，MDD > -15%）
  3. 将结果写入 research/vrs_reports/screening_results.csv
  4. 建议每 6 个月重新运行一次（与 WFA 测试窗口对齐）

候选池规则：
  - 需要至少 ~5000 根 1H K 线（约 3 年数据），确保有足够 WFA 窗口
  - 排除指数/ETF/杠杆产品（VIX, SPX, QQQ, TNA, TQQQ 等）
  - 排除数据不足 3 年的新股（CRCL, CRWV, FIG, JD, RDDT 等）
  - BITX/ETHA/IBIT 为加密/主题 ETF，暂时排除

筛选阈值（可调整）：
  PASS_SHARPE    = 0.8    # Sharpe ≥ 0.8
  PASS_MDD       = -15.0  # MDD > -15%
  PASS_TRADES    = 20     # 至少 20 笔交易（避免"侥幸"通过）

运行方式：
  conda activate quant_trading
  cd d:/Python_Projects/cc_quant_horse
  python research/run_vrs_validation.py

定期筛选建议：每年 7月1日 和 1月1日 重新运行，更新 ACTIVE_SYMBOLS 列表。
"""

import sys, os, json
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.makedirs('research/vrs_reports', exist_ok=True)

import pandas as pd
from datetime import datetime
import research.vrs_validation as vrs

# ─── 筛选阈值 ───────────────────────────────────────────────
PASS_SHARPE = 0.8
PASS_MDD    = -15.0
PASS_TRADES = 20

# ─── 候选池（含足够 WFA 历史数据的股票，已排除指数/ETF/杠杆）───
# 共 31 只：数据从 2019-2021 年开始，均有 3 年+ 1H 数据
CANDIDATE_POOL = [
    # AI / 半导体
    'NVDA', 'AMD', 'AVGO', 'TSM', 'INTC', 'MU',
    # 大型科技
    'MSFT', 'AAPL', 'GOOG', 'META', 'AMZN', 'ORCL',
    # 高成长 / SaaS
    'PLTR', 'NET', 'NOW', 'SNOW', 'DDOG', 'ZS',
    # 电商 / 消费
    'BABA', 'JD', 'COST', 'WMT', 'LULU',
    # 金融 / 工业 / 其他
    'MSTR', 'SMCI', 'BA', 'FTNT', 'COIN', 'HOOD',
    'UPST', 'VST',
]

# ─── 已测试结果缓存（2026-03-20 第一次全池筛选）─────────────────
# 如需强制重测所有标的，设 CACHED_RESULTS = {}
# 下次重测时间：2026-09（每6个月与 WFA 测试窗口对齐）
CACHED_RESULTS = {
    # ── 通过 (Sharpe≥0.8, MDD>-15%, 交易≥20) ──
    'NVDA': {'total_return_pct': 59.48, 'annual_return': 16.88, 'sharpe_ratio': 1.35,
             'max_drawdown_pct': -10.25, 'num_trades': 288},  # ✅
    'BA':   {'total_return_pct': 27.09, 'annual_return':  8.34, 'sharpe_ratio': 1.16,
             'max_drawdown_pct':  -5.60, 'num_trades':  79},  # ✅
    'MU':   {'total_return_pct': 36.15, 'annual_return': 16.73, 'sharpe_ratio': 1.03,
             'max_drawdown_pct': -12.16, 'num_trades': 130},  # ✅
    'MSFT': {'total_return_pct': 11.67, 'annual_return':  3.76, 'sharpe_ratio': 0.95,
             'max_drawdown_pct':  -5.02, 'num_trades':  27},  # ✅（交易偏少，观察）
    'PLTR': {'total_return_pct': 40.12, 'annual_return': 11.93, 'sharpe_ratio': 0.95,
             'max_drawdown_pct':  -9.69, 'num_trades': 227},  # ✅
    'BABA': {'total_return_pct': 24.20, 'annual_return':  7.51, 'sharpe_ratio': 0.89,
             'max_drawdown_pct':  -3.98, 'num_trades':  50},  # ✅
    # ── 未通过 ──
    'AMZN': {'total_return_pct': 17.99, 'annual_return':  5.69, 'sharpe_ratio': 0.69,
             'max_drawdown_pct':  -5.98, 'num_trades':  98},
    'HOOD': {'total_return_pct': 23.12, 'annual_return':  7.20, 'sharpe_ratio': 0.66,
             'max_drawdown_pct': -15.69, 'num_trades': 214},
    'META': {'total_return_pct': 18.40, 'annual_return':  5.81, 'sharpe_ratio': 0.66,
             'max_drawdown_pct':  -8.37, 'num_trades': 153},
    'INTC': {'total_return_pct': 16.32, 'annual_return':  5.18, 'sharpe_ratio': 0.50,
             'max_drawdown_pct':  -9.40, 'num_trades':  79},
    'SMCI': {'total_return_pct': 15.66, 'annual_return':  4.98, 'sharpe_ratio': 0.41,
             'max_drawdown_pct': -25.78, 'num_trades': 199},
    'COIN': {'total_return_pct': 12.57, 'annual_return':  4.04, 'sharpe_ratio': 0.39,
             'max_drawdown_pct': -15.45, 'num_trades': 220},
    'TSLA': {'total_return_pct': 14.48, 'annual_return':  4.62, 'sharpe_ratio': 0.38,
             'max_drawdown_pct': -18.92, 'num_trades': 213},
    'JD':   {'total_return_pct':  1.16, 'annual_return':  2.34, 'sharpe_ratio': 0.34,
             'max_drawdown_pct':  -3.29, 'num_trades':  18},
    'NOW':  {'total_return_pct':  8.78, 'annual_return':  2.85, 'sharpe_ratio': 0.33,
             'max_drawdown_pct':  -8.90, 'num_trades': 107},
    'NET':  {'total_return_pct': 10.03, 'annual_return':  3.25, 'sharpe_ratio': 0.33,
             'max_drawdown_pct': -11.57, 'num_trades':  91},
    'AMD':  {'total_return_pct':  4.20, 'annual_return':  1.38, 'sharpe_ratio': 0.31,
             'max_drawdown_pct':  -5.86, 'num_trades':  68},
    'MSTR': {'total_return_pct':  9.65, 'annual_return':  3.13, 'sharpe_ratio': 0.29,
             'max_drawdown_pct': -18.23, 'num_trades': 233},
    'AVGO': {'total_return_pct':  5.26, 'annual_return':  1.73, 'sharpe_ratio': 0.22,
             'max_drawdown_pct': -13.28, 'num_trades': 114},
    'ORCL': {'total_return_pct':  2.06, 'annual_return':  0.68, 'sharpe_ratio': 0.11,
             'max_drawdown_pct': -12.91, 'num_trades':  38},
    'GOOG': {'total_return_pct':  0.76, 'annual_return':  0.25, 'sharpe_ratio': 0.07,
             'max_drawdown_pct': -10.89, 'num_trades':  52},
    'FTNT': {'total_return_pct': -0.12, 'annual_return': -0.04, 'sharpe_ratio': 0.04,
             'max_drawdown_pct': -10.90, 'num_trades':  42},
    'LULU': {'total_return_pct': -1.68, 'annual_return': -0.56, 'sharpe_ratio': 0.04,
             'max_drawdown_pct': -20.93, 'num_trades':  96},
    'UPST': {'total_return_pct': -1.04, 'annual_return': -0.35, 'sharpe_ratio': 0.02,
             'max_drawdown_pct': -15.83, 'num_trades':  91},
    'TSM':  {'total_return_pct': -0.97, 'annual_return': -0.33, 'sharpe_ratio': -0.03,
             'max_drawdown_pct': -12.21, 'num_trades':  67},
    'SNOW': {'total_return_pct': -20.27, 'annual_return': -7.29, 'sharpe_ratio': -0.26,
             'max_drawdown_pct': -34.09, 'num_trades': 167},
    'COST': {'total_return_pct': -3.20, 'annual_return': -1.08, 'sharpe_ratio': -0.29,
             'max_drawdown_pct':  -4.21, 'num_trades':  26},
    'AAPL': {'total_return_pct': -10.50, 'annual_return': -3.64, 'sharpe_ratio': -0.45,
             'max_drawdown_pct': -11.53, 'num_trades':  51},
    'ZS':   {'total_return_pct': -10.11, 'annual_return': -5.21, 'sharpe_ratio': -0.54,
             'max_drawdown_pct': -13.59, 'num_trades': 103},
    'VST':  {'total_return_pct': -19.26, 'annual_return': -6.90, 'sharpe_ratio': -0.65,
             'max_drawdown_pct': -21.68, 'num_trades': 152},
    'WMT':  {'total_return_pct': -7.07,  'annual_return': -2.42, 'sharpe_ratio': -1.10,
             'max_drawdown_pct':  -8.77, 'num_trades':  10},
    'DDOG': {'total_return_pct': -27.30, 'annual_return': -14.77, 'sharpe_ratio': -1.59,
             'max_drawdown_pct': -28.46, 'num_trades':  81},
}


def passes_filter(m: dict, num_trades: int) -> bool:
    return (m['sharpe_ratio'] >= PASS_SHARPE
            and m['max_drawdown_pct'] > PASS_MDD
            and num_trades >= PASS_TRADES)


if __name__ == '__main__':
    print(f"\n{'='*70}")
    print(f"VRS 策略筛选池  —  运行时间: {datetime.now().strftime('%Y-%m-%d %H:%M')}")
    print(f"阈值: Sharpe≥{PASS_SHARPE}  MDD>{PASS_MDD}%  交易≥{PASS_TRADES}笔")
    print(f"候选标的: {len(CANDIDATE_POOL)} 只")
    print(f"{'='*70}\n")

    all_rows   = []
    passed     = []
    failed     = []
    skip_count = 0

    for sym in CANDIDATE_POOL:
        # ── 直接用缓存结果（已测过）──
        if sym in CACHED_RESULTS:
            m = CACHED_RESULTS[sym]
            nt = m.pop('num_trades')
            ok = passes_filter(m, nt)
            tag = '✅ PASS' if ok else '❌ FAIL'
            print(f"  {sym:6s} [缓存] {tag}  总收益={m['total_return_pct']:+7.2f}%  "
                  f"夏普={m['sharpe_ratio']:5.2f}  MDD={m['max_drawdown_pct']:6.2f}%  "
                  f"交易={nt}", flush=True)
            m['num_trades'] = nt
            row = {'Symbol': sym, 'Cached': True,
                   'Total Return %': m['total_return_pct'],
                   'Annual Return %': m['annual_return'],
                   'Sharpe': m['sharpe_ratio'],
                   'MDD %': m['max_drawdown_pct'],
                   'Trades': nt,
                   'Pass': ok}
            all_rows.append(row)
            (passed if ok else failed).append(sym)
            continue

        # ── 新标的：运行 WFA ──
        print(f"\n  {sym:6s} [运行WFA]", flush=True)
        res = vrs.run_walk_forward_for_symbol(sym)
        if res is None:
            print(f"  {sym:6s} ❌ 无结果（数据不足或全部OOS为空）", flush=True)
            all_rows.append({'Symbol': sym, 'Cached': False, 'Total Return %': None,
                             'Annual Return %': None, 'Sharpe': None,
                             'MDD %': None, 'Trades': 0, 'Pass': False})
            failed.append(sym)
            continue

        m  = res['metrics']
        nt = res['Num Trades']
        ok = passes_filter(m, nt)
        tag = '✅ PASS' if ok else '❌ FAIL'
        print(f"  {sym:6s} {tag}  总收益={m['total_return_pct']:+7.2f}%  "
              f"夏普={m['sharpe_ratio']:5.2f}  MDD={m['max_drawdown_pct']:6.2f}%  "
              f"交易={nt}", flush=True)
        all_rows.append({'Symbol': sym, 'Cached': False,
                         'Total Return %': round(m['total_return_pct'], 2),
                         'Annual Return %': round(m['annual_return'], 2),
                         'Sharpe': round(m['sharpe_ratio'], 2),
                         'MDD %': round(m['max_drawdown_pct'], 2),
                         'Trades': nt,
                         'Pass': ok})
        (passed if ok else failed).append(sym)

    # ── 汇总 ──
    df = pd.DataFrame(all_rows)
    df_sorted = df.sort_values('Sharpe', ascending=False).reset_index(drop=True)

    print(f"\n{'='*70}")
    print(f"筛选结果汇总（按 Sharpe 降序）")
    print(f"{'='*70}")
    print(df_sorted[['Symbol','Total Return %','Annual Return %','Sharpe','MDD %','Trades','Pass']].to_string(index=False))

    print(f"\n{'='*70}")
    print(f"✅ 通过 ({len(passed)}只): {passed}")
    print(f"❌ 未通过 ({len(failed)}只): {failed}")
    print(f"{'='*70}")

    # 保存
    out_path = 'research/vrs_reports/screening_results.csv'
    df_sorted.to_csv(out_path, index=False)
    print(f"\n📁 完整结果已保存: {out_path}")
    print(f"   建议下次重测时间: 6个月后（{datetime.now().strftime('%Y')}年"
          f"{(int(datetime.now().strftime('%m'))+6-1)%12+1}月）")
