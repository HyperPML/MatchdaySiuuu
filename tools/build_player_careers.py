# -*- coding: utf-8 -*-
"""Build data/player_careers.json for the home-team player directory.

Inputs:
  data/squads.json          current 2026/27 players + ESPN season totals
  data/market_values.json   current Transfermarkt market values and club ids
  data/cards.json           current-season yellow/red cards (optional)
  davidcariboo/player-scores Kaggle bulk zip (appearances/games/valuations/clubs)

The Kaggle bulk snapshot is historical: its latest games are 2025/26 and its
latest valuations are June 2026.  The current 2026/27 season is intentionally
taken from the dashboard's ESPN snapshot, and the current market value from
data/market_values.json.  Nothing is interpolated: seasons with no valuation
simply have no market-value point.
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import zipfile
from collections import defaultdict
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FX_EUR_CNY = 7.8


def season_start_year(iso_date: str) -> int:
    """Jul-Jun football season -> its starting calendar year."""
    year = int(iso_date[:4])
    month = int(iso_date[5:7])
    return year if month >= 7 else year - 1


def season_label(year: int) -> str:
    return f"{year}/{str(year + 1)[-2:]}"


def jersey_num(value) -> int:
    try:
        return int(str(value).strip())
    except Exception:
        return 999


def position_group(player: dict) -> str:
    p = str(player.get("position") or "").upper()
    if p in ("G", "D", "M", "F"):
        return p
    name = str(player.get("position_name") or "").lower()
    code = str(player.get("slot_code") or "").upper()
    if "goalkeeper" in name or code == "GK":
        return "G"
    if "defender" in name or code.startswith("DEF"):
        return "D"
    if "midfield" in name or code.startswith(("DM", "MF", "MID")):
        return "M"
    if "forward" in name or "winger" in name or code.startswith(("FW", "ST", "AM")):
        return "F"
    return "M"


def union_squad(team: dict) -> list[dict]:
    nodes: dict[str, dict] = {}
    for arr in (
        team.get("common_starters", []),
        team.get("last_match", {}).get("starters", []),
        team.get("last_match", {}).get("subs", []),
    ):
        for player in arr:
            nodes.setdefault(str(player.get("id")), player)
    return list(nodes.values())


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bulk", type=Path, required=True,
                        help="davidcariboo/player-scores Kaggle bulk zip")
    parser.add_argument("--out", type=Path, default=ROOT / "data" / "player_careers.json")
    args = parser.parse_args()

    squads = json.loads((ROOT / "data" / "squads.json").read_text(encoding="utf-8"))["teams"]
    market = json.loads((ROOT / "data" / "market_values.json").read_text(encoding="utf-8"))
    cards_doc = json.loads((ROOT / "data" / "cards.json").read_text(encoding="utf-8")) \
        if (ROOT / "data" / "cards.json").exists() else {"teams": {}}
    snapshot = json.loads((ROOT / "data" / "snapshot.json").read_text(encoding="utf-8"))
    current_year = int(snapshot.get("season_start_year") or 2026)
    current_value_date = str(market.get("generated_at_local") or "")[:10]
    cards = cards_doc.get("teams", {})
    market_players = market.get("players", {})
    market_clubs = market.get("clubs", {})

    teams_out: dict[str, list[dict]] = {}
    target_tm_to_espn: dict[str, list[str]] = defaultdict(list)
    tm_to_player: dict[str, dict] = {}
    all_espn_ids: set[str] = set()

    for team_id, team in squads.items():
        rows = []
        team_cards = cards.get(str(team_id), {})
        for player in union_squad(team):
            pid = str(player.get("id"))
            all_espn_ids.add(pid)
            mv = market_players.get(pid) or {}
            tm_id = str(mv.get("tm_id") or "") or None
            if tm_id:
                target_tm_to_espn[tm_id].append(pid)
                tm_to_player.setdefault(tm_id, player)
            cc = team_cards.get(pid) or {}
            repo = {
                "id": pid,
                "name": player.get("name") or "未知球员",
                "jersey": str(player.get("jersey") or ""),
                "pos": position_group(player),
                "pos_name": player.get("position_name") or player.get("slot_name") or "",
                "photo_id": str(player.get("photo_id") or ""),
                "age": player.get("age"),
                "apps": int(player.get("appearances") or 0),
                "goals": int(player.get("goals") or 0),
                "assists": int(player.get("assists") or 0),
                "yellow": cc.get("yellow"),
                "red": cc.get("red"),
                "tm_id": tm_id,
                "value": int(mv["value"]) if mv.get("value") is not None else None,
            }
            rows.append(repo)
        rows.sort(key=lambda p: (jersey_num(p["jersey"]), p["name"]))
        teams_out[str(team_id)] = rows

    target_tm = set(target_tm_to_espn)
    print(f"target players {len(all_espn_ids)}, with tm id {sum(1 for p in all_espn_ids if any(p in x for x in target_tm_to_espn.values()))}, tm ids {len(target_tm)}", flush=True)

    z = zipfile.ZipFile(args.bulk)

    # clubs.csv: transfermarkt club id -> display name
    clubs_csv: dict[str, str] = {}
    clubs_zh: dict[str, str] = {}
    with z.open("clubs.csv") as fh:
        rd = csv.DictReader(io.TextIOWrapper(fh, encoding="utf-8", errors="ignore"))
        for row in rd:
            cid = str(row.get("club_id") or "").strip()
            if cid:
                clubs_csv[cid] = row.get("name") or ""
    # Chinese names for the 96 current clubs, keyed by their Transfermarkt club id.
    for team_id, team in squads.items():
        c = market_clubs.get(str(team_id)) or {}
        if c.get("id"):
            clubs_zh[str(c["id"])] = team.get("name") or ""
    # Small manual additions for well-known historical clubs in the demo cases.
    clubs_zh.update({
        "399": "利兹联", "273": "雷恩", "336": "葡萄牙体育", "2420": "吉马良斯",
    })

    # games.csv: game id -> (season, competition type)
    games: dict[str, tuple[str, str]] = {}
    with z.open("games.csv") as fh:
        rd = csv.DictReader(io.TextIOWrapper(fh, encoding="utf-8", errors="ignore"))
        for row in rd:
            games[str(row.get("game_id"))] = (row.get("season") or "", row.get("competition_type") or "")

    # appearances.csv, filtered to our current players' Transfermarkt ids.
    # class of player_id: club_id -> [apps, goals, assists, yellow, red]
    season_agg: dict[str, dict[tuple[int, str], list[int]]] = defaultdict(lambda: defaultdict(lambda: [0, 0, 0, 0, 0]))
    with z.open("appearances.csv") as fh:
        rd = csv.DictReader(io.TextIOWrapper(fh, encoding="utf-8", errors="ignore"))
        for row in rd:
            tm_id = str(row.get("player_id") or "")
            if tm_id not in target_tm:
                continue
            game = games.get(str(row.get("game_id")))
            if not game:
                continue
            season_raw, comp_type = game
            if comp_type == "national_team_competition":
                continue
            if not season_raw.isdigit():
                continue
            club_id = str(row.get("player_club_id") or "").strip()
            if not club_id or club_id == "0":
                continue
            agg = season_agg[tm_id][(int(season_raw), club_id)]
            agg[0] += 1
            agg[1] += int(row.get("goals") or 0)
            agg[2] += int(row.get("assists") or 0)
            agg[3] += int(row.get("yellow_cards") or 0)
            agg[4] += int(row.get("red_cards") or 0)
    print("appearances aggregated:", sum(len(v) for v in season_agg.values()), "player-seasons", flush=True)

    # player_valuations.csv, filtered to target ids. Keep every raw record for
    # now; we'll pick the last snapshot in each season below.
    val_raw: dict[str, list[tuple[str, int, str, str]]] = defaultdict(list)
    clubs_from_values: dict[str, str] = {}
    with z.open("player_valuations.csv") as fh:
        rd = csv.DictReader(io.TextIOWrapper(fh, encoding="utf-8", errors="ignore"))
        for row in rd:
            any_cid = str(row.get("current_club_id") or "").strip()
            any_cname = str(row.get("current_club_name") or "").strip()
            if any_cid and any_cname and any_cname.lower() != "unknown":
                clubs_from_values.setdefault(any_cid, any_cname)
            tm_id = str(row.get("player_id") or "")
            if tm_id not in target_tm:
                continue
            d = str(row.get("date") or "")[:10]
            if len(d) != 10:
                continue
            try:
                value = int(float(row.get("market_value_in_eur") or 0))
            except Exception:
                continue
            val_raw[tm_id].append((d, value, str(row.get("current_club_id") or ""), str(row.get("current_club_name") or "")))
    print("valuation players:", len(val_raw), flush=True)

    players_out: dict[str, dict] = {}
    used_clubs: set[str] = set()

    for tm_id in target_tm:
        espn_ids = target_tm_to_espn.get(tm_id, [])
        if not espn_ids:
            continue
        player = tm_to_player[tm_id]
        # ---------- career season rows ----------
        rows: list[dict] = []
        for (season_year, club_id), agg in season_agg.get(tm_id, {}).items():
            rows.append({
                "season": season_label(season_year), "year": season_year,
                "club_id": club_id, "apps": agg[0], "goals": agg[1], "assists": agg[2],
                "yellow": agg[3], "red": agg[4], "current": False,
            })
            used_clubs.add(club_id)
        # Current 2026/27 ESPN season totals; cards are optional (None = not captured).
        current_row = None
        for team_id, team_players in teams_out.items():
            for p in team_players:
                if p["id"] in espn_ids:
                    current_row = p
                    break
            if current_row:
                break
        # Find the current club id by the ESPN player's team id.
        cur_club_id = ""
        for team_id, team_players in teams_out.items():
            if any(p["id"] in espn_ids for p in team_players):
                cur_club_id = str((market_clubs.get(str(team_id)) or {}).get("id") or "")
                break
        if current_row:
            cur_row = {
                "season": season_label(current_year), "year": current_year,
                "club_id": cur_club_id, "apps": current_row["apps"], "goals": current_row["goals"],
                "assists": current_row["assists"], "yellow": current_row["yellow"], "red": current_row["red"],
                "current": True,
            }
            rows = [r for r in rows if not (r["year"] == current_year and r["club_id"] == cur_club_id)]
            rows.append(cur_row)
            if cur_club_id:
                used_clubs.add(cur_club_id)
        rows.sort(key=lambda r: (-r["year"], -r["apps"], r.get("club_id") or ""))

        # ---------- market value by season: last snapshot of each season ----------
        by_season: dict[int, tuple[str, int, str, str]] = {}
        for d, value, cid, cname in val_raw.get(tm_id, []):
            sy = season_start_year(d)
            if sy not in by_season or d >= by_season[sy][0]:
                by_season[sy] = (d, value, cid, cname)
        # Add the current 2026/27 point, dated on the market-values snapshot day.
        if current_row and current_row.get("value") is not None and cur_club_id:
            by_season[current_year] = (
                current_value_date or date.today().isoformat(),
                int(current_row["value"]), cur_club_id, (market_clubs.get(str(
                    next((tid for tid, ps in teams_out.items() if any(p["id"] in espn_ids for p in ps)), "")
                )) or {}).get("name") or "",
            )
        # Resolve unknown/empty valuation club ids to the club that played that season.
        by_season_resolved = []
        season_club_lookup = {(r["year"], r["club_id"]): r["apps"] for r in rows if r.get("club_id")}
        for sy in sorted(by_season):
            d, value, cid, cname = by_season[sy]
            if not cid or (cid not in clubs_csv and cid not in clubs_from_values) or cname.lower() == "unknown":
                best = None
                for r in rows:
                    if r["year"] == sy and r.get("club_id"):
                        if best is None or r["apps"] > best[1]:
                            best = (r["club_id"], r["apps"])
                if best:
                    cid = best[0]
                    cname = clubs_csv.get(cid) or clubs_from_values.get(cid) or cname
            if cid and (cid in clubs_csv or cid in clubs_from_values):
                used_clubs.add(cid)
            by_season_resolved.append({
                "season": season_label(sy), "year": sy, "date": d,
                "value_eur": int(value), "value_cny": int(round(value * FX_EUR_CNY)),
                "club_id": cid if (cid in clubs_csv or cid in clubs_from_values) else "",
                "club_name": clubs_zh.get(cid) or clubs_csv.get(cid) or clubs_from_values.get(cid) or (cname if cname and cname.lower() != "unknown" else "未知俱乐部"),
                "current": sy == current_year,
            })

        for espn_id in espn_ids:
            players_out[espn_id] = {
                "tm_id": tm_id,
                "seasons": rows,
                "values": by_season_resolved,
                "totals": {
                    "apps": sum(r["apps"] for r in rows),
                    "goals": sum(r["goals"] for r in rows),
                    "assists": sum(r["assists"] for r in rows),
                },
            }

    # Clubs only include clubs actually referenced; names are ready to display.
    clubs_out = {}
    for cid in sorted(used_clubs, key=lambda x: (clubs_zh.get(x, clubs_csv.get(x, "")), x)):
        clubs_out[cid] = {
            "name": clubs_zh.get(cid) or clubs_csv.get(cid) or clubs_from_values.get(cid) or f"俱乐部 {cid}",
            "en": clubs_csv.get(cid) or clubs_from_values.get(cid) or "",
        }

    out = {
        "version": 1,
        "generated_at_local": date.today().isoformat(),
        "current_season": season_label(current_year),
        "fx_eur_cny": FX_EUR_CNY,
        "source": "Transfermarkt player-scores Kaggle bulk (appearances + player_valuations) + ESPN 2026/27 squad totals + Transfermarkt current market values",
        "note": "Past seasons are aggregated from Transfermarkt player-scores appearances (club competitions, excluding national teams). Current season uses ESPN 2026/27 totals. Market-value points use the last valuation snapshot of each season; 2026/27 uses the current Transfermarkt value. CNY at a fixed 1 EUR = 7.8 CNY. Seasons without a valuation snapshot have no point and are not interpolated.",
        "clubs": clubs_out,
        "teams": teams_out,
        "players": players_out,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print("written", args.out, args.out.stat().st_size, "players", len(players_out), "clubs", len(clubs_out), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
