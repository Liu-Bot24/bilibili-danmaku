from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from datetime import datetime
from typing import Any, Optional

import requests

from logger import log_api, log_error, log_info, log_success
from danmaku_backend.services.database import connect_state_db, ensure_state_db
from danmaku_backend.settings import STATE_DB_PATH


BV_RE = re.compile(r"BV[0-9A-Za-z]{10}")
BILIBILI_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/130.0." "0.0 Safari/537.36",
    "Referer": "https://www.bilibili.com/",
    "Origin": "https://www.bilibili.com",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "zh-CN,zh;q=0.9",
}
# Bilibili answers HTTP 412 to cookieless API calls from datacenter IPs. A browser
# fingerprint pair (buvid3/buvid4) from its own spi endpoint lifts that block.
FINGERPRINT_URL = "https://api.bilibili.com/x/frontend/finger/spi"
FINGERPRINT_TTL_SECONDS = 6 * 60 * 60
_FINGERPRINT: dict[str, Any] = {"cookies": {}, "fetched_at": 0.0}
_FINGERPRINT_LOCK = threading.Lock()
_REGION_NAME_CACHE: dict[int, str] = {}
_METADATA_CACHE_READY = False
_METADATA_CACHE_LOCK = threading.Lock()
_LOGGER = logging.getLogger(__name__)
VIDEO_INFO_CACHE_TTL_SECONDS = int(os.getenv("BILI_DANMAKU_VIDEO_INFO_CACHE_TTL_SECONDS", "900"))
VIDEO_INFO_STALE_TTL_SECONDS = int(os.getenv("BILI_DANMAKU_VIDEO_INFO_STALE_TTL_SECONDS", str(7 * 24 * 60 * 60)))
_REGION_NAME_FALLBACK = {
    86: "特摄",
    138: "搞笑",
    203: "热点",
    207: "财经商业",
    230: "软件应用",
    253: "动漫杂谈",
}
# The view API now often returns an empty tname; sub-zone id -> (zone, sub-zone).
_ZONE_TABLE: dict[str, dict[int, str]] = {
    "动画": {24: "MAD·AMV", 25: "MMD·3D", 47: "短片·手书·配音", 210: "手办·模玩", 86: "特摄", 253: "动漫杂谈", 27: "综合"},
    "番剧": {33: "连载动画", 32: "完结动画", 51: "资讯", 152: "官方延伸"},
    "国创": {153: "国产动画", 168: "国产原创相关", 169: "布袋戏", 170: "资讯", 195: "动态漫·广播剧"},
    "音乐": {28: "原创音乐", 31: "翻唱", 30: "VOCALOID·UTAU", 59: "演奏", 193: "MV", 29: "音乐现场", 130: "音乐综合", 243: "乐评盘点", 244: "音乐教学"},
    "舞蹈": {20: "宅舞", 154: "舞蹈综合", 156: "舞蹈教程", 198: "街舞", 199: "明星舞蹈", 200: "中国舞"},
    "游戏": {17: "单机游戏", 171: "电子竞技", 172: "手机游戏", 65: "网络游戏", 173: "桌游棋牌", 121: "GMV", 136: "音游", 19: "Mugen"},
    "知识": {201: "科学科普", 124: "社科·法律·心理", 228: "人文历史", 207: "财经商业", 208: "校园学习", 209: "职业职场", 229: "设计·创意", 122: "野生技术协会"},
    "科技": {95: "数码", 230: "软件应用", 231: "计算机技术", 232: "科工机械", 233: "极客DIY"},
    "运动": {235: "篮球", 249: "足球", 164: "健身", 236: "竞技体育", 237: "运动文化", 238: "运动综合"},
    "汽车": {245: "赛车", 246: "改装玩车", 247: "新能源车", 248: "房车", 240: "摩托车", 227: "购车攻略", 176: "汽车生活"},
    "生活": {138: "搞笑", 250: "出行", 251: "三农", 239: "家居房产", 161: "手工", 162: "绘画", 21: "日常"},
    "美食": {76: "美食制作", 212: "美食侦探", 213: "美食测评", 214: "田园美食", 215: "美食记录"},
    "动物圈": {218: "喵星人", 219: "汪星人", 222: "小宠异宠", 221: "野生动物", 220: "动物二创", 75: "动物综合"},
    "鬼畜": {22: "鬼畜调教", 26: "音MAD", 126: "人力VOCALOID", 216: "鬼畜剧场", 127: "教程演示"},
    "时尚": {157: "美妆护肤", 252: "仿妆cos", 158: "穿搭", 159: "时尚潮流"},
    "资讯": {203: "热点", 204: "环球", 205: "社会", 206: "综合"},
    "娱乐": {71: "综艺", 241: "娱乐杂谈", 242: "粉丝创作", 137: "明星综合"},
    "影视": {182: "影视杂谈", 183: "影视剪辑", 85: "小剧场", 184: "预告·资讯"},
    "纪录片": {37: "人文·历史", 178: "科学·探索·自然", 179: "军事", 180: "社会·美食·旅行"},
    "电影": {23: "电影"},
    "电视剧": {11: "电视剧"},
}
_ZONE_BY_TID: dict[int, tuple[str, str]] = {
    tid: (zone, sub) for zone, subs in _ZONE_TABLE.items() for tid, sub in subs.items()
}


