from __future__ import annotations

from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta
import gzip
import hashlib
import ipaddress
import json
import os
import pwd
import re
import threading
import tempfile
import time
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import requests
from danmaku_backend.services.ops_perf import iter_cached_log, schedule_regions

from danmaku_backend.services.bilibili import BILIBILI_HEADERS, BV_RE
from danmaku_backend.services.database import connect_state_db, ensure_state_db
from danmaku_backend.services.ops_insights import build_insights, record_visit, linked_visit
from danmaku_backend.settings import (
    ACCESS_LOG_FILE,
    EN_ACCESS_LOG_FILE,
    OPS_DASHBOARD_CACHE_FILE,
    REPORT_ARCHIVE_DIR,
    REPORT_DIR,
    STATE_DB_PATH,
)


ACCESS_LOG_RE = re.compile(
    r'^(?P<ip>\S+) \S+ \S+ \[(?P<time>[^\]]+)\] '
    r'"(?P<method>\S+) (?P<target>[^"]*?) (?P<protocol>[^"]*)" '
    r"(?P<status>\d{3}) (?P<size>\S+) "
    r'"(?P<referer>[^"]*)" "(?P<ua>[^"]*)"'
)
BOT_RE = re.compile(
    r"bot|spider|crawl|slurp|bytespider|bingpreview|curl|wget|python-requests|httpclient|headless|go-http-client",
    re.IGNORECASE,
)
AI_BOT_RE = re.compile(
    r"gptbot|chatgpt|oai-searchbot|claudebot|anthropic|perplexitybot|bytespider|ccbot|google-extended|"
    r"applebot-extended|amazonbot|meta-externalagent|diffbot|youbot|omgili",
    re.IGNORECASE,
)
SEARCH_BOT_RE = re.compile(
    r"googlebot|bingbot|baiduspider|sogou|360spider|yisouspider|duckduckbot|yandexbot|petalbot|slurp",
    re.IGNORECASE,
)
TOOL_BOT_RE = re.compile(
    r"curl|wget|python-requests|httpclient|headless|go-http-client|okhttp|postman|node-fetch",
    re.IGNORECASE,
)
AI_BOT_TOKENS = (
    "gptbot",
    "chatgpt",
    "oai-searchbot",
    "claudebot",
    "anthropic",
    "perplexitybot",
    "bytespider",
    "ccbot",
    "google-extended",
    "applebot-extended",
    "amazonbot",
    "meta-externalagent",
    "diffbot",
    "youbot",
    "omgili",
)
SEARCH_BOT_TOKENS = (
    "googlebot",
    "bingbot",
    "baiduspider",
    "sogou",
    "360spider",
    "yisouspider",
    "duckduckbot",
    "yandexbot",
    "petalbot",
    "slurp",
)
TOOL_BOT_TOKENS = (
    "curl",
    "wget",
    "python-requests",
    "httpclient",
    "headless",
    "go-http-client",
    "okhttp",
    "postman",
    "node-fetch",
)
GENERIC_BOT_TOKENS = ("bot", "spider", "crawl", "bingpreview")
ALL_BOT_TOKENS = AI_BOT_TOKENS + SEARCH_BOT_TOKENS + TOOL_BOT_TOKENS + GENERIC_BOT_TOKENS
BOT_SOURCE_RULES = (
    ("AI Bot", "OpenAI GPTBot", ("gptbot",)),
    ("AI Bot", "OpenAI ChatGPT", ("chatgpt-user", "chatgpt")),
    ("AI Bot", "OpenAI SearchBot", ("oai-searchbot",)),
    ("AI Bot", "Anthropic ClaudeBot", ("claudebot", "anthropic")),
    ("AI Bot", "PerplexityBot", ("perplexitybot",)),
    ("AI Bot", "ByteDance Bytespider", ("bytespider",)),
    ("AI Bot", "Common Crawl CCBot", ("ccbot",)),
    ("AI Bot", "Google-Extended", ("google-extended",)),
    ("AI Bot", "Applebot-Extended", ("applebot-extended",)),
    ("AI Bot", "Amazonbot", ("amazonbot",)),
    ("AI Bot", "Meta External Agent", ("meta-externalagent",)),
    ("AI Bot", "Diffbot", ("diffbot",)),
    ("AI Bot", "YouBot", ("youbot",)),
    ("AI Bot", "Omgili", ("omgili",)),
    ("搜索引擎蜘蛛", "Googlebot", ("googlebot",)),
    ("搜索引擎蜘蛛", "Bingbot", ("bingbot", "bingpreview")),
    ("搜索引擎蜘蛛", "Baiduspider", ("baiduspider",)),
    ("搜索引擎蜘蛛", "Sogou Spider", ("sogou",)),
    ("搜索引擎蜘蛛", "360Spider", ("360spider",)),
    ("搜索引擎蜘蛛", "YisouSpider", ("yisouspider",)),
    ("搜索引擎蜘蛛", "DuckDuckBot", ("duckduckbot",)),
    ("搜索引擎蜘蛛", "YandexBot", ("yandexbot",)),
    ("搜索引擎蜘蛛", "PetalBot", ("petalbot",)),
    ("搜索引擎蜘蛛", "Yahoo Slurp", ("slurp",)),
    ("工具/脚本", "curl/wget", ("curl", "wget")),
    ("工具/脚本", "Python requests", ("python-requests",)),
    ("工具/脚本", "Go HTTP Client", ("go-http-client",)),
    ("工具/脚本", "Headless Browser", ("headless",)),
    ("工具/脚本", "HTTP Client", ("httpclient", "okhttp", "postman", "node-fetch")),
    ("其他 Bot", "其他 Bot", GENERIC_BOT_TOKENS),
)
SITE_LABELS = {"cn": "中文站", "en": "英文站"}
SITE_HOSTS = {
    "danmu.liu-qi.cn": "cn",
    "dm.liu-qi.cn": "cn",
    "en.danmu.liu-qi.cn": "en",
}
INTERNAL_HOSTS = set(SITE_HOSTS)
ANALYTICS_CACHE_SECONDS = 900
# An expired dashboard up to this age is still shown immediately while a fresh one builds in the background;
# a rolling window (30 days etc.) may also show its newest earlier copy, so the first view of a day never waits.
ANALYTICS_STALE_SECONDS = 14 * 24 * 60 * 60
SHIFTED_FALLBACK_MIN_DAYS = 7
PREVIOUS_PERIOD_CACHE_SECONDS = 6 * 60 * 60
ANALYTICS_FORCE_REFRESH_MIN_SECONDS = 60
OPS_DASHBOARD_CACHE_SCHEMA = "ops-v24-fast-cached-parse"
VIDEO_META_FETCH_LIMIT = 6
MAX_ACCESS_LOG_BYTES = 80 * 1024 * 1024
OPS_VIDEO_META_CACHE_FILE = OPS_DASHBOARD_CACHE_FILE.with_name("ops_video_meta.json")
OPS_PREVIOUS_PERIOD_CACHE_FILE = OPS_DASHBOARD_CACHE_FILE.with_name("ops_previous_period_cache.json")
OPS_IP_REGION_CACHE_FILE = OPS_DASHBOARD_CACHE_FILE.with_name("ops_ip_region_cache.json")
ACCESS_LOG_MONTHS = {
    "Jan": "01",
    "Feb": "02",
    "Mar": "03",
    "Apr": "04",
    "May": "05",
    "Jun": "06",
    "Jul": "07",
    "Aug": "08",
    "Sep": "09",
    "Oct": "10",
    "Nov": "11",
    "Dec": "12",
}

FEATURE_LABELS = {
    "page_home": "首页",
    "page_result": "结果页",
    "page_faq": "FAQ",
    "page_plugin": "插件页",
    "download_generate": "弹幕解析",
    "download_csv": "CSV下载",
    "download_txt": "TXT下载",
    "download_file": "文件下载",
    "plugin_download": "插件包下载",
    "subtitle_upload": "字幕上传",
    "comment_upload": "评论上传",
    "content_analysis": "弹幕内容分析",
    "deep_analysis": "字幕深度分析",
    "comment_analysis": "评论联合分析",
    "full_analysis": "全量综合分析",
    "custom_content": "自主内容分析",
    "custom_deep": "自主深度分析",
    "custom_comment": "自主评论联合分析",
    "custom_full": "自主全量综合分析",
    "report_save": "分享报告保存",
    "report_view": "分享报告读取",
    "job_poll": "AI任务状态接口",
    "video_cover": "视频封面接口",
    "api_other": "其他 API",
    "ops_event": "运营埋点",
    "not_found": "异常访问",
    "seo_file": "SEO文件",
    "static_asset": "静态资源",
    "other": "其他",
}

CLICK_EVENT_LABELS = {
    "parse_danmaku_click": "解析弹幕按钮",
    "csv_download_click": "下载 CSV",
    "txt_download_click": "下载 TXT",
    "plugin_store_click": "Chrome 商店安装",
    "plugin_github_click": "插件 GitHub 链接",
    "plugin_download_click": "下载插件包",
    "comment_plugin_store_click": "评论助手 Chrome 商店安装",
    "comment_plugin_github_click": "评论助手 GitHub 链接",
    "comment_plugin_download_click": "评论助手插件包下载",
    "nav_plugin_click": "导航：插件",
    "nav_faq_click": "导航：FAQ",
    "nav_blog_click": "导航：博客",
    "custom_api_key_click": "自主模型配置",
    "custom_api_test_click": "自主模型配置",
    "custom_api_save_click": "自主模型配置",
    "custom_api_clear_click": "自主模型配置",
    "builtin_content_analysis_click": "内置内容分析",
    "builtin_deep_analysis_click": "内置深度分析",
    "builtin_comment_analysis_click": "内置评论联合分析",
    "builtin_full_analysis_click": "内置全量综合分析",
    "custom_content_analysis_click": "自主内容分析",
    "custom_deep_analysis_click": "自主深度分析",
    "custom_comment_analysis_click": "自主评论联合分析",
    "custom_full_analysis_click": "自主全量综合分析",
    "subtitle_upload_button_click": "字幕上传",
    "subtitle_file_selected": "字幕上传",
    "comment_upload_button_click": "评论上传",
    "comment_file_selected": "评论上传",
    "share_report_click": "分享功能",
    "share_copy_link_click": "分享功能",
    "share_card_download_click": "分享功能",
}

# What the visitor actually saw: errors on screen and BYOK analysis outcomes (the
# server never sees custom-API calls). Stored as ui_* so they are not counted as clicks.
UI_EVENT_LABELS = {
    "error_parse_shown": "解析失败提示",
    "error_analysis_shown": "AI 分析失败提示",
    "error_upload_shown": "上传失败提示",
    "error_share_shown": "分享失败提示",
    "custom_analysis_succeeded": "自主模型分析成功",
    "custom_analysis_failed": "自主模型分析失败",
}
_UI_REASON_RE = re.compile(r"[a-z0-9_]{1,40}")

AI_MODE_LABELS = {
    "content_analysis": ("内置 AI", "内置内容分析", "builtin_ai_calls"),
    "deep_analysis": ("内置 AI", "内置深度分析", "builtin_ai_calls"),
    "comment_analysis": ("内置 AI", "内置评论联合分析", "builtin_ai_calls"),
    "full_analysis": ("内置 AI", "内置全量综合分析", "builtin_ai_calls"),
    "custom_content": ("自主模型", "自主内容分析", "custom_ai_calls"),
    "custom_deep": ("自主模型", "自主深度分析", "custom_ai_calls"),
    "custom_comment": ("自主模型", "自主评论联合分析", "custom_ai_calls"),
    "custom_full": ("自主模型", "自主全量综合分析", "custom_ai_calls"),
}
OPERATING_FEATURE_CATEGORIES = {
    "download_generate",
    "download_csv",
    "download_txt",
    "subtitle_upload",
    "comment_upload",
    "content_analysis",
    "deep_analysis",
    "comment_analysis",
    "full_analysis",
    "custom_content",
    "custom_deep",
    "custom_comment",
    "custom_full",
    "report_save",
    "report_view",
}
FEATURE_TREND_PRIORITY = [
    "弹幕解析",
    "CSV下载",
    "TXT下载",
    "字幕上传",
    "评论上传",
    "内置内容分析",
    "自主内容分析",
    "内置深度分析",
    "自主深度分析",
    "内置评论联合分析",
    "自主评论联合分析",
    "内置全量综合分析",
    "自主全量综合分析",
    "分享报告保存",
    "分享报告读取",
]
CLICK_TREND_PRIORITY = [
    "解析弹幕按钮",
    "下载 CSV",
    "下载 TXT",
    "字幕上传",
    "评论上传",
    "内置内容分析",
    "自主内容分析",
    "内置深度分析",
    "自主深度分析",
    "内置评论联合分析",
    "自主评论联合分析",
    "内置全量综合分析",
    "自主全量综合分析",
    "分享功能",
    "Chrome 商店安装",
    "插件 GitHub 链接",
    "下载插件包",
    "导航：插件",
    "导航：FAQ",
    "导航：博客",
    "自主模型配置",
]
AI_ANALYSIS_PRIORITY = [
    "内置内容分析",
    "自主内容分析",
    "内置深度分析",
    "自主深度分析",
    "内置评论联合分析",
    "自主评论联合分析",
    "内置全量综合分析",
    "自主全量综合分析",
]
IP_REGION_LABEL_BLACKLIST = {"未知地区", "待归类地区", "其他地区"}
COUNTRY_LABELS = {
    "CN": "中国",
    "US": "美国",
    "JP": "日本",
    "KR": "韩国",
    "SG": "新加坡",
    "HK": "中国香港",
    "TW": "中国台湾",
}
REGION_LABELS = {
    "Beijing": "北京",
    "Shanghai": "上海",
    "Tianjin": "天津",
    "Chongqing": "重庆",
    "Guangdong": "广东",
    "Zhejiang": "浙江",
    "Jiangsu": "江苏",
    "Shandong": "山东",
    "Henan": "河南",
    "Sichuan": "四川",
    "Hubei": "湖北",
    "Hunan": "湖南",
    "Fujian": "福建",
    "Shaanxi": "陕西",
    "Shanxi": "山西",
    "Hebei": "河北",
    "Liaoning": "辽宁",
    "Jilin": "吉林",
    "Heilongjiang": "黑龙江",
    "Anhui": "安徽",
    "Jiangxi": "江西",
    "Guangxi": "广西",
    "Yunnan": "云南",
    "Guizhou": "贵州",
    "Gansu": "甘肃",
    "Inner Mongolia": "内蒙古",
    "Xinjiang": "新疆",
    "Ningxia": "宁夏",
    "Qinghai": "青海",
    "Hainan": "海南",
    "Hangzhou": "杭州",
    "Chengdu": "成都",
    "Luancheng": "石家庄栾城",
    "Guangzhou": "广州",
    "Shenzhen": "深圳",
    "Nanjing": "南京",
    "Suzhou": "苏州",
    "Wuhan": "武汉",
    "Xi'an": "西安",
    "Xian": "西安",
    "Changsha": "长沙",
    "Shaoxing": "绍兴",
    "Shijiazhuang": "石家庄",
    "Haikou": "海口",
    "Nanning": "南宁",
    "Zhangjiakou": "张家口",
    "Qingdao": "青岛",
    "Jinan": "济南",
    "Shenyang": "沈阳",
    "Virginia": "弗吉尼亚",
    "Ashburn": "阿什本",
}

