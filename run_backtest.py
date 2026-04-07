"""
run_backtest.py — 回测入口

用法：
    conda activate quant_trading
    cd d:/Python_Projects/cc_quant_horse

    # ORB 策略回测（MES，1分钟，2024全年）
    python run_backtest.py --strategy orb --symbol MES --start 2024-01-01 --end 2025-01-01

    # 指定结果输出目录
    python run_backtest.py --strategy orb --symbol MES --start 2024-01-01 --results-dir results/orb_2024

    # 静默模式（不显示进度条）
    python run_backtest.py --strategy orb --symbol MES --start 2024-01-01 --no-progress

    # 趋势动量策略（股票池，中线波段，允许跨日持仓）
    python run_backtest.py --strategy trend_momentum \\
        --symbols AAPL,MSFT,NVDA,GOOGL,AMZN \\
        --start 2023-01-01 --end 2025-01-01 \\
        --is-stocks --allow-overnight --risk-profile swing

    # 布林带+RSI 均值回归策略（日内，5分钟，股票/ETF）
    python run_backtest.py --strategy swing_revert --symbol SPY \\
        --start 2024-01-01 --end 2025-01-01 --is-stocks
"""
from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path
from queue import Queue

import yaml

# ---------------------------------------------------------------------------
# 日志配置
# ---------------------------------------------------------------------------
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%H:%M:%S",
    handlers=[logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger("run_backtest")


def load_config(path: str) -> dict:
    p = Path(path)
    if not p.exists():
        logger.error("找不到配置文件: %s", path)
        sys.exit(1)
    with open(p, encoding="utf-8") as f:
        return yaml.safe_load(f)


def load_strategy_config(strategy: str, config_path: str | None = None) -> dict:
    if config_path:
        path = Path(config_path)
    else:
        path = Path(f"config/strategies/{strategy}.yaml")
    if not path.exists():
        logger.error("找不到策略配置: %s", path)
        sys.exit(1)
    with open(path, encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    # 将所有 YAML 子节点扁平化合并为一个 dict
    # 例：strategy.timeframe + orb.window_minutes + exit.partial_tp_risk_ratio → 统一平铺
    flat: dict = {}
    for key, value in cfg.items():
        if isinstance(value, dict):
            flat.update(value)
        else:
            flat[key] = value
    return flat


def merge_configs(settings: dict, risk_cfg: dict) -> dict:
    """将 risk.yaml 的内容合并到 settings dict"""
    merged = dict(settings)
    merged["risk"]            = risk_cfg.get("risk", {})
    merged["contract_specs"]  = risk_cfg.get("contract_specs", {})
    return merged


# ---------------------------------------------------------------------------
# 策略工厂
# ---------------------------------------------------------------------------

def build_strategy(name: str, symbols: list[str], queue: Queue, params: dict):
    if name == "orb":
        from strategies.orb import ORBStrategy
        return ORBStrategy(symbols=symbols, event_queue=queue, params=params)
    if name == "vwap_revert":
        from strategies.vwap_revert import VWAPRevertStrategy
        return VWAPRevertStrategy(symbols=symbols, event_queue=queue, params=params)
    if name == "trend_momentum":
        from strategies.trend_momentum import TrendMomentumStrategy
        return TrendMomentumStrategy(symbols=symbols, event_queue=queue, params=params)
    if name == "swing_revert":
        from strategies.swing_revert import SwingRevertStrategy
        return SwingRevertStrategy(symbols=symbols, event_queue=queue, params=params)
    if name == "gap_fill":
        from strategies.gap_fill import GapFillStrategy
        return GapFillStrategy(symbols=symbols, event_queue=queue, params=params)
    if name == "high_52w":
        from strategies.high_52w import High52WStrategy
        return High52WStrategy(symbols=symbols, event_queue=queue, params=params)
    if name == "vix_reversion":
        from strategies.vix_reversion import VIXReversionStrategy
        return VIXReversionStrategy(symbols=symbols, event_queue=queue, params=params)
    if name == "tqqq_trend":
        from strategies.tqqq_trend import TQQQTrendStrategy
        return TQQQTrendStrategy(symbols=symbols, event_queue=queue, params=params)
    if name == "trend_continuation":
        from strategies.trend_continuation import TrendContinuationStrategy
        return TrendContinuationStrategy(symbols=symbols, event_queue=queue, params=params)
    if name == "swing_trend":
        from strategies.swing_trend import SwingTrendStrategy
        return SwingTrendStrategy(symbols=symbols, event_queue=queue, params=params)
    raise ValueError(f"未知策略: {name}。支持: orb, vwap_revert, trend_momentum, swing_revert, gap_fill, high_52w, vix_reversion, tqqq_trend, trend_continuation, swing_trend")


# ---------------------------------------------------------------------------
# 主函数
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(description="cc_quant_horse 回测工具")
    parser.add_argument("--strategy",    required=True,
                        choices=["orb", "vwap_revert", "trend_momentum", "swing_revert", "gap_fill", "high_52w", "vix_reversion", "tqqq_trend", "trend_continuation", "swing_trend"],
                        help="策略名称")
    parser.add_argument("--symbol",      default=None,
                        help="单个交易标的，例：MES（日内策略使用）")
    parser.add_argument("--symbols",     default=None,
                        help="多标的列表（逗号分隔），例：AAPL,MSFT,NVDA（股票池策略使用）")
    parser.add_argument("--start",       required=True,
                        help="回测起始日期，例：2024-01-01")
    parser.add_argument("--end",         default=None,
                        help="回测结束日期，例：2025-01-01（默认到最新）")
    parser.add_argument("--results-dir", default="results",
                        help="结果输出目录（默认：results/）")
    parser.add_argument("--no-progress", action="store_true",
                        help="不显示进度条")
    parser.add_argument("--is-stocks",   action="store_true",
                        help="从股票数据库读取（默认从期货数据库）")
    parser.add_argument("--allow-overnight", action="store_true",
                        help="允许跨日持仓（中线策略使用，禁用 EOD 强制平仓）")
    parser.add_argument("--risk-profile", default="risk",
                        choices=["risk", "swing", "etf_trend"],
                        help="风控配置节：risk（日内，默认）、swing（中线波段）或 etf_trend（ETF满仓趋势）")
    parser.add_argument("--timeframe",   default=None,
                        help="覆盖策略 YAML 中的时间框架，例：1min, 5mins, 15mins, 1hour")
    parser.add_argument("--strategy-config", default=None,
                        help="指定策略 YAML 路径（覆盖默认的 config/strategies/{strategy}.yaml），"
                             "例：config/strategies/orb_tsla.yaml")
    parser.add_argument("--config",      default="config/settings.yaml")
    parser.add_argument("--risk-config", default="config/risk.yaml")
    args = parser.parse_args()

    # ---- 解析标的列表 ----
    if args.symbols:
        symbols = [s.strip() for s in args.symbols.split(",") if s.strip()]
    elif args.symbol:
        symbols = [args.symbol]
    else:
        # 股票池/多标的策略从 YAML 读取，其余策略需要 --symbol
        if args.strategy in ("trend_momentum", "high_52w"):
            symbols = []  # 稍后从 strat_params 填充
        elif args.strategy == "tqqq_trend":
            symbols = ["QQQ", "TQQQ"]  # TQQQ趋势策略固定使用这两个标的
        elif args.strategy in ("vix_reversion",):
            symbols = ["SPY", "VIX"]   # VIX恐慌策略固定标的
        else:
            logger.error("日内策略必须指定 --symbol 参数")
            sys.exit(1)

    # ---- 加载配置 ----
    settings = load_config(args.config)
    risk_cfg = load_config(args.risk_config)

    # 选择风控配置节
    _profile_to_key = {"risk": "risk", "swing": "risk_swing", "etf_trend": "risk_etf_trend"}
    risk_profile_key = _profile_to_key.get(args.risk_profile, "risk")
    if risk_profile_key not in risk_cfg and args.risk_profile != "risk":
        logger.error("config/risk.yaml 中缺少 %s 节，请检查配置", risk_profile_key)
        sys.exit(1)
    risk_cfg_effective = dict(risk_cfg)
    if args.risk_profile != "risk":
        risk_cfg_effective["risk"] = risk_cfg[risk_profile_key]

    config   = merge_configs(settings, risk_cfg_effective)

    strat_params = load_strategy_config(args.strategy, args.strategy_config)
    if args.strategy_config:
        logger.info("使用自定义策略配置: %s", args.strategy_config)

    # 命令行 --timeframe 覆盖 YAML 中的 timeframe
    if args.timeframe:
        strat_params["timeframe"] = args.timeframe
        logger.info("时间框架覆盖: %s（来自 --timeframe 参数）", args.timeframe)

    # 股票池策略从 YAML 的 stock_pool 读取标的列表（若未通过 --symbols 指定）
    if args.strategy in ("trend_momentum", "high_52w") and not symbols:
        symbols = strat_params.get("stock_pool", [])
        if not symbols:
            logger.error(f"{args.strategy} 策略需要 --symbols 参数或 stock_pool 配置项")
            sys.exit(1)

    logger.info("策略=%s | 标的(%d个)=%s | 区间=%s ~ %s | 风控=%s | 允许过夜=%s",
                args.strategy, len(symbols), symbols[:5],
                args.start, args.end or "最新",
                args.risk_profile, args.allow_overnight)

    # ---- 组装事件队列和各层 ----
    queue = Queue()

    from data.historical_handler import HistoricalDataHandler
    from execution.simulated_execution import SimulatedExecutionHandler
    from risk.risk_manager import BasicRiskManager
    from portfolio.portfolio import BasicPortfolio
    from backtest.engine import BacktestEngine
    from backtest.reporter import BacktestReporter

    is_futures = not args.is_stocks
    data_handler = HistoricalDataHandler(
        symbols    = symbols,
        timeframe  = strat_params.get("timeframe", "1min"),
        event_queue = queue,
        config     = config,
        start      = args.start,
        end        = args.end,
        is_futures = is_futures,
    )

    if data_handler.total_bars == 0:
        db_type  = "futures" if is_futures else "stocks"
        sym_hint = ",".join(symbols[:5])
        logger.error(
            "数据库中没有数据。请先运行:\n"
            "  python run_download.py --type %s --symbols %s --start %s",
            db_type, sym_hint, args.start,
        )
        sys.exit(1)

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

    # 若策略启用了 regime_filter，注入 regime_daily_map
    if strat_params.get("regime_filter_enabled"):
        try:
            from data.market_regime import MarketRegimeClassifier
            stocks_db = config.get("database", {}).get("stocks_path", "data/db/stocks_data.db")
            clf = MarketRegimeClassifier(stocks_db_path=stocks_db)
            regimes = clf.compute(start="2021-01-01", end=args.end)
            strat_params["regime_daily_map"] = clf.prev_day_map(regimes)
            logger.info("MarketRegime map 已注入（%d 天）", len(strat_params["regime_daily_map"]))
        except Exception as e:
            logger.warning("MarketRegime map 计算失败，regime_filter 将不生效: %s", e)
            strat_params["regime_daily_map"] = {}

    strategy = build_strategy(args.strategy, symbols, queue, strat_params)

    engine = BacktestEngine(
        data_handler      = data_handler,
        strategies        = [strategy],
        risk_manager      = risk_mgr,
        execution_handler = execution,
        portfolio         = portfolio,
        show_progress     = not args.no_progress,
        allow_overnight   = args.allow_overnight,
    )

    # ---- 运行回测 ----
    engine.run()

    # ---- 生成报告 ----
    reporter  = BacktestReporter(results_dir=args.results_dir)
    run_label = f"{args.strategy}_{symbols[0]}" if len(symbols) == 1 else f"{args.strategy}_{len(symbols)}stocks"
    paths     = reporter.generate(portfolio, run_label)

    logger.info("报告已生成:")
    for key, path in paths.items():
        if path:
            logger.info("  %s: %s", key, path)


if __name__ == "__main__":
    main()
