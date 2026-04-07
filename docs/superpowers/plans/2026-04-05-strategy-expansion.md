# Strategy Expansion Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 串行完成三项改进（T7 标的切换 MES→TSLA、T10 新增 TrendCont×AMD、T5/T6/T8 MDD 收紧），并通过 5 天 Paper Trading 验证后切实盘。

**Architecture:** Step 1/2 均为配置驱动（修改 run_all.py、run_live.py 注册表、新建 yaml），策略代码零改动。Step 3 先回测验证再改一行 config/risk.yaml，全部改动最终通过 10 终端 Paper Trading 验证。

**Tech Stack:** Python 3.11, ib_insync, SQLite, PyYAML, pytest

---

## 文件改动总览

| 文件 | 操作 | 内容 |
|------|------|------|
| `run_all.py` | 修改第33行 + 新增 T10 | T7 改用 trend_continuation_tsla；新增 T10 AMD |
| `run_live.py` | 新增注册表条目 + 修复集合 | trend_continuation_amd；`_INTRADAY_TIMEFRAMES` 加入 `"5min"/"15min"` |
| `config/strategies/trend_continuation_amd_5min.yaml` | 新建 | AMD 5min TrendCont 配置 |
| `config/risk.yaml` | 修改 1 行 | risk_swing.max_risk_per_trade: 0.010→0.007 |
| `run_sanity_check.py` | 更新 trend_cont 条目 + 新增 AMD 条目 | 覆盖新的 T7/T10 配置 |

**不需要改动的文件**：
- `strategies/trend_continuation.py`（策略代码标的无关）
- `config/strategies/trend_continuation_tsla_5min.yaml`（已存在）
- `run_live.py` 中 `trend_continuation_tsla` 注册表条目（已存在）
- 所有 tests/ 文件（逻辑无变化）

---

## Step 1 — T7 标的切换（MES 1min → TSLA 5min）

> 背景：TrendContinuation × TSLA 5min Sharpe=0.987（回测），远优于 MES 1min（Sharpe=-0.18）。
> `trend_continuation_tsla` 注册表条目及 TSLA 5min yaml 均已存在，仅需改 run_all.py。

### Task 1.1：修改 run_all.py T7 条目

**Files:**
- Modify: `run_all.py:33`

- [ ] **Step 1: 修改 run_all.py 第 33 行**

将：
```python
(7, "trend_continuation", ["--symbol", "MES"]),
```
改为：
```python
(7, "trend_continuation_tsla", []),   # TSLA 5min，标的从 config 读取
```

- [ ] **Step 2: 验证语法正常**

```bash
cd D:\Python_Projects\cc_quant_horse
python -c "import run_all; print('ok')"
```
预期输出：`ok`

---

### Task 1.2：修复 run_live.py 中 _INTRADAY_TIMEFRAMES 集合

**Files:**
- Modify: `run_live.py:504`

**背景**：当前集合 `{"1min", "5mins", "15mins"}` 使用 IB 原始格式，但注册表中 timeframe 使用短格式 `"5min"/"15min"`（无 s）。导致 T7（TSLA 5min）、T9（MNQ 5min）的 symbols 不会进入 `intraday_symbols`，trader 层的 EOD 兜底不生效。

- [ ] **Step 1: 修改 run_live.py 第 504 行**

将：
```python
_INTRADAY_TIMEFRAMES = {"1min", "5mins", "15mins"}
```
改为：
```python
_INTRADAY_TIMEFRAMES = {"1min", "5min", "5mins", "15min", "15mins"}
```

- [ ] **Step 2: 验证语法正常**

```bash
python -c "import run_live; print('ok')"
```
预期输出：`ok`

---

### Task 1.3：更新 run_sanity_check.py 中 trend_cont 条目

**Files:**
- Modify: `run_sanity_check.py:129-138`

- [ ] **Step 1: 修改 trend_cont 条目**

将 `run_sanity_check.py` 中的：
```python
{
    "key":           "trend_cont",
    "display":       "TrendContinuation 尾盘趋势 (MES 1min)",
    "strategy_name": "trend_continuation",
    "config_yaml":   "config/strategies/trend_continuation.yaml",
    "symbols":       ["MES"],
    "timeframe":     "1min",
    "is_futures":    True,
    "allow_overnight": False,
    "risk_profile":  "risk",
},
```
改为：
```python
{
    "key":           "trend_cont_tsla",
    "display":       "TrendContinuation 尾盘趋势 (TSLA 5min)",
    "strategy_name": "trend_continuation_tsla",
    "config_yaml":   "config/strategies/trend_continuation_tsla_5min.yaml",
    "symbols":       ["TSLA"],
    "timeframe":     "5min",
    "is_futures":    False,
    "allow_overnight": False,
    "risk_profile":  "risk",
},
```

