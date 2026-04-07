"""
run_sim_live.py — 模拟实盘验证入口（无需 IB 连接）

用途：
  用历史 SQLite 数据模拟完整的实盘事件流，验证策略→风控→执行→持仓→监控
  的端到端流程。适合周末/节假日/离线环境。

用法：
    conda activate quant_trading
    cd d:/Python_Projects/cc_quant_horse

    # 基本用法（自动选择最近有数据的交易日，60x 速度）
    python run_sim_live.py --strategy orb --symbol MES

    # 指定回放日期（推荐：明确知道该日有数据）
    python run_sim_live.py --strategy orb --symbol MES --date 2025-10-10

    # 多策略
    python run_sim_live.py --strategy orb vwap_revert --symbol MES --date 2025-10-10

    # 股票策略（使用 ES 历史数据回放 ORB）
    python run_sim_live.py --strategy orb --symbol ES --date 2025-10-10

    # 速度控制
    python run_sim_live.py --strategy orb --symbol MES --date 2025-10-10 --speed 0
        # speed=0：无延迟（尽快跑完，用于快速验证）
        # speed=1：真实时间（1 分钟 bar 等 60 秒）
        # speed=60：60 倍加速（默认，1 分钟 bar 等 1 秒，便于观察看板）

    # 指定预热 bar 数（策略启动前预加载的历史 bar，用于计算指标）
    python run_sim_live.py --strategy vwap_revert --symbol MES --date 2025-10-10 --warmup-bars 300

注意：
  - 不需要 IB 连接，TWS/IB Gateway 可以不开启
  - 数据来自 data/db/futures_data.db（需已下载）
  - 监控组件（Dashboard/TradeLogger/DailyReporter）全部启用
  - EOD 15:55 ET 触发时自动平仓（基于历史 bar 时间戳）
  - Ctrl+C 优雅退出：平仓后停止
"""
from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path
from queue import Queue

import yaml

sys.path.insert(0, str(Path(__file__).parent))


# ---------------------------------------------------------------------------
# 工具函数（与 run_live.py 保持一致）
# ---------------------------------------------------------------------------

def load_yaml(path: str) -> dict:
    p = Path(path)
    if not p.exists():
        print(f"[错误] 找不到配置文件: {path}")
        sys.exit(1)
    with open(p, encoding="utf-8") as f:
        return yaml.safe_load(f)


def merge_configs(settings: dict, risk_cfg: dict) -> dict:
    merged = dict(settings)
    merged["risk"]           = risk_cfg.get("risk", {})
    merged["contract_specs"] = risk_cfg.get("contract_specs", {})
    return merged


