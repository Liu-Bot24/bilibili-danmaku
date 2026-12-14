"""Dashboard sections built from existing tables: verified traffic, funnel, parse health.

Kept apart from analytics.py so the long-standing metric definitions there stay as
they are; everything here only reads.

The table queries run in the builder process (store_extras), which saves their result before it
publishes the dashboard they belong to. A web worker only combines that saved result with the
dashboard's own page views (build_extras); it queries the tables itself only for a dashboard
that has no saved result, such as one built before this arrangement.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any

from danmaku_backend.services.database import connect_state_db, ensure_state_db
from danmaku_backend.services.parse_log import parse_health
from danmaku_backend.settings import OPS_DASHBOARD_CACHE_FILE, STATE_DB_PATH

EXTRAS_DIR = OPS_DASHBOARD_CACHE_FILE.parent / "ops_extras"
AI_CATEGORIES = (
    "content_analysis", "deep_analysis", "comment_analysis", "full_analysis",
    "custom_content", "custom_deep", "custom_comment", "custom_full",
)
FUNNEL_STEPS = (
    ("visits", "浏览器访问（JS 确认）"),
    ("parse_intent", "提交解析"),
    ("parse_success", "解析成功"),
    ("export", "下载 CSV/TXT"),
    ("ai", "发起 AI 分析"),
    ("share", "生成分享报告"),
)
SEARCH_HOSTS = ("bing.com", "baidu.com", "google.", "sogou.com", "so.com", "yandex.", "quark.cn", "sm.cn", "duckduckgo.com")
AI_HOSTS = ("doubao.com", "chatgpt.com", "kimi.", "deepseek.com", "perplexity.ai", "wenxin.baidu.com", "yuanbao.tencent.com", "metaso.cn")
SOCIAL_HOSTS = ("zhihu.com", "bilibili.com", "weibo.", "xiaohongshu.com", "douyin.com", "qq.com", "weixin", "linux.do", "v2ex.com", "github.com", "x.com", "twitter.com", "reddit.com")


def _channel(domain: str) -> str:
    host = (domain or "").lower()
    if not host or host in {"直接/未知", "直接访问"}:
        return "直接/未知"
    if host.endswith("liu-qi.cn"):
        return "自有站点"
    for group, hosts in (("AI 助手", AI_HOSTS), ("搜索引擎", SEARCH_HOSTS), ("社区/社交", SOCIAL_HOSTS)):
        if any(token in host for token in hosts):
            return group
    return "其他外链"


def _scope(site_filter: str, excluded: list[str]) -> tuple[str, list[Any]]:
    clause, args = "", []
    if site_filter in {"cn", "en"}:
        clause += " AND site = ?"
        args.append(site_filter)
    if excluded:
        clause += f" AND ip_hash NOT IN ({','.join('?' for _ in excluded)})"
        args.extend(excluded)
    return clause, args


def _saved_file(date_keys: list[str], site_filter: str, excluded_ip_hashes: set[str]) -> Path:
    """<range and site>-<viewer exclusion>.json, so the same range built for another viewer can be found."""
    span = hashlib.sha1(json.dumps([2, date_keys[0], date_keys[-1], site_filter]).encode("utf-8")).hexdigest()[:16]
    viewer = hashlib.sha1(json.dumps(sorted(excluded_ip_hashes)).encode("utf-8")).hexdigest()[:16] if excluded_ip_hashes else "everyone"
    return EXTRAS_DIR / f"{span}-{viewer}.json"


def store_extras(date_keys: list[str], site_filter: str, excluded_ip_hashes: set[str]) -> None:
    """Query the tables for a range and save the result. Run by the builder process, before it builds the dashboard."""
    queried = _query_extras(date_keys, site_filter, excluded_ip_hashes)
    EXTRAS_DIR.mkdir(parents=True, exist_ok=True)
    if EXTRAS_DIR.stat().st_mode & 0o007:
        # uWSGI and its children run with umask 0; the saved results are for the site's user and group.
        os.chmod(EXTRAS_DIR, 0o770)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=str(EXTRAS_DIR), delete=False) as handle:
        json.dump(queried, handle, ensure_ascii=False)
        temp_name = handle.name
    os.chmod(temp_name, 0o660)
    os.replace(temp_name, _saved_file(date_keys, site_filter, excluded_ip_hashes))
    saved = sorted(EXTRAS_DIR.glob("*.json"), key=lambda item: item.stat().st_mtime, reverse=True)
    for old in saved[24:]:
        old.unlink(missing_ok=True)


def _saved_extras(date_keys: list[str], site_filter: str, excluded_ip_hashes: set[str]) -> dict[str, Any] | None:
    """Read the companion for precisely the dashboard's date, site and viewer."""
    path = _saved_file(date_keys, site_filter, excluded_ip_hashes)
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return saved if isinstance(saved, dict) and "funnel" in saved else None


