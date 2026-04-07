# T9 SwingTrend 策略设计文档

> 日期：2026-03-26
> 标的：MNQ（Micro Nasdaq 期货）
> 终端：T9

## 1. 策略概述

多空双向日内趋势跟踪策略。用多天（含盘前盘后）15分钟EMA判断趋势方向，用5分钟线的swing回踩做精确入场，分批出场（固定目标 + 移动止损）。

**核心理念**：大时间框架定方向，小时间框架找回踩入场点，避免追高/追低。

## 2. 数据流

- **主数据流**：5分钟K线（BacktestEngine / LiveEngine 推送）
- **内部聚合**：每3根5分钟bar聚合为1根15分钟bar（按 `minute % 15 == 0` 对齐）
- **聚合范围**：全时段（含盘前盘后），保证EMA连续性
- **预热期**：约702根5分钟bar（≈3个全时段交易日）。计算依据：EMA21稳定需约5倍周期 = 105根15m bar = 315根5m bar，取2倍安全裕度≈700根
- **不完整15m bar处理**：若某个15分钟窗口内5m bar不足2根（数据空洞），该15m bar标记为不完整，不更新EMA

## 3. 状态机

```
IDLE ──(15m EMA8穿越EMA21)──→ TREND_CONFIRMED
  ↑                                    │
  │                          (5m出现swing low/high)
  │                                    ↓
  │                          PULLBACK_DETECTED
  │                                    │
  │                          (5m价格反弹确认入场)
  │                                    ↓
  │                              POSITIONED
  │                                    │
  │                          (第一目标止盈50%)
  │                                    ↓
  │                               TRAILING
  │                                    │
  ├────(移动止损触发 / EOD强平)────────┘
  ├────(15m趋势反转 → 回到IDLE)───────┘  (任何阶段)
  └────(超时未入场 → 回到IDLE)─────────┘  (TREND_CONFIRMED/PULLBACK阶段)
```

### 状态职责

| 状态 | 做什么 | 退出条件 |
|------|--------|---------|
| **IDLE** | 监控15分钟EMA交叉 | EMA8穿越EMA21 → TREND_CONFIRMED |
| **TREND_CONFIRMED** | 等待5分钟swing形成（回踩） | 检测到swing low/high → PULLBACK_DETECTED |
| **PULLBACK_DETECTED** | 等待5分钟价格反弹确认 | 收盘突破swing bar的high/low → 发信号 → POSITIONED |
| **POSITIONED** | 监控止损和第一止盈目标 | 第一目标达成 → 半仓平 → TRAILING；止损触发 → 全平 → IDLE |
| **TRAILING** | 移动止损跟踪剩余仓位 | 移动止损触发 / EOD强平 → IDLE |

### 全局退出规则

- 任何非IDLE状态下，15分钟EMA反向交叉 → 立即平仓回IDLE
- EOD 15:45 ET 强制平掉所有仓位

## 4. 核心逻辑

### 4.1 15分钟bar聚合

```python
# 每根5分钟bar到达时检查
bar_minute = bar_et.minute
if bar_minute % 15 == 0:
    # 完成上一根15m bar，开始新的15m bar
    _complete_15m_bar()
    _start_new_15m_bar(bar)
else:
    # 更新当前15m bar的OHLCV
    _update_15m_accumulator(bar)
```

- open = 第一根5m bar的open
- high = max(三根5m bar的high)
- low = min(三根5m bar的low)
- close = 最后一根5m bar的close
- volume = 三根5m bar的volume之和

### 4.2 趋势判断（15分钟EMA）

- EMA8 和 EMA21 基于15分钟close增量计算
- **做多信号**：EMA8 > EMA21
- **做空信号**：EMA8 < EMA21
- 状态从IDLE转为TREND_CONFIRMED的条件：EMA交叉发生（上一根15m bar时 EMA8在另一侧）或当日首次评估时EMA已有明确方向
- 趋势反转（EMA反向交叉）：任何非IDLE状态立即平仓回IDLE

### 4.3 Swing检测（5分钟线）

**Swing Low（做多时的回踩）**：
- 某根bar(i)的low < bar(i-1).low, bar(i-2).low, ..., bar(i-N).low
- 且后续M根bar的low都 > bar(i).low
- 检测时机：第(i+M)根bar收盘时确认

**Swing High（做空时的回踩）**：镜像逻辑，用high。

参数：N（lookback）默认2，M（confirm）默认1，均可配置。

### 4.4 入场确认（5分钟线）

- **做多**：swing low确认后，等待某根5m bar收盘 > swing low那根bar的high → 发BUY信号
- **做空**：swing high确认后，等待某根5m bar收盘 < swing high那根bar的low → 发SELL信号
- **超时**：从TREND_CONFIRMED起，超过 `max_wait_bars`（默认30根5m bar）未入场 → 回IDLE

### 4.5 止损

- **做多止损**：swing low的low - `stop_buffer_ticks` × tick_size
- **做空止损**：swing high的high + `stop_buffer_ticks` × tick_size
- 默认 stop_buffer_ticks = 2

### 4.6 分批出场

**第一目标（POSITIONED → TRAILING）**：
- 目标价 = 入场价 ± first_target_r × R（默认1.5R）
- 平仓比例 = first_exit_pct（默认50%）
- 通过 `SignalEvent.close_qty` 指定平仓手数

**移动止损（TRAILING状态）**：
- 做多：取最近 `trailing_swing_bars`（默认5）根5m bar中的最低low作为移动止损
- 做空：取最近 `trailing_swing_bars` 根5m bar中的最高high作为移动止损
- 只收紧不放松（新止损必须比旧止损更有利）