def zone_for_tid(tid: Any) -> tuple[str, str]:
    try:
        return _ZONE_BY_TID.get(int(tid), ("", ""))
    except (TypeError, ValueError):
        return "", ""


def extract_bvid(input_str: str) -> Optional[str]:
    """Extract and validate a Bilibili BV id from raw input or a video URL."""
    if not input_str:
        return None
    match = BV_RE.search(input_str.strip())
    return match.group(0) if match else None


def _fingerprint_cookies(refresh: bool = False) -> dict[str, str]:
    with _FINGERPRINT_LOCK:
        fresh = time.time() - _FINGERPRINT["fetched_at"] < FINGERPRINT_TTL_SECONDS
        if _FINGERPRINT["fetched_at"] and fresh and not refresh:
            return dict(_FINGERPRINT["cookies"])
        try:
            data = requests.get(FINGERPRINT_URL, headers=BILIBILI_HEADERS, timeout=5).json().get("data") or {}
            cookies = {"buvid3": str(data["b_3"]), "buvid4": str(data["b_4"])}
            _FINGERPRINT.update(cookies=cookies, fetched_at=time.time())
        except Exception as exc:
            _LOGGER.info("Bilibili fingerprint refresh failed: %s", exc)
            # Back off for a minute instead of hitting spi on every request.
            _FINGERPRINT["fetched_at"] = time.time() - FINGERPRINT_TTL_SECONDS + 60
        return dict(_FINGERPRINT["cookies"])


def bili_get(url: str, *, timeout: Any = 10) -> requests.Response:
    """GET a Bilibili API URL with browser headers; on 412 refresh the fingerprint and retry once."""
    response = requests.get(url, headers=BILIBILI_HEADERS, cookies=_fingerprint_cookies(), timeout=timeout)
    if response.status_code == 412:
        _LOGGER.info("Bilibili returned 412; retrying with a new fingerprint")
        time.sleep(0.8)
        response = requests.get(url, headers=BILIBILI_HEADERS, cookies=_fingerprint_cookies(refresh=True), timeout=timeout)
    return response


def _request_json(url: str) -> dict[str, Any]:
    response = bili_get(url)
    log_api(f"API响应状态码: {response.status_code}")
    response.raise_for_status()
    return response.json()


def _https_url(url: Any) -> str:
    text = str(url or "").strip()
    if text.startswith("//"):
        return f"https:{text}"
    if text.startswith("http://"):
        return f"https://{text[7:]}"
    return text


def _ensure_metadata_cache() -> None:
    global _METADATA_CACHE_READY
    if _METADATA_CACHE_READY:
        return
    with _METADATA_CACHE_LOCK:
        if not _METADATA_CACHE_READY:
            ensure_state_db(STATE_DB_PATH)
            _METADATA_CACHE_READY = True


