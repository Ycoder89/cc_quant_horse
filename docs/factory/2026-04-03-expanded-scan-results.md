# 工厂扩展扫描结论报告（2026-04-03）

> **扫描日期**：2026-04-03（Paper Trading 第14日，收官日）
> **关联文件**：
> - `results/factory_master_ranking_2026-04-03.csv`（完整排名）
> - `results/factory_1h_expanded/walk_forward.csv`（WF 验证明细）
> - `results/factory_1h_expanded/screening_report.txt`（IS 筛选报告）
> - `results/factory_1h_longonly/screening_report.txt`（Long-only 参考）

---

## 执行摘要

| 维度 | 数据 |
|------|------|
| 扫描规模 | 35标的×20策略×1H_wf + 35标的×1H_full + 17标的×1H_longonly + 32标的×5min = **2737 组合** |
| 通过 IS 筛选 | **117 / 2001**（1H 合并，Sharpe ≥ 0.5, Trades ≥ 100, MDD ≤ 20%）|
| WF 验证（IS: 2024-01~2025-09 / OOS: 2025-09~2026-03）| 332 / 805 标记降级 |
| **真正 WF 稳健策略** | **3 个**（OOS Sharpe 正值且 ratio < 2.0）|
| 5min 扫描 | ✅ 完成（结果待追加合并）|

---

## 核心发现：WF 稳健策略（最高置信度）

> **OOS 期间背景**：2025-09-01 到 2026-03-13，包含 2026 年初关税冲击引发的大幅下跌，是极高难度的市场环境。在此环境下仍保持正 OOS Sharpe 的策略，稳健性极强。

### 🏆 TIER 1：立即 Paper Test 候选

| 策略 | IS Sharpe | OOS Sharpe | 备注 |
|------|-----------|------------|------|
| **AAPL × atr_breakout × 1H** | 1.296 | **1.952** | OOS 超越 IS！极强 |
| **COIN × atr_breakout × 1H** | 0.969 | **1.637** | OOS 超越 IS！极强 |
| **MU × atr_breakout × 1H** | 1.694 | **1.024** | OOS 正值，比率=1.65 |

**结论**：这 3 个策略在最困难的 OOS 期间（2025-09~2026-03）仍保持强劲表现，建议优先进入 Paper Testing。

#### AAPL × atr_breakout × 1H
- **WR** = 51.2%，**交易数** = 121，**MDD** = 1.1%
- **机制**：ATR 通道突破（双向）
- **OOS 改善原因假设**：AAPL 在下跌市场中有较强支撑，反弹突破信号效果好
- **上线注意**：`max_risk_per_trade = 0.5%`，1H 时间框架可能跨日持仓（需确认 `allow_overnight`）

#### COIN × atr_breakout × 1H
- **WR** = 47.5%，**交易数** = 139，**MDD** = 2.9%
- **机制**：ATR 通道突破（双向）
- **OOS 改善原因假设**：COIN 2025Q4 大涨后，2026Q1 高波动环境适合 ATR 突破
- **上线注意**：MDD 偏高（2.9%），初始仓位建议 0.5% 风险限额严格执行

#### MU × atr_breakout × 1H
- **WR** = 51.5%，**交易数** = 161（IS 期间），**MDD** = 1.1%
- **机制**：ATR 通道突破（双向）
- **OOS 改善原因假设**：MU（美光）为半导体周期股，趋势性强，突破信号可靠
- **特别说明**：`orb_volume × MU IS=1.879` 但 OOS=-1.638，证明高 IS Sharpe 不等于稳健

---

### ⚠️ TIER 2：WF 警告，有条件考虑

| 策略 | IS Sharpe | OOS Sharpe | ratio | 备注 |
|------|-----------|------------|-------|------|
| mtf_trend × META × 1H | 1.133 | 0.361 | 3.14 | OOS 正但降级 |
| breakout_retest × UNH × 1H | 1.458 | 0.637 | 2.29 | 刚过阈值 |

**结论**：OOS 仍正值但降级比率 > 2.0，建议在牛市/正常波动市场环境下 Paper Test，不建议在高波动市场中优先上线。

---

### ❌ TIER 3：IS 表现优秀但 OOS 崩溃（不推荐）

> **重要提示**：高 IS Sharpe ≠ 稳健策略。以下策略在 OOS 期间全部崩溃，不建议上线。

| 策略 | IS Sharpe | OOS Sharpe | 崩溃原因假设 |
|------|-----------|------------|------------|
| orb_volume × MU | 1.879 | -1.638 | IS 过拟合，OOS 市场转向 |
| equal_high_sweep × LULU | 1.393 | -2.283 | LULU 2025 下跌剧烈 |
| atr_breakout × MSTR | 1.356 | -0.872 | MSTR 与比特币相关，2026 波动失效 |
| atr_breakout × SMCI | 1.349 | 0.037 | SMCI 2025-2026 走弱 |
| momentum_open_only × AVGO | 1.237 | -1.483 | 动量策略在下跌市场失效 |
| momentum_open_only × MSTR | 1.239 | -0.925 | 同上 |
| momentum_open_only × NVDA | 1.173 | -1.653 | 同上 |