def build_extras(date_keys: list[str], site_filter: str, excluded_ip_hashes: set[str], daily_pv: dict[str, int]) -> dict[str, Any]:
    queried = _saved_extras(date_keys, site_filter, excluded_ip_hashes)
    if queried is None:
        queried = _query_extras(date_keys, site_filter, excluded_ip_hashes)
    visits = int(queried["visits"])
    visits_daily = queried["visits_daily"]
    page_pv = sum(int(daily_pv.get(key, 0)) for key in date_keys)
    return {
        "verified_traffic": {
            "tracking_start": queried["tracking_start"],
            "visits": visits,
            "visit_actors": queried["visit_actors"],
            "ua_page_pv": page_pv,
            "pv_per_visit": round(page_pv / visits, 2) if visits else None,
            "daily": [{"date": key, "visits": visits_daily.get(key, 0), "ua_pv": int(daily_pv.get(key, 0))} for key in date_keys],
            "channels": queried["channels"],
            "sources": queried["sources"],
            "entries": queried["entries"],
        },
        "funnel": queried["funnel"],
        "parse_health": queried["parse_health"],
    }


def _query_extras(date_keys: list[str], site_filter: str, excluded_ip_hashes: set[str]) -> dict[str, Any]:
    """Everything build_extras needs from the tables, in a form that can be saved as JSON."""
    ensure_state_db(STATE_DB_PATH)
    start, end = date_keys[0], date_keys[-1]
    excluded = sorted(excluded_ip_hashes)
    clause, args = _scope(site_filter, excluded)
    with connect_state_db(STATE_DB_PATH) as conn:
        visit_rows = conn.execute(
            f"SELECT date, source_domain, entry_path, ip_hash FROM ops_visits WHERE date >= ? AND date <= ?{clause}",
            [start, end, *args],
        ).fetchall()
        events = conn.execute(
            f"""
            SELECT category, COUNT(*) AS events,
                   SUM(CASE WHEN status < 400 THEN 1 ELSE 0 END) AS ok,
                   COUNT(DISTINCT ip_hash) AS actors,
                   COUNT(DISTINCT CASE WHEN status < 400 THEN ip_hash END) AS ok_actors
            FROM analytics_events
            WHERE date >= ? AND date <= ? AND is_bot = 0{clause}
            GROUP BY category
            """,
            [start, end, *args],
        ).fetchall()
        ai_actors = conn.execute(
            f"""
            SELECT COUNT(DISTINCT ip_hash) FROM analytics_events
            WHERE date >= ? AND date <= ? AND is_bot = 0 AND status < 400
              AND category IN ({','.join('?' for _ in AI_CATEGORIES)}){clause}
            """,
            [start, end, *AI_CATEGORIES, *args],
        ).fetchone()[0]
        export_actors = conn.execute(
            f"""
            SELECT COUNT(DISTINCT ip_hash) FROM analytics_events
            WHERE date >= ? AND date <= ? AND is_bot = 0
              AND category IN ('click_csv_download_click', 'click_txt_download_click', 'download_csv', 'download_txt'){clause}
            """,
            [start, end, *args],
        ).fetchone()[0]
        first_visit = conn.execute("SELECT MIN(date) FROM ops_visits").fetchone()[0]

    visits_daily = Counter(row["date"] for row in visit_rows)
    channels: Counter[str] = Counter(_channel(row["source_domain"]) for row in visit_rows)
    sources: Counter[str] = Counter(row["source_domain"] or "直接/未知" for row in visit_rows)
    entries: Counter[str] = Counter(row["entry_path"] or "/" for row in visit_rows)

    by_category = {row["category"]: dict(row) for row in events}

    def events_of(*names: str, ok_only: bool = False) -> int:
        return sum(by_category.get(name, {}).get("ok" if ok_only else "events", 0) for name in names)

    visit_actors = len({row["ip_hash"] for row in visit_rows})
    steps = {
        "visits": (len(visit_rows), visit_actors),
        "parse_intent": (events_of("click_parse_danmaku_click"), by_category.get("click_parse_danmaku_click", {}).get("actors", 0)),
        "parse_success": (events_of("download_generate", ok_only=True), by_category.get("download_generate", {}).get("ok_actors", 0)),
        "export": (events_of("click_csv_download_click", "click_txt_download_click"), int(export_actors or 0)),
        "ai": (events_of(*AI_CATEGORIES, ok_only=True), int(ai_actors or 0)),
        "share": (events_of("report_save", ok_only=True), by_category.get("report_save", {}).get("ok_actors", 0)),
    }
    # Rates use distinct network identities: one visitor often clicks parse several times.
    funnel = []
    previous = None
    top = steps["visits"][1] or None
    for key, label in FUNNEL_STEPS:
        count, actors = steps[key]
        funnel.append(
            {
                "key": key,
                "name": label,
                "events": count,
                "actors": actors,
                "of_first": round(actors / top, 4) if top else None,
                "of_previous": round(actors / previous, 4) if previous else None,
            }
        )
        previous = actors or None

    return {
        "tracking_start": first_visit,
        "visits": len(visit_rows),
        "visit_actors": visit_actors,
        "visits_daily": dict(visits_daily),
        "channels": [{"name": name, "value": value} for name, value in channels.most_common()],
        "sources": [{"name": name, "value": value} for name, value in sources.most_common(12)],
        "entries": [{"name": name, "value": value} for name, value in entries.most_common()],
        "funnel": funnel,
        "parse_health": parse_health(start, end, site_filter, excluded_ip_hashes),
    }
