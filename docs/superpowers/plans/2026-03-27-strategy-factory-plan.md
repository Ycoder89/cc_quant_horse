# Strategy Factory Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build an intraday strategy factory that evaluates 23 strategy templates across 5 mechanisms, screens for robust performers, and constructs optimal portfolios.

**Architecture:** 5 mechanism base classes (inheriting `core.strategy.Strategy`) encapsulate common trading patterns. 23 concrete strategies inherit from these bases, each ~50-100 lines. A batch runner orchestrates backtests using the existing `BacktestEngine`, then a screener ranks/filters results with walk-forward validation.

**Tech Stack:** Python 3.11, existing event-driven backtest engine (`backtest/engine.py`), SQLite data (`data/db/`), PyYAML, pandas, matplotlib, numpy.

**Spec:** `docs/superpowers/specs/2026-03-27-strategy-factory-design.md`

**Language:** All prompts/comments/logs in Chinese per CLAUDE.md.

---

## File Structure

### New Files to Create

```
strategies/bases/
├── __init__.py                     ← exports all bases + indicators
├── indicators.py                   ← stateless indicator functions
├── mechanism_base.py               ← MechanismBase(Strategy): regime/time/EOD/R-exit
├── breakout_base.py                ← BreakoutBase(MechanismBase)
├── mean_reversion_base.py          ← MeanReversionBase(MechanismBase)
├── trend_base.py                   ← TrendBase(MechanismBase)
└── liquidity_base.py               ← LiquidityBase(MechanismBase)

strategies/factory/
├── __init__.py
├── orb_basic.py                    ← #1
├── orb_volume.py                   ← #2
├── orb_fake_break.py               ← #3
├── opening_drive.py                ← #4
├── vwap_reversion.py               ← #5
├── vwap_midday.py                  ← #6
├── vwap_trend_pullback.py          ← #7
├── ema_trend.py                    ← #8
├── momentum_burst.py               ← #9
├── hod_break.py                    ← #10
├── equal_high_sweep.py             ← #11
├── pdh_sweep.py                    ← #12
├── atr_breakout.py                 ← #13
├── vol_compression_break.py        ← #14
├── trend_vwap_filter.py            ← #15
├── breakout_retest.py              ← #16
├── momentum_open_only.py           ← #17
├── mr_vol_filter.py                ← #18
├── mtf_trend.py                    ← #19
└── news_spike_fade.py              ← #20

config/factory/
├── orb_basic.yaml ... (20 YAML files, one per factory strategy)

factory/
├── __init__.py
├── registry.py                     ← StrategyRegistry: auto-discover + register
├── batch_runner.py                 ← BatchRunner: run all strategies × symbols
├── screener.py                     ← Screener: 3-layer filter + walk-forward
├── portfolio_builder.py            ← PortfolioBuilder: correlation + greedy selection
├── report.py                       ← BatchReporter: CSV/PNG/TXT output
└── run_pipeline.py                 ← CLI: one-command full pipeline

tests/
├── test_indicators.py
├── test_mechanism_base.py
├── test_breakout_base.py
├── test_mean_reversion_base.py
├── test_trend_base.py
├── test_liquidity_base.py
├── test_factory_strategies.py      ← smoke tests for all 20 factory strategies
├── test_registry.py
├── test_batch_runner.py
├── test_screener.py
└── test_portfolio_builder.py
```

### Existing Files Referenced (read-only)

- `core/strategy.py` — Strategy ABC (parent class)
- `core/events.py` — Bar, DataEvent, SignalEvent, OrderSide, TimeFrame
- `backtest/engine.py` — BacktestEngine
- `data/historical_handler.py` — HistoricalDataHandler
- `execution/simulated_execution.py` — SimulatedExecutionHandler
- `risk/risk_manager.py` — BasicRiskManager
- `portfolio/portfolio.py` — BasicPortfolio
- `data/market_regime.py` — MarketRegimeClassifier, MarketRegime
- `config/settings.yaml`, `config/risk.yaml`

---

## Phase P1: Indicators + Base Classes

### Task 1: Shared Indicator Library

**Files:**
- Create: `strategies/bases/__init__.py`
- Create: `strategies/bases/indicators.py`
- Create: `tests/test_indicators.py`

**Context:** All indicator functions are stateless, taking `list[Bar]` or `list[float]` and returning computed values. The `Bar` dataclass is defined in `core/events.py` with fields: `symbol, timestamp, open, high, low, close, volume, timeframe`.

- [ ] **Step 1: Write indicator tests**

```python
# tests/test_indicators.py
"""strategies/bases/indicators.py 单元测试"""
import pytest
from datetime import datetime, timezone
from core.events import Bar

# helper: 快速创建 Bar
def make_bar(close, high=None, low=None, open_=None, volume=100.0, ts=None):
    return Bar(
        symbol="SPY", timestamp=ts or datetime(2025, 1, 1, tzinfo=timezone.utc),
        open=open_ or close, high=high or close, low=low or close,
        close=close, volume=volume,
    )

def make_bars_from_closes(closes, volumes=None):
    bars = []
    for i, c in enumerate(closes):
        v = volumes[i] if volumes else 100.0
        bars.append(make_bar(c, high=c+1, low=c-1, open_=c, volume=v,
                             ts=datetime(2025, 1, 1, i, 0, tzinfo=timezone.utc)))
    return bars

class TestEMA:
    def test_ema_single_value(self):
        from strategies.bases.indicators import ema
        result = ema([100.0], 1)
        assert result == [100.0]

    def test_ema_known_values(self):
        from strategies.bases.indicators import ema
        prices = [44, 44.34, 44.09, 43.61, 44.33, 44.83, 45.10, 45.42, 45.84]
        result = ema(prices, 5)
        # EMA(5) 的第5个值 = SMA(前5个) = (44+44.34+44.09+43.61+44.33)/5 = 44.074
        assert abs(result[4] - 44.074) < 0.01
        assert len(result) == len(prices)
        # 前4个值是 NaN (None)
        assert all(r is None for r in result[:4])

    def test_ema_returns_correct_length(self):
        from strategies.bases.indicators import ema
        result = ema([1,2,3,4,5,6,7,8,9,10], 3)
        assert len(result) == 10

class TestSMA:
    def test_sma_basic(self):
        from strategies.bases.indicators import sma
        result = sma([1, 2, 3, 4, 5], 3)
        assert result[-1] == 4.0  # (3+4+5)/3
        assert result[-2] == 3.0  # (2+3+4)/3

class TestVWAP:
    def test_vwap_basic(self):
        from strategies.bases.indicators import vwap
        bars = [
            make_bar(close=100, high=102, low=98, volume=1000),
            make_bar(close=101, high=103, low=99, volume=2000),
        ]
        result = vwap(bars)
        # VWAP = sum(typical_price * volume) / sum(volume)
        # typical = (H+L+C)/3: (102+98+100)/3=100, (103+99+101)/3=101
        expected = (100*1000 + 101*2000) / 3000
        assert abs(result - expected) < 0.01

class TestATR:
    def test_atr_basic(self):
        from strategies.bases.indicators import atr
        bars = make_bars_from_closes([100, 102, 98, 103, 97, 105, 99, 101, 104, 96])
        result = atr(bars, 5)
        assert result > 0  # ATR 一定为正

class TestBollingerBands:
    def test_bb_basic(self):
        from strategies.bases.indicators import bollinger_bands
        prices = [20, 21, 19, 22, 18, 23, 17, 24, 16, 25]
        upper, mid, lower = bollinger_bands(prices, 5, 2.0)
        assert len(upper) == len(prices)
        # 中轨 = SMA(5)
        assert mid[-1] is not None
        assert upper[-1] > mid[-1] > lower[-1]

class TestRSI:
    def test_rsi_overbought(self):
        from strategies.bases.indicators import rsi
        # 连续上涨 → RSI 接近 100
        prices = list(range(100, 120))
        result = rsi(prices, 14)
        assert result > 80

    def test_rsi_oversold(self):
        from strategies.bases.indicators import rsi
        # 连续下跌 → RSI 接近 0
        prices = list(range(120, 100, -1))
        result = rsi(prices, 14)
        assert result < 20

class TestOpeningRange:
    def test_opening_range(self):
        from strategies.bases.indicators import opening_range
        from datetime import timedelta
        base = datetime(2025, 1, 2, 9, 30, tzinfo=timezone.utc)
        bars = []
        for i in range(6):  # 6 bars × 5min = 30min
            ts = base + timedelta(minutes=i*5)
            bars.append(Bar("SPY", ts, 100+i, 103+i, 97+i, 101+i, 1000, "5min"))
        h, l = opening_range(bars, 15)  # 前15分钟 = 前3根bar
        assert h == 105  # max high of first 3 bars: 103,104,105
        assert l == 97   # min low of first 3 bars: 97,98,99

class TestVolumeRatio:
    def test_volume_ratio(self):
        from strategies.bases.indicators import volume_ratio
        bars = make_bars_from_closes([100]*10, volumes=[100]*9 + [200])
        result = volume_ratio(bars, 9)
        assert abs(result - 2.0) < 0.01  # 200/100

class TestHighLowOfDay:
    def test_hod_lod(self):
        from strategies.bases.indicators import high_of_day, low_of_day
        bars = make_bars_from_closes([100, 105, 95, 102])
        # highs = 101, 106, 96, 103
        assert high_of_day(bars) == 106
        # lows = 99, 104, 94, 101
        assert low_of_day(bars) == 94

class TestPrevDayHighLow:
    def test_prev_day_hl(self):
        from strategies.bases.indicators import prev_day_high_low
        from datetime import timedelta
        bars = []
        # day1: 3 bars
        for i in range(3):
            ts = datetime(2025, 1, 1, 10+i, 0, tzinfo=timezone.utc)
            bars.append(Bar("SPY", ts, 100, 110, 90, 105, 1000, "1hour"))
        # day2: 2 bars (current day)
        for i in range(2):
            ts = datetime(2025, 1, 2, 10+i, 0, tzinfo=timezone.utc)
            bars.append(Bar("SPY", ts, 200, 210, 190, 205, 1000, "1hour"))
        pdh, pdl = prev_day_high_low(bars)
        assert pdh == 110
        assert pdl == 90
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `"/c/ProgramData/anaconda3/envs/quant_trading/python.exe" -m pytest tests/test_indicators.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'strategies.bases'`

- [ ] **Step 3: Implement indicators.py**

```python
# strategies/bases/__init__.py
"""策略机制基类和共享指标库"""

