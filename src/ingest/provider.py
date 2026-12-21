"""Read-only data providers for Kickbase league snapshots (JSON files & HTTP client)."""

from __future__ import annotations

import json
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

from src.ingest.models import MarketListing, PlayerInfo, PlayerStatus
from src.ledger.models import MatchdayReward, Position, TransferEvent, TransferType


@dataclass(frozen=True)
class LeagueSnapshotBundle:
    """Complete read-only snapshot of a league at a point in time."""

    league_id: str
    captured_at: datetime
    players: list[PlayerInfo]
    market_listings: list[MarketListing]
    transfers: list[TransferEvent]
    rewards: list[MatchdayReward]
    manager_rosters: dict[str, list[str]]  # manager_id -> list[player_id]


class KickbaseDataProvider(Protocol):
    """Abstract read-only data provider interface (no trade execution)."""

    def fetch_snapshot(self, league_id: str) -> LeagueSnapshotBundle:
        """Fetch current players, market listings, transfers, rewards, and rosters."""
        ...


def _parse_dt(value: str) -> datetime:
    return datetime.fromisoformat(value)


def parse_snapshot_dict(data: dict[str, Any]) -> LeagueSnapshotBundle:
    """Deserialize a dictionary into a validated ``LeagueSnapshotBundle``."""
    league_id = str(data["league_id"])
    captured_at = _parse_dt(str(data["captured_at"]))

    players: list[PlayerInfo] = []
    for raw in data.get("players", []):
        players.append(
            PlayerInfo(
                player_id=str(raw["player_id"]),
                first_name=str(raw["first_name"]),
                last_name=str(raw["last_name"]),
                team_name=str(raw["team_name"]),
                position=Position(str(raw["position"])),
                market_value=int(raw["market_value"]),
                market_value_trend=int(raw.get("market_value_trend", 0)),
                status=PlayerStatus(str(raw.get("status", "FIT"))),
                avg_points=float(raw.get("avg_points", 0.0)),
                last_5_points=tuple(float(v) for v in raw.get("last_5_points", [])),
                starter_probability=float(raw.get("starter_probability", 0.85)),
                fixture_difficulty=float(raw.get("fixture_difficulty", 3.0)),
                updated_at=(
                    _parse_dt(str(raw["updated_at"]))
                    if raw.get("updated_at") is not None
                    else captured_at
                ),
            )
        )

    listings: list[MarketListing] = []
    for raw in data.get("market_listings", []):
        listings.append(
            MarketListing(
                league_id=league_id,
                player_id=str(raw["player_id"]),
                market_value=int(raw["market_value"]),
                asking_price=int(raw["asking_price"]),
                captured_at=(
                    _parse_dt(str(raw["captured_at"]))
                    if raw.get("captured_at") is not None
                    else captured_at
                ),
                expires_at=(
                    _parse_dt(str(raw["expires_at"]))
                    if raw.get("expires_at") is not None
                    else None
                ),
                listed_by_manager_id=(
                    str(raw["listed_by_manager_id"])
                    if raw.get("listed_by_manager_id") is not None
                    else None
                ),
            )
        )

    transfers: list[TransferEvent] = []
    for raw in data.get("transfers", []):
        transfers.append(
            TransferEvent(
                event_id=str(raw["event_id"]),
                league_id=league_id,
                player_id=str(raw["player_id"]),
                player_position=Position(str(raw["player_position"])),
                transfer_type=TransferType(str(raw["transfer_type"])),
                market_value=int(raw["market_value"]),
                occurred_at=_parse_dt(str(raw["occurred_at"])),
                price=int(raw["price"]) if raw.get("price") is not None else None,
                buyer_id=str(raw["buyer_id"]) if raw.get("buyer_id") is not None else None,
                seller_id=str(raw["seller_id"]) if raw.get("seller_id") is not None else None,
                hours_to_deadline=(
                    float(raw["hours_to_deadline"])
                    if raw.get("hours_to_deadline") is not None
                    else None
                ),
                buyer_squad_value_before=(
                    int(raw["buyer_squad_value_before"])
                    if raw.get("buyer_squad_value_before") is not None
                    else None
                ),
                seller_squad_value_before=(
                    int(raw["seller_squad_value_before"])
                    if raw.get("seller_squad_value_before") is not None
                    else None
                ),
                notes=str(raw["notes"]) if raw.get("notes") is not None else None,
            )
        )

    rewards: list[MatchdayReward] = []
    for raw in data.get("rewards", []):
        rewards.append(
            MatchdayReward(
                reward_id=str(raw["reward_id"]),
                league_id=league_id,
                manager_id=str(raw["manager_id"]),
                matchday=int(raw["matchday"]),
                points=int(raw["points"]),
                awarded_at=_parse_dt(str(raw["awarded_at"])),
                rank=int(raw["rank"]) if raw.get("rank") is not None else None,
                rank_bonus=int(raw.get("rank_bonus", 0)),
                achievement_bonus=int(raw.get("achievement_bonus", 0)),
                explicit_points_bonus=(
                    int(raw["explicit_points_bonus"])
                    if raw.get("explicit_points_bonus") is not None
                    else None
                ),
                scored_at_kickoff=(
                    bool(raw["scored_at_kickoff"])
                    if raw.get("scored_at_kickoff") is not None
                    else None
                ),
            )
        )

    rosters: dict[str, list[str]] = {
        str(mgr_id): [str(pid) for pid in player_ids]
        for mgr_id, player_ids in data.get("manager_rosters", {}).items()
    }

    return LeagueSnapshotBundle(
        league_id=league_id,
        captured_at=captured_at,
        players=players,
        market_listings=listings,
        transfers=transfers,
        rewards=rewards,
        manager_rosters=rosters,
    )


