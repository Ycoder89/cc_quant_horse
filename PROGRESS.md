# cc_quant_horse — 项目进度追踪

> 最后更新：2026-04-07（Day1正式收盘分析 + Bug E/F/G 修复）
> 详细历史日志见 `PROGRESS_ARCHIVE.md`

---

## 一、总体进度

```
阶段零 [██████████] 100% ✅ 核心接口（core/ ABC + dataclass）
阶段一 [██████████] 100% ✅ 数据层（HistoricalDataHandler + 下载器）
阶段二 [██████████] 100% ✅ 回测引擎 + 策略迁移
阶段三 [█████████░]  92% 🔄 IB 实盘接入（10终端 Paper 验证中，5天通过→切实盘）
阶段四 [██████████] 100% ✅ 监控与运营（TradeLogger/Dashboard/DailyReport/Alert）
策略库 [██████████] 100% ✅ 10策略已验证+优化，T7/T10 扩充完成（2026-04-05）
工厂  [██████████] 100% ✅ 策略工厂系统（20模板+3baseline，批量回测+筛选+组合构建Pipeline）
```

**当前状态**：策略扩充三步完成（2026-04-05），10终端 5天 Paper 验证中（目标 2026-04-07～11），通过后切实盘。

**2026-04-07 完成的工作（Day1 正式）**：
- 📊 **今日运行总结（5天Paper验证 Day1）**：
  - 市场状态：regime=HIGH_VOL（关税冲击持续）
  - T2 VWAP MES：2笔亏损共-$305（HIGH_VOL顺势下跌，VWAP均值回归被打止损）
  - T9 SwingTrend MNQ：3笔 +119/-100/-97.25 = -$78.25（市场强波动，2次止损）
  - 其余8终端零成交（T7/T10 HIGH_VOL下入场条件未触发，T5/T6 regime过滤，T1/T3无信号，T4零K线）
  - 账户净值：$99,766.26（IB Paper账户累计），今日变化-$383.25
  - **验证标准通过情况**：T7/T10各≥1次成交 ❌（未成交）；T5/T6 MDD<10% ✅；零P0Bug ✅；对账无孤儿 ✅
  - **Day1验证结论**：T7/T10未成交（HIGH_VOL+无breakout信号），不计入失败，待明日继续
- ✅ **Bug Fix E**：`portfolio/portfolio.py` + `live/trader.py` — 每日CSV realized_pnl列全部错误（equity_after-equity_before≈0，因unrealized已抵消）；改为直接用 `portfolio.last_realized_pnl`
- ✅ **Bug Fix F**：`live/trader.py` — EOD后终端不自动退出（永久等待新K线）；EOD完成后60秒定时器调用 `self.stop()`
- ✅ **Bug Fix G**：`data/ib_live_handler.py` — T4 VIX日线策略从3/25至今bar_count=0，IB Paper Trading的daily bar hasNewBar=True从未触发；新增 `_try_emit_daily_bar_after_close()` 兜底：16:05-20:00 ET窗口内若今日bar尚未发出则强制推送
- ✅ **日志优化**：`strategies/swing_trend.py` — on_fill "部分平仓成交→TRAILING"误导（实为开仓fill）；加入side方向判断，区分"开仓成交"和"部分平仓成交"

**2026-04-06 完成的工作**：
- ✅ **Bug Fix A**：`portfolio/portfolio.py` — 平仓后 `pos.unrealized_pnl` 未清零，导致 `current_equity()` 重复叠加浮亏，`today_pnl` 虚报 ×2（-222.25 → -422.25）
- ✅ **Bug Fix B**：`live/trader.py` — `session_equity_*.json` 新增 `today_pnl` / `date` 字段；同日重启时用 `_day_start_equity = current_equity() - saved_today_pnl` 还原，PnL 连续累计；次日启动沿用原有逻辑（以昨日收盘净值为基准）
- ✅ **Bug Fix C**：`data/ib_live_handler.py:115` — 日线(1 day)超时阈值由 14400s(4h) 改为 36000s(10h)；T4 VIX 策略在15:33 ET误报 CRITICAL（日线K须等到16:00 ET才到达）
- ✅ **Bug Fix D**：`data/ib_live_handler.py:476` — V=0 监控加 RTH 过滤；盘外 V=0 为正常现象，T10 AMD 在16:30 ET 盘后误触警告+自动重订阅
- 📊 **今日运行总结（Week2 Day1 = 2026-04-06，实际非正式第1天）**：
  - T9 SwingTrend MNQ 有 1 笔成交（BUY 2 MNQ@24355 → 止损 -$222.25，10:15/10:40 ET）
  - T2 VWAP MES：regime=TRENDING_DOWN 正确禁仓，其余9策略零成交，符合预期
  - 三次手动重启（10:54/11:14/11:33 ET），原因推断：等待K线期间（正常）被误判为卡住
  - T9 heartbeat today_pnl=0（trade_log.db/CSV正确=-222.25）：Bug Fix B 在 session4 生效，但 session_equity 已被早期错误 session 覆盖为 0。明日正常部署后无此问题。