### 4.7 交易时段控制

- **交易窗口**：09:30 - 15:30 ET（仅在此时段开新仓）
- **强平时间**：15:45 ET
- **每方向每日限制**：同方向当日平仓后不再开仓（`max_entries_per_direction: 1`）
- EMA和swing检测在全时段运行（含盘前盘后），但信号只在交易窗口内发出

## 5. 配置文件

`config/strategies/swing_trend.yaml`：

```yaml
strategy:
  name: swing_trend
  symbols: ["MNQ"]
  timeframe: "5min"
  enabled: true

trend:
  ema_fast: 8
  ema_slow: 21

swing:
  lookback: 2              # N: 前N根比较
  confirm: 1               # M: 后M根确认

entry:
  max_wait_bars: 30        # 趋势确认后最多等30根5m bar
  max_entries_per_direction: 1  # 同方向每日最多入场1次

exit:
  stop_buffer_ticks: 2     # swing极值外加2个tick
  first_target_r: 1.5      # 第一目标R倍数
  first_exit_pct: 0.5      # 第一目标平仓比例
  trailing_swing_bars: 5   # 移动止损回看bar数

session:
  trade_start: "09:30"
  trade_end: "15:30"
  force_close: "15:45"
```

风控使用全局日内参数：`max_risk_per_trade: 0.5%`

## 6. 文件清单

| 文件 | 作用 | 预估行数 |
|------|------|---------|
| `strategies/swing_trend.py` | 策略主体 | ~350-400 |
| `config/strategies/swing_trend.yaml` | 参数配置 | ~30 |
| `tests/test_swing_trend.py` | 单元测试 | ~300 |
| `run_swing_trend.py` | 启动脚本（复用现有模板） | ~50 |

## 7. 数据依赖

- 数据库表：`MNQ_continuous_5_mins`（当前数据库中**尚无此数据**，需在实现前下载）
- 下载命令：
  ```bash
  python run_download.py --type futures --symbols MNQ --bar-sizes "5 mins"
  ```
- 预热期：约702根5分钟bar（≈3个全时段交易日）

## 8. 与现有系统集成

- 继承 `Strategy` 基类
- 运行时 `name` property 返回 `swing_trend_mnq_5min`（动态拼接，遵循 `{type}_{symbol}_{timeframe}` 规范）
- 实现：`name` property、`on_bar()`、`on_fill()`、`on_session_start()`、`on_session_end()`
- 信号通过 `self.emit_signal(SignalEvent(...))` 发出
- 部分平仓通过 `SignalEvent.close_qty` 字段
- 使用标准风控链路：SignalEvent → RiskManager → OrderEvent → ExecutionHandler
- 不 import ib_insync

### `on_fill()` 行为定义

策略重写 `on_fill()` 处理部分平仓与全平的状态同步：

```python
def on_fill(self, symbol, side, quantity):
    super().on_fill(symbol, side, quantity)  # 更新 _position

    if self._position.get(symbol, 0) == 0:
        # 全平（止损/移动止损/EOD/趋势反转）→ 回IDLE
        self._state[symbol] = State.IDLE
        self._clear_trade_state(symbol)
    elif self._state[symbol] == State.POSITIONED:
        # 部分平仓（第一目标达成）→ 进入TRAILING
        self._state[symbol] = State.TRAILING
        self._init_trailing_stop(symbol)
```

关键点：
- 状态转换 POSITIONED → TRAILING 由 `on_fill()` 触发（而非 on_bar 中价格到达目标时）
- on_bar 中检测到价格达到第一目标时，发出带 `close_qty` 的平仓信号
- `on_fill()` 收到成交回报后，根据剩余仓位决定状态

### EOD 强平机制

15:45 ET 强平由**策略内部实现**（非引擎 EOD）：
- `on_bar()` 中检测 bar 时间 >= force_close 且有持仓 → 发全平信号
- 引擎默认 EOD 时间（15:55）作为兜底，不会与策略冲突

## 9. 测试计划

| 测试 | 覆盖内容 |
|------|---------|
| test_15m_aggregation | 5m→15m聚合正确性（OHLCV、时间对齐） |
| test_ema_crossover | EMA金叉/死叉状态转换 |
| test_swing_low_detection | swing low检测（不同N/M参数） |
| test_swing_high_detection | swing high检测 |
| test_entry_confirmation | 回踩后反弹入场逻辑 |
| test_stop_loss | 止损触发 |
| test_partial_exit | 第一目标半仓平仓 |
| test_trailing_stop | 移动止损逻辑（只收紧不放松） |
| test_eod_force_close | 15:45强平 |
| test_trend_reversal_exit | 趋势反转全平 |
| test_timeout_back_to_idle | 超时回IDLE |
| test_direction_limit | 同方向每日限制 |
| test_trade_window | 交易时段外不开仓 |
| test_on_fill_partial_close | on_fill部分平仓后状态同步（POSITIONED→TRAILING） |
| test_on_fill_full_close | on_fill全平后状态回IDLE |
| test_incomplete_15m_bar | 不完整15m bar（数据空洞）不更新EMA |
| test_full_lifecycle | 完整状态机流转（IDLE→...→IDLE） |

## 10. 未来优化方向（回测后决定）

- 收窄交易时段窗口（根据统计）
- 添加ADX/成交量/市场状态过滤器
- 调优swing参数（N/M）和止盈R倍数
- 分析不同市场环境下的表现差异
