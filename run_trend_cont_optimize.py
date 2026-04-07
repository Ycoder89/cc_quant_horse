"""
run_trend_cont_optimize.py — Trend Continuation 策略参数优化

对比方案：
  V1: 基准（long_only, entry 14:30-15:00, range_mult=1.0, stop_mult=0.5, dev>0.1%）
  V2: 放宽趋势判定（range_mult=0.8，更多交易日触发）
  V3: 收紧VWAP偏离（dev>0.2%，过滤弱信号）
  V4: 更早入场（14:00-15:00）
  V5: 双向交易（允许做空，尽管D4研究显示做空胜率低）
  V6: Regime过滤（跳过RANGING+PANIC，只做趋势日）

用法：
  python run_trend_cont_optimize.py
"""
import sys
import copy
from pathlib import Path
from queue import Queue

import yaml

sys.path.insert(0, str(Path(__file__).parent))

from data.historical_handler import HistoricalDataHandler
from execution.simulated_execution import SimulatedExecutionHandler
from risk.risk_manager import BasicRiskManager
from portfolio.portfolio import BasicPortfolio
from backtest.engine import BacktestEngine
from strategies.trend_continuation import TrendContinuationStrategy


def load_yaml(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f)


def flatten_yaml(cfg: dict) -> dict:
    flat: dict = {}
    for key, value in cfg.items():
        if isinstance(value, dict):
            flat.update(value)
        else:
            flat[key] = value
    return flat


def run_variant(label: str, params: dict, start: str, end: str) -> dict:
    """运行一个参数变体的回测"""
    settings = load_yaml("config/settings.yaml")
    risk_cfg = load_yaml("config/risk.yaml")

    config = dict(settings)
    config["risk"] = risk_cfg.get("risk", {})
    config["contract_specs"] = risk_cfg.get("contract_specs", {})

    queue = Queue()
    symbols = ["MES"]

    data_handler = HistoricalDataHandler(
        symbols=symbols,
        timeframe=params.get("timeframe", "1min"),
        event_queue=queue,
        config=config,
        start=start,
        end=end,
        is_futures=True,
    )

    if data_handler.total_bars == 0:
        print(f"  {label}: 无数据，跳过")
        return {}

    execution = SimulatedExecutionHandler(
        event_queue=queue,
        config=config,
        initial_equity=config["account"]["initial_equity"],
    )
    execution.connect()

    risk_mgr = BasicRiskManager(
        event_queue=queue,
        config=config,
        execution_handler=execution,
    )

    portfolio = BasicPortfolio(
        initial_equity=config["account"]["initial_equity"],
        config=config,
        risk_manager=risk_mgr,
        execution_handler=execution,
    )

    # Regime 过滤注入
    if params.get("regime_filter_enabled"):
        try:
            from data.market_regime import MarketRegimeClassifier
            stocks_db = config.get("database", {}).get("stocks_path", "data/db/stocks_data.db")
            clf = MarketRegimeClassifier(stocks_db_path=stocks_db)
            regimes = clf.compute(start="2021-01-01", end=end)
            params["regime_daily_map"] = clf.prev_day_map(regimes)
        except Exception as e:
            print(f"  WARNING: Regime计算失败: {e}")
            params["regime_daily_map"] = {}

    strategy = TrendContinuationStrategy(symbols=symbols, event_queue=queue, params=params)

    engine = BacktestEngine(
        data_handler=data_handler,
        strategies=[strategy],
        risk_manager=risk_mgr,
        execution_handler=execution,
        portfolio=portfolio,
        show_progress=False,
        allow_overnight=False,
    )

    engine.run()

    # 提取结果
    stats = portfolio.get_performance_stats()
    if not stats:
        return {"label": label, "trades": 0}

    initial = config["account"]["initial_equity"]
    final = portfolio.current_equity()
    total_return = (final / initial - 1) * 100

    return {
        "label": label,
        "trades": stats.get("total_trades", 0),
        "total_return_pct": total_return,
        "mdd_pct": -stats.get("max_drawdown", 0) * 100,
        "final_equity": final,
        "win_rate": stats.get("win_rate", 0) * 100,
    }


def main():
    START = "2025-02-01"
    END = "2026-03-19"

    base_params = flatten_yaml(load_yaml("config/strategies/trend_continuation.yaml"))

    variants = []

    # V1: 基准
    v1 = copy.deepcopy(base_params)
    variants.append(("V1-基准(0.5x,dev>0.1%)", v1))

    # V2: 放宽趋势判定
    v2 = copy.deepcopy(base_params)
    v2["day_range_atr_mult"] = 0.8
    variants.append(("V2-放宽趋势(0.8x)", v2))

    # V3: 收紧VWAP偏离
    v3 = copy.deepcopy(base_params)
    v3["min_vwap_dev"] = 0.2
    variants.append(("V3-偏离>0.2%", v3))

    # V4: 更早入场
    v4 = copy.deepcopy(base_params)
    v4["entry_time"] = "14:00"
    variants.append(("V4-14:00入场", v4))

    # V5: 双向交易
    v5 = copy.deepcopy(base_params)
    v5["long_only"] = False
    variants.append(("V5-双向交易", v5))

    # V6: Regime过滤
    v6 = copy.deepcopy(base_params)
    v6["regime_filter_enabled"] = True
    variants.append(("V6-Regime过滤", v6))

    # V7: 组合优化 - 放宽趋势 + 收紧偏离
    v7 = copy.deepcopy(base_params)
    v7["day_range_atr_mult"] = 0.8
    v7["min_vwap_dev"] = 0.2
    variants.append(("V7-0.8x+dev>0.2%", v7))

    # V8: 更紧止损
    v8 = copy.deepcopy(base_params)
    v8["stop_atr_mult"] = 0.3
    variants.append(("V8-止损0.3x", v8))

    # V9: 组合 Regime过滤 + 紧止损
    v9 = copy.deepcopy(base_params)
    v9["regime_filter_enabled"] = True
    v9["stop_atr_mult"] = 0.3
    variants.append(("V9-Regime+止损0.3x", v9))

    # V10: Regime + 放宽趋势
    v10 = copy.deepcopy(base_params)
    v10["regime_filter_enabled"] = True
    v10["day_range_atr_mult"] = 0.8
    variants.append(("V10-Regime+0.8x", v10))

    print(f"\n{'='*80}")
    print(f"  Trend Continuation 参数优化 | {START} ~ {END}")
    print(f"{'='*80}\n")

    results = []
    for label, params in variants:
        print(f"  ▶ {label} ...", end="", flush=True)
        r = run_variant(label, params, START, END)
        results.append(r)
        if r.get("trades", 0) > 0:
            print(f" trades={r['trades']}, return={r['total_return_pct']:+.2f}%, MDD={r['mdd_pct']:.2f}%")
        else:
            print(" 无成交")

    print(f"\n{'='*80}")
    print(f"  {'方案':<25} {'交易数':>6} {'胜率':>8} {'总收益':>10} {'MDD':>8}")
    print(f"  {'-'*25} {'-'*6} {'-'*8} {'-'*10} {'-'*8}")
    for r in results:
        if r.get("trades", 0) > 0:
            print(f"  {r['label']:<25} {r['trades']:>6} {r.get('win_rate',0):>6.1f}% {r['total_return_pct']:>+9.2f}% {r['mdd_pct']:>7.2f}%")
        else:
            print(f"  {r['label']:<25} {'N/A':>6} {'N/A':>8} {'N/A':>10} {'N/A':>8}")
    print(f"{'='*80}\n")


if __name__ == "__main__":
    main()
