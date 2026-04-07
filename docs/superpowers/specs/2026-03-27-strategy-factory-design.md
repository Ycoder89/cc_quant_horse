# 策略工厂设计规格 — Intraday Strategy Factory

> **日期**：2026-03-27
> **状态**：设计已批准，待实现
> **目标**：从"单策略开发"转型为"持续发现、评估、筛选策略的工厂系统"

---

## 1. 背景与动机

现有 9 终端系统（T1-T9）中，真正的日内策略仅 5 个（T1 ORB / T2 VWAP / T3 SwingRevert / T7 TrendCont / T9 SwingTrend），其余为中线或事件驱动。日内体系需要围绕 5 种核心赚钱机制进行系统化扩展和筛选。

**核心目标**：不是优化单个策略，而是构建一个能持续产出、评估、筛选策略的系统。

---

## 2. 关键决策摘要

| 决策 | 选择 | 理由 |
|------|------|------|
| 方向 | 保留 T1/T2/T3/T7/T9，围绕5种机制设计20+模板 | T4/T5/T6/T8 非日内，从日内体系移除 |
| 主回测标的 | SPY/QQQ 5min（6年数据） | MNQ/MES 仅14个月，统计不可靠；通过的策略再迁移到期货确认 |
| 架构方案 | 继承体系（5个机制基类 + 策略参数化） | 纯 Python，调试友好，兼容现有架构 |
| Regime Filter | 策略内部过滤（B方案） | 已验证模式（T2），最简单，不需要新调度层 |
| 现有系统 | 完全不动，Paper Trading 继续运行 | 新工厂在独立目录，零风险 |

---

## 3. 架构概览

### 3.1 文件结构

```
strategies/
├── bases/                          ← 新增：5种机制基类 + 共享指标库
│   ├── __init__.py
│   ├── mechanism_base.py           ← 通用父类（regime/time/EOD/R出场）
│   ├── breakout_base.py
│   ├── mean_reversion_base.py
│   ├── trend_base.py
│   ├── liquidity_base.py
│   └── indicators.py               ← 无状态指标函数库
│
├── factory/                        ← 新增：23个模板策略实现
│   ├── __init__.py
│   ├── orb_basic.py                ← #1  BreakoutBase
│   ├── orb_volume.py               ← #2  BreakoutBase
│   ├── orb_fake_break.py           ← #3  LiquidityBase
│   ├── opening_drive.py            ← #4  TrendBase
│   ├── vwap_reversion.py           ← #5  MeanReversionBase
│   ├── vwap_midday.py              ← #6  MeanReversionBase
│   ├── vwap_trend_pullback.py      ← #7  TrendBase
│   ├── ema_trend.py                ← #8  TrendBase
│   ├── momentum_burst.py           ← #9  BreakoutBase
│   ├── hod_break.py                ← #10 BreakoutBase
│   ├── equal_high_sweep.py         ← #11 LiquidityBase
│   ├── pdh_sweep.py                ← #12 LiquidityBase
│   ├── atr_breakout.py             ← #13 BreakoutBase
│   ├── vol_compression_break.py    ← #14 BreakoutBase
│   ├── trend_vwap_filter.py        ← #15 TrendBase
│   ├── breakout_retest.py          ← #16 BreakoutBase
│   ├── momentum_open_only.py       ← #17 BreakoutBase
│   ├── mr_vol_filter.py            ← #18 MeanReversionBase
│   ├── mtf_trend.py                ← #19 TrendBase
│   └── news_spike_fade.py          ← #20 MeanReversionBase
│
├── orb.py                          ← 现有 T1（不动）
├── vwap_revert.py                  ← 现有 T2（不动）
├── swing_revert.py                 ← 现有 T3（不动，作为 baseline #21）
├── trend_continuation.py           ← 现有 T7（不动，作为 baseline #22）
├── swing_trend.py                  ← 现有 T9（不动，作为 baseline #23）
└── ...

config/factory/                     ← 新增：23个模板的 YAML 参数
├── orb_basic.yaml
├── orb_volume.yaml
└── ...

factory/                            ← 新增：工厂运行系统
├── __init__.py
├── registry.py                     ← 策略注册表（自动发现）
├── batch_runner.py                 ← 批量回测调度器
├── screener.py                     ← 筛选 + 排名 + 过拟合检测
├── portfolio_builder.py            ← 相关性分析 + 组合构建
├── report.py                       ← 批量报告生成
└── run_pipeline.py                 ← 一键全流程入口
```

