"""Multi-factor Kickbase player scoring and fair-value estimation."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from statistics import fmean

from src.ingest.models import PlayerInfo, PlayerScore, PlayerStatus, Recommendation

_STATUS_MULTIPLIERS: dict[PlayerStatus, float] = {
    PlayerStatus.FIT: 1.0,
    PlayerStatus.QUESTIONABLE: 0.65,
    PlayerStatus.INJURED: 0.0,
    PlayerStatus.SUSPENDED: 0.0,
}


@dataclass(frozen=True)
class ScoringConfig:
    """Weights and thresholds for Kickbase player evaluation."""

    recent_form_weight: float = 0.60
    season_avg_weight: float = 0.40
    # Fixture difficulty 3.0 is neutral; each step easier/harder shifts expected points by 5%
    fixture_step_impact: float = 0.05
    # EUR per expected Kickbase point used as fair-value baseline (e.g. 100 pts ~ 16M EUR)
    eur_per_expected_point: float = 160_000.0
    # Market-value trend weight in total score (points equivalent per +100k/day trend)
    trend_score_per_100k: float = 2.5
    # Weight of points-per-million efficiency in total score
    efficiency_weight: float = 3.0
    # Risk penalty scale for low starter probability or questionable status
    uncertainty_penalty_weight: float = 25.0
    strong_buy_threshold: float = 95.0
    buy_threshold: float = 70.0
    hold_threshold: float = 40.0

    def __post_init__(self) -> None:
        if abs((self.recent_form_weight + self.season_avg_weight) - 1.0) > 1e-6:
            raise ValueError("recent_form_weight + season_avg_weight must equal 1.0")
        if self.eur_per_expected_point <= 0:
            raise ValueError("eur_per_expected_point must be positive")


class PlayerScorer:
    """Computes expected matchday points, value efficiency, momentum, and fair value."""

    def __init__(self, config: ScoringConfig | None = None) -> None:
        self.config = config if config is not None else ScoringConfig()

    def score_player(
        self,
        player: PlayerInfo,
        scored_at: datetime | None = None,
    ) -> PlayerScore:
        """Evaluate a single ``PlayerInfo`` into a ``PlayerScore``."""
        recent_avg = (
            fmean(player.last_5_points) if player.last_5_points else player.avg_points
        )
        blended_raw_points = (
            self.config.recent_form_weight * recent_avg
            + self.config.season_avg_weight * player.avg_points
        )

        # Fixture adjustment: difficulty 1.0 -> +10%, 3.0 -> 0%, 5.0 -> -10%
        fixture_factor = 1.0 + (3.0 - player.fixture_difficulty) * self.config.fixture_step_impact
        status_factor = _STATUS_MULTIPLIERS[player.status]

        expected_points = max(
            0.0,
            blended_raw_points * player.starter_probability * status_factor * fixture_factor,
        )

        mv_millions = player.market_value / 1_000_000.0
        points_per_million = expected_points / mv_millions if mv_millions > 0 else 0.0
        value_score = points_per_million * self.config.efficiency_weight

        # Daily market-value trend contributes trading upside (capped to prevent outliers)
        momentum_score = max(
            -15.0,
            min(25.0, (player.market_value_trend / 100_000.0) * self.config.trend_score_per_100k),
        )

        # Risk penalty for non-guaranteed starters or injury/suspension flags
        risk_penalty = (1.0 - player.starter_probability) * self.config.uncertainty_penalty_weight
        if player.status is PlayerStatus.QUESTIONABLE:
            risk_penalty += 12.0
        elif player.status in (PlayerStatus.INJURED, PlayerStatus.SUSPENDED):
            risk_penalty += 40.0

        total_score = expected_points + value_score + momentum_score - risk_penalty

        # Fair value blends points-based valuation and current market value + 5-day trend
        points_fair_value = expected_points * self.config.eur_per_expected_point
        trend_adjustment = player.market_value_trend * 5
        if player.status in (PlayerStatus.INJURED, PlayerStatus.SUSPENDED):
            fair_value_eur = max(500_000, round(player.market_value * 0.85))
        else:
            fair_value_eur = max(
                500_000,
                round(0.60 * points_fair_value + 0.40 * player.market_value + trend_adjustment),
            )

        if player.status in (PlayerStatus.INJURED, PlayerStatus.SUSPENDED):
            recommendation = Recommendation.AVOID
        elif total_score >= self.config.strong_buy_threshold and fair_value_eur >= player.market_value:
            recommendation = Recommendation.STRONG_BUY
        elif total_score >= self.config.buy_threshold:
            recommendation = Recommendation.BUY
        elif total_score >= self.config.hold_threshold:
            recommendation = Recommendation.HOLD
        else:
            recommendation = Recommendation.AVOID

        return PlayerScore(
            player_id=player.player_id,
            expected_points=round(expected_points, 2),
            value_score=round(value_score, 2),
            momentum_score=round(momentum_score, 2),
            risk_penalty=round(risk_penalty, 2),
            total_score=round(total_score, 2),
            fair_value_eur=fair_value_eur,
            recommendation=recommendation,
            scored_at=scored_at if scored_at is not None else player.updated_at,
        )

    def score_players(
        self,
        players: Sequence[PlayerInfo],
        scored_at: datetime | None = None,
    ) -> dict[str, PlayerScore]:
        """Score a sequence of players keyed by ``player_id``."""
        return {
            player.player_id: self.score_player(player, scored_at=scored_at)
            for player in players
        }
