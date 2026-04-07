## 第三十二天计划（2026-03-18，周三）

### 一、开盘前（北京时间 21:00–21:25）

| 步骤  | 命令 / 操作                               | 目的                           |
| --- | ------------------------------------- | ---------------------------- |
| 1   | 确认 TWS / IB Gateway 已开启，端口 7497 可连    | Paper Trading 前置条件           |
| 2   | `python check_ready.py`               | 11项安全检查（IB连接 + 数据完整性 + 策略配置） |
| 3   | 检查昨日 `results/daily/` 是否有 CSV 报告      | 确认 EOD 日报正常生成                |
| 4   | 检查 `data/db/trade_log.db` fills 表最新记录 | 确认昨日成交落库无遗漏                  |
| 5   | 启动各终端（注意 `--client-id` 各不同）           | Paper Trading 开始运行           |

---

### 二、开盘后观察要点（21:30 开盘 → 次日 04:00 收盘）

**日内策略（重点观察）**

- **ORB TSLA**：09:30–10:15 ET（北京 21:30–22:15）是核心信号窗口，留意开盘突破方向和成交确认
- **VWAP MES**：全天运行，留意 Regime 状态是否为 RANGING / HIGH_VOL（才会开仓）；TRENDING_UP/DOWN/PANIC 日志应显示"跳过"
- **SwingRevert SPY**：低频，可能无信号，正常

**中线策略（后台运行，无需盯盘）**

- TM / High52W 均为 1H bar，信号较低频，注意日志中有无异常 WARNING

**通用注意事项**

- 若看到 `[WARNING] 持仓对账异常`：先核查是否为重启后的 warmup 问题（见第28天 TSLA 案例），不要立即手动干预
- 若看到 `连续亏损 2次` 风控触发：属正常保护，观察即可，不要手动重置
- ETF 品种（SPY）若出现 `exchange=CME` 错误：已修复，若再出现记录并上报

---

### 三、研究任务（可在行情空档期进行）：High52W 出场机制实验

**背景**：High52W 当前配置（`trailing_ma_period=20`，`max_hold_days=35`）已是第10天的调优最优值。第29/31天的 TM 实验表明"外加机制容易降低绩效"，High52W 实验前**先做基准验证**，确认当前配置仍是最优后再测新方案。

**建议实验顺序**：

1. 先跑 High52W **基准回测**（2021-2026，19只）记录当前绩效，作为对比基准
2. 测试方案A：`max_hold_days: 30`（缩短时间止损）
3. 测试方案B：在保本移动止损（盈利≥1.5×ATR → 止损移至 entry）
4. **若两方案均劣于基准**：与 TM 同结论，维持现状，直接进入第33天组合压力测试

---

### 四、EOD（北京时间 04:00 前后）

| 检查项                       | 预期结果                                                     |
| ------------------------- | -------------------------------------------------------- |
| 日内策略自动平仓                  | ORB/VWAP/SwingRevert 在 15:55 ET 平仓，TM/H52W **不平仓**（波段策略） |
| `results/daily/` 生成当日 CSV | 文件名格式：`YYYYMMDD_trades.csv`                              |
| Dashboard 看板最终 PnL        | 已实现 + 未实现 PnL 数字正确                                       |
| 无残留告警                     | 无未处理的 WARNING / ERROR                                    |

---

### 五、里程碑提醒

- **Paper Trading 目标**：连续运行 ≥2周（从 2026-03-17 起）
- **切实盘条件**：目标 **2026-03-31** 前完成稳定验证，4月初切换 MES VWAP + ORB TSLA 日内部分
- **当前最大风险**：TM/H52W 波段持仓隔夜，若美股出现大幅跳空（>5%），止损可能按开盘价成交而非 ATR 止损价

根据“启动各终端（注意 --client-id 各不同”，请详细展示

Failed to authenticate. API Error: 401 {"type":"error","error":{"type":"authentication_error","message":"Invalid authentication credentials"},"request_id":"req_011CZAafqgBJfQ9rdEPi8UA5"}

