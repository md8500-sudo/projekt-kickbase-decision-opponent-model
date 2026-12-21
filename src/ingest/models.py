"""Domain models for player metadata, market snapshots, and player scoring."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum

from src.ledger.models import Position


class PlayerStatus(str, Enum):
    """Availability status of a Bundesliga player."""

    FIT = "FIT"
    QUESTIONABLE = "QUESTIONABLE"
    INJURED = "INJURED"
    SUSPENDED = "SUSPENDED"


class Recommendation(str, Enum):
    """Actionable decision rating for a player on the transfer market."""

    STRONG_BUY = "STRONG_BUY"
    BUY = "BUY"
    HOLD = "HOLD"
    AVOID = "AVOID"


@dataclass(frozen=True)
class PlayerInfo:
    """Static and form-based attributes of a Bundesliga player."""

    player_id: str
    first_name: str
    last_name: str
    team_name: str
    position: Position
    market_value: int
    market_value_trend: int = 0
    status: PlayerStatus = PlayerStatus.FIT
    avg_points: float = 0.0
    last_5_points: tuple[float, ...] = field(default_factory=tuple)
    starter_probability: float = 0.85
    fixture_difficulty: float = 3.0  # 1.0 (very easy) .. 5.0 (very hard)
    updated_at: datetime | None = None

    def __post_init__(self) -> None:
        if not self.player_id.strip():
            raise ValueError("player_id must not be empty")
        if self.market_value <= 0:
            raise ValueError("market_value must be strictly positive")
        if not (0.0 <= self.starter_probability <= 1.0):
            raise ValueError("starter_probability must be in [0.0, 1.0]")
        if not (1.0 <= self.fixture_difficulty <= 5.0):
            raise ValueError("fixture_difficulty must be in [1.0, 5.0]")

    @property
    def full_name(self) -> str:
        """Display name combining first and last name."""
        return f"{self.first_name} {self.last_name}".strip()


@dataclass(frozen=True)
class MarketListing:
    """Snapshot of a player currently listed on a league's transfer market."""

    league_id: str
    player_id: str
    market_value: int
    asking_price: int
    captured_at: datetime
    expires_at: datetime | None = None
    listed_by_manager_id: str | None = None

    def __post_init__(self) -> None:
        if self.market_value <= 0:
            raise ValueError("market_value must be strictly positive")
        if self.asking_price < 0:
            raise ValueError("asking_price must be non-negative")

    def hours_to_expiry(self, now: datetime | None = None) -> float | None:
        """Hours remaining until this listing expires, or ``None`` if unknown."""
        if self.expires_at is None:
            return None
        ref = now if now is not None else self.captured_at
        delta_seconds = (self.expires_at - ref).total_seconds()
        return max(0.0, delta_seconds / 3600.0)


@dataclass(frozen=True)
class PlayerScore:
    """Multi-factor valuation and expected-points score for a player."""

    player_id: str
    expected_points: float
    value_score: float
    momentum_score: float
    risk_penalty: float
    total_score: float
    fair_value_eur: int
    recommendation: Recommendation
    scored_at: datetime | None = None
