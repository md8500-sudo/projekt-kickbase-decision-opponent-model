"""Core domain models for the Kickbase opponent ledger and bidder profiler."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum


class Position(str, Enum):
    """Bundesliga player position in Kickbase."""

    GK = "GK"
    DEF = "DEF"
    MID = "MID"
    FWD = "FWD"


class TransferType(str, Enum):
    """Direction and counterparty of a Kickbase transfer event."""

    BUY_FROM_MARKET = "BUY_FROM_MARKET"
    SELL_TO_MARKET = "SELL_TO_MARKET"
    MANAGER_TO_MANAGER = "MANAGER_TO_MANAGER"


@dataclass(frozen=True)
class TransferEvent:
    """Observed or partially observed transfer event within a league."""

    event_id: str
    league_id: str
    player_id: str
    player_position: Position
    transfer_type: TransferType
    market_value: int
    occurred_at: datetime
    price: int | None = None
    buyer_id: str | None = None
    seller_id: str | None = None
    hours_to_deadline: float | None = None
    buyer_squad_value_before: int | None = None
    seller_squad_value_before: int | None = None
    notes: str | None = None

    def __post_init__(self) -> None:
        if not self.event_id.strip():
            raise ValueError("event_id must not be empty")
        if self.market_value <= 0:
            raise ValueError("market_value must be strictly positive")
        if self.price is not None and self.price < 0:
            raise ValueError("price must be non-negative")
        if self.hours_to_deadline is not None and self.hours_to_deadline < 0.0:
            raise ValueError("hours_to_deadline must be non-negative")
        if self.buyer_squad_value_before is not None and self.buyer_squad_value_before < 0:
            raise ValueError("buyer_squad_value_before must be non-negative")
        if self.seller_squad_value_before is not None and self.seller_squad_value_before < 0:
            raise ValueError("seller_squad_value_before must be non-negative")

        if self.transfer_type is TransferType.BUY_FROM_MARKET:
            if not self.buyer_id or self.seller_id is not None:
                raise ValueError("BUY_FROM_MARKET requires buyer_id and seller_id=None")
        elif self.transfer_type is TransferType.SELL_TO_MARKET:
            if not self.seller_id or self.buyer_id is not None:
                raise ValueError("SELL_TO_MARKET requires seller_id and buyer_id=None")
        elif self.transfer_type is TransferType.MANAGER_TO_MANAGER:
            if not self.buyer_id or not self.seller_id:
                raise ValueError("MANAGER_TO_MANAGER requires both buyer_id and seller_id")
            if self.buyer_id == self.seller_id:
                raise ValueError("MANAGER_TO_MANAGER requires distinct buyer_id and seller_id")

    @property
    def overpay_pct(self) -> float | None:
        """Fractional overpay relative to market value, or ``None`` if price is unknown."""
        if self.price is None:
            return None
        return (self.price - self.market_value) / self.market_value

    @property
    def bid_ratio(self) -> float | None:
        """Ratio of transaction price to market value, or ``None`` if price is unknown."""
        if self.price is None:
            return None
        return self.price / self.market_value


@dataclass(frozen=True)
class MatchdayReward:
    """Matchday points and financial payout for a single manager."""

    reward_id: str
    league_id: str
    manager_id: str
    matchday: int
    points: int
    awarded_at: datetime
    rank: int | None = None
    rank_bonus: int = 0
    achievement_bonus: int = 0
    explicit_points_bonus: int | None = None
    scored_at_kickoff: bool | None = None

    def __post_init__(self) -> None:
        if not self.reward_id.strip():
            raise ValueError("reward_id must not be empty")
        if self.matchday < 1:
            raise ValueError("matchday must be >= 1")
        if self.rank is not None and self.rank < 1:
            raise ValueError("rank must be >= 1 when provided")
        if self.rank_bonus < 0 or self.achievement_bonus < 0:
            raise ValueError("bonuses must be non-negative")
        if self.explicit_points_bonus is not None and self.explicit_points_bonus < 0:
            raise ValueError("explicit_points_bonus must be non-negative")

    @property
    def had_positive_cash_at_kickoff(self) -> bool:
        """Whether the manager qualified for matchday points (implies cash >= 0 at kickoff)."""
        if self.scored_at_kickoff is not None:
            return self.scored_at_kickoff
        return self.points > 0


@dataclass(frozen=True)
class DriftAdjustment:
    """Record of an automatic or manual drift correction applied to a manager's ledger."""

    occurred_at: datetime
    reason: str
    delta_low: int
    delta_mid: int
    delta_high: int
    source_ref: str


@dataclass
class ManagerState:
    """Current shadow cash interval and metadata for a single manager."""

    manager_id: str
    league_id: str
    name: str
    cash_low: int
    cash_mid: int
    cash_high: int
    squad_value: int = 0
    transfer_count: int = 0
    drift_correction_total: int = 0
    drift_history: list[DriftAdjustment] = field(default_factory=list)
    last_updated: datetime | None = None

    def __post_init__(self) -> None:
        if not (self.cash_low <= self.cash_mid <= self.cash_high):
            raise ValueError(
                f"Cash interval invariant violated for {self.manager_id}: "
                f"({self.cash_low}, {self.cash_mid}, {self.cash_high})"
            )
        if self.squad_value < 0:
            raise ValueError("squad_value must be non-negative")
        if self.transfer_count < 0:
            raise ValueError("transfer_count must be non-negative")

    @property
    def uncertainty_spread(self) -> int:
        """Width of the shadow balance interval (``cash_high - cash_low``)."""
        return self.cash_high - self.cash_low

    @property
    def is_in_debt_mid(self) -> bool:
        """Whether the expected balance is currently negative."""
        return self.cash_mid < 0

    def max_bid_capacity_mid(self, max_debt_ratio: float = 0.33) -> int:
        """Estimated maximum bid power using ``cash_mid`` plus Kickbase credit line."""
        return self.cash_mid + int(self.squad_value * max_debt_ratio)

    def max_bid_capacity_high(self, max_debt_ratio: float = 0.33) -> int:
        """Upper-bound bid power using ``cash_high`` plus Kickbase credit line."""
        return self.cash_high + int(self.squad_value * max_debt_ratio)


@dataclass(frozen=True)
class BidderProfile:
    """Behavioral bidding profile derived from a manager's historical purchases."""

    manager_id: str
    league_id: str
    sample_size: int
    avg_overpay_pct: float
    std_overpay_pct: float
    max_bid_ratio: float
    pos_bias: dict[Position, float] = field(default_factory=dict)
    pos_counts: dict[Position, int] = field(default_factory=dict)
    deadline_panic_factor: float = 0.0
    updated_at: datetime | None = None

    def estimate_expected_bid(
        self,
        market_value: int,
        position: Position | None = None,
        hours_to_deadline: float | None = None,
        deadline_threshold_hours: float = 24.0,
    ) -> int:
        """Estimate this manager's expected bid for a player given context."""
        if market_value <= 0:
            raise ValueError("market_value must be strictly positive")

        expected_overpay = self.avg_overpay_pct
        if position is not None and position in self.pos_bias:
            expected_overpay += self.pos_bias[position]
        if hours_to_deadline is not None and hours_to_deadline <= deadline_threshold_hours:
            expected_overpay += self.deadline_panic_factor

        # Avoid predicting negative bids even for extreme bargain hunters
        bid_multiplier = max(0.5, 1.0 + expected_overpay)
        return round(market_value * bid_multiplier)
