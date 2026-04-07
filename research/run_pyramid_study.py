"""
research/run_pyramid_study.py — 金字塔加仓 + 分批止盈回测研究脚本

测试递减金字塔加仓 + 分批止盈联动对 3 个策略（TrendMomentum, High52W, VWAP）的效果。
通过 monkey-patch 策略的 on_bar() 和风控的 on_signal() 注入金字塔逻辑，不修改任何生产代码。

用法：
    python research/run_pyramid_study.py --strategy vwap
    python research/run_pyramid_study.py --strategy tm
    python research/run_pyramid_study.py --strategy h52w
    python research/run_pyramid_study.py --strategy all
"""
from __future__ import annotations

import argparse
import csv
import logging
import math
import os
import sys
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from queue import Queue
from typing import Optional

import yaml

# ---------------------------------------------------------------------------
# 项目根目录加入 sys.path
# ---------------------------------------------------------------------------
PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))
os.chdir(PROJECT_ROOT)

from core.events import Bar, DataEvent, SignalEvent, OrderSide

logging.basicConfig(
    level=logging.WARNING,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%H:%M:%S",
    handlers=[logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger("pyramid_study")
logger.setLevel(logging.INFO)

# 输出目录
REPORT_DIR = PROJECT_ROOT / "research" / "factor_reports"
REPORT_DIR.mkdir(parents=True, exist_ok=True)


# =============================================================================
# 工具函数（复用 run_factor_study.py 的模式）
# =============================================================================

def load_yaml(path: str | Path) -> dict:
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f)


def load_strategy_config(name: str) -> dict:
    """加载策略 YAML 并扁平化"""
    path = PROJECT_ROOT / "config" / "strategies" / f"{name}.yaml"
    with open(path, encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    flat: dict = {}
    for k, v in cfg.items():
        if isinstance(v, dict):
            flat.update(v)
        else:
            flat[k] = v
    return flat


def merge_configs(settings: dict, risk_cfg: dict) -> dict:
    merged = dict(settings)
    merged["risk"] = risk_cfg.get("risk", {})
    merged["contract_specs"] = risk_cfg.get("contract_specs", {})
    return merged


def annualize_return(total_return: float, start: str, end: str) -> float:
    """将总收益率年化"""
    from datetime import datetime as dt
    d0 = dt.strptime(start, "%Y-%m-%d")
    d1 = dt.strptime(end, "%Y-%m-%d")
    days = (d1 - d0).days
    if days <= 0:
        return 0.0
    years = days / 365.25
    if total_return <= -1:
        return -1.0
    return (1 + total_return) ** (1 / years) - 1


# =============================================================================
# ATR 计算
# =============================================================================

def calc_atr(bars: list[Bar], period: int = 14) -> float:
    """计算 ATR（True Range 简单平均）"""
    if len(bars) < period + 1:
        return 0.0
    trs = []
    for i in range(-period, 0):
        h = bars[i].high
        l = bars[i].low
        pc = bars[i - 1].close
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    return sum(trs) / len(trs) if trs else 0.0


# =============================================================================
# 金字塔配置
# =============================================================================

PYRAMID_CONFIGS = {
    "no_pyramid": {"enabled": False},
    "pyramid_basic": {
        "enabled": True,
        "max_pyramids": 3,
        "weights": [0.50, 0.30, 0.20],
        "min_profit_atr": 0.5,       # 首次加仓需浮盈 > 0.5×ATR
        "level_atr": [1.0, 2.0],     # 加仓1: 浮盈>1×ATR, 加仓2: 浮盈>2×ATR
        "tp1_atr": 1.5,
        "tp2_atr": 3.0,
        "tp1_close_pct": 0.50,
        "tp2_close_pct": 0.60,
        "trailing_atr": 2.0,
    },
    "pyramid_conservative": {
        "enabled": True,
        "max_pyramids": 2,
        "weights": [0.60, 0.40],
        "min_profit_atr": 1.0,
        "level_atr": [1.5],          # 只有一次加仓
        "tp1_atr": 2.0,
        "tp2_atr": 4.0,
        "tp1_close_pct": 0.50,
        "tp2_close_pct": 0.60,
        "trailing_atr": 2.5,
    },
    "pyramid_aggressive": {
        "enabled": True,
        "max_pyramids": 3,
        "weights": [0.40, 0.35, 0.25],
        "min_profit_atr": 0.3,
        "level_atr": [0.7, 1.5],
        "tp1_atr": 1.0,
        "tp2_atr": 2.0,
        "tp1_close_pct": 0.40,
        "tp2_close_pct": 0.50,
        "trailing_atr": 1.5,
    },
}


# =============================================================================
# PyramidManager — 金字塔加仓 + 分批止盈管理器
# =============================================================================

class PyramidManager:
    """
    金字塔加仓 + 分批止盈管理器。

    工作原理：
    1. monkey-patch 策略的 on_bar() —— 在原始 on_bar 执行完后，检查加仓和止盈条件
    2. monkey-patch 风控的 on_signal() —— 允许金字塔加仓信号通过（正常情况下会被拦截）
    3. 跟踪每个标的的金字塔状态（已加仓次数、入场均价、浮盈峰值等）
    """

    def __init__(self, config: dict):
        self.enabled = config.get("enabled", False)
        self.max_pyramids = config.get("max_pyramids", 3)
        self.weights = config.get("weights", [0.50, 0.30, 0.20])
        self.min_profit_atr = config.get("min_profit_atr", 0.5)
        self.level_atr = config.get("level_atr", [1.0, 2.0])
        self.tp1_atr = config.get("tp1_atr", 1.5)
        self.tp2_atr = config.get("tp2_atr", 3.0)
        self.tp1_close_pct = config.get("tp1_close_pct", 0.50)
        self.tp2_close_pct = config.get("tp2_close_pct", 0.60)
        self.trailing_atr = config.get("trailing_atr", 2.0)

        # 每标的金字塔状态
        # {symbol: {pyramid_count, entry_prices, atr_at_entry, peak_profit,
        #           tp1_done, tp2_done, trailing_active, trailing_stop}}
        self._state: dict[str, dict] = {}

        # 标记哪些信号是金字塔加仓信号（让风控放行）
        self._pyramid_signals: set[int] = set()  # signal id(signal) 集合

    def get_state(self, symbol: str) -> dict:
        if symbol not in self._state:
            self._state[symbol] = {
                "pyramid_count": 0,
                "entry_prices": [],
                "atr_at_entry": 0.0,
                "peak_profit_atr": 0.0,
                "tp1_done": False,
                "tp2_done": False,
                "trailing_active": False,
                "trailing_stop": 0.0,
            }
        return self._state[symbol]

    def reset_symbol(self, symbol: str):
        """平仓后重置该标的的金字塔状态"""
        self._state.pop(symbol, None)

    def on_first_entry(self, symbol: str, entry_price: float, atr: float):
        """首次开仓时初始化金字塔状态"""
        state = self.get_state(symbol)
        state["pyramid_count"] = 1
        state["entry_prices"] = [entry_price]
        state["atr_at_entry"] = atr
        state["peak_profit_atr"] = 0.0
        state["tp1_done"] = False
        state["tp2_done"] = False
        state["trailing_active"] = False
        state["trailing_stop"] = 0.0

    def is_pyramid_signal(self, signal: SignalEvent) -> bool:
        """检查某信号是否是金字塔管理器发出的加仓/止盈信号"""
        return id(signal) in self._pyramid_signals

    def check_pyramid_and_tp(self, strategy, execution_handler) -> None:
        """
        在每根 bar 的 on_bar 执行完后调用。
        检查所有持仓标的的加仓条件和止盈条件。
        """
        if not self.enabled:
            return

        for symbol in list(strategy.symbols):
            pos = strategy._position.get(symbol, 0)
            if pos == 0:
                # 无持仓，清理状态
                self.reset_symbol(symbol)
                continue

            bars = list(strategy._bar_buffer.get(symbol, []))
            if len(bars) < 15:
                continue

            current_price = bars[-1].close
            atr = calc_atr(bars, 14)
            if atr <= 0:
                continue

            state = self.get_state(symbol)

            # 如果金字塔状态未初始化（首仓在 patch 前已建立），则补初始化
            if state["pyramid_count"] == 0:
                # 推断入场价：从策略的 _open_positions 或 _open_stop 获取
                entry_price = self._infer_entry_price(strategy, symbol, current_price)
                state["pyramid_count"] = 1
                state["entry_prices"] = [entry_price]
                state["atr_at_entry"] = atr
                state["peak_profit_atr"] = 0.0

            is_long = pos > 0
            avg_entry = (sum(state["entry_prices"]) / len(state["entry_prices"])
                         if state["entry_prices"] else current_price)
            profit = (current_price - avg_entry) if is_long else (avg_entry - current_price)
            profit_atr = profit / atr if atr > 0 else 0.0

            # 更新浮盈峰值
            state["peak_profit_atr"] = max(state["peak_profit_atr"], profit_atr)

            # --- 分批止盈检查 ---
            self._check_take_profits(
                strategy, symbol, pos, is_long, current_price, profit_atr, atr, state
            )

            # --- 追踪止损检查 ---
            self._check_trailing_stop(
                strategy, symbol, pos, is_long, current_price, profit_atr, atr, state
            )

            # --- 加仓检查 ---
            self._check_pyramid_add(
                strategy, symbol, pos, is_long, current_price, profit_atr, atr, state
            )

    def _infer_entry_price(self, strategy, symbol: str, fallback: float) -> float:
        """从策略内部状态推断入场价"""
        # TM / H52W 有 _open_positions
        if hasattr(strategy, "_open_positions"):
            info = strategy._open_positions.get(symbol)
            if info and "entry_price" in info:
                return info["entry_price"]
        # VWAP 有 _open_stop（止损价），entry_price 不直接可获取
        # 尝试从 _position 和最近 bar 反推（近似值）
        return fallback

    def _check_take_profits(self, strategy, symbol: str, pos: int, is_long: bool,
                            price: float, profit_atr: float, atr: float, state: dict):
        """检查 TP1 / TP2 分批止盈"""
        abs_pos = abs(pos)

        # TP1: 浮盈 >= tp1_atr × ATR
        if not state["tp1_done"] and profit_atr >= self.tp1_atr:
            close_qty = max(1, int(abs_pos * self.tp1_close_pct))
            if close_qty > 0 and close_qty <= abs_pos:
                self._emit_close_signal(strategy, symbol, is_long, close_qty, price, "TP1")
                state["tp1_done"] = True
                return  # 一根 bar 只处理一个动作

        # TP2: 浮盈 >= tp2_atr × ATR
        if state["tp1_done"] and not state["tp2_done"] and profit_atr >= self.tp2_atr:
            remaining = abs_pos
            close_qty = max(1, int(remaining * self.tp2_close_pct))
            if close_qty > 0 and close_qty <= remaining:
                self._emit_close_signal(strategy, symbol, is_long, close_qty, price, "TP2")
                state["tp2_done"] = True
                # 激活追踪止损
                state["trailing_active"] = True
                trail_stop = (price - self.trailing_atr * atr) if is_long else (price + self.trailing_atr * atr)
                state["trailing_stop"] = trail_stop
                return

    def _check_trailing_stop(self, strategy, symbol: str, pos: int, is_long: bool,
                             price: float, profit_atr: float, atr: float, state: dict):
        """追踪止损（TP2 后剩余仓位）"""
        if not state["trailing_active"]:
            return

        abs_pos = abs(pos)
        if abs_pos == 0:
            return

        # 更新追踪止损
        if is_long:
            new_trail = price - self.trailing_atr * atr
            state["trailing_stop"] = max(state["trailing_stop"], new_trail)
            if price <= state["trailing_stop"]:
                self._emit_close_signal(strategy, symbol, is_long, abs_pos, price, "TrailStop")
                self.reset_symbol(symbol)
        else:
            new_trail = price + self.trailing_atr * atr
            state["trailing_stop"] = min(state["trailing_stop"], new_trail)
            if price >= state["trailing_stop"]:
                self._emit_close_signal(strategy, symbol, is_long, abs_pos, price, "TrailStop")
                self.reset_symbol(symbol)

    def _check_pyramid_add(self, strategy, symbol: str, pos: int, is_long: bool,
                           price: float, profit_atr: float, atr: float, state: dict):
        """检查金字塔加仓条件"""
        pyramid_count = state["pyramid_count"]

        # 已达最大加仓次数
        if pyramid_count >= self.max_pyramids:
            return

        # 当前层级的加仓 ATR 阈值
        level_idx = pyramid_count - 1  # 第2笔=level_atr[0], 第3笔=level_atr[1]
        if level_idx >= len(self.level_atr):
            return

        required_atr = self.level_atr[level_idx]

        # 浮盈必须 > min_profit_atr 且 >= 当前层级阈值
        if profit_atr < self.min_profit_atr or profit_atr < required_atr:
            return

        # 加仓权重
        weight_idx = pyramid_count  # 第2笔=weights[1], 第3笔=weights[2]
        if weight_idx >= len(self.weights):
            return
        weight = self.weights[weight_idx]

        # 止损设在入场均价（保本止损）
        avg_entry = sum(state["entry_prices"]) / len(state["entry_prices"])
        stop_price = avg_entry if is_long else avg_entry  # 保本止损

        side = OrderSide.BUY if is_long else OrderSide.SELL
        add_signal = SignalEvent(
            symbol=symbol,
            side=side,
            strength=weight,
            strategy=strategy.name,
            stop_loss=stop_price,
            take_profit=None,
        )

        # 标记为金字塔信号
        self._pyramid_signals.add(id(add_signal))

        strategy.event_queue.put(add_signal)

        # 更新状态
        state["pyramid_count"] += 1
        state["entry_prices"].append(price)

        logger.debug(
            "[Pyramid] 加仓 %s %s: level=%d, profit=%.2f ATR, weight=%.2f",
            symbol, side.value, state["pyramid_count"], profit_atr, weight,
        )

    def _emit_close_signal(self, strategy, symbol: str, is_long: bool,
                           close_qty: int, price: float, reason: str):
        """发出部分平仓信号"""
        side = OrderSide.SELL if is_long else OrderSide.BUY  # 反向平仓
        close_signal = SignalEvent(
            symbol=symbol,
            side=side,
            strength=1.0,
            strategy=strategy.name,
            stop_loss=None,
            take_profit=price,
        )
        close_signal.close_qty = close_qty

        # 标记为金字塔信号（让风控放行）
        self._pyramid_signals.add(id(close_signal))

        strategy.event_queue.put(close_signal)

        logger.debug(
            "[Pyramid] %s %s: qty=%d, price=%.2f",
            reason, symbol, close_qty, price,
        )


# =============================================================================
# Monkey-patch 注入
# =============================================================================

def inject_pyramid(strategy, risk_manager, pyramid_mgr: PyramidManager) -> None:
    """
    通过 monkey-patch 注入金字塔逻辑：
    1. patch 策略的 on_bar —— 在原始 on_bar 后执行金字塔检查
    2. patch 策略的 emit_signal —— 首次开仓时修改 strength 为首仓权重
    3. patch 风控的 calculate_quantity —— 用 strength 缩放风险预算
    4. patch 风控的 on_signal —— 允许金字塔加仓信号通过
    5. patch 策略的 on_fill —— 平仓时重置金字塔状态
    """
    if not pyramid_mgr.enabled:
        return

    # --- 1. Patch on_bar: 原始 on_bar 后检查金字塔加仓/止盈 ---
    original_on_bar = strategy.on_bar

    def patched_on_bar(event: DataEvent) -> None:
        original_on_bar(event)
        # on_bar 后检查金字塔条件
        pyramid_mgr.check_pyramid_and_tp(strategy, None)

    strategy.on_bar = patched_on_bar

    # --- 2. Patch emit_signal: 首次开仓时标记首仓权重 ---
    original_emit = strategy.emit_signal

    def patched_emit(signal: SignalEvent) -> None:
        # 检查是否是新开仓信号（当前无持仓）
        pos = strategy._position.get(signal.symbol, 0)
        if pos == 0 and signal.close_qty is None:
            # 新开仓：标记首仓权重（用于 calculate_quantity patch）
            signal.strength = pyramid_mgr.weights[0]
        original_emit(signal)

    strategy.emit_signal = patched_emit

    # --- 3. Patch calculate_quantity: 用 signal.strength 缩放风险预算 ---
    original_calc_qty = risk_manager.calculate_quantity

    def patched_calc_qty(signal: SignalEvent, account_equity: float) -> int:
        """在调用原始 calculate_quantity 前，临时缩放 _max_risk_per_trade"""
        original_risk = risk_manager._max_risk_per_trade
        # strength < 1.0 表示金字塔分配比例
        if signal.strength < 1.0:
            risk_manager._max_risk_per_trade = original_risk * signal.strength
        try:
            qty = original_calc_qty(signal, account_equity)
        finally:
            risk_manager._max_risk_per_trade = original_risk
        return qty

    risk_manager.calculate_quantity = patched_calc_qty

    # --- 4. Patch on_signal: 允许金字塔加仓信号通过 ---
    original_on_signal = risk_manager.on_signal

    def patched_on_signal(signal: SignalEvent) -> None:
        if pyramid_mgr.is_pyramid_signal(signal):
            # 金字塔信号：绕过同向拦截，但仍做基本风控检查
            existing_pos = 0
            if risk_manager._execution:
                existing_pos = risk_manager._execution.get_positions().get(signal.symbol, 0)

            if existing_pos != 0:
                existing_side = OrderSide.BUY if existing_pos > 0 else OrderSide.SELL

                # 平仓信号（反向）：直接放行
                if signal.side != existing_side:
                    from core.events import OrderEvent, OrderType
                    raw_close = abs(existing_pos)
                    close_qty = min(signal.close_qty, raw_close) if signal.close_qty is not None else raw_close
                    close_order = OrderEvent(
                        symbol=signal.symbol,
                        side=signal.side,
                        quantity=close_qty,
                        order_type=OrderType.MARKET,
                        strategy=signal.strategy,
                    )
                    risk_manager._emit_order(close_order)
                    return

                # 同向加仓信号：允许通过（核心改动！）
                if not risk_manager.is_trading_allowed():
                    # 但仍遵守日内风控
                    return

                equity = risk_manager._get_equity()
                qty = risk_manager.calculate_quantity(signal, equity)
                if qty <= 0:
                    return

                from core.events import OrderEvent, OrderType
                order = OrderEvent(
                    symbol=signal.symbol,
                    side=signal.side,
                    quantity=qty,
                    order_type=OrderType.MARKET,
                    strategy=signal.strategy,
                )
                risk_manager.state.daily_trades += 1
                risk_manager._emit_order(order)
                return

            # 清除信号标记（避免内存泄漏）
            pyramid_mgr._pyramid_signals.discard(id(signal))

        # 非金字塔信号：走正常风控
        original_on_signal(signal)

    risk_manager.on_signal = patched_on_signal

    # --- 5. Patch on_fill: 平仓时重置金字塔状态 ---
    original_on_fill = strategy.on_fill

    def patched_on_fill(symbol: str, side: OrderSide, quantity: int) -> None:
        original_on_fill(symbol, side, quantity)
        # 如果平仓后无持仓，重置金字塔状态
        new_pos = strategy._position.get(symbol, 0)
        if new_pos == 0:
            pyramid_mgr.reset_symbol(symbol)

    strategy.on_fill = patched_on_fill


# =============================================================================
# 策略配置和时间范围
# =============================================================================

STRATEGY_MAP = {
    "tm": "trend_momentum",
    "h52w": "high_52w",
    "vwap": "vwap_revert",
}

# 全量数据（金字塔是结构性改进，不分 IS/OOS）
TIME_RANGES = {
    "tm":   {"start": "2021-01-01", "end": "2026-03-20"},
    "h52w": {"start": "2021-01-01", "end": "2026-03-20"},
    "vwap": {"start": "2025-02-01", "end": "2026-03-20"},
}


# =============================================================================
# 回测组装
# =============================================================================

def run_single_backtest(
    strategy_name: str,
    pyramid_config: dict,
    config_label: str,
    start: str,
    end: str,
) -> dict:
    """组装引擎运行一次回测，返回绩效指标 dict"""
    from data.historical_handler import HistoricalDataHandler
    from execution.simulated_execution import SimulatedExecutionHandler
    from risk.risk_manager import BasicRiskManager
    from portfolio.portfolio import BasicPortfolio
    from backtest.engine import BacktestEngine
    from run_backtest import build_strategy

    settings = load_yaml(PROJECT_ROOT / "config" / "settings.yaml")
    risk_cfg = load_yaml(PROJECT_ROOT / "config" / "risk.yaml")

    # 策略配置
    if strategy_name == "vwap_revert":
        strat_params = load_strategy_config("vwap_revert_opt")
        risk_profile = "risk"
    elif strategy_name == "trend_momentum":
        strat_params = load_strategy_config("trend_momentum")
        risk_profile = "swing"
    elif strategy_name == "high_52w":
        strat_params = load_strategy_config("high_52w")
        risk_profile = "swing"
    else:
        raise ValueError(f"不支持的策略: {strategy_name}")

    # 风控 profile
    if risk_profile == "swing":
        risk_cfg_effective = dict(risk_cfg)
        risk_cfg_effective["risk"] = risk_cfg["risk_swing"]
    else:
        risk_cfg_effective = risk_cfg

    config = merge_configs(settings, risk_cfg_effective)

    # 标的和时间框架
    if strategy_name in ("trend_momentum", "high_52w"):
        symbols = strat_params.get("stock_pool", [])
        is_futures = False
        allow_overnight = True
    else:
        symbols = strat_params.get("symbols", ["MES"])
        is_futures = True
        allow_overnight = False

    timeframe = strat_params.get("timeframe", "1min")

    # Regime 过滤（VWAP 需要）
    if strat_params.get("regime_filter_enabled"):
        try:
            from data.market_regime import MarketRegimeClassifier
            stocks_db = config.get("database", {}).get("stocks_path", "data/db/stocks_data.db")
            clf = MarketRegimeClassifier(stocks_db_path=stocks_db)
            regimes = clf.compute(start="2021-01-01", end=end)
            strat_params["regime_daily_map"] = clf.prev_day_map(regimes)
        except Exception as e:
            logger.warning("Regime map 计算失败: %s", e)
            strat_params["regime_daily_map"] = {}

    queue = Queue()

    data_handler = HistoricalDataHandler(
        symbols=symbols,
        timeframe=timeframe,
        event_queue=queue,
        config=config,
        start=start,
        end=end,
        is_futures=is_futures,
    )

    if data_handler.total_bars == 0:
        logger.warning("[%s] 无数据 (%s ~ %s)，跳过", config_label, start, end)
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

    # 构建策略
    strategy = build_strategy(strategy_name, symbols, queue, strat_params)

    # 注入金字塔逻辑
    pyramid_mgr = PyramidManager(pyramid_config)
    inject_pyramid(strategy, risk_mgr, pyramid_mgr)

    engine = BacktestEngine(
        data_handler=data_handler,
        strategies=[strategy],
        risk_manager=risk_mgr,
        execution_handler=execution,
        portfolio=portfolio,
        show_progress=False,
        allow_overnight=allow_overnight,
    )

    engine.run()

    # 提取指标
    stats = portfolio.get_performance_stats()
    if not stats:
        return {}

    return stats


# =============================================================================
# 结果数据结构
# =============================================================================

@dataclass
class PyramidResult:
    strategy: str
    config_label: str
    annual_return: float = 0.0
    total_return: float = 0.0
    max_drawdown: float = 0.0
    sharpe_ratio: float = 0.0
    win_rate: float = 0.0
    profit_factor: float = 0.0
    total_trades: int = 0
    avg_trade_pnl: float = 0.0


# =============================================================================
# 核心流程
# =============================================================================

def run_strategy_pyramid(strat_key: str) -> list[PyramidResult]:
    """运行一个策略的所有金字塔配置"""
    strat_name = STRATEGY_MAP[strat_key]
    time_range = TIME_RANGES[strat_key]
    start, end = time_range["start"], time_range["end"]
    results: list[PyramidResult] = []

    total = len(PYRAMID_CONFIGS)
    count = 0

    for config_label, pyramid_cfg in PYRAMID_CONFIGS.items():
        count += 1
        label = f"{strat_key}_{config_label}"
        logger.info("[%d/%d] 运行: %s (%s ~ %s)", count, total, label, start, end)

        t0 = time.time()
        stats = run_single_backtest(strat_name, pyramid_cfg, label, start, end)
        elapsed = time.time() - t0

        if not stats:
            logger.warning("  -> 无结果，跳过")
            results.append(PyramidResult(strategy=strat_key, config_label=config_label))
            continue

        tr = stats.get("total_return", 0.0)
        ann = annualize_return(tr, start, end)

        r = PyramidResult(
            strategy=strat_key,
            config_label=config_label,
            annual_return=ann,
            total_return=tr,
            max_drawdown=stats.get("max_drawdown", 0.0),
            sharpe_ratio=stats.get("sharpe_ratio", 0.0),
            win_rate=stats.get("win_rate", 0.0),
            profit_factor=stats.get("profit_factor", 0.0),
            total_trades=stats.get("total_trades", 0),
            avg_trade_pnl=stats.get("avg_trade_pnl", 0.0),
        )
        results.append(r)

        logger.info(
            "  -> 年化=%.2f%% MDD=%.2f%% Sharpe=%.3f WR=%.1f%% PF=%.2f 笔数=%d [%.1fs]",
            ann * 100, r.max_drawdown * 100, r.sharpe_ratio,
            r.win_rate * 100, r.profit_factor, r.total_trades, elapsed,
        )

    return results


# =============================================================================
# 输出报表
# =============================================================================

def print_results_table(results: list[PyramidResult], strat_key: str) -> None:
    """终端打印对比表"""
    print(f"\n{'=' * 110}")
    print(f"  金字塔加仓研究结果 — {strat_key.upper()} 策略")
    time_range = TIME_RANGES[strat_key]
    print(f"  数据范围: {time_range['start']} ~ {time_range['end']}")
    print(f"{'=' * 110}")

    header = (
        f"{'配置':<26s} | "
        f"{'年化%':>8s} {'MDD%':>8s} {'Sharpe':>8s} {'胜率%':>7s} "
        f"{'PF':>7s} {'笔数':>6s} {'均PnL':>8s} | {'vs基准':>8s}"
    )
    print(header)
    print("-" * 110)

    # 基准（no_pyramid）
    baseline = None
    for r in results:
        if r.config_label == "no_pyramid":
            baseline = r
            break

    for r in results:
        if r.total_trades == 0:
            print(f"{r.config_label:<26s} | {'N/A':>8s} {'N/A':>8s} {'N/A':>8s} "
                  f"{'N/A':>7s} {'N/A':>7s} {'N/A':>6s} {'N/A':>8s} | {'N/A':>8s}")
            continue

        vs_baseline = ""
        if baseline and baseline.total_trades > 0 and r.config_label != "no_pyramid":
            diff = (r.annual_return - baseline.annual_return) * 100
            vs_baseline = f"{diff:>+7.2f}pp"
        elif r.config_label == "no_pyramid":
            vs_baseline = "   --   "

        print(
            f"{r.config_label:<26s} | "
            f"{r.annual_return * 100:>+7.2f}% "
            f"{r.max_drawdown * 100:>7.2f}% "
            f"{r.sharpe_ratio:>8.3f} "
            f"{r.win_rate * 100:>6.1f}% "
            f"{r.profit_factor:>7.2f} "
            f"{r.total_trades:>6d} "
            f"{r.avg_trade_pnl:>8.2f} | "
            f"{vs_baseline:>8s}"
        )

    print(f"{'=' * 110}\n")


def save_results_csv(results: list[PyramidResult], strat_key: str) -> Path:
    """保存结果为 CSV"""
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    path = REPORT_DIR / f"pyramid_{strat_key}_{ts}.csv"
    fieldnames = [
        "strategy", "config_label",
        "annual_return", "total_return", "max_drawdown",
        "sharpe_ratio", "win_rate", "profit_factor", "total_trades", "avg_trade_pnl",
    ]
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for r in results:
            writer.writerow({
                "strategy": r.strategy,
                "config_label": r.config_label,
                "annual_return": f"{r.annual_return:.6f}",
                "total_return": f"{r.total_return:.6f}",
                "max_drawdown": f"{r.max_drawdown:.6f}",
                "sharpe_ratio": f"{r.sharpe_ratio:.3f}",
                "win_rate": f"{r.win_rate:.4f}",
                "profit_factor": f"{r.profit_factor:.3f}",
                "total_trades": r.total_trades,
                "avg_trade_pnl": f"{r.avg_trade_pnl:.2f}",
            })
    logger.info("CSV 已保存: %s", path)
    return path


# =============================================================================
# 主函数
# =============================================================================

def main():
    parser = argparse.ArgumentParser(description="金字塔加仓 + 分批止盈回测研究")
    parser.add_argument(
        "--strategy", required=True,
        choices=["tm", "h52w", "vwap", "all"],
        help="策略: tm=TrendMomentum, h52w=High52W, vwap=VWAP, all=全部",
    )
    args = parser.parse_args()

    strategies = ["tm", "h52w", "vwap"] if args.strategy == "all" else [args.strategy]

    all_csvs = []
    for strat_key in strategies:
        logger.info("=" * 60)
        logger.info("开始金字塔研究: %s", strat_key.upper())
        logger.info("=" * 60)

        t0 = time.time()

        results = run_strategy_pyramid(strat_key)

        print_results_table(results, strat_key)
        csv_path = save_results_csv(results, strat_key)
        all_csvs.append(csv_path)

        elapsed = time.time() - t0
        logger.info("%s 完成，耗时 %.1f 秒，CSV: %s", strat_key.upper(), elapsed, csv_path)

    if len(all_csvs) > 1:
        print("\n所有 CSV 报告:")
        for p in all_csvs:
            print(f"  {p}")


if __name__ == "__main__":
    main()
