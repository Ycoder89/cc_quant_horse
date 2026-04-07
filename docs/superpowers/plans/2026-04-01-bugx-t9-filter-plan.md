# Bug X 修复 + T9 趋势偏差过滤 实现计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 修复 T3 SwingRevert 孤儿仓位 Bug（空集合→None 导致 EOD 强平误触发），同时为 T9 SwingTrend 新增开盘偏差过滤（强趋势日压制反向入场）。

**Architecture:** Fix 1 为 `run_live.py` 单行修改（去掉 `or None` 转换）；Fix 2 在 `strategies/swing_trend.py` 中新增开盘价状态变量 + 两个辅助方法，并在 `_enter_long`/`_enter_short` 入口各加一个 early-return 检查，阈值外置 YAML。两个 fix 完全独立，可分别提交。

**Tech Stack:** Python 3.11, pytest, pytz, PyYAML（无新依赖）

---

## 文件变更清单

| 文件 | 操作 | 说明 |
|------|------|------|
| `run_live.py` | 修改 L531 | 去掉 `or None` 转换 |
| `tests/test_swing_revert.py` | 追加 1 个测试类 | 验证空集合时 EOD 不提交订单 |
| `config/strategies/swing_trend.yaml` | 追加 `filter:` 节 | 新增 `session_bias_suppress_pct` 参数 |
| `strategies/swing_trend.py` | 追加变量/方法/early-return | 开盘偏差过滤逻辑 |
| `tests/test_swing_trend.py` | 追加 1 个测试类（5 用例） | 验证过滤逻辑 + 重置行为 |

---

## Task 1：Fix 1 — run_live.py 单行修改

**Files:**
- Modify: `run_live.py:531`
- Test: `tests/test_swing_revert.py`

### 背景理解

`run_live.py` L502-531：
```python
_INTRADAY_TIMEFRAMES = {"1min", "5mins", "15mins"}
intraday_symbols: set[str] = set()
for meta, strat_params, symbols, tf in strategy_metas:
    if tf in _INTRADAY_TIMEFRAMES:
        intraday_symbols.update(symbols)
# ...
trader = LiveTrader(
    ...
    intraday_symbols  = intraday_symbols if intraday_symbols else None,  # ← Bug 在此
)
```

T3 使用 `timeframe="15min"`（无 s），不在集合中 → `intraday_symbols` 为空集合 → `if intraday_symbols else None` 将空集合转为 `None` → `LiveTrader._force_close_all_positions(None)` 对所有持仓执行平仓 → 16:00 订单被 IB 拒绝（Error 201）。

- [ ] **Step 1: 写失败测试**

在 `tests/test_swing_revert.py` 末尾追加以下类（注意：测试直接调用 `LiveTrader._force_close_all_positions`，不需要 IB 连接）：

```python
# ===========================================================================
# Bug X 回归测试：intraday_symbols=set() 时 EOD 不提交平仓订单
# ===========================================================================

class TestBugXEODNoClose:
    """Fix for Bug X: empty intraday_symbols set must NOT trigger EOD close."""

    def test_eod_no_close_when_intraday_symbols_empty(self):
        """intraday_symbols=set() 时，持有 SPY 仓位，EOD 不提交任何平仓订单。"""
        from unittest.mock import MagicMock, patch
        from live.trader import LiveTrader
        from core.portfolio import Portfolio
        from core.events import OrderSide

        # 构造最小可用的 LiveTrader（不连 IB）
        mock_data = MagicMock()
        mock_exec = MagicMock()
        mock_risk = MagicMock()
        mock_portfolio = MagicMock(spec=Portfolio)

        # 模拟 portfolio 持有 SPY 15 股
        from core.portfolio import Position
        mock_portfolio.get_all_positions.return_value = {
            "SPY": Position(symbol="SPY", quantity=15, avg_price=630.0)
        }

        trader = LiveTrader(
            data_handler      = mock_data,
            strategies        = [],
            risk_manager      = mock_risk,
            execution_handler = mock_exec,
            portfolio         = mock_portfolio,
            intraday_symbols  = set(),   # ← 空集合，不是 None
        )

        # 调用 EOD 强平
        trader._force_close_all_positions("2026-04-01")

        # 断言：execute_order 不应被调用
        mock_exec.execute_order.assert_not_called()

    def test_eod_closes_when_intraday_symbol_matches(self):
        """intraday_symbols={"MES"} 时，持有 MES 仓位，EOD 正常提交平仓。"""
        from unittest.mock import MagicMock
        from live.trader import LiveTrader
        from core.portfolio import Portfolio, Position

        mock_data = MagicMock()
        mock_exec = MagicMock()
        mock_risk = MagicMock()
        mock_portfolio = MagicMock(spec=Portfolio)
        mock_portfolio.get_all_positions.return_value = {
            "MES": Position(symbol="MES", quantity=2, avg_price=6400.0)
        }

        trader = LiveTrader(
            data_handler      = mock_data,
            strategies        = [],
            risk_manager      = mock_risk,
            execution_handler = mock_exec,
            portfolio         = mock_portfolio,
            intraday_symbols  = {"MES"},
        )

        trader._force_close_all_positions("2026-04-01")

        mock_exec.execute_order.assert_called_once()
        call_args = mock_exec.execute_order.call_args[0][0]
        assert call_args.symbol == "MES"
        from core.events import OrderSide as OS
        assert call_args.side == OS.SELL
```

