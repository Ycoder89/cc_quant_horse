"""
monitoring/monitor.py — 8 终端统一监控面板

读取各终端写出的 logs/heartbeat_*.json，每 10 秒刷新一次，
在单一终端窗口显示所有终端的连接状态、持仓、盈亏、预警。

用法：
    python -m monitoring.monitor           # 默认 10 秒刷新
    python -m monitoring.monitor --interval 5
    python -m monitoring.monitor --logs-dir logs
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

# ---------------------------------------------------------------------------
# 终端颜色（Windows CMD / PowerShell ANSI 支持检查）
# ---------------------------------------------------------------------------
_ANSI = sys.stdout.isatty() and os.name != "nt" or (
    os.name == "nt" and os.environ.get("WT_SESSION")  # Windows Terminal
)

def _c(text: str, code: str) -> str:
    """若支持 ANSI 则加颜色，否则原样返回"""
    return f"\033[{code}m{text}\033[0m" if _ANSI else text

RED    = lambda t: _c(t, "31")
GREEN  = lambda t: _c(t, "32")
YELLOW = lambda t: _c(t, "33")
CYAN   = lambda t: _c(t, "36")
BOLD   = lambda t: _c(t, "1")
DIM    = lambda t: _c(t, "2")


# ---------------------------------------------------------------------------
# 心跳文件读取
# ---------------------------------------------------------------------------

def load_heartbeats(logs_dir: Path) -> list[dict]:
    """读取 logs/ 下所有 heartbeat_*.json，返回解析结果列表"""
    results = []
    for p in sorted(logs_dir.glob("heartbeat_*.json")):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            data["_file"] = p.name
            data["_mtime"] = p.stat().st_mtime
            results.append(data)
        except Exception:
            # 文件损坏或正在写入，跳过本次
            pass
    return results


def staleness(hb: dict) -> float:
    """返回心跳距今多少秒（基于文件 mtime，更可靠）"""
    return time.time() - hb.get("_mtime", 0)


# ---------------------------------------------------------------------------
# 格式化辅助
# ---------------------------------------------------------------------------

def fmt_pnl(v: float) -> str:
    s = f"${v:+,.2f}"
    return GREEN(s) if v >= 0 else RED(s)


def fmt_conn(hb: dict, stale_secs: float) -> str:
    if stale_secs > 120:                  # 2 分钟无心跳 = 终端可能已挂
        return RED("⛔ 离线")
    if not hb.get("connected", True):
        return RED("✗ 断线")
    if hb.get("data_timeout", False):
        return YELLOW("⚠ 数据冻结")
    return GREEN("✓ 连通")


def fmt_positions(pos: dict) -> str:
    if not pos:
        return DIM("—")
    parts = []
    for sym, qty in pos.items():
        arrow = "▲" if qty > 0 else "▼"
        parts.append(f"{arrow}{sym}×{abs(qty)}")
    return "  ".join(parts)


def fmt_last_bar(hb: dict) -> str:
    raw = hb.get("last_bar_time")
    if not raw:
        return DIM("—")
    try:
        dt = datetime.fromisoformat(raw)
        # 转为本地时间显示
        local = dt.astimezone()
        return local.strftime("%H:%M:%S")
    except Exception:
        return raw[:8]


def fmt_strategy(hb: dict) -> str:
    names = hb.get("strategy", [])
    sym   = hb.get("symbols", [])
    tag   = "/".join(names[:2])
    if len(names) > 2:
        tag += f"+{len(names)-2}"
    sym_tag = ",".join(sym[:2])
    if len(sym) > 2:
        sym_tag += f"+{len(sym)-2}"
    return f"{tag} [{sym_tag}]" if sym_tag else tag


# ---------------------------------------------------------------------------
# 主渲染
# ---------------------------------------------------------------------------

def render(heartbeats: list[dict], logs_dir: Path) -> None:
    """清屏并打印统一面板"""
    # 清屏
    os.system("cls" if os.name == "nt" else "clear")

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    print(BOLD(f"{'='*80}"))
    print(BOLD(f"  cc_quant_horse  统一监控面板  |  {now_str}"))
    print(BOLD(f"{'='*80}"))

    if not heartbeats:
        print(YELLOW("\n  未找到心跳文件。请确认各终端已启动（run_live.py）。"))
        print(DIM(f"  监控目录: {logs_dir.resolve()}"))
        print()
        return

    # ---- 表头 ----
    COL = [30, 12, 14, 14, 10, 10, 8]
    HDR = ["策略 [标的]", "连接状态", "持仓", "今日 PnL", "净值", "最后K线", "K线数"]
    header = "  ".join(h.ljust(COL[i]) for i, h in enumerate(HDR))
    print(BOLD(header))
    print(DIM("-" * 80))

    total_pnl   = 0.0
    total_equity = 0.0
    warnings_all: list[str] = []

    for hb in heartbeats:
        stale  = staleness(hb)
        conn   = fmt_conn(hb, stale)
        pos    = fmt_positions(hb.get("positions", {}))
        pnl    = hb.get("today_pnl", 0.0)
        equity = hb.get("equity", 0.0)
        total_pnl   += pnl
        total_equity += equity

        row = [
            fmt_strategy(hb)[:COL[0]].ljust(COL[0]),
            conn.ljust(COL[1] + 10),   # +10 补 ANSI 字节
            pos[:COL[2]].ljust(COL[2]),
            fmt_pnl(pnl).ljust(COL[3] + 10),
            f"${equity:,.0f}".ljust(COL[4]),
            fmt_last_bar(hb).ljust(COL[5]),
            str(hb.get("bar_count", 0)).ljust(COL[6]),
        ]
        print("  ".join(row))

        # 收集预警
        for w in hb.get("warnings", []):
            warnings_all.append(f"[{fmt_strategy(hb)}] {w}")
        if stale > 120:
            warnings_all.append(f"[{fmt_strategy(hb)}] 心跳超过 {int(stale)}s 未更新（终端可能已挂）")
        if hb.get("data_timeout"):
            warnings_all.append(f"[{fmt_strategy(hb)}] 数据心跳超时（IB 推送已停止）")

    # ---- 汇总行 ----
    print(DIM("-" * 80))
    print(
        BOLD(f"  {'合计':.<28}{'':12}{'':14}{fmt_pnl(total_pnl):<24}${total_equity:,.0f}")
    )

    # ---- 预警区 ----
    if warnings_all:
        print()
        print(BOLD(RED(f"  ⚠  预警 ({len(warnings_all)} 条)")))
        for w in warnings_all[:10]:   # 最多显示 10 条
            print(RED(f"    • {w}"))
        if len(warnings_all) > 10:
            print(DIM(f"    … 还有 {len(warnings_all)-10} 条"))
    else:
        print()
        print(GREEN("  ✓  所有终端运行正常"))

    # ---- 底部提示 ----
    n_active = sum(1 for h in heartbeats if staleness(h) <= 120)
    n_total  = len(heartbeats)
    print()
    print(DIM(f"  活跃终端: {n_active}/{n_total}  |  "
              f"心跳目录: {logs_dir.resolve()}  |  Ctrl+C 退出"))
    print(DIM(f"{'='*80}"))


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(description="cc_quant_horse 统一监控面板")
    parser.add_argument("--interval", type=int, default=10,
                        help="刷新间隔秒数（默认 10）")
    parser.add_argument("--logs-dir", default="logs",
                        help="心跳文件目录（默认 logs/）")
    args = parser.parse_args()

    logs_dir = Path(args.logs_dir)
    if not logs_dir.exists():
        print(f"[monitor] 目录不存在: {logs_dir}")
        sys.exit(1)

    print(f"[monitor] 启动监控，每 {args.interval} 秒刷新，Ctrl+C 退出...")
    time.sleep(1)

    try:
        while True:
            hbs = load_heartbeats(logs_dir)
            render(hbs, logs_dir)
            time.sleep(args.interval)
    except KeyboardInterrupt:
        print("\n[monitor] 已退出。")


if __name__ == "__main__":
    main()
