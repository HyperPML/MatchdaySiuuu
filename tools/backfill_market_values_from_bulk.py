# -*- coding: utf-8 -*-
"""Fill missing Transfermarkt ids in data/market_values.json from the
davidcariboo/player-scores bulk snapshot.

The original Transfermarkt API mirror failed for 13 clubs (including Bayern),
leaving their whole squads without a tm_id -> no career/value history in
data/player_careers.json.  This script only fills ids for high-confidence
matches (name + date of birth, or date of birth + a surname token).  It never
invents a current market value: backfilled entries get value=None, so the
career builder keeps only the valuation dates present in the bulk snapshot.
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import re
import unicodedata
import zipfile
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def norm(value) -> str:
    return re.sub(r"[^a-z0-9]", "", unicodedata.normalize("NFKD", str(value or "")).encode("ascii", "ignore").decode().lower())


def tokens(value) -> list[str]:
    s = unicodedata.normalize("NFKD", str(value or "")).encode("ascii", "ignore").decode().lower()
    return [x for x in re.split(r"[^a-z0-9]+", s) if x]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bulk", type=Path, required=True)
    ap.add_argument("--raw", type=Path, default=ROOT.parent.parent / "football-calendar" / ".preview" / "squad_stats_raw.json")
    ap.add_argument("--write", action="store_true")
    args = ap.parse_args()

    squads = json.loads((ROOT / "data" / "squads.json").read_text(encoding="utf-8"))["teams"]
    mv = json.loads((ROOT / "data" / "market_values.json").read_text(encoding="utf-8"))
    raw = json.loads(args.raw.read_text(encoding="utf-8"))
    dob = {}
    for v in raw.values():
        if not v.get("ok"):
            continue
        for a in v.get("athletes", []):
            if a.get("dob"):
                dob[str(a["id"])] = str(a["dob"])[:10]

    missing = {}
    for team_id, team in squads.items():
        nodes = {}
        for arr in (team.get("common_starters", []), team.get("last_match", {}).get("starters", []), team.get("last_match", {}).get("subs", [])):
            for p in arr:
                nodes.setdefault(str(p["id"]), p)
        for pid, p in nodes.items():
            if not (pid in mv.get("players", {}) and mv["players"][pid].get("tm_id")):
                missing[pid] = (team_id, p)

    z = zipfile.ZipFile(args.bulk)
    rows = list(csv.DictReader(io.TextIOWrapper(z.open("players.csv"), encoding="utf-8", errors="ignore")))
    by_name = defaultdict(list)
    by_dob = defaultdict(list)
    for r in rows:
        for key in (norm(r.get("name")), norm((r.get("first_name") or "") + " " + (r.get("last_name") or ""))):
            if key:
                by_name[key].append(r)
        if r.get("date_of_birth"):
            by_dob[r["date_of_birth"][:10]].append(r)

    picked = {}
    for pid, (team_id, p) in missing.items():
        d = dob.get(pid)
        cid = str((mv.get("clubs", {}).get(team_id) or {}).get("id") or "")
        cands = list({r["player_id"]: r for r in by_name.get(norm(p["name"]), [])}.values())
        chosen = None
        reason = ""
        if cands:
            exact = [r for r in cands if d and (r.get("date_of_birth") or "")[:10] == d]
            if len(exact) == 1:
                chosen, reason = exact[0], "name+dob"
            elif len(exact) > 1:
                club_match = [r for r in exact if str(r.get("current_club_id")) == cid]
                if len(club_match) == 1:
                    chosen, reason = club_match[0], "name+dob+club"
            else:
                # Exact name + current club can survive a one-day DOB typo on the ESPN side.
                club_match = [r for r in cands if str(r.get("current_club_id")) == cid]
                if len(club_match) == 1:
                    chosen, reason = club_match[0], "name+club"
        # If the exact-name route produced nothing, keep checking the DOB route.
        # (e.g. an older namesake blocked the exact-name candidate for Pape Diop).
        if chosen is None and d:
            pt = tokens(p["name"])
            strong_candidates = []
            club_candidates = []
            for r in by_dob.get(d, []):
                rt = tokens(r["name"])
                common = set(pt) & set(rt)
                # remove the first token from each multi-token name (usually the given name)
                head = {pt[0]} if len(pt) > 1 else set()
                head |= {rt[0]} if len(rt) > 1 else set()
                if common - head:
                    strong_candidates.append(r)
                if str(r.get("current_club_id")) == cid and common:
                    club_candidates.append(r)
            # A compatible surname plus the exact birthday is a strong enough
            # identity signal even if the snapshot still has the old club.
            if len(strong_candidates) == 1:
                chosen, reason = strong_candidates[0], "dob+surname"
            elif len(club_candidates) == 1:
                chosen, reason = club_candidates[0], "dob+club"

        if chosen:
            picked[pid] = (team_id, p, chosen, reason)

    by_team = defaultdict(lambda: [0, 0])
    for pid, (team_id, p) in missing.items():
        by_team[team_id][1] += 1
    for pid, (team_id, p, r, reason) in picked.items():
        by_team[team_id][0] += 1

    print("missing", len(missing), "picked", len(picked), "remaining", len(missing) - len(picked))
    bad = [x for x in by_team.items() if x[1][1] - x[1][0] > 4]
    for tid, (ok, total) in sorted(by_team.items(), key=lambda x: -(x[1][1] - x[1][0]))[:20]:
        print("team", tid, squads[tid]["name"], "picked", ok, "/", total)
    print("Bayern remaining:", [p["name"] for pid, (tid, p) in missing.items() if tid == "132" and pid not in picked])

    for pid, (team_id, p, r, reason) in picked.items():
        mv["players"][pid] = {
            "value": None,
            "tm_id": str(r["player_id"]),
            "tm_name": r.get("name") or "",
            "tm_club": (mv.get("clubs", {}).get(team_id) or {}).get("name") or "",
            "tm_position": r.get("position") or "",
            "image": r.get("image_url") or "",
            "backfilled_from": "davidcariboo/player-scores bulk snapshot",
            "backfill_reason": reason,
        }

    if args.write:
        mv["backfilled_at_local"] = __import__("time").strftime("%Y-%m-%d %H:%M")
        (ROOT / "data" / "market_values.json").write_text(json.dumps(mv, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        log_path = Path(__file__).with_name("backfill_market_values.from_bulk.log.json")
        previous = json.loads(log_path.read_text(encoding="utf-8")) if log_path.exists() else {}
        previous.update({pid: {"team": tid, "name": p["name"], "tm_id": str(r["player_id"]), "tm_name": r["name"], "reason": reason} for pid, (tid, p, r, reason) in picked.items()})
        log_path.write_text(json.dumps(previous, ensure_ascii=False, indent=1), encoding="utf-8")
        print("written data/market_values.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
