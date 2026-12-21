"""Built-in web dashboard server, REST API, and 15-minute background scheduler."""

from __future__ import annotations

import base64
import json
import mimetypes
import secrets
import threading
import traceback
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from src.alerts.models import AlertKind, AlertMessage, AlertSeverity
from src.alerts.notifier import ConsoleNotifier, Notifier, TelegramNotifier
from src.config import LeagueConfig
from src.db.database import init_db, load_recent_alerts
from src.ingest.kickbase_v4 import KickbaseV4Provider
from src.ingest.provider import (
    JsonSnapshotProvider,
    LeagueSnapshotBundle,
    ReadOnlyHttpSnapshotProvider,
)
from src.pipeline import DecisionBotPipeline, ManagerSeed, PipelineReport
from src.settings import RuntimeSettings
from src.web.serializer import build_dashboard_payload

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _build_demo_scenario() -> tuple[LeagueConfig, list[ManagerSeed], LeagueSnapshotBundle]:
    """Import demo scenario lazily to avoid circular imports with CLI."""
    from src.cli import _build_demo_scenario as cli_demo

    return cli_demo()


def _infer_seeds_from_bundle(
    bundle: LeagueSnapshotBundle,
    config: LeagueConfig,
    self_manager_id: str,
) -> list[ManagerSeed]:
    mgr_ids: set[str] = set(bundle.manager_rosters.keys()) | {self_manager_id}
    for tx in bundle.transfers:
        if tx.buyer_id:
            mgr_ids.add(tx.buyer_id)
        if tx.seller_id:
            mgr_ids.add(tx.seller_id)
    for rw in bundle.rewards:
        mgr_ids.add(rw.manager_id)
    return [
        ManagerSeed(
            manager_id=mid,
            name=mid,
            initial_cash=config.starting_budget,
            is_self=(mid == self_manager_id),
        )
        for mid in sorted(mgr_ids)
    ]


