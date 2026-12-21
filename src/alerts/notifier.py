"""Alert formatting and delivery channels (Console, Markdown digest, Telegram Bot API)."""

from __future__ import annotations

import json
import urllib.request
from collections.abc import Callable, Sequence
from typing import Any, Protocol

from src.alerts.models import AlertMessage, AlertSeverity

_SEVERITY_ICON: dict[AlertSeverity, str] = {
    AlertSeverity.URGENT: "[URGENT]",
    AlertSeverity.OPPORTUNITY: "[OPPORTUNITY]",
    AlertSeverity.INFO: "[INFO]",
}


class Notifier(Protocol):
    """Output channel for dispatching decision-support alerts."""

    def send(self, alerts: Sequence[AlertMessage]) -> int:
        """Deliver ``alerts`` and return the count of dispatched messages."""
        ...


def format_alert_markdown(alert: AlertMessage) -> str:
    """Format a single ``AlertMessage`` as concise Markdown text."""
    badge = _SEVERITY_ICON[alert.severity]
    lines = [f"*{badge} {alert.title}*", alert.body]
    if alert.recommended_bid is not None:
        lines.append(f"Empfohlenes Gebot: `{alert.recommended_bid:,} EUR`")
    return "\n".join(lines)


def format_digest_markdown(alerts: Sequence[AlertMessage], league_name: str) -> str:
    """Format a batch of alerts as a single digest message."""
    if not alerts:
        return f"*{league_name}*: Keine neuen Kickbase-Alerts."
    header = f"*Kickbase Decision Digest — {league_name}* ({len(alerts)} Alerts)"
    blocks = [format_alert_markdown(alert) for alert in alerts]
    return "\n\n".join([header, *blocks])


class ConsoleNotifier:
    """Writes formatted alerts to a sink callback (defaults to ``print``)."""

    def __init__(self, sink: Callable[[str], None] | None = None) -> None:
        self._sink: Callable[[str], None] = sink if sink is not None else print

    def send(self, alerts: Sequence[AlertMessage]) -> int:
        """Emit each alert via the configured sink."""
        for alert in alerts:
            self._sink(format_alert_markdown(alert))
        return len(alerts)


HttpPostFn = Callable[[str, dict[str, Any], float], dict[str, Any]]


def _default_http_post(url: str, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
    encoded = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=encoded,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        data = json.loads(response.read().decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Expected JSON object response from {url}")
    return data


class TelegramNotifier:
    """Dispatches decision-support alerts via the Telegram Bot API ``sendMessage``.

    Supports ``dry_run=True`` and custom ``http_post`` transport for offline testing.
    """

    def __init__(
        self,
        bot_token: str,
        chat_id: str,
        *,
        dry_run: bool = False,
        timeout_seconds: float = 10.0,
        http_post: HttpPostFn | None = None,
    ) -> None:
        if not bot_token.strip():
            raise ValueError("bot_token must not be empty")
        if not chat_id.strip():
            raise ValueError("chat_id must not be empty")
        self.bot_token = bot_token
        self.chat_id = chat_id
        self.dry_run = dry_run
        self.timeout_seconds = timeout_seconds
        self._http_post: HttpPostFn = http_post if http_post is not None else _default_http_post
        self.last_payloads: list[dict[str, Any]] = []

    def send(self, alerts: Sequence[AlertMessage]) -> int:
        """Send each alert to the configured Telegram chat."""
        url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
        sent = 0
        for alert in alerts:
            payload: dict[str, Any] = {
                "chat_id": self.chat_id,
                "text": format_alert_markdown(alert),
                "parse_mode": "Markdown",
                "disable_web_page_preview": True,
            }
            self.last_payloads.append(payload)
            if not self.dry_run:
                response = self._http_post(url, payload, self.timeout_seconds)
                if not response.get("ok", False):
                    raise RuntimeError(f"Telegram API error: {response}")
            sent += 1
        return sent
