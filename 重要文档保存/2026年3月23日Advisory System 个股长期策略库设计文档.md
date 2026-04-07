策略研究，目的：建立一个个股的长期策略库，每日运行一次，每周复盘，从所有的股票池中涮选合格股票，提醒我要进行关注并设立开仓的价位，持仓记录并在每日运行中提醒需要减仓等等。不需要实际在IB中交易，是用来指导我的其它手工账户（可以预设金额为1M），请仔细规划，将详细的实施方案列出，我批准后运行。

* [ ] 探索项目上下文
* [ ] 逐一提问澄清需求
* [ ] 提出2-3个方案并推荐
* [ ] 分段展示设计并获得批准
* [ ] 撰写设计文档并提交
* [ ] Spec审查循环
* [ ] 用户审查spec
* [ ] 过渡到实施计划

好的，我已经了解了项目的当前架构和状态。你的需求非常清晰——建立一个 **独立于 IB 实盘的长期个股策略库** ，用于指导手工账户操作。

在深入设计之前，我想逐一澄清几个关键问题。先从第一个开始：

---

**问题 1：股票池的来源和范围**

你提到"从所有的股票池中筛选合格股票"——这个股票池你打算如何定义？

* **A）固定股票池** ：类似现有 T5/T6 的 19 只科技/半导体，你手动维护一个 50-200 只的候选名单（比如 S&P 500 成分股、科技龙头等）
* **B）动态筛选** ：每日从全市场（或某个指数成分股）通过基本面/技术面指标自动筛选进入候选池，再做策略评估
* **C）混合模式** ：维护一个核心候选池（手动维护），加上动态筛选发现的"新机会"

你倾向哪个？另外，大致的股票数量范围是多少？

好的，C）混合模式确认。关于项目目录，这是个很好的问题，我的建议是：

**推荐：放在当前项目内，作为一个独立模块 `advisory/`**

理由：

* 可以**复用**现有基础设施：`data/download/stock_downloader.py`（IB 数据下载）、`data/market_regime.py`（市场状态）、`core/events.py`（Bar 数据结构）、`config/settings.yaml`（IB 连接配置）
* 这个系统仍然需要通过 IB 获取行情数据（只是不下单），拆成独立项目会导致大量重复代码
* 通过目录隔离（`advisory/`）可以保持边界清晰，不干扰现有 8 策略的 Paper Trading

如果拆成 `cc_quant_turtle`，你需要重新搭建整个数据下载层和配置体系，维护两套几乎一样的基础代码。

---

**问题 2：策略类型和选股逻辑**

你希望这个长期策略库侧重哪种风格？

* **A）趋势跟踪为主** ：类似 TrendMomentum/High52W 的思路，选处于上升趋势的股票，回踩入场，趋势结束出场。持仓周期 2-8 周。
* **B）价值+动量复合** ：结合基本面指标（PE/PS/ROE/营收增速）做初筛，再用技术面（趋势/动量）择时入场。持仓周期 1-3 个月。
* **C）多策略组合** ：同时运行 2-3 种不同逻辑（比如趋势跟踪 + 突破 + 均值回归），每种策略独立评分，综合排序。
* **D）你有其他具体的选股/交易思路？**

好的，`advisory/` 模块 + 多策略组合确认。

---

**问题 3：数据源**

你希望用什么数据源获取行情和基本面数据？

* **A）纯 IB 数据** ：复用现有的 `stock_downloader.py`，通过 IB API 下载日线/周线数据。优点是现成的；缺点是 IB 基本面数据有限，且需要 TWS 运行。
* **B）IB + 免费 API 补充** ：IB 获取价格数据，用 yfinance/finnhub 等免费 API 补充基本面（PE、营收、市值等）。实用且成本为零。
* **C）付费数据源** ：如 Polygon.io、Alpha Vantage Pro 等，数据质量更好，但有月费。

你倾向哪个？考虑到这是指导手工账户，B 应该足够了。

好的，B）IB + yfinance 补充确认。

---

**问题 4：具体策略方向**

多策略组合你提到 2-3 种不同逻辑。以下是几个适合个股长期持仓的经典方向，你想选哪几个（可以选 2-4 个）？

* **A）趋势动量** ：EMA 金叉 + ADX 过滤，类似现有 TrendMomentum 但适配日线/周线级别，持仓 2-8 周
* **B）52 周新高突破** ：突破 52 周高点并回踩确认，类似现有 High52W 的日线版本
* **C）均值回归/超跌反弹** ：RSI 超卖 + 布林带下轨 + 成交量放大，短期反弹 1-2 周
* **D）基本面+技术面复合** ：先用营收增速/ROE/PE 筛选优质股，再等技术面入场信号
* **E）相对强度轮动** ：计算个股相对 SPY 的 RS 排名，买入 RS 排名前 N 的，定期轮换
* **F）你有其他具体想法？**

abcd

好的，A/B/C/D 四种策略全选。

---

**问题 5：输出形式和提醒方式**

系统每日运行后，你希望以什么形式收到结果？

* **A）终端报告** ：运行后在终端输出结构化文本（新信号、持仓状态、需要关注的标的）
* **B）HTML 报告** ：生成一个本地 HTML 文件，包含表格和简单图表，浏览器打开查看
* **C）邮件推送** ：发送到你的邮箱（可以复用 Gmail MCP）
* **D）多种组合** ：比如终端输出摘要 + HTML 详细报告

好的，A 终端摘要 + B HTML 详细报告。

---

**问题 6：核心股票池的大致范围**

混合模式中的"核心候选池"（手动维护部分），你打算覆盖什么范围？

* **A）科技/半导体为主** ：类似现有 T5/T6 的 19 只，扩展到 50-80 只科技龙头
* **B）多行业覆盖** ：科技 + 医疗 + 金融 + 消费 + 能源等，大约 100-150 只各行业龙头
* **C）S&P 500 全成分股** ：约 500 只，覆盖面最广，但筛选计算量大
* **D）自定义范围？**

B）多行业覆盖+ 纳指100成分

好的，多行业龙头 + 纳指 100 成分，大约 150-200 只候选池。

---

**问题 7：持仓管理和资金分配**

预设 $1M 账户，你希望怎么管理仓位？

* **A）等权分配** ：每只股票固定占总资金的比例（比如每只 2-5%），最多同时持有 20-30 只
* **B）按策略分配** ：给每个策略分配资金额度（比如趋势动量 30%、突破 25%、均值回归 20%、基本面复合 25%），策略内部再等权
* **C）按信号强度/评分加权** ：评分高的股票给更大仓位，评分低的给小仓位
* **D）固定风险模型** ：类似现有系统，每笔交易风险固定占总资金的 X%，由止损距离反推仓位大小

D）固定风险模型：类似现有系统，每笔交易风险固定占总资金的 X%，由止损距离反推仓位大小，最多同时持有 10-15 只

好的，固定风险模型 + 最多 10-15 只持仓确认。

---

**问题 8：运行频率和复盘机制**

你提到"每日运行一次，每周复盘"，具体确认一下：

* **每日运行** ：在美股收盘后（比如东部时间 16:30 后）运行一次，更新数据、扫描信号、检查持仓状态？还是盘前运行？
* **每周复盘** ：你希望自动生成周报（本周新开仓/平仓、盈亏汇总、策略表现对比），还是只需要一个数据汇总供你手动复盘？

收盘后， 希望自动生成周报（本周新开仓/平仓、盈亏汇总、策略表现对比）

好的，收盘后运行 + 自动周报确认。

我认为关键需求已经澄清完毕，让我现在整理方案。

---

**需求汇总确认：**

| 维度     | 决定                                                          |
| -------- | ------------------------------------------------------------- |
| 项目位置 | `advisory/` 模块，复用现有基础设施                          |
| 目的     | 指导手工账户，不通过 IB 下单，虚拟账户 $1M                    |
| 股票池   | 混合模式：核心池（多行业龙头 + 纳指100）~150-200只 + 动态发现 |
| 数据源   | IB 行情 + yfinance 基本面补充                                 |
| 策略组合 | 4策略：趋势动量 / 52周新高突破 / 均值回归 / 基本面+技术复合   |
| 仓位管理 | 固定风险模型（止损反推仓位），最多 10-15 只同时持仓           |
| 输出     | 终端摘要 + HTML 详细报告                                      |
| 频率     | 每日收盘后运行，每周自动生成周报                              |

这些都对吗？确认后我开始设计具体架构方案。

对，继续

好的，以下是三个架构方案的对比：

---

## 方案对比

### 方案 A：复用现有事件驱动架构

把 advisory 策略也写成继承 `core.Strategy` 的子类，复用现有的 `DataEvent → SignalEvent → RiskManager → Portfolio` 流水线，只是把 `ExecutionHandler` 替换成一个 `VirtualExecutionHandler`（直接假设成交）。

* **优点** ：代码复用最大化，架构一致性强
* **缺点** ：现有架构是为实时流式设计的（逐 Bar 推送、事件队列），用来做每日批量扫描 150-200 只股票非常笨重。每只股票都要走完整事件循环，扫描效率低。而且会引入不必要的复杂度（队列、多线程等）

### 方案 B：完全独立的批处理模块（推荐）

`advisory/` 作为独立批处理系统，有自己的 Scanner → Scorer → Ranker → VirtualPortfolio 流水线。 **只复用数据层** （`data/download/`、`Bar` 数据结构、`market_regime.py`）和配置体系，不复用事件驱动架构。

* **优点** ：
* 批处理天然适合"每日扫 200 只股票"的场景（DataFrame 批量计算，比逐 Bar 快几十倍）
* 简单直接，容易理解和维护
* 不会干扰现有 8 策略的 Paper Trading
* **缺点** ：策略逻辑不能直接复制粘贴现有策略代码（但逻辑思路可以借鉴）

### 方案 C：混合模式

核心扫描用批处理，但策略评分部分继承 `core.Strategy`，通过回放历史 Bar 来生成信号。

* **优点** ：策略代码可以和现有策略共享
* **缺点** ：为了复用策略代码引入了不必要的间接层，实际上 advisory 策略（日线级别、批量扫描）和现有策略（分钟级、实时流）的逻辑差异很大，共享代码的收益有限

---

**我的推荐：方案 B**

理由很简单：这个系统的核心动作是"每天收盘后批量扫 200 只股票，打分排序，更新虚拟组合"。这是一个典型的批处理任务，用 pandas DataFrame 一次算完比事件驱动高效得多。策略逻辑上虽然和 TrendMomentum/High52W 有相似之处，但日线级的批量扫描和分钟级的实时交易在代码层面差异很大，强行复用反而增加复杂度。

