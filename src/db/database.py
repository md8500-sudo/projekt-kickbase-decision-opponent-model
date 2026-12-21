"""SQLite connection, schema initialization, and ledger persistence helpers."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path

from src.config import LeagueConfig
from src.ingest.models import (
    MarketListing,
    PlayerInfo,
    PlayerScore,
    PlayerStatus,
    Recommendation,
)
from src.ledger.models import (
    BidderProfile,
    DriftAdjustment,
    ManagerState,
    MatchdayReward,
    Position,
    TransferEvent,
    TransferType,
)

SCHEMA_PATH: Path = Path(__file__).with_name("schema.sql")


def get_connection(db_path: str | Path = ":memory:") -> sqlite3.Connection:
    """Open a SQLite connection with foreign keys enabled and dict-like rows."""
    target = str(db_path)
    if target != ":memory:":
        Path(target).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(target)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def init_db(db_path: str | Path = ":memory:") -> sqlite3.Connection:
    """Create/open a SQLite database and execute ``schema.sql``."""
    conn = get_connection(db_path)
    apply_schema(conn)
    return conn


def apply_schema(conn: sqlite3.Connection) -> None:
    """Apply the SQL schema to an existing SQLite connection."""
    schema_sql = SCHEMA_PATH.read_text(encoding="utf-8")
    conn.executescript(schema_sql)
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.commit()


def _format_dt(dt: datetime | None) -> str | None:
    return dt.isoformat() if dt is not None else None


def _parse_dt(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value is not None else None


def upsert_league(conn: sqlite3.Connection, config: LeagueConfig) -> None:
    """Insert or update league metadata from a ``LeagueConfig``."""
    conn.execute(
        """
        INSERT INTO leagues (
            league_id, name, starting_budget, points_reward_per_point,
            kickbase_sale_variance_low, kickbase_sale_variance_mid,
            kickbase_sale_variance_high, max_debt_ratio
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(league_id) DO UPDATE SET
            name = excluded.name,
            starting_budget = excluded.starting_budget,
            points_reward_per_point = excluded.points_reward_per_point,
            kickbase_sale_variance_low = excluded.kickbase_sale_variance_low,
            kickbase_sale_variance_mid = excluded.kickbase_sale_variance_mid,
            kickbase_sale_variance_high = excluded.kickbase_sale_variance_high,
            max_debt_ratio = excluded.max_debt_ratio
        """,
        (
            config.league_id,
            config.league_name,
            config.starting_budget,
            config.points_reward_per_point,
            config.kickbase_sale_variance_low,
            config.kickbase_sale_variance_mid,
            config.kickbase_sale_variance_high,
            config.max_debt_ratio,
        ),
    )
    conn.commit()


def upsert_manager(
    conn: sqlite3.Connection,
    league_id: str,
    manager_id: str,
    name: str,
    initial_cash: int,
    *,
    is_self: bool = False,
) -> None:
    """Insert or update a manager record."""
    conn.execute(
        """
        INSERT INTO managers (league_id, manager_id, name, is_self, initial_cash)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(league_id, manager_id) DO UPDATE SET
            name = excluded.name,
            is_self = excluded.is_self,
            initial_cash = excluded.initial_cash
        """,
        (league_id, manager_id, name, int(is_self), initial_cash),
    )
    conn.commit()


def insert_transfer_event(conn: sqlite3.Connection, event: TransferEvent) -> None:
    """Persist a ``TransferEvent`` into ``transfer_events``."""
    conn.execute(
        """
        INSERT OR REPLACE INTO transfer_events (
            event_id, league_id, player_id, player_position, transfer_type,
            buyer_id, seller_id, price, market_value, occurred_at,
            hours_to_deadline, buyer_squad_value_before, seller_squad_value_before, notes
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            event.event_id,
            event.league_id,
            event.player_id,
            event.player_position.value,
            event.transfer_type.value,
            event.buyer_id,
            event.seller_id,
            event.price,
            event.market_value,
            event.occurred_at.isoformat(),
            event.hours_to_deadline,
            event.buyer_squad_value_before,
            event.seller_squad_value_before,
            event.notes,
        ),
    )
    conn.commit()


