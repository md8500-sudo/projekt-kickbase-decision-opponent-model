"""End-to-end decision-support pipeline combining all Kickbase bot modules."""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass

from src.alerts.detector import AlertConfig, AlertDetector
from src.alerts.models import AlertMessage
from src.alerts.notifier import Notifier
from src.config import LeagueConfig
from src.db.database import (
    append_drift_audit_log,
    insert_market_snapshot,
    insert_matchday_reward,
    insert_transfer_event,
    load_alert_dedup_keys,
    record_alert_log,
    save_bidder_profile,
    save_manager_state,
    save_player_score,
    upsert_league,
    upsert_manager,
    upsert_player,
)
from src.ingest.models import PlayerScore
from src.ingest.provider import KickbaseDataProvider, LeagueSnapshotBundle
from src.ingest.scoring import PlayerScorer, ScoringConfig
from src.ledger.bidder_profiler import BidderProfiler
from src.ledger.cash_ledger import CashLedger
from src.ledger.models import BidderProfile, ManagerState, Position
from src.optimizer.bid_estimator import MarketBidForecast, OpponentBidEstimator
from src.optimizer.squad_optimizer import SquadOptimizer, TransferPlan


@dataclass(frozen=True)
class ManagerSeed:
    """Initial manager registration data for starting a league ledger."""

    manager_id: str
    name: str
    initial_cash: int
    initial_squad_value: int = 0
    is_self: bool = False


@dataclass(frozen=True)
class PipelineReport:
    """Structured result returned by a single decision-bot pipeline run."""

    league_id: str
    self_manager_id: str
    manager_states: dict[str, ManagerState]
    bidder_profiles: dict[str, BidderProfile]
    player_scores: dict[str, PlayerScore]
    bid_forecasts: dict[str, MarketBidForecast]
    transfer_plan: TransferPlan | None
    alerts: list[AlertMessage]
    dispatched_count: int


