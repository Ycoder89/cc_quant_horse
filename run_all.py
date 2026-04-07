"""
run_all.py — 统一启动 10 个 Paper Trading 终端

功能：
  - 生成并执行 .bat 脚本，按顺序在独立窗口启动 10 个终端
  - 每个终端间隔 5 秒（避免 IB 连接冲击）
  - 支持 --live 切换实盘端口
  - 支持 --terminals 选择性启动

用法：
    python run_all.py              # Paper Trading（默认）
    python run_all.py --live       # 实盘（port 7496）
    python run_all.py --terminals 1,2,7   # 只启动 T1, T2, T7
    python run_all.py --dry-run    # 只显示启动命令，不实际运行
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

# 10 终端配置：(终端号, 策略名, 额外参数)
TERMINALS = [
    (1, "orb_tsla",           []),
    (2, "vwap_revert_opt",    ["--symbol", "MES"]),
    (3, "swing_revert",       []),
    (4, "vix_reversion",      []),
    (5, "trend_momentum",     []),
    (6, "high_52w",           []),
    (7, "trend_continuation_tsla", []),   # TSLA 5min，标的从 config 读取
    (8, "vrs",                []),
    (9, "swing_trend",        []),
    (10, "trend_continuation_amd", []),   # TrendCont AMD 5min（T10 新增）
]

STARTUP_INTERVAL = 5  # 每个终端启动间隔（秒）


def main():
    parser = argparse.ArgumentParser(description="统一启动 Paper Trading 终端")
    parser.add_argument("--live", action="store_true", help="使用实盘端口 (7496)")
    parser.add_argument("--terminals", type=str, default=None,
                        help="指定终端号，逗号分隔 (例: 1,2,7)")
    parser.add_argument("--dry-run", action="store_true",
                        help="只显示命令，不执行")
    parser.add_argument("--interval", type=int, default=STARTUP_INTERVAL,
                        help=f"启动间隔秒数 (默认 {STARTUP_INTERVAL})")
    args = parser.parse_args()

    # 过滤终端
    terminals = list(TERMINALS)
    if args.terminals:
        selected = {int(x) for x in args.terminals.split(",")}
        terminals = [t for t in TERMINALS if t[0] in selected]
        if not terminals:
            print(f"[错误] 无效终端号: {args.terminals}")
            sys.exit(1)

    mode = "实盘" if args.live else "Paper Trading"
    py = sys.executable
    cwd = os.getcwd()

    print()
    print("=" * 60)
    print(f"  cc_quant_horse — {mode} 统一启动")
    print(f"  终端数: {len(terminals)} | 间隔: {args.interval}s")
    print(f"  时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print(f"  Python: {py}")
    print(f"  工作目录: {cwd}")
    print("=" * 60)

    # 构建 .bat 脚本（纯英文避免 cmd 编码乱码）
    bat_lines = [
        "@echo off",
        f"cd /d \"{cwd}\"",
        "",
        f"echo === cc_quant_horse {mode} ===",
        f"echo Starting {len(terminals)} terminals, interval {args.interval}s",
        "echo.",
    ]

    for i, (tid, strategy, extra_args) in enumerate(terminals):
        cmd_parts = [f"\"{py}\"", "run_live.py", "--strategy", strategy,
                     "--client-id", str(tid)]
        cmd_parts.extend(extra_args)
        if args.live:
            cmd_parts.append("--live")
        cmd_str = " ".join(cmd_parts)

        title = f"T{tid} {strategy}"
        print(f"  T{tid}: {cmd_str}")

        bat_lines.append(f"echo Starting T{tid} ({strategy})...")
        bat_lines.append(f'start "{title}" cmd /k "{cmd_str}"')

        # 最后一个不等
        if i < len(terminals) - 1:
            bat_lines.append(f"timeout /t {args.interval} /nobreak >nul")

        bat_lines.append("")

    bat_lines.extend([
        "echo.",
        f"echo === All {len(terminals)} terminals started ===",
        "echo Close each terminal window to stop the strategy",
        "echo Press any key to close this launcher...",
        "pause >nul",
    ])

    print()

    # 写入 .bat 文件
    bat_path = Path(cwd) / "start_terminals.bat"
    bat_content = "\r\n".join(bat_lines) + "\r\n"

    if args.dry_run:
        print("[dry-run] 生成的 .bat 脚本内容：")
        print()
        print(bat_content)
        return

    # 实盘确认
    if args.live:
        print("  ⚠️  即将启动实盘交易！按 Enter 确认，Ctrl+C 取消...")
        try:
            input()
        except KeyboardInterrupt:
            print("\n已取消")
            return

    bat_path.write_text(bat_content, encoding="ascii")  # 纯英文内容，无编码问题
    print(f"  已生成启动脚本: {bat_path}")
    print(f"  正在执行...")
    print()

    # 执行 .bat
    subprocess.Popen(
        [str(bat_path)],
        shell=True,
        cwd=cwd,
    )

    print(f"  ✓ 启动脚本已执行，{len(terminals)} 个终端窗口将依次打开")
    print(f"  日志由 run_live.py 写入 logs/ 目录")
    print(f"  关闭各终端窗口即可停止对应策略")
    print()


if __name__ == "__main__":
    main()
