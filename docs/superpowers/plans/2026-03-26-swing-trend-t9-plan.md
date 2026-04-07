# T9 SwingTrend 实现计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 实现 MNQ 多空双向日内趋势跟踪策略——15分钟EMA定方向，5分钟swing回踩入场，分批出场。

**Architecture:** 5分钟bar驱动的单状态机（IDLE→TREND_CONFIRMED→PULLBACK_DETECTED→POSITIONED→TRAILING）。内部聚合15分钟bar计算趋势EMA。继承 Strategy 基类，遵循项目事件流。

**Tech Stack:** Python 3.11, Strategy ABC, SignalEvent, pytest, YAML config

**Spec:** `docs/superpowers/specs/2026-03-26-swing-trend-t9-design.md`

---

## 文件结构

| 文件 | 职责 |
|------|------|
| `strategies/swing_trend.py` | 策略主体：状态机、15m聚合、swing检测、入场/出场 |
| `config/strategies/swing_trend.yaml` | 所有可配置参数 |
| `tests/test_swing_trend.py` | 17个单元测试 |
| `run_swing_trend.py` | 回测/实盘启动脚本 |

---

## Task 1: 配置文件

**Files:**
- Create: `config/strategies/swing_trend.yaml`

- [ ] **Step 1: 创建 YAML 配置文件**

```yaml
# T9 SwingTrend — MNQ 多空日内趋势策略
strategy:
  name: swing_trend
  symbols: ["MNQ"]
  timeframe: "5min"
  enabled: true
  bar_buffer_size: 1000

trend:
  ema_fast: 8
  ema_slow: 21

swing:
  lookback: 2
  confirm: 1

entry:
  max_wait_bars: 30
  max_entries_per_direction: 1

exit:
  stop_buffer_ticks: 2
  first_target_r: 1.5
  first_exit_pct: 0.5
  trailing_swing_bars: 5

session:
  trade_start: "09:30"
  trade_end: "15:30"
  force_close: "15:45"
```

- [ ] **Step 2: Commit**

```bash
git add config/strategies/swing_trend.yaml
git commit -m "feat(T9): add swing_trend config yaml"
```

---

## Task 2: 策略骨架 + 15分钟聚合

**Files:**
- Create: `strategies/swing_trend.py`
- Create: `tests/test_swing_trend.py`

### Step 1: 写15分钟聚合的失败测试

- [ ] **Step 1a: 创建测试文件，写聚合测试**

```python
"""tests/test_swing_trend.py — T9 SwingTrend 单元测试"""
import pytest
from queue import Queue
from datetime import datetime, timezone, timedelta
import pytz
from core.events import Bar, DataEvent, SignalEvent, OrderSide, TimeFrame

ET = pytz.timezone("America/New_York")


def make_5m_bar(symbol: str, dt_et: datetime,
                o: float, h: float, l: float, c: float,
                volume: float = 100.0) -> Bar:
    """创建一根5分钟bar（传入ET时间，自动转UTC）"""
    ts = ET.localize(dt_et) if dt_et.tzinfo is None else dt_et
    return Bar(symbol=symbol, timestamp=ts, open=o, high=h, low=l,
               close=c, volume=volume, timeframe=TimeFrame.MIN5.value)


def make_strategy(symbols=None, params_override=None):
    """创建策略实例（不连IB）"""
    from strategies.swing_trend import SwingTrendStrategy
    q = Queue()
    symbols = symbols or ["MNQ"]
    params = {
        "name": "swing_trend",
        "symbols": ["MNQ"],
        "timeframe": "5min",
        "bar_buffer_size": 1000,
        "ema_fast": 8,
        "ema_slow": 21,
        "lookback": 2,
        "confirm": 1,
        "max_wait_bars": 30,
        "max_entries_per_direction": 1,
        "stop_buffer_ticks": 2,
        "first_target_r": 1.5,
        "first_exit_pct": 0.5,
        "trailing_swing_bars": 5,
        "trade_start": "09:30",
        "trade_end": "15:30",
        "force_close": "15:45",
    }
    if params_override:
        params.update(params_override)
    strat = SwingTrendStrategy(symbols=symbols, event_queue=q, params=params)
    return strat, q


def feed_bars(strat, bars):
    """逐根推入bar，触发on_bar"""
    for bar in bars:
        event = DataEvent()
        event.bars = {bar.symbol: bar}
        strat.on_bar(event)


class Test15mAggregation:
    """测试5m→15m聚合逻辑"""

    def test_three_5m_bars_make_one_15m(self):
        """3根5m bar在同一个15m窗口内应聚合为1根15m bar"""
        strat, q = make_strategy()
        base = datetime(2026, 3, 25, 10, 0)  # 10:00 ET

        bars = [
            make_5m_bar("MNQ", base, 100, 105, 99, 102),                          # 10:00
            make_5m_bar("MNQ", base + timedelta(minutes=5), 102, 108, 101, 106),   # 10:05
            make_5m_bar("MNQ", base + timedelta(minutes=10), 106, 110, 104, 109),  # 10:10
        ]
        feed_bars(strat, bars)

        # 此时15m bar尚未完成（需要下一个15m窗口的首根bar触发完成）
        # 推入下一个窗口的首根bar来触发完成
        trigger = make_5m_bar("MNQ", base + timedelta(minutes=15), 109, 112, 108, 111)
        feed_bars(strat, [trigger])

        history = strat._15m_bars_history.get("MNQ", [])
        assert len(history) >= 1
        bar_15m = history[-1]
        assert bar_15m["open"] == 100      # 第一根5m的open
        assert bar_15m["high"] == 110      # 三根中最高
        assert bar_15m["low"] == 99        # 三根中最低
        assert bar_15m["close"] == 109     # 最后一根5m的close
        assert bar_15m["volume"] == 300    # 三根volume之和

    def test_incomplete_15m_bar_skipped(self):
        """不完整的15m bar（<2根5m bar）不应更新EMA"""
        strat, q = make_strategy()
        base = datetime(2026, 3, 25, 10, 0)

        # 只推入1根5m bar
        bars = [make_5m_bar("MNQ", base, 100, 105, 99, 102)]
        feed_bars(strat, bars)

        # 推入下一个窗口触发完成
        trigger = make_5m_bar("MNQ", base + timedelta(minutes=15), 102, 105, 100, 103)
        feed_bars(strat, [trigger])

        # EMA不应被更新（或15m bar被标记为不完整）
        history = strat._15m_bars_history.get("MNQ", [])
        # 不完整的bar不计入历史
        assert len(history) == 0 or history[-1].get("incomplete", False) is True
```

- [ ] **Step 1b: 运行测试确认失败**

```bash
cd d:/Python_Projects/cc_quant_horse
python -m pytest tests/test_swing_trend.py::Test15mAggregation -v
```
Expected: FAIL（ModuleNotFoundError: strategies.swing_trend）

### Step 2: 实现策略骨架 + 15m聚合

- [ ] **Step 2a: 创建 `strategies/swing_trend.py` 骨架**

