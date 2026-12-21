"""Tests for Kickbase API v4 read-only provider, runtime settings, and web dashboard server."""

from __future__ import annotations

import base64
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from src.ingest.kickbase_v4 import KickbaseV4Provider
from src.ingest.models import PlayerStatus
from src.ledger.models import Position, TransferType
from src.settings import RuntimeSettings, load_dotenv_file
from src.web.server import BotController, create_web_server


class TestKickbaseV4Provider(unittest.TestCase):
    """Verify read-only Kickbase v4 authentication, parsing, and endpoint safety."""

    def test_login_and_fetch_snapshot_strictly_read_only(self) -> None:
        calls: list[tuple[str, str]] = []
        future_exp = (datetime.now(tz=UTC) + timedelta(hours=12)).isoformat()

        def fake_http(
            method: str,
            url: str,
            headers: dict[str, str],
            body: dict[str, Any] | None,
            timeout: float,
        ) -> dict[str, Any]:
            calls.append((method, url))
            if url.endswith("/v4/user/login"):
                self.assertEqual(method, "POST")
                assert body is not None
                self.assertEqual(body["em"], "mgr@example.com")
                return {
                    "tkn": "secret_jwt_token",
                    "tknex": future_exp,
                    "u": {"id": "u_me", "name": "Mein Team"},
                    "srvl": [
                        {
                            "id": "lg_42",
                            "name": "Freunde Liga",
                            "lm": {"b": 15_500_000, "tv": 95_000_000},
                        }
                    ],
                }

            self.assertEqual(method, "GET")
            self.assertEqual(headers.get("Authorization"), "Bearer secret_jwt_token")

            if url.endswith("/v4/leagues/lg_42/market"):
                return {
                    "it": [
                        {
                            "i": "p_kane",
                            "fn": "Harry",
                            "ln": "Kane",
                            "tid": "FCB",
                            "pos": 4,
                            "st": 0,
                            "mv": 52_000_000,
                            "mvt": 450_000,
                            "prc": 52_000_000,
                            "exs": 7200,
                            "ap": 165.0,
                        }
                    ]
                }
            if url.endswith("/v4/leagues/lg_42/squad"):
                return {
                    "it": [
                        {
                            "i": "p_gk",
                            "fn": "Manuel",
                            "ln": "Neuer",
                            "tid": "FCB",
                            "pos": 1,
                            "st": 0,
                            "mv": 15_000_000,
                            "mvt": 50_000,
                            "ap": 95.0,
                        }
                    ]
                }
            if url.endswith("/v4/leagues/lg_42/me/budget"):
                return {"b": 18_250_000, "bs": 95_000_000}
            if url.endswith("/v4/leagues/lg_42/ranking"):
                return {
                    "us": [
                        {"i": "u_me", "n": "Mein Team", "tv": 95_000_000},
                        {"i": "u_rival", "n": "Rival Max", "tv": 110_000_000},
                    ]
                }
            if url.endswith("/v4/leagues/lg_42/managers/u_rival/squad"):
                return {
                    "it": [
                        {
                            "i": "p_wirtz",
                            "fn": "Florian",
                            "ln": "Wirtz",
                            "tid": "B04",
                            "pos": 3,
                            "st": 1,
                            "mv": 40_000_000,
                            "ap": 150.0,
                        }
                    ]
                }
            if "/activitiesFeed?start=0" in url:
                return {
                    "af": [
                        {
                            "i": "ev_1",
                            "t": 15,
                            "dt": "2026-08-27T12:00:00Z",
                            "data": {
                                "pi": "p_wirtz",
                                "byr": "u_rival",
                                "byrn": "Rival Max",
                                "trp": 44_000_000,
                                "mv": 40_000_000,
                                "pos": 3,
                            },
                        }
                    ]
                }
            return {}

        provider = KickbaseV4Provider(
            email="mgr@example.com",
            password="pw",
            http_request=fake_http,
        )
        bundle, seeds, self_id = provider.fetch_snapshot_with_context("lg_42")

        self.assertEqual(self_id, "u_me")
        self.assertEqual(bundle.league_id, "lg_42")
        self.assertEqual(len(bundle.market_listings), 1)
        self.assertEqual(bundle.market_listings[0].player_id, "p_kane")

        players_by_id = {p.player_id: p for p in bundle.players}
        self.assertEqual(players_by_id["p_kane"].position, Position.FWD)
        self.assertEqual(players_by_id["p_gk"].position, Position.GK)
        self.assertEqual(players_by_id["p_wirtz"].status, PlayerStatus.INJURED)

        self.assertEqual(len(bundle.transfers), 1)
        self.assertEqual(bundle.transfers[0].transfer_type, TransferType.BUY_FROM_MARKET)
        self.assertEqual(bundle.transfers[0].price, 44_000_000)

        seeds_by_id = {s.manager_id: s for s in seeds}
        self.assertEqual(seeds_by_id["u_me"].initial_cash, 18_250_000)
        self.assertIn("u_rival", seeds_by_id)

        # Ensure strictly read-only: only login is POST, every other request is GET
        post_calls = [u for m, u in calls if m != "GET"]
        self.assertEqual(len(post_calls), 1)
        self.assertTrue(post_calls[0].endswith("/v4/user/login"))


