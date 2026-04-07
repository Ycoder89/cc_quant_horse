# 量化因子增强 + 金字塔加仓/分批止盈 — 设计文档

> 日期：2026-03-22（第41天）
> 状态：已批准，待实施
> 目标策略：TrendMomentum(19只)、High52W(19只)、VWAP+Regime(MES)

---

## 1. 背景与目标

### 1.1 现状

- 8个策略全部是"单笔进出"设计，无加仓/金字塔逻辑
- 风控层（`risk_manager.py` 第109行）主动拦截同向信号
- Portfolio 只记录净持仓，不支持分笔追踪
- 量化因子使用偏基础：ATR(6/8策略)、EMA/RSI/ADX(2-3个)；无 MACD、OBV、Volume Profile

### 1.2 目标

1. **因子增强**：通过新增量化因子过滤，提高入场质量（减少假信号）
2. **金字塔加仓**：递减模式分批建仓，趋势确认后逐步加码
3. **分批止盈联动**：加仓后分批止盈，保护已有利润

### 1.3 约束

- 因子研究阶段不修改生产代码（`strategies/` 目录）
- 金字塔改造向后兼容（默认关闭，不影响现有策略）
- 所有参数从 YAML 配置读取
- **不修改 `core/events.py` 中 SignalEvent 的字段**（CLAUDE.md 第6条）
- 金字塔状态管理下沉到 RiskManager 内部，策略层保持纯净
- 因子回测采用 70/30 时间划分做样本外验证，防止过拟合

---

## 2. 阶段一：量化因子增强

### 2.1 研究脚本架构

文件：`research/run_factor_study.py`

通过**`entry_filter` callable 注入**方式，在策略入场决策点插入因子过滤，不修改生产代码：

```python
class FactorFilter:
    """因子过滤器基类"""
    def should_allow_entry(self, bars, symbol, side) -> bool: ...

# 注入方式：给策略实例设置 entry_filter，在 _try_entry() 内部调用
# 不覆写 on_bar()（避免破坏日线聚合/状态机等内部逻辑）
def inject_filters(strategy, filters):
    original_emit = strategy.emit_signal
    def filtered_emit(signal):
        for f in filters:
            if not f.should_allow_entry(strategy._bars.get(signal.symbol, []),
                                         signal.symbol, signal.side):
                return  # 因子拦截，不发送信号
        original_emit(signal)
    strategy.emit_signal = filtered_emit
```

**关键设计决策**：在 `emit_signal()` 层拦截（而非覆写 `on_bar()`），确保策略内部状态机（日线聚合、pending entry、pullback确认等）正常运行，只是最终出信号时被因子过滤。

**样本外验证**：所有因子回测采用 70/30 时间划分（前70%训练、后30%验证），成功标准需在 OOS 区间也达标。

### 2.2 九个因子定义

#### A类：成交量/流动性因子

**A1. VolumeBreakoutFilter（成交量突破确认）**
- 条件：入场bar的 volume > SMA(volume, 20) × vol_mult
- 参数：vol_mult = [1.2, 1.5, 2.0]
- 适用：TM、H52W
- 原理：趋势启动时成交量应放大，低量突破多为假突破

**A2. OBVDivergenceFilter（OBV背离检测）**
- 条件：价格创N日新高但OBV未创N日新高 → 拦截入场
- 参数：lookback = [10, 20]
- 适用：TM、H52W
- 原理：价涨量缩=动能衰竭

**A3. VolumeWeightedZFilter（成交量加权Z-score）**
- 条件：用volume加权的VWAP标准差替代简单标准差
- 适用：仅VWAP
- 原理：高成交量时段的偏离更有意义

#### B类：动量/趋势强度因子

**B1. MACDConfirmFilter（MACD柱状图确认）**
- 条件：入场时 MACD histogram > 0（多头）
- 参数：fast=12, slow=26, signal=9
- 适用：仅TM
- 原理：EMA金叉+MACD确认=双重动量验证

**B2. RSIRangeFilter（RSI区间过滤）**
- 条件：入场时 RSI(14) 在 [rsi_low, rsi_high] 内
- 参数：rsi_low=[35,40], rsi_high=[65,70]
- 适用：TM、H52W
- 原理：避免超买追高或超卖抄底

#### C类：波动率结构因子

**C1. ATRSqueezeFilter（ATR收缩扩张）**
- 条件：ATR(5)/ATR(20) < squeeze_threshold 标记压缩；反弹超过ATR(20)时确认
- 参数：squeeze_threshold = [0.7, 0.8]
- 适用：TM、H52W
- 原理：波动率压缩后扩张=趋势起点