class JsonSnapshotProvider:
    """Loads read-only league snapshots from a local JSON file."""

    def __init__(self, snapshot_path: str | Path) -> None:
        self.snapshot_path = Path(snapshot_path)

    def fetch_snapshot(self, league_id: str) -> LeagueSnapshotBundle:
        """Read and validate the snapshot file, verifying matching ``league_id``."""
        raw = json.loads(self.snapshot_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("Snapshot JSON root must be an object")
        bundle = parse_snapshot_dict(raw)
        if bundle.league_id != league_id:
            raise ValueError(
                f"Snapshot league_id '{bundle.league_id}' does not match requested '{league_id}'"
            )
        return bundle


HttpGetFn = Callable[[str, dict[str, str], float], dict[str, Any]]


def _default_http_get(url: str, headers: dict[str, str], timeout: float) -> dict[str, Any]:
    request = urllib.request.Request(url, headers=headers, method="GET")
    with urllib.request.urlopen(request, timeout=timeout) as response:
        payload = json.loads(response.read().decode("utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"Expected JSON object from {url}")
    return payload


class ReadOnlyHttpSnapshotProvider:
    """Read-only HTTP client that fetches normalized league snapshots via GET.

    Strictly read-only by design: exposes no bid, accept, or sell endpoints.
    """

    def __init__(
        self,
        base_url: str,
        bearer_token: str,
        *,
        timeout_seconds: float = 15.0,
        http_get: HttpGetFn | None = None,
    ) -> None:
        if not base_url.strip():
            raise ValueError("base_url must not be empty")
        if not bearer_token.strip():
            raise ValueError("bearer_token must not be empty")
        self.base_url = base_url.rstrip("/")
        self.bearer_token = bearer_token
        self.timeout_seconds = timeout_seconds
        self._http_get: HttpGetFn = http_get if http_get is not None else _default_http_get

    def fetch_snapshot(self, league_id: str) -> LeagueSnapshotBundle:
        """Fetch a league snapshot via authenticated HTTP GET."""
        url = f"{self.base_url}/leagues/{league_id}/snapshot"
        headers = {
            "Authorization": f"Bearer {self.bearer_token}",
            "Accept": "application/json",
        }
        payload = self._http_get(url, headers, self.timeout_seconds)
        bundle = parse_snapshot_dict(payload)
        if bundle.league_id != league_id:
            raise ValueError(
                f"Remote snapshot league_id '{bundle.league_id}' != requested '{league_id}'"
            )
        return bundle