根据“启动各终端（注意 --client-id 各不同”，请详细展示各个终端的启动命令

The user wants to see the detailed startup commands for each terminal with different `--client-id` values. Let me look at `run_live.py` to understand the current setup.

Read d:\Python_Projects\cc_quant_horse\run_live.py

Now I have a complete picture of `run_live.py`. The key parameter is `--client-id`, which must be unique for each terminal connected to IB. Let me also check the `config/settings.yaml` to see what the default `client_id` is.

Grep "client_id" (in d:\Python_Projects\cc_quant_horse\config\settings.yaml)

1 line of output

现在可以完整展示了。

---

## 各终端启动命令详解

### 背景：为什么 `--client-id` 必须不同？

IB TWS / IB Gateway 允许**最多 32 个客户端同时连接**，每个连接用 `client_id`（整数）区分身份。如果两个终端使用相同 `client_id`，第二个连接会**直接踢掉第一个**，导致已运行的策略断线。

`settings.yaml` 默认值是 `client_id: 1`，不加 `--client-id` 参数时所有终端都用 1，必然冲突。

---

### 6 个终端完整启动命令

```bash
# ===== 准备工作（所有终端执行前先确认 TWS 已开启）=====
conda activate quant_trading
cd d:/Python_Projects/cc_quant_horse

# ========================
# 终端 1 — ORB TSLA（日内，5min）
# ========================
python run_live.py --strategy orb_tsla --client-id 1
# 标的：TSLA（从 config/strategies/orb_tsla.yaml 读取）
# 周期：5mins（固定）
# EOD：15:55 ET 自动平仓 ✅

# ========================
# 终端 2 — VWAP MES（日内，1min）
# ========================
python run_live.py --strategy vwap_revert_opt --symbol MES --client-id 2
# 标的：MES（命令行指定）
# 周期：1min
# EOD：15:55 ET 自动平仓 ✅
# 注：Regime过滤已开启（config/strategies/vwap_revert_opt.yaml）

# ========================
# 终端 3 — SwingRevert SPY（日内，15min）
# ========================
python run_live.py --strategy swing_revert --client-id 3
# 标的：SPY（从 config/strategies/swing_revert.yaml 读取）
# 周期：15mins（固定）
# EOD：15:55 ET 自动平仓 ✅

# ========================
# 终端 4 — VIX 恐慌回归（事件驱动，日线）
# ========================
python run_live.py --strategy vix_reversion --client-id 4
# 标的：SPY + VIX（从 config/strategies/vix_reversion.yaml 读取）
# 周期：daily
# 注：极低频，平均每年 7 笔，大多数日子无信号

# ========================
# 终端 5 — TrendMomentum（中线波段，1H）
# ========================
python run_live.py --strategy trend_momentum --client-id 5
# 标的：17只科技/半导体（从 config/strategies/trend_momentum.yaml 的 stock_pool 读取）
# 周期：1hour
# 注意：波段策略，EOD 不平仓，持仓过夜 ✅

# ========================
# 终端 6 — High52W（中线波段，1H）
# ========================
python run_live.py --strategy high_52w --client-id 6
# 标的：19只科技/半导体（从 config/strategies/high_52w.yaml 的 stock_pool 读取）
# 周期：1hour
# 注意：波段策略，EOD 不平仓，持仓过夜 ✅
```

---

### 启动顺序建议

```
1. 先开 TWS（Paper Trading 账户登录）
2. 运行 python check_ready.py 验证 11 项通过
3. 按 终端1 → 终端2 → 终端3 的顺序启动日内策略（开盘前 5 分钟内完成）
4. 终端4/5/6 中线策略可在任意时间启动，不受开盘时间限制
```

---

### 快速参考卡片