# strategies/bases/indicators.py
"""
strategies/bases/indicators.py — 共享指标函数库

无状态纯函数，所有机制基类和工厂策略共用。
输入：list[Bar] 或 list[float]
输出：计算结果（float / list / tuple）
"""
from __future__ import annotations
from typing import Optional
from core.events import Bar


def ema(prices: list[float], period: int) -> list[float]:
    """指数移动平均。前 period-1 个值为 None。"""
    result: list[Optional[float]] = [None] * len(prices)
    if len(prices) < period:
        return result
    # 初始 SMA
    result[period - 1] = sum(prices[:period]) / period
    k = 2.0 / (period + 1)
    for i in range(period, len(prices)):
        result[i] = prices[i] * k + result[i - 1] * (1 - k)
    return result


def sma(prices: list[float], period: int) -> list[Optional[float]]:
    """简单移动平均。前 period-1 个值为 None。"""
    result: list[Optional[float]] = [None] * len(prices)
    if len(prices) < period:
        return result
    window_sum = sum(prices[:period])
    result[period - 1] = window_sum / period
    for i in range(period, len(prices)):
        window_sum += prices[i] - prices[i - period]
        result[i] = window_sum / period
    return result


def vwap(bars: list[Bar]) -> float:
    """当日累积 VWAP = sum(typical_price * volume) / sum(volume)"""
    cum_tp_vol = 0.0
    cum_vol = 0.0
    for b in bars:
        tp = (b.high + b.low + b.close) / 3.0
        cum_tp_vol += tp * b.volume
        cum_vol += b.volume
    return cum_tp_vol / cum_vol if cum_vol > 0 else 0.0


def vwap_std(bars: list[Bar]) -> tuple[float, float]:
    """返回 (VWAP, 标准差)。标准差 = sqrt(sum(vol*(tp-vwap)^2) / sum(vol))"""
    v = vwap(bars)
    cum_vol = 0.0
    cum_var = 0.0
    for b in bars:
        tp = (b.high + b.low + b.close) / 3.0
        cum_var += b.volume * (tp - v) ** 2
        cum_vol += b.volume
    std = (cum_var / cum_vol) ** 0.5 if cum_vol > 0 else 0.0
    return v, std


def atr(bars: list[Bar], period: int) -> float:
    """平均真实波幅（ATR）。返回最新值。"""
    if len(bars) < 2:
        return bars[0].range if bars else 0.0
    trs = []
    for i in range(1, len(bars)):
        tr = max(
            bars[i].high - bars[i].low,
            abs(bars[i].high - bars[i - 1].close),
            abs(bars[i].low - bars[i - 1].close),
        )
        trs.append(tr)
    if len(trs) < period:
        return sum(trs) / len(trs) if trs else 0.0
    # Wilder 平滑
    atr_val = sum(trs[:period]) / period
    for i in range(period, len(trs)):
        atr_val = (atr_val * (period - 1) + trs[i]) / period
    return atr_val


def bollinger_bands(
    prices: list[float], period: int, mult: float
) -> tuple[list[Optional[float]], list[Optional[float]], list[Optional[float]]]:
    """布林带。返回 (upper, mid, lower)。"""
    mid = sma(prices, period)
    upper: list[Optional[float]] = [None] * len(prices)
    lower: list[Optional[float]] = [None] * len(prices)
    for i in range(period - 1, len(prices)):
        window = prices[i - period + 1 : i + 1]
        m = mid[i]
        std = (sum((x - m) ** 2 for x in window) / period) ** 0.5
        upper[i] = m + mult * std
        lower[i] = m - mult * std
    return upper, mid, lower


def rsi(prices: list[float], period: int) -> float:
    """相对强弱指标（RSI）。返回最新值（0~100）。"""
    if len(prices) < period + 1:
        return 50.0
    gains, losses = 0.0, 0.0
    for i in range(1, period + 1):
        diff = prices[i] - prices[i - 1]
        if diff > 0:
            gains += diff
        else:
            losses -= diff
    avg_gain = gains / period
    avg_loss = losses / period
    for i in range(period + 1, len(prices)):
        diff = prices[i] - prices[i - 1]
        if diff > 0:
            avg_gain = (avg_gain * (period - 1) + diff) / period
            avg_loss = (avg_loss * (period - 1)) / period
        else:
            avg_gain = (avg_gain * (period - 1)) / period
            avg_loss = (avg_loss * (period - 1) - diff) / period
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return 100.0 - 100.0 / (1.0 + rs)


