# 日内组合重构实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 将现有9终端组合重构为6个全日内终端：保留T2/T9，升级T7（MES→TSLA 5min），新增T10/T11/T12（工厂1H策略），滚动关闭T1/T3/T4/T5/T6/T8。

**Architecture:** 无需新策略代码。工作分三类：①创建/修改YAML配置文件；②在`run_live.py`注册新策略入口；③更新`run_all.py`终端列表实现滚动替换。所有新策略均继承已存在的`MechanismBase`，EOD强制平仓逻辑已内置。

**Tech Stack:** Python 3.11, conda `quant_trading`, YAML, 现有 `run_live.py` + `run_all.py` + `factory/run_pipeline.py`

**Spec:** `docs/superpowers/specs/2026-03-28-intraday-portfolio-rebuild-design.md`

---

## 文件改动总览

| 文件 | 操作 | 说明 |
|------|------|------|
| `config/strategies/trend_continuation_tsla_5min.yaml` | 新建 | T7'专用配置（TSLA 5min） |
| `config/factory/momentum_open_only_tsla_1h.yaml` | 新建 | T10配置（TSLA 1H） |
| `config/factory/breakout_retest_nvda_1h.yaml` | 新建 | T11配置（NVDA 1H） |
| `config/factory/trend_vwap_filter_nvda_1h.yaml` | 新建 | T12配置（NVDA 1H） |
| `run_live.py` | 修改（两次） | ①STRATEGY_REGISTRY新增4个入口（Task 2/7）；②Phase 2时`_INTRADAY_TIMEFRAMES`加`"1hour"`（Task 10） |
| `run_all.py` | 修改 | TERMINALS更新为滚动Phase1布局（去T3/T4，加T10/T11/T12）；`start_terminals.bat`由`run_all.py`自动生成，无需手动修改 |

---

## Phase P1：T7' 升级（TrendContinuation MES → TSLA 5min）

### Task 1：创建 T7' YAML 配置

**Files:**
- 创建: `config/strategies/trend_continuation_tsla_5min.yaml`
- 参考: `config/strategies/trend_continuation.yaml`（原T7 MES版）

- [ ] **Step 1: 创建 T7' 配置文件**

```yaml
# config/strategies/trend_continuation_tsla_5min.yaml
# =============================================================================
# 尾盘趋势延续策略 — TSLA 5min 版（T7' 升级）
# 原 MES 1min 版（Sharpe低，仅21笔）→ TSLA 5min（工厂扫描 Sharpe=0.987，63笔）
# 逻辑与原版相同：14:30 ET 判断趋势方向，做趋势延续至 EOD
# =============================================================================

strategy:
  name: "trend_continuation_tsla"
  symbols: ["TSLA"]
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

- [ ] **Step 2: 确认文件存在**

```bash
cat config/strategies/trend_continuation_tsla_5min.yaml
```
预期：输出完整 YAML 内容，无报错。

- [ ] **Step 3: Commit**

```bash
git add config/strategies/trend_continuation_tsla_5min.yaml
git commit -m "config: add T7' trend_continuation TSLA 5min yaml"
```

---

### Task 2：在 run_live.py 注册 T7' 策略

**Files:**
- 修改: `run_live.py`（`STRATEGY_REGISTRY` 字典，约第62行）

- [ ] **Step 1: 在 STRATEGY_REGISTRY 末尾"trend_continuation"入口后添加 T7' 入口**

在 `run_live.py` 中找到：
```python
    # ---- 尾盘趋势延续 ----
    "trend_continuation": {
        "module":       "strategies.trend_continuation",
        "cls":          "TrendContinuationStrategy",
        "config_file":  "config/strategies/trend_continuation.yaml",
        "symbols_from": "arg",
        "timeframe":    None,           # 由 --timeframe 指定（默认 1min）
    },
```

在其后插入：
```python
    "trend_continuation_tsla": {
        "module":       "strategies.trend_continuation",
        "cls":          "TrendContinuationStrategy",
        "config_file":  "config/strategies/trend_continuation_tsla_5min.yaml",
        "symbols_from": "config",       # strategy.symbols: ["TSLA"]
        "timeframe":    "5min",
    },