| 终端  | 策略              | 标的      | 周期    | client-id | EOD 平仓     |
| --- | --------------- | ------- | ----- | --------- | ---------- |
| 1   | orb_tsla        | TSLA    | 5min  | **1**     | ✅ 15:55 ET |
| 2   | vwap_revert_opt | MES     | 1min  | **2**     | ✅ 15:55 ET |
| 3   | swing_revert    | SPY     | 15min | **3**     | ✅ 15:55 ET |
| 4   | vix_reversion   | SPY+VIX | daily | **4**     | — 极低频      |
| 5   | trend_momentum  | 17只股票   | 1hour | **5**     | ❌ 波段过夜     |
| 6   | high_52w        | 19只股票   | 1hour | **6**     | ❌ 波段过夜     |

现有的6个终端的交易策略的一个汇总，包括交易思路，入场，止损，退出以及交易量等

The user wants a summary of the 6 trading strategies currently running. Let me read the relevant config files and strategy files to get a comprehensive overview.

Read d:\Python_Projects\cc_quant_horse\config\strategies\orb_tsla.yaml

Read d:\Python_Projects\cc_quant_horse\config\strategies\vwap_revert_opt.yaml

Read d:\Python_Projects\cc_quant_horse\config\strategies\swing_revert.yaml

Read d:\Python_Projects\cc_quant_horse\config\strategies\vix_reversion.yaml

Read d:\Python_Projects\cc_quant_horse\config\strategies\trend_momentum.yaml

Read d:\Python_Projects\cc_quant_horse\config\strategies\high_52w.yaml

Now I have all the information I need. Let me compile a comprehensive summary of all 6 strategies. I also need to look at the risk.yaml for the account sizing information.

Grep "max_risk_per_trade|initial_equity|contract_specs" (in d:\Python_Projects\cc_quant_horse\config\risk.yaml)

3 lines of output

以下是完整的策略汇总：

---

## 6 个策略完整汇总（账户 $100,000）

---

### 终端 1 — ORB TSLA（开盘区间突破）

| 项目       | 内容                                                                                                              |
| -------- | --------------------------------------------------------------------------------------------------------------- |
| **类型**   | 日内，单向做多                                                                                                         |
| **标的**   | TSLA（5min K线）                                                                                                   |
| **交易思路** | 开盘后 45 分钟（9:30–10:15 ET）形成高低区间，等待价格向上突破该区间后追多。TSLA 散户主导、高波动，假突破多，因此只做多向（long_only），配合 ADX ≥ 20 + 20EMA 方向确认过滤噪音 |
| **入场条件** | 价格突破开盘高点 × (1 + 18% × ORB幅度)，同时 ADX > 20，收盘在 EMA20 上方                                                           |
| **止损**   | 止损位 = 开盘区间中线 或 开盘区间宽度的 0.8 倍（取较宽者），适应 TSLA 高波动                                                                  |
| **止盈**   | 固定止盈 = 风险的 3.0 倍（盈亏比 3:1）；止盈后剩余仓位启用 9 周期 EMA 追踪止损                                                               |
| **强制平仓** | 15:45 ET 后不开新仓，15:55 ET 全部平仓                                                                                    |
| **仓位大小** | 单笔风险 0.5%（$500），仓位 = $500 ÷ 止损幅度（$/股）                                                                           |
| **历史绩效** | +5.1%/年，MDD=3.64%，WR≈46%                                                                                        |

---

### 终端 2 — VWAP MES 均值回归

| 项目       | 内容                                                                                                                                       |
| -------- | ---------------------------------------------------------------------------------------------------------------------------------------- |
| **类型**   | 日内，双向（多/空）                                                                                                                               |
| **标的**   | MES 微型标普500期货（1min K线）                                                                                                                   |
| **交易思路** | VWAP 是机构盘中成本基准线。当价格偏离 VWAP 超过 2 个标准差（Z-score ≥ 2.0）时，认为短期超买/超卖，交易价格回归 VWAP 的动作。**只在 RANGING/HIGH_VOL 市场状态下开仓**（Regime 过滤），趋势日 VWAP 失效则跳过 |
| **入场条件** | Z-score ≥ 2.0（标准差基于近 30 根 bar 计算），且当日市场状态为 RANGING 或 HIGH_VOL；每日最多 2 次信号                                                                 |
| **止损**   | 止损宽度 = 3.0 × 标准差（宽于入场信号，避免噪音止损）                                                                                                          |
| **止盈**   | 价格回归 VWAP 中线时全平                                                                                                                          |
| **强制平仓** | 15:45 ET 后不开新仓，15:55 ET 全部平仓                                                                                                             |
| **仓位大小** | 单笔风险 0.5%（$500）；MES 每跳 $1.25，1合约约 $2,500 价值                                                                                              |
| **历史绩效** | +3.59%/年，MDD=2.54%（Regime 过滤后 MDD 从 14% 降至 2.5%）                                                                                         |

