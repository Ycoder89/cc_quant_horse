# 策略扩充与风控优化设计文档

**日期**：2026-04-05
**作者**：cc_quant_horse
**状态**：已批准
**背景**：Paper Trading 14天完成，实盘切换前串行完成三项改进后再上实盘

---

## 一、目标与范围

### 目标

Paper Trading 14天已达标（2026-04-04），但优先"扩充后再上实盘"。三项改进完成并通过 5 天 Paper 验证后切实盘。

### 三项改进（串行执行）

| Step | 内容 | 技术复杂度 | 预计耗时 |
|------|------|-----------|---------|
| Step 1 | T7 标的切换：MES 1min → TSLA 5min | 极低（仅改 run_all.py 1 行） | 周一-二 |
| Step 2 | T10 新增：TrendCont × AMD 5min | 低（新建 yaml + 2处注册） | 周三 |
| Step 3 | T5/T6 MDD 收紧：risk_swing 1.0%→0.7% | 低（1行 yaml + 回测验证） | 周四-五 |

### 不在范围内

- 1H 工厂策略上线（momentum_open_only × TSLA）
- 实盘切换操作本身（另立计划）
- advisory 系统（已迁移至独立项目）

---

## 二、Step 1：T7 标的切换（MES 1min → TSLA 5min）

### 背景

策略工厂扫描（2026-03-28）结论：TrendContinuation × TSLA 5min = Sharpe 0.987（回测），
远优于 MES 1min 的 Sharpe -0.18（历史数据不足21笔）。

### 已有基础

工厂扫描期间已创建：
- `config/strategies/trend_continuation_tsla_5min.yaml` ✅
- `run_live.py` 注册表条目 `trend_continuation_tsla` ✅

### 唯一改动

**文件**：`run_all.py` 第 33 行

```python
# 改前
(7, "trend_continuation", ["--symbol", "MES"]),

# 改后
(7, "trend_continuation_tsla", []),   # TSLA 5min，标的从 config 读取
```

### 风控确认

MES（期货）→ TSLA（股票），合约规格路径切换：

| 项目 | MES | TSLA |
|------|-----|------|
| 合约类型 | 期货（`FUT`） | 股票（`STK`） |
| 风控规格 | `contract_specs.MES`（max 2手） | `contract_specs.STOCK_DEFAULT`（max_notional $10,000） |
| 当前股价 | — | ~$250，max_notional $10k → 约 40 股 |
| 风险敞口 | 2手 × $5/点 × ~30点止损 ≈ $300 | 40股 × ~$7.5止损（3%) ≈ $300 |

风险敞口量级相当，不需要额外调整。

### 验证标准

- `run_sim_live.py --strategy trend_continuation_tsla` 能正常回放
- Paper 首日启动时 T7 日志出现 `[trend_cont_tsla_5min]` 字样
- 5天内至少触发 1 次信号（14:30 ET TSLA 有趋势日）

---

## 三、Step 2：T10 新增（TrendCont × AMD 5min）

### 背景

工厂扫描：TrendContinuation × AMD 5min = Sharpe 0.818，与 T7 TSLA 低相关（同策略不同标的，
相关性取决于 TSLA/AMD 的 Beta 差异）。AMD 已在 `settings.yaml` 股票池中。

### 需要创建的文件

**1. 新建配置文件** `config/strategies/trend_continuation_amd_5min.yaml`

```yaml
# 尾盘趋势延续策略 — AMD 5min 版（T10）
# 工厂扫描 Sharpe=0.818（TrendCont baseline × AMD 5min）
# 参数与 TSLA 版完全相同，仅标的不同

strategy:
  name: "trend_continuation_amd"
  symbols: ["AMD"]
  timeframe: "5min"
  enabled: true

entry:
  entry_time: "14:30"
  entry_deadline: "15:00"
  long_only: false
  min_vwap_dev: 0.1

trend:
  day_range_atr_mult: 1.0
  atr_lookback: 5

exit:
  stop_atr_mult: 0.3

filters:
  regime_filter_enabled: true
  regime_skip_regimes:
    - "RANGING"
    - "PANIC"
```

**2. `run_live.py` 注册表新增**

