"""Shadow cash ledger engine with interval propagation and drift correction."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime

from src.config import LeagueConfig
from src.ledger.models import (
    BidderProfile,
    DriftAdjustment,
    ManagerState,
    MatchdayReward,
    TransferEvent,
    TransferType,
)


class UnknownManagerError(KeyError):
    """Raised when an event references a manager not initialized in the ledger."""


class CashLedger:
    """Tracks ``(cash_low, cash_mid, cash_high)`` intervals for all managers in a league."""

    def __init__(self, config: LeagueConfig) -> None:
        self.config = config
        self._states: dict[str, ManagerState] = {}

    def init_manager(
        self,
        manager_id: str,
        name: str,
        initial_cash: int | None = None,
        squad_value: int = 0,
        as_of: datetime | None = None,
    ) -> ManagerState:
        """Register a manager with exact initial cash (zero initial spread)."""
        starting_cash = (
            self.config.starting_budget if initial_cash is None else initial_cash
        )
        state = ManagerState(
            manager_id=manager_id,
            league_id=self.config.league_id,
            name=name,
            cash_low=starting_cash,
            cash_mid=starting_cash,
            cash_high=starting_cash,
            squad_value=squad_value,
            transfer_count=0,
            drift_correction_total=0,
            last_updated=as_of,
        )
        self._states[manager_id] = state
        return state

    def get_state(self, manager_id: str) -> ManagerState:
        """Return the current ``ManagerState`` for ``manager_id``."""
        try:
            return self._states[manager_id]
        except KeyError as exc:
            raise UnknownManagerError(f"Manager not found in ledger: {manager_id}") from exc

    def get_all_states(self) -> dict[str, ManagerState]:
        """Return a shallow mapping of all tracked manager states."""
        return dict(self._states)

    def _estimate_unknown_buy_costs(
        self,
        market_value: int,
        buyer_profile: BidderProfile | None,
    ) -> tuple[int, int, int]:
        """Return ``(cost_low, cost_mid, cost_high)`` when a buy price is unobserved."""
        if (
            buyer_profile is not None
            and buyer_profile.sample_size >= self.config.min_profile_samples
        ):
            overpay_mid = buyer_profile.avg_overpay_pct
            spread = max(buyer_profile.std_overpay_pct, 0.02)
            overpay_low = max(-0.05, overpay_mid - spread)
            overpay_high = max(overpay_mid, overpay_mid + spread)
        else:
            overpay_low = self.config.unknown_buy_overpay_low
            overpay_mid = self.config.unknown_buy_overpay_mid
            overpay_high = self.config.unknown_buy_overpay_high

        cost_low = round(market_value * (1.0 + overpay_low))
        cost_mid = round(market_value * (1.0 + overpay_mid))
        cost_high = round(market_value * (1.0 + overpay_high))
        return (cost_low, cost_mid, cost_high)

    def _estimate_market_sale_proceeds(self, market_value: int) -> tuple[int, int, int]:
        """Return ``(proceeds_low, proceeds_mid, proceeds_high)`` for a Kickbase sale."""
        proceeds_low = round(market_value * (1.0 - self.config.kickbase_sale_variance_low))
        proceeds_mid = round(market_value * (1.0 + self.config.kickbase_sale_variance_mid))
        proceeds_high = round(market_value * (1.0 + self.config.kickbase_sale_variance_high))
        return (proceeds_low, proceeds_mid, proceeds_high)

    def _apply_floor_correction(
        self,
        state: ManagerState,
        floor_cash: int,
        occurred_at: datetime,
        reason: str,
        source_ref: str,
    ) -> DriftAdjustment | None:
        """Clamp cash interval bounds upward to ``floor_cash`` if below the constraint."""
        old_low, old_mid, old_high = state.cash_low, state.cash_mid, state.cash_high
        new_low = max(old_low, floor_cash)
        new_mid = max(old_mid, new_low)
        new_high = max(old_high, new_mid)

        delta_low = new_low - old_low
        delta_mid = new_mid - old_mid
        delta_high = new_high - old_high

        if delta_low == 0 and delta_mid == 0 and delta_high == 0:
            return None

        state.cash_low = new_low
        state.cash_mid = new_mid
        state.cash_high = new_high
        state.drift_correction_total += delta_mid

        adjustment = DriftAdjustment(
            occurred_at=occurred_at,
            reason=reason,
            delta_low=delta_low,
            delta_mid=delta_mid,
            delta_high=delta_high,
            source_ref=source_ref,
        )
        state.drift_history.append(adjustment)
        return adjustment

    def _apply_solvency_check(
        self,
        state: ManagerState,
        occurred_at: datetime,
        source_ref: str,
    ) -> DriftAdjustment | None:
        """Enforce Kickbase's maximum negative balance constraint after a purchase."""
        if not self.config.enable_solvency_drift_correction or state.squad_value <= 0:
            return None
        min_allowed_cash = -int(state.squad_value * self.config.max_debt_ratio)
        return self._apply_floor_correction(
            state=state,
            floor_cash=min_allowed_cash,
            occurred_at=occurred_at,
            reason="solvency_credit_limit",
            source_ref=source_ref,
        )

    def apply_transfer(
        self,
        event: TransferEvent,
        buyer_profile: BidderProfile | None = None,
    ) -> list[ManagerState]:
        """Update affected manager state(s) for a single ``TransferEvent``."""
        if event.league_id != self.config.league_id:
            raise ValueError(
                f"TransferEvent league_id '{event.league_id}' does not match "
                f"ledger league_id '{self.config.league_id}'"
            )

        updated: list[ManagerState] = []

        if event.transfer_type is TransferType.BUY_FROM_MARKET:
            assert event.buyer_id is not None
            buyer = self.get_state(event.buyer_id)
            if event.price is not None:
                cost_low = cost_mid = cost_high = event.price
            else:
                cost_low, cost_mid, cost_high = self._estimate_unknown_buy_costs(
                    event.market_value,
                    buyer_profile,
                )

            # Higher cost leaves less cash -> cross-subtract bounds
            buyer.cash_low -= cost_high
            buyer.cash_mid -= cost_mid
            buyer.cash_high -= cost_low

            if event.buyer_squad_value_before is not None:
                buyer.squad_value = event.buyer_squad_value_before + event.market_value
            else:
                buyer.squad_value += event.market_value

            buyer.transfer_count += 1
            buyer.last_updated = event.occurred_at
            self._apply_solvency_check(buyer, event.occurred_at, event.event_id)
            updated.append(buyer)

        elif event.transfer_type is TransferType.SELL_TO_MARKET:
            assert event.seller_id is not None
            seller = self.get_state(event.seller_id)
            if event.price is not None:
                proceeds_low = proceeds_mid = proceeds_high = event.price
            else:
                proceeds_low, proceeds_mid, proceeds_high = self._estimate_market_sale_proceeds(
                    event.market_value
                )

            seller.cash_low += proceeds_low
            seller.cash_mid += proceeds_mid
            seller.cash_high += proceeds_high

            if event.seller_squad_value_before is not None:
                seller.squad_value = max(0, event.seller_squad_value_before - event.market_value)
            else:
                seller.squad_value = max(0, seller.squad_value - event.market_value)

            seller.transfer_count += 1
            seller.last_updated = event.occurred_at
            updated.append(seller)

        elif event.transfer_type is TransferType.MANAGER_TO_MANAGER:
            assert event.buyer_id is not None and event.seller_id is not None
            buyer = self.get_state(event.buyer_id)
            seller = self.get_state(event.seller_id)

            if event.price is not None:
                cost_low = cost_mid = cost_high = event.price
            else:
                cost_low, cost_mid, cost_high = self._estimate_unknown_buy_costs(
                    event.market_value,
                    buyer_profile,
                )

            # Debit buyer (higher cost -> lower cash)
            buyer.cash_low -= cost_high
            buyer.cash_mid -= cost_mid
            buyer.cash_high -= cost_low
            if event.buyer_squad_value_before is not None:
                buyer.squad_value = event.buyer_squad_value_before + event.market_value
            else:
                buyer.squad_value += event.market_value
            buyer.transfer_count += 1
            buyer.last_updated = event.occurred_at
            self._apply_solvency_check(buyer, event.occurred_at, event.event_id)

            # Credit seller (higher price -> higher cash)
            seller.cash_low += cost_low
            seller.cash_mid += cost_mid
            seller.cash_high += cost_high
            if event.seller_squad_value_before is not None:
                seller.squad_value = max(0, event.seller_squad_value_before - event.market_value)
            else:
                seller.squad_value = max(0, seller.squad_value - event.market_value)
            seller.transfer_count += 1
            seller.last_updated = event.occurred_at

            updated.extend([buyer, seller])

        return updated

    def apply_matchday_reward(self, reward: MatchdayReward) -> ManagerState:
        """Apply kickoff drift correction (if eligible) and credit matchday payout."""
        if reward.league_id != self.config.league_id:
            raise ValueError(
                f"MatchdayReward league_id '{reward.league_id}' does not match "
                f"ledger league_id '{self.config.league_id}'"
            )

        state = self.get_state(reward.manager_id)

        # Anchor: scoring points on a matchday requires non-negative cash at kickoff.
        if reward.had_positive_cash_at_kickoff:
            self._apply_floor_correction(
                state=state,
                floor_cash=0,
                occurred_at=reward.awarded_at,
                reason="kickoff_non_negative",
                source_ref=reward.reward_id,
            )

        points_bonus = (
            reward.explicit_points_bonus
            if reward.explicit_points_bonus is not None
            else max(0, reward.points) * self.config.points_reward_per_point
        )
        rank_bonus = (
            reward.rank_bonus
            if reward.rank_bonus != 0
            else (
                self.config.matchday_rank_bonuses.get(reward.rank, 0)
                if reward.rank is not None
                else 0
            )
        )
        total_known_reward = points_bonus + rank_bonus + reward.achievement_bonus

        state.cash_low += total_known_reward
        state.cash_mid += total_known_reward
        state.cash_high += total_known_reward + self.config.unobserved_matchday_bonus_high
        state.last_updated = reward.awarded_at
        return state

    def apply_daily_login_bonus(
        self,
        manager_id: str,
        days: int,
        occurred_at: datetime,
    ) -> ManagerState:
        """Credit uncertain daily login bonuses over ``days`` calendar days."""
        if days < 0:
            raise ValueError("days must be non-negative")
        state = self.get_state(manager_id)
        if days == 0:
            return state

        max_bonus = days * self.config.daily_login_bonus
        mid_bonus = round(max_bonus * self.config.daily_login_attendance_mid)
        # cash_low assumes manager may have missed daily logins
        state.cash_mid += mid_bonus
        state.cash_high += max_bonus
        state.last_updated = occurred_at
        return state

    def anchor_balance(
        self,
        manager_id: str,
        exact_cash: int,
        occurred_at: datetime,
        reason: str = "manual_anchor",
        source_ref: str = "anchor",
    ) -> ManagerState:
        """Hard-calibrate a manager's cash interval to an exact observed balance."""
        state = self.get_state(manager_id)
        delta_low = exact_cash - state.cash_low
        delta_mid = exact_cash - state.cash_mid
        delta_high = exact_cash - state.cash_high

        state.cash_low = exact_cash
        state.cash_mid = exact_cash
        state.cash_high = exact_cash
        state.last_updated = occurred_at

        if delta_low != 0 or delta_mid != 0 or delta_high != 0:
            state.drift_correction_total += delta_mid
            state.drift_history.append(
                DriftAdjustment(
                    occurred_at=occurred_at,
                    reason=reason,
                    delta_low=delta_low,
                    delta_mid=delta_mid,
                    delta_high=delta_high,
                    source_ref=source_ref,
                )
            )
        return state

    def apply_events(
        self,
        transfers: Sequence[TransferEvent],
        rewards: Sequence[MatchdayReward],
        profiles: Mapping[str, BidderProfile] | None = None,
    ) -> dict[str, ManagerState]:
        """Replay transfers and matchday rewards in deterministic chronological order.

        Events sharing an exact timestamp process transfers before matchday rewards
        so kickoff anchoring reflects pre-kickoff transactions.
        """
        timeline: list[tuple[datetime, int, str, TransferEvent | MatchdayReward]] = []
        for transfer in transfers:
            timeline.append((transfer.occurred_at, 0, transfer.event_id, transfer))
        for reward in rewards:
            timeline.append((reward.awarded_at, 1, reward.reward_id, reward))

        timeline.sort(key=lambda item: (item[0], item[1], item[2]))

        for _, _, _, item in timeline:
            if isinstance(item, TransferEvent):
                profile = (
                    profiles.get(item.buyer_id)
                    if profiles is not None and item.buyer_id is not None
                    else None
                )
                self.apply_transfer(item, buyer_profile=profile)
            else:
                self.apply_matchday_reward(item)

        return self.get_all_states()