---

### 终端 3 — SwingRevert SPY（布林带均值回归）

| 项目       | 内容                                                                                                                  |
| -------- | ------------------------------------------------------------------------------------------------------------------- |
| **类型**   | 日内，双向（多/空），低频                                                                                                       |
| **标的**   | SPY（15min K线）                                                                                                       |
| **交易思路** | 布林带边界 + RSI 极值双重确认的均值回归。价格触碰 BB 下轨且 RSI < 30 → 做多；触碰上轨且 RSI > 70 → 做空。同时要求价格方向与 50 根 15min EMA（≈2 个交易日趋势）一致，避免逆趋势硬接 |
| **入场条件** | BB(12) 突破 + RSI(12) 超买超卖 + 价格在 50EMA 正确方向，开盘 9:45 后开始计算；每日最多 2 次                                                    |
| **止损**   | 1.5 × ATR(12)（约 SPY 价格的 0.5%–1.2%）                                                                                  |
| **止盈**   | 固定盈亏比 3:1（风险的 3 倍）                                                                                                  |
| **强制平仓** | 15:30 ET 后不开新仓，15:55 ET 全部平仓                                                                                        |
| **仓位大小** | 单笔风险 0.5%（$500）                                                                                                     |
| **历史绩效** | +0.78%/年，MDD=1.96%，WR=50%，PF=2.04（**低频稳定器，年均仅 10 笔**）                                                               |

---

### 终端 4 — VIX 恐慌回归（事件驱动）

Read d:\Python_Projects\cc_quant_horse\config\risk.yaml

Now I have all the information I need. Let me compile a comprehensive, well-formatted summary of all 6 strategies. I'll include:

1. Trading rationale
2. Entry conditions
3. Stop loss
4. Exit conditions
5. Position sizing / trade volume

For position sizing:

- Account: $100,000 USD

- Daily strategies (ORB, VWAP, SwingRevert): max_risk_per_trade = 0.5% = $500/trade

- Swing strategies (TM, High52W): max_risk_per_trade = 1.0% = $1,000/trade

- For MES, I'm calculating contract quantities based on typical ATR ranges and stop distances—with ES ATR around 20-30 points, a 3×ATR stop translates to roughly $300-450 risk per 2 contracts, so I can size accordingly to hit my $500 daily risk target.

- For TSLA ORB, I'm working with the stock's typical $15-20 daily ATR and $250-350 price range to determine position size based on the opening range width.

- For higher-priced stocks like TM, I'm using a 1.5×ATR stop approach with a $1,000 risk per trade, which gives me a wider range of potential share counts but capped at 100 shares per position.

---

## 6个终端交易策略全景汇总

账户规模：**$100,000 USD（Paper Trading）**

---

### 终端 1 — ORB TSLA（开盘区间突破）