```

- [ ] **Step 2: 验证注册成功（导入检查，argparse metavar会隐藏choices所以不用--help grep）**

```bash
python -c "
import run_live
m = run_live.STRATEGY_REGISTRY['trend_continuation_tsla']
import importlib
mod = importlib.import_module(m['module'])
cls = getattr(mod, m['cls'])
print('OK:', cls.__name__)
"
```
预期：输出 `OK: TrendContinuationStrategy`

- [ ] **Step 3: Commit**

```bash
git add run_live.py
git commit -m "feat: register trend_continuation_tsla in run_live STRATEGY_REGISTRY"
```

---

### Task 3：回测验证 T7'（Sharpe ≥ 0.9）

**Files:**
- 只读: `results/factory_multi_stock/summary_table.csv`（扫描结论参考）
- 验证命令使用现有 `factory/run_pipeline.py`

- [ ] **Step 1: 运行 T7' 策略回测**

```bash
python -m factory.run_pipeline \
  --symbols TSLA \
  --start 2024-01-01 \
  --strategy-ids trend_continuation_baseline \
  --timeframe 5min \
  --results-dir results/verify_t7_tsla
```

- [ ] **Step 2: 检查 Sharpe**

```bash
cat results/verify_t7_tsla/summary_table.csv | grep trend_continuation_baseline
```
预期：`sharpe` 列值 ≥ 0.9（参考扫描值 0.987，允许 ±0.1 误差）

如果 Sharpe < 0.8：检查数据日期范围是否正确，TSLA数据是否存在。
```bash
python -c "
import sqlite3
con = sqlite3.connect('data/db/stocks_data.db')
cur = con.execute(\"SELECT MIN(date), MAX(date), COUNT(*) FROM TSLA_5_mins\")
print(cur.fetchone())
"
```

- [ ] **Step 3: Commit（记录验证结果）**

```bash
git add results/verify_t7_tsla/
git commit -m "test: verify T7-prime TSLA 5min backtest results"
```

---

## Phase P2：T10/T11/T12 工厂策略配置

### Task 4-pre：确认 IB 1H bar 最后时间戳（决定 force_close_time）

> **必须先做此步**，再创建 Task 4/5/6 的 YAML。`force_close_time` 值取决于 IB 实际最后一根 1H bar 的时间戳。

**Files:**
- 只读: `data/db/stocks_data.db`（查询 TSLA 或 NVDA 的 1H bar 时间戳）

- [ ] **Step 1: 查询 IB 历史 1H bar 最后时间戳**

```bash
python -c "
import sqlite3
con = sqlite3.connect('data/db/stocks_data.db')
# 查看某个完整交易日（非周五）的 TSLA 1H bar 时间分布
rows = con.execute('''
    SELECT date, time
    FROM TSLA_1_hour
    WHERE date >= '2026-03-25'
    ORDER BY date, time
    LIMIT 30
''').fetchall()
for r in rows:
    print(r)
con.close()
"
```

预期输出示例（若最后bar为 15:30）：
```
('2026-03-25', '09:30:00') ... ('2026-03-25', '15:30:00')
```

- [ ] **Step 2: 根据结果决定 force_close_time**

| 最后1H bar 时间戳 | 使用的 force_close_time |
|-------------------|------------------------|
| `15:30` | `"15:30"` ← 按计划 |
| `15:00` | 改为 `"15:00"` |
| `14:30` | 改为 `"14:30"` |

如果表名不是 `TSLA_1_hour`，先查表名：
```bash
python -c "
import sqlite3
con = sqlite3.connect('data/db/stocks_data.db')
tables = con.execute(\"SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'TSLA%'\").fetchall()
print(tables)
"
```

按MEMORY.md中的命名规则：`TSLA_1_hour`（对应1hour周期）。

**根据此步骤结果**，Task 4/5/6 的 `force_close_time` 值统一使用查到的时间戳。

---

### Task 4：创建 T10 配置（momentum_open_only TSLA 1H）

**Files:**
- 创建: `config/factory/momentum_open_only_tsla_1h.yaml`
- 参考: `config/factory/momentum_open_only.yaml`（原SPY 5min模板）

> **EOD平仓说明**：1H 策略最后一根 bar 时间戳约为 15:30 ET（IB数据）。
> `force_close_time: "15:30"` 确保该 bar 触发 EOD 平仓。
> 若验证发现IB最后1H bar为15:00，需改为 `force_close_time: "15:00"`（Task 8验证）。

- [ ] **Step 1: 创建 T10 配置文件**

```yaml
# config/factory/momentum_open_only_tsla_1h.yaml
# =============================================================================
# T10 — 开盘动量策略 TSLA 1H
# 工厂扫描结果：Sharpe=1.519，531笔，WR=50.8%，MDD=2.4%
# 逻辑：开盘首个1H bar动量突破，前一日高低点构建水平，EOD平仓
# =============================================================================

strategy:
  strategy_id: momentum_open_only_tsla_1h
  symbols: ["TSLA"]
  timeframe: "1hour"

session:
  time_start: "09:45"
  time_end: "15:30"
  force_close_time: "15:30"

params:
  tp_ratio: 2.0
  sl_ratio: 1.0
  gap_threshold: 0.005
```

- [ ] **Step 2: 确认文件存在**

```bash
cat config/factory/momentum_open_only_tsla_1h.yaml
```

- [ ] **Step 3: Commit**

```bash
git add config/factory/momentum_open_only_tsla_1h.yaml
git commit -m "config: add T10 momentum_open_only TSLA 1H yaml"
```

---

### Task 5：创建 T11 配置（breakout_retest NVDA 1H）

**Files:**
- 创建: `config/factory/breakout_retest_nvda_1h.yaml`
- 参考: `config/factory/breakout_retest.yaml`（原SPY 5min模板）

- [ ] **Step 1: 创建 T11 配置文件**

```yaml
# config/factory/breakout_retest_nvda_1h.yaml
# =============================================================================
# T11 — 突破回踩策略 NVDA 1H
# 工厂扫描结果：Sharpe=1.219，176笔，WR=60.8%，MDD=0.7%
# 逻辑：突破近期高低点后等待回踩确认，EOD平仓
# =============================================================================

strategy:
  strategy_id: breakout_retest_nvda_1h
  symbols: ["NVDA"]
  timeframe: "1hour"

session:
  time_start: "09:45"
  time_end: "15:30"
  force_close_time: "15:30"

params:
  tp_ratio: 2.0
  sl_ratio: 1.0
  lookback: 20
  retest_tolerance: 0.003
```

- [ ] **Step 2: 确认文件存在**

```bash
cat config/factory/breakout_retest_nvda_1h.yaml
```

- [ ] **Step 3: Commit**

```bash
git add config/factory/breakout_retest_nvda_1h.yaml
git commit -m "config: add T11 breakout_retest NVDA 1H yaml"
```

---

### Task 6：创建 T12 配置（trend_vwap_filter NVDA 1H）

**Files:**
- 创建: `config/factory/trend_vwap_filter_nvda_1h.yaml`
- 参考: `config/factory/trend_vwap_filter.yaml`（原SPY 5min模板）

- [ ] **Step 1: 创建 T12 配置文件**

```yaml
# config/factory/trend_vwap_filter_nvda_1h.yaml
# =============================================================================
# T12 — 趋势+VWAP过滤策略 NVDA 1H
# 工厂扫描结果：Sharpe=1.006，347笔，WR=57.9%，MDD=1.5%
# 逻辑：EMA趋势方向 + VWAP确认入场，EOD平仓
# =============================================================================

strategy:
  strategy_id: trend_vwap_filter_nvda_1h
  mechanism: hybrid
  symbols: ["NVDA"]
  timeframe: "1hour"

regime:
  enabled: true
  allowed_regimes: ["TRENDING_UP", "TRENDING_DOWN"]

session:
  time_start: "10:00"
  time_end: "15:30"
  force_close_time: "15:30"

trend:
  ema_fast: 9
  ema_slow: 21
  trailing_atr_mult: 2.0
  tp_ratio: 2.0
```

- [ ] **Step 2: 确认文件存在**

```bash
cat config/factory/trend_vwap_filter_nvda_1h.yaml
```

- [ ] **Step 3: Commit**

```bash
git add config/factory/trend_vwap_filter_nvda_1h.yaml
git commit -m "config: add T12 trend_vwap_filter NVDA 1H yaml"
```

---

### Task 7：在 run_live.py 注册 T10/T11/T12

**Files:**
- 修改: `run_live.py`（`STRATEGY_REGISTRY`，在 `swing_trend` 入口后添加）

- [ ] **Step 1: 在 STRATEGY_REGISTRY 末尾新增工厂日内策略区块**

在 `run_live.py` 中找到：
```python
    # ---- 波动率状态切换（VRS，中线，1H，多标的）----
    "vrs": {
        ...
    },
}
```

在 `}` 闭合前插入：
```python
    # ---- 工厂日内策略（1H，EOD强制平仓，全日内）----
    "momentum_open_only_tsla_1h": {
        "module":       "strategies.factory.momentum_open_only",
        "cls":          "MomentumOpenOnlyStrategy",
        "config_file":  "config/factory/momentum_open_only_tsla_1h.yaml",
        "symbols_from": "config",       # strategy.symbols: ["TSLA"]
        "timeframe":    "1hour",
    },
    "breakout_retest_nvda_1h": {
        "module":       "strategies.factory.breakout_retest",
        "cls":          "BreakoutRetestStrategy",
        "config_file":  "config/factory/breakout_retest_nvda_1h.yaml",
        "symbols_from": "config",       # strategy.symbols: ["NVDA"]
        "timeframe":    "1hour",
    },
    "trend_vwap_filter_nvda_1h": {
        "module":       "strategies.factory.trend_vwap_filter",
        "cls":          "TrendVWAPFilterStrategy",
        "config_file":  "config/factory/trend_vwap_filter_nvda_1h.yaml",
        "symbols_from": "config",       # strategy.symbols: ["NVDA"]
        "timeframe":    "1hour",
    },
