# Bug X 修复 + T9 趋势偏差过滤 设计文档

**日期**：2026-04-01  
**状态**：已实施（2026-04-01，829项测试全通过）  
**涉及文件**：`run_live.py`, `strategies/swing_trend.py`, `config/strategies/swing_trend.yaml`, `tests/test_swing_revert.py`, `tests/test_swing_trend.py`

---

## 背景

### Bug X：T3 SwingRevert SPY 孤儿仓位

**现象**：3/30（周一）T3 在 15:15 ET 开多 SPY@630.02，16:00 ET EOD 强平被 IB 拒绝（Error 201：交易所已收盘），SPY 仓位变成孤儿。

**根本原因**：
1. `run_live.py` 中 `_INTRADAY_TIMEFRAMES` 包含 `"15mins"` 而策略注册表 swing_revert 的 `timeframe` 字段为 `"15min"`（无 s），字符串不匹配 → T3 未被识别为日内策略 → `intraday_symbols` 为空集合
2. `run_live.py` L531：`intraday_symbols if intraday_symbols else None` 将空集合转为 `None`
3. `LiveTrader` 收到 `None` → `_force_close_all_positions` 关闭所有持仓
4. T3 使用 15min bar，EOD 触发时间轴：15:45 bar → 不触发（< 15:55）；16:00 bar → 触发（>= 15:55）→ 订单提交时交易所已收盘 → Error 201

### T9 趋势偏差问题

**现象**：T9 在以下两个强势上涨日早盘做空，被止损打出，触发 2 连亏停止：
- 3/30（周一）：做空 MNQ@23355，市场上涨 42pts → -$136  
- 4/1（周三）：做空 MNQ@24113，市场上涨 96pts，+0.89% 跳空 → -$386

**根本原因**：T9 的 15min EMA8/EMA21 信号来自前一日（甚至盘前）的价格走势，在强势大涨日（尤其跳空高开后），EMA 仍显示死叉（空头），但 RTH 实际方向为多头。

---

## Fix 1：Bug X — T3 EOD 不再强平波段仓位

### 设计原则

T3 SwingRevert 是波段策略，设计上可持仓过夜多日（历史案例：3/18 开仓，3/20 关仓）。Bug X 的正确修复是让 T3 的波段持仓真正持过夜，而不是错误地尝试日内强平。

### 修改

**文件**：`run_live.py`，第 531 行

```python
# 修改前
intraday_symbols  = intraday_symbols if intraday_symbols else None,

# 修改后
intraday_symbols  = intraday_symbols,
```

**原理**：
- 空集合 `set()` 传入 `LiveTrader`
- `_force_close_all_positions` 中：`self._intraday_symbols is not None` → True（空集合非 None）
- `positions` 过滤后为空 → 直接返回，不提交任何 EOD 订单
- T3 的 SPY 持仓安全持过夜，由策略自身止损/止盈逻辑在后续交易日处理

**不影响的场景**：
- T1/T2/T7/T9 等日内策略：`intraday_symbols` 非空，行为完全不变
- 日内+波段混合终端：非空集合行为不变

### 测试

**文件**：`tests/test_swing_revert.py` 追加

```
test_eod_no_close_when_intraday_symbols_empty
  - 创建 LiveTrader，intraday_symbols=set()
  - 模拟持有 SPY 15 股，触发 EOD（16:00 bar）
  - 断言：execute_order 未被调用
```

---

## Fix 2：T9 开盘偏差过滤

### 设计原则

仅使用 T9 自身已有的 5min bar 数据（无外部依赖），在入场函数入口增加一个轻量过滤条件：若当前价格相对当日 9:30 开盘价偏差超过阈值，则压制反向入场信号。阈值写入 YAML，可随时调整或设 0 禁用。

### YAML 变更

**文件**：`config/strategies/swing_trend.yaml`，新增 `filter:` 节：

```yaml
filter:
  session_bias_suppress_pct: 0.5  # 日内偏差 > +0.5% → 压制空头; < -0.5% → 压制多头; 0 = 禁用
```

### 代码变更

**文件**：`strategies/swing_trend.py`

**1. `__init__` 新增变量**：

```python
self._bias_suppress_pct = float(params.get("session_bias_suppress_pct", 0.0))
self._session_open_price: dict[str, float | None] = {}
```

**2. `_init_symbol_state` 新增初始化**：

```python
self._session_open_price[s] = None
```

**3. `on_session_start` 新增重置**：

```python
self._session_open_price[s] = None
```

**4. `_process_bar` 新增开盘价捕捉**（在 EOD 检查之后、`_aggregate_15m` 调用之前）：