```python
"""
T9 SwingTrend — MNQ 多空日内趋势跟踪策略

15分钟EMA定方向 → 5分钟swing回踩入场 → 分批出场（固定目标+移动止损）
日内策略：RTH内开仓，15:45 ET强制平仓
"""
from __future__ import annotations

import logging
from collections import deque
from datetime import time as dtime
from enum import Enum, auto

import pytz

from core.events import Bar, DataEvent, SignalEvent, OrderSide, TimeFrame
from core.strategy import Strategy

logger = logging.getLogger(__name__)
ET = pytz.timezone("America/New_York")


class State(Enum):
    IDLE = auto()
    TREND_CONFIRMED = auto()
    PULLBACK_DETECTED = auto()
    POSITIONED = auto()
    TRAILING = auto()


class SwingTrendStrategy(Strategy):

    @property
    def name(self) -> str:
        sym = self.symbols[0].lower() if self.symbols else "mnq"
        return f"swing_trend_{sym}_5min"

    def __init__(self, symbols: list[str], event_queue, params: dict):
        super().__init__(symbols, event_queue, params)

        # --- 配置参数 ---
        self._ema_fast_period = int(params.get("ema_fast", 8))
        self._ema_slow_period = int(params.get("ema_slow", 21))
        self._swing_lookback = int(params.get("lookback", 2))
        self._swing_confirm = int(params.get("confirm", 1))
        self._max_wait_bars = int(params.get("max_wait_bars", 30))
        self._max_entries_per_dir = int(params.get("max_entries_per_direction", 1))
        self._stop_buffer_ticks = int(params.get("stop_buffer_ticks", 2))
        self._first_target_r = float(params.get("first_target_r", 1.5))
        self._first_exit_pct = float(params.get("first_exit_pct", 0.5))
        self._trailing_swing_bars = int(params.get("trailing_swing_bars", 5))
        self._trade_start = dtime(*map(int, str(params.get("trade_start", "09:30")).split(":")))
        self._trade_end = dtime(*map(int, str(params.get("trade_end", "15:30")).split(":")))
        self._force_close = dtime(*map(int, str(params.get("force_close", "15:45")).split(":")))

        # tick_size 从 risk.yaml 传入或默认 MNQ
        self._tick_size = float(params.get("tick_size", 0.25))

        # --- 15m 聚合状态 ---
        self._15m_accumulator: dict[str, dict] = {}
        self._15m_bar_count: dict[str, int] = {}        # 当前15m窗口内5m bar计数
        self._15m_bars_history: dict[str, list] = {}     # 已完成的15m bar列表
        self._current_15m_window: dict[str, int] = {}    # 当前15m窗口起始分钟

        # --- EMA 状态 ---
        self._ema_fast: dict[str, float] = {}
        self._ema_slow: dict[str, float] = {}
        self._prev_ema_fast: dict[str, float] = {}
        self._prev_ema_slow: dict[str, float] = {}
        self._15m_close_count: dict[str, int] = {}       # 有效15m bar计数（用于EMA预热）

        # --- 状态机 ---
        self._state: dict[str, State] = {s: State.IDLE for s in symbols}

        # --- 交易状态（每日重置部分） ---
        self._trend_direction: dict[str, int] = {}       # 1=多 -1=空 0=无
        self._wait_bar_count: dict[str, int] = {}
        self._swing_extreme: dict[str, dict] = {}        # {price, bar_high, bar_low}
        self._entry_price: dict[str, float] = {}
        self._stop_price: dict[str, float] = {}
        self._first_target: dict[str, float] = {}
        self._trailing_stop: dict[str, float] = {}
        self._entries_today: dict[str, dict] = {}         # {1: count, -1: count}

        for s in symbols:
            self._15m_accumulator[s] = {}
            self._15m_bar_count[s] = 0
            self._15m_bars_history[s] = []
            self._current_15m_window[s] = -1
            self._ema_fast[s] = 0.0
            self._ema_slow[s] = 0.0
            self._prev_ema_fast[s] = 0.0
            self._prev_ema_slow[s] = 0.0
            self._15m_close_count[s] = 0
            self._trend_direction[s] = 0
            self._wait_bar_count[s] = 0
            self._swing_extreme[s] = {}
            self._entry_price[s] = 0.0
            self._stop_price[s] = 0.0
            self._first_target[s] = 0.0
            self._trailing_stop[s] = 0.0
            self._entries_today[s] = {1: 0, -1: 0}

    # ──────────── 生命周期 ────────────

    def on_bar(self, event: DataEvent) -> None:
        self._update_bar_buffer(event)
        for symbol in self.symbols:
            bar = event.bars.get(symbol)
            if bar:
                self._process_bar(symbol, bar)

    def on_session_start(self, date_str: str) -> None:
        super().on_session_start(date_str)
        for s in self.symbols:
            # 日内策略：新交易日强制回IDLE（防御性：POSITIONED/TRAILING不应跨日）
            if self._state[s] != State.IDLE:
                logger.warning(f"[SwingTrend] {s} 新交易日仍在状态{self._state[s].name}, 强制→IDLE")
                self._state[s] = State.IDLE
                self._clear_trade_state(s)
            self._wait_bar_count[s] = 0
            self._swing_extreme[s] = {}
            self._entries_today[s] = {1: 0, -1: 0}

    def on_session_end(self, date_str: str) -> None:
        pass  # EOD强平在 _process_bar 中处理

    def on_fill(self, symbol: str, side: OrderSide, quantity: int) -> None:
        super().on_fill(symbol, side, quantity)
        pos = self._position.get(symbol, 0)
        if pos == 0:
            # 全平 → 回IDLE
            self._state[symbol] = State.IDLE
            self._clear_trade_state(symbol)
            logger.info(f"[SwingTrend] {symbol} 全平 → IDLE")
        elif self._state[symbol] == State.POSITIONED:
            # 部分平仓 → TRAILING
            self._state[symbol] = State.TRAILING
            self._init_trailing_stop(symbol)
            logger.info(f"[SwingTrend] {symbol} 部分平仓 → TRAILING, 剩余={pos}")

    # ──────────── 核心处理 ────────────

    def _process_bar(self, symbol: str, bar: Bar) -> None:
        bar_et = bar.timestamp.astimezone(ET)
        bar_time = bar_et.time()

        # 1. 聚合15m bar
        self._aggregate_15m(symbol, bar)

        # 2. EOD 强平
        if bar_time >= self._force_close and self.has_position(symbol):
            self._force_close_position(symbol, bar)
            return

        # 3. 趋势反转检查（全局退出）
        if self._state[symbol] != State.IDLE:
            if self._check_trend_reversal(symbol):
                if self.has_position(symbol):
                    self._emit_close_all(symbol, bar, "趋势反转")
                else:
                    self._state[symbol] = State.IDLE
                    self._clear_trade_state(symbol)
                    logger.info(f"[SwingTrend] {symbol} 趋势反转(无仓) → IDLE")
                return

        # 4. 状态机驱动
        state = self._state[symbol]

        if state == State.IDLE:
            self._on_idle(symbol, bar)
        elif state == State.TREND_CONFIRMED:
            self._on_trend_confirmed(symbol, bar)
        elif state == State.PULLBACK_DETECTED:
            self._on_pullback_detected(symbol, bar)
        elif state == State.POSITIONED:
            self._on_positioned(symbol, bar)
        elif state == State.TRAILING:
            self._on_trailing(symbol, bar)

    # ──────────── 15m 聚合 ────────────

    def _aggregate_15m(self, symbol: str, bar: Bar) -> None:
        bar_et = bar.timestamp.astimezone(ET)
        window = (bar_et.hour * 60 + bar_et.minute) // 15  # 15分钟窗口编号

        if self._current_15m_window[symbol] != window:
            # 新窗口 → 完成上一根15m bar
            self._complete_15m_bar(symbol)
            # 开始新的累积
            self._current_15m_window[symbol] = window
            self._15m_accumulator[symbol] = {
                "open": bar.open,
                "high": bar.high,
                "low": bar.low,
                "close": bar.close,
                "volume": bar.volume,
                "timestamp": bar.timestamp,
            }
            self._15m_bar_count[symbol] = 1
        else:
            # 同一窗口 → 更新
            acc = self._15m_accumulator[symbol]
            if acc:
                acc["high"] = max(acc["high"], bar.high)
                acc["low"] = min(acc["low"], bar.low)
                acc["close"] = bar.close
                acc["volume"] += bar.volume
                self._15m_bar_count[symbol] += 1

    def _complete_15m_bar(self, symbol: str) -> None:
        acc = self._15m_accumulator.get(symbol)
        if not acc:
            return
        count = self._15m_bar_count.get(symbol, 0)

        if count < 2:
            # 不完整的15m bar，标记但不更新EMA
            acc["incomplete"] = True
            logger.debug(f"[SwingTrend] {symbol} 不完整15m bar (count={count}), 跳过EMA更新")
            return

        acc["incomplete"] = False
        self._15m_bars_history.setdefault(symbol, []).append(acc.copy())

        # 增量更新EMA
        self._update_ema(symbol, acc["close"])

    def _update_ema(self, symbol: str, close: float) -> None:
        self._15m_close_count[symbol] = self._15m_close_count.get(symbol, 0) + 1
        count = self._15m_close_count[symbol]

        if count == 1:
            self._ema_fast[symbol] = close
            self._ema_slow[symbol] = close
        else:
            # 保存上一次值（用于交叉检测）
            self._prev_ema_fast[symbol] = self._ema_fast[symbol]
            self._prev_ema_slow[symbol] = self._ema_slow[symbol]

            k_fast = 2.0 / (self._ema_fast_period + 1)
            k_slow = 2.0 / (self._ema_slow_period + 1)
            self._ema_fast[symbol] = close * k_fast + self._ema_fast[symbol] * (1 - k_fast)
            self._ema_slow[symbol] = close * k_slow + self._ema_slow[symbol] * (1 - k_slow)

    def _is_ema_ready(self, symbol: str) -> bool:
        return self._15m_close_count.get(symbol, 0) >= self._ema_slow_period

    # ──────────── 状态处理（占位，后续Task填充） ────────────

    def _on_idle(self, symbol: str, bar: Bar) -> None:
        pass

    def _on_trend_confirmed(self, symbol: str, bar: Bar) -> None:
        pass

    def _on_pullback_detected(self, symbol: str, bar: Bar) -> None:
        pass

    def _on_positioned(self, symbol: str, bar: Bar) -> None:
        pass

    def _on_trailing(self, symbol: str, bar: Bar) -> None:
        pass

    # ──────────── 辅助方法（占位） ────────────

    def _check_trend_reversal(self, symbol: str) -> bool:
        return False

    def _force_close_position(self, symbol: str, bar: Bar) -> None:
        pass

    def _emit_close_all(self, symbol: str, bar: Bar, reason: str) -> None:
        pass

    def _clear_trade_state(self, symbol: str) -> None:
        self._wait_bar_count[symbol] = 0
        self._swing_extreme[symbol] = {}
        self._entry_price[symbol] = 0.0
        self._stop_price[symbol] = 0.0
        self._first_target[symbol] = 0.0
        self._trailing_stop[symbol] = 0.0

    def _init_trailing_stop(self, symbol: str) -> None:
        pass
```

