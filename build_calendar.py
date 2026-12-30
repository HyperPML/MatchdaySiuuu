#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
五大联赛 · 可切换主队｜足球比赛日历生成器

用法：
    python build_calendar.py

脚本只使用 Python 标准库。它会从 ESPN 的公开数据端点抓取：
  * 2026/27 赛季西甲、英超、德甲、意甲、法甲、欧冠的完整赛程（已完赛赛果 + 未开赛赛程）
  * 六项赛事当前积分榜（含欧冠联赛阶段完整 36 队）
然后在本目录生成：
  * 足球比赛日历.ics    默认主队巴萨的日历，可直接导入日历应用
  * 足球比赛日历.html   可离线打开；队徽和联赛标识已内嵌为 data URI，
                        支持五大联赛 96 支球队切换主队并即时导出各自 .ics
  * data/snapshot.json  主数据快照（全赛季已完赛+未开赛、六项积分榜、已下载图形路径）
  * assets/             真实队徽与联赛标识 PNG（同时用于内嵌 HTML 和离线备份）

主数据保留五大联赛和欧冠本赛季的全部已完赛（含比分）与未开赛 scheduled 场次。看板按当前主队组合：
  * 主队在本国联赛的全部比赛 + 主队的欧冠比赛
  * 并上英超 Big6 的全部英超比赛与欧冠中涉及英超 Big6 的比赛（去重）
  * 默认主队巴萨；五大联赛 96 支球队均可切换，范围同时含历史赛果与未来赛程
  * 欧冠淘汰赛对阵产生后，ESPN 出现对应赛程即可重新运行脚本纳入

时间是北京时间（Asia/Shanghai）。已确认开球时间的比赛使用 UTC 时间戳写入
iCalendar，任何时区的日历都会在自己的本地时间正确显示。

开发时可加 --offline，直接用 data/raw 下已经抓取的 API 原始结果重新生成。
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import sys
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, time as clock_time, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo


VERSION = "4.18.0"
ROOT = Path(__file__).resolve().parent
RAW_DIR = ROOT / "data" / "raw"
SNAPSHOT_PATH = ROOT / "data" / "snapshot.json"
EVENTS_CACHE_PATH = ROOT / "data" / "match_events.json"
SQUADS_PATH = ROOT / "data" / "squads.json"
HOTNEWS_PATH = ROOT / "data" / "hotnews.json"
PLAYER_PHOTOS_PATH = ROOT / "data" / "player_photos.json"
INJURIES_PATH = ROOT / "data" / "injuries.json"
TEAM_STATS_PATH = ROOT / "data" / "team_stats.json"
CLUB_INFO_PATH = ROOT / "data" / "club_info.json"
TRANSFERS_PATH = ROOT / "data" / "transfers.json"
PLAYER_CAREERS_PATH = ROOT / "data" / "player_careers.json"
EXTRA_RANKINGS_PATH = ROOT / "data" / "extra_rankings.json"
RADAR_PATH = ROOT / "data" / "radar_single.html"
ICS_PATH = ROOT / "足球比赛日历.ics"
HTML_PATH = ROOT / "足球比赛日历.html"
TEMPLATE_PATH = ROOT / "dashboard_template.html"
ASSETS_DIR = ROOT / "assets"
TEAM_LOGO_DIR = ASSETS_DIR / "team-logos"
LEAGUE_LOGO_DIR = ASSETS_DIR / "league-logos"

BEIJING = ZoneInfo("Asia/Shanghai")
UTC = timezone.utc

API_SITE = "https://site.web.api.espn.com/apis/site/v2/sports/soccer"
API_STANDINGS = "https://site.web.api.espn.com/apis/v2/sports/soccer"

LEAGUES = {
    "laliga": {
        "espn": "esp.1",
        "name": "西甲",
        "full_name": "西班牙足球甲级联赛",
        "rank_label": "西甲积分榜",
        "table_label": "西甲",
        "accent": "#F0523F",
    },
    "epl": {
        "espn": "eng.1",
        "name": "英超",
        "full_name": "英格兰足球超级联赛",
        "rank_label": "英超积分榜",
        "table_label": "英超",
        "accent": "#7C3AED",
    },
    "ucl": {
        "espn": "uefa.champions",
        "name": "欧冠",
        "full_name": "欧洲冠军联赛 · 联赛阶段",
        "rank_label": "欧冠联赛阶段积分榜",
        "table_label": "欧冠",
        "accent": "#2D6BFF",
    },
    "bundesliga": {
        "espn": "ger.1",
        "name": "德甲",
        "full_name": "德国足球甲级联赛",
        "rank_label": "德甲积分榜",
        "table_label": "德甲",
        "accent": "#D9142B",
    },
    "seriea": {
        "espn": "ita.1",
        "name": "意甲",
        "full_name": "意大利足球甲级联赛",
        "rank_label": "意甲积分榜",
        "table_label": "意甲",
        "accent": "#1E6FD9",
    },
    "ligue1": {
        "espn": "fra.1",
        "name": "法甲",
        "full_name": "法国足球甲级联赛",
        "rank_label": "法甲积分榜",
        "table_label": "法甲",
        "accent": "#0A8F6A",
    },
}
DOMESTIC_ORDER = ["laliga", "epl", "bundesliga", "seriea", "ligue1"]
LEAGUE_ORDER = DOMESTIC_ORDER + ["ucl"]

BARCA_ID = "83"
BIG6_IDS = {
    "359": "阿森纳",
    "363": "切尔西",
    "364": "利物浦",
    "382": "曼城",
    "360": "曼联",
    "367": "热刺",
}
BIG6_ORDER = ["359", "363", "364", "382", "360", "367"]

# 中文短名（标题、卡片、日历中使用）。英文原名仍保存在 name_en 中以方便核对。
TEAM_ZH = {
    # 英超
    "Arsenal": "阿森纳",
    "Aston Villa": "阿斯顿维拉",
    "AFC Bournemouth": "伯恩茅斯",
    "Brentford": "布伦特福德",
    "Brighton & Hove Albion": "布莱顿",
    "Chelsea": "切尔西",
    "Coventry City": "考文垂",
    "Crystal Palace": "水晶宫",
    "Everton": "埃弗顿",
    "Fulham": "富勒姆",
    "Hull City": "赫尔城",
    "Ipswich Town": "伊普斯维奇",
    "Leeds United": "利兹联",
    "Liverpool": "利物浦",
    "Manchester City": "曼城",
    "Manchester United": "曼联",
    "Newcastle United": "纽卡斯尔联",
    "Nottingham Forest": "诺丁汉森林",
    "Sunderland": "桑德兰",
    "Tottenham Hotspur": "热刺",
    # 西甲
    "Barcelona": "巴塞罗那",
    "Real Madrid": "皇家马德里",
    "Atlético Madrid": "马德里竞技",
    "Athletic Club": "毕尔巴鄂竞技",
    "Real Betis": "皇家贝蒂斯",
    "Real Sociedad": "皇家社会",
    "Sevilla": "塞维利亚",
    "Villarreal": "比利亚雷亚尔",
    "Valencia": "瓦伦西亚",
    "Osasuna": "奥萨苏纳",
    "Espanyol": "西班牙人",
    "Rayo Vallecano": "巴列卡诺",
    "Celta Vigo": "塞尔塔",
    "Getafe": "赫塔费",
    "Elche": "埃尔切",
    "Levante": "莱万特",
    "Alavés": "阿拉维斯",
    "Deportivo": "拉科鲁尼亚",
    "Racing Santander": "桑坦德竞技",
    "Málaga": "马拉加",
    # 德甲（此前已在欧冠映射中的球队不重复）
    "Bayer Leverkusen": "勒沃库森",
    "SC Freiburg": "弗赖堡",
    "Eintracht Frankfurt": "法兰克福",
    "Werder Bremen": "云达不莱梅",
    "SV Elversberg": "埃尔弗斯贝格",
    "FC Augsburg": "奥格斯堡",
    "FC Cologne": "科隆",
    "Mainz": "美因茨",
    "TSG Hoffenheim": "霍芬海姆",
    "Hamburg SV": "汉堡",
    "SC Paderborn 07": "帕德博恩",
    "Schalke 04": "沙尔克04",
    "1. FC Union Berlin": "柏林联合",
    "Borussia Mönchengladbach": "门兴格拉德巴赫",
    # 意甲
    "Lazio": "拉齐奥",
    "AC Milan": "AC米兰",
    "Frosinone": "弗罗西诺内",
    "Juventus": "尤文图斯",
    "Bologna": "博洛尼亚",
    "Atalanta": "亚特兰大",
    "Genoa": "热那亚",
    "Cagliari": "卡利亚里",
    "Torino": "都灵",
    "Monza": "蒙扎",
    "Lecce": "莱切",
    "Fiorentina": "佛罗伦萨",
    "Sassuolo": "萨索洛",
    "Parma": "帕尔马",
    "Venezia": "威尼斯",
    "Udinese": "乌迪内斯",
    # 法甲
    "Marseille": "马赛",
    "Paris FC": "巴黎FC",
    "Lyon": "里昂",
    "AS Monaco": "摩纳哥",
    "Stade Rennais": "雷恩",
    "Lorient": "洛里昂",
    "Brest": "布雷斯特",
    "Nice": "尼斯",
    "Toulouse": "图卢兹",
    "Le Mans": "勒芒",
    "Troyes": "特鲁瓦",
    "Strasbourg": "斯特拉斯堡",
    "AJ Auxerre": "欧塞尔",
    "Angers": "昂热",
    "Le Havre AC": "勒阿弗尔",
    # 欧冠对手 / 其他球队
    "Paris Saint-Germain": "巴黎圣日耳曼",
    "Como": "科莫",
    "Borussia Dortmund": "多特蒙德",
    "Sporting CP": "葡萄牙体育",
    "Galatasaray": "加拉塔萨雷",
    "Internazionale": "国际米兰",
    "FC Porto": "波尔图",
    "Club Brugge": "布鲁日",
    "Fenerbahce": "费内巴切",
    "Bayern Munich": "拜仁慕尼黑",
    "Shakhtar Donetsk": "顿涅茨克矿工",
    "LASK Linz": "林茨",
    "VfB Stuttgart": "斯图加特",
    "Viking FK": "维京",
    "Napoli": "那不勒斯",
    "RB Leipzig": "RB莱比锡",
    "Lille": "里尔",
    "Bodo/Glimt": "博德闪耀",
    "AS Roma": "罗马",
    "Lens": "朗斯",
    "PSV Eindhoven": "埃因霍温",
    "Slavia Prague": "布拉格斯拉维亚",
    "AEK Athens": "雅典AEK",
    "Feyenoord Rotterdam": "费耶诺德",
    "Sabah FK": "萨巴赫",
    "Slovan Bratislava": "布拉迪斯拉发",
}