class TestRuntimeSettings(unittest.TestCase):
    """Verify settings persistence, secret masking, and dotenv loading."""

    def test_save_mask_and_preserve_secrets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            env_file = tmp_dir / ".env"
            env_file.write_text(
                "POLL_INTERVAL_MINUTES=20\nTELEGRAM_DRY_RUN=true\n",
                encoding="utf-8",
            )
            loaded_env = load_dotenv_file(env_file)
            self.assertEqual(loaded_env["POLL_INTERVAL_MINUTES"], "20")

            settings_path = tmp_dir / "settings.json"
            s = RuntimeSettings(
                mode="kickbase_v4",
                poll_interval_minutes=15,
                kickbase_email="user@test.de",
                kickbase_password="super_secret_password",
                telegram_enabled=True,
                telegram_bot_token="123456:ABCDEF_SECRET",
                telegram_chat_id="999888",
            )
            s.save(settings_path)

            public = s.to_public_dict()
            self.assertTrue(public["has_kickbase_password"])
            self.assertNotIn("super_secret_password", json.dumps(public))
            self.assertNotIn("ABCDEF_SECRET", json.dumps(public))

            # Updating with blank secrets preserves existing values
            s.apply_update(
                {
                    "poll_interval_minutes": 10,
                    "kickbase_password": "",
                    "telegram_bot_token": "",
                }
            )
            self.assertEqual(s.poll_interval_minutes, 10)
            self.assertEqual(s.kickbase_password, "super_secret_password")
            self.assertEqual(s.telegram_bot_token, "123456:ABCDEF_SECRET")

            reloaded = RuntimeSettings.load(settings_path, dotenv_path=None)
            self.assertEqual(reloaded.kickbase_email, "user@test.de")
            self.assertEqual(reloaded.kickbase_password, "super_secret_password")


class TestWebDashboardServer(unittest.TestCase):
    """End-to-end HTTP checks against the built-in dashboard server and REST API."""

    def _request_json(
        self,
        url: str,
        *,
        method: str = "GET",
        payload: dict[str, Any] | None = None,
        password: str | None = None,
    ) -> tuple[int, dict[str, Any]]:
        headers: dict[str, str] = {"Accept": "application/json"}
        data = None
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if password is not None:
            token = base64.b64encode(f"admin:{password}".encode()).decode("ascii")
            headers["Authorization"] = f"Basic {token}"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))

    def test_api_endpoints_and_basic_auth(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            settings = RuntimeSettings(
                mode="demo",
                poll_interval_minutes=15,
                telegram_enabled=True,
                telegram_bot_token="12345:TESTTOKEN",
                telegram_chat_id="424242",
                telegram_dry_run=True,
                dashboard_password="s3cret-password",
            )
            controller = BotController(
                db_path=tmp_dir / "test.db",
                settings_path=tmp_dir / "settings.json",
                settings=settings,
            )
            server = create_web_server(controller, host="127.0.0.1", port=0)
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base = f"http://127.0.0.1:{port}"
            try:
                # 1. Health endpoint is accessible
                status, health = self._request_json(f"{base}/api/health")
                self.assertEqual(status, 200)
                self.assertEqual(health["status"], "ok")

                # 2. Protected endpoint rejects missing credentials with 401
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    self._request_json(f"{base}/api/state")
                self.assertEqual(ctx.exception.code, 401)

                # 3. Authenticated GET / serves index.html
                auth_token = base64.b64encode(b"admin:s3cret-password").decode("ascii")
                req_html = urllib.request.Request(
                    f"{base}/",
                    headers={"Authorization": f"Basic {auth_token}"},
                )
                with urllib.request.urlopen(req_html, timeout=5.0) as resp:
                    html = resp.read().decode("utf-8")
                    self.assertEqual(resp.status, 200)
                    self.assertIn("Kickbase Decision", html)

                # 4. Authenticated GET /api/state returns rich dashboard JSON
                status, state_data = self._request_json(
                    f"{base}/api/state",
                    password="s3cret-password",
                )
                self.assertEqual(status, 200)
                self.assertEqual(state_data["league"]["league_id"], "buli-demo")
                self.assertEqual(state_data["kpis"]["formation"], "3-4-3")
                self.assertGreaterEqual(len(state_data["market"]), 3)
                self.assertGreaterEqual(len(state_data["alerts"]), 1)

                # 5. POST /api/run executes a fresh cycle
                status, run_data = self._request_json(
                    f"{base}/api/run",
                    method="POST",
                    payload={"send_alerts": True},
                    password="s3cret-password",
                )
                self.assertEqual(status, 200)
                self.assertGreaterEqual(run_data["meta"]["run_count"], 2)

                # 6. POST /api/settings updates interval & persists safely
                status, upd = self._request_json(
                    f"{base}/api/settings",
                    method="POST",
                    payload={"poll_interval_minutes": 15, "kickbase_league_name": "Test Liga"},
                    password="s3cret-password",
                )
                self.assertEqual(status, 200)
                self.assertTrue(upd["ok"])
                self.assertEqual(upd["settings"]["kickbase_league_name"], "Test Liga")

                # 7. POST /api/telegram/test succeeds in dry_run mode
                status, tg_res = self._request_json(
                    f"{base}/api/telegram/test",
                    method="POST",
                    payload={},
                    password="s3cret-password",
                )
                self.assertEqual(status, 200)
                self.assertTrue(tg_res["ok"])
                self.assertTrue(tg_res["dry_run"])
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=2.0)


if __name__ == "__main__":
    unittest.main()
