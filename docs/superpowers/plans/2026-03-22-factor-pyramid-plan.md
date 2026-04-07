# 量化因子增强 + 金字塔加仓 实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 回测验证9个量化因子对TM/H52W/VWAP三个策略的增强效果，以及递减金字塔+分批止盈对中线策略的提升效果。

**Architecture:** 两个独立研究脚本（`research/run_factor_study.py` 和 `research/run_pyramid_study.py`），通过 `emit_signal` monkey-patch 注入因子过滤和金字塔逻辑，不修改任何生产代码。复用现有 `run_backtest.py` 的组装模式（HistoricalDataHandler + BacktestEngine + BasicPortfolio）。

**Tech Stack:** Python 3.11, pandas, numpy, backtest engine（现有），multiprocessing

**Spec:** `docs/superpowers/specs/2026-03-22-factor-pyramid-design.md`

---

## File Structure

### 新建文件
| 文件 | 职责 |
|------|------|
| `research/run_factor_study.py` | 因子增强回测主脚本（9因子 × 3策略，IS/OOS划分，对比表输出） |
| `research/run_pyramid_study.py` | 金字塔+分批止盈回测脚本（3策略 × 4配置） |
| `research/factor_reports/` | CSV结果输出目录（已创建） |

### 不修改的文件
- `strategies/*.py` — 生产策略代码，不动
- `core/events.py` — 事件定义，不动
- `risk/risk_manager.py` — 风控层，不动（金字塔仅在研究脚本中模拟）
- `config/` — YAML配置，不动

---

## Task 1: 因子研究脚本 — 基础框架

**Files:**
- Create: `research/run_factor_study.py`

- [ ] **Step 1: 创建脚本骨架**

```python
# research/run_factor_study.py
"""
因子增强回测研究（第41天）

用法：
    conda activate quant_trading
    cd d:/Python_Projects/cc_quant_horse
    python research/run_factor_study.py --strategy tm        # TrendMomentum
    python research/run_factor_study.py --strategy h52w      # High52W
    python research/run_factor_study.py --strategy vwap      # VWAP
    python research/run_factor_study.py --strategy all       # 全部
"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import argparse
import logging
import numpy as np
import pandas as pd
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from queue import Queue

import yaml

from backtest.engine import BacktestEngine
from backtest.portfolio import BasicPortfolio
from data.historical_handler import HistoricalDataHandler
from execution.simulated_execution import SimulatedExecutionHandler
from risk.risk_manager import BasicRiskManager
from strategies.trend_momentum import TrendMomentumStrategy
from strategies.high_52w import High52WStrategy
from strategies.vwap_revert import VWAPRevertStrategy

logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(message)s")
logger = logging.getLogger("factor_study")
logger.setLevel(logging.INFO)

REPORT_DIR = Path("research/factor_reports")
REPORT_DIR.mkdir(parents=True, exist_ok=True)
```

- [ ] **Step 2: 实现 9 个 FactorFilter 类**

