"""
run_download.py — 数据下载入口

使用方式（conda activate quant_trading 后运行）：

  # 下载期货数据（ES / MES，多时间框架）
  python run_download.py --type futures

  # 下载股票/ETF 数据（SPY / QQQ / IWM）
  python run_download.py --type stocks

  # 两者都下载
  python run_download.py --type all

  # 指定标的和起始日期（期货）
  python run_download.py --type futures --symbols MES ES --start 2024-01-01

  # 指定 K 线周期
  python run_download.py --type futures --bar-sizes "1 min" "5 mins" "1 day"

  # 显示数据库统计后退出（不下载）
  python run_download.py --stats

注意：运行前请确保 IB TWS 或 Gateway 已启动，且 API 连接已启用。
"""
from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

import yaml

# ---------------------------------------------------------------------------
# 日志配置
# ---------------------------------------------------------------------------
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
    handlers=[
        logging.StreamHandler(sys.stdout),
    ],
)
logger = logging.getLogger("run_download")


# ---------------------------------------------------------------------------
# 配置加载
# ---------------------------------------------------------------------------

def load_config(config_path: str = "config/settings.yaml") -> dict:
    path = Path(config_path)
    if not path.exists():
        logger.error("配置文件不存在: %s", config_path)
        sys.exit(1)
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


# ---------------------------------------------------------------------------
# 主函数
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(description="cc_quant_horse 数据下载工具")
    parser.add_argument(
        "--type", choices=["futures", "stocks", "all"], default="futures",
        help="下载类型：futures（期货）| stocks（股票ETF）| all（全部）",
    )
    parser.add_argument(
        "--symbols", nargs="+", default=None,
        help="覆盖配置中的标的列表，例：--symbols MES ES",
    )
    parser.add_argument(
        "--bar-sizes", nargs="+", dest="bar_sizes", default=None,
        help="覆盖配置中的K线周期，例：--bar-sizes '1 min' '5 mins' '1 day'",
    )
    parser.add_argument(
        "--start", default=None,
        help="连续合约起始日期（期货专用），例：--start 2024-01-01",
    )
    parser.add_argument(
        "--duration", default="2 Y",
        help="全量下载历史深度（股票专用），例：--duration '2 Y' 或 '200 D'",
    )
    parser.add_argument(
        "--gap-fill", action="store_true", dest="gap_fill",
        help="强制全量模式：忽略已有数据，从当前时间向历史补充缺口（配合 --duration 和 --bar-sizes 使用）",
    )
    parser.add_argument(
        "--stats", action="store_true",
        help="只显示数据库统计信息，不下载",
    )
    parser.add_argument(
        "--config", default="config/settings.yaml",
        help="配置文件路径（默认：config/settings.yaml）",
    )
    args = parser.parse_args()

    config = load_config(args.config)

    # ---------------------
    # 只显示统计信息
    # ---------------------
    if args.stats:
        _show_stats(config)
        return

    # ---------------------
    # 期货下载
    # ---------------------
    if args.type in ("futures", "all"):
        _run_futures(config, args)

    # ---------------------
    # 股票下载
    # ---------------------
    if args.type in ("stocks", "all"):
        _run_stocks(config, args)


def _run_futures(config: dict, args: argparse.Namespace) -> None:
    from data.download.futures_downloader import FuturesDownloader

    downloader = FuturesDownloader(config)
    try:
        downloader.connect()
        downloader.run(
            symbols=args.symbols,
            bar_sizes=args.bar_sizes,
            start_date=args.start,
        )
    except ConnectionRefusedError:
        logger.error("无法连接 IB，请确认 TWS/Gateway 正在运行且 API 已启用（端口: %s）",
                     config["ib"]["port"])
    except Exception as e:
        logger.exception("期货下载发生异常: %s", e)
    finally:
        downloader.disconnect()


def _run_stocks(config: dict, args: argparse.Namespace) -> None:
    from data.download.stock_downloader import StockDownloader

    downloader = StockDownloader(config)
    try:
        downloader.connect()
        downloader.run(
            symbols=args.symbols,
            bar_sizes=args.bar_sizes,
            duration=args.duration,
            force_full=args.gap_fill,
        )
    except ConnectionRefusedError:
        logger.error("无法连接 IB，请确认 TWS/Gateway 正在运行且 API 已启用（端口: %s）",
                     config["ib"]["port"])
    except Exception as e:
        logger.exception("股票下载发生异常: %s", e)
    finally:
        downloader.disconnect()


def _show_stats(config: dict) -> None:
    from data.download.futures_downloader import FuturesDownloader
    from data.download.stock_downloader import StockDownloader

    FuturesDownloader(config).display_db_summary()
    StockDownloader(config).display_db_summary()


if __name__ == "__main__":
    main()
