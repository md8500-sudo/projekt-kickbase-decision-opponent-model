"""Read-only Kickbase API v4 provider (authentication + GET endpoints only).

Strictly read-only by design: this module ONLY calls ``POST /v4/user/login``
for session authentication and ``GET`` endpoints to read league state, market
listings, squads, rankings, and the activity feed. No bidding, selling, or
transfer-execution endpoints exist here.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from src.ingest.models import MarketListing, PlayerInfo, PlayerStatus
from src.ingest.provider import LeagueSnapshotBundle
from src.ledger.models import MatchdayReward, Position, TransferEvent, TransferType

if TYPE_CHECKING:
    from src.pipeline import ManagerSeed

DEFAULT_KICKBASE_BASE_URL = "https://api.kickbase.com"

HttpRequestFn = Callable[
    [str, str, dict[str, str], dict[str, Any] | None, float],
    dict[str, Any],
]

_POSITION_MAP: dict[int | str, Position] = {
    1: Position.GK,
    2: Position.DEF,
    3: Position.MID,
    4: Position.FWD,
    "1": Position.GK,
    "2": Position.DEF,
    "3": Position.MID,
    "4": Position.FWD,
    "GK": Position.GK,
    "DEF": Position.DEF,
    "MID": Position.MID,
    "FWD": Position.FWD,
}


def _map_position(raw_pos: Any) -> Position:
    if raw_pos in _POSITION_MAP:
        return _POSITION_MAP[raw_pos]
    return Position.MID


def _map_status(raw_status: Any) -> PlayerStatus:
    """Map Kickbase v4 numeric player status codes to ``PlayerStatus``."""
    if isinstance(raw_status, str):
        upper = raw_status.upper()
        if upper in {"FIT", "QUESTIONABLE", "INJURED", "SUSPENDED"}:
            return PlayerStatus(upper)
        if raw_status.isdigit():
            raw_status = int(raw_status)
        else:
            return PlayerStatus.FIT

    code = int(raw_status) if isinstance(raw_status, (int, float)) else 0
    if code == 0:
        return PlayerStatus.FIT
    if code in {1, 2, 256}:
        return PlayerStatus.INJURED
    if code in {32, 64, 128}:
        return PlayerStatus.SUSPENDED
    return PlayerStatus.QUESTIONABLE


def _starter_prob_from_status(status: PlayerStatus, raw_prob: Any) -> float:
    if raw_prob is not None:
        try:
            val = float(raw_prob)
            if val > 1.0:
                val = val / 100.0
            return max(0.0, min(1.0, val))
        except (TypeError, ValueError):
            pass
    if status == PlayerStatus.FIT:
        return 0.85
    if status == PlayerStatus.QUESTIONABLE:
        return 0.50
    return 0.05


def _parse_iso_or_epoch(value: Any, *, fallback: datetime) -> datetime:
    if value is None:
        return fallback
    if isinstance(value, (int, float)):
        if value > 10_000_000_000:
            value = value / 1000.0
        if value > 1_000_000_000:
            return datetime.fromtimestamp(float(value), tz=UTC)
        # Some Kickbase v4 responses encode `exs` as remaining seconds until expiry
        if value >= 0:
            return fallback + timedelta(seconds=float(value))
        return fallback
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return fallback
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(text)
            return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)
        except ValueError:
            return fallback
    return fallback


def _default_http_request(
    method: str,
    url: str,
    headers: dict[str, str],
    body: dict[str, Any] | None,
    timeout: float,
) -> dict[str, Any]:
    encoded = json.dumps(body).encode("utf-8") if body is not None else None
    req_headers = {"Accept": "application/json", **headers}
    if encoded is not None:
        req_headers.setdefault("Content-Type", "application/json")
    request = urllib.request.Request(url, data=encoded, headers=req_headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw_text = response.read().decode("utf-8")
            data = json.loads(raw_text) if raw_text.strip() else {}
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", errors="replace")[:300]
        except Exception:
            detail = str(exc)
        raise RuntimeError(f"Kickbase API HTTP {exc.code} bei {url}: {detail}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"Expected JSON object from {url}")
    return data


@dataclass(frozen=True)
class KickbaseLeagueSummary:
    """Minimal league descriptor returned by ``/v4/user/login``."""

    league_id: str
    name: str
    user_id: str
    user_name: str
    budget: int
    team_value: int


@dataclass(frozen=True)
class KickbaseAuthSession:
    """Cached Kickbase v4 bearer token session."""

    token: str
    expires_at: datetime
    user_id: str
    user_name: str
    leagues: tuple[KickbaseLeagueSummary, ...]


class KickbaseV4Provider:
    """Read-only client for the unofficial Kickbase API v4.

    Implements ``KickbaseDataProvider`` and also exposes ``fetch_snapshot_with_seeds``
    so the pipeline gets accurate manager names, budgets, and team values.
    """

    def __init__(
        self,
        email: str,
        password: str,
        *,
        base_url: str = DEFAULT_KICKBASE_BASE_URL,
        timeout_seconds: float = 15.0,
        feed_pages: int = 3,
        http_request: HttpRequestFn | None = None,
    ) -> None:
        if not email.strip():
            raise ValueError("Kickbase E-Mail darf nicht leer sein")
        if not password.strip():
            raise ValueError("Kickbase Passwort darf nicht leer sein")
        self.email = email.strip()
        self.password = password
        self.base_url = base_url.rstrip("/")
        self.timeout_seconds = timeout_seconds
        self.feed_pages = max(1, feed_pages)
        self._http: HttpRequestFn = http_request if http_request is not None else _default_http_request
        self._session: KickbaseAuthSession | None = None

    def login(self, *, force: bool = False) -> KickbaseAuthSession:
        """Authenticate against ``POST /v4/user/login`` and cache the bearer token."""
        now = datetime.now(tz=UTC)
        if (
            not force
            and self._session is not None
            and self._session.expires_at > now + timedelta(minutes=5)
        ):
            return self._session

        payload = {
            "em": self.email,
            "pass": self.password,
            "loy": False,
            "rep": {},
        }
        data = self._http(
            "POST",
            f"{self.base_url}/v4/user/login",
            {},
            payload,
            self.timeout_seconds,
        )

        token = str(data.get("tkn") or data.get("token") or "").strip()
        if not token:
            raise RuntimeError("Kickbase Login fehlgeschlagen: kein Token (tkn) in der Antwort.")

        expires_at = _parse_iso_or_epoch(
            data.get("tknex"),
            fallback=now + timedelta(days=1),
        )
        user_obj = data.get("u") if isinstance(data.get("u"), dict) else {}
        user_id = str(user_obj.get("id") or user_obj.get("i") or "self")
        user_name = str(user_obj.get("name") or user_obj.get("n") or self.email)

        leagues: list[KickbaseLeagueSummary] = []
        raw_leagues = data.get("srvl") if isinstance(data.get("srvl"), list) else []
        for entry in raw_leagues:
            if not isinstance(entry, dict):
                continue
            lid = str(entry.get("id") or entry.get("i") or "").strip()
            if not lid:
                continue
            l_name = str(entry.get("name") or entry.get("n") or f"Liga {lid}")
            lm = entry.get("lm") if isinstance(entry.get("lm"), dict) else {}
            budget = int(lm.get("b") or entry.get("b") or 0)
            tv = int(lm.get("tv") or entry.get("tv") or 0)
            leagues.append(
                KickbaseLeagueSummary(
                    league_id=lid,
                    name=l_name,
                    user_id=user_id,
                    user_name=user_name,
                    budget=budget,
                    team_value=tv,
                )
            )

        self._session = KickbaseAuthSession(
            token=token,
            expires_at=expires_at,
            user_id=user_id,
            user_name=user_name,
            leagues=tuple(leagues),
        )
        return self._session

    def _get(self, path: str) -> dict[str, Any]:
        session = self.login()
        headers = {"Authorization": f"Bearer {session.token}"}
        return self._http(
            "GET",
            f"{self.base_url}{path}",
            headers,
            None,
            self.timeout_seconds,
        )

    def _safe_get(self, path: str) -> dict[str, Any]:
        try:
            return self._get(path)
        except Exception:
            return {}

    def fetch_snapshot(self, league_id: str) -> LeagueSnapshotBundle:
        """Fetch a ``LeagueSnapshotBundle`` via Kickbase API v4 GET endpoints."""
        bundle, _, _ = self.fetch_snapshot_with_context(league_id)
        return bundle

    def fetch_snapshot_with_context(
        self,
        league_id: str,
        *,
        default_starting_budget: int = 50_000_000,
    ) -> tuple[LeagueSnapshotBundle, list[ManagerSeed], str]:
        """Fetch snapshot bundle, inferred manager seeds, and authenticated ``self_manager_id``."""
        from src.pipeline import ManagerSeed

        session = self.login()
        now = datetime.now(tz=UTC)
        lid = urllib.parse.quote(league_id, safe="")

        market_raw = self._get(f"/v4/leagues/{lid}/market")
        squad_raw = self._safe_get(f"/v4/leagues/{lid}/squad")
        budget_raw = self._safe_get(f"/v4/leagues/{lid}/me/budget")
        ranking_raw = self._safe_get(f"/v4/leagues/{lid}/ranking")

        feed_items: list[dict[str, Any]] = []
        start = 0
        for _ in range(self.feed_pages):
            page = self._safe_get(f"/v4/leagues/{lid}/activitiesFeed?start={start}")
            batch = page.get("af") if isinstance(page.get("af"), list) else []
            if not batch:
                break
            dict_items = [item for item in batch if isinstance(item, dict)]
            feed_items.extend(dict_items)
            if len(batch) < 20:
                break
            start += len(batch)

        players_by_id: dict[str, PlayerInfo] = {}
        listings: list[MarketListing] = []
        rosters: dict[str, list[str]] = {}

        # 1. Own squad players
        own_squad_items = squad_raw.get("it") if isinstance(squad_raw.get("it"), list) else []
        own_pids: list[str] = []
        for raw_p in own_squad_items:
            if not isinstance(raw_p, dict):
                continue
            player = self._parse_player(raw_p, now=now)
            if player is None:
                continue
            players_by_id[player.player_id] = player
            own_pids.append(player.player_id)
        if own_pids:
            rosters[session.user_id] = own_pids

        # 2. Market players & listings
        market_items = market_raw.get("it") if isinstance(market_raw.get("it"), list) else []
        for raw_m in market_items:
            if not isinstance(raw_m, dict):
                continue
            player = self._parse_player(raw_m, now=now)
            if player is None:
                continue
            players_by_id[player.player_id] = player

            asking_price = int(raw_m.get("prc") or player.market_value)
            expires_at = _parse_iso_or_epoch(raw_m.get("exs"), fallback=now + timedelta(hours=24))
            seller_obj = raw_m.get("u")
            listed_by: str | None = None
            if isinstance(seller_obj, dict) and seller_obj.get("i"):
                listed_by = str(seller_obj["i"])
            elif isinstance(seller_obj, str) and seller_obj.strip():
                listed_by = seller_obj.strip()

            listings.append(
                MarketListing(
                    league_id=league_id,
                    player_id=player.player_id,
                    market_value=player.market_value,
                    asking_price=max(0, asking_price),
                    captured_at=now,
                    expires_at=expires_at,
                    listed_by_manager_id=listed_by,
                )
            )

        # 3. League managers & rival squads
        seeds_by_id: dict[str, ManagerSeed] = {}
        own_budget = self._extract_own_budget(budget_raw, session, league_id, default_starting_budget)
        own_tv = sum(players_by_id[pid].market_value for pid in own_pids if pid in players_by_id)

        raw_users = ranking_raw.get("us") if isinstance(ranking_raw.get("us"), list) else []
        for raw_u in raw_users:
            if not isinstance(raw_u, dict):
                continue
            mid = str(raw_u.get("i") or raw_u.get("id") or "").strip()
            if not mid:
                continue
            m_name = str(raw_u.get("n") or raw_u.get("name") or mid)
            tv = int(raw_u.get("tv") or 0)
            is_self = mid == session.user_id
            seeds_by_id[mid] = ManagerSeed(
                manager_id=mid,
                name=m_name,
                initial_cash=own_budget if is_self else default_starting_budget,
                initial_squad_value=tv if tv > 0 else (own_tv if is_self else 0),
                is_self=is_self,
            )
            if not is_self:
                rival_squad = self._safe_get(f"/v4/leagues/{lid}/managers/{urllib.parse.quote(mid, safe='')}/squad")
                r_items = rival_squad.get("it") if isinstance(rival_squad.get("it"), list) else []
                r_pids: list[str] = []
                for rp in r_items:
                    if not isinstance(rp, dict):
                        continue
                    player = self._parse_player(rp, now=now)
                    if player is None:
                        continue
                    players_by_id.setdefault(player.player_id, player)
                    r_pids.append(player.player_id)
                if r_pids:
                    rosters[mid] = r_pids

        if session.user_id not in seeds_by_id:
            seeds_by_id[session.user_id] = ManagerSeed(
                manager_id=session.user_id,
                name=session.user_name,
                initial_cash=own_budget,
                initial_squad_value=own_tv,
                is_self=True,
            )

        # 4. Activity feed -> TransferEvents & MatchdayRewards
        transfers, rewards = self._parse_activity_feed(
            league_id=league_id,
            feed_items=feed_items,
            players_by_id=players_by_id,
            seeds_by_id=seeds_by_id,
            default_starting_budget=default_starting_budget,
            now=now,
        )

        # For self manager, because Kickbase provides exact current budget from /me/budget,
        # adjust initial_cash when we have no full historical ledger or keep seed budget aligned
        # if there are no transfers/rewards for self.
        bundle = LeagueSnapshotBundle(
            league_id=league_id,
            captured_at=now,
            players=list(players_by_id.values()),
            market_listings=listings,
            transfers=transfers,
            rewards=rewards,
            manager_rosters=rosters,
        )
        return bundle, list(seeds_by_id.values()), session.user_id

    def _extract_own_budget(
        self,
        budget_raw: dict[str, Any],
        session: KickbaseAuthSession,
        league_id: str,
        fallback: int,
    ) -> int:
        if isinstance(budget_raw.get("b"), (int, float)):
            return int(budget_raw["b"])
        for lg in session.leagues:
            if lg.league_id == league_id and lg.budget != 0:
                return lg.budget
        return fallback

    def _parse_player(self, raw: dict[str, Any], *, now: datetime) -> PlayerInfo | None:
        pid = str(raw.get("i") or raw.get("pi") or raw.get("id") or "").strip()
        if not pid:
            return None

        first_name = str(raw.get("fn") or raw.get("firstName") or "").strip()
        last_name = str(raw.get("ln") or raw.get("n") or raw.get("lastName") or pid).strip()
        team_name = str(raw.get("tn") or raw.get("tid") or "BULI").strip()
        position = _map_position(raw.get("pos"))
        market_value = max(0, int(raw.get("mv") or raw.get("prc") or 0))
        mv_trend = int(raw.get("mvt") or raw.get("tfhmvt") or 0)
        status = _map_status(raw.get("st"))
        avg_points = float(raw.get("ap") or raw.get("p") or 0.0)

        raw_last5 = raw.get("ph") or raw.get("last_5_points") or []
        last_5: list[float] = []
        if isinstance(raw_last5, list):
            for entry in raw_last5[-5:]:
                if isinstance(entry, dict) and entry.get("p") is not None:
                    last_5.append(float(entry["p"]))
                elif isinstance(entry, (int, float)):
                    last_5.append(float(entry))

        starter_prob = _starter_prob_from_status(status, raw.get("prob"))
        fixture_diff = float(raw.get("fd") or 3.0)
        fixture_diff = max(1.0, min(5.0, fixture_diff))

        return PlayerInfo(
            player_id=pid,
            first_name=first_name,
            last_name=last_name,
            team_name=team_name,
            position=position,
            market_value=market_value,
            market_value_trend=mv_trend,
            status=status,
            avg_points=avg_points,
            last_5_points=tuple(last_5),
            starter_probability=starter_prob,
            fixture_difficulty=fixture_diff,
            updated_at=now,
        )

    def _parse_activity_feed(
        self,
        *,
        league_id: str,
        feed_items: list[dict[str, Any]],
        players_by_id: dict[str, PlayerInfo],
        seeds_by_id: dict[str, ManagerSeed],
        default_starting_budget: int,
        now: datetime,
    ) -> tuple[list[TransferEvent], list[MatchdayReward]]:
        from src.pipeline import ManagerSeed

        transfers: list[TransferEvent] = []
        rewards: list[MatchdayReward] = []
        seen_transfer_ids: set[str] = set()

        for idx, item in enumerate(feed_items):
            event_type = int(item.get("t") or item.get("ty") or 0)
            data = item.get("data") if isinstance(item.get("data"), dict) else item
            occurred_at = _parse_iso_or_epoch(item.get("dt"), fallback=now)
            event_id = str(item.get("i") or item.get("id") or f"kb_ev_{idx}_{int(occurred_at.timestamp())}")

            # Transfer events in Kickbase v4 feed (typically t=15 or containing byr/slr/trp)
            has_transfer_fields = any(k in data for k in ("byr", "slr", "trp"))
            if event_type in {2, 12, 15} or has_transfer_fields:
                if event_id in seen_transfer_ids:
                    continue
                player_id = str(data.get("pi") or data.get("p") or "").strip()
                if not player_id:
                    continue

                buyer_id = str(data["byr"]).strip() if data.get("byr") else None
                seller_id = str(data["slr"]).strip() if data.get("slr") else None
                buyer_name = str(data.get("byrn") or buyer_id or "")
                seller_name = str(data.get("slrn") or seller_id or "")

                if buyer_id and buyer_id not in seeds_by_id:
                    seeds_by_id[buyer_id] = ManagerSeed(
                        manager_id=buyer_id,
                        name=buyer_name or buyer_id,
                        initial_cash=default_starting_budget,
                    )
                if seller_id and seller_id not in seeds_by_id:
                    seeds_by_id[seller_id] = ManagerSeed(
                        manager_id=seller_id,
                        name=seller_name or seller_id,
                        initial_cash=default_starting_budget,
                    )

                if buyer_id and seller_id:
                    tx_type = TransferType.MANAGER_TO_MANAGER
                elif buyer_id:
                    tx_type = TransferType.BUY_FROM_MARKET
                elif seller_id:
                    tx_type = TransferType.SELL_TO_MARKET
                else:
                    continue

                known_player = players_by_id.get(player_id)
                position = (
                    known_player.position
                    if known_player is not None
                    else _map_position(data.get("pos"))
                )
                raw_price = data.get("trp") if data.get("trp") is not None else data.get("prc")
                price = int(raw_price) if isinstance(raw_price, (int, float)) and int(raw_price) >= 0 else None
                mv_candidate = int(
                    data.get("mv")
                    or (known_player.market_value if known_player is not None else 0)
                    or (price or 0)
                    or 500_000
                )
                market_value = max(1, mv_candidate)

                seen_transfer_ids.add(event_id)
                transfers.append(
                    TransferEvent(
                        event_id=event_id,
                        league_id=league_id,
                        player_id=player_id,
                        player_position=position,
                        transfer_type=tx_type,
                        market_value=market_value,
                        occurred_at=occurred_at,
                        price=price,
                        buyer_id=buyer_id,
                        seller_id=seller_id,
                        notes=str(data.get("pn") or "") or None,
                    )
                )

        return transfers, rewards
