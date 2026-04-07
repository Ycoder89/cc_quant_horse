# cc_quant_horse — 量化交易系统完整规划
> 基于 `trading_system_architecture.docx` 防架构债务原则 + `ref_wenfeng_quant_2026` 现有代码迁移

---

## 一、旧系统问题诊断

| 问题 | 旧系统现状 | 新系统解决方案 |
|------|-----------|---------------|
| 策略直接调用 IB API | `live_engine.py` 直接 import ib_insync | 所有 IB 调用隔离在 `execution/` 层 |
| 数据库路径硬编码 | `futures_market_data.db` 路径散落在各脚本 | 统一 `config/settings.yaml` 管理 |
| 回测与实盘两套代码 | `DT_ES_NQ_orb_backtesting.py` 和 `live_engine.py` 完全独立 | 同一策略类，切换 DataHandler + ExecutionHandler |
| 无统一事件流 | 函数调用链，无法精确控制执行顺序 | 事件队列：DataEvent → SignalEvent → OrderEvent → FillEvent |
| 配置管理混乱 | `config.ini` + 代码内硬编码参数混用 | 统一 YAML，代码零硬编码 |
| 无单元测试 | 无 `tests/` 目录 | MockBroker 支持不连 IB 运行测试 |
| 多个数据库无统一接口 | `quant_data.db` + `futures_market_data.db` 各自为政 | 统一 `DataHandler` 抽象基类管理 |

---

## 二、系统目标

- **交易标的**：美股期货（ES / MES / NQ / MNQ）+ 美股 ETF（SPY / QQQ / IWM）
- **经纪商**：Interactive Brokers（ib_insync）
- **账户规模**：$100,000
- **运行平台**：Windows 11 + Python 3.11（conda 虚拟环境 `quant_trading`）
- **核心策略**：ORB、VWAP均值回归、趋势追踪、动量金字塔（从旧系统迁移）

---

## 三、目录结构（最终形态）