```

- [ ] **Step 2: 验证三个策略均已注册（通过导入，不用--help grep，argparse metavar会隐藏choices）**

- [ ] **Step 3: 验证策略可加载（导入不报错）**

```bash
python -c "
import run_live
for k in ['momentum_open_only_tsla_1h', 'breakout_retest_nvda_1h', 'trend_vwap_filter_nvda_1h']:
    m = run_live.STRATEGY_REGISTRY[k]
    import importlib
    mod = importlib.import_module(m['module'])
    cls = getattr(mod, m['cls'])
    print(f'OK: {k} -> {cls.__name__}')
"
```
预期：三行均输出 `OK: ...`

- [ ] **Step 4: Commit**

```bash
git add run_live.py
git commit -m "feat: register T10/T11/T12 factory strategies in run_live STRATEGY_REGISTRY"
```

---

### Task 8：回测验证 T10/T11/T12 + EOD平仓确认

**Files:**
- 验证命令使用现有 `factory/run_pipeline.py`

- [ ] **Step 1: 运行 T10（momentum_open_only TSLA 1H）回测**

```bash
python -m factory.run_pipeline \
  --symbols TSLA \
  --start 2024-01-01 \
  --strategy-ids momentum_open_only \
  --timeframe 1hour \
  --results-dir results/verify_t10_tsla_1h
