"""Decision-support alert detection and notification channels."""

from src.alerts.detector import AlertConfig, AlertDetector
from src.alerts.models import AlertKind, AlertMessage, AlertSeverity
from src.alerts.notifier import (
    ConsoleNotifier,
    Notifier,
    TelegramNotifier,
    format_alert_markdown,
    format_digest_markdown,
)

__all__ = [
    "AlertConfig",
    "AlertDetector",
    "AlertKind",
    "AlertMessage",
    "AlertSeverity",
    "ConsoleNotifier",
    "Notifier",
    "TelegramNotifier",
    "format_alert_markdown",
    "format_digest_markdown",
]