```python
# =========================================================================
# 因子过滤器
# =========================================================================
class FactorFilter:
    """因子过滤器基类"""
    name: str = "base"
    def should_allow_entry(self, bars: list, symbol: str, side) -> bool:
        return True

class VolumeBreakoutFilter(FactorFilter):
    """A1: 成交量突破确认"""
    def __init__(self, vol_mult: float = 1.5, lookback: int = 20):
        self.name = f"vol_brk_{vol_mult}"
        self.vol_mult = vol_mult
        self.lookback = lookback

    def should_allow_entry(self, bars, symbol, side):
        if len(bars) < self.lookback + 1:
            return True
        recent = bars[-(self.lookback + 1):]
        volumes = [b.volume for b in recent[:-1]]
        avg_vol = sum(volumes) / len(volumes) if volumes else 0
        current_vol = recent[-1].volume
        return avg_vol > 0 and current_vol >= avg_vol * self.vol_mult

class OBVDivergenceFilter(FactorFilter):
    """A2: OBV背离检测 — 价格创新高但OBV未创新高则拦截"""
    def __init__(self, lookback: int = 20):
        self.name = f"obv_div_{lookback}"
        self.lookback = lookback

    def should_allow_entry(self, bars, symbol, side):
        if len(bars) < self.lookback + 1:
            return True
        from core.events import OrderSide
        if side != OrderSide.BUY:
            return True  # OBV背离只检查做多
        recent = bars[-self.lookback:]
        # 计算OBV
        obv = [0.0]
        for i in range(1, len(recent)):
            if recent[i].close > recent[i-1].close:
                obv.append(obv[-1] + recent[i].volume)
            elif recent[i].close < recent[i-1].close:
                obv.append(obv[-1] - recent[i].volume)
            else:
                obv.append(obv[-1])
        # 价格是否创新高
        closes = [b.close for b in recent]
        price_at_high = closes[-1] >= max(closes[:-1]) if len(closes) > 1 else False
        obv_at_high = obv[-1] >= max(obv[:-1]) if len(obv) > 1 else False
        # 价格创新高但OBV没有 → 背离 → 拦截
        if price_at_high and not obv_at_high:
            return False
        return True

class VolumeWeightedZFilter(FactorFilter):
    """A3: 成交量加权Z-score（仅VWAP策略用）— 作为额外过滤"""
    def __init__(self, min_vol_ratio: float = 0.8):
        self.name = f"vwz_{min_vol_ratio}"
        self.min_vol_ratio = min_vol_ratio

    def should_allow_entry(self, bars, symbol, side):
        if len(bars) < 20:
            return True
        recent = bars[-20:]
        avg_vol = sum(b.volume for b in recent) / len(recent)
        current_vol = recent[-1].volume
        # 低成交量时Z-score信号不可靠 → 拦截
        return avg_vol > 0 and current_vol >= avg_vol * self.min_vol_ratio

class MACDConfirmFilter(FactorFilter):
    """B1: MACD柱状图确认"""
    def __init__(self, fast=12, slow=26, signal_period=9):
        self.name = "macd_confirm"
        self.fast = fast
        self.slow = slow
        self.signal_period = signal_period

    def _ema(self, values, period):
        if len(values) < period:
            return values[-1] if values else 0
        mult = 2 / (period + 1)
        ema = sum(values[:period]) / period
        for v in values[period:]:
            ema = (v - ema) * mult + ema
        return ema

    def should_allow_entry(self, bars, symbol, side):
        if len(bars) < self.slow + self.signal_period:
            return True
        from core.events import OrderSide
        closes = [b.close for b in bars]
        fast_ema = self._ema(closes, self.fast)
        slow_ema = self._ema(closes, self.slow)
        macd_line = fast_ema - slow_ema
        # 简化：计算最近signal_period个MACD值的EMA作为signal line
        macd_values = []
        for i in range(self.signal_period + 1):
            idx = len(closes) - self.signal_period - 1 + i
            if idx < self.slow:
                continue
            subset = closes[:idx+1]
            f = self._ema(subset, self.fast)
            s = self._ema(subset, self.slow)
            macd_values.append(f - s)
        if not macd_values:
            return True
        signal_line = self._ema(macd_values, min(self.signal_period, len(macd_values)))
        histogram = macd_line - signal_line
        if side == OrderSide.BUY:
            return histogram > 0
        else:
            return histogram < 0

class RSIRangeFilter(FactorFilter):
    """B2: RSI区间过滤"""
    def __init__(self, period=14, rsi_low=40, rsi_high=70):
        self.name = f"rsi_{rsi_low}_{rsi_high}"
        self.period = period
        self.rsi_low = rsi_low
        self.rsi_high = rsi_high

    def should_allow_entry(self, bars, symbol, side):
        if len(bars) < self.period + 1:
            return True
        closes = [b.close for b in bars[-(self.period + 1):]]
        gains, losses = [], []
        for i in range(1, len(closes)):
            diff = closes[i] - closes[i-1]
            gains.append(max(diff, 0))
            losses.append(max(-diff, 0))
        avg_gain = sum(gains) / len(gains) if gains else 0
        avg_loss = sum(losses) / len(losses) if losses else 1
        if avg_loss == 0:
            rsi = 100.0
        else:
            rs = avg_gain / avg_loss
            rsi = 100 - 100 / (1 + rs)
        return self.rsi_low <= rsi <= self.rsi_high

class ATRSqueezeFilter(FactorFilter):
    """C1: ATR收缩扩张"""
    def __init__(self, squeeze_threshold=0.75):
        self.name = f"atr_sq_{squeeze_threshold}"
        self.squeeze_threshold = squeeze_threshold

    def _atr(self, bars, period):
        if len(bars) < period + 1:
            return 0
        trs = []
        for i in range(-period, 0):
            h = bars[i].high
            l = bars[i].low
            pc = bars[i-1].close
            tr = max(h - l, abs(h - pc), abs(l - pc))
            trs.append(tr)
        return sum(trs) / len(trs) if trs else 0

    def should_allow_entry(self, bars, symbol, side):
        if len(bars) < 25:
            return True
        atr5 = self._atr(bars, 5)
        atr20 = self._atr(bars, 20)
        if atr20 == 0:
            return True
        ratio = atr5 / atr20
        # squeeze状态（低波动）后扩张 → 允许；仍在squeeze中 → 拦截
        # 当ratio从<threshold回升到>1.0说明扩张，允许入场
        # 当ratio > threshold（正常波动）也允许
        return ratio >= self.squeeze_threshold

class KeltnerSqueezeFilter(FactorFilter):
    """C2: Keltner Channel Squeeze"""
    def __init__(self, kc_period=20, kc_mult=1.5, bb_period=20, bb_std=2.0):
        self.name = "keltner_sq"
        self.kc_period = kc_period
        self.kc_mult = kc_mult
        self.bb_period = bb_period
        self.bb_std = bb_std

    def should_allow_entry(self, bars, symbol, side):
        if len(bars) < max(self.kc_period, self.bb_period) + 5:
            return True
        recent = bars[-self.bb_period:]
        closes = [b.close for b in recent]
        # BB
        mean_c = sum(closes) / len(closes)
        std_c = (sum((c - mean_c)**2 for c in closes) / len(closes)) ** 0.5
        bb_upper = mean_c + self.bb_std * std_c
        bb_lower = mean_c - self.bb_std * std_c
        # KC (基于ATR)
        kc_bars = bars[-self.kc_period - 1:]
        trs = []
        for i in range(1, len(kc_bars)):
            h, l, pc = kc_bars[i].high, kc_bars[i].low, kc_bars[i-1].close
            trs.append(max(h - l, abs(h - pc), abs(l - pc)))
        atr = sum(trs[-self.kc_period:]) / self.kc_period if trs else 0
        kc_upper = mean_c + self.kc_mult * atr
        kc_lower = mean_c - self.kc_mult * atr
        # squeeze = BB在KC内部
        in_squeeze = bb_upper < kc_upper and bb_lower > kc_lower
        # squeeze释放时允许入场（非squeeze状态）
        return not in_squeeze

class WeeklyTrendFilter(FactorFilter):
    """D1: 周线趋势确认 — 从1H bar聚合周线"""
    def __init__(self, fast=8, slow=21):
        self.name = f"weekly_{fast}_{slow}"
        self.fast = fast
        self.slow = slow
        self._weekly_cache: dict[str, list[float]] = {}

    def _ema(self, values, period):
        if len(values) < period:
            return values[-1] if values else 0
        mult = 2 / (period + 1)
        ema = sum(values[:period]) / period
        for v in values[period:]:
            ema = (v - ema) * mult + ema
        return ema

    def should_allow_entry(self, bars, symbol, side):
        # 从bars聚合周线收盘价（每5个交易日=1周）
        # 对于1H数据，约6.5h×5天=32-33根=一周
        # 简化：每25根1H bar取一个周收盘（近似）
        if len(bars) < self.slow * 25:
            return True  # 数据不够，放行
        from core.events import OrderSide
        # 每25根取最后一根的close作为周收盘
        weekly_closes = []
        for i in range(0, len(bars) - 24, 25):
            weekly_closes.append(bars[i + 24].close)
        if len(weekly_closes) < self.slow:
            return True
        ema_fast = self._ema(weekly_closes, self.fast)
        ema_slow = self._ema(weekly_closes, self.slow)
        if side == OrderSide.BUY:
            return ema_fast > ema_slow  # 周线上升趋势才做多
        else:
            return ema_fast < ema_slow

class ATRRatioFilter(FactorFilter):
    """D2: 高低ATR比 — 短ATR/长ATR判断趋势加速"""
    def __init__(self, ratio_threshold=1.2):
        self.name = f"atr_ratio_{ratio_threshold}"
        self.ratio_threshold = ratio_threshold

    def _atr(self, bars, period):
        if len(bars) < period + 1:
            return 0
        trs = []
        for i in range(-period, 0):
            h = bars[i].high
            l = bars[i].low
            pc = bars[i-1].close
            tr = max(h - l, abs(h - pc), abs(l - pc))
            trs.append(tr)
        return sum(trs) / len(trs) if trs else 0

    def should_allow_entry(self, bars, symbol, side):
        if len(bars) < 55:
            return True
        atr5 = self._atr(bars, 5)
        atr50 = self._atr(bars, 50)
        if atr50 == 0:
            return True
        return (atr5 / atr50) >= self.ratio_threshold
```