def adx(bars: list[Bar], period: int) -> float:
    """平均趋向指标（ADX）。返回最新值。"""
    if len(bars) < period * 2:
        return 0.0
    plus_dm_list, minus_dm_list, tr_list = [], [], []
    for i in range(1, len(bars)):
        up = bars[i].high - bars[i - 1].high
        down = bars[i - 1].low - bars[i].low
        plus_dm_list.append(up if up > down and up > 0 else 0.0)
        minus_dm_list.append(down if down > up and down > 0 else 0.0)
        tr = max(bars[i].high - bars[i].low,
                 abs(bars[i].high - bars[i - 1].close),
                 abs(bars[i].low - bars[i - 1].close))
        tr_list.append(tr)
    # Wilder 平滑
    atr_val = sum(tr_list[:period]) / period
    plus_dm = sum(plus_dm_list[:period]) / period
    minus_dm = sum(minus_dm_list[:period]) / period
    dx_list = []
    for i in range(period, len(tr_list)):
        atr_val = (atr_val * (period - 1) + tr_list[i]) / period
        plus_dm = (plus_dm * (period - 1) + plus_dm_list[i]) / period
        minus_dm = (minus_dm * (period - 1) + minus_dm_list[i]) / period
        plus_di = (plus_dm / atr_val * 100) if atr_val > 0 else 0
        minus_di = (minus_dm / atr_val * 100) if atr_val > 0 else 0
        di_sum = plus_di + minus_di
        dx = abs(plus_di - minus_di) / di_sum * 100 if di_sum > 0 else 0
        dx_list.append(dx)
    if not dx_list:
        return 0.0
    adx_val = sum(dx_list[:period]) / min(period, len(dx_list))
    for i in range(period, len(dx_list)):
        adx_val = (adx_val * (period - 1) + dx_list[i]) / period
    return adx_val


def momentum(prices: list[float], period: int) -> float:
    """动量 = 当前价 / N期前价 - 1"""
    if len(prices) <= period:
        return 0.0
    return prices[-1] / prices[-period - 1] - 1.0 if prices[-period - 1] != 0 else 0.0


def opening_range(bars: list[Bar], minutes: int) -> tuple[float, float]:
    """开盘区间的高低点。bars 必须按时间排序，取前 N 分钟内的 bar。"""
    if not bars:
        return 0.0, 0.0
    start_ts = bars[0].timestamp
    or_high = -float("inf")
    or_low = float("inf")
    from datetime import timedelta
    cutoff = start_ts + timedelta(minutes=minutes)
    for b in bars:
        if b.timestamp >= cutoff:
            break
        or_high = max(or_high, b.high)
        or_low = min(or_low, b.low)
    return or_high, or_low


def high_of_day(bars: list[Bar]) -> float:
    """日内最高价"""
    return max(b.high for b in bars) if bars else 0.0


def low_of_day(bars: list[Bar]) -> float:
    """日内最低价"""
    return min(b.low for b in bars) if bars else 0.0


def prev_day_high_low(bars: list[Bar]) -> tuple[float, float]:
    """前一个交易日的高低点。bars 应包含多日数据，按时间排序。"""
    if not bars:
        return 0.0, 0.0
    last_date = bars[-1].timestamp.date()
    prev_bars = [b for b in bars if b.timestamp.date() < last_date]
    if not prev_bars:
        return 0.0, 0.0
    prev_last_date = prev_bars[-1].timestamp.date()
    day_bars = [b for b in prev_bars if b.timestamp.date() == prev_last_date]
    return max(b.high for b in day_bars), min(b.low for b in day_bars)


def equal_levels(values: list[float], tolerance: float) -> list[float]:
    """检测重复出现的价格水平（等高/等低点）。tolerance 为相对容差。"""
    if not values:
        return []
    levels = []
    for i in range(len(values)):
        for j in range(i + 1, len(values)):
            if values[i] == 0:
                continue
            if abs(values[i] - values[j]) / values[i] <= tolerance:
                levels.append((values[i] + values[j]) / 2)
    return levels


def volume_ratio(bars: list[Bar], period: int) -> float:
    """当前 bar 成交量 / 前 N 根均量"""
    if len(bars) < period + 1:
        return 1.0
    avg = sum(b.volume for b in bars[-(period + 1):-1]) / period
    return bars[-1].volume / avg if avg > 0 else 1.0


def volume_spike(bars: list[Bar], period: int, threshold: float) -> bool:
    """成交量是否放量（> threshold × 均量）"""
    return volume_ratio(bars, period) > threshold


def stddev(values: list[float], period: int) -> float:
    """滚动标准差，返回最新值。"""
    if len(values) < period:
        return 0.0
    window = values[-period:]
    mean = sum(window) / period
    return (sum((x - mean) ** 2 for x in window) / period) ** 0.5


def atr_percentile(bars: list[Bar], atr_period: int, lookback: int) -> float:
    """当前 ATR 在历史 lookback 个 ATR 值中的百分位（0~1）。"""
    if len(bars) < atr_period + lookback:
        return 0.5
    atr_values = []
    for i in range(atr_period, len(bars)):
        atr_values.append(atr(bars[: i + 1], atr_period))
    current = atr_values[-1]
    recent = atr_values[-lookback:]
    rank = sum(1 for v in recent if v <= current)
    return rank / len(recent)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `"/c/ProgramData/anaconda3/envs/quant_trading/python.exe" -m pytest tests/test_indicators.py -v`
Expected: all PASS

- [ ] **Step 5: Commit**

```bash
git add strategies/bases/__init__.py strategies/bases/indicators.py tests/test_indicators.py
git commit -m "feat(factory): add shared indicator library with 16 functions + tests"
```

---

### Task 2: MechanismBase — Shared Strategy Foundation

**Files:**
- Create: `strategies/bases/mechanism_base.py`
- Create: `tests/test_mechanism_base.py`

**Context:** `MechanismBase` inherits `Strategy` (from `core/strategy.py`). It adds: regime filtering (daily level, using `params["regime_daily_map"]` injected by caller), time window filtering, EOD forced close, and R-multiple exit framework. All 20 factory strategies will inherit from this or one of the 4 mechanism subclasses.

Key existing patterns to follow:
- `Strategy.__init__(symbols, event_queue, params)` — call `super().__init__()` first
- `Strategy._update_bar_buffer(event)` — call at top of `on_bar()`
- `Strategy.emit_signal(signal)` — the only way to emit signals
- `Strategy.on_session_start(date_str)` — called by engine at start of each day
- `Strategy.on_fill(symbol, side, quantity)` — called on fill events
- Regime data: `params.get("regime_daily_map", {})` — `{date_str: regime_str}` dict
- Time zone: ET (America/New_York), market hours 09:30-16:00

- [ ] **Step 1: Write MechanismBase tests**