```python
# 捕捉当日开盘价（9:30 ET 后第一根 bar）
if self._session_open_price[symbol] is None and bar_et.time() >= dtime(9, 30):
    self._session_open_price[symbol] = bar.open
```

**5. 新增辅助方法**：

```python
def _is_session_biased_up(self, symbol: str, close: float) -> bool:
    """当前价格相对开盘偏差超过阈值（上涨方向），压制空头。"""
    if self._bias_suppress_pct <= 0:
        return False
    open_price = self._session_open_price.get(symbol)
    if open_price is None or open_price <= 0:
        return False
    bias = (close - open_price) / open_price
    if bias > self._bias_suppress_pct / 100.0:
        logger.info(
            "[%s] %s 开盘偏差+%.2f%% > +%.2f%%，压制空头入场",
            self.name, symbol, bias * 100, self._bias_suppress_pct,
        )
        return True
    return False

def _is_session_biased_down(self, symbol: str, close: float) -> bool:
    """当前价格相对开盘偏差超过阈值（下跌方向），压制多头。"""
    if self._bias_suppress_pct <= 0:
        return False
    open_price = self._session_open_price.get(symbol)
    if open_price is None or open_price <= 0:
        return False
    bias = (close - open_price) / open_price
    if bias < -self._bias_suppress_pct / 100.0:
        logger.info(
            "[%s] %s 开盘偏差%.2f%% < -%.2f%%，压制多头入场",
            self.name, symbol, bias * 100, self._bias_suppress_pct,
        )
        return True
    return False
```

**6. `_enter_short` 入口**（现有日志之前）：

```python
if self._is_session_biased_up(symbol, bar.close):
    return
```

**7. `_enter_long` 入口**：

```python
if self._is_session_biased_down(symbol, bar.close):
    return
```

### 测试

**文件**：`tests/test_swing_trend.py` 追加 3 个用例

```
test_short_suppressed_when_session_bias_up
  - 开盘价 24000，当前收盘 24145（+0.60%），阈值 0.5%
  - 断言：_enter_short 被调用时，emit_signal 不发出 SELL 信号

test_long_suppressed_when_session_bias_down
  - 开盘价 24000，当前收盘 23856（-0.60%），阈值 0.5%
  - 断言：_enter_long 被调用时，emit_signal 不发出 BUY 信号

test_bias_filter_disabled_when_pct_zero
  - session_bias_suppress_pct = 0，同等偏差条件
  - 断言：信号正常发出（过滤器不生效）
```

---

## 验证标准

| 场景 | 预期结果 |
|------|---------|
| T3 单独运行，EOD 持有 SPY | 不提交 EOD 平仓订单 |
| T1/T2/T7/T9 日内策略，EOD | 行为不变，正常平仓 |
| T9 跳空高开 +0.89%（4/1 复现），做空信号 | 信号被压制，日志打印偏差信息 |
| T9 正常日（涨幅 <0.5%），做空信号 | 信号正常发出 |
| session_bias_suppress_pct = 0 | 过滤器完全禁用 |

---

## 实现注意事项（审查后补充）

### 关于 `_INTRADAY_TIMEFRAMES` 字符串不一致

代码审查发现 `_INTRADAY_TIMEFRAMES = {"1min", "5mins", "15mins"}` 与注册表 `swing_revert` 的 `timeframe: "15min"` 不匹配。**本次不修复**，原因：

- T3 SwingRevert 是设计上的波段策略，不应进入 `intraday_symbols`
- 修复字符串后 T3 会被归为日内策略，EOD 在 16:00 仍然失败（15min bar 时序问题）
- 正确修复是 Fix 1 已做的：传空集合而非 None

后续 sprint 中，如新增真正的 15min 日内策略，再统一字符串格式。

### T9 重启时开盘价问题

若 T9 在盘中重启（如 11:00），`_session_open_price` 会被重置为 None，然后捕捉 11:00 的 bar.open 作为"开盘价"，造成偏差计算不准。
在 `_process_bar` 的捕捉逻辑中加 `# TODO: 重启时从 DB 恢复真实开盘价` 注释，本 sprint 暂不实现（重启场景较少）。

### 测试实现注意

新增 T9 测试用例须通过 `params_override={"session_bias_suppress_pct": 0.5}` 传入参数，并追加：
- `test_session_open_price_resets_on_session_start`：验证跨日重置行为
- `test_session_open_price_captured_on_first_rth_bar`：验证 9:30 后第一根 bar 设置开盘价

## 不在本次范围内

- T3 跨重启持仓状态持久化（孤儿仓位的完整解法，下周单独做）
- T9 过滤阈值 0.5% 的回测验证（建议上线后观察 1 周再调参）
- T3 策略注册表 timeframe 字符串统一（"15min" vs "15mins"，等有真正的 15min 日内策略时再统一）