- [ ] **Step 3: 实现回测运行函数**

```python
# =========================================================================
# 回测运行函数
# =========================================================================

def load_yaml(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    flat = {}
    for k, v in cfg.items():
        if isinstance(v, dict):
            flat.update(v)
        else:
            flat[k] = v
    return flat

def load_settings() -> dict:
    with open("config/settings.yaml", encoding="utf-8") as f:
        return yaml.safe_load(f)

def load_risk(profile: str = "risk") -> dict:
    with open("config/risk.yaml", encoding="utf-8") as f:
        risk = yaml.safe_load(f)
    return risk.get(profile, risk.get("risk", {}))

def inject_filters(strategy, filters: list[FactorFilter]):
    """在 emit_signal 层注入因子过滤（不修改策略内部状态机）"""
    original_emit = strategy.emit_signal
    bar_buffer = strategy._bar_buffer

    def filtered_emit(signal):
        bars = list(bar_buffer.get(signal.symbol, []))
        for f in filters:
            if not f.should_allow_entry(bars, signal.symbol, signal.side):
                return  # 因子拦截
        original_emit(signal)

    strategy.emit_signal = filtered_emit

def run_single_backtest(
    strategy_name: str,
    filters: list[FactorFilter],
    start: str,
    end: str,
    label: str = "",
) -> dict:
    """运行单次回测，返回绩效指标"""
    queue = Queue()
    settings = load_settings()

    # 根据策略类型确定配置
    if strategy_name == "tm":
        strat_params = load_yaml("config/strategies/trend_momentum.yaml")
        symbols = strat_params.get("stock_pool", [])
        is_futures = False
        risk_profile = "risk_swing"
        allow_overnight = True
        timeframe = "1hour"
    elif strategy_name == "h52w":
        strat_params = load_yaml("config/strategies/high_52w.yaml")
        symbols = strat_params.get("stock_pool", [])
        is_futures = False
        risk_profile = "risk_swing"
        allow_overnight = True
        timeframe = "1hour"
    elif strategy_name == "vwap":
        strat_params = load_yaml("config/strategies/vwap_revert_opt.yaml")
        symbols = ["MES"]
        is_futures = True
        risk_profile = "risk"
        allow_overnight = False
        timeframe = "1min"
    else:
        raise ValueError(f"Unknown strategy: {strategy_name}")

    risk_cfg = load_risk(risk_profile)
    config = {**settings, **risk_cfg}
    config["initial_equity"] = 100000

    # Regime过滤（VWAP需要）
    if strat_params.get("regime_filter_enabled"):
        try:
            from data.market_regime import MarketRegimeClassifier
            stocks_db = str(Path(settings.get("data_dir", "data/db")) / "stocks_data.db")
            clf = MarketRegimeClassifier(stocks_db_path=stocks_db)
            regimes = clf.compute(start="2021-01-01", end=end)
            strat_params["regime_daily_map"] = clf.prev_day_map(regimes)
        except Exception:
            pass

    # 实例化
    data_handler = HistoricalDataHandler(
        symbols=symbols,
        timeframe=timeframe,
        event_queue=queue,
        config=config,
        start=start,
        end=end,
        is_futures=is_futures,
    )

    execution = SimulatedExecutionHandler(event_queue=queue, config=config)
    risk_mgr = BasicRiskManager(event_queue=queue, config=config, execution_handler=execution)
    portfolio = BasicPortfolio(
        initial_equity=config["initial_equity"],
        config=config,
        risk_manager=risk_mgr,
    )

    # 策略工厂
    if strategy_name == "tm":
        strategy = TrendMomentumStrategy(symbols, queue, strat_params)
    elif strategy_name == "h52w":
        strategy = High52WStrategy(symbols, queue, strat_params)
    elif strategy_name == "vwap":
        strategy = VWAPRevertStrategy(symbols, queue, strat_params)

    # 注入因子过滤
    if filters:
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

    # 提取绩效
    return extract_metrics(portfolio, label)


def extract_metrics(portfolio, label: str) -> dict:
    """从Portfolio提取关键绩效指标"""
    eq_curve = portfolio.equity_curve
    if not eq_curve:
        return {"label": label, "total_return": 0, "annual_return": 0,
                "mdd": 0, "win_rate": 0, "profit_factor": 0, "num_trades": 0}

    equities = [e.total_equity for e in eq_curve]
    initial = equities[0] if equities else 100000
    final = equities[-1] if equities else initial

    total_ret = (final - initial) / initial * 100

    # 年化（按天数估算）
    if len(eq_curve) >= 2:
        days = (eq_curve[-1].timestamp - eq_curve[0].timestamp).days
        years = max(days / 365.25, 0.1)
    else:
        years = 1
    annual_ret = total_ret / years

    # MDD
    peak = equities[0]
    max_dd = 0
    for eq in equities:
        if eq > peak:
            peak = eq
        dd = (peak - eq) / peak * 100
        if dd > max_dd:
            max_dd = dd

    # 交易统计
    trades = portfolio._compute_trade_pnls() if hasattr(portfolio, '_compute_trade_pnls') else []
    wins = [t for t in trades if t > 0]
    losses = [t for t in trades if t < 0]
    num_trades = len(trades)
    win_rate = len(wins) / num_trades * 100 if num_trades > 0 else 0
    total_win = sum(wins) if wins else 0
    total_loss = abs(sum(losses)) if losses else 1
    pf = total_win / total_loss if total_loss > 0 else 999

    return {
        "label": label,
        "total_return": round(total_ret, 2),
        "annual_return": round(annual_ret, 2),
        "mdd": round(max_dd, 2),
        "win_rate": round(win_rate, 1),
        "profit_factor": round(pf, 2),
        "num_trades": num_trades,
    }
```

