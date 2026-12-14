"""One row per /download attempt: success, cache hit, coverage and failure kind.

The ops dashboard reads it for parse health. It is a dashboard-only table; the
analytics MCP export does not read it.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime
from typing import Any

from danmaku_backend.services.analytics import _client_ip, _ip_hash, _is_bot
from danmaku_backend.services.database import connect_state_db, ensure_state_db
from danmaku_backend.settings import LOG_FILE, STATE_DB_PATH

_LOGGER = logging.getLogger(__name__)

ERROR_KIND_LABELS = {
    "upstream_blocked": "B站接口限制（HTTP 412）",
    "video_unavailable": "视频不可见或已删除",
    "video_info_failed": "视频信息接口失败",
    "cid_failed": "分P信息获取失败",
    "danmaku_timeout": "弹幕接口超时",
    "danmaku_http": "弹幕接口 HTTP 错误",
    "danmaku_parse": "弹幕数据无法解析",
    "danmaku_failed": "弹幕获取异常",
    "bot_blocked": "爬虫请求已拦截",
}


def record_parse_outcome(
    flask_request,
    bvid: str,
    *,
    site: str,
    success: bool,
    cache_hit: bool | None = None,
    fetched_count: int | None = None,
    total_count: int | None = None,
    error_kind: str | None = None,
    upstream_code: int | None = None,
    duration_ms: float | None = None,
) -> None:
    try:
        ensure_state_db(STATE_DB_PATH)
        now = datetime.now().astimezone()
        ua = flask_request.headers.get("User-Agent", "")
        ip_value = _client_ip(flask_request.headers, flask_request.remote_addr)
        with connect_state_db(STATE_DB_PATH) as conn:
            conn.execute(
                """
                INSERT INTO parse_outcomes (
                    ts, date, site, bvid, success, cache_hit, fetched_count, total_count,
                    error_kind, upstream_code, duration_ms, is_bot, ip_hash
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    now.isoformat(timespec="seconds"),
                    now.date().isoformat(),
                    site,
                    bvid,
                    1 if success else 0,
                    None if cache_hit is None else (1 if cache_hit else 0),
                    fetched_count,
                    total_count,
                    error_kind,
                    upstream_code,
                    duration_ms,
                    1 if _is_bot(ua) else 0,
                    _ip_hash(ip_value),
                ),
            )
    except Exception:
        _LOGGER.exception("parse outcome write failed")