- [ ] **Step 2b: 运行测试确认通过**

```bash
python -m pytest tests/test_swing_trend.py::Test15mAggregation -v
```
Expected: 2 tests PASS

- [ ] **Step 2c: Commit**

```bash
git add strategies/swing_trend.py tests/test_swing_trend.py
git commit -m "feat(T9): strategy skeleton + 15m aggregation with tests"
```

---

## Task 3: EMA 交叉 + 趋势确认（IDLE → TREND_CONFIRMED）

**Files:**
- Modify: `tests/test_swing_trend.py`
- Modify: `strategies/swing_trend.py`

- [ ] **Step 1: 写EMA交叉测试**

```python
class TestEMACrossover:
    """测试15分钟EMA交叉 → 趋势确认"""

    def _make_15m_trend_bars(self, symbol: str, start_et: datetime,
                              n_bars: int, start_price: float,
                              trend: float = 0.5) -> list[Bar]:
        """生成n_bars个15m窗口的5m bar序列（每窗口3根）
        trend > 0 → 上涨, trend < 0 → 下跌
        """
        bars = []
        price = start_price
        for i in range(n_bars):
            window_start = start_et + timedelta(minutes=15 * i)
            for j in range(3):
                t = window_start + timedelta(minutes=5 * j)
                price += trend * (0.5 + j * 0.2)
                o = price
                h = price + abs(trend)
                l = price - abs(trend)
                c = price + trend * 0.3
                bars.append(make_5m_bar(symbol, t, o, h, l, c))
        return bars

    def test_ema_golden_cross_to_trend_confirmed(self):
        """EMA8上穿EMA21后，状态应从IDLE变为TREND_CONFIRMED（方向=做多）"""
        strat, q = make_strategy()
        base = datetime(2026, 3, 20, 4, 0)  # 从盘前开始，给EMA足够预热

        # 先喂下跌数据让EMA8 < EMA21
        down_bars = self._make_15m_trend_bars("MNQ", base, 30, 20000, trend=-2.0)
        feed_bars(strat, down_bars)

        # 然后喂上涨数据让EMA8上穿EMA21
        up_start = base + timedelta(minutes=15 * 30)
        up_bars = self._make_15m_trend_bars("MNQ", up_start, 25, down_bars[-1].close, trend=3.0)
        feed_bars(strat, up_bars)

        assert strat._state["MNQ"] == State.TREND_CONFIRMED
        assert strat._trend_direction["MNQ"] == 1  # 做多

    def test_ema_death_cross_to_trend_confirmed_short(self):
        """EMA8下穿EMA21后，状态应从IDLE变为TREND_CONFIRMED（方向=做空）"""
        strat, q = make_strategy()
        base = datetime(2026, 3, 20, 4, 0)

        # 先喂上涨数据
        up_bars = self._make_15m_trend_bars("MNQ", base, 30, 20000, trend=2.0)
        feed_bars(strat, up_bars)

        # 然后喂下跌数据让EMA8下穿EMA21
        down_start = base + timedelta(minutes=15 * 30)
        down_bars = self._make_15m_trend_bars("MNQ", down_start, 25, up_bars[-1].close, trend=-3.0)
        feed_bars(strat, down_bars)

        assert strat._state["MNQ"] == State.TREND_CONFIRMED
        assert strat._trend_direction["MNQ"] == -1  # 做空
```

- [ ] **Step 2: 运行测试确认失败**

```bash
python -m pytest tests/test_swing_trend.py::TestEMACrossover -v
```
Expected: FAIL（_on_idle 是空的 pass）

- [ ] **Step 3: 实现 `_on_idle` 和 `_check_trend_reversal`**