PAGE_CATEGORIES = {"page_home", "page_result", "page_faq", "page_plugin"}
DOWNLOAD_CATEGORIES = {"download_csv", "download_txt", "download_file", "plugin_download"}
URL_VISIBLE_BVID_CATEGORIES = PAGE_CATEGORIES | DOWNLOAD_CATEGORIES
API_CATEGORIES = {
    "download_generate",
    "subtitle_upload",
    "comment_upload",
    "content_analysis",
    "deep_analysis",
    "comment_analysis",
    "full_analysis",
    "custom_content",
    "custom_deep",
    "custom_comment",
    "custom_full",
    "report_save",
    "report_view",
    "job_poll",
    "api_other",
}
SKIP_ANALYTICS_CATEGORIES = {"dashboard", "ops_api", "ops_event", "static_asset", "health", "logs"}

_dashboard_cache: dict[str, tuple[float, dict[str, Any]]] = {}
_dashboard_cache_lock = threading.Lock()
_analytics_db_ready = False
_analytics_db_lock = threading.Lock()


def _normalize_site_filter(value: Any) -> str:
    site = str(value or "all").strip().lower()
    return site if site in {"all", "cn", "en"} else "all"


def _site_label(site: str) -> str:
    return SITE_LABELS.get(site, "中英合并")


def _request_host(flask_request) -> str:
    return (getattr(flask_request, "host", "") or "").split(":", 1)[0].lower()


def _site_from_host(host: str) -> str:
    return SITE_HOSTS.get((host or "").split(":", 1)[0].lower(), "cn")


def _site_matches(site: str | None, site_filter: str) -> bool:
    if site_filter == "all":
        return True
    return str(site or "").strip().lower() == site_filter


def record_client_event(flask_request, event_name: str, metadata: dict[str, Any] | None = None) -> bool:
    event_name = str(event_name or "").strip()
    if event_name not in CLICK_EVENT_LABELS and event_name not in UI_EVENT_LABELS and event_name != "visit_start":
        return False

    _ensure_analytics_db()
    metadata = metadata if isinstance(metadata, dict) else {}
    if event_name == "visit_start":
        category, path = "visit_start", "/dashboard-event/visit_start"
    elif event_name in UI_EVENT_LABELS:
        reason = str(metadata.get("reason") or "").strip().lower()
        category = f"ui_{event_name}"
        path = f"/dashboard-event/{event_name}" + (f"/{reason}" if _UI_REASON_RE.fullmatch(reason) else "")
    else:
        category, path = f"click_{event_name}", f"/dashboard-event/{event_name}"
    ip_value = _client_ip(flask_request.headers, flask_request.remote_addr)
    now = datetime.now().astimezone()
    ua = flask_request.headers.get("User-Agent", "")
    host = _request_host(flask_request)
    site = _site_from_host(host)
    bvid = _normalize_bvid(str(metadata.get("bvid") or ""))
    analysis_id = str(metadata.get("analysis_id") or "").strip()
    if not re.fullmatch(r"[0-9a-f]{32}", analysis_id):
        analysis_id = None
    with connect_state_db(STATE_DB_PATH) as conn:
        conn.execute(
            """
            INSERT INTO analytics_events (
                ts, date, method, path, category, status, duration_ms, ip_hash,
                ip_segment, user_agent_family, is_bot, site, host, referer_domain, bvid, analysis_id
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                now.isoformat(timespec="seconds"),
                now.date().isoformat(),
                "EVENT",
                path,
                category,
                200,
                None,
                _ip_hash(ip_value),
                _ip_segment(ip_value),
                _user_agent_family(ua),
                1 if _is_bot(ua) else 0,
                site,
                host,
                _referer_domain(flask_request.headers.get("Referer", "")),
                bvid,
                analysis_id,
            ),
        )
        event_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        visit_id = record_visit(conn, metadata.get("visit"), site, now, _ip_hash(ip_value), _is_bot(ua))
        if visit_id:
            conn.execute("UPDATE analytics_events SET visit_id=? WHERE id=?", (visit_id, event_id))
    return True


def record_request_event(flask_request, response, duration_ms: float | None = None) -> None:
    category = classify_request(flask_request.method, flask_request.path)[0]
    if category in SKIP_ANALYTICS_CATEGORIES:
        return

    _ensure_analytics_db()
    ip_value = _client_ip(flask_request.headers, flask_request.remote_addr)
    target = flask_request.full_path if flask_request.query_string else flask_request.path
    bvid = _extract_bvid_from_request(flask_request, target)
    analysis_id = _extract_analysis_id_from_request(flask_request, target)
    now = datetime.now().astimezone()
    ua = flask_request.headers.get("User-Agent", "")
    host = _request_host(flask_request)
    site = _site_from_host(host)
    with connect_state_db(STATE_DB_PATH) as conn:
        conn.execute(
            """
            INSERT INTO analytics_events (
                ts, date, method, path, category, status, duration_ms, ip_hash,
                ip_segment, user_agent_family, is_bot, site, host, referer_domain, bvid, analysis_id
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                now.isoformat(timespec="seconds"),
                now.date().isoformat(),
                flask_request.method,
                flask_request.path or "/",
                category,
                int(response.status_code or 0),
                float(duration_ms) if duration_ms is not None else None,
                _ip_hash(ip_value),
                _ip_segment(ip_value),
                _user_agent_family(ua),
                1 if _is_bot(ua) else 0,
                site,
                host,
                _referer_domain(flask_request.headers.get("Referer", "")),
                bvid,
                analysis_id,
            ),
        )

        visit_id = linked_visit(conn, flask_request.cookies.get("danmu_ops_visit"), site, now, _ip_hash(ip_value))
        if visit_id and not _is_bot(ua):
            conn.execute("UPDATE analytics_events SET visit_id=? WHERE id=last_insert_rowid()", (visit_id,))


def build_ops_dashboard(
    days: int = 30,
    start_date: str | None = None,
    end_date: str | None = None,
    force_refresh: bool = False,
    site_filter: str = "all",
    viewer_ip: str | None = None,
) -> dict[str, Any]:
    date_keys = _date_keys_for_range(start_date, end_date, days)
    site_filter = _normalize_site_filter(site_filter)
    days = len(date_keys)
    previous_date_keys = _previous_date_keys(date_keys)
    try:
        viewer_ip = str(ipaddress.ip_address(viewer_ip)) if viewer_ip else None
    except ValueError:
        viewer_ip = None
    excluded_ips = {viewer_ip} if viewer_ip else set()
    excluded_ip_hashes = {_ip_hash(viewer_ip)} if viewer_ip else set()
    filter_key = _ip_hash(viewer_ip) if viewer_ip else "none"
    cache_key = _dashboard_cache_key(date_keys, site_filter, viewer_ip)
    now = time.time()
    if force_refresh:
        recent = _read_dashboard_disk_cache(cache_key, now, ANALYTICS_FORCE_REFRESH_MIN_SECONDS)
        if recent:
            with _dashboard_cache_lock:
                _dashboard_cache[cache_key] = (now, recent)
            return recent
    if not force_refresh:
        with _dashboard_cache_lock:
            cached = _dashboard_cache.get(cache_key)
            if cached and now - cached[0] < ANALYTICS_CACHE_SECONDS:
                return cached[1]
        disk_cached = _read_dashboard_disk_cache(cache_key, now)
        if disk_cached:
            with _dashboard_cache_lock:
                _dashboard_cache[cache_key] = (now, disk_cached)
            return disk_cached

    current_metrics = _dashboard_metrics_for_dates(date_keys, excluded_ips, excluded_ip_hashes, site_filter)
    previous_summary = _previous_period_summary(previous_date_keys, excluded_ips, excluded_ip_hashes, site_filter, filter_key)
    access = current_metrics["access"]
    events = current_metrics["events"]
    artifacts = current_metrics["artifacts"]
    jobs = current_metrics["jobs"]
    reports = current_metrics["reports"]
    token_usage = current_metrics["token_usage"]
    daily = current_metrics["daily"]
    previous_daily = previous_summary["daily"]
    previous_available = _period_has_data(previous_daily)

    kpis = _kpis(
        daily,
        jobs,
        events,
        range_uv=access["range_uv"],
        previous_daily=previous_daily if previous_available else [],
        previous_range_uv=previous_summary["range_uv"] if previous_available else None,
    )
    dashboard = {
        "meta": {
            "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "days": days,
            "range_start": date_keys[0],
            "range_end": date_keys[-1],
            "comparison": {
                "range_start": previous_date_keys[0],
                "range_end": previous_date_keys[-1],
                "days": len(previous_date_keys),
                "available": previous_available,
            },
            "sources": [
                "Nginx access log",
                "SQLite artifact_records/jobs/analytics_events",
                "SQLite llm_usage_events",
                "reports JSON",
            ],
            "filters": {
                "site": site_filter,
                "site_label": _site_label(site_filter),
            },
            "access_log": _combined_access_log_freshness(site_filter),
            "access_logs": _access_log_file_meta(site_filter),
            "recovery": {"dates": access["recovered_dates"], "site": "cn"},
            "coverage": {
                "artifact_start": artifacts["summary"].get("first_record_at"),
                "artifact_end": artifacts["summary"].get("last_record_at"),
                "analytics_event_start": events["coverage"].get("first_date"),
                "analytics_event_end": events["coverage"].get("last_date"),
                "job_start": jobs["summary"].get("first_created_at"),
                "job_end": jobs["summary"].get("last_created_at"),
                "report_start": reports["summary"].get("first_report_at"),
                "report_end": reports["summary"].get("last_report_at"),
            },
            "viewer_exclusion": {"enabled": bool(viewer_ip), "ip": viewer_ip or ""},
            "notes": [
                "PV、UV去重与日UV累计默认排除明显爬虫与命令行探测流量。",
                "站点口径支持中文站、英文站与合并；合并 UV 按同一 IP 跨站去重。",
                "Bot流量单列统计，不计入PV、UV、地区与用户归因。",
                "按当前访问看板的出口 IP 自动排除访问；换用过的旧出口 IP 无法自动识别为同一人。",
                "地区来源基于聚合网段做近似归类，不返回完整原始 IP。",
                "内置AI接口来自访问日志；AI任务记录来自任务表，两者覆盖起点和统计口径不同。",
                "解析成功总量来自 /download 200 访问日志，不受结果文件清理周期影响。",
                "热门 BV 的解析成功优先使用解析埋点记录；解析埋点、AI任务和点击埋点按记录表上线时间覆盖，分站点统计从站点字段上线后开始准确记录。",
                "旧按钮和任务事件没有站点字段，只进入合并口径，不硬归入中文站或英文站。",
            ],
        },
        "kpis": kpis,
        "daily": daily,
        "sites": _site_items(access["site_daily_pv"], access["site_daily_visitors"], site_filter),
        "feature_actions": _counter_items_with_uv(
            access["feature_totals"],
            access["feature_visitors"],
            16,
            daily_visitor_sets=access["feature_uv_daily"],
        ),
        "feature_trends": _feature_trends(date_keys, access["feature_daily"]),
        "feature_uv_trends": _visitor_trends(date_keys, access["feature_uv_daily"], FEATURE_TREND_PRIORITY, 9),
        "click_actions": events["click_actions"],
        "click_trends": events["click_trends"],
        "click_uv_trends": events["click_uv_trends"],
        "ai_mode_breakdown": _counter_items_with_uv(
            access["ai_modes"],
            access["ai_mode_visitors"],
            daily_visitor_sets=access["ai_mode_uv_daily"],
        ),
        "ai_mode_details": _counter_items_with_uv(
            access["ai_mode_details"],
            access["ai_detail_visitors"],
            daily_visitor_sets=access["ai_detail_uv_daily"],
        ),
        "ai_mode_trends": _counter_trends(date_keys, access["ai_mode_daily"], ["内置 AI", "自主模型"]),
        "ai_mode_uv_trends": _visitor_trends(date_keys, access["ai_mode_uv_daily"], ["内置 AI", "自主模型"]),
        "ai_analysis_breakdown": _counter_items_with_uv(
            access["ai_mode_details"],
            access["ai_detail_visitors"],
            daily_visitor_sets=access["ai_detail_uv_daily"],
        ),
        "ai_analysis_trends": _counter_trends(
            date_keys,
            access["ai_detail_daily"],
            AI_ANALYSIS_PRIORITY,
        ),
        "ai_analysis_uv_trends": _visitor_trends(date_keys, access["ai_detail_uv_daily"], AI_ANALYSIS_PRIORITY),
        "token_usage": token_usage,
        "download_breakdown": _counter_items(access["download_breakdown"]),
        "status_codes": _counter_items(access["status_codes"]),
        "api_endpoints": _api_endpoint_items(access["api_endpoints"], access["api_endpoint_errors"]),
        "top_pages": _counter_items_with_uv(
            access["top_pages"],
            access["page_visitors"],
            10,
            daily_visitor_sets=access["page_visitors_daily"],
        ),
        "top_referrers": _counter_items_with_uv(
            access["top_referrers"],
            access["referrer_visitors"],
            10,
            uv_as_value=True,
            count_key="visits",
            daily_visitor_sets=access["referrer_visitors_daily"],
        ),
        "top_regions": access["top_regions"],
        "top_user_agents": _counter_items_with_uv(
            access["top_user_agents"],
            access["user_agent_visitors"],
            8,
            uv_as_value=True,
            count_key="visits",
            daily_visitor_sets=access["user_agent_visitors_daily"],
        ),
        "bot_traffic": access["bot_traffic"],
        "seo_traffic": access["seo_traffic"],
        "top_bvids": _top_bvids(
            access["top_bvids"],
            events["download_bvids"] or artifacts["top_bvids"],
            reports["top_bvids"],
            video_meta=reports["video_meta"],
        ),
        "ai_bvids": _ai_bvid_items(jobs["ai_bvids"], video_meta=reports["video_meta"]),
        "jobs": jobs["summary"],
        "artifacts": artifacts["summary"],
        "reports": reports["summary"],
        "latency": events["latency"],
        "recent_errors": access["recent_errors"],
    }

    if access["recovered_dates"]:
        dashboard["meta"]["notes"].append(
            "中文站 2026-09-14 至 2026-09-19 的访问日志缺档，已从站内事件记录回填请求与页面指标；"
            "该段 UV 口径不同，Bot、带宽和访问来源不完整，边界日期仍可能偏低。"
        )
    with connect_state_db(STATE_DB_PATH) as conn:
        dashboard["insights"] = build_insights(conn, date_keys[0], date_keys[-1], site_filter, excluded_ip_hashes, CLICK_EVENT_LABELS)
    with _dashboard_cache_lock:
        _dashboard_cache[cache_key] = (time.time(), dashboard)
    _write_dashboard_disk_cache(cache_key, dashboard)
    return dashboard


