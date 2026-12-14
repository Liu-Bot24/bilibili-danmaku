from __future__ import annotations

import random
import re
from typing import Any

from config import get_analysis_config, get_prompt_char_budget
from danmaku_backend.analysis.llm_client import LLMClient
from danmaku_backend.analysis.prompt_material import fit_lines
from danmaku_backend.analysis.signals import duration_seconds, find_peaks, format_time, prompt_digest
from danmaku_backend.analysis.word_cloud import analyze_word_frequency
from logger import log_api, log_error, log_info, log_success

# "[mm:ss] text" as written by ArtifactStore; minutes may exceed 99 for long videos.
_TXT_LINE_RE = re.compile(r"^\[(\d+):(\d{2})\]\s?(.*)$")

EVIDENCE_RULES = """写作要求：
1. 每个判断都要有依据：引用具体弹幕（用「」）并标注时间（mm:ss），或引用上方数据摘要中的数字。
2. 数据摘要里的弹幕数量是本次获取的弹幕池，不等于视频累计弹幕；不要据此推断真实热度排名。
3. 刷屏梗、玩笑和反讽要按语境理解，不要逐字当成观众真实评价。
4. 不确定的推测要明确写“推测”，不要编造视频中没有出现的情节。"""


class AIAnalyzer:
    @staticmethod
    def _positive_int(value: Any, default: int) -> int:
        try:
            parsed = int(value)
        except (TypeError, ValueError):
            return default
        return parsed if parsed > 0 else default

    @staticmethod
    def normalize_sample_options(
        analysis_options: dict[str, Any] | None = None,
        *,
        max_samples_key: str = "content_max_samples",
    ) -> dict[str, Any]:
        sample_config = get_analysis_config()
        options = analysis_options or {}
        sample_mode = str(options.get("sample_mode") or "balanced").strip().lower()
        if sample_mode not in {"balanced", "full"}:
            sample_mode = "balanced"

        max_samples = AIAnalyzer._positive_int(
            options.get(max_samples_key),
            sample_config[max_samples_key],
        )
        normalized = {
            "sample_mode": sample_mode,
            "max_samples": max_samples,
            "head_samples": min(
                AIAnalyzer._positive_int(options.get("head_samples"), sample_config["head_samples"]),
                max_samples,
            ),
            "peak_bucket_count": AIAnalyzer._positive_int(
                options.get("peak_bucket_count"),
                sample_config["peak_bucket_count"],
            ),
            "peak_window_seconds": AIAnalyzer._positive_int(
                options.get("peak_window_seconds"),
                sample_config["peak_window_seconds"],
            ),
            "peak_samples_per_bucket": AIAnalyzer._positive_int(
                options.get("peak_samples_per_bucket"),
                sample_config["peak_samples_per_bucket"],
            ),
            "peak_preview_limit": AIAnalyzer._positive_int(
                options.get("peak_preview_limit"),
                sample_config["peak_preview_limit"],
            ),
        }
        return normalized

    @staticmethod
    def parse_danmaku_txt(file_path: str) -> list[dict[str, Any]] | None:
        danmaku_list: list[dict[str, Any]] = []
        try:
            with open(file_path, "r", encoding="utf-8") as file:
                for line in file:
                    match = _TXT_LINE_RE.match(line.rstrip("\n"))
                    if match:
                        danmaku_list.append(
                            {
                                "text": match.group(3).strip(),
                                "appear_time": int(match.group(1)) * 60 + int(match.group(2)),
                            }
                        )
                    elif danmaku_list and line.strip():
                        # A danmaku containing a line break continues on the next line.
                        danmaku_list[-1]["text"] = f"{danmaku_list[-1]['text']} {line.strip()}"
            return danmaku_list
        except Exception as exc:
            log_error(f"解析弹幕文件失败: {exc}")
            return None

    @staticmethod
    def _sample_line(item: dict[str, Any]) -> str:
        return f"[{format_time(item['appear_time'])}] {item['text']}"

    @staticmethod
    def sample_danmaku(
        danmaku_list: list[dict[str, Any]],
        time_density: list[dict[str, Any]],
        video_duration: int,
        max_samples: int | None = None,
        analysis_options: dict[str, Any] | None = None,
        with_logs: bool = True,
    ) -> tuple[str, list[str]]:
        normalized_options = AIAnalyzer.normalize_sample_options(analysis_options)
        if max_samples is not None:
            normalized_options["max_samples"] = max(1, int(max_samples))
            normalized_options["head_samples"] = min(
                normalized_options["head_samples"],
                normalized_options["max_samples"],
            )
        max_samples = normalized_options["max_samples"]
        head_limit = min(normalized_options["head_samples"], max_samples)
        peak_bucket_count = normalized_options["peak_bucket_count"]
        peak_samples_per_bucket = normalized_options["peak_samples_per_bucket"]
        peak_preview_limit = normalized_options["peak_preview_limit"]
        sample_mode = normalized_options["sample_mode"]

        total_count = len(danmaku_list)
        if with_logs:
            log_info("阶段 2/4：整理弹幕文本样本")
        sorted_danmaku = sorted(danmaku_list, key=lambda item: item["appear_time"])
        # Same video and pool → same sample, so reruns are comparable.
        rng = random.Random(f"{total_count}:{sorted_danmaku[0]['text'] if sorted_danmaku else ''}")

        # Separated peak windows instead of the busiest single seconds, which cluster.
        peaks = find_peaks(
            sorted_danmaku,
            max(1, int(video_duration)),
            max_peaks=peak_bucket_count,
            width=normalized_options["peak_window_seconds"],
        )
        in_peak = [
            [item for item in sorted_danmaku if peak["start"] <= item["appear_time"] < peak["end"]]
            for peak in peaks
        ]
        peak_danmaku = [
            f"[{peak['label']}] " + " | ".join(item["text"] for item in items[:12])
            for peak, items in zip(peaks, in_peak)
        ][:peak_preview_limit]

        if sample_mode == "full" or total_count <= max_samples:
            if with_logs:
                reason = "使用全量采样" if sample_mode == "full" else f"弹幕总数 {total_count} 条，未超过采样上限"
                log_info(f"采样策略：{reason}，保留全部 {total_count} 条弹幕文本")
                log_success(f"样本整理完成：将使用 {total_count} 条弹幕进入文本分析")
            return "\n".join(AIAnalyzer._sample_line(item) for item in sorted_danmaku), peak_danmaku

        if with_logs:
            log_info(f"采样策略：最多保留 {max_samples} 条，优先覆盖开头、互动高峰和分散样本")
            log_info(f"弹幕总数 {total_count} 条，超过采样上限，目标样本 {max_samples} 条")
        picked: dict[int, dict[str, Any]] = {}
        for item in sorted_danmaku[:head_limit]:
            picked[id(item)] = item
        if with_logs:
            log_info(f"已保留开头弹幕 {len(picked)} 条；已识别互动高峰 {len(peaks)} 个，正在抽取高峰片段")

        peak_total = 0
        for items in in_peak:
            pool = [item for item in items if id(item) not in picked]
            for item in rng.sample(pool, min(len(pool), peak_samples_per_bucket)):
                if len(picked) >= max_samples:
                    break
                picked[id(item)] = item
                peak_total += 1
        if with_logs:
            log_info(f"已抽取高峰弹幕 {peak_total} 条")

        remaining_quota = max_samples - len(picked)
        if remaining_quota > 0:
            available = [item for item in sorted_danmaku if id(item) not in picked]
            # Stratified over time so long stretches between peaks are still represented.
            step = len(available) / float(remaining_quota) if available else 0
            fill = (
                [available[min(len(available) - 1, int(i * step + rng.random() * step))] for i in range(remaining_quota)]
                if len(available) > remaining_quota
                else available
            )
            for item in fill:
                picked[id(item)] = item
            if with_logs:
                log_info(f"已补充时间分散样本 {len(fill)} 条")

        final_samples = sorted(picked.values(), key=lambda item: item["appear_time"])
        if with_logs:
            log_success(f"样本整理完成：从 {total_count} 条弹幕中选取 {len(final_samples)} 条")
        return "\n".join(AIAnalyzer._sample_line(item) for item in final_samples), peak_danmaku

    @staticmethod
    def video_header(video_info: dict[str, Any], *, with_stats: bool = True) -> str:
        lines = [
            f"标题：{video_info.get('title', '')}",
            f"UP主：{video_info.get('author', '')}",
            f"发布时间：{video_info.get('publish_time', '')}",
            f"分区：{video_info.get('type', '')}",
            f"时长：{video_info.get('duration', '')}",
            f"标签：{', '.join(video_info.get('tags') or [])}",
        ]
        description = " ".join(str(video_info.get("description") or "").split())
        if description and description != "-":
            lines.append(f"简介：{description[:300]}")
        if with_stats:
            lines.append(f"播放量：{video_info.get('view_count', 0)}")
            lines.append(f"累计弹幕量：{video_info.get('danmaku_count', 0)}")
        return "\n".join(lines)

    @staticmethod
    def build_content_prompt(
        video_info: dict[str, Any],
        danmaku_samples: str,
        peak_danmaku: list[str],
        digest: str = "",
    ) -> str:
        peaks = "\n".join(peak_danmaku) or "（无明显高峰）"
        return f"""分析一个B站视频的弹幕数据并生成洞察报告。

视频信息：
{AIAnalyzer.video_header(video_info)}

数据摘要（程序统计，可直接引用）：
{digest or '（无）'}

高峰片段弹幕：
{peaks}

弹幕样本（按时间顺序，[mm:ss] 为视频内时间）：
{danmaku_samples}

{EVIDENCE_RULES}

请只返回一个JSON对象，字段如下：
{{
  "content_summary": "基于弹幕反映推测视频的内容与结构",
  "audience_response": "观众对视频内容的整体评价分析，区分认可、质疑与玩梗",
  "interaction_patterns": "观众互动方式和参与度的变化，结合高峰时间解释集中互动的原因",
  "key_moments": [{{"time": "mm:ss", "event": "这个时间点发生了什么", "evidence": "代表弹幕或数据"}}],
  "hot_topics": ["观众讨论最多的话题"],
  "suggestions": ["基于弹幕中观众的真实反应，对内容或作者的可执行建议"]
}}"""

    @staticmethod
    def prepare_content_request(
        video_info: dict[str, Any],
        danmaku_list: list[dict[str, Any]],
        time_density: list[dict[str, Any]],
        analysis_options: dict[str, Any] | None = None,
        *,
        with_logs: bool = True,
        char_budget: int | None = None,
    ) -> dict[str, Any]:
        video_duration = duration_seconds(video_info, danmaku_list)
        normalized_options = AIAnalyzer.normalize_sample_options(
            analysis_options,
            max_samples_key="content_max_samples",
        )
        danmaku_samples, peak_danmaku = AIAnalyzer.sample_danmaku(
            danmaku_list,
            time_density,
            video_duration,
            max_samples=normalized_options["max_samples"],
            analysis_options=normalized_options,
            with_logs=with_logs,
        )
        if char_budget is not None:
            danmaku_samples = fit_lines(danmaku_samples, max(8000, char_budget - 8000), "弹幕样本")
        digest = prompt_digest(danmaku_list, video_info, analyze_word_frequency([item.get("text") or "" for item in danmaku_list], 30))
        prompt = AIAnalyzer.build_content_prompt(video_info, danmaku_samples, peak_danmaku, digest)
        sample_count = len([line for line in danmaku_samples.splitlines() if line.startswith("[")])
        return {
            "prompt": prompt,
            "sample_mode": normalized_options["sample_mode"],
            "sample_count": sample_count,
            "peak_count": len(peak_danmaku),
            "sample_options": normalized_options,
        }

    @staticmethod
    def analyze_content(
        video_info: dict[str, Any],
        danmaku_list: list[dict[str, Any]],
        time_density: list[dict[str, Any]],
        analysis_options: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        log_info("阶段 1/4：准备内容分析数据")
        log_info(f"已读取 {len(danmaku_list)} 条弹幕，正在统计互动分布")
        request_bundle = AIAnalyzer.prepare_content_request(
            video_info,
            danmaku_list,
            time_density,
            analysis_options=analysis_options,
            with_logs=True,
            char_budget=get_prompt_char_budget(),
        )
        log_info("阶段 3/4：组织视频信息、数据摘要和弹幕样本")
        log_success("分析材料已整理完成")
        log_api("阶段 4/4：正在提交文本分析任务...")
        result = LLMClient().chat_json(request_bundle["prompt"])
        if result:
            log_success("弹幕分析报告已生成")
        return result