# 用于看板上的球队色块；以常见主色为准，并为浅色补充深色文字。
TEAM_COLORS = {
    "359": "#E4112B", "363": "#0A4595", "364": "#C8102E", "382": "#6CABDD",
    "360": "#DA291C", "367": "#D9DEE8",
    "362": "#670E36", "331": "#0057B8", "349": "#B50E20", "337": "#E30613",
    "388": "#73C7E8", "384": "#1B458F", "368": "#123C8C", "370": "#202020",
    "306": "#E8A12B", "373": "#3A64A3", "357": "#F4C430", "361": "#24242A",
    "393": "#D71920", "366": "#E51B33",
    "83": "#A50044", "86": "#F0C04A", "1068": "#CB3524", "93": "#EE2523",
    "244": "#14914B", "89": "#0B6FB8", "243": "#D71920", "102": "#E6C84A",
    "94": "#F28C28", "97": "#C8102E", "88": "#1683C4", "101": "#E53027",
    "85": "#8AB9DB", "2922": "#1261A0", "3751": "#1B8B4B", "1538": "#8D1B3D",
    "96": "#1769AA", "90": "#2463A8", "87": "#14844B", "99": "#84B3D8",
    "160": "#163A7A", "2572": "#0B4F9C", "124": "#E6B800", "2250": "#118A4A",
    "432": "#C8102E", "110": "#0A56A5", "437": "#1A4A9C", "570": "#1C5BA6",
    "436": "#F2C230", "132": "#DC052D", "493": "#E56A1A", "4411": "#1A1A1A",
    "134": "#E32219", "510": "#1B4977", "114": "#12A0D7", "11420": "#D71920",
    "166": "#C4142C", "2980": "#F5C518", "104": "#8E1B22", "175": "#E4B620",
    "148": "#D71920", "494": "#D71920", "887": "#F4C430", "142": "#C8102E",
    "21922": "#2D8C5A", "521": "#5BB4E8",
    # 德甲
    "131": "#E2231A", "126": "#D2001A", "125": "#E1000F", "137": "#1D9053",
    "10388": "#2454A0", "3841": "#BA3733", "122": "#ED1C24", "2950": "#C8102E",
    "7911": "#1C63B7", "127": "#1A5CA8", "3307": "#005CA9", "133": "#004D9D",
    "598": "#EB1C24", "268": "#1F7A5A",
    # 意甲
    "112": "#58B8E8", "103": "#E11D2E", "4057": "#D9B516", "111": "#3A3A3A",
    "107": "#A51D2D", "105": "#1E71B8", "3263": "#B01C2E", "2925": "#1B3F8B",
    "239": "#8A1E2D", "4007": "#D71920", "113": "#D9A91A", "109": "#5B2D8E",
    "3997": "#00A752", "115": "#D9AE1A", "17530": "#E8751A", "118": "#3A3A3A",
    # 法甲
    "176": "#2FAEE0", "6851": "#26408B", "167": "#1B3F8F", "174": "#E51B23",
    "169": "#D71920", "273": "#E8751A", "6997": "#D71920", "2502": "#C8102E",
    "179": "#5F2A83", "2697": "#D4A017", "170": "#1B5AA6", "180": "#2774C8",
    "172": "#1A4B9C", "7868": "#333333", "3236": "#1B4F9C",
}

API_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) FootballCalendar/1.0",
    "Accept": "application/json, text/plain, */*",
}

WEEKDAY_ZH = ["一", "二", "三", "四", "五", "六", "日"]


class BuildError(RuntimeError):
    pass


def now_utc() -> datetime:
    return datetime.now(UTC).replace(microsecond=0)


