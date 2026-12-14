"""Prompt materials sized to a character budget.

The plugin's comment export carries IDs, nicknames, picture URLs and a reading
guide; the model only needs text, weight (likes/replies) and the UP's own voice.
Long subtitles are thinned evenly over time so the whole video stays covered.
"""

from __future__ import annotations

from typing import Any

from danmaku_backend.analysis.signals import format_time

# Instructions, video info and the digest are small; keep this much free for them.
FIXED_PROMPT_RESERVE = 6000


def _int(value: Any) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def _clean(text: Any, limit: int = 400) -> str:
    value = " ".join(str(text or "").split())
    return value if len(value) <= limit else value[: limit - 1] + "…"


def _comment_line(comment: dict[str, Any], prefix: str) -> str:
    marks = []
    if comment.get("isVideoOwner") or comment.get("authorRole") == "owner":
        marks.append("UP主")
    likes = _int(comment.get("likeCount"))
    replies = _int(comment.get("replyCount"))
    meta = f"赞{likes}" + (f"·回复{replies}" if replies else "") + ("·" + "·".join(marks) if marks else "")
    return f"{prefix}[{meta}] {_clean(comment.get('text'))}"


def compact_comments(export_data: dict[str, Any], max_chars: int | None = None, replies_per_thread: int = 3) -> str:
    """Threads ordered by likes; pinned and UP-owner comments first; top replies per thread."""
    threads = export_data.get("threads") if isinstance(export_data.get("threads"), list) else []
    summary = export_data.get("summary") if isinstance(export_data.get("summary"), dict) else {}

    def weight(thread: dict[str, Any]) -> tuple[int, int, int]:
        root = thread.get("rootComment") if isinstance(thread.get("rootComment"), dict) else {}
        pinned = 1 if (thread.get("threadType") == "pinned" or root.get("sourceSection") == "pinned") else 0
        return (pinned, _int(root.get("likeCount")), _int(root.get("replyCount")))

    ordered = sorted((t for t in threads if isinstance(t, dict)), key=weight, reverse=True)
    header = (
        f"评论统计：直接评论 {_int(summary.get('rootCommentCount')) or len(threads)} 条，"
        f"楼中楼 {_int(summary.get('nestedReplyCount'))} 条；以下按点赞排序，每串只列高赞回复。"
    )
    lines = [header]
    used = len(header)
    shown = 0
    for thread in ordered:
        root = thread.get("rootComment") if isinstance(thread.get("rootComment"), dict) else None
        if not root or not str(root.get("text") or "").strip():
            continue
        block = [_comment_line(root, "◆ " + ("置顶 " if weight(thread)[0] else ""))]
        replies = [r for r in (thread.get("replies") or []) if isinstance(r, dict) and str(r.get("text") or "").strip()]
        replies.sort(key=lambda r: (1 if r.get("isVideoOwner") else 0, _int(r.get("likeCount"))), reverse=True)
        block.extend(_comment_line(reply, "  ↳ ") for reply in replies[:replies_per_thread])
        size = sum(len(line) + 1 for line in block)
        if max_chars is not None and used + size > max_chars:
            break
        lines.extend(block)
        used += size
        shown += 1
    if shown < len(ordered):
        note = f"（篇幅所限，另有 {len(ordered) - shown} 串较低赞评论未列出）"
        if max_chars is None or used + 1 + len(note) <= max_chars:
            lines.append(note)
    return "\n".join(lines)[:None if max_chars is None else max(0, max_chars)]


def fit_lines(text: str, max_chars: int | None, label: str) -> str:
    """Keep every line when it fits; otherwise keep evenly spaced lines across the timeline."""
    value = str(text or "").strip()
    if max_chars is None or len(value) <= max_chars:
        return value
    if max_chars <= 0:
        return ""
    lines = [line for line in value.splitlines() if line.strip()]
    if not lines:
        return value[:max_chars]
    average = max(1.0, len(value) / float(len(lines)))
    keep = max(1, int(max_chars / average) - 1)
    if keep >= len(lines):
        return value[:max_chars]
    step = len(lines) / float(keep)
    picked = [lines[int(i * step)] for i in range(keep)]
    note = f"（{label}过长，已按时间均匀保留 {keep}/{len(lines)} 行）"
    # Keep the selected time positions even when one line is much longer than
    # average. Keep short lines intact and use the rest for the longer ones.
    available = max_chars - len(note) - len(picked)
    if available < len(picked):
        return value[:max_chars]
    if sum(map(len, picked)) > available:
        for left, index in enumerate(sorted(range(keep), key=lambda i: len(picked[i]))):
            share = available // (keep - left)
            picked[index] = picked[index][:share]
            available -= len(picked[index])
    return note + "\n" + "\n".join(picked)


def srt_cue_line(start_seconds: float, text: str) -> str:
    return f"[{format_time(start_seconds)}] {text}"


def split_budget(total: int | None, shares: dict[str, float]) -> dict[str, int | None]:
    if total is None:
        return {key: None for key in shares}
    usable = max(8000, total - FIXED_PROMPT_RESERVE)
    return {key: int(usable * share) for key, share in shares.items()}