def _cached_video_info(bvid: str) -> tuple[dict[str, Any] | None, float | None]:
    try:
        _ensure_metadata_cache()
        with connect_state_db(STATE_DB_PATH) as conn:
            row = conn.execute(
                "SELECT data_json, fetched_at FROM video_metadata_cache WHERE bvid = ?",
                (bvid,),
            ).fetchone()
        if not row:
            return None, None
        data = json.loads(row["data_json"])
        fetched_at = datetime.fromisoformat(str(row["fetched_at"]))
        if fetched_at.tzinfo is None:
            fetched_at = fetched_at.astimezone()
        age_seconds = max(0.0, (datetime.now().astimezone() - fetched_at).total_seconds())
        return (data if isinstance(data, dict) else None), age_seconds
    except Exception as exc:
        _LOGGER.info("video metadata cache read failed for %s: %s", bvid, exc)
        return None, None


def _save_cached_video_info(bvid: str, video_info: dict[str, Any]) -> None:
    try:
        _ensure_metadata_cache()
        with connect_state_db(STATE_DB_PATH) as conn:
            conn.execute(
                """
                INSERT INTO video_metadata_cache (bvid, data_json, fetched_at)
                VALUES (?, ?, ?)
                ON CONFLICT(bvid) DO UPDATE SET
                    data_json = excluded.data_json,
                    fetched_at = excluded.fetched_at
                """,
                (
                    bvid,
                    json.dumps(video_info, ensure_ascii=False, separators=(",", ":")),
                    datetime.now().astimezone().isoformat(timespec="seconds"),
                ),
            )
    except Exception as exc:
        _LOGGER.info("video metadata cache write failed for %s: %s", bvid, exc)


def _region_name_from_tid(tid: Any) -> str:
    try:
        region_id = int(tid)
    except (TypeError, ValueError):
        return ""
    if region_id in _REGION_NAME_CACHE:
        return _REGION_NAME_CACHE[region_id]

    region_name = ""
    try:
        data = _request_json(
            f"https://api.bilibili.com/x/web-interface/dynamic/region?rid={region_id}"
        )
        archives = ((data.get("data") or {}).get("archives") or []) if data.get("code") == 0 else []
        for archive in archives:
            if int(archive.get("tid") or 0) == region_id and str(archive.get("tname") or "").strip():
                region_name = str(archive["tname"]).strip()
                break
        if not region_name and archives:
            region_name = str(archives[0].get("tname") or "").strip()
    except Exception as exc:
        log_error(f"通过分区ID获取分区名失败：{exc}")

    if not region_name:
        region_name = _REGION_NAME_FALLBACK.get(region_id, "")
    if region_name:
        _REGION_NAME_CACHE[region_id] = region_name
    return region_name