- [ ] **Step 4: 实现因子矩阵回测 + IS/OOS划分**

```python
# =========================================================================
# 因子矩阵
# =========================================================================

# 策略配置：IS/OOS时间区间
STRATEGY_PERIODS = {
    "tm":   {"is_start": "2021-01-01", "is_end": "2024-06-30",
             "oos_start": "2024-07-01", "oos_end": "2026-03-20"},
    "h52w": {"is_start": "2021-01-01", "is_end": "2024-06-30",
             "oos_start": "2024-07-01", "oos_end": "2026-03-20"},
    "vwap": {"is_start": "2025-02-01", "is_end": "2025-11-15",
             "oos_start": "2025-11-16", "oos_end": "2026-03-20"},
}

# 因子×策略矩阵
FACTOR_MATRIX = {
    "tm": [
        ("baseline", []),
        ("vol_1.2", [VolumeBreakoutFilter(1.2)]),
        ("vol_1.5", [VolumeBreakoutFilter(1.5)]),
        ("vol_2.0", [VolumeBreakoutFilter(2.0)]),
        ("obv_10", [OBVDivergenceFilter(10)]),
        ("obv_20", [OBVDivergenceFilter(20)]),
        ("macd", [MACDConfirmFilter()]),
        ("rsi_35_65", [RSIRangeFilter(14, 35, 65)]),
        ("rsi_40_70", [RSIRangeFilter(14, 40, 70)]),
        ("atr_sq_0.7", [ATRSqueezeFilter(0.7)]),
        ("atr_sq_0.8", [ATRSqueezeFilter(0.8)]),
        ("keltner", [KeltnerSqueezeFilter()]),
        ("weekly", [WeeklyTrendFilter()]),
        ("atr_ratio_1.0", [ATRRatioFilter(1.0)]),
        ("atr_ratio_1.2", [ATRRatioFilter(1.2)]),
    ],
    "h52w": [
        ("baseline", []),
        ("vol_1.2", [VolumeBreakoutFilter(1.2)]),
        ("vol_1.5", [VolumeBreakoutFilter(1.5)]),
        ("vol_2.0", [VolumeBreakoutFilter(2.0)]),
        ("obv_10", [OBVDivergenceFilter(10)]),
        ("obv_20", [OBVDivergenceFilter(20)]),
        ("rsi_35_65", [RSIRangeFilter(14, 35, 65)]),
        ("rsi_40_70", [RSIRangeFilter(14, 40, 70)]),
        ("atr_sq_0.7", [ATRSqueezeFilter(0.7)]),
        ("atr_sq_0.8", [ATRSqueezeFilter(0.8)]),
        ("keltner", [KeltnerSqueezeFilter()]),
        ("weekly", [WeeklyTrendFilter()]),
        ("atr_ratio_1.0", [ATRRatioFilter(1.0)]),
        ("atr_ratio_1.2", [ATRRatioFilter(1.2)]),
    ],
    "vwap": [
        ("baseline", []),
        ("vwz_0.8", [VolumeWeightedZFilter(0.8)]),
        ("vwz_1.0", [VolumeWeightedZFilter(1.0)]),
        ("rsi_35_65", [RSIRangeFilter(14, 35, 65)]),
        ("rsi_40_70", [RSIRangeFilter(14, 40, 70)]),
    ],
}


def run_factor_experiment(strategy_name: str):
    """运行单策略的全部因子实验（IS + OOS）"""
    periods = STRATEGY_PERIODS[strategy_name]
    factors = FACTOR_MATRIX[strategy_name]

    results = []
    total = len(factors) * 2  # IS + OOS
    done = 0

    for factor_label, filter_list in factors:
        for phase, start, end in [
            ("IS", periods["is_start"], periods["is_end"]),
            ("OOS", periods["oos_start"], periods["oos_end"]),
        ]:
            done += 1
            label = f"{factor_label}_{phase}"
            logger.info(f"[{done}/{total}] {strategy_name} | {label}")
            try:
                m = run_single_backtest(strategy_name, filter_list, start, end, label)
                m["factor"] = factor_label
                m["phase"] = phase
                m["strategy"] = strategy_name
                results.append(m)
            except Exception as e:
                logger.error(f"  ERROR: {e}")
                results.append({
                    "label": label, "factor": factor_label, "phase": phase,
                    "strategy": strategy_name, "total_return": 0, "annual_return": 0,
                    "mdd": 0, "win_rate": 0, "profit_factor": 0, "num_trades": 0,
                })

    return results


def print_results_table(results: list[dict], strategy_name: str):
    """打印对比表"""
    df = pd.DataFrame(results)

    print(f"\n{'='*80}")
    print(f"  {strategy_name.upper()} 因子增强对比")
    print(f"{'='*80}")

    # IS结果
    is_df = df[df["phase"] == "IS"].copy()
    oos_df = df[df["phase"] == "OOS"].copy()

    baseline_is = is_df[is_df["factor"] == "baseline"]
    baseline_annual = baseline_is["annual_return"].values[0] if len(baseline_is) > 0 else 0

    print(f"\n--- In-Sample (IS) ---")
    print(f"{'因子':<20} {'年化%':>8} {'MDD%':>8} {'胜率%':>8} {'PF':>8} {'笔数':>6} {'vs基准':>8}")
    print("-" * 70)
    for _, row in is_df.iterrows():
        diff = row["annual_return"] - baseline_annual
        diff_str = f"{diff:+.2f}pp" if row["factor"] != "baseline" else "—"
        print(f"{row['factor']:<20} {row['annual_return']:>8.2f} {row['mdd']:>8.2f} "
              f"{row['win_rate']:>8.1f} {row['profit_factor']:>8.2f} {row['num_trades']:>6} {diff_str:>8}")

    # OOS结果
    baseline_oos = oos_df[oos_df["factor"] == "baseline"]
    baseline_annual_oos = baseline_oos["annual_return"].values[0] if len(baseline_oos) > 0 else 0

    print(f"\n--- Out-of-Sample (OOS) ---")
    print(f"{'因子':<20} {'年化%':>8} {'MDD%':>8} {'胜率%':>8} {'PF':>8} {'笔数':>6} {'vs基准':>8}")
    print("-" * 70)
    for _, row in oos_df.iterrows():
        diff = row["annual_return"] - baseline_annual_oos
        diff_str = f"{diff:+.2f}pp" if row["factor"] != "baseline" else "—"
        print(f"{row['factor']:<20} {row['annual_return']:>8.2f} {row['mdd']:>8.2f} "
              f"{row['win_rate']:>8.1f} {row['profit_factor']:>8.2f} {row['num_trades']:>6} {diff_str:>8}")

    # 保存CSV
    csv_path = REPORT_DIR / f"factor_{strategy_name}_{datetime.now().strftime('%Y%m%d_%H%M')}.csv"
    df.to_csv(csv_path, index=False)
    print(f"\n结果已保存: {csv_path}")

    return df
```