```python
# tests/test_mechanism_base.py
"""MechanismBase 单元测试 — regime/time/EOD/R-exit"""
import pytest
from datetime import datetime, time, timezone
from queue import Queue
from core.events import Bar, DataEvent, SignalEvent, OrderSide, TimeFrame

# MechanismBase 是抽象类，需要一个最小具体子类来测试
class _DummyStrategy:
    """延迟定义，在 test 方法中 import 后构建"""
    pass


def make_event(symbol="SPY", close=100.0, ts=None, volume=1000.0):
    if ts is None:
        ts = datetime(2025, 6, 15, 10, 0, tzinfo=timezone.utc)
    bar = Bar(symbol, ts, close, close+1, close-1, close, volume, "5min")
    evt = DataEvent()
    evt.add_bar(bar)
    return evt


class TestRegimeFilter:
    def _make_strategy(self, allowed_regimes, regime_map):
        from strategies.bases.mechanism_base import MechanismBase
        class DummyStrat(MechanismBase):
            strategy_id = "dummy_test"
            mechanism = "breakout"
            @property
            def name(self):
                return "dummy_test_spy_5min"
            def _generate_signal(self, symbol, bar, bars):
                # 总是产生买入信号
                return SignalEvent(symbol=symbol, side=OrderSide.BUY,
                                  stop_loss=bar.close - 2)
        q = Queue()
        params = {
            "allowed_regimes": allowed_regimes,
            "regime_daily_map": regime_map,
            "time_start": "09:30",
            "time_end": "16:00",
            "force_close_time": "15:45",
        }
        return DummyStrat(symbols=["SPY"], event_queue=q, params=params), q

    def test_regime_allowed_emits_signal(self):
        strat, q = self._make_strategy(
            ["TRENDING_UP"], {"2025-06-15": "TRENDING_UP"}
        )
        strat.on_session_start("2025-06-15")
        event = make_event(ts=datetime(2025, 6, 15, 14, 30, tzinfo=timezone.utc))
        strat.on_bar(event)
        signals = []
        while not q.empty():
            signals.append(q.get())
        assert any(s.type.value == "SIGNAL" for s in signals)

    def test_regime_blocked_no_signal(self):
        strat, q = self._make_strategy(
            ["RANGING"], {"2025-06-15": "TRENDING_UP"}
        )
        strat.on_session_start("2025-06-15")
        event = make_event(ts=datetime(2025, 6, 15, 14, 30, tzinfo=timezone.utc))
        strat.on_bar(event)
        signals = []
        while not q.empty():
            signals.append(q.get())
        assert not any(s.type.value == "SIGNAL" for s in signals)

    def test_no_regime_map_allows_all(self):
        strat, q = self._make_strategy(["TRENDING_UP"], {})
        strat.on_session_start("2025-06-15")
        event = make_event(ts=datetime(2025, 6, 15, 14, 30, tzinfo=timezone.utc))
        strat.on_bar(event)
        signals = []
        while not q.empty():
            signals.append(q.get())
        # 无 regime 数据时默认放行
        assert any(s.type.value == "SIGNAL" for s in signals)


class TestTimeFilter:
    def _make_strategy(self, time_start, time_end):
        from strategies.bases.mechanism_base import MechanismBase
        class DummyStrat(MechanismBase):
            strategy_id = "dummy_test"
            mechanism = "breakout"
            @property
            def name(self):
                return "dummy_test_spy_5min"
            def _generate_signal(self, symbol, bar, bars):
                return SignalEvent(symbol=symbol, side=OrderSide.BUY,
                                  stop_loss=bar.close - 2)
        q = Queue()
        params = {
            "time_start": time_start,
            "time_end": time_end,
            "force_close_time": "15:45",
        }
        return DummyStrat(symbols=["SPY"], event_queue=q, params=params), q

    def test_within_window_emits(self):
        strat, q = self._make_strategy("10:00", "14:00")
        strat.on_session_start("2025-06-15")
        event = make_event(ts=datetime(2025, 6, 15, 16, 0, tzinfo=timezone.utc))  # 12:00 ET
        strat.on_bar(event)
        signals = []
        while not q.empty():
            signals.append(q.get())
        assert any(s.type.value == "SIGNAL" for s in signals)

    def test_outside_window_no_signal(self):
        strat, q = self._make_strategy("10:00", "11:00")
        strat.on_session_start("2025-06-15")
        # 15:00 ET = 19:00 UTC (EDT offset = -4)
        event = make_event(ts=datetime(2025, 6, 15, 19, 0, tzinfo=timezone.utc))
        strat.on_bar(event)
        signals = []
        while not q.empty():
            signals.append(q.get())
        signal_events = [s for s in signals if s.type.value == "SIGNAL"]
        assert len(signal_events) == 0


class TestEODClose:
    def _make_positioned_strategy(self):
        from strategies.bases.mechanism_base import MechanismBase
        class DummyStrat(MechanismBase):
            strategy_id = "dummy_test"
            mechanism = "breakout"
            @property
            def name(self):
                return "dummy_test_spy_5min"
            def _generate_signal(self, symbol, bar, bars):
                return None  # 不主动发信号
        q = Queue()
        params = {
            "time_start": "09:30",
            "time_end": "16:00",
            "force_close_time": "15:45",
        }
        strat = DummyStrat(symbols=["SPY"], event_queue=q, params=params)
        strat._position["SPY"] = 1  # 模拟持有多头
        return strat, q

    def test_eod_emits_close_signal(self):
        strat, q = self._make_positioned_strategy()
        strat.on_session_start("2025-06-15")
        # 15:45 ET = 19:45 UTC (EDT)
        event = make_event(ts=datetime(2025, 6, 15, 19, 45, tzinfo=timezone.utc))
        strat.on_bar(event)
        signals = []
        while not q.empty():
            signals.append(q.get())
        close_signals = [s for s in signals if s.type.value == "SIGNAL" and s.side == OrderSide.SELL]
        assert len(close_signals) >= 1
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `"/c/ProgramData/anaconda3/envs/quant_trading/python.exe" -m pytest tests/test_mechanism_base.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'strategies.bases.mechanism_base'`

- [ ] **Step 3: Implement MechanismBase**

```python
# strategies/bases/mechanism_base.py
"""
strategies/bases/mechanism_base.py — 工厂策略通用父类

继承 core.strategy.Strategy，为所有工厂策略提供：
- Regime 过滤（日级别，regime_daily_map 注入）
- 时间窗口过滤
- EOD 强制平仓信号
- R 倍数出场框架
- 指标缓存

子类不直接实现 on_bar()，而是实现 _generate_signal()。
"""
from __future__ import annotations

import logging
from abc import abstractmethod
from datetime import time
from typing import Optional

import pytz

from core.events import Bar, DataEvent, OrderSide, SignalEvent, TimeFrame
from core.strategy import Strategy

logger = logging.getLogger(__name__)
ET = pytz.timezone("America/New_York")


class MechanismBase(Strategy):
    """工厂策略的通用父类。不直接实例化。"""

    # 子类必须设置
    strategy_id: str = ""
    mechanism: str = ""  # breakout / mean_reversion / trend / liquidity / hybrid

    def __init__(self, symbols: list[str], event_queue, params: dict) -> None:
        super().__init__(symbols, event_queue, params)
        p = params

        # --- Regime 过滤 ---
        self._allowed_regimes: list[str] = p.get("allowed_regimes", [])
        self._regime_daily_map: dict[str, str] = p.get("regime_daily_map", {})
        self._current_regime: Optional[str] = None
        self._regime_blocked: bool = False

        # --- 时间窗口 ---
        _ts = p.get("time_start", "09:30")
        _te = p.get("time_end", "16:00")
        self._time_start = time(*map(int, _ts.split(":")))
        self._time_end = time(*map(int, _te.split(":")))

        # --- EOD 强平 ---
        _fc = p.get("force_close_time", "15:45")
        self._force_close_time = time(*map(int, _fc.split(":")))

        # --- R 倍数出场 ---
        self._tp_ratio: float = p.get("tp_ratio", 2.0)
        self._sl_ratio: float = p.get("sl_ratio", 1.0)

        # --- 入场追踪（基类管理） ---
        self._entry_price: dict[str, float] = {}
        self._stop_loss_price: dict[str, float] = {}

        # --- 日内 bar 缓存（当日 bar，每日重置） ---
        self._day_bars: dict[str, list[Bar]] = {s: [] for s in symbols}

    # ------------------------------------------------------------------
    # on_session_start: 重置日内状态 + 读取 regime
    # ------------------------------------------------------------------

    def on_session_start(self, date: str) -> None:
        super().on_session_start(date)
        # 重置日内 bar
        for s in self.symbols:
            self._day_bars[s] = []
        self._entry_price.clear()
        self._stop_loss_price.clear()

        # 读取当日 regime
        self._current_regime = self._regime_daily_map.get(date)
        if self._allowed_regimes and self._current_regime:
            self._regime_blocked = self._current_regime not in self._allowed_regimes
        else:
            self._regime_blocked = False

        if self._regime_blocked:
            logger.debug("[%s] Regime 过滤: %s 不在 %s 中，当日静默",
                        self.name, self._current_regime, self._allowed_regimes)

    # ------------------------------------------------------------------
    # on_bar: 统一入口，子类不要覆写此方法
    # ------------------------------------------------------------------

    def on_bar(self, event: DataEvent) -> None:
        self._update_bar_buffer(event)

        for symbol in self.symbols:
            bar = event.bars.get(symbol)
            if bar is None:
                continue

            # 维护日内 bar 缓存
            self._day_bars[symbol].append(bar)

            # 获取 ET 时间
            et_time = self._to_et_time(bar.timestamp)

            # EOD 强平检查（优先级最高）
            if et_time >= self._force_close_time and self.has_position(symbol):
                self._emit_close(symbol, bar)
                continue

            # Regime 过滤
            if self._regime_blocked:
                continue

            # 时间窗口过滤
            if not (self._time_start <= et_time < self._time_end):
                continue

            # 委托给子类生成信号
            all_bars = self.bars(symbol)
            signal = self._generate_signal(symbol, bar, all_bars)
            if signal is not None:
                self.emit_signal(signal)

    # ------------------------------------------------------------------
    # 子类必须实现的钩子
    # ------------------------------------------------------------------

    @abstractmethod
    def _generate_signal(
        self, symbol: str, bar: Bar, bars: list[Bar]
    ) -> Optional[SignalEvent]:
        """
        子类实现此方法生成信号。返回 SignalEvent 或 None。
        此方法在 regime/time 过滤通过后才会被调用。
        """
        ...

    # ------------------------------------------------------------------
    # 工具方法
    # ------------------------------------------------------------------

    def _emit_close(self, symbol: str, bar: Bar) -> None:
        """发出平仓信号"""
        if self._position.get(symbol, 0) > 0:
            side = OrderSide.SELL
        elif self._position.get(symbol, 0) < 0:
            side = OrderSide.BUY
        else:
            return
        self.emit_signal(SignalEvent(
            symbol=symbol, side=side, strength=1.0,
            timeframe=bar.timeframe,
        ))

    def _to_et_time(self, ts) -> time:
        """将 timestamp 转换为 ET 时间的 time 对象"""
        if ts.tzinfo is None:
            import pytz
            ts = pytz.utc.localize(ts)
        et_dt = ts.astimezone(ET)
        return et_dt.time()

    def calc_take_profit(self, entry: float, stop: float, side: OrderSide) -> float:
        """根据 R 倍数计算止盈价"""
        r = abs(entry - stop)
        if side == OrderSide.BUY:
            return entry + self._tp_ratio * r
        else:
            return entry - self._tp_ratio * r
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `"/c/ProgramData/anaconda3/envs/quant_trading/python.exe" -m pytest tests/test_mechanism_base.py -v`
Expected: all PASS