class BotController:
    """Thread-safe controller orchestrating pipeline runs, alerting, and scheduling."""

    def __init__(
        self,
        *,
        db_path: str | Path = "data/kickbase.db",
        settings_path: str | Path = "data/settings.json",
        settings: RuntimeSettings | None = None,
    ) -> None:
        self.db_path = str(db_path)
        self.settings_path = Path(settings_path)
        self.settings = (
            settings
            if settings is not None
            else RuntimeSettings.load(self.settings_path)
        )

        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._scheduler_thread: threading.Thread | None = None

        self._last_payload: dict[str, Any] | None = None
        self._last_run_at: datetime | None = None
        self._next_run_at: datetime | None = None
        self._last_error: str | None = None
        self._run_count: int = 0

    def _build_notifier(self, *, send_alerts: bool) -> Notifier:
        if not send_alerts:
            return ConsoleNotifier(sink=lambda _: None)
        s = self.settings
        if s.telegram_enabled and s.telegram_bot_token and s.telegram_chat_id:
            return TelegramNotifier(
                bot_token=s.telegram_bot_token,
                chat_id=s.telegram_chat_id,
                dry_run=s.telegram_dry_run,
            )
        return ConsoleNotifier(sink=lambda _: None)

    def run_once(self, *, send_alerts: bool = True) -> dict[str, Any]:
        """Execute one full analysis cycle and refresh cached dashboard payload."""
        with self._lock:
            now = datetime.now(tz=UTC)
            try:
                config, seeds, bundle, self_id = self._fetch_current_data()
                conn = init_db(self.db_path)
                try:
                    pipeline = DecisionBotPipeline(config, conn)
                    notifier = self._build_notifier(send_alerts=send_alerts)
                    report: PipelineReport = pipeline.run_bundle(
                        bundle=bundle,
                        managers=seeds,
                        self_manager_id=self_id,
                        notifier=notifier,
                    )
                    alert_history = load_recent_alerts(conn, config.league_id, limit=100)
                finally:
                    conn.close()

                self._last_run_at = now
                self._next_run_at = now + timedelta(minutes=self.settings.poll_interval_minutes)
                self._last_error = None
                self._run_count += 1

                self._last_payload = build_dashboard_payload(
                    report=report,
                    bundle=bundle,
                    config=config,
                    alert_history=alert_history,
                    mode=self.settings.mode,
                    poll_interval_minutes=self.settings.poll_interval_minutes,
                    last_run_at=self._last_run_at,
                    next_run_at=self._next_run_at,
                    run_count=self._run_count,
                    last_error=None,
                    telegram_enabled=self.settings.telegram_enabled,
                    telegram_dry_run=self.settings.telegram_dry_run,
                    is_live_server=True,
                )
                return self._last_payload
            except Exception as exc:
                self._last_error = f"{type(exc).__name__}: {exc}"
                self._next_run_at = now + timedelta(minutes=self.settings.poll_interval_minutes)
                if self._last_payload is not None:
                    self._last_payload["meta"]["last_error"] = self._last_error
                    self._last_payload["meta"]["next_run_at"] = self._next_run_at.isoformat()
                    return self._last_payload
                # Fallback to demo payload with error banner so the UI remains usable
                demo_cfg, demo_seeds, demo_bundle = _build_demo_scenario()
                conn = init_db(":memory:")
                try:
                    demo_report = DecisionBotPipeline(demo_cfg, conn).run_bundle(
                        bundle=demo_bundle,
                        managers=demo_seeds,
                        self_manager_id="mgr_me",
                        notifier=ConsoleNotifier(sink=lambda _: None),
                    )
                finally:
                    conn.close()
                self._last_payload = build_dashboard_payload(
                    report=demo_report,
                    bundle=demo_bundle,
                    config=demo_cfg,
                    alert_history=[],
                    mode=self.settings.mode,
                    poll_interval_minutes=self.settings.poll_interval_minutes,
                    last_run_at=self._last_run_at,
                    next_run_at=self._next_run_at,
                    run_count=self._run_count,
                    last_error=self._last_error,
                    telegram_enabled=self.settings.telegram_enabled,
                    telegram_dry_run=self.settings.telegram_dry_run,
                    is_live_server=True,
                )
                return self._last_payload

    def _fetch_current_data(
        self,
    ) -> tuple[LeagueConfig, list[ManagerSeed], LeagueSnapshotBundle, str]:
        s = self.settings
        if s.mode == "demo":
            cfg, seeds, bundle = _build_demo_scenario()
            return cfg, seeds, bundle, "mgr_me"

        if s.mode == "kickbase_v4":
            if not s.kickbase_email or not s.kickbase_password:
                raise ValueError(
                    "Kickbase E-Mail und Passwort fehlen. Bitte in den Einstellungen hinterlegen."
                )
            provider = KickbaseV4Provider(
                email=s.kickbase_email,
                password=s.kickbase_password,
                base_url=s.kickbase_base_url,
            )
            session = provider.login()
            league_id = s.kickbase_league_id.strip()
            league_name = s.kickbase_league_name.strip() or "Kickbase Liga"
            if not league_id:
                if not session.leagues:
                    raise ValueError("Keine Kickbase-Liga im Account gefunden.")
                league_id = session.leagues[0].league_id
                league_name = session.leagues[0].name
            else:
                for lg in session.leagues:
                    if lg.league_id == league_id:
                        league_name = lg.name
                        break

            config = LeagueConfig(
                league_id=league_id,
                league_name=league_name,
                starting_budget=s.starting_budget,
                points_reward_per_point=s.points_reward_per_point,
                max_debt_ratio=s.max_debt_ratio,
            )
            bundle, seeds, self_id = provider.fetch_snapshot_with_context(
                league_id,
                default_starting_budget=s.starting_budget,
            )
            return config, seeds, bundle, self_id

        if s.mode == "json_snapshot":
            if not s.snapshot_path:
                raise ValueError("snapshot_path fehlt für Modus json_snapshot.")
            config = s.to_league_config()
            bundle = JsonSnapshotProvider(s.snapshot_path).fetch_snapshot(config.league_id)
            self_id = s.self_manager_id or next(iter(bundle.manager_rosters.keys()), "mgr_me")
            seeds = _infer_seeds_from_bundle(bundle, config, self_id)
            return config, seeds, bundle, self_id

        if s.mode == "http_snapshot":
            if not s.http_snapshot_base_url or not s.http_snapshot_token:
                raise ValueError("HTTP Snapshot URL und Token fehlen.")
            config = s.to_league_config()
            bundle = ReadOnlyHttpSnapshotProvider(
                base_url=s.http_snapshot_base_url,
                bearer_token=s.http_snapshot_token,
            ).fetch_snapshot(config.league_id)
            self_id = s.self_manager_id or next(iter(bundle.manager_rosters.keys()), "mgr_me")
            seeds = _infer_seeds_from_bundle(bundle, config, self_id)
            return config, seeds, bundle, self_id

        raise ValueError(f"Unbekannter Modus: {s.mode}")

    def get_state(self) -> dict[str, Any]:
        """Return the cached dashboard state (executing an initial run if empty)."""
        with self._lock:
            if self._last_payload is None:
                return self.run_once(send_alerts=False)
            return self._last_payload

    def get_public_settings(self) -> dict[str, Any]:
        with self._lock:
            return self.settings.to_public_dict()

    def update_settings(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self.settings.apply_update(payload)
            if self.settings_path:
                self.settings.save(self.settings_path)
            self._wake_event.set()
            return self.settings.to_public_dict()

    def send_test_telegram(self) -> dict[str, Any]:
        with self._lock:
            s = self.settings
            if not s.telegram_bot_token or not s.telegram_chat_id:
                raise ValueError("Bitte zuerst Telegram Bot-Token und Chat-ID speichern.")
            notifier = TelegramNotifier(
                bot_token=s.telegram_bot_token,
                chat_id=s.telegram_chat_id,
                dry_run=s.telegram_dry_run,
            )
            now = datetime.now(tz=UTC)
            test_alert = AlertMessage(
                alert_id=f"test_{int(now.timestamp())}",
                league_id=s.kickbase_league_id or "buli-demo",
                kind=AlertKind.VALUE_TARGET,
                severity=AlertSeverity.INFO,
                title="Kickbase Bot — Verbindungstest erfolgreich",
                body=(
                    f"Dein Kickbase Decision Bot läuft und prüft alle "
                    f"{s.poll_interval_minutes} Minuten auf neue Markt-Chancen."
                ),
                dedup_key=f"test:{int(now.timestamp())}",
                created_at=now,
            )
            count = notifier.send([test_alert])
            return {
                "ok": True,
                "sent": count,
                "dry_run": s.telegram_dry_run,
                "message": (
                    "Dry-Run erfolgreich (keine echte Nachricht gesendet)."
                    if s.telegram_dry_run
                    else "Test-Nachricht erfolgreich an Telegram gesendet!"
                ),
            }

    def test_kickbase_login(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            email = str(payload.get("kickbase_email") or self.settings.kickbase_email).strip()
            password = str(payload.get("kickbase_password") or self.settings.kickbase_password)
            base_url = str(
                payload.get("kickbase_base_url") or self.settings.kickbase_base_url
            ).strip()
        if not email or not password:
            raise ValueError("Bitte Kickbase E-Mail und Passwort angeben.")
        provider = KickbaseV4Provider(email=email, password=password, base_url=base_url)
        session = provider.login(force=True)
        return {
            "ok": True,
            "user_id": session.user_id,
            "user_name": session.user_name,
            "expires_at": session.expires_at.isoformat(),
            "leagues": [
                {
                    "league_id": lg.league_id,
                    "name": lg.name,
                    "budget": lg.budget,
                    "team_value": lg.team_value,
                }
                for lg in session.leagues
            ],
        }

    def start_scheduler(self) -> None:
        """Start the background 15-minute polling thread."""
        if self._scheduler_thread is not None and self._scheduler_thread.is_alive():
            return
        self._stop_event.clear()
        self._scheduler_thread = threading.Thread(
            target=self._scheduler_loop,
            name="kickbase-bot-scheduler",
            daemon=True,
        )
        self._scheduler_thread.start()

    def stop_scheduler(self) -> None:
        """Stop the background polling thread cleanly."""
        self._stop_event.set()
        self._wake_event.set()
        if self._scheduler_thread is not None:
            self._scheduler_thread.join(timeout=3.0)

    def _scheduler_loop(self) -> None:
        # Run immediately on startup (sending alerts if configured)
        self.run_once(send_alerts=True)
        while not self._stop_event.is_set():
            interval_sec = max(60, self.settings.poll_interval_minutes * 60)
            self._wake_event.clear()
            woken = self._wake_event.wait(timeout=interval_sec)
            if self._stop_event.is_set():
                break
            if woken:
                # Settings changed — update next_run_at and continue loop
                with self._lock:
                    if self._last_run_at is not None and self._last_payload is not None:
                        self._next_run_at = self._last_run_at + timedelta(
                            minutes=self.settings.poll_interval_minutes
                        )
                        self._last_payload["meta"]["poll_interval_minutes"] = (
                            self.settings.poll_interval_minutes
                        )
                        self._last_payload["meta"]["next_run_at"] = self._next_run_at.isoformat()
                continue
            self.run_once(send_alerts=True)


def create_web_server(
    controller: BotController,
    *,
    host: str = "0.0.0.0",
    port: int = 8080,
    static_root: Path = PROJECT_ROOT,
) -> ThreadingHTTPServer:
    """Create a configured ``ThreadingHTTPServer`` serving UI assets and REST API."""

    class DashboardRequestHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            # Keep server stdout concise
            ts = datetime.now(tz=UTC).strftime("%Y-%m-%d %H:%M:%S")
            print(f"[{ts}] {self.address_string()} {format % args}", flush=True)

        def _check_auth(self) -> bool:
            expected_pw = controller.settings.dashboard_password
            if not expected_pw:
                return True
            auth_header = self.headers.get("Authorization", "")
            if auth_header.startswith("Basic "):
                try:
                    decoded = base64.b64decode(auth_header[6:]).decode("utf-8")
                    _, _, provided_pw = decoded.partition(":")
                    if secrets.compare_digest(provided_pw, expected_pw):
                        return True
                except Exception:
                    pass
            self.send_response(HTTPStatus.UNAUTHORIZED)
            self.send_header("WWW-Authenticate", 'Basic realm="Kickbase Decision Bot"')
            self.send_header("Content-Type", "application/json; charset=utf-8")
            body = json.dumps({"error": "Authentication required"}).encode("utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return False

        def _send_json(self, payload: dict[str, Any], status: int = HTTPStatus.OK) -> None:
            encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def _read_json_body(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0") or "0")
            if length <= 0:
                return {}
            raw = self.rfile.read(min(length, 1_000_000)).decode("utf-8")
            if not raw.strip():
                return {}
            parsed = json.loads(raw)
            if not isinstance(parsed, dict):
                raise ValueError("JSON body must be an object")
            return parsed

        def _serve_file(self, file_path: Path) -> None:
            resolved = file_path.resolve()
            root_resolved = static_root.resolve()
            if not str(resolved).startswith(str(root_resolved)) or not resolved.is_file():
                self._send_json({"error": "Not found"}, status=HTTPStatus.NOT_FOUND)
                return
            mime, _ = mimetypes.guess_type(str(resolved))
            content_type = mime or "application/octet-stream"
            if content_type.startswith("text/") or content_type in {
                "application/javascript",
                "application/json",
            }:
                content_type = f"{content_type}; charset=utf-8"
            data = resolved.read_bytes()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", content_type)
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path

            if path == "/api/health":
                self._send_json(
                    {
                        "status": "ok",
                        "mode": controller.settings.mode,
                        "poll_interval_minutes": controller.settings.poll_interval_minutes,
                    }
                )
                return

            if not self._check_auth():
                return

            if path == "/" or path == "/index.html":
                self._serve_file(static_root / "index.html")
                return

            if path.startswith("/web/"):
                rel = path.lstrip("/")
                self._serve_file(static_root / rel)
                return

            if path == "/api/state":
                self._send_json(controller.get_state())
                return

            if path == "/api/settings":
                self._send_json(controller.get_public_settings())
                return

            self._send_json({"error": "Not found"}, status=HTTPStatus.NOT_FOUND)

        def do_POST(self) -> None:  # noqa: N802
            if not self._check_auth():
                return
            parsed = urlparse(self.path)
            path = parsed.path
            try:
                body = self._read_json_body()
                if path == "/api/run":
                    send_alerts = bool(body.get("send_alerts", True))
                    state = controller.run_once(send_alerts=send_alerts)
                    self._send_json(state)
                    return

                if path == "/api/settings":
                    updated = controller.update_settings(body)
                    run_after = bool(body.get("run_immediately", False))
                    result: dict[str, Any] = {"ok": True, "settings": updated}
                    if run_after:
                        result["state"] = controller.run_once(send_alerts=False)
                    self._send_json(result)
                    return

                if path == "/api/telegram/test":
                    result = controller.send_test_telegram()
                    self._send_json(result)
                    return

                if path == "/api/kickbase/test":
                    result = controller.test_kickbase_login(body)
                    self._send_json(result)
                    return

                self._send_json({"error": "Not found"}, status=HTTPStatus.NOT_FOUND)
            except (ValueError, json.JSONDecodeError) as exc:
                self._send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
            except Exception as exc:
                traceback.print_exc()
                self._send_json({"error": str(exc)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)

    return ThreadingHTTPServer((host, port), DashboardRequestHandler)