**核心教训**：`momentum_open_only` 策略在 2025-09~2026-03 下跌市场中系统性失败（NVDA/AVGO/MSTR 全部负 OOS）。该策略对牛市敏感，需 Regime 过滤。

---

## 重要新发现（首次扫描标的汇总）

以下标的从未在工厂扫描中出现，今日首次发现：

| 标的 | 最佳策略 | IS Sharpe | OOS Sharpe | 建议 |
|------|---------|-----------|------------|------|
| **MU** | orb_volume × 1H | 1.879 | -1.638 | ⚠️ 仅 atr_breakout 通过 WF（OOS=1.024）|
| **COIN** | atr_breakout × 1H | 0.969 | **1.637** | ✅ T11 候选（WF 稳健）|
| **LULU** | equal_high_sweep × 1H | 1.393 | -2.283 | ❌ OOS 崩溃 |
| **MSTR** | atr_breakout × 1H | 1.356 | -0.872 | ❌ OOS 负 |
| **AVGO** | momentum_open_only × 1H | 1.237 | -1.483 | ❌ OOS 负 |
| **META** | mtf_trend × 1H | 1.133 | 0.361 | ⚠️ T2 候选（牛市限定）|
| **BABA** | equal_high_sweep × 1H | 1.081 | — | 待 WF 验证 |
| **NET** | mtf_trend × 1H | 0.862 | — | 待 WF 验证 |
| **SMCI** | atr_breakout × 1H | 1.349 | 0.037 | ❌ 实际接近零 |
| **UNH** | breakout_retest × 1H | 1.458 | 0.637 | ⚠️ T2 候选（正 OOS，比率略超 2.0）|
| **GOOG** | pdh_sweep × 1H | 0.756 | — | 待 WF 验证 |
| **MRVL** | momentum_open_only × 1H | 0.741 | — | 待 WF 验证 |
| **AMD** | orb_volume × 1H | 0.920 | — | 待 WF 验证 ★新高亮 |
| **UPST** | orb_volume × 1H | 1.033 | — | 待 WF 验证（高交易数=442）|
| **NOW** | orb_fake_break × 1H | 0.605 Exp=0.814 | — | 期望值极高，待 WF 验证 |
| **MSFT** | vwap_midday × 1H | 0.826 WR=64% | — | MR 机制罕见正例，待验证 |
| **PLTR** | pdh_sweep × 1H | 0.781 | — | 待 WF 验证 |
| **DDOG** | opening_drive × 1H | 0.669 | — | 待 WF 验证 |
| **CRWD** | trend_vwap_filter × 1H | 0.620 | — | 待 WF 验证 |
| **TSM** | vwap_reversion × 1H | 0.613 WR=66.3% | — | 高胜率 MR，待验证 |

---

## 策略机制发现

| 机制 | IS 通过数 | WF 稳健数 | 结论 |
|------|----------|----------|------|
| breakout (Breakout) | 28 | 3 | **最有效机制**，atr_breakout 稳健 |
| liquidity | 14 | 0 | IS 表现好但 WF 全崩（equal_high_sweep 等） |
| trend | 6 | 0-1 | mtf_trend 勉强，其余失败 |
| mean_reversion | — | — | 结构性天花板 < 1.0，已知 |

**新发现**：`atr_breakout` 是最稳健的工厂机制（3个 WF 通过全属此策略）。`equal_high_sweep` 等流动性策略 IS 表现亮眼但 OOS 系统性失败，建议不再投入。

---

## Paper Testing 行动计划

### P1：实盘切换后第一批 Paper Test（~2026-04-14+）

| 终端 | 策略 | 标的 | 回测 Sharpe | WF OOS |
|------|------|------|------------|--------|
| T10 | atr_breakout | AAPL | 1.296 (IS) | **1.952** ✅ |
| T11 | atr_breakout | COIN | 0.969 (IS) | **1.637** ✅ |
| T12 | atr_breakout | MU | 1.694 (IS) | **1.024** ✅ |

**运行参数参考**（`config/factory/atr_breakout.yaml` 基础上修改 symbol）：
- timeframe: 1hour
- max_risk_per_trade: 0.5%（日内风控标准）
- allow_overnight: 需确认（1H 策略可能跨日）

### P2：牛市环境确认后 Paper Test

| 候选 | 条件 |
|------|------|
| mtf_trend × META | VIX < 25，SPY 处于 TRENDING_UP 制度 |
| breakout_retest × UNH | 任何 Regime，中性标的 |

### 已排除方向

| 方向 | 否决原因 |
|------|---------|
| orb_volume × MU | IS=1.879 但 OOS=-1.638，过拟合 |
| momentum_open_only × 高Beta | OOS 期系统性崩溃，Regime 敏感 |
| equal_high_sweep × 任何标的 | 流动性机制 WF 全部失败 |
| atr_breakout × SMCI/MSTR | OOS 接近零或负值 |