**C2. KeltnerSqueezeFilter（Keltner Channel Squeeze）**
- 条件：BB上轨 < KC上轨 AND BB下轨 > KC下轨 → squeeze；释放时确认
- 参数：KC期数=20, KC倍数=1.5
- 适用：TM、H52W
- 原理：BB在KC内=极低波动率压缩

#### D类：多周期确认因子

**D1. WeeklyTrendFilter（周线趋势确认）**
- 条件：周线 EMA(8) > EMA(21) → 只允许做多
- 适用：TM、H52W
- 原理：周线趋势向上时入场胜率更高

**D2. ATRRatioFilter（高低ATR比）**
- 条件：ATR(5)/ATR(50) > ratio_threshold → 趋势加速
- 参数：ratio_threshold = [1.0, 1.2, 1.5]
- 适用：TM、H52W
- 原理：短ATR>长ATR说明波动扩大

### 2.3 因子×策略适用矩阵

| 因子 | TM | H52W | VWAP |
|------|:--:|:----:|:----:|
| A1 成交量突破 | ✅ | ✅ | ❌ |
| A2 OBV背离 | ✅ | ✅ | ❌ |
| A3 成交量加权Z | ❌ | ❌ | ✅ |
| B1 MACD确认 | ✅ | ❌ | ❌ |
| B2 RSI区间 | ✅ | ✅ | ❌ |
| C1 ATR收缩扩张 | ✅ | ✅ | ❌ |
| C2 Keltner Squeeze | ✅ | ✅ | ❌ |
| D1 周线趋势 | ✅ | ✅ | ❌ |
| D2 高低ATR比 | ✅ | ✅ | ❌ |

---

## 3. 阶段二：金字塔加仓 + 分批止盈

### 3.1 事件层：不修改 `core/events.py`

**不新增 SignalEvent 字段**（遵守 CLAUDE.md 第6条）。金字塔状态完全由 RiskManager 内部管理。

策略仍然只调用 `self.emit_signal()`，发送标准 SignalEvent。RiskManager 收到同向信号后，根据内部金字塔状态表决定是拦截还是作为加仓处理。

### 3.2 风控层改动（`risk/risk_manager.py`）

新增内部状态表 `_pyramid_state: dict[str, PyramidState]`：

```python
@dataclass
class PyramidState:
    level: int = 0              # 当前已建仓笔数
    entries: list = field(...)  # 各笔进价/手数
    first_entry_price: float = 0.0

# 同向信号拦截改为双重检查：
if existing_pos != 0 and signal.side == existing_side:
    # 检查1：配置开关 + 策略白名单
    if not (self._config.pyramiding.enabled
            and signal.strategy in self._config.pyramiding.allowed_strategies):
        block()  # 不在白名单，保持现有拦截行为
        return
    # 检查2：风控内部状态确认
    if not self._pyramiding_allowed(signal.symbol):
        block()
        return
    qty = self._calculate_pyramid_qty(signal.symbol)
    if qty > 0: emit_order(qty)
```

`_pyramiding_allowed()` 检查：
1. `pyramid_state.level < max_pyramids`
2. 总仓位 ≤ `max_pyramid_position_pct`
3. 已有仓位浮盈 > min_profit_atr × ATR（默认0.5×ATR，非仅>0）

`_calculate_pyramid_qty()` 递减逻辑：
- 第1笔（首仓）：50% × 总风险预算 / 止损距离
- 第2笔（加仓1）：30% × 总风险预算 / 止损距离
- 第3笔（加仓2）：20% × 总风险预算 / 止损距离

### 3.3 Portfolio 分笔追踪（`core/portfolio.py` + `backtest/portfolio.py`）

`PositionEntry` 定义在 `core/portfolio.py`（与 `Position` 并列，回测和实盘共用）：

```python
@dataclass
class PositionEntry:
    level: int           # 0=首仓, 1=加仓1, 2=加仓2
    quantity: int
    entry_price: float
    stop_loss: float
    timestamp: datetime
```

`Position` 新增可选字段 `entries: list[PositionEntry]`。现有 `avg_price`/`quantity` 不变。

### 3.4 策略层加仓触发条件

**TrendMomentum**：
- 首仓(0)：现有逻辑（EMA金叉 + ADX≥20 + 1H回踩）
- 加仓1(1)：浮盈 > 1×ATR + 价格创持仓期新高 + 成交量确认
- 加仓2(2)：浮盈 > 2×ATR + ADX仍上升

**High52W**：
- 首仓(0)：现有逻辑（52W新高 + 1H回踩）
- 加仓1(1)：浮盈 > 1×ATR + 再次创新高
- 加仓2(2)：浮盈 > 2×ATR + 20DMA已上移

