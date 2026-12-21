"""Opponent bid simulation combining shadow cash intervals, profiles, and positional need."""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

from src.config import LeagueConfig
from src.ingest.models import MarketListing, PlayerInfo, PlayerScore, Recommendation
from src.ledger.models import BidderProfile, ManagerState, Position

_MIN_POSITION_TARGETS: dict[Position, int] = {
    Position.GK: 1,
    Position.DEF: 3,
    Position.MID: 3,
    Position.FWD: 2,
}


@dataclass(frozen=True)
class RivalBidEstimate:
    """Projected competing bid for a single rival manager on a market listing."""

    manager_id: str
    manager_name: str
    can_afford: bool
    max_bid_capacity_high: int
    position_need_multiplier: float
    estimated_bid_mid: int
    estimated_bid_high: int


@dataclass(frozen=True)
class MarketBidForecast:
    """Aggregated competitive bidding forecast and recommendation for a market listing."""

    player_id: str
    player_name: str
    position: Position
    market_value: int
    asking_price: int
    fair_value_eur: int
    rival_estimates: list[RivalBidEstimate]
    top_rival_id: str | None
    top_rival_bid_mid: int
    top_rival_bid_high: int
    recommended_bid_safe: int
    recommended_bid_aggressive: int
    win_probability_at_safe: float
    should_bid: bool
    reasoning: str