- [ ] **Step 5: 实现最佳因子组合测试 + main()**

```python
def find_best_factors(results: list[dict], strategy_name: str) -> list[FactorFilter]:
    """根据IS+OOS结果选出最佳因子组合"""
    df = pd.DataFrame(results)
    baseline_is = df[(df["factor"] == "baseline") & (df["phase"] == "IS")]
    baseline_oos = df[(df["factor"] == "baseline") & (df["phase"] == "OOS")]

    if baseline_is.empty:
        return []

    b_annual_is = baseline_is["annual_return"].values[0]
    b_mdd_is = baseline_is["mdd"].values[0]
    b_wr_is = baseline_is["win_rate"].values[0]
    b_trades_is = baseline_is["num_trades"].values[0]

    passed = []
    for factor_label, filter_list in FACTOR_MATRIX[strategy_name]:
        if factor_label == "baseline" or not filter_list:
            continue

        is_row = df[(df["factor"] == factor_label) & (df["phase"] == "IS")]
        oos_row = df[(df["factor"] == factor_label) & (df["phase"] == "OOS")]

        if is_row.empty:
            continue

        r = is_row.iloc[0]
        # 成功标准检查
        score = 0
        if r["annual_return"] >= b_annual_is:
            score += 1
        if b_mdd_is > 0 and r["mdd"] <= b_mdd_is * 0.85:
            score += 1
        if r["win_rate"] >= b_wr_is + 2:
            score += 1
        if r["num_trades"] >= max(b_trades_is * 0.5, 30):
            score += 1
        if r["profit_factor"] >= baseline_is["profit_factor"].values[0]:
            score += 1

        # OOS验证
        oos_ok = True
        if not oos_row.empty:
            oos_r = oos_row.iloc[0]
            if r["annual_return"] > 0 and oos_r["annual_return"] < r["annual_return"] * 0.7:
                oos_ok = False

        if score >= 3 and oos_ok:
            passed.append((factor_label, filter_list, score))
            logger.info(f"  PASS: {factor_label} (score={score}/5, OOS={'OK' if oos_ok else 'FAIL'})")
        else:
            logger.info(f"  FAIL: {factor_label} (score={score}/5, OOS={'OK' if oos_ok else 'FAIL'})")

    # 按score排序取top 3
    passed.sort(key=lambda x: -x[2])
    best = [f for _, f, _ in passed[:3]]
    # 扁平化
    combined = []
    for flist in best:
        combined.extend(flist)
    return combined


def run_best_combo(strategy_name: str, best_filters: list[FactorFilter], results: list[dict]):
    """测试最佳因子组合"""
    if not best_filters:
        logger.info(f"{strategy_name}: 无通过因子，跳过组合测试")
        return results

    periods = STRATEGY_PERIODS[strategy_name]
    combo_label = "BEST_COMBO"
    filter_names = "+".join(f.name for f in best_filters)
    logger.info(f"\n{strategy_name} 最佳组合: {filter_names}")

    for phase, start, end in [
        ("IS", periods["is_start"], periods["is_end"]),
        ("OOS", periods["oos_start"], periods["oos_end"]),
    ]:
        label = f"{combo_label}_{phase}"
        m = run_single_backtest(strategy_name, best_filters, start, end, label)
        m["factor"] = f"COMBO({filter_names})"
        m["phase"] = phase
        m["strategy"] = strategy_name
        results.append(m)

    return results


# =========================================================================
# 主入口
# =========================================================================

def main():
    parser = argparse.ArgumentParser(description="因子增强回测研究")
    parser.add_argument("--strategy", choices=["tm", "h52w", "vwap", "all"], default="all")
    args = parser.parse_args()

    strategies = ["tm", "h52w", "vwap"] if args.strategy == "all" else [args.strategy]
    all_results = []

    for strat in strategies:
        logger.info(f"\n{'#'*60}")
        logger.info(f"  开始 {strat.upper()} 因子实验")
        logger.info(f"{'#'*60}")

        results = run_factor_experiment(strat)
        best_filters = find_best_factors(results, strat)
        results = run_best_combo(strat, best_filters, results)
        print_results_table(results, strat)
        all_results.extend(results)

    # 汇总保存
    if len(strategies) > 1:
        summary_path = REPORT_DIR / f"factor_all_{datetime.now().strftime('%Y%m%d_%H%M')}.csv"
        pd.DataFrame(all_results).to_csv(summary_path, index=False)
        logger.info(f"\n全部结果已保存: {summary_path}")

if __name__ == "__main__":
    main()
```

- [ ] **Step 6: 运行因子实验**

```bash
cd d:/Python_Projects/cc_quant_horse
conda activate quant_trading
# 先跑单策略验证脚本无误
python research/run_factor_study.py --strategy vwap
# 确认无报错后跑全部
python research/run_factor_study.py --strategy all
```

Expected: 终端输出 IS/OOS 对比表，CSV保存到 `research/factor_reports/`

---

## Task 2: 金字塔 + 分批止盈回测脚本

**Files:**
- Create: `research/run_pyramid_study.py`

- [ ] **Step 1: 创建金字塔研究脚本**

