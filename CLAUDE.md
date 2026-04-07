# 项目说明

请始终用中文（或中英双语）回复，包括所有提示、确认对话框的描述文字、以及操作说明。

**严禁使用中文和英文以外的任何语言**（包括日语、法语、西班牙语等），违者视为违规。所有回复只允许中文或英文。

Claude Code 每次启动时会自动读取这个文件，之后所有提示都会变成中文。

## 权限

本项目已授权 Claude 自动执行文件读写和命令操作，无需逐步确认。

---

# cc_quant_horse — Claude Code 工作约束文件

> **重要**：每次开始新任务前，先完整阅读本文件，再读 `core/` 目录。

---

## 项目概况

- **类型**：量化交易系统（程序化交易，非机器学习）
- **经纪商**：Interactive Brokers（ib_insync）
- **标的**：美股指数期货 ES / MES（优先），ETF SPY/QQQ/IWM（次要）
- **账户**：$100,000 USD，Paper Trading 优先
- **平台**：Windows 11，conda 环境 `quant_trading`，Python 3.11
- **数据库**：SQLite（`data/db/futures_data.db`，`data/db/stocks_data.db`）

---

## 架构规则（不可违反，无例外）

### 1. 事件流向（严格单向，不可跳步）
```
DataEvent → Strategy.on_bar() → SignalEvent
          → RiskManager.on_signal() → OrderEvent
          → ExecutionHandler.execute_order() → FillEvent
          → Portfolio.on_fill()
```

### 2. 策略独立性
- **策略文件中禁止** `import ib_insync`（会被 grep 检查）
- 策略只调用 `self.emit_signal()`，不调用任何执行或订单接口
- 策略不知道当前是回测还是实盘

### 3. 经纪商抽象
- **所有 IB API 调用**必须封装在 `execution/ib_execution.py` 中
- 其他模块通过 `core.ExecutionHandler` 接口调用，不直接用 `ib_insync`

### 4. 配置外置
- **代码中禁止硬编码**：IP、端口、路径、合约参数、风控阈值
- 所有参数从 `config/settings.yaml` 或 `config/risk.yaml` 读取

### 5. 风控不可绕过
- 所有 `OrderEvent` 必须经过 `RiskManager.on_signal()`
- 任何直接调用 `ExecutionHandler.execute_order()` 的代码需检查是否绕过了风控

---

## 开发新模块的工作流程

**第一步**：读 `core/` 目录，确认需要继承哪个基类
**第二步**：读 `config/` 目录，了解现有参数结构
**第三步**：实现具体类，继承对应基类，不绕过接口
**第四步**：在 `tests/` 添加测试，使用 `MockExecutionHandler`，不连 IB

---

## 文件职责边界（生成代码前必须确认）

| 目录 | 职责 | 禁止的事 |
|------|------|---------|
| `core/` | 接口定义（ABC + dataclass） | 任何实现逻辑 |
| `strategies/` | 信号逻辑 | import ib_insync |
| `risk/` | 仓位计算、风控拦截 | 直接调用执行层 |
| `execution/` | 订单提交、成交回报 | 信号逻辑 |
| `data/` | 数据获取和存储 | 交易逻辑 |
| `config/` | YAML 配置文件 | Python 代码 |
| `tests/` | 单元测试 | 连接真实 IB |
| `monitoring/` | 交易日志、看板、报告、告警 | 交易逻辑 |
| `research/` | Jupyter 探索性研究 | 生产代码 |

---

## 命名规范

- **策略名称**（`Strategy.name`）：`{strategy_type}_{symbol}_{timeframe}`
  例：`orb_mes_1min`，`vwap_revert_mes_5min`
- **类名**：PascalCase，例：`ORBStrategy`，`IBExecutionHandler`
- **文件名**：snake_case，例：`orb.py`，`ib_execution.py`
- **配置 key**：snake_case，例：`max_risk_per_trade`
- **日志格式**：`[模块名] 事件描述: 关键数据`

---

## 风控参数（修改前必须明确告知用户）

| 参数 | 当前值 | 含义 |
|------|--------|------|
| `max_risk_per_trade`（日内） | 0.5% | 日内策略单笔风险（ORB/VWAP/TrendCont/SwingRevert/SwingTrend） |
| `risk_swing.max_risk_per_trade`（中线） | 0.6% | 中线策略单笔风险（T5/T6/T8；2026-04-05 从1.0%→0.7%→0.6%） |
| `max_daily_loss` | 6% | 日内最大亏损 |
| `max_consecutive_losses` | 2 | 连续亏损停止 |
| `max_trades_per_day` | 6 | 每日交易次数上限 |
| `max_position_pct` | 20% | 单仓最大持仓 |

---

## 当前开发阶段

- [x] **阶段零**：core/ 接口定义 ✅
- [x] **阶段一**：数据层（HistoricalDataHandler + 下载器）✅
- [x] **阶段二**：回测引擎 + 策略迁移 ✅
- [ ] **阶段三**：IB 实盘接入（代码完成，Paper Trading 进行中，第10日/14日目标）
- [x] **阶段四**：监控与运营 ✅（2026-03-14 完成）
- [x] **策略库**：10策略已验证+优化，组合分析完成 ✅（2026-04-05 T10 TrendCont AMD加入）