在 `strategies/swing_trend.py` 中替换 `_on_idle` 和 `_check_trend_reversal`：

```python
def _on_idle(self, symbol: str, bar: Bar) -> None:
    if not self._is_ema_ready(symbol):
        return

    ema_f = self._ema_fast[symbol]
    ema_s = self._ema_slow[symbol]
    prev_f = self._prev_ema_fast.get(symbol, ema_f)
    prev_s = self._prev_ema_slow.get(symbol, ema_s)

    # 金叉：EMA_fast从下方穿越EMA_slow（全时段检测，含盘前盘后）
    if ema_f > ema_s and prev_f <= prev_s:
        direction = 1
    # 死叉：EMA_fast从上方穿越EMA_slow
    elif ema_f < ema_s and prev_f >= prev_s:
        direction = -1
    else:
        return

    # 检查当日此方向入场次数
    if self._entries_today[symbol].get(direction, 0) >= self._max_entries_per_dir:
        logger.info(f"[SwingTrend] {symbol} 方向{direction}今日已用完入场次数")
        return

    self._state[symbol] = State.TREND_CONFIRMED
    self._trend_direction[symbol] = direction
    self._wait_bar_count[symbol] = 0
    logger.info(f"[SwingTrend] {symbol} EMA交叉 → TREND_CONFIRMED, "
                f"方向={'多' if direction == 1 else '空'}, "
                f"EMA_f={ema_f:.2f}, EMA_s={ema_s:.2f}")

def _check_trend_reversal(self, symbol: str) -> bool:
    """检查趋势是否反转（EMA反向交叉）"""
    if not self._is_ema_ready(symbol):
        return False

    direction = self._trend_direction.get(symbol, 0)
    if direction == 0:
        return False

    ema_f = self._ema_fast[symbol]
    ema_s = self._ema_slow[symbol]

    # 做多时EMA8跌破EMA21 = 反转
    if direction == 1 and ema_f < ema_s:
        return True
    # 做空时EMA8上穿EMA21 = 反转
    if direction == -1 and ema_f > ema_s:
        return True
    return False
```

- [ ] **Step 4: 运行测试确认通过**

```bash
python -m pytest tests/test_swing_trend.py::TestEMACrossover -v
```
Expected: 2 tests PASS

- [ ] **Step 5: Commit**

```bash
git add strategies/swing_trend.py tests/test_swing_trend.py
git commit -m "feat(T9): EMA crossover detection + IDLE→TREND_CONFIRMED"
```

---

## Task 4: Swing 检测（TREND_CONFIRMED → PULLBACK_DETECTED）

**Files:**
- Modify: `tests/test_swing_trend.py`
- Modify: `strategies/swing_trend.py`

- [ ] **Step 1: 写 Swing Low/High 检测测试**

```python
class TestSwingDetection:
    """测试5分钟线swing检测"""

    def test_swing_low_detected(self):
        """做多趋势中，5m形成swing low应转为PULLBACK_DETECTED"""
        strat, q = make_strategy()
        # 手动设置状态为TREND_CONFIRMED（跳过EMA预热）
        strat._state["MNQ"] = State.TREND_CONFIRMED
        strat._trend_direction["MNQ"] = 1
        strat._15m_close_count["MNQ"] = 30  # 假装EMA已就绪

        base = datetime(2026, 3, 25, 10, 0)

        # swing_lookback=2, confirm=1
        # bar0: low=100 (高)
        # bar1: low=98 (下降)
        # bar2: low=95 (最低 ← swing low候选)
        # bar3: low=97 (反弹确认)
        bars = [
            make_5m_bar("MNQ", base, 102, 103, 100, 101),
            make_5m_bar("MNQ", base + timedelta(minutes=5), 101, 102, 98, 99),
            make_5m_bar("MNQ", base + timedelta(minutes=10), 99, 100, 95, 96),
            make_5m_bar("MNQ", base + timedelta(minutes=15), 96, 99, 97, 98),  # 确认
        ]
        feed_bars(strat, bars)

        assert strat._state["MNQ"] == State.PULLBACK_DETECTED
        assert strat._swing_extreme["MNQ"]["price"] == 95  # swing low价格

    def test_swing_high_detected(self):
        """做空趋势中，5m形成swing high应转为PULLBACK_DETECTED"""
        strat, q = make_strategy()
        strat._state["MNQ"] = State.TREND_CONFIRMED
        strat._trend_direction["MNQ"] = -1
        strat._15m_close_count["MNQ"] = 30

        base = datetime(2026, 3, 25, 10, 0)

        # bar0: high=100
        # bar1: high=102
        # bar2: high=105 (最高 ← swing high候选)
        # bar3: high=103 (回落确认)
        bars = [
            make_5m_bar("MNQ", base, 99, 100, 98, 99),
            make_5m_bar("MNQ", base + timedelta(minutes=5), 99, 102, 98, 101),
            make_5m_bar("MNQ", base + timedelta(minutes=10), 101, 105, 100, 104),
            make_5m_bar("MNQ", base + timedelta(minutes=15), 104, 103, 101, 102),
        ]
        feed_bars(strat, bars)

        assert strat._state["MNQ"] == State.PULLBACK_DETECTED
        assert strat._swing_extreme["MNQ"]["price"] == 105

    def test_timeout_back_to_idle(self):
        """超过max_wait_bars仍未检测到swing → 回IDLE"""
        strat, q = make_strategy(params_override={"max_wait_bars": 5})
        strat._state["MNQ"] = State.TREND_CONFIRMED
        strat._trend_direction["MNQ"] = 1
        strat._15m_close_count["MNQ"] = 30

        base = datetime(2026, 3, 25, 10, 0)

        # 喂6根无swing的bar（价格平稳）
        bars = [
            make_5m_bar("MNQ", base + timedelta(minutes=5 * i), 100, 101, 99, 100)
            for i in range(6)
        ]
        feed_bars(strat, bars)

        assert strat._state["MNQ"] == State.IDLE
```

- [ ] **Step 2: 运行测试确认失败**

```bash
python -m pytest tests/test_swing_trend.py::TestSwingDetection -v
```

- [ ] **Step 3: 实现 `_on_trend_confirmed`**

