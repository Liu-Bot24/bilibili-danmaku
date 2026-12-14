from __future__ import annotations

import csv
import json
import os
import time
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path
from typing import Any

import requests

from danmaku_backend.analysis.signals import date_density, result_highlights
from danmaku_backend.services.artifacts import default_store
from danmaku_backend.services.bilibili import bili_get, get_cid, get_video_info
from danmaku_backend.services.stats import analyze_danmaku


def _load_cached_danmaku_list(csv_path: Path) -> list[dict[str, Any]]:
    danmaku_list: list[dict[str, Any]] = []
    with csv_path.open("r", encoding="utf-8-sig", newline="") as file:
        reader = csv.DictReader(file)
        for row in reader:
            send_time = str(row.get("发送时间") or "").strip()
            parsed_time = None
            if send_time:
                try:
                    parsed_time = datetime.strptime(send_time, "%Y-%m-%d %H:%M:%S")
                except ValueError:
                    parsed_time = None
            timestamp = int(parsed_time.timestamp()) if parsed_time else 0
            danmaku_list.append(
                {
                    "text": str(row.get("弹幕内容") or ""),
                    "appear_time": float(row.get("出现时间(秒)") or 0),
                    "timestamp": timestamp,
                    "type": str(row.get("类型") or ""),
                    "size": str(row.get("字体大小") or ""),
                    "color": str(row.get("颜色") or ""),
                    "sender": str(row.get("发送者ID") or ""),
                    "send_time": send_time,
                    "send_time_iso": parsed_time.isoformat(timespec="seconds") if parsed_time else "",
                }
            )
    danmaku_list.sort(key=lambda item: item["appear_time"])
    return danmaku_list


def _result_analysis(danmaku_list: list[dict[str, Any]], video_info: dict[str, Any]) -> dict[str, Any]:
    analysis = analyze_danmaku(danmaku_list)
    analysis["date_density"] = date_density(danmaku_list, video_info.get("publish_time"))
    analysis["highlights"] = result_highlights(danmaku_list, video_info)
    return analysis


def _failure(message: str, kind: str, upstream_code: Any = None) -> tuple[None, str, dict[str, Any]]:
    return None, message, {"kind": kind, "upstream_code": upstream_code if isinstance(upstream_code, int) else None}


# One bounded result per worker. Readers take an immutable reference so concurrent
# requests can evict each other but cannot see another request's partial result.
_last_csv_analysis = None
_MAX_MEMO_BYTES = 512 * 1024


def _analysis_for_csv(csv_path, analysis_id, video_info):
    global _last_csv_analysis
    stat = csv_path.stat()
    # The week label "本周" uses today's local date. The hourly distribution uses
    # the process timezone. Include metadata as a whole to cover future metrics.
    key = (analysis_id, csv_path, stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns,
           stat.st_ctime_ns, datetime.now().date(), os.getenv("TZ"), time.tzname,
           json.dumps(video_info, sort_keys=True, ensure_ascii=False))
    memo = _last_csv_analysis
    if memo is not None and memo[0] == key:
        return json.loads(memo[1])
    analysis = _result_analysis(_load_cached_danmaku_list(csv_path), video_info)
    data = json.dumps(analysis, ensure_ascii=False, separators=(",", ":")).encode()
    if len(data) + len(key[-1].encode()) <= _MAX_MEMO_BYTES:
        _last_csv_analysis = (key, data)
    return analysis


def get_danmaku(bvid: str, *, site: str = "", host: str = "") -> dict[str, Any] | tuple[None, str, dict[str, Any]]:
    error_details: dict[str, Any] = {}
    video_info = get_video_info(bvid, error_details=error_details)
    if not video_info:
        api_code = error_details.get("api_code")
        http_status = error_details.get("http_status")
        if http_status == 412:
            return _failure(error_details["message"], "upstream_blocked", 412)
        kind = "video_unavailable" if api_code is not None else "video_info_failed"
        return _failure(error_details.get("message") or "获取视频信息失败", kind, api_code if api_code is not None else http_status)

    cached_record = default_store.latest_cached_danmaku_record(bvid)
    if cached_record:
        csv_path = default_store.danmaku_csv_path(str(cached_record["csv_filename"]))
        analysis = _analysis_for_csv(csv_path, cached_record["analysis_id"], video_info)
        return {
            "analysis_id": cached_record["analysis_id"],
            "video_info": video_info,
            "csv_filename": cached_record["csv_filename"],
            "txt_filename": cached_record["txt_filename"],
            "count": analysis["total_count"],
            "analysis": analysis,
            "cache_hit": True,
        }

    cid = get_cid(bvid, video_info)
    if not cid:
        return _failure("获取视频信息失败", "cid_failed")

    try:
        response = bili_get(f"https://api.bilibili.com/x/v1/dm/list.so?oid={cid}")
        if response.status_code == 412:
            return _failure("B站暂时限制了本站的弹幕接口访问（HTTP 412），请稍后重试。", "upstream_blocked", 412)
        response.raise_for_status()
        response.encoding = "utf-8"
        root = ET.fromstring(response.text)

        danmaku_list = []
        for item in root.findall("d"):
            attrs = item.get("p").split(",")
            appear_time = float(attrs[0])
            timestamp = int(attrs[4])
            danmaku_list.append(
                {
                    "text": item.text or "",
                    "appear_time": appear_time,
                    "timestamp": timestamp,
                    "type": attrs[1],
                    "size": attrs[2],
                    "color": f"#{int(attrs[3]):06x}",
                    "sender": attrs[6],
                    "send_time": datetime.fromtimestamp(timestamp).strftime("%Y-%m-%d %H:%M:%S"),
                    "send_time_iso": datetime.fromtimestamp(timestamp).isoformat(timespec="seconds"),
                }
            )

        danmaku_list.sort(key=lambda item: item["appear_time"])
        export = default_store.save_danmaku_files(bvid, danmaku_list, site=site, host=host)
        return {
            "analysis_id": export.analysis_id,
            "video_info": video_info,
            "csv_filename": export.csv_filename,
            "txt_filename": export.txt_filename,
            "count": len(danmaku_list),
            "analysis": _result_analysis(danmaku_list, video_info),
            "cache_hit": False,
        }
    except requests.Timeout:
        return _failure("弹幕接口响应超时，请稍后重试。", "danmaku_timeout")
    except requests.HTTPError as exc:
        status = exc.response.status_code if exc.response is not None else None
        return _failure(f"弹幕接口暂时无法访问（HTTP {status}），请稍后重试。", "danmaku_http", status)
    except ET.ParseError:
        return _failure("弹幕接口返回的数据无法解析，请稍后重试。", "danmaku_parse")
    except Exception as exc:
        return _failure(f"下载失败：{exc}", "danmaku_failed")