def _dashboard_cache_key(date_keys: list[str], site_filter: str, viewer_ip: str | None) -> str:
    filter_key = _ip_hash(viewer_ip) if viewer_ip else "none"
    return f"{OPS_DASHBOARD_CACHE_SCHEMA}:{date_keys[0]}:{date_keys[-1]}:exclude:{filter_key}:site:{site_filter}"


def _scope_cache_key(
    days: int, start_date: str | None, end_date: str | None, site_filter: str, viewer_ip: str | None
) -> tuple[str, list[str]]:
    date_keys = _date_keys_for_range(start_date, end_date, days)
    try:
        viewer_ip = str(ipaddress.ip_address(viewer_ip)) if viewer_ip else None
    except ValueError:
        viewer_ip = None
    return _dashboard_cache_key(date_keys, _normalize_site_filter(site_filter), viewer_ip), date_keys


def cached_ops_dashboard(
    days: int = 30,
    start_date: str | None = None,
    end_date: str | None = None,
    site_filter: str = "all",
    viewer_ip: str | None = None,
) -> tuple[dict[str, Any] | None, bool]:
    """What the builder process saved for this view; never builds. Returns (dashboard, fresh).

    An expired copy comes back with fresh=False. So does, for a rolling window, the newest copy
    of the same window from an earlier day or another viewer address.
    """
    cache_key, date_keys = _scope_cache_key(days, start_date, end_date, site_filter, viewer_ip)
    now = time.time()
    entry = _dashboard_cache_file().get(cache_key)
    data = entry.get("data") if isinstance(entry, dict) else None
    if isinstance(data, dict):
        age = now - float(entry.get("cached_at") or 0)
        if age < ANALYTICS_CACHE_SECONDS:
            return data, True
        if age < ANALYTICS_STALE_SECONDS:
            return data, False
    if not start_date and not end_date and len(date_keys) >= SHIFTED_FALLBACK_MIN_DAYS:
        return _shifted_dashboard_cache(cache_key, now), False
    return None, False


def ops_dashboard_built_at(
    days: int = 30,
    start_date: str | None = None,
    end_date: str | None = None,
    site_filter: str = "all",
    viewer_ip: str | None = None,
) -> float:
    """When this exact view was last built (epoch seconds), 0.0 if never."""
    entry = _dashboard_cache_file().get(_scope_cache_key(days, start_date, end_date, site_filter, viewer_ip)[0])
    return float(entry.get("cached_at") or 0) if isinstance(entry, dict) else 0.0


def _shifted_dashboard_cache(cache_key: str, now: float) -> dict[str, Any] | None:
    """Newest saved dashboard of the same window length and site that ends on an earlier day or was
    built for another viewer address. Exclusion on and exclusion off never stand in for each other."""

    def parts(key: str) -> tuple[str, str, tuple[str, bool], int] | None:
        try:
            schema, start, end, scope = key.split(":", 3)
            _, viewer, _, site = scope.split(":", 3)
            span = (date.fromisoformat(end) - date.fromisoformat(start)).days + 1
        except ValueError:
            return None
        return schema, end, (site, viewer != "none"), span

    wanted = parts(cache_key)
    if wanted is None:
        return None
    best: tuple[tuple[str, float], dict[str, Any]] | None = None
    for key, entry in _dashboard_cache_file().items():
        found = parts(key)
        if key == cache_key or not found or not isinstance(entry, dict) or not isinstance(entry.get("data"), dict):
            continue
        cached_at = float(entry.get("cached_at") or 0)
        if now - cached_at >= ANALYTICS_STALE_SECONDS:
            continue
        if (found[0], found[2], found[3]) != (wanted[0], wanted[2], wanted[3]) or found[1] > wanted[1]:
            continue
        if best is None or (found[1], cached_at) > best[0]:
            best = ((found[1], cached_at), entry["data"])
    return best[1] if best else None


def _previous_period_summary(
    previous_date_keys: list[str],
    excluded_ips: set[str],
    excluded_ip_hashes: set[str],
    site_filter: str,
    filter_key: str,
) -> dict[str, Any]:
    """The comparison period lies wholly in the past, so reuse it for hours instead of rescanning it on every build.

    Builds run in short-lived processes, so the summary is kept on disk.
    """
    key = f"{OPS_DASHBOARD_CACHE_SCHEMA}:{previous_date_keys[0]}:{previous_date_keys[-1]}:exclude:{filter_key}:site:{site_filter}"
    now = time.time()
    try:
        saved = json.loads(OPS_PREVIOUS_PERIOD_CACHE_FILE.read_text(encoding="utf-8"))
    except Exception:
        saved = {}
    if not isinstance(saved, dict):
        saved = {}
    hit = saved.get(key)
    if isinstance(hit, dict) and isinstance(hit.get("summary"), dict) and now - float(hit.get("cached_at") or 0) < PREVIOUS_PERIOD_CACHE_SECONDS:
        return hit["summary"]
    metrics = _dashboard_metrics_for_dates(previous_date_keys, excluded_ips, excluded_ip_hashes, site_filter)
    # Only what the comparison needs is kept; the full metrics hold large visitor sets.
    summary = {"daily": metrics["daily"], "range_uv": metrics["access"]["range_uv"]}
    saved[key] = {"cached_at": now, "summary": summary}
    newest = sorted(
        (item for item in saved.items() if isinstance(item[1], dict)),
        key=lambda item: float(item[1].get("cached_at") or 0),
        reverse=True,
    )[:8]
    _write_state_json(OPS_PREVIOUS_PERIOD_CACHE_FILE, dict(newest))
    return summary


def _dashboard_metrics_for_dates(
    date_keys: list[str],
    excluded_ips: set[str],
    excluded_ip_hashes: set[str],
    site_filter: str,
) -> dict[str, Any]:
    access = _access_log_metrics(date_keys, excluded_ips, site_filter)
    events = _analytics_event_metrics(date_keys, excluded_ip_hashes, site_filter)
    excluded_analysis_ids = events["excluded_analysis_ids"]
    artifacts = _artifact_metrics(date_keys, excluded_analysis_ids, site_filter)
    jobs = _job_metrics(date_keys, excluded_analysis_ids, site_filter)
    reports = _report_metrics(date_keys, excluded_analysis_ids, site_filter)
    token_usage = _llm_usage_metrics(date_keys, site_filter)
    daily = _merge_daily(
        date_keys,
        access["daily"],
        events["daily"],
        artifacts["daily"],
        jobs["daily"],
        reports["daily"],
        token_usage["daily"],
        {},
    )
    return {
        "access": access,
        "events": events,
        "artifacts": artifacts,
        "jobs": jobs,
        "reports": reports,
        "token_usage": token_usage,
        "daily": daily,
    }


def classify_request(method: str, path: str) -> tuple[str, str]:
    method = (method or "GET").upper()
    path = _normalize_path(path)
    if path in {"/dashboard", "/dashboard/"} or path.startswith("/dashboard/"):
        return "dashboard", "后台看板"
    if path == "/api/v2/dashboard-data" or path.startswith("/api/v2/dashboard-journeys"):
        return "ops_api", "看板接口"
    if path == "/api/v2/dashboard-events":
        return "ops_event", FEATURE_LABELS["ops_event"]
    if path == "/health":
        return "health", "健康检查"
    if path == "/logs":
        return "logs", "实时日志"
    if path in {"/robots.txt", "/sitemap.xml", "/sitemap-google.xml", "/sogousiteverification.txt"} or re.fullmatch(r"/[0-9a-f]{32}\.txt", path):
        return "seo_file", "SEO文件"
    if path == "/":
        return "page_home", FEATURE_LABELS["page_home"]
    if path == "/result":
        return "page_result", FEATURE_LABELS["page_result"]
    if path == "/faq":
        return "page_faq", FEATURE_LABELS["page_faq"]
    if path in {"/plugin", "/plugin/subtitle", "/plugin/comments"}:
        return "page_plugin", FEATURE_LABELS["page_plugin"]
    if method == "POST" and path == "/download":
        return "download_generate", FEATURE_LABELS["download_generate"]
    if path.startswith("/downloads/"):
        lowered = path.lower()
        if "/csv/" in lowered or lowered.endswith(".csv"):
            return "download_csv", FEATURE_LABELS["download_csv"]
        if "/txt/" in lowered or lowered.endswith(".txt"):
            return "download_txt", FEATURE_LABELS["download_txt"]
        return "download_file", "文件下载"
    if path == "/static/plugin/bili-lite-subtitle-store-upload-1.0.2.zip":
        return "plugin_download", FEATURE_LABELS["plugin_download"]
    if path.startswith("/static/") or path.startswith("/assets/"):
        return "static_asset", FEATURE_LABELS["static_asset"]
    if path == "/favicon.ico":
        return "static_asset", FEATURE_LABELS["static_asset"]
    if method == "POST" and path == "/upload_subtitle":
        return "subtitle_upload", FEATURE_LABELS["subtitle_upload"]
    if method == "POST" and path == "/upload_comments":
        return "comment_upload", FEATURE_LABELS["comment_upload"]
    if method == "POST" and path == "/analyze_content":
        return "content_analysis", FEATURE_LABELS["content_analysis"]
    if method == "POST" and path == "/deep_analysis":
        return "deep_analysis", FEATURE_LABELS["deep_analysis"]
    if method == "POST" and path == "/comment_analysis":
        return "comment_analysis", FEATURE_LABELS["comment_analysis"]
    if method == "POST" and path == "/full_analysis":
        return "full_analysis", FEATURE_LABELS["full_analysis"]
    if method == "POST" and path == "/api/v2/custom-analysis/content":
        return "custom_content", FEATURE_LABELS["custom_content"]
    if method == "POST" and path == "/api/v2/custom-analysis/deep":
        return "custom_deep", FEATURE_LABELS["custom_deep"]
    if method == "POST" and path == "/api/v2/custom-analysis/comment":
        return "custom_comment", FEATURE_LABELS["custom_comment"]
    if method == "POST" and path == "/api/v2/custom-analysis/full":
        return "custom_full", FEATURE_LABELS["custom_full"]
    if path == "/api/v2/reports" and method == "POST":
        return "report_save", FEATURE_LABELS["report_save"]
    if path.startswith("/api/v2/reports/"):
        return "report_view", FEATURE_LABELS["report_view"]
    if path.startswith("/api/v2/jobs/"):
        return "job_poll", FEATURE_LABELS["job_poll"]
    if path.startswith("/api/v2/video-cover/"):
        return "video_cover", FEATURE_LABELS["video_cover"]
    if path.startswith("/api/"):
        return "api_other", FEATURE_LABELS["api_other"]
    if path.endswith(".php") or "/wp-" in path or path in {"/.git/config", "/.htpasswd"}:
        return "not_found", FEATURE_LABELS["not_found"]
    return "other", FEATURE_LABELS["other"]


def _ensure_analytics_db() -> None:
    global _analytics_db_ready
    if _analytics_db_ready:
        return
    with _analytics_db_lock:
        if not _analytics_db_ready:
            ensure_state_db(STATE_DB_PATH)
            _analytics_db_ready = True


# The Chinese access log rotated on 2026-09-20 is missing from production.
# Only the six fully absent dates are recovered. The boundary dates remain
# partial until the original archive is found. Restoring that archive disables
# this fallback automatically.
_INCIDENT_RECOVERY_DATES = frozenset({
    "2026-09-14", "2026-09-15", "2026-09-16",
    "2026-09-17", "2026-09-18", "2026-09-19",
})


def _incident_recovery_dates(date_keys: list[str], site_filter: str) -> set[str]:
    if _normalize_site_filter(site_filter) == "en":
        return set()
    archive = ACCESS_LOG_FILE.with_name(ACCESS_LOG_FILE.name + "-20260920")
    if archive.exists() or archive.with_name(archive.name + ".gz").exists():
        return set()
    return set(date_keys) & _INCIDENT_RECOVERY_DATES


def _iter_recovery_events(date_keys: set[str]):
    if not date_keys:
        return
    _ensure_analytics_db()
    placeholders = ",".join("?" for _ in date_keys)
    with connect_state_db(STATE_DB_PATH) as conn:
        rows = conn.execute(
            f"""SELECT ts, date, method, path, category, status, ip_hash,
                      ip_segment, user_agent_family, referer_domain, bvid
               FROM analytics_events
               WHERE site = 'cn' AND is_bot = 0 AND date IN ({placeholders})
                 AND method IN ('GET', 'HEAD', 'POST', 'PUT', 'PATCH', 'DELETE')
                 AND category NOT GLOB 'click_*'""",
            tuple(sorted(date_keys)),
        ).fetchall()
    for event in rows:
        yield {
            "date": str(event["date"]),
            "ts": str(event["ts"] or event["date"]),
            "method": str(event["method"] or "GET").upper(),
            "path": str(event["path"] or "/"),
            "status": int(event["status"] or 0),
            "bytes": 0,
            "ip": "",
            "ip_hash": str(event["ip_hash"] or ""),
            "ip_segment": str(event["ip_segment"] or ""),
            "ua": "",
            "user_agent_family": str(event["user_agent_family"] or ""),
            "referer": "",
            "referer_domain": str(event["referer_domain"] or ""),
            "is_bot": False,
            "bvid": str(event["bvid"] or ""),
            "event_recovery": True,
        }