- [ ] **Step 2: 验证语法正常**

```bash
python -c "import run_sanity_check; print('ok')"
```
预期输出：`ok`

---

### Task 1.4：运行现有测试确认 Step 1 无破坏

- [ ] **Step 1: 运行主系统测试**

```bash
cd D:\Python_Projects\cc_quant_horse
conda activate quant_trading
pytest tests/ -x -q 2>&1 | tail -5
```
预期：596 passed（无新增 FAILED）

- [ ] **Step 2: commit**

```bash
git add run_all.py run_live.py run_sanity_check.py
git commit -m "feat(step1): T7切换TSLA 5min，修复_INTRADAY_TIMEFRAMES，更新sanity_check"
```

---

## Step 2 — T10 新增（TrendCont × AMD 5min）

> 背景：TrendContinuation × AMD 5min Sharpe=0.818，AMD 已在 settings.yaml 股票池中。
> 需要：新建 yaml + run_live.py 注册表 + run_all.py T10 + run_sanity_check.py AMD条目。

### Task 2.1：新建 AMD 5min 配置文件

**Files:**
- Create: `config/strategies/trend_continuation_amd_5min.yaml`

- [ ] **Step 1: 创建配置文件**

内容与 TSLA 版完全相同，仅标的不同：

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

- [ ] **Step 2: 验证 YAML 可解析**

```bash
python -c "import yaml; d=yaml.safe_load(open('config/strategies/trend_continuation_amd_5min.yaml')); print(d['strategy']['name'])"
```
预期输出：`trend_continuation_amd`

---

### Task 2.2：run_live.py 注册表新增 trend_continuation_amd

**Files:**
- Modify: `run_live.py`（在 `trend_continuation_tsla` 条目之后新增）

- [ ] **Step 1: 在 run_live.py 注册表中插入新条目**

在 `trend_continuation_tsla` 条目（约第143行）之后插入：

```python
    "trend_continuation_amd": {
        "module":       "strategies.trend_continuation",
        "cls":          "TrendContinuationStrategy",
        "config_file":  "config/strategies/trend_continuation_amd_5min.yaml",
        "symbols_from": "config",       # strategy.symbols: ["AMD"]
        "timeframe":    "5min",
    },
```

- [ ] **Step 2: 验证注册表条目可读**

```bash
python -c "import run_live; print('trend_continuation_amd' in run_live.STRATEGY_REGISTRY)"
```
预期输出：`True`

---

### Task 2.3：run_all.py 新增 T10

**Files:**
- Modify: `run_all.py:35`（在 T9 之后新增）

- [ ] **Step 1: 在 TERMINALS 列表末尾新增 T10**

将：
```python
    (9, "swing_trend",        []),
]
```
改为：
```python
    (9, "swing_trend",        []),
    (10, "trend_continuation_amd", []),   # TrendCont AMD 5min（T10 新增）
]
```

- [ ] **Step 2: 验证 TERMINALS 列表长度**

```bash
python -c "import run_all; print(len(run_all.TERMINALS))"
```
预期输出：`10`

---

### Task 2.4：run_sanity_check.py 新增 AMD 条目

**Files:**
- Modify: `run_sanity_check.py`（在 trend_cont_tsla 条目之后新增）

- [ ] **Step 1: 在 trend_cont_tsla 条目之后插入 AMD 条目**

```python
    {
        "key":           "trend_cont_amd",
        "display":       "TrendContinuation 尾盘趋势 (AMD 5min)",
        "strategy_name": "trend_continuation_amd",
        "config_yaml":   "config/strategies/trend_continuation_amd_5min.yaml",
        "symbols":       ["AMD"],
        "timeframe":     "5min",
        "is_futures":    False,
        "allow_overnight": False,
        "risk_profile":  "risk",
    },
```

- [ ] **Step 2: 验证语法正常**

```bash
python -c "import run_sanity_check; print('ok')"
```
预期输出：`ok`

---