### 3.2 继承体系

```
Strategy (ABC)                      ← core/strategy.py（现有，不动）
└── MechanismBase                   ← 新增：通用能力层
    ├── BreakoutBase                ← 突破机制
    │   ├── ORBBasicStrategy        (#1)
    │   ├── ORBVolumeStrategy       (#2)
    │   ├── MomentumBurstStrategy   (#9)
    │   ├── HODBreakStrategy        (#10)
    │   ├── ATRBreakoutStrategy     (#13)
    │   ├── VolCompressionStrategy  (#14)
    │   ├── BreakoutRetestStrategy  (#16)
    │   └── MomentumOpenOnlyStrategy(#17)
    ├── MeanReversionBase           ← 均值回归
    │   ├── VWAPReversionStrategy   (#5)
    │   ├── VWAPMiddayStrategy      (#6)
    │   ├── MRVolFilterStrategy     (#18)
    │   └── NewsSpikeStrategy       (#20)
    ├── TrendBase                   ← 趋势跟随
    │   ├── OpeningDriveStrategy    (#4)
    │   ├── VWAPTrendPBStrategy     (#7)
    │   ├── EMATrendStrategy        (#8)
    │   ├── TrendVWAPFilterStrategy (#15)
    │   └── MTFTrendStrategy        (#19)
    └── LiquidityBase               ← 流动性扫单
        ├── FakeBreakoutStrategy    (#3)
        ├── EqualHighSweepStrategy  (#11)
        └── PDHSweepStrategy        (#12)

Baseline（不继承新基类，直接参与筛选）：
    #21 T3 SwingRevert
    #22 T7 TrendContinuation
    #23 T9 SwingTrend
```

### 3.3 事件流（不变）

```
DataEvent → Strategy.on_bar() → SignalEvent
          → RiskManager.on_signal() → OrderEvent
          → ExecutionHandler.execute_order() → FillEvent
          → Portfolio.on_fill()
```

工厂策略和现有策略使用完全相同的事件流和回测引擎。

---

## 4. 共享指标库

`strategies/bases/indicators.py` — 无状态纯函数，所有基类和策略共用。

### 价格类
- `ema(prices, period) -> list[float]`
- `sma(prices, period) -> list[float]`
- `vwap(bars) -> float` — 当日累计 VWAP
- `bollinger_bands(prices, period, mult) -> (upper, mid, lower)`

### 波动率类
- `atr(bars, period) -> float`
- `stddev(values, period) -> float`
- `atr_percentile(bars, atr_period, lookback) -> float` — ATR 历史百分位

### 动量类
- `rsi(prices, period) -> float`
- `adx(bars, period) -> float`
- `momentum(prices, period) -> float`

### 结构类
- `opening_range(bars, minutes) -> (high, low)`
- `high_of_day(bars) -> float`
- `low_of_day(bars) -> float`
- `prev_day_high_low(daily_bars) -> (pdh, pdl)`
- `equal_levels(highs, tolerance) -> list[float]` — 等高/低点检测

### 量能类
- `volume_ratio(bars, period) -> float` — 当前量/均量
- `volume_spike(bars, period, threshold) -> bool`

---

## 5. 机制基类设计

### 5.1 MechanismBase — 通用父类

继承 `Strategy`，为所有工厂策略提供：

**Regime 过滤**：从 YAML 读 `allowed_regimes`（列表，如 `[RANGING, HIGH_VOL]`）。`batch_runner.py` 在构建策略前，使用 `MarketRegimeClassifier` 计算 `regime_daily_map` 并注入 `params`（与现有 `run_backtest.py` L268-278 相同模式）。`MechanismBase.on_session_start()` 从 `self.params["regime_daily_map"]` 读取当日 regime，设置 `self._current_regime`。`on_bar()` 开头检查 `self._current_regime not in self._allowed_regimes` 则跳过。Regime 为**日级别**粒度，不做 bar 级别切换。

**时间窗口**：从 YAML 读 `time_start` / `time_end`，自动过滤不在窗口内的 bar。

**EOD 强平**：从 YAML 读 `force_close_time`（默认 15:45），接近收盘自动发平仓信号。

