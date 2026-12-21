"""Deterministic sample league data for cash ledger and bidder profiler tests."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from src.config import LeagueConfig
from src.ledger.models import (
    MatchdayReward,
    Position,
    TransferEvent,
    TransferType,
)

LEAGUE_ID = "buli-2026-main"


@dataclass(frozen=True)
class SampleManager:
    """Initial roster entry for a manager in the sample league."""

    manager_id: str
    name: str
    initial_cash: int
    initial_squad_value: int
    is_self: bool = False


def sample_league_config() -> LeagueConfig:
    """Return a deterministic ``LeagueConfig`` matching standard Kickbase rules."""
    return LeagueConfig(
        league_id=LEAGUE_ID,
        league_name="Bundesliga Test League",
        starting_budget=50_000_000,
        points_reward_per_point=1_000,
        matchday_rank_bonuses={1: 1_000_000, 2: 500_000},
        unobserved_matchday_bonus_high=0,
        daily_login_bonus=100_000,
        daily_login_attendance_mid=0.7,
        kickbase_sale_variance_low=0.01,
        kickbase_sale_variance_mid=0.0,
        kickbase_sale_variance_high=0.01,
        unknown_buy_overpay_low=0.0,
        unknown_buy_overpay_mid=0.05,
        unknown_buy_overpay_high=0.15,
        max_debt_ratio=0.33,
        enable_solvency_drift_correction=True,
        deadline_panic_threshold_hours=24.0,
        min_profile_samples=3,
    )


def sample_managers() -> list[SampleManager]:
    """Return four deterministic manager archetypes."""
    return [
        SampleManager(
            manager_id="mgr_alice",
            name="Alice (Aggressive FWD Bidder)",
            initial_cash=50_000_000,
            initial_squad_value=100_000_000,
            is_self=False,
        ),
        SampleManager(
            manager_id="mgr_bob",
            name="Bob (Bargain Hunter)",
            initial_cash=50_000_000,
            initial_squad_value=100_000_000,
            is_self=True,
        ),
        SampleManager(
            manager_id="mgr_carol",
            name="Carol (Heavy Spender / Drift Case)",
            initial_cash=20_000_000,
            initial_squad_value=100_000_000,
            is_self=False,
        ),
        SampleManager(
            manager_id="mgr_dave",
            name="Dave (Passive / No Buys)",
            initial_cash=50_000_000,
            initial_squad_value=100_000_000,
            is_self=False,
        ),
    ]


def sample_transfer_events() -> list[TransferEvent]:
    """Return deterministic transfer history spanning two matchdays.

    Alice's observed buys (4 samples):
      - tx_01: FWD, MV=20M, price=24M (+20.0%), hours_to_deadline=6.0  (panic)
      - tx_02: FWD, MV=10M, price=11.5M (+15.0%), hours_to_deadline=12.0 (panic)
      - tx_03: MID, MV=15M, price=15.75M (+5.0%), hours_to_deadline=48.0 (normal)
      - tx_04: DEF, MV=10M, price=10.0M (0.0%), hours_to_deadline=72.0 (normal)
      => avg_overpay_pct = 0.10 (10%), max_bid_ratio = 1.20
      => panic mean = 0.175, normal mean = 0.025 => deadline_panic_factor = +0.15
      => pos_bias: FWD=+0.075, MID=-0.05, DEF=-0.10

    Bob's transfers:
      - tx_05: BUY_FROM_MARKET GK, MV=10M, price=10.1M (+1.0%), hours=60.0
      - tx_06: SELL_TO_MARKET MID, MV=12M, price=None (triggers ±1% Kickbase sale variance)
      - tx_07: BUY_FROM_MARKET DEF, MV=8M, price=8.16M (+2.0%), hours=36.0

    Carol's transfers:
      - tx_08: BUY_FROM_MARKET FWD, MV=25M, price=27M (pushes Carol to -7M before MD1)
      - tx_09: MANAGER_TO_MANAGER MID, buyer=mgr_alice, seller=mgr_carol, MV=5M, price=5.5M
        (leaves Carol at -1.5M before MD1 kickoff, triggering kickoff drift anchor!)
      - tx_10: SELL_TO_MARKET DEF, MV=4M, price=4.02M (exact observed sale after MD1)
    """
    return [
        TransferEvent(
            event_id="tx_01",
            league_id=LEAGUE_ID,
            player_id="p_kane",
            player_position=Position.FWD,
            transfer_type=TransferType.BUY_FROM_MARKET,
            buyer_id="mgr_alice",
            market_value=20_000_000,
            price=24_000_000,
            occurred_at=datetime(2026, 8, 20, 10, 0, tzinfo=UTC),
            hours_to_deadline=6.0,
        ),
        TransferEvent(
            event_id="tx_02",
            league_id=LEAGUE_ID,
            player_id="p_guirassy",
            player_position=Position.FWD,
            transfer_type=TransferType.BUY_FROM_MARKET,
            buyer_id="mgr_alice",
            market_value=10_000_000,
            price=11_500_000,
            occurred_at=datetime(2026, 8, 20, 14, 0, tzinfo=UTC),
            hours_to_deadline=12.0,
        ),
        TransferEvent(
            event_id="tx_03",
            league_id=LEAGUE_ID,
            player_id="p_wirtz",
            player_position=Position.MID,
            transfer_type=TransferType.BUY_FROM_MARKET,
            buyer_id="mgr_alice",
            market_value=15_000_000,
            price=15_750_000,
            occurred_at=datetime(2026, 8, 18, 12, 0, tzinfo=UTC),
            hours_to_deadline=48.0,
        ),
        TransferEvent(
            event_id="tx_04",
            league_id=LEAGUE_ID,
            player_id="p_tah",
            player_position=Position.DEF,
            transfer_type=TransferType.BUY_FROM_MARKET,
            buyer_id="mgr_alice",
            market_value=10_000_000,
            price=10_000_000,
            occurred_at=datetime(2026, 8, 17, 12, 0, tzinfo=UTC),
            hours_to_deadline=72.0,
        ),
        TransferEvent(
            event_id="tx_05",
            league_id=LEAGUE_ID,
            player_id="p_kobel",
            player_position=Position.GK,
            transfer_type=TransferType.BUY_FROM_MARKET,
            buyer_id="mgr_bob",
            market_value=10_000_000,
            price=10_100_000,
            occurred_at=datetime(2026, 8, 18, 9, 0, tzinfo=UTC),
            hours_to_deadline=60.0,
        ),
        TransferEvent(
            event_id="tx_06",
            league_id=LEAGUE_ID,
            player_id="p_brandt",
            player_position=Position.MID,
            transfer_type=TransferType.SELL_TO_MARKET,
            seller_id="mgr_bob",
            market_value=12_000_000,
            price=None,
            occurred_at=datetime(2026, 8, 19, 15, 0, tzinfo=UTC),
            notes="Unobserved Kickbase market offer",
        ),
        TransferEvent(
            event_id="tx_07",
            league_id=LEAGUE_ID,
            player_id="p_schlotterbeck",
            player_position=Position.DEF,
            transfer_type=TransferType.BUY_FROM_MARKET,
            buyer_id="mgr_bob",
            market_value=8_000_000,
            price=8_160_000,
            occurred_at=datetime(2026, 8, 19, 18, 0, tzinfo=UTC),
            hours_to_deadline=36.0,
        ),
        TransferEvent(
            event_id="tx_08",
            league_id=LEAGUE_ID,
            player_id="p_openda",
            player_position=Position.FWD,
            transfer_type=TransferType.BUY_FROM_MARKET,
            buyer_id="mgr_carol",
            market_value=25_000_000,
            price=27_000_000,
            occurred_at=datetime(2026, 8, 19, 11, 0, tzinfo=UTC),
            hours_to_deadline=40.0,
        ),
        TransferEvent(
            event_id="tx_09",
            league_id=LEAGUE_ID,
            player_id="p_andrich",
            player_position=Position.MID,
            transfer_type=TransferType.MANAGER_TO_MANAGER,
            buyer_id="mgr_alice",
            seller_id="mgr_carol",
            market_value=5_000_000,
            price=5_500_000,
            occurred_at=datetime(2026, 8, 21, 12, 0, tzinfo=UTC),
            hours_to_deadline=8.0,
        ),
        TransferEvent(
            event_id="tx_10",
            league_id=LEAGUE_ID,
            player_id="p_raum",
            player_position=Position.DEF,
            transfer_type=TransferType.SELL_TO_MARKET,
            seller_id="mgr_carol",
            market_value=4_000_000,
            price=4_020_000,
            occurred_at=datetime(2026, 8, 25, 10, 0, tzinfo=UTC),
        ),
    ]


def sample_matchday_rewards() -> list[MatchdayReward]:
    """Return deterministic Matchday 1 and Matchday 2 payouts."""
    return [
        MatchdayReward(
            reward_id="md1_alice",
            league_id=LEAGUE_ID,
            manager_id="mgr_alice",
            matchday=1,
            points=1_250,
            rank=1,
            achievement_bonus=250_000,
            awarded_at=datetime(2026, 8, 24, 20, 0, tzinfo=UTC),
        ),
        MatchdayReward(
            reward_id="md1_bob",
            league_id=LEAGUE_ID,
            manager_id="mgr_bob",
            matchday=1,
            points=980,
            rank=2,
            awarded_at=datetime(2026, 8, 24, 20, 0, tzinfo=UTC),
        ),
        MatchdayReward(
            reward_id="md1_carol",
            league_id=LEAGUE_ID,
            manager_id="mgr_carol",
            matchday=1,
            points=840,
            rank=3,
            awarded_at=datetime(2026, 8, 24, 20, 0, tzinfo=UTC),
        ),
        MatchdayReward(
            reward_id="md1_dave",
            league_id=LEAGUE_ID,
            manager_id="mgr_dave",
            matchday=1,
            points=0,
            rank=4,
            scored_at_kickoff=False,
            awarded_at=datetime(2026, 8, 24, 20, 0, tzinfo=UTC),
        ),
    ]
