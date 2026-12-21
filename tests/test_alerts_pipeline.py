"""Unit tests for Milestones 4 & 5: AlertDetector, TelegramNotifier, Pipeline, and CLI."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from src.alerts.detector import AlertDetector
from src.alerts.models import AlertKind, AlertSeverity
from src.alerts.notifier import TelegramNotifier, format_digest_markdown
from src.cli import _build_demo_scenario, main as cli_main
from src.db.database import init_db, load_alert_dedup_keys
from src.ingest.provider import LeagueSnapshotBundle
from src.ledger.models import Position, TransferEvent, TransferType
from src.pipeline import DecisionBotPipeline


def test_full_pipeline_runs_end_to_end_and_deduplicates_alerts() -> None:
    config, managers, bundle = _build_demo_scenario()
    conn = init_db(":memory:")

    sent_payloads: list[tuple[str, dict[str, Any]]] = []

    def fake_post(url: str, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
        sent_payloads.append((url, payload))
        return {"ok": True, "result": {"message_id": len(sent_payloads)}}

    notifier = TelegramNotifier(
        bot_token="12345:test-token",
        chat_id="999999",
        http_post=fake_post,
    )
    pipeline = DecisionBotPipeline(config, conn)

    # First run: detects opportunities, upgrade plan, and dispatches alerts
    report_1 = pipeline.run_bundle(
        bundle=bundle,
        managers=managers,
        self_manager_id="mgr_me",
        notifier=notifier,
    )
    assert len(report_1.manager_states) == 3
    assert len(report_1.bidder_profiles) == 3
    assert len(report_1.bid_forecasts) == 3
    assert report_1.bid_forecasts["mkt_injured"].should_bid is False
    assert report_1.bid_forecasts["mkt_olise"].should_bid is True
    assert report_1.transfer_plan is not None
    assert report_1.transfer_plan.is_kickoff_compliant is True
    assert report_1.transfer_plan.points_gain > 0.0
    assert len(report_1.alerts) >= 2
    assert report_1.dispatched_count == len(report_1.alerts)
    assert len(sent_payloads) == len(report_1.alerts)

    # Urgent deadline alert triggered for Olise (expires in 3h <= 4h)
    kinds = {a.kind for a in report_1.alerts}
    assert AlertKind.DEADLINE_OPPORTUNITY in kinds
    assert any(a.severity is AlertSeverity.URGENT for a in report_1.alerts)

    # Alert dedup keys persisted in SQLite
    dedup_keys = load_alert_dedup_keys(conn, config.league_id)
    assert len(dedup_keys) == len(report_1.alerts)

    # Second run on same snapshot: 0 duplicate alerts emitted!
    report_2 = pipeline.run_bundle(
        bundle=bundle,
        managers=managers,
        self_manager_id="mgr_me",
        notifier=notifier,
    )
    assert report_2.alerts == []
    assert report_2.dispatched_count == 0
    conn.close()


def test_negative_cash_warning_and_digest_formatting() -> None:
    config, managers, bundle = _build_demo_scenario()
    # Add a mid-week purchase AFTER Matchday 1 reward that pushes mgr_me into -10M debt
    midweek_overspend = TransferEvent(
        event_id="t_me_overspend",
        league_id=config.league_id,
        player_id="p_big_midweek",
        player_position=Position.FWD,
        transfer_type=TransferType.BUY_FROM_MARKET,
        market_value=30_000_000,
        price=34_180_000,
        buyer_id="mgr_me",
        occurred_at=bundle.captured_at - timedelta(hours=6),
    )
    debt_bundle = LeagueSnapshotBundle(
        league_id=bundle.league_id,
        captured_at=bundle.captured_at,
        players=bundle.players,
        market_listings=bundle.market_listings,
        transfers=[*bundle.transfers, midweek_overspend],
        rewards=bundle.rewards,
        manager_rosters=bundle.manager_rosters,
    )

    conn = init_db(":memory:")
    pipeline = DecisionBotPipeline(config, conn)
    report = pipeline.run_bundle(bundle=debt_bundle, managers=managers, self_manager_id="mgr_me")

    assert report.manager_states["mgr_me"].cash_mid == -10_000_000
    neg_alerts = [a for a in report.alerts if a.kind is AlertKind.NEGATIVE_CASH_WARNING]
    assert len(neg_alerts) == 1
    assert neg_alerts[0].severity is AlertSeverity.URGENT

    digest = format_digest_markdown(report.alerts, config.league_name)
    assert "Kickbase Decision Digest" in digest
    assert "Negativer Kontostand" in digest
    conn.close()


def test_telegram_notifier_dry_run_and_cli_demo() -> None:
    detector = AlertDetector()
    alerts = detector.detect_alerts(
        league_id="l1",
        self_manager_id="me",
        manager_states={},
        listings=[],
        players={},
        player_scores={},
        bid_forecasts={},
        transfer_plan=None,
        now=datetime(2026, 8, 28, 12, 0, tzinfo=UTC),
    )
    assert alerts == []

    tg = TelegramNotifier("tok", "chat", dry_run=True)
    assert tg.send(alerts) == 0

    # CLI demo exits cleanly with code 0
    assert cli_main(["demo"]) == 0
