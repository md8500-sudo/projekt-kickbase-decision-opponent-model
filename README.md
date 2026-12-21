# Kickbase Decision & Opponent-Modeling Bot

Decision-Support- und Gegner-Analyse-Bot für das Bundesliga-Managerspiel **Kickbase**.
Der Bot führt **keine automatischen Trades** aus, sondern kombiniert Markt-Snapshots, Multi-Faktor-Spieler-Scoring, ein Schatten-Kontostands-Ledger (`cash_low`, `cash_mid`, `cash_high`), Bieter-Profile, Konkurrenzgebot-Simulation, Kader-Optimierung und Alerting.

## Implementierte Meilensteine

- **Meilenstein 1 — Repo, SQLite-Schema & Gegner-Ledger** (`src/config.py`, `src/db/`, `src/ledger/`):
  - Konfigurierbare `LeagueConfig` (Startbudget, Punkteprämie, Platzierungsboni, Kickbase-Verkaufs-Varianz, Dispo-Limit)
  - Relationales SQLite-Schema inkl. Foreign-Key- & `CHECK`-Constraints sowie Persistenz-Helper
  - Schatten-Kontostands-Intervall (`cash_low`, `cash_mid`, `cash_high`) mit Anpfiff- und Solvenz-Drift-Korrektur
  - Bieter-Profiling (`avg_overpay_pct`, `std_overpay_pct`, `max_bid_ratio`, `pos_bias`, `deadline_panic_factor`)
- **Meilenstein 2 — Ingestion, Markt-Snapshots & Spieler-Scoring** (`src/ingest/`):
  - Read-Only-Provider (`JsonSnapshotProvider`, `ReadOnlyHttpSnapshotProvider`, `KickbaseDataProvider`-Protocol)
  - Multi-Faktor-`PlayerScorer` (Form, Saisonschnitt, Startelf-Wahrscheinlichkeit, Verletzungsstatus, Fixture-Difficulty, Marktwert-Trend, Fair-Value-Schätzung)
- **Meilenstein 3 — Gebots-Simulation & Kader-Optimierer** (`src/optimizer/`):
  - `OpponentBidEstimator`: Simuliert Konkurrenzgebote aus Schatten-Budget, `BidderProfile` und Positionsbedarf (`recommended_bid_safe`, `recommended_bid_aggressive`, `win_probability_at_safe`)
  - `SquadOptimizer`: Exakter diskreter Formations- und Kauf-/Verkaufs-Optimierer für alle legalen Kickbase-Formationen (`3-4-3` bis `5-4-1`) inkl. automatischer Minus-Auflösung vor Anpfiff
- **Meilenstein 4 — Alert-Engine & Benachrichtigung** (`src/alerts/`):
  - `AlertDetector`: Deduplizierte Alerts für `DEADLINE_OPPORTUNITY`, `VALUE_TARGET`, `RIVAL_LOW_CASH`, `SQUAD_UPGRADE` und `NEGATIVE_CASH_WARNING`
  - `ConsoleNotifier`, Markdown-Digest und `TelegramNotifier` (inkl. `dry_run`-Modus)
- **Meilenstein 5 — End-to-End-Pipeline & CLI** (`src/pipeline.py`, `src/cli.py`):
  - `DecisionBotPipeline` orchestriert alle Module inkl. SQLite-Persistenz und Alert-Deduplizierung
  - CLI für Demo-Lauf (`python3 -m src.cli demo`), Snapshot-Analyse (`analyze`), Einzel-Lauf (`run-once`) und Server-Modus (`serve`)
- **Meilenstein 6 — Kickbase API v4 (Read-Only), Web-Dashboard & Ubuntu-Deployment** (`src/ingest/kickbase_v4.py`, `src/settings.py`, `src/web/`, `index.html`, `web/`, `deploy/`):
  - Read-Only-Client für die inoffizielle Kickbase API v4 (Login + `GET` auf Markt, Kader, Budget, Ranking & Activity-Feed)
  - Modernes Web-Dashboard (Übersicht, Transfermarkt inkl. interaktivem Gebots-Check, Spielfeld-Aufstellung, Gegner-Schatten-Ledger, Alert-Historie & Einstellungs-UI)
  - Integrierter 15-Minuten-Background-Scheduler + Telegram-Alerts + optionaler Basic-Auth-Schutz
  - One-Command Ubuntu-Installer (`deploy/install.sh`) mit `systemd`-Service