**VWAP**（最多2笔）：
- 首仓(0)：现有逻辑（Z-score ≥ z_entry）
- 加仓1(1)：Z-score进一步扩大到 z_entry + 0.5

### 3.5 分批止盈联动

**基准价格**：所有止盈目标以**首仓入场价（first_entry_price）**为基准计算。

```
首仓建立（50%预算 = X手）：
  止损 = first_entry - atr_mult × ATR
  正常运行（与现有相同）

加仓1触发后（+30%预算 = Y手，总持仓 X+Y 手）：
  止盈目标1 = first_entry + 1.5×ATR → 平 (X+Y) 的 50% 手数
  止损上移至加权平均成本（breakeven）

加仓2触发后（+20%预算 = Z手，总持仓 X+Y+Z-已平 手）：
  止盈目标2 = first_entry + 3.0×ATR → 平当前持仓的 60%
  剩余持仓：追踪止损（20DMA或2×ATR trailing，取较近者）

未触发加仓时：
  行为与现有完全相同（单笔进出）

注：所有"平N%"均指平仓时点的实际持仓手数的百分比（向下取整到整手）
```

### 3.6 配置结构（`config/risk.yaml` 新增节）

```yaml
pyramiding:
  enabled: false                    # 默认关闭（安全）
  allowed_strategies: []            # 白名单（空=全部禁止）
  max_pyramids: 3
  mode: "decreasing"               # "equal" / "decreasing"
  weights: [0.50, 0.30, 0.20]
  max_pyramid_position_pct: 0.30   # 开启金字塔时覆盖 max_position_pct
  min_profit_atr: 0.5              # 浮盈 > 0.5×ATR 才允许加仓
  partial_tp:
    enabled: true
    levels:
      - at_atr_mult: 1.5
        close_pct: 0.50            # 平当前持仓的50%
        move_stop: "breakeven"
      - at_atr_mult: 3.0
        close_pct: 0.60            # 平当前持仓的60%
        trailing: "20dma"
```

**优先级关系**：`max_pyramid_position_pct` 仅在 `pyramiding.enabled=true` 且策略在白名单时生效，否则使用 `max_position_pct`。

---

## 4. 回测计划

### 4.1 因子研究（Phase 1）

| 实验 | 策略 | 因子 | 参数档数 |
|------|------|------|---------|
| F1-F4 | TM(19只) | vol/obv/macd/rsi 单独 | 2-3档×4 |
| F5-F8 | H52W(19只) | vol/obv/rsi 单独 | 2-3档×3 |
| F9 | VWAP(MES) | vol_weighted_z | 1档 |
| F10-F13 | TM/H52W | C1-C2/D1-D2 单独 | 2档×4 |
| F14-F16 | TM/H52W/VWAP | 最佳因子组合 | top 2-3 |

### 4.2 金字塔研究（Phase 2）

| 实验 | 策略 | 配置 |
|------|------|------|
| P1 | TM(19只) | 金字塔（无因子） |
| P2 | H52W(19只) | 金字塔（无因子） |
| P3 | VWAP(MES) | 金字塔（2笔） |
| P4-P6 | TM/H52W/VWAP | 最佳因子+金字塔 |

### 4.3 成功标准

| 指标 | 因子增强达标 | 金字塔达标 |
|------|------------|-----------|
| 年化 | ≥ 基准（IS和OOS均需达标） | ≥ 基准 +0.5pp |
| MDD | ≤ 基准×0.85 | ≤ 基准×1.2 |
| 胜率 | ≥ 基准 +2pp | ≥ 基准 -3pp |
| 笔数 | ≥ max(基准×0.5, 30) | ≥ 基准 |
| PF | ≥ 基准 | ≥ 基准 |
| OOS验证 | OOS表现 ≥ IS的70% | — |

**样本划分**：TM/H52W(2021-2026) → IS=2021-2024.6, OOS=2024.7-2026.3；VWAP(2025.02-2026.03) → IS=前70%, OOS=后30%

### 4.4 决策规则

- 单因子 ≥3项达标 → 纳入最佳组合
- 最佳组合 pass → 合并到策略代码
- 因子+金字塔 > 纯因子 > 基准 → 全部采纳
- 金字塔无提升 → 只采纳因子，金字塔代码保留但关闭

---

## 5. 交付物

| 文件 | 内容 |
|------|------|
| `research/run_factor_study.py` | 因子回测框架 |
| `research/run_pyramid_study.py` | 金字塔回测框架 |
| `research/factor_reports/` | CSV结果 + 对比表 |
| `PROGRESS.md` 更新 | 第41天结果记录 |