- [ ] **Step 5: Commit**

```bash
git add strategies/bases/mechanism_base.py tests/test_mechanism_base.py
git commit -m "feat(factory): add MechanismBase with regime/time/EOD filtering"
```

---

### Task 3: BreakoutBase

**Files:**
- Create: `strategies/bases/breakout_base.py`
- Create: `tests/test_breakout_base.py`

**Context:** BreakoutBase adds level detection + breakout confirmation pattern. Child strategies only implement `detect_level()` and `confirm_breakout()`.

- [ ] **Step 1: Write BreakoutBase tests**

```python
# tests/test_breakout_base.py
"""BreakoutBase 单元测试"""
import pytest
from datetime import datetime, timezone
from queue import Queue
from core.events import Bar, DataEvent, SignalEvent, OrderSide


def make_event(symbol, close, high, low, ts):
    bar = Bar(symbol, ts, close, high, low, close, 1000, "5min")
    evt = DataEvent()
    evt.add_bar(bar)
    return evt


class TestBreakoutBase:
    def _make_strategy(self, resistance=105.0, support=95.0):
        from strategies.bases.breakout_base import BreakoutBase

        class SimpleBreakout(BreakoutBase):
            strategy_id = "test_breakout"
            mechanism = "breakout"

            @property
            def name(self):
                return "test_breakout_spy_5min"

            def detect_level(self, symbol, bars):
                return resistance, support

            def confirm_breakout(self, bar, direction, level):
                return True

        q = Queue()
        params = {
            "time_start": "09:30", "time_end": "16:00",
            "force_close_time": "15:45",
            "tp_ratio": 2.0, "sl_ratio": 1.0,
        }
        return SimpleBreakout(symbols=["SPY"], event_queue=q, params=params), q

    def test_break_above_resistance_long(self):
        strat, q = self._make_strategy(resistance=105.0, support=95.0)
        strat.on_session_start("2025-06-15")
        # 先喂几根 bar 建立缓冲
        for i in range(5):
            ts = datetime(2025, 6, 15, 14, i*5, tzinfo=timezone.utc)
            strat.on_bar(make_event("SPY", 100, 101, 99, ts))
        # close=106 突破 resistance=105
        ts = datetime(2025, 6, 15, 14, 25, tzinfo=timezone.utc)
        strat.on_bar(make_event("SPY", 106, 107, 104, ts))
        signals = []
        while not q.empty():
            signals.append(q.get())
        buy_signals = [s for s in signals if hasattr(s, 'side') and s.side == OrderSide.BUY]
        assert len(buy_signals) == 1

    def test_break_below_support_short(self):
        strat, q = self._make_strategy(resistance=105.0, support=95.0)
        strat.on_session_start("2025-06-15")
        for i in range(5):
            ts = datetime(2025, 6, 15, 14, i*5, tzinfo=timezone.utc)
            strat.on_bar(make_event("SPY", 100, 101, 99, ts))
        # close=94 跌破 support=95
        ts = datetime(2025, 6, 15, 14, 25, tzinfo=timezone.utc)
        strat.on_bar(make_event("SPY", 94, 96, 93, ts))
        signals = []
        while not q.empty():
            signals.append(q.get())
        sell_signals = [s for s in signals if hasattr(s, 'side') and s.side == OrderSide.SELL]
        assert len(sell_signals) == 1

    def test_no_break_no_signal(self):
        strat, q = self._make_strategy(resistance=105.0, support=95.0)
        strat.on_session_start("2025-06-15")
        for i in range(10):
            ts = datetime(2025, 6, 15, 14, i*5, tzinfo=timezone.utc)
            strat.on_bar(make_event("SPY", 100, 101, 99, ts))
        signals = []
        while not q.empty():
            signals.append(q.get())
        signal_events = [s for s in signals if hasattr(s, 'side')]
        assert len(signal_events) == 0

    def test_no_duplicate_signal_same_day(self):
        """同日突破后不应重复发信号"""
        strat, q = self._make_strategy(resistance=105.0, support=95.0)
        strat.on_session_start("2025-06-15")
        for i in range(3):
            ts = datetime(2025, 6, 15, 14, i*5, tzinfo=timezone.utc)
            strat.on_bar(make_event("SPY", 100, 101, 99, ts))
        # 两次突破
        for i in range(2):
            ts = datetime(2025, 6, 15, 14, (3+i)*5, tzinfo=timezone.utc)
            strat.on_bar(make_event("SPY", 106, 107, 104, ts))
        signals = []
        while not q.empty():
            signals.append(q.get())
        buy_signals = [s for s in signals if hasattr(s, 'side') and s.side == OrderSide.BUY]
        assert len(buy_signals) == 1  # 只发一次
```

- [ ] **Step 2: Run tests to verify they fail**

- [ ] **Step 3: Implement BreakoutBase**