```
cc_quant_horse/
│
├── core/                          # ★ 核心抽象层（接口定义，只改这里会影响全局）
│   ├── __init__.py
│   ├── events.py                  # DataEvent, SignalEvent, OrderEvent, FillEvent, Bar
│   ├── data_handler.py            # 抽象基类：DataHandler
│   ├── strategy.py                # 抽象基类：Strategy
│   ├── risk_manager.py            # 抽象基类：RiskManager
│   ├── execution_handler.py       # 抽象基类：ExecutionHandler
│   └── portfolio.py               # 抽象基类：Portfolio
│
├── data/                          # 数据层实现
│   ├── ib_live_handler.py         # 实时 IB 数据（继承 DataHandler）
│   ├── historical_handler.py      # SQLite 历史数据（继承 DataHandler，回测用）
│   ├── download/                  # 数据下载工具（非交易时段运行）
│   │   ├── futures_downloader.py  # 迁移自旧 future_download_manager.py
│   │   └── stock_downloader.py    # 迁移自旧 stock_download_manager.py
│   └── db/                        # SQLite 数据库文件存放目录
│       ├── futures_data.db        # 期货数据（原 futures_market_data.db）
│       └── stocks_data.db         # 股票/ETF数据（原 quant_data.db）
│
├── strategies/                    # 策略实现（全部继承 core.Strategy）
│   ├── __init__.py
│   ├── orb.py                     # 开盘突破策略（迁移自旧 DT_ES_NQ_orb_backtesting.py）
│   ├── vwap_revert.py             # VWAP 均值回归（迁移自旧 GPT_ref_code/strategies/）
│   ├── trend_pullback.py          # 趋势回调策略
│   └── momentum_pyramid.py        # 动量金字塔策略（迁移自旧 3_live_momentum_pyramid_trader.py）
│
├── risk/                          # 风控层实现
│   ├── position_sizer.py          # 仓位计算（ATR法/固定比例法）
│   └── risk_manager.py            # 风控规则引擎（继承 core.RiskManager）
│
├── execution/                     # 执行层
│   ├── ib_execution.py            # 真实 IB 执行（继承 core.ExecutionHandler）
│   ├── simulated_execution.py     # 回测模拟执行（继承 core.ExecutionHandler）
│   └── ib_connection.py           # IB 连接管理（单例模式，防多连接冲突）
│
├── portfolio/                     # 组合管理
│   └── portfolio.py               # 持仓追踪、PnL 计算（继承 core.Portfolio）
│
├── backtest/                      # 回测引擎
│   ├── engine.py                  # 事件循环 + 绩效统计
│   └── reporter.py                # 回测报告生成（CSV + PNG 图表）
│
├── live/                          # 实盘运行
│   └── trader.py                  # 实盘事件循环
│
├── config/                        # ★ 所有配置（代码零硬编码）
│   ├── settings.yaml              # 主配置：IB连接、数据库路径、账户参数
│   ├── risk.yaml                  # 风控参数：单笔风险、日内限额、最大仓位
│   └── strategies/                # 各策略独立配置
│       ├── orb.yaml
│       ├── vwap_revert.yaml
│       ├── trend_pullback.yaml
│       └── momentum_pyramid.yaml
│
├── research/                      # Jupyter 研究（不进生产代码）
│   └── notebooks/
│
├── tests/                         # 单元测试
│   ├── conftest.py                # MockBroker、MockDataHandler
│   ├── test_events.py
│   ├── test_strategies.py         # 策略测试（不连IB）
│   ├── test_risk.py
│   └── test_backtest_engine.py
│
├── logs/                          # 日志输出
├── results/                       # 回测结果输出（CSV + PNG）
│
├── run_backtest.py                # 入口：运行回测
├── run_live.py                    # 入口：启动实盘
├── run_download.py                # 入口：数据下载
│
├── CLAUDE.md                      # Claude Code 项目约束文件（AI工作说明书）
├── SYSTEM_PLAN.md                 # 本文件
├── requirements.txt               # 依赖列表
└── .gitignore
```

---

## 四、核心架构原则（不可违反）

### 原则 1：事件驱动流向（严格单向）
```
DataEvent
    ↓
Strategy.on_bar()  → emit SignalEvent
    ↓
RiskManager.on_signal()  → emit OrderEvent
    ↓
ExecutionHandler.on_order()  → emit FillEvent
    ↓
Portfolio.on_fill()  → 更新持仓/PnL
```

### 原则 2：经纪商接口抽象
- 策略代码中**禁止** `import ib_insync`
- 切换回测/实盘只需：`SimulatedExecutionHandler` ↔ `IBExecutionHandler`
- 单元测试使用 `MockBroker`，完全不需要 IB 连接

### 原则 3：统一数据对象
```python
@dataclass
class Bar:
    symbol: str
    timestamp: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float
    timeframe: str   # '1min', '5min', '1hour', 'daily'
```
策略层只接受 `Bar` 对象，**禁止**直接传递 `pd.DataFrame`

### 原则 4：配置文件统一管理
- 所有路径、参数在 `config/settings.yaml` 中定义
- 数据库路径：`config/settings.yaml` → `database.futures_path`
- IB 连接：`config/settings.yaml` → `ib.host`, `ib.port`, `ib.client_id`

### 原则 5：回测与实盘共享策略代码
策略类只实现信号逻辑，完全不知道数据来自 SQLite 还是 IB 实时 feed

---

## 五、配置文件设计

### `config/settings.yaml`（主配置）
```yaml
# Interactive Brokers 连接
ib:
  host: "127.0.0.1"
  port: 7497          # Paper Trading: 7497 | Live: 7496
  client_id: 1
  timeout: 30

# 数据库路径（相对项目根目录）
database:
  futures_path: "data/db/futures_data.db"
  stocks_path: "data/db/stocks_data.db"

# 账户
account:
  initial_equity: 100000
  currency: "USD"

# 交易标的
symbols:
  futures: ["MES", "MNQ", "ES", "NQ"]
  stocks: ["SPY", "QQQ", "IWM"]
  indices: ["VIX", "SPX", "NDX"]

# 日志
logging:
  level: "INFO"
  file: "logs/trading.log"
  rotation: "daily"
```