- [ ] **Step 2: 确认测试失败**

```bash
cd d:/Python_Projects/cc_quant_horse
pytest tests/test_swing_revert.py::TestBugXEODNoClose -v
```

预期：`test_eod_no_close_when_intraday_symbols_empty` **FAIL**（因为当前代码 `intraday_symbols if intraday_symbols else None` 会传 `None`，导致 `execute_order` 被调用）

- [ ] **Step 3: 修改 run_live.py**

打开 `run_live.py`，找到约第 531 行（在 `LiveTrader(` 的参数列表中）：

```python
# 修改前
        intraday_symbols  = intraday_symbols if intraday_symbols else None,

# 修改后
        intraday_symbols  = intraday_symbols,
```

注意：只改这一行，不改其他任何内容。

- [ ] **Step 4: 确认测试通过**

```bash
pytest tests/test_swing_revert.py::TestBugXEODNoClose -v
```

预期：2 个测试均 **PASS**

- [ ] **Step 5: 全量回归**

```bash
pytest tests/test_swing_revert.py -v
```

预期：原有 24 项 + 新增 2 项 = **26 项全部 PASS**

- [ ] **Step 6: 提交**

```bash
cd d:/Python_Projects/cc_quant_horse
git add run_live.py tests/test_swing_revert.py
git commit -m "fix: Bug X — pass empty set instead of None for intraday_symbols

T3 SwingRevert 单独运行时 intraday_symbols 为空集合，
之前被 'if else None' 转为 None，导致 LiveTrader 对所有
持仓执行 EOD 强平，16:00 订单被 IB 拒绝（Error 201）。

改为直接传空集合：_force_close_all_positions 检测到
intraday_symbols 非 None 但过滤后无标的 → 直接返回，
不提交任何 EOD 订单，T3 波段持仓安全持过夜。"
```

---

## Task 2：Fix 2 — YAML + 代码合并提交

**Files:**
- Modify: `config/strategies/swing_trend.yaml`
- Modify: `strategies/swing_trend.py`（在 Task 3 完成后一起提交，见 Task 3 Step 4）

- [ ] **Step 1: 追加 filter 节**

打开 `config/strategies/swing_trend.yaml`，在文件末尾追加：

```yaml
filter:
  session_bias_suppress_pct: 0.5  # 日内偏差 > +0.5% → 压制空头; < -0.5% → 压制多头; 0 = 禁用
```

完整文件应为：

```yaml
# T9 SwingTrend — MNQ 多空日内趋势策略
# 优化参数（2024-12 ~ 2026-03 MES 回测验证）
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
  max_wait_bars: 60
  max_entries_per_direction: 10

exit:
  stop_buffer_ticks: 6
  first_target_r: 1.5
  first_exit_pct: 0.5
  trailing_swing_bars: 5
  min_hold_bars: 6

session:
  trade_start: "10:00"
  trade_end: "15:30"
  force_close: "15:45"
  midday_pause_start: "11:45"
  midday_pause_end: "13:30"

filter:
  session_bias_suppress_pct: 0.5  # 日内偏差 > +0.5% → 压制空头; < -0.5% → 压制多头; 0 = 禁用
```

注意：`run_live.py` 的 `flatten_strat_cfg` 会自动将 `filter:` 节展平，`session_bias_suppress_pct` 直接可被 `params.get("session_bias_suppress_pct")` 读取，无需其他改动。

> **注意**：YAML 变更不单独提交，与 Task 3 代码变更合并为一个 commit，见 Task 3 Step 4。

---

## Task 3：Fix 2 — strategies/swing_trend.py 实现过滤逻辑

**Files:**
- Modify: `strategies/swing_trend.py`