```python
"trend_continuation_amd": {
    "module":       "strategies.trend_continuation",
    "cls":          "TrendContinuationStrategy",
    "config_file":  "config/strategies/trend_continuation_amd_5min.yaml",
    "symbols_from": "config",
    "timeframe":    "5min",
},
```

**3. `run_all.py` TERMINALS 新增 T10**

```python
(10, "trend_continuation_amd", []),
```

### 数据要求

AMD 5min 数据需在系统中存在。可用以下命令检查并补充：

```bash
python run_download.py --type stocks --symbols AMD --bar-sizes "5 mins" "1 day"
```

### 验证标准

- T10 启动时日志出现 `[trend_cont_amd_5min]` 字样
- `run_all.py` 启动输出显示 10 个终端（T1-T10）
- 5天 Paper 内 AMD 至少触发 1 次信号

---

## 四、Step 3：T5/T6 MDD 收紧

### 背景

T5 TrendMomentum（MDD 12.84%）和 T6 High52W（MDD 11.55%）是组合中 MDD 最高的两个策略，
长期回测含 2026Q1 熊市拖累。目标：将 MDD 压缩至 ~8-9%，年化收益等比缩减可接受。

### 改动

**文件**：`config/risk.yaml`

```yaml
# 改前
risk_swing:
  max_risk_per_trade: 0.010     # 1.0%

# 改后
risk_swing:
  max_risk_per_trade: 0.007     # 0.7%（预期 MDD ~9%，收益同比下调 ~30%）
```

一行改动同时作用于 T5（TrendMomentum）和 T6（High52W），不涉及策略代码。

### 回测验证（改动前必须执行）

```bash
# T5 TrendMomentum 2021-2026 回测（--is-stocks 使用股票数据库，--allow-overnight 允许隔夜，--risk-profile swing 使用中线风险配置）
python run_backtest.py --strategy trend_momentum --start 2021-01-01 --end 2026-01-01 \
    --is-stocks --allow-overnight --risk-profile swing

# T6 High52W 2021-2026 回测
python run_backtest.py --strategy high_52w --start 2021-01-01 --end 2026-01-01 \
    --is-stocks --allow-overnight --risk-profile swing
```

预期结果：

| 指标 | 原值（1.0%） | 预期（0.7%） | 判断 |
|------|------------|------------|------|
| T5 年化 | +1.25% | ~+0.88% | 接受（等比缩减） |
| T5 MDD | 12.84% | ~9.0% | 目标达成 |
| T6 年化 | +1.24% | ~+0.87% | 接受 |
| T6 MDD | 11.55% | ~8.1% | 目标达成 |

如回测显示 MDD 降幅不足（>10%），考虑进一步降至 0.006（0.6%）。

### 验证标准

- 回测 MDD < 10%（两个策略均达标）
- 收益缩减比例与风险缩减比例大致对应（非异常，即无策略逻辑 Bug）

---

## 五、10 终端 Paper Trading 验证（Week 2）

### 终端配置总览

| 终端 | 策略 | 标的 | 变化 |
|------|------|------|------|
| T1 | ORB TSLA long_only | TSLA 5min | 不变 |
| T2 | VWAP+Regime 过滤 | MES 1min | 不变 |
| T3 | SwingRevert SPY | SPY 15min | 不变 |
| T4 | VIX 恐慌回归 | SPY 日线 | 不变 |
| T5 | TrendMomentum v2 | 19只 1H | risk 1.0%→0.7% |
| T6 | High52W | 19只 1H | risk 1.0%→0.7% |
| T7 | TrendCont **TSLA** | TSLA **5min** | 标的切换 |
| T8 | VRS 三状态切换 | 5只 1H | 不变 |
| T9 | SwingTrend | MNQ 5min | 不变 |
| T10 | TrendCont **AMD** | AMD **5min** | 新增 |

### 5 天通过标准