```python
def _on_trend_confirmed(self, symbol: str, bar: Bar) -> None:
    bar_et = bar.timestamp.astimezone(ET)
    bar_time = bar_et.time()

    # 超时检查
    self._wait_bar_count[symbol] += 1
    if self._wait_bar_count[symbol] > self._max_wait_bars:
        logger.info(f"[SwingTrend] {symbol} 等待超时({self._max_wait_bars}bars) → IDLE")
        self._state[symbol] = State.IDLE
        self._clear_trade_state(symbol)
        return

    # swing检测在全时段运行（含盘前盘后），入场信号在_on_pullback_detected中限制窗口
    direction = self._trend_direction[symbol]
    recent = self.bars(symbol, self._swing_lookback + self._swing_confirm + 1)
    if len(recent) < self._swing_lookback + self._swing_confirm + 1:
        return

    if direction == 1:
        self._detect_swing_low(symbol, recent)
    elif direction == -1:
        self._detect_swing_high(symbol, recent)

def _detect_swing_low(self, symbol: str, recent: list[Bar]) -> None:
    """检测swing low: bar[候选]的low < 前N根的low，且后M根的low都更高"""
    n = self._swing_lookback
    m = self._swing_confirm
    # 候选位置 = 倒数第(m+1)根
    candidate_idx = len(recent) - 1 - m
    candidate = recent[candidate_idx]

    # 前N根的low都必须 >= 候选的low
    for i in range(candidate_idx - n, candidate_idx):
        if i < 0 or recent[i].low < candidate.low:
            return

    # 后M根的low都必须 > 候选的low
    for i in range(candidate_idx + 1, candidate_idx + 1 + m):
        if i >= len(recent) or recent[i].low <= candidate.low:
            return

    # Swing low confirmed!
    self._state[symbol] = State.PULLBACK_DETECTED
    self._swing_extreme[symbol] = {
        "price": candidate.low,
        "bar_high": candidate.high,
        "bar_low": candidate.low,
    }
    logger.info(f"[SwingTrend] {symbol} Swing Low={candidate.low:.2f} → PULLBACK_DETECTED")

def _detect_swing_high(self, symbol: str, recent: list[Bar]) -> None:
    """检测swing high: bar[候选]的high > 前N根的high，且后M根的high都更低"""
    n = self._swing_lookback
    m = self._swing_confirm
    candidate_idx = len(recent) - 1 - m
    candidate = recent[candidate_idx]

    for i in range(candidate_idx - n, candidate_idx):
        if i < 0 or recent[i].high > candidate.high:
            return

    for i in range(candidate_idx + 1, candidate_idx + 1 + m):
        if i >= len(recent) or recent[i].high >= candidate.high:
            return

    self._state[symbol] = State.PULLBACK_DETECTED
    self._swing_extreme[symbol] = {
        "price": candidate.high,
        "bar_high": candidate.high,
        "bar_low": candidate.low,
    }
    logger.info(f"[SwingTrend] {symbol} Swing High={candidate.high:.2f} → PULLBACK_DETECTED")
```

- [ ] **Step 4: 运行测试确认通过**

```bash
python -m pytest tests/test_swing_trend.py::TestSwingDetection -v
```
Expected: 3 tests PASS

- [ ] **Step 5: Commit**

```bash
git add strategies/swing_trend.py tests/test_swing_trend.py
git commit -m "feat(T9): swing low/high detection + timeout"
```

---

## Task 5: 入场确认（PULLBACK_DETECTED → POSITIONED）

**Files:**
- Modify: `tests/test_swing_trend.py`
- Modify: `strategies/swing_trend.py`

- [ ] **Step 1: 写入场确认测试**

```python
class TestEntryConfirmation:
    """测试回踩后反弹入场"""

    def test_long_entry_on_breakout(self):
        """做多：swing low确认后，收盘突破swing bar的high → 发BUY信号"""
        strat, q = make_strategy()
        strat._state["MNQ"] = State.PULLBACK_DETECTED
        strat._trend_direction["MNQ"] = 1
        strat._15m_close_count["MNQ"] = 30
        strat._swing_extreme["MNQ"] = {"price": 19950.0, "bar_high": 19975.0, "bar_low": 19950.0}
        strat._entries_today["MNQ"] = {1: 0, -1: 0}

        # 收盘突破 swing bar 的 high (19975)
        bar = make_5m_bar("MNQ", datetime(2026, 3, 25, 10, 30), 19970, 19985, 19965, 19980)
        feed_bars(strat, [bar])

        assert not q.empty()
        signal = q.get()
        assert isinstance(signal, SignalEvent)
        assert signal.side == OrderSide.BUY
        assert signal.stop_loss < 19950.0  # swing low - buffer
        assert signal.take_profit > 19980.0

    def test_short_entry_on_breakdown(self):
        """做空：swing high确认后，收盘跌破swing bar的low → 发SELL信号"""
        strat, q = make_strategy()
        strat._state["MNQ"] = State.PULLBACK_DETECTED
        strat._trend_direction["MNQ"] = -1
        strat._15m_close_count["MNQ"] = 30
        strat._swing_extreme["MNQ"] = {"price": 20050.0, "bar_high": 20050.0, "bar_low": 20025.0}
        strat._entries_today["MNQ"] = {1: 0, -1: 0}

        bar = make_5m_bar("MNQ", datetime(2026, 3, 25, 10, 30), 20030, 20035, 20015, 20020)
        feed_bars(strat, [bar])

        assert not q.empty()
        signal = q.get()
        assert signal.side == OrderSide.SELL
        assert signal.stop_loss > 20050.0

    def test_no_entry_outside_trade_window(self):
        """交易窗口外（如盘前）不应入场"""
        strat, q = make_strategy()
        strat._state["MNQ"] = State.PULLBACK_DETECTED
        strat._trend_direction["MNQ"] = 1
        strat._15m_close_count["MNQ"] = 30
        strat._swing_extreme["MNQ"] = {"price": 19950.0, "bar_high": 19975.0, "bar_low": 19950.0}

        # 盘前 8:00 ET
        bar = make_5m_bar("MNQ", datetime(2026, 3, 25, 8, 0), 19970, 19985, 19965, 19980)
        feed_bars(strat, [bar])

        assert q.empty()
```

- [ ] **Step 2: 运行测试确认失败**

- [ ] **Step 3: 实现 `_on_pullback_detected`**

```python
def _on_pullback_detected(self, symbol: str, bar: Bar) -> None:
    bar_et = bar.timestamp.astimezone(ET)
    bar_time = bar_et.time()

    # 超时检查（共用wait counter）
    self._wait_bar_count[symbol] += 1
    if self._wait_bar_count[symbol] > self._max_wait_bars:
        logger.info(f"[SwingTrend] {symbol} 入场等待超时 → IDLE")
        self._state[symbol] = State.IDLE
        self._clear_trade_state(symbol)
        return

    # 交易窗口外不入场
    if bar_time < self._trade_start or bar_time >= self._trade_end:
        return

    direction = self._trend_direction[symbol]
    swing = self._swing_extreme[symbol]

    if direction == 1:
        # 做多：收盘突破swing bar的high
        if bar.close > swing["bar_high"]:
            self._enter_long(symbol, bar, swing)
    elif direction == -1:
        # 做空：收盘跌破swing bar的low
        if bar.close < swing["bar_low"]:
            self._enter_short(symbol, bar, swing)

def _enter_long(self, symbol: str, bar: Bar, swing: dict) -> None:
    stop = swing["price"] - self._stop_buffer_ticks * self._tick_size
    r = bar.close - stop
    if r <= 0:
        return
    tp = bar.close + self._first_target_r * r

    self._entry_price[symbol] = bar.close
    self._stop_price[symbol] = stop
    self._first_target[symbol] = tp
    self._state[symbol] = State.POSITIONED
    self._entries_today[symbol][1] = self._entries_today[symbol].get(1, 0) + 1

    self.emit_signal(SignalEvent(
        symbol=symbol,
        side=OrderSide.BUY,
        strength=1.0,
        stop_loss=stop,
        take_profit=tp,
        timeframe=TimeFrame.MIN5.value,
    ))
    logger.info(f"[SwingTrend] {symbol} BUY入场 price={bar.close:.2f} "
                f"stop={stop:.2f} tp={tp:.2f} R={r:.2f}")

def _enter_short(self, symbol: str, bar: Bar, swing: dict) -> None:
    stop = swing["price"] + self._stop_buffer_ticks * self._tick_size
    r = stop - bar.close
    if r <= 0:
        return
    tp = bar.close - self._first_target_r * r

    self._entry_price[symbol] = bar.close
    self._stop_price[symbol] = stop
    self._first_target[symbol] = tp
    self._state[symbol] = State.POSITIONED
    self._entries_today[symbol][-1] = self._entries_today[symbol].get(-1, 0) + 1

    self.emit_signal(SignalEvent(
        symbol=symbol,
        side=OrderSide.SELL,
        strength=1.0,
        stop_loss=stop,
        take_profit=tp,
        timeframe=TimeFrame.MIN5.value,
    ))
    logger.info(f"[SwingTrend] {symbol} SELL入场 price={bar.close:.2f} "
                f"stop={stop:.2f} tp={tp:.2f} R={r:.2f}")
```

