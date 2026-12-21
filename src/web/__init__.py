"""Web dashboard backend, scheduler, and JSON serialization."""

from src.web.serializer import build_dashboard_payload
from src.web.server import BotController, create_web_server

__all__ = [
    "BotController",
    "build_dashboard_payload",
    "create_web_server",
]
