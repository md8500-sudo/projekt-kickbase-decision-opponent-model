"""Configurable league parameters for the Kickbase shadow ledger and profiler."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class LeagueConfig:
    """League-wide rules and uncertainty tolerances.

    All monetary values are denominated in integer EUR.
    Percentage parameters are expressed as decimal fractions (e.g. ``0.01`` = 1%).
    """

    league_id: str = "default-league"
    league_name: str = "Bundesliga League"

    # Initial cash balance per manager (e.g., 50M EUR with assigned squad, or 200M without)
    starting_budget: int = 50_000_000

    # Matchday payout parameters
    points_reward_per_point: int = 1_000
    matchday_rank_bonuses: dict[int, int] = field(default_factory=dict)
    unobserved_matchday_bonus_high: int = 0

    # Daily login bonus parameters
    daily_login_bonus: int = 100_000
    daily_login_attendance_mid: float = 0.7

    # Kickbase computer offer variance on market sales when exact sale price is unobserved:
    # sale_low  = MV * (1 - kickbase_sale_variance_low)
    # sale_mid  = MV * (1 + kickbase_sale_variance_mid)
    # sale_high = MV * (1 + kickbase_sale_variance_high)
    kickbase_sale_variance_low: float = 0.01
    kickbase_sale_variance_mid: float = 0.0
    kickbase_sale_variance_high: float = 0.01

    # Fallback overpay bounds when a purchase price is unobserved and no bidder profile applies
    unknown_buy_overpay_low: float = 0.0
    unknown_buy_overpay_mid: float = 0.05
    unknown_buy_overpay_high: float = 0.15

    # Kickbase credit line: managers may bid into negative cash up to max_debt_ratio * squad_value
    max_debt_ratio: float = 0.33
    enable_solvency_drift_correction: bool = True

    # Bidder profiling settings
    deadline_panic_threshold_hours: float = 24.0
    min_profile_samples: int = 3

    def __post_init__(self) -> None:
        if not self.league_id.strip():
            raise ValueError("league_id must not be empty")
        if self.points_reward_per_point < 0:
            raise ValueError("points_reward_per_point must be non-negative")
        if self.unobserved_matchday_bonus_high < 0:
            raise ValueError("unobserved_matchday_bonus_high must be non-negative")
        if self.daily_login_bonus < 0:
            raise ValueError("daily_login_bonus must be non-negative")
        if not (0.0 <= self.daily_login_attendance_mid <= 1.0):
            raise ValueError("daily_login_attendance_mid must be in [0.0, 1.0]")
        if self.kickbase_sale_variance_low < 0.0 or self.kickbase_sale_variance_high < 0.0:
            raise ValueError("kickbase_sale_variance bounds must be non-negative")
        if not (
            -self.kickbase_sale_variance_low
            <= self.kickbase_sale_variance_mid
            <= self.kickbase_sale_variance_high
        ):
            raise ValueError(
                "kickbase_sale_variance_mid must lie between "
                "-kickbase_sale_variance_low and kickbase_sale_variance_high"
            )
        if not (
            self.unknown_buy_overpay_low
            <= self.unknown_buy_overpay_mid
            <= self.unknown_buy_overpay_high
        ):
            raise ValueError("unknown_buy_overpay bounds must satisfy low <= mid <= high")
        if not (0.0 <= self.max_debt_ratio <= 1.0):
            raise ValueError("max_debt_ratio must be in [0.0, 1.0]")
        if self.deadline_panic_threshold_hours <= 0.0:
            raise ValueError("deadline_panic_threshold_hours must be positive")
        if self.min_profile_samples < 1:
            raise ValueError("min_profile_samples must be at least 1")

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> LeagueConfig:
        """Create a ``LeagueConfig`` from a dictionary (e.g. parsed JSON)."""
        parsed = dict(data)
        if "matchday_rank_bonuses" in parsed and parsed["matchday_rank_bonuses"] is not None:
            parsed["matchday_rank_bonuses"] = {
                int(rank): int(bonus)
                for rank, bonus in parsed["matchday_rank_bonuses"].items()
            }
        return cls(**parsed)

    @classmethod
    def from_json_file(cls, path: str | Path) -> LeagueConfig:
        """Load a ``LeagueConfig`` from a JSON file."""
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("League config JSON root must be an object")
        return cls.from_dict(raw)
