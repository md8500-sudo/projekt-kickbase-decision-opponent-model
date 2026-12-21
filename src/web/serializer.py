"""Serialize pipeline reports, league state, and alert logs into dashboard JSON."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from src.config import LeagueConfig
from src.ingest.models import MarketListing, PlayerInfo, PlayerScore
from src.ingest.provider import LeagueSnapshotBundle
from src.pipeline import PipelineReport


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat() if dt is not None else None


def _serialize_player_card(
    player: PlayerInfo,
    score: PlayerScore | None,
) -> dict[str, Any]:
    return {
        "player_id": player.player_id,
        "first_name": player.first_name,
        "last_name": player.last_name,
        "full_name": player.full_name,
        "team_name": player.team_name,
        "position": player.position.value,
        "market_value": player.market_value,
        "market_value_trend": player.market_value_trend,
        "status": player.status.value,
        "avg_points": round(player.avg_points, 1),
        "last_5_points": [round(v, 1) for v in player.last_5_points],
        "starter_probability": round(player.starter_probability, 2),
        "fixture_difficulty": round(player.fixture_difficulty, 1),
        "expected_points": round(score.expected_points, 1) if score is not None else round(player.avg_points, 1),
        "value_score": round(score.value_score, 1) if score is not None else 0.0,
        "momentum_score": round(score.momentum_score, 1) if score is not None else 0.0,
        "risk_penalty": round(score.risk_penalty, 1) if score is not None else 0.0,
        "total_score": round(score.total_score, 1) if score is not None else 0.0,
        "fair_value_eur": score.fair_value_eur if score is not None else player.market_value,
        "recommendation": score.recommendation.value if score is not None else "HOLD",
    }


def build_dashboard_payload(
    *,
    report: PipelineReport,
    bundle: LeagueSnapshotBundle,
    config: LeagueConfig,
    alert_history: list[dict[str, Any]],
    mode: str,
    poll_interval_minutes: int,
    last_run_at: datetime | None,
    next_run_at: datetime | None,
    run_count: int,
    last_error: str | None,
    telegram_enabled: bool,
    telegram_dry_run: bool,
    is_live_server: bool = True,
) -> dict[str, Any]:
    """Build the complete JSON state payload consumed by the web dashboard UI."""
    players_by_id = {p.player_id: p for p in bundle.players}
    listings_by_pid: dict[str, MarketListing] = {
        listing.player_id: listing for listing in bundle.market_listings
    }

    # 1. Managers (Shadow Cash Ledger + Bidder Profiles)
    managers_list: list[dict[str, Any]] = []
    for mgr_id, state in sorted(
        report.manager_states.items(),
        key=lambda item: (item[0] != report.self_manager_id, -item[1].cash_mid, item[0]),
    ):
        profile = report.bidder_profiles.get(mgr_id)
        max_debt = int(round(state.squad_value * config.max_debt_ratio))
        max_bid_budget = state.cash_high + max_debt
        roster_pids = bundle.manager_rosters.get(mgr_id, [])

        managers_list.append(
            {
                "manager_id": mgr_id,
                "name": state.name,
                "is_self": mgr_id == report.self_manager_id,
                "cash_low": state.cash_low,
                "cash_mid": state.cash_mid,
                "cash_high": state.cash_high,
                "uncertainty_spread": state.uncertainty_spread,
                "squad_value": state.squad_value,
                "squad_count": len(roster_pids),
                "max_debt": max_debt,
                "max_bid_budget": max_bid_budget,
                "transfer_count": state.transfer_count,
                "drift_correction_total": state.drift_correction_total,
                "last_updated": _iso(state.last_updated),
                "profile": {
                    "sample_size": profile.sample_size if profile else 0,
                    "avg_overpay_pct": round(profile.avg_overpay_pct * 100.0, 1) if profile else 0.0,
                    "std_overpay_pct": round(profile.std_overpay_pct * 100.0, 1) if profile else 0.0,
                    "max_bid_ratio": round(profile.max_bid_ratio, 2) if profile else 1.0,
                    "deadline_panic_factor": round(profile.deadline_panic_factor * 100.0, 1) if profile else 0.0,
                    "pos_bias": (
                        {pos.value: round(val * 100.0, 1) for pos, val in profile.pos_bias.items()}
                        if profile
                        else {}
                    ),
                },
            }
        )

    # 2. Market listings + bid forecasts
    market_cards: list[dict[str, Any]] = []
    for pid, forecast in report.bid_forecasts.items():
        player = players_by_id.get(pid)
        score = report.player_scores.get(pid)
        listing = listings_by_pid.get(pid)
        if player is None:
            continue
        hours_left = (
            listing.hours_until_expiry(bundle.captured_at)
            if listing is not None
            else None
        )
        card = _serialize_player_card(player, score)
        card.update(
            {
                "asking_price": forecast.asking_price,
                "listed_by_manager_id": listing.listed_by_manager_id if listing else None,
                "expires_at": _iso(listing.expires_at) if listing else None,
                "hours_until_expiry": round(hours_left, 1) if hours_left is not None else None,
                "recommended_bid_safe": forecast.recommended_bid_safe,
                "recommended_bid_aggressive": forecast.recommended_bid_aggressive,
                "win_probability_at_safe": round(forecast.win_probability_at_safe * 100.0, 1),
                "should_bid": forecast.should_bid,
                "reasoning": forecast.reasoning,
                "top_rival_id": forecast.top_rival_id,
                "top_rival_bid_mid": forecast.top_rival_bid_mid,
                "top_rival_bid_high": forecast.top_rival_bid_high,
                "rivals": [
                    {
                        "manager_id": r.manager_id,
                        "manager_name": r.manager_name,
                        "can_afford": r.can_afford,
                        "max_bid_capacity_high": r.max_bid_capacity_high,
                        "position_need_multiplier": round(r.position_need_multiplier, 2),
                        "estimated_bid_mid": r.estimated_bid_mid,
                        "estimated_bid_high": r.estimated_bid_high,
                    }
                    for r in forecast.rival_estimates
                ],
            }
        )
        market_cards.append(card)

    market_cards.sort(
        key=lambda c: (
            not c["should_bid"],
            -c["total_score"],
            c["hours_until_expiry"] if c["hours_until_expiry"] is not None else 9999.0,
        )
    )

    # 3. Own Squad & Transfer Plan (with Starting XI + Bench cards)
    own_roster_ids = bundle.manager_rosters.get(report.self_manager_id, [])
    own_squad_cards = [
        _serialize_player_card(players_by_id[pid], report.player_scores.get(pid))
        for pid in own_roster_ids
        if pid in players_by_id
    ]

    transfer_plan_payload: dict[str, Any] | None = None
    if report.transfer_plan is not None:
        plan = report.transfer_plan
        bought_ids = {b.player_id for b in plan.buys}
        sold_ids = {s.player_id for s in plan.sells}
        post_squad_ids = [pid for pid in own_roster_ids if pid not in sold_ids] + [
            b.player_id for b in plan.buys if b.player_id not in own_roster_ids
        ]
        xi_set = set(plan.starting_xi)

        xi_cards = [
            {
                **_serialize_player_card(players_by_id[pid], report.player_scores.get(pid)),
                "is_new_signing": pid in bought_ids,
            }
            for pid in plan.starting_xi
            if pid in players_by_id
        ]
        bench_cards = [
            {
                **_serialize_player_card(players_by_id[pid], report.player_scores.get(pid)),
                "is_new_signing": pid in bought_ids,
            }
            for pid in post_squad_ids
            if pid not in xi_set and pid in players_by_id
        ]

        transfer_plan_payload = {
            "formation": plan.formation,
            "starting_xi": xi_cards,
            "bench": bench_cards,
            "buys": [
                {
                    "player_id": b.player_id,
                    "player_name": b.player_name,
                    "position": players_by_id[b.player_id].position.value if b.player_id in players_by_id else "MID",
                    "team_name": players_by_id[b.player_id].team_name if b.player_id in players_by_id else "",
                    "expected_price": b.expected_price,
                    "expected_points": round(b.expected_points, 1),
                    "reason": b.reason,
                }
                for b in plan.buys
            ],
            "sells": [
                {
                    "player_id": s.player_id,
                    "player_name": s.player_name,
                    "position": players_by_id[s.player_id].position.value if s.player_id in players_by_id else "MID",
                    "team_name": players_by_id[s.player_id].team_name if s.player_id in players_by_id else "",
                    "expected_price": s.expected_price,
                    "expected_points": round(s.expected_points, 1),
                    "reason": s.reason,
                }
                for s in plan.sells
            ],
            "baseline_points": round(plan.baseline_points, 1),
            "projected_points": round(plan.projected_points, 1),
            "points_gain": round(plan.points_gain, 1),
            "starting_cash": plan.starting_cash,
            "projected_cash_after": plan.projected_cash_after,
            "is_kickoff_compliant": plan.is_kickoff_compliant,
            "notes": list(plan.notes),
        }

    # 4. Alerts (prefer persisted DB history; fallback to current run alerts)
    alerts_payload = list(alert_history)
    if not alerts_payload and report.alerts:
        alerts_payload = [
            {
                "alert_id": a.alert_id,
                "league_id": a.league_id,
                "kind": a.kind.value,
                "severity": a.severity.value,
                "title": a.title,
                "body": a.body,
                "player_id": a.player_id,
                "manager_id": a.manager_id,
                "recommended_bid": a.recommended_bid,
                "dedup_key": a.dedup_key,
                "created_at": _iso(a.created_at),
            }
            for a in report.alerts
        ]

    # 5. Summary KPIs
    self_state = report.manager_states.get(report.self_manager_id)
    buy_targets_count = sum(1 for c in market_cards if c["should_bid"])
    urgent_alerts_count = sum(1 for a in alerts_payload if a.get("severity") == "URGENT")

    return {
        "meta": {
            "is_live_server": is_live_server,
            "mode": mode,
            "poll_interval_minutes": poll_interval_minutes,
            "last_run_at": _iso(last_run_at),
            "next_run_at": _iso(next_run_at),
            "captured_at": _iso(bundle.captured_at),
            "run_count": run_count,
            "last_error": last_error,
            "telegram_enabled": telegram_enabled,
            "telegram_dry_run": telegram_dry_run,
            "dispatched_last_run": report.dispatched_count,
        },
        "league": {
            "league_id": config.league_id,
            "league_name": config.league_name,
            "self_manager_id": report.self_manager_id,
            "starting_budget": config.starting_budget,
            "points_reward_per_point": config.points_reward_per_point,
            "max_debt_ratio": config.max_debt_ratio,
        },
        "kpis": {
            "self_cash_mid": self_state.cash_mid if self_state else 0,
            "self_cash_low": self_state.cash_low if self_state else 0,
            "self_cash_high": self_state.cash_high if self_state else 0,
            "self_squad_value": self_state.squad_value if self_state else 0,
            "self_max_bid_budget": (
                self_state.cash_high + int(round(self_state.squad_value * config.max_debt_ratio))
                if self_state
                else 0
            ),
            "buy_targets_count": buy_targets_count,
            "market_listings_count": len(market_cards),
            "alerts_count": len(alerts_payload),
            "urgent_alerts_count": urgent_alerts_count,
            "baseline_points": transfer_plan_payload["baseline_points"] if transfer_plan_payload else 0.0,
            "projected_points": transfer_plan_payload["projected_points"] if transfer_plan_payload else 0.0,
            "points_gain": transfer_plan_payload["points_gain"] if transfer_plan_payload else 0.0,
            "formation": transfer_plan_payload["formation"] if transfer_plan_payload else "-",
        },
        "market": market_cards,
        "own_squad": own_squad_cards,
        "transfer_plan": transfer_plan_payload,
        "managers": managers_list,
        "alerts": alerts_payload,
    }