参考当前文件结构（关键行号）：
- L55-L117：`__init__`（参数读取 + 状态变量初始化）
- L116-L117：`for s in self.symbols: self._init_symbol_state(s)`
- L119-L143：`_init_symbol_state`
- L182-L207：`on_session_start`
- L213-L241：`_process_bar`（含 EOD 检查 L218-L225 + `_aggregate_15m` L228 + 状态机 L230-L241）
- L505-L540：`_enter_long`
- L542-L577：`_enter_short`
- L579+：`_on_positioned`

### Step 1: 写失败测试

- [ ] **Step 1a: 在 tests/test_swing_trend.py 末尾追加测试类**

```python
# ===========================================================================
# 开盘偏差过滤测试
# ===========================================================================

class TestSessionBiasFilter:
    """T9 开盘偏差过滤：强趋势日压制反向入场。"""

    def _make_strat_with_filter(self, pct=0.5):
        """创建启用偏差过滤的策略实例。"""
        return make_strategy(params_override={"session_bias_suppress_pct": pct})

    def _setup_short_ready(self, strat, sym, open_price):
        """让策略进入 PULLBACK_DETECTED 空头方向，并设置开盘价。"""
        strat._state[sym] = State.PULLBACK_DETECTED
        strat._trend_dir[sym] = -1
        strat._ema_bar_count[sym] = 25
        strat._session_open_price[sym] = open_price
        # swing_bar：high > entry，使 bar.close < swing.low 可以触发做空
        swing_bar = make_5m_bar(sym, datetime(2026, 4, 1, 10, 0), 100, 102, 95, 96)
        strat._swing_bar[sym] = swing_bar

    def _setup_long_ready(self, strat, sym, open_price):
        """让策略进入 PULLBACK_DETECTED 多头方向，并设置开盘价。"""
        strat._state[sym] = State.PULLBACK_DETECTED
        strat._trend_dir[sym] = 1
        strat._ema_bar_count[sym] = 25
        strat._session_open_price[sym] = open_price
        swing_bar = make_5m_bar(sym, datetime(2026, 4, 1, 10, 0), 100, 102, 95, 96)
        strat._swing_bar[sym] = swing_bar

    def test_short_suppressed_when_session_bias_up(self):
        """开盘偏差 +0.6% 时，空头入场信号被压制。"""
        strat, q = self._make_strat_with_filter(pct=0.5)
        sym = "MNQ"
        open_price = 24000.0
        self._setup_short_ready(strat, sym, open_price)

        # 当前价格 = 24144，偏差 = +0.60%，超过阈值 0.5%
        # bar.close(24144) < swing.low(95) 不成立... 需要设置合理的 swing
        # 重新设置：swing.low=24200（空头：close < swing.low 触发入场）
        swing_bar = make_5m_bar(sym, datetime(2026, 4, 1, 10, 0),
                                 24200, 24250, 24180, 24190)
        strat._swing_bar[sym] = swing_bar

        # bar.close=24144 < swing.low=24180 → 满足空头触发条件
        # 但偏差 = (24144 - 24000) / 24000 = +0.60% > 0.5% → 应被压制
        bar = make_5m_bar(sym, datetime(2026, 4, 1, 10, 5),
                          24140, 24150, 24130, 24144)
        feed_bars(strat, [bar])

        signals = drain_signals(q)
        sell_signals = [s for s in signals if s.side == OrderSide.SELL]
        assert len(sell_signals) == 0, "开盘上涨偏差 +0.6% 时，空头信号应被压制"

    def test_long_suppressed_when_session_bias_down(self):
        """开盘偏差 -0.6% 时，多头入场信号被压制。"""
        strat, q = self._make_strat_with_filter(pct=0.5)
        sym = "MNQ"
        open_price = 24000.0
        self._setup_long_ready(strat, sym, open_price)

        # swing_bar.high=23850（多头：close > swing.high 触发入场）
        swing_bar = make_5m_bar(sym, datetime(2026, 4, 1, 10, 0),
                                 23800, 23850, 23780, 23820)
        strat._swing_bar[sym] = swing_bar

        # bar.close=23856 > swing.high=23850 → 满足多头触发条件
        # 偏差 = (23856 - 24000) / 24000 = -0.60% < -0.5% → 应被压制
        bar = make_5m_bar(sym, datetime(2026, 4, 1, 10, 5),
                          23850, 23860, 23840, 23856)
        feed_bars(strat, [bar])

        signals = drain_signals(q)
        buy_signals = [s for s in signals if s.side == OrderSide.BUY]
        assert len(buy_signals) == 0, "开盘下跌偏差 -0.6% 时，多头信号应被压制"

    def test_bias_filter_disabled_when_pct_zero(self):
        """pct=0 时过滤器完全禁用，信号正常发出。"""
        strat, q = self._make_strat_with_filter(pct=0.0)
        sym = "MNQ"
        open_price = 24000.0

        strat._state[sym] = State.PULLBACK_DETECTED
        strat._trend_dir[sym] = -1
        strat._ema_bar_count[sym] = 25
        strat._session_open_price[sym] = open_price
        swing_bar = make_5m_bar(sym, datetime(2026, 4, 1, 10, 0),
                                 24200, 24250, 24180, 24190)
        strat._swing_bar[sym] = swing_bar

        # 偏差 +0.6%，但 pct=0 → 不过滤
        bar = make_5m_bar(sym, datetime(2026, 4, 1, 10, 5),
                          24140, 24150, 24130, 24144)
        feed_bars(strat, [bar])

        signals = drain_signals(q)
        sell_signals = [s for s in signals if s.side == OrderSide.SELL]
        assert len(sell_signals) == 1, "pct=0 时过滤器禁用，空头信号应正常发出"

    def test_session_open_price_resets_on_session_start(self):
        """on_session_start 后 _session_open_price 重置为 None。"""
        strat, _ = self._make_strat_with_filter()
        sym = "MNQ"
        strat._session_open_price[sym] = 24000.0

        strat.on_session_start("2026-04-02")

        assert strat._session_open_price[sym] is None

    def test_session_open_price_captured_on_first_rth_bar(self):
        """9:30 ET 后第一根 bar 设置开盘价，后续 bar 不覆盖。"""
        strat, _ = self._make_strat_with_filter()
        sym = "MNQ"
        assert strat._session_open_price[sym] is None

        # 第一根 9:30 bar → 应捕捉 open=24100
        bar1 = make_5m_bar(sym, datetime(2026, 4, 2, 9, 30),
                            24100, 24120, 24090, 24110)
        feed_bars(strat, [bar1])
        assert strat._session_open_price[sym] == 24100.0

        # 第二根 bar → 不应覆盖
        bar2 = make_5m_bar(sym, datetime(2026, 4, 2, 9, 35),
                            24200, 24220, 24190, 24210)
        feed_bars(strat, [bar2])
        assert strat._session_open_price[sym] == 24100.0, \
            "第二根 bar 不应覆盖已捕捉的开盘价"
```