**R 倍数出场框架**：子类设置 `entry_price` + `stop_loss`，基类自动计算 `1R = |entry - stop|`，`take_profit = entry ± tp_ratio × R`。

**指标缓存**：每根 bar 计算一次指标，缓存复用，避免重复计算。

### 5.2 BreakoutBase

子类需实现两个钩子：
- `detect_level(symbol, bars) -> (resistance, support)` — 突破目标位
- `confirm_breakout(bar, direction, level) -> bool` — 突破确认（默认 close 突破即可）

基类自动处理：level 检测 → 突破判定 → 二次确认 → emit_signal → R 倍数出场。

### 5.3 MeanReversionBase

子类需实现两个钩子：
- `compute_mean(symbol, bars) -> float` — 均值目标
- `compute_bands(symbol, bars) -> (upper, lower)` — 极值边界

基类自动处理：均值计算 → 极值触及检测 → 反向 emit_signal → 止盈=均值，止损=band 外侧。

### 5.4 TrendBase

子类需实现两个钩子：
- `detect_trend(symbol, bars) -> 'up' | 'down' | None` — 趋势方向
- `detect_entry(symbol, bar, trend_dir, bars) -> bool` — 入场时机

基类自动处理：趋势检测 → 入场检测 → emit_signal → trailing stop 管理（EMA/ATR 可配）。

### 5.5 LiquidityBase

子类需实现两个钩子：
- `detect_liquidity_level(symbol, bars) -> list[float]` — 流动性聚集位
- `detect_sweep(bar, level, direction) -> bool` — 扫单确认

基类自动处理：level 维护 → sweep candidate 标记 → rejection 确认 → 反向 emit_signal。

### 5.6 Hybrid 策略

直接继承 `MechanismBase`，内部调用 `indicators.py` 多种指标组合。不增加额外基类。

---

## 6. 23策略详细规格

### 6.1 Breakout 类（8个）

| # | ID | 核心逻辑 | 默认参数 | 预期 WR | 预期 RR |
|---|-----|---------|---------|---------|---------|
| 1 | `orb_basic` | 前15min高低突破 | or=15min, tp=2R, sl=1R, time=09:45-11:00 | 35-45% | 2:1 |
| 2 | `orb_volume` | ORB + vol > 1.5×avg | or=15min, tp=2.5R, vol_mult=1.5 | 30-40% | 2.5:1 |
| 9 | `momentum_burst` | 强K线 + 放量 | body_mult=2.0, vol_mult=2.0, tp=1.5R | 40-50% | 1.5:1 |
| 10 | `hod_break` | 日内高低点突破 | min_bars_since=5, trail=ATR | 35-45% | trail |
| 13 | `atr_breakout` | ATR 波动突破 | atr=14, mult=1.5, tp=2R | 35-40% | 2:1 |
| 14 | `vol_compression_break` | BB 收窄后扩张 | bb=20, squeeze_pct=20, tp=2R | 30-40% | 2:1 |
| 16 | `breakout_retest` | 突破回踩确认 | level=HOD, retest_bars=5, hold=0.5 | 45-55% | 1.5:1 |
| 17 | `momentum_open_only` | 开盘动量 | candles=3, time=09:30-10:30, tp=1.5R | 40-50% | 1.5:1 |

### 6.2 Mean Reversion 类（4个）

| # | ID | 核心逻辑 | 默认参数 | 预期 WR | 预期 RR |
|---|-----|---------|---------|---------|---------|
| 5 | `vwap_reversion` | VWAP ± 2σ 回归 | std=2.0, tp=VWAP, sl=1.5σ | 55-65% | 0.8-1.2 |
| 6 | `vwap_midday` | 午间 VWAP 回归 | std=1.5, time=11:00-14:30 | 60-70% | 0.8-1.0 |
| 18 | `mr_vol_filter` | BB+RSI + 低波动过滤 | bb=20, rsi=30/70, require low ATR | 55-65% | 0.8-1.2 |
| 20 | `news_spike_fade` | 尖峰衰竭回归 | spike=3×ATR, exhaust=3bars, tp=50%回撤 | 50-60% | 1.0-1.5 |

### 6.3 Trend 类（5个）

