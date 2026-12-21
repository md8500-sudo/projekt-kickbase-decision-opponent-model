-- Kickbase Decision & Opponent-Modeling Bot - SQLite Schema (Milestone 1)

PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS leagues (
    league_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    starting_budget INTEGER NOT NULL,
    points_reward_per_point INTEGER NOT NULL DEFAULT 1000,
    kickbase_sale_variance_low REAL NOT NULL DEFAULT 0.01,
    kickbase_sale_variance_mid REAL NOT NULL DEFAULT 0.0,
    kickbase_sale_variance_high REAL NOT NULL DEFAULT 0.01,
    max_debt_ratio REAL NOT NULL DEFAULT 0.33,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE IF NOT EXISTS managers (
    manager_id TEXT NOT NULL,
    league_id TEXT NOT NULL,
    name TEXT NOT NULL,
    is_self INTEGER NOT NULL DEFAULT 0 CHECK (is_self IN (0, 1)),
    initial_cash INTEGER NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    PRIMARY KEY (league_id, manager_id),
    FOREIGN KEY (league_id) REFERENCES leagues(league_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS players (
    player_id TEXT PRIMARY KEY,
    first_name TEXT NOT NULL,
    last_name TEXT NOT NULL,
    team_name TEXT NOT NULL,
    position TEXT NOT NULL CHECK (position IN ('GK', 'DEF', 'MID', 'FWD')),
    current_market_value INTEGER NOT NULL CHECK (current_market_value >= 0),
    market_value_trend INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'FIT' CHECK (status IN ('FIT', 'QUESTIONABLE', 'INJURED', 'SUSPENDED')),
    avg_points REAL NOT NULL DEFAULT 0.0,
    last_5_points_json TEXT NOT NULL DEFAULT '[]',
    starter_probability REAL NOT NULL DEFAULT 0.85 CHECK (starter_probability BETWEEN 0.0 AND 1.0),
    fixture_difficulty REAL NOT NULL DEFAULT 3.0 CHECK (fixture_difficulty BETWEEN 1.0 AND 5.0),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE IF NOT EXISTS market_snapshots (
    snapshot_id INTEGER PRIMARY KEY AUTOINCREMENT,
    league_id TEXT NOT NULL,
    player_id TEXT NOT NULL,
    market_value INTEGER NOT NULL CHECK (market_value >= 0),
    asking_price INTEGER NOT NULL CHECK (asking_price >= 0),
    listed_by_manager_id TEXT,
    expires_at TEXT,
    captured_at TEXT NOT NULL,
    FOREIGN KEY (league_id) REFERENCES leagues(league_id) ON DELETE CASCADE,
    FOREIGN KEY (player_id) REFERENCES players(player_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS transfer_events (
    event_id TEXT PRIMARY KEY,
    league_id TEXT NOT NULL,
    player_id TEXT NOT NULL,
    player_position TEXT NOT NULL CHECK (player_position IN ('GK', 'DEF', 'MID', 'FWD')),
    transfer_type TEXT NOT NULL CHECK (
        transfer_type IN ('BUY_FROM_MARKET', 'SELL_TO_MARKET', 'MANAGER_TO_MANAGER')
    ),
    buyer_id TEXT,
    seller_id TEXT,
    price INTEGER CHECK (price IS NULL OR price >= 0),
    market_value INTEGER NOT NULL CHECK (market_value > 0),
    occurred_at TEXT NOT NULL,
    hours_to_deadline REAL CHECK (hours_to_deadline IS NULL OR hours_to_deadline >= 0.0),
    buyer_squad_value_before INTEGER CHECK (
        buyer_squad_value_before IS NULL OR buyer_squad_value_before >= 0
    ),
    seller_squad_value_before INTEGER CHECK (
        seller_squad_value_before IS NULL OR seller_squad_value_before >= 0
    ),
    notes TEXT,
    FOREIGN KEY (league_id) REFERENCES leagues(league_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS matchday_rewards (
    reward_id TEXT PRIMARY KEY,
    league_id TEXT NOT NULL,
    manager_id TEXT NOT NULL,
    matchday INTEGER NOT NULL CHECK (matchday >= 1),
    points INTEGER NOT NULL,
    points_bonus INTEGER NOT NULL,
    rank INTEGER CHECK (rank IS NULL OR rank >= 1),
    rank_bonus INTEGER NOT NULL DEFAULT 0,
    achievement_bonus INTEGER NOT NULL DEFAULT 0,
    total_reward INTEGER NOT NULL,
    scored_at_kickoff INTEGER NOT NULL CHECK (scored_at_kickoff IN (0, 1)),
    awarded_at TEXT NOT NULL,
    UNIQUE (league_id, manager_id, matchday),
    FOREIGN KEY (league_id, manager_id) REFERENCES managers(league_id, manager_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS manager_cash_ledger (
    league_id TEXT NOT NULL,
    manager_id TEXT NOT NULL,
    cash_low INTEGER NOT NULL,
    cash_mid INTEGER NOT NULL,
    cash_high INTEGER NOT NULL,
    squad_value INTEGER NOT NULL DEFAULT 0 CHECK (squad_value >= 0),
    transfer_count INTEGER NOT NULL DEFAULT 0 CHECK (transfer_count >= 0),
    drift_correction_total INTEGER NOT NULL DEFAULT 0,
    last_updated TEXT,
    PRIMARY KEY (league_id, manager_id),
    CHECK (cash_low <= cash_mid AND cash_mid <= cash_high),
    FOREIGN KEY (league_id, manager_id) REFERENCES managers(league_id, manager_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS ledger_audit_log (
    audit_id INTEGER PRIMARY KEY AUTOINCREMENT,
    league_id TEXT NOT NULL,
    manager_id TEXT NOT NULL,
    event_ref TEXT NOT NULL,
    event_kind TEXT NOT NULL CHECK (
        event_kind IN ('TRANSFER', 'MATCHDAY_REWARD', 'DRIFT_CORRECTION', 'DAILY_BONUS', 'ANCHOR')
    ),
    delta_low INTEGER NOT NULL,
    delta_mid INTEGER NOT NULL,
    delta_high INTEGER NOT NULL,
    cash_low_after INTEGER NOT NULL,
    cash_mid_after INTEGER NOT NULL,
    cash_high_after INTEGER NOT NULL,
    reason TEXT,
    occurred_at TEXT NOT NULL,
    CHECK (cash_low_after <= cash_mid_after AND cash_mid_after <= cash_high_after),
    FOREIGN KEY (league_id, manager_id) REFERENCES managers(league_id, manager_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS bidder_profiles (
    league_id TEXT NOT NULL,
    manager_id TEXT NOT NULL,
    sample_size INTEGER NOT NULL DEFAULT 0 CHECK (sample_size >= 0),
    avg_overpay_pct REAL NOT NULL DEFAULT 0.0,
    std_overpay_pct REAL NOT NULL DEFAULT 0.0 CHECK (std_overpay_pct >= 0.0),
    max_bid_ratio REAL NOT NULL DEFAULT 1.0 CHECK (max_bid_ratio >= 0.0),
    pos_bias_json TEXT NOT NULL DEFAULT '{}',
    pos_counts_json TEXT NOT NULL DEFAULT '{}',
    deadline_panic_factor REAL NOT NULL DEFAULT 0.0,
    updated_at TEXT,
    PRIMARY KEY (league_id, manager_id),
    FOREIGN KEY (league_id, manager_id) REFERENCES managers(league_id, manager_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS player_scores (
    player_id TEXT PRIMARY KEY,
    expected_points REAL NOT NULL,
    value_score REAL NOT NULL,
    momentum_score REAL NOT NULL,
    risk_penalty REAL NOT NULL,
    total_score REAL NOT NULL,
    fair_value_eur INTEGER NOT NULL CHECK (fair_value_eur >= 0),
    recommendation TEXT NOT NULL CHECK (recommendation IN ('STRONG_BUY', 'BUY', 'HOLD', 'AVOID')),
    scored_at TEXT,
    FOREIGN KEY (player_id) REFERENCES players(player_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS alert_log (
    alert_id TEXT PRIMARY KEY,
    league_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    severity TEXT NOT NULL CHECK (severity IN ('INFO', 'OPPORTUNITY', 'URGENT')),
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    player_id TEXT,
    manager_id TEXT,
    recommended_bid INTEGER,
    dedup_key TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (league_id) REFERENCES leagues(league_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_alert_log_league_dedup
    ON alert_log (league_id, dedup_key, created_at);

CREATE INDEX IF NOT EXISTS idx_transfer_events_league_time
    ON transfer_events (league_id, occurred_at);

CREATE INDEX IF NOT EXISTS idx_transfer_events_buyer
    ON transfer_events (league_id, buyer_id);

CREATE INDEX IF NOT EXISTS idx_transfer_events_seller
    ON transfer_events (league_id, seller_id);

CREATE INDEX IF NOT EXISTS idx_matchday_rewards_league_matchday
    ON matchday_rewards (league_id, matchday);

CREATE INDEX IF NOT EXISTS idx_market_snapshots_league_captured
    ON market_snapshots (league_id, captured_at);

CREATE INDEX IF NOT EXISTS idx_ledger_audit_manager_time
    ON ledger_audit_log (league_id, manager_id, occurred_at);
