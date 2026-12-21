"""Comprehensive unit tests for LeagueConfig, SQLite DB, CashLedger, and BidderProfiler."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from statistics import stdev

import pytest

from src.config import LeagueConfig
from src.db.database import (
    init_db,
    insert_matchday_reward,
    insert_transfer_event,
    load_bidder_profiles,
    load_manager_states,
    save_bidder_profile,
    save_manager_state,
    upsert_league,
    upsert_manager,
)
from src.ledger.bidder_profiler import BidderProfiler
from src.ledger.cash_ledger import CashLedger, UnknownManagerError
from src.ledger.models import (
    BidderProfile,
    ManagerState,
    MatchdayReward,
    Position,
    TransferEvent,
    TransferType,
)
from tests.fixtures.sample_league import (
    LEAGUE_ID,
    sample_league_config,
    sample_managers,
    sample_matchday_rewards,
    sample_transfer_events,
)


@pytest.fixture
def config() -> LeagueConfig:
    return sample_league_config()


@pytest.fixture
def ledger(config: LeagueConfig) -> CashLedger:
    engine = CashLedger(config)
    for mgr in sample_managers():
        engine.init_manager(
            manager_id=mgr.manager_id,
            name=mgr.name,
            initial_cash=mgr.initial_cash,
            squad_value=mgr.initial_squad_value,
        )
    return engine


# ---------------------------------------------------------------------------
# LeagueConfig & Model Validation Tests
# ---------------------------------------------------------------------------


def test_league_config_from_json_file(tmp_path: Path) -> None:
    cfg_path = tmp_path / "league.json"
    cfg_path.write_text(
        json.dumps(
            {
                "league_id": "custom-1",
                "league_name": "Custom Liga",
                "starting_budget": 150_000_000,
                "points_reward_per_point": 1_200,
                "matchday_rank_bonuses": {"1": 1_500_000, "2": 750_000},
                "kickbase_sale_variance_low": 0.015,
                "kickbase_sale_variance_high": 0.02,
            }
        ),
        encoding="utf-8",
    )

    loaded = LeagueConfig.from_json_file(cfg_path)
    assert loaded.league_id == "custom-1"
    assert loaded.starting_budget == 150_000_000
    assert loaded.matchday_rank_bonuses == {1: 1_500_000, 2: 750_000}
    assert loaded.kickbase_sale_variance_low == pytest.approx(0.015)
    assert loaded.kickbase_sale_variance_high == pytest.approx(0.02)


def test_league_config_rejects_invalid_bounds() -> None:
    with pytest.raises(ValueError):
        LeagueConfig(kickbase_sale_variance_low=-0.01)
    with pytest.raises(ValueError):
        LeagueConfig(unknown_buy_overpay_low=0.10, unknown_buy_overpay_mid=0.05)
    with pytest.raises(ValueError):
        LeagueConfig(max_debt_ratio=1.5)


def test_transfer_event_validation_and_properties() -> None:
    event = TransferEvent(
        event_id="t1",
        league_id=LEAGUE_ID,
        player_id="p1",
        player_position=Position.FWD,
        transfer_type=TransferType.BUY_FROM_MARKET,
        buyer_id="mgr_alice",
        market_value=10_000_000,
        price=11_500_000,
        occurred_at=datetime(2026, 8, 20, 12, 0, tzinfo=UTC),
    )
    assert event.overpay_pct == pytest.approx(0.15)
    assert event.bid_ratio == pytest.approx(1.15)

    with pytest.raises(ValueError):
        TransferEvent(
            event_id="t_bad_buy",
            league_id=LEAGUE_ID,
            player_id="p1",
            player_position=Position.DEF,
            transfer_type=TransferType.BUY_FROM_MARKET,
            buyer_id="mgr_alice",
            seller_id="mgr_bob",  # invalid for BUY_FROM_MARKET
            market_value=5_000_000,
            occurred_at=datetime(2026, 8, 20, 12, 0, tzinfo=UTC),
        )

    with pytest.raises(ValueError):
        TransferEvent(
            event_id="t_self_trade",
            league_id=LEAGUE_ID,
            player_id="p1",
            player_position=Position.MID,
            transfer_type=TransferType.MANAGER_TO_MANAGER,
            buyer_id="mgr_alice",
            seller_id="mgr_alice",
            market_value=5_000_000,
            occurred_at=datetime(2026, 8, 20, 12, 0, tzinfo=UTC),
        )


def test_manager_state_invariants_and_bid_capacity() -> None:
    state = ManagerState(
        manager_id="m1",
        league_id=LEAGUE_ID,
        name="M1",
        cash_low=4_000_000,
        cash_mid=5_000_000,
        cash_high=6_500_000,
        squad_value=100_000_000,
    )
    assert state.uncertainty_spread == 2_500_000
    assert not state.is_in_debt_mid
    assert state.max_bid_capacity_mid(0.33) == 38_000_000
    assert state.max_bid_capacity_high(0.33) == 39_500_000

    with pytest.raises(ValueError):
        ManagerState(
            manager_id="m_bad",
            league_id=LEAGUE_ID,
            name="Bad",
            cash_low=10_000,
            cash_mid=5_000,
            cash_high=12_000,
        )


# ---------------------------------------------------------------------------
# CashLedger Tests
# ---------------------------------------------------------------------------


def test_exact_buy_sell_and_manager_to_manager_transfers(ledger: CashLedger) -> None:
    buy_event = TransferEvent(
        event_id="e1",
        league_id=LEAGUE_ID,
        player_id="p1",
        player_position=Position.MID,
        transfer_type=TransferType.BUY_FROM_MARKET,
        buyer_id="mgr_alice",
        market_value=10_000_000,
        price=12_000_000,
        occurred_at=datetime(2026, 8, 18, 10, 0, tzinfo=UTC),
    )
    ledger.apply_transfer(buy_event)
    alice = ledger.get_state("mgr_alice")
    assert (alice.cash_low, alice.cash_mid, alice.cash_high) == (
        38_000_000,
        38_000_000,
        38_000_000,
    )
    assert alice.uncertainty_spread == 0
    assert alice.squad_value == 110_000_000
    assert alice.transfer_count == 1

    m2m_event = TransferEvent(
        event_id="e2",
        league_id=LEAGUE_ID,
        player_id="p2",
        player_position=Position.DEF,
        transfer_type=TransferType.MANAGER_TO_MANAGER,
        buyer_id="mgr_bob",
        seller_id="mgr_alice",
        market_value=8_000_000,
        price=9_000_000,
        occurred_at=datetime(2026, 8, 18, 11, 0, tzinfo=UTC),
    )
    ledger.apply_transfer(m2m_event)
    alice = ledger.get_state("mgr_alice")
    bob = ledger.get_state("mgr_bob")
    assert (alice.cash_low, alice.cash_mid, alice.cash_high) == (
        47_000_000,
        47_000_000,
        47_000_000,
    )
    assert (bob.cash_low, bob.cash_mid, bob.cash_high) == (
        41_000_000,
        41_000_000,
        41_000_000,
    )


def test_unobserved_kickbase_sale_applies_variance_interval(ledger: CashLedger) -> None:
    sale = TransferEvent(
        event_id="s_unobs",
        league_id=LEAGUE_ID,
        player_id="p_brandt",
        player_position=Position.MID,
        transfer_type=TransferType.SELL_TO_MARKET,
        seller_id="mgr_bob",
        market_value=12_000_000,
        price=None,
        occurred_at=datetime(2026, 8, 19, 15, 0, tzinfo=UTC),
    )
    ledger.apply_transfer(sale)
    bob = ledger.get_state("mgr_bob")

    # +/- 1% of 12,000,000 = +/- 120,000
    assert bob.cash_low == 61_880_000
    assert bob.cash_mid == 62_000_000
    assert bob.cash_high == 62_120_000
    assert bob.uncertainty_spread == 240_000
    assert bob.squad_value == 88_000_000


def test_unobserved_buy_uses_config_fallback_or_bidder_profile(
    config: LeagueConfig,
    ledger: CashLedger,
) -> None:
    unpriced_buy = TransferEvent(
        event_id="b_unobs",
        league_id=LEAGUE_ID,
        player_id="p_musiala",
        player_position=Position.MID,
        transfer_type=TransferType.BUY_FROM_MARKET,
        buyer_id="mgr_bob",
        market_value=20_000_000,
        price=None,
        occurred_at=datetime(2026, 8, 19, 12, 0, tzinfo=UTC),
    )
    ledger.apply_transfer(unpriced_buy)
    bob = ledger.get_state("mgr_bob")
    # Default config overpay: low=0% (20M), mid=5% (21M), high=15% (23M)
    # Cross-subtracted from 50M:
    assert bob.cash_low == 27_000_000
    assert bob.cash_mid == 29_000_000
    assert bob.cash_high == 30_000_000

    # Now test with a high-sample aggressive BidderProfile on Alice
    aggressive_profile = BidderProfile(
        manager_id="mgr_alice",
        league_id=LEAGUE_ID,
        sample_size=5,
        avg_overpay_pct=0.20,
        std_overpay_pct=0.05,
        max_bid_ratio=1.30,
    )
    alice_buy = TransferEvent(
        event_id="b_alice_unobs",
        league_id=LEAGUE_ID,
        player_id="p_simons",
        player_position=Position.MID,
        transfer_type=TransferType.BUY_FROM_MARKET,
        buyer_id="mgr_alice",
        market_value=10_000_000,
        price=None,
        occurred_at=datetime(2026, 8, 19, 13, 0, tzinfo=UTC),
    )
    ledger.apply_transfer(alice_buy, buyer_profile=aggressive_profile)
    alice = ledger.get_state("mgr_alice")
    # avg=20%, std=5% -> costs: low=11.5M, mid=12.0M, high=12.5M
    assert alice.cash_low == 37_500_000
    assert alice.cash_mid == 38_000_000
    assert alice.cash_high == 38_500_000


def test_kickoff_drift_correction_clamps_negative_cash_before_reward(
    ledger: CashLedger,
) -> None:
    # Push Carol into negative cash (-5M) before matchday 1
    big_buy = TransferEvent(
        event_id="carol_buy",
        league_id=LEAGUE_ID,
        player_id="p_big",
        player_position=Position.FWD,
        transfer_type=TransferType.BUY_FROM_MARKET,
        buyer_id="mgr_carol",
        market_value=24_000_000,
        price=25_000_000,
        occurred_at=datetime(2026, 8, 20, 10, 0, tzinfo=UTC),
    )
    ledger.apply_transfer(big_buy)
    assert ledger.get_state("mgr_carol").cash_mid == -5_000_000

    # Carol scores 900 points on Matchday 1 -> must have been >= 0 at kickoff!
    reward = MatchdayReward(
        reward_id="md1_carol",
        league_id=LEAGUE_ID,
        manager_id="mgr_carol",
        matchday=1,
        points=900,
        rank=3,
        awarded_at=datetime(2026, 8, 24, 20, 0, tzinfo=UTC),
    )
    state = ledger.apply_matchday_reward(reward)

    # Clamped from -5M to 0 (+5M drift correction), then +900k reward
    assert (state.cash_low, state.cash_mid, state.cash_high) == (900_000, 900_000, 900_000)
    assert state.drift_correction_total == 5_000_000
    assert len(state.drift_history) == 1
    assert state.drift_history[0].reason == "kickoff_non_negative"
    assert state.drift_history[0].delta_mid == 5_000_000


def test_kickoff_negative_balance_without_points_does_not_clamp(ledger: CashLedger) -> None:
    # Push Dave into -2M and give 0 points (scored_at_kickoff=False)
    buy = TransferEvent(
        event_id="dave_overspend",
        league_id=LEAGUE_ID,
        player_id="p_expensive",
        player_position=Position.FWD,
        transfer_type=TransferType.BUY_FROM_MARKET,
        buyer_id="mgr_dave",
        market_value=50_000_000,
        price=52_000_000,
        occurred_at=datetime(2026, 8, 20, 10, 0, tzinfo=UTC),
    )
    ledger.apply_transfer(buy)
    assert ledger.get_state("mgr_dave").cash_mid == -2_000_000

    reward = MatchdayReward(
        reward_id="md1_dave_neg",
        league_id=LEAGUE_ID,
        manager_id="mgr_dave",
        matchday=1,
        points=0,
        scored_at_kickoff=False,
        awarded_at=datetime(2026, 8, 24, 20, 0, tzinfo=UTC),
    )
    state = ledger.apply_matchday_reward(reward)
    assert state.cash_mid == -2_000_000
    assert state.drift_correction_total == 0
    assert state.drift_history == []


def test_solvency_credit_limit_drift_correction(config: LeagueConfig) -> None:
    engine = CashLedger(config)
    # Manager starts with 0 cash and 100M squad value
    engine.init_manager("mgr_tight", "Tight", initial_cash=0, squad_value=100_000_000)

    # Buys a 20M player for 45M -> squad_value becomes 120M -> max debt = -33% * 120M = -39.6M
    # Raw cash would be -45M, which violates Kickbase credit line -> clamped to -39.6M!
    buy = TransferEvent(
        event_id="tight_buy",
        league_id=LEAGUE_ID,
        player_id="p_star",
        player_position=Position.FWD,
        transfer_type=TransferType.BUY_FROM_MARKET,
        buyer_id="mgr_tight",
        market_value=20_000_000,
        price=45_000_000,
        occurred_at=datetime(2026, 8, 20, 12, 0, tzinfo=UTC),
    )
    engine.apply_transfer(buy)
    state = engine.get_state("mgr_tight")

    expected_floor = -int(120_000_000 * 0.33)  # -39,600,000
    assert (state.cash_low, state.cash_mid, state.cash_high) == (
        expected_floor,
        expected_floor,
        expected_floor,
    )
    assert state.drift_correction_total == expected_floor - (-45_000_000)
    assert state.drift_history[-1].reason == "solvency_credit_limit"


def test_daily_login_bonus_and_manual_anchor(ledger: CashLedger) -> None:
    ts = datetime(2026, 8, 22, 8, 0, tzinfo=UTC)
    ledger.apply_daily_login_bonus("mgr_dave", days=5, occurred_at=ts)
    dave = ledger.get_state("mgr_dave")

    # 5 days * 100k = 500k max, 70% mid = 350k, low = 0
    assert dave.cash_low == 50_000_000
    assert dave.cash_mid == 50_350_000
    assert dave.cash_high == 50_500_000

    # Anchor Dave's true balance to 50,400,000
    ledger.anchor_balance("mgr_dave", exact_cash=50_400_000, occurred_at=ts)
    assert (dave.cash_low, dave.cash_mid, dave.cash_high) == (
        50_400_000,
        50_400_000,
        50_400_000,
    )
    assert dave.uncertainty_spread == 0
    assert dave.drift_correction_total == 50_000
    assert dave.drift_history[-1].reason == "manual_anchor"


def test_apply_events_chronological_replay_is_order_independent(
    config: LeagueConfig,
) -> None:
    transfers = sample_transfer_events()
    rewards = sample_matchday_rewards()

    ledger_a = CashLedger(config)
    ledger_b = CashLedger(config)
    for mgr in sample_managers():
        ledger_a.init_manager(mgr.manager_id, mgr.name, mgr.initial_cash, mgr.initial_squad_value)
        ledger_b.init_manager(mgr.manager_id, mgr.name, mgr.initial_cash, mgr.initial_squad_value)

    states_a = ledger_a.apply_events(transfers, rewards)
    states_b = ledger_b.apply_events(list(reversed(transfers)), list(reversed(rewards)))

    for mgr_id in states_a:
        sa, sb = states_a[mgr_id], states_b[mgr_id]
        assert (sa.cash_low, sa.cash_mid, sa.cash_high) == (
            sb.cash_low,
            sb.cash_mid,
            sb.cash_high,
        )
        assert sa.drift_correction_total == sb.drift_correction_total

    # Verify exact analytical outcomes from sample_league:
    # Bob: 50M - 10.1M + [11.88M, 12.0M, 12.12M] - 8.16M + (980k + 500k rank 2 bonus)
    #    = [45.10M, 45.22M, 45.34M]
    bob = states_a["mgr_bob"]
    assert (bob.cash_low, bob.cash_mid, bob.cash_high) == (45_100_000, 45_220_000, 45_340_000)

    # Carol: 20M - 27M + 5.5M = -1.5M at MD1 kickoff -> clamped to 0 (+1.5M drift)
    #        + 840k (MD1 points) + 4.02M (tx_10 sale) = 4,860,000
    carol = states_a["mgr_carol"]
    assert (carol.cash_low, carol.cash_mid, carol.cash_high) == (4_860_000, 4_860_000, 4_860_000)
    assert carol.drift_correction_total == 1_500_000

    # Alice: 50M - 10M - 15.75M - 24M - 11.5M - 5.5M = -16.75M at MD1 kickoff
    #        -> clamped to 0 (+16.75M drift) + 1.25M pts + 1.0M rank1 + 250k achievement = 2.5M
    alice = states_a["mgr_alice"]
    assert (alice.cash_low, alice.cash_mid, alice.cash_high) == (2_500_000, 2_500_000, 2_500_000)
    assert alice.drift_correction_total == 16_750_000


def test_unknown_manager_raises_error(ledger: CashLedger) -> None:
    with pytest.raises(UnknownManagerError):
        ledger.get_state("mgr_ghost")


# ---------------------------------------------------------------------------
# BidderProfiler Tests
# ---------------------------------------------------------------------------


def test_bidder_profiler_alice_metrics_pos_bias_and_deadline_panic(
    config: LeagueConfig,
) -> None:
    profiler = BidderProfiler(config)
    events = sample_transfer_events()
    profile = profiler.build_profile(LEAGUE_ID, "mgr_alice", events)

    # Alice buys (5 total including tx_09 M2M):
    # tx_01: FWD +0.20 (6h, panic)
    # tx_02: FWD +0.15 (12h, panic)
    # tx_03: MID +0.05 (48h, normal)
    # tx_04: DEF +0.00 (72h, normal)
    # tx_09: MID +0.10 (8h, panic)
    expected_overpays = [0.20, 0.15, 0.05, 0.00, 0.10]
    expected_avg = sum(expected_overpays) / len(expected_overpays)  # 0.10
    expected_std = stdev(expected_overpays)

    assert profile.sample_size == 5
    assert profile.avg_overpay_pct == pytest.approx(expected_avg)
    assert profile.std_overpay_pct == pytest.approx(expected_std)
    assert profile.max_bid_ratio == pytest.approx(1.20)

    # Position bias relative to 0.10 overall mean:
    # FWD avg = 0.175 -> +0.075
    # MID avg = 0.075 -> -0.025
    # DEF avg = 0.000 -> -0.100
    assert profile.pos_counts == {Position.FWD: 2, Position.MID: 2, Position.DEF: 1}
    assert profile.pos_bias[Position.FWD] == pytest.approx(0.075)
    assert profile.pos_bias[Position.MID] == pytest.approx(-0.025)
    assert profile.pos_bias[Position.DEF] == pytest.approx(-0.100)

    # Panic (<=24h): [0.20, 0.15, 0.10] -> avg 0.15
    # Normal (>24h): [0.05, 0.00] -> avg 0.025
    # Panic factor = 0.15 - 0.025 = +0.125
    assert profile.deadline_panic_factor == pytest.approx(0.125)

    # Expected bid prediction for a 10M FWD with 4h to deadline:
    # 1.0 + 0.10 (avg) + 0.075 (FWD bias) + 0.125 (panic) = 1.30 -> 13,000,000
    assert profile.estimate_expected_bid(
        market_value=10_000_000,
        position=Position.FWD,
        hours_to_deadline=4.0,
        deadline_threshold_hours=config.deadline_panic_threshold_hours,
    ) == 13_000_000


def test_bidder_profiler_edge_cases_empty_and_single_buy(config: LeagueConfig) -> None:
    profiler = BidderProfiler(config)
    events = sample_transfer_events()

    profiles = profiler.build_all_profiles(
        league_id=LEAGUE_ID,
        events=events,
        manager_ids=[m.manager_id for m in sample_managers()],
    )

    # Dave has 0 buys -> neutral defaults
    dave = profiles["mgr_dave"]
    assert dave.sample_size == 0
    assert dave.avg_overpay_pct == 0.0
    assert dave.std_overpay_pct == 0.0
    assert dave.max_bid_ratio == 1.0
    assert dave.pos_bias == {}
    assert dave.deadline_panic_factor == 0.0

    # Carol has 1 buy (tx_08: +8%) -> std must be 0.0, panic 0.0 (no panic-window buy)
    carol = profiles["mgr_carol"]
    assert carol.sample_size == 1
    assert carol.avg_overpay_pct == pytest.approx(0.08)
    assert carol.std_overpay_pct == 0.0
    assert carol.max_bid_ratio == pytest.approx(1.08)
    assert carol.deadline_panic_factor == 0.0

    # Bob has 2 priced buys (tx_05 +1%, tx_07 +2%); tx_06 is SELL_TO_MARKET and ignored
    bob = profiles["mgr_bob"]
    assert bob.sample_size == 2
    assert bob.avg_overpay_pct == pytest.approx(0.015)
    assert bob.max_bid_ratio == pytest.approx(1.02)
    assert bob.deadline_panic_factor == 0.0


# ---------------------------------------------------------------------------
# SQLite Schema & Persistence Tests
# ---------------------------------------------------------------------------


def test_sqlite_schema_init_constraints_and_roundtrip(config: LeagueConfig) -> None:
    conn = init_db(":memory:")

    tables = {
        row["name"]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        ).fetchall()
    }
    expected_tables = {
        "leagues",
        "managers",
        "players",
        "market_snapshots",
        "transfer_events",
        "matchday_rewards",
        "manager_cash_ledger",
        "ledger_audit_log",
        "bidder_profiles",
    }
    assert expected_tables.issubset(tables)

    # Persist league, managers, transfers, rewards
    upsert_league(conn, config)
    engine = CashLedger(config)
    for mgr in sample_managers():
        upsert_manager(
            conn,
            league_id=config.league_id,
            manager_id=mgr.manager_id,
            name=mgr.name,
            initial_cash=mgr.initial_cash,
            is_self=mgr.is_self,
        )
        engine.init_manager(mgr.manager_id, mgr.name, mgr.initial_cash, mgr.initial_squad_value)

    transfers = sample_transfer_events()
    rewards = sample_matchday_rewards()
    for tx in transfers:
        insert_transfer_event(conn, tx)
    for rw in rewards:
        insert_matchday_reward(conn, rw, config)

    states = engine.apply_events(transfers, rewards)
    for state in states.values():
        save_manager_state(conn, state)

    profiler = BidderProfiler(config)
    profiles = profiler.build_all_profiles(
        config.league_id,
        transfers,
        manager_ids=[m.manager_id for m in sample_managers()],
    )
    for profile in profiles.values():
        save_bidder_profile(conn, profile)

    # Round-trip load verification
    loaded_states = load_manager_states(conn, config.league_id)
    assert set(loaded_states.keys()) == set(states.keys())
    assert loaded_states["mgr_bob"].cash_low == states["mgr_bob"].cash_low
    assert loaded_states["mgr_bob"].cash_mid == states["mgr_bob"].cash_mid
    assert loaded_states["mgr_bob"].cash_high == states["mgr_bob"].cash_high
    assert loaded_states["mgr_carol"].drift_correction_total == 1_500_000

    loaded_profiles = load_bidder_profiles(conn, config.league_id)
    assert set(loaded_profiles.keys()) == set(profiles.keys())
    assert loaded_profiles["mgr_alice"].sample_size == 5
    assert loaded_profiles["mgr_alice"].pos_bias[Position.FWD] == pytest.approx(0.075)
    assert loaded_profiles["mgr_alice"].deadline_panic_factor == pytest.approx(0.125)

    # CHECK constraint: cash_low <= cash_mid <= cash_high
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            """
            UPDATE manager_cash_ledger
            SET cash_low = 999999999, cash_mid = 1, cash_high = 2
            WHERE league_id = ? AND manager_id = ?
            """,
            (config.league_id, "mgr_bob"),
        )

    conn.close()
