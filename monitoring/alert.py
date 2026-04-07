"""
monitoring/alert.py — 异常告警系统

支持告警类型：
  1. IB 连接断线 / 重连
  2. 连续亏损触发风控停止
  3. 日内亏损超限
  4. 系统异常（未捕获异常）
  5. EOD 平仓通知

通知渠道：
  - 邮件（SMTP，支持 Gmail / QQ / 企业邮箱）
  - 终端日志（始终输出）

用法：
    alert_mgr = AlertManager(config)
    alert_mgr.send("连续亏损", "连续亏损 2 次，当日交易已停止", level="WARNING")
"""
from __future__ import annotations

import logging
import smtplib
from datetime import datetime, timezone
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import Optional

logger = logging.getLogger(__name__)


class AlertManager:
    """异常告警管理器。"""

    def __init__(self, config: dict) -> None:
        alert_cfg = config.get("monitoring", {}).get("alert", {})

        self._enabled = alert_cfg.get("enabled", False)
        self._smtp_host = alert_cfg.get("smtp_host", "")
        self._smtp_port = alert_cfg.get("smtp_port", 587)
        self._smtp_user = alert_cfg.get("smtp_user", "")
        self._smtp_pass = alert_cfg.get("smtp_pass", "")
        self._from_addr = alert_cfg.get("from_addr", self._smtp_user)
        self._to_addrs: list[str] = alert_cfg.get("to_addrs", [])
        self._use_tls = alert_cfg.get("use_tls", True)

        # 告警去重：同类告警每日只发一次
        self._sent_today: dict[str, datetime] = {}
        self._current_date: Optional[str] = None

        mode = config.get("account", {}).get("mode", "paper").upper()
        self._subject_prefix = f"[cc_quant_horse {mode}]"

        if self._enabled and self._smtp_host:
            logger.info("[AlertManager] 邮件告警已启用: %s → %s",
                        self._from_addr, self._to_addrs)
        else:
            logger.info("[AlertManager] 邮件告警未启用（仅终端日志）")

    def on_session_start(self, date_str: str) -> None:
        """新交易日重置去重记录"""
        self._current_date = date_str
        self._sent_today.clear()

    def send(
        self,
        title: str,
        message: str,
        level: str = "WARNING",
    ) -> None:
        """
        发送告警。

        Args:
            title:   告警标题（如 "连续亏损"）
            message: 告警详情
            level:   日志级别 ("INFO", "WARNING", "ERROR")
        """
        # 终端日志（始终输出）
        log_msg = f"[ALERT] {title}: {message}"
        if level == "ERROR":
            logger.error(log_msg)
        elif level == "WARNING":
            logger.warning(log_msg)
        else:
            logger.info(log_msg)

        # 去重检查
        if title in self._sent_today:
            logger.debug("[AlertManager] 告警已发送过，跳过: %s", title)
            return

        self._sent_today[title] = datetime.now(timezone.utc)

        # 邮件通知
        if self._enabled and self._smtp_host and self._to_addrs:
            self._send_email(title, message, level)

    def _send_email(self, title: str, message: str, level: str) -> None:
        """通过 SMTP 发送邮件"""
        subject = f"{self._subject_prefix} {level}: {title}"

        now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
        body = (
            f"告警时间: {now_str}\n"
            f"告警级别: {level}\n"
            f"告警类型: {title}\n"
            f"\n"
            f"详情:\n{message}\n"
            f"\n"
            f"---\n"
            f"cc_quant_horse 自动告警"
        )

        msg = MIMEMultipart()
        msg["From"] = self._from_addr
        msg["To"] = ", ".join(self._to_addrs)
        msg["Subject"] = subject
        msg.attach(MIMEText(body, "plain", "utf-8"))

        try:
            if self._use_tls:
                server = smtplib.SMTP(self._smtp_host, self._smtp_port)
                server.starttls()
            else:
                server = smtplib.SMTP_SSL(self._smtp_host, self._smtp_port)

            server.login(self._smtp_user, self._smtp_pass)
            server.sendmail(self._from_addr, self._to_addrs, msg.as_string())
            server.quit()
            logger.info("[AlertManager] 邮件已发送: %s → %s", subject, self._to_addrs)
        except Exception as e:
            logger.error("[AlertManager] 邮件发送失败: %s", e)

    # ------------------------------------------------------------------
    # 预定义告警（供 LiveTrader 直接调用）
    # ------------------------------------------------------------------

    def alert_connection_lost(self, details: str = "") -> None:
        """IB 连接断线告警"""
        self.send(
            "IB 连接断线",
            f"与 TWS/Gateway 的连接已断开。\n{details}",
            level="ERROR",
        )

    def alert_connection_restored(self) -> None:
        """IB 连接恢复"""
        self.send(
            "IB 连接恢复",
            "与 TWS/Gateway 的连接已恢复。",
            level="INFO",
        )

    def alert_consecutive_losses(self, count: int, daily_pnl: float) -> None:
        """连续亏损触发风控"""
        self.send(
            "连续亏损停止",
            f"连续亏损 {count} 次，当日交易已停止。\n"
            f"当日 PnL: ${daily_pnl:+,.2f}",
            level="WARNING",
        )

    def alert_daily_loss_limit(self, daily_pnl: float, limit: float) -> None:
        """日内亏损超限"""
        self.send(
            "日亏超限停止",
            f"当日亏损 ${daily_pnl:+,.2f} 已超过限额 ${limit:,.2f}。\n"
            f"当日交易已停止。",
            level="WARNING",
        )

    def alert_eod_close(self, positions_closed: int, date_str: str) -> None:
        """EOD 平仓通知"""
        self.send(
            "EOD 平仓完成",
            f"日期: {date_str}\n"
            f"平仓标的数: {positions_closed}",
            level="INFO",
        )

    def alert_system_error(self, error: str) -> None:
        """系统异常告警"""
        self.send(
            "系统异常",
            f"发生未处理异常:\n{error}",
            level="ERROR",
        )
