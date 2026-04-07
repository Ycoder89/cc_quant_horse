# 日内组合重构设计文档

**日期**：2026-03-28
**状态**：已批准，待实施
**背景**：策略工厂500+组合扫描完成，发现1H工厂策略Sharpe远超现有中线策略；趁Paper Trading完成窗口，将中线终端全部替换为高Sharpe日内策略。

---

## 一、设计目标

- **关闭所有中线策略**：T1 ORB、T3 SwingRevert、T4 VIX、T5 TrendMomentum、T6 High52W、T8 VRS
- **保留最强日内策略**：T2 VWAP MES、T9 SwingTrend MNQ
- **新增3个工厂日内策略**：从500+组合扫描中取Sharpe最优
- **升级T7**：TrendContinuation 标的从 MES → TSLA（Sharpe 从低到0.99）

最终结果：6个全日内终端，平均Sharpe显著高于现有9终端加权水平。

---

## 二、新终端布局（目标状态）

| 编号 | 策略类 | 标的 | 周期 | 回测Sharpe | 来源 | 行动 |
|------|--------|------|------|-----------|------|------|
| T2  | VWAP+Regime过滤 | MES  | 1min | —    | 现有策略 | ✅ 保留不变 |
| T7' | TrendContinuation | TSLA | 5min | 0.99 | 现有策略换标的 | 🔄 改YAML配置 |
| T9  | SwingTrend（多空） | MNQ  | 5min | —    | 现有策略 | ✅ 保留不变 |
| T10 | momentum_open_only | TSLA | 1H   | 1.52 | 工厂策略 | 🆕 新部署 |
| T11 | breakout_retest    | NVDA | 1H   | 1.22 | 工厂策略 | 🆕 新部署 |
| T12 | trend_vwap_filter  | NVDA | 1H   | 1.01 | 工厂策略 | 🆕 新部署 |

**关闭**：T1、T3、T4、T5、T6、T8

### 标的分布
- **期货**：MES（T2）、MNQ（T9）→ 税务优待（60/40规则），无PDT限制
- **个股**：TSLA（T7'/T10）、NVDA（T11/T12）→ 高beta，日内机会多
- **相关性**：MES/MNQ与个股历史相关性 < 0.3；TSLA与NVDA < 0.6

### 1H策略为何仍是"日内"
工厂所有策略继承自 `MechanismBase`（`strategies/bases/mechanism_base.py`），该基类在每个交易日 `eod_exit_time`（默认15:55 ET）强制平仓。1H是信号生成周期，不是持仓时间。

---

## 三、滚动替换时间线

```
2026-03-28（第10日，今天）
│
├─ 立即准备（代码/配置）：
│   ① 创建 config/factory/momentum_open_only_tsla_1h.yaml
│   ② 创建 config/factory/breakout_retest_nvda_1h.yaml
│   ③ 创建 config/factory/trend_vwap_filter_nvda_1h.yaml
│   ④ 修改 T7 配置：symbol MES→TSLA，timeframe 1min→5min
│   ⑤ 回测验证新配置（确认Sharpe与扫描结果一致）
│   ⑥ 确认 MechanismBase EOD平仓对1H bar正确触发
│
├─ 第11-14日（2026-03-31 ~ 04-03）：
│   • 关闭 T3/T4（贡献最小；T4已处于待机状态，关闭前确认无持仓）
│   • 启动 T10/T11/T12 Paper Trading（新终端开始积累验证天数）
│   • T1/T2/T5/T6/T7/T8/T9 照常运行（原14天目标不影响）
│   注意：T3 SPY 15min可能有隔夜持仓，等自然平仓后再关闭（超时边界：若持仓超过1个交易日仍未平，手动强制平仓后关闭）
│
├─ 第14日（2026-04-04）：原9终端Paper验证完成
│   • 关闭 T1/T5/T6/T8（确认无持仓后关闭）
│   • 停止 T7 MES版，启动 T7' TSLA版
│   • T2/T9 继续运行（无需重启）
│
└─ 2026-04-07+：实盘切换（条件达成后）
    • 期货日内先切：T2 MES + T9 MNQ → port 7496
    • 个股日内（T7'/T10/T11/T12）：确认PDT规则后跟进
    • 切换顺序与原计划一致
```

---

## 四、技术改动清单

### P0 — YAML配置（无需写新代码）

**新建** `config/factory/momentum_open_only_tsla_1h.yaml`：
- strategy_class: `MomentumOpenOnly`
- symbol: TSLA, timeframe: 1H
- 关键参数参照工厂扫描最优值

**新建** `config/factory/breakout_retest_nvda_1h.yaml`：
- strategy_class: `BreakoutRetest`
- symbol: NVDA, timeframe: 1H

**新建** `config/factory/trend_vwap_filter_nvda_1h.yaml`：
- strategy_class: `TrendVwapFilter`
- symbol: NVDA, timeframe: 1H

**新建** `config/strategies/trend_continuation_tsla_5min.yaml`（T7'专用，不修改baseline）：
- strategy_class: `TrendContinuationStrategy`（复用现有T7策略类）
- symbol: TSLA，timeframe: 5min
- 其余风控参数与原T7 MES版保持一致

### P1 — 启动脚本

**修改** `run_all.py`：
- 移除：T1 ORB、T3 SwingRevert、T4 VIX、T5 TrendMomentum、T6 High52W、T8 VRS
- 修改：T7 配置路径指向新yaml
- 新增：T10/T11/T12 三个终端

**修改** `start_terminals.bat`：对应终端数量从9→6

### P2 — 验证

- 用现有回测引擎（`BacktestEngine`）跑一遍T10/T11/T12新配置
- 确认Sharpe与扫描结果一致（允许±0.1偏差）
- 检查 `MechanismBase.eod_exit_time` 对1H timeframe的触发逻辑

### 不需要做的

- ❌ 不写新策略代码（`strategies/factory/` 已全部存在）
- ❌ 不改 `core/` 任何接口
- ❌ 不改风控参数（新策略同属日内，沿用 `max_risk_per_trade: 0.5%`）
- ❌ 不另起独立Paper轮次（新终端滚动加入现有Paper环境）

---

## 五、风控参数确认

| 参数 | 值 | 适用策略 |
|------|-----|---------|
| max_risk_per_trade | 0.5% | T7'/T10/T11/T12（日内） |
| max_daily_loss | 6% | 所有终端共享 |
| max_trades_per_day | 6 | 每终端独立计数 |
| eod_exit_time | 15:55 ET | MechanismBase强制平仓 |

---

## 六、成功标准

- T10/T11/T12 Paper Trading ≥5个交易日无系统性错误
- T7' TSLA版回测Sharpe确认 ≥ 0.9
- 所有新终端EOD平仓正常触发（无隔夜持仓）
- 实盘切换后：新6终端组合加权Sharpe > 现有9终端加权水平

---

## 七、回测数据来源（参考）

扫描结果文件：
- `results/factory_final_1h/summary_table.csv`（1H最优）
- `results/factory_multi_stock/summary_table.csv`（5min多标的）

关键数字（来自工厂扫描）：
- `momentum_open_only × TSLA × 1H`：Sharpe=1.519，531笔，WR=50.8%，MDD=2.4%
- `breakout_retest × NVDA × 1H`：Sharpe=1.219，176笔，WR=60.8%，MDD=0.7%
- `trend_vwap_filter × NVDA × 1H`：Sharpe=1.006，347笔，WR=57.9%，MDD=1.5%
- `trend_continuation_baseline × TSLA × 5min`：Sharpe=0.987，63笔，WR=57.1%，MDD=1.8%
