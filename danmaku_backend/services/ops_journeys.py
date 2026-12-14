"""Visit-level views for the ops dashboard: paths, single-visit trace, video profile, heatmap.

A "visit" is the browser-side short visit id (ops_visits; 30 minutes idle / 24 hours max).
Only events the server could link to that id are used, so the views cover browsers that ran
the page script; automation that never executes JS is absent by construction.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import time
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from danmaku_backend.services.database import connect_state_db, ensure_state_db
from danmaku_backend.services.parse_log import ERROR_KIND_LABELS
from danmaku_backend.settings import OPS_DASHBOARD_CACHE_FILE, STATE_DB_PATH

AI_BUILTIN = {"content_analysis", "deep_analysis", "comment_analysis", "full_analysis"}
AI_CUSTOM = {"custom_content", "custom_deep", "custom_comment", "custom_full"}
AI_KIND_LABELS = {
    "content_analysis": "内容分析", "deep_analysis": "深度分析", "comment_analysis": "评论联合分析", "full_analysis": "全量综合分析",
    "custom_content": "内容分析", "custom_deep": "深度分析", "custom_comment": "评论联合分析", "custom_full": "全量综合分析",
}
ENTRY_LABELS = {"/": "首页", "/result": "结果页", "/faq": "FAQ", "/plugin": "插件页"}
UI_REASON_LABELS = {
    "upstream_blocked": "B站接口限制", "video_unavailable": "视频不可见", "timeout": "超时", "rate_limited": "请求过于频繁",
    "invalid_input": "输入无效", "missing_material": "缺少材料", "bad_file": "文件格式", "network": "网络/跨域",
    "auth": "鉴权失败", "other": "其他",
}
UI_EVENT_NAMES = {
    "ui_error_parse_shown": "解析失败提示", "ui_error_analysis_shown": "AI 分析失败提示",
    "ui_error_upload_shown": "上传失败提示", "ui_error_share_shown": "分享失败提示",
    "ui_custom_analysis_succeeded": "自主模型分析成功", "ui_custom_analysis_failed": "自主模型分析失败",
}
WEEKDAYS = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
MAX_PATH_STEPS = 6
SANKEY_STEPS = 5
ID_RE = re.compile(r"^[0-9a-f]{32}$")


def step_label(category: str, status: int) -> str | None:
    """Map one event to a journey step; None for background noise (polls, covers, assets)."""
    if category == "page_home":
        return "首页"
    if category == "page_result":
        return "结果页"
    if category == "page_faq":
        return "FAQ"
    if category == "page_plugin":
        return "插件页"
    if category == "click_parse_danmaku_click":
        return "提交解析"
    if category == "download_generate":
        return "解析成功" if status < 400 else "解析失败"
    if category in {"click_csv_download_click", "click_txt_download_click", "download_csv", "download_txt"}:
        return "下载文件"
    if category in AI_BUILTIN:
        return "AI·内置" if status < 400 else "AI 请求被拒"
    if category in AI_CUSTOM:
        return "AI·自主"
    if category in {"subtitle_upload", "comment_upload"}:
        return "上传材料" if status < 400 else "上传失败"
    if category == "report_save":
        return "生成分享" if status < 400 else "分享失败"
    if category == "report_view":
        return "打开分享"
    if category.startswith("ui_error_"):
        return "看到错误"
    if category == "ui_custom_analysis_failed":
        return "自主模型失败"
    if category in {"click_plugin_store_click", "click_plugin_download_click", "click_comment_plugin_store_click",
                    "click_comment_plugin_download_click", "click_plugin_github_click", "click_comment_plugin_github_click"}:
        return "获取插件"
    if category == "click_nav_blog_click":
        return "去博客"
    return None


def _scope(site_filter: str, excluded: list[str], prefix: str = "") -> tuple[str, list[Any]]:
    clause, args = "", []
    if site_filter in {"cn", "en"}:
        clause += f" AND {prefix}site = ?"
        args.append(site_filter)
    if excluded:
        clause += f" AND {prefix}ip_hash NOT IN ({','.join('?' for _ in excluded)})"
        args.extend(excluded)
    return clause, args


def _parse_ts(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo else parsed.astimezone()


def _video_meta(conn, bvids: set[str]) -> dict[str, dict[str, Any]]:
    ids = sorted(bvids)
    meta = {}
    # SQLite 3.26 on the server allows at most 999 bound parameters per statement.
    for offset in range(0, len(ids), 500):
        chunk = ids[offset:offset + 500]
        marks = ",".join("?" for _ in chunk)
        for row in conn.execute(f"SELECT bvid, data_json FROM video_metadata_cache WHERE bvid IN ({marks})", chunk):
            try:
                data = json.loads(row["data_json"])
            except (TypeError, ValueError):
                continue
            if isinstance(data, dict):
                meta[row["bvid"]] = data
    return meta


def _bucket(value: Any, edges: list[tuple[float, str]], last: str) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "未知"
    for edge, label in edges:
        if number < edge:
            return label
    return last


SEARCH_SOURCES = ("bing.", "baidu.", "google.", "sogou.", "so.com", "quark.")
# Paths are built with the dashboard they belong to and expire with it.
JOURNEY_CACHE_SECONDS = 900
JOURNEY_KINDS = ("all", "ai", "failed", "search", "returning")
JOURNEY_DIR = OPS_DASHBOARD_CACHE_FILE.parent / "ops_journeys"


def _visit_matches(row: dict[str, Any], kind: str) -> bool:
    if kind == "ai":
        return row["ai"]
    if kind == "failed":
        return row["parse_failed"] or row["error_seen"]
    if kind == "search":
        return any(token in (row.get("source") or "") for token in SEARCH_SOURCES)
    if kind == "returning":
        return (row.get("first_seen_days") or 0) > 0
    return True


def _journeys_file(date_keys: list[str], site_filter: str, excluded_ip_hashes: set[str]) -> Path:
    scope = json.dumps([date_keys[0], date_keys[-1], site_filter, sorted(excluded_ip_hashes)])
    return JOURNEY_DIR / (hashlib.sha1(scope.encode("utf-8")).hexdigest() + ".json")


def store_journeys(date_keys: list[str], site_filter: str, excluded_ip_hashes: set[str], force: bool = False) -> None:
    """Build the paths of a range and save them with the visit list of every filter. Run by the builder process."""
    path = _journeys_file(date_keys, site_filter, excluded_ip_hashes)
    try:
        if not force and time.time() - path.stat().st_mtime < JOURNEY_CACHE_SECONDS:
            return
    except OSError:
        pass
    base = _journeys_for_scope(date_keys, site_filter, excluded_ip_hashes)
    visits = base.pop("all_visits")
    base["visits_by_kind"] = {}
    for kind in JOURNEY_KINDS:
        rows = [row for row in visits if _visit_matches(row, kind)]
        base["visits_by_kind"][kind] = {"visits": rows[:120], "visits_matched": len(rows)}
    JOURNEY_DIR.mkdir(parents=True, exist_ok=True)
    if JOURNEY_DIR.stat().st_mode & 0o007:
        # uWSGI and its children run with umask 0; the saved paths are for the site's user and group.
        os.chmod(JOURNEY_DIR, 0o770)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=str(JOURNEY_DIR), delete=False) as handle:
        json.dump(base, handle, ensure_ascii=False)
        temp_name = handle.name
    os.chmod(temp_name, 0o660)
    os.replace(temp_name, path)
    saved = sorted(JOURNEY_DIR.glob("*.json"), key=lambda item: item.stat().st_mtime, reverse=True)
    for old in saved[12:]:
        old.unlink(missing_ok=True)


def cached_journeys(
    date_keys: list[str], site_filter: str, excluded_ip_hashes: set[str], kind: str = "all"
) -> tuple[dict[str, Any] | None, bool]:
    """The saved paths of a range, with one visit filter applied; never builds. Returns (paths, fresh)."""
    path = _journeys_file(date_keys, site_filter, excluded_ip_hashes)
    try:
        fresh = time.time() - path.stat().st_mtime < JOURNEY_CACHE_SECONDS
        saved = json.loads(path.read_text(encoding="utf-8"))
        by_kind = saved.pop("visits_by_kind")
    except (OSError, ValueError, KeyError, AttributeError):
        return None, False
    chosen = by_kind.get(kind if kind in JOURNEY_KINDS else "all") or {"visits": [], "visits_matched": 0}
    return {**saved, **chosen}, fresh


def _journeys_for_scope(date_keys: list[str], site_filter: str, excluded_ip_hashes: set[str]) -> dict[str, Any]:
    ensure_state_db(STATE_DB_PATH)
    start, end = date_keys[0], date_keys[-1]
    excluded = sorted(excluded_ip_hashes)
    clause, args = _scope(site_filter, excluded)
    with connect_state_db(STATE_DB_PATH) as conn:
        visits = {
            (row["site"], row["visit_id"]): dict(row)
            for row in conn.execute(
                f"SELECT * FROM ops_visits WHERE date >= ? AND date <= ?{clause}", [start, end, *args]
            )
        }
        sequences = {key: ["进入·" + ENTRY_LABELS.get(v.get("entry_path") or "", "其他页面")]
                     for key, v in visits.items()}
        event_counts = Counter()
        last_event = {}
        videos = defaultdict(list)
        for row in conn.execute(
            f"""
            SELECT site, visit_id, ts, category, status, bvid
            FROM analytics_events
            WHERE date >= ? AND date <= ? AND is_bot = 0 AND visit_id IS NOT NULL{clause}
            ORDER BY ts, id
            """,
            [start, end, *args],
        ):
            key = (row["site"], row["visit_id"])
            if key not in visits:
                continue
            event_counts[key] += 1
            last_event[key] = row["ts"]
            steps = sequences[key]
            step = step_label(row["category"], int(row["status"] or 0))
            if step and steps[-1] != step:
                steps.append(step)
            ids = videos[key]
            if row["bvid"] and len(ids) < 3 and row["bvid"] not in ids:
                ids.append(row["bvid"])
        parse_rows = conn.execute(
            f"""
            SELECT bvid, COUNT(*) AS parses FROM analytics_events
            WHERE date >= ? AND date <= ? AND is_bot = 0 AND category = 'download_generate'
              AND status < 400 AND bvid IS NOT NULL{clause}
            GROUP BY bvid
            """,
            [start, end, *args],
        ).fetchall()
        ui_rows = conn.execute(
            f"""
            SELECT category, path, COUNT(*) AS count FROM analytics_events
            WHERE date >= ? AND date <= ? AND is_bot = 0 AND category LIKE 'ui\\_%' ESCAPE '\\'{clause}
            GROUP BY category, path
            """,
            [start, end, *args],
        ).fetchall()
        parse_hours = conn.execute(
            f"""
            SELECT ts FROM analytics_events
            WHERE date >= ? AND date <= ? AND is_bot = 0 AND category = 'download_generate' AND status < 400{clause}
            """,
            [start, end, *args],
        ).fetchall()
        meta = _video_meta(conn, {row["bvid"] for row in parse_rows} | {b for ids in videos.values() for b in ids})
        returning_start = conn.execute("SELECT MIN(date) FROM ops_visits WHERE first_seen_days IS NOT NULL").fetchone()[0]

    total_visits = len(sequences)
    # The flow chart keeps each column readable: steps under 1.5% of visits fold into "其他操作".
    position_counts: Counter[tuple[int, str]] = Counter()
    for steps in sequences.values():
        for index, step in enumerate(steps[:SANKEY_STEPS]):
            position_counts[(index, step)] += 1
    floor = max(2, total_visits * 0.015)

    def node(index: int, step: str) -> str:
        return f"{index + 1}·{step if position_counts[(index, step)] >= floor else '其他操作'}"

    path_counts: Counter[str] = Counter()
    links: Counter[tuple[str, str]] = Counter()
    for steps in sequences.values():
        trimmed = steps[:MAX_PATH_STEPS]
        path_counts[" → ".join(trimmed) + (" → …" if len(steps) > MAX_PATH_STEPS else "")] += 1
        flow = steps[:SANKEY_STEPS]
        chain = [node(index, step) for index, step in enumerate(flow)]
        chain.append(f"{len(flow) + 1}·{'离开' if len(steps) <= SANKEY_STEPS else '继续…'}")
        for a, b in zip(chain, chain[1:]):
            links[(a, b)] += 1
    nodes = sorted({name for pair in links for name in pair}, key=lambda name: (int(name.split("·", 1)[0]), name))

    # Where visits stop: the last meaningful step before leaving.
    exits: Counter[str] = Counter(steps[-1] for steps in sequences.values())

    # Visit list for tracing.
    def flags(key: tuple[str, str]) -> dict[str, bool]:
        steps = set(sequences.get(key, []))
        return {
            "parsed": "解析成功" in steps,
            "parse_failed": "解析失败" in steps,
            "ai": bool(steps & {"AI·内置", "AI·自主"}),
            "exported": "下载文件" in steps,
            "shared": "生成分享" in steps,
            "error_seen": bool(steps & {"看到错误", "自主模型失败", "AI 请求被拒", "上传失败", "分享失败"}),
        }

    rows = []
    for key, visit in visits.items():
        flag = flags(key)
        started = _parse_ts(visit.get("started_at"))
        last = _parse_ts(last_event[key]) if key in last_event else started
        rows.append(
            {
                "site": key[0],
                "visit_id": key[1],
                "started_at": visit.get("started_at"),
                "source": visit.get("source_domain"),
                "entry": ENTRY_LABELS.get(visit.get("entry_path") or "", "其他页面"),
                "first_seen_days": visit.get("first_seen_days"),
                "duration_seconds": int((last - started).total_seconds()) if started and last else None,
                "steps": sequences.get(key, []),
                "events": event_counts[key],
                "videos": [{"bvid": b, "title": str((meta.get(b) or {}).get("title") or "")} for b in videos.get(key, ())],
                **flag,
            }
        )
    rows.sort(key=lambda item: str(item["started_at"] or ""), reverse=True)

    # New vs returning, from browsers that carry a first-seen date.
    known = [visit for visit in visits.values() if visit.get("first_seen_days") is not None]
    returning_buckets: Counter[str] = Counter(
        "首次" if visit["first_seen_days"] == 0 else _bucket(visit["first_seen_days"], [(8, "1–7 天前来过"), (31, "8–30 天前来过")], "30 天以上")
        for visit in known
    )
    daily_returning = defaultdict(lambda: {"new": 0, "returning": 0})
    for visit in known:
        daily_returning[visit["date"]]["returning" if visit["first_seen_days"] > 0 else "new"] += 1

    # Weekday x hour of browser visits and of successful parses.
    def heat(stamps: list[datetime]) -> list[list[int]]:
        grid = [[0] * 24 for _ in range(7)]
        for stamp in stamps:
            grid[stamp.weekday()][stamp.hour] += 1
        return grid

    visit_stamps = [stamp for stamp in (_parse_ts(v.get("started_at")) for v in visits.values()) if stamp]
    parse_stamps = [stamp for stamp in (_parse_ts(row["ts"]) for row in parse_hours) if stamp]

    # What kind of videos people bring.
    by_type: Counter[str] = Counter()
    by_duration: Counter[str] = Counter()
    by_danmaku: Counter[str] = Counter()
    by_views: Counter[str] = Counter()
    unknown_meta = 0
    for row in parse_rows:
        info = meta.get(row["bvid"])
        weight = int(row["parses"])
        if not info:
            unknown_meta += weight
            continue
        # Older cache rows predate the zone table and often have an empty type.
        by_type[str(info.get("zone") or info.get("type") or "未记录分区")] += weight
        by_duration[_bucket(info.get("duration_seconds"), [(300, "5 分钟内"), (900, "5–15 分钟"), (1800, "15–30 分钟"), (3600, "30–60 分钟")], "1 小时以上")] += weight
        by_danmaku[_bucket(info.get("danmaku_count"), [(1000, "1 千以下"), (5000, "1–5 千"), (20000, "5 千–2 万")], "2 万以上")] += weight
        by_views[_bucket(info.get("view_count"), [(10000, "1 万以下"), (100000, "1–10 万"), (1000000, "10–100 万")], "100 万以上")] += weight

    ui_counts: Counter[str] = Counter()
    ui_reasons: Counter[tuple[str, str]] = Counter()
    for row in ui_rows:
        name = UI_EVENT_NAMES.get(row["category"], row["category"])
        ui_counts[name] += int(row["count"])
        reason = str(row["path"] or "").rsplit("/", 1)[-1]
        if reason in UI_REASON_LABELS:
            ui_reasons[(name, UI_REASON_LABELS[reason])] += int(row["count"])

    def items(counter: Counter, order: list[str] | None = None) -> list[dict[str, Any]]:
        keys = [k for k in (order or []) if k in counter] + [k for k, _ in counter.most_common() if k not in (order or [])]
        return [{"name": key, "value": counter[key]} for key in keys]

    return {
        "visits_total": total_visits,
        "linked_events": sum(event_counts.values()),
        "paths": [{"path": path, "visits": count, "share": round(count / total_visits, 4) if total_visits else None}
                  for path, count in path_counts.most_common(15)],
        "sankey": {"nodes": [{"name": name} for name in nodes],
                   "links": [{"source": a, "target": b, "value": v} for (a, b), v in links.items()]},
        "exits": items(exits)[:10],
        "all_visits": rows,
        "returning": {
            "tracking_start": returning_start,
            "known_visits": len(known),
            "buckets": items(returning_buckets, ["首次", "1–7 天前来过", "8–30 天前来过", "30 天以上"]),
            "daily": [{"date": key, **daily_returning[key]} for key in date_keys],
        },
        "heatmap": {"weekdays": WEEKDAYS, "visits": heat(visit_stamps), "parses": heat(parse_stamps)},
        "video_profile": {
            "videos": len(parse_rows),
            "parses": sum(int(row["parses"]) for row in parse_rows),
            "missing_meta_parses": unknown_meta,
            "by_type": items(by_type)[:12],
            "by_duration": items(by_duration, ["5 分钟内", "5–15 分钟", "15–30 分钟", "30–60 分钟", "1 小时以上"]),
            "by_danmaku": items(by_danmaku, ["1 千以下", "1–5 千", "5 千–2 万", "2 万以上"]),
            "by_views": items(by_views, ["1 万以下", "1–10 万", "10–100 万", "100 万以上"]),
        },
        "ui_outcomes": {
            "events": items(ui_counts),
            "reasons": [{"event": event, "reason": reason, "value": value} for (event, reason), value in ui_reasons.most_common(20)],
        },
    }


def visit_timeline(site: str, visit_id: str) -> dict[str, Any] | None:
    """Full trace of one visit: linked events, parse outcomes and AI tasks for its BV/analysis ids."""
    if site not in {"cn", "en"} or not ID_RE.fullmatch(visit_id or ""):
        return None
    ensure_state_db(STATE_DB_PATH)
    with connect_state_db(STATE_DB_PATH) as conn:
        visit = conn.execute("SELECT * FROM ops_visits WHERE site = ? AND visit_id = ?", (site, visit_id)).fetchone()
        if not visit:
            return None
        visit = dict(visit)
        events = [dict(row) for row in conn.execute(
            "SELECT ts, category, status, path, bvid, analysis_id, duration_ms FROM analytics_events "
            "WHERE site = ? AND visit_id = ? ORDER BY ts, id", (site, visit_id)
        )]
        started = _parse_ts(visit["started_at"])
        last = _parse_ts(events[-1]["ts"]) if events else started
        window_end = ((last or started) + timedelta(minutes=10)).isoformat(timespec="seconds")
        outcomes = [dict(row) for row in conn.execute(
            "SELECT ts, bvid, success, cache_hit, fetched_count, total_count, error_kind, duration_ms FROM parse_outcomes "
            "WHERE ip_hash = ? AND ts >= ? AND ts <= ? ORDER BY ts", (visit["ip_hash"], visit["started_at"], window_end)
        )]
        analysis_ids = sorted({e["analysis_id"] for e in events if e["analysis_id"]})
        jobs = []
        for row in conn.execute("SELECT job_id, kind, status, payload_json, created_at, started_at, finished_at, error_json FROM jobs "
                                "WHERE created_at >= ? AND created_at <= ?", (visit["started_at"], window_end)):
            try:
                payload = json.loads(row["payload_json"] or "{}")
            except ValueError:
                payload = {}
            if payload.get("analysis_id") not in analysis_ids:
                continue
            created, finished = _parse_ts(row["created_at"]), _parse_ts(row["finished_at"])
            try:
                error = (json.loads(row["error_json"] or "null") or {}).get("message")
            except (ValueError, AttributeError):
                error = None
            jobs.append({"ts": row["created_at"], "kind": AI_KIND_LABELS.get(row["kind"], row["kind"]), "status": row["status"],
                         "seconds": int((finished - created).total_seconds()) if created and finished else None, "error": error})
        meta = _video_meta(conn, {e["bvid"] for e in events if e["bvid"]} | {o["bvid"] for o in outcomes if o["bvid"]})

    timeline = []
    for event in events:
        label = step_label(event["category"], int(event["status"] or 0)) or {
            "visit_start": "页面脚本启动", "job_poll": "轮询任务", "video_cover": "加载封面", "report_view": "打开分享",
        }.get(event["category"], event["category"])
        detail = []
        if event["bvid"]:
            title = str((meta.get(event["bvid"]) or {}).get("title") or "")
            detail.append(event["bvid"] + (f"《{title}》" if title else ""))
        if event["category"].startswith("ui_"):
            reason = str(event["path"] or "").rsplit("/", 1)[-1]
            detail.append(UI_EVENT_NAMES.get(event["category"], "") + (f" · {UI_REASON_LABELS[reason]}" if reason in UI_REASON_LABELS else ""))
        elif int(event["status"] or 0) >= 400:
            detail.append(f"HTTP {event['status']}")
        stamp = _parse_ts(event["ts"])
        timeline.append({"ts": event["ts"], "offset": int((stamp - started).total_seconds()) if stamp and started else None,
                         "step": label, "detail": " · ".join(part for part in detail if part), "category": event["category"],
                         "ms": event["duration_ms"]})
    # Poll requests dominate long AI waits; fold consecutive ones.
    folded = []
    for item in timeline:
        if folded and item["category"] == "job_poll" and folded[-1]["category"] == "job_poll":
            folded[-1]["repeat"] = folded[-1].get("repeat", 1) + 1
            continue
        folded.append(item)
    return {
        "visit": {"site": site, "visit_id": visit_id, "started_at": visit["started_at"], "source": visit["source_domain"],
                  "entry": ENTRY_LABELS.get(visit["entry_path"] or "", "其他页面"), "first_seen_days": visit.get("first_seen_days"),
                  "network": str(visit["ip_hash"] or "")[:8]},
        "timeline": folded,
        "parse_outcomes": [{**o, "error": ERROR_KIND_LABELS.get(o["error_kind"] or "", o["error_kind"]),
                            "title": str((meta.get(o["bvid"]) or {}).get("title") or "")} for o in outcomes],
        "jobs": jobs,
    }
