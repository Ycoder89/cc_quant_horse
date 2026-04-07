"""
run_live.py — 实盘/纸面交易启动入口

用法：
    conda activate quant_trading
    cd d:/Python_Projects/cc_quant_horse

    # ---- 阶段 A：单策略验证 ----
    python run_live.py --strategy orb_tsla           # ORB TSLA（标的/周期从配置读取）
    python run_live.py --strategy orb --symbol MES   # ORB MES（需指定标的）

    # ---- 阶段 B：加入中线策略（需分开终端运行，周期不同）----
    python run_live.py --strategy high_52w           # High52W 股票池（1H，多标的）
    python run_live.py --strategy trend_momentum     # TrendMomentum（1H，多标的）

    # ---- VWAP 优化版（VIX 过滤）----
    python run_live.py --strategy vwap_revert_opt --symbol MES

    # ---- 同周期多策略（共享同一数据流）----
    python run_live.py --strategy orb vwap_revert --symbol MES

    # ---- 实盘（需手动确认！）----
    python run_live.py --strategy orb_tsla --live

注意：
  - 默认使用 Paper Trading（port 7497），切实盘需加 --live 并二次确认
  - 运行前确保 TWS 或 IB Gateway 已开启，Paper Trading 账户已登录
  - Ctrl+C 优雅退出：自动平仓所有持仓后断开
  - 中线策略（high_52w / trend_momentum）需单独运行，周期为 1hour，与日内策略不兼容
  - 多策略并行时，必须使用相同标的集和相同 K 线周期
"""
from __future__ import annotations

import argparse
import importlib
import logging
import sys
from pathlib import Path
from queue import Queue
from typing import Optional

import yaml

# 项目根目录加入 sys.path
sys.path.insert(0, str(Path(__file__).parent))