---

## 5min 扫描结果（✅ IS + WF 验证均已完成）

5min 扩展扫描（32 标的 × 713 组合）完成，IS 筛选发现 7 个 Sharpe ≥ 0.5 候选。  
WF 验证（IS: 2024-01~2025-09 / OOS: 2025-09~2026-03）随后对 Top 候选（7标的×23策略）运行完毕。

### IS 回测 Top 候选

| 策略 | 标的 | IS Sharpe | WR | 交易数 | WF OOS | 结论 |
|------|------|-----------|-----|--------|--------|------|
| trend_continuation_baseline | **TSM** | **2.154** | 59.0% | 117 | **-0.775** | ❌ 过拟合崩溃 |
| trend_continuation_baseline | **AMD** | 1.284 | 57.4% | 122 | **-1.218** | ❌ 崩溃 |
| trend_continuation_baseline | **BABA** | 1.227 | 56.4% | 110 | **-1.051** | ❌ 崩溃 |
| trend_continuation_baseline | **ORCL** | 1.204 | 53.3% | 105 | **1.318** | ✅ 唯一稳健！OOS超IS |
| trend_continuation_baseline | LULU | 0.944 | 57.9% | 126 | **-2.069** | ❌ 崩溃 |
| momentum_open_only | AMD | 0.702 | 42.3% | 208 | 0.380 | ⚠️ OOS正但降级 |

### ⚠️ 重要修正：TSM × trend_continuation_baseline IS=2.154 是过拟合

> **核心教训**：`trend_continuation_baseline` 在 5min 框架下，**除 ORCL 外全部 OOS 崩溃**。  
> TSM 的 IS Sharpe=2.154 是本次扫描最高分，但 OOS=-0.775，完全过拟合。  
> **之前基于 IS 结果的"TSM/AMD/BABA T7换标的"建议已撤销。**

### ✅ 5min WF 真正稳健策略（唯一）

| 策略 | 标的 | IS Sharpe | OOS Sharpe | ratio | 备注 |
|------|------|-----------|------------|-------|------|
| **trend_continuation_baseline** | **ORCL** | 1.204 | **1.318** | 0.91 | OOS超IS！极强 |

**ORCL × trend_continuation_baseline × 5min** 是唯一通过 5min WF 验证的策略，OOS Sharpe 甚至超越 IS。

### 意外发现（OOS Sharpe > 1.0 但 IS 为负，需谨慎对待）

> 以下策略 IS 为负而 OOS 为正，可能是 OOS 样本过少的统计噪声，**不建议直接上线**。

| 策略 | 标的 | IS Sharpe | OOS Sharpe | 评注 |
|------|------|-----------|------------|------|
| news_spike_fade | BABA | -1.046 | 2.278 | IS 为负，谨慎 |
| swing_trend_baseline | TSM | -0.745 | 1.704 | IS 为负，谨慎 |
| hod_break | TSM | -0.704 | 1.144 | IS 为负，谨慎 |
| news_spike_fade | LULU | -0.601 | 1.232 | IS 为负，谨慎 |

### 5min T7换标的建议更新

| 候选 | 结论 |
|------|------|
| TSM × trend_continuation_baseline | ❌ 撤销：IS=2.154 但 OOS=-0.775，过拟合 |
| AMD × trend_continuation_baseline | ❌ 撤销：OOS=-1.218 |
| ORCL × trend_continuation_baseline | ✅ 保留：WF稳健，可进入 Paper Test 考察 |
| TSLA × trend_continuation_baseline（现有T7）| ✅ 维持：已实盘验证，不轻易换标的 |

---

## 后续研究建议

| 优先级 | 行动 | 理由 |
|--------|------|------|
| P1 | 下载最新数据（gap-fill到2026-04-03）+ 重跑 WF 验证 | 当前数据截至 2026-03-13/03-26，补全后 OOS 结论更准确 |
| P1 | AAPL/COIN/MU × atr_breakout 持仓时间分析 | 确认是否跨日，决定 `allow_overnight` 参数 |
| P2 | ORCL × trend_continuation_baseline × 5min Paper Test | 唯一通过5min WF验证的策略，OOS=1.318 |
| P2 | momentum_open_only + Regime 过滤重测 | 该机制在牛市效果好，加过滤后可能 WF 通过 |
| P2 | NOW × orb_fake_break 深度验证 | 期望值 E=0.81R 极高，值得专项研究 |
| P3 | 对 BABA/NET/GOOG/MRVL/UPST 做专项 WF 扫描 | 全历史扫描中出现但未做 WF 验证 |

---

> **文档维护说明**：本文档为 2026-04-03 一次性扫描结论文档（含5min WF验证，已最终完结）。
> WF验证结果文件：`results/factory_5min_wf_validation/walk_forward.csv`
> 下次工厂扫描应在实盘稳定后（2026-04-14+）进行。