**2026-04-05 完成的工作**：
- ✅ **Step 1**：T7 标的切换 MES 1min → TSLA 5min（Sharpe -0.18→0.99）；修复 `_INTRADAY_TIMEFRAMES` EOD兜底
- ✅ **Step 2**：T10 新增 TrendCont × AMD 5min（Sharpe=0.818）；注册表+yaml+sanity_check全更新
- ✅ **Step 3**：T5/T6/T8 MDD收紧（risk_swing 1.0%→0.6%；0.7%时T5 MDD=-11.31%超标，降至0.6%后T5=-10.06%/T6=-8.26%）
- ✅ **全量 Sanity Check 通过**（10/10 条目，T7/T10 均正常产生信号）
- ✅ **Advisory 个股策略库迁移**：已独立至 `D:\Python_Projects\cc_quant_advisory\`，本系统不再包含

---

## 二、当前策略组合（10策略，2026-04-05更新）

| # | 策略 | 类型 | 标的 | 年化 | MDD | 权重 | 状态 |
|---|------|------|------|------|-----|------|------|
| T1 | ORB TSLA long_only | 日内 | TSLA 5min | +4.8%/年 | 3.64% | 20% | 🟢Paper中 |
| T2 | VWAP+Regime过滤 | 日内 | MES 1min | +3.59%/年 | 2.54% | 15% | 🟢Paper中 |
| T3 | SwingRevert SPY | 稳定器 | SPY 15min | +0.78%/年 | 1.96% | 5% | 🟢Paper中 |
| T4 | VIX恐慌回归 | 事件驱动 | SPY 日线 | +0.81%/年 | 3.48% | 5% | 🟢待机中 |
| T5 | TrendMomentum v2 | 中线 | 19只科技/半导体 1H | +1.90%/年 | **10.06%** | 20% | 🟢Paper中（risk 0.6%）|
| T6 | High52W | 中线 | 19只科技/半导体 1H | +1.54%/年 | **8.26%** | 15% | 🟢Paper中（risk 0.6%）|
| T7 | TrendCont **TSLA** | 日内尾盘 | **TSLA 5min** | **Sharpe=0.99** | ~0.4% | 5% | 🟡Week2验证（2026-04-05切换）|
| T8 | VRS（三状态切换） | 中线 | 5只标的 1H | Sharpe=2.19 | ~1.36% | 15% | 🟢Paper中（risk 0.6%）|
| T9 | SwingTrend（多空日内） | 日内 | MNQ 5min | +3.26%/14月 | 1.72% | — | 🟢Paper中 |
| T10 | TrendCont **AMD** | 日内尾盘 | **AMD 5min** | **Sharpe=0.82** | — | — | 🟡Week2验证（2026-04-05新增）|

**加权年化预估**：~+2.8%/年 | **组合MDD预估**：<9%（T5/T6/T8 MDD均已收紧）

> 注：T5/T6/T8 MDD为 risk_swing=0.6% 回测值（2021-2026）。T7/T10 为工厂扫描回测值。

---

## 三、策略绩效基准（回测）

| 策略 | 标的 | 周期 | 回测区间 | 年化 | MDD | WR | PF | 笔数 |
|------|------|------|---------|------|-----|-----|-----|------|
| ORB TSLA long_only | TSLA | 5min | 2020-2025 | +4.8% | 3.64% | 52.7% | 1.33 | 505 |
| VWAP+Regime过滤 | MES | 1min | 2025-02~2026-03 | +3.59% | 2.54% | 50.2% | 1.30 | 212 |
| TrendCont **TSLA**（T7新）| TSLA | 5min | 工厂扫描 | Sharpe=0.99 | ~0.4% | 66.7% | — | — |
| TrendCont **AMD**（T10新）| AMD | 5min | 工厂扫描 | Sharpe=0.82 | — | — | — | — |
| TrendMomentum v2（19只）@0.6% | 科技/半导体 | 1H | 2021-2026 | +1.90% | **10.06%** | 43.4% | 1.25 | ~140 |
| High52W（19只）@0.6% | 科技/半导体 | 1H | 2021-2026 | +1.54% | **8.26%** | 39.5% | — | ~94 |
| VRS组合（5只）@0.6% | NVDA/BA/MU/PLTR/BABA | 1H | 2022-2025 | Sharpe=2.19 | ~1.36% | — | — | — |
| SwingRevert SPY | SPY | 15min | 2020-2025 | +0.78% | 1.96% | 44.2% | 2.04 | 43 |
| VIX恐慌回归（@2%风险） | SPY | 日线 | 2014-2025 | +0.81% | 3.48% | 85.7% | 4.55 | 7 |
| SwingTrend（多空日内） | MNQ | 5min | 2024-12~2026-03 | +3.26%/14月 | 1.72% | 47.1% | 1.64 | 138 |

**工厂扫描潜力策略（未上线）**：

| 策略 | 标的 | 周期 | Sharpe | 状态 |
|------|------|------|--------|------|
| momentum_open_only | TSLA | 1H | 1.52 | ⬜ 待验证 |
| atr_breakout | TSLA | 1H | 1.31 | ⬜ 待验证 |
| breakout_retest | NVDA | 1H | 1.22 | ⬜ 待验证 |
| opening_drive | TSLA | 1H | 1.05 | ⬜ 待验证 |

**已确认失败方向**：Gap Fill、ORB多标的、SwingRevert QQQ/IWM、TQQQ趋势跟踪、VWAP ETF/MNQ、TrendCont SPY/MNQ、金字塔加仓（TM/H52W）、MR策略（美股结构性天花板Sharpe<1.0）

---

## 四、下一步计划

### 阶段一：10终端 Week 2 Paper Trading（2026-04-07～11）

**目标**：5个交易日全部通过验证标准后切实盘。

**进度**：1/5 天运行（Day1=2026-04-07 正式第1天，T7/T10未成交，不影响继续）

---

#### 明日操作清单（2026-04-08，Day2）

```bash
# 步骤1：确认 TWS 已登录 Paper Trading 账户（端口 7497）