# ---------------------------------------------------------------------------
# 策略注册表
# ---------------------------------------------------------------------------
# 每条记录：
#   module      : 策略模块路径
#   cls         : 策略类名
#   config_file : YAML 配置文件路径
#   symbols_from: 标的来源
#                 "arg"    → 必须通过 --symbol 指定
#                 "config" → 从配置的 strategy.symbols 读取
#                 "pool"   → 从配置的 stock_pool 列表读取（中线多标的）
#   timeframe   : K 线周期（None = 使用 --timeframe 参数）
#
STRATEGY_REGISTRY: dict[str, dict] = {
    # ---- 日内策略 ----
    "orb": {
        "module":       "strategies.orb",
        "cls":          "ORBStrategy",
        "config_file":  "config/strategies/orb.yaml",
        "symbols_from": "arg",
        "timeframe":    None,           # 由 --timeframe 指定（默认 1min）
    },
    "orb_tsla": {
        "module":       "strategies.orb",
        "cls":          "ORBStrategy",
        "config_file":  "config/strategies/orb_tsla.yaml",
        "symbols_from": "config",       # strategy.symbols: ["TSLA"]
        "timeframe":    "5min",         # TSLA 专用：5 分钟 K 线（TimeFrame.MIN5.value）
    },
    "orb_multi": {
        "module":       "strategies.orb",
        "cls":          "ORBStrategy",
        "config_file":  "config/strategies/orb_multi.yaml",
        "symbols_from": "config",       # strategy.symbols: ["TSLA", "NVDA", "COIN"]
        "timeframe":    "5min",         # 多标的 Paper Testing：5 分钟 K 线（TimeFrame.MIN5.value）
    },
    "vwap_revert": {
        "module":       "strategies.vwap_revert",
        "cls":          "VWAPRevertStrategy",
        "config_file":  "config/strategies/vwap_revert.yaml",
        "symbols_from": "arg",
        "timeframe":    None,           # 由 --timeframe 指定（默认 1min）
    },
    "vwap_revert_opt": {
        "module":       "strategies.vwap_revert",
        "cls":          "VWAPRevertStrategy",
        "config_file":  "config/strategies/vwap_revert_opt.yaml",
        "symbols_from": "arg",
        "timeframe":    None,
    },
    # ---- 中线策略（1H，多标的，需单独运行）----
    "high_52w": {
        "module":       "strategies.high_52w",
        "cls":          "High52WStrategy",
        "config_file":  "config/strategies/high_52w.yaml",
        "symbols_from": "pool",         # stock_pool 列表
        "timeframe":    "1hour",
    },
    "trend_momentum": {
        "module":       "strategies.trend_momentum",
        "cls":          "TrendMomentumStrategy",
        "config_file":  "config/strategies/trend_momentum.yaml",
        "symbols_from": "pool",
        "timeframe":    "1hour",
    },
    # ---- 均值回归稳定器 ----
    "swing_revert": {
        "module":       "strategies.swing_revert",
        "cls":          "SwingRevertStrategy",
        "config_file":  "config/strategies/swing_revert.yaml",
        "symbols_from": "config",       # strategy.symbols: ["SPY"]
        "timeframe":    "15min",        # （TimeFrame.MIN15.value）
    },
    # ---- 事件驱动（日线，极少触发）----
    "vix_reversion": {
        "module":       "strategies.vix_reversion",
        "cls":          "VIXReversionStrategy",
        "config_file":  "config/strategies/vix_reversion.yaml",
        "symbols_from": "config",       # strategy.symbols: ["SPY", "VIX"]
        "timeframe":    "daily",
    },
    # ---- 尾盘趋势延续 ----
    "trend_continuation": {
        "module":       "strategies.trend_continuation",
        "cls":          "TrendContinuationStrategy",
        "config_file":  "config/strategies/trend_continuation.yaml",
        "symbols_from": "arg",
        "timeframe":    None,           # 由 --timeframe 指定（默认 1min）
    },
    "trend_continuation_tsla": {
        "module":       "strategies.trend_continuation",
        "cls":          "TrendContinuationStrategy",
        "config_file":  "config/strategies/trend_continuation_tsla_5min.yaml",
        "symbols_from": "config",       # strategy.symbols: ["TSLA"]
        "timeframe":    "5min",
    },
    "trend_continuation_amd": {
        "module":       "strategies.trend_continuation",
        "cls":          "TrendContinuationStrategy",
        "config_file":  "config/strategies/trend_continuation_amd_5min.yaml",
        "symbols_from": "config",       # strategy.symbols: ["AMD"]
        "timeframe":    "5min",
    },
    # ---- 多时间框架趋势跟踪（SwingTrend，日内，5min，MNQ）----
    "swing_trend": {
        "module":       "strategies.swing_trend",
        "cls":          "SwingTrendStrategy",
        "config_file":  "config/strategies/swing_trend.yaml",
        "symbols_from": "config",       # strategy.symbols: ["MNQ"]
        "timeframe":    "5min",
    },
    # ---- 波动率状态切换（VRS，中线，1H，多标的）----
    "vrs": {
        "module":       "strategies.vrs",
        "cls":          "VolatilityRegimeSwitchingStrategy",
        "config_file":  "config/strategies/vrs.yaml",
        "symbols_from": "pool",         # stock_pool 列表（5 只：NVDA/MU/PLTR/BA/BABA）
        "timeframe":    "1hour",
    },
    # ---- 工厂日内策略（1H，EOD强制平仓，全日内）----
    "momentum_open_only_tsla_1h": {
        "module":       "strategies.factory.momentum_open_only",
        "cls":          "MomentumOpenOnlyStrategy",
        "config_file":  "config/factory/momentum_open_only_tsla_1h.yaml",
        "symbols_from": "config",       # strategy.symbols: ["TSLA"]
        "timeframe":    "1hour",
    },
    "breakout_retest_nvda_1h": {
        "module":       "strategies.factory.breakout_retest",
        "cls":          "BreakoutRetestStrategy",
        "config_file":  "config/factory/breakout_retest_nvda_1h.yaml",
        "symbols_from": "config",       # strategy.symbols: ["NVDA"]
        "timeframe":    "1hour",
    },
    "trend_vwap_filter_nvda_1h": {
        "module":       "strategies.factory.trend_vwap_filter",
        "cls":          "TrendVWAPFilterStrategy",
        "config_file":  "config/factory/trend_vwap_filter_nvda_1h.yaml",
        "symbols_from": "config",       # strategy.symbols: ["NVDA"]
        "timeframe":    "1hour",
    },
}


