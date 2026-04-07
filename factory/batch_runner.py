"""
factory/batch_runner.py — 批量回测调度器

对注册表中所有策略 × 标的列表，逐一运行回测，
收集 BacktestResult 供后续筛选。

性能优化：
  - 数据缓存：同一 symbol+timeframe 只从 SQLite 读取一次
  - 日志压制：回测期间仅保留 WARNING+ 级别，减少 I/O 开销
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from queue import Queue
from typing import Optional

import yaml

from core.events import Bar, DataEvent
from factory.registry import StrategyRegistry

logger = logging.getLogger(__name__)


class _CachedDataHandler:
    """轻量级数据处理器，从预加载的 DataFrame 回放 Bar 事件，避免重复读 SQLite。"""

    def __init__(self, cached_data: dict, cached_timeline: list,
                 total: int, event_queue: Queue, symbols: list[str]):
        self._data = cached_data          # {symbol: DataFrame}
        self._timeline = cached_timeline   # sorted timestamps
        self._cursor = 0
        self._total = total
        self.event_queue = event_queue
        self.symbols = symbols

    @property
    def total_bars(self) -> int:
        return self._total

    def stream_next(self) -> bool:
        if self._cursor >= len(self._timeline):
            return False
        ts = self._timeline[self._cursor]
        self._cursor += 1
        event = DataEvent()
        for symbol in self.symbols:
            df = self._data.get(symbol)
            if df is None or ts not in df.index:
                continue
            row = df.loc[ts]
            bar = Bar(
                symbol=symbol,
                timestamp=ts.to_pydatetime(),
                open=float(row["open"]),
                high=float(row["high"]),
                low=float(row["low"]),
                close=float(row["close"]),
                volume=int(row["volume"]),
            )
            event.bars[symbol] = bar
        if event.bars:
            self.event_queue.put(event)
        return True


@dataclass
class BacktestResult:
    """单次回测结果"""
    strategy_id: str
    mechanism: str
    symbol: str
    # 核心指标
    total_trades: int = 0
    win_rate: float = 0.0
    avg_win: float = 0.0
    avg_loss: float = 0.0
    expectancy: float = 0.0        # 期望R = WR*avgW - (1-WR)*avgL
    profit_factor: float = 0.0
    sharpe: float = 0.0
    calmar: float = 0.0
    max_drawdown: float = 0.0
    total_return: float = 0.0
    # 日收益序列（用于相关性分析）
    daily_returns: list[float] = field(default_factory=list)
    # 元信息
    is_baseline: bool = False
    error: Optional[str] = None


def _load_yaml(path: str) -> dict:
    p = Path(path)
    if not p.exists():
        return {}
    with open(p, encoding="utf-8") as f:
        cfg = yaml.safe_load(f) or {}
    flat: dict = {}
    for key, value in cfg.items():
        if isinstance(value, dict):
            flat.update(value)
        else:
            flat[key] = value
    return flat


class BatchRunner:
    """批量回测调度器"""

    def __init__(
        self,
        registry: StrategyRegistry,
        symbols: list[str],
        start: str,
        end: Optional[str] = None,
        settings_path: str = "config/settings.yaml",
        risk_path: str = "config/risk.yaml",
        relaxed_risk: bool = False,
        zero_commission: bool = False,
        long_only: bool = False,
        cooldown_bars: int = 0,
        timeframe_override: Optional[str] = None,
    ):
        self.registry = registry
        self.symbols = symbols
        self.start = start
        self.end = end
        self._relaxed_risk = relaxed_risk
        self._zero_commission = zero_commission
        self._long_only = long_only
        self._cooldown_bars = cooldown_bars
        self._timeframe_override = timeframe_override
        self._settings = self._load_config(settings_path)
        self._risk_cfg = self._load_config(risk_path)

    @staticmethod
    def _load_config(path: str) -> dict:
        p = Path(path)
        if not p.exists():
            logger.warning("配置文件不存在: %s", path)
            return {}
        with open(p, encoding="utf-8") as f:
            return yaml.safe_load(f) or {}

    def _merge_configs(self, settings: dict, risk_cfg: dict) -> dict:
        merged = dict(settings)
        merged["risk"] = dict(risk_cfg.get("risk", {}))
        merged["contract_specs"] = risk_cfg.get("contract_specs", {})

        if self._relaxed_risk:
            merged["risk"]["max_consecutive_losses"] = 999
            merged["risk"]["max_trades_per_day"] = 999
            merged["risk"]["max_daily_loss"] = 0.99  # 99%
            logger.info("风控放宽模式: 无连续亏损限制, 无日内交易次数限制")

        if self._zero_commission:
            if "backtest" not in merged:
                merged["backtest"] = {}
            merged["backtest"]["commission_per_contract"] = 0.0
            merged["backtest"]["commission_per_share"] = 0.0
            merged["backtest"]["commission_min_per_order"] = 0.0
            merged["backtest"]["slippage_ticks"] = 0
            logger.info("零佣金模式: 回测不计手续费和滑点")

        return merged

    def run_all(self, strategy_ids: list[str] | None = None) -> list[BacktestResult]:
        """运行所有（或指定的）策略回测"""
        infos = self.registry.list_all()
        if strategy_ids:
            infos = [s for s in infos if s.strategy_id in strategy_ids]

        results = []
        total = len(infos) * len(self.symbols)
        logger.info("开始批量回测: %d 策略 × %d 标的 = %d 次", len(infos), len(self.symbols), total)

        # ---- 预加载数据缓存（同一 symbol+timeframe 只读一次）----
        self._data_cache: dict[str, object] = {}  # key = "symbol|timeframe"
        self._preload_data(infos)

        t_start = time.time()
        for info in infos:
            for symbol in self.symbols:
                t0 = time.time()
                result = self._run_single(info, symbol)
                elapsed = time.time() - t0
                results.append(result)
                status = "OK" if result.error is None else f"ERR: {result.error}"
                logger.info("[%d/%d] %s × %s: trades=%d sharpe=%.2f (%.1fs) %s",
                           len(results), total, info.strategy_id, symbol,
                           result.total_trades, result.sharpe, elapsed, status)

        total_time = time.time() - t_start
        logger.info("批量回测完成: %d 结果, 总耗时 %.0f秒 (%.1f分钟)",
                     len(results), total_time, total_time / 60)
        return results

    def _preload_data(self, infos) -> None:
        """预加载所有需要的 symbol+timeframe 数据到缓存"""
        from data.historical_handler import HistoricalDataHandler

        config = self._merge_configs(self._settings, self._risk_cfg)
        seen = set()

        for info in infos:
            strat_params = _load_yaml(info.config_path) if info.config_path else {}
            timeframe = self._timeframe_override or strat_params.get("timeframe", "5min")
            for symbol in self.symbols:
                cache_key = f"{symbol}|{timeframe}"
                if cache_key in seen:
                    continue
                seen.add(cache_key)

                handler = HistoricalDataHandler(
                    symbols=[symbol], timeframe=timeframe,
                    event_queue=Queue(), config=config,
                    start=self.start, end=self.end, is_futures=False,
                )
                # 缓存原始 DataFrame 和时间线
                self._data_cache[cache_key] = {
                    "data": handler._data,
                    "timeline": handler._timeline,
                    "total_bars": handler.total_bars,
                }
        logger.info("数据预加载完成: %d 个 symbol×timeframe 组合", len(self._data_cache))

    def _apply_mechanism_overrides(self, info, params: dict) -> None:
        """根据策略机制类型注入优化参数"""
        mech = info.mechanism
        sid = info.strategy_id
        tf = self._timeframe_override or params.get("timeframe", "5min")

        if mech == "breakout":
            # 仅对验证有效的策略使用 3R（覆盖 YAML 2.0）
            if sid in ("atr_breakout", "orb_volume", "momentum_open_only"):
                params["tp_ratio"] = 3.0

        elif mech == "mean_reversion":
            # Touch 模式：触及带边即入场（而非等待反转确认）
            params["mr_entry_mode"] = "touch"
            params.setdefault("mr_candle_pct", 0.4)
            params.setdefault("mr_atr_stop_mult", 2.0)
            params.setdefault("mr_tp_band_pct", 0.4)
            params["mr_rsi_oversold"] = 30
            params["mr_rsi_overbought"] = 70

        elif mech == "trend":
            # 收紧 trailing stop（覆盖 YAML，2.0 ATR 实测远优于 3.0）
            params["trailing_atr_mult"] = 2.0
            # Breakeven stop: 1R 盈利后移至保本
            params.setdefault("tr_breakeven_r", 1.0)

    def _run_single(self, info, symbol: str) -> BacktestResult:
        """运行单个策略×标的回测"""
        result = BacktestResult(
            strategy_id=info.strategy_id,
            mechanism=info.mechanism,
            symbol=symbol,
            is_baseline=info.is_baseline,
        )

        try:
            from data.historical_handler import HistoricalDataHandler
            from execution.simulated_execution import SimulatedExecutionHandler
            from risk.risk_manager import BasicRiskManager
            from portfolio.portfolio import BasicPortfolio
            from backtest.engine import BacktestEngine

            # 加载策略 YAML
            strat_params = _load_yaml(info.config_path) if info.config_path else {}
            timeframe = self._timeframe_override or strat_params.get("timeframe", "5min")
            strat_params["timeframe"] = timeframe

            config = self._merge_configs(self._settings, self._risk_cfg)
            queue = Queue()

            # ---- 使用缓存数据创建轻量级 DataHandler ----
            cache_key = f"{symbol}|{timeframe}"
            cached = self._data_cache.get(cache_key)

            if cached and cached["total_bars"] > 0:
                data_handler = _CachedDataHandler(
                    cached_data=cached["data"],
                    cached_timeline=cached["timeline"],
                    total=cached["total_bars"],
                    event_queue=queue,
                    symbols=[symbol],
                )
            else:
                data_handler = HistoricalDataHandler(
                    symbols=[symbol], timeframe=timeframe,
                    event_queue=queue, config=config,
                    start=self.start, end=self.end, is_futures=False,
                )

            if data_handler.total_bars == 0:
                result.error = "无数据"
                return result

            initial_equity = config.get("account", {}).get("initial_equity", 100000)
            execution = SimulatedExecutionHandler(
                event_queue=queue, config=config, initial_equity=initial_equity
            )
            execution.connect()

            risk_mgr = BasicRiskManager(
                event_queue=queue, config=config, execution_handler=execution
            )

            portfolio = BasicPortfolio(
                initial_equity=initial_equity, config=config,
                risk_manager=risk_mgr, execution_handler=execution
            )

            # 注入 regime map（如需要）
            if strat_params.get("regime_filter_enabled") or strat_params.get("allowed_regimes"):
                try:
                    from data.market_regime import MarketRegimeClassifier
                    stocks_db = config.get("database", {}).get("stocks_path", "data/db/stocks_data.db")
                    clf = MarketRegimeClassifier(stocks_db_path=stocks_db)
                    regimes = clf.compute(start="2021-01-01", end=self.end)
                    strat_params["regime_daily_map"] = clf.prev_day_map(regimes)
                except Exception:
                    strat_params["regime_daily_map"] = {}

            # 注入 pipeline 级别参数
            if self._long_only:
                strat_params["long_only"] = True
            if self._cooldown_bars > 0:
                strat_params["cooldown_bars"] = self._cooldown_bars

            # ---- v6 机制级别参数优化 ----
            self._apply_mechanism_overrides(info, strat_params)

            strategy = self.registry.instantiate(
                info.strategy_id, [symbol], queue, strat_params
            )

            engine = BacktestEngine(
                data_handler=data_handler,
                strategies=[strategy],
                risk_manager=risk_mgr,
                execution_handler=execution,
                portfolio=portfolio,
                show_progress=False,
                allow_overnight=False,
            )

            # ---- 回测期间压制日志（仅保留 WARNING+）----
            noisy_loggers = [
                "core.strategy", "core.risk_manager", "core.execution_handler",
                "risk.risk_manager", "execution.simulated_execution",
                "backtest.engine", "data.historical_handler",
                "data.market_regime", "portfolio.portfolio",
            ]
            # 也压制所有 strategies.* 日志
            noisy_loggers.extend(
                name for name in logging.Logger.manager.loggerDict
                if name.startswith("strategies.")
            )
            # 压制 factory 自身子模块日志（避免预加载时留下的 logger）
            noisy_loggers.extend(
                name for name in logging.Logger.manager.loggerDict
                if name.startswith("factory.") and name != "factory.batch_runner"
            )
            saved_levels = {}
            for name in noisy_loggers:
                lg = logging.getLogger(name)
                saved_levels[name] = lg.level
                lg.setLevel(logging.ERROR)

            try:
                engine.run()
            finally:
                # 恢复日志级别
                for name, level in saved_levels.items():
                    logging.getLogger(name).setLevel(level)

            # 提取指标
            self._extract_metrics(portfolio, result)

        except Exception as e:
            result.error = str(e)
            logger.warning("[%s × %s] 回测失败: %s", info.strategy_id, symbol, e)

        return result

    def _extract_metrics(self, portfolio, result: BacktestResult) -> None:
        """从 Portfolio 提取回测指标（使用日收益计算 Sharpe）"""
        import math

        # ---- 逐笔交易指标 ----
        trade_pnls = portfolio._compute_trade_pnls()
        result.total_trades = len(trade_pnls)

        if result.total_trades > 0:
            wins = [p for p in trade_pnls if p > 0]
            losses = [p for p in trade_pnls if p < 0]
            result.win_rate = len(wins) / result.total_trades
            result.avg_win = sum(wins) / len(wins) if wins else 0
            result.avg_loss = abs(sum(losses) / len(losses)) if losses else 0

            # 标准 profit factor = gross_profit / gross_loss
            gross_profit = sum(wins) if wins else 0
            gross_loss = abs(sum(losses)) if losses else 0
            result.profit_factor = gross_profit / gross_loss if gross_loss > 0 else 0.0

            # expectancy in R-multiples
            if result.avg_loss > 0:
                result.expectancy = (
                    result.win_rate * result.avg_win / result.avg_loss
                    - (1 - result.win_rate)
                )

        # ---- 权益曲线 → 日收益 → Sharpe ----
        equity_curve = getattr(portfolio, '_equity_curve', [])
        if len(equity_curve) < 2:
            return

        # 按日聚合权益（每天最后一个点）
        daily_equity = {}
        for pt in equity_curve:
            day = pt.timestamp.date() if hasattr(pt.timestamp, 'date') else pt.timestamp
            daily_equity[day] = pt.equity

        days = sorted(daily_equity.keys())
        if len(days) < 2:
            return

        equities = [daily_equity[d] for d in days]

        # 日收益率
        daily_returns = []
        for i in range(1, len(equities)):
            if equities[i-1] > 0:
                daily_returns.append(equities[i] / equities[i-1] - 1)

        result.daily_returns = daily_returns

        # 总回报
        result.total_return = (equities[-1] - equities[0]) / equities[0] if equities[0] > 0 else 0

        # 最大回撤
        peak = equities[0]
        max_dd = 0.0
        for eq in equities:
            peak = max(peak, eq)
            dd = (peak - eq) / peak if peak > 0 else 0
            max_dd = max(max_dd, dd)
        result.max_drawdown = max_dd

        # Sharpe（日收益年化, sqrt(252)）
        if len(daily_returns) > 1:
            import statistics
            mean_r = statistics.mean(daily_returns)
            std_r = statistics.stdev(daily_returns)
            if std_r > 0:
                result.sharpe = (mean_r / std_r) * math.sqrt(252)
            else:
                result.sharpe = 0.0

        # Calmar = 年化回报 / 最大回撤
        n_years = len(days) / 252
        if n_years > 0 and result.max_drawdown > 0:
            annualized_return = (1 + result.total_return) ** (1 / n_years) - 1
            result.calmar = annualized_return / result.max_drawdown
        else:
            result.calmar = 0.0