# 步骤2：更新日线数据（将 2026-04-07 关税冲击日纳入 Regime 计算）
python run_download.py --type stocks --symbols SPY VIX --bar-sizes "1 day"

# 步骤3：正式启动
python run_all.py
```

**Day2 重点观察**：
- T4 是否在16:05后收到日线兜底bar（Bug G验证）
- 终端是否在EOD后60秒内自动退出（Bug F验证）
- daily CSV pnl列是否正确（Bug E验证）
- T7/T10 是否在新regime下触发入场

**4/8（Day2）市场预判**：
- Regime 更新后（含4/7数据）可能仍为 `HIGH_VOL` 或 `TRENDING_DOWN`（连续关税冲击）
- T2 VWAP：若 regime≠NORMAL 则继续禁仓（HIGH_VOL/TRENDING_DOWN 均值回归不可靠）
- T4 VIX：**首次有机会收到日线 bar**（Bug G修复验证）；VIX 当前异常高位，恐慌回归入场条件（VIX 急跌）若触发则会有信号
- T1 ORB TSLA：TSLA 4/7 单边行情，ORB 区间基于明日开盘前30分钟动态确定
- T9 SwingTrend MNQ：下跌趋势中空头信号可能活跃，但强波动期止损风险高
- T7/T10 TrendCont：HIGH_VOL 下尾盘 14:30-15:00 ET 如有明显方向可能触发

**4/8 重点验证（3个新修复）**：
| 修复 | 验证方法 | 预期结果 |
|------|---------|---------|
| Bug G（T4日线bar）| 查 trading_vix_reversion.log，16:05 ET后搜索"日线兜底" | `bar_count≥1`，日志显示`[日线兜底发出]` |
| Bug F（自动退出）| EOD后直接观察终端窗口 | 约16:57-17:01 ET 所有终端自动关闭 |
| Bug E（CSV PnL）| 对比 daily_2026-04-08.csv 的 realized_pnl 与日志中 `交易结果: pnl=` | 数值一致 |

---

**5天通过标准（进度：Day1/5）**：

| 检查项 | 通过标准 | Day1(4/7) | 累计 |
|--------|---------|-----------|------|
| 系统稳定性 | 5天零 P0 Bug | ✅ 零P0Bug | 1/1 |
| T7 TSLA | 5天内至少 1 次成交 | ❌ 0笔（HIGH_VOL无信号）| 0次 |
| T10 AMD | 5天内至少 1 次成交 | ❌ 0笔（HIGH_VOL无信号）| 0次 |
| T5/T6 MDD | 日报 MDD 读数 < 10% | ✅ 零持仓 | 达标 |
| 对账无孤儿 | 所有终端 heartbeat.positions={} | ✅ 全部空仓 | 达标 |

> T7/T10 Day1未成交原因：regime=HIGH_VOL+市场单边下跌，14:30-15:00 ET无breakout信号。非系统Bug，待后续交易日补足。

**每日收盘后快检**（30秒）：
```bash
# 1. 各终端今日PnL
cat logs/session_equity_*.json

# 2. 检查是否有未平仓日内仓位（eod_closed应为true，positions应为{}）
grep -l "" logs/heartbeat_*.json | xargs grep -H "eod_closed\|positions"

# 3. 今日成交CSV
cat results/daily/daily_$(date +%Y-%m-%d).csv

