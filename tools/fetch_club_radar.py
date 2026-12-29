#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Fetch per-club season statistics for the six-axis club radar (v2 scopes).

Scopes, normalized and ranked separately:
  league : five domestic leagues (one competition per club)
  cup    : combined domestic cup matches already played by that club
  ucl    : UEFA Champions League main competition (league phase)

ESPN's public Core API team-statistics endpoint is league-specific, so cup
values are formed by summing counted competitions and reapplying the same
six metric definitions. Clubs with no appearance in a scope are omitted from
that scope (not stored as zeros). The domestic-league records are also kept
at the top level as ``teams`` for compatibility with the first club-radar UI.

The compact result is written to data/club_radar.json and can be merged into
data/snapshot.json as the optional "club_radar" field.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SNAPSHOT = ROOT / "data" / "snapshot.json"
DEFAULT_OUT = ROOT / "data" / "club_radar.json"
CST = timezone(timedelta(hours=8))
CORE_STATS = (
    "https://sports.core.api.espn.com/v2/sports/soccer/leagues/"
    "{league}/seasons/{season}/types/1/teams/{team}/statistics?lang=en&region=us"
)
LEAGUE_SLUGS = {
    "laliga": "esp.1",
    "epl": "eng.1",
    "bundesliga": "ger.1",
    "seriea": "ita.1",
    "ligue1": "fra.1",
}
LEAGUE_NAMES = {
    "laliga": "西甲",
    "epl": "英超",
    "bundesliga": "德甲",
    "seriea": "意甲",
    "ligue1": "法甲",
}
# Domestic senior cups only. One-off super cups / Community Shield are not included.
# Order is also the display order in a club's cup breakdown.
DOMESTIC_CUPS = {
    "epl": [("eng.fa", "足总杯"), ("eng.league_cup", "英格兰联赛杯")],
    "laliga": [("esp.copa_del_rey", "国王杯")],
    "bundesliga": [("ger.dfb_pokal", "德国杯")],
    "seriea": [("ita.coppa_italia", "意大利杯")],
    "ligue1": [("fra.coupe_de_france", "法国杯")],
}
UCL = ("uefa.champions", "欧冠")

METRICS = [
    {"key": "goals", "label": "总进球数", "unit": "球", "kind": "total", "source_key": "totalGoals"},
    {"key": "assists", "label": "总助攻数", "unit": "次", "kind": "total", "source_key": "goalAssists"},
    {"key": "shots_pg", "label": "场均射门数", "unit": "次", "kind": "per_game", "source_key": "totalShots"},
    {"key": "shots_on_target_pg", "label": "场均射正数", "unit": "次", "kind": "per_game", "source_key": "shotsOnTarget"},
    {"key": "possession_pct", "label": "场均控球率", "unit": "%", "kind": "average", "source_key": "possessionPct"},
    {"key": "fouls_pg", "label": "场均犯规次数", "unit": "次", "kind": "per_game", "source_key": "foulsCommitted"},
]

SCOPE_DESCRIPTIONS = {
    "league": "本赛季国内联赛（西甲、英超、德甲、意甲、法甲），每队只计算本国联赛。",
    "cup": "本赛季国内杯赛已出场记录合计：足总杯、英格兰联赛杯、国王杯、意大利杯、德国杯、法国杯；不含超级杯/社区盾。杯赛尚未开始或球队尚未出场的赛事不计入。",
    "ucl": "本赛季欧冠正赛（联赛阶段）；仅统计有出场记录的球队，不含资格赛。",
}
SCOPE_NOTES = {
    "league": "按 96 家俱乐部同项百分位缩放。",
    "cup": "国内杯赛单独计算，按该范围有出场数据的球队同项百分位缩放。",
    "ucl": "欧冠单独计算，按该范围有出场数据的球队同项百分位缩放。",
}