def insert_matchday_reward(
    conn: sqlite3.Connection,
    reward: MatchdayReward,
    config: LeagueConfig,
) -> None:
    """Persist a ``MatchdayReward`` with resolved bonus totals."""
    points_bonus = (
        reward.explicit_points_bonus
        if reward.explicit_points_bonus is not None
        else max(0, reward.points) * config.points_reward_per_point
    )
    rank_bonus = (
        reward.rank_bonus
        if reward.rank_bonus != 0
        else (config.matchday_rank_bonuses.get(reward.rank, 0) if reward.rank is not None else 0)
    )
    total_reward = points_bonus + rank_bonus + reward.achievement_bonus

    conn.execute(
        """
        INSERT OR REPLACE INTO matchday_rewards (
            reward_id, league_id, manager_id, matchday, points,
            points_bonus, rank, rank_bonus, achievement_bonus,
            total_reward, scored_at_kickoff, awarded_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            reward.reward_id,
            reward.league_id,
            reward.manager_id,
            reward.matchday,
            reward.points,
            points_bonus,
            reward.rank,
            rank_bonus,
            reward.achievement_bonus,
            total_reward,
            int(reward.had_positive_cash_at_kickoff),
            reward.awarded_at.isoformat(),
        ),
    )
    conn.commit()


def save_manager_state(conn: sqlite3.Connection, state: ManagerState) -> None:
    """Upsert a ``ManagerState`` into ``manager_cash_ledger``."""
    conn.execute(
        """
        INSERT INTO manager_cash_ledger (
            league_id, manager_id, cash_low, cash_mid, cash_high,
            squad_value, transfer_count, drift_correction_total, last_updated
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(league_id, manager_id) DO UPDATE SET
            cash_low = excluded.cash_low,
            cash_mid = excluded.cash_mid,
            cash_high = excluded.cash_high,
            squad_value = excluded.squad_value,
            transfer_count = excluded.transfer_count,
            drift_correction_total = excluded.drift_correction_total,
            last_updated = excluded.last_updated
        """,
        (
            state.league_id,
            state.manager_id,
            state.cash_low,
            state.cash_mid,
            state.cash_high,
            state.squad_value,
            state.transfer_count,
            state.drift_correction_total,
            _format_dt(state.last_updated),
        ),
    )
    conn.commit()


def load_manager_states(conn: sqlite3.Connection, league_id: str) -> dict[str, ManagerState]:
    """Load all persisted ``ManagerState`` entries for a league."""
    rows = conn.execute(
        """
        SELECT l.league_id, l.manager_id, m.name,
               l.cash_low, l.cash_mid, l.cash_high,
               l.squad_value, l.transfer_count, l.drift_correction_total, l.last_updated
        FROM manager_cash_ledger l
        JOIN managers m
          ON m.league_id = l.league_id AND m.manager_id = l.manager_id
        WHERE l.league_id = ?
        ORDER BY l.manager_id
        """,
        (league_id,),
    ).fetchall()

    states: dict[str, ManagerState] = {}
    for row in rows:
        states[str(row["manager_id"])] = ManagerState(
            manager_id=str(row["manager_id"]),
            league_id=str(row["league_id"]),
            name=str(row["name"]),
            cash_low=int(row["cash_low"]),
            cash_mid=int(row["cash_mid"]),
            cash_high=int(row["cash_high"]),
            squad_value=int(row["squad_value"]),
            transfer_count=int(row["transfer_count"]),
            drift_correction_total=int(row["drift_correction_total"]),
            last_updated=_parse_dt(row["last_updated"]),
        )
    return states


def save_bidder_profile(conn: sqlite3.Connection, profile: BidderProfile) -> None:
    """Upsert a ``BidderProfile`` into ``bidder_profiles``."""
    pos_bias_payload = {pos.value: bias for pos, bias in profile.pos_bias.items()}
    pos_counts_payload = {pos.value: count for pos, count in profile.pos_counts.items()}

    conn.execute(
        """
        INSERT INTO bidder_profiles (
            league_id, manager_id, sample_size, avg_overpay_pct, std_overpay_pct,
            max_bid_ratio, pos_bias_json, pos_counts_json, deadline_panic_factor, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(league_id, manager_id) DO UPDATE SET
            sample_size = excluded.sample_size,
            avg_overpay_pct = excluded.avg_overpay_pct,
            std_overpay_pct = excluded.std_overpay_pct,
            max_bid_ratio = excluded.max_bid_ratio,
            pos_bias_json = excluded.pos_bias_json,
            pos_counts_json = excluded.pos_counts_json,
            deadline_panic_factor = excluded.deadline_panic_factor,
            updated_at = excluded.updated_at
        """,
        (
            profile.league_id,
            profile.manager_id,
            profile.sample_size,
            profile.avg_overpay_pct,
            profile.std_overpay_pct,
            profile.max_bid_ratio,
            json.dumps(pos_bias_payload, sort_keys=True),
            json.dumps(pos_counts_payload, sort_keys=True),
            profile.deadline_panic_factor,
            _format_dt(profile.updated_at),
        ),
    )
    conn.commit()


def load_bidder_profiles(conn: sqlite3.Connection, league_id: str) -> dict[str, BidderProfile]:
    """Load all persisted ``BidderProfile`` entries for a league."""
    rows = conn.execute(
        """
        SELECT league_id, manager_id, sample_size, avg_overpay_pct, std_overpay_pct,
               max_bid_ratio, pos_bias_json, pos_counts_json, deadline_panic_factor, updated_at
        FROM bidder_profiles
        WHERE league_id = ?
        ORDER BY manager_id
        """,
        (league_id,),
    ).fetchall()

    profiles: dict[str, BidderProfile] = {}
    for row in rows:
        raw_bias: dict[str, float] = json.loads(row["pos_bias_json"])
        raw_counts: dict[str, int] = json.loads(row["pos_counts_json"])
        profiles[str(row["manager_id"])] = BidderProfile(
            manager_id=str(row["manager_id"]),
            league_id=str(row["league_id"]),
            sample_size=int(row["sample_size"]),
            avg_overpay_pct=float(row["avg_overpay_pct"]),
            std_overpay_pct=float(row["std_overpay_pct"]),
            max_bid_ratio=float(row["max_bid_ratio"]),
            pos_bias={Position(k): float(v) for k, v in raw_bias.items()},
            pos_counts={Position(k): int(v) for k, v in raw_counts.items()},
            deadline_panic_factor=float(row["deadline_panic_factor"]),
            updated_at=_parse_dt(row["updated_at"]),
        )
    return profiles


def upsert_player(conn: sqlite3.Connection, player: PlayerInfo) -> None:
    """Insert or update player metadata and form attributes."""
    conn.execute(
        """
        INSERT INTO players (
            player_id, first_name, last_name, team_name, position,
            current_market_value, market_value_trend, status, avg_points,
            last_5_points_json, starter_probability, fixture_difficulty, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, COALESCE(?, strftime('%Y-%m-%dT%H:%M:%SZ', 'now')))
        ON CONFLICT(player_id) DO UPDATE SET
            first_name = excluded.first_name,
            last_name = excluded.last_name,
            team_name = excluded.team_name,
            position = excluded.position,
            current_market_value = excluded.current_market_value,
            market_value_trend = excluded.market_value_trend,
            status = excluded.status,
            avg_points = excluded.avg_points,
            last_5_points_json = excluded.last_5_points_json,
            starter_probability = excluded.starter_probability,
            fixture_difficulty = excluded.fixture_difficulty,
            updated_at = excluded.updated_at
        """,
        (
            player.player_id,
            player.first_name,
            player.last_name,
            player.team_name,
            player.position.value,
            player.market_value,
            player.market_value_trend,
            player.status.value,
            player.avg_points,
            json.dumps(list(player.last_5_points)),
            player.starter_probability,
            player.fixture_difficulty,
            _format_dt(player.updated_at),
        ),
    )
    conn.commit()


def load_players(conn: sqlite3.Connection) -> dict[str, PlayerInfo]:
    """Load all persisted players keyed by ``player_id``."""
    rows = conn.execute(
        """
        SELECT player_id, first_name, last_name, team_name, position,
               current_market_value, market_value_trend, status, avg_points,
               last_5_points_json, starter_probability, fixture_difficulty, updated_at
        FROM players
        ORDER BY player_id
        """
    ).fetchall()

    result: dict[str, PlayerInfo] = {}
    for row in rows:
        raw_last5: list[float] = json.loads(row["last_5_points_json"])
        result[str(row["player_id"])] = PlayerInfo(
            player_id=str(row["player_id"]),
            first_name=str(row["first_name"]),
            last_name=str(row["last_name"]),
            team_name=str(row["team_name"]),
            position=Position(str(row["position"])),
            market_value=int(row["current_market_value"]),
            market_value_trend=int(row["market_value_trend"]),
            status=PlayerStatus(str(row["status"])),
            avg_points=float(row["avg_points"]),
            last_5_points=tuple(float(v) for v in raw_last5),
            starter_probability=float(row["starter_probability"]),
            fixture_difficulty=float(row["fixture_difficulty"]),
            updated_at=_parse_dt(row["updated_at"]),
        )
    return result


def insert_market_snapshot(conn: sqlite3.Connection, listing: MarketListing) -> None:
    """Persist a ``MarketListing`` into ``market_snapshots``."""
    conn.execute(
        """
        INSERT INTO market_snapshots (
            league_id, player_id, market_value, asking_price,
            listed_by_manager_id, expires_at, captured_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            listing.league_id,
            listing.player_id,
            listing.market_value,
            listing.asking_price,
            listing.listed_by_manager_id,
            _format_dt(listing.expires_at),
            listing.captured_at.isoformat(),
        ),
    )
    conn.commit()


def load_latest_market_snapshots(
    conn: sqlite3.Connection,
    league_id: str,
) -> list[MarketListing]:
    """Load the most recent snapshot batch for a league."""
    latest_row = conn.execute(
        "SELECT MAX(captured_at) AS max_ts FROM market_snapshots WHERE league_id = ?",
        (league_id,),
    ).fetchone()
    if latest_row is None or latest_row["max_ts"] is None:
        return []

    max_ts = str(latest_row["max_ts"])
    rows = conn.execute(
        """
        SELECT league_id, player_id, market_value, asking_price,
               listed_by_manager_id, expires_at, captured_at
        FROM market_snapshots
        WHERE league_id = ? AND captured_at = ?
        ORDER BY player_id
        """,
        (league_id, max_ts),
    ).fetchall()

    return [
        MarketListing(
            league_id=str(row["league_id"]),
            player_id=str(row["player_id"]),
            market_value=int(row["market_value"]),
            asking_price=int(row["asking_price"]),
            listed_by_manager_id=(
                str(row["listed_by_manager_id"])
                if row["listed_by_manager_id"] is not None
                else None
            ),
            expires_at=_parse_dt(row["expires_at"]),
            captured_at=datetime.fromisoformat(str(row["captured_at"])),
        )
        for row in rows
    ]


def load_transfer_events(conn: sqlite3.Connection, league_id: str) -> list[TransferEvent]:
    """Load all persisted ``TransferEvent`` rows for a league in chronological order."""
    rows = conn.execute(
        """
        SELECT event_id, league_id, player_id, player_position, transfer_type,
               buyer_id, seller_id, price, market_value, occurred_at,
               hours_to_deadline, buyer_squad_value_before, seller_squad_value_before, notes
        FROM transfer_events
        WHERE league_id = ?
        ORDER BY occurred_at ASC, event_id ASC
        """,
        (league_id,),
    ).fetchall()

    return [
        TransferEvent(
            event_id=str(row["event_id"]),
            league_id=str(row["league_id"]),
            player_id=str(row["player_id"]),
            player_position=Position(str(row["player_position"])),
            transfer_type=TransferType(str(row["transfer_type"])),
            buyer_id=str(row["buyer_id"]) if row["buyer_id"] is not None else None,
            seller_id=str(row["seller_id"]) if row["seller_id"] is not None else None,
            price=int(row["price"]) if row["price"] is not None else None,
            market_value=int(row["market_value"]),
            occurred_at=datetime.fromisoformat(str(row["occurred_at"])),
            hours_to_deadline=(
                float(row["hours_to_deadline"])
                if row["hours_to_deadline"] is not None
                else None
            ),
            buyer_squad_value_before=(
                int(row["buyer_squad_value_before"])
                if row["buyer_squad_value_before"] is not None
                else None
            ),
            seller_squad_value_before=(
                int(row["seller_squad_value_before"])
                if row["seller_squad_value_before"] is not None
                else None
            ),
            notes=str(row["notes"]) if row["notes"] is not None else None,
        )
        for row in rows
    ]


def load_matchday_rewards(conn: sqlite3.Connection, league_id: str) -> list[MatchdayReward]:
    """Load all persisted ``MatchdayReward`` rows for a league."""
    rows = conn.execute(
        """
        SELECT reward_id, league_id, manager_id, matchday, points,
               points_bonus, rank, rank_bonus, achievement_bonus,
               scored_at_kickoff, awarded_at
        FROM matchday_rewards
        WHERE league_id = ?
        ORDER BY awarded_at ASC, reward_id ASC
        """,
        (league_id,),
    ).fetchall()

    return [
        MatchdayReward(
            reward_id=str(row["reward_id"]),
            league_id=str(row["league_id"]),
            manager_id=str(row["manager_id"]),
            matchday=int(row["matchday"]),
            points=int(row["points"]),
            rank=int(row["rank"]) if row["rank"] is not None else None,
            rank_bonus=int(row["rank_bonus"]),
            achievement_bonus=int(row["achievement_bonus"]),
            explicit_points_bonus=int(row["points_bonus"]),
            scored_at_kickoff=bool(row["scored_at_kickoff"]),
            awarded_at=datetime.fromisoformat(str(row["awarded_at"])),
        )
        for row in rows
    ]


def append_drift_audit_log(
    conn: sqlite3.Connection,
    state: ManagerState,
    adjustment: DriftAdjustment,
) -> None:
    """Append a ``DriftAdjustment`` entry to ``ledger_audit_log``."""
    conn.execute(
        """
        INSERT INTO ledger_audit_log (
            league_id, manager_id, event_ref, event_kind,
            delta_low, delta_mid, delta_high,
            cash_low_after, cash_mid_after, cash_high_after,
            reason, occurred_at
        )
        VALUES (?, ?, ?, 'DRIFT_CORRECTION', ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            state.league_id,
            state.manager_id,
            adjustment.source_ref,
            adjustment.delta_low,
            adjustment.delta_mid,
            adjustment.delta_high,
            state.cash_low,
            state.cash_mid,
            state.cash_high,
            adjustment.reason,
            adjustment.occurred_at.isoformat(),
        ),
    )
    conn.commit()


def save_player_score(conn: sqlite3.Connection, score: PlayerScore) -> None:
    """Upsert a ``PlayerScore`` into ``player_scores``."""
    conn.execute(
        """
        INSERT INTO player_scores (
            player_id, expected_points, value_score, momentum_score,
            risk_penalty, total_score, fair_value_eur, recommendation, scored_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(player_id) DO UPDATE SET
            expected_points = excluded.expected_points,
            value_score = excluded.value_score,
            momentum_score = excluded.momentum_score,
            risk_penalty = excluded.risk_penalty,
            total_score = excluded.total_score,
            fair_value_eur = excluded.fair_value_eur,
            recommendation = excluded.recommendation,
            scored_at = excluded.scored_at
        """,
        (
            score.player_id,
            score.expected_points,
            score.value_score,
            score.momentum_score,
            score.risk_penalty,
            score.total_score,
            score.fair_value_eur,
            score.recommendation.value,
            _format_dt(score.scored_at),
        ),
    )
    conn.commit()


def load_player_scores(conn: sqlite3.Connection) -> dict[str, PlayerScore]:
    """Load all persisted ``PlayerScore`` entries keyed by ``player_id``."""
    rows = conn.execute(
        """
        SELECT player_id, expected_points, value_score, momentum_score,
               risk_penalty, total_score, fair_value_eur, recommendation, scored_at
        FROM player_scores
        ORDER BY total_score DESC
        """
    ).fetchall()

    return {
        str(row["player_id"]): PlayerScore(
            player_id=str(row["player_id"]),
            expected_points=float(row["expected_points"]),
            value_score=float(row["value_score"]),
            momentum_score=float(row["momentum_score"]),
            risk_penalty=float(row["risk_penalty"]),
            total_score=float(row["total_score"]),
            fair_value_eur=int(row["fair_value_eur"]),
            recommendation=Recommendation(str(row["recommendation"])),
            scored_at=_parse_dt(row["scored_at"]),
        )
        for row in rows
    }


def record_alert_log(
    conn: sqlite3.Connection,
    *,
    alert_id: str,
    league_id: str,
    kind: str,
    severity: str,
    title: str,
    body: str,
    dedup_key: str,
    created_at: datetime,
    player_id: str | None = None,
    manager_id: str | None = None,
    recommended_bid: int | None = None,
) -> None:
    """Persist a dispatched alert for history and deduplication."""
    conn.execute(
        """
        INSERT OR IGNORE INTO alert_log (
            alert_id, league_id, kind, severity, title, body,
            player_id, manager_id, recommended_bid, dedup_key, created_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            alert_id,
            league_id,
            kind,
            severity,
            title,
            body,
            player_id,
            manager_id,
            recommended_bid,
            dedup_key,
            created_at.isoformat(),
        ),
    )
    conn.commit()


def load_alert_dedup_keys(
    conn: sqlite3.Connection,
    league_id: str,
    since: datetime | None = None,
) -> set[str]:
    """Return previously recorded alert deduplication keys for ``league_id``."""
    if since is not None:
        rows = conn.execute(
            """
            SELECT DISTINCT dedup_key
            FROM alert_log
            WHERE league_id = ? AND created_at >= ?
            """,
            (league_id, since.isoformat()),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT DISTINCT dedup_key FROM alert_log WHERE league_id = ?",
            (league_id,),
        ).fetchall()
    return {str(row["dedup_key"]) for row in rows}


def load_recent_alerts(
    conn: sqlite3.Connection,
    league_id: str | None = None,
    *,
    limit: int = 100,
) -> list[dict[str, object]]:
    """Load persisted alert history ordered newest-first for the web dashboard."""
    if league_id is not None:
        rows = conn.execute(
            """
            SELECT alert_id, league_id, kind, severity, title, body,
                   player_id, manager_id, recommended_bid, dedup_key, created_at
            FROM alert_log
            WHERE league_id = ?
            ORDER BY created_at DESC
            LIMIT ?
            """,
            (league_id, limit),
        ).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT alert_id, league_id, kind, severity, title, body,
                   player_id, manager_id, recommended_bid, dedup_key, created_at
            FROM alert_log
            ORDER BY created_at DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()

    return [
        {
            "alert_id": str(row["alert_id"]),
            "league_id": str(row["league_id"]),
            "kind": str(row["kind"]),
            "severity": str(row["severity"]),
            "title": str(row["title"]),
            "body": str(row["body"]),
            "player_id": str(row["player_id"]) if row["player_id"] is not None else None,
            "manager_id": str(row["manager_id"]) if row["manager_id"] is not None else None,
            "recommended_bid": (
                int(row["recommended_bid"]) if row["recommended_bid"] is not None else None
            ),
            "dedup_key": str(row["dedup_key"]),
            "created_at": str(row["created_at"]),
        }
        for row in rows
    ]
