"""
check_ready.py — 实盘/Paper Trading 启动前安全检查

在运行 run_live.py 之前执行此脚本，验证所有前置条件：
  1. 配置文件完整性
  2. 策略文件无 ib_insync 导入
  3. 风控参数合理性
  4. 数据库可访问
  5. IB 连接可达（可选，需 TWS 开启）
  6. 合约可解析（可选，需 TWS 开启）
  7. 账户信息可查询（可选，需 TWS 开启）

用法：
    python check_ready.py                    # 离线检查（不连 IB）
    python check_ready.py --connect          # 完整检查（含 IB 连接）
    python check_ready.py --connect --live   # 检查实盘配置
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

# 项目根目录
ROOT = Path(__file__).parent
sys.path.insert(0, str(ROOT))


class CheckResult:
    """单项检查结果"""
    def __init__(self, name: str, passed: bool, detail: str = ""):
        self.name = name
        self.passed = passed
        self.detail = detail


def load_yaml(path: str) -> dict:
    import yaml
    p = Path(path)
    if not p.exists():
        return {}
    with open(p, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def check_config_files() -> list[CheckResult]:
    """检查所有必需配置文件"""
    results = []
    required = [
        "config/settings.yaml",
        "config/risk.yaml",
        "config/strategies/orb.yaml",
        "config/strategies/orb_tsla.yaml",
        "config/strategies/vwap_revert.yaml",
        "config/strategies/vwap_revert_opt.yaml",
        "config/strategies/high_52w.yaml",
        "config/strategies/trend_momentum.yaml",
        "config/strategies/swing_revert.yaml",
        "config/strategies/vix_reversion.yaml",
        "config/strategies/trend_continuation.yaml",
        "config/strategies/vrs.yaml",
    ]
    for f in required:
        p = ROOT / f
        results.append(CheckResult(
            f"配置文件 {f}",
            p.exists(),
            "存在" if p.exists() else "缺失！",
        ))
    return results


def check_config_values() -> list[CheckResult]:
    """检查关键配置值"""
    results = []

    settings = load_yaml("config/settings.yaml")
    risk_cfg = load_yaml("config/risk.yaml")

    # IB 连接配置
    ib = settings.get("ib", {})
    has_ib = all(k in ib for k in ["host", "port", "client_id"])
    results.append(CheckResult(
        "IB 连接配置",
        has_ib,
        f"host={ib.get('host')}, port={ib.get('port')}, client_id={ib.get('client_id')}" if has_ib else "缺少 host/port/client_id",
    ))

    # 账户配置
    account = settings.get("account", {})
    has_equity = "initial_equity" in account
    results.append(CheckResult(
        "账户初始净值",
        has_equity,
        f"${account.get('initial_equity', 0):,.0f}" if has_equity else "未设置",
    ))

    # 风控参数
    risk = risk_cfg.get("risk", {})
    risk_keys = ["max_risk_per_trade", "max_daily_loss", "max_consecutive_losses", "max_trades_per_day"]
    has_risk = all(k in risk for k in risk_keys)
    results.append(CheckResult(
        "风控参数完整性",
        has_risk,
        f"单笔={risk.get('max_risk_per_trade', '?')}, 日限={risk.get('max_daily_loss', '?')}, "
        f"连亏={risk.get('max_consecutive_losses', '?')}, 日交易={risk.get('max_trades_per_day', '?')}"
        if has_risk else f"缺少: {[k for k in risk_keys if k not in risk]}",
    ))

    # 风控参数合理性
    max_risk = risk.get("max_risk_per_trade", 0)
    risk_reasonable = 0 < max_risk <= 0.02
    results.append(CheckResult(
        "单笔风险合理性",
        risk_reasonable,
        f"{max_risk*100:.1f}% (0-2% 范围)" if risk_reasonable else f"{max_risk*100:.1f}% 超出合理范围",
    ))

    max_daily = risk.get("max_daily_loss", 0)
    daily_reasonable = 0 < max_daily <= 0.10
    results.append(CheckResult(
        "日亏限制合理性",
        daily_reasonable,
        f"{max_daily*100:.1f}% (0-10% 范围)" if daily_reasonable else f"{max_daily*100:.1f}% 超出合理范围",
    ))

    # 合约规格
    futures = settings.get("symbols", {}).get("futures", [])
    has_mes = any(s.get("symbol") == "MES" for s in futures)
    results.append(CheckResult(
        "MES 合约规格",
        has_mes,
        "已配置" if has_mes else "未找到 MES 合约配置",
    ))

    # 监控配置
    monitoring = settings.get("monitoring", {})
    results.append(CheckResult(
        "监控数据库路径",
        bool(monitoring.get("trade_log_db")),
        monitoring.get("trade_log_db", "未设置"),
    ))

    return results


def check_strategy_no_ib_insync() -> list[CheckResult]:
    """检查策略文件中无 ib_insync 导入（架构规则）"""
    results = []
    strategy_dir = ROOT / "strategies"
    if not strategy_dir.exists():
        results.append(CheckResult("策略目录", False, "strategies/ 目录不存在"))
        return results

    import re
    # 匹配实际的 import 语句，排除注释行
    import_pattern = re.compile(r"^\s*(?:import\s+ib_insync|from\s+ib_insync)", re.MULTILINE)

    for py_file in strategy_dir.glob("*.py"):
        if py_file.name == "__init__.py":
            continue
        content = py_file.read_text(encoding="utf-8")
        has_ib = bool(import_pattern.search(content))
        results.append(CheckResult(
            f"策略隔离 {py_file.name}",
            not has_ib,
            "无 ib_insync 导入" if not has_ib else "违反架构规则：策略文件包含 ib_insync！",
        ))

    return results


def check_database() -> list[CheckResult]:
    """检查数据库文件可访问"""
    results = []

    settings = load_yaml("config/settings.yaml")
    db_cfg = settings.get("database", {})

    for name, key in [("期货数据库", "futures_path"), ("股票数据库", "stocks_path")]:
        path = db_cfg.get(key, "")
        if path:
            full_path = ROOT / path
            exists = full_path.exists()
            if exists:
                import os
                size_mb = os.path.getsize(full_path) / (1024 * 1024)
                detail = f"{full_path} ({size_mb:.1f} MB)"
            else:
                detail = f"{full_path} 不存在"
        else:
            exists = False
            detail = "路径未配置"

        results.append(CheckResult(name, exists, detail))

    return results


def check_ib_connection(live: bool = False) -> list[CheckResult]:
    """检查 IB 连接（需要 TWS/Gateway 开启）"""
    results = []

    settings = load_yaml("config/settings.yaml")
    ib_cfg = settings.get("ib", {})
    host = ib_cfg.get("host", "127.0.0.1")
    port = 7496 if live else ib_cfg.get("port", 7497)
    client_id = ib_cfg.get("client_id", 1) + 10  # 使用不同 client_id 避免冲突
    timeout = ib_cfg.get("timeout", 10)

    try:
        from execution.ib_connection import IBConnectionManager
        IBConnectionManager.reset()
        mgr = IBConnectionManager.get_instance()
        mgr.connect(host, port, client_id, timeout)
        connected = mgr.is_connected()
        results.append(CheckResult(
            f"IB 连接 ({'实盘' if live else 'Paper'} {host}:{port})",
            connected,
            "连接成功" if connected else "连接失败",
        ))

        if connected:
            # 检查账户信息
            ib = mgr.ib
            equity = 0.0
            for av in ib.accountValues():
                if av.tag == "NetLiquidation" and av.currency == "USD":
                    equity = float(av.value)
                    break

            results.append(CheckResult(
                "账户净值查询",
                equity > 0,
                f"${equity:,.2f}" if equity > 0 else "查询失败",
            ))

            # 检查合约解析
            try:
                contract = mgr.resolve_contract("MES", "CME", "USD")
                results.append(CheckResult(
                    "MES 合约解析",
                    True,
                    f"{contract.localSymbol} (到期: {contract.lastTradeDateOrContractMonth})",
                ))
            except Exception as e:
                results.append(CheckResult("MES 合约解析", False, str(e)))

        # 断开测试连接
        mgr._auto_reconnect = False
        mgr.disconnect()
        IBConnectionManager.reset()

    except Exception as e:
        results.append(CheckResult(
            f"IB 连接 ({host}:{port})",
            False,
            f"连接异常: {e}",
        ))

    return results


def check_dependencies() -> list[CheckResult]:
    """检查关键 Python 依赖"""
    results = []
    deps = [
        ("ib_insync", "IB API 接口"),
        ("yaml", "YAML 配置解析"),
        ("pytz", "时区处理"),
        ("numpy", "数值计算"),
        ("pandas", "数据处理"),
    ]
    for module, desc in deps:
        try:
            __import__(module)
            results.append(CheckResult(f"依赖 {module}", True, desc))
        except ImportError:
            results.append(CheckResult(f"依赖 {module}", False, f"{desc} — 未安装！"))

    return results


def check_log_dirs() -> list[CheckResult]:
    """检查日志和结果目录"""
    results = []
    dirs = [
        ("logs/", "日志目录"),
        ("results/", "回测结果"),
        ("results/daily/", "每日报告"),
    ]
    for d, desc in dirs:
        p = ROOT / d
        exists = p.exists()
        if not exists:
            p.mkdir(parents=True, exist_ok=True)
            detail = f"已自动创建"
        else:
            detail = "存在"
        results.append(CheckResult(f"{desc} {d}", True, detail))

    return results


def print_results(results: list[CheckResult], section: str) -> int:
    """打印检查结果，返回失败数"""
    print(f"\n{'='*55}")
    print(f"  {section}")
    print(f"{'='*55}")

    failures = 0
    for r in results:
        icon = "[OK]" if r.passed else "[!!]"
        print(f"  {icon} {r.name}")
        if r.detail:
            print(f"       {r.detail}")
        if not r.passed:
            failures += 1

    return failures


def main():
    parser = argparse.ArgumentParser(description="cc_quant_horse 启动前安全检查")
    parser.add_argument("--connect", action="store_true", help="执行 IB 连接检查（需 TWS 开启）")
    parser.add_argument("--live", action="store_true", help="检查实盘配置（port 7496）")
    args = parser.parse_args()

    print("\n" + "#" * 55)
    print("  cc_quant_horse — 启动前安全检查")
    print("#" * 55)

    total_failures = 0

    # 离线检查（始终执行）
    total_failures += print_results(check_config_files(), "配置文件检查")
    total_failures += print_results(check_config_values(), "配置值检查")
    total_failures += print_results(check_strategy_no_ib_insync(), "策略架构检查")
    total_failures += print_results(check_database(), "数据库检查")
    total_failures += print_results(check_dependencies(), "依赖检查")
    total_failures += print_results(check_log_dirs(), "目录检查")

    # 在线检查（可选）
    if args.connect:
        total_failures += print_results(
            check_ib_connection(live=args.live),
            f"IB 连接检查 ({'实盘' if args.live else 'Paper Trading'})",
        )
    else:
        print(f"\n{'='*55}")
        print("  IB 连接检查 — 跳过（加 --connect 启用）")
        print(f"{'='*55}")

    # 总结
    print(f"\n{'#'*55}")
    if total_failures == 0:
        print("  所有检查通过！可以启动 run_live.py")
    else:
        print(f"  发现 {total_failures} 项问题，请修复后再启动")
    print(f"{'#'*55}\n")

    return 0 if total_failures == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
