"""Exact discrete lineup and buy/sell squad optimizer for Kickbase formations."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from itertools import combinations
from typing import Literal

from src.ingest.models import PlayerInfo, PlayerScore
from src.ledger.models import Position
from src.optimizer.bid_estimator import MarketBidForecast

VALID_FORMATIONS: dict[str, dict[Position, int]] = {
    "3-4-3": {Position.GK: 1, Position.DEF: 3, Position.MID: 4, Position.FWD: 3},
    "3-5-2": {Position.GK: 1, Position.DEF: 3, Position.MID: 5, Position.FWD: 2},
    "4-4-2": {Position.GK: 1, Position.DEF: 4, Position.MID: 4, Position.FWD: 2},
    "4-3-3": {Position.GK: 1, Position.DEF: 4, Position.MID: 3, Position.FWD: 3},
    "4-5-1": {Position.GK: 1, Position.DEF: 4, Position.MID: 5, Position.FWD: 1},
    "5-3-2": {Position.GK: 1, Position.DEF: 5, Position.MID: 3, Position.FWD: 2},
    "5-4-1": {Position.GK: 1, Position.DEF: 5, Position.MID: 4, Position.FWD: 1},
}


@dataclass(frozen=True)
class LineupRecommendation:
    """Optimal legal Kickbase Starting XI for a squad."""

    formation: str
    starting_xi: list[str]
    bench: list[str]
    expected_points: float


@dataclass(frozen=True)
class TransferAction:
    """Single recommended buy or sell action (decision support only, never auto-executed)."""

    player_id: str
    player_name: str
    action: Literal["BUY", "SELL"]
    expected_price: int
    expected_points: float
    reason: str


@dataclass(frozen=True)
class TransferPlan:
    """Optimal buy/sell recommendation plan respecting formations and cash constraints."""

    formation: str
    starting_xi: list[str]
    buys: list[TransferAction]
    sells: list[TransferAction]
    baseline_points: float
    projected_points: float
    points_gain: float
    starting_cash: int
    projected_cash_after: int
    is_kickoff_compliant: bool
    notes: list[str]


class SquadOptimizer:
    """Finds optimal Kickbase formations and cash-compliant transfer combinations."""

    def __init__(self, sale_discount: float = 0.01) -> None:
        if not (0.0 <= sale_discount < 0.25):
            raise ValueError("sale_discount must be in [0.0, 0.25)")
        self.sale_discount = sale_discount

    def optimize_lineup(
        self,
        squad_players: Sequence[PlayerInfo],
        player_scores: Mapping[str, PlayerScore],
    ) -> LineupRecommendation:
        """Select the highest expected-points legal 11-player Kickbase formation."""
        by_position: dict[Position, list[tuple[float, PlayerInfo]]] = defaultdict(list)
        for player in squad_players:
            score = player_scores.get(player.player_id)
            exp_pts = score.expected_points if score is not None else player.avg_points
            by_position[player.position].append((exp_pts, player))

        for pos_list in by_position.values():
            pos_list.sort(key=lambda item: (-item[0], -item[1].market_value, item[1].player_id))

        best_formation: str | None = None
        best_xi: list[str] = []
        best_points = -1.0

        for formation_name, requirements in VALID_FORMATIONS.items():
            if any(len(by_position[pos]) < count for pos, count in requirements.items()):
                continue
            chosen: list[str] = []
            total_pts = 0.0
            for pos in (Position.GK, Position.DEF, Position.MID, Position.FWD):
                need = requirements[pos]
                for pts, player in by_position[pos][:need]:
                    chosen.append(player.player_id)
                    total_pts += pts
            if total_pts > best_points:
                best_points = total_pts
                best_formation = formation_name
                best_xi = chosen

        if best_formation is None:
            raise ValueError("Squad cannot form any legal 11-player Kickbase formation")

        xi_set = set(best_xi)
        bench = [p.player_id for p in squad_players if p.player_id not in xi_set]
        return LineupRecommendation(
            formation=best_formation,
            starting_xi=best_xi,
            bench=bench,
            expected_points=round(best_points, 2),
        )

    def _safe_lineup(
        self,
        squad_players: Sequence[PlayerInfo],
        player_scores: Mapping[str, PlayerScore],
    ) -> LineupRecommendation | None:
        try:
            return self.optimize_lineup(squad_players, player_scores)
        except ValueError:
            return None

    def _conservative_sale_value(self, player: PlayerInfo) -> int:
        return round(player.market_value * (1.0 - self.sale_discount))

    def optimize_transfers(
        self,
        current_squad: Sequence[PlayerInfo],
        current_cash: int,
        market_candidates: Sequence[PlayerInfo],
        player_scores: Mapping[str, PlayerScore],
        bid_forecasts: Mapping[str, MarketBidForecast],
        *,
        max_buys: int = 2,
        max_sells: int = 3,
        max_market_pool: int = 8,
        require_non_negative_cash: bool = True,
    ) -> TransferPlan:
        """Compute the globally optimal buy/sell combination for expected Starting XI points.

        Uses exact combinatorial search over top-ranked market targets and squad
        sell candidates while guaranteeing a legal 11-player formation and
        (when ``require_non_negative_cash=True``) ``projected_cash_after >= 0``.
        """
        current_by_id = {p.player_id: p for p in current_squad}
        baseline_lineup = self._safe_lineup(current_squad, player_scores)
        baseline_points = baseline_lineup.expected_points if baseline_lineup is not None else 0.0

        # Filter & rank candidate buys (exclude players already in squad)
        ranked_buys: list[tuple[PlayerInfo, int, float]] = []
        for candidate in market_candidates:
            if candidate.player_id in current_by_id:
                continue
            forecast = bid_forecasts.get(candidate.player_id)
            score = player_scores.get(candidate.player_id)
            exp_pts = score.expected_points if score is not None else candidate.avg_points
            if forecast is not None:
                if not forecast.should_bid:
                    continue
                buy_cost = forecast.recommended_bid_safe
            else:
                buy_cost = candidate.market_value
            if exp_pts <= 0.0:
                continue
            ranked_buys.append((candidate, buy_cost, exp_pts))

        ranked_buys.sort(key=lambda item: (-item[2], item[1], item[0].player_id))
        buy_pool = ranked_buys[:max_market_pool]

        # Candidate sells: rank by lowest expected points (most expendable first),
        # keep pool bounded for fast exact search while preserving all bench + weak starters.
        sell_pool_scored = sorted(
            current_squad,
            key=lambda p: (
                player_scores[p.player_id].expected_points
                if p.player_id in player_scores
                else p.avg_points,
                -p.market_value,
                p.player_id,
            ),
        )
        sell_pool = sell_pool_scored[: min(len(sell_pool_scored), 10)]

        # Precompute sell combinations up to max_sells
        sell_combos: list[tuple[PlayerInfo, ...]] = [()]
        for k in range(1, min(max_sells, len(sell_pool)) + 1):
            sell_combos.extend(combinations(sell_pool, k))

        buy_combos: list[tuple[tuple[PlayerInfo, int, float], ...]] = [()]
        for k in range(1, min(max_buys, len(buy_pool)) + 1):
            buy_combos.extend(combinations(buy_pool, k))

        best_key: tuple[int, float, int, float, int] | None = None
        best_result: tuple[
            LineupRecommendation,
            tuple[tuple[PlayerInfo, int, float], ...],
            tuple[PlayerInfo, ...],
            int,
        ] | None = None

        for buys in buy_combos:
            buy_cost_total = sum(cost for _, cost, _ in buys)
            buy_players = [player for player, _, _ in buys]

            for sells in sell_combos:
                sell_proceeds_total = sum(self._conservative_sale_value(p) for p in sells)
                cash_after = current_cash - buy_cost_total + sell_proceeds_total

                if require_non_negative_cash and cash_after < 0:
                    continue

                sell_ids = {p.player_id for p in sells}
                new_squad = [p for p in current_squad if p.player_id not in sell_ids]
                new_squad.extend(buy_players)

                lineup = self._safe_lineup(new_squad, player_scores)
                if lineup is None:
                    continue

                # Objective:
                # 1. Kickoff compliance (cash_after >= 0)
                # 2. Maximize Starting XI expected points
                # 3. Prefer fewer trades on ties
                # 4. Preserve stronger bench depth (total squad expected points)
                # 5. Prefer higher remaining cash on ties
                compliant_flag = 1 if cash_after >= 0 else 0
                num_trades = len(buys) + len(sells)
                total_squad_pts = sum(
                    player_scores[p.player_id].expected_points
                    if p.player_id in player_scores
                    else p.avg_points
                    for p in new_squad
                )
                candidate_key = (
                    compliant_flag,
                    round(lineup.expected_points, 4),
                    -num_trades,
                    round(total_squad_pts, 4),
                    cash_after,
                )

                if best_key is None or candidate_key > best_key:
                    best_key = candidate_key
                    best_result = (lineup, buys, sells, cash_after)

        if best_result is None:
            notes = [
                "No legal 11-player transfer combination satisfies the cash constraint."
            ]
            fallback_formation = baseline_lineup.formation if baseline_lineup else "NONE"
            fallback_xi = baseline_lineup.starting_xi if baseline_lineup else []
            return TransferPlan(
                formation=fallback_formation,
                starting_xi=fallback_xi,
                buys=[],
                sells=[],
                baseline_points=baseline_points,
                projected_points=baseline_points,
                points_gain=0.0,
                starting_cash=current_cash,
                projected_cash_after=current_cash,
                is_kickoff_compliant=current_cash >= 0,
                notes=notes,
            )

        best_lineup, chosen_buys, chosen_sells, projected_cash = best_result

        buy_actions = [
            TransferAction(
                player_id=player.player_id,
                player_name=player.full_name,
                action="BUY",
                expected_price=cost,
                expected_points=round(exp_pts, 2),
                reason=(
                    bid_forecasts[player.player_id].reasoning
                    if player.player_id in bid_forecasts
                    else "High expected points upgrade."
                ),
            )
            for player, cost, exp_pts in chosen_buys
        ]
        sell_actions = [
            TransferAction(
                player_id=player.player_id,
                player_name=player.full_name,
                action="SELL",
                expected_price=self._conservative_sale_value(player),
                expected_points=round(
                    player_scores[player.player_id].expected_points
                    if player.player_id in player_scores
                    else player.avg_points,
                    2,
                ),
                reason=(
                    "Raises cash for kickoff compliance / squad upgrade "
                    f"(conservative sale at -{self.sale_discount:.0%} MV)."
                ),
            )
            for player in chosen_sells
        ]

        notes: list[str] = []
        if current_cash < 0 and projected_cash >= 0:
            notes.append(
                f"Resolves negative balance ({current_cash:,} EUR -> {projected_cash:,} EUR) "
                "before matchday kickoff."
            )
        if not buy_actions and not sell_actions:
            notes.append("Current squad is already optimal under the active constraints.")

        points_gain = round(best_lineup.expected_points - baseline_points, 2)
        return TransferPlan(
            formation=best_lineup.formation,
            starting_xi=best_lineup.starting_xi,
            buys=buy_actions,
            sells=sell_actions,
            baseline_points=round(baseline_points, 2),
            projected_points=round(best_lineup.expected_points, 2),
            points_gain=points_gain,
            starting_cash=current_cash,
            projected_cash_after=projected_cash,
            is_kickoff_compliant=projected_cash >= 0,
            notes=notes,
        )