# ---------------------------------------------------------------------------
# 工具函数
# ---------------------------------------------------------------------------

def load_yaml(path: str) -> dict:
    p = Path(path)
    if not p.exists():
        print(f"[错误] 找不到配置文件: {path}")
        sys.exit(1)
    with open(p, encoding="utf-8") as f:
        return yaml.safe_load(f)


def merge_configs(settings: dict, risk_cfg: dict) -> dict:
    """将 risk.yaml 内容合并到主 config（与 run_backtest.py 保持一致）"""
    merged = dict(settings)
    merged["risk"]           = risk_cfg.get("risk", {})
    merged["contract_specs"] = risk_cfg.get("contract_specs", {})
    return merged


def flatten_strat_cfg(raw: dict) -> dict:
    """将嵌套 YAML（strategy/orb/exit/session 节）展平为单层 dict"""
    flat: dict = {}
    for key, value in raw.items():
        if isinstance(value, dict):
            flat.update(value)
        else:
            flat[key] = value
    return flat


def resolve_symbols(meta: dict, strat_params: dict, cli_symbol: Optional[str]) -> list[str]:
    """
    根据策略注册表的 symbols_from 规则解析最终标的列表。
    """
    src = meta["symbols_from"]
    if src == "arg":
        if not cli_symbol:
            print(f"[错误] 策略 {meta['config_file']} 需要通过 --symbol 指定标的。")
            sys.exit(1)
        # cli_symbol 现在是 list（nargs="+"），兼容单个或多个标的
        if isinstance(cli_symbol, str):
            return [cli_symbol.upper()]
        return [s.upper() for s in cli_symbol]
    elif src == "config":
        syms = strat_params.get("symbols", [])
        if not syms:
            print(f"[错误] 配置文件 {meta['config_file']} 中找不到 strategy.symbols。")
            sys.exit(1)
        return [s.upper() for s in syms]
    elif src == "pool":
        syms = strat_params.get("stock_pool", [])
        if not syms:
            print(f"[错误] 配置文件 {meta['config_file']} 中找不到 stock_pool。")
            sys.exit(1)
        return [s.upper() for s in syms]
    else:
        print(f"[错误] 未知的 symbols_from: {src}")
        sys.exit(1)