# 4. T4 日线是否收到 bar（Bug G验证）
grep "日线兜底\|bar_count" logs/heartbeat_vix_reversion.json
```

---

### 阶段二：实盘切换（5天 Paper 通过后，约 2026-04-14+）

**切换顺序**（分两批）：

**第一批（日内策略）**：
```bash
# T1/T2/T7/T9 → 实盘端口 7496
python run_all.py --live --terminals 1,2,7,9
```
上线后观察 1 周：实测滑点、PnL vs 回测假设。

**第二批（中线策略，再观察 2 周后）**：
```bash
# T5/T6/T8/T10 → 实盘（当前继续 Paper）
python run_all.py --live --terminals 5,6,8,10
```

**回滚方案**：
- 日内任意策略异常 → 停止该终端，其余继续
- 全体异常 → `config/settings.yaml` 改回 `port: 7497` 即时切 Paper

---

### 阶段三：研发优化计划（实盘稳定后并行推进）

#### R&D P1 — 1H 工厂策略 Paper 验证（约 2026-04-21+）

工厂扫描发现 4 个 1H 策略 Sharpe > 1.0，值得系统验证：

| 优先级 | 策略 | 标的 | Sharpe | 预计终端 | 前置条件 |
|--------|------|------|--------|---------|---------|
| P1 | momentum_open_only | TSLA | 1.52 | T11 | 实盘日内策略稳定 1 周 |
| P1 | atr_breakout | TSLA | 1.31 | T12 | T11 上线后 |
| P2 | breakout_retest | NVDA | 1.22 | T13 | T12 上线后 |
| P2 | opening_drive | TSLA | 1.05 | — | 评估是否与 T11 重叠 |

**注意**：1H 策略需要评估持仓时间（非日内，`allow_overnight: True`）。每个策略走 brainstorming → 设计文档 → 实施 → 2周 Paper 流程。

#### R&D P2 — 日内时段覆盖优化

当前 10 终端的日内信号窗口：
- `09:30-10:30` ORB（T1）
- `09:30-全天` VWAP（T2）、SwingTrend（T9）
- `14:30-15:55` TrendCont（T7/T10）
- **空白**：`10:30-14:30` 午盘 4 小时

候选填补方案：
- `vwap_midday × MSFT 1H`（Sharpe=0.85，工厂已验证）
- 扩展 VWAP 至多次交易（`max_entries` 研究）

触发条件：实盘日内策略稳定运行 2 周后立项。

#### R&D P3 — TM Keltner 因子（2027年初）

C2_Keltner OOS 回测 MDD 减半，需 2 年历史数据（2025-2027 收集满后重跑工厂）。无截止日期。

#### R&D 已确认放弃方向

| 方向 | 原因 |
|------|------|
| MR 策略 | 美股结构性天花板 Sharpe < 1.0，已确认 |
| TQQQ 趋势跟踪 | 3x 杠杆风险敞口不符合账户规模 |
| Gap Fill | 工厂扫描全线失败 |
| ORB 多标的 | 单标的 TSLA 已充分，分散无增益 |
| SwingRevert QQQ/IWM | 回测 Sharpe < 0.5 |

---

### 近期已完成任务清单

<details>
<summary>展开查看已完成的P0-P2任务（第43-49天）</summary>

| 优先级 | 任务 | 状态 |
|--------|------|------|
| P0 | 验证第42天5项Bug修复 | ✅ 第6日验证通过 |
| P0 | 日志轮转冲突（Bug P） | ✅ 第44天修复 |
| P0 | SQLite 并发锁（Bug Q） | ✅ 第44天修复 |
| P0 | 数据冻结无CRITICAL告警（Bug R） | ✅ 第44天修复 |
| P0 | Bug T：today_pnl 显示错误 | ✅ 第45天修复 |
| P0 | Regime数据过期 | ✅ 第45天修复 |
| P0 | Bug U：1H bar订阅 | ✅ 第45天修复 |
| P0 | Bug V：跨终端对账干扰 | ✅ 第9日修复 |
| P0 | Bug W：T9强趋势日无信号 | ✅ 第9日修复+优化 |
| P0 | Bug X：T3 EOD孤儿仓位（空集合→None） | ✅ 2026-04-01 修复 |
| P1 | T9 开盘偏差过滤（session_bias_suppress_pct=0.5%） | ✅ 2026-04-01 上线 |
| P1 | 统一监控面板 | ✅ 第44天 |
| P1 | 持仓对账自动修复 | ✅ 第43天 |
| P1 | 启动后IB持仓恢复 | ✅ 第43天 |
| P1 | Paper Trading PnL汇总看板 | ✅ 第43天 |
| P1 | T7空头启用 | ✅ 第45天 |
| P1 | 超时阈值动态化 | ✅ 第9日修复 |
| P1 | 11只股票1H数据更新 | ✅ 第9日 |
| P1 | VIX下载修复 | ✅ 第45天修复 |
| P1 | 11只股票1H数据更新 | ✅ 第44天完成 |
| P2 | VRS预热信号优化 | ✅ 第43天 |
| P2 | 滑点统计分析 | ✅ 第43天 |
| P3 | 统一启动脚本 | ✅ 第43天 |

</details>

### 综合下一步行动方案（2026-03-28 更新）

#### 第一阶段：Paper Trading 收官（当前，目标2026-04-04）

**目标**：9终端连续14天无重大故障，达成实盘切换全部先决条件。

| 优先级 | 行动项 | 具体操作 | 状态 |
|--------|--------|---------|------|
| P0 | Paper Trading 连续无故障 | 每日 `python run_all.py` + 收盘 `python -m monitoring.daily_summary` | 🔄 **10/14天** |
| P0 | T9 Bug W验证 | 强趋势日多次入场信号 | 🔄 第10日进行中 |
| P0 | 清除IB孤儿仓位 | TWS手动平掉MES残留 | ⬜ 周一确认 |
| P1 | Bug K/J 最终验证 | 连续5日验证（当前4/5） | 🔄 周一达标 |
| P1 | VRS 首周验证 | T8连续7天（当前5/7） | 🔄 周二达标 |
| P1 | 滑点分析报告 | 累积数据对比回测假设 | 🔄 数据积累中 |

#### 第二阶段：实盘切换（~2026-04-07+）

**目标**：日内策略先行切换实盘，中线策略继续观察。

| 步骤 | 行动项 | 具体操作 | 回滚方案 |
|------|--------|---------|---------|
| 1 | TWS切换到实盘端口 | `config/settings.yaml` → `port: 7496`（仅日内策略） | 改回7497即恢复Paper |
| 2 | 日内策略上线 | T1 ORB + T2 VWAP + T7 TrendCont + T9 SwingTrend → 实盘 | 单策略异常立即停止 |
| 3 | 日内策略观察1周 | 每日检查trade_log.db、滑点、PnL | 连续亏损>3%暂停排查 |
| 4 | 中线策略上线 | T5 TM + T6 H52W + T8 VRS → 实盘 | 继续Paper直到日内稳定 |
| 5 | T4 VIX最后上线 | 极低频触发，Paper验证价值有限 | 最后切换 |

#### 第三阶段：策略扩展（实盘稳定后）

基于策略工厂多维扫描结论，以下为实盘稳定后的扩展方向：

| 优先级 | 行动项 | 预期效果 | 前置条件 |
|--------|--------|---------|---------|
| P2 | T7 MES→TSLA标的切换 | Sharpe -0.18→0.99（回测） | 当前Paper完成+实盘稳定 |
| P2 | 新增T10: TrendCont×AMD | Sharpe 0.82，与T7低相关 | 实盘有余力 |
| P3 | 1H工厂策略验证 | momentum_open_only×TSLA Sharpe=1.52 | 评估持仓时间 |

#### 远期研究方向（低优先级，无截止日期）

| 方向 | 说明 | 触发条件 |
|------|------|---------|
| TM Keltner因子验证 | C2_Keltner OOS MDD减半有潜力 | 2027年初数据够2年后重跑 |
| VWAP 多次交易引擎 | 当前每日最多2笔，研究重置机制 | 实盘稳定后 |
| 日内时段覆盖分析 | ORB(9:30-10:30) + VWAP(全天) + TrendCont(14:30-15:55) 午盘空白 | 实盘稳定后 |
| MR策略放弃确认 | 美股MR Sharpe天花板<1.0（工厂扫描结论） | 已确认，不再投入 |
| VWAP 长期数据验证 | 等MES数据到2年（2026年底）再评估 | 2026Q4 |

---

## 五、Paper Trading 运行记录

### 三日累计（2026-03-17 ~ 2026-03-19）

| 日期 | 主要事件 | 净PnL |
|------|---------|-------|
| 3/17（首日） | TSLA 699手超仓（Bug 1: timeframe不匹配），MES市价单未成交 | ~$0 |
| 3/18（第2日） | MES -$153.75，SPY SwingRevert -$4.09；5项Bug修复（Error200/VIX合约/Regime前填充/DB预热/双重调用） | -$157.84 |
| 3/19（第3日） | VWAP MES 2笔盈利；5项Bug修复（CPU空转/断线恢复/699手修复/日报PnL/部分成交） | +$146.25 |
| **三日合计** | | **-$11.59** |

### 第4日（2026-03-20）

- T5 DB预热成功（17/17只有效）✅、T6 DB预热成功（19/19只有效）✅
- SwingRevert SPY BUY信号（@648.23，RSI=20.25极度超卖）✅
- MES V=0冻结15+分钟（已有告警但无自动恢复）→ 第38天修复Bug J
- TM预热后5/5虚拟满仓阻断信号 → 第38天修复Bug K
- 跨终端对账误报 → 已修复Bug G

### 第5日（2026-03-23）

| 终端 | 策略 | 状态 | 交易结果 |
|------|------|------|----------|
| T1 | ORB TSLA | ✅ 正常 | BUY 25 → SELL 25 = **-$189.50** |
| T2 | VWAP MES | ⚠️ 平仓被阻止 | SELL 2 @ 6702（止盈被 Bug N 阻止）|
| T3 | SwingRevert SPY | ✅ 正常 | 无信号 |
| T4 | VIX Reversion | ✅ 正常 | 无信号 |
| T5 | TrendMomentum | ✅ 正常 | 预热5信号已丢弃，盘中无新信号 |
| T6 | High52W | ✅ 正常 | 无信号 |
| T7 | TrendCont MES | ❌ 崩溃4次 | Bug L→O→M→断线 |
| T8 | VRS 5股 | ✅ 正常 | 预热9信号已丢弃，盘中无新信号 |

**发现并修复3个P0 Bug**：
- **Bug N（跨终端持仓干扰）**：T7崩溃紧急平仓冲掉T2的MES持仓 → 止盈被当开仓阻止
- **Bug O（disconnectedEvent弱引用）**：eventkit弱引用死亡导致断线回调失败
- **紧急/EOD平仓误平其他终端**：`_force_close_all_positions`/`_emergency_close` 改用内部Portfolio持仓

### 第6日（2026-03-24）— 首次完整无错误运行日 ✅

| 终端 | 策略 | 状态 | 交易结果 |
|------|------|------|----------|
| T1 | ORB TSLA | ✅ 正常 | ORB窗口形成(H=386.16 L=376.30)，全天未触发入场 |
| T2 | VWAP MES | ✅ **2笔交易** | SELL→止损BUY=-$297.50，SELL→止盈BUY=+$342.50，**净+$45.00** |
| T3 | SwingRevert SPY | ✅ 正常 | 无信号 |
| T4 | VIX Reversion | ✅ 正常 | 待机中 |
| T5 | TrendMomentum | ✅ 正常 | DB预热19/19，预热5信号已丢弃，盘中无新信号 |
| T6 | High52W | ✅ 正常 | DB预热19/19，无信号 |
| T7 | TrendCont MES | ✅ **正常运行** | HIGH_VOL市场状态，入场窗口无信号 |
| T8 | VRS 5股 | ✅ 正常 | DB预热5/5，预热9信号已丢弃，盘中无新信号 |

**关键验证结果**：
- ✅ **0 ERROR, 0 CRITICAL** — 首次完整无错误运行日
- ✅ T7 Bug L/M/O 修复后全天稳定运行
- ✅ T2 Bug N 修复后止盈/止损平仓正常放行
- ⚠️ IB残留孤儿仓位 MES -2（来自之前Bug N遗留），每30分钟对账告警6次
- **净PnL: +$45.00** | 累计: -$171.99

**已实现改进（5项运营增强）**：
- **持仓对账自动修复**：连续3次不一致后自动同步（内部→IB，孤儿仓位升级CRITICAL）
- **启动后IB持仓恢复**：终端重启时从trade_log.db自动恢复IB持仓到Portfolio+策略层
- **跨终端汇总看板**：`python -m monitoring.daily_summary`（按策略分PnL、滑点分析、权益曲线）
- **预热优化**：`_warmup_mode`标志 → `emit_signal()`静默跳过，零虚拟信号、零队列噪音
- **统一启动脚本**：`python run_all.py`（生成.bat脚本，在8个独立窗口启动终端，间隔5秒）
- 19项新测试，总计566项全通过

### 第7日（2026-03-25）

已运行（无记录，第8日一起汇总）

### 第8日（2026-03-26）

| 终端 | 策略 | 成交次数 | 结果 |
|------|------|---------|------|
| T1 | ORB TSLA | 0 | ORB窗口形成但未触发（TSLA未破高低位） |
| T2 | VWAP MES | 4 fills | SELL @6618 → BUY @6597(+$210), BUY @6588 → SELL @6566.25(-$217.50)，净约-$7.50 |
| T3 | SwingRevert SPY | 2 fills | BUY 15 @646.73 → SELL @645.43，净约-$19.50 |
| T4 | VIX Reversion | 0 | VIX未达阈值（<35），正常待机 |
| T5 | TrendMomentum | 0 | Bug U（当日修复，明日起生效） |
| T6 | High52W | 0 | Bug U（当日修复，明日起生效） |
| T7 | TrendCont MES | 0 | 今日启用空头；当日入场条件未满足 |
| T8 | VRS 5股 | 0 | Bug U（当日修复，明日起生效） |

**8日累计交易统计（trade_log.db 实查）**：

| 策略 | 成交天数 | 总fills | 说明 |
|------|---------|---------|------|
| T1 ORB TSLA | 2/8天（3/17, 3/23） | 4 | 正常，ORB在TSLA无强突破日不交易 |
| T2 VWAP MES | 6/8天 | 15 | 注意：前8天Regime误标为HIGH_VOL（3/26已修正为TRENDING_DOWN），明日起T2应沉默 |
| T3 SwingRevert | 3/8天（3/18,3/20,3/26） | 8 | 正常，均值回归偶发信号 |
| T4 VIX回归 | 0/8天 | 0 | 正常，VIX未达35触发条件 |
| T5/T6/T8 中线 | 0/8天 | 0 | **全部因Bug U零信号，已修复** |
| T7 TrendCont | 0/8天 | 0 | 前8天信号条件未满足；今日启用空头，明日观察 |

**重要发现（第45天晚全面诊断）**：
1. **T5/T6/T8 零信号根因确认**：Bug U（1H bar订阅 `hasNewBar=True` 不触发），已修复
2. **T2 VWAP 异常活跃**：8天Regime误标HIGH_VOL导致T2在TRENDING_DOWN市场仍在交易。3/26修正后，明日T2应恢复静默（TRENDING_DOWN过滤）
3. **T1 ORB 零信号合理**：非Regime过滤，而是TSLA价格未满足突破条件（仅2天突破）
4. **T3/T4 正常**：T3偶有均值回归信号，T4待机中
5. **数据缺口**：11只股票1H数据停在3/13-3/16，需第9日开盘前更新（VIX已修复）

**下次启动前必做（第9日开盘前）**：
1. 启动TWS后运行数据下载：`python run_download.py --type stocks --symbols AMD AVGO TSM QCOM MU SMCI MRVL CRWD OKTA COIN BA BABA SPY --bar-sizes "1 hour" "1 day"`
2. 然后启动8终端：`python run_all.py`
3. 重点观察T5/T6/T8是否开始收到1H bar（日志中应出现"长周期bar完成检测"消息）

### 第9日（2026-03-27 周四）

| 终端 | 成交 | PnL | 备注 |
|------|------|-----|------|
| T1 ORB | 0 | $0 | 无突破 |
| T2 VWAP | 5 | +$320 | 08:20 IB同步事件，孤儿+2手MES未平 |
| T3 SwingRevert | 0 | $0 | 无信号 |
| T4 VIX | 0 | $0 | VIX<35待机 |
| T5 TM | 0 | $0 | Bug U首日验证通过（bar_count=9） |
| T6 H52W | 0 | $0 | Bug U首日验证通过（bar_count=7） |
| T7 TrendCont | 0 | $0 | HIGH_VOL无信号（正常） |
| T8 VRS | 0 | $0 | Bug U首日验证通过（bar_count=10） |
| T9 SwingTrend | 0 | $0 | Bug W：全天IDLE→已修复，明日生效 |
| **合计** | **5** | **+$320** | Paper进度 9/14天 |

---

### 第9日实际结果（2026-03-27 周四）✅

#### 运行结果

| 终端 | 策略 | 状态 | 结果 |
|------|------|------|------|
| T1 | ORB TSLA | ✅ 正常 | 无信号（TSLA未突破ORB高低位） |
| T2 | VWAP MES | ⚠️ 孤儿仓位 | +$320（5笔，08:20 IB同步后状态丢失，孤儿+2手MES待平） |
| T3 | SwingRevert SPY | ✅ 正常 | 无信号 |
| T4 | VIX Reversion | ✅ 待机 | VIX<35，无触发 |
| T5 | TrendMomentum | ✅ Bug U验证通过 | bar_count=9，收到1H bar |
| T6 | High52W | ✅ Bug U验证通过 | bar_count=7，收到1H bar |
| T7 | TrendCont MES | ✅ 正常 | Regime=HIGH_VOL，无信号（正常） |
| T8 | VRS | ✅ Bug U验证通过 | bar_count=10，收到1H bar |
| T9 | SwingTrend MNQ | ❌ Bug W | 全天IDLE，零信号（EMA盘前已死叉，无新交叉）→已修复，明日重启生效 |

**第9日净PnL：T2 +$320（孤儿仓位未平影响）| Paper Trading 进度：9/14天**

#### 本日完成的修复与优化

- ✅ **Bug V**：heartbeat跨终端扣减防止T2/T7互相误报孤儿仓位
- ✅ **超时阈值动态化**：盘外CRITICAL告警消除
- ✅ **Bug W + 连续入场优化**：T9 `_try_reenter_trend()` — 平仓后自动重入，强趋势日可多次追单

#### 明日开盘前（2026-03-28）

```bash
# 1. 更新SPY/VIX数据（Regime）
python run_download.py --type stocks --symbols SPY VIX --bar-sizes "1 day"

