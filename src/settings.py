"""Runtime configuration loader & persistence (JSON + .env + environment variables)."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from src.config import LeagueConfig
from src.ingest.kickbase_v4 import DEFAULT_KICKBASE_BASE_URL

VALID_MODES = ("demo", "kickbase_v4", "json_snapshot", "http_snapshot")


def load_dotenv_file(path: str | Path = ".env") -> dict[str, str]:
    """Parse a simple ``KEY=VALUE`` ``.env`` file into ``os.environ`` (without overwriting)."""
    env_path = Path(path)
    loaded: dict[str, str] = {}
    if not env_path.is_file():
        return loaded
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        if key:
            loaded[key] = value
            os.environ.setdefault(key, value)
    return loaded


def _env_bool(key: str, default: bool) -> bool:
    raw = os.environ.get(key)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(key: str, default: int) -> int:
    raw = os.environ.get(key)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw.strip())
    except ValueError:
        return default


def _env_float(key: str, default: float) -> float:
    raw = os.environ.get(key)
    if raw is None or not raw.strip():
        return default
    try:
        return float(raw.strip())
    except ValueError:
        return default


def _mask_secret(secret: str) -> str:
    if not secret:
        return ""
    if len(secret) <= 6:
        return "••••••"
    return f"{secret[:3]}••••••{secret[-3:]}"


@dataclass
class RuntimeSettings:
    """Persisted server, ingestion, league, and alerting settings."""

    mode: str = "demo"
    poll_interval_minutes: int = 15

    # Kickbase API v4 (read-only)
    kickbase_email: str = ""
    kickbase_password: str = ""
    kickbase_league_id: str = ""
    kickbase_league_name: str = "Bundesliga Liga"
    kickbase_base_url: str = DEFAULT_KICKBASE_BASE_URL

    # Optional local JSON or custom HTTP snapshot mode
    snapshot_path: str = ""
    http_snapshot_base_url: str = ""
    http_snapshot_token: str = ""
    self_manager_id: str = ""

    # League rules
    starting_budget: int = 50_000_000
    points_reward_per_point: int = 1_000
    max_debt_ratio: float = 0.33

    # Telegram alerts
    telegram_enabled: bool = False
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    telegram_dry_run: bool = False

    # Optional dashboard HTTP Basic Auth password (user: admin)
    dashboard_password: str = ""

    def validate(self) -> None:
        if self.mode not in VALID_MODES:
            raise ValueError(f"Ungültiger Modus '{self.mode}'. Erlaubt: {', '.join(VALID_MODES)}")
        if self.poll_interval_minutes < 1 or self.poll_interval_minutes > 1440:
            raise ValueError("poll_interval_minutes muss zwischen 1 und 1440 liegen")
        if self.starting_budget < 0:
            raise ValueError("starting_budget darf nicht negativ sein")
        if self.points_reward_per_point < 0:
            raise ValueError("points_reward_per_point darf nicht negativ sein")
        if not (0.0 <= self.max_debt_ratio <= 1.0):
            raise ValueError("max_debt_ratio muss zwischen 0.0 und 1.0 liegen")

    def to_league_config(self) -> LeagueConfig:
        league_id = self.kickbase_league_id.strip() or "buli-demo"
        league_name = self.kickbase_league_name.strip() or "Bundesliga Liga"
        return LeagueConfig(
            league_id=league_id,
            league_name=league_name,
            starting_budget=self.starting_budget,
            points_reward_per_point=self.points_reward_per_point,
            max_debt_ratio=self.max_debt_ratio,
        )

    def to_public_dict(self) -> dict[str, Any]:
        """Serialize settings safely for the browser (never exposing raw secrets)."""
        return {
            "mode": self.mode,
            "poll_interval_minutes": self.poll_interval_minutes,
            "kickbase_email": self.kickbase_email,
            "has_kickbase_password": bool(self.kickbase_password),
            "kickbase_password_masked": _mask_secret(self.kickbase_password),
            "kickbase_league_id": self.kickbase_league_id,
            "kickbase_league_name": self.kickbase_league_name,
            "kickbase_base_url": self.kickbase_base_url,
            "snapshot_path": self.snapshot_path,
            "http_snapshot_base_url": self.http_snapshot_base_url,
            "has_http_snapshot_token": bool(self.http_snapshot_token),
            "self_manager_id": self.self_manager_id,
            "starting_budget": self.starting_budget,
            "points_reward_per_point": self.points_reward_per_point,
            "max_debt_ratio": self.max_debt_ratio,
            "telegram_enabled": self.telegram_enabled,
            "has_telegram_bot_token": bool(self.telegram_bot_token),
            "telegram_bot_token_masked": _mask_secret(self.telegram_bot_token),
            "telegram_chat_id": self.telegram_chat_id,
            "telegram_dry_run": self.telegram_dry_run,
            "dashboard_auth_enabled": bool(self.dashboard_password),
        }

    def apply_update(self, payload: dict[str, Any]) -> None:
        """Apply partial updates from the web UI, preserving secrets if omitted or blank."""
        if "mode" in payload and str(payload["mode"]).strip():
            self.mode = str(payload["mode"]).strip()
        if "poll_interval_minutes" in payload:
            self.poll_interval_minutes = int(payload["poll_interval_minutes"])
        if "kickbase_email" in payload:
            self.kickbase_email = str(payload["kickbase_email"]).strip()
        if "kickbase_password" in payload and str(payload["kickbase_password"]):
            self.kickbase_password = str(payload["kickbase_password"])
        if "kickbase_league_id" in payload:
            self.kickbase_league_id = str(payload["kickbase_league_id"]).strip()
        if "kickbase_league_name" in payload:
            self.kickbase_league_name = str(payload["kickbase_league_name"]).strip()
        if "kickbase_base_url" in payload and str(payload["kickbase_base_url"]).strip():
            self.kickbase_base_url = str(payload["kickbase_base_url"]).strip()
        if "snapshot_path" in payload:
            self.snapshot_path = str(payload["snapshot_path"]).strip()
        if "http_snapshot_base_url" in payload:
            self.http_snapshot_base_url = str(payload["http_snapshot_base_url"]).strip()
        if "http_snapshot_token" in payload and str(payload["http_snapshot_token"]):
            self.http_snapshot_token = str(payload["http_snapshot_token"])
        if "self_manager_id" in payload:
            self.self_manager_id = str(payload["self_manager_id"]).strip()
        if "starting_budget" in payload:
            self.starting_budget = int(payload["starting_budget"])
        if "points_reward_per_point" in payload:
            self.points_reward_per_point = int(payload["points_reward_per_point"])
        if "max_debt_ratio" in payload:
            self.max_debt_ratio = float(payload["max_debt_ratio"])
        if "telegram_enabled" in payload:
            self.telegram_enabled = bool(payload["telegram_enabled"])
        if "telegram_bot_token" in payload and str(payload["telegram_bot_token"]):
            self.telegram_bot_token = str(payload["telegram_bot_token"]).strip()
        if "telegram_chat_id" in payload:
            self.telegram_chat_id = str(payload["telegram_chat_id"]).strip()
        if "telegram_dry_run" in payload:
            self.telegram_dry_run = bool(payload["telegram_dry_run"])
        self.validate()

    @classmethod
    def load(
        cls,
        settings_path: str | Path | None = None,
        *,
        dotenv_path: str | Path | None = ".env",
    ) -> RuntimeSettings:
        """Load settings from JSON file (if present) and apply environment variable defaults."""
        if dotenv_path is not None:
            load_dotenv_file(dotenv_path)

        data: dict[str, Any] = {}
        if settings_path is not None and Path(settings_path).is_file():
            raw = json.loads(Path(settings_path).read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                data = raw

        def _pick_str(field_name: str, env_key: str, default: str = "") -> str:
            if field_name in data and data[field_name] not in (None, ""):
                return str(data[field_name])
            return os.environ.get(env_key, default)

        settings = cls(
            mode=_pick_str("mode", "KICKBASE_MODE", "demo"),
            poll_interval_minutes=int(
                data.get("poll_interval_minutes", _env_int("POLL_INTERVAL_MINUTES", 15))
            ),
            kickbase_email=_pick_str("kickbase_email", "KICKBASE_EMAIL", ""),
            kickbase_password=_pick_str("kickbase_password", "KICKBASE_PASSWORD", ""),
            kickbase_league_id=_pick_str("kickbase_league_id", "KICKBASE_LEAGUE_ID", ""),
            kickbase_league_name=_pick_str(
                "kickbase_league_name", "KICKBASE_LEAGUE_NAME", "Bundesliga Liga"
            ),
            kickbase_base_url=_pick_str(
                "kickbase_base_url", "KICKBASE_BASE_URL", DEFAULT_KICKBASE_BASE_URL
            ),
            snapshot_path=_pick_str("snapshot_path", "SNAPSHOT_PATH", ""),
            http_snapshot_base_url=_pick_str(
                "http_snapshot_base_url", "HTTP_SNAPSHOT_BASE_URL", ""
            ),
            http_snapshot_token=_pick_str("http_snapshot_token", "HTTP_SNAPSHOT_TOKEN", ""),
            self_manager_id=_pick_str("self_manager_id", "SELF_MANAGER_ID", ""),
            starting_budget=int(
                data.get("starting_budget", _env_int("LEAGUE_STARTING_BUDGET", 50_000_000))
            ),
            points_reward_per_point=int(
                data.get(
                    "points_reward_per_point",
                    _env_int("LEAGUE_POINTS_REWARD", 1_000),
                )
            ),
            max_debt_ratio=float(
                data.get("max_debt_ratio", _env_float("LEAGUE_MAX_DEBT_RATIO", 0.33))
            ),
            telegram_enabled=bool(
                data.get("telegram_enabled", _env_bool("TELEGRAM_ENABLED", False))
            ),
            telegram_bot_token=_pick_str("telegram_bot_token", "TELEGRAM_BOT_TOKEN", ""),
            telegram_chat_id=_pick_str("telegram_chat_id", "TELEGRAM_CHAT_ID", ""),
            telegram_dry_run=bool(
                data.get("telegram_dry_run", _env_bool("TELEGRAM_DRY_RUN", False))
            ),
            dashboard_password=_pick_str("dashboard_password", "DASHBOARD_PASSWORD", ""),
        )

        # Auto-enable kickbase_v4 mode if credentials + league_id were provided via env and no file existed
        if (
            not data
            and settings.mode == "demo"
            and settings.kickbase_email
            and settings.kickbase_password
            and settings.kickbase_league_id
        ):
            settings.mode = "kickbase_v4"

        # Auto-enable telegram if token & chat_id were provided via env and flag wasn't set in file
        if (
            not data
            and not settings.telegram_enabled
            and settings.telegram_bot_token
            and settings.telegram_chat_id
        ):
            settings.telegram_enabled = True

        settings.validate()
        return settings

    def save(self, settings_path: str | Path) -> None:
        """Persist settings to JSON file with restricted permissions (0600)."""
        self.validate()
        target = Path(settings_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = asdict(self)
        target.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        try:
            os.chmod(target, 0o600)
        except OSError:
            pass