def setup_logging(config: dict) -> None:
    from logging.handlers import TimedRotatingFileHandler

    log_cfg  = config.get("logging", {})
    level    = getattr(logging, log_cfg.get("level", "INFO"))
    fmt      = log_cfg.get("format", "%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    handlers = [logging.StreamHandler(sys.stdout)]

    log_file = log_cfg.get("file")
    if log_file:
        Path(log_file).parent.mkdir(parents=True, exist_ok=True)
        rotation     = log_cfg.get("rotation", "midnight")
        backup_count = log_cfg.get("backup_count", 30)
        from logging.handlers import TimedRotatingFileHandler as TRH
        file_handler = TRH(log_file, when=rotation, backupCount=backup_count, encoding="utf-8")
        handlers.append(file_handler)

    logging.basicConfig(level=level, format=fmt, handlers=handlers)
    logging.getLogger("ib_insync.wrapper").setLevel(logging.WARNING)
    logging.getLogger("ib_insync.client").setLevel(logging.WARNING)


# ---------------------------------------------------------------------------
# 主函数
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(
        description="cc_quant_horse 实盘/纸面交易启动入口",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument(
        "--strategy", required=True, nargs="+",
        choices=list(STRATEGY_REGISTRY.keys()),
        metavar="STRATEGY",
        help=f"策略名称（可多选）。可选: {', '.join(STRATEGY_REGISTRY.keys())}",
    )
    parser.add_argument(
        "--symbol", default=None, nargs="+",
        help="交易标的（当策略 symbols_from=arg 时必填），支持多个，例：MES 或 SPY QQQ MES",
    )
    parser.add_argument(
        "--timeframe", default="1min",
        help="K 线周期（当策略未固定周期时生效，默认: 1min）",
    )
    parser.add_argument("--live",        action="store_true", default=False,
                        help="切换到实盘账户（port 7496，需二次确认！）")
    parser.add_argument("--client-id",  type=int, default=None,
                        help="IB 客户端 ID（多终端并行时必须各不相同，默认从 settings.yaml 读取）")
    parser.add_argument("--config",      default="config/settings.yaml")
    parser.add_argument("--risk-config", default="config/risk.yaml")
    args = parser.parse_args()

    # ---- 加载主配置 ----
    settings = load_yaml(args.config)
    risk_cfg = load_yaml(args.risk_config)
    config   = merge_configs(settings, risk_cfg)

    # ---- 每个终端使用独立日志文件（避免 Windows 多进程共享日志时的轮转冲突）----
    strategy_tag = "_".join(args.strategy)
    if args.symbol:
        strategy_tag += "_" + "_".join(args.symbol)
    log_cfg = config.setdefault("logging", {})
    base_log = log_cfg.get("file", "logs/trading.log")
    log_path = Path(base_log)
    log_cfg["file"] = str(log_path.parent / f"trading_{strategy_tag}{log_path.suffix}")

    setup_logging(config)

    logger = logging.getLogger("run_live")

    # ---- 实盘安全确认 ----
    if args.live:
        print("\n" + "=" * 60)
        print("警告：即将切换至 实盘账户（port 7496）！")
        print("=" * 60)
        print(f"  策略: {args.strategy}")
        _sym_display = " ".join(args.symbol) if args.symbol else "（从配置读取）"
        print(f"  标的: {_sym_display}")
        print("=" * 60)
        confirm = input("请输入 YES 确认（其他任意键取消）: ").strip()
        if confirm != "YES":
            print("已取消，退出。")
            return
        config["ib"]["port"]      = 7496
        config["account"]["mode"] = "live"
        logger.info("已切换至实盘账户 (port 7496)")
    else:
        config["ib"]["port"]      = 7497
        config["account"]["mode"] = "paper"
        logger.info("使用 Paper Trading 账户 (port 7497)")

    # ---- 命令行 client_id 优先级高于配置文件 ----
    if args.client_id is not None:
        config["ib"]["client_id"] = args.client_id
        logger.info(f"客户端 ID 已覆盖为: {args.client_id}")

    initial_equity = config["account"]["initial_equity"]

    # ---- 解析各策略的参数、标的、周期 ----
    strategy_metas  = []   # list of (meta_dict, strat_params, symbols_list)
    all_symbols     = []   # 所有策略标的的并集（保持顺序、去重）
    all_timeframes  = []   # 各策略的 K 线周期

    for strat_name in args.strategy:
        meta       = STRATEGY_REGISTRY[strat_name]
        raw_cfg    = load_yaml(meta["config_file"])
        strat_params = flatten_strat_cfg(raw_cfg)

        symbols  = resolve_symbols(meta, strat_params, args.symbol)
        timeframe = meta["timeframe"] if meta["timeframe"] else args.timeframe

        for s in symbols:
            if s not in all_symbols:
                all_symbols.append(s)
        if timeframe not in all_timeframes:
            all_timeframes.append(timeframe)

        strategy_metas.append((meta, strat_params, symbols, timeframe))

    # 多周期检查（当前架构限制：一个 IBLiveDataHandler 只支持一个周期）
    if len(all_timeframes) > 1:
        logger.warning(
            "检测到多个 K 线周期: %s。当前架构一次只能订阅一个周期！"
            "建议将不同周期的策略分开运行（不同终端窗口）。",
            all_timeframes,
        )
        print(f"\n[警告] 多周期冲突: {all_timeframes}")
        print("  请分开运行不同周期的策略。强制继续将使用第一个周期:", all_timeframes[0])
        confirm = input("  输入 c 继续，其他任意键退出: ").strip().lower()
        if confirm != "c":
            sys.exit(0)

    effective_timeframe = all_timeframes[0]

    logger.info("=" * 60)
    logger.info("实盘交易启动")
    logger.info("策略=%s | 标的=%s | 周期=%s | 模式=%s",
                args.strategy, all_symbols, effective_timeframe, config["account"]["mode"])
    logger.info("=" * 60)

    # ---- 组装各层 ----
    from execution.ib_execution import IBExecutionHandler
    from data.ib_live_handler import IBLiveDataHandler
    from risk.risk_manager import BasicRiskManager
    from portfolio.portfolio import BasicPortfolio
    from live.trader import LiveTrader
    from monitoring.trade_logger import TradeLogger
    from monitoring.dashboard import Dashboard
    from monitoring.daily_report import DailyReporter
    from monitoring.alert import AlertManager

    event_queue = Queue()

    # 数据层（订阅所有策略标的，使用统一周期）
    data_handler = IBLiveDataHandler(
        symbols      = all_symbols,
        timeframe    = effective_timeframe,
        event_queue  = event_queue,
        config       = config,
    )

    # 执行层
    execution = IBExecutionHandler(
        event_queue = event_queue,
        config      = config,
    )

    # 风控层
    risk_mgr = BasicRiskManager(
        event_queue       = event_queue,
        config            = config,
        execution_handler = execution,
    )

    # 组合管理层
    portfolio = BasicPortfolio(
        initial_equity    = initial_equity,
        config            = config,
        risk_manager      = risk_mgr,
        execution_handler = execution,
    )
    # 注入 Portfolio 引用，让 RiskManager 用内部持仓判断平仓（避免跨终端干扰）
    risk_mgr._portfolio = portfolio

    # ---- 预计算 MarketRegime map（供需要 regime_filter_enabled 的策略使用）----
    _regime_map_cache: Optional[dict] = None

    def _get_regime_map() -> dict:
        """懒加载：首次调用时计算，后续复用缓存。
        数据库数据可能滞后几天，计算完成后前向填充至今天，
        确保当日查询不返回 N/A。
        """
        nonlocal _regime_map_cache
        if _regime_map_cache is not None:
            return _regime_map_cache
        try:
            from data.market_regime import MarketRegimeClassifier
            from datetime import date, timedelta
            stocks_db = config.get("database", {}).get("stocks_path", "data/db/stocks_data.db")
            clf = MarketRegimeClassifier(stocks_db_path=stocks_db)
            regimes = clf.compute(start="2021-01-01")   # 从2021起保证预热充分
            _regime_map_cache = clf.prev_day_map(regimes)
            # 前向填充：数据库可能落后几天，用最后已知 regime 填充到今天
            if _regime_map_cache:
                last_date_str = max(_regime_map_cache.keys())
                last_regime   = _regime_map_cache[last_date_str]
                today_str     = date.today().isoformat()
                cur = date.fromisoformat(last_date_str) + timedelta(days=1)
                filled = 0
                while cur.isoformat() <= today_str:
                    _regime_map_cache[cur.isoformat()] = last_regime
                    cur += timedelta(days=1)
                    filled += 1
                if filled:
                    logger.info(
                        "MarketRegime 前向填充 %d 天（%s → %s，regime=%s）",
                        filled, last_date_str, today_str, last_regime,
                    )
            logger.info("MarketRegime map 计算完成：%d 天（供 regime_filter 策略使用）",
                        len(_regime_map_cache))
        except Exception as e:
            logger.warning("MarketRegime map 计算失败，regime_filter 将不生效: %s", e)
            _regime_map_cache = {}
        return _regime_map_cache

    # 策略实例化
    strategies = []
    for meta, strat_params, symbols, timeframe in strategy_metas:
        # 若策略启用了 regime_filter，注入 regime_daily_map
        if strat_params.get("regime_filter_enabled"):
            strat_params["regime_daily_map"] = _get_regime_map()
            logger.info("已注入 regime_daily_map → %s", meta["cls"])

        mod = importlib.import_module(meta["module"])
        StrategyClass = getattr(mod, meta["cls"])
        strategy = StrategyClass(
            symbols     = symbols,
            event_queue = event_queue,
            params      = strat_params,
        )
        strategies.append(strategy)
        logger.info("已加载策略: %s | 标的: %s | 周期: %s",
                    strategy.name, symbols, timeframe)

    # ---- 监控组件 ----
    trade_logger = TradeLogger(config)
    alert_mgr    = AlertManager(config)
    dashboard    = Dashboard(portfolio=portfolio, risk_manager=risk_mgr, config=config)
    daily_reporter = DailyReporter(
        trade_logger=trade_logger, portfolio=portfolio, config=config)

    logger.info("监控模块已加载: TradeLogger + Dashboard + DailyReporter + AlertManager")

    # ---- 确定日内标的（只有日内周期的标的才纳入 EOD 强制平仓）----
    # 波段策略（1H/daily）持仓不能被 EOD 平仓，必须持仓过夜
    _INTRADAY_TIMEFRAMES = {"1min", "5min", "5mins", "15min", "15mins"}
    intraday_symbols: set[str] = set()
    for meta, strat_params, symbols, tf in strategy_metas:
        if tf in _INTRADAY_TIMEFRAMES:
            intraday_symbols.update(symbols)
    if intraday_symbols:
        logger.info("EOD 平仓范围（日内标的）: %s", sorted(intraday_symbols))
    else:
        logger.info("未检测到日内策略，EOD 平仓范围为空（波段策略持仓过夜，不强制平仓）")

    # ---- 心跳文件路径（与日志文件同目录，供外部监控面板读取）----
    heartbeat_path = str(
        Path(log_cfg.get("file", "logs/trading.log")).parent
        / f"heartbeat_{strategy_tag}.json"
    )

    # ---- 启动交易 ----
    trader = LiveTrader(
        data_handler      = data_handler,
        strategies        = strategies,
        risk_manager      = risk_mgr,
        execution_handler = execution,
        portfolio         = portfolio,
        trade_logger      = trade_logger,
        dashboard         = dashboard,
        daily_reporter    = daily_reporter,
        alert_manager     = alert_mgr,
        intraday_symbols  = intraday_symbols,  # 保留 set()，不转 None（Bug X 修复）
        heartbeat_path    = heartbeat_path,
    )

    # ---- 中线策略 DB 预热（1H 策略需要 60~252 日线历史，否则 2-3 个月不产生信号）----
    if effective_timeframe == "1hour":
        stocks_db = config.get("database", {}).get("stocks_path", "data/db/stocks_data.db")
        logger.info("检测到 1H 中线策略，从数据库预热历史状态...")
        trader.warmup_strategies_from_db(
            db_path      = stocks_db,
            timeframe    = effective_timeframe,
            lookback_days = 400,   # 400日历天≈285交易日，覆盖 TM EMA(50)+H52W 252日回望
        )

    # ---- 日内多时间框架策略 DB 预热（SwingTrend 内部 5min→15min 聚合 + EMA21 预热）----
    _needs_intraday_warmup = {"swing_trend"}
    strategy_names_set = set(args.strategy) if hasattr(args, "strategy") else set()
    if strategy_names_set & _needs_intraday_warmup:
        futures_db = config.get("database", {}).get("futures_path", "data/db/futures_data.db")
        logger.info("检测到多时间框架日内策略，从期货数据库预热 EMA...")
        trader.warmup_strategies_from_db(
            db_path       = futures_db,
            timeframe     = effective_timeframe,   # "5min"（YAML中的值）
            lookback_days = 14,    # 14日历天≈10交易日，EMA21×15min 仅需 ~5.25 小时，余量充足
            is_futures    = True,
        )

    trader.run()

    # ---- 结束后打印报告 ----
    logger.info("=" * 60)
    logger.info("交易结束，最终状态：")
    portfolio.print_summary()


if __name__ == "__main__":
    main()