```python
# strategies/bases/breakout_base.py
"""
strategies/bases/breakout_base.py — 突破机制基类

子类只需实现：
- detect_level(symbol, bars) -> (resistance, support)
- confirm_breakout(bar, direction, level) -> bool（可选，默认 True）
"""
from __future__ import annotations

import logging
from typing import Optional

from core.events import Bar, OrderSide, SignalEvent
from strategies.bases.mechanism_base import MechanismBase

logger = logging.getLogger(__name__)


class BreakoutBase(MechanismBase):
    """突破类策略基类"""

    def __init__(self, symbols, event_queue, params):
        super().__init__(symbols, event_queue, params)
        self._breakout_fired: dict[str, bool] = {s: False for s in symbols}

    def on_session_start(self, date: str) -> None:
        super().on_session_start(date)
        for s in self.symbols:
            self._breakout_fired[s] = False

    def detect_level(self, symbol: str, bars: list[Bar]) -> tuple[float, float]:
        """返回 (resistance, support)。子类必须实现。"""
        raise NotImplementedError

    def confirm_breakout(self, bar: Bar, direction: str, level: float) -> bool:
        """二次确认突破有效性。子类可覆写。默认 True。"""
        return True

    def _generate_signal(self, symbol, bar, bars):
        if self._breakout_fired.get(symbol, False):
            return None
        if len(bars) < 3:
            return None

        resistance, support = self.detect_level(symbol, bars)
        if resistance <= 0 or support <= 0:
            return None

        # 多头突破
        if bar.close > resistance:
            if self.confirm_breakout(bar, "long", resistance):
                self._breakout_fired[symbol] = True
                stop = support
                tp = self.calc_take_profit(bar.close, stop, OrderSide.BUY)
                return SignalEvent(
                    symbol=symbol, side=OrderSide.BUY, strength=1.0,
                    stop_loss=stop, take_profit=tp,
                    timeframe=bar.timeframe,
                )
        # 空头突破
        elif bar.close < support:
            if self.confirm_breakout(bar, "short", support):
                self._breakout_fired[symbol] = True
                stop = resistance
                tp = self.calc_take_profit(bar.close, stop, OrderSide.SELL)
                return SignalEvent(
                    symbol=symbol, side=OrderSide.SELL, strength=1.0,
                    stop_loss=stop, take_profit=tp,
                    timeframe=bar.timeframe,
                )
        return None
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `"/c/ProgramData/anaconda3/envs/quant_trading/python.exe" -m pytest tests/test_breakout_base.py -v`

- [ ] **Step 5: Commit**

```bash
git add strategies/bases/breakout_base.py tests/test_breakout_base.py
git commit -m "feat(factory): add BreakoutBase with level detection + breakout confirmation"
```

---

### Task 4: MeanReversionBase

**Files:**
- Create: `strategies/bases/mean_reversion_base.py`
- Create: `tests/test_mean_reversion_base.py`

- [ ] **Step 1: Write tests** — Test mean/bands computation, signal on extreme, tp=mean, no signal when in range

- [ ] **Step 2: Run tests to verify they fail**

- [ ] **Step 3: Implement MeanReversionBase** — Same pattern as BreakoutBase: hooks `compute_mean()` + `compute_bands()`, base handles detection + signal emission. `_generate_signal()` checks `bar.close < lower → BUY`, `bar.close > upper → SELL`. SL = band outside × `sl_ratio`, TP = mean.

- [ ] **Step 4: Run tests to verify they pass**

- [ ] **Step 5: Commit**

```bash
git commit -m "feat(factory): add MeanReversionBase with mean/bands framework"
```

---

### Task 5: TrendBase

**Files:**
- Create: `strategies/bases/trend_base.py`
- Create: `tests/test_trend_base.py`

- [ ] **Step 1: Write tests** — Test trend detection (up/down/none), entry signal when trend+entry aligned, trailing stop management (EMA or ATR configurable), no signal on no trend

- [ ] **Step 2: Run tests to verify they fail**

- [ ] **Step 3: Implement TrendBase** — Hooks: `detect_trend()` → `'up'/'down'/None`, `detect_entry()` → `bool`. `_generate_signal()` checks trend first, then entry. Trailing stop: track `_trailing_stop` dict, update each bar, emit SELL/BUY when price crosses trail.

- [ ] **Step 4: Run tests to verify they pass**

- [ ] **Step 5: Commit**

```bash
git commit -m "feat(factory): add TrendBase with trend detection + trailing stop"
```

---

### Task 6: LiquidityBase

**Files:**
- Create: `strategies/bases/liquidity_base.py`
- Create: `tests/test_liquidity_base.py`

- [ ] **Step 1: Write tests** — Test level detection, sweep detection (price breaks level then closes back), no signal without sweep/rejection

- [ ] **Step 2: Run tests to verify they fail**

- [ ] **Step 3: Implement LiquidityBase** — Hooks: `detect_liquidity_level()` → `list[float]`, `detect_sweep()` → `bool`. `_generate_signal()` tracks levels, detects sweep candidates, confirms rejection, emits reverse signal.

- [ ] **Step 4: Run tests to verify they pass**

- [ ] **Step 5: Commit**

```bash
git commit -m "feat(factory): add LiquidityBase with sweep detection + rejection"
```

---

## Phase P2a: First 5 Strategy Templates (1 per mechanism)

### Task 7: orb_basic (#1, Breakout)

**Files:**
- Create: `strategies/factory/__init__.py`
- Create: `strategies/factory/orb_basic.py`
- Create: `config/factory/orb_basic.yaml`
- Create: `tests/test_factory_strategies.py`

- [ ] **Step 1: Write orb_basic tests**

```python
# tests/test_factory_strategies.py (start with orb_basic)
"""工厂策略 smoke tests"""
import pytest
from datetime import datetime, timedelta, timezone
from queue import Queue
from core.events import Bar, DataEvent, OrderSide


def feed_bars(strat, symbol, prices, start_ts, interval_min=5):
    """喂入一系列 bar，返回队列中的信号"""
    q = strat.event_queue
    for i, (o, h, l, c, v) in enumerate(prices):
        ts = start_ts + timedelta(minutes=i * interval_min)
        bar = Bar(symbol, ts, o, h, l, c, v, "5min")
        evt = DataEvent()
        evt.add_bar(bar)
        strat.on_bar(evt)
    signals = []
    while not q.empty():
        signals.append(q.get())
    return [s for s in signals if hasattr(s, 'side')]


class TestORBBasic:
    def _make(self):
        from strategies.factory.orb_basic import ORBBasicStrategy
        q = Queue()
        params = {
            "timeframe": "5min",
            "or_minutes": 15,  # 3 bars × 5min
            "tp_ratio": 2.0,
            "time_start": "09:30",
            "time_end": "11:00",
            "force_close_time": "15:45",
        }
        strat = ORBBasicStrategy(["SPY"], q, params)
        strat.on_session_start("2025-06-15")
        return strat

    def test_breakout_above_or(self):
        strat = self._make()
        # 09:30 ET = 13:30 UTC (EDT)
        base = datetime(2025, 6, 15, 13, 30, tzinfo=timezone.utc)
        # 前3根bar: 形成OR, high=102, low=98
        or_bars = [
            (100, 101, 99, 100, 1000),   # 09:30
            (100, 102, 99, 101, 1000),   # 09:35
            (101, 102, 98, 99, 1000),    # 09:40
        ]
        # 第4根bar: close=103 突破 OR high=102
        breakout = [(101, 104, 100, 103, 2000)]  # 09:45
        signals = feed_bars(strat, "SPY", or_bars + breakout, base)
        buy = [s for s in signals if s.side == OrderSide.BUY]
        assert len(buy) == 1
        assert buy[0].stop_loss == 98  # OR low

    def test_no_breakout_no_signal(self):
        strat = self._make()
        base = datetime(2025, 6, 15, 13, 30, tzinfo=timezone.utc)
        bars = [(100, 101, 99, 100, 1000)] * 6
        signals = feed_bars(strat, "SPY", bars, base)
        assert len(signals) == 0

    def test_outside_time_window_no_signal(self):
        strat = self._make()
        # 12:00 ET = 16:00 UTC → 超过 time_end=11:00
        base = datetime(2025, 6, 15, 16, 0, tzinfo=timezone.utc)
        or_bars = [(100, 102, 98, 100, 1000)] * 3
        breakout = [(101, 104, 100, 103, 2000)]
        signals = feed_bars(strat, "SPY", or_bars + breakout, base)
        assert len(signals) == 0
```

- [ ] **Step 2: Run tests to verify they fail**

- [ ] **Step 3: Create YAML config**

```yaml
# config/factory/orb_basic.yaml
strategy:
  strategy_id: orb_basic
  mechanism: breakout
  symbols: ["SPY"]
  timeframe: "5min"

regime:
  enabled: true
  allowed_regimes: ["TRENDING_UP", "TRENDING_DOWN", "HIGH_VOL"]

session:
  time_start: "09:45"
  time_end: "11:00"
  force_close_time: "15:45"

breakout:
  tp_ratio: 2.0
  sl_ratio: 1.0

orb:
  or_minutes: 15
  require_close_break: true