def setup_logging(config: dict) -> None:
    from logging.handlers import TimedRotatingFileHandler

    log_cfg  = config.get("logging", {})
    level    = getattr(logging, log_cfg.get("level", "INFO"))
    fmt      = log_cfg.get("format", "%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    handlers: list = [logging.StreamHandler(sys.stdout)]

    # 模拟实盘日志写到单独文件
    log_file = log_cfg.get("file", "logs/trading.log")
    sim_log  = log_file.replace("trading.log", "sim_trading.log")
    Path(sim_log).parent.mkdir(parents=True, exist_ok=True)
    handlers.append(logging.FileHandler(sim_log, encoding="utf-8"))

    logging.basicConfig(level=level, format=fmt, handlers=handlers)


# ---------------------------------------------------------------------------
# 主函数
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(
        description="cc_quant_horse 模拟实盘验证（离线，无需 IB 连接）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument(
        "--strategy", required=True, nargs="+",
        choices=["orb", "vwap_revert", "trend_momentum", "swing_revert"],
        help="策略名称，可指定多个",
    )
    parser.add_argument(
        "--symbol", required=True,
        help="交易标的，例：MES、ES、SPY",
    )
    parser.add_argument(
        "--timeframe", default="1min",
        help="K线周期（默认: 1min）",
    )
    parser.add_argument(
        "--date", default=None,
        help="回放日期 YYYY-MM-DD（默认：自动从数据库选最近有数据的交易日）",
    )
    parser.add_argument(
        "--speed", type=float, default=60.0,
        help="速度倍数（默认: 60，即1分钟 bar 每1秒推送；0=无延迟）",
    )
    parser.add_argument(
        "--warmup-bars", type=int, default=200,
        help="预热 bar 数（回放开始前预加载到缓冲的历史 bar 数，默认: 200）",
    )
    parser.add_argument(
        "--is-stocks", action="store_true", default=False,
        help="使用股票数据库（默认使用期货数据库）",
    )
    parser.add_argument(
        "--table-override", default=None,
        help=(
            "数据库表名覆盖，格式：SYMBOL:TABLE（可重复）。"
            "例：--table-override MES:ES_continuous_1_min "
            "（用 ES 数据模拟 MES 策略，MES 本地数据库暂无数据时使用）"
        ),
        nargs="*",
    )
    parser.add_argument("--config",      default="config/settings.yaml")
    parser.add_argument("--risk-config", default="config/risk.yaml")
    args = parser.parse_args()

    # ---- 加载配置 ----
    settings = load_yaml(args.config)
    risk_cfg = load_yaml(args.risk_config)
    config   = merge_configs(settings, risk_cfg)
    setup_logging(config)

    logger = logging.getLogger("run_sim_live")
    symbol = args.symbol.upper()

    logger.info("=" * 60)
    logger.info("模拟实盘启动（离线模式，无需 IB 连接）")
    logger.info(
        "策略=%s | 标的=%s | 周期=%s | 回放日期=%s | 速度=%sx",
        args.strategy, symbol, args.timeframe,
        args.date or "自动", args.speed,
    )
    logger.info("=" * 60)

    initial_equity = config["account"]["initial_equity"]
    is_futures = not args.is_stocks

    # 解析表名覆盖（例：["MES:ES_continuous_1_min"]）
    table_override: dict[str, str] = {}
    if args.table_override:
        for item in args.table_override:
            if ":" in item:
                sym, tbl = item.split(":", 1)
                table_override[sym.strip().upper()] = tbl.strip()
                logger.info("表名覆盖: %s → %s", sym.strip().upper(), tbl.strip())
            else:
                logger.warning("--table-override 格式错误（应为 SYMBOL:TABLE）: %s", item)

    # ---- 组装各层 ----
    from data.replay_live_handler import ReplayLiveDataHandler
    from execution.simulated_execution import SimulatedExecutionHandler
    from risk.risk_manager import BasicRiskManager
    from portfolio.portfolio import BasicPortfolio
    from live.sim_trader import SimLiveTrader
    from monitoring.trade_logger import TradeLogger
    from monitoring.dashboard import Dashboard
    from monitoring.daily_report import DailyReporter
    from monitoring.alert import AlertManager

    event_queue = Queue()

    # 数据层：回放历史数据，模拟实盘推送节奏
    data_handler = ReplayLiveDataHandler(
        symbols             = [symbol],
        timeframe           = args.timeframe,
        event_queue         = event_queue,
        config              = config,
        sim_date            = args.date,
        speed               = args.speed,
        warmup_bars         = args.warmup_bars,
        is_futures          = is_futures,
        table_name_override = table_override if table_override else None,
    )

    # 执行层：模拟成交（收盘价 ± 滑点），无需 IB
    execution = SimulatedExecutionHandler(
        event_queue    = event_queue,
        config         = config,
        initial_equity = initial_equity,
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

    # 策略（支持多策略）
    STRATEGY_MAP = {
        "orb":             ("strategies.orb",             "ORBStrategy"),
        "vwap_revert":     ("strategies.vwap_revert",     "VWAPRevertStrategy"),
        "trend_momentum":  ("strategies.trend_momentum",  "TrendMomentumStrategy"),
        "swing_revert":    ("strategies.swing_revert",    "SwingRevertStrategy"),
    }

    strategies = []
    for strat_name in args.strategy:
        strat_cfg    = load_yaml(f"config/strategies/{strat_name}.yaml")
        strat_params: dict = {}
        for key, value in strat_cfg.items():
            if isinstance(value, dict):
                strat_params.update(value)
            else:
                strat_params[key] = value

        module_path, class_name = STRATEGY_MAP[strat_name]
        import importlib
        mod           = importlib.import_module(module_path)
        StrategyClass = getattr(mod, class_name)

        strategy = StrategyClass(
            symbols     = [symbol],
            event_queue = event_queue,
            params      = strat_params,
        )
        strategies.append(strategy)
        logger.info("已加载策略: %s (%s)", strategy.name, class_name)

    # ---- 监控组件 ----
    trade_logger = TradeLogger(config)
    alert_mgr    = AlertManager(config)
    dashboard    = Dashboard(
        portfolio    = portfolio,
        risk_manager = risk_mgr,
        config       = config,
    )
    daily_reporter = DailyReporter(
        trade_logger = trade_logger,
        portfolio    = portfolio,
        config       = config,
    )

    logger.info("监控模块已加载: TradeLogger + Dashboard + DailyReporter + AlertManager")

    # ---- 启动模拟实盘 ----
    trader = SimLiveTrader(
        data_handler      = data_handler,
        strategies        = strategies,
        risk_manager      = risk_mgr,
        execution_handler = execution,
        portfolio         = portfolio,
        trade_logger      = trade_logger,
        dashboard         = dashboard,
        daily_reporter    = daily_reporter,
        alert_manager     = alert_mgr,
    )

    trader.run()

    # ---- 结束后打印完整摘要 ----
    logger.info("=" * 60)
    logger.info("模拟实盘结束，最终状态：")
    portfolio.print_summary()

    # 打印回放统计
    logger.info(
        "回放统计 | 日期: %s | 共推送: %d/%d bar | 进度: %.1f%%",
        data_handler.sim_date,
        data_handler._replayed_count,
        data_handler._total_replay,
        data_handler.progress * 100,
    )


if __name__ == "__main__":
    main()