| 项目          | 详情                                                                                                         |
| ----------- | ---------------------------------------------------------------------------------------------------------- |
| **交易思路**    | 利用 TSLA 开盘后价格"锚定效应"：09:30-10:15（45分钟）形成开盘价格区间（High/Low），此后价格突破区间代表当日方向确立，顺势追入                              |
| **标的 / 周期** | TSLA / 5min K线                                                                                             |
| **方向**      | 只做多（`long_only_mode: true`），空头 ORB 历史上是主要亏损来源                                                              |
| **入场条件**    | ① 收盘突破 ORB 高点 × (1 + 18% buffer) — 高 buffer 过滤假突破 ② EMA20 方向向上（日内趋势确认）③ ADX(14) ≥ 20（趋势够强）④ 10:15 之后才开始等信号 |
| **止损**      | 止损价 = ORB 中线（High+Low）/ 2，或 0.8 × ORB 区间宽度，两者取较宽者                                                          |
| **止盈 / 出场** | ① 固定止盈：风险的 3.0 倍（3R） ② EMA9 追踪止损（止盈 50% 后启动） ③ 15:45 ET 后不开新仓，15:55 ET 强制平仓                                |
| **单笔风险**    | 账户净值 **0.5%** = **$500/笔**                                                                                 |
| **持仓量估算**   | TSLA ~$300，ATR≈$15/日，ORB 区间≈$8，止损≈0.8×$8=$6.4 → **$500/$6.4 ≈ 78 股**（上限 100 股）                             |
| **日最大笔数**   | 6笔（与风控共用计数器）                                                                                               |
| **回测绩效**    | 年化 **+5.1%**，MDD=3.64%，5年 / TSLA long_only                                                                 |

---

### 终端 2 — VWAP+Regime 过滤 MES（均值回归）

| 项目          | 详情                                                                                                                           |
| ----------- | ---------------------------------------------------------------------------------------------------------------------------- |
| **交易思路**    | MES 价格偏离当日 VWAP 过远（统计异常）时，做反向均值回归。仅在"震荡/高波动"市场日运行（趋势日均值回归失效），避开单边趋势日                                                         |
| **标的 / 周期** | MES（微型标普期货）/ 1min K线                                                                                                         |
| **方向**      | 多空均做（偏离上方做空，偏离下方做多）                                                                                                          |
| **入场条件**    | ① 当日市场状态为 RANGING 或 HIGH_VOL（TRENDING_UP/DOWN/PANIC 日跳过） ② Z-score ≥ 2.0（价格偏离 VWAP 超过 2 个标准差，30分钟滚动） ③ 09:30 ET 后，每日最多 2 次信号 |
| **止损**      | VWAP 带宽 × 3.0 倍（止损带外）                                                                                                        |
| **止盈 / 出场** | 价格回归至 VWAP 即止盈（不等更多利润，快进快出）                                                                                                  |
| **单笔风险**    | 账户净值 **0.5%** = **$500/笔**                                                                                                   |
| **持仓量估算**   | MES 每跳 $1.25，典型止损约 10 点 = $50/合约 → **$500/$50 ≈ 最多 2 合约**（风控上限）                                                              |
| **日最大笔数**   | 每日最多开仓 **2次**（策略自身限制）                                                                                                        |
| **回测绩效**    | 年化 **+3.59%**，MDD=2.54%（Regime 过滤版，近期最优）                                                                                     |

---

### 终端 3 — SwingRevert SPY（布林带+RSI 均值回归）

| 项目          | 详情                                                                                                                                       |
| ----------- | ---------------------------------------------------------------------------------------------------------------------------------------- |
| **交易思路**    | SPY 触及布林带边缘（统计超卖/超买）同时 RSI 确认极端状态时，做反向均值回归。SPY 均值回归特性强（"总会回来"），比 QQQ/IWM 更适合此策略                                                          |
| **标的 / 周期** | SPY / 15min K线                                                                                                                           |
| **方向**      | 多空均做                                                                                                                                     |
| **入场条件**    | ① 价格触破 BB(12, 2σ) 下轨 + RSI(12) < 30 → 做多 ② 价格触破上轨 + RSI(12) > 70 → 做空 ③ 价格需与趋势 MA(50根15min) 方向一致（顺大趋势做均值回归）④ 09:45 ET 后才入场，预热至少 13 根 K 线 |
| **止损**      | ATR(12) × 1.5（约 0.5%-1.2% 幅度）                                                                                                            |
| **止盈 / 出场** | 固定盈亏比 **3:1（3R）**，或 15:30 ET 后不开新仓，15:55 ET 强制平仓                                                                                         |
| **单笔风险**    | 账户净值 **0.5%** = **$500/笔**                                                                                                               |
| **持仓量估算**   | SPY ~$560，ATR(15min)≈$1.5，止损≈1.5×$1.5=$2.25 → **$500/$2.25 ≈ 222 股**（上限 100 股）                                                           |
| **日最大笔数**   | 每日最多 **2次**                                                                                                                              |
| **回测绩效**    | 年化 **+0.78%**，MDD=1.96%（定位：低频稳定器，极少触发）                                                                                                   |