def parse_health(start_date: str, end_date: str, site_filter: str = "all", excluded_ip_hashes: set[str] | None = None) -> dict[str, Any]:
    """Aggregate parse outcomes for the dashboard date range (inclusive)."""
    ensure_state_db(STATE_DB_PATH)
    params: list[Any] = [start_date, end_date]
    where = "date >= ? AND date <= ? AND is_bot = 0"
    if site_filter in {"cn", "en"}:
        where += " AND site = ?"
        params.append(site_filter)
    excluded = sorted(excluded_ip_hashes or [])
    if excluded:
        where += f" AND ip_hash NOT IN ({','.join('?' for _ in excluded)})"
        params.extend(excluded)
    with connect_state_db(STATE_DB_PATH) as conn:
        first = conn.execute("SELECT MIN(date) AS first FROM parse_outcomes").fetchone()["first"]
        totals = conn.execute(
            f"""
            SELECT COUNT(*) AS attempts,
                   SUM(success) AS succeeded,
                   SUM(CASE WHEN success = 1 AND cache_hit = 1 THEN 1 ELSE 0 END) AS cache_hits,
                   AVG(CASE WHEN success = 1 AND total_count > 0
                            THEN MIN(1.0, fetched_count * 1.0 / total_count) END) AS avg_coverage,
                   AVG(CASE WHEN success = 1 THEN duration_ms END) AS avg_ms
            FROM parse_outcomes WHERE {where}
            """,
            params,
        ).fetchone()
        durations = [
            float(row["duration_ms"])
            for row in conn.execute(
                f"SELECT duration_ms FROM parse_outcomes WHERE {where} AND success = 1 AND cache_hit = 0 AND duration_ms IS NOT NULL",
                params,
            ).fetchall()
        ]
        failures = conn.execute(
            f"""
            SELECT error_kind, COUNT(*) AS count FROM parse_outcomes
            WHERE {where} AND success = 0 GROUP BY error_kind ORDER BY count DESC
            """,
            params,
        ).fetchall()
        daily = conn.execute(
            f"""
            SELECT date, COUNT(*) AS attempts, SUM(success) AS succeeded
            FROM parse_outcomes WHERE {where} GROUP BY date ORDER BY date
            """,
            params,
        ).fetchall()
        blocked = conn.execute(
            "SELECT COUNT(*) AS count FROM parse_outcomes WHERE date >= ? AND date <= ? AND error_kind = 'bot_blocked'",
            (start_date, end_date),
        ).fetchone()["count"]
    attempts = int(totals["attempts"] or 0)
    succeeded = int(totals["succeeded"] or 0)
    durations.sort()

    def percentile(share: float) -> float | None:
        if not durations:
            return None
        return round(durations[min(len(durations) - 1, int(share * (len(durations) - 1) + 0.5))], 1)

    return {
        "tracking_start": first,
        "attempts": attempts,
        "succeeded": succeeded,
        "success_rate": round(succeeded / attempts, 4) if attempts else None,
        "cache_hit_rate": round(int(totals["cache_hits"] or 0) / succeeded, 4) if succeeded else None,
        "avg_coverage": round(float(totals["avg_coverage"]), 4) if totals["avg_coverage"] is not None else None,
        "fetch_ms": {"p50": percentile(0.5), "p95": percentile(0.95)},
        "failures": [
            {"kind": row["error_kind"] or "unknown", "name": ERROR_KIND_LABELS.get(row["error_kind"] or "", row["error_kind"] or "未知"), "value": int(row["count"])}
            for row in failures
        ],
        "daily": {row["date"]: {"attempts": int(row["attempts"]), "succeeded": int(row["succeeded"] or 0)} for row in daily},
        "bot_blocked": int(blocked or 0),
        "log_failures": _log_failures(start_date, end_date, before=first),
    }


_LOG_LINE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2}) \d{2}:\d{2}:\d{2},\d+ WARNING: download_failed request_id=\w+ detail=(.*)$")
_LOG_RULES = (
    ("upstream_blocked", re.compile(r"412")),
    ("video_unavailable", re.compile(r"不可见|62002|62012|-404")),
    ("danmaku_parse", re.compile(r"not well-formed|无法解析")),
    ("danmaku_timeout", re.compile(r"超时|timed? ?out", re.I)),
    ("video_info_failed", re.compile(r"上游代码|视频接口|获取视频信息失败")),
)


def _log_failures(start_date: str, end_date: str, before: str | None = None) -> list[dict[str, Any]]:
    """Failure reasons from the app log for dates before parse_outcomes existed (bots included)."""
    counts: dict[str, int] = {}
    paths = [LOG_FILE] + [LOG_FILE.with_name(f"{LOG_FILE.name}.{index}") for index in range(1, 11)]
    for path in paths:
        try:
            with path.open("r", encoding="utf-8", errors="replace") as handle:
                for line in handle:
                    if "download_failed" not in line:
                        continue
                    match = _LOG_LINE_RE.match(line.rstrip("\n"))
                    day = match.group(1) if match else ""
                    if not match or not (start_date <= day <= end_date) or (before and day >= before):
                        continue
                    detail = match.group(2)
                    kind = next((name for name, pattern in _LOG_RULES if pattern.search(detail)), "danmaku_failed")
                    counts[kind] = counts.get(kind, 0) + 1
        except OSError:
            continue
    return [
        {"kind": kind, "name": ERROR_KIND_LABELS.get(kind, kind), "value": value}
        for kind, value in sorted(counts.items(), key=lambda item: -item[1])
    ]
