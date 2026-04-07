"""
run_vwap_optimize.py — VWAP MES 降风险优化（第19-20天）

目标：MDD 13.63% → <8%，保留年化收益
方法：对比 4 种过滤组合方案

  方案 A：基准（无过滤）
  方案 B：时段过滤（仅 10:00-14:00 ET 开仓）
  方案 C：VIX 过滤（前日 VIX > 25 时不开仓）
  方案 D：组合过滤（时段 + VIX，推荐方案）

用法：
    conda activate quant_trading
    cd d:/Python_Projects/cc_quant_horse
    python run_vwap_optimize.py
    python run_vwap_optimize.py --start 2025-02-03 --end 2026-03-01
    python run_vwap_optimize.py --vix-threshold 30   # 测试更严格的 VIX 阈值
"""
from __future__ import annotations

import argparse
import logging
import sqlite3
import sys
from pathlib import Path
from queue import Queue
from typing import Optional

import yaml

logging.basicConfig(
    level=logging.WARNING,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%H:%M:%S",
    handlers=[logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger("vwap_optimize")
logger.setLevel(logging.INFO)


# =============================================================================
# VIX 数据加载
# =============================================================================

def _calc_adx(highs: list, lows: list, closes: list, period: int = 14) -> list:
    """
    计算 ADX 序列（纯 Python，无 pandas-ta/ta-lib 依赖）。
    返回与输入等长的 ADX list，前 2*period 个值为 None。
    """
    n = len(closes)
    if n < 2:
        return [None] * n

    tr_list, plus_dm, minus_dm = [], [], []
    for i in range(1, n):
        h, l, pc = highs[i], lows[i], closes[i - 1]
        tr = max(h - l, abs(h - pc), abs(l - pc))
        tr_list.append(tr)
        up   = highs[i] - highs[i - 1]
        down = lows[i - 1] - lows[i]
        plus_dm.append(up   if up > down and up > 0   else 0.0)
        minus_dm.append(down if down > up and down > 0 else 0.0)

    def wilder_smooth(data: list, period: int) -> list:
        result = [None] * period
        s = sum(data[:period])
        result.append(s)
        for v in data[period:]:
            s = s - s / period + v
            result.append(s)
        return result

    atr   = wilder_smooth(tr_list,   period)
    pdi14 = wilder_smooth(plus_dm,   period)
    mdi14 = wilder_smooth(minus_dm,  period)

    dx_list = []
    for a, p, m in zip(atr, pdi14, mdi14):
        if a is None or a == 0:
            dx_list.append(None)
        else:
            pdi = 100 * p / a
            mdi = 100 * m / a
            s   = pdi + mdi
            dx_list.append(100 * abs(pdi - mdi) / s if s > 0 else 0.0)

    # ADX = Wilder smooth of DX
    valid_dx = [v for v in dx_list if v is not None]
    if len(valid_dx) < period:
        return [None] * (n)

    adx_smooth = wilder_smooth(valid_dx, period)
    # 对齐到原始长度（前面补 None）
    prefix = n - len(adx_smooth)
    return [None] * prefix + adx_smooth


def load_adx_prev_day(db_path: str, table: str, start: str, end: str,
                      period: int = 14) -> dict[str, float]:
    """
    从期货日线表加载 OHLC，计算 ADX(period)，
    返回 {当天date_str: 前日ADX} 的 dict，供策略在 on_session_start 查询。
    """
    conn = sqlite3.connect(db_path)
    cur  = conn.cursor()
    cur.execute(
        f"SELECT date, high, low, close FROM \"{table}\" "
        "WHERE date >= ? AND date <= ? ORDER BY date ASC",
        (start, end),
    )
    rows = cur.fetchall()
    conn.close()

    if len(rows) < period * 2 + 2:
        logger.warning("ADX 数据不足（%d 行），ADX 过滤将不生效", len(rows))
        return {}

    dates  = [r[0][:10] for r in rows]
    highs  = [float(r[1]) for r in rows]
    lows   = [float(r[2]) for r in rows]
    closes = [float(r[3]) for r in rows]

    adx_series = _calc_adx(highs, lows, closes, period)

    # 构建 {当天: 前日ADX}
    result: dict[str, float] = {}
    for i in range(1, len(dates)):
        prev_adx = adx_series[i - 1]
        if prev_adx is not None:
            result[dates[i]] = prev_adx

    logger.info("ADX(%d) 前日映射加载完成：%d 条（%s ~ %s）",
                period, len(result), dates[0], dates[-1])
    return result


def load_vix_prev_day_closes(db_path: str, start: str, end: str) -> dict[str, float]:
    """
    从 stocks_data.db 加载 VIX 日线收盘价，
    返回 {交易日date_str: 前一个交易日VIX收盘价} 的 dict。
    用于在 on_session_start(date_str) 时直接查询。
    """
    conn = sqlite3.connect(db_path)
    cur = conn.cursor()
    cur.execute(
        "SELECT date, close FROM VIX_1_day "
        "WHERE date >= ? AND date <= ? ORDER BY date ASC",
        (start, end),
    )
    rows = cur.fetchall()
    conn.close()

    if not rows:
        logger.warning("VIX 日线数据为空（%s ~ %s），VIX 过滤将不生效", start, end)
        return {}

    # rows: [(date_str, close), ...]
    # 构建：当天 → 前日收盘
    prev_day_map: dict[str, float] = {}
    for i in range(1, len(rows)):
        today_date_str = rows[i][0][:10]    # "YYYY-MM-DD HH:MM:SS" → "YYYY-MM-DD"
        prev_close     = float(rows[i - 1][1])
        prev_day_map[today_date_str] = prev_close

    logger.info("VIX 前日收盘价映射加载完成：%d 条（%s ~ %s）",
                len(prev_day_map), rows[0][0][:10], rows[-1][0][:10])
    return prev_day_map


# =============================================================================
# 辅助：加载并合并配置
# =============================================================================

def load_yaml(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f)


def flatten_config(cfg: dict) -> dict:
    flat: dict = {}
    for key, value in cfg.items():
        if isinstance(value, dict):
            flat.update(value)
        else:
            flat[key] = value
    return flat


def build_system_config(settings_path: str, risk_path: str) -> dict:
    settings = load_yaml(settings_path)
    risk_cfg  = load_yaml(risk_path)
    merged = dict(settings)
    merged["risk"]           = risk_cfg.get("risk", {})
    merged["contract_specs"] = risk_cfg.get("contract_specs", {})
    return merged


# =============================================================================
# 单次回测运行
# =============================================================================

def run_vwap_backtest(
    strat_params: dict,
    config: dict,
    start: str,
    end: Optional[str],
    symbol: str = "MES",
) -> Optional[object]:
    """
    运行 VWAP MES 回测，返回 BasicPortfolio（含权益曲线）。
    失败返回 None。
    """
    from data.historical_handler import HistoricalDataHandler
    from execution.simulated_execution import SimulatedExecutionHandler
    from risk.risk_manager import BasicRiskManager
    from portfolio.portfolio import BasicPortfolio
    from backtest.engine import BacktestEngine
    from strategies.vwap_revert import VWAPRevertStrategy

    queue = Queue()

    data_handler = HistoricalDataHandler(
        symbols     = [symbol],
        timeframe   = "1min",
        event_queue = queue,
        config      = config,
        start       = start,
        end         = end,
        is_futures  = True,
    )
    if data_handler.total_bars == 0:
        logger.error("没有 %s 1min 数据，请先下载", symbol)
        return None

    execution = SimulatedExecutionHandler(
        event_queue    = queue,
        config         = config,
        initial_equity = config["account"]["initial_equity"],
    )
    execution.connect()

    risk_mgr = BasicRiskManager(
        event_queue       = queue,
        config            = config,
        execution_handler = execution,
    )
    portfolio = BasicPortfolio(
        initial_equity    = config["account"]["initial_equity"],
        config            = config,
        risk_manager      = risk_mgr,
        execution_handler = execution,
    )
    strategy = VWAPRevertStrategy(
        symbols     = [symbol],
        event_queue = queue,
        params      = strat_params,
    )
    engine = BacktestEngine(
        data_handler      = data_handler,
        strategies        = [strategy],
        risk_manager      = risk_mgr,
        execution_handler = execution,
        portfolio         = portfolio,
        show_progress     = False,
        allow_overnight   = False,
    )
    engine.run()
    return portfolio


# =============================================================================
# 绩效计算
# =============================================================================

def calc_metrics(portfolio) -> dict:
    """从 portfolio 对象提取关键绩效指标"""
    curve = portfolio.get_equity_curve()
    if not curve:
        return {}

    stats     = portfolio.get_performance_stats()
    total_ret = stats.get("total_return", 0.0)
    mdd       = stats.get("max_drawdown", 0.0)
    n_trades  = stats.get("total_trades", 0)
    wr        = stats.get("win_rate", 0.0)
    pf        = stats.get("profit_factor", 0.0)

    # 粗略年化（按实际天数估算）
    ts_list = [ep.timestamp for ep in curve]
    t0, t1  = ts_list[0], ts_list[-1]
    days    = (t1.date() - t0.date()).days if hasattr(t0, "date") else (t1 - t0).days
    years   = max(days / 365.0, 1 / 365.0)
    ann_ret = (1 + total_ret) ** (1 / years) - 1

    return {
        "total_ret": total_ret,
        "ann_ret":   ann_ret,
        "mdd":       mdd,
        "n_trades":  n_trades,
        "wr":        wr,
        "pf":        pf,
    }


# =============================================================================
# 主函数
# =============================================================================

def main() -> None:
    parser = argparse.ArgumentParser(description="VWAP MES 降风险优化对比")
    parser.add_argument("--start",         default="2025-02-03", help="回测起始日期")
    parser.add_argument("--end",           default=None,          help="回测结束日期（默认最新）")
    parser.add_argument("--symbol",        default="MES",         help="期货标的（默认 MES）")
    parser.add_argument("--vix-threshold", type=float, default=25.0,
                        help="VIX 过滤阈值（默认 25.0）")
    parser.add_argument("--adx-threshold", type=float, default=25.0,
                        help="ADX 过滤阈值（默认 25.0，前日日线 ADX > 此值时跳过当日）")
    parser.add_argument("--entry-window",  default="10:00",
                        help="开仓时段起始（默认 10:00 ET）")
    parser.add_argument("--settings",      default="config/settings.yaml")
    parser.add_argument("--risk-config",   default="config/risk.yaml")
    parser.add_argument("--strat-config",  default="config/strategies/vwap_revert.yaml",
                        help="基准策略配置（默认 vwap_revert.yaml）")
    args = parser.parse_args()

    # ---- 加载配置 ----
    config       = build_system_config(args.settings, args.risk_config)
    base_params  = flatten_config(load_yaml(args.strat_config))

    # ---- 加载 VIX 数据（用于方案 C/D/E）----
    stocks_db = config.get("data", {}).get("stocks_db_path", "data/db/stocks_data.db")
    vix_start = "2013-01-01"
    vix_end   = args.end or "2030-01-01"
    vix_prev_closes = load_vix_prev_day_closes(stocks_db, vix_start, vix_end)

    # ---- 加载 ADX 数据（用于方案 E）----
    futures_db = config.get("data", {}).get("futures_db_path", "data/db/futures_data.db")
    adx_table  = f"{args.symbol}_continuous_1_day"
    adx_start  = "2023-01-01"  # 日线数据从更早开始，保证 ADX 预热（需14+14天）
    adx_prev_values = load_adx_prev_day(futures_db, adx_table, adx_start, vix_end)

    # ---- 定义 5 种方案（B/D 因时段过滤已验证无效，保留供参考）----
    variants = [
        {
            "label":  "A: 基准（无过滤）",
            "params": {
                **base_params,
                "entry_window_start":   "09:30",
                "vix_filter_threshold": None,
                "vix_daily_closes":     {},
                "adx_filter_threshold": None,
                "adx_daily_values":     {},
            },
        },
        {
            "label":  f"C: VIX 过滤（前日VIX>{args.vix_threshold:.0f}）",
            "params": {
                **base_params,
                "entry_window_start":   "09:30",
                "vix_filter_threshold": args.vix_threshold,
                "vix_daily_closes":     vix_prev_closes,
                "adx_filter_threshold": None,
                "adx_daily_values":     {},
            },
        },
        {
            "label":  f"E: ADX 过滤（前日ADX>{args.adx_threshold:.0f}）",
            "params": {
                **base_params,
                "entry_window_start":   "09:30",
                "vix_filter_threshold": None,
                "vix_daily_closes":     {},
                "adx_filter_threshold": args.adx_threshold,
                "adx_daily_values":     adx_prev_values,
            },
        },
        {
            "label":  f"F: VIX+ADX 组合（VIX>{args.vix_threshold:.0f} OR ADX>{args.adx_threshold:.0f}）",
            "params": {
                **base_params,
                "entry_window_start":   "09:30",
                "vix_filter_threshold": args.vix_threshold,
                "vix_daily_closes":     vix_prev_closes,
                "adx_filter_threshold": args.adx_threshold,
                "adx_daily_values":     adx_prev_values,
            },
        },
    ]

    # ---- 运行并收集结果 ----
    results = []
    for v in variants:
        label  = v["label"]
        params = v["params"]
        logger.info("运行方案 %s ...", label)
        portfolio = run_vwap_backtest(
            strat_params = params,
            config       = config,
            start        = args.start,
            end          = args.end,
            symbol       = args.symbol,
        )
        if portfolio is None:
            results.append({"label": label, "error": True})
            continue
        m = calc_metrics(portfolio)
        m["label"] = label
        results.append(m)
        logger.info(
            "  完成 | 总收益=%.2f%% | 年化=%.2f%% | MDD=%.2f%% | 交易=%d笔 | WR=%.1f%% | PF=%.2f",
            m["total_ret"] * 100, m["ann_ret"] * 100,
            m["mdd"] * 100, m["n_trades"],
            m["wr"] * 100, m["pf"],
        )

    # ---- 打印对比表 ----
    _print_comparison(results, args.symbol, args.start, args.end)


def _print_comparison(results: list[dict], symbol: str, start: str, end: str) -> None:
    end_str = end or "最新"
    print()
    print("=" * 78)
    print(f"  VWAP {symbol} 降风险优化对比    区间: {start} ~ {end_str}")
    print("=" * 78)
    header = f"  {'方案':<44} {'总收益':>7} {'年化':>7} {'MDD':>7} {'交易':>5} {'WR':>6} {'PF':>5}"
    print(header)
    print("  " + "-" * 82)

    baseline_mdd = None
    for r in results:
        if r.get("error"):
            print(f"  {r['label']:<36} {'ERROR':>7}")
            continue
        total_ret = r["total_ret"] * 100
        ann_ret   = r["ann_ret"] * 100
        mdd       = r["mdd"] * 100
        n_trades  = r["n_trades"]
        wr        = r["wr"] * 100
        pf        = r["pf"]
        label     = r["label"]

        if baseline_mdd is None:
            baseline_mdd = mdd

        # MDD 是否达标
        mdd_flag = " ✅" if mdd < 8.0 else (" ⚠️" if mdd < 12.0 else " ❌")
        print(
            f"  {label:<44} {total_ret:>6.2f}% {ann_ret:>6.2f}% "
            f"{mdd:>6.2f}%{mdd_flag} {n_trades:>5} {wr:>5.1f}% {pf:>5.2f}"
        )

    print("=" * 78)
    print()
    print("  目标：MDD < 8.0%（✅），年化尽量保持基准水平")
    print()

    # 推荐方案：选出 MDD 最低且总收益为正的方案
    valid = [r for r in results if not r.get("error") and r.get("total_ret", -1) > 0]
    if valid:
        best = min(valid, key=lambda r: r["mdd"])
        mdd_pct = best["mdd"] * 100
        ann_pct = best["ann_ret"] * 100
        flag = "✅" if mdd_pct < 8.0 else ("⚠️" if mdd_pct < 12.0 else "❌")
        print(f"  推荐方案：{best['label']}")
        print(f"    MDD={mdd_pct:.2f}% {flag}  年化={ann_pct:.2f}%  交易={best['n_trades']}笔")
        if mdd_pct >= 8.0:
            print("  建议：尝试 --adx-threshold 20 或 --vix-threshold 20 进一步收紧过滤")
    print()


if __name__ == "__main__":
    main()