```python
# research/run_pyramid_study.py
"""
金字塔加仓 + 分批止盈回测研究（第41天）

用法：
    python research/run_pyramid_study.py --strategy tm
    python research/run_pyramid_study.py --strategy h52w
    python research/run_pyramid_study.py --strategy vwap
    python research/run_pyramid_study.py --strategy all
"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import argparse
import logging
import pandas as pd
from datetime import datetime
from pathlib import Path
from queue import Queue

import yaml

from backtest.engine import BacktestEngine
from backtest.portfolio import BasicPortfolio
from data.historical_handler import HistoricalDataHandler
from execution.simulated_execution import SimulatedExecutionHandler
from risk.risk_manager import BasicRiskManager
from strategies.trend_momentum import TrendMomentumStrategy
from strategies.high_52w import High52WStrategy
from strategies.vwap_revert import VWAPRevertStrategy
from core.events import OrderSide, SignalEvent

logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(message)s")
logger = logging.getLogger("pyramid_study")
logger.setLevel(logging.INFO)

REPORT_DIR = Path("research/factor_reports")
REPORT_DIR.mkdir(parents=True, exist_ok=True)
```

- [ ] **Step 2: 实现金字塔状态管理器**

```python
# =========================================================================
# 金字塔状态管理器
# =========================================================================

class PyramidManager:
    """
    在研究脚本中模拟金字塔加仓+分批止盈。

    通过拦截 emit_signal 和 on_fill，在策略和风控之间插入金字塔逻辑。
    不修改任何生产代码。

    递减模式：首仓50% → 加仓1(30%) → 加仓2(20%)
    分批止盈：目标1(1.5×ATR)平50% → 目标2(3.0×ATR)平60% → 剩余追踪止损
    """

    def __init__(self, config: dict):
        self.max_pyramids = config.get("max_pyramids", 3)
        self.weights = config.get("weights", [0.50, 0.30, 0.20])
        self.min_profit_atr = config.get("min_profit_atr", 0.5)
        self.tp1_atr = config.get("tp1_atr", 1.5)
        self.tp2_atr = config.get("tp2_atr", 3.0)
        self.tp1_close_pct = config.get("tp1_close_pct", 0.50)
        self.tp2_close_pct = config.get("tp2_close_pct", 0.60)
        self.trailing_atr = config.get("trailing_atr", 2.0)

        # 每个symbol的金字塔状态
        self._state: dict[str, dict] = {}
        # {symbol: {
        #   "level": int,
        #   "first_entry": float,
        #   "entries": [(price, qty)],
        #   "atr": float,
        #   "peak_price": float,
        #   "tp1_done": bool,
        #   "tp2_done": bool,
        #   "trailing_active": bool,
        #   "trailing_stop": float,
        # }}

    def on_entry_signal(self, signal: SignalEvent, current_price: float,
                         atr: float, strategy) -> list[SignalEvent]:
        """
        处理入场信号。返回应该发出的信号列表（可能包含调整后的strength）。
        """
        symbol = signal.symbol
        state = self._state.get(symbol)

        if state is None:
            # 首仓
            self._state[symbol] = {
                "level": 1,
                "first_entry": current_price,
                "entries": [(current_price, 0)],  # qty在fill后更新
                "atr": atr,
                "peak_price": current_price,
                "tp1_done": False,
                "tp2_done": False,
                "trailing_active": False,
                "trailing_stop": 0,
            }
            # 调整strength为首仓权重
            adjusted = SignalEvent(
                symbol=signal.symbol,
                side=signal.side,
                strength=self.weights[0],
                strategy=signal.strategy,
                stop_loss=signal.stop_loss,
                take_profit=signal.take_profit,
            )
            return [adjusted]

        # 已有仓位 — 检查是否可加仓
        if state["level"] >= self.max_pyramids:
            return []  # 已满仓

        profit = current_price - state["first_entry"]
        if signal.side == OrderSide.SELL:
            profit = -profit

        min_profit = self.min_profit_atr * state["atr"]
        required_profit = state["level"] * state["atr"]  # level 1 需要1×ATR, level 2需要2×ATR

        if profit < max(min_profit, required_profit):
            return []  # 浮盈不够

        # 加仓
        level = state["level"]
        weight = self.weights[level] if level < len(self.weights) else self.weights[-1]
        state["level"] = level + 1
        state["entries"].append((current_price, 0))

        adjusted = SignalEvent(
            symbol=signal.symbol,
            side=signal.side,
            strength=weight,
            strategy=signal.strategy,
            stop_loss=signal.stop_loss,
            take_profit=None,  # 金字塔模式下由manager管理TP
        )
        return [adjusted]

    def check_partial_exits(self, symbol: str, current_price: float,
                             side: OrderSide, strategy) -> list[SignalEvent]:
        """
        检查是否需要分批止盈。返回平仓信号列表。
        """
        state = self._state.get(symbol)
        if state is None:
            return []

        signals = []
        first_entry = state["first_entry"]
        atr = state["atr"]

        if side == OrderSide.BUY:
            profit_ticks = current_price - first_entry
        else:
            profit_ticks = first_entry - current_price

        # 更新peak
        if current_price > state["peak_price"] and side == OrderSide.BUY:
            state["peak_price"] = current_price
        elif current_price < state.get("peak_low", current_price) and side == OrderSide.SELL:
            state["peak_price"] = current_price

        # TP1: 1.5×ATR → 平50%
        if not state["tp1_done"] and profit_ticks >= self.tp1_atr * atr:
            state["tp1_done"] = True
            close_side = OrderSide.SELL if side == OrderSide.BUY else OrderSide.BUY
            sig = SignalEvent(
                symbol=symbol,
                side=close_side,
                strength=self.tp1_close_pct,
                strategy=strategy.name if hasattr(strategy, 'name') else "pyramid",
                stop_loss=None,
                take_profit=current_price,
            )
            # 需要设置close_qty而非strength来触发部分平仓
            # 但SignalEvent的close_qty是Optional[int]，需要知道实际手数
            # 简化方案：用strategy._position获取当前手数
            pos_qty = abs(strategy._position.get(symbol, 0))
            if pos_qty > 0:
                close_qty = max(1, int(pos_qty * self.tp1_close_pct))
                sig.close_qty = close_qty
                signals.append(sig)
                logger.debug(f"  TP1: {symbol} 平{close_qty}手 @{current_price:.2f}")

        # TP2: 3.0×ATR → 平60%
        elif state["tp1_done"] and not state["tp2_done"] and profit_ticks >= self.tp2_atr * atr:
            state["tp2_done"] = True
            state["trailing_active"] = True
            state["trailing_stop"] = current_price - self.trailing_atr * atr if side == OrderSide.BUY \
                else current_price + self.trailing_atr * atr
            close_side = OrderSide.SELL if side == OrderSide.BUY else OrderSide.BUY
            pos_qty = abs(strategy._position.get(symbol, 0))
            if pos_qty > 0:
                close_qty = max(1, int(pos_qty * self.tp2_close_pct))
                sig = SignalEvent(
                    symbol=symbol, side=close_side, strength=1.0,
                    strategy=strategy.name if hasattr(strategy, 'name') else "pyramid",
                    stop_loss=None, take_profit=current_price,
                )
                sig.close_qty = close_qty
                signals.append(sig)
                logger.debug(f"  TP2: {symbol} 平{close_qty}手 @{current_price:.2f}")

        # 追踪止损检查
        elif state["trailing_active"]:
            if side == OrderSide.BUY:
                new_trail = current_price - self.trailing_atr * atr
                if new_trail > state["trailing_stop"]:
                    state["trailing_stop"] = new_trail
                if current_price <= state["trailing_stop"]:
                    # 触发追踪止损 — 全平
                    close_side = OrderSide.SELL
                    pos_qty = abs(strategy._position.get(symbol, 0))
                    if pos_qty > 0:
                        sig = SignalEvent(
                            symbol=symbol, side=close_side, strength=1.0,
                            strategy=strategy.name if hasattr(strategy, 'name') else "pyramid",
                            stop_loss=None, take_profit=current_price,
                        )
                        sig.close_qty = pos_qty
                        signals.append(sig)
                        self._state.pop(symbol, None)

        return signals

    def on_position_closed(self, symbol: str):
        """仓位完全关闭时清理状态"""
        self._state.pop(symbol, None)
```

