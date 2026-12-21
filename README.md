# Kickbase Decision & Opponent-Modeling Bot

Decision-Support- und Gegner-Analyse-Bot für das Bundesliga-Managerspiel **Kickbase**.
Der Bot führt **keine automatischen Trades** aus, sondern pflegt ein Schatten-Kontostands-Ledger (`cash_low`, `cash_mid`, `cash_high`) sowie datengetriebene Bieter-Profile für alle Manager einer Liga.

## Meilenstein 1 (aktueller Umfang)

- **Repository-Struktur & Konfiguration** (`src/config.py`, `pyproject.toml`)
- **Relationales SQLite-Schema & DB-Helper** (`src/db/schema.sql`, `src/db/database.py`)
- **Gegner-Ledger & Bieter-Profiling** (`src/ledger/`):
  - `models.py`: Typisierte Dataclasses für `ManagerState`, `TransferEvent`, `MatchdayReward`, `BidderProfile`
  - `cash_ledger.py`: Intervall-Fortschreibung (`cash_low`, `cash_mid`, `cash_high`), Kickbase-Verkaufs-Varianz, Drift-Korrektur (Anpfiff-Anker & Solvenz-Anker) sowie manuelles Anchoring
  - `bidder_profiler.py`: Kennzahlen `avg_overpay_pct`, `std_overpay_pct`, `max_bid_ratio`, `pos_bias` und `deadline_panic_factor`
- **Deterministische Test-Fixtures & Unit-Tests** (`tests/fixtures/sample_league.py`, `tests/test_ledger.py`)

> Hinweis: Live-API-Clients (`src/ingest/`), ILP-Optimierung (`src/optimizer/`) und Telegram-/Alert-Integration (`src/alerts/`) sind bewusst erst für spätere Meilensteine vorgesehen und liegen aktuell als Platzhalter vor.

## Projektstruktur

```text
.
├── docs/
│   └── spec.md                 # Annahmen, Mathematik & Drift-Korrektur-Logik
├── src/
│   ├── __init__.py
│   ├── config.py               # LeagueConfig (Startbudget, Prämien, Toleranzen)
│   ├── db/
│   │   ├── __init__.py
│   │   ├── schema.sql          # SQLite-Schema
│   │   └── database.py         # Verbindungs-Helper, Init- & Persistenzfunktionen
│   ├── ledger/
│   │   ├── __init__.py
│   │   ├── models.py           # ManagerState, TransferEvent, MatchdayReward, BidderProfile
│   │   ├── cash_ledger.py      # Cash-Fortschreibung + Drift-Korrektur
│   │   └── bidder_profiler.py  # Bieter-Profil-Berechnung
│   ├── ingest/                 # Platzhalter
│   ├── optimizer/              # Platzhalter
│   └── alerts/                 # Platzhalter
├── tests/
│   ├── __init__.py
│   ├── fixtures/
│   │   └── sample_league.py    # Deterministische Liga-Testdaten
│   └── test_ledger.py          # Unit-Tests für DB, Cash-Ledger & Profiler
├── pyproject.toml
└── README.md
```

## Setup & Tests

Das Projekt nutzt für die Kernlogik ausschließlich die **Python-3.11-Standardbibliothek** (`sqlite3`, `dataclasses`, `statistics`, `datetime`, `pathlib`).

```bash
# Entwicklungsumgebung installieren (optional, für pytest & mypy)
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"

# Unit-Tests ausführen
pytest

# Statische Typprüfung ausführen
mypy
```

Weitere Details zu Modellannahmen und Drift-Korrekturen stehen in [docs/spec.md](docs/spec.md).