```

- [ ] **Step 4: Implement orb_basic.py**

```python
# strategies/factory/orb_basic.py
"""#1 ORB 基础版 — 开盘区间突破"""
from __future__ import annotations
from core.events import Bar
from strategies.bases.breakout_base import BreakoutBase
from strategies.bases import indicators


class ORBBasicStrategy(BreakoutBase):
    strategy_id = "orb_basic"
    mechanism = "breakout"

    def __init__(self, symbols, event_queue, params):
        super().__init__(symbols, event_queue, params)
        self._or_minutes = params.get("or_minutes", 15)
        self._or_high: dict[str, float] = {}
        self._or_low: dict[str, float] = {}
        self._or_formed: dict[str, bool] = {s: False for s in symbols}

    @property
    def name(self):
        sym = self.symbols[0].lower() if self.symbols else "unknown"
        return f"orb_basic_{sym}_5min"

    def on_session_start(self, date):
        super().on_session_start(date)
        for s in self.symbols:
            self._or_formed[s] = False
            self._or_high[s] = 0
            self._or_low[s] = 0

    def detect_level(self, symbol, bars):
        day_bars = self._day_bars.get(symbol, [])
        if not day_bars:
            return 0, 0
        if not self._or_formed.get(symbol, False):
            h, l = indicators.opening_range(day_bars, self._or_minutes)
            if len(day_bars) >= max(1, self._or_minutes // 5):
                # 检查是否已过 OR 时间
                elapsed = (day_bars[-1].timestamp - day_bars[0].timestamp).total_seconds() / 60
                if elapsed >= self._or_minutes:
                    self._or_formed[symbol] = True
                    self._or_high[symbol] = h
                    self._or_low[symbol] = l
        return self._or_high.get(symbol, 0), self._or_low.get(symbol, 0)
```

- [ ] **Step 5: Run tests to verify they pass**

- [ ] **Step 6: Commit**

```bash
git add strategies/factory/__init__.py strategies/factory/orb_basic.py config/factory/orb_basic.yaml tests/test_factory_strategies.py
git commit -m "feat(factory): add orb_basic strategy template (#1)"
```

---

### Task 8: vwap_reversion (#5, MeanReversion)

**Files:**
- Create: `strategies/factory/vwap_reversion.py`
- Create: `config/factory/vwap_reversion.yaml`
- Modify: `tests/test_factory_strategies.py` — add TestVWAPReversion class

- [ ] **Step 1: Write tests** — Feed bars above/below VWAP±2σ, verify long/short signals, verify tp=VWAP

- [ ] **Step 2: Implement YAML + strategy** — `compute_mean()` returns `indicators.vwap(day_bars)`, `compute_bands()` returns `vwap ± std_mult * std`

- [ ] **Step 3: Run tests, commit**

```bash
git commit -m "feat(factory): add vwap_reversion strategy template (#5)"
```

---

### Task 9: ema_trend (#8, Trend)

**Files:**
- Create: `strategies/factory/ema_trend.py`
- Create: `config/factory/ema_trend.yaml`
- Modify: `tests/test_factory_strategies.py` — add TestEMATrend class

- [ ] **Step 1: Write tests** — EMA 9>21>50 → long entry, 9<21<50 → short, no alignment → no signal

- [ ] **Step 2: Implement YAML + strategy** — `detect_trend()` checks EMA alignment, `detect_entry()` checks price near fast EMA

- [ ] **Step 3: Run tests, commit**

```bash
git commit -m "feat(factory): add ema_trend strategy template (#8)"
```

---

### Task 10: orb_fake_break (#3, Liquidity)

**Files:**
- Create: `strategies/factory/orb_fake_break.py`
- Create: `config/factory/orb_fake_break.yaml`
- Modify: `tests/test_factory_strategies.py` — add TestFakeBreakout class

- [ ] **Step 1: Write tests** — Break above OR then close back inside → short signal, same for low side

- [ ] **Step 2: Implement YAML + strategy** — `detect_liquidity_level()` returns OR high/low, `detect_sweep()` checks close back inside range within N bars

- [ ] **Step 3: Run tests, commit**

```bash
git commit -m "feat(factory): add orb_fake_break strategy template (#3)"
```

---

### Task 11: trend_vwap_filter (#15, Hybrid)

**Files:**
- Create: `strategies/factory/trend_vwap_filter.py`
- Create: `config/factory/trend_vwap_filter.yaml`
- Modify: `tests/test_factory_strategies.py` — add TestTrendVWAPFilter class

- [ ] **Step 1: Write tests** — EMA trend up + price > VWAP → long, trend down + price < VWAP → short

- [ ] **Step 2: Implement YAML + strategy** — Inherits TrendBase, `detect_trend()` uses EMA, `detect_entry()` adds VWAP side check

- [ ] **Step 3: Run tests, commit**

```bash
git commit -m "feat(factory): add trend_vwap_filter strategy template (#15)"
```

---

## Phase P3a: Registry + Batch Runner (MVP)

### Task 12: Strategy Registry

**Files:**
- Create: `factory/__init__.py`
- Create: `factory/registry.py`
- Create: `tests/test_registry.py`

- [ ] **Step 1: Write tests** — `discover()` finds 5 factory strategies, `list_by_mechanism()` filters correctly, `register_baseline()` adds T3/T7/T9, `get()` returns correct StrategyInfo

- [ ] **Step 2: Implement registry.py** — Uses `importlib` + `inspect` to scan `strategies/factory/`, finds subclasses of `MechanismBase`, reads `strategy_id` and `mechanism` class attributes

- [ ] **Step 3: Run tests, commit**

```bash
git commit -m "feat(factory): add StrategyRegistry with auto-discovery"
```

---

### Task 13: Batch Runner

**Files:**
- Create: `factory/batch_runner.py`
- Create: `tests/test_batch_runner.py`

**Context:** The batch runner creates fresh `Queue`, `HistoricalDataHandler`, `SimulatedExecutionHandler`, `BasicRiskManager`, `BasicPortfolio`, `BacktestEngine` for each strategy × symbol run. It then extracts metrics from `BasicPortfolio.get_performance_stats()` and computes additional metrics (expectancy, calmar, trade frequency).

Key existing wiring pattern (from `run_backtest.py:main()`):
- `HistoricalDataHandler(symbols, timeframe, event_queue, config, start, end, is_futures=False)`
- `SimulatedExecutionHandler(event_queue, config, initial_equity)`
- `BasicRiskManager(event_queue, config, execution_handler)`
- `BasicPortfolio(initial_equity, config, risk_manager, execution_handler)`
- `BacktestEngine(data_handler, [strategy], risk_manager, execution_handler, portfolio, allow_overnight=False)`

- [ ] **Step 1: Write tests** — Integration test: run orb_basic on SPY 5min for 1 month, verify BacktestResult has valid fields (sharpe not NaN, trades > 0)

- [ ] **Step 2: Implement batch_runner.py** — `BacktestResult` dataclass, `BatchRunner.run_all()` iterates registry × symbols, `_run_single()` assembles components and runs engine. CLI: `python -m factory.batch_runner --symbols SPY --start 2024-01-01 --end 2024-03-01`

- [ ] **Step 3: Run tests, commit**

```bash
git commit -m "feat(factory): add BatchRunner with BacktestResult extraction"
```

---

## Phase P4a: Screener MVP

### Task 14: Screener — 3-Layer Filter

**Files:**
- Create: `factory/screener.py`
- Create: `tests/test_screener.py`

- [ ] **Step 1: Write tests** — Test Layer 1 rejection (trades < 100), Layer 2 pass (expectancy > 0.2R), Layer 3 flag (WR > 85% + Sharpe > 3.0), overall ranking

- [ ] **Step 2: Implement screener.py** — `ScreeningResult` dataclass, `Screener.screen(results: list[BacktestResult])` applies 3 layers, returns sorted `list[ScreeningResult]`

- [ ] **Step 3: Run tests, commit**

```bash
git commit -m "feat(factory): add Screener with 3-layer filtering + ranking"
```

---

## CHECKPOINT: Validate Architecture

**Before proceeding to P2b, run the full pipeline with 5 strategies:**

```bash
"/c/ProgramData/anaconda3/envs/quant_trading/python.exe" -m factory.batch_runner \
    --symbols SPY --start 2024-01-01 --end 2025-01-01

"/c/ProgramData/anaconda3/envs/quant_trading/python.exe" -m factory.screener \
    --input results/factory/batch_results.json
```

**Verify:**
- [ ] All 5 strategies produce BacktestResult with valid metrics
- [ ] Screener correctly filters/ranks results
- [ ] No architecture issues (regime, time filter, EOD close all working)
- [ ] Run full test suite: `pytest tests/test_indicators.py tests/test_mechanism_base.py tests/test_breakout_base.py tests/test_mean_reversion_base.py tests/test_trend_base.py tests/test_liquidity_base.py tests/test_factory_strategies.py tests/test_registry.py tests/test_batch_runner.py tests/test_screener.py -v`

---

## Phase P2b: Remaining 15 Strategy Templates

### Task 15: Breakout strategies (#2, #9, #10, #13, #14, #16, #17)

**Files:**
- Create: `strategies/factory/orb_volume.py` (#2)
- Create: `strategies/factory/momentum_burst.py` (#9)
- Create: `strategies/factory/hod_break.py` (#10)
- Create: `strategies/factory/atr_breakout.py` (#13)
- Create: `strategies/factory/vol_compression_break.py` (#14)
- Create: `strategies/factory/breakout_retest.py` (#16)
- Create: `strategies/factory/momentum_open_only.py` (#17)
- Create: 7 YAML configs in `config/factory/`
- Modify: `tests/test_factory_strategies.py` — add 7 test classes

Each strategy ~50-80 lines. Implementation pattern: inherit BreakoutBase, implement `detect_level()` + `confirm_breakout()`.

- [ ] **Step 1: Implement all 7 Breakout strategies + YAMLs**
- [ ] **Step 2: Write smoke tests for each (signal generation, no-signal case)**
- [ ] **Step 3: Run all tests, commit**

```bash
git commit -m "feat(factory): add 7 breakout strategy templates (#2,#9,#10,#13,#14,#16,#17)"
```

---

### Task 16: MeanReversion strategies (#6, #18, #20)

**Files:**
- Create: `strategies/factory/vwap_midday.py` (#6)
- Create: `strategies/factory/mr_vol_filter.py` (#18)
- Create: `strategies/factory/news_spike_fade.py` (#20)
- Create: 3 YAML configs
- Modify: `tests/test_factory_strategies.py`

- [ ] **Steps: Implement + test + commit**

```bash
git commit -m "feat(factory): add 3 mean reversion strategy templates (#6,#18,#20)"
```

---

### Task 17: Trend strategies (#4, #7, #19)

**Files:**
- Create: `strategies/factory/opening_drive.py` (#4)
- Create: `strategies/factory/vwap_trend_pullback.py` (#7)
- Create: `strategies/factory/mtf_trend.py` (#19) — uses internal 5min→15min aggregation like T9
- Create: 3 YAML configs
- Modify: `tests/test_factory_strategies.py`

- [ ] **Steps: Implement + test + commit**

```bash
git commit -m "feat(factory): add 3 trend strategy templates (#4,#7,#19)"
```

---

### Task 18: Liquidity strategies (#11, #12)

**Files:**
- Create: `strategies/factory/equal_high_sweep.py` (#11)
- Create: `strategies/factory/pdh_sweep.py` (#12)
- Create: 2 YAML configs
- Modify: `tests/test_factory_strategies.py`

- [ ] **Steps: Implement + test + commit**

```bash
git commit -m "feat(factory): add 2 liquidity strategy templates (#11,#12)"
```

---

### Task 19: Hybrid strategy (#16 breakout_retest already done, add remaining)

**Files:**
- Create: `strategies/factory/momentum_open_only.py` (#17 — if not in Task 15)
- Modify: `tests/test_factory_strategies.py`

- [ ] **Steps: Verify all 20 factory strategies exist and have tests, commit**

```bash
git commit -m "feat(factory): complete all 20 factory strategy templates"
```

---

### Task 20: Register Baselines (#21-23)

**Files:**
- Modify: `factory/registry.py` — add baseline registration for T3/T7/T9
- Modify: `tests/test_registry.py` — verify 23 total strategies

- [ ] **Step 1: Add baseline registration** — In registry, manually register `SwingRevertStrategy`, `TrendContinuationStrategy`, `SwingTrendStrategy` with their existing config paths

- [ ] **Step 2: Test 23 strategies discoverable, commit**

```bash
git commit -m "feat(factory): register T3/T7/T9 baselines in registry (23 total)"
```

---

## Phase P4b: Walk-Forward Validation

### Task 21: Walk-Forward in Screener

**Files:**
- Modify: `factory/screener.py` — add `_walk_forward_validate()` method
- Modify: `tests/test_screener.py` — add WF tests

- [ ] **Step 1: Write WF tests** — Mock 3 window results, verify IS/OOS ratio calculation, verify FLAG when ratio > 2.0

- [ ] **Step 2: Implement WF** — `_walk_forward_validate()` runs batch_runner 3 times (W1/W2/W3 train+test), computes IS/OOS metrics

- [ ] **Step 3: Run tests, commit**

```bash
git commit -m "feat(factory): add walk-forward validation to screener"
```

---

## Phase P5: Portfolio Builder + Reports

### Task 22: Portfolio Builder

**Files:**
- Create: `factory/portfolio_builder.py`
- Create: `tests/test_portfolio_builder.py`

- [ ] **Step 1: Write tests** — Correlation matrix from mock daily returns, greedy selection respects correlation < 0.3 constraint, mechanism diversity check

- [ ] **Step 2: Implement** — `PortfolioResult` dataclass, `PortfolioBuilder.build()` computes correlations (numpy), greedy selects 3-5 strategies, equal weight, combined metrics

- [ ] **Step 3: Run tests, commit**

```bash
git commit -m "feat(factory): add PortfolioBuilder with correlation-based selection"
```

---

### Task 23: Report Generation

**Files:**
- Create: `factory/report.py`
- Modify: `tests/` — add report test

- [ ] **Step 1: Implement report.py** — `summary_table.csv`, `screening_report.txt`, `equity_comparison.png` (matplotlib), `correlation_matrix.png`, `portfolio_result.csv`, `walk_forward.csv`

- [ ] **Step 2: Test output files generated, commit**

```bash
git commit -m "feat(factory): add batch report generation (CSV/PNG/TXT)"
```

---

## Phase P6: Pipeline + Full Run

### Task 24: Pipeline CLI

**Files:**
- Create: `factory/run_pipeline.py`

- [ ] **Step 1: Implement one-command pipeline**

```bash
# Usage:
"/c/ProgramData/anaconda3/envs/quant_trading/python.exe" -m factory.run_pipeline \
    --symbols SPY,QQQ --start 2020-03-01
```

Runs: batch_runner → screener (with WF) → portfolio_builder → report

- [ ] **Step 2: Run full pipeline on SPY, verify outputs**

- [ ] **Step 3: Commit**

```bash
git commit -m "feat(factory): add run_pipeline.py — one-command full factory pipeline"
```

---

### Task 25: Full 23-Strategy Run + Results

- [ ] **Step 1: Run full pipeline** — 23 strategies × SPY+QQQ × 2020-03~2026-03

```bash
"/c/ProgramData/anaconda3/envs/quant_trading/python.exe" -m factory.run_pipeline \
    --symbols SPY,QQQ --start 2020-03-01
```

- [ ] **Step 2: Review results** — Check `results/factory/summary_table.csv`, `screening_report.txt`

- [ ] **Step 3: Commit results**

```bash
git add results/factory/
git commit -m "results: first full strategy factory screening (23 strategies × SPY+QQQ)"
```