- [ ] **Step 3: 实现金字塔回测包装器**

```python
# =========================================================================
# 回测包装器（复用 run_factor_study 的基础函数）
# =========================================================================

# 从因子研究脚本导入基础函数
from research.run_factor_study import (
    load_yaml, load_settings, load_risk,
    extract_metrics, STRATEGY_PERIODS,
)

PYRAMID_CONFIGS = {
    "no_pyramid": {
        "enabled": False,
    },
    "pyramid_basic": {
        "enabled": True,
        "max_pyramids": 3,
        "weights": [0.50, 0.30, 0.20],
        "min_profit_atr": 0.5,
        "tp1_atr": 1.5, "tp2_atr": 3.0,
        "tp1_close_pct": 0.50, "tp2_close_pct": 0.60,
        "trailing_atr": 2.0,
    },
    "pyramid_conservative": {
        "enabled": True,
        "max_pyramids": 2,
        "weights": [0.60, 0.40],
        "min_profit_atr": 1.0,
        "tp1_atr": 2.0, "tp2_atr": 4.0,
        "tp1_close_pct": 0.50, "tp2_close_pct": 0.60,
        "trailing_atr": 2.5,
    },
    "pyramid_aggressive": {
        "enabled": True,
        "max_pyramids": 3,
        "weights": [0.40, 0.35, 0.25],
        "min_profit_atr": 0.3,
        "tp1_atr": 1.0, "tp2_atr": 2.0,
        "tp1_close_pct": 0.40, "tp2_close_pct": 0.50,
        "trailing_atr": 1.5,
    },
}


def inject_pyramid(strategy, pyramid_mgr: PyramidManager):
    """注入金字塔逻辑到策略的 emit_signal"""
    original_emit = strategy.emit_signal
    bar_buffer = strategy._bar_buffer

    def _get_atr(symbol, period=14):
        """从bar_buffer计算ATR"""
        bars = list(bar_buffer.get(symbol, []))
        if len(bars) < period + 1:
            return 0
        trs = []
        for i in range(-period, 0):
            h, l, pc = bars[i].high, bars[i].low, bars[i-1].close
            trs.append(max(h - l, abs(h - pc), abs(l - pc)))
        return sum(trs) / len(trs) if trs else 0

    def pyramid_emit(signal):
        bars = list(bar_buffer.get(signal.symbol, []))
        current_price = bars[-1].close if bars else 0
        atr = _get_atr(signal.symbol)

        # 检查是否是平仓信号
        pos = strategy._position.get(signal.symbol, 0)
        is_close = (pos > 0 and signal.side == OrderSide.SELL) or \
                   (pos < 0 and signal.side == OrderSide.BUY)

        if is_close:
            original_emit(signal)
            if strategy._position.get(signal.symbol, 0) == 0:
                pyramid_mgr.on_position_closed(signal.symbol)
            return

        # 入场/加仓信号
        adjusted_signals = pyramid_mgr.on_entry_signal(
            signal, current_price, atr, strategy
        )
        for adj_sig in adjusted_signals:
            original_emit(adj_sig)

    strategy.emit_signal = pyramid_emit

    # 还需要在每根bar检查分批止盈（hook on_bar）
    original_on_bar = strategy.on_bar

    def pyramid_on_bar(event):
        original_on_bar(event)
        # 每根bar后检查分批止盈
        for symbol in strategy.symbols:
            pos = strategy._position.get(symbol, 0)
            if pos == 0:
                continue
            bars = list(bar_buffer.get(symbol, []))
            if not bars:
                continue
            current_price = bars[-1].close
            side = OrderSide.BUY if pos > 0 else OrderSide.SELL
            exit_signals = pyramid_mgr.check_partial_exits(
                symbol, current_price, side, strategy
            )
            for sig in exit_signals:
                original_emit(sig)

    strategy.on_bar = pyramid_on_bar


def run_pyramid_backtest(
    strategy_name: str,
    pyramid_config: dict,
    start: str, end: str,
    label: str,
    extra_filters=None,
) -> dict:
    """运行单次金字塔回测"""
    queue = Queue()
    settings = load_settings()

    if strategy_name == "tm":
        strat_params = load_yaml("config/strategies/trend_momentum.yaml")
        symbols = strat_params.get("stock_pool", [])
        is_futures, risk_profile, allow_overnight, timeframe = False, "risk_swing", True, "1hour"
    elif strategy_name == "h52w":
        strat_params = load_yaml("config/strategies/high_52w.yaml")
        symbols = strat_params.get("stock_pool", [])
        is_futures, risk_profile, allow_overnight, timeframe = False, "risk_swing", True, "1hour"
    elif strategy_name == "vwap":
        strat_params = load_yaml("config/strategies/vwap_revert_opt.yaml")
        symbols = ["MES"]
        is_futures, risk_profile, allow_overnight, timeframe = True, "risk", False, "1min"
    else:
        raise ValueError(f"Unknown: {strategy_name}")

    risk_cfg = load_risk(risk_profile)
    config = {**settings, **risk_cfg}
    config["initial_equity"] = 100000

    if strat_params.get("regime_filter_enabled"):
        try:
            from data.market_regime import MarketRegimeClassifier
            stocks_db = str(Path(settings.get("data_dir", "data/db")) / "stocks_data.db")
            clf = MarketRegimeClassifier(stocks_db_path=stocks_db)
            regimes = clf.compute(start="2021-01-01", end=end)
            strat_params["regime_daily_map"] = clf.prev_day_map(regimes)
        except Exception:
            pass

    data_handler = HistoricalDataHandler(
        symbols=symbols, timeframe=timeframe, event_queue=queue,
        config=config, start=start, end=end, is_futures=is_futures,
    )
    execution = SimulatedExecutionHandler(event_queue=queue, config=config)
    risk_mgr = BasicRiskManager(event_queue=queue, config=config, execution_handler=execution)
    portfolio = BasicPortfolio(initial_equity=config["initial_equity"], config=config, risk_manager=risk_mgr)

    if strategy_name == "tm":
        strategy = TrendMomentumStrategy(symbols, queue, strat_params)
    elif strategy_name == "h52w":
        strategy = High52WStrategy(symbols, queue, strat_params)
    elif strategy_name == "vwap":
        strategy = VWAPRevertStrategy(symbols, queue, strat_params)

    # 注入因子过滤（如果有）
    if extra_filters:
        from research.run_factor_study import inject_filters
        inject_filters(strategy, extra_filters)

    # 注入金字塔（如果启用）
    if pyramid_config.get("enabled"):
        pyramid_mgr = PyramidManager(pyramid_config)
        inject_pyramid(strategy, pyramid_mgr)

    engine = BacktestEngine(
        data_handler=data_handler, strategies=[strategy],
        risk_manager=risk_mgr, execution_handler=execution,
        portfolio=portfolio, show_progress=False, allow_overnight=allow_overnight,
    )
    engine.run()
    return extract_metrics(portfolio, label)
```