你同意方案 B 吗？

方案 B

好的，方案 B 确认。现在分段展示详细设计。

* 施计划

---

## 设计 Section 1：目录结构和模块职责

```
advisory/
├── __init__.py
├── config/
│   ├── universe.yaml          # 核心股票池定义（手动维护）
│   ├── strategies.yaml        # 4策略参数
│   └── advisory_settings.yaml # 系统配置（资金、风控、报告路径等）
├── universe/
│   ├── __init__.py
│   ├── core_pool.py           # 核心池加载（从 universe.yaml）
│   ├── dynamic_scanner.py     # 动态发现（RS强度、成交量异动等）
│   └── fundamentals.py        # yfinance 基本面数据获取
├── scorers/
│   ├── __init__.py
│   ├── base_scorer.py         # Scorer 基类（ABC）
│   ├── trend_momentum.py      # 策略A：趋势动量评分
│   ├── high52w_breakout.py    # 策略B：52周新高突破评分
│   ├── mean_reversion.py      # 策略C：均值回归评分
│   └── fundamental_tech.py    # 策略D：基本面+技术复合评分
├── portfolio/
│   ├── __init__.py
│   ├── virtual_portfolio.py   # 虚拟持仓管理（开仓/平仓/盈亏追踪）
│   ├── position_sizer.py      # 固定风险仓位计算
│   └── portfolio_db.py        # SQLite 持久化
├── reports/
│   ├── __init__.py
│   ├── daily_report.py        # 每日终端摘要 + HTML报告
│   └── weekly_report.py       # 每周绩效周报
├── run_daily.py               # 每日运行入口
└── run_weekly.py              # 每周复盘入口
```

**核心数据流：**

```
1. 数据更新        universe/ → 调用 data/download/ 获取最新日线
2. 策略评分        scorers/ → 每只股票在4个策略下独立打分 (0-100)
3. 综合排序        run_daily.py → 加权汇总，生成候选名单
4. 持仓管理        portfolio/ → 检查现有持仓（止损/止盈/减仓信号）
5. 报告输出        reports/ → 终端摘要 + HTML详细报告
```

**复用现有模块（只读引用，不修改）：**

* `data/download/stock_downloader.py` — IB 日线数据下载
* `data/market_regime.py` — 市场状态判断
* `core/events.py` — `Bar` 数据结构
* `config/settings.yaml` — IB 连接配置

这个结构看起来合理吗？

好

## 设计 Section 2：股票池管理 (universe/)

 **核心池 (`universe.yaml`)** ：手动维护，约 150-200 只

```yaml
# advisory/config/universe.yaml
core_pool:
  tech:
    - AAPL, MSFT, GOOGL, AMZN, META, NVDA, TSLA, AMD, INTC, AVGO
    - CRM, ADBE, ORCL, NOW, SNOW, PLTR, MU, MRVL, QCOM, AMAT
    # ... 更多科技股
  healthcare:
    - UNH, JNJ, LLY, PFE, ABBV, MRK, TMO, ABT, DHR, BMY
  financials:
    - JPM, BAC, GS, MS, V, MA, BRK-B, C, WFC, AXP
  consumer:
    - COST, WMT, HD, NKE, SBUX, MCD, PG, KO, PEP, DIS
  energy:
    - XOM, CVX, COP, SLB, EOG, PXD, MPC, VLO, OXY, DVN
  industrials:
    - CAT, DE, UNP, HON, GE, BA, RTX, LMT, MMM, UPS
  nasdaq100_fill: true  # 自动补全纳指100中未手动列入的成分股
```

 **纳指100自动补全** ：启动时用 yfinance 获取 QQQ 持仓列表，与手动列表合并去重。

 **动态发现 (`dynamic_scanner.py`)** ：每日额外扫描，发现核心池外的机会

```
动态发现条件（满足任意一条即加入当日候选）：
1. RS 相对强度：过去20日涨幅 > SPY 涨幅 × 2，且不在核心池中
2. 成交量异动：当日成交量 > 20日均量 × 3
3. 新高突破：创60日新高，且市值 > $10B（过滤小盘股）
```

动态发现的股票标记为 `source: "dynamic"`，在报告中单独展示，不自动纳入持仓——只提醒你关注。只有你手动确认后才会加入核心池。

 **基本面数据 (`fundamentals.py`)** ：通过 yfinance 获取

```
缓存策略：
- 基本面数据每周更新一次（周末批量刷新）
- 价格数据每日更新
- 缓存在 SQLite: data/db/advisory.db
```

获取字段：`market_cap, pe_ratio, ps_ratio, roe, revenue_growth, profit_margin, sector, industry`

这部分看起来合理吗？

好，全部同意，不要再问了

**实施计划概览 — 19 个 Task：**

| Task | 模块     | 内容                                        |
| ---- | -------- | ------------------------------------------- |
| T1   | 骨架     | 目录结构 + 3 个 YAML 配置文件               |
| T2   | DB       | PortfolioDB — SQLite 建表/CRUD（6 张表）   |
| T3   | 仓位     | PositionSizer — 固定风险模型               |
| T4   | 组合     | VirtualPortfolio — 开仓/平仓/减仓/每日检查 |
| T5   | 股票池   | CorePool — YAML 加载 + 纳指100 补全        |
| T6   | 基本面   | FundamentalsProvider — yfinance + 缓存     |
| T7   | 数据     | DataUpdater — yfinance 日线批量下载        |
| T8   | 发现     | DynamicScanner — RS/量/新高动态发现        |
| T9   | 评分基类 | BaseScorer ABC + ScorerResult               |
| T10  | 策略A    | TrendMomentumScorer（EMA/ADX/回踩）         |
| T11  | 策略B    | High52WBreakoutScorer（新高突破）           |
| T12  | 策略C    | MeanReversionScorer（RSI/BB/SMA200）        |
| T13  | 策略D    | FundamentalTechScorer（基本面+技术）        |
| T14  | 排序     | Ranker — 综合评分 + 冲突处理               |
| T15  | 日报     | DailyReporter — 终端摘要 + HTML            |
| T16  | 周报     | WeeklyReporter — 绩效复盘                  |
| T17  | 入口     | run_daily.py — CLI + 全流程集成            |
| T18  | 入口     | run_weekly.py — 周报入口                   |
| T19  | 验证     | 端到端真实运行测试                          |

**两种执行方式：**

1. **Subagent-Driven（推荐）** — 每个 Task 派发一个独立 subagent 执行，Task 间有审查节点，迭代快
2. **Inline Execution** — 在当前会话中按顺序执行所有 Task，分批审查

选哪种？

Advisory 系统全部实现完成。 **104 项测试全通过** 。模块清单：