| 检查项 | 通过标准 | 失败处理 |
|--------|---------|---------|
| 系统稳定性 | 5天零 P0 Bug，零 CRITICAL 未处理 | 按 Bug 修复流程，重置计时 |
| T7 TSLA | 至少 1 次成交记录 | 检查 AMD 5min 数据；检查 Regime 过滤是否过严 |
| T10 AMD | 至少 1 次成交记录 | 同上 |
| T5/T6 MDD | 日报 MDD 读数 < 10% | 考虑进一步降至 0.6% |
| 对账 | 所有终端对账无孤儿告警 | 手动平仓 + 检查 heartbeat 文件 |

**5天均通过 → 切实盘**

切换顺序：日内策略先切（T1/T2/T7/T9 → port 7496），中线策略（T5/T6/T8/T10）继续 Paper 2周再跟进。

---

## 六、文件改动总览

| 文件 | 操作 | 内容 |
|------|------|------|
| `run_all.py` | 修改第33行 + 新增T10 | T7 改用 trend_continuation_tsla；新增 T10 AMD |
| `run_live.py` | 新增注册表条目 + 修复集合 | trend_continuation_amd；`_INTRADAY_TIMEFRAMES` 加入 `"5min"` 和 `"15min"` |
| `config/strategies/trend_continuation_amd_5min.yaml` | 新建 | AMD 5min TrendCont 配置 |
| `config/risk.yaml` | 修改1行 | risk_swing.max_risk_per_trade: 0.010→0.007 |
| `run_sanity_check.py` | 更新trend_cont条目 + 新增AMD条目 | 覆盖新的 T7/T10 配置 |

**不需要改动的文件**：
- `strategies/trend_continuation.py`（策略代码标的无关）
- `config/strategies/trend_continuation_tsla_5min.yaml`（已存在）
- `run_live.py` 中 `trend_continuation_tsla` 条目（已存在）
- 所有测试文件（逻辑无变化）

### `_INTRADAY_TIMEFRAMES` 修复说明

`run_live.py` 第 504 行集合 `{"1min", "5mins", "15mins"}` 使用 IB 原始格式，但注册表中 T1/T7/T9/T10 的 timeframe 字段使用短格式 `"5min"`/`"15min"`（无 s）。

**为何 14 天 Paper 没有出问题**：T1 ORB、T7 TrendCont、T9 SwingTrend 均在策略层自身实现了 EOD 平仓逻辑（`15:55 ET` 策略内部发 SELL），不依赖 `trader.py` 的 `_force_close_all_positions`。空集合只是让 trader 层的 EOD 成为空操作，策略层的 EOD 仍正常工作。

**仍需修复的原因**：这是防御性措施——若策略内部 EOD 逻辑因某种 Bug 失效，trader 层的 EOD 应作为最后兜底。应将集合改为同时包含两种格式：

```python
# run_live.py 第 504 行
_INTRADAY_TIMEFRAMES = {"1min", "5min", "5mins", "15min", "15mins"}
```

### T8 VRS 受 Step 3 影响说明

`risk_swing.max_risk_per_trade` 同时影响 **T5、T6、T8** 三个策略（均使用 `--risk-profile swing`）。T8 VRS 的 Sharpe=2.19 / MDD=1.94% 在 `1.0%` 风险下已经很优秀，降至 `0.7%` 后预期 MDD ~1.36%，Sharpe 基本不变（VRS 是比率性质的指标，仓位等比缩减不影响 Sharpe）。设计决策：**接受 T8 同步缩减**，三个中线策略统一风险标准。

---

## 七、风险与回滚

| 风险 | 概率 | 缓解措施 |
|------|------|---------|
| T7 TSLA 合约规格错误 | 低 | run_sim_live 先验证；发现即回退到 MES 版 |
| T10 AMD 5min 数据缺失 | 低 | 启动前运行 run_download；缺数据则策略静默不报错 |
| T5/T6 MDD 非线性下降 | 低 | 先跑回测验证；异常则排查仓位计算逻辑 |
| 10终端启动冲突 | 低 | run_all.py 已有 5s 间隔保护；T10 加在末尾 |

**回滚方案**：
- T7 出问题 → `run_all.py` 第33行改回 `(7, "trend_continuation", ["--symbol", "MES"])`
- T10 出问题 → `run_all.py` 删除 T10 行，删除 AMD yaml
- T5/T6 MDD 异常 → `risk.yaml` 改回 `0.010`