- [ ] **Step 1b: 运行测试，确认失败**

```bash
cd d:/Python_Projects/cc_quant_horse
pytest tests/test_swing_trend.py::TestSessionBiasFilter -v
```

预期：5 个测试均 **FAIL**（`AttributeError: 'SwingTrendStrategy' object has no attribute '_session_open_price'`）

### Step 2: 实现代码

- [ ] **Step 2a: `__init__` 中读取参数并初始化字典**

在 `strategies/swing_trend.py` 的 `__init__` 中，找到 L85-L86（`self._tick_size` / `self._timeframe_str` 附近），在其后、`for s in self.symbols` 之前追加：

```python
        # 开盘偏差过滤
        self._bias_suppress_pct = float(params.get("session_bias_suppress_pct", 0.0))
        self._session_open_price: dict[str, float | None] = {}
```

- [ ] **Step 2b: `_init_symbol_state` 中初始化新状态**

在 `_init_symbol_state` 方法（约 L119）末尾，`self._first_target_hit[s] = False` 之后追加：

```python
        self._session_open_price[s] = None
```

- [ ] **Step 2c: `on_session_start` 中重置新状态**

在 `on_session_start` 方法（约 L182），`self._position[s] = 0` 这行之后追加：

```python
            self._session_open_price[s] = None
```

- [ ] **Step 2d: `_process_bar` 中捕捉开盘价**

在 `_process_bar` 方法（约 L213）中，EOD 检查 `return` 之后（L225 之后）、`self._aggregate_15m(symbol, bar)` 之前（L228 之前）插入：

```python
        # 捕捉当日开盘价（9:30 ET 后第一根 bar）
        # TODO: 重启时从 DB 恢复真实开盘价（盘中重启会捕捉重启时的 bar.open）
        if self._session_open_price[symbol] is None and bar_et.time() >= dtime(9, 30):
            self._session_open_price[symbol] = bar.open
```

- [ ] **Step 2e: 新增两个辅助方法**

在 `_enter_long` 方法之前（约 L505 之前），新增以下两个方法（放在"入场"注释块内）：

