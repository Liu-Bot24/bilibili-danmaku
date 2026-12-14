"""Deterministic danmaku signals shared by the result page and the AI prompts.

Everything here is computed from the fetched danmaku pool only. The pool returned
by Bilibili is capped, so counts describe the fetched sample, not the video's
lifetime total; ``coverage`` states that ratio explicitly.
"""

from __future__ import annotations

import re
import statistics
import unicodedata
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from typing import Any

_REPEAT_CHAR_RE = re.compile(r"(.)\1{3,}")
_SPACE_RE = re.compile(r"\s+")
_PUNCT_TAIL_RE = re.compile(r"[。．.，,！!～~…]+$")


def format_time(seconds: Any) -> str:
    try:
        total = max(0, int(float(seconds)))
    except (TypeError, ValueError):
        total = 0
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def duration_seconds(video_info: dict[str, Any] | None, danmaku_list: list[dict[str, Any]] | None = None) -> int:
    info = video_info or {}
    try:
        value = int(info.get("duration_seconds") or 0)
    except (TypeError, ValueError):
        value = 0
    if value <= 0:
        parts = [part for part in str(info.get("duration") or "").split(":") if part.isdigit()]
        for part in parts:
            value = value * 60 + int(part)
    if value <= 0 and danmaku_list:
        value = int(max(float(item.get("appear_time") or 0) for item in danmaku_list)) + 1
    return max(value, 1)


def normalize_phrase(text: Any) -> str:
    """Fold trivial variants (哈哈哈哈哈 / 哈哈哈) so repeated memes count together."""
    value = _SPACE_RE.sub(" ", unicodedata.normalize("NFKC", str(text or ""))).strip().lower()
    value = _REPEAT_CHAR_RE.sub(lambda match: match.group(1) * 3, value)
    value = _PUNCT_TAIL_RE.sub("", value)
    return value.strip()


def display_text(text: Any, limit: int = 24) -> str:
    """As typed, but with long character runs folded and long lines cut, for lists on the page."""
    value = _REPEAT_CHAR_RE.sub(lambda match: match.group(1) * 3, _SPACE_RE.sub(" ", str(text or "")).strip())
    return value if len(value) <= limit else value[: limit - 1] + "…"


def repeated_phrases(danmaku_list: list[dict[str, Any]], limit: int = 12, min_count: int = 3) -> list[dict[str, Any]]:
    counts: Counter[str] = Counter()
    first_seen: dict[str, float] = {}
    display: dict[str, str] = {}
    for item in danmaku_list:
        phrase = normalize_phrase(item.get("text"))
        if not phrase or len(phrase) > 40:
            continue
        counts[phrase] += 1
        appear = float(item.get("appear_time") or 0)
        if phrase not in first_seen or appear < first_seen[phrase]:
            first_seen[phrase] = appear
            display[phrase] = display_text(item.get("text"), 30)
    items = []
    for phrase, count in counts.most_common():
        if count < min_count or len(items) >= limit:
            break
        items.append({"text": display.get(phrase) or phrase, "count": count, "first_time": int(first_seen.get(phrase, 0))})
    return items


def _bin_width(duration: int) -> int:
    return max(3, min(30, int(round(duration / 100.0)) or 3))