- [ ] **Step 4: 实现主函数和对比输出**

```python
def run_pyramid_experiment(strategy_name: str):
    """运行单策略的全部金字塔实验"""
    periods = STRATEGY_PERIODS[strategy_name]
    start = periods["is_start"]  # 使用全量数据（金字塔不做IS/OOS分开）
    end = periods["oos_end"]

    results = []
    configs = list(PYRAMID_CONFIGS.items())
    total = len(configs)

    for i, (config_name, pyramid_cfg) in enumerate(configs, 1):
        logger.info(f"[{i}/{total}] {strategy_name} | {config_name}")
        try:
            m = run_pyramid_backtest(strategy_name, pyramid_cfg, start, end, config_name)
            m["config"] = config_name
            m["strategy"] = strategy_name
            results.append(m)
        except Exception as e:
            logger.error(f"  ERROR: {e}")
            import traceback; traceback.print_exc()

    return results


def print_pyramid_table(results: list[dict], strategy_name: str):
    """打印金字塔对比表"""
    df = pd.DataFrame(results)
    baseline = df[df["config"] == "no_pyramid"]
    b_annual = baseline["annual_return"].values[0] if len(baseline) > 0 else 0

    print(f"\n{'='*80}")
    print(f"  {strategy_name.upper()} 金字塔加仓对比")
    print(f"{'='*80}")
    print(f"{'配置':<25} {'年化%':>8} {'MDD%':>8} {'胜率%':>8} {'PF':>8} {'笔数':>6} {'vs基准':>8}")
    print("-" * 75)

    for _, row in df.iterrows():
        diff = row["annual_return"] - b_annual
        diff_str = f"{diff:+.2f}pp" if row["config"] != "no_pyramid" else "—"
        print(f"{row['config']:<25} {row['annual_return']:>8.2f} {row['mdd']:>8.2f} "
              f"{row['win_rate']:>8.1f} {row['profit_factor']:>8.2f} {row['num_trades']:>6} {diff_str:>8}")

    csv_path = REPORT_DIR / f"pyramid_{strategy_name}_{datetime.now().strftime('%Y%m%d_%H%M')}.csv"
    df.to_csv(csv_path, index=False)
    print(f"\n结果已保存: {csv_path}")
    return df


def main():
    parser = argparse.ArgumentParser(description="金字塔加仓回测研究")
    parser.add_argument("--strategy", choices=["tm", "h52w", "vwap", "all"], default="all")
    args = parser.parse_args()

    strategies = ["tm", "h52w", "vwap"] if args.strategy == "all" else [args.strategy]
    all_results = []

    for strat in strategies:
        logger.info(f"\n{'#'*60}")
        logger.info(f"  开始 {strat.upper()} 金字塔实验")
        logger.info(f"{'#'*60}")

        results = run_pyramid_experiment(strat)
        print_pyramid_table(results, strat)
        all_results.extend(results)

    if len(strategies) > 1:
        summary_path = REPORT_DIR / f"pyramid_all_{datetime.now().strftime('%Y%m%d_%H%M')}.csv"
        pd.DataFrame(all_results).to_csv(summary_path, index=False)
        logger.info(f"\n全部结果已保存: {summary_path}")

if __name__ == "__main__":
    main()
```

- [ ] **Step 5: 运行金字塔实验**

```bash
cd d:/Python_Projects/cc_quant_horse
conda activate quant_trading
python research/run_pyramid_study.py --strategy tm
python research/run_pyramid_study.py --strategy all
```

---

## Task 3: 分析结果 + 更新进度

- [ ] **Step 1: 分析因子+金字塔结果，确定采纳方案**

根据回测结果，按决策规则判断：
- 哪些因子通过IS+OOS验证
- 哪种金字塔配置最优
- 因子+金字塔组合是否优于单独使用

- [ ] **Step 2: 更新 PROGRESS.md**

记录第41天的实验结果、结论和下一步计划。

- [ ] **Step 3: 保存记忆**

更新 `project_strategy_tuning.md` 记录因子研究结论。
