"""Command-line interface for running the Kickbase Decision & Opponent-Modeling Bot."""

from __future__ import annotations

import argparse
import json
import signal
import sys
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

from src.alerts.notifier import ConsoleNotifier, format_digest_markdown
from src.config import LeagueConfig
from src.db.database import init_db, load_recent_alerts
from src.ingest.models import MarketListing, PlayerInfo, PlayerStatus
from src.ingest.provider import JsonSnapshotProvider, LeagueSnapshotBundle
from src.ledger.models import MatchdayReward, Position, TransferEvent, TransferType
from src.pipeline import DecisionBotPipeline, ManagerSeed, PipelineReport
from src.settings import RuntimeSettings
from src.web.serializer import build_dashboard_payload
from src.web.server import BotController, create_web_server


def _build_demo_scenario() -> tuple[LeagueConfig, list[ManagerSeed], LeagueSnapshotBundle]:
    """Construct a deterministic Bundesliga demo scenario covering all milestones."""
    now = datetime(2026, 8, 28, 16, 0, tzinfo=UTC)
    config = LeagueConfig(
        league_id="buli-demo",
        league_name="Bundesliga Demo Liga",
        starting_budget=50_000_000,
        points_reward_per_point=1_000,
        matchday_rank_bonuses={1: 1_000_000, 2: 500_000},
    )

    managers = [
        ManagerSeed("mgr_me", "Mein Team", 22_000_000, 110_000_000, is_self=True),
        ManagerSeed("mgr_alice", "Alice (Overpayer)", 18_000_000, 120_000_000),
        ManagerSeed("mgr_bob", "Bob (Sparsam)", 12_000_000, 105_000_000),
    ]

    # 12-player own squad + 3 market targets
    players = [
        PlayerInfo("gk_1", "Gregor", "Kobel", "BVB", Position.GK, 14_000_000, 50_000, PlayerStatus.FIT, 95.0, (110, 88, 102, 90, 95), 0.98, 2.5, now),
        PlayerInfo("def_1", "Jonathan", "Tah", "FCB", Position.DEF, 18_000_000, 120_000, PlayerStatus.FIT, 112.0, (120, 115, 108, 130, 110), 0.98, 2.0, now),
        PlayerInfo("def_2", "Nico", "Schlotterbeck", "BVB", Position.DEF, 16_000_000, 80_000, PlayerStatus.FIT, 104.0, (98, 112, 105, 100, 115), 0.95, 2.5, now),
        PlayerInfo("def_3", "David", "Raum", "RBL", Position.DEF, 13_000_000, 40_000, PlayerStatus.FIT, 92.0, (95, 84, 102, 88, 96), 0.92, 3.0, now),
        PlayerInfo("def_4", "Robin", "Koch", "SGE", Position.DEF, 9_000_000, -20_000, PlayerStatus.FIT, 68.0, (60, 72, 65, 70, 62), 0.90, 3.5, now),
        PlayerInfo("mid_1", "Florian", "Wirtz", "B04", Position.MID, 38_000_000, 250_000, PlayerStatus.FIT, 158.0, (175, 162, 145, 180, 155), 0.98, 2.0, now),
        PlayerInfo("mid_2", "Angelo", "Stiller", "VFB", Position.MID, 17_000_000, 150_000, PlayerStatus.FIT, 118.0, (124, 115, 130, 110, 122), 0.96, 2.5, now),
        PlayerInfo("mid_3", "Robert", "Andrich", "B04", Position.MID, 11_000_000, -50_000, PlayerStatus.FIT, 76.0, (70, 82, 65, 78, 72), 0.80, 3.0, now),
        PlayerInfo("mid_4", "Julian", "Weigl", "BMG", Position.MID, 8_000_000, -30_000, PlayerStatus.FIT, 64.0, (55, 68, 62, 70, 58), 0.85, 3.5, now),
        PlayerInfo("fwd_1", "Serhou", "Guirassy", "BVB", Position.FWD, 26_000_000, 180_000, PlayerStatus.FIT, 132.0, (145, 120, 150, 115, 140), 0.96, 2.5, now),
        PlayerInfo("fwd_2", "Omar", "Marmoush", "SGE", Position.FWD, 22_000_000, 200_000, PlayerStatus.FIT, 128.0, (135, 140, 118, 130, 142), 0.95, 2.5, now),
        PlayerInfo("fwd_3", "Tim", "Kleindienst", "BMG", Position.FWD, 10_000_000, 20_000, PlayerStatus.FIT, 74.0, (68, 80, 72, 70, 76), 0.88, 3.5, now),
        # Market targets
        PlayerInfo("mkt_olise", "Michael", "Olise", "FCB", Position.MID, 22_000_000, 350_000, PlayerStatus.FIT, 148.0, (165, 152, 170, 140, 160), 0.96, 2.0, now),
        PlayerInfo("mkt_ekitike", "Hugo", "Ekitike", "SGE", Position.FWD, 16_000_000, 220_000, PlayerStatus.FIT, 118.0, (130, 122, 115, 128, 125), 0.93, 2.5, now),
        PlayerInfo("mkt_injured", "Leroy", "Sane", "FCB", Position.MID, 19_000_000, -180_000, PlayerStatus.INJURED, 105.0, (90, 0, 0, 0, 0), 0.20, 2.0, now),
    ]

    listings = [
        MarketListing(
            league_id=config.league_id,
            player_id="mkt_olise",
            market_value=22_000_000,
            asking_price=22_000_000,
            captured_at=now,
            expires_at=now + timedelta(hours=3.0),
        ),
        MarketListing(
            league_id=config.league_id,
            player_id="mkt_ekitike",
            market_value=16_000_000,
            asking_price=16_000_000,
            captured_at=now,
            expires_at=now + timedelta(hours=18.0),
        ),
        MarketListing(
            league_id=config.league_id,
            player_id="mkt_injured",
            market_value=19_000_000,
            asking_price=19_000_000,
            captured_at=now,
            expires_at=now + timedelta(hours=12.0),
        ),
    ]

    transfers = [
        TransferEvent("t1", config.league_id, "p_a1", Position.MID, TransferType.BUY_FROM_MARKET, 10_000_000, now - timedelta(days=5), price=11_500_000, buyer_id="mgr_alice", hours_to_deadline=6.0),
        TransferEvent("t2", config.league_id, "p_a2", Position.FWD, TransferType.BUY_FROM_MARKET, 10_000_000, now - timedelta(days=4), price=11_000_000, buyer_id="mgr_alice", hours_to_deadline=40.0),
        TransferEvent("t3", config.league_id, "p_b1", Position.DEF, TransferType.BUY_FROM_MARKET, 8_000_000, now - timedelta(days=4), price=8_160_000, buyer_id="mgr_bob", hours_to_deadline=50.0),
        TransferEvent("t4", config.league_id, "p_b2", Position.MID, TransferType.SELL_TO_MARKET, 6_000_000, now - timedelta(days=3), price=None, seller_id="mgr_bob"),
    ]

    rewards = [
        MatchdayReward("r1", config.league_id, "mgr_me", 1, 1180, now - timedelta(days=2), rank=1),
        MatchdayReward("r2", config.league_id, "mgr_alice", 1, 950, now - timedelta(days=2), rank=2),
        MatchdayReward("r3", config.league_id, "mgr_bob", 1, 820, now - timedelta(days=2), rank=3),
    ]

    rosters = {
        "mgr_me": ["gk_1", "def_1", "def_2", "def_3", "def_4", "mid_1", "mid_2", "mid_3", "mid_4", "fwd_1", "fwd_2", "fwd_3"],
        "mgr_alice": ["gk_1", "def_1", "def_2", "mid_1", "mid_2", "fwd_1"],
        "mgr_bob": ["gk_1", "def_1", "def_2", "def_3", "mid_1", "mid_2", "mid_3", "fwd_1", "fwd_2"],
    }

    bundle = LeagueSnapshotBundle(
        league_id=config.league_id,
        captured_at=now,
        players=players,
        market_listings=listings,
        transfers=transfers,
        rewards=rewards,
        manager_rosters=rosters,
    )
    return config, managers, bundle