### 当前策略组合（10终端并行 Paper Trading）

| 终端 | 策略 | 标的 | 周期 | 备注 |
|------|------|------|------|------|
| T1 | ORB TSLA long_only | TSLA | 5min | |
| T2 | VWAP+Regime过滤 | MES | 1min | |
| T3 | SwingRevert SPY | SPY | 15min | |
| T4 | VIX恐慌回归 | SPY+VIX | 日线 | |
| T5 | TrendMomentum v2 | 19只科技/半导体 | 1H | risk 0.6% |
| T6 | High52W | 19只科技/半导体 | 1H | risk 0.6% |
| T7 | TrendContinuation | TSLA | 5min | 2026-04-05 切换 |
| T8 | VRS（三状态切换） | 5只标的 | 1H | risk 0.6% |
| T9 | SwingTrend（多空日内） | MNQ | 5min | |
| T10 | TrendContinuation | AMD | 5min | 2026-04-05 新增 |

### 当前待办（更新：2026-04-07）

- ✅ **Paper Trading 14天完成**（2026-04-04）：9终端无重大故障，实盘切换准备就绪
- ✅ **Bug X 修复**（2026-04-01）：T3 EOD 孤儿仓位根本原因修复
- ✅ **T9 开盘偏差过滤**（2026-04-01）：`session_bias_suppress_pct=0.5%`
- ✅ **596项主系统测试全通过**
- ✅ **策略扩充三步完成**（2026-04-05）：T7 切 TSLA 5min、T10 新增 AMD 5min、T5/T6/T8 MDD 收紧至 0.6%
- ✅ **Bug Fix A~D（2026-04-06）**：unrealized未清零；session_equity today_pnl连续；T4日线超时误报；V=0 RTH过滤
- ✅ **Bug Fix E（2026-04-07）**：daily CSV realized_pnl 全错（equity差值≈0）→ 用 `portfolio.last_realized_pnl`
- ✅ **Bug Fix F（2026-04-07）**：EOD 后终端不自动退出 → 60秒定时器 `self.stop()`
- ✅ **Bug Fix G（2026-04-07）**：T4 日线 bar 从未到达（IB Paper hasNewBar=True不触发）→ 16:05 ET 兜底推送
- 🔄 **10终端 5天 Paper 验证（正式，2026-04-07～11）**：Day1=4/7完成（T2-$305/T9-$78.25，T7/T10未成交，零P0Bug），进度1/5天
- 🔜 **Bug E/F/G 验证**（2026-04-08）：观察日线bar、自动退出、CSV PnL是否正常
- 🔜 **实盘切换**（5天 Paper 通过后，约 2026-04-14+）：日内策略先切 port 7496（T1/T2/T7/T9）

**明日（2026-04-08）启动步骤**：
```bash
# 1. 更新日线数据（将 4/7 关税冲击日纳入 Regime 计算）
python run_download.py --type stocks --symbols SPY VIX --bar-sizes "1 day"

# 2. 启动所有10终端
python run_all.py
```

**明日重点观察（Bug验证 + 市场）**：
- T4：16:05 ET 后应在日志中看到 `[日线兜底发出]` 并有 bar_count≥1（Bug G验证）
- 所有终端：EOD后约60秒应自动退出（无需手动杀进程）（Bug F验证）
- daily CSV：realized_pnl 应与 risk_manager 的 `交易结果: pnl=` 一致（Bug E验证）
- T2 VWAP：Regime 更新后若仍为 HIGH_VOL/TRENDING_DOWN 则继续禁仓（预期）
- T9 SwingTrend：下跌趋势下空头信号可能活跃
- T4 VIX：VIX 高位，恐慌回归策略入场条件（VIX 急跌）可能触发

> Advisory 个股策略库已迁移至独立项目 `D:\Python_Projects\cc_quant_advisory\`，本系统不再包含。

### T9 SwingTrend 关键参数备忘
- `trade_start=10:00 ET`，午间暂停 11:45-13:30
- `stop_buffer=6ticks`，`max_entries_per_direction=10`（受风控 max_trades_per_day=6 兜底）
- `session_bias_suppress_pct=0.5`：开盘偏差 >+0.5% 压制空头，<-0.5% 压制多头；0=禁用

---

## 工作规范

- 新对话开始时，先读取 `PROGRESS.md` 了解当前进度，再读 `core/` 目录
- 每次完成一个功能模块后，主动更新 `PROGRESS.md`

---

## 禁止的行为（Claude Code 特别注意）

1. 策略文件中禁止使用 `ib_insync`
2. 代码中禁止硬编码 IP、端口、路径、合约参数
3. 禁止绕过 `RiskManager` 直接下单
4. `core/` 中禁止写任何实现逻辑
5. `tests/` 中禁止使用真实 IB 连接
6. 禁止修改 `core/events.py` 中已有字段名（会破坏所有下游模块）
7. 禁止回测和实盘写两套策略代码