### Task 2.5：检查 AMD 5min 数据是否存在，按需下载

- [ ] **Step 1: 检查数据库中 AMD 5min 数据**

```bash
python -c "
import sqlite3
conn = sqlite3.connect('data/db/stocks_data.db')
cur = conn.cursor()
cur.execute(\"SELECT COUNT(*), MIN(date), MAX(date) FROM bars WHERE symbol='AMD' AND bar_size='5 mins'\")
print(cur.fetchone())
conn.close()
"
```
预期：`COUNT > 0` 且 MAX(date) 为近期日期。

- [ ] **Step 2: 若数据缺失或过旧，运行下载**

```bash
python run_download.py --type stocks --symbols AMD --bar-sizes "5 mins" "1 day"
```

---

### Task 2.6：运行现有测试确认 Step 2 无破坏

- [ ] **Step 1: 运行主系统测试**

```bash
cd D:\Python_Projects\cc_quant_horse
conda activate quant_trading
pytest tests/ -x -q 2>&1 | tail -5
```
预期：596 passed（无新增 FAILED）

- [ ] **Step 2: commit**

```bash
git add run_all.py run_live.py run_sanity_check.py config/strategies/trend_continuation_amd_5min.yaml
git commit -m "feat(step2): T10新增TrendCont×AMD 5min，注册表+yaml+sanity_check"
```

---

## Step 3 — T5/T6 MDD 收紧（risk_swing 1.0%→0.7%）

> 背景：T5 TrendMomentum MDD=12.84%，T6 High52W MDD=11.55%，目标压至 ~8-9%。
> 重要：`risk_swing` 同时影响 T5/T6/T8（VRS），T8 VRS Sharpe 极佳（2.19）接受同步缩减。
> 必须先跑回测验证 MDD 降幅，再改 yaml。

### Task 3.1：先运行回测验证（改动前）

**Files:**
- No change，仅执行验证

- [ ] **Step 1: T5 TrendMomentum 2021-2026 回测**

```bash
python run_backtest.py --strategy trend_momentum --start 2021-01-01 --end 2026-01-01 \
    --is-stocks --allow-overnight --risk-profile swing
```

记录输出中的：年化收益率、最大回撤（MDD）。
预期基线（当前 1.0%）：年化 ~+1.25%，MDD ~12.84%

- [ ] **Step 2: T6 High52W 2021-2026 回测**

```bash
python run_backtest.py --strategy high_52w --start 2021-01-01 --end 2026-01-01 \
    --is-stocks --allow-overnight --risk-profile swing
```

记录输出中的：年化收益率、最大回撤（MDD）。
预期基线（当前 1.0%）：年化 ~+1.24%，MDD ~11.55%

---

### Task 3.2：修改 config/risk.yaml

**Files:**
- Modify: `config/risk.yaml:85`

**前提**：Task 3.1 回测已完成，MDD 基线数字已记录。

- [ ] **Step 1: 修改 risk_swing.max_risk_per_trade**

将 `config/risk.yaml` 中：
```yaml
risk_swing:
  max_risk_per_trade: 0.010     # 单笔 1.0%
```
改为：
```yaml
risk_swing:
  max_risk_per_trade: 0.007     # 单笔 0.7%（MDD 收紧目标 ~9%；T5/T6/T8 同步缩减）
```

- [ ] **Step 2: 验证 YAML 可解析**

```bash
python -c "import yaml; d=yaml.safe_load(open('config/risk.yaml')); print(d['risk_swing']['max_risk_per_trade'])"
```
预期输出：`0.007`

---

### Task 3.3：用 0.7% 重新运行回测验证效果

- [ ] **Step 1: T5 TrendMomentum 0.7% 回测**

```bash
python run_backtest.py --strategy trend_momentum --start 2021-01-01 --end 2026-01-01 \
    --is-stocks --allow-overnight --risk-profile swing
```

验收标准：
- MDD < 10%（目标 ~9%）
- 收益缩减比例 ≈ 风险缩减比例（~30%），否则说明存在非线性异常

- [ ] **Step 2: T6 High52W 0.7% 回测**

```bash
python run_backtest.py --strategy high_52w --start 2021-01-01 --end 2026-01-01 \
    --is-stocks --allow-overnight --risk-profile swing
```

验收标准：同 T5。

- [ ] **Step 3: 若 MDD 降幅不足（>10%），考虑进一步降至 0.006**

