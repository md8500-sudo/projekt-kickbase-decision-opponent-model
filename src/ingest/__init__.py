"""Market snapshot ingestion, read-only providers, and player scoring."""

from src.ingest.kickbase_v4 import (
    DEFAULT_KICKBASE_BASE_URL,
    KickbaseAuthSession,
    KickbaseLeagueSummary,
    KickbaseV4Provider,
)
from src.ingest.models import MarketListing, PlayerInfo, PlayerScore, PlayerStatus, Recommendation
from src.ingest.provider import (
    JsonSnapshotProvider,
    KickbaseDataProvider,
    LeagueSnapshotBundle,
    ReadOnlyHttpSnapshotProvider,
    parse_snapshot_dict,
)
from src.ingest.scoring import PlayerScorer, ScoringConfig

__all__ = [
    "DEFAULT_KICKBASE_BASE_URL",
    "JsonSnapshotProvider",
    "KickbaseAuthSession",
    "KickbaseDataProvider",
    "KickbaseLeagueSummary",
    "KickbaseV4Provider",
    "LeagueSnapshotBundle",
    "MarketListing",
    "PlayerInfo",
    "PlayerScore",
    "PlayerScorer",
    "PlayerStatus",
    "ReadOnlyHttpSnapshotProvider",
    "Recommendation",
    "ScoringConfig",
    "parse_snapshot_dict",
]