## Projektstruktur

```text
.
├── docs/
│   └── spec.md                    # Spezifikation (Ledger, Scoring, Optimizer, Alerts)
├── src/
│   ├── __init__.py
│   ├── config.py                  # LeagueConfig
│   ├── pipeline.py                # End-to-End DecisionBotPipeline
│   ├── cli.py                     # CLI (demo & analyze)
│   ├── db/
│   │   ├── __init__.py
│   │   ├── schema.sql             # SQLite-Schema
│   │   └── database.py            # DB-Helper & Persistenz
│   ├── ledger/
│   │   ├── __init__.py
│   │   ├── models.py              # ManagerState, TransferEvent, MatchdayReward, BidderProfile
│   │   ├── cash_ledger.py         # Intervall-Fortschreibung + Drift-Korrektur
│   │   └── bidder_profiler.py     # Bieter-Profil-Berechnung
│   ├── ingest/
│   │   ├── __init__.py
│   │   ├── models.py              # PlayerInfo, MarketListing, PlayerScore
│   │   ├── provider.py            # Read-Only JSON & HTTP Provider
│   │   └── scoring.py             # Multi-Faktor PlayerScorer
│   ├── optimizer/
│   │   ├── __init__.py
│   │   ├── bid_estimator.py       # Konkurrenzgebot-Simulation
│   │   └── squad_optimizer.py     # Exakter Formations- & Transfer-Optimierer
│   └── alerts/
│       ├── __init__.py
│       ├── models.py              # AlertMessage, AlertKind, AlertSeverity
│       ├── detector.py            # Alert-Erkennung & Deduplizierung
│       └── notifier.py            # Console, Markdown & Telegram Bot API
├── tests/
│   ├── fixtures/
│   │   └── sample_league.py       # Deterministische Liga-Testdaten
│   ├── test_ledger.py             # Tests Meilenstein 1
│   ├── test_ingest_scoring.py     # Tests Meilenstein 2
│   ├── test_optimizer.py          # Tests Meilenstein 3
│   └── test_alerts_pipeline.py    # Tests Meilensteine 4 & 5
├── pyproject.toml
└── README.md
```

## Ausführung & Server-Deployment

Das gesamte Projekt läuft ausschließlich mit der **Python-3.11-Standardbibliothek** (keine Pflicht-Drittpakete zur Laufzeit):

```bash
# Web-Dashboard + 15-Minuten-Scheduler lokal starten (Port 8080)
python3 -m src.cli serve --host 0.0.0.0 --port 8080

# End-to-End Demo-Szenario auf der Konsole ausführen
python3 -m src.cli demo

# Einmaligen konfigurierten Lauf (inkl. Telegram-Alerts) ausführen
python3 -m src.cli run-once

# Eigenen JSON-Snapshot analysieren
python3 -m src.cli analyze --config league.json --snapshot snapshot.json --self-id mgr_me --db data/kickbase.db
```

### Ubuntu-Server (24.04 / 26.04 LTS) Installation

```bash
git clone <dein-repo> /opt/kickbase-bot
cd /opt/kickbase-bot
sudo bash deploy/install.sh
```

Das Skript richtet einen eigenen System-User (`kickbase`), ein generiertes Dashboard-Passwort in `/opt/kickbase-bot/.env` sowie den `systemd`-Service `kickbase-bot.service` auf Port `8080` ein. Kickbase-Zugangsdaten und Telegram-Bot-Token können direkt im Web-Dashboard unter **Einstellungen** eingetragen und getestet werden.

Weitere fachliche Details stehen in [docs/spec.md](docs/spec.md).
