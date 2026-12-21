"""Unit tests for Milestone 2: Ingestion, Market Snapshots, Player Scoring, and DB persistence."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from src.config import LeagueConfig
from src.db.database import (
    init_db,
    insert_market_snapshot,
    load_latest_market_snapshots,
    load_player_scores,
    load_players,
    save_player_score,
    upsert_league,
    upsert_player,
)
from src.ingest.models import MarketListing, PlayerInfo, PlayerStatus, Recommendation
from src.ingest.provider import JsonSnapshotProvider, ReadOnlyHttpSnapshotProvider
from src.ingest.scoring import PlayerScorer
from src.ledger.models import Position


def test_player_scorer_distinguishes_strong_buy_vs_injured_avoid() -> None:
    scorer = PlayerScorer()
    now = datetime(2026, 8, 28, 12, 0, tzinfo=UTC)

    star = PlayerInfo(
        player_id="p_olise",
        first_name="Michael",
        last_name="Olise",
        team_name="FCB",
        position=Position.MID,
        market_value=20_000_000,
        market_value_trend=300_000,
        status=PlayerStatus.FIT,
        avg_points=145.0,
        last_5_points=(160.0, 150.0, 170.0, 140.0, 155.0),
        starter_probability=0.96,
        fixture_difficulty=2.0,
        updated_at=now,
    )
    injured = PlayerInfo(
        player_id="p_inj",
        first_name="Injured",
        last_name="Player",
        team_name="FCB",
        position=Position.FWD,
        market_value=18_000_000,
        market_value_trend=-200_000,
        status=PlayerStatus.INJURED,
        avg_points=120.0,
        last_5_points=(100.0, 0.0, 0.0),
        starter_probability=0.1,
        fixture_difficulty=3.0,
        updated_at=now,
    )

    star_score = scorer.score_player(star)
    inj_score = scorer.score_player(injured)

    assert star_score.recommendation is Recommendation.STRONG_BUY
    assert star_score.expected_points > 140.0
    assert star_score.fair_value_eur > star.market_value
    assert star_score.momentum_score > 0.0

    assert inj_score.recommendation is Recommendation.AVOID
    assert inj_score.expected_points == 0.0
    assert inj_score.fair_value_eur < injured.market_value


def test_json_snapshot_provider_and_readonly_http_provider(tmp_path: Path) -> None:
    payload: dict[str, Any] = {
        "league_id": "liga-1",
        "captured_at": "2026-08-28T15:00:00+00:00",
        "players": [
            {
                "player_id": "p1",
                "first_name": "Florian",
                "last_name": "Wirtz",
                "team_name": "B04",
                "position": "MID",
                "market_value": 38000000,
                "market_value_trend": 200000,
                "status": "FIT",
                "avg_points": 155.0,
                "last_5_points": [160, 170, 150],
                "starter_probability": 0.98,
                "fixture_difficulty": 2.0,
            }
        ],
        "market_listings": [
            {
                "player_id": "p1",
                "market_value": 38000000,
                "asking_price": 38000000,
                "expires_at": "2026-08-28T20:00:00+00:00",
            }
        ],
        "transfers": [],
        "rewards": [],
        "manager_rosters": {"m1": ["p1"]},
    }

    snap_file = tmp_path / "snapshot.json"
    snap_file.write_text(json.dumps(payload), encoding="utf-8")

    json_provider = JsonSnapshotProvider(snap_file)
    bundle = json_provider.fetch_snapshot("liga-1")
    assert len(bundle.players) == 1
    assert bundle.players[0].full_name == "Florian Wirtz"
    assert len(bundle.market_listings) == 1
    assert bundle.market_listings[0].hours_to_expiry() == pytest.approx(5.0)

    with pytest.raises(ValueError):
        json_provider.fetch_snapshot("wrong-league")

    # Verify read-only HTTP provider uses GET and Authorization header
    seen_calls: list[tuple[str, dict[str, str]]] = []

    def fake_get(url: str, headers: dict[str, str], timeout: float) -> dict[str, Any]:
        seen_calls.append((url, headers))
        return payload

    http_provider = ReadOnlyHttpSnapshotProvider(
        "https://api.example.local",
        "secret-token",
        http_get=fake_get,
    )
    remote_bundle = http_provider.fetch_snapshot("liga-1")
    assert remote_bundle.league_id == "liga-1"
    assert seen_calls[0][0] == "https://api.example.local/leagues/liga-1/snapshot"
    assert seen_calls[0][1]["Authorization"] == "Bearer secret-token"


def test_db_persistence_for_players_snapshots_and_scores() -> None:
    conn = init_db(":memory:")
    cfg = LeagueConfig(league_id="liga-db")
    upsert_league(conn, cfg)

    t1 = datetime(2026, 8, 28, 10, 0, tzinfo=UTC)
    t2 = t1 + timedelta(hours=2)

    player = PlayerInfo(
        player_id="p_kane",
        first_name="Harry",
        last_name="Kane",
        team_name="FCB",
        position=Position.FWD,
        market_value=42_000_000,
        market_value_trend=150_000,
        avg_points=165.0,
        last_5_points=(180.0, 150.0, 175.0),
        updated_at=t2,
    )
    upsert_player(conn, player)

    score = PlayerScorer().score_player(player, scored_at=t2)
    save_player_score(conn, score)

    insert_market_snapshot(
        conn,
        MarketListing("liga-db", "p_kane", 42_000_000, 42_000_000, captured_at=t1),
    )
    insert_market_snapshot(
        conn,
        MarketListing("liga-db", "p_kane", 42_150_000, 42_150_000, captured_at=t2),
    )

    loaded_players = load_players(conn)
    assert loaded_players["p_kane"].full_name == "Harry Kane"
    assert loaded_players["p_kane"].last_5_points == (180.0, 150.0, 175.0)

    loaded_scores = load_player_scores(conn)
    assert loaded_scores["p_kane"].recommendation is score.recommendation
    assert loaded_scores["p_kane"].fair_value_eur == score.fair_value_eur

    latest_listings = load_latest_market_snapshots(conn, "liga-db")
    assert len(latest_listings) == 1
    assert latest_listings[0].market_value == 42_150_000
    conn.close()