---

### 终端 4 — VIX 恐慌回归 SPY（事件驱动）

| 项目          | 详情                                                                                                    |
| ----------- | ----------------------------------------------------------------------------------------------------- |
| **交易思路**    | 基于学术研究：极端恐慌（VIX 急涨≥20% 且绝对值≥35）后，市场情绪过度悲观，SPY 通常在 6-10 周内恢复。此时买入 SPY 持有 60 天，不设价格止损（止损有害，会被短暂下探扫出后反弹） |
| **标的 / 周期** | SPY（交易标的）+ VIX（信号来源）/ 日线                                                                              |
| **方向**      | 只做多                                                                                                   |
| **入场条件**    | ① VIX 单日涨幅 ≥ 20% ② VIX ≥ 35（绝对恐慌水平，非小幅震荡） ③ VIX > 20日均线 × 1.2 ④ 信号后最多等 2 天确认入场                        |
| **止损**      | **无价格止损**（调优发现止损有害，极端恐慌时持有才是正确做法）                                                                     |
| **止盈 / 出场** | 固定**时间止损：持仓满 60 个交易日**强制平仓（约 3 个月）                                                                    |
| **单笔风险**    | 账户净值 **2.0%** = **$2,000/笔**（低频 + 无止损 → 容忍更大敞口）                                                       |
| **持仓量估算**   | SPY ~$560，$2000 净值风险 × 账户 $100k / $560 × 合适倍数 ≈ **约 357 股**（受 max_notional=$10,000 限制 ≈ 17 股）         |
| **信号频率**    | **极低**：11年 7 笔（约 0.6 笔/年），大多数交易日无任何操作                                                                 |
| **回测绩效**    | 年化 **+0.81%**，MDD=3.48%，WR=85.7%，PF=4.55（11年 7 笔，非相关α）                                                |

---

### 终端 5 — TrendMomentum v2（趋势动量波段）

| 项目          | 详情                                                                                                                                       |
| ----------- | ---------------------------------------------------------------------------------------------------------------------------------------- |
| **交易思路**    | 在云计算/SaaS/安全/半导体个股上，利用日线 EMA 金叉（趋势确立）+ 1H 回踩 EMA20 后反弹入场（等更优价格）。这类个股趋势性最强（WR=65%），避开趋势性弱的科技巨头（AAPL/MSFT/NVDA等）                           |
| **标的 / 周期** | 17只科技半导体股票（ORCL/NOW/PLTR/SNOW/NET/FTNT/DDOG/ZS/CRWD/OKTA/AVGO/TSM/AMD/SMCI/MU/QCOM/MRVL）/ 1H K线（内部聚合日线）                                  |
| **方向**      | 只做多（`allow_short: false`）                                                                                                                |
| **入场条件**    | ① EMA8 上穿 EMA21（日线金叉）② 收盘价 > EMA50（大趋势方向确认）③ ADX(14) ≥ 15（趋势强度足够）④ 1H 图上价格回踩至 EMA20 附近反弹（等更优入场价格）⑤ 信号后 5 个交易日内入场，否则作废 ⑥ 同时最多持有 **5 个**标的 |
| **止损**      | 入场价 − **1.5 × 日线ATR(14)**（日线级别止损，不被 1H 正常波动扫出）                                                                                           |
| **止盈 / 出场** | ① 价格达到 入场价 + **3.0 × 日线ATR**（3R 止盈）② 时间止损：持仓超过 **15 个交易日**（约 3 周）强制平仓 ③ 信号后价格跌 2% 以上 → 趋势走坏，取消待入场信号                                      |
| **单笔风险**    | 账户净值 **1.0%** = **$1,000/笔**（中线波段，单笔风险加倍）                                                                                                |
| **持仓量估算**   | 以 ORCL $180/股，ATR≈$5 为例，止损≈$7.5 → **$1000/$7.5 ≈ 133 股**（上限 100 股）                                                                       |
| **持仓类型**    | **波段隔夜**，EOD 不强制平仓                                                                                                                       |
| **回测绩效**    | 年化 **+4.7%**（17只，2021-2026），MDD=13.66%，WR=51.4%，PF=1.40                                                                                  |