def _print_report(report: PipelineReport, league_name: str) -> None:
    print(f"=== {league_name} ({report.league_id}) ===")
    print("\n--- Shadow Cash Ledger ---")
    for mgr_id, state in report.manager_states.items():
        print(
            f"{mgr_id:12s} | low={state.cash_low:>11,} | mid={state.cash_mid:>11,} "
            f"| high={state.cash_high:>11,} | spread={state.uncertainty_spread:>8,}"
        )

    print("\n--- Market Bid Forecasts ---")
    for forecast in report.bid_forecasts.values():
        flag = "BID" if forecast.should_bid else "SKIP"
        print(
            f"[{flag:4s}] {forecast.player_name:18s} ({forecast.position.value}) "
            f"| MV={forecast.market_value:>10,} | safe={forecast.recommended_bid_safe:>10,} "
            f"| win={forecast.win_probability_at_safe:>4.0%} | {forecast.reasoning}"
        )

    if report.transfer_plan is not None:
        plan = report.transfer_plan
        print("\n--- Optimal Transfer Plan ---")
        print(
            f"Formation: {plan.formation} | xPts: {plan.baseline_points:.1f} -> "
            f"{plan.projected_points:.1f} ({plan.points_gain:+.1f}) | "
            f"Cash: {plan.starting_cash:,} -> {plan.projected_cash_after:,} EUR"
        )
        for buy in plan.buys:
            print(f"  + BUY  {buy.player_name} @ {buy.expected_price:,} EUR ({buy.expected_points:.1f} xPts)")
        for sell in plan.sells:
            print(f"  - SELL {sell.player_name} @ {sell.expected_price:,} EUR ({sell.expected_points:.1f} xPts)")

    print("\n--- Decision Digest ---")
    print(format_digest_markdown(report.alerts, league_name))


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint for the Kickbase Decision & Opponent-Modeling Bot."""
    parser = argparse.ArgumentParser(
        prog="kickbase-bot",
        description="Kickbase Decision-Support & Opponent-Modeling Bot (read-only, no auto-trades).",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    demo_parser = subparsers.add_parser("demo", help="Run full end-to-end demo scenario.")
    demo_parser.add_argument("--db", default=":memory:", help="SQLite DB path (default: :memory:)")

    analyze_parser = subparsers.add_parser("analyze", help="Analyze a local JSON league snapshot.")
    analyze_parser.add_argument("--config", required=True, help="Path to league config JSON")
    analyze_parser.add_argument("--snapshot", required=True, help="Path to league snapshot JSON")
    analyze_parser.add_argument("--self-id", required=True, help="Your manager_id in the league")
    analyze_parser.add_argument("--db", default=":memory:", help="SQLite DB path")

    serve_parser = subparsers.add_parser(
        "serve",
        help="Start the web dashboard UI, REST API, and 15-minute background alert scheduler.",
    )
    serve_parser.add_argument("--host", default="0.0.0.0", help="Bind address (default: 0.0.0.0)")
    serve_parser.add_argument("--port", type=int, default=8080, help="HTTP port (default: 8080)")
    serve_parser.add_argument("--db", default="data/kickbase.db", help="SQLite DB path")
    serve_parser.add_argument(
        "--settings",
        default="data/settings.json",
        help="Runtime settings JSON path (default: data/settings.json)",
    )
    serve_parser.add_argument(
        "--interval",
        type=int,
        default=None,
        help="Override polling interval in minutes (default: 15)",
    )

    run_once_parser = subparsers.add_parser(
        "run-once",
        help="Run a single configured analysis cycle (with optional Telegram alerts).",
    )
    run_once_parser.add_argument("--db", default="data/kickbase.db", help="SQLite DB path")
    run_once_parser.add_argument("--settings", default="data/settings.json", help="Settings JSON path")
    run_once_parser.add_argument(
        "--no-alerts",
        action="store_true",
        help="Skip sending external Telegram alerts during this run",
    )

    export_parser = subparsers.add_parser(
        "export-demo-json",
        help="Export the demo dashboard JSON snapshot for static preview.",
    )
    export_parser.add_argument("--out", default="web/demo-data.json", help="Output JSON path")

    args = parser.parse_args(argv)

    if args.command == "serve":
        settings = RuntimeSettings.load(args.settings)
        if args.interval is not None:
            settings.poll_interval_minutes = args.interval
            settings.validate()
        controller = BotController(
            db_path=args.db,
            settings_path=args.settings,
            settings=settings,
        )
        controller.start_scheduler()
        server = create_web_server(controller, host=args.host, port=args.port)

        def _shutdown_handler(_signum: int, _frame: object) -> None:
            controller.stop_scheduler()
            server.shutdown()

        signal.signal(signal.SIGTERM, _shutdown_handler)
        print(
            f"Kickbase Decision Bot Dashboard läuft auf http://{args.host}:{args.port} "
            f"(Modus: {settings.mode}, Intervall: {settings.poll_interval_minutes} Min)",
            flush=True,
        )
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            controller.stop_scheduler()
            server.server_close()
        return 0

    if args.command == "run-once":
        controller = BotController(db_path=args.db, settings_path=args.settings)
        payload = controller.run_once(send_alerts=not args.no_alerts)
        meta = payload.get("meta", {})
        if meta.get("last_error"):
            print(f"Fehler: {meta['last_error']}", file=sys.stderr)
            return 1
        print(
            f"OK | Liga: {payload['league']['league_name']} | "
            f"Kaufziele: {payload['kpis']['buy_targets_count']} | "
            f"Alerts: {payload['kpis']['alerts_count']} "
            f"(versendet: {meta.get('dispatched_last_run', 0)})"
        )
        return 0

    if args.command == "export-demo-json":
        config, managers, bundle = _build_demo_scenario()
        conn = init_db(":memory:")
        try:
            pipeline = DecisionBotPipeline(config, conn)
            report = pipeline.run_bundle(
                bundle=bundle,
                managers=managers,
                self_manager_id="mgr_me",
                notifier=ConsoleNotifier(sink=lambda _: None),
            )
            alerts = load_recent_alerts(conn, config.league_id, limit=100)
        finally:
            conn.close()
        payload = build_dashboard_payload(
            report=report,
            bundle=bundle,
            config=config,
            alert_history=alerts,
            mode="demo",
            poll_interval_minutes=15,
            last_run_at=bundle.captured_at,
            next_run_at=bundle.captured_at + timedelta(minutes=15),
            run_count=1,
            last_error=None,
            telegram_enabled=False,
            telegram_dry_run=False,
            is_live_server=False,
        )
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"Demo dashboard JSON written to {out_path}")
        return 0

    if args.command == "demo":
        config, managers, bundle = _build_demo_scenario()
        conn = init_db(args.db)
        try:
            pipeline = DecisionBotPipeline(config, conn)
            report = pipeline.run_bundle(
                bundle=bundle,
                managers=managers,
                self_manager_id="mgr_me",
                notifier=ConsoleNotifier(sink=lambda _: None),
            )
            _print_report(report, config.league_name)
        finally:
            conn.close()
        return 0

    if args.command == "analyze":
        config = LeagueConfig.from_json_file(args.config)
        provider = JsonSnapshotProvider(args.snapshot)
        bundle = provider.fetch_snapshot(config.league_id)

        # Infer manager seeds from rosters and transfer participants
        mgr_ids: set[str] = set(bundle.manager_rosters.keys()) | {args.self_id}
        for tx in bundle.transfers:
            if tx.buyer_id:
                mgr_ids.add(tx.buyer_id)
            if tx.seller_id:
                mgr_ids.add(tx.seller_id)
        for rw in bundle.rewards:
            mgr_ids.add(rw.manager_id)

        seeds = [
            ManagerSeed(
                manager_id=mid,
                name=mid,
                initial_cash=config.starting_budget,
                is_self=(mid == args.self_id),
            )
            for mid in sorted(mgr_ids)
        ]

        conn = init_db(args.db)
        try:
            pipeline = DecisionBotPipeline(config, conn)
            report = pipeline.run_bundle(
                bundle=bundle,
                managers=seeds,
                self_manager_id=args.self_id,
                notifier=ConsoleNotifier(sink=lambda _: None),
            )
            _print_report(report, config.league_name)
        finally:
            conn.close()
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
