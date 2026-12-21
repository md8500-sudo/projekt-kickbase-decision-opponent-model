"""Domain models for Kickbase decision-support alerts."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum


class AlertSeverity(str, Enum):
    """Priority level of a generated decision alert."""

    INFO = "INFO"
    OPPORTUNITY = "OPPORTUNITY"
    URGENT = "URGENT"


class AlertKind(str, Enum):
    """Category of Kickbase decision-support alert."""

    VALUE_TARGET = "VALUE_TARGET"
    DEADLINE_OPPORTUNITY = "DEADLINE_OPPORTUNITY"
    RIVAL_LOW_CASH = "RIVAL_LOW_CASH"
    SQUAD_UPGRADE = "SQUAD_UPGRADE"
    NEGATIVE_CASH_WARNING = "NEGATIVE_CASH_WARNING"


@dataclass(frozen=True)
class AlertMessage:
    """Actionable notification produced by the decision bot (never executes trades)."""

    alert_id: str
    league_id: str
    kind: AlertKind
    severity: AlertSeverity
    title: str
    body: str
    dedup_key: str
    created_at: datetime
    player_id: str | None = None
    manager_id: str | None = None
    recommended_bid: int | None = None
