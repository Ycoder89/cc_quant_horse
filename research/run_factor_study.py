"""
research/run_factor_study.py — 因子增强回测研究脚本

测试 9 个量化因子对 3 个策略（TrendMomentum、High52W、VWAP）的增强效果。
通过 monkey-patch strategy.emit_signal() 注入因子过滤，不修改任何生产代码。

用法：
    conda run -n quant_trading python research/run_factor_study.py --strategy vwap
    conda run -n quant_trading python research/run_factor_study.py --strategy tm
    conda run -n quant_trading python research/run_factor_study.py --strategy h52w
    conda run -n quant_trading python research/run_factor_study.py --strategy all
"""
from __future__ import annotations

import argparse
import csv
import json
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

from core.events import Bar, SignalEvent, OrderSide

logging.basicConfig(
    level=logging.WARNING,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%H:%M:%S",
    handlers=[logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger("factor_study")
logger.setLevel(logging.INFO)

# 输出目录
REPORT_DIR = PROJECT_ROOT / "research" / "factor_reports"
REPORT_DIR.mkdir(parents=True, exist_ok=True)


# =============================================================================
# 工具函数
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


# =============================================================================
# 因子过滤器基类 & 9 个因子
# =============================================================================

class FactorFilter:
    """因子过滤器基类"""
    name: str = "base"

    def should_allow(self, signal: SignalEvent, bar_buffer: dict[str, deque[Bar]]) -> bool:
        """返回 True 表示放行信号，False 表示拦截"""
        return True


# ---- A 类：成交量因子 ----

class VolumeBreakoutFilter(FactorFilter):
    """A1: 成交量突破 — volume > SMA(vol, 20) * vol_mult"""

    def __init__(self, vol_mult: float = 1.5):
        self.name = f"A1_VolBreakout_{vol_mult}"
        self.vol_mult = vol_mult

    def should_allow(self, signal: SignalEvent, bar_buffer: dict[str, deque[Bar]]) -> bool:
        bars = list(bar_buffer.get(signal.symbol, []))
        if len(bars) < 21:
            return True  # 数据不足，放行
        vols = [b.volume for b in bars[-21:-1]]  # 最近 20 根（不含当前）
        avg_vol = sum(vols) / len(vols) if vols else 0
        current_vol = bars[-1].volume
        return current_vol > avg_vol * self.vol_mult


class OBVDivergenceFilter(FactorFilter):
    """A2: OBV 背离 — 价格创 N 日新高但 OBV 未创新高 → 拦截"""

    def __init__(self, lookback: int = 10):
        self.name = f"A2_OBVDiv_{lookback}"
        self.lookback = lookback

    def should_allow(self, signal: SignalEvent, bar_buffer: dict[str, deque[Bar]]) -> bool:
        bars = list(bar_buffer.get(signal.symbol, []))
        n = self.lookback + 1
        if len(bars) < n:
            return True

        recent = bars[-n:]
        # 计算 OBV 序列
        obvs = [0.0]
        for i in range(1, len(recent)):
            if recent[i].close > recent[i - 1].close:
                obvs.append(obvs[-1] + recent[i].volume)
            elif recent[i].close < recent[i - 1].close:
                obvs.append(obvs[-1] - recent[i].volume)
            else:
                obvs.append(obvs[-1])

        # 价格创 N 日新高
        closes = [b.close for b in recent]
        price_new_high = closes[-1] >= max(closes[:-1])

        # OBV 也应该创新高
        obv_new_high = obvs[-1] >= max(obvs[:-1])

        if signal.side == OrderSide.BUY and price_new_high and not obv_new_high:
            return False  # 多头背离 → 拦截
        return True


class VolumeWeightedZFilter(FactorFilter):
    """A3: 成交量加权 Z — 低成交量时拦截（仅用于 VWAP 策略）"""

    def __init__(self, min_vol_ratio: float = 0.8):
        self.name = f"A3_VolWeightZ_{min_vol_ratio}"
        self.min_vol_ratio = min_vol_ratio

    def should_allow(self, signal: SignalEvent, bar_buffer: dict[str, deque[Bar]]) -> bool:
        bars = list(bar_buffer.get(signal.symbol, []))
        if len(bars) < 21:
            return True
        vols = [b.volume for b in bars[-21:-1]]
        avg_vol = sum(vols) / len(vols) if vols else 1
        current_vol = bars[-1].volume
        return current_vol >= avg_vol * self.min_vol_ratio


# ---- B 类：动量/振荡因子 ----

class MACDConfirmFilter(FactorFilter):
    """B1: MACD histogram 同向确认"""

    def __init__(self, fast: int = 12, slow: int = 26, signal_period: int = 9):
        self.name = "B1_MACDConfirm"
        self.fast = fast
        self.slow = slow
        self.signal_period = signal_period

    def _ema(self, values: list[float], period: int) -> list[float]:
        if not values:
            return []
        mult = 2.0 / (period + 1)
        result = [values[0]]
        for v in values[1:]:
            result.append(v * mult + result[-1] * (1 - mult))
        return result

    def should_allow(self, signal: SignalEvent, bar_buffer: dict[str, deque[Bar]]) -> bool:
        bars = list(bar_buffer.get(signal.symbol, []))
        if len(bars) < self.slow + self.signal_period + 5:
            return True
        closes = [b.close for b in bars]
        ema_fast = self._ema(closes, self.fast)
        ema_slow = self._ema(closes, self.slow)
        macd_line = [f - s for f, s in zip(ema_fast, ema_slow)]
        signal_line = self._ema(macd_line, self.signal_period)
        histogram = macd_line[-1] - signal_line[-1]

        if signal.side == OrderSide.BUY and histogram <= 0:
            return False
        if signal.side == OrderSide.SELL and histogram >= 0:
            return False
        return True


class RSIRangeFilter(FactorFilter):
    """B2: RSI 区间过滤 — RSI 不在 [rsi_low, rsi_high] 内 → 拦截"""

    def __init__(self, period: int = 14, rsi_low: float = 30, rsi_high: float = 70):
        self.name = f"B2_RSI_{period}_{rsi_low}_{rsi_high}"
        self.period = period
        self.rsi_low = rsi_low
        self.rsi_high = rsi_high

    def _compute_rsi(self, closes: list[float]) -> float:
        if len(closes) < self.period + 1:
            return 50.0
        changes = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
        gains = [max(c, 0) for c in changes[-self.period:]]
        losses = [abs(min(c, 0)) for c in changes[-self.period:]]
        avg_gain = sum(gains) / self.period
        avg_loss = sum(losses) / self.period
        if avg_loss == 0:
            return 100.0
        rs = avg_gain / avg_loss
        return 100 - 100 / (1 + rs)

    def should_allow(self, signal: SignalEvent, bar_buffer: dict[str, deque[Bar]]) -> bool:
        bars = list(bar_buffer.get(signal.symbol, []))
        if len(bars) < self.period + 2:
            return True
        closes = [b.close for b in bars]
        rsi = self._compute_rsi(closes)

        if signal.side == OrderSide.BUY:
            return self.rsi_low <= rsi <= self.rsi_high
        if signal.side == OrderSide.SELL:
            return self.rsi_low <= rsi <= self.rsi_high
        return True


# ---- C 类：波动率因子 ----

def _compute_atr(bars: list[Bar], period: int) -> float:
    """计算 ATR（True Range 简单平均）"""
    if len(bars) < period + 1:
        return 0.0
    trs = []
    for i in range(-period, 0):
        h = bars[i].high
        l = bars[i].low
        pc = bars[i - 1].close
        tr = max(h - l, abs(h - pc), abs(l - pc))
        trs.append(tr)
    return sum(trs) / len(trs) if trs else 0.0


class ATRSqueezeFilter(FactorFilter):
    """C1: ATR squeeze — ATR(5)/ATR(20) < threshold → 拦截"""

    def __init__(self, squeeze_threshold: float = 0.75):
        self.name = f"C1_ATRSqueeze_{squeeze_threshold}"
        self.squeeze_threshold = squeeze_threshold

    def should_allow(self, signal: SignalEvent, bar_buffer: dict[str, deque[Bar]]) -> bool:
        bars = list(bar_buffer.get(signal.symbol, []))
        if len(bars) < 22:
            return True
        atr5 = _compute_atr(bars, 5)
        atr20 = _compute_atr(bars, 20)
        if atr20 == 0:
            return True
        ratio = atr5 / atr20
        return ratio >= self.squeeze_threshold


class KeltnerSqueezeFilter(FactorFilter):
    """C2: Keltner Squeeze — BB 在 KC 内 → squeeze → 拦截"""

    def __init__(self, bb_period: int = 20, bb_mult: float = 2.0,
                 kc_period: int = 20, kc_mult: float = 1.5):
        self.name = "C2_KeltnerSqueeze"
        self.bb_period = bb_period
        self.bb_mult = bb_mult
        self.kc_period = kc_period
        self.kc_mult = kc_mult

    def should_allow(self, signal: SignalEvent, bar_buffer: dict[str, deque[Bar]]) -> bool:
        bars = list(bar_buffer.get(signal.symbol, []))
        if len(bars) < max(self.bb_period, self.kc_period) + 2:
            return True

        closes = [b.close for b in bars[-self.bb_period:]]
        mean_c = sum(closes) / len(closes)
        std_c = (sum((c - mean_c) ** 2 for c in closes) / len(closes)) ** 0.5

        bb_upper = mean_c + self.bb_mult * std_c
        bb_lower = mean_c - self.bb_mult * std_c

        # Keltner Channel
        atr = _compute_atr(bars, self.kc_period)
        kc_upper = mean_c + self.kc_mult * atr
        kc_lower = mean_c - self.kc_mult * atr

        # Squeeze: BB inside KC
        if bb_upper < kc_upper and bb_lower > kc_lower:
            return False  # In squeeze → 拦截
        return True


# ---- D 类：多时框架/趋势因子 ----

class WeeklyTrendFilter(FactorFilter):
    """D1: 周线趋势 — 从 1H 聚合周线，EMA8 > EMA21 才做多"""

    def __init__(self):
        self.name = "D1_WeeklyTrend"

    def _ema_val(self, values: list[float], period: int) -> float:
        if not values:
            return 0.0
        mult = 2.0 / (period + 1)
        result = values[0]
        for v in values[1:]:
            result = v * mult + result * (1 - mult)
        return result

    def should_allow(self, signal: SignalEvent, bar_buffer: dict[str, deque[Bar]]) -> bool:
        bars = list(bar_buffer.get(signal.symbol, []))
        if len(bars) < 200:
            return True  # 数据不足，放行

        # 从 bars 聚合周线（按 ISO week）
        weekly: dict[tuple[int, int], list[Bar]] = {}
        for b in bars:
            key = (b.timestamp.isocalendar()[0], b.timestamp.isocalendar()[1])
            weekly.setdefault(key, []).append(b)

        week_closes = []
        for key in sorted(weekly.keys()):
            wbars = weekly[key]
            week_closes.append(wbars[-1].close)

        if len(week_closes) < 22:
            return True

        ema8 = self._ema_val(week_closes, 8)
        ema21 = self._ema_val(week_closes, 21)

        if signal.side == OrderSide.BUY and ema8 < ema21:
            return False
        if signal.side == OrderSide.SELL and ema8 > ema21:
            return False
        return True


class ATRRatioFilter(FactorFilter):
    """D2: ATR 比率 — ATR(5)/ATR(50) >= threshold → 允许（高波动才交易）"""

    def __init__(self, ratio_threshold: float = 1.0):
        self.name = f"D2_ATRRatio_{ratio_threshold}"
        self.ratio_threshold = ratio_threshold

    def should_allow(self, signal: SignalEvent, bar_buffer: dict[str, deque[Bar]]) -> bool:
        bars = list(bar_buffer.get(signal.symbol, []))
        if len(bars) < 52:
            return True
        atr5 = _compute_atr(bars, 5)
        atr50 = _compute_atr(bars, 50)
        if atr50 == 0:
            return True
        return (atr5 / atr50) >= self.ratio_threshold


# =============================================================================
# Monkey-patch 注入
# =============================================================================

def inject_filters(strategy, filters: list[FactorFilter]) -> None:
    """
    通过 monkey-patch 在 emit_signal 前插入因子过滤。
    不修改任何生产代码。
    """
    if not filters:
        return

    original_emit = strategy.emit_signal

    def patched_emit(signal: SignalEvent) -> None:
        for f in filters:
            if not f.should_allow(signal, strategy._bar_buffer):
                return  # 被因子拦截，不发信号
        original_emit(signal)

    strategy.emit_signal = patched_emit


# =============================================================================
# 回测组装
# =============================================================================

def run_single_backtest(
    strategy_name: str,
    filters: list[FactorFilter],
    start: str,
    end: str,
    label: str,
) -> dict:
    """组装引擎运行一次回测，返回绩效指标 dict"""
    from data.historical_handler import HistoricalDataHandler
    from execution.simulated_execution import SimulatedExecutionHandler
    from risk.risk_manager import BasicRiskManager
    from portfolio.portfolio import BasicPortfolio
    from backtest.engine import BacktestEngine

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
        logger.warning("[%s] 无数据 (%s ~ %s)，跳过", label, start, end)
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
    from run_backtest import build_strategy
    strategy = build_strategy(strategy_name, symbols, queue, strat_params)

    # 注入因子过滤
    inject_filters(strategy, filters)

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
# 指标提取与年化计算
# =============================================================================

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
# 因子×策略矩阵
# =============================================================================

FACTOR_MATRIX = {
    "tm": {
        "baseline": [],
        # A 类
        "A1_Vol_1.2": [VolumeBreakoutFilter(1.2)],
        "A1_Vol_1.5": [VolumeBreakoutFilter(1.5)],
        "A1_Vol_2.0": [VolumeBreakoutFilter(2.0)],
        "A2_OBV_5": [OBVDivergenceFilter(5)],
        "A2_OBV_10": [OBVDivergenceFilter(10)],
        # B 类
        "B1_MACD": [MACDConfirmFilter()],
        "B2_RSI_30_70": [RSIRangeFilter(14, 30, 70)],
        "B2_RSI_40_60": [RSIRangeFilter(14, 40, 60)],
        # C 类
        "C1_Squeeze_0.6": [ATRSqueezeFilter(0.6)],
        "C1_Squeeze_0.75": [ATRSqueezeFilter(0.75)],
        "C2_Keltner": [KeltnerSqueezeFilter()],
        # D 类
        "D1_Weekly": [WeeklyTrendFilter()],
        "D2_ATR_0.8": [ATRRatioFilter(0.8)],
        "D2_ATR_1.0": [ATRRatioFilter(1.0)],
    },
    "h52w": {
        "baseline": [],
        # A 类
        "A1_Vol_1.2": [VolumeBreakoutFilter(1.2)],
        "A1_Vol_1.5": [VolumeBreakoutFilter(1.5)],
        "A1_Vol_2.0": [VolumeBreakoutFilter(2.0)],
        "A2_OBV_5": [OBVDivergenceFilter(5)],
        "A2_OBV_10": [OBVDivergenceFilter(10)],
        # B 类（无 MACD，H52W 入场逻辑与 MACD 不兼容）
        "B2_RSI_30_70": [RSIRangeFilter(14, 30, 70)],
        "B2_RSI_40_60": [RSIRangeFilter(14, 40, 60)],
        # C 类
        "C1_Squeeze_0.6": [ATRSqueezeFilter(0.6)],
        "C1_Squeeze_0.75": [ATRSqueezeFilter(0.75)],
        "C2_Keltner": [KeltnerSqueezeFilter()],
        # D 类
        "D1_Weekly": [WeeklyTrendFilter()],
        "D2_ATR_0.8": [ATRRatioFilter(0.8)],
        "D2_ATR_1.0": [ATRRatioFilter(1.0)],
    },
    "vwap": {
        "baseline": [],
        "A1_Vol_1.5": [VolumeBreakoutFilter(1.5)],
        "A3_VolZ_0.8": [VolumeWeightedZFilter(0.8)],
        "C1_Squeeze_0.75": [ATRSqueezeFilter(0.75)],
        "B2_RSI_30_70": [RSIRangeFilter(14, 30, 70)],
    },
}

# IS/OOS 时间划分
TIME_SPLITS = {
    "tm":   {"is_start": "2021-01-01", "is_end": "2024-06-30",
             "oos_start": "2024-07-01", "oos_end": "2026-03-20"},
    "h52w": {"is_start": "2021-01-01", "is_end": "2024-06-30",
             "oos_start": "2024-07-01", "oos_end": "2026-03-20"},
    "vwap": {"is_start": "2025-02-01", "is_end": "2025-11-15",
             "oos_start": "2025-11-16", "oos_end": "2026-03-20"},
}

STRATEGY_MAP = {
    "tm": "trend_momentum",
    "h52w": "high_52w",
    "vwap": "vwap_revert",
}


# =============================================================================
# 核心流程
# =============================================================================

@dataclass
class FactorResult:
    strategy: str
    factor_label: str
    period: str  # "IS" or "OOS"
    annual_return: float = 0.0
    total_return: float = 0.0
    max_drawdown: float = 0.0
    sharpe_ratio: float = 0.0
    win_rate: float = 0.0
    profit_factor: float = 0.0
    total_trades: int = 0
    raw_stats: dict = field(default_factory=dict)


def run_strategy_factors(strat_key: str) -> list[FactorResult]:
    """运行一个策略的所有因子测试（IS + OOS）"""
    strat_name = STRATEGY_MAP[strat_key]
    matrix = FACTOR_MATRIX[strat_key]
    splits = TIME_SPLITS[strat_key]
    results: list[FactorResult] = []

    total = len(matrix) * 2  # IS + OOS
    count = 0

    for factor_label, filters in matrix.items():
        for period, (start, end) in [
            ("IS", (splits["is_start"], splits["is_end"])),
            ("OOS", (splits["oos_start"], splits["oos_end"])),
        ]:
            count += 1
            label = f"{strat_key}_{factor_label}_{period}"
            logger.info("[%d/%d] 运行: %s", count, total, label)

            t0 = time.time()
            stats = run_single_backtest(strat_name, filters, start, end, label)
            elapsed = time.time() - t0

            if not stats:
                logger.warning("  -> 无结果，跳过")
                results.append(FactorResult(
                    strategy=strat_key, factor_label=factor_label, period=period))
                continue

            tr = stats.get("total_return", 0.0)
            ann = annualize_return(tr, start, end)

            r = FactorResult(
                strategy=strat_key,
                factor_label=factor_label,
                period=period,
                annual_return=ann,
                total_return=tr,
                max_drawdown=stats.get("max_drawdown", 0.0),
                sharpe_ratio=stats.get("sharpe_ratio", 0.0),
                win_rate=stats.get("win_rate", 0.0),
                profit_factor=stats.get("profit_factor", 0.0),
                total_trades=stats.get("total_trades", 0),
                raw_stats=stats,
            )
            results.append(r)

            logger.info(
                "  -> 年化=%.2f%% MDD=%.2f%% Sharpe=%.3f WR=%.1f%% PF=%.2f 笔数=%d [%.1fs]",
                ann * 100, r.max_drawdown * 100, r.sharpe_ratio,
                r.win_rate * 100, r.profit_factor, r.total_trades, elapsed,
            )

    return results


def find_best_factors(results: list[FactorResult], strat_key: str) -> list[str]:
    """
    根据成功标准选出最佳因子。
    标准：年化 >= 基准、MDD <= 基准*0.85、至少 3 项达标 + OOS 验证。
    """
    # 找基准
    baseline_is = None
    baseline_oos = None
    for r in results:
        if r.factor_label == "baseline":
            if r.period == "IS":
                baseline_is = r
            elif r.period == "OOS":
                baseline_oos = r

    if baseline_is is None or baseline_oos is None:
        logger.warning("未找到基准结果")
        return []

    best = []
    factor_labels = [fl for fl in FACTOR_MATRIX[strat_key] if fl != "baseline"]

    for fl in factor_labels:
        is_r = next((r for r in results if r.factor_label == fl and r.period == "IS"), None)
        oos_r = next((r for r in results if r.factor_label == fl and r.period == "OOS"), None)

        if is_r is None or oos_r is None:
            continue
        if is_r.total_trades == 0:
            continue

        # 评分标准（IS）
        score = 0
        # 1. 年化 >= 基准
        if is_r.annual_return >= baseline_is.annual_return:
            score += 1
        # 2. MDD <= 基准 * 0.85（改善 15%+）
        if baseline_is.max_drawdown > 0 and is_r.max_drawdown <= baseline_is.max_drawdown * 0.85:
            score += 1
        # 3. Sharpe >= 基准
        if is_r.sharpe_ratio >= baseline_is.sharpe_ratio:
            score += 1
        # 4. WR >= 基准
        if is_r.win_rate >= baseline_is.win_rate:
            score += 1
        # 5. PF >= 基准
        if is_r.profit_factor >= baseline_is.profit_factor:
            score += 1

        # OOS 验证：年化 >= 0 且 MDD 不超基准 OOS 的 1.2x
        oos_pass = (
            oos_r.annual_return >= 0
            and (baseline_oos.max_drawdown == 0
                 or oos_r.max_drawdown <= baseline_oos.max_drawdown * 1.2)
        )

        if score >= 3 and oos_pass:
            best.append(fl)
            logger.info("  [PASS] %s: IS得分=%d/5, OOS年化=%.2f%%, OOS_MDD=%.2f%%",
                        fl, score, oos_r.annual_return * 100, oos_r.max_drawdown * 100)
        else:
            logger.info("  [FAIL] %s: IS得分=%d/5, OOS验证=%s",
                        fl, score, "通过" if oos_pass else "失败")

    return best


def run_best_combo(strat_key: str, best_factors: list[str], results: list[FactorResult]) -> list[FactorResult]:
    """测试最佳因子组合"""
    if len(best_factors) < 2:
        logger.info("最佳因子不足 2 个，跳过组合测试")
        return []

    # 合并所有最佳因子
    all_filters = []
    for fl in best_factors:
        all_filters.extend(FACTOR_MATRIX[strat_key][fl])

    splits = TIME_SPLITS[strat_key]
    strat_name = STRATEGY_MAP[strat_key]
    combo_results: list[FactorResult] = []
    combo_label = "COMBO_" + "+".join(best_factors[:4])  # 截短

    for period, (start, end) in [
        ("IS", (splits["is_start"], splits["is_end"])),
        ("OOS", (splits["oos_start"], splits["oos_end"])),
    ]:
        label = f"{strat_key}_{combo_label}_{period}"
        logger.info("运行组合: %s", label)

        stats = run_single_backtest(strat_name, all_filters, start, end, label)
        if not stats:
            continue

        tr = stats.get("total_return", 0.0)
        ann = annualize_return(tr, start, end)

        r = FactorResult(
            strategy=strat_key,
            factor_label=combo_label,
            period=period,
            annual_return=ann,
            total_return=tr,
            max_drawdown=stats.get("max_drawdown", 0.0),
            sharpe_ratio=stats.get("sharpe_ratio", 0.0),
            win_rate=stats.get("win_rate", 0.0),
            profit_factor=stats.get("profit_factor", 0.0),
            total_trades=stats.get("total_trades", 0),
            raw_stats=stats,
        )
        combo_results.append(r)

        logger.info(
            "  -> 年化=%.2f%% MDD=%.2f%% Sharpe=%.3f WR=%.1f%% PF=%.2f 笔数=%d",
            ann * 100, r.max_drawdown * 100, r.sharpe_ratio,
            r.win_rate * 100, r.profit_factor, r.total_trades,
        )

    return combo_results


# =============================================================================
# 输出报表
# =============================================================================

def print_results_table(results: list[FactorResult], strat_key: str) -> None:
    """终端打印 IS/OOS 对比表"""
    print(f"\n{'=' * 120}")
    print(f"  因子增强研究结果 — {strat_key.upper()} 策略")
    print(f"{'=' * 120}")

    # 按 IS / OOS 分组
    is_results = {r.factor_label: r for r in results if r.period == "IS"}
    oos_results = {r.factor_label: r for r in results if r.period == "OOS"}

    header = (
        f"{'因子':<28s} | "
        f"{'IS年化':>8s} {'IS_MDD':>8s} {'IS_SR':>7s} {'IS_WR':>7s} {'IS_PF':>7s} {'IS_N':>5s} | "
        f"{'OOS年化':>8s} {'OOS_MDD':>8s} {'OOS_SR':>7s} {'OOS_WR':>7s} {'OOS_PF':>7s} {'OOS_N':>5s}"
    )
    print(header)
    print("-" * 120)

    # 排序：baseline 在最前
    all_labels = list(dict.fromkeys(r.factor_label for r in results))
    if "baseline" in all_labels:
        all_labels.remove("baseline")
        all_labels.insert(0, "baseline")

    for fl in all_labels:
        is_r = is_results.get(fl)
        oos_r = oos_results.get(fl)

        def fmt(r: Optional[FactorResult]) -> str:
            if r is None or r.total_trades == 0:
                return f"{'N/A':>8s} {'N/A':>8s} {'N/A':>7s} {'N/A':>7s} {'N/A':>7s} {'N/A':>5s}"
            return (
                f"{r.annual_return * 100:>7.2f}% "
                f"{r.max_drawdown * 100:>7.2f}% "
                f"{r.sharpe_ratio:>7.3f} "
                f"{r.win_rate * 100:>6.1f}% "
                f"{r.profit_factor:>7.2f} "
                f"{r.total_trades:>5d}"
            )

        marker = " ***" if fl.startswith("COMBO") else ""
        display_name = fl[:27] if len(fl) > 27 else fl
        print(f"{display_name:<28s} | {fmt(is_r)} | {fmt(oos_r)}{marker}")

    print(f"{'=' * 120}\n")


def save_results_csv(results: list[FactorResult], strat_key: str) -> Path:
    """保存结果为 CSV"""
    path = REPORT_DIR / f"factor_study_{strat_key}.csv"
    fieldnames = [
        "strategy", "factor_label", "period",
        "annual_return", "total_return", "max_drawdown",
        "sharpe_ratio", "win_rate", "profit_factor", "total_trades",
    ]
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for r in results:
            writer.writerow({
                "strategy": r.strategy,
                "factor_label": r.factor_label,
                "period": r.period,
                "annual_return": f"{r.annual_return:.6f}",
                "total_return": f"{r.total_return:.6f}",
                "max_drawdown": f"{r.max_drawdown:.6f}",
                "sharpe_ratio": f"{r.sharpe_ratio:.3f}",
                "win_rate": f"{r.win_rate:.4f}",
                "profit_factor": f"{r.profit_factor:.3f}",
                "total_trades": r.total_trades,
            })
    logger.info("CSV 已保存: %s", path)
    return path


# =============================================================================
# 主函数
# =============================================================================

def main():
    parser = argparse.ArgumentParser(description="因子增强回测研究")
    parser.add_argument(
        "--strategy", required=True,
        choices=["tm", "h52w", "vwap", "all"],
        help="策略: tm=TrendMomentum, h52w=High52W, vwap=VWAP, all=全部",
    )
    args = parser.parse_args()

    strategies = ["tm", "h52w", "vwap"] if args.strategy == "all" else [args.strategy]

    for strat_key in strategies:
        logger.info("=" * 60)
        logger.info("开始因子研究: %s", strat_key.upper())
        logger.info("=" * 60)

        t0 = time.time()

        # 1. 运行所有因子
        results = run_strategy_factors(strat_key)

        # 2. 找最佳因子
        logger.info("\n--- 筛选最佳因子 ---")
        best = find_best_factors(results, strat_key)
        logger.info("最佳因子: %s", best if best else "(无)")

        # 3. 测试组合
        if best:
            combo_results = run_best_combo(strat_key, best, results)
            results.extend(combo_results)

        # 4. 打印和保存
        print_results_table(results, strat_key)
        csv_path = save_results_csv(results, strat_key)

        elapsed = time.time() - t0
        logger.info("%s 完成，耗时 %.1f 秒，CSV: %s", strat_key.upper(), elapsed, csv_path)


if __name__ == "__main__":
    main()