def iso_z(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def cn_time(dt: datetime) -> str:
    return dt.astimezone(BEIJING).strftime("%Y-%m-%d %H:%M")


def weekday_zh(d: date) -> str:
    return "周" + WEEKDAY_ZH[d.weekday()]


def chinese_datetime(dt: datetime) -> str:
    local = dt.astimezone(BEIJING)
    return f"{local.year}年{local.month}月{local.day}日（{weekday_zh(local.date())}）{local:%H:%M}"


def safe_hex(value: str | None, fallback: str = "#174A3D") -> str:
    if value and re.fullmatch(r"#[0-9a-fA-F]{6}", value):
        return value.upper()
    return fallback


# ---------------------------------------------------------------------------
# 抓取
# ---------------------------------------------------------------------------


def fetch_json(url: str, *, timeout: int = 45, retries: int = 4) -> dict[str, Any]:
    last_error: Exception | None = None
    for attempt in range(retries):
        try:
            request = Request(url, headers=API_HEADERS)
            with urlopen(request, timeout=timeout) as response:
                raw = response.read()
            payload = json.loads(raw.decode("utf-8"))
            if not isinstance(payload, dict):
                raise BuildError(f"返回内容不是 JSON 对象：{url}")
            return payload
        except Exception as exc:  # noqa: BLE001 - 网络端点可能抛出多种异常
            last_error = exc
            if attempt + 1 < retries:
                time.sleep(1.5 * (attempt + 1))
    raise BuildError(f"请求失败（已重试 {retries} 次）：{url}\n{last_error}")


def season_start_year(moment: datetime) -> int:
    local = moment.astimezone(BEIJING)
    return local.year if local.month >= 7 else local.year - 1


def months_to_fetch(moment: datetime, start_year: int) -> list[str]:
    """抓取整个赛季：从开季的 8 月到赛季结束的次年 6 月（含历史与未来）。"""
    return [f"{start_year:04d}{month:02d}" for month in range(8, 13)] + [
        f"{start_year + 1:04d}{month:02d}" for month in range(1, 7)
    ]


def raw_filename(kind: str, key: str) -> str:
    return f"{kind.replace('.', '_')}_{key}.json"


def fetch_all(moment: datetime, start_year: int) -> None:
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    months = months_to_fetch(moment, start_year)
    jobs: list[tuple[Path, str]] = []
    for lg in LEAGUES.values():
        espn = lg["espn"]
        for month in months:
            url = f"{API_SITE}/{espn}/scoreboard?dates={month}&limit=500"
            jobs.append((RAW_DIR / raw_filename(espn, month), url))
        url = f"{API_STANDINGS}/{espn}/standings?season={start_year}"
        jobs.append((RAW_DIR / raw_filename(espn, "standings"), url))

    print(f"抓取 {start_year}/{str(start_year + 1)[-2:]} 赛季 · {len(jobs)} 个 ESPN 数据请求…", flush=True)
    errors: list[str] = []
    done = 0

    def run(job: tuple[Path, str]) -> tuple[Path, dict[str, Any]]:
        path, url = job
        return path, fetch_json(url)

    # ESPN 的站点接口单次响应偏慢；少量并发能明显缩短刷新时间。
    with ThreadPoolExecutor(max_workers=5) as pool:
        futures = {pool.submit(run, job): job for job in jobs}
        for future in as_completed(futures):
            path, _ = futures[future]
            try:
                _, payload = future.result()
                path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
                done += 1
                print(f"  [{done:02d}/{len(jobs)}] {path.name}", flush=True)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{path.name}: {exc}")
    if errors:
        raise BuildError("部分数据抓取失败：\n" + "\n".join(errors))


def load_raw(moment: datetime, start_year: int) -> dict[str, dict[str, Any]]:
    months = months_to_fetch(moment, start_year)
    payloads: dict[str, dict[str, Any]] = {}
    missing: list[str] = []
    for key, lg in LEAGUES.items():
        espn = lg["espn"]
        for month in months:
            path = RAW_DIR / raw_filename(espn, month)
            if not path.exists():
                missing.append(str(path))
                continue
            payloads[f"{espn}:{month}"] = json.loads(path.read_text(encoding="utf-8"))
        path = RAW_DIR / raw_filename(espn, "standings")
        if not path.exists():
            missing.append(str(path))
        else:
            payloads[f"{espn}:standings"] = json.loads(path.read_text(encoding="utf-8"))
    if missing:
        raise BuildError("离线缓存不完整，缺少：\n" + "\n".join(missing) + "\n请去掉 --offline 重新联网生成。")
    return payloads


# ---------------------------------------------------------------------------
# 已完赛比赛的事件时间线（进球、助攻、红黄牌、点球判罚）
# ---------------------------------------------------------------------------

TIMELINE_GOAL_KINDS = {"goal", "header_goal", "volley_goal", "free_kick_goal", "penalty_goal", "own_goal"}


def normalize_summary_key_events(summary: dict[str, Any]) -> list[dict[str, Any]]:
    """只保留可能进入比赛时间线的 summary.keyEvents，丢弃评论、阵容、统计等大字段。"""
    out: list[dict[str, Any]] = []
    for ev in summary.get("keyEvents", []):
        typ = ev.get("type") or {}
        text = str(typ.get("text") or "")
        tl = text.lower()
        if not (ev.get("scoringPlay") or "goal" in tl or "penalty" in tl or "card" in tl):
            continue
        out.append(
            {
                "id": ev.get("id"),
                "type": text,
                "text": ev.get("text"),
                "shortText": ev.get("shortText"),
                "clock": (ev.get("clock") or {}).get("displayValue"),
                "clockValue": (ev.get("clock") or {}).get("value"),
                "period": (ev.get("period") or {}).get("number"),
                "team": (ev.get("team") or {}).get("id"),
                "teamName": (ev.get("team") or {}).get("displayName"),
                "scoringPlay": bool(ev.get("scoringPlay")),
                "shootout": bool(ev.get("shootout")),
                "participants": [
                    {"id": (p.get("athlete") or {}).get("id"), "name": (p.get("athlete") or {}).get("displayName")}
                    for p in (ev.get("participants") or [])
                ],
                "wallclock": ev.get("wallclock"),
            }
        )
    return out


def _timeline_kind(type_text: str, scoring: bool) -> str | None:
    t = type_text.strip()
    if t == "Own Goal":
        return "own_goal"
    if t == "Penalty - Scored":
        return "penalty_goal"
    if t == "Penalty - Saved":
        return "penalty_saved"
    if t == "Penalty - Missed":
        return "penalty_missed"
    if t == "Penalty - Hit Woodwork":
        return "penalty_woodwork"
    if t == "Yellow Card":
        return "yellow_card"
    if t == "Red Card":
        return "red_card"
    if t == "Goal - Header":
        return "header_goal"
    if t == "Goal - Volley":
        return "volley_goal"
    if t == "Goal - Free-kick":
        return "free_kick_goal"
    if scoring and "goal" in t.lower():
        return "goal"
    return None


def parse_timeline_from_keys(keys: list[dict[str, Any]], home_id: str, away_id: str) -> list[dict[str, Any]]:
    """把 ESPN keyEvents 整理为紧凑时间线；进球后累计该时刻比分，卡片/点球判罚按发生顺序排列。"""
    home_score = 0
    away_score = 0
    timeline: list[dict[str, Any]] = []
    for ev in keys:
        if ev.get("shootout"):
            continue
        kind = _timeline_kind(str(ev.get("type") or ""), bool(ev.get("scoringPlay")))
        if not kind:
            continue
        team_id = str(ev.get("team") or "")
        if team_id not in {home_id, away_id}:
            continue
        side = "home" if team_id == home_id else "away"
        participants = [p for p in (ev.get("participants") or []) if p.get("name")]
        player = participants[0] if participants else None
        assist = participants[1] if len(participants) > 1 and kind in TIMELINE_GOAL_KINDS and kind not in {"own_goal", "penalty_goal"} else None
        if kind in TIMELINE_GOAL_KINDS:
            if side == "home":
                home_score += 1
            else:
                away_score += 1
        minute = str(ev.get("clock") or "").strip()
        if not minute:
            try:
                minute = f"{int(float(ev.get('clockValue') or 0) // 60)}'"
            except (TypeError, ValueError):
                minute = ""
        timeline.append(
            {
                "id": str(ev.get("id") or ""),
                "kind": kind,
                "minute": minute,
                "clock_seconds": int(float(ev.get("clockValue") or 0)),
                "period": int(ev.get("period") or 1),
                "side": side,
                "team_id": team_id,
                "player_id": str(player.get("id") or "") if player else "",
                "player": str(player.get("name") or "") if player else "",
                "assist_id": str(assist.get("id") or "") if assist else "",
                "assist": str(assist.get("name") or "") if assist else "",
                "score_after": f"{home_score}:{away_score}",
                "raw_type": str(ev.get("type") or ""),
            }
        )
    return timeline


def sync_match_timelines(snapshot: dict[str, Any], *, offline: bool, refresh: bool = False) -> dict[str, int]:
    """读取/增量抓取并缓存已完赛赛事的事件时间线，挂到每个比赛对象的 timeline 字段。

    在线刷新时只抓缓存中缺失的比赛（或 --refresh-events 全量重抓），不会重复下载已缓存的历史详情。
    离线模式只读 data/match_events.json。
    """
    cache: dict[str, Any] = {"version": 1, "matches": {}}
    if EVENTS_CACHE_PATH.exists():
        try:
            loaded = json.loads(EVENTS_CACHE_PATH.read_text(encoding="utf-8"))
            if isinstance(loaded, dict) and isinstance(loaded.get("matches"), dict):
                cache = loaded
        except Exception as exc:  # noqa: BLE001
            raise BuildError(f"比赛事件缓存损坏：{EVENTS_CACHE_PATH}：{exc}") from exc
    cached: dict[str, Any] = cache["matches"]
    past_matches = [m for m in snapshot["matches"] if m["is_past"]]
    missing = [m for m in past_matches if refresh or m["event_id"] not in cached]
    if missing and offline:
        raise BuildError(f"离线事件缓存缺少 {len(missing)} 场已完赛比赛，请联网运行一次生成器补齐：\n" + "\n".join(m["id"] for m in missing[:8]))
    if missing:
        print(f"补抓 {len(missing)} 场已完赛比赛的事件时间线（ESPN match summary）…", flush=True)
        errors: list[str] = []

        def fetch_one(match: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
            lg = LEAGUES[match["competition"]]
            url = f"{API_SITE}/{lg['espn']}/summary?event={match['event_id']}"
            summary = fetch_json(url, timeout=35, retries=3)
            keys = normalize_summary_key_events(summary)
            return match, keys

        with ThreadPoolExecutor(max_workers=8) as pool:
            futures = {pool.submit(fetch_one, m): m for m in missing}
            for future in as_completed(futures):
                m = futures[future]
                try:
                    match, keys = future.result()
                    timeline = parse_timeline_from_keys(keys, match["home"]["id"], match["away"]["id"])
                    cached[m["event_id"]] = {"competition": m["competition"], "timeline": timeline}
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"{m['id']} {m['home']['name']} vs {m['away']['name']}: {exc}")
        # 即使个别失败，也把成功的新数据写入缓存，便于下次只补抓失败的场次。
        cache["version"] = 1
        cache["matches"] = cached
        EVENTS_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        EVENTS_CACHE_PATH.write_text(json.dumps(cache, ensure_ascii=False, separators=(",", ":")), encoding="utf-8", newline="\n")
        if errors:
            raise BuildError("部分比赛事件时间线抓取失败：\n" + "\n".join(errors[:10]))

    timeline_matches = timeline_events = goals = assists = yellow = red = penalties = 0
    for m in snapshot["matches"]:
        if m["is_past"]:
            entry = cached.get(m["event_id"])
            if entry is None:
                raise BuildError(f"比赛事件缓存缺少：{m['id']}")
            timeline = entry.get("timeline", [])
            m["timeline"] = timeline
            m["timeline_count"] = len(timeline)
            timeline_matches += 1
            timeline_events += len(timeline)
            for ev in timeline:
                k = ev["kind"]
                if k in TIMELINE_GOAL_KINDS:
                    goals += 1
                    if ev.get("assist"):
                        assists += 1
                elif k == "yellow_card":
                    yellow += 1
                elif k == "red_card":
                    red += 1
                elif k.startswith("penalty_"):
                    penalties += 1
        else:
            m["timeline"] = []
            m["timeline_count"] = 0
    summary_stats = {
        "matches_with_timeline": timeline_matches, "timeline_events": timeline_events,
        "goals_and_own_goals": goals, "goals_with_assist": assists,
        "yellow_cards": yellow, "red_cards": red, "penalty_kicks_not_scored": penalties,
        "note": "事件时间与球员来自 ESPN match summary.keyEvents；分钟为比赛时钟 displayValue。",
    }
    snapshot["timeline_summary"] = summary_stats
    return summary_stats


# ---------------------------------------------------------------------------
# 整理数据
# ---------------------------------------------------------------------------


def stat_value(stats: dict[str, dict[str, Any]], name: str, default: float = 0) -> float:
    item = stats.get(name) or {}
    value = item.get("value")
    if value is None:
        try:
            value = item.get("displayValue")
        except AttributeError:
            value = None
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def parse_standings(payload: dict[str, Any], competition: str) -> list[dict[str, Any]]:
    lg = LEAGUES[competition]
    try:
        entries = payload["children"][0]["standings"]["entries"]
    except (KeyError, IndexError, TypeError) as exc:
        raise BuildError(f"{lg['name']}积分榜结构异常") from exc
    rows: list[dict[str, Any]] = []
    for entry in entries:
        team = entry["team"]
        stats = {s["name"]: s for s in entry.get("stats", []) if "name" in s}
        team_id = str(team["id"])
        name_en = team.get("displayName") or team.get("name") or team_id
        logos = team.get("logos") or []
        default_logo = next((x for x in logos if "default" in (x.get("rel") or [])), logos[0] if logos else {})
        logo_url = default_logo.get("href") or ""
        rows.append(
            {
                "rank": int(stat_value(stats, "rank")),
                "team_id": team_id,
                "name": TEAM_ZH.get(name_en, name_en),
                "name_en": name_en,
                "abbr": team.get("abbreviation") or name_en[:3].upper(),
                "color": safe_hex(TEAM_COLORS.get(team_id)),
                "logo_path": f"assets/team-logos/{team_id}.png" if logo_url else None,
                "logo_url": logo_url or None,
                "gp": int(stat_value(stats, "gamesPlayed")),
                "w": int(stat_value(stats, "wins")),
                "d": int(stat_value(stats, "ties")),
                "l": int(stat_value(stats, "losses")),
                "gf": int(stat_value(stats, "pointsFor")),
                "ga": int(stat_value(stats, "pointsAgainst")),
                "gd": int(stat_value(stats, "pointDifferential")),
                "pts": int(stat_value(stats, "points")),
            }
        )
    rows.sort(key=lambda r: (r["rank"], -r["pts"], -r["gd"], -r["gf"]))
    expected = {"laliga": 20, "epl": 20, "bundesliga": 18, "seriea": 20, "ligue1": 18, "ucl": 36}[competition]
    ranks = [r["rank"] for r in rows]
    if len(rows) != expected or sorted(ranks) != list(range(1, expected + 1)):
        raise BuildError(f"{lg['name']}积分榜校验失败：{len(rows)} 行，排名 {ranks[:8]}…")
    return rows


def table_team(row: dict[str, Any]) -> dict[str, Any]:
    """积分榜中的一队 → 比赛里使用的球队摘要。"""
    return {
        "id": row["team_id"],
        "name": row["name"],
        "name_en": row["name_en"],
        "abbr": row["abbr"],
        "color": row["color"],
        "logo_path": row.get("logo_path"),
        "logo_url": row.get("logo_url"),
        "rank": row["rank"],
        "gp": row["gp"],
        "w": row["w"],
        "d": row["d"],
        "l": row["l"],
        "gf": row["gf"],
        "ga": row["ga"],
        "gd": row["gd"],
        "pts": row["pts"],
    }


def team_in_match(raw_team: dict[str, Any], table: dict[str, dict[str, Any]]) -> dict[str, Any]:
    team_id = str(raw_team["id"])
    if team_id not in table:
        name = raw_team.get("displayName") or raw_team.get("name") or team_id
        raise BuildError(f"球队 {name}（id={team_id}）不在对应赛事积分榜中，无法给出排名")
    out = table_team(table[team_id])
    # 赛事事件里的球队对象有时带颜色；以色板为主，缺失时用它兜底。
    if out["color"] == "#174A3D":
        out["color"] = safe_hex("#" + str(raw_team.get("color", "")).lstrip("#"), out["color"])
    return out


def event_link(event: dict[str, Any]) -> str:
    for link in event.get("links", []):
        if "summary" in (link.get("rel") or []):
            return link.get("href") or ""
    return ""


def record_text(team: dict[str, Any]) -> str:
    gd = team["gd"]
    return f"{team['gp']}轮 {team['w']}胜{team['d']}平{team['l']}负，{team['pts']}分，进{team['gf']}球失{team['ga']}球（净胜{gd:+d}）"


def long_team_name(team: dict[str, Any]) -> str:
    if team["id"] == BARCA_ID:
        return "巴塞罗那"
    return team["name"]


def shift_dt(utc_value: str) -> datetime:
    return datetime.fromisoformat(utc_value.replace("Z", "+00:00")).astimezone(UTC)


def build_match(event: dict[str, Any], competition: str, table: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
    """把一条 ESPN 赛事转成内部结构。

    主数据保留本赛季五大联赛与欧冠的已完赛 + 未开赛全部场次；
    进行中的场次暂不纳入，等比赛结束后刷新即可自动进入历史。
    """
    competitions = event.get("competitions") or []
    if not competitions:
        return None
    comp = competitions[0]
    competitors = comp.get("competitors") or []
    home_raw = next((c for c in competitors if c.get("homeAway") == "home"), None)
    away_raw = next((c for c in competitors if c.get("homeAway") == "away"), None)
    if not home_raw or not away_raw:
        return None
    home_id = str(home_raw["team"]["id"])
    away_id = str(away_raw["team"]["id"])
    participants = {home_id, away_id}

    status = ((comp.get("status") or {}).get("type") or {})
    state = str(status.get("state") or "")
    if state not in {"pre", "post"}:
        return None
    start = shift_dt(event.get("date") or comp.get("date") or "")
    is_past = state == "post"
    # 已过开球时间但 ESPN 还没给出最终比分：保留该场，标记为“比分待更新”，
    # 不能直接丢弃，否则赛程总数会随抓取时间漂移。
    awaiting_result = (not is_past) and start <= BUILD_MOMENT

    start_bj = start.astimezone(BEIJING)
    detail = str(status.get("detail") or "")
    time_confirmed = True if is_past else (bool(comp.get("timeValid")) and detail.upper() != "TBD")
    home = team_in_match(home_raw["team"], table)
    away = team_in_match(away_raw["team"], table)
    home["name"] = long_team_name(home)
    away["name"] = long_team_name(away)
    is_barca = BARCA_ID in participants
    is_derby = home_id in BIG6_IDS and away_id in BIG6_IDS
    is_big6_side = bool(participants & set(BIG6_IDS))
    watch_big6 = is_big6_side and competition in {"epl", "ucl"}
    lg = LEAGUES[competition]
    venue = ((comp.get("venue") or {}).get("fullName") or (event.get("venue") or {}).get("displayName") or "待确认")

    home_score: int | None = None
    away_score: int | None = None
    home_winner = False
    away_winner = False
    if is_past:
        try:
            home_score = int(float(str(home_raw.get("score"))))
            away_score = int(float(str(away_raw.get("score"))))
        except (TypeError, ValueError) as exc:
            raise BuildError(f"已完赛事件缺少有效比分：{event.get('id')} {home['name']} vs {away['name']}") from exc
        home_winner = home_raw.get("winner") is True
        away_winner = away_raw.get("winner") is True

    # 未开赛且已确认时间的比赛：开球日前一个自然日的北京时间 09:00 提醒。
    # 已完赛场次保留该字段仅作结构一致，不会写入 VALARM。
    reminder_date = start_bj.date() - timedelta(days=1)
    reminder_bj = datetime.combine(reminder_date, clock_time(9, 0), tzinfo=BEIJING)
    reminder_utc = reminder_bj.astimezone(UTC)

    if is_past:
        icon = "✅"
        summary = f"✅ {lg['name']}｜{home['name']} {home_score}:{away_score} {away['name']}（已结束）"
    elif is_derby:
        icon = "🔥"
        summary = f"{icon} {lg['name']}｜{home['name']}（主）vs {away['name']}（客）"
    else:
        icon = "⚽"
        summary = f"{icon} {lg['name']}｜{home['name']}（主）vs {away['name']}（客）"
    if not is_past and not time_confirmed:
        summary = f"⏳ {lg['name']}时间待定｜{home['name']}（主）vs {away['name']}（客）"

    tags: list[str] = []
    if is_derby:
        tags.append("Big6 内战")
    elif competition == "epl" and is_big6_side:
        tags.append("英超 Big6")
    if competition == "ucl" and is_big6_side:
        tags.append("欧冠 Big6")

    return {
        "id": f"{competition}-{event['id']}",
        "event_id": str(event["id"]),
        "competition": competition,
        "competition_name": lg["name"],
        "start_utc": iso_z(start),
        "start_cst": start_bj.isoformat(timespec="seconds"),
        "date_cst": start_bj.strftime("%Y-%m-%d"),
        "time_cst": start_bj.strftime("%H:%M"),
        "month_cst": start_bj.strftime("%Y-%m"),
        "weekday_cst": start_bj.isoweekday(),
        "time_confirmed": time_confirmed,
        "time_status": "confirmed" if time_confirmed else "tbd",
        "is_past": is_past,
        "awaiting_result": awaiting_result,
        "match_status": "final" if is_past else "scheduled",
        "home_score": home_score,
        "away_score": away_score,
        "home_winner": home_winner,
        "away_winner": away_winner,
        "score_text": f"{home_score}:{away_score}" if is_past else None,
        "source_detail": detail,
        "home": home,
        "away": away,
        "home_away_text": f"{home['name']}（主） vs {away['name']}（客）",
        "venue": venue,
        "is_barcelona": is_barca,
        "is_big6_side": is_big6_side,
        "watch_big6": watch_big6,
        "is_big6_derby": is_derby,
        "tags": tags,
        "summary": summary,
        "reminder_at_utc": iso_z(reminder_utc),
        "reminder_at_cst": reminder_bj.isoformat(timespec="seconds"),
        "reminder_provisional": not time_confirmed,
        "reminder_passed_at_generation": True if (is_past or awaiting_result) else reminder_utc <= BUILD_MOMENT,
        "source_url": event_link(event),
    }


def describe_match(match: dict[str, Any], generated_local: str, season_label: str) -> str:
    lg = LEAGUES[match["competition"]]
    home, away = match["home"], match["away"]
    start_utc = shift_dt(match["start_utc"])
    hours = int((start_utc - BUILD_MOMENT).total_seconds() // 3600)
    lines: list[str] = []
    if match["is_past"]:
        home_score, away_score = match["home_score"], match["away_score"]
        if home_score > away_score:
            result_text = f"{home['name']}获胜"
        elif away_score > home_score:
            result_text = f"{away['name']}获胜"
        else:
            result_text = "双方战平"
        lines.append("✅ 比赛已结束｜" + lg["full_name"])
        lines.append("")
        lines.append(f"对阵：{home['name']}（主） vs {away['name']}（客）")
        lines.append(f"最终比分：{home['name']} {home_score} : {away_score} {away['name']}（{result_text}）")
        lines.append(f"开球：{chinese_datetime(start_utc)}（北京时间，UTC+8）")
        lines.append(f"场地：{match['venue']}")
        lines.append("")
        lines.append(f"📊 两队目前排名 · {lg['rank_label']}（截至 {generated_local}）")
        lines.append(f"{home['name']}：第{home['rank']}名｜{record_text(home)}")
        lines.append(f"{away['name']}：第{away['rank']}名｜{record_text(away)}")
        if match["tags"]:
            lines.append("")
            lines.append("标签：" + " · ".join(match["tags"]))
        lines.append("")
        lines.append("ℹ️ 本场已结束，仅作历史赛果保留，不设置日历提醒。")
        lines.append(f"数据源：ESPN · {season_label} 赛季")
        return "\n".join(lines)
    if match["time_confirmed"]:
        lines.append("⚽ 观赛提醒｜" + lg["full_name"])
        lines.append("")
        lines.append(f"对阵：{home['name']}（主） vs {away['name']}（客）")
        lines.append(f"开球：{chinese_datetime(start_utc)}（北京时间，UTC+8）")
        lines.append(f"场地：{match['venue']}")
    else:
        placeholder = start_utc.astimezone(BEIJING)
        lines.append("⏳ 时间待定｜" + lg["full_name"])
        lines.append("")
        lines.append(f"对阵：{home['name']}（主） vs {away['name']}（客）")
        lines.append(
            f"暂定比赛日：{placeholder.year}年{placeholder.month}月{placeholder.day}日（{weekday_zh(placeholder.date())}）"
        )
        lines.append("说明：ESPN 当前标记为 TBD，上述日期只是占位日期，不是官方确认的开球时间。")
        lines.append(f"场地：{match['venue']}")
    lines.append("")
    lines.append(f"📊 两队目前排名 · {lg['rank_label']}（截至 {generated_local}）")
    lines.append(f"{home['name']}：第{home['rank']}名｜{record_text(home)}")
    lines.append(f"{away['name']}：第{away['rank']}名｜{record_text(away)}")
    if match["tags"]:
        lines.append("")
        lines.append("标签：" + " · ".join(match["tags"]))
    lines.append("")
    if match["time_confirmed"]:
        lines.append("⏰ 日历提醒：开球日前一天 09:00（北京时间）")
    else:
        lines.append("⏰ 日历提醒：暂定比赛日前一天 09:00（北京时间）；时间未公布前，请把它当作待定预览。")
    lines.append(f"数据源：ESPN · {season_label} 赛季")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# iCalendar
# ---------------------------------------------------------------------------


def ics_escape(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = text.replace("\\", "\\\\")
    text = text.replace(";", "\\;").replace(",", "\\,")
    text = text.replace("\n", "\\n")
    return text


def fold_line(line: str) -> str:
    """RFC 5545：每行不超过 75 个 UTF-8 八位组，续行以一个空格开头。"""
    encoded = line.encode("utf-8")
    if len(encoded) <= 75:
        return line
    chunks: list[str] = []
    current = ""
    limit = 75
    for char in line:
        if len((current + char).encode("utf-8")) > limit:
            chunks.append(current)
            current = char
            limit = 74  # continuation line has a leading space (1 byte)
        else:
            current += char
    if current:
        chunks.append(current)
    return "\r\n ".join(chunks)


def ics_dt(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")


def negative_duration(delta: timedelta) -> str:
    """timedelta（正数）→ icalendar 的负 DURATION，如 -P1DT14H、-PT19H30M。"""
    total_minutes = int(delta.total_seconds() // 60)
    if total_minutes <= 0:
        raise ValueError("提醒必须早于开球")
    days, rest = divmod(total_minutes, 24 * 60)
    hours, minutes = divmod(rest, 60)
    value = "-P"
    if days:
        value += f"{days}D"
    if hours or minutes:
        value += "T"
        if hours:
            value += f"{hours}H"
        if minutes:
            value += f"{minutes}M"
    return value


def calendar_summary(match: dict[str, Any]) -> str:
    # 日历里的标题沿用生成时的中文标题；ICS 的 TEXT 需转义。
    return match["summary"]


def find_home_team(snapshot: dict[str, Any], home_id: str) -> tuple[dict[str, Any], str]:
    """在五大联赛积分榜中定位主队，返回（球队行，联赛 key）。"""
    for competition in DOMESTIC_ORDER:
        for row in snapshot["standings"][competition]:
            if row["team_id"] == home_id:
                return row, competition
    raise BuildError(f"主队 id={home_id} 不在五大联赛球队中")


def scope_for_home(snapshot: dict[str, Any], home_id: str) -> list[dict[str, Any]]:
    """所选主队对应导出的完整赛历范围（v4.0 起不再裁剪赛事）。

    v4.0：赛程与导出统一覆盖西甲、英超、德甲、意甲、法甲、欧冠本赛季全部
    已完赛+未开赛场次（1896 场）。主队决定配色、高亮、我的主队筛选和下一场卡片，
    不再把其他联赛的比赛排除在外。home_id 仍校验为可选主队，保持调用兼容。
    """
    _, _home_league = find_home_team(snapshot, home_id)
    return list(snapshot["matches"])


def build_ics(
    snapshot: dict[str, Any],
    matches: list[dict[str, Any]] | None = None,
    home_team: dict[str, Any] | None = None,
) -> str:
    generated = shift_dt(snapshot["generated_at_utc"])
    stamp = ics_dt(generated)
    if matches is None:
        matches = snapshot["matches"]
    team_name = home_team["name"] if home_team else "我的主队"
    lines: list[str] = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Five League Football Calendar//CN 2.0//ZH",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        f"X-WR-CALNAME:{team_name} · 五大联赛 + 欧冠 全赛季",
        f"X-WR-CALDESC:主队 {team_name}；西甲/英超/德甲/意甲/法甲/欧冠全量赛历；含已结束赛果与未来赛程；北京时间；未来场次开球前一天09:00提醒",
        "X-WR-TIMEZONE:Asia/Shanghai",
        "REFRESH-INTERVAL;VALUE=DURATION:PT12H",
        "X-PUBLISHED-TTL:PT12H",
    ]
    for match in matches:
        lg = LEAGUES[match["competition"]]
        start_utc = shift_dt(match["start_utc"])
        reminder_utc = shift_dt(match["reminder_at_utc"])
        lines += [
            "BEGIN:VEVENT",
            f"UID:barca-big6-{snapshot['season'].replace('/', '-')}-{match['competition']}-{match['event_id']}@football-calendar.local",
            f"DTSTAMP:{stamp}",
            f"LAST-MODIFIED:{stamp}",
            "SEQUENCE:0",
        ]
        if match["time_confirmed"]:
            lines += [
                f"DTSTART:{ics_dt(start_utc)}",
                f"DTEND:{ics_dt(start_utc + timedelta(hours=2))}",
                "STATUS:CONFIRMED",
                "TRANSP:TRANSPARENT" if match["is_past"] else "TRANSP:OPAQUE",
            ]
        else:
            placeholder = start_utc.astimezone(BEIJING).date()
            lines += [
                f"DTSTART;VALUE=DATE:{placeholder.strftime('%Y%m%d')}",
                f"DTEND;VALUE=DATE:{(placeholder + timedelta(days=1)).strftime('%Y%m%d')}",
                "STATUS:TENTATIVE",
                "TRANSP:OPAQUE",
            ]
        description = describe_match(match, snapshot["generated_local"], snapshot["season"])
        categories = ["足球", lg["name"]]
        if home_team and home_team["team_id"] in {match["home"]["id"], match["away"]["id"]}:
            categories.append(team_name)
        if match["is_big6_derby"]:
            categories.append("Big6内战")
        lines += [
            f"SUMMARY:{ics_escape(calendar_summary(match))}",
            f"DESCRIPTION:{ics_escape(description)}",
            f"LOCATION:{ics_escape(match['venue'])}",
            "CATEGORIES:" + ",".join(ics_escape(c) for c in categories),
            f"X-FOOTBALL-COMPETITION:{lg['name']}",
            f"X-TIME-STATUS:{match['time_status']}",
            f"X-MATCH-STATUS:{match['match_status']}",
            f"X-HOME-RANK:{match['home']['rank']}",
            f"X-AWAY-RANK:{match['away']['rank']}",
        ]
        if match["is_past"]:
            lines.append(f"X-FINAL-SCORE:{match['home_score']}-{match['away_score']}")
        # RFC 7986 的图像属性：供支持事件图片/徽章的日历客户端使用。
        # 传统日历客户端通常忽略它，因此队徽的主展示场景是 HTML 看板。
        branding = [
            ("LEAGUE", snapshot["competitions"][match["competition"]].get("logo_url")),
            ("HOME", match["home"].get("logo_url")),
            ("AWAY", match["away"].get("logo_url")),
        ]
        for role, image_url in branding:
            if image_url and re.match(r"^https://a\.espncdn\.com/[A-Za-z0-9._/-]+$", image_url):
                lines.append(f"IMAGE;VALUE=URI;DISPLAY=BADGE;FMTTYPE=image/png;X-FOOTBALL-ROLE={role}:{image_url}")
        if match.get("source_url"):
            lines.append(f"URL:{match['source_url']}")
        # 已结束的历史比赛只保留赛果，不设置任何提醒。
        if not match["is_past"]:
            lines += [
                "BEGIN:VALARM",
                "ACTION:DISPLAY",
            ]
            if match["time_confirmed"]:
                alarm_text = (
                    f"【比赛日前一天提醒】明天 {match['time_cst']}（北京时间），"
                    f"{match['home']['name']}（主）vs {match['away']['name']}（客），{lg['name']}。"
                )
                delta = start_utc - reminder_utc
                lines += [
                    f"DESCRIPTION:{ics_escape(alarm_text)}",
                    f"TRIGGER:{negative_duration(delta)}",
                ]
            else:
                alarm_text = (
                    f"【比赛日提醒】{lg['name']}本轮比赛暂列明天（北京时间），"
                    f"{match['home']['name']} vs {match['away']['name']}。开球时间待定，请刷新赛程确认。"
                )
                lines += [
                    f"DESCRIPTION:{ics_escape(alarm_text)}",
                    f"TRIGGER;VALUE=DATE-TIME:{ics_dt(reminder_utc)}",
                ]
            lines += ["END:VALARM"]
        lines.append("END:VEVENT")
    lines.append("END:VCALENDAR")
    return "\r\n".join(fold_line(line) for line in lines) + "\r\n"


# ---------------------------------------------------------------------------
# 渲染 HTML / 输出
# ---------------------------------------------------------------------------


def league_logo_urls(payload: dict[str, Any]) -> tuple[str, str]:
    """从赛事响应中取浅色 / 深色背景用的联赛标识 URL。"""
    try:
        logos = payload["leagues"][0].get("logos") or []
    except (KeyError, IndexError, TypeError):
        logos = []

    def pick(variant: str) -> str:
        for item in logos:
            if variant in (item.get("rel") or []):
                return item.get("href") or ""
        return (logos[0].get("href") or "") if logos else ""

    return pick("default"), pick("dark")


def sync_logo_assets(snapshot: dict[str, Any], *, offline: bool, force: bool = False) -> tuple[int, int]:
    """把队标与联赛标识下载到 assets/，让看板可以完全离线显示真实图形。

    下载源为 ESPN CDN 的 PNG。离线模式只检查已有资源，不发网络请求。
    """
    jobs: dict[str, str] = {}
    for rows in snapshot["standings"].values():
        for row in rows:
            if row.get("logo_path") and row.get("logo_url"):
                jobs[row["logo_path"]] = row["logo_url"]
    for info in snapshot["competitions"].values():
        if info.get("logo_path") and info.get("logo_url"):
            jobs[info["logo_path"]] = info["logo_url"]
        if info.get("logo_dark_path") and info.get("logo_dark_url"):
            jobs[info["logo_dark_path"]] = info["logo_dark_url"]

    for rel in jobs:
        if not rel.startswith("assets/") or ".." in Path(rel).parts:
            raise BuildError(f"非法的图形资源相对路径：{rel}")
        if not str(jobs[rel]).startswith("https://a.espncdn.com/"):
            raise BuildError(f"非预期的图形资源来源：{jobs[rel]}")

    missing = [rel for rel in jobs if not (ROOT / rel).is_file()]
    teams = sum(1 for rel in jobs if rel.startswith("assets/team-logos/"))
    leagues = len(jobs) - teams
    if offline:
        if missing:
            raise BuildError("离线缓存缺少队标/赛事标识资源，请先联网运行一次生成器：\n" + "\n".join(missing[:8]))
        return teams, leagues

    def download(rel: str, url: str) -> tuple[str, int]:
        path = ROOT / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.is_file() and path.stat().st_size > 0 and not force:
            return rel, path.stat().st_size
        request = Request(url, headers={**API_HEADERS, "Accept": "image/png,image/*;q=0.8,*/*;q=0.5"})
        last: Exception | None = None
        for attempt in range(3):
            try:
                with urlopen(request, timeout=35) as response:
                    data = response.read()
                if not data.startswith(b"\x89PNG\r\n\x1a\n") or len(data) < 200:
                    raise BuildError(f"返回的不是有效 PNG：{url}")
                tmp = path.with_name(path.name + ".tmp")
                tmp.write_bytes(data)
                tmp.replace(path)
                return rel, len(data)
            except Exception as exc:  # noqa: BLE001
                last = exc
                if attempt < 2:
                    time.sleep(0.8 * (attempt + 1))
        if path.is_file() and path.stat().st_size > 0:
            print(f"  提示：{rel} 更新失败，继续使用已有图形（{last}）", flush=True)
            return rel, path.stat().st_size
        raise BuildError(f"队标/赛事标识下载失败（{rel}）：{last}")

    errors: list[str] = []
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(download, rel, url) for rel, url in jobs.items()]
        for future in as_completed(futures):
            try:
                future.result()
            except Exception as exc:  # noqa: BLE001
                errors.append(str(exc))
    if errors:
        raise BuildError("部分队标/赛事标识下载失败：\n" + "\n".join(errors[:8]))
    return teams, leagues


def render_html(snapshot: dict[str, Any]) -> str:
    if not TEMPLATE_PATH.exists():
        raise BuildError(f"找不到看板模板：{TEMPLATE_PATH}")
    template = TEMPLATE_PATH.read_text(encoding="utf-8")
    marker = "__FOOTBALL_DATA_JSON__"
    team_marker = "__TEAM_LOGO_DATA_JSON__"
    league_marker = "__LEAGUE_LOGO_DATA_JSON__"
    squad_marker = "__SQUADS_JSON__"
    hotnews_marker = "__HOTNEWS_JSON__"
    photos_marker = "__PLAYER_PHOTOS_JSON__"
    injuries_marker = "__INJURIES_JSON__"
    team_stats_marker = "__TEAM_STATS_JSON__"
    club_marker = "__CLUB_INFO_JSON__"
    transfers_marker = "__TRANSFERS_JSON__"
    careers_marker = "__PLAYER_CAREERS_JSON__"
    extra_rankings_marker = "__EXTRA_RANKINGS_JSON__"
    for token in (marker, team_marker, league_marker, squad_marker, hotnews_marker, photos_marker, injuries_marker, team_stats_marker, club_marker, transfers_marker, careers_marker, extra_rankings_marker):
        if template.count(token) != 1:
            raise BuildError(f"看板模板必须且只能包含一个 {token} 占位符")
    data_json = json.dumps(snapshot, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    # 英冠等“只出现在赛事排名”的额外榜单单独注入；不进入主赛程、主队列表或每日主快照。
    extra_rankings: dict[str, Any] = {}
    if EXTRA_RANKINGS_PATH.exists():
        try:
            extra_rankings = json.loads(EXTRA_RANKINGS_PATH.read_text(encoding="utf-8"))
        except Exception as exc:
            raise BuildError(f"额外排名数据无法读取：{exc}") from exc

    # 把真实队徽与联赛标识直接内嵌为 data URI。这样 HTML 即使被单独移动、
    # 从聊天预览或沙箱打开，也不会因为找不到相对路径的 assets/ 而退回字母色块。
    def data_uri(relative_path: str) -> str:
        path = ROOT / relative_path
        if not path.is_file():
            raise BuildError(f"内嵌图形资源缺失：{relative_path}")
        raw = path.read_bytes()
        if not raw.startswith(b"\x89PNG\r\n\x1a\n"):
            raise BuildError(f"内嵌图形不是有效 PNG：{relative_path}")
        return "data:image/png;base64," + base64.b64encode(raw).decode("ascii")

    team_logo_data: dict[str, str] = {}
    for rows in snapshot["standings"].values():
        for row in rows:
            rel = row.get("logo_path")
            if rel and rel not in team_logo_data:
                team_logo_data[rel] = data_uri(rel)
    for rows in (extra_rankings.get("standings") or {}).values():
        for row in rows:
            rel = row.get("logo_path")
            if rel and rel not in team_logo_data:
                team_logo_data[rel] = data_uri(rel)
    league_logo_data: dict[str, str] = {}
    for info in snapshot["competitions"].values():
        for key in ("logo_path", "logo_dark_path"):
            rel = info.get(key)
            if rel and rel not in league_logo_data:
                league_logo_data[rel] = data_uri(rel)
    for info in (extra_rankings.get("competitions") or {}).values():
        for key in ("logo_path", "logo_dark_path"):
            rel = info.get(key)
            if rel and rel not in league_logo_data:
                league_logo_data[rel] = data_uri(rel)

    html = template.replace(marker, data_json)
    html = html.replace(team_marker, json.dumps(team_logo_data, ensure_ascii=False, separators=(",", ":")))
    html = html.replace(league_marker, json.dumps(league_logo_data, ensure_ascii=False, separators=(",", ":")))
    html = html.replace(extra_rankings_marker, json.dumps(extra_rankings, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/"))
    if not SQUADS_PATH.exists():
        raise BuildError(f"缺少主队阵容数据缓存：{SQUADS_PATH}")
    squads = json.loads(SQUADS_PATH.read_text(encoding="utf-8"))
    if len(squads.get("teams", {})) != len(snapshot.get("home_teams", [])):
        raise BuildError("主队阵容缓存与主队数量不一致，请重新生成 data/squads.json")
    html = html.replace(squad_marker, json.dumps(squads, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/"))
    if not HOTNEWS_PATH.exists():
        raise BuildError(f"缺少主队热点缓存：{HOTNEWS_PATH}")
    hotnews = json.loads(HOTNEWS_PATH.read_text(encoding="utf-8"))
    if len(hotnews.get("teams", {})) != len(snapshot.get("home_teams", [])):
        raise BuildError("主队热点缓存与主队数量不一致")
    html = html.replace(hotnews_marker, json.dumps(hotnews, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/"))
    if not PLAYER_PHOTOS_PATH.exists():
        raise BuildError(f"缺少球员赛季头像缓存：{PLAYER_PHOTOS_PATH}")
    player_photos = json.loads(PLAYER_PHOTOS_PATH.read_text(encoding="utf-8"))
    if not player_photos.get("photos"):
        raise BuildError("球员赛季头像缓存为空")
    html = html.replace(photos_marker, json.dumps(player_photos, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/"))
    if not INJURIES_PATH.exists():
        raise BuildError(f"缺少伤病名单缓存：{INJURIES_PATH}")
    injuries = json.loads(INJURIES_PATH.read_text(encoding="utf-8"))
    if len(injuries.get("teams", {})) != len(snapshot.get("home_teams", [])):
        raise BuildError("伤病名单缓存与主队数量不一致")
    html = html.replace(injuries_marker, json.dumps(injuries, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/"))
    if not TEAM_STATS_PATH.exists():
        raise BuildError(f"缺少主队数据缓存：{TEAM_STATS_PATH}")
    team_stats = json.loads(TEAM_STATS_PATH.read_text(encoding="utf-8"))
    if len(team_stats.get("teams", {})) != len(snapshot.get("home_teams", [])):
        raise BuildError("主队数据缓存与主队数量不一致")
    html = html.replace(team_stats_marker, json.dumps(team_stats, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/"))
    if not CLUB_INFO_PATH.exists():
        raise BuildError(f"缺少主队信息缓存：{CLUB_INFO_PATH}")
    club_info = json.loads(CLUB_INFO_PATH.read_text(encoding="utf-8"))
    if not TRANSFERS_PATH.exists():
        raise BuildError(f"缺少转会缓存：{TRANSFERS_PATH}")
    transfers = json.loads(TRANSFERS_PATH.read_text(encoding="utf-8"))
    html = html.replace(club_marker, json.dumps(club_info, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/"))
    html = html.replace(transfers_marker, json.dumps(transfers, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/"))
    if not PLAYER_CAREERS_PATH.exists():
        raise BuildError(f"缺少球员生涯缓存：{PLAYER_CAREERS_PATH}")
    player_careers = json.loads(PLAYER_CAREERS_PATH.read_text(encoding="utf-8"))
    if not player_careers.get("players") or not player_careers.get("teams"):
        raise BuildError("球员生涯缓存为空")
    html = html.replace(careers_marker, json.dumps(player_careers, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/"))
    if not RADAR_PATH.exists():
        raise BuildError(f"缺少球员雷达单文件：{RADAR_PATH}")
    radar_json = json.dumps(RADAR_PATH.read_text(encoding="utf-8"), ensure_ascii=False).replace("</", "<\\/")
    html = html.replace("__RADAR_HTML_JSON__", radar_json)
    return html


def write_outputs(snapshot: dict[str, Any]) -> None:
    SNAPSHOT_PATH.parent.mkdir(parents=True, exist_ok=True)
    SNAPSHOT_PATH.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8", newline="\n")
    home_row, home_league = find_home_team(snapshot, snapshot["default_home_id"])
    default_home = {**home_row, "league": home_league}
    default_scope = scope_for_home(snapshot, snapshot["default_home_id"])
    ICS_PATH.write_bytes(build_ics(snapshot, default_scope, default_home).encode("utf-8"))
    html = render_html(snapshot)
    HTML_PATH.write_text(html, encoding="utf-8", newline="\n")


def build_snapshot(payloads: dict[str, dict[str, Any]], moment: datetime, start_year: int) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    tables: dict[str, list[dict[str, Any]]] = {}
    table_maps: dict[str, dict[str, dict[str, Any]]] = {}
    for competition in LEAGUE_ORDER:
        lg = LEAGUES[competition]
        rows = parse_standings(payloads[f"{lg['espn']}:standings"], competition)
        tables[competition] = rows
        table_maps[competition] = {r["team_id"]: r for r in rows}
    competition_logos: dict[str, tuple[str, str]] = {}
    for competition in LEAGUE_ORDER:
        lg = LEAGUES[competition]
        first_month = months_to_fetch(moment, start_year)[0]
        competition_logos[competition] = league_logo_urls(payloads[f"{lg['espn']}:{first_month}"])

    seen_events: set[str] = set()
    matches: list[dict[str, Any]] = []
    for competition in LEAGUE_ORDER:
        lg = LEAGUES[competition]
        for month in months_to_fetch(moment, start_year):
            payload = payloads[f"{lg['espn']}:{month}"]
            for event in payload.get("events", []):
                eid = str(event.get("id", ""))
                if not eid or eid in seen_events:
                    continue
                seen_events.add(eid)
                match = build_match(event, competition, table_maps[competition])
                if match:
                    matches.append(match)
    matches.sort(key=lambda m: (m["start_utc"], LEAGUE_ORDER.index(m["competition"]), m["event_id"]))
    if not matches:
        raise BuildError("没有筛到任何比赛；请检查赛季年份或数据源。")

    generated_utc = moment.astimezone(UTC)
    generated_bj = moment.astimezone(BEIJING)
    generated_local = generated_bj.strftime("%Y-%m-%d %H:%M")
    season_label = f"{start_year}/{str(start_year + 1)[-2:]}"

    for match in matches:
        match["description"] = describe_match(match, generated_local, season_label)

    finished_matches = [m for m in matches if m["is_past"]]
    upcoming_matches = [m for m in matches if not m["is_past"]]
    counts = {
        "total": len(matches),
        "finished": len(finished_matches),
        "upcoming": len(upcoming_matches),
        "confirmed_time": sum(1 for m in upcoming_matches if m["time_confirmed"]),
        "time_tbd": sum(1 for m in upcoming_matches if not m["time_confirmed"]),
        "barcelona": sum(1 for m in matches if m["is_barcelona"]),
        "big6_derby": sum(1 for m in matches if m["is_big6_derby"]),
        "watch_big6": sum(1 for m in matches if m["watch_big6"]),
        "reminders_active_at_generation": sum(1 for m in upcoming_matches if not m["reminder_passed_at_generation"]),
        "reminders_passed_at_generation": sum(1 for m in upcoming_matches if m["reminder_passed_at_generation"]),
    }
    by_comp = {
        comp: {
            "count": sum(1 for m in matches if m["competition"] == comp),
            "finished": sum(1 for m in finished_matches if m["competition"] == comp),
            "upcoming": sum(1 for m in upcoming_matches if m["competition"] == comp),
            "confirmed": sum(1 for m in upcoming_matches if m["competition"] == comp and m["time_confirmed"]),
            "tbd": sum(1 for m in upcoming_matches if m["competition"] == comp and not m["time_confirmed"]),
        }
        for comp in LEAGUE_ORDER
    }

    snapshot: dict[str, Any] = {
        "schema_version": 3,
        "generator_version": VERSION,
        "generated_at_utc": iso_z(generated_utc),
        "generated_at_cst": generated_bj.isoformat(timespec="seconds"),
        "generated_local": generated_local,
        "season": season_label,
        "season_start_year": start_year,
        "timezone": "Asia/Shanghai",
        "timezone_label": "北京时间（UTC+8）",
        "source": {"name": "ESPN", "site": "https://www.espn.com/soccer/"},
        "default_home_id": BARCA_ID,
        "domestic_order": DOMESTIC_ORDER,
        "league_order": LEAGUE_ORDER,
        "scope": {
            "master": "主数据包含本赛季五大联赛与欧冠的已完赛与未开赛全部场次（不含进行中场次），供看板按任意主队实时组合。",
            "home_rule": "v4.0 起赛程日历与 ICS 统一展示五大联赛与欧冠本赛季全部已完赛+未开赛场次（共1896场）。所选主队用于专属配色、高亮、下一场卡片、我的主队/主队赛果日筛选；不再按主队裁剪赛事范围。",
            "laliga": "西班牙足球甲级联赛本赛季全部已完赛与未开赛场次",
            "epl": "英格兰足球超级联赛本赛季全部已完赛与未开赛场次",
            "bundesliga": "德国足球甲级联赛本赛季全部已完赛与未开赛场次",
            "seriea": "意大利足球甲级联赛本赛季全部已完赛与未开赛场次",
            "ligue1": "法国足球甲级联赛本赛季全部已完赛与未开赛场次",
            "ucl": "欧冠联赛阶段本赛季全部已完赛与未开赛场次",
            "cutoff": "已完赛（post）保留最终比分；未开赛（pre 且开球时刻尚未过去）保留赛程。进行中的场次暂不纳入，赛后可刷新纳入；欧冠尚未产生的对阵不在其中。",
        },
        "alarm_rule": {
            "confirmed": "开球日前一个自然日的北京时间 09:00（相对开球的负时长触发器）",
            "tbd": "暂定比赛日前一天 09:00 的绝对时间触发器；时间未确认，仅作待定预览",
            "note": "已完赛的历史场次只保留赛果，不设置 VALARM 提醒；未开赛但生成时已经过去的提醒时刻不会在导入后补发。",
        },
        "counts": counts,
        "by_competition": by_comp,
        "competitions": {
            comp: {
                "key": comp,
                "name": LEAGUES[comp]["name"],
                "full_name": LEAGUES[comp]["full_name"],
                "rank_label": LEAGUES[comp]["rank_label"],
                "accent": LEAGUES[comp]["accent"],
                "logo_path": f"assets/league-logos/{comp}.png",
                "logo_dark_path": f"assets/league-logos/{comp}-dark.png",
                "logo_url": competition_logos[comp][0] or None,
                "logo_dark_url": competition_logos[comp][1] or competition_logos[comp][0] or None,
            }
            for comp in LEAGUE_ORDER
        },
        "big6_ids": BIG6_ORDER,
        "barca_id": BARCA_ID,
        "standings": tables,
        "home_teams": [
            {**row, "id": row["team_id"], "league": competition}
            for competition in DOMESTIC_ORDER
            for row in tables[competition]
        ],
        "matches": matches,
    }
    return snapshot, matches


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="生成巴萨 / 英超Big6 / 欧冠足球比赛日历")
    parser.add_argument("--offline", action="store_true", help="使用 data/raw 的缓存离线生成（开发验证用）")
    parser.add_argument("--refresh-events", action="store_true", help="全量重抓已完赛比赛的事件时间线（进球/助攻/红黄牌）")
    args = parser.parse_args(argv)

    global BUILD_MOMENT
    BUILD_MOMENT = now_utc()
    start_year = season_start_year(BUILD_MOMENT)
    try:
        if args.offline:
            print("离线模式：读取 data/raw 中的 ESPN 缓存…", flush=True)
            payloads = load_raw(BUILD_MOMENT, start_year)
        else:
            fetch_all(BUILD_MOMENT, start_year)
            payloads = load_raw(BUILD_MOMENT, start_year)
        snapshot, _ = build_snapshot(payloads, BUILD_MOMENT, start_year)
        timeline_stats = sync_match_timelines(snapshot, offline=args.offline, refresh=args.refresh_events)
        logo_teams, logo_leagues = sync_logo_assets(snapshot, offline=args.offline, force=not args.offline)
        write_outputs(snapshot)
    except BuildError as exc:
        print(f"\n生成失败：{exc}", file=sys.stderr)
        return 1

    c = snapshot["counts"]
    print("\n生成完成：")
    print(f"  赛季：{snapshot['season']}　数据截至：{snapshot['generated_local']}（北京时间）")
    print(f"  主数据共 {c['total']} 场：本赛季五大联赛 + 欧冠（已结束 {c['finished']} 场，未开赛 {c['upcoming']} 场）")
    print(f"  未开赛里确认时间 {c['confirmed_time']} 场、待定 {c['time_tbd']} 场；全赛季巴萨相关 {c['barcelona']} 场、Big6 内战 {c['big6_derby']} 场")
    print(f"  可切换 {len(snapshot['home_teams'])} 支五大联赛主队；赛程与导出覆盖五大联赛+欧冠全部历史赛果与未来赛程")
    for comp in LEAGUE_ORDER:
        info = snapshot["by_competition"][comp]
        print(f"    {LEAGUES[comp]['name']}：{info['count']} 场（已确认时间 {info['confirmed']}，待定 {info['tbd']}）")
    print(f"  提醒：生成时仍有效 {c['reminders_active_at_generation']} 场；提醒点已过 {c['reminders_passed_at_generation']} 场")
    print(f"  图形：{logo_teams} 支球队的真实队标 + {logo_leagues} 份联赛标识（含深色背景版）已缓存到 assets/")
    ts = timeline_stats
    print(f"  比赛事件：{ts['matches_with_timeline']} 场历史时间线，{ts['timeline_events']} 个关键事件（进球/乌龙 {ts['goals_and_own_goals']}，其中助攻 {ts['goals_with_assist']}，黄牌 {ts['yellow_cards']}，红牌 {ts['red_cards']}，未进点球 {ts['penalty_kicks_not_scored']}）")
    default_scope = scope_for_home(snapshot, snapshot["default_home_id"])
    default_past = sum(1 for m in default_scope if m["is_past"])
    print(f"  默认 .ics：主队巴萨主题，完整赛历 {len(default_scope)} 场（已结束 {default_past} + 未开赛 {len(default_scope) - default_past}）；切换主队仍覆盖相同全量范围，仅主题/高亮不同")
    print(f"  日历：{ICS_PATH}")
    print(f"  看板：{HTML_PATH}")
    print(f"  快照：{SNAPSHOT_PATH}")
    return 0


BUILD_MOMENT: datetime = now_utc()


if __name__ == "__main__":
    raise SystemExit(main())