def get_video_info(bvid: str, *, error_details: Optional[dict] = None) -> Optional[dict[str, Any]]:
    """Fetch video metadata used by the UI and analysis prompts."""
    cached_info, cache_age = _cached_video_info(bvid)
    if cached_info is not None and cache_age is not None and cache_age <= VIDEO_INFO_CACHE_TTL_SECONDS:
        return cached_info

    try:
        log_info("正在获取视频基础信息...")
        data = _request_json(f"https://api.bilibili.com/x/web-interface/view?bvid={bvid}")
        if data.get("code") != 0:
            code = data.get("code")
            if error_details is not None:
                error_details["api_code"] = code if isinstance(code, int) else None
                if code == 62002:
                    error_details["message"] = "该视频在哔哩哔哩当前不可见，无法读取弹幕。请确认视频已公开且能正常播放。（上游代码：62002）"
                elif isinstance(code, int):
                    error_details["message"] = f"获取视频信息失败（上游代码：{code}），请稍后重试。"
            log_error(f"获取视频信息失败，错误信息：{data.get('message', '未知错误')}")
            return None

        info = data["data"]
        duration = int(info["duration"])
        minutes = duration // 60
        seconds = duration % 60

        tags = list((cached_info or {}).get("tags") or [])
        try:
            tag_data = _request_json(f"https://api.bilibili.com/x/tag/archive/tags?bvid={bvid}")
            if tag_data.get("code") == 0 and isinstance(tag_data.get("data"), list):
                tags = [str(tag.get("tag_name") or "").strip() for tag in tag_data["data"]]
                tags = [tag for tag in tags if tag]
        except Exception as exc:
            _LOGGER.info("optional Bilibili tag lookup failed for %s: %s", bvid, exc)

        zone, sub_zone = zone_for_tid(info.get("tid"))
        video_type = str(info.get("tname") or "").strip() or sub_zone or _region_name_from_tid(info.get("tid"))
        pages = info.get("pages") or []
        first_page = pages[0] if pages and isinstance(pages[0], dict) else {}
        cover_url = _https_url(info.get("pic"))
        first_frame_url = _https_url(first_page.get("first_frame"))
        season_cover_url = _https_url((info.get("ugc_season") or {}).get("cover"))

        result = {
            "title": info["title"],
            "description": info["desc"],
            "publish_time": datetime.fromtimestamp(info["pubdate"]).strftime("%Y-%m-%d %H:%M:%S"),
            "publish_time_iso": datetime.fromtimestamp(info["pubdate"]).isoformat(timespec="seconds"),
            "author": info["owner"]["name"],
            **({"creator_id": str(info.get("owner", {}).get("mid") or "")} if os.getenv("ANALYTICS_P1_ENABLED", "0") == "1" else {}),
            "view_count": info["stat"]["view"],
            "danmaku_count": info["stat"]["danmaku"],
            "duration": f"{minutes}:{seconds:02d}",
            "duration_seconds": duration,
            "type": video_type,
            "tid": info.get("tid"),
            "zone": zone,
            "like_count": info["stat"]["like"],
            "coin_count": info["stat"]["coin"],
            "favorite_count": info["stat"]["favorite"],
            "share_count": info["stat"]["share"],
            "up_follower": info.get("owner", {}).get("follower", 0),
            "cover_url": cover_url,
            "web_cover_url": cover_url,
            "app_cover_url": cover_url,
            "first_frame_url": first_frame_url,
            "season_cover_url": season_cover_url,
            "tags": tags,
            "cid": first_page.get("cid"),
        }
        _save_cached_video_info(bvid, result)
        log_success(f"成功获取视频信息：《{result['title']}》")
        return result
    except Exception as exc:
        if cached_info is not None and cache_age is not None and cache_age <= VIDEO_INFO_STALE_TTL_SECONDS:
            _LOGGER.info("Bilibili metadata refresh failed for %s; using stale cache: %s", bvid, exc)
            return cached_info
        if error_details is not None:
            if isinstance(exc, requests.Timeout):
                error_details["message"] = "请求上游视频信息超时，请稍后重试。"
            elif isinstance(exc, requests.HTTPError) and exc.response is not None:
                error_details["http_status"] = exc.response.status_code
                error_details["message"] = (
                    "B站暂时限制了本站的接口访问（HTTP 412），请稍后重试。"
                    if exc.response.status_code == 412
                    else f"视频接口暂时无法访问（HTTP {exc.response.status_code}），请稍后重试。"
                )
            else:
                error_details["message"] = "获取视频信息失败，请稍后重试。"
        log_error(f"获取视频信息失败：{exc}")
        return None


def get_cid(bvid: str, video_info: dict[str, Any] | None = None) -> Optional[int]:
    """Fetch the first page CID for a BV id."""
    try:
        cached_cid = int((video_info or {}).get("cid") or 0)
    except (TypeError, ValueError):
        cached_cid = 0
    if cached_cid > 0:
        return cached_cid
    try:
        data = _request_json(f"https://api.bilibili.com/x/player/pagelist?bvid={bvid}")
        if data.get("code") == 0 and data.get("data"):
            return data["data"][0]["cid"]
        log_error(f"获取cid失败，错误信息：{data.get('message', '未知错误')}")
        return None
    except Exception as exc:
        log_error(f"获取cid失败：{exc}")
        return None