# 2. 重启所有9终端（Bug V/W/超时阈值修复生效）
python run_all.py

# 3. 手动平掉TWS孤儿仓位（MES +2手）
```

---

## 六、Bug 修复总览

### 总计：7批 + 多次运营修复，共修复 25+ 个Bug

| 批次 | 时间 | 数量 | 关键修复 |
|------|------|------|---------|
| 第一批 | 第11天 | 3 | equity公式错误、持仓累积、缺少EOD平仓 |
| 第二批 | 第11天 | 2 | RiskManager拦截平仓信号、策略无止损/止盈检查 |
| 第三批 | 第11天 | 7 | YAML结构不匹配、size_by_risk失效、合约解析重复、VWAP O(n²)、EOD不通知策略、胜率计算错误 |
| 第四批 | 第30天 | 5 | Error200(7只股票)、VIX合约类型、Regime前向填充、DB预热、双重bar计算 |
| 第五批 | 第38天 | 2 | Bug K：预热虚拟持仓阻塞；Bug J：V=0自动重订阅 |
| Paper运营 | 第35-44天 | 9 | CPU空转、断线恢复（Bug O）、699手超仓、日报PnL=0、部分成交丢失、跨终端对账误报（Bug G）、EOD噪音、V=0告警、日志轮转冲突（Bug P） |
| 第六批 | 第42-44天 | 7 | Bug L: _open_tp hasattr缺失、Bug M: _signal_fired类型不匹配、Bug N: **跨终端持仓干扰**（P0）、Bug O: disconnectedEvent弱引用、紧急/EOD平仓误平、Bug Q: SQLite WAL、Bug T: session_equity持久化 |
| 运营增强 | 第43-44天 | 5 | IB持仓恢复、跨终端汇总看板、滑点统计、_warmup_mode预热优化、run_all.py统一启动 |
| 第七批 | 第45-49天 | 4 | Bug U: 1H bar `hasNewBar=True` 不触发（T5/T6/T8 8天零信号）、**Bug V: T2/T7跨终端对账干扰**（heartbeat扣减）、**超时阈值动态化**（1H策略虚假CRITICAL）、**Bug W: T9强趋势日全天IDLE+连续入场优化**（`_try_reenter_trend()`，`max_entries_per_direction` 2→10） |

**测试统计**：
- 截至第9日（2026-03-27）：**505项主系统测试全通过**（advisory已迁移至cc_quant_advisory）
- 第9日新增：Bug V相关（heartbeat对账，`_get_other_terminals_positions()`）+ Bug W专项（`TestSessionStartExistingTrend` 5项 + `TestReenterTrendAfterClose` 6项）= +11项
- 历程：566（第43天）→ 621（第44天）→ 700（第45天Bug U）→ 727（第9日Bug V前）→ **738（第9日完成）**

---

## 七、优化研究总览（第7-41天）

| 天数 | 研究内容 | 结论 |
|------|---------|------|
| 10-12 | High52W策略开发 | 10只+12.81%/4yr ✅ |
| 11 | TM风险0.5%→1% | +6.79%→+13.86% ✅ |
| 12 | ORB多标的测试 | 全失败，TSLA特异性确认 ❌ |
| 13-15 | VIX恐慌回归策略 | @2%风险+8.89%/11yr ✅ |
| 16 | TQQQ趋势跟踪 | MDD=-76%，搁置 ❌ |
| 17-18 | 组合相关性分析 | TM↔H52W=0.16，权重方案确定 ✅ |
| 19-20 | VWAP VIX过滤 | +3.34%→+7.77%（后切Regime过滤） ✅ |
| 21 | SwingRevert 6方案优化 | 天花板确认+0.78%/年 ✅ |
| 22-24 | Paper Trading准备 | 8策略注册表、check_ready.py ✅ |
| 25 | MarketRegime框架 | 5种状态、38项测试 ✅ |
| 26 | 股票池扩展 | TM 17只、H52W 19只 ✅ |
| 27 | VWAP切Regime过滤 | MDD 14%→2.54% ✅ |
| 29 | TM Regime过滤实验 | 不采用（-1.38pp/年，不值得）❌ |
| 31 | TM部分止盈+追踪止损 | 不采用（6方案全劣于基准）❌ |
| 36 | TrendContinuation策略 | V9最优+2.5%/年，MDD=0.38% ✅ |
| 37 | TM扩至19只+多标的验证 | +NVDA+COIN提升1.5pp；VWAP/TC不可迁移 ✅ |
| 39 | ORB双向验证+VRS筛选 | long_only维持；6只VRS候选通过 ✅ |
| 40 | VRS参数打磨+移植 | Sharpe=2.19，MDD=-1.94%，415项测试 ✅ |
| 41 | 因子增强+金字塔研究 | TM Keltner有潜力；金字塔不适用；天花板已达 ✅ |

---

## 八、关键洞察（持续积累）

1. **策略高度"标的特异性"**：ORB只有TSLA、VWAP只有MES、SwingRevert只有SPY有效
2. **股票池选择 >> 参数调整**：TM从15只随机（-1.09PF）→精选19只（+1.25%/yr）
3. **VIX过滤有时间局限性**：2022熊市有效，2025-2026温和市场失效，Regime过滤更稳健
4. **TM/H52W核心逻辑是"让利润奔跑"**：任何截断利润的机制（部分止盈、追踪止损、金字塔）都破坏PF
5. **均值回归不宜强制方向约束**：SwingRevert做空信号在牛市中仍有价值
6. **开盘时段是VWAP最优信号源**：10:00后策略效果更差
7. **timeframe字符串必须与枚举精确匹配**：mismatch导致699手超仓
8. **多终端写同一DB必须用DB作为单一真相来源**：内存状态重启清零
9. **IB Error 1102是"软重连"**：连接恢复但subscriptions需重新注册
10. **改进方向应是增加低相关新策略**：现有策略已接近天花板（第41天核心结论）
11. **状态机入口检测"交叉瞬间"会漏掉强趋势日**：`_on_idle()` 只检测EMA从一侧穿越另一侧的瞬间，若EMA在session_start时已处于趋势状态，整天无新交叉 → 全天IDLE。解决：session_start和平仓后均调用 `_try_reenter_trend()` 检查既有趋势状态（Bug W，第9日）
12. **多终端共享账户对账必须扣减其他终端持仓**：IB `get_positions()` 返回全账户总仓，对账时不扣减兄弟终端同标的持仓 → 互相误报孤儿。解决：读取heartbeat文件汇总其他活跃终端持仓并扣减（Bug V，第9日）
11. **多终端架构必须用内部Portfolio判断持仓**：IB全局持仓会被其他终端操作干扰（第42天P0级Bug教训）
12. **对账只告警不修复=无用**：孤儿仓位会持续暴露真实资金风险，必须有最终行动机制（第43天教训）
13. **终端重启后IB持仓不会自动恢复到Portfolio**：内存状态清零导致对账永久不一致，需启动时恢复机制
14. **ib_insync不兼容stdout重定向**：subprocess.Popen重定向stdout后asyncio事件循环握手超时，必须用独立窗口（CREATE_NEW_CONSOLE或start cmd /k）启动
15. **TWS连接失败会累积**：多次超时连接后TWS可能不再响应新连接，需完全重启TWS恢复
16. **时间周期对Sharpe影响 >> 参数调优**：同一策略1H比5min高30-100%（噪音过滤），但1H日内仅7根bar，持仓时间需评估（工厂扫描结论，第10日）
17. **标的选择是最大Alpha来源**：TrendContinuation从MES（Sharpe -0.18）→ TSLA（Sharpe 0.99），只换标的不改代码（工厂扫描结论，第10日）
18. **美股MR策略结构性受限**：长期牛市趋势压制均值回归，最佳组合（MSFT×1H）仅Sharpe 0.85，VWAP类MR在日线无效（VWAP是日内指标）（工厂扫描结论，第10日）
19. **15min是最差时间周期**：既没有5min的精细度，也没有1H的噪音过滤，所有策略表现都是最差的（工厂扫描结论，第10日）

---


## 九、相关性矩阵（2021-2025，第39天更新）

|  | ORB | SR | TM | H52W | VIX |
|--|-----|-----|-----|------|-----|
| ORB TSLA | 1.000 | -0.051 | 0.014 | 0.025 | 0.015 |
| SwingRevert | — | 1.000 | 0.006 | -0.015 | 0.046 |
| TrendMomentum | — | — | 1.000 | **0.118** | 0.042 |
| High52W | — | — | — | 1.000 | 0.016 |
| VIX恐慌 | — | — | — | — | 1.000 |

所有策略对相关性 < 0.12，分散化效果极佳。