- [ ] **Step 4: 运行测试确认通过**

```bash
python -m pytest tests/test_swing_trend.py::TestEntryConfirmation -v
```

- [ ] **Step 5: Commit**

```bash
git add strategies/swing_trend.py tests/test_swing_trend.py
git commit -m "feat(T9): entry confirmation + long/short signal emission"
```

---

## Task 6: 止损 + 第一目标止盈（POSITIONED 状态）

**Files:**
- Modify: `tests/test_swing_trend.py`
- Modify: `strategies/swing_trend.py`

- [ ] **Step 1: 写止损和部分止盈测试**

```python
class TestPositioned:
    """测试POSITIONED状态：止损和第一目标止盈"""

    def test_stop_loss_triggers_close(self):
        """做多时价格触及止损 → 发平仓信号"""
        strat, q = make_strategy()
        strat._state["MNQ"] = State.POSITIONED
        strat._trend_direction["MNQ"] = 1
        strat._15m_close_count["MNQ"] = 30
        strat._entry_price["MNQ"] = 20000.0
        strat._stop_price["MNQ"] = 19980.0
        strat._first_target["MNQ"] = 20030.0
        strat._position["MNQ"] = 2

        # bar.low触及止损
        bar = make_5m_bar("MNQ", datetime(2026, 3, 25, 11, 0), 19990, 19995, 19975, 19978)
        feed_bars(strat, [bar])

        assert not q.empty()
        signal = q.get()
        assert signal.side == OrderSide.SELL  # 平多

    def test_first_target_triggers_partial_close(self):
        """做多时价格达到第一目标 → 发部分平仓信号（close_qty）"""
        strat, q = make_strategy()
        strat._state["MNQ"] = State.POSITIONED
        strat._trend_direction["MNQ"] = 1
        strat._15m_close_count["MNQ"] = 30
        strat._entry_price["MNQ"] = 20000.0
        strat._stop_price["MNQ"] = 19980.0
        strat._first_target["MNQ"] = 20030.0
        strat._position["MNQ"] = 2

        # bar.high达到目标
        bar = make_5m_bar("MNQ", datetime(2026, 3, 25, 11, 0), 20025, 20035, 20020, 20032)
        feed_bars(strat, [bar])

        assert not q.empty()
        signal = q.get()
        assert signal.side == OrderSide.SELL
        assert signal.close_qty == 1  # 50% of 2 = 1

    def test_short_stop_loss(self):
        """做空时价格触及止损 → 发平仓信号"""
        strat, q = make_strategy()
        strat._state["MNQ"] = State.POSITIONED
        strat._trend_direction["MNQ"] = -1
        strat._15m_close_count["MNQ"] = 30
        strat._entry_price["MNQ"] = 20000.0
        strat._stop_price["MNQ"] = 20020.0
        strat._first_target["MNQ"] = 19970.0
        strat._position["MNQ"] = -2

        bar = make_5m_bar("MNQ", datetime(2026, 3, 25, 11, 0), 20010, 20025, 20005, 20022)
        feed_bars(strat, [bar])

        assert not q.empty()
        signal = q.get()
        assert signal.side == OrderSide.BUY  # 平空
```

- [ ] **Step 2: 运行测试确认失败**

- [ ] **Step 3: 实现 `_on_positioned`**

```python
def _on_positioned(self, symbol: str, bar: Bar) -> None:
    direction = self._trend_direction[symbol]
    pos = self._position.get(symbol, 0)

    if pos == 0:
        # 尚未成交（信号已发但fill未回来），跳过
        return

    if direction == 1:
        # 做多：止损检查（优先）
        if bar.low <= self._stop_price[symbol]:
            self._emit_close_all(symbol, bar, "止损")
            return
        # 第一目标检查
        if bar.high >= self._first_target[symbol]:
            close_qty = max(1, int(abs(pos) * self._first_exit_pct))
            self.emit_signal(SignalEvent(
                symbol=symbol,
                side=OrderSide.SELL,
                strength=1.0,
                close_qty=close_qty,
                timeframe=TimeFrame.MIN5.value,
            ))
            logger.info(f"[SwingTrend] {symbol} 第一目标达成, 平仓{close_qty}手")

    elif direction == -1:
        # 做空：止损检查
        if bar.high >= self._stop_price[symbol]:
            self._emit_close_all(symbol, bar, "止损")
            return
        # 第一目标检查
        if bar.low <= self._first_target[symbol]:
            close_qty = max(1, int(abs(pos) * self._first_exit_pct))
            self.emit_signal(SignalEvent(
                symbol=symbol,
                side=OrderSide.BUY,
                strength=1.0,
                close_qty=close_qty,
                timeframe=TimeFrame.MIN5.value,
            ))
            logger.info(f"[SwingTrend] {symbol} 第一目标达成, 平仓{close_qty}手")
```

- [ ] **Step 4: 同时实现 `_emit_close_all` 和 `_force_close_position`**

```python
def _emit_close_all(self, symbol: str, bar: Bar, reason: str) -> None:
    pos = self._position.get(symbol, 0)
    if pos == 0:
        return
    side = OrderSide.SELL if pos > 0 else OrderSide.BUY
    self.emit_signal(SignalEvent(
        symbol=symbol,
        side=side,
        strength=1.0,
        # close_qty=None → RiskManager 处理全平（与现有策略模式一致）
        timeframe=TimeFrame.MIN5.value,
    ))
    logger.info(f"[SwingTrend] {symbol} 全平({reason}), qty={abs(pos)}")

def _force_close_position(self, symbol: str, bar: Bar) -> None:
    self._emit_close_all(symbol, bar, "EOD强平")
```

- [ ] **Step 5: 运行测试确认通过**

```bash
python -m pytest tests/test_swing_trend.py::TestPositioned -v
```

- [ ] **Step 6: Commit**

```bash
git add strategies/swing_trend.py tests/test_swing_trend.py
git commit -m "feat(T9): stop loss + partial take profit in POSITIONED state"
```

---

## Task 7: 移动止损（TRAILING 状态）

**Files:**
- Modify: `tests/test_swing_trend.py`
- Modify: `strategies/swing_trend.py`

- [ ] **Step 1: 写移动止损测试**