def _access_log_metrics(
    date_keys: list[str],
    excluded_ips: set[str] | None = None,
    site_filter: str = "all",
) -> dict[str, Any]:
    site_filter = _normalize_site_filter(site_filter)
    excluded_ips = excluded_ips or set()
    excluded_ip_hashes = {_ip_hash(value) for value in excluded_ips}
    recovered_dates = _incident_recovery_dates(date_keys, site_filter)
    daily = {key: _empty_daily(key) for key in date_keys}
    date_set = set(date_keys)
    visitors: dict[str, set[str]] = defaultdict(set)
    range_visitors: set[str] = set()
    feature_daily: dict[str, Counter[str]] = defaultdict(Counter)
    feature_totals: Counter[str] = Counter()
    feature_uv_daily: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    feature_visitors: dict[str, set[str]] = defaultdict(set)
    top_pages: Counter[str] = Counter()
    page_visitors: dict[str, set[str]] = defaultdict(set)
    page_visitors_daily: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    top_referrers: Counter[str] = Counter()
    referrer_visitors: dict[str, set[str]] = defaultdict(set)
    referrer_visitors_daily: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    region_visitors: dict[str, set[str]] = defaultdict(set)
    region_visitors_daily: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    top_user_agents: Counter[str] = Counter()
    user_agent_visitors: dict[str, set[str]] = defaultdict(set)
    user_agent_visitors_daily: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    top_bvids: Counter[str] = Counter()
    download_breakdown: Counter[str] = Counter()
    status_codes: Counter[str] = Counter()
    api_endpoints: Counter[str] = Counter()
    api_endpoint_errors: Counter[str] = Counter()
    ai_modes: Counter[str] = Counter()
    ai_mode_visitors: dict[str, set[str]] = defaultdict(set)
    ai_mode_details: Counter[str] = Counter()
    ai_mode_daily: dict[str, Counter[str]] = defaultdict(Counter)
    ai_mode_uv_daily: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    ai_detail_daily: dict[str, Counter[str]] = defaultdict(Counter)
    ai_detail_uv_daily: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    ai_detail_visitors: dict[str, set[str]] = defaultdict(set)
    bot_families: Counter[str] = Counter()
    bot_sources: Counter[str] = Counter()
    bot_paths: Counter[str] = Counter()
    bot_daily: dict[str, Counter[str]] = defaultdict(Counter)
    bot_source_daily: dict[str, Counter[str]] = defaultdict(Counter)
    site_daily_pv: dict[str, Counter[str]] = defaultdict(Counter)
    site_daily_visitors: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    seo_targets: Counter[str] = Counter()
    seo_target_daily: dict[str, Counter[str]] = defaultdict(Counter)
    recent_errors: list[dict[str, str]] = []

    sources = _access_log_sources(site_filter)
    if recovered_dates:
        sources.append({"site": "cn", "event_recovery": True})
    for source in sources:
        rows = (_iter_recovery_events(recovered_dates) if source.get("event_recovery")
                else _iter_access_log(source["path"], date_set))
        for row in rows:
            row["site"] = source["site"]
            date_key = row["date"]
            if date_key not in date_set:
                continue
            if source["site"] == "cn" and date_key in recovered_dates and not row.get("event_recovery"):
                continue
            if row.get("event_recovery"):
                if row["ip_hash"] in excluded_ip_hashes:
                    continue
            elif row["ip"] in excluded_ips:
                continue
            category, label = classify_request(row["method"], row["path"])
            day = daily[date_key]
            is_bot = row["is_bot"]
            status = row["status"]
            day["all_hits"] += 1
            day["bytes"] += row["bytes"]
            status_codes[str(status)] += 1
            if is_bot:
                bot_family = row["bot_family"]
                bot_source = row["bot_source"]
                day["bot_hits"] += 1
                bot_families[bot_family] += 1
                bot_sources[bot_source] += 1
                bot_daily[date_key][bot_family] += 1
                bot_source_daily[date_key][bot_source] += 1
                bot_paths[f"{bot_source} · {label}"] += 1
            if status >= 400:
                day["errors"] += 1
                recent_errors.append(
                    {
                        "ts": str(row.get("ts") or date_key),
                        "message": _safe_message(f"{status} {row['method']} {row['path']} · {label}"),
                    }
                )
                if len(recent_errors) > 2000:
                    # Only the twelve latest are shown; scanners produce tens of thousands.
                    recent_errors = sorted(recent_errors, key=lambda item: item["ts"], reverse=True)[:12]
            if category == "seo_file":
                seo_label = _seo_resource_label(row["path"])
                seo_targets[seo_label] += 1
                seo_target_daily[date_key][seo_label] += 1
            if category in API_CATEGORIES:
                day["api_calls"] += 1
                api_endpoints[label] += 1
                if status >= 400:
                    api_endpoint_errors[label] += 1
            if category in DOWNLOAD_CATEGORIES:
                day["downloads"] += 1
                download_breakdown[label] += 1
                if category == "plugin_download":
                    day["plugin_downloads"] += 1
            is_operator_or_asset = category in SKIP_ANALYTICS_CATEGORIES or category == "seo_file"
            if not is_bot and not is_operator_or_asset:
                visitor_key = row.get("ip_hash") or _ip_hash(row["ip"])
                if category == "download_generate" and status == 200:
                    day["parse_success"] += 1
                if category in OPERATING_FEATURE_CATEGORIES and status < 500:
                    if category in AI_MODE_LABELS:
                        _, detail, _ = AI_MODE_LABELS[category]
                        feature_label = detail
                    else:
                        feature_label = label
                    feature_daily[date_key][feature_label] += 1
                    feature_totals[feature_label] += 1
                    feature_uv_daily[date_key][feature_label].add(visitor_key)
                    feature_visitors[feature_label].add(visitor_key)
                if category in AI_MODE_LABELS and status < 500:
                    mode, detail, field = AI_MODE_LABELS[category]
                    day["ai_calls"] += 1
                    day[field] += 1
                    ai_modes[mode] += 1
                    ai_mode_visitors[mode].add(visitor_key)
                    ai_mode_details[detail] += 1
                    ai_mode_daily[date_key][mode] += 1
                    ai_mode_uv_daily[date_key][mode].add(visitor_key)
                    ai_detail_daily[date_key][detail] += 1
                    ai_detail_uv_daily[date_key][detail].add(visitor_key)
                    ai_detail_visitors[detail].add(visitor_key)
                if category in PAGE_CATEGORIES and row["method"] == "GET" and status < 500:
                    day["pv"] += 1
                    visitors[date_key].add(visitor_key)
                    range_visitors.add(visitor_key)
                    site_daily_pv[row["site"]][date_key] += 1
                    site_daily_visitors[row["site"]][date_key].add(visitor_key)
                    region_segment = row.get("ip_segment") or _ip_segment(row["ip"])
                    region_visitors[region_segment].add(visitor_key)
                    region_visitors_daily[date_key][region_segment].add(visitor_key)
                    top_pages[label] += 1
                    page_visitors[label].add(visitor_key)
                    page_visitors_daily[date_key][label].add(visitor_key)
                    user_agent = row.get("user_agent_family") or _user_agent_family(row["ua"])
                    top_user_agents[user_agent] += 1
                    user_agent_visitors[user_agent].add(visitor_key)
                    user_agent_visitors_daily[date_key][user_agent].add(visitor_key)
                    referer_domain = row.get("referer_domain") or _referer_domain(row["referer"])
                    if referer_domain:
                        top_referrers[referer_domain] += 1
                        referrer_visitors[referer_domain].add(visitor_key)
                        referrer_visitors_daily[date_key][referer_domain].add(visitor_key)
                if row["bvid"] and category in URL_VISIBLE_BVID_CATEGORIES and status < 500:
                    top_bvids[row["bvid"]] += 1

    for key, unique_ips in visitors.items():
        daily[key]["uv"] = len(unique_ips)
    return {
        "daily": daily,
        "range_uv": len(range_visitors),
        "recovered_dates": sorted(recovered_dates),
        "feature_daily": feature_daily,
        "feature_totals": feature_totals,
        "feature_uv_daily": feature_uv_daily,
        "feature_visitors": feature_visitors,
        "top_pages": top_pages,
        "page_visitors": page_visitors,
        "page_visitors_daily": page_visitors_daily,
        "top_referrers": top_referrers,
        "referrer_visitors": referrer_visitors,
        "referrer_visitors_daily": referrer_visitors_daily,
        "top_ip_segments": Counter({segment: len(values) for segment, values in region_visitors.items()}),
        "top_user_agents": top_user_agents,
        "user_agent_visitors": user_agent_visitors,
        "user_agent_visitors_daily": user_agent_visitors_daily,
        "top_bvids": top_bvids,
        "download_breakdown": download_breakdown,
        "status_codes": status_codes,
        "api_endpoints": api_endpoints,
        "api_endpoint_errors": api_endpoint_errors,
        "ai_modes": ai_modes,
        "ai_mode_visitors": ai_mode_visitors,
        "ai_mode_details": ai_mode_details,
        "ai_mode_daily": ai_mode_daily,
        "ai_mode_uv_daily": ai_mode_uv_daily,
        "ai_detail_daily": ai_detail_daily,
        "ai_detail_uv_daily": ai_detail_uv_daily,
        "ai_detail_visitors": ai_detail_visitors,
        "top_regions": _region_items_from_segment_visitors(region_visitors, region_visitors_daily, 16),
        "bot_traffic": {
            "families": _counter_items(bot_families, 8),
            "summary": _counter_items(bot_sources, 12),
            "trends": _counter_trends(
                date_keys,
                bot_source_daily,
                ["Googlebot", "Bingbot", "Baiduspider", "Sogou Spider", "OpenAI GPTBot", "Anthropic ClaudeBot", "ByteDance Bytespider"],
            ),
            "family_trends": _counter_trends(date_keys, bot_daily, ["AI Bot", "搜索引擎蜘蛛", "工具/脚本", "其他 Bot"]),
            "paths": _counter_items(bot_paths, 10),
        },
        "seo_traffic": {
            "total": sum(seo_targets.values()),
            "targets": _counter_items(seo_targets, 10),
            "trends": _counter_trends(
                date_keys,
                seo_target_daily,
                ["robots.txt", "sitemap.xml", "sitemap-google.xml", "Sogou验证", "IndexNow Key"],
                6,
            ),
        },
        "site_daily_pv": site_daily_pv,
        "site_daily_visitors": site_daily_visitors,
        "recent_errors": sorted(recent_errors, key=lambda item: item["ts"], reverse=True)[:12],
    }


def _analytics_event_metrics(
    date_keys: list[str],
    excluded_ip_hashes: set[str] | None = None,
    site_filter: str = "all",
) -> dict[str, Any]:
    _ensure_analytics_db()
    site_filter = _normalize_site_filter(site_filter)
    excluded_ip_hashes = excluded_ip_hashes or set()
    date_set = set(date_keys)
    daily = {key: {"button_clicks": 0} for key in date_keys}
    durations: list[float] = []
    durations_by_category: dict[str, list[float]] = defaultdict(list)
    clicks: Counter[str] = Counter()
    click_visitors: dict[str, set[str]] = defaultdict(set)
    click_daily: dict[str, Counter[str]] = defaultdict(Counter)
    click_uv_daily: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    download_bvids: Counter[str] = Counter()
    event_count = 0
    excluded_analysis_ids: set[str] = set()
    with connect_state_db(STATE_DB_PATH) as conn:
        site_clause = "" if site_filter == "all" else " AND site = ?"
        site_params = () if site_filter == "all" else (site_filter,)
        # Separate extrema let SQLite stop at the first eligible endpoint of its
        # date or (site, date) index, even when the requested window is small.
        eligible = f"FROM analytics_events WHERE is_bot = 0{site_clause}"
        coverage = conn.execute(
            f"SELECT (SELECT MIN(date) {eligible}) AS first_date,"
            f" (SELECT MAX(date) {eligible}) AS last_date",
            site_params + site_params,
        ).fetchone()
        rows = conn.execute(
            f"""
            SELECT date, category, status, duration_ms, ip_hash, bvid, analysis_id, site
            FROM analytics_events
            WHERE date >= ? AND date <= ?
              AND is_bot = 0{site_clause}
            """,
            (date_keys[0], date_keys[-1], *site_params),
        )
        for row in rows:
            if row["date"] not in date_set:
                continue
            if row["ip_hash"] in excluded_ip_hashes:
                analysis_id = str(row["analysis_id"] or "").strip()
                if re.fullmatch(r"[0-9a-f]{32}", analysis_id):
                    excluded_analysis_ids.add(analysis_id)
                continue
            category = str(row["category"] or "")
            status = int(row["status"] or 0)
            if category.startswith("click_"):
                label = _click_event_label(category)
                clicks[label] += 1
                click_daily[row["date"]][label] += 1
                ip_hash = str(row["ip_hash"] or "")
                if ip_hash:
                    click_visitors[label].add(ip_hash)
                    click_uv_daily[row["date"]][label].add(ip_hash)
                daily[row["date"]]["button_clicks"] += 1
                continue
            if category == "download_generate" and status == 200:
                bvid = _normalize_bvid(str(row["bvid"] or ""))
                if bvid:
                    download_bvids[bvid] += 1
            value = float(row["duration_ms"] or 0)
            if value > 0:
                event_count += 1
                durations.append(value)
                label = FEATURE_LABELS.get(category, category)
                durations_by_category[label].append(value)
    by_category = [
        {
            "name": name,
            "count": len(values),
            "p50_ms": _percentile(values, 50),
            "p95_ms": _percentile(values, 95),
        }
        for name, values in sorted(durations_by_category.items(), key=lambda item: len(item[1]), reverse=True)
    ][:10]
    return {
        "daily": daily,
        "click_actions": _counter_items_with_uv(
            clicks,
            click_visitors,
            16,
            daily_visitor_sets=click_uv_daily,
        ),
        "click_trends": _counter_trends(
            date_keys,
            click_daily,
            CLICK_TREND_PRIORITY,
        ),
        "click_uv_trends": _visitor_trends(date_keys, click_uv_daily, CLICK_TREND_PRIORITY),
        "download_bvids": download_bvids,
        "latency": {
            "events": event_count,
            "p50_ms": _percentile(durations, 50),
            "p95_ms": _percentile(durations, 95),
            "by_category": by_category,
        },
        "coverage": {
            "first_date": coverage["first_date"] if coverage else None,
            "last_date": coverage["last_date"] if coverage else None,
        },
        "excluded_analysis_ids": excluded_analysis_ids,
    }


