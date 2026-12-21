"""High-signal Kickbase alert detection with deduplication."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

from src.alerts.models import AlertKind, AlertMessage, AlertSeverity
from src.ingest.models import MarketListing, PlayerInfo, PlayerScore, Recommendation
from src.ledger.models import ManagerState
from src.optimizer.bid_estimator import MarketBidForecast
from src.optimizer.squad_optimizer import TransferPlan


@dataclass(frozen=True)
class AlertConfig:
    """Thresholds controlling when alerts are emitted."""

    deadline_urgent_hours: float = 4.0
    min_points_gain_alert: float = 15.0
    min_value_score_for_alert: float = 70.0


def _make_alert_id(dedup_key: str, created_at: datetime) -> str:
    digest = hashlib.sha256(f"{dedup_key}|{created_at.isoformat()}".encode()).hexdigest()
    return f"alrt_{digest[:12]}"


class AlertDetector:
    """Evaluates ledger, market forecasts, and squad plans to generate alerts."""

    def __init__(self, config: AlertConfig | None = None) -> None:
        self.config = config if config is not None else AlertConfig()

    def detect_alerts(
        self,
        *,
        league_id: str,
        self_manager_id: str,
        manager_states: Mapping[str, ManagerState],
        listings: Sequence[MarketListing],
        players: Mapping[str, PlayerInfo],
        player_scores: Mapping[str, PlayerScore],
        bid_forecasts: Mapping[str, MarketBidForecast],
        transfer_plan: TransferPlan | None,
        now: datetime,
        seen_dedup_keys: set[str] | None = None,
    ) -> list[AlertMessage]:
        """Generate deduplicated, prioritized alerts for the current market state."""
        seen = set(seen_dedup_keys) if seen_dedup_keys is not None else set()
        alerts: list[AlertMessage] = []

        def _add(
            *,
            kind: AlertKind,
            severity: AlertSeverity,
            title: str,
            body: str,
            dedup_key: str,
            player_id: str | None = None,
            manager_id: str | None = None,
            recommended_bid: int | None = None,
        ) -> None:
            if dedup_key in seen:
                return
            seen.add(dedup_key)
            alerts.append(
                AlertMessage(
                    alert_id=_make_alert_id(dedup_key, now),
                    league_id=league_id,
                    kind=kind,
                    severity=severity,
                    title=title,
                    body=body,
                    dedup_key=dedup_key,
                    created_at=now,
                    player_id=player_id,
                    manager_id=manager_id,
                    recommended_bid=recommended_bid,
                )
            )

        # 1. Own negative cash warning before kickoff
        self_state = manager_states.get(self_manager_id)
        if self_state is not None and self_state.cash_mid < 0:
            deficit = abs(self_state.cash_mid)
            sell_hint = ""
            if transfer_plan is not None and transfer_plan.sells:
                names = ", ".join(
                    f"{a.player_name} (~{a.expected_price:,} EUR)" for a in transfer_plan.sells
                )
                sell_hint = f" Vorgeschlagene Verkäufe: {names}."
            _add(
                kind=AlertKind.NEGATIVE_CASH_WARNING,
                severity=AlertSeverity.URGENT,
                title=f"Negativer Kontostand: -{deficit:,} EUR vor Anpfiff",
                body=(
                    f"Aktueller Kontostand ({self_state.name}): {self_state.cash_mid:,} EUR. "
                    f"Zum Anpfiff müssen mindestens {deficit:,} EUR ausgeglichen werden.{sell_hint}"
                ),
                dedup_key=f"neg_cash:{self_manager_id}:{now.date().isoformat()}",
                manager_id=self_manager_id,
            )

        # 2. Market listing opportunities & low-competition windows
        for listing in listings:
            player = players.get(listing.player_id)
            score = player_scores.get(listing.player_id)
            forecast = bid_forecasts.get(listing.player_id)
            if player is None or score is None or forecast is None:
                continue

            hours_left = listing.hours_to_expiry(now=now)

            if forecast.should_bid and score.total_score >= self.config.min_value_score_for_alert:
                if hours_left is not None and hours_left <= self.config.deadline_urgent_hours:
                    _add(
                        kind=AlertKind.DEADLINE_OPPORTUNITY,
                        severity=AlertSeverity.URGENT,
                        title=(
                            f"Deadline ({hours_left:.1f}h): {player.full_name} "
                            f"({player.position.value}) - Gebot {forecast.recommended_bid_safe:,} EUR"
                        ),
                        body=(
                            f"{score.recommendation.value} (Score {score.total_score:.1f}, "
                            f"xPts {score.expected_points:.1f}). "
                            f"Safe Bid: {forecast.recommended_bid_safe:,} EUR "
                            f"(Win-Prob {forecast.win_probability_at_safe:.0%}), "
                            f"Aggressive: {forecast.recommended_bid_aggressive:,} EUR. "
                            f"{forecast.reasoning}"
                        ),
                        dedup_key=f"deadline:{listing.player_id}:{listing.captured_at.date().isoformat()}",
                        player_id=listing.player_id,
                        recommended_bid=forecast.recommended_bid_safe,
                    )
                else:
                    _add(
                        kind=AlertKind.VALUE_TARGET,
                        severity=AlertSeverity.OPPORTUNITY,
                        title=(
                            f"Kaufziel: {player.full_name} ({player.position.value}) "
                            f"- Safe Bid {forecast.recommended_bid_safe:,} EUR"
                        ),
                        body=(
                            f"{score.recommendation.value} | MV {listing.market_value:,} EUR | "
                            f"Fair Value {score.fair_value_eur:,} EUR | "
                            f"xPts {score.expected_points:.1f} | "
                            f"Win-Prob {forecast.win_probability_at_safe:.0%}. "
                            f"{forecast.reasoning}"
                        ),
                        dedup_key=f"value:{listing.player_id}:{listing.captured_at.date().isoformat()}",
                        player_id=listing.player_id,
                        recommended_bid=forecast.recommended_bid_safe,
                    )

            # Low-cash rival window on a STRONG_BUY listing
            if (
                forecast.should_bid
                and score.recommendation is Recommendation.STRONG_BUY
                and forecast.top_rival_id is None
            ):
                _add(
                    kind=AlertKind.RIVAL_LOW_CASH,
                    severity=AlertSeverity.OPPORTUNITY,
                    title=f"Gegner ohne Kaufkraft für {player.full_name}!",
                    body=(
                        f"Kein Liga-Gegner kann aktuell den Startpreis ({listing.asking_price:,} EUR) "
                        f"für {player.full_name} realistisch überbieten. "
                        f"Gebot nahe Marktwert ({forecast.recommended_bid_safe:,} EUR) aussichtsreich."
                    ),
                    dedup_key=f"low_cash:{listing.player_id}:{listing.captured_at.date().isoformat()}",
                    player_id=listing.player_id,
                    recommended_bid=forecast.recommended_bid_safe,
                )

        # 3. Squad optimization upgrade summary
        if (
            transfer_plan is not None
            and transfer_plan.buys
            and transfer_plan.points_gain >= self.config.min_points_gain_alert
        ):
            buy_str = ", ".join(
                f"{b.player_name} ({b.expected_price:,} EUR)" for b in transfer_plan.buys
            )
            sell_str = (
                ", ".join(f"{s.player_name} (+{s.expected_price:,} EUR)" for s in transfer_plan.sells)
                if transfer_plan.sells
                else "keine"
            )
            _add(
                kind=AlertKind.SQUAD_UPGRADE,
                severity=AlertSeverity.OPPORTUNITY,
                title=(
                    f"Kader-Upgrade: +{transfer_plan.points_gain:.1f} xPts "
                    f"(Formation {transfer_plan.formation})"
                ),
                body=(
                    f"Kaufen: {buy_str} | Verkaufen: {sell_str} | "
                    f"Progn. Kontostand: {transfer_plan.projected_cash_after:,} EUR."
                ),
                dedup_key=(
                    "upgrade:"
                    + ",".join(sorted(b.player_id for b in transfer_plan.buys))
                    + ":"
                    + now.date().isoformat()
                ),
            )

        # Order URGENT -> OPPORTUNITY -> INFO
        severity_rank = {
            AlertSeverity.URGENT: 0,
            AlertSeverity.OPPORTUNITY: 1,
            AlertSeverity.INFO: 2,
        }
        alerts.sort(key=lambda a: (severity_rank[a.severity], a.kind.value, a.title))
        return alerts