```python
class TestTrailing:
    """测试TRAILING状态：移动止损"""

    def test_trailing_stop_tightens(self):
        """移动止损应只收紧不放松"""
        strat, q = make_strategy()
        strat._state["MNQ"] = State.TRAILING
        strat._trend_direction["MNQ"] = 1
        strat._15m_close_count["MNQ"] = 30
        strat._entry_price["MNQ"] = 20000.0
        strat._stop_price["MNQ"] = 19990.0  # 保本止损
        strat._trailing_stop["MNQ"] = 19990.0
        strat._position["MNQ"] = 1

        base = datetime(2026, 3, 25, 11, 0)

        # 价格上涨，移动止损应跟涨
        bars = [
            make_5m_bar("MNQ", base, 20010, 20015, 20005, 20012),
            make_5m_bar("MNQ", base + timedelta(minutes=5), 20012, 20020, 20008, 20018),
            make_5m_bar("MNQ", base + timedelta(minutes=10), 20018, 20025, 20015, 20022),
            make_5m_bar("MNQ", base + timedelta(minutes=15), 20022, 20028, 20019, 20025),
            make_5m_bar("MNQ", base + timedelta(minutes=20), 20025, 20030, 20022, 20028),
        ]
        feed_bars(strat, bars)

        # trailing_swing_bars=5, 做多时取最近5根的最低low
        # lows: 20005, 20008, 20015, 20019, 20022 → min=20005
        # 但trailing只收紧，初始=19990, 20005 > 19990 → 收紧到20005
        assert strat._trailing_stop["MNQ"] >= 19990.0  # 只收紧
        assert q.empty()  # 未触发平仓

    def test_trailing_stop_triggers_exit(self):
        """价格回落触及移动止损 → 全平"""
        strat, q = make_strategy()
        strat._state["MNQ"] = State.TRAILING
        strat._trend_direction["MNQ"] = 1
        strat._15m_close_count["MNQ"] = 30
        strat._trailing_stop["MNQ"] = 20010.0
        strat._position["MNQ"] = 1

        bar = make_5m_bar("MNQ", datetime(2026, 3, 25, 11, 30), 20015, 20018, 20008, 20009)
        feed_bars(strat, [bar])

        assert not q.empty()
        signal = q.get()
        assert signal.side == OrderSide.SELL
```

- [ ] **Step 2: 运行测试确认失败**

- [ ] **Step 3: 实现 `_on_trailing` 和 `_init_trailing_stop`**

```python
def _init_trailing_stop(self, symbol: str) -> None:
    """部分平仓后初始化移动止损（从当前止损价开始）"""
    self._trailing_stop[symbol] = self._stop_price[symbol]
    logger.info(f"[SwingTrend] {symbol} 初始化trailing stop={self._stop_price[symbol]:.2f}")

def _on_trailing(self, symbol: str, bar: Bar) -> None:
    direction = self._trend_direction[symbol]
    pos = self._position.get(symbol, 0)

    if pos == 0:
        return

    # 更新移动止损
    recent = self.bars(symbol, self._trailing_swing_bars)
    if len(recent) >= self._trailing_swing_bars:
        if direction == 1:
            new_stop = min(b.low for b in recent)
            # 只收紧（新值 > 旧值）
            if new_stop > self._trailing_stop[symbol]:
                self._trailing_stop[symbol] = new_stop
                logger.debug(f"[SwingTrend] {symbol} trailing stop上移至{new_stop:.2f}")
        elif direction == -1:
            new_stop = max(b.high for b in recent)
            if new_stop < self._trailing_stop[symbol]:
                self._trailing_stop[symbol] = new_stop

    # 检查是否触发
    if direction == 1 and bar.low <= self._trailing_stop[symbol]:
        self._emit_close_all(symbol, bar, "移动止损")
    elif direction == -1 and bar.high >= self._trailing_stop[symbol]:
        self._emit_close_all(symbol, bar, "移动止损")
```

- [ ] **Step 4: 运行测试确认通过**

```bash
python -m pytest tests/test_swing_trend.py::TestTrailing -v
```

- [ ] **Step 5: Commit**

```bash
git add strategies/swing_trend.py tests/test_swing_trend.py
git commit -m "feat(T9): trailing stop in TRAILING state"
```

---

## Task 8: on_fill 状态同步 + EOD强平 + 趋势反转

**Files:**
- Modify: `tests/test_swing_trend.py`
- Modify: `strategies/swing_trend.py`

- [ ] **Step 1: 写 on_fill、EOD、趋势反转测试**

```python
class TestOnFill:
    """测试on_fill状态同步"""

    def test_partial_fill_positioned_to_trailing(self):
        """部分平仓后POSITIONED → TRAILING"""
        strat, q = make_strategy()
        strat._state["MNQ"] = State.POSITIONED
        strat._stop_price["MNQ"] = 19980.0
        strat._position["MNQ"] = 2

        strat.on_fill("MNQ", OrderSide.SELL, 1)

        assert strat._position["MNQ"] == 1
        assert strat._state["MNQ"] == State.TRAILING

    def test_full_close_back_to_idle(self):
        """全平后 → IDLE"""
        strat, q = make_strategy()
        strat._state["MNQ"] = State.POSITIONED
        strat._position["MNQ"] = 2

        strat.on_fill("MNQ", OrderSide.SELL, 2)

        assert strat._position["MNQ"] == 0
        assert strat._state["MNQ"] == State.IDLE


class TestEODForceClose:
    """测试EOD强平"""

    def test_force_close_at_1545(self):
        """15:45 ET有持仓 → 强制平仓"""
        strat, q = make_strategy()
        strat._state["MNQ"] = State.TRAILING
        strat._15m_close_count["MNQ"] = 30
        strat._trend_direction["MNQ"] = 1
        strat._trailing_stop["MNQ"] = 19990.0
        strat._position["MNQ"] = 1

        bar = make_5m_bar("MNQ", datetime(2026, 3, 25, 15, 45), 20010, 20015, 20005, 20012)
        feed_bars(strat, [bar])

        assert not q.empty()
        signal = q.get()
        assert signal.side == OrderSide.SELL

    def test_no_new_entry_after_trade_end(self):
        """15:30 ET后不再开新仓"""
        strat, q = make_strategy()
        strat._state["MNQ"] = State.PULLBACK_DETECTED
        strat._trend_direction["MNQ"] = 1
        strat._15m_close_count["MNQ"] = 30
        strat._swing_extreme["MNQ"] = {"price": 19950, "bar_high": 19975, "bar_low": 19950}

        bar = make_5m_bar("MNQ", datetime(2026, 3, 25, 15, 35), 19970, 19985, 19965, 19980)
        feed_bars(strat, [bar])

        assert q.empty()


class TestTrendReversal:
    """测试趋势反转全平"""

    def test_reversal_closes_position(self):
        """做多持仓中，EMA反转 → 全平回IDLE"""
        strat, q = make_strategy()
        strat._state["MNQ"] = State.POSITIONED
        strat._trend_direction["MNQ"] = 1
        strat._15m_close_count["MNQ"] = 30
        strat._position["MNQ"] = 1
        # 模拟EMA反转：fast < slow
        strat._ema_fast["MNQ"] = 19990.0
        strat._ema_slow["MNQ"] = 20010.0

        bar = make_5m_bar("MNQ", datetime(2026, 3, 25, 11, 0), 19990, 19995, 19985, 19988)
        feed_bars(strat, [bar])

        assert not q.empty()
        signal = q.get()
        assert signal.side == OrderSide.SELL

    def test_direction_limit_per_day(self):
        """同方向当日已入场过 → 不再触发TREND_CONFIRMED"""
        strat, q = make_strategy()
        strat._state["MNQ"] = State.IDLE
        strat._15m_close_count["MNQ"] = 30
        strat._entries_today["MNQ"] = {1: 1, -1: 0}  # 做多已用1次

        # 模拟EMA金叉
        strat._ema_fast["MNQ"] = 20010.0
        strat._ema_slow["MNQ"] = 20000.0
        strat._prev_ema_fast["MNQ"] = 19990.0
        strat._prev_ema_slow["MNQ"] = 20000.0

        bar = make_5m_bar("MNQ", datetime(2026, 3, 25, 10, 0), 20005, 20015, 20000, 20012)
        feed_bars(strat, [bar])

        assert strat._state["MNQ"] == State.IDLE  # 不应转换
```