def fetch_json(url: str, attempts: int = 4) -> dict[str, Any] | None:
    """Fetch JSON, retiring a team/competition pair with no stats as None.

    ESPN returns HTTP 404 with {"error":{"message":"No stats found."}} for a
    valid competition in which this team has no recorded appearance yet.
    Other HTTP errors are retried and then raised.
    """
    last_error: Exception | None = None
    for attempt in range(attempts):
        try:
            request = urllib.request.Request(
                url,
                headers={
                    "User-Agent": "MatchdaySiu-ClubRadar/2.0 (+personal football calendar)",
                    "Accept": "application/json",
                },
            )
            with urllib.request.urlopen(request, timeout=40) as response:
                if response.status != 200:
                    raise RuntimeError(f"HTTP {response.status}")
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as error:
            body = error.read().decode("utf-8", "replace")
            if error.code == 404 and "No stats found" in body:
                return None
            last_error = RuntimeError(f"HTTP {error.code}: {body[:160]}")
            if attempt + 1 < attempts:
                time.sleep(1.5 * (attempt + 1))
        except Exception as error:  # noqa: BLE001 - retry network/JSON failures
            last_error = error
            if attempt + 1 < attempts:
                time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"ESPN request failed after {attempts} attempts: {url}: {last_error}")


def flatten_stats(payload: dict[str, Any]) -> dict[str, float]:
    """Flatten categories[].stats[] from an ESPN Core team-statistics payload."""
    result: dict[str, float] = {}
    splits = payload.get("splits") or {}
    for category in splits.get("categories") or []:
        for stat in category.get("stats") or []:
            name = stat.get("name")
            value = stat.get("value")
            if name and isinstance(value, (int, float)):
                result[str(name)] = float(value)
    return result


def require_stat(stats: dict[str, float], key: str, who: str) -> float:
    if key not in stats:
        raise ValueError(f"{who}: missing ESPN stat {key}")
    return stats[key]


def metric_values(*, goals: float, assists: float, shots: float, shots_on_target: float,
                  fouls: float, possession: float, gp: int) -> tuple[dict[str, Any], dict[str, int]]:
    if gp <= 0:
        raise ValueError("games played must be positive")
    values = {
        "goals": int(round(goals)),
        "assists": int(round(assists)),
        "shots_pg": round(shots / gp, 2),
        "shots_on_target_pg": round(shots_on_target / gp, 2),
        "possession_pct": round(possession, 2),
        "fouls_pg": round(fouls / gp, 2),
    }
    totals = {
        "shots": int(round(shots)),
        "shots_on_target": int(round(shots_on_target)),
        "fouls": int(round(fouls)),
    }
    return values, totals


def base_record(row: dict[str, Any], season_year: int) -> dict[str, Any]:
    return {
        "name": row.get("name", ""),
        "name_en": row.get("name_en", ""),
        "abbr": row.get("abbr", ""),
        "league": row.get("league", ""),
        "league_name": LEAGUE_NAMES.get(str(row.get("league", "")), str(row.get("league", ""))),
        "rank": row.get("rank"),
        "season_year": season_year,
    }


def build_league_record(row: dict[str, Any], stats: dict[str, float], season_year: int) -> dict[str, Any]:
    who = str(row.get("name") or row.get("team_id"))
    apps = int(round(stats.get("appearances", 0)))
    gp = int(row.get("gp") or apps)
    if gp <= 0:
        raise ValueError(f"{who}: missing games played")
    goals = require_stat(stats, "totalGoals", who)
    assists = require_stat(stats, "goalAssists", who)
    shots = require_stat(stats, "totalShots", who)
    shots_on_target = require_stat(stats, "shotsOnTarget", who)
    fouls = require_stat(stats, "foulsCommitted", who)
    possession = require_stat(stats, "possessionPct", who)
    values, totals = metric_values(
        goals=goals, assists=assists, shots=shots, shots_on_target=shots_on_target,
        fouls=fouls, possession=possession, gp=gp,
    )
    record = base_record(row, season_year)
    record.update({
        "gp": gp,
        "values": values,
        "totals": totals,
        "espn_appearances": apps,
        "competitions": [{
            "key": LEAGUE_SLUGS[str(row.get("league", ""))],
            "name": LEAGUE_NAMES.get(str(row.get("league", "")), str(row.get("league", ""))),
            "gp": apps,
            "goals": int(round(goals)),
            "assists": int(round(assists)),
        }],
    })
    return record