### `config/risk.yaml`（风控参数）
```yaml
risk:
  max_risk_per_trade: 0.005    # 0.5% 账户净值（与旧系统保持一致）
  max_daily_loss: 0.06         # 6% 日内最大亏损
  max_consecutive_losses: 2    # 连续亏损 2 次停止（与旧系统保持一致）
  max_trades_per_day: 6        # 每日最多交易次数
  max_position_pct: 0.20       # 单仓最大 20% 账户

contract_specs:
  ES:
    tick_size: 0.25
    tick_value: 12.50
  MES:
    tick_size: 0.25
    tick_value: 1.25
  NQ:
    tick_size: 0.25
    tick_value: 5.00
  MNQ:
    tick_size: 0.25
    tick_value: 0.50
```

---

## 六、策略迁移对照表

| 旧策略文件 | 新策略文件 | 迁移要点 |
|-----------|-----------|---------|
| `DT_ES_NQ_orb_backtesting.py` | `strategies/orb.py` | 去除 IB 依赖，实现 `on_bar()` |
| `GPT_ref_code/strategies/vwap_revert.py` | `strategies/vwap_revert.py` | 改用统一 `Bar` 对象 |
| `GPT_ref_code/strategies/trend_pullback.py` | `strategies/trend_pullback.py` | 改用统一 `Bar` 对象 |
| `3_live_momentum_pyramid_trader.py` | `strategies/momentum_pyramid.py` | 去除 IB 依赖，实现 `on_bar()` |
| `data/data_handler/future_download_manager.py` | `data/download/futures_downloader.py` | 路径改从 YAML 读取 |
| `data/data_handler/ib_data_fetcher.py` | `data/ib_live_handler.py` | 改为 DataHandler 抽象基类实现 |

---

## 七、12个月开发路线图

### 阶段零：架构基石（第1-2周）——最关键，不可压缩

| 任务 | 交付物 | 验收标准 |
|------|--------|---------|
| 设计所有 `core/` 抽象基类 | `core/*.py` 全部完成 | 无任何实现代码，只有抽象方法 + dataclass |
| 编写 `CLAUDE.md` | 项目 AI 工作说明书 | 包含架构约束、禁止行为、命名规范 |
| 搭建测试框架 | `tests/conftest.py` + MockBroker | 不连 IB 可运行所有测试 |
| 设计配置文件体系 | `config/settings.yaml` + `config/risk.yaml` | 无硬编码参数在代码中 |
| 初始化 Git 仓库 | `.gitignore`, 分支策略 | main/dev/feature 分支规范 |

**本阶段结束标志**：`python -m pytest tests/` 能运行（即使测试为空），不连IB也不报错

---

### 阶段一：数据层（第3-4周）

| 任务 | 关键文件 |
|------|---------|
| 实现 `HistoricalDataHandler` | `data/historical_handler.py` |
| 迁移期货下载器 | `data/download/futures_downloader.py` |
| 迁移股票下载器 | `data/download/stock_downloader.py` |
| 数据库统一到 `data/db/` 目录 | 修改路径配置 |
| 数据质量检查（缺口检测）| 集成到下载器 |

**阶段验收**：用 `HistoricalDataHandler` + MockBroker 能跑通完整事件循环，无需 IB 连接

---

### 阶段二：策略 + 回测引擎（第5-8周）