```python
    def _is_session_biased_up(self, symbol: str, close: float) -> bool:
        """当前价格相对开盘偏差超过阈值（上涨方向），压制空头入场。"""
        if self._bias_suppress_pct <= 0:
            return False
        open_price = self._session_open_price.get(symbol)
        if open_price is None or open_price <= 0:
            return False
        bias = (close - open_price) / open_price
        if bias > self._bias_suppress_pct / 100.0:
            logger.info(
                "[%s] %s 开盘偏差+%.2f%% > +%.2f%%，压制空头入场",
                self.name, symbol, bias * 100, self._bias_suppress_pct,
            )
            return True
        return False

    def _is_session_biased_down(self, symbol: str, close: float) -> bool:
        """当前价格相对开盘偏差超过阈值（下跌方向），压制多头入场。"""
        if self._bias_suppress_pct <= 0:
            return False
        open_price = self._session_open_price.get(symbol)
        if open_price is None or open_price <= 0:
            return False
        bias = (close - open_price) / open_price
        if bias < -self._bias_suppress_pct / 100.0:
            logger.info(
                "[%s] %s 开盘偏差%.2f%% < -%.2f%%，压制多头入场",
                self.name, symbol, bias * 100, self._bias_suppress_pct,
            )
            return True
        return False
```

- [ ] **Step 2f: `_enter_long` 入口加过滤**

在 `_enter_long` 方法体第一行（`entry = bar.close` 之前）插入：

```python
        if self._is_session_biased_down(symbol, bar.close):
            return
```

- [ ] **Step 2g: `_enter_short` 入口加过滤**

在 `_enter_short` 方法体第一行（`entry = bar.close` 之前）插入：

```python
        if self._is_session_biased_up(symbol, bar.close):
            return
```

### Step 3: 验证测试

- [ ] **Step 3a: 运行新增测试**

```bash
pytest tests/test_swing_trend.py::TestSessionBiasFilter -v
```

预期：5 个测试均 **PASS**

- [ ] **Step 3b: 全量回归**

```bash
pytest tests/test_swing_trend.py -v
```

预期：原有 22 项 + 新增 5 项 = **27 项全部 PASS**（若原有已有追加，以实际数量为准）

- [ ] **Step 3c: 全项目回归**

```bash
pytest tests/ -x -q
```

预期：全部 PASS，无新增失败

- [ ] **Step 4: 提交**

```bash
git add config/strategies/swing_trend.yaml strategies/swing_trend.py tests/test_swing_trend.py
git commit -m "feat: T9 session bias filter — suppress counter-trend entries on strong open

强势上涨日（开盘偏差 > +0.5%）压制空头入场，强势下跌日
（偏差 < -0.5%）压制多头入场，避免在趋势日逆势开仓。
参数 session_bias_suppress_pct=0 可完全禁用。"
```

---

## Task 4：最终验证

- [ ] **Step 1: 完整回归测试**

```bash
cd d:/Python_Projects/cc_quant_horse
pytest tests/ -v --tb=short 2>&1 | tail -20
```

预期：全部 PASS，统计行显示 0 failed

- [ ] **Step 2: 手动验证 4/1 复现场景（日志回放）**

验证 Bug X 修复效果（回看 3/30 场景）：
- T3 单独运行时，`logs/trading_swing_revert.log` 中不应出现 `EOD 平仓提交: SPY`
- 若今日持有 SPY，确认明日开盘时 TWS Portfolio 中 SPY 持仓存在（非孤儿）

验证 T9 过滤效果（下次强趋势日）：
- `logs/trading_swing_trend.log` 中，强势上涨早盘应出现 `开盘偏差+X.XX% > +0.50%，压制空头入场`
- 不应出现 `做空入场` 后紧接止损

- [ ] **Step 3: 更新 PROGRESS.md**

在 PROGRESS.md「近期已完成任务」表格中追加：

```
| P0 | Bug X 修复（T3 EOD 孤儿仓位）| ✅ 2026-04-01 修复 |
| P1 | T9 开盘偏差过滤 | ✅ 2026-04-01 上线 |
```

---

## 边界情况备忘

| 情况 | 行为 | 原因 |
|------|------|------|
| T9 盘中重启（如 11:00） | 捕捉 11:00 的 bar.open 作为"开盘价" | TODO 注释已标记，暂可接受 |
| T1/T2/T7/T9 日内策略 | EOD 行为完全不变 | `intraday_symbols` 非空，Fix 1 不影响 |
| session_bias_suppress_pct=0 | 过滤器完全禁用 | 可用于快速关闭功能 |
| 开盘价未捕捉（启动前无 9:30 bar） | `open_price is None` → 不过滤 | 安全 fallback |