def build_combined_record(row: dict[str, Any], entries: list[tuple[str, str, dict[str, float]]],
                          season_year: int) -> dict[str, Any] | None:
    """Combine competitions by summing totals and weighting possession by appearances."""
    if not entries:
        return None
    who = str(row.get("name") or row.get("team_id"))
    total_gp = 0.0
    total_goals = 0.0
    total_assists = 0.0
    total_shots = 0.0
    total_shots_on_target = 0.0
    total_fouls = 0.0
    weighted_possession = 0.0
    breakdown: list[dict[str, Any]] = []
    for slug, name, stats in entries:
        apps = float(stats.get("appearances", 0) or 0)
        if apps <= 0:
            continue
        goals = require_stat(stats, "totalGoals", who)
        assists = require_stat(stats, "goalAssists", who)
        shots = require_stat(stats, "totalShots", who)
        shots_on_target = require_stat(stats, "shotsOnTarget", who)
        fouls = require_stat(stats, "foulsCommitted", who)
        possession = require_stat(stats, "possessionPct", who)
        total_gp += apps
        total_goals += goals
        total_assists += assists
        total_shots += shots
        total_shots_on_target += shots_on_target
        total_fouls += fouls
        weighted_possession += possession * apps
        breakdown.append({
            "key": slug,
            "name": name,
            "gp": int(round(apps)),
            "goals": int(round(goals)),
            "assists": int(round(assists)),
            "shots": int(round(shots)),
            "shots_on_target": int(round(shots_on_target)),
            "possession_pct": round(possession, 2),
            "fouls": int(round(fouls)),
        })
    if total_gp <= 0:
        return None
    gp = int(round(total_gp))
    values, totals = metric_values(
        goals=total_goals, assists=total_assists, shots=total_shots,
        shots_on_target=total_shots_on_target, fouls=total_fouls,
        possession=weighted_possession / total_gp, gp=gp,
    )
    record = base_record(row, season_year)
    record.update({
        "gp": gp,
        "values": values,
        "totals": totals,
        "competitions": breakdown,
    })
    return record