| # | ID | 核心逻辑 | 默认参数 | 预期 WR | 预期 RR |
|---|-----|---------|---------|---------|---------|
| 4 | `opening_drive` | 开盘3K同向驱动 | candles=3, body=0.5×ATR, trail=EMA(9) | 40-50% | trail |
| 7 | `vwap_trend_pullback` | VWAP 趋势回调入场 | bars_above=10, pullback=touch | 45-55% | 1.5:1 |
| 8 | `ema_trend` | EMA 9/21/50 对齐 | fast=9, mid=21, slow=50, trail=EMA(9) | 40-50% | 1.5-2 |
| 15 | `trend_vwap_filter` | EMA 趋势 + VWAP 侧过滤 | ema=21, require_vwap_side=True | 40-50% | 1.5:1 |
| 19 | `mtf_trend` | 15min趋势 + 5min回调 | trend_tf=15min, entry_tf=5min, ema=21 | 40-50% | 1.5-2 |

> **注：#19 mtf_trend 的多周期数据**：采用内部聚合方式（与 T9 SwingTrend 相同模式），在 `on_bar()` 中将 5min bar 聚合为 15min bar 计算趋势。不需要修改 `HistoricalDataHandler` 或 `BacktestEngine`。

### 6.4 Liquidity 类（3个）

| # | ID | 核心逻辑 | 默认参数 | 预期 WR | 预期 RR |
|---|-----|---------|---------|---------|---------|
| 3 | `orb_fake_break` | OR 假突破反转 | or=15min, reject=2bars, tp=OR中点 | 45-55% | 1:1 |
| 11 | `equal_high_sweep` | 等高/低点扫单反转 | lookback=50, tolerance=0.1%, reject=3 | 40-50% | 1.5:1 |
| 12 | `pdh_sweep` | 前日高低扫单 | reject=pin_bar/engulfing | 40-50% | 1.5:1 |

### 6.5 Baseline 对照组（3个）

| # | ID | 来源 | 说明 |
|---|-----|------|------|
| 21 | `baseline_swing_revert` | T3 | BB+RSI 均值回归，现有代码不动 |
| 22 | `baseline_trend_cont` | T7 | 尾盘趋势延续，现有代码不动 |
| 23 | `baseline_swing_trend` | T9 | EMA 状态机，现有代码不动 |

---

## 7. 批量回测系统

### 7.1 BacktestResult 数据结构

```python
@dataclass
class BacktestResult:
    strategy_id: str
    mechanism: str              # breakout / mean_reversion / trend / liquidity / hybrid
    symbol: str
    timeframe: str
    start: str
    end: str
    # 核心指标
    total_return: float
    annualized_return: float
    sharpe_ratio: float
    max_drawdown: float
    win_rate: float
    profit_factor: float
    expectancy: float           # (WR × avg_win) - (LR × avg_loss)，R 单位
    calmar_ratio: float         # 年化 / MDD
    total_trades: int
    avg_trade_pnl: float
    # 诊断指标
    max_consecutive_losses: int
    avg_holding_bars: float
    trade_frequency: float      # 日均交易次数
    # 原始数据
    equity_curve: list[float]
    daily_returns: list[float]
    trade_list: list[dict]
```

### 7.2 BatchRunner

- 输入：策略列表（或全部）、标的列表、日期区间
- 逻辑：遍历策略 × 标的，对每组调用现有 `BacktestEngine`
- 输出：`list[BacktestResult]`，序列化为 JSON

```bash
# 全部 23 策略 × SPY+QQQ × 6年
python -m factory.batch_runner --symbols SPY,QQQ --start 2020-03-01

# 只跑突破类
python -m factory.batch_runner --symbols SPY --mechanism breakout

# 指定策略
python -m factory.batch_runner --symbols SPY --strategies orb_basic,orb_volume
```

### 7.3 预估运行时间

单策略 × 单标的 × 6年5min数据 ≈ 30秒。23策略 × 2标的 = 46次 ≈ 23分钟。

---

## 8. 筛选系统

### 8.1 三层筛选

**Layer 1 — 硬性门槛**（不通过 = 淘汰）：
- `total_trades >= 100`
- `sharpe_ratio > 1.0`
- `max_drawdown < 25%`

**Layer 2 — 质量筛选**（通过 = 候选）：
- `expectancy > 0.2R`
- `profit_factor > 1.3`
- `calmar_ratio > 0.5`