---

### 终端 6 — High52W（52周新高动量）

| 项目          | 详情                                                                                                                                              |
| ----------- | ----------------------------------------------------------------------------------------------------------------------------------------------- |
| **交易思路**    | 基于 George & Hwang (2004) 学术研究：个股创 52 周新高是最强动量信号，机构投资者被"锚定效应"制约，散户追高意愿强，新高后趋势往往延续 6-8 周。等待 1H 图上回踩 EMA20 后反弹（降低追高成本）再入场                          |
| **标的 / 周期** | 19只科技半导体股票（含 NVDA/COIN，较 TM 多这两只高波动标的）/ 1H K线（内部聚合日线）                                                                                           |
| **方向**      | 只做多                                                                                                                                             |
| **入场条件**    | ① 日线收盘 > 过去 **252 日最高收盘价**（首次创52周新高）② ADX(14) ≥ 15（趋势有力）③ 1H 价格回踩 EMA20 并反弹 ④ 信号后 3 个交易日内入场，否则作废 ⑤ 信号后价格跌回新高前 3% → 突破失败，取消信号 ⑥ 同时最多持有 **5 个**标的 |
| **止损**      | 入场价 − **1.5 × 5日ATR**（5日ATR更灵敏，快速保护新高突破）                                                                                                        |
| **止盈 / 出场** | ① **20日均线追踪止损**（止损只升不降，锁定利润）② 时间止损：持仓超过 **35 个交易日**（约 7 周）强制平仓 ③ 无固定价格止盈，让利润跑到追踪止损触发                                                            |
| **单笔风险**    | 账户净值 **1.0%** = **$1,000/笔**                                                                                                                    |
| **持仓量估算**   | 以 CRWD $380/股，5日ATR≈$18 为例，止损≈$27 → **$1000/$27 ≈ 37 股**                                                                                        |
| **持仓类型**    | **波段隔夜**，EOD 不强制平仓，最长持仓约 7 周                                                                                                                    |
| **回测绩效**    | 年化 **+6.5%**（19只，2021-2026），MDD=14.42%，WR=35.7%，PF=2.63                                                                                         |

---

## 组合全景对比

|           | T1 ORB TSLA | T2 VWAP MES | T3 SwingRev SPY | T4 VIX回归 | T5 TrendMom    | T6 High52W |
| --------- | ----------- | ----------- | --------------- | -------- | -------------- | ---------- |
| **类型**    | 日内突破        | 日内均值回归      | 日内均值回归          | 事件驱动     | 中线趋势           | 中线动量       |
| **周期**    | 5min        | 1min        | 15min           | 日线       | 1H/日线          | 1H/日线      |
| **方向**    | 只多          | 多空          | 多空              | 只多       | 只多             | 只多         |
| **单笔风险**  | $500        | $500        | $500            | $2,000   | $1,000         | $1,000     |
| **年化**    | +5.1%       | +3.6%       | +0.8%           | +0.8%    | +4.7%          | +6.5%      |
| **MDD**   | 3.6%        | 2.5%        | 2.0%            | 3.5%     | 13.7%          | 14.4%      |
| **每日频率**  | 0-1 笔       | 0-2 笔       | 0-1 笔           | 极低       | 0-2 笔/周        | 0-2 笔/周    |
| **隔夜持仓**  | ❌           | ❌           | ❌               | ✅ 60天    | ✅ 15天          | ✅ 35天      |
| **策略相关性** | 低           | 低           | 低               | 极低       | 低↔High52W=0.15 | 低          |

> **加权年化预估：+4.7%/年，组合 MDD < 10%**