def _artifact_metrics(
    date_keys: list[str],
    excluded_analysis_ids: set[str] | None = None,
    site_filter: str = "all",
) -> dict[str, Any]:
    _ensure_analytics_db()
    site_filter = _normalize_site_filter(site_filter)
    excluded_analysis_ids = excluded_analysis_ids or set()
    date_set = set(date_keys)
    daily = {key: {"artifact_success": 0, "danmaku_lines": 0, "unique_bvids": 0, "subtitle_attached": 0} for key in date_keys}
    bvids_by_date: dict[str, set[str]] = defaultdict(set)
    top_bvids: Counter[str] = Counter()
    total_records = 0
    total_danmaku = 0
    subtitle_records = 0
    with connect_state_db(STATE_DB_PATH) as conn:
        rows = conn.execute(
            """
            SELECT analysis_id, bvid, site, count, created_at, subtitle_filename
            FROM artifact_records
            """
        ).fetchall()
    record_times = [
        str(row["created_at"] or "")
        for row in rows
        if _site_matches(row["site"], site_filter)
        and str(row["analysis_id"] or "") not in excluded_analysis_ids
        and str(row["created_at"] or "")
    ]
    for row in rows:
        if not _site_matches(row["site"], site_filter):
            continue
        if str(row["analysis_id"] or "") in excluded_analysis_ids:
            continue
        date_key = _date_from_iso(row["created_at"])
        if date_key not in date_set:
            continue
        total_records += 1
        count = int(row["count"] or 0)
        total_danmaku += count
        bvid = str(row["bvid"] or "")
        if bvid:
            top_bvids[bvid] += 1
        if row["subtitle_filename"]:
            subtitle_records += 1
        daily[date_key]["artifact_success"] += 1
        daily[date_key]["danmaku_lines"] += count
        if row["subtitle_filename"]:
            daily[date_key]["subtitle_attached"] += 1
        if bvid:
            bvids_by_date[date_key].add(bvid)
    for key, values in bvids_by_date.items():
        daily[key]["unique_bvids"] = len(values)
    return {
        "daily": daily,
        "top_bvids": top_bvids,
        "summary": {
            "total_records": total_records,
            "unique_bvids": len(top_bvids),
            "total_danmaku_lines": total_danmaku,
            "subtitle_records": subtitle_records,
            "first_record_at": min(record_times) if record_times else None,
            "last_record_at": max(record_times) if record_times else None,
        },
    }


def _job_metrics(
    date_keys: list[str],
    excluded_analysis_ids: set[str] | None = None,
    site_filter: str = "all",
) -> dict[str, Any]:
    _ensure_analytics_db()
    site_filter = _normalize_site_filter(site_filter)
    excluded_analysis_ids = excluded_analysis_ids or set()
    date_set = set(date_keys)
    daily = {key: {"analysis_jobs": 0, "job_succeeded": 0, "job_failed": 0} for key in date_keys}
    by_kind_status: Counter[str] = Counter()
    by_model_status: Counter[tuple[str, str, str]] = Counter()
    ai_bvids: dict[str, dict[str, Any]] = {}
    active = {"queued": 0, "running": 0}
    durations: list[float] = []
    trends: dict[str, Counter[str]] = defaultdict(Counter)
    with connect_state_db(STATE_DB_PATH) as conn:
        rows = conn.execute(
            """
            SELECT job_id, kind, status, payload_json, created_at, started_at, finished_at
            FROM jobs
            """
        ).fetchall()
        event_rows = conn.execute(
            """
            SELECT e.job_id, e.type, e.message
            FROM job_events e
            JOIN jobs j ON j.job_id = e.job_id
            WHERE j.created_at >= ? AND j.created_at <= ?
            ORDER BY e.id ASC
            """,
            (f"{date_keys[0]}T00:00:00", f"{date_keys[-1]}T23:59:59"),
        ).fetchall()
    events_by_job: dict[str, list[dict[str, str]]] = defaultdict(list)
    for event in event_rows:
        events_by_job[str(event["job_id"])].append(
            {"type": str(event["type"] or ""), "message": str(event["message"] or "")}
        )
    job_times = [
        str(row["created_at"] or "")
        for row in rows
        if _site_matches(_json_object(row["payload_json"]).get("site"), site_filter)
        and str(_json_object(row["payload_json"]).get("analysis_id") or "") not in excluded_analysis_ids
        and str(row["created_at"] or "")
    ]
    for row in rows:
        payload = _json_object(row["payload_json"])
        if not _site_matches(payload.get("site"), site_filter):
            continue
        if str(payload.get("analysis_id") or "") in excluded_analysis_ids:
            continue
        kind = str(row["kind"] or "unknown")
        status = str(row["status"] or "unknown")
        date_key = _date_from_iso(row["created_at"])
        label = f"{_job_kind_label(kind)} / {_job_status_label(status)}"
        if date_key in date_set:
            if status in active:
                active[status] += 1
            by_kind_status[f"{kind}:{status}"] += 1
            model_label, model_outcome = _job_model_outcome(status, events_by_job.get(str(row["job_id"])) or [])
            by_model_status[(_job_kind_label(kind), model_label, model_outcome)] += 1
            bvid = _normalize_bvid(str(payload.get("bvid") or ""))
            if bvid:
                ai_item = ai_bvids.setdefault(
                    bvid,
                    {
                        "value": 0,
                        "content": 0,
                        "deep": 0,
                        "comment": 0,
                        "full": 0,
                        "succeeded": 0,
                        "failed": 0,
                        "latest_at": "",
                    },
                )
                ai_item["value"] += 1
                if kind == "content_analysis":
                    ai_item["content"] += 1
                elif kind == "deep_analysis":
                    ai_item["deep"] += 1
                elif kind == "comment_analysis":
                    ai_item["comment"] += 1
                elif kind == "full_analysis":
                    ai_item["full"] += 1
                if status == "succeeded":
                    ai_item["succeeded"] += 1
                elif status == "failed":
                    ai_item["failed"] += 1
                ai_item["latest_at"] = max(str(ai_item.get("latest_at") or ""), str(row["created_at"] or ""))
            daily[date_key]["analysis_jobs"] += 1
            trends[date_key][label] += 1
            if status == "succeeded":
                daily[date_key]["job_succeeded"] += 1
            if status == "failed":
                daily[date_key]["job_failed"] += 1
            started = _parse_iso(row["started_at"])
            finished = _parse_iso(row["finished_at"])
            if started and finished and finished >= started:
                durations.append((finished - started).total_seconds())
    trend_names = sorted({name for counts in trends.values() for name in counts})
    return {
        "daily": daily,
        "ai_bvids": ai_bvids,
        "summary": {
            "active": active,
            "by_kind_status": [
                {
                    "kind": _job_kind_label(key.split(":", 1)[0]),
                    "status": _job_status_label(key.split(":", 1)[1]),
                    "count": value,
                }
                for key, value in sorted(by_kind_status.items())
            ],
            "model_status": [
                {
                    "kind": kind,
                    "model": model,
                    "status": status,
                    "count": count,
                }
                for (kind, model, status), count in sorted(
                    by_model_status.items(),
                    key=lambda item: (item[0][0], item[0][2], item[0][1]),
                )
            ],
            "duration_seconds": {
                "p50": _percentile(durations, 50),
                "p95": _percentile(durations, 95),
            },
            "first_created_at": min(job_times) if job_times else None,
            "last_created_at": max(job_times) if job_times else None,
            "trends": [
                {"name": name, "data": [trends[key].get(name, 0) for key in date_keys]}
                for name in trend_names
            ],
        },
    }


def _llm_usage_metrics(date_keys: list[str], site_filter: str = "all") -> dict[str, Any]:
    _ensure_analytics_db()
    site_filter = _normalize_site_filter(site_filter)
    date_set = set(date_keys)
    daily = {
        key: {
            "token_total": 0,
            "token_prompt": 0,
            "token_completion": 0,
            "token_calls": 0,
            "token_estimated": 0,
        }
        for key in date_keys
    }
    by_kind: dict[str, dict[str, int]] = defaultdict(
        lambda: {
            "value": 0,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "calls": 0,
            "estimated_tokens": 0,
            "estimated_calls": 0,
        }
    )
    by_model: dict[str, dict[str, int]] = defaultdict(
        lambda: {
            "value": 0,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "calls": 0,
            "estimated_tokens": 0,
            "estimated_calls": 0,
        }
    )
    by_model_daily: dict[tuple[str, str], dict[str, Any]] = {}
    total_tokens = 0
    prompt_tokens = 0
    completion_tokens = 0
    calls = 0
    estimated_tokens = 0
    estimated_calls = 0
    first_at = ""
    last_at = ""
    try:
        with connect_state_db(STATE_DB_PATH) as conn:
            rows = conn.execute(
                """
                SELECT ts, date, kind, site, provider, model, prompt_tokens, completion_tokens, total_tokens, estimated
                FROM llm_usage_events
                WHERE date >= ? AND date <= ?
                """,
                (date_keys[0], date_keys[-1]),
            ).fetchall()
    except Exception:
        rows = []
    for row in rows:
        if not _site_matches(row["site"], site_filter):
            continue
        date_key = str(row["date"] or "")
        if date_key not in date_set:
            continue
        prompt = int(row["prompt_tokens"] or 0)
        completion = int(row["completion_tokens"] or 0)
        total = int(row["total_tokens"] or 0) or (prompt + completion)
        is_estimated = bool(int(row["estimated"] or 0))
        daily[date_key]["token_total"] += total
        daily[date_key]["token_prompt"] += prompt
        daily[date_key]["token_completion"] += completion
        daily[date_key]["token_calls"] += 1
        if is_estimated:
            daily[date_key]["token_estimated"] += total

        kind_label = _job_kind_label(str(row["kind"] or "unknown"))
        item = by_kind[kind_label]
        item["value"] += total
        item["prompt_tokens"] += prompt
        item["completion_tokens"] += completion
        item["calls"] += 1
        if is_estimated:
            item["estimated_tokens"] += total
            item["estimated_calls"] += 1

        model_label = str(row["model"] or row["provider"] or "未知模型").strip() or "未知模型"
        model_item = by_model[model_label]
        model_item["value"] += total
        model_item["prompt_tokens"] += prompt
        model_item["completion_tokens"] += completion
        model_item["calls"] += 1
        if is_estimated:
            model_item["estimated_tokens"] += total
            model_item["estimated_calls"] += 1

        model_daily_key = (date_key, model_label)
        model_daily_item = by_model_daily.setdefault(
            model_daily_key,
            {
                "date": date_key,
                "model": model_label,
                "token_total": 0,
                "token_prompt": 0,
                "token_completion": 0,
                "token_calls": 0,
                "token_estimated": 0,
            },
        )
        model_daily_item["token_total"] += total
        model_daily_item["token_prompt"] += prompt
        model_daily_item["token_completion"] += completion
        model_daily_item["token_calls"] += 1
        if is_estimated:
            model_daily_item["token_estimated"] += total

        total_tokens += total
        prompt_tokens += prompt
        completion_tokens += completion
        calls += 1
        if is_estimated:
            estimated_tokens += total
            estimated_calls += 1
        ts = str(row["ts"] or "")
        if ts:
            first_at = min(first_at, ts) if first_at else ts
            last_at = max(last_at, ts) if last_at else ts

    by_kind_rows = [
        {"name": name, **values}
        for name, values in by_kind.items()
    ]
    by_kind_rows.sort(key=lambda item: (-int(item["value"] or 0), str(item["name"] or "")))
    by_model_rows = [
        {"name": name, **values}
        for name, values in by_model.items()
    ]
    by_model_rows.sort(key=lambda item: (-int(item["value"] or 0), str(item["name"] or "")))
    by_model_daily_rows = list(by_model_daily.values())
    by_model_daily_rows.sort(key=lambda item: (str(item["date"] or ""), -int(item["token_total"] or 0), str(item["model"] or "")))
    daily_rows = [{"date": key, **daily[key]} for key in date_keys]
    return {
        "daily": daily,
        "daily_rows": daily_rows,
        "by_kind": by_kind_rows,
        "by_model": by_model_rows,
        "by_model_daily": by_model_daily_rows,
        "summary": {
            "total_tokens": total_tokens,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "calls": calls,
            "estimated_tokens": estimated_tokens,
            "estimated_calls": estimated_calls,
            "first_at": first_at or None,
            "last_at": last_at or None,
        },
    }


def _report_metrics(
    date_keys: list[str],
    excluded_analysis_ids: set[str] | None = None,
    site_filter: str = "all",
) -> dict[str, Any]:
    site_filter = _normalize_site_filter(site_filter)
    excluded_analysis_ids = excluded_analysis_ids or set()
    date_set = set(date_keys)
    daily = {key: {"reports": 0} for key in date_keys}
    top_bvids: Counter[str] = Counter()
    video_meta: dict[str, dict[str, str]] = {}
    active_reports = 0
    archived_reports = 0
    report_times: list[str] = []

    def collect_report(report: dict[str, Any] | None, archived: bool = False) -> None:
        nonlocal active_reports, archived_reports
        if not report:
            return
        if not _site_matches(report.get("site"), site_filter):
            return
        if str(report.get("analysis_id") or "") in excluded_analysis_ids:
            return
        created_at = str(report.get("created_at") or "").strip()
        if created_at:
            report_times.append(created_at)
        date_key = _date_from_iso(report.get("created_at"))
        if date_key not in date_set:
            return
        if archived:
            archived_reports += 1
        else:
            active_reports += 1
        daily[date_key]["reports"] += 1
        bvid = str(report.get("bvid") or "")
        if not bvid:
            return
        top_bvids[bvid] += 1
        video_info = (report.get("snapshot") or {}).get("video_info") or {}
        if isinstance(video_info, dict):
            title = str(video_info.get("title") or "").strip()
            author = str(video_info.get("author") or "").strip()
            if title or author:
                video_meta[bvid] = {
                    "title": title,
                    "author": author,
                    "url": f"https://www.bilibili.com/video/{bvid}",
                }

    for path in REPORT_DIR.glob("*.json") if REPORT_DIR.exists() else []:
        if path.name == "config.json":
            continue
        collect_report(_read_json(path), False)
    if REPORT_ARCHIVE_DIR.exists():
        for path in REPORT_ARCHIVE_DIR.glob("*.json"):
            if path.is_file():
                collect_report(_read_json(path), True)
    return {
        "daily": daily,
        "top_bvids": top_bvids,
        "video_meta": video_meta,
        "summary": {
            "active_reports": active_reports,
            "archived_reports": archived_reports,
            "first_report_at": min(report_times) if report_times else None,
            "last_report_at": max(report_times) if report_times else None,
        },
    }


