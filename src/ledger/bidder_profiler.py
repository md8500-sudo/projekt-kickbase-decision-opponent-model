"""Behavioral bidder profiling from historical Kickbase transfer events."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Sequence
from datetime import datetime
from statistics import fmean, stdev

from src.config import LeagueConfig
from src.ledger.models import BidderProfile, Position, TransferEvent, TransferType

_PURCHASE_TYPES: frozenset[TransferType] = frozenset(
    {TransferType.BUY_FROM_MARKET, TransferType.MANAGER_TO_MANAGER}
)


class BidderProfiler:
    """Computes overpay statistics, position bias, and deadline panic per manager."""

    def __init__(self, config: LeagueConfig) -> None:
        self.config = config

    def build_profile(
        self,
        league_id: str,
        manager_id: str,
        events: Sequence[TransferEvent],
        updated_at: datetime | None = None,
    ) -> BidderProfile:
        """Build a ``BidderProfile`` for ``manager_id`` from priced purchase events."""
        buys = [
            event
            for event in events
            if event.league_id == league_id
            and event.transfer_type in _PURCHASE_TYPES
            and event.buyer_id == manager_id
            and event.price is not None
        ]

        if not buys:
            return BidderProfile(
                manager_id=manager_id,
                league_id=league_id,
                sample_size=0,
                avg_overpay_pct=0.0,
                std_overpay_pct=0.0,
                max_bid_ratio=1.0,
                pos_bias={},
                pos_counts={},
                deadline_panic_factor=0.0,
                updated_at=updated_at,
            )

        overpays: list[float] = []
        bid_ratios: list[float] = []
        pos_overpays: dict[Position, list[float]] = defaultdict(list)
        panic_overpays: list[float] = []
        normal_overpays: list[float] = []
        latest_ts: datetime = max(event.occurred_at for event in buys)

        for event in buys:
            assert event.price is not None
            overpay = (event.price - event.market_value) / event.market_value
            ratio = event.price / event.market_value

            overpays.append(overpay)
            bid_ratios.append(ratio)
            pos_overpays[event.player_position].append(overpay)

            if event.hours_to_deadline is not None:
                if event.hours_to_deadline <= self.config.deadline_panic_threshold_hours:
                    panic_overpays.append(overpay)
                else:
                    normal_overpays.append(overpay)

        avg_overpay = fmean(overpays)
        std_overpay = stdev(overpays) if len(overpays) >= 2 else 0.0
        max_ratio = max(bid_ratios)

        pos_bias: dict[Position, float] = {
            pos: fmean(values) - avg_overpay for pos, values in pos_overpays.items()
        }
        pos_counts: dict[Position, int] = {
            pos: len(values) for pos, values in pos_overpays.items()
        }

        if panic_overpays and normal_overpays:
            deadline_panic = fmean(panic_overpays) - fmean(normal_overpays)
        else:
            deadline_panic = 0.0

        return BidderProfile(
            manager_id=manager_id,
            league_id=league_id,
            sample_size=len(buys),
            avg_overpay_pct=avg_overpay,
            std_overpay_pct=std_overpay,
            max_bid_ratio=max_ratio,
            pos_bias=pos_bias,
            pos_counts=pos_counts,
            deadline_panic_factor=deadline_panic,
            updated_at=updated_at if updated_at is not None else latest_ts,
        )

    def build_all_profiles(
        self,
        league_id: str,
        events: Sequence[TransferEvent],
        manager_ids: Iterable[str] | None = None,
        updated_at: datetime | None = None,
    ) -> dict[str, BidderProfile]:
        """Build bidder profiles for all buyers in ``events`` plus any explicit ``manager_ids``."""
        targets: set[str] = set(manager_ids) if manager_ids is not None else set()
        for event in events:
            if event.league_id != league_id:
                continue
            if event.buyer_id is not None:
                targets.add(event.buyer_id)
            if event.seller_id is not None:
                targets.add(event.seller_id)

        return {
            manager_id: self.build_profile(
                league_id=league_id,
                manager_id=manager_id,
                events=events,
                updated_at=updated_at,
            )
            for manager_id in sorted(targets)
        }
