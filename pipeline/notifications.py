"""Cross-platform notification dispatcher for batch completion and alerts.

Uses pure Python stdlib for desktop notifications (macOS osascript,
Linux notify-send, Windows PowerShell) and optional httpx for webhooks.
"""

from __future__ import annotations

import logging
import platform
import subprocess
from typing import Any

logger = logging.getLogger(__name__)


class NotificationManager:
    """Send desktop and optional webhook notifications."""

    def __init__(self, desktop_enabled: bool = True, webhook_url: str = "") -> None:
        self.desktop_enabled = desktop_enabled
        self.webhook_url = webhook_url.strip()

    def notify_batch_complete(self, summary: dict[str, Any], batch_id: str = "") -> None:
        """Notify user when an application batch finishes."""
        submitted = summary.get("submitted", 0)
        needs_manual = summary.get("needs_manual", 0) + summary.get("blocked", 0)
        total = summary.get("total", 0)

        title = "Job Application Agent"
        message = (
            f"Batch {batch_id or 'run'} finished ({total} jobs): "
            f"{submitted} submitted, {needs_manual} kept open in Chrome for manual review."
        )

        if self.desktop_enabled:
            self.send_desktop(title, message)

        if self.webhook_url:
            self.send_webhook(title, message)

    def send_desktop(self, title: str, message: str) -> bool:
        """Send a native OS desktop notification."""
        system = platform.system()
        try:
            if system == "Darwin":
                safe_msg = message.replace('"', '\\"')
                safe_title = title.replace('"', '\\"')
                subprocess.run(
                    ["osascript", "-e", f'display notification "{safe_msg}" with title "{safe_title}"'],
                    check=False,
                    timeout=5,
                    capture_output=True,
                )
                return True
            if system == "Linux":
                subprocess.run(
                    ["notify-send", title, message],
                    check=False,
                    timeout=5,
                    capture_output=True,
                )
                return True
            if system == "Windows":
                ps = (
                    f'[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, '
                    f'ContentType = WindowsRuntime] > $null; '
                    f'Write-Output "{title}: {message}"'
                )
                subprocess.run(["powershell", "-Command", ps], check=False, timeout=5, capture_output=True)
                return True
        except Exception as exc:
            logger.debug("Desktop notification failed: %s", exc)
        return False

    def send_webhook(self, title: str, message: str) -> bool:
        """Send a notification to a Slack/Discord/generic webhook URL."""
        if not self.webhook_url:
            return False
        try:
            import httpx

            resp = httpx.post(
                self.webhook_url,
                json={"text": f"*{title}*\n{message}", "content": f"**{title}**\n{message}"},
                timeout=8.0,
            )
            return resp.status_code < 400
        except Exception as exc:
            logger.debug("Webhook notification failed: %s", exc)
            return False