def _merge_daily(
    date_keys: list[str],
    access_daily: dict[str, dict[str, Any]],
    event_daily: dict[str, dict[str, Any]],
    artifact_daily: dict[str, dict[str, Any]],
    job_daily: dict[str, dict[str, Any]],
    report_daily: dict[str, dict[str, Any]],
    token_daily: dict[str, dict[str, Any]],
    app_error_daily: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for key in date_keys:
        row = _empty_daily(key)
        row.update(access_daily.get(key, {}))
        row.update(event_daily.get(key, {}))
        row.update(artifact_daily.get(key, {}))
        row.update(job_daily.get(key, {}))
        row.update(report_daily.get(key, {}))
        row.update(token_daily.get(key, {}))
        row.update(app_error_daily.get(key, {}))
        if "parse_success" in access_daily.get(key, {}):
            row["artifact_success"] = int(access_daily[key].get("parse_success") or 0)
        row["error_rate"] = round((row["errors"] / row["all_hits"] * 100), 2) if row["all_hits"] else 0
        rows.append(row)
    return rows


def _kpis(
    daily: list[dict[str, Any]],
    jobs: dict[str, Any],
    events: dict[str, Any],
    range_uv: int | None = None,
    previous_daily: list[dict[str, Any]] | None = None,
    previous_range_uv: int | None = None,
) -> dict[str, Any]:
    today = daily[-1] if daily else {}
    yesterday = daily[-2] if len(daily) >= 2 else _empty_daily("")
    previous_daily = previous_daily or []
    fields = [
        ("pv", "PV"),
        ("uv", "UV去重"),
        ("daily_uv_sum", "日UV累计"),
        ("artifact_success", "解析成功"),
        ("button_clicks", "按钮点击"),
        ("builtin_ai_calls", "内置AI接口"),
        ("custom_ai_calls", "自主模型"),
        ("analysis_jobs", "AI任务记录"),
        ("token_total", "Token消耗"),
        ("reports", "分享报告"),
        ("bot_hits", "Bot流量"),
    ]
    range_totals = _period_totals(daily, fields, range_uv)
    previous_totals = _period_totals(previous_daily, fields, previous_range_uv)
    has_previous = _period_has_data(previous_daily)
    range_compare = {
        field: _period_comparison(range_totals.get(field, 0), previous_totals.get(field, 0), label, has_previous)
        for field, label in fields
    }
    return {
        "today": today,
        "yesterday": yesterday,
        "range_totals": range_totals,
        "previous_range_totals": previous_totals,
        "range_compare": range_compare,
        "day_compare": {
            field: _comparison(_daily_field(today, field), _daily_field(yesterday, field), label)
            for field, label in fields
        },
        "period_compare": range_compare,
        "active_jobs": jobs["summary"]["active"],
        "latency": events["latency"],
    }


def _feature_trends(date_keys: list[str], feature_daily: dict[str, Counter[str]]) -> list[dict[str, Any]]:
    totals = Counter()
    for counts in feature_daily.values():
        totals.update(counts)
    keep = [name for name, _ in totals.most_common(9)]
    ordered = [name for name in FEATURE_TREND_PRIORITY if name in keep]
    ordered.extend([name for name in keep if name not in ordered])
    return [
        {"name": name, "data": [feature_daily[key].get(name, 0) for key in date_keys]}
        for name in ordered[:9]
    ]


def _top_bvids(
    url_visible_counts: Counter[str],
    artifact_counts: Counter[str],
    report_counts: Counter[str],
    video_meta: dict[str, dict[str, str]] | None = None,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for name in set(url_visible_counts) | set(artifact_counts) | set(report_counts):
        link_visits = int(url_visible_counts.get(name, 0))
        parses = int(artifact_counts.get(name, 0))
        reports = int(report_counts.get(name, 0))
        rows.append(
            {
                "name": name,
                "value": parses,
                "link_visits": link_visits,
                "requests": link_visits,
                "parses": parses,
                "reports": reports,
            }
        )
    rows.sort(
        key=lambda item: (
            -int(item.get("parses") or 0),
            -int(item.get("reports") or 0),
            -int(item.get("link_visits") or 0),
            str(item.get("name") or ""),
        )
    )
    top_rows = rows[:12]
    meta = _video_meta_for_bvids([str(item["name"]) for item in top_rows], video_meta or {})
    for item in top_rows:
        name = str(item["name"])
        item.update(
            {
                "title": meta.get(name, {}).get("title", ""),
                "author": meta.get(name, {}).get("author", ""),
                "url": meta.get(name, {}).get("url", f"https://www.bilibili.com/video/{name}"),
            }
        )
    return top_rows


def _ai_bvid_items(
    ai_bvids: dict[str, dict[str, Any]],
    video_meta: dict[str, dict[str, str]] | None = None,
    limit: int = 12,
) -> list[dict[str, Any]]:
    top_items = sorted(
        ai_bvids.items(),
        key=lambda item: (int(item[1].get("value") or 0), str(item[1].get("latest_at") or "")),
        reverse=True,
    )[:limit]
    meta = _video_meta_for_bvids([name for name, _ in top_items], video_meta or {})
    rows: list[dict[str, Any]] = []
    for bvid, stats in top_items:
        rows.append(
            {
                "name": bvid,
                "value": int(stats.get("value") or 0),
                "content": int(stats.get("content") or 0),
                "deep": int(stats.get("deep") or 0),
                "succeeded": int(stats.get("succeeded") or 0),
                "failed": int(stats.get("failed") or 0),
                "latest_at": str(stats.get("latest_at") or ""),
                "title": meta.get(bvid, {}).get("title", ""),
                "author": meta.get(bvid, {}).get("author", ""),
                "url": meta.get(bvid, {}).get("url", f"https://www.bilibili.com/video/{bvid}"),
            }
        )
    return rows


def _api_endpoint_items(counts: Counter[str], errors: Counter[str]) -> list[dict[str, Any]]:
    rows = []
    for name, value in counts.most_common(12):
        error_count = errors.get(name, 0)
        if error_count <= 0:
            continue
        rows.append(
            {
                "name": name,
                "value": value,
                "errors": error_count,
                "error_rate": round(error_count / value * 100, 2) if value else 0,
            }
        )
    return rows


def _counter_items(counter: Counter[str], limit: int | None = None) -> list[dict[str, Any]]:
    return [{"name": name, "value": value} for name, value in counter.most_common(limit)]


def _site_items(
    site_daily_pv: dict[str, Counter[str]],
    site_daily_visitors: dict[str, dict[str, set[str]]],
    site_filter: str = "all",
) -> list[dict[str, Any]]:
    rows = []
    for site in ("cn", "en"):
        if site_filter != "all" and site_filter != site:
            continue
        daily_visitors = site_daily_visitors.get(site, {})
        range_visitors: set[str] = set()
        daily_uv = 0
        for values in daily_visitors.values():
            daily_uv += len(values)
            range_visitors.update(values)
        rows.append(
            {
                "site": site,
                "name": SITE_LABELS[site],
                "pv": sum(site_daily_pv.get(site, Counter()).values()),
                "uv": len(range_visitors),
                "daily_uv": daily_uv,
            }
        )
    return rows


def _counter_items_with_uv(
    counter: Counter[str],
    visitor_sets: dict[str, set[str]],
    limit: int | None = None,
    *,
    uv_as_value: bool = False,
    count_key: str = "requests",
    daily_visitor_sets: dict[str, dict[str, set[str]]] | None = None,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    daily_uv = _daily_uv_totals(daily_visitor_sets)
    for name in set(counter) | set(visitor_sets):
        count = int(counter.get(name, 0))
        uv = len(visitor_sets.get(name, set()))
        row = {
            "name": name,
            "value": uv if uv_as_value else count,
            "uv": uv,
            "daily_uv": daily_uv.get(name, 0),
        }
        if uv_as_value:
            row[count_key] = count
        rows.append(row)
    rows.sort(
        key=lambda item: (
            -int(item.get("value") or 0),
            -int(item.get(count_key) or item.get("uv") or 0),
            str(item.get("name") or ""),
        )
    )
    return rows[:limit] if limit is not None else rows


def _daily_uv_totals(daily_visitors: dict[str, dict[str, set[str]]] | None) -> dict[str, int]:
    totals: Counter[str] = Counter()
    for values_by_name in (daily_visitors or {}).values():
        for name, values in values_by_name.items():
            totals[name] += len(values)
    return dict(totals)


def _counter_trends(
    date_keys: list[str],
    daily_counters: dict[str, Counter[str]],
    priority: list[str] | None = None,
    limit: int = 8,
) -> list[dict[str, Any]]:
    totals: Counter[str] = Counter()
    for counts in daily_counters.values():
        totals.update(counts)
    names = [name for name, _ in totals.most_common(limit)]
    ordered = [name for name in (priority or []) if name in totals]
    ordered.extend([name for name in names if name not in ordered])
    return [
        {"name": name, "data": [daily_counters[key].get(name, 0) for key in date_keys]}
        for name in ordered[:limit]
    ]


def _visitor_trends(
    date_keys: list[str],
    daily_visitors: dict[str, dict[str, set[str]]],
    priority: list[str] | None = None,
    limit: int = 8,
) -> list[dict[str, Any]]:
    totals: dict[str, set[str]] = defaultdict(set)
    for values_by_name in daily_visitors.values():
        for name, values in values_by_name.items():
            totals[name].update(values)
    names = sorted(totals, key=lambda name: len(totals[name]), reverse=True)[:limit]
    ordered = [name for name in (priority or []) if name in totals]
    ordered.extend([name for name in names if name not in ordered])
    return [
        {"name": name, "data": [len(daily_visitors.get(key, {}).get(name, set())) for key in date_keys]}
        for name in ordered[:limit]
    ]


def _click_event_label(category: str) -> str:
    name = str(category or "")
    if name.startswith("click_"):
        name = name[6:]
    return CLICK_EVENT_LABELS.get(name, name or "未知按钮")


def _json_object(value: Any) -> dict[str, Any]:
    try:
        data = json.loads(value or "{}")
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _job_model_outcome(status: str, events: list[dict[str, str]]) -> tuple[str, str]:
    status = str(status or "unknown")
    messages = [str(event.get("message") or "") for event in events]
    service_label = "文本分析服务"
    if any("自定义" in message or "自主" in message for message in messages):
        service_label = "自主模型配置"
    had_fallback = any(
        "切换备用通道" in message or "备用通道" in message or "fallback" in message.lower()
        for message in messages
    )
    had_failure = any("失败" in message or "错误" in message or "超时" in message for message in messages)
    had_fallback = had_fallback or (status == "failed" and had_failure)

    if status == "succeeded":
        return service_label, "兜底后成功" if had_fallback else "直接成功"
    if status == "failed":
        return service_label, "兜底后仍失败" if had_fallback else "失败"
    if status == "running":
        return service_label, "运行中"
    if status == "queued":
        return service_label, "排队中"
    return service_label, _job_status_label(status)


def _stored_video_meta(bvids: list[str]) -> dict[str, dict[str, Any]]:
    """Titles the site already saved while parsing; avoids live lookups that Bilibili may answer with 412."""
    stored: dict[str, dict[str, Any]] = {}
    try:
        with connect_state_db(STATE_DB_PATH) as conn:
            # SQLite 3.26 on the server allows at most 999 bound parameters per statement.
            for offset in range(0, len(bvids), 500):
                chunk = bvids[offset:offset + 500]
                marks = ",".join("?" for _ in chunk)
                for row in conn.execute(f"SELECT bvid, data_json FROM video_metadata_cache WHERE bvid IN ({marks})", chunk):
                    try:
                        data = json.loads(row["data_json"])
                    except (TypeError, ValueError):
                        continue
                    if isinstance(data, dict):
                        stored[row["bvid"]] = data
    except Exception:
        return {}
    return stored


def _video_meta_for_bvids(bvids: list[str], seed_meta: dict[str, dict[str, str]]) -> dict[str, dict[str, str]]:
    cached = _read_video_meta_cache()
    stored = _stored_video_meta(bvids)
    result: dict[str, dict[str, str]] = {}
    missing: list[str] = []
    for bvid in bvids:
        seed = seed_meta.get(bvid) or {}
        cached_item = cached.get(bvid) or {}
        stored_item = stored.get(bvid) or {}
        item = {
            "title": str(seed.get("title") or cached_item.get("title") or stored_item.get("title") or "").strip(),
            "author": str(seed.get("author") or cached_item.get("author") or stored_item.get("author") or "").strip(),
            "url": f"https://www.bilibili.com/video/{bvid}",
        }
        result[bvid] = item
        if not item["title"] or not item["author"]:
            missing.append(bvid)

    missing = missing[:VIDEO_META_FETCH_LIMIT]
    if missing:
        with ThreadPoolExecutor(max_workers=min(6, len(missing))) as executor:
            futures = {executor.submit(_fetch_video_meta, bvid): bvid for bvid in missing}
            for future in as_completed(futures):
                bvid = futures[future]
                try:
                    fetched = future.result()
                except Exception:
                    fetched = {}
                if not fetched:
                    continue
                result[bvid] = {
                    "title": fetched.get("title") or result[bvid].get("title", ""),
                    "author": fetched.get("author") or result[bvid].get("author", ""),
                    "url": f"https://www.bilibili.com/video/{bvid}",
                }
                cached[bvid] = {
                    **result[bvid],
                    "updated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                }
        _write_video_meta_cache(cached)
    return result


def _fetch_video_meta(bvid: str) -> dict[str, str]:
    if not BV_RE.fullmatch(bvid or ""):
        return {}
    response = requests.get(
        f"https://api.bilibili.com/x/web-interface/view?bvid={bvid}",
        headers=BILIBILI_HEADERS,
        timeout=(0.8, 2.2),
    )
    response.raise_for_status()
    payload = response.json()
    if payload.get("code") != 0:
        return {}
    data = payload.get("data") or {}
    owner = data.get("owner") or {}
    return {
        "title": str(data.get("title") or "").strip(),
        "author": str(owner.get("name") or "").strip(),
    }


def _read_video_meta_cache() -> dict[str, dict[str, str]]:
    try:
        raw = json.loads(OPS_VIDEO_META_CACHE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}
    if not isinstance(raw, dict):
        return {}
    return {
        bvid: value
        for bvid, value in raw.items()
        if isinstance(value, dict) and BV_RE.fullmatch(str(bvid or ""))
    }


def _write_video_meta_cache(cache: dict[str, dict[str, str]]) -> None:
    try:
        OPS_VIDEO_META_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
        trimmed = dict(list(cache.items())[-300:])
        with tempfile.NamedTemporaryFile(
            "w",
            encoding="utf-8",
            dir=str(OPS_VIDEO_META_CACHE_FILE.parent),
            delete=False,
        ) as tmp_file:
            json.dump(trimmed, tmp_file, ensure_ascii=False, sort_keys=True)
            tmp_name = tmp_file.name
        os.replace(tmp_name, OPS_VIDEO_META_CACHE_FILE)
        try:
            if os.geteuid() == 0:
                user = pwd.getpwnam("www")
                os.chown(OPS_VIDEO_META_CACHE_FILE, user.pw_uid, user.pw_gid)
            os.chmod(OPS_VIDEO_META_CACHE_FILE, 0o660)
        except OSError:
            pass
    except Exception:
        return


_dashboard_file_memo: tuple[tuple[int, int], dict[str, Any]] | None = None


def _dashboard_cache_file() -> dict[str, Any]:
    """The saved dashboards, parsed once per version of the file and treated as read-only."""
    global _dashboard_file_memo
    try:
        stat = OPS_DASHBOARD_CACHE_FILE.stat()
        signature = (stat.st_mtime_ns, stat.st_size)
        memo = _dashboard_file_memo
        if memo and memo[0] == signature:
            return memo[1]
        cache = json.loads(OPS_DASHBOARD_CACHE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}
    if not isinstance(cache, dict):
        return {}
    _dashboard_file_memo = (signature, cache)
    return cache


def _write_state_json(path: Path, value: Any) -> None:
    """Replace a cache file in the state directory in one step, readable by the web user."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=str(path.parent), delete=False) as tmp_file:
            json.dump(value, tmp_file, ensure_ascii=False, sort_keys=True)
            tmp_name = tmp_file.name
        os.replace(tmp_name, path)
        try:
            if os.geteuid() == 0:
                user = pwd.getpwnam("www")
                os.chown(path, user.pw_uid, user.pw_gid)
            os.chmod(path, 0o660)
        except (OSError, KeyError):
            pass
    except Exception:
        return


def _read_dashboard_disk_cache(
    cache_key: str,
    now: float,
    max_age_seconds: int = ANALYTICS_CACHE_SECONDS,
) -> dict[str, Any] | None:
    cache = _dashboard_cache_file()
    entry = cache.get(cache_key)
    if not isinstance(entry, dict):
        return None
    cached_at = float(entry.get("cached_at") or 0)
    if now - cached_at >= max_age_seconds:
        return None
    data = entry.get("data")
    return data if isinstance(data, dict) else None


def _write_dashboard_disk_cache(cache_key: str, dashboard: dict[str, Any]) -> None:
    try:
        OPS_DASHBOARD_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
        try:
            cache = json.loads(OPS_DASHBOARD_CACHE_FILE.read_text(encoding="utf-8"))
        except Exception:
            cache = {}
        if not isinstance(cache, dict):
            cache = {}
        cache[cache_key] = {"cached_at": time.time(), "data": dashboard}
        # Keep expired entries long enough to be served while a rebuild runs, but only the newest few.
        cutoff = time.time() - ANALYTICS_STALE_SECONDS
        kept = sorted(
            (
                (key, value)
                for key, value in cache.items()
                if isinstance(value, dict) and float(value.get("cached_at") or 0) >= cutoff
            ),
            key=lambda item: float(item[1].get("cached_at") or 0),
            reverse=True,
        )[:12]
        cache = dict(kept)
        with tempfile.NamedTemporaryFile(
            "w",
            encoding="utf-8",
            dir=str(OPS_DASHBOARD_CACHE_FILE.parent),
            delete=False,
        ) as tmp_file:
            json.dump(cache, tmp_file, ensure_ascii=False, sort_keys=True)
            tmp_name = tmp_file.name
        os.replace(tmp_name, OPS_DASHBOARD_CACHE_FILE)
        try:
            if os.geteuid() == 0:
                user = pwd.getpwnam("www")
                os.chown(OPS_DASHBOARD_CACHE_FILE, user.pw_uid, user.pw_gid)
            os.chmod(OPS_DASHBOARD_CACHE_FILE, 0o660)
        except OSError:
            pass
    except Exception:
        return


def _quick_access_log_date(line: str) -> str:
    bracket = line.find("[")
    separator = line.find(":", bracket + 1)
    if bracket < 0 or separator < 0:
        return ""
    parts = line[bracket + 1 : separator].split("/")
    if len(parts) != 3:
        return ""
    day, month_name, year = parts
    month = ACCESS_LOG_MONTHS.get(month_name)
    if not month or len(day) != 2 or len(year) != 4:
        return ""
    return f"{year}-{month}-{day}"


_OPS_PARSE_VERSION = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()

def _iter_access_log(path: Path, allowed_dates: set[str] | None = None):
    if not path.exists() or path.stat().st_size > MAX_ACCESS_LOG_BYTES:
        return
    yield from iter_cached_log(path, allowed_dates, _iter_access_log_uncached,
                               OPS_DASHBOARD_CACHE_FILE.parent / "ops_parsed_logs", _OPS_PARSE_VERSION)

def _iter_access_log_uncached(path: Path, allowed_dates: set[str] | None = None):
    try:
        if not path.exists() or path.stat().st_size > MAX_ACCESS_LOG_BYTES:
            return
        file_context = (
            gzip.open(path, "rt", encoding="utf-8", errors="replace")
            if path.suffix == ".gz"
            else path.open("r", encoding="utf-8", errors="replace")
        )
        with file_context as file:
            for line in file:
                quick_date = _quick_access_log_date(line)
                if allowed_dates and quick_date and quick_date not in allowed_dates:
                    continue
                match = ACCESS_LOG_RE.match(line.strip())
                if not match:
                    continue
                parsed_time = _parse_access_time(match.group("time"))
                if not parsed_time:
                    continue
                date_key = parsed_time.date().isoformat()
                method = match.group("method").upper()
                target = match.group("target")
                path_value, query_string = _target_path_query(target)
                ua = match.group("ua")
                ip_value = match.group("ip")
                bot_family, bot_source = _bot_info(ua)
                size_text = match.group("size")
                try:
                    size = int(size_text) if size_text != "-" else 0
                except ValueError:
                    size = 0
                yield {
                    "date": date_key,
                    "ts": parsed_time.astimezone().strftime("%Y-%m-%d %H:%M:%S"),
                    "method": method,
                    "target": target,
                    "path": path_value,
                    "status": int(match.group("status")),
                    "bytes": size,
                    "ip": ip_value,
                    "referer": match.group("referer"),
                    "ua": ua,
                    "is_bot": bot_family != "真实用户",
                    "bot_family": bot_family,
                    "bot_source": bot_source,
                    "bvid": _extract_bvid_from_target(path_value, query_string),
                }
    except OSError:
        return


def _access_log_sources(site_filter: str = "all") -> list[dict[str, Any]]:
    site_filter = _normalize_site_filter(site_filter)
    base_sources = _base_access_log_sources(site_filter)
    sources: list[dict[str, Any]] = []
    for source in base_sources:
        path = Path(source["path"])
        rotation_re = re.compile(
            # Production switched to timestamped rotations on 2026-10-24 (name-YYYYMMDD-HHMMSS[.gz]).
            rf"^{re.escape(path.name)}(?:\.\d+|-\d{{8}}(?:-\d{{6}})?)(?:\.gz)?$"
        )
        rotated = sorted(
            (
                candidate
                for candidate in path.parent.glob(f"{path.name}*")
                if candidate != path and rotation_re.fullmatch(candidate.name)
            ),
            key=lambda candidate: candidate.name,
            reverse=True,
        )
        for candidate in (path, *rotated):
            if candidate.exists():
                sources.append({**source, "path": candidate, "rotated": candidate != path})
    return sources


def _base_access_log_sources(site_filter: str = "all") -> list[dict[str, Any]]:
    site_filter = _normalize_site_filter(site_filter)
    sources = [
        {"site": "cn", "label": SITE_LABELS["cn"], "path": ACCESS_LOG_FILE},
        {"site": "en", "label": SITE_LABELS["en"], "path": EN_ACCESS_LOG_FILE},
    ]
    if site_filter in {"cn", "en"}:
        sources = [source for source in sources if source["site"] == site_filter]
    return sources


def _access_log_file_meta(site_filter: str = "all") -> list[dict[str, Any]]:
    items = []
    for source in _base_access_log_sources(site_filter):
        path = Path(source["path"])
        items.append(
            {
                "site": source["site"],
                "label": source["label"],
                "path": str(path),
                "exists": path.exists(),
                "size_bytes": path.stat().st_size if path.exists() else 0,
                "mtime": _mtime_iso(path),
                "rotated": False,
            }
        )
    return items


def _combined_access_log_freshness(site_filter: str = "all") -> dict[str, Any]:
    files = _access_log_file_meta(site_filter)
    return {
        "path": " + ".join(item["path"] for item in files),
        "exists": any(item["exists"] for item in files),
        "size_bytes": sum(int(item.get("size_bytes") or 0) for item in files),
        "mtime": max((str(item.get("mtime") or "") for item in files), default=""),
    }


def _parse_access_time(value: str) -> datetime | None:
    try:
        return datetime.strptime(value, "%d/%b/%Y:%H:%M:%S %z")
    except ValueError:
        return None


def _target_path_query(target: str) -> tuple[str, str]:
    target = str(target or "/")
    if target.startswith("http://") or target.startswith("https://"):
        parsed = urlparse(target)
        return _normalize_path(parsed.path or "/"), parsed.query
    path, _, query = target.partition("?")
    return _normalize_path(path or "/"), query


def _extract_bvid_from_request(flask_request, target: str) -> str | None:
    bvid = flask_request.values.get("bvid", "")
    if not bvid and flask_request.is_json:
        payload = flask_request.get_json(silent=True) or {}
        if isinstance(payload, dict):
            bvid = str(payload.get("bvid") or "")
    url = urlparse(target)
    return _normalize_bvid(bvid) or _extract_bvid_from_parts(_normalize_path(url.path or "/"), parse_qs(url.query))


def _extract_analysis_id_from_request(flask_request, target: str) -> str | None:
    value = flask_request.values.get("analysis_id", "")
    if not value and flask_request.is_json:
        payload = flask_request.get_json(silent=True) or {}
        if isinstance(payload, dict):
            value = str(payload.get("analysis_id") or "")
    if not value:
        query = parse_qs(urlparse(target).query)
        value = (query.get("analysis_id") or query.get("analysis") or [""])[0]
    value = str(value or "").strip()
    return value if re.fullmatch(r"[0-9a-f]{32}", value) else None


def _extract_bvid_from_parts(path: str, query: dict[str, list[str]]) -> str | None:
    for key in ("bvid", "bv"):
        if query.get(key):
            found = _normalize_bvid(query[key][0])
            if found:
                return found
    found = re.search(BV_RE, path or "")
    return found.group(0) if found else None


def _extract_bvid_from_target(path: str, query_string: str) -> str | None:
    if "BV" not in (path or "") and "BV" not in (query_string or "") and "bvid" not in (query_string or "") and "bv=" not in (query_string or ""):
        return None
    return _extract_bvid_from_parts(path, parse_qs(query_string))


def _normalize_bvid(value: str) -> str | None:
    value = str(value or "").strip()
    match = re.search(BV_RE, value)
    return match.group(0) if match else None


def _client_ip(headers, remote_addr: str | None) -> str:
    forwarded_for = headers.get("X-Forwarded-For", "")
    return forwarded_for.split(",", 1)[0].strip() or remote_addr or "unknown"


def _ip_hash(value: str) -> str:
    return hashlib.sha256(f"danmu-ops-v1:{value}".encode("utf-8")).hexdigest()[:16]


def _ip_segment(value: str) -> str:
    value = str(value or "").strip()
    if value.count(".") == 3 and ":" not in value:
        parts = value.split(".")
        if all(part.isdigit() and 0 <= int(part) <= 255 for part in parts):
            return f"{parts[0]}.{parts[1]}.{parts[2]}.0/24"
    try:
        ip = ipaddress.ip_address(value)
    except ValueError:
        return "unknown"
    prefix = 24 if ip.version == 4 else 48
    network = ipaddress.ip_network(f"{ip}/{prefix}", strict=False)
    return f"{network.network_address}/{prefix}"


def _region_items_from_segment_visitors(
    segment_visitors: dict[str, set[str]],
    daily_segment_visitors: dict[str, dict[str, set[str]]] | None = None,
    limit: int = 12,
) -> list[dict[str, Any]]:
    segment_counts = Counter({segment: len(visitors) for segment, visitors in segment_visitors.items() if visitors})
    if not segment_counts:
        return []
    cache = _read_ip_region_cache()
    all_segments = [segment for segment, _ in segment_counts.most_common()]
    missing = [
        segment
        for segment in all_segments[:48]
        if (
            segment not in cache
            or _is_placeholder_region((cache.get(segment) or {}).get("label"))
        )
        and _public_representative_ip(segment)
    ][:24]
    changed = False
    if missing:
        schedule_regions(missing, OPS_IP_REGION_CACHE_FILE, _read_ip_region_cache,
                         _write_ip_region_cache, _fetch_ip_region, _public_representative_ip,
                         lambda label: not _is_placeholder_region(label))

    labels_by_segment: dict[str, str] = {}
    visitors_by_region: dict[str, set[str]] = defaultdict(set)
    for segment in all_segments:
        label, did_fetch = _region_label_for_segment(segment, cache, False)
        changed = changed or did_fetch
        if not label or _is_placeholder_region(label):
            continue
        labels_by_segment[segment] = label
        visitors_by_region[label].update(segment_visitors.get(segment) or set())
    if changed:
        _write_ip_region_cache(cache)
    daily_uv_by_region: Counter[str] = Counter()
    for values_by_segment in (daily_segment_visitors or {}).values():
        daily_region_visitors: dict[str, set[str]] = defaultdict(set)
        for segment, visitors in values_by_segment.items():
            label = labels_by_segment.get(segment)
            if not label:
                continue
            daily_region_visitors[label].update(visitors)
        for label, visitors in daily_region_visitors.items():
            daily_uv_by_region[label] += len(visitors)
    rows = [
        {
            "name": label,
            "value": len(visitors),
            "uv": len(visitors),
            "daily_uv": int(daily_uv_by_region.get(label, 0)),
        }
        for label, visitors in visitors_by_region.items()
        if visitors
    ]
    rows.sort(key=lambda item: item["value"], reverse=True)
    total_range_uv = sum(len(visitors) for visitors in segment_visitors.values())
    total_daily_uv = sum(
        len(visitors)
        for values_by_segment in (daily_segment_visitors or {}).values()
        for visitors in values_by_segment.values()
    )
    visible = rows[: max(0, limit - 1)] if limit and len(rows) >= limit else rows[:limit]
    visible_range_uv = sum(int(item.get("value") or 0) for item in visible)
    visible_daily_uv = sum(int(item.get("daily_uv") or 0) for item in visible)
    other_range_uv = max(0, total_range_uv - visible_range_uv)
    other_daily_uv = max(0, total_daily_uv - visible_daily_uv)
    if other_range_uv or other_daily_uv:
        visible.append(
            {
                "name": "其他地区",
                "value": other_range_uv,
                "uv": other_range_uv,
                "daily_uv": other_daily_uv,
            }
        )
    return visible


def _region_label_for_segment(segment: str, cache: dict[str, dict[str, Any]], can_fetch: bool) -> tuple[str, bool]:
    segment = str(segment or "").strip()
    if not segment or segment == "unknown":
        return "", False
    cached = cache.get(segment)
    if isinstance(cached, dict) and cached.get("label") and not _is_placeholder_region(cached.get("label")):
        return str(cached["label"]), False
    ip_value = _representative_ip(segment)
    if not ip_value:
        return "", False
    try:
        ip = ipaddress.ip_address(ip_value)
    except ValueError:
        return "", False
    if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_unspecified or ip.is_reserved:
        label = "内网/保留地址"
        cache[segment] = {"label": label, "updated_at": datetime.now().astimezone().isoformat(timespec="seconds")}
        return label, True
    if not can_fetch:
        return "", False
    label = _fetch_ip_region(ip_value)
    if label and not _is_placeholder_region(label):
        cache[segment] = {"label": label, "updated_at": datetime.now().astimezone().isoformat(timespec="seconds")}
        return label, True
    return "", False


def _representative_ip(segment: str) -> str:
    try:
        network = ipaddress.ip_network(segment, strict=False)
    except ValueError:
        return ""
    try:
        value = int(network.network_address)
        if network.num_addresses > 2:
            value += 1
        return str(ipaddress.ip_address(value))
    except Exception:
        return str(network.network_address)


def _public_representative_ip(segment: str) -> str:
    ip_value = _representative_ip(segment)
    if not ip_value:
        return ""
    try:
        ip = ipaddress.ip_address(ip_value)
    except ValueError:
        return ""
    if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_unspecified or ip.is_reserved:
        return ""
    return ip_value


def _fetch_ip_region(ip_value: str) -> str:
    for fetcher in (_fetch_ipapi_region, _fetch_ipinfo_region):
        label = fetcher(ip_value)
        if label and not _is_placeholder_region(label):
            return label
    return ""


def _fetch_ipapi_region(ip_value: str) -> str:
    try:
        response = requests.get(
            f"https://ipapi.co/{ip_value}/json/",
            timeout=(0.6, 1.8),
        )
        response.raise_for_status()
        payload = response.json()
    except Exception:
        return ""
    if payload.get("error"):
        return ""
    return _format_region_label(
        payload.get("country_code"),
        payload.get("country_name"),
        payload.get("region"),
        payload.get("city"),
    )


def _fetch_ipinfo_region(ip_value: str) -> str:
    try:
        response = requests.get(f"https://ipinfo.io/{ip_value}/json", timeout=(0.6, 1.8))
        response.raise_for_status()
        payload = response.json()
    except Exception:
        return ""
    return _format_region_label(
        payload.get("country"),
        payload.get("country"),
        payload.get("region"),
        payload.get("city"),
    )


def _format_region_label(country_code: Any, country_name: Any, region_name: Any, city_name: Any) -> str:
    code = str(country_code or "").strip().upper()
    country = COUNTRY_LABELS.get(code) or str(country_name or "").strip()
    region = _friendly_region_name(region_name)
    city = _friendly_region_name(city_name)
    parts: list[str] = []
    for value in (country, region, city):
        text = str(value or "").strip()
        if text and text not in parts:
            parts.append(text)
    return " / ".join(parts[:3])


def _friendly_region_name(value: Any) -> str:
    text = str(value or "").strip()
    return REGION_LABELS.get(text, text)


def _normalize_region_label(value: Any) -> str:
    parts = [part.strip() for part in str(value or "").split("/") if part.strip()]
    normalized: list[str] = []
    for part in parts:
        text = COUNTRY_LABELS.get(part.upper()) or _friendly_region_name(part)
        if text and text not in normalized:
            normalized.append(text)
    return " / ".join(normalized[:3])


def _is_placeholder_region(value: Any) -> bool:
    text = _normalize_region_label(value)
    return not text or text in IP_REGION_LABEL_BLACKLIST


def _read_ip_region_cache() -> dict[str, dict[str, Any]]:
    try:
        raw = json.loads(OPS_IP_REGION_CACHE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}
    if not isinstance(raw, dict):
        return {}
    cache: dict[str, dict[str, Any]] = {}
    for segment, value in raw.items():
        if not isinstance(value, dict):
            continue
        label = _normalize_region_label(value.get("label"))
        if _is_placeholder_region(label):
            continue
        cache[str(segment)] = {**value, "label": label}
    return cache


def _write_ip_region_cache(cache: dict[str, dict[str, Any]]) -> None:
    try:
        OPS_IP_REGION_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
        trimmed = dict(list(cache.items())[-800:])
        with tempfile.NamedTemporaryFile(
            "w",
            encoding="utf-8",
            dir=str(OPS_IP_REGION_CACHE_FILE.parent),
            delete=False,
        ) as tmp_file:
            json.dump(trimmed, tmp_file, ensure_ascii=False, sort_keys=True)
            tmp_name = tmp_file.name
        os.replace(tmp_name, OPS_IP_REGION_CACHE_FILE)
        try:
            if os.geteuid() == 0:
                user = pwd.getpwnam("www")
                os.chown(OPS_IP_REGION_CACHE_FILE, user.pw_uid, user.pw_gid)
            os.chmod(OPS_IP_REGION_CACHE_FILE, 0o660)
        except OSError:
            pass
    except Exception:
        return


def _referer_domain(value: str) -> str:
    value = str(value or "").strip()
    if not value or value == "-":
        return "直接访问"
    try:
        parsed = urlparse(value)
    except Exception:
        return "其他来源"
    host = (parsed.hostname or "").lower()
    if not host:
        return "直接访问"
    if host in INTERNAL_HOSTS:
        return "站内跳转"
    return host


def _user_agent_family(value: str) -> str:
    ua = str(value or "")
    lowered = ua.lower()
    if _is_bot(ua):
        return "Bot/脚本"
    if "micromessenger" in lowered:
        return "微信"
    if "edg/" in lowered:
        return "Edge"
    if "firefox/" in lowered:
        return "Firefox"
    if "chrome/" in lowered or "chromium/" in lowered:
        return "Chrome"
    if "safari/" in lowered:
        return "Safari"
    if "iphone" in lowered or "ipad" in lowered:
        return "iOS浏览器"
    if "android" in lowered:
        return "Android浏览器"
    return "其他浏览器"


def _is_bot(value: str) -> bool:
    return bool(BOT_RE.search(str(value or "")))


def _bot_info(value: str) -> tuple[str, str]:
    ua = str(value or "").lower()
    if not _contains_any(ua, ALL_BOT_TOKENS):
        return "真实用户", "真实用户"
    for family, source, tokens in BOT_SOURCE_RULES:
        if _contains_any(ua, tokens):
            return family, source
    return "其他 Bot", "其他 Bot"


def _contains_any(value: str, tokens: tuple[str, ...]) -> bool:
    return any(token in value for token in tokens)


def _normalize_path(value: str) -> str:
    path = str(value or "/").split("?", 1)[0].strip() or "/"
    if path != "/" and path.endswith("/"):
        path = path.rstrip("/")
    return path


def _seo_resource_label(path: str) -> str:
    path = _normalize_path(path)
    if path == "/robots.txt":
        return "robots.txt"
    if path == "/sitemap.xml":
        return "sitemap.xml"
    if path == "/sitemap-google.xml":
        return "sitemap-google.xml"
    if path == "/sogousiteverification.txt":
        return "Sogou验证"
    if re.fullmatch(r"/[0-9a-f]{32}\.txt", path):
        return "IndexNow Key"
    return "其他搜索资源"


def _date_keys(days: int) -> list[str]:
    end = datetime.now().astimezone().date()
    start = end - timedelta(days=days - 1)
    return [(start + timedelta(days=index)).isoformat() for index in range(days)]


def _date_keys_for_range(start_value: str | None, end_value: str | None, days: int) -> list[str]:
    today = datetime.now().astimezone().date()
    start = _parse_date_key(start_value)
    end = _parse_date_key(end_value)
    if start or end:
        end = end or today
        start = start or (end - timedelta(days=_clamp_days(days) - 1))
        if start > end:
            start, end = end, start
        if (end - start).days >= 180:
            start = end - timedelta(days=179)
        total_days = (end - start).days + 1
        return [(start + timedelta(days=index)).isoformat() for index in range(total_days)]
    return _date_keys(_clamp_days(days))


def _empty_daily(date_key: str) -> dict[str, Any]:
    return {
        "date": date_key,
        "pv": 0,
        "uv": 0,
        "all_hits": 0,
        "bot_hits": 0,
        "api_calls": 0,
        "downloads": 0,
        "plugin_downloads": 0,
        "button_clicks": 0,
        "ai_calls": 0,
        "builtin_ai_calls": 0,
        "custom_ai_calls": 0,
        "errors": 0,
        "bytes": 0,
        "parse_success": 0,
        "artifact_success": 0,
        "danmaku_lines": 0,
        "unique_bvids": 0,
        "subtitle_attached": 0,
        "analysis_jobs": 0,
        "job_succeeded": 0,
        "job_failed": 0,
        "token_total": 0,
        "token_prompt": 0,
        "token_completion": 0,
        "token_calls": 0,
        "token_estimated": 0,
        "reports": 0,
        "app_errors": 0,
        "error_rate": 0,
    }


def _date_from_iso(value: Any) -> str:
    parsed = _parse_iso(value)
    return parsed.date().isoformat() if parsed else ""


def _parse_iso(value: Any) -> datetime | None:
    value = str(value or "").strip()
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _parse_date_key(value: Any):
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return datetime.strptime(text[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def _percentile(values: list[float], percentile: int) -> float:
    if not values:
        return 0
    ordered = sorted(values)
    if len(ordered) == 1:
        return round(float(ordered[0]), 2)
    rank = (len(ordered) - 1) * (percentile / 100)
    lower = int(rank)
    upper = min(lower + 1, len(ordered) - 1)
    weight = rank - lower
    return round(float(ordered[lower] * (1 - weight) + ordered[upper] * weight), 2)


def _comparison(current: int | float, previous: int | float, label: str) -> dict[str, Any]:
    current = current or 0
    previous = previous or 0
    diff = current - previous
    pct = round(diff / previous * 100, 1) if previous else (100 if current else 0)
    return {"label": label, "current": current, "previous": previous, "diff": diff, "pct": pct}


def _period_comparison(current: int | float, previous: int | float, label: str, has_previous: bool) -> dict[str, Any]:
    item = _comparison(current, previous, label) if has_previous else {
        "label": label,
        "current": current or 0,
        "previous": None,
        "diff": 0,
        "pct": 0,
    }
    item["scope"] = "period"
    item["has_previous"] = bool(has_previous)
    return item


def _sum_field(rows: list[dict[str, Any]], field: str) -> int:
    return int(sum(row.get(field, 0) or 0 for row in rows))


def _period_totals(
    rows: list[dict[str, Any]],
    fields: list[tuple[str, str]],
    range_uv: int | None = None,
) -> dict[str, int]:
    totals = {field: _sum_field(rows, field) for field, _ in fields}
    totals["daily_uv_sum"] = _sum_field(rows, "uv")
    if range_uv is not None:
        totals["uv"] = int(range_uv or 0)
    return totals


def _daily_field(row: dict[str, Any], field: str) -> int:
    if field == "daily_uv_sum":
        return int(row.get("uv", 0) or 0)
    return int(row.get(field, 0) or 0)


def _period_has_data(rows: list[dict[str, Any]]) -> bool:
    fields = (
        "all_hits",
        "pv",
        "uv",
        "artifact_success",
        "button_clicks",
        "builtin_ai_calls",
        "custom_ai_calls",
        "analysis_jobs",
        "token_total",
        "reports",
        "bot_hits",
    )
    return any(any(row.get(field, 0) or 0 for field in fields) for row in rows)


def _previous_date_keys(date_keys: list[str]) -> list[str]:
    start = datetime.fromisoformat(date_keys[0]).date()
    previous_end = start - timedelta(days=1)
    previous_start = previous_end - timedelta(days=len(date_keys) - 1)
    return [(previous_start + timedelta(days=index)).isoformat() for index in range(len(date_keys))]


def _clamp_days(value: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        parsed = 30
    return min(180, max(1, parsed))


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def _mtime_iso(path: Path) -> str:
    try:
        return datetime.fromtimestamp(path.stat().st_mtime).astimezone().isoformat(timespec="seconds")
    except OSError:
        return ""


def _safe_message(value: str) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    text = re.sub(r"https?://([^/\s]+)/", r"https://\1/", text)
    return text[:180]


def _job_kind_label(value: str) -> str:
    return {
        "content_analysis": "弹幕内容分析",
        "deep_analysis": "字幕深度分析",
        "comment_analysis": "评论联合分析",
        "full_analysis": "全量综合分析",
    }.get(value, value or "未知任务")


def _job_status_label(value: str) -> str:
    return {
        "queued": "排队中",
        "running": "运行中",
        "succeeded": "成功",
        "failed": "失败",
        "cancelled": "取消",
    }.get(value, value or "未知")