**Layer 3 — 过拟合检测**（标记，不自动淘汰）：
- `win_rate > 85% AND sharpe > 3.0` → FLAG: overfitting_high_performance
- `trades < 200 AND sharpe > 2.0` → FLAG: low_sample_high_performance
- `IS_sharpe / OOS_sharpe > 2.0` → FLAG: walk_forward_decay

### 8.2 Walk-Forward 验证

6 年数据分 3 个滚动窗口：

| 窗口 | 训练集 | 测试集 |
|------|--------|--------|
| W1 | 2020-03 ~ 2022-03 | 2022-03 ~ 2023-03 |
| W2 | 2021-03 ~ 2023-03 | 2023-03 ~ 2024-03 |
| W3 | 2022-03 ~ 2024-03 | 2024-03 ~ 2025-03 |

- OOS Sharpe = 3 个测试窗口的平均 Sharpe
- IS/OOS ratio = 平均训练 Sharpe / 平均测试 Sharpe
- ratio > 2.0 → 过拟合嫌疑

### 8.3 ScreeningResult

```python
@dataclass
class ScreeningResult:
    strategy_id: str
    symbol: str
    status: str                 # "PASS" / "FAIL" / "FLAG"
    rank: int
    scores: dict                # {sharpe, expectancy, calmar, ...}
    flags: list[str]
    oos_sharpe: float
    is_oos_ratio: float
```

---

## 9. 组合构建

### 9.1 流程

1. 计算所有 PASS 策略之间的日收益相关性矩阵
2. 贪心选择：最高 Sharpe 起步，逐个加入相关性 < 0.3 的策略
3. 约束：3-5 个策略，覆盖至少 2 种机制
4. 等权分配（后续可升级为风险平价）
5. 计算组合级别 Sharpe / MDD / 年化

### 9.2 PortfolioResult

```python
@dataclass
class PortfolioResult:
    strategies: list[str]
    weights: dict[str, float]
    mechanisms: list[str]
    correlation_matrix: dict
    combined_sharpe: float
    combined_mdd: float
    combined_annual_return: float
```

---

## 10. 报告输出

输出到 `results/factory/` 目录：

| 文件 | 内容 |
|------|------|
| `summary_table.csv` | 23策略 × N标的，全部指标 + 排名 + 状态 |
| `screening_report.txt` | 筛选详情：通过/失败/标记原因 |
| `equity_comparison.png` | 所有 PASS 策略权益曲线叠加对比 |
| `correlation_matrix.png` | 策略间相关性热力图 |
| `portfolio_result.csv` | 最终组合：策略/权重/组合绩效 |
| `walk_forward.csv` | IS vs OOS 对比 |

---

## 11. 迁移路径

### 从工厂到实盘

```
策略工厂 PASS（SPY/QQQ 6年回测）
    ↓
MNQ/MES 确认回测（14个月，验证可迁移性）
    ↓ Sharpe/MDD/Expectancy 仍达标
复制到 strategies/ + 注册到 run_live.py
    ↓
Paper Trading 2 周验证
    ↓ 无故障 + PnL 与回测一致
实盘上线
```

### 现有系统处理

| 策略 | 处理 |
|------|------|
| T1 ORB / T2 VWAP | 继续 Paper，同时 orb_basic / vwap_reversion 在工厂独立评估 |
| T3 / T7 / T9 | 继续 Paper，作为 baseline 参与工厂排名对比 |
| T4 VIX / T5 TM / T6 H52W / T8 VRS | 从日内体系移除，保留代码，继续独立运行 |

---

## 12. 策略 YAML 配置规范

工厂策略的 YAML 配置统一放在 `config/factory/` 目录下。`batch_runner.py` 使用自己的配置加载器（与 `run_backtest.py:load_strategy_config()` 相同的扁平化逻辑，但路径指向 `config/factory/`）。

### 示例：config/factory/orb_basic.yaml