def iso_times(now: datetime) -> tuple[str, str, str]:
    utc = now.astimezone(timezone.utc)
    cst = now.astimezone(CST)
    return (
        utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        cst.isoformat(timespec="seconds"),
        cst.strftime("%Y-%m-%d %H:%M"),
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--snapshot", type=Path, default=DEFAULT_SNAPSHOT)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--merge-snapshot", action="store_true",
                        help="also embed the radar payload into snapshot.json as club_radar")
    parser.add_argument("--workers", type=int, default=8)
    args = parser.parse_args()

    snapshot = json.loads(args.snapshot.read_text(encoding="utf-8"))
    season_year = int(snapshot.get("season_start_year") or str(snapshot.get("season", "2026/27")).split("/")[0])
    rows = [row for row in snapshot.get("home_teams", []) if row.get("league") in LEAGUE_SLUGS]
    expected = len(snapshot.get("home_teams", []))
    if len(rows) != expected or not rows:
        raise SystemExit(f"home_teams 与五大联赛球队不匹配：{len(rows)} / {expected}")
    row_by_id = {str(row.get("team_id") or row.get("id")): row for row in rows}

    # Build the job list: league for all, mapped domestic cups for all, UCL only for UCL clubs.
    ucl_ids = {
        str(row.get("team_id") or row.get("id"))
        for row in (snapshot.get("standings", {}).get("ucl") or [])
    } & set(row_by_id)
    jobs: list[tuple[str, str, str, str]] = []  # scope, team_id, slug, display_name
    for row in rows:
        tid = str(row.get("team_id") or row.get("id"))
        jobs.append(("league", tid, LEAGUE_SLUGS[row["league"]], LEAGUE_NAMES.get(row["league"], row["league"])))
        for slug, name in DOMESTIC_CUPS.get(row["league"], []):
            jobs.append(("cup", tid, slug, name))
        if tid in ucl_ids:
            jobs.append(("ucl", tid, UCL[0], UCL[1]))

    def run_job(job: tuple[str, str, str, str]):
        scope, tid, slug, name = job
        url = CORE_STATS.format(league=slug, season=season_year, team=tid)
        payload = fetch_json(url)
        return job, (flatten_stats(payload) if payload is not None else None)

    collected: dict[str, list[tuple[str, str, dict[str, float]]]] = {
        "league": [], "cup": [], "ucl": [],
    }
    missing: dict[str, set[str]] = {"league": set(), "cup": set(), "ucl": set()}
    failures: list[str] = []
    done = 0
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        futures = {pool.submit(run_job, job): job for job in jobs}
        for future in as_completed(futures):
            job = futures[future]
            scope, tid, slug, name = job
            try:
                _, stats = future.result()
            except Exception as error:  # noqa: BLE001
                failures.append(f"{row_by_id[tid].get('name')} / {slug}: {error}")
                print(f"FAILED {failures[-1]}", file=sys.stderr)
                continue
            done += 1
            if stats is None or int(round(stats.get("appearances", 0) or 0)) <= 0:
                missing[scope].add(tid)
            else:
                collected[scope].append((tid, slug, stats))
            if done % 25 == 0 or done == len(jobs):
                print(f"fetched {done}/{len(jobs)} jobs (failures {len(failures)})")
    if failures:
        raise SystemExit("俱乐部雷达抓取失败：\n" + "\n".join(failures[:20]))

    name_by_slug: dict[str, str] = {}
    for _, _, slug, name in jobs:
        name_by_slug[slug] = name
    # Group collected responses per team (scope-specific).
    grouped: dict[str, dict[str, list[tuple[str, str, dict[str, float]]]]] = {"league": {}, "cup": {}, "ucl": {}}
    for scope in ("league", "cup", "ucl"):
        for tid, slug, stats in collected[scope]:
            grouped[scope].setdefault(tid, []).append((slug, name_by_slug.get(slug, slug), stats))

    league_teams: dict[str, Any] = {}
    for tid, entries in grouped["league"].items():
        if len(entries) != 1:
            raise SystemExit(f"{tid}: duplicate league statistics")
        league_teams[tid] = build_league_record(row_by_id[tid], entries[0][2], season_year)

    cup_teams: dict[str, Any] = {}
    for tid, entries in grouped["cup"].items():
        rec = build_combined_record(row_by_id[tid], entries, season_year)
        if rec is not None:
            cup_teams[tid] = rec
    ucl_teams: dict[str, Any] = {}
    for tid, entries in grouped["ucl"].items():
        rec = build_combined_record(row_by_id[tid], entries, season_year)
        if rec is not None:
            ucl_teams[tid] = rec

    # Channel validation: league totals/games should equal the standings snapshot.
    goal_mismatch = []
    gp_mismatch = []
    for tid, rec in league_teams.items():
        row = row_by_id[tid]
        if row.get("gf") is not None and int(row.get("gf")) != rec["values"]["goals"]:
            goal_mismatch.append((row.get("name"), row.get("gf"), rec["values"]["goals"]))
        if row.get("gp") is not None and int(row.get("gp")) != rec["gp"]:
            gp_mismatch.append((row.get("name"), row.get("gp"), rec["gp"]))
    print(f"league check: {len(league_teams)} teams, goal mismatches={len(goal_mismatch)}, gp mismatches={len(gp_mismatch)}")
    if goal_mismatch or gp_mismatch:
        print("WARN mismatches:", goal_mismatch[:8], gp_mismatch[:8], file=sys.stderr)

    # Channel validation for UCL against the UCL standings snapshot, when possible.
    ucl_rows = {str(r.get("team_id") or r.get("id")): r for r in (snapshot.get("standings", {}).get("ucl") or [])}
    ucl_goal_mismatch = []
    for tid, rec in ucl_teams.items():
        row = ucl_rows.get(tid)
        if row and row.get("gf") is not None and int(row.get("gf")) != rec["values"]["goals"]:
            ucl_goal_mismatch.append((row.get("name"), row.get("gf"), rec["values"]["goals"]))
    print(f"ucl check: {len(ucl_teams)} participants, goal mismatches vs UCL standings={len(ucl_goal_mismatch)}")
    if ucl_goal_mismatch:
        print("WARN UCL mismatches:", ucl_goal_mismatch[:8], file=sys.stderr)

    now = datetime.now(timezone.utc)
    generated_utc, generated_cst, generated_local = iso_times(now)
    # Keep the same team order as the home-team picker (league blocks).
    ordered_ids = [str(row.get("team_id") or row.get("id")) for row in rows]
    def ordered(team_map: dict[str, Any]) -> dict[str, Any]:
        return {tid: team_map[tid] for tid in ordered_ids if tid in team_map}

    league_ordered = ordered(league_teams)
    cup_ordered = ordered(cup_teams)
    ucl_ordered = ordered(ucl_teams)
    scopes = {
        "league": {
            "key": "league", "label": "国内联赛", "short_label": "联赛",
            "description": SCOPE_DESCRIPTIONS["league"], "note": SCOPE_NOTES["league"],
            "generated_at_utc": generated_utc, "generated_local": generated_local,
            "team_count": len(league_ordered), "teams": league_ordered,
        },
        "cup": {
            "key": "cup", "label": "国内杯赛", "short_label": "杯赛",
            "description": SCOPE_DESCRIPTIONS["cup"], "note": SCOPE_NOTES["cup"],
            "generated_at_utc": generated_utc, "generated_local": generated_local,
            "team_count": len(cup_ordered), "teams": cup_ordered,
            "competitions": [{"key": slug, "name": name}
                             for pair in DOMESTIC_CUPS.values() for slug, name in pair],
        },
        "ucl": {
            "key": "ucl", "label": "欧冠", "short_label": "欧冠",
            "description": SCOPE_DESCRIPTIONS["ucl"], "note": SCOPE_NOTES["ucl"],
            "generated_at_utc": generated_utc, "generated_local": generated_local,
            "team_count": len(ucl_ordered), "teams": ucl_ordered,
            "competitions": [{"key": UCL[0], "name": UCL[1]}],
        },
    }
    data = {
        "version": 2,
        "source": "ESPN Core API · Team season statistics",
        "generated_at_utc": generated_utc,
        "generated_at_cst": generated_cst,
        "generated_local": generated_local,
        "season": snapshot.get("season", ""),
        "season_year": season_year,
        "scope": "league,cup,ucl",
        "default_scope": "league",
        "normalization": "percentile_rank_within_each_scope",
        "note": "六项统计分别按国内联赛、国内杯赛、欧冠独立计算；每个范围只对已有出场数据的球队做百分位归一化。总进球/助攻为累计，射门/射正/犯规为总数除以出场次数，控球率为出场次数加权平均。越靠外仅表示该项数值越高，不代表综合强弱；犯规越多越靠外。",
        "metrics": METRICS,
        "scopes": scopes,
        # Backward-compatible alias used by the first version of the club radar template.
        "teams": league_ordered,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    if args.merge_snapshot:
        snapshot["club_radar"] = data
        args.snapshot.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(f"Wrote {args.out}: league={len(league_ordered)}, cup={len(cup_ordered)}, ucl={len(ucl_ordered)} at {generated_local} CST")
    if args.merge_snapshot:
        print(f"Merged club_radar v2 into {args.snapshot}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