如果两个策略 MDD 均仍 >10%，将 `max_risk_per_trade` 改为 `0.006`，重复 Task 3.3。

---

### Task 3.4：运行现有测试确认 Step 3 无破坏

- [ ] **Step 1: 运行主系统测试**

```bash
cd D:\Python_Projects\cc_quant_horse
conda activate quant_trading
pytest tests/ -x -q 2>&1 | tail -5
```
预期：596 passed（无新增 FAILED）

- [ ] **Step 2: commit**

```bash
git add config/risk.yaml
git commit -m "feat(step3): risk_swing 1.0%→0.7%，MDD目标~9%（T5/T6/T8同步）"
```

---

## Step 4 — Sanity Check 全量验证

> 三步完成后统一跑 sanity check，确认 10 终端配置均可正常加载。

### Task 4.1：运行 run_sanity_check.py

- [ ] **Step 1: 全量 sanity check**

```bash
python run_sanity_check.py
```

预期：所有条目均通过（包括新增的 `trend_cont_tsla` 和 `trend_cont_amd`）。
若有 FAIL，根据报错排查配置加载问题。

---

## Step 5 — 5 天 Paper Trading 验证（10 终端）

> 三步改完后开始 5 天 Paper Trading，通过后切实盘。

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
| T8 | VRS 三状态切换 | 5只 1H | risk 同步降至 0.7% |
| T9 | SwingTrend | MNQ 5min | 不变 |
| T10 | TrendCont **AMD** | AMD **5min** | 新增 |

### Task 5.1：启动 10 终端 Paper Trading

- [ ] **Step 1: 启动前确认 AMD 数据已下载**

```bash
python -c "
import sqlite3
conn = sqlite3.connect('data/db/stocks_data.db')
cur = conn.cursor()
cur.execute(\"SELECT COUNT(*) FROM bars WHERE symbol='AMD' AND bar_size='5 mins'\")
print('AMD 5min rows:', cur.fetchone()[0])
conn.close()
"
```
预期：COUNT > 100（近期有足够数据）。

- [ ] **Step 2: 检查启动命令会显示 10 个终端**

```bash
python run_all.py --dry-run
```
预期：显示 T1~T10 共 10 行命令，T7 为 `trend_continuation_tsla`，T10 为 `trend_continuation_amd`。

- [ ] **Step 3: 正式启动**

```bash
python run_all.py
```

- [ ] **Step 4: 首日验证日志**

检查 T7 日志：出现 `[trend_cont_tsla_5min]` 字样。
检查 T10 日志：出现 `[trend_cont_amd_5min]` 字样。

---

### Task 5.2：5 天通过标准检查

每天收盘后对照检查：

| 检查项 | 通过标准 | 失败处理 |
|--------|---------|---------|
| 系统稳定性 | 5天零 P0 Bug，零 CRITICAL 未处理 | 按 Bug 修复流程，重置计时 |
| T7 TSLA | 5天内至少 1 次成交记录 | 检查 TSLA 5min 数据；检查 Regime 过滤是否过严 |
| T10 AMD | 5天内至少 1 次成交记录 | 检查 AMD 5min 数据；检查 Regime 过滤是否过严 |
| T5/T6 MDD | 日报 MDD 读数 < 10% | 考虑进一步降至 0.6% |
| 对账 | 所有终端对账无孤儿告警 | 手动平仓 + 检查 heartbeat 文件 |

---

### Task 5.3：切实盘（5天 Paper 通过后）

- [ ] **Step 1: 日内策略先切**

日内策略（T1/T2/T7/T9）切换至实盘端口 7496：

```bash
python run_all.py --live --terminals 1,2,7,9
```

- [ ] **Step 2: 中线策略继续 Paper 2 周**

T5/T6/T8/T10 继续 Paper Trading 2 周，稳定后再跟进切实盘：

```bash
python run_all.py --terminals 5,6,8,10
```
（无 `--live` 参数，继续使用 Paper 端口 7497）

---

## 回滚方案

| 问题 | 回滚操作 |
|------|---------|
| T7 TSLA 出问题 | `run_all.py` 第33行改回 `(7, "trend_continuation", ["--symbol", "MES"])` |
| T10 AMD 出问题 | `run_all.py` 删除 T10 行；无需删除 yaml（不影响其他策略） |
| T5/T6 MDD 异常 | `config/risk.yaml` 改回 `0.010` |
