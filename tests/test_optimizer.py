"""Unit tests for Milestone 3: OpponentBidEstimator and SquadOptimizer."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from src.config import LeagueConfig
from src.ingest.models import MarketListing, PlayerInfo, PlayerScore, PlayerStatus, Recommendation
from src.ingest.scoring import PlayerScorer
from src.ledger.models import BidderProfile, ManagerState, Position
from src.optimizer.bid_estimator import OpponentBidEstimator
from src.optimizer.squad_optimizer import SquadOptimizer


def _make_player(
    pid: str,
    pos: Position,
    mv: int,
    pts: float,
    status: PlayerStatus = PlayerStatus.FIT,
) -> PlayerInfo:
    return PlayerInfo(
        player_id=pid,
        first_name="Player",
        last_name=pid,
        team_name="FCB",
        position=pos,
        market_value=mv,
        status=status,
        avg_points=pts,
        last_5_points=(pts, pts, pts),
        starter_probability=0.95,
        fixture_difficulty=3.0,
    )


def test_opponent_bid_estimator_respects_rival_cash_profile_and_need() -> None:
    cfg = LeagueConfig(league_id="opt-1", max_debt_ratio=0.33)
    estimator = OpponentBidEstimator(cfg, bid_increment_eur=100_000)
    now = datetime(2026, 8, 28, 12, 0, tzinfo=UTC)

    player = _make_player("p_fwd", Position.FWD, 15_000_000, 130.0)
    score = PlayerScore(
        player_id="p_fwd",
        expected_points=130.0,
        value_score=26.0,
        momentum_score=5.0,
        risk_penalty=1.0,
        total_score=160.0,
        fair_value_eur=20_000_000,
        recommendation=Recommendation.STRONG_BUY,
    )
    listing = MarketListing(
        league_id="opt-1",
        player_id="p_fwd",
        market_value=15_000_000,
        asking_price=15_000_000,
        captured_at=now,
        expires_at=now + timedelta(hours=6.0),  # inside 24h panic window
    )

    states = {
        "mgr_me": ManagerState("mgr_me", "opt-1", "Me", 30_000_000, 30_000_000, 30_000_000, 100_000_000),
        "mgr_rich": ManagerState("mgr_rich", "opt-1", "Rich", 25_000_000, 25_000_000, 25_000_000, 100_000_000),
        "mgr_broke": ManagerState("mgr_broke", "opt-1", "Broke", -25_000_000, -25_000_000, -25_000_000, 100_000_000),
    }
    profiles = {
        "mgr_rich": BidderProfile(
            manager_id="mgr_rich",
            league_id="opt-1",
            sample_size=5,
            avg_overpay_pct=0.10,
            std_overpay_pct=0.05,
            max_bid_ratio=1.25,
            pos_bias={Position.FWD: 0.05},
            deadline_panic_factor=0.05,
        ),
        "mgr_broke": BidderProfile("mgr_broke", "opt-1", 4, 0.20, 0.05, 1.30),
    }

    # mgr_rich has only 1 FWD (< target 2 -> 1.05 positional need boost)
    forecast = estimator.forecast_listing(
        listing=listing,
        player=player,
        player_score=score,
        manager_states=states,
        bidder_profiles=profiles,
        self_manager_id="mgr_me",
        rival_roster_positions={"mgr_rich": [Position.GK, Position.FWD]},
        now=now,
    )

    by_rival = {r.manager_id: r for r in forecast.rival_estimates}
    assert by_rival["mgr_broke"].can_afford is False
    assert by_rival["mgr_broke"].estimated_bid_mid == 0
    assert by_rival["mgr_rich"].can_afford is True
    assert by_rival["mgr_rich"].position_need_multiplier == pytest.approx(1.05)

    # Rich bid: 15M * (1 + 0.10 + 0.05 + 0.05) * 1.05 = 18.9M -> safe bid = 19.0M
    assert forecast.top_rival_id == "mgr_rich"
    assert forecast.top_rival_bid_mid == 18_900_000
    assert forecast.recommended_bid_safe == 19_000_000
    assert forecast.should_bid is True
    assert 0.5 <= forecast.win_probability_at_safe <= 0.98


def test_squad_optimizer_picks_best_formation_and_resolves_negative_cash() -> None:
    scorer = PlayerScorer()
    optimizer = SquadOptimizer(sale_discount=0.01)

    # 13-player squad (1 GK, 4 DEF, 5 MID, 3 FWD)
    squad = [
        _make_player("gk1", Position.GK, 10_000_000, 90.0),
        _make_player("d1", Position.DEF, 12_000_000, 100.0),
        _make_player("d2", Position.DEF, 11_000_000, 95.0),
        _make_player("d3", Position.DEF, 10_000_000, 90.0),
        _make_player("d4", Position.DEF, 6_000_000, 50.0),  # weak bench DEF
        _make_player("m1", Position.MID, 20_000_000, 130.0),
        _make_player("m2", Position.MID, 18_000_000, 120.0),
        _make_player("m3", Position.MID, 15_000_000, 110.0),
        _make_player("m4", Position.MID, 14_000_000, 105.0),
        _make_player("m5", Position.MID, 8_000_000, 60.0),  # bench MID
        _make_player("f1", Position.FWD, 22_000_000, 135.0),
        _make_player("f2", Position.FWD, 19_000_000, 125.0),
        _make_player("f3", Position.FWD, 16_000_000, 115.0),
    ]
    scores = scorer.score_players(squad)

    # Best formation for this squad should be 3-4-3 (drops weak d4 and bench m5)
    lineup = optimizer.optimize_lineup(squad, scores)
    assert lineup.formation == "3-4-3"
    assert len(lineup.starting_xi) == 11
    assert set(lineup.bench) == {"d4", "m5"}

    # Scenario 1: Manager is -5,000,000 EUR in debt before kickoff -> must sell d4 (~5.94M)
    debt_plan = optimizer.optimize_transfers(
        current_squad=squad,
        current_cash=-5_000_000,
        market_candidates=[],
        player_scores=scores,
        bid_forecasts={},
        require_non_negative_cash=True,
    )
    assert debt_plan.is_kickoff_compliant is True
    assert debt_plan.projected_cash_after >= 0
    assert [s.player_id for s in debt_plan.sells] == ["d4"]
    assert debt_plan.points_gain == pytest.approx(0.0)  # sold a bench player -> 0 XI loss!

    # Scenario 2: Positive cash + elite market upgrade (replaces m4 with m_elite)
    elite_mid = _make_player("m_elite", Position.MID, 24_000_000, 175.0)
    all_scores = {**scores, **scorer.score_players([elite_mid])}
    upgrade_plan = optimizer.optimize_transfers(
        current_squad=squad,
        current_cash=20_000_000,
        market_candidates=[elite_mid],
        player_scores=all_scores,
        bid_forecasts={},
        require_non_negative_cash=True,
    )
    assert upgrade_plan.is_kickoff_compliant is True
    assert [b.player_id for b in upgrade_plan.buys] == ["m_elite"]
    assert len(upgrade_plan.sells) >= 1  # sells bench player to fund 24M from 20M cash
    assert upgrade_plan.points_gain > 50.0