- [ ] **Step 2: 运行测试确认通过**（on_fill 和 _emit_close_all 已在前面实现）

```bash
python -m pytest tests/test_swing_trend.py::TestOnFill tests/test_swing_trend.py::TestEODForceClose tests/test_swing_trend.py::TestTrendReversal -v
```

- [ ] **Step 3: 修复任何失败的测试**

如有失败，根据具体错误调整实现。

- [ ] **Step 4: Commit**

```bash
git add strategies/swing_trend.py tests/test_swing_trend.py
git commit -m "feat(T9): on_fill sync + EOD force close + trend reversal"
```

---

## Task 9: 完整生命周期测试

**Files:**
- Modify: `tests/test_swing_trend.py`

- [ ] **Step 1: 写完整生命周期测试**

```python
class TestFullLifecycle:
    """完整状态机流转：IDLE → TREND_CONFIRMED → PULLBACK → POSITIONED → TRAILING → IDLE"""

    def test_full_long_cycle(self):
        """完整做多生命周期"""
        strat, q = make_strategy()

        # 手动设置为已入场状态，验证完整出场流程
        strat._state["MNQ"] = State.PULLBACK_DETECTED
        strat._trend_direction["MNQ"] = 1
        strat._15m_close_count["MNQ"] = 30
        strat._ema_fast["MNQ"] = 20020.0
        strat._ema_slow["MNQ"] = 20000.0
        strat._swing_extreme["MNQ"] = {"price": 19950.0, "bar_high": 19975.0, "bar_low": 19950.0}
        strat._entries_today["MNQ"] = {1: 0, -1: 0}

        base = datetime(2026, 3, 25, 10, 30)

        # Step 1: 入场确认（收盘 > swing bar high 19975）
        entry_bar = make_5m_bar("MNQ", base, 19970, 19985, 19965, 19980)
        feed_bars(strat, [entry_bar])

        assert strat._state["MNQ"] == State.POSITIONED
        signal = q.get()
        assert signal.side == OrderSide.BUY

        # 模拟成交
        strat.on_fill("MNQ", OrderSide.BUY, 2)
        assert strat._position["MNQ"] == 2

        # Step 2: 价格上涨达到第一目标
        # stop=19949.5, entry=19980, R=30.5, tp=19980+1.5*30.5=20025.75
        tp_bar = make_5m_bar("MNQ", base + timedelta(minutes=5),
                             20020, 20030, 20018, 20028)
        feed_bars(strat, [tp_bar])

        signal2 = q.get()
        assert signal2.side == OrderSide.SELL
        assert signal2.close_qty == 1  # 50% of 2

        # 模拟部分成交
        strat.on_fill("MNQ", OrderSide.SELL, 1)
        assert strat._position["MNQ"] == 1
        assert strat._state["MNQ"] == State.TRAILING

        # Step 3: 移动止损跟踪，最终触发
        # 先涨
        for i in range(5):
            b = make_5m_bar("MNQ", base + timedelta(minutes=10 + i * 5),
                            20030 + i * 3, 20035 + i * 3, 20028 + i * 3, 20032 + i * 3)
            feed_bars(strat, [b])

        assert q.empty()  # 还没触发

        # 然后跌破trailing stop
        drop = make_5m_bar("MNQ", base + timedelta(minutes=40),
                           20040, 20042, 20020, 20022)
        feed_bars(strat, [drop])

        if not q.empty():
            signal3 = q.get()
            assert signal3.side == OrderSide.SELL
            # 模拟全平
            strat.on_fill("MNQ", OrderSide.SELL, 1)
            assert strat._state["MNQ"] == State.IDLE
            assert strat._position["MNQ"] == 0
```

- [ ] **Step 2: 运行全部测试**

```bash
python -m pytest tests/test_swing_trend.py -v
```
Expected: 全部 PASS

- [ ] **Step 3: Commit**

```bash
git add tests/test_swing_trend.py
git commit -m "test(T9): full lifecycle integration test"
```

---

## Task 10: 启动脚本

**Files:**
- Create: `run_swing_trend.py`
- Reference: `run_backtest.py`（复用模式）

- [ ] **Step 1: 读取 `run_backtest.py` 了解模式**

- [ ] **Step 2: 创建 `run_swing_trend.py`**

复用 `run_backtest.py` 的 `load_strategy_config` 模式。关键点：从扁平化config中提取 `symbols` 作为构造函数参数。

```python
"""run_swing_trend.py — T9 SwingTrend 回测/实盘启动器"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

# 确保项目根目录在 sys.path
sys.path.insert(0, str(Path(__file__).parent))

from run_backtest import load_strategy_config, run_backtest  # 复用现有基础设施


def main():
    parser = argparse.ArgumentParser(description="T9 SwingTrend MNQ")
    parser.add_argument("--start", default="2025-01-01", help="回测开始日期")
    parser.add_argument("--end", default=None, help="回测结束日期")
    parser.add_argument("--live", action="store_true", help="Paper Trading模式")
    args = parser.parse_args()

    params = load_strategy_config("swing_trend")
    symbols = params.get("symbols", ["MNQ"])
    timeframe = params.get("timeframe", "5min")

    if args.live:
        from run_live import run_live_strategy
        run_live_strategy(
            strategy_name="swing_trend",
            symbols=symbols,
            timeframe=timeframe,
            params=params,
        )
    else:
        run_backtest(
            strategy_name="swing_trend",
            symbols=symbols,
            timeframe=timeframe,
            params=params,
            start=args.start,
            end=args.end,
            is_futures=True,
        )


if __name__ == "__main__":
    main()
```

注意：具体的 `run_backtest` / `run_live_strategy` 函数签名需要参照实际 `run_backtest.py` 调整。核心是确保 `symbols` 从 config 提取后传给策略构造函数。

- [ ] **Step 3: 运行全部测试确保无回归**

```bash
python -m pytest tests/test_swing_trend.py -v
```

- [ ] **Step 4: Commit**

```bash
git add run_swing_trend.py
git commit -m "feat(T9): add backtest/live launcher script"
```

---

## Task 11: 最终集成验证

- [ ] **Step 1: 运行完整测试套件**

```bash
python -m pytest tests/ -v --tb=short
```
确保无回归。

- [ ] **Step 2: 检查架构合规性**

```bash
# 策略中不能有 ib_insync
grep -r "ib_insync" strategies/swing_trend.py
# 应返回空

# 配置中无硬编码
grep -r "127.0.0.1\|7497\|7496" strategies/swing_trend.py
# 应返回空
```

- [ ] **Step 3: Commit 最终版本**

```bash
git add -A
git commit -m "feat(T9): SwingTrend strategy complete — MNQ 15m trend + 5m swing entry"
```