| 任务 | 关键文件 |
|------|---------|
| 实现 `SimulatedExecutionHandler` | `execution/simulated_execution.py` |
| 实现 `BasicRiskManager` | `risk/risk_manager.py` |
| 实现 `Portfolio` | `portfolio/portfolio.py` |
| 实现回测事件循环 | `backtest/engine.py` |
| 迁移 ORB 策略（首个策略） | `strategies/orb.py` |
| 回测报告生成 | `backtest/reporter.py` |
| 迁移其余 3 个策略 | `strategies/*.py` |

**阶段验收**：
- `python run_backtest.py --strategy orb --symbol MES --start 2024-01-01` 能输出完整回测结果
- ORB 策略代码中无 `ib_insync` 字样
- 回测结果与旧系统 `backtests/*.csv` 数据基本吻合

---

### 阶段三：实盘接入（第9-11周）

| 任务 | 关键文件 |
|------|---------|
| IB 连接管理（单例） | `execution/ib_connection.py` |
| 实现 `IBExecutionHandler` | `execution/ib_execution.py` |
| 实盘数据处理器 | `data/ib_live_handler.py` |
| 实盘事件循环 | `live/trader.py` |
| Paper Trading 测试 | IB 端口 7497 |

**阶段验收**：策略代码**零改动**，broker 从 `SimulatedExecutionHandler` 切换到 `IBExecutionHandler`

---

### 阶段四：监控与运营（第12-16周）

| 任务 | 说明 |
|------|------|
| 结构化日志系统 | 每笔交易完整记录，每日日志文件 |
| 每日 PnL 报告 | 自动生成 + 可选邮件推送 |
| 异常告警 | 连接断线、止损触发、连续亏损警报 |
| 持仓看板 | 终端实时展示持仓 + 当日盈亏 |

---

### 阶段五：多策略扩展（第17周起）

此时扩展策略成本极低：
1. 新建 `strategies/new_strategy.py`，继承 `Strategy`，只实现 `on_bar()`
2. 在 `config/strategies/new_strategy.yaml` 添加参数
3. 零改动现有代码，直接并行运行多个策略

---

## 八、扩展性检查清单（每阶段完成后必过）

| 检查项 | 合格标准 |
|--------|---------|
| 策略独立性 | `grep -r "ib_insync" strategies/` 返回空 |
| 配置外置 | `grep -r "127.0.0.1\|7496\|7497" strategies/` 返回空 |
| 事件纯净 | Strategy 只调用 `emit_signal()`，不调用 `execute_order()` |
| 测试覆盖 | 核心路径测试可运行（不连 IB） |
| 连接单例 | 全局只有一个 IB 连接实例 |
| 日志完整 | 每笔 Fill 有 symbol/qty/price/timestamp 记录 |
| 风控不可绕过 | 所有 OrderEvent 必须经过 RiskManager |

---

## 九、技术栈

| 模块 | 技术选择 | 说明 |
|------|---------|------|
| IB 连接 | `ib_insync` | 保持与旧系统一致 |
| 数据库 | SQLite + `sqlalchemy` | 保持与旧系统一致 |
| 数据处理 | `pandas`, `numpy` | 保持与旧系统一致 |
| 技术指标 | `pandas-ta` 或 `ta-lib` | 替代旧系统散落的指标计算 |
| 配置管理 | `pyyaml` | 替换旧 `config.ini` |
| 日志 | `logging` + `structlog` | 替换旧系统 `print()` |
| 测试 | `pytest` | 新增，旧系统无测试 |
| 可视化 | `matplotlib` | 保持与旧系统一致 |
| 虚拟环境 | `conda quant_trading` | 保持与旧系统一致 |

---

## 十、实施优先级说明

**第一步（本周）**：确认此规划，无需改动任何代码
**第二步（下周开始）**：Phase 0 — 搭建 `core/` 基础接口
**关键原则**：先把"契约"（接口）定好，再让 AI 生成大量实现代码
**不要做的事**：在接口确定之前开始写策略代码或实盘代码

---

*文档版本：v1.0 | 日期：2026-03-11 | 基于 trading_system_architecture.docx*