class DecisionBotPipeline:
    """Coordinates ingestion, opponent modeling, optimization, and alerting."""

    def __init__(
        self,
        config: LeagueConfig,
        conn: sqlite3.Connection,
        *,
        scoring_config: ScoringConfig | None = None,
        alert_config: AlertConfig | None = None,
        bid_increment_eur: int = 100_000,
    ) -> None:
        self.config = config
        self.conn = conn
        self.scorer = PlayerScorer(scoring_config)
        self.profiler = BidderProfiler(config)
        self.bid_estimator = OpponentBidEstimator(
            config,
            bid_increment_eur=bid_increment_eur,
        )
        self.squad_optimizer = SquadOptimizer(
            sale_discount=config.kickbase_sale_variance_low,
        )
        self.alert_detector = AlertDetector(alert_config)

    def run_from_provider(
        self,
        provider: KickbaseDataProvider,
        managers: Sequence[ManagerSeed],
        *,
        self_manager_id: str,
        notifier: Notifier | None = None,
    ) -> PipelineReport:
        """Fetch a snapshot via ``provider`` and execute the full analysis pipeline."""
        bundle = provider.fetch_snapshot(self.config.league_id)
        return self.run_bundle(
            bundle=bundle,
            managers=managers,
            self_manager_id=self_manager_id,
            notifier=notifier,
        )

    def run_bundle(
        self,
        bundle: LeagueSnapshotBundle,
        managers: Sequence[ManagerSeed],
        *,
        self_manager_id: str,
        notifier: Notifier | None = None,
    ) -> PipelineReport:
        """Execute all milestones end-to-end on a ``LeagueSnapshotBundle``."""
        if bundle.league_id != self.config.league_id:
            raise ValueError(
                f"Bundle league_id '{bundle.league_id}' != config '{self.config.league_id}'"
            )

        # 1. Persist league, managers, players, market listings, transfers, rewards
        upsert_league(self.conn, self.config)
        ledger = CashLedger(self.config)
        for seed in managers:
            upsert_manager(
                self.conn,
                league_id=self.config.league_id,
                manager_id=seed.manager_id,
                name=seed.name,
                initial_cash=seed.initial_cash,
                is_self=seed.is_self,
            )
            ledger.init_manager(
                manager_id=seed.manager_id,
                name=seed.name,
                initial_cash=seed.initial_cash,
                squad_value=seed.initial_squad_value,
            )

        players_by_id = {p.player_id: p for p in bundle.players}
        for player in bundle.players:
            upsert_player(self.conn, player)
        for listing in bundle.market_listings:
            insert_market_snapshot(self.conn, listing)
        for transfer in bundle.transfers:
            insert_transfer_event(self.conn, transfer)
        for reward in bundle.rewards:
            insert_matchday_reward(self.conn, reward, self.config)

        # 2. Build bidder profiles & replay shadow cash ledger
        manager_ids = [seed.manager_id for seed in managers]
        bidder_profiles = self.profiler.build_all_profiles(
            league_id=self.config.league_id,
            events=bundle.transfers,
            manager_ids=manager_ids,
            updated_at=bundle.captured_at,
        )
        manager_states = ledger.apply_events(
            transfers=bundle.transfers,
            rewards=bundle.rewards,
            profiles=bidder_profiles,
        )

        for state in manager_states.values():
            save_manager_state(self.conn, state)
            for adj in state.drift_history:
                append_drift_audit_log(self.conn, state, adj)
        for profile in bidder_profiles.values():
            save_bidder_profile(self.conn, profile)

        # 3. Score all players
        player_scores = self.scorer.score_players(bundle.players, scored_at=bundle.captured_at)
        for score in player_scores.values():
            save_player_score(self.conn, score)

        # 4. Simulate opponent bids for every active market listing
        rival_roster_positions: dict[str, list[Position]] = {}
        for mgr_id, roster_pids in bundle.manager_rosters.items():
            rival_roster_positions[mgr_id] = [
                players_by_id[pid].position
                for pid in roster_pids
                if pid in players_by_id
            ]

        bid_forecasts: dict[str, MarketBidForecast] = {}
        market_players = []
        for listing in bundle.market_listings:
            player = players_by_id.get(listing.player_id)
            score = player_scores.get(listing.player_id)
            if player is None or score is None:
                continue
            forecast = self.bid_estimator.forecast_listing(
                listing=listing,
                player=player,
                player_score=score,
                manager_states=manager_states,
                bidder_profiles=bidder_profiles,
                self_manager_id=self_manager_id,
                rival_roster_positions=rival_roster_positions,
                now=bundle.captured_at,
            )
            bid_forecasts[listing.player_id] = forecast
            market_players.append(player)

        # 5. Optimize own squad transfers & Starting XI (if own roster is known)
        transfer_plan: TransferPlan | None = None
        own_roster_ids = bundle.manager_rosters.get(self_manager_id, [])
        own_squad = [players_by_id[pid] for pid in own_roster_ids if pid in players_by_id]
        self_state = manager_states.get(self_manager_id)
        if own_squad and self_state is not None:
            transfer_plan = self.squad_optimizer.optimize_transfers(
                current_squad=own_squad,
                current_cash=self_state.cash_mid,
                market_candidates=market_players,
                player_scores=player_scores,
                bid_forecasts=bid_forecasts,
            )

        # 6. Detect deduplicated alerts & dispatch via notifier
        seen_keys = load_alert_dedup_keys(self.conn, self.config.league_id)
        alerts = self.alert_detector.detect_alerts(
            league_id=self.config.league_id,
            self_manager_id=self_manager_id,
            manager_states=manager_states,
            listings=bundle.market_listings,
            players=players_by_id,
            player_scores=player_scores,
            bid_forecasts=bid_forecasts,
            transfer_plan=transfer_plan,
            now=bundle.captured_at,
            seen_dedup_keys=seen_keys,
        )

        dispatched = 0
        if alerts:
            if notifier is not None:
                dispatched = notifier.send(alerts)
            for alert in alerts:
                record_alert_log(
                    self.conn,
                    alert_id=alert.alert_id,
                    league_id=alert.league_id,
                    kind=alert.kind.value,
                    severity=alert.severity.value,
                    title=alert.title,
                    body=alert.body,
                    dedup_key=alert.dedup_key,
                    created_at=alert.created_at,
                    player_id=alert.player_id,
                    manager_id=alert.manager_id,
                    recommended_bid=alert.recommended_bid,
                )

        return PipelineReport(
            league_id=self.config.league_id,
            self_manager_id=self_manager_id,
            manager_states=manager_states,
            bidder_profiles=bidder_profiles,
            player_scores=player_scores,
            bid_forecasts=bid_forecasts,
            transfer_plan=transfer_plan,
            alerts=alerts,
            dispatched_count=dispatched,
        )