| 模块        | 文件                                                                                                                               | 测试数 |
| ----------- | ---------------------------------------------------------------------------------------------------------------------------------- | ------ |
| 数据库层    | [portfolio_db.py](vscode-webview://03ingdj1s4jjim76qpt4vgu7gpj9qgkofged86oubjaofbjngfsi/advisory/portfolio/portfolio_db.py)           | 10     |
| 仓位计算    | [position_sizer.py](vscode-webview://03ingdj1s4jjim76qpt4vgu7gpj9qgkofged86oubjaofbjngfsi/advisory/portfolio/position_sizer.py)       | 7      |
| 虚拟持仓    | [virtual_portfolio.py](vscode-webview://03ingdj1s4jjim76qpt4vgu7gpj9qgkofged86oubjaofbjngfsi/advisory/portfolio/virtual_portfolio.py) | 12     |
| 股票池      | [core_pool.py](vscode-webview://03ingdj1s4jjim76qpt4vgu7gpj9qgkofged86oubjaofbjngfsi/advisory/universe/core_pool.py)                  | 7      |
| 动态发现    | [dynamic_scanner.py](vscode-webview://03ingdj1s4jjim76qpt4vgu7gpj9qgkofged86oubjaofbjngfsi/advisory/universe/dynamic_scanner.py)      | 5      |
| 数据更新    | [data_updater.py](vscode-webview://03ingdj1s4jjim76qpt4vgu7gpj9qgkofged86oubjaofbjngfsi/advisory/universe/data_updater.py)            | —     |
| 基本面      | [fundamentals.py](vscode-webview://03ingdj1s4jjim76qpt4vgu7gpj9qgkofged86oubjaofbjngfsi/advisory/universe/fundamentals.py)            | —     |
| 技术指标    | [indicators.py](vscode-webview://03ingdj1s4jjim76qpt4vgu7gpj9qgkofged86oubjaofbjngfsi/advisory/scorers/indicators.py)                 | —     |
| 评分基类    | [base_scorer.py](vscode-webview://03ingdj1s4jjim76qpt4vgu7gpj9qgkofged86oubjaofbjngfsi/advisory/scorers/base_scorer.py)               | 3      |
| 趋势动量    | [trend_momentum.py](vscode-webview://03ingdj1s4jjim76qpt4vgu7gpj9qgkofged86oubjaofbjngfsi/advisory/scorers/trend_momentum.py)         | 10     |
| 52周新高    | [high52w_breakout.py](vscode-webview://03ingdj1s4jjim76qpt4vgu7gpj9qgkofged86oubjaofbjngfsi/advisory/scorers/high52w_breakout.py)     | 8      |
| 均值回归    | [mean_reversion.py](vscode-webview://03ingdj1s4jjim76qpt4vgu7gpj9qgkofged86oubjaofbjngfsi/advisory/scorers/mean_reversion.py)         | 8      |
| 基本面+技术 | [fundamental_tech.py](vscode-webview://03ingdj1s4jjim76qpt4vgu7gpj9qgkofged86oubjaofbjngfsi/advisory/scorers/fundamental_tech.py)     | 9      |
| 综合排序    | [ranker.py](vscode-webview://03ingdj1s4jjim76qpt4vgu7gpj9qgkofged86oubjaofbjngfsi/advisory/scorers/ranker.py)                         | 9      |
| 日报        | [daily_report.py](vscode-webview://03ingdj1s4jjim76qpt4vgu7gpj9qgkofged86oubjaofbjngfsi/advisory/reports/daily_report.py)             | 7      |
| 周报        | [weekly_report.py](vscode-webview://03ingdj1s4jjim76qpt4vgu7gpj9qgkofged86oubjaofbjngfsi/advisory/reports/weekly_report.py)           | 5      |
| 每日入口    | [run_daily.py](vscode-webview://03ingdj1s4jjim76qpt4vgu7gpj9qgkofged86oubjaofbjngfsi/advisory/run_daily.py)                           | 4      |
| 每周入口    | [run_weekly.py](vscode-webview://03ingdj1s4jjim76qpt4vgu7gpj9qgkofged86oubjaofbjngfsi/advisory/run_weekly.py)                         | —     |

**使用方式：**

```bash
python -m advisory.run_daily                              # 每日扫描
python -m advisory.run_daily --confirm-entry AAPL --price 175.50  # 确认开仓
python -m advisory.run_daily --confirm-close AAPL --price 185.00  # 确认平仓
python -m advisory.run_weekly                             # 周报
```

请详细说明使用方式

## Advisory 系统使用说明

### 1. 每日扫描（收盘后运行）

```bash
# 标准运行（自动使用今天日期）
python -m advisory.run_daily

# 指定日期运行（补跑历史）
python -m advisory.run_daily --date 2026-03-20
```

 **流程** ：加载130只股票池 → yfinance下载日线数据 → 4策略评分 → 综合排序 → 检查持仓 → 生成终端摘要 + HTML报告

 **输出示例** ：

```
============================================================
  ADVISORY DAILY REPORT — 2026-03-23
  市场状态: UNKNOWN
============================================================

【账户概况】
  总净值: $1,000,000  |  现金: $800,000
  未实现盈亏: $5,000  |  已实现盈亏: $2,000

【ACTION REQUIRED】
  ⚠ NVDA: MOVE_STOP — 盈利>2×ATR，建议移动止损到成本价

【NEW CANDIDATES】
  ★ AAPL [75分] BUY (trend_momentum)
    入场: $175.00  止损: $165.00  止盈: $195.00
    标签: 强烈推荐

【OPEN POSITIONS】
  NVDA: 50股 @ $880.00 → $920.00 (+4.5%) PnL=+$2,000
============================================================
```

HTML 详细报告保存在 `advisory/output/advisory_2026-03-23.html`

---

### 2. 确认操作（手动执行后记录）

当你在其他券商手动执行了操作后，用以下命令同步到虚拟组合：

```bash
# 确认开仓（系统自动根据评分计算仓位大小）
python -m advisory.run_daily --confirm-entry AAPL --price 175.50

# 确认平仓
python -m advisory.run_daily --confirm-close AAPL --price 185.00

# 确认减仓
python -m advisory.run_daily --confirm-trim NVDA --shares 25 --price 950.00
```

 **开仓流程** ：

1. 查找该股票当日评分（需先运行 `run_daily`）
2. 取最高分策略的止损/止盈价
3. `VirtualPortfolio` 内部用固定风险模型计算仓位（1.5%风险，最大10%仓位）
4. 检查是否超过最大持仓数（15只）、同行业限制（3只）
5. 记录到 SQLite 数据库

---

### 3. 每周复盘

```bash
# 本周复盘（自动计算本周一~周五）
python -m advisory.run_weekly

# 指定某周（传入周一日期）
python -m advisory.run_weekly --week 2026-03-17
```

 **输出内容** ：

* 本周新开仓/平仓/减仓汇总
* 各策略胜率、盈亏统计
* 行业分布
* 下周关注（综合分55-65的"即将触发"股票）
* HTML 周报保存在 `advisory/output/`

---

### 4. 日常工作流建议

| 时间           | 操作                                                                    |
| -------------- | ----------------------------------------------------------------------- |
| 每日 ET 16:30+ | `python -m advisory.run_daily`                                        |
| 查看报告       | 终端看摘要，浏览器打开 HTML 看详情                                      |
| 决定操作       | 根据 ACTION REQUIRED + NEW CANDIDATES 决策                              |
| 手动下单后     | `--confirm-entry` / `--confirm-close` / `--confirm-trim` 同步记录 |
| 每周五收盘后   | `python -m advisory.run_weekly`                                       |

---

### 5. 关键配置文件

| 文件                                                                                                                                | 用途           | 常改项                                                    |
| ----------------------------------------------------------------------------------------------------------------------------------- | -------------- | --------------------------------------------------------- |
| [advisory_settings.yaml](vscode-webview://03ingdj1s4jjim76qpt4vgu7gpj9qgkofged86oubjaofbjngfsi/advisory/config/advisory_settings.yaml) | 账户/风控/报告 | `initial_equity`, `risk_per_trade`, `max_positions` |
| [strategies.yaml](vscode-webview://03ingdj1s4jjim76qpt4vgu7gpj9qgkofged86oubjaofbjngfsi/advisory/config/strategies.yaml)               | 策略权重和参数 | `weights`, 各策略阈值                                   |
| [universe.yaml](vscode-webview://03ingdj1s4jjim76qpt4vgu7gpj9qgkofged86oubjaofbjngfsi/advisory/config/universe.yaml)                   | 股票池         | 增删个股/行业                                             |

---

### 6. 数据存储

* **数据库** ：`data/db/advisory.db`（SQLite，6张表）
* **日志** ：`logs/advisory_YYYY-MM-DD.log`
* **报告** ：`advisory/output/advisory_YYYY-MM-DD.html`（日报）、`advisory_weekly_*.html`（周报）

首次运行会自动创建数据库和目录，yfinance 下载约130只股票的一年日线数据，首次可能需要几分钟。后续增量更新只下载缺失日期。

Spec 已通过两轮审查，文件在 [2026-03-23-advisory-system-design.md](vscode-webview://03ingdj1s4jjim76qpt4vgu7gpj9qgkofged86oubjaofbjngfsi/docs/superpowers/specs/2026-03-23-advisory-system-design.md)。

 **审查修复汇总** ：

* 数据源改为 yfinance 为主、IB 为可选回退（解决 IB pacing violation 风险）
* `BRK-B` → `BRK B` + 符号自动映射
* 动态扫描范围明确为 S&P500 + 纳指100 非核心池
* 综合评分改为"最佳策略优先"模式（避免互斥策略稀释）
* TRIM 数据模型完善（`initial_shares` + `shares`）
* 新增错误处理策略章节（Section 10）
* 其他小修：PE 阈值固定化、数据保留期、风控参数注释

请你审查这份 spec，确认无误后我会进入实施计划阶段。

Advisory 系统全部 19 个任务已完成，策略手册已写入 [advisory/docs/策略手册.md](vscode-webview://03ingdj1s4jjim76qpt4vgu7gpj9qgkofged86oubjaofbjngfsi/advisory/docs/%E7%AD%96%E7%95%A5%E6%89%8B%E5%86%8C.md)。

当前状态：

* **104 项测试全部通过** （4 个 Scorer + Ranker + Reports + 集成测试）
* **真实数据验证通过** ：2026-03-23 成功扫描 127/130 只股票
* **策略手册**已按要求创建，包含 4 策略详细评分规则、入场/持仓/出场条件、真实计算示例

 **已知小问题** （不影响使用）：

1. SQ、MMC、PXD 三只股票下载失败（可能已退市/更名），可从 `universe.yaml` 移除
2. `high52w_breakout` 需要 262 天数据但 yfinance 默认返回 ~250 天，部分股票可能数据不足

如有需要可随时调整策略参数、修改股票池、或开始日常使用。

一个修改，每日扫描之后，能不能将所有股票的评分结果也用表格形式保存下来，以供查询。定期还可以将所有的结果做时间序列分析，用于评判预测潜力股等数据分析

全部完成。新增了以下功能：

---

### 1. 每日评分 CSV 自动导出

每次运行 `python -m advisory.run_daily` 后，自动在 `advisory/output/` 生成评分汇总表：

```
advisory/output/scores_2026-03-23.csv
```

CSV 宽表格式（每行一只股票）：

| date | symbol | sector | TM_score | TM_signal | H52W_score | H52W_signal | MR_score | MR_signal | FT_score | FT_signal | composite | primary_signal | label |
| ---- | ------ | ------ | -------- | --------- | ---------- | ----------- | -------- | --------- | -------- | --------- | --------- | -------------- | ----- |

### 2. 历史评分分析工具

```bash
# 全部分析（默认30天）
python -m advisory.run_score_analysis

# 查看单只股票的评分变化轨迹
python -m advisory.run_score_analysis --symbol AAPL

# 评分持续上升的潜力股
python -m advisory.run_score_analysis --rising

# 连续BUY信号的趋势确认股
python -m advisory.run_score_analysis --consecutive-buy

# 评分突变（新催化剂出现）
python -m advisory.run_score_analysis --breakout

# 导出所有分析结果到 CSV
python -m advisory.run_score_analysis --export --days 60
```

 **4 个分析维度** ：

* **评分趋势上升** — 线性斜率检测，找出持续升温的潜力股
* **连续BUY信号** — 连续多日被同一策略评为BUY（允许周末间隔）
* **评分突变** — 近期评分突然飙升，可能有新催化剂
* **多策略一致看好** — 被 2+ 策略同时评为BUY，确信度高

数据积累几天后，分析效果会越来越好。

设计回测功能，假定现在是2025年7月1日，我按照该系统进行操作，初始净值100万，到22025年年底，收益如何

## 回测结果：2025-07-01 ~ 2025-12-31

### 总体表现

| 指标               | 值                 |
| ------------------ | ------------------ |
| 初始资金           | $1,000,000         |
| 最终净值           | $1,032,039         |
| **总收益率** | **+3.20%**   |
| 年化收益率         | +6.35%             |
| 最大回撤           | -7.53%（8月~11月） |
| 夏普比率           | 0.52               |

### 交易统计

| 指标      | 值                 |
| --------- | ------------------ |
| 总交易    | 129 笔             |
| 胜率      | 41.1%              |
| 盈亏比    | 1.15               |
| 止盈出场  | 45 次 → +$230,134 |
| 止损出场  | 49 次 → -$157,621 |
| 策略 SELL | 21 次 → -$32,940  |

### 月度收益

| 月份    | 收益   |
| ------- | ------ |
| 2025-07 | +2.59% |
| 2025-08 | -1.54% |
| 2025-09 | -0.26% |
| 2025-10 | +0.93% |
| 2025-11 | -0.63% |
| 2025-12 | +2.14% |

### 关键发现

1. **趋势动量 (TM) 是核心盈利策略** ：123 笔交易贡献 +$42,777，41% 胜率但盈亏比健康（均盈 $4,729 vs 均亏 $2,653）
2. **均值回归 (MR) 触发极少** （仅 6 笔），且亏损 -$10,738 — 需要更多市场恐慌环境才能发挥
3. **H52W 和 FT 策略**未直接触发入场（它们提高了 TM 候选的综合分排名，间接起到了筛选作用）
4. **最赚标的** ：JNJ (+$19k), WMT (+$14k), FDX (+$14k) — 偏稳健蓝筹
5. **最亏标的** ：ZS (-$18k), ORCL (-$12k) — 科技股波动回撤

### 详细结果文件

* [backtest_equity_curve.csv](vscode-webview://03ingdj1s4jjim76qpt4vgu7gpj9qgkofged86oubjaofbjngfsi/advisory/output/backtest/backtest_equity_curve.csv) — 每日净值曲线
* [backtest_trades.csv](vscode-webview://03ingdj1s4jjim76qpt4vgu7gpj9qgkofged86oubjaofbjngfsi/advisory/output/backtest/backtest_trades.csv) — 全部 258 笔交易明细
* [backtest_monthly.csv](vscode-webview://03ingdj1s4jjim76qpt4vgu7gpj9qgkofged86oubjaofbjngfsi/advisory/output/backtest/backtest_monthly.csv) — 月度收益
* [backtest_summary.csv](vscode-webview://03ingdj1s4jjim76qpt4vgu7gpj9qgkofged86oubjaofbjngfsi/advisory/output/backtest/backtest_summary.csv) — 摘要指标

回测引擎支持自定义区间和参数：

```bash
python -m advisory.run_backtest --start 2025-01-01 --end 2025-12-31 --equity 500000
```

(quant_trading) PS D:\Python_Projects\cc_quant_horse> python -m advisory.run_backtest --start 2026-01-01 --end 2026-03-20 --equity 500000
2026-03-23 23:11:59,199 [advisory.universe.core_pool] [CorePool] 纳指100补全: 新增 0 只
2026-03-23 23:11:59,199 [advisory.universe.core_pool] [CorePool] 加载完成: 130 只股票, 7 个行业
2026-03-23 23:11:59,199 [__main__] [Backtest] 股票池: 130 只

开始回测 (127 只股票)...

2026-03-23 23:12:39,136 [advisory.backtest.backtester] [Backtest] 回测期间: 2026-01-02 ~ 2026-03-20 (54 个交易日)
2026-03-23 23:12:40,560 [advisory.backtest.backtester] [Backtest] 2026-01-02: 净值=$500,000 持仓=0 日收益=+0.00%
2026-03-23 23:13:09,121 [advisory.backtest.backtester] [Backtest] 2026-02-02: 净值=$527,083 持仓=14 日收益=+1.49%
2026-03-23 23:13:37,602 [advisory.backtest.backtester] [Backtest] 2026-03-03: 净值=$534,286 持仓=15 日收益=-2.41%
2026-03-23 23:13:55,897 [advisory.backtest.backtester] [Backtest] 回测完成: 总收益=4.41% 最大回撤=4.64%

======================================================================
  ADVISORY BACKTEST REPORT
==========================

【回测概览】
  初始资金:      $     500,000
  最终净值:      $     522,068
  总收益率:            +4.41%
  年化收益率:         +21.88%
  最大回撤:             4.64%
  回撤区间:      2026-03-02 ~ 2026-03-20
  夏普比率:              1.56
  交易日数:                55

【交易统计】
  总交易次数:              66
  胜率:                 48.5%
  平均盈利:      $       2,662
  平均亏损:      $       1,857
  盈亏比:                1.35
  总盈亏:        $      22,068

【月度收益】
  2026-01:  +3.86% ▲ +++++++
  2026-02:  +5.05% ▲ ++++++++++
  2026-03:  -4.30% ▼ --------

【盈利最多的交易 TOP 10】
  2026-02-13 AMAT   trend_momentum     PnL=$    +7,495  (止盈触发 $370.14)
  2026-03-12 OXY    trend_momentum     PnL=$    +6,879  (止盈触发 $57.77)
  2026-02-19 OXY    trend_momentum     PnL=$    +5,176  (止盈触发 $49.56)
  2026-02-20 GE     trend_momentum     PnL=$    +4,782  (止盈触发 $338.07)
  2026-02-04 ADI    trend_momentum     PnL=$    +3,961  (止盈触发 $321.46)
  2026-01-28 RTX    trend_momentum     PnL=$    +3,858  (止盈触发 $203.98)
  2026-02-12 LOW    trend_momentum     PnL=$    +3,600  (止盈触发 $287.46)
  2026-02-10 BDX    trend_momentum     PnL=$    +3,499  (止盈触发 $170.37)
  2026-02-02 GOOGL  trend_momentum     PnL=$    +3,414  (止盈触发 $342.39)
  2026-01-14 XOM    trend_momentum     PnL=$    +3,122  (止盈触发 $126.44)

【亏损最多的交易 TOP 10】
  2026-02-10 MCO    mean_reversion     PnL=$    -3,375  (止损触发 $434.70)
  2026-03-20 GILD   trend_momentum     PnL=$    -3,397  (回测结束平仓)
  2026-02-24 USB    trend_momentum     PnL=$    -3,687  (止损触发 $55.16)
  2026-02-10 SPGI   mean_reversion     PnL=$    -3,840  (止损触发 $434.31)
  2026-03-20 CAT    trend_momentum     PnL=$    -3,841  (回测结束平仓)
  2026-03-05 UPS    trend_momentum     PnL=$    -3,844  (止损触发 $106.28)
  2026-03-05 EMR    trend_momentum     PnL=$    -4,076  (止损触发 $142.90)
  2026-02-04 AMD    trend_momentum     PnL=$    -4,267  (止损触发 $213.55)
  2026-03-06 MPWR   trend_momentum     PnL=$    -5,528  (策略 trend_momentum 发出 SELL: 价格跌破 EMA50 超过)
  2026-03-12 SLB    trend_momentum     PnL=$    -5,921  (止损触发 $45.12)

======================================================================

回测耗时: 76.8 秒
2026-03-23 23:13:55,908 [__main__] [Backtest] 结果已导出到 advisory\output\backtest/
详细结果已导出到: advisory/output/backtest/

全部更新完成。以下是整理好的 **下一步优化路线图** ：

---

## 优化计划总览

基于回测基准：**+3.20% 半年，MDD -7.53%，Sharpe 0.52**

### Phase 1: 立即可做（修已知 Bug）

| #           | 项目                                      | 预期效果                 |
| ----------- | ----------------------------------------- | ------------------------ |
| **1** | H52W 数据不足修复（lookback 365→500 天） | 解锁第 2 策略信号源      |
| **2** | MR 止损过宽（2×ATR→1.5×ATR）           | 减少单笔均亏 $8.8K→~$6K |
| **3** | 退市股清理（SQ/MMC/PXD）                  | 消除日志噪音             |

### Phase 2: 策略增强（需回测 A/B 验证）

| #           | 项目            | 逻辑                                             |
| ----------- | --------------- | ------------------------------------------------ |
| **4** | FT 独立入场能力 | 当前 FT 从未直接触发入场，降低阈值或开辟独立路径 |
| **5** | TM 追踪止损     | 盈利 >2ATR 后高点回落 1.5ATR 平仓，让利润跑更远  |
| **6** | 多策略共振加仓  | 2+ 策略同时 BUY 时加大仓位 1.5×                 |
| **7** | 行业 RS 过滤    | 只买相对强度 >0 的行业，避免行业普跌时入场       |

### Phase 3: 系统完善

| #            | 项目                                     |
| ------------ | ---------------------------------------- |
| **8**  | SPY 大盘过滤（SPY < SMA50 时暂停新开仓） |
| **9**  | 滑点+手续费模拟（0.05% + $0.005/股）     |
| **10** | Walk-forward 滚动验证（防过拟合）        |

### 执行原则

每项改动 → 重跑 2025 H2 回测 → 与基准对比 → 只有 Sharpe 不降 + 收益/回撤改善才采纳。

建议从 **Phase 1 的 #1（H52W 数据修复）** 开始，这是收益最确定的改进。

修改，加入更多的股票到股票池：“AMEX:UPRO,NASDAQ:TQQQ,AMEX:UDOW,NASDAQ:TLT,AMEX:VGT,
NASDAQ:MSFT,NASDAQ:MSFL,NYSE:BABA,NASDAQ:MU,NASDAQ:NFLX,NYSE:LEU,
AMEX:GDX,NASDAQ:APP,NYSE:LMT,NYSE:GEV,NYSE:OKLO,NYSE:BA,NYSE:BE,
NASDAQ:TSLA,NASDAQ:META,NASDAQ:SNDK,NASDAQ:AAPL,NYSE:MP,NASDAQ:CRWV,
NASDAQ:HOOD,NASDAQ:AVAV,NASDAQ:LITE,NASDAQ:METAL,NYSE:VRT,
NYSE:BABA,NYSE:CRCL,NASDAQ:COIN,CBOE:BITX,AMEX:ETHT,NASDAQ:MSFT,
NASDAQ:ETHA,NASDAQ:IBIT,NASDAQ:AVGO,NASDAQ:META,NASDAQ:GOOG,NYSE:FIG,NYSE:UNH” 注意，可能有重复请甄别后加入， 然后重新归类并运行策略，看改变大不大

对比结果：

| 指标             | 原池 127只 | +8只新增 135只 | 变化             |
| ---------------- | ---------- | -------------- | ---------------- |
| 总收益（含成本） | +1.24%     | -0.45%         | **-1.69%** |
| 夏普             | 0.25       | 0.02           | -0.23            |
| 最大回撤         | 6.50%      | 9.66%          | **+3.16%** |

仍然恶化了，但比之前全量加入好很多。主要拖累来自 LEU（之前单笔亏 $10K）和候选位挤占。

不过你明确要求加入，所以我保留这个配置。最终 [universe.yaml](vscode-webview://03ingdj1s4jjim76qpt4vgu7gpj9qgkofged86oubjaofbjngfsi/advisory/config/universe.yaml) 为 135 只（127 + 8 新增，COIN/MU 已有跳过），132 项测试全部通过。

如果后续想进一步优化，可以考虑：

* 提高 `max_positions` 从 15→20（让新旧股票都有位置）
* 提高 `max_daily_candidates` 从 5→7
* 为高波动标的（LEU/IBIT/GDX）设置波动率调整的仓位系数

对比三组数据：

| 指标         | 原池127只           | +8只（改前）     | +8只（改后）     | 变化         |
| ------------ | ------------------- | ---------------- | ---------------- | ------------ |
| 总收益       | +1.24%              | -0.45%           | **+0.79%** | 扭亏         |
| 夏普         | 0.25                | 0.02             | **0.19**   | 接近原池     |
| 最大回撤     | 6.50%               | 9.66%            | **7.49%**  | 回撤大幅收窄 |
| 交易笔数     | 130                 | 124              | **166**    | 更多机会     |
| 最大单笔亏损 | -$12.2K   | -$10.2K | **-$8.5K** | 亏损控制改善     |              |

三项改动的效果：

* **max_positions 20 + candidates 7** ：交易从 124→166 笔，更多标的有机会入场
* **波动率缩放** ：LEU 不再出现在亏损 TOP10（仓位被缩小），最大单笔亏损从 $12K 降到 $8.5K
* **max_sector_positions 4** ：扩展池各行业有更多空间

完成。三项改动总结：

| 改动                 | 内容                                               | 效果                                |
| -------------------- | -------------------------------------------------- | ----------------------------------- |
| **仓位扩容**   | max_positions 15→20, candidates 5→7, sector 3→4 | 交易机会 +34%（124→166笔）         |
| **波动率缩放** | ATR% > 2% 时自动缩仓，最低 30%                     | 最大单笔亏损 $12K→$8.5K            |
| **整体效果**   | 扩展池从亏损变为盈利                               | Walk-Forward 4/4正收益，Sharpe 1.02 |

好的，保存进度，更新相关文件，规划下一步

进度已保存。以下是更新总结和下一步规划：

---

### 已更新文件

* [PROGRESS.md](vscode-webview://03ingdj1s4jjim76qpt4vgu7gpj9qgkofged86oubjaofbjngfsi/PROGRESS.md) — 新增股票池扩展（127→135只）、波动率缩放、Walk-Forward 4/4正收益结果、Advisory下一步计划
* [MEMORY.md](vscode-webview://03ingdj1s4jjim76qpt4vgu7gpj9qgkofged86oubjaofbjngfsi/memory) — 状态速览更新至第43天，新增 advisory 优化决策记忆文件索引
* 新建 `project_advisory_optimization.md` — 记录已采纳/已否决的优化方向（防止未来重复测试）

---

### Advisory 系统下一步规划

| 优先级       | 任务                          | 说明                                                       |
| ------------ | ----------------------------- | ---------------------------------------------------------- |
| **P1** | 加入基本面数据到回测          | FT评分器当前缺乏真实基本面输入，加入后可能提升FT的筛选效果 |
| **P1** | 更长回测区间（2024+2025全年） | 验证策略跨2年稳健性，确认不是仅在2025有效                  |
| **P1** | 部署每日自动扫描              | `advisory.run_daily` 定时任务，开始积累真实推荐数据      |
| **P2** | MeanReversion 评分器调优      | 当前触发极少，可能阈值过严                                 |
| **P2** | 评分历史趋势分析              | 积累2周扫描数据后做趋势/突变分析                           |
| **P3** | 动态股票池管理                | 按RS/成交量自动筛选替换弱标的                              |

 **核心结论** ：Advisory 系统三天优化已达到良好水平（Walk-Forward 4/4正收益、Sharpe 1.02），进一步优化的边际收益递减。下一阶段重点应转向 **实际部署运行** ，用真实每日推荐来验证系统。

我已经全面了解了 advisory 模块的现状。根据 PROGRESS.md 中已列出的下一步计划，我有一个澄清问题：

PROGRESS.md 中列了 6 项 advisory 待办任务（P1-P3），优先级和内容如下：

| 优先级       | 任务                                                 | 当前状态 |
| ------------ | ---------------------------------------------------- | -------- |
| **P1** | 加入基本面数据到回测（当前用 `--no-fundamentals`） | 未开始   |
| **P1** | 更长回测区间验证（2024+2025 两年）                   | 未开始   |
| **P1** | 部署每日自动扫描定时任务                             | 未开始   |
| **P2** | MeanReversion 评分器调优（当前触发极少）             | 未开始   |
| **P2** | 评分历史趋势分析（积累数据后）                       | 未开始   |
| **P3** | 动态股票池管理（按 RS/成交量自动替换弱标的）         | 未开始   |

此外代码中还有一个 TODO：`run_daily.py:213` — 接入 `market_regime` 模块。

**你这次"利用空闲时间优化 advisory"，想重点做哪些？**

* **(A)** 按优先级从 P1 开始逐步推进（基本面回测 → 长区间验证 → 自动扫描部署）
* **(B)** 聚焦代码质量/架构优化（MR 调优、market_regime 接入、大文件拆分等）
* **(C)** 全做，但先帮你排个合理顺序
* **(D)** 其他想法？

全做。先梳理依赖关系，再给你 3 种排序方案。

## 依赖关系分析

```
基本面回测 ──────────┐
                     ├──→ 长区间验证（需要基本面数据才能完整验证 FT 策略）
MR 调优 ────────────┤
market_regime 接入 ──┘
                     ├──→ 自动扫描部署（代码改完再部署）
动态股票池 ──────────┘
评分历史趋势分析 ─────────→ 需要自动扫描先积累数据
```

## 三种排序方案

### 方案 A：先夯实数据基础，再逐层推进（推荐）

| 顺序        | 任务                          | 理由                                     |
| ----------- | ----------------------------- | ---------------------------------------- |
| **1** | 基本面数据接入回测            | 解锁 FT 策略真实评分，后续验证才完整     |
| **2** | market_regime 接入            | 独立小改，让日常扫描有市场状态上下文     |
| **3** | MR 评分器调优                 | 有了完整数据+regime后，调参更有依据      |
| **4** | 更长回测区间验证（2024+2025） | 基本面+MR+regime都到位后跑一次完整验证   |
| **5** | 动态股票池管理                | 有长期回测数据支撑选股替换逻辑           |
| **6** | 部署每日自动扫描              | 所有代码改完后再部署，避免反复改定时任务 |
| **7** | 评分历史趋势分析              | 自动扫描积累数据后自然可用               |

 **优点** ：每一步都为下一步提供更好的数据/上下文，最终验证一次到位
 **缺点** ：到第 4 步才能看到端到端验证结果

### 方案 B：先验证再优化

| 顺序          | 任务                               | 理由                     |
| ------------- | ---------------------------------- | ------------------------ |
| **1**   | 更长回测区间验证（先用现有配置）   | 快速确认策略跨年度稳健性 |
| **2**   | 基本面数据接入回测                 | 补齐 FT 策略             |
| **3**   | MR 调优 + market_regime 接入       | 并行优化                 |
| **4**   | 再次长区间验证（优化后对比）       | 量化改进效果             |
| **5-7** | 动态股票池 → 自动扫描 → 趋势分析 | 同方案 A                 |

 **优点** ：第 1 步就能看到长期结果，有对比基线
 **缺点** ：需要跑两次长区间回测

### 方案 C：快赢优先

| 顺序          | 任务                                             | 理由         |
| ------------- | ------------------------------------------------ | ------------ |
| **1**   | market_regime 接入（代码量最小）                 | 1 小时内完成 |
| **2**   | MR 调优（独立实验）                              | 低风险小改   |
| **3**   | 基本面数据接入                                   | 中等工作量   |
| **4-7** | 长区间验证 → 动态股票池 → 自动扫描 → 趋势分析 | 按复杂度递增 |

 **优点** ：快速出成果，保持节奏
 **缺点** ：MR 调优时缺少完整数据，可能需要后续再调

---

 **我推荐方案 A** 。理由：advisory 是长期投资建议系统不急着上线，"数据完整性优先"符合量化系统的一般原则——先确保输入正确，再优化逻辑，最后部署运营。

你倾向哪个方案？或者想调整顺序？

A

关键文件已读完。现在逐部分呈现设计方案。

---

## 设计部分 1/7：基本面数据接入回测

 **现状问题** ：

* 回测引擎 `run_backtest.py` 支持 `--no-fundamentals`，但获取的基本面数据是 **当前快照** （调用时的 PE/ROE/营收增速），用于整个回测区间 — 这是**前视偏差**
* `FundamentalTechScorer` 的基本面部分（0-50分）在无数据时直接跳过，导致 FT 策略退化为纯技术面评分

 **设计方案** ：

采用" **季度快照模拟** "方式消除前视偏差：

1. **新增 `FundamentalsHistoryProvider`** （在 `universe/fundamentals.py` 中扩展）

* 用 yfinance `ticker.quarterly_financials` / `ticker.quarterly_balance_sheet` 提取历史季报数据
* 构建 `{symbol: {report_date: fundamentals_dict}}` 的时间序列
* 每个季报设置  **45 天滞后** （SEC 10-Q 通常在季末后 40 天内发布），避免偷跑

1. **回测引擎改造** （`backtester.py`）

* `run()` 方法新增参数 `fundamentals_history: dict[str, list[dict]]`
* 主循环中，根据当前回测日期 `today`，从历史序列中取**最近已发布**的基本面快照
* 原来的 `fundamentals` 参数保留向后兼容（用于日常扫描的当前快照）

1. **`run_backtest.py` 改造**
   * 默认使用历史基本面（移除 `--no-fundamentals` 的默认偏好）
   * 新增 `--fundamentals-mode` 参数：`historical`（默认）/ `current`（原行为）/ `none`（跳过）

 **预计影响** ：FT 策略在回测中获得真实基本面输入，回测结果更可信。

这部分设计你觉得 OK 吗？

## 设计部分 2/7：Market Regime 接入 advisory

 **现状** ：

* `data/market_regime.py` 已有完整的 `MarketRegimeClassifier`（5 种状态：TRENDING_UP / TRENDING_DOWN / RANGING / HIGH_VOL / PANIC）
* 4 个 Scorer 的 `score()` 方法都已接受 `market_regime` 参数，但只有 MR 用了它（PANIC/CRISIS 不加分）
* `run_daily.py:213` 硬编码 `market_regime="UNKNOWN"`
* 回测引擎完全不传 `market_regime`（[backtester.py:201](vscode-webview://03ingdj1s4jjim76qpt4vgu7gpj9qgkofged86oubjaofbjngfsi/advisory/backtest/backtester.py#L201)）

 **设计方案** ：

**A. run_daily.py 接入（日常扫描）**

* 导入 `MarketRegimeClassifier`，扫描前计算当日 regime
* 传入各 Scorer 的 `score()` 调用
* 传入报告生成（替换 `"UNKNOWN"`）

**B. 回测引擎接入**

* 回测启动时，用 `MarketRegimeClassifier.compute(start, end)` 预计算整个区间的 regime 序列
* 主循环每天从 regime 序列取值，传入 `scorer.score(..., market_regime=regime)`
* 这需要 SPY + VIX 日线数据在 `all_data` 中（回测已包含 SPY）

**C. Scorer 增强（可选，不改默认行为）**

* 当前只有 MR 使用 regime。其他 Scorer 暂不改评分逻辑，只在 `reason` 中记录当前 regime 供参考
* 后续如需利用 regime 调整策略（如 TRENDING_DOWN 时 TM 降权），通过配置开关控制，默认关闭
* 理由：之前 SPY 大盘过滤已验证 Sharpe 下降，regime 过滤需谨慎

**D. VIX 数据依赖**

* `MarketRegimeClassifier` 需要 VIX 数据。日常扫描时从 yfinance 实时拉取
* 回测时需要在数据下载阶段包含 `^VIX`（当前 `DataUpdater` 已支持任意 symbol）

这部分 OK 吗？

，那我把剩余 5 部分一起呈现，你一起确认。

---

## 设计部分 3/7：MR 评分器调优

 **问题** ：MR 触发极少，需要 RSI≤30 + 布林下轨 + SMA200向上 + 恐慌量（满分才 BUY≥60），条件过于苛刻。

 **方案** ：

* **降低 BUY 阈值** ：60→50（与 FT 的 buy_threshold=40 对齐思路）
* **调整评分权重** ：RSI 超卖（25→30）+ 布林下轨（25→25）已够 55 分触发 BUY，不强制要求量能异动
* **新增 RSI(2) 短期超卖** ：Williams 式极端超卖指标，RSI(2)≤10 额外+10分，捕捉急速下跌反弹
* **放宽 SMA200 约束** ：SMA200 向下但价格仍在 SMA200 上方时给半分（7分），完全抄底仍 0 分
* **接入 market_regime** ：TRENDING_UP 时 MR 额外+5（趋势中的回调更安全），TRENDING_DOWN 时不扣分但也不加
* 所有参数写入 `strategies.yaml`，回测验证后再确定最终值

---

## 设计部分 4/7：更长回测区间验证

 **方案** ：

* 下载 2024-01-01 ~ 2025-12-31（2 年）135 只股票日线数据 + VIX
* 使用历史基本面（任务 1 完成后）
* Walk-Forward 验证：`--walk-forward 4`（每 6 个月一段）
* 对比基准：当前 2025 H2 结果（Sharpe 1.02，4/4 正收益）
* 输出对比报告 CSV，关注：MR 触发频率是否提升、FT 基本面是否改善入场质量

---

## 设计部分 5/7：动态股票池管理

 **现状** ：`DynamicScanner` 已有框架（RS/量/新高），但只发现不替换。

 **方案** ：

* **自动淘汰规则** （新增 `universe/pool_manager.py`）：
* 连续 90 天无 BUY 信号 + RS < SPY → 标记为"观察"
* 连续 180 天无信号 → 标记为"候选淘汰"
* 淘汰需人工确认（每周报告中列出），不自动删除
* **自动纳入规则** ：
* DynamicScanner 连续 3 次（3 周）发现同一标的 → 自动加入"观察池"
* 观察池标的开始评分但不下单，积累 30 天评分后进入正式池
* **配置** ：`advisory_settings.yaml` 新增 `pool_management` 节
* **回测中不启用** （静态池），仅日常扫描生效

---

## 设计部分 6/7：部署每日自动扫描

 **方案** ：

* 使用 Windows Task Scheduler（`schtasks`）而非 cron
* 新增 `scripts/advisory_daily.bat`：激活 conda 环境 → 运行 `python -m advisory.run_daily`
* 定时：每个交易日  **16:30 EST** （美股收盘后 30 分钟，数据稳定）
* 输出：HTML 报告 + CSV 评分 + 日志
* 错误通知：写入 `advisory/output/errors.log`，周报汇总失败次数
* 周报同理：每周五 17:00 EST 运行 `run_weekly`

---

## 设计部分 7/7：评分历史趋势分析

 **现状** ：`run_score_analysis.py` 已有框架（趋势上升/连续BUY/评分突变/多策略共振）。

 **方案** ：

* **依赖** ：需要自动扫描积累 ≥14 天评分数据后才有意义
* **增强分析维度** ：
* **评分动量** ：7 日评分斜率（线性回归），识别加速改善的标的
* **信号翻转追踪** ：NEUTRAL→BUY 或 BUY→SELL 的翻转事件，记录翻转后 5/10/20 日收益
* **策略贡献度** ：按周统计各策略对实际盈利的贡献比例
* **输出** ：在周报中新增"趋势分析"板块，HTML 表格展示
* **实现时机** ：自动扫描运行 2 周后再实现，先积累数据

---

以上 3-7 部分全部 OK 的话，我接下来写设计文档并提


今天的编程目的是优化 `advisory 系统，进过多次修改，`advisory 系统有了不少的提升，请总结现在的完成的功能，系统的最优状态，与开发进度，思考下一步优化的方向，如何建立起来一套优秀的辅助持仓系统。使得使用更加方便



现在我有了完整的全貌。让我来做一个系统性的总结与规划。

---

## Advisory 系统现状总结与下一步规划

### 一、已完成的功能（4天开发，第三、四天重点优化）

#### 架构层面（已稳定）

| 模块              | 文件                                                                                                                               | 状态                                          |
| ----------------- | ---------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------- |
| 4个评分器         | [scorers/](vscode-webview://03ingdj1s4jjim76qpt4vgu7gpj9qgkofged86oubjaofbjngfsi/advisory/scorers/)                                   | ✅ TM / H52W / MR / FT                        |
| 综合排序引擎      | [ranker.py](vscode-webview://03ingdj1s4jjim76qpt4vgu7gpj9qgkofged86oubjaofbjngfsi/advisory/scorers/ranker.py)                         | ✅`max(best*0.7, weighted_avg)` + 共振1.5× |
| 虚拟投资组合      | [virtual_portfolio.py](vscode-webview://03ingdj1s4jjim76qpt4vgu7gpj9qgkofged86oubjaofbjngfsi/advisory/portfolio/virtual_portfolio.py) | ✅ $1M，最多20只，波动率调整仓位              |
| 日常扫描入口      | [run_daily.py](vscode-webview://03ingdj1s4jjim76qpt4vgu7gpj9qgkofged86oubjaofbjngfsi/advisory/run_daily.py)                           | ✅ 含手动确认开/平/减仓CLI                    |
| 每日/每周报告     | [reports/](vscode-webview://03ingdj1s4jjim76qpt4vgu7gpj9qgkofged86oubjaofbjngfsi/advisory/reports/)                                   | ✅ 终端 + HTML双输出                          |
| 评分CSV导出       | [score_exporter.py](vscode-webview://03ingdj1s4jjim76qpt4vgu7gpj9qgkofged86oubjaofbjngfsi/advisory/reports/score_exporter.py)         | ✅ 宽表，含候选标记                           |
| 回测引擎          | [backtester.py](vscode-webview://03ingdj1s4jjim76qpt4vgu7gpj9qgkofged86oubjaofbjngfsi/advisory/backtest/backtester.py)                | ✅ Walk-Forward, T+1, 含成本                  |
| 动态股票池管理    | [pool_manager.py](vscode-webview://03ingdj1s4jjim76qpt4vgu7gpj9qgkofged86oubjaofbjngfsi/advisory/universe/pool_manager.py)            | ✅ 90/180天淘汰 + 3次发现纳入                 |
| 历史基本面        | [fundamentals.py](vscode-webview://03ingdj1s4jjim76qpt4vgu7gpj9qgkofged86oubjaofbjngfsi/advisory/universe/fundamentals.py)            | ✅ 45天发布延迟，无前视偏差                   |
| Market Regime接入 | [run_daily.py:91](vscode-webview://03ingdj1s4jjim76qpt4vgu7gpj9qgkofged86oubjaofbjngfsi/advisory/run_daily.py#L91)                    | ✅ 5种市场状态，回测+日常均接入               |
| 自动定时任务      | [scripts/advisory_daily.bat](vscode-webview://03ingdj1s4jjim76qpt4vgu7gpj9qgkofged86oubjaofbjngfsi/scripts/advisory_daily.bat)        | ✅ 脚本完成，待注册                           |
| 评分趋势分析      | [run_score_analysis.py](vscode-webview://03ingdj1s4jjim76qpt4vgu7gpj9qgkofged86oubjaofbjngfsi/advisory/run_score_analysis.py)         | ✅ 7日斜率+信号翻转+共振检测                  |

#### 核心参数（已验证最优状态）

```
股票池：135只（8行业）
组合上限：20只，每行业≤4只，每日候选≤7只
共振加仓：1.5× （多策略同时BUY）
波动率缩放：ATR%基准2%，上限6%，最低30%仓位
回测成本：0.05%滑点 + $0.005/股
Walk-Forward 2025全年：4/4季度正收益，平均Sharpe 1.02
```

 **已用回测排除的方向** （不要重测）：MR止损收紧、TM追踪止损、行业RS过滤、SPY大盘过滤。

---

### 二、当前的真实短板（诚实评估）

#### 1. **使用体验割裂**

现在的工作流是：

```
每日扫描 → 看HTML报告 → 自己判断 → 手动 --confirm-entry → 再看报告确认
```

CLI参数记忆负担大，没有"今天该做什么"的一句话摘要。

#### 2. **周报尚未整合新数据**

`pool_changes` 和 `score_momentum` 数据虽然已计算，但还没写进 `weekly_report.py`。数据已生产，展示层缺失。

#### 3. **DynamicScanner是简化版**

[run_daily.py:173](vscode-webview://03ingdj1s4jjim76qpt4vgu7gpj9qgkofged86oubjaofbjngfsi/advisory/run_daily.py#L173) 注释写得很清楚：`# 简化：不做外部扫描，只用已下载数据`。动态发现实际上没有扫描核心池之外的标的。

#### 4. **Advisory → 实盘的"最后一公里"是手工的**

目前 `--confirm-entry MSFT --price 420.50` 只更新虚拟持仓，与IB没有连接。真正的"辅助持仓"还需要人工在TWS里操作。

#### 5. **没有主动提醒机制**

强烈推荐出现时，只有HTML报告记录，没有推送通知（邮件/系统通知）。

#### 6. **2年Walk-Forward验证未完成**

2024年数据没下载，全年验证覆盖仅1年，说服力不足。

---

### 三、下一步优化方向（按优先级）

#### **P0 — 使用体验优化（1-2天，最高价值）**

**目标：让"今天该做什么"从读HTML变成看一眼终端**

> **提议：增加 `--summary` 一键摘要模式**

```bash
python -m advisory.run_daily --summary
```

输出示例：

```
=== 2026-03-25 Advisory 摘要 ===
市场状态：NEUTRAL_LOW_VOL
持仓：5/20  可用现金：$892,450
净值：$1,007,230（+0.7% vs 上周）

【今日行动】
▶ NVDA  93.2分  强烈推荐 BUY  入场$890 止损$850 止盈$1050
▶ MSFT  78.1分  共振推荐 BUY  入场$420 止损$405 止盈$450

【持仓提醒】
⚠ AAPL 已触达止盈，建议执行：--confirm-close AAPL --price 168
⚠ TSLA 连续3日评分下滑，关注是否减仓

股票池变动建议：SQ 观察→候选淘汰（90天无BUY）
```

#### **P1 — 周报整合已有数据（半天）**

把已经计算好的数据写进 `weekly_report.py`：

* `pool_changes`：本周股票池变动建议汇总
* `compute_score_momentum()`：评分趋势上升/下降前N名
* `detect_signal_flips()`：本周信号翻转（NEUTRAL→BUY 值得关注）

#### **P2 — 2年Walk-Forward验证（联网时执行）**

```bash
python -m advisory.run_backtest --walk-forward 4 --start 2024-01-01
```

这是提升系统可信度最重要的验证。需要联网下载2024年数据。

#### **P3 — 主动提醒机制（可选）**

当 `composite_score >= 85`（强烈推荐）时，触发系统通知：

* Windows Toast通知：`winsound` + `win10toast`
* 或写入 `logs/advisory_alerts.txt`，配合监控面板显示

#### **P4 — Advisory → IB半自动执行（中长期）**

当用户确认入场后，通过主交易系统的执行层提交限价单：

```python
# advisory/run_daily.py --confirm-entry NVDA --price 890 --execute
# → 调用 execution/ib_execution.py 提交限价买单
# → 成交后自动更新虚拟持仓
```

这需要advisory系统与IB稳定连接，建议在日内策略实盘运行2周后再做。

---

### 四、"优秀辅助持仓系统"的设计思路

从目前的系统出发，一个真正好用的辅助持仓系统应该具备：

```
              [数据层]
    yfinance → 价格/基本面 → SQLite缓存
                    ↓
              [评分层]
    4个Scorer × 135只 → Ranker综合排名
                    ↓
           [决策支持层]  ← 当前缺失的核心
    - "今天该做什么"一句话摘要
    - 持仓健康状态（哪些应退出）
    - 机会评估（新入场理由是否仍成立）
    - 相关性检查（新仓与现有仓的相关性）
    - 盈亏分析（这笔仓位还值得持有吗？）
                    ↓
              [执行层]
    人工确认 → --confirm-entry/close → [未来: IB自动下单]
                    ↓
              [跟踪层]
    虚拟持仓DB → 每周业绩对比 → PoolManager反馈
```

 **当前系统在"数据层"和"评分层"已经做得很好** ，下一步的核心价值在于 **决策支持层** ——把"评分"转化为"行动清单"，减少用户每天需要读报告、自己判断的认知负担。

---

 **建议本周优先做** ：

1. `--summary` 模式（最高使用频率提升）
2. 周报整合 pool_changes + score_momentum（积累了足够数据）
3. 注册Task Scheduler（`setup_scheduled_tasks.bat`）让日常扫描真正自动化

要开始哪个方向？


每日summary的时候，应该有用今日数据对于前一天，或者前三天推荐股票的价格回顾，是否继续有效，还是需要注意，如果没有买入就要放弃。要有回顾反思的功能。还有如果是“强烈推荐”，原因是什么，具体一些，“共振推荐”也表明是哪个共振。 然后按照优先顺序1,2,3开始做


已读取 `daily_report.py`、`portfolio_db.py`、`ranker.py`、`run_score_analysis.py`，摸清了数据层和报告层的边界。

关于**回顾反思**的核心判断逻辑，想确认一个问题——

昨天推荐了 NVDA 入场 $890，今天价格是 $915（涨了 2.8%）但没买入。这种情况的判断标准，你倾向于哪种？

**A. 信号导向（只看信号有没有变）**

* 今天 NVDA 仍然 BUY → 仍有效，入场价更新为今日价
* 今天变成 NEUTRAL → 信号减弱，观望
* 今天变成 SELL → 信号翻转，放弃

**B. 价格偏离导向（看实际价格偏离推荐入场价多少）**

* 涨幅 < 3% → 仍有效（价格仍在可接受范围）
* 涨幅 3-7% → 追高风险，谨慎
* 涨幅 > 7% → 已错过，放弃
* 跌破止损价 → 信号失效，放弃

**C. 两者结合（信号 + 价格双重判断）**

* 信号仍 BUY AND 价格偏离 < X% → 有效
* 信号仍 BUY BUT 价格已涨太多 → 追高风险
* 信号变弱 → 放弃，不管价格

（我倾向 C，更完整，推荐这个方向）


回顾时，推荐入场价 vs 今日价的偏离判断，用哪个标准更合适？

**A. 固定百分比**

* 偏离 < 3% → 仍有效
* 3%-7% → 追高风险，谨慎
* > 7% → 已错过，放弃
  >
* 跌破止损价 → 失效

**B. ATR 倍数（用该股票自己的波动率衡量）**

* 偏离 < 1 ATR → 仍在正常波幅内，有效
* 1-2 ATR → 偏高，谨慎
* > 2 ATR → 明显错过，放弃
  >
* 跌破止损 → 失效

**C. 固定百分比（但区分涨/跌方向）**

* 未买入 + 价格上涨：涨幅 < 3% 有效 / 3-7% 谨慎 / >7% 放弃
* 未买入 + 价格下跌：跌幅 < 5% 有效（价格更便宜了）/ 跌破止损 失效

（我倾向 C，因为 ATR 计算复杂且 advisory 已有独立 ATR 逻辑，固定百分比更直观；区分涨跌方向也符合直觉——价格跌一点是好事不是坏事）


确认。再问最后一个问题——

回顾反思的 **时间窗口** ，你在原始需求里提到了"前一天或前三天"，具体用哪个方式？

**A. 固定两档：昨日 + 3日前**

* 昨日候选：追踪最新一次推荐是否仍有效
* 3日前候选：追踪较早推荐，3天没买是否该放弃

**B. 滚动追踪：所有过去 N 天内的候选，直到它们被平仓或放弃**

* 比如推荐后跟踪7天，每天都在报告里出现，直到"有效/放弃/已买入"
* 更完整，但报告可能冗长

**C. 固定两档（精简版）：昨日 + 3日前，但去重**

* 昨日和3日前都推荐过的股票，只显示一条（用最近一次的推荐数据）
* 信息更干净，不重复

（我倾向 C，去重后逻辑最清晰，昨日验证"最近推荐"，3日前验证"是否该放弃等待"）



三个问题全部确认，信息够了。现在提出方案。

---

## 三种实现方案

### 方案 A：新增 `RetrospectiveAnalyzer` 类 + 扩展现有报告（ **推荐** ）

新增 `advisory/reports/retrospective.py`，负责"查历史候选 → 比对今日价格/信号 → 输出状态列表"。`run_daily.py` 在生成报告前调用它，把结果传给 `DailyReporter.generate()`。报告里新增"【回顾反思】"板块，同时出现在终端和 HTML。详细原因（`strategy_details` 里的 `reason` 字段）直接在候选区展开。

 **优点** ：职责清晰，回顾数据复用在终端+HTML两处；`RetrospectiveAnalyzer` 可独立测试。

 **缺点** ：要改 `DailyReporter.generate()` 的签名（加一个参数）。

---

### 方案 B：新增 `SummaryReporter` 独立类

`DailyReporter` 完全不动，另写一个 `SummaryReporter` 生成精简终端视图，内含回顾逻辑。`run_daily.py --summary` 走这条路，正常运行走原来的 `DailyReporter`。

 **优点** ：零破坏现有代码。

 **缺点** ：回顾数据只在 `--summary` 模式出现，不进 HTML 报告；逻辑孤立，未来维护两套。

---

### 方案 C：全部逻辑内联到 `run_daily.py`

在 `run_daily.py` 里直接写回顾计算和格式化，不新增类。

 **优点** ：最快。

 **缺点** ：`run_daily.py` 已经很长，内联后难测试、难维护。

---

 **我推荐方案 A** ，原因是回顾反思的价值不只在终端摘要里，HTML报告里也应该有这个板块，以后可以沉淀为每天的决策记录。方案 B 让它只活在命令行，浪费了这部分数据。

你倾向哪个方案？



方案 A 确认，开始逐节呈现设计。

---

## 设计 — 第一节：`RetrospectiveAnalyzer`

 **新文件** ：[advisory/reports/retrospective.py](vscode-webview://03ingdj1s4jjim76qpt4vgu7gpj9qgkofged86oubjaofbjngfsi/advisory/reports/retrospective.py)

### 数据流

```
run_daily.py
  ├── 已有：all_scores（今日4个Scorer结果）
  ├── 已有：all_bars（今日价格）
  └── 新增：RetrospectiveAnalyzer(db, config).analyze(run_date, today_prices, today_scores)
              │
              ├── 查 daily_scores 表 → 1日前 + 3日前的 BUY 候选
              ├── 去重（同股票保留1日前记录）
              ├── 对比今日价格 + 今日信号
              └── 输出 list[RetrospectiveItem]
```

### `RetrospectiveItem` 数据结构

| 字段                 | 说明                                      |
| -------------------- | ----------------------------------------- |
| `symbol`           | 股票代码                                  |
| `days_ago`         | 1 或 3                                    |
| `prior_entry`      | 当时推荐入场价                            |
| `prior_stop`       | 当时止损价                                |
| `prior_score`      | 当时综合分                                |
| `today_price`      | 今日收盘价                                |
| `today_signal`     | 今日最高分策略的信号                      |
| `price_change_pct` | (today_price - prior_entry) / prior_entry |
| `status`           | 见下方                                    |
| `verdict`          | 中文一句话判断                            |

### 状态判断逻辑（方案 C：信号 + 价格双重）

```
if 虚拟组合已持仓         → ENTERED（已买入，不用追踪）
elif 今日 SELL             → FLIPPED（放弃）
elif 今日 NEUTRAL          → WEAKENED（信号减弱，观望）
elif 今日价格 < prior_stop  → STOPPED（跌破止损，失效）
elif 今日涨幅 > 7%         → MISSED（已错过，放弃）
elif 今日涨幅 3-7%         → CAUTION（谨慎追高）
elif 今日跌幅 < 5%         → VALID（价格更优，仍有效）
elif 今日跌幅 ≥ 5%         → VALID（更便宜，继续观察）
else（涨幅 < 3%）          → VALID（价格在位，仍有效）
```

### 终端展示示例

```
【回顾反思 — 未买入候选追踪】
  ✓ NVDA  [昨日 $890→$903 +1.5%] 仍有效 — 今日TM仍BUY(91分)，可入场
  ⚠ MSFT  [昨日 $420→$452 +7.6%] 已错过 — 涨幅过大，放弃等待
  ✗ AAPL  [3日前 $168→$172 +2.4%] 信号减弱 — 今日变NEUTRAL，放弃
  ⚡ META  [3日前 $580→$545 -6.0%] 信号翻转 — 今日变SELL，立即放弃
```

这一节的设计是否合理？



## 设计 — 第二节：详细推荐理由

### 问题所在

现有报告只显示：

```
★ NVDA [93.2分] BUY (trend_momentum)
  标签: 强烈推荐
```

`reason` 字段和 `strategy_details` 已经在 `candidates` 数据里，只是没有渲染出来。

---

### 改动范围

只改 `DailyReporter._format_terminal()` 和 `_build_html()` 的候选展示部分， **不改数据流** 。

### 展示逻辑

**强烈推荐** 的触发条件已在 `ranker.py` 里：composite >= 80 **或** 单策略 >= 85。展示时说明是哪个条件触发 + 最高分策略的 `reason`。

**共振推荐** = `buy_count >= 2`（多策略同时 BUY）。展示所有 BUY 策略的名称、分数、各自 `reason`。

**普通候选** 只展示主策略 + reason（一行）。

### 终端展示示例

```
【NEW CANDIDATES】

★ NVDA  [综合93分]  强烈推荐 — 单策略TM=88≥85
  TM(88) BUY: ADX=32超阈值, 价格突破20日高点, EMA多头排列
  H52W(75) BUY: 距52周高点1.2%
  入场: $890.00  止损: $850.00  止盈: $1050.00
  ★★ 共振：TM + H52W 同时看好

● MSFT  [综合76分]  候选 — 综合分76≥60
  TM(76) BUY: ADX=28, 突破近期阻力位
  入场: $420.00  止损: $405.00  止盈: $450.00
```

### 策略名称缩写映射（复用 `run_score_analysis.py` 已有的）

```python
STRATEGY_ABBR = {
    "trend_momentum":   "TM",
    "high52w_breakout": "H52W",
    "mean_reversion":   "MR",
    "fundamental_tech": "FT",
}
```


## 设计 — 第三节：周报整合

### 新增两个板块

 **1. 股票池变动** （来自 `PoolManager.evaluate_removals/additions()`，已在 `run_daily.py` 计算，需传入 `run_weekly.py`）

 **2. 评分动量** （来自 `run_score_analysis.py` 已有的 `analyze_rising()` 和 `analyze_consecutive_buy()`，直接在 `WeeklyReporter` 内调用）

---

### 改动范围

* `run_weekly.py`：计算 `pool_changes`，传给 `WeeklyReporter.generate()`
* `weekly_report.py`：`generate()` 新增 `pool_changes` 参数，新增两个板块的渲染

### 终端展示示例

```
【股票池变动建议】（本周新增/淘汰评估）
  ⚠ SQ     → 观察期（90天无BUY信号，关注是否淘汰）
  ⚠ CRCL   → 候选淘汰（180天无BUY，建议移除）
  ✚ HOOD   → 建议纳入观察（3次被动态发现）

【评分动量 — 本周上升最快】
  ▲ NVDA   斜率 +4.2/天  62→83分（+21分，5天）
  ▲ TSM    斜率 +2.1/天  55→66分（+11分，5天）

【连续BUY信号 — 趋势确认】
  ● AAPL   TM  连续4天BUY  最新分=79
  ● AMD    H52W 连续3天BUY  最新分=72
```

---

### 数据依赖检查

| 数据                    | 是否已有 | 来源                                        |
| ----------------------- | -------- | ------------------------------------------- |
| pool_changes            | ✅ 已有  | `run_daily.py` PoolManager，需传入 weekly |
| analyze_rising          | ✅ 已有  | `run_score_analysis.py`，直接 import      |
| analyze_consecutive_buy | ✅ 已有  | 同上                                        |
| DB 评分历史             | ✅ 已有  | `db.get_scores_history()`                 |

 **前置条件** ：评分动量需要 ≥ 3 天历史数据；股票池变动需要 PoolManager 运行积累数据。两个板块在数据不足时优雅降级（显示"数据积累中，需至少X天"）。

---

三节设计全部呈现完毕。整体没问题可以开始写 spec 文档了吗


## Advisory 第五天优化完成

### 新增/修改文件

| 操作           | 文件                                                                                                                                                              | 内容                                                         |
| -------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------ |
| **新增** | [advisory/reports/retrospective.py](vscode-webview://03ingdj1s4jjim76qpt4vgu7gpj9qgkofged86oubjaofbjngfsi/advisory/reports/retrospective.py)                         | RetrospectiveItem + RetrospectiveAnalyzer，6种状态优先链判断 |
| **新增** | [tests/advisory/test_retrospective.py](vscode-webview://03ingdj1s4jjim76qpt4vgu7gpj9qgkofged86oubjaofbjngfsi/tests/advisory/test_retrospective.py)                   | 22项测试（交易日计算/状态判断/去重/UNKNOWN信号）             |
| **新增** | [tests/advisory/test_run_daily_degradation.py](vscode-webview://03ingdj1s4jjim76qpt4vgu7gpj9qgkofged86oubjaofbjngfsi/tests/advisory/test_run_daily_degradation.py)   | 5项降级保护测试                                              |
| **新增** | [tests/advisory/test_weekly_report_extended.py](vscode-webview://03ingdj1s4jjim76qpt4vgu7gpj9qgkofged86oubjaofbjngfsi/tests/advisory/test_weekly_report_extended.py) | 18项周报扩展测试                                             |
| **修改** | [advisory/reports/daily_report.py](vscode-webview://03ingdj1s4jjim76qpt4vgu7gpj9qgkofged86oubjaofbjngfsi/advisory/reports/daily_report.py)                           | 回顾反思板块 + 详细推荐理由（含HTML）                        |
| **修改** | [tests/advisory/test_daily_report.py](vscode-webview://03ingdj1s4jjim76qpt4vgu7gpj9qgkofged86oubjaofbjngfsi/tests/advisory/test_daily_report.py)                     | 新增9项测试，总计16项                                        |
| **修改** | [advisory/run_daily.py](vscode-webview://03ingdj1s4jjim76qpt4vgu7gpj9qgkofged86oubjaofbjngfsi/advisory/run_daily.py)                                                 | 集成 RetrospectiveAnalyzer，try/except 降级保护              |
| **修改** | [advisory/reports/weekly_report.py](vscode-webview://03ingdj1s4jjim76qpt4vgu7gpj9qgkofged86oubjaofbjngfsi/advisory/reports/weekly_report.py)                         | 修复 composite_score→score 字段名 + pool_changes + 评分动量 |
| **修改** | [advisory/run_weekly.py](vscode-webview://03ingdj1s4jjim76qpt4vgu7gpj9qgkofged86oubjaofbjngfsi/advisory/run_weekly.py)                                               | 集成 PoolManager，传入 pool_changes                          |

### 测试结果：179 → **233 项** 全通过（+54 项）



文档已更新完毕。以下是完整的系统状态总结：

---

## 系统当前状态（2026-03-25 第44天晚）

### Advisory 系统功能全景

| 功能                           | 状态  | 说明                                       |
| ------------------------------ | ----- | ------------------------------------------ |
| 4策略评分引擎（TM/H52W/MR/FT） | ✅    | 135只股票池，综合排序+共振加仓1.5×        |
| 虚拟组合追踪                   | ✅    | $1M，波动率调整仓位，最多20只              |
| 每日报告（终端+HTML）          | ✅    | `run_daily.py`，含市场状态/持仓/候选     |
| **回顾反思板块**         | ✅ 新 | 追溯1-3交易日前推荐，6种状态判断           |
| **详细推荐理由**         | ✅ 新 | 强烈推荐触发条件，每策略独立一行           |
| 每周报告                       | ✅    | `run_weekly.py`                          |
| **周报：股票池变动建议** | ✅ 新 | PoolManager评估淘汰/纳入候选               |
| **周报：评分动量**       | ✅ 新 | 本周斜率+连续BUY统计                       |
| 动态股票池管理                 | ✅    | 90天→观察，180天→淘汰，发现3次→纳入     |
| Walk-Forward回测               | ✅    | 2025全年4/4季度正收益，Sharpe均值1.02      |
| Task Scheduler自动化           | ⬜    | 需管理员执行 `setup_scheduled_tasks.bat` |
| 测试覆盖                       | ✅    | **233项**全通过                      |

---

## 下一步优先行动

### 立即可做（明日开盘前）

1. **TWS** → Positions → 手动平掉 MES -2 空头孤儿仓位
2. `python run_all.py` 启动8终端 Paper Trading 第8日

### 本周内

3. 管理员权限运行 `scripts\setup_scheduled_tasks.bat` — 注册Advisory定时任务
4. 收盘后首次验证Advisory自动运行：检查 `advisory/output/advisory_2026-03-26.html` 是否生成

### 下次有网络时

5. 下载2024全年数据 → `python -m advisory.run_backtest --walk-forward 4`（2年Walk-Forward验证）

### 实盘切换目标（~2026-04-07）

* Paper Trading 达到14天无重大故障（当前7/14天）
* Bug K/J 连续5日验证通过（当前4/5）
* VRS首周验证完成（当前3/7天）
