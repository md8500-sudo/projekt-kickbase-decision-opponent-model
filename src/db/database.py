"""SQLite connection, schema initialization, and ledger persistence helpers."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path

from src.config import LeagueConfig
from src.ledger.models import (
    BidderProfile,
    ManagerState,
    MatchdayReward,
    Position,
    TransferEvent,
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