def find_peaks(
    danmaku_list: list[dict[str, Any]],
    duration: int,
    max_peaks: int = 6,
    samples_per_peak: int = 4,
    width: int | None = None,
) -> list[dict[str, Any]]:
    """Return separated high-density windows, not adjacent seconds of one moment."""
    if not danmaku_list:
        return []
    width = max(1, int(width)) if width else _bin_width(duration)
    bins: Counter[int] = Counter()
    by_bin: dict[int, list[str]] = defaultdict(list)
    for item in danmaku_list:
        index = int(float(item.get("appear_time") or 0)) // width
        bins[index] += 1
        by_bin[index].append(str(item.get("text") or ""))
    bin_count = max(duration // width + 1, max(bins) + 1)
    values = [bins.get(index, 0) for index in range(bin_count)]
    baseline = statistics.median(values) if values else 0
    threshold = max(3, baseline * 2)
    candidates = sorted(
        (index for index, value in enumerate(values) if value >= threshold),
        key=lambda index: (-values[index], index),
    )
    chosen: list[int] = []
    for index in candidates:
        if all(abs(index - other) > 2 for other in chosen):
            chosen.append(index)
        if len(chosen) >= max_peaks:
            break
    peaks = []
    for index in sorted(chosen):
        phrase_counts: Counter[str] = Counter()
        original: dict[str, str] = {}
        for text in by_bin[index]:
            phrase = normalize_phrase(text)
            if phrase:
                phrase_counts[phrase] += 1
                original.setdefault(phrase, display_text(text))
        # Count on the folded form, show what viewers actually typed.
        samples = [original[phrase] for phrase, _count in phrase_counts.most_common(samples_per_peak)]
        start = index * width
        peaks.append(
            {
                "start": start,
                "end": start + width,
                "label": f"{format_time(start)}–{format_time(start + width)}",
                "count": values[index],
                "ratio": round(values[index] / baseline, 1) if baseline else None,
                "samples": samples,
            }
        )
    return peaks


def segment_profile(danmaku_list: list[dict[str, Any]], duration: int, segments: int = 10) -> list[dict[str, Any]]:
    counts = [0] * segments
    for item in danmaku_list:
        position = float(item.get("appear_time") or 0) / max(duration, 1)
        counts[min(segments - 1, max(0, int(position * segments)))] += 1
    step = duration / float(segments)
    return [
        {"label": f"{format_time(i * step)}–{format_time((i + 1) * step)}", "count": count}
        for i, count in enumerate(counts)
    ]


def coverage(fetched: int, video_info: dict[str, Any] | None) -> dict[str, Any]:
    try:
        total = int((video_info or {}).get("danmaku_count") or 0)
    except (TypeError, ValueError):
        total = 0
    ratio = round(fetched / total, 3) if total > 0 else None
    return {"fetched": fetched, "total": total, "ratio": min(ratio, 1.0) if ratio is not None else None}


def _parse_send_time(value: Any) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return datetime.strptime(text[:19], "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None


def date_density(danmaku_list: list[dict[str, Any]], publish_time: Any) -> dict[str, Any]:
    """Server-side twin of the page's former buildDateDensitySnapshot()."""
    dates = [parsed for parsed in (_parse_send_time(item.get("send_time")) for item in danmaku_list) if parsed]
    if not dates:
        return {"mode": "day", "points": []}
    publish = _parse_send_time(publish_time)
    publish_day = (publish or min(dates)).replace(hour=0, minute=0, second=0, microsecond=0)
    day_span = (max(dates) - publish_day).days + 1
    if day_span <= 31:
        counts = Counter(date.strftime("%Y-%m-%d") for date in dates)
        return {"mode": "day", "points": [{"timeLabel": key, "count": counts[key]} for key in sorted(counts)]}
    if day_span <= 90:
        today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
        weeks: Counter[int] = Counter(int((date - publish_day).days // 7) for date in dates)
        points = []
        for week in sorted(weeks):
            start = publish_day + timedelta(days=week * 7)
            end = start + timedelta(days=6)
            label = "本周" if start <= today <= end else f"第{week + 1}周"
            points.append(
                {
                    "timeLabel": f"{start:%Y-%m-%d} 至 {end:%Y-%m-%d}",
                    "displayLabel": label,
                    "count": weeks[week],
                }
            )
        return {"mode": "week", "points": points}
    counts = Counter(date.strftime("%Y-%m") for date in dates)
    return {"mode": "month", "points": [{"timeLabel": f"{key}-01", "count": counts[key]} for key in sorted(counts)]}


def result_highlights(danmaku_list: list[dict[str, Any]], video_info: dict[str, Any] | None) -> dict[str, Any]:
    duration = duration_seconds(video_info, danmaku_list)
    return {
        "peaks": find_peaks(danmaku_list, duration),
        "repeated": repeated_phrases(danmaku_list),
        "coverage": coverage(len(danmaku_list), video_info),
        "bin_seconds": _bin_width(duration),
    }


def prompt_digest(
    danmaku_list: list[dict[str, Any]],
    video_info: dict[str, Any] | None,
    keywords: list[dict[str, Any]] | None = None,
) -> str:
    """Compact, factual summary placed before the raw samples in every prompt."""
    info = video_info or {}
    duration = duration_seconds(info, danmaku_list)
    cover = coverage(len(danmaku_list), info)
    lines = []
    if cover["total"]:
        lines.append(
            f"本次获取弹幕 {cover['fetched']} 条，视频累计弹幕 {cover['total']} 条"
            f"（B站接口只返回当前弹幕池，覆盖约 {round((cover['ratio'] or 0) * 100)}%）。"
        )
    else:
        lines.append(f"本次获取弹幕 {cover['fetched']} 条。")
    stats = []
    for key, label in (("view_count", "播放"), ("like_count", "点赞"), ("coin_count", "投币"), ("favorite_count", "收藏"), ("share_count", "分享")):
        try:
            stats.append((label, int(info.get(key) or 0)))
        except (TypeError, ValueError):
            continue
    views = dict(stats).get("播放") or 0
    if views:
        ratios = "，".join(f"{label}率 {value / views * 100:.2f}%" for label, value in stats if label != "播放")
        lines.append(f"互动率（相对播放）：{ratios}。")
    profile = segment_profile(danmaku_list, duration)
    lines.append("分段密度（按时长十等分）：" + "；".join(f"{seg['label']} {seg['count']}条" for seg in profile) + "。")
    peaks = find_peaks(danmaku_list, duration)
    if peaks:
        lines.append("互动高峰（已去除相邻重复，按时间排序）：")
        for peak in peaks:
            ratio = f"，约为中位密度的 {peak['ratio']} 倍" if peak.get("ratio") else ""
            sample = " / ".join(peak["samples"])
            lines.append(f"- {peak['label']}：{peak['count']} 条{ratio}；代表弹幕：{sample}")
    repeated = repeated_phrases(danmaku_list, limit=10)
    if repeated:
        lines.append("高频重复弹幕：" + "；".join(f"「{item['text']}」×{item['count']}（首次 {format_time(item['first_time'])}）" for item in repeated) + "。")
    if keywords:
        lines.append("高频词：" + "、".join(f"{item['text']}({item['value']})" for item in keywords[:20]) + "。")
    return "\n".join(lines)