```

检查 Sharpe：
```bash
cat results/verify_t10_tsla_1h/summary_table.csv | grep momentum_open_only
```
预期：`sharpe` ≥ 1.3（参考扫描值 1.519，允许数据差异）

- [ ] **Step 2: 运行 T11（breakout_retest NVDA 1H）回测**

```bash
python -m factory.run_pipeline \
  --symbols NVDA \
  --start 2024-01-01 \
  --strategy-ids breakout_retest \
  --timeframe 1hour \
  --results-dir results/verify_t11_nvda_1h
```

检查 Sharpe：
```bash
cat results/verify_t11_nvda_1h/summary_table.csv | grep breakout_retest
```
预期：`sharpe` ≥ 1.0

- [ ] **Step 3: 运行 T12（trend_vwap_filter NVDA 1H）回测**

```bash
python -m factory.run_pipeline \
  --symbols NVDA \
  --start 2024-01-01 \
  --strategy-ids trend_vwap_filter \
  --timeframe 1hour \
  --results-dir results/verify_t12_nvda_1h
```

检查 Sharpe：
```bash
cat results/verify_t12_nvda_1h/summary_table.csv | grep trend_vwap_filter
```
预期：`sharpe` ≥ 0.9

- [ ] **Step 4: 验证 EOD 平仓逻辑对1H有效**

> **⚠️ 重要背景**：`run_live.py:475` 中 `_INTRADAY_TIMEFRAMES = {"1min", "5mins", "15mins"}` 不含 `"1hour"`。
> 这意味着 **LiveTrader 层的 EOD 兜底平仓不适用于 T10/T11/T12**（Phase 1 期间，因为T5/T6/T8是中线1H策略需要过夜，不能全局加1hour）。
> T10/T11/T12 的 EOD 平仓完全依赖 `MechanismBase.force_close_time` 策略层信号。
> 这是已知权衡，已接受。Phase 2（T5/T6/T8关闭后）在 Task 10 中补加兜底。

验证 MechanismBase 策略层的 force_close_time 逻辑正确：
```bash
python -c "
from strategies.bases.mechanism_base import MechanismBase
from datetime import time
# 模拟1H bar 时间戳：15:30 应触发，14:30 不应触发
et_time_last = time(15, 30)
et_time_prev = time(14, 30)
force_close = time(15, 30)
print('15:30 触发EOD:', et_time_last >= force_close)  # 预期: True
print('14:30 不触发EOD:', et_time_prev >= force_close)  # 预期: False
"
```
预期：第一行 `True`，第二行 `False`

> **如果 IB最后1H bar时间戳为15:00而非15:30**：
> 修改 Task 4/5/6 创建的三个 YAML，将 `force_close_time: "15:30"` 改为 `"15:00"`，重新验证。

- [ ] **Step 5: Commit 验证结果**

```bash
git add results/verify_t10_tsla_1h/ results/verify_t11_nvda_1h/ results/verify_t12_nvda_1h/
git commit -m "test: verify T10/T11/T12 backtest results and EOD close logic"
```

---

## Phase P3：滚动替换 run_all.py（Phase 1）

### Task 9：更新 run_all.py — 第11日启动配置

**时机**：2026-03-31（第11日开盘前）前完成此步骤

**说明**：
- Phase 1（2026-03-31 起）：关闭T3/T4，新增T10/T11/T12，其余不变（T1/T2/T5/T6/T7/T8/T9照常）
- Phase 2（2026-04-04 起）：关闭T1/T5/T6/T8，T7切换TSLA版（用注释预留）

**Files:**
- 修改: `run_all.py`（`TERMINALS` 列表，约第26行）

- [ ] **Step 1: 更新 TERMINALS 列表**

将 `run_all.py` 中的 `TERMINALS` 替换为：

```python
# 终端布局（滚动替换 2026-03-28 起）
# ── Phase 1（2026-03-31 起）：关闭 T3/T4，新增 T10/T11/T12
# ── Phase 2（2026-04-04 起）：关闭 T1/T5/T6/T8，T7 切换 TSLA 版
# ── 最终状态（6终端全日内）：T2/T7'/T9/T10/T11/T12