```yaml
# --- 策略元数据 ---
strategy:
  strategy_id: orb_basic
  mechanism: breakout
  symbols: ["SPY"]            # 默认标的（batch_runner 可覆盖）
  timeframe: "5min"

# --- MechanismBase 通用参数 ---
regime:
  enabled: true
  allowed_regimes: ["TRENDING_UP", "TRENDING_DOWN", "HIGH_VOL"]  # 回归类用 RANGING

session:
  time_start: "09:45"
  time_end: "11:00"
  force_close_time: "15:45"

# --- BreakoutBase 参数 ---
breakout:
  tp_ratio: 2.0               # 止盈 = 2R
  sl_ratio: 1.0               # 止损 = 1R（默认）
  trail_type: "none"           # none / ema_trail / atr_trail

# --- 策略特有参数 ---
orb:
  or_minutes: 15               # 开盘区间时长
  require_close_break: true    # 收盘价突破（非影线）
```

所有 YAML 子节点在加载时扁平化为单个 dict（与现有模式一致）。

---

## 13. 策略注册表 API

`factory/registry.py` 提供策略发现和管理：

```python
class StrategyRegistry:
    @staticmethod
    def discover() -> dict[str, StrategyInfo]:
        """
        扫描 strategies/factory/ 下所有 .py 文件，
        查找继承 MechanismBase 的类，读取其 strategy_id 属性。
        返回 {strategy_id: StrategyInfo}。

        实现方式：importlib 动态导入 + inspect 查找子类。
        """

    @staticmethod
    def register_baseline(strategy_id: str, cls, config_path: str):
        """手动注册 baseline 策略（T3/T7/T9），它们不在 factory/ 目录"""

    def get(self, strategy_id: str) -> StrategyInfo
    def list_by_mechanism(self, mechanism: str) -> list[StrategyInfo]
    def list_all(self) -> list[StrategyInfo]

@dataclass
class StrategyInfo:
    strategy_id: str
    class_ref: type             # 策略类引用
    config_path: str            # YAML 配置文件路径
    mechanism: str              # breakout / mean_reversion / trend / liquidity / hybrid
    is_baseline: bool           # 是否为现有策略 baseline
```

数据类 `BacktestResult`、`ScreeningResult`、`PortfolioResult` 定义在 `factory/` 目录内各自的模块中（不放入 `core/`，因为它们是工厂系统特有的数据结构）。

---

## 14. 数据可用性 & Walk-Forward 说明

### 回测数据确认

| 标的 | 周期 | 范围 | 行数 | 状态 |
|------|------|------|------|------|
| SPY 5min | 5min | 2020-03 ~ 2026-03 | ~117k | ✅ 已有 |
| QQQ 5min | 5min | 2020-03 ~ 2026-03 | ~117k | ✅ 已有 |
| SPY 15min | 15min | 2020-03 ~ 2026-03 | ~39k | ✅ 已有（mtf_trend 聚合用） |
| SPY 1day | 日线 | 2014 ~ 2026 | ~2934 | ✅ 已有（Regime 计算用） |

### Walk-Forward 窗口设计

W1-W3 覆盖 2020-03 ~ 2025-03。剩余的 2025-03 ~ 2026-03（约1年数据）**有意保留为最终验证集**（Final Holdout），不参与任何训练或测试窗口。通过 W1-W3 筛选的策略，最后用 Holdout 做一次最终确认。

---

## 15. 开发阶段

| 阶段 | 内容 | 测试要求 | 依赖 |
|------|------|---------|------|
| P1 | indicators.py + MechanismBase + 5个机制基类 | 每个基类的钩子方法 + regime/time/EOD 逻辑单元测试 | 无 |
| P2a | 先实现 5-8 个策略（每种机制 1-2 个代表） + YAML | 每个策略至少 5 个测试（信号生成、过滤、出场） | P1 |
| P3a | factory/registry + batch_runner（MVP） | 端到端：5 策略 × SPY 跑通 | P2a |
| P4a | factory/screener（筛选+排名，先不含 WF） | 筛选逻辑单元测试 | P3a |
| **检查点** | **用 5-8 个策略验证全流程** | **确认架构无问题后再扩展** | P4a |
| P2b | 补齐剩余 15-18 个策略 + YAML | 同 P2a 标准 | 检查点通过 |
| P4b | screener 增加 Walk-Forward 验证 | WF 窗口逻辑测试 | P2b |
| P5 | factory/portfolio_builder + report | 组合构建 + 报告生成测试 | P4b |
| P6 | 全流程端到端运行 + 首次完整筛选 | 23策略 × SPY+QQQ 全量运行 | P5 |