class OpponentBidEstimator:
    """Simulates rival bids using shadow balances, bidder profiles, and squad needs."""

    def __init__(
        self,
        config: LeagueConfig,
        *,
        bid_increment_eur: int = 100_000,
        max_fair_value_premium: float = 1.12,
    ) -> None:
        if bid_increment_eur < 0:
            raise ValueError("bid_increment_eur must be non-negative")
        if max_fair_value_premium <= 0.0:
            raise ValueError("max_fair_value_premium must be positive")
        self.config = config
        self.bid_increment_eur = bid_increment_eur
        self.max_fair_value_premium = max_fair_value_premium

    def _position_need_multiplier(
        self,
        position: Position,
        rival_positions: Sequence[Position] | None,
    ) -> float:
        if rival_positions is None:
            return 1.0
        counts = Counter(rival_positions)
        current_count = counts.get(position, 0)
        target = _MIN_POSITION_TARGETS[position]
        if current_count < target:
            return 1.05
        if current_count >= target + 2:
            return 0.97
        return 1.0

    def _estimate_win_probability(
        self,
        our_bid: int,
        top_mid: int,
        top_high: int,
        has_affordable_rival: bool,
    ) -> float:
        if not has_affordable_rival:
            return 0.95
        spread = max(100_000.0, float(top_high - top_mid))
        z = (our_bid - top_mid) / spread
        prob = 1.0 / (1.0 + math.exp(-1.5 * z))
        return round(max(0.05, min(0.98, prob)), 3)

    def forecast_listing(
        self,
        listing: MarketListing,
        player: PlayerInfo,
        player_score: PlayerScore,
        manager_states: Mapping[str, ManagerState],
        bidder_profiles: Mapping[str, BidderProfile],
        *,
        self_manager_id: str,
        rival_roster_positions: Mapping[str, Sequence[Position]] | None = None,
        now: datetime | None = None,
    ) -> MarketBidForecast:
        """Forecast competing rival bids and compute safe/aggressive bid targets."""
        hours_left = listing.hours_to_expiry(now=now)
        rival_estimates: list[RivalBidEstimate] = []

        for mgr_id, state in sorted(manager_states.items()):
            if mgr_id == self_manager_id or mgr_id == listing.listed_by_manager_id:
                continue

            capacity_high = state.max_bid_capacity_high(self.config.max_debt_ratio)
            can_afford = capacity_high >= listing.asking_price

            roster_positions = (
                rival_roster_positions.get(mgr_id)
                if rival_roster_positions is not None
                else None
            )
            need_mult = self._position_need_multiplier(player.position, roster_positions)

            profile = bidder_profiles.get(mgr_id)
            if profile is not None and profile.sample_size > 0:
                base_mid = profile.estimate_expected_bid(
                    market_value=listing.market_value,
                    position=player.position,
                    hours_to_deadline=hours_left,
                    deadline_threshold_hours=self.config.deadline_panic_threshold_hours,
                )
                spread_pct = max(profile.std_overpay_pct, 0.03)
                raw_mid = round(base_mid * need_mult)
                raw_high = round(
                    max(
                        raw_mid * (1.0 + spread_pct),
                        listing.market_value * profile.max_bid_ratio,
                    )
                )
            else:
                raw_mid = round(
                    listing.market_value
                    * (1.0 + self.config.unknown_buy_overpay_mid)
                    * need_mult
                )
                raw_high = round(
                    listing.market_value
                    * (1.0 + self.config.unknown_buy_overpay_high)
                    * need_mult
                )

            if can_afford:
                est_mid = min(capacity_high, max(listing.asking_price, raw_mid))
                est_high = min(capacity_high, max(est_mid, raw_high))
            else:
                est_mid = 0
                est_high = 0

            rival_estimates.append(
                RivalBidEstimate(
                    manager_id=mgr_id,
                    manager_name=state.name,
                    can_afford=can_afford,
                    max_bid_capacity_high=capacity_high,
                    position_need_multiplier=need_mult,
                    estimated_bid_mid=est_mid,
                    estimated_bid_high=est_high,
                )
            )

        affordable_rivals = [r for r in rival_estimates if r.can_afford]
        if affordable_rivals:
            top_rival = max(
                affordable_rivals,
                key=lambda r: (r.estimated_bid_mid, r.estimated_bid_high),
            )
            top_rival_id: str | None = top_rival.manager_id
            top_mid = top_rival.estimated_bid_mid
            top_high = max(r.estimated_bid_high for r in affordable_rivals)
            rec_safe = max(listing.asking_price, top_mid + self.bid_increment_eur)
            rec_aggressive = max(rec_safe, top_high + self.bid_increment_eur)
        else:
            top_rival_id = None
            top_mid = 0
            top_high = 0
            rec_safe = max(listing.asking_price, listing.market_value)
            rec_aggressive = rec_safe + self.bid_increment_eur

        win_prob = self._estimate_win_probability(
            our_bid=rec_safe,
            top_mid=top_mid,
            top_high=top_high,
            has_affordable_rival=bool(affordable_rivals),
        )

        self_state = manager_states.get(self_manager_id)
        self_capacity = (
            self_state.max_bid_capacity_mid(self.config.max_debt_ratio)
            if self_state is not None
            else rec_safe
        )
        max_willing_price = round(player_score.fair_value_eur * self.max_fair_value_premium)

        if player_score.recommendation not in (Recommendation.STRONG_BUY, Recommendation.BUY):
            should_bid = False
            reasoning = (
                f"Player rated {player_score.recommendation.value} "
                f"(score={player_score.total_score:.1f})."
            )
        elif rec_safe > self_capacity:
            should_bid = False
            reasoning = (
                f"Safe bid {rec_safe:,} EUR exceeds own bid capacity ({self_capacity:,} EUR)."
            )
        elif rec_safe > max_willing_price:
            should_bid = False
            reasoning = (
                f"Safe bid {rec_safe:,} EUR exceeds fair-value ceiling "
                f"({max_willing_price:,} EUR)."
            )
        else:
            should_bid = True
            if top_rival_id is not None:
                reasoning = (
                    f"{player_score.recommendation.value}: safe bid {rec_safe:,} EUR "
                    f"clears top rival {top_rival_id} ({top_mid:,} EUR) within fair value."
                )
            else:
                reasoning = (
                    f"{player_score.recommendation.value}: no affordable rivals; "
                    f"bid near asking/MV ({rec_safe:,} EUR)."
                )

        return MarketBidForecast(
            player_id=player.player_id,
            player_name=player.full_name,
            position=player.position,
            market_value=listing.market_value,
            asking_price=listing.asking_price,
            fair_value_eur=player_score.fair_value_eur,
            rival_estimates=rival_estimates,
            top_rival_id=top_rival_id,
            top_rival_bid_mid=top_mid,
            top_rival_bid_high=top_high,
            recommended_bid_safe=rec_safe,
            recommended_bid_aggressive=rec_aggressive,
            win_probability_at_safe=win_prob,
            should_bid=should_bid,
            reasoning=reasoning,
        )