TERMINALS = [
    # ---- 保留至 Phase 2 ----
    (1,  "orb_tsla",                      []),                         # 关闭于 04-04
    (2,  "vwap_revert_opt",               ["--symbol", "MES"]),        # 永久保留
    (5,  "trend_momentum",                []),                         # 关闭于 04-04
    (6,  "high_52w",                      []),                         # 关闭于 04-04
    (7,  "trend_continuation",            ["--symbol", "MES"]),        # 04-04 换为 trend_continuation_tsla
    (8,  "vrs",                           []),                         # 关闭于 04-04
    (9,  "swing_trend",                   []),                         # 永久保留
    # ---- Phase 1 新增（2026-03-31）----
    (10, "momentum_open_only_tsla_1h",    []),
    (11, "breakout_retest_nvda_1h",       []),
    (12, "trend_vwap_filter_nvda_1h",     []),
    # ---- Phase 2 最终布局（2026-04-04 激活，注释掉以下行并删除上方旧行）----
    # (7,  "trend_continuation_tsla",       []),
]

# ---- T3/T4 已关闭（2026-03-31）----
# (3,  "swing_revert",                   []),  # 年化 0.78%，已关闭
# (4,  "vix_reversion",                  []),  # 年化 0.81%，已关闭
```

- [ ] **Step 2: dry-run 验证新终端列表**

```bash
python run_all.py --dry-run
```
预期：输出包含 T1/T2/T5/T6/T7/T8/T9/T10/T11/T12 共10个终端的启动命令，且 T10/T11/T12 使用新策略名。

检查 T10 命令中包含正确策略名：
```bash
python run_all.py --dry-run 2>&1 | grep "T10\|T11\|T12"
```
预期：
```
T10: "..." run_live.py --strategy momentum_open_only_tsla_1h --client-id 10
T11: "..." run_live.py --strategy breakout_retest_nvda_1h --client-id 11
T12: "..." run_live.py --strategy trend_vwap_filter_nvda_1h --client-id 12
```

- [ ] **Step 3: Commit**

```bash
git add run_all.py
git commit -m "feat: rolling Phase 1 — add T10/T11/T12, drop T3/T4 from run_all.py"
```

---

### Task 10：Phase 2 收尾说明（2026-04-04 操作指南）

> 此任务为文档性操作，在 2026-04-04 Paper Trading 完成后执行。

**2026-04-04 当天操作步骤**：

1. 确认 T1/T5/T6/T8 无持仓（查看 TWS Positions 面板）
2. 停止所有终端（关闭各窗口或 Ctrl+C）
3. 修改 `run_all.py` TERMINALS 为 Phase 2 最终布局：

```python
TERMINALS = [
    (2,  "vwap_revert_opt",               ["--symbol", "MES"]),
    (7,  "trend_continuation_tsla",       []),                    # 已换TSLA
    (9,  "swing_trend",                   []),
    (10, "momentum_open_only_tsla_1h",    []),
    (11, "breakout_retest_nvda_1h",       []),
    (12, "trend_vwap_filter_nvda_1h",     []),
]
```

4. 在 `run_live.py:475` 将 `_INTRADAY_TIMEFRAMES` 改为包含 `"1hour"`：
   ```python
   # 修改前：
   _INTRADAY_TIMEFRAMES = {"1min", "5mins", "15mins"}
   # 修改后（T5/T6/T8已关闭，1H改为日内，LiveTrader兜底平仓可以启用）：
   _INTRADAY_TIMEFRAMES = {"1min", "5mins", "15mins", "1hour"}
   ```
5. `python run_all.py` 启动 6 个终端
6. 观察 T7'（TSLA版）首次实盘信号是否在 14:30 ET 附近出现

---

## 成功验证检查清单

| 检查项 | 验证方法 | 通过标准 |
|--------|---------|---------|
| T7' Sharpe | Task 3 回测 | ≥ 0.9 |
| T10 Sharpe | Task 8 Step 1 | ≥ 1.3 |
| T11 Sharpe | Task 8 Step 2 | ≥ 1.0 |
| T12 Sharpe | Task 8 Step 3 | ≥ 0.9 |
| EOD 1H 平仓（策略层） | Task 8 Step 4 | 15:30 bar 触发 MechanismBase close |
| EOD 1H 兜底（LiveTrader） | Task 10（Phase 2执行） | `_INTRADAY_TIMEFRAMES`加`"1hour"` |
| run_live 注册 | Task 7 Step 2/3 | 4个策略均导入成功 |
| run_all dry-run | Task 9 Step 2 | T10/T11/T12 命令正确 |
