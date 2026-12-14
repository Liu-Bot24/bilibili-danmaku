from __future__ import annotations

from typing import Any

from config import get_prompt_char_budget
from danmaku_backend.analysis.ai_analyzer import EVIDENCE_RULES, AIAnalyzer
from danmaku_backend.analysis.llm_client import LLMClient
from danmaku_backend.analysis.prompt_material import fit_lines, split_budget
from danmaku_backend.analysis.signals import duration_seconds, prompt_digest
from danmaku_backend.services.artifacts import default_store
from logger import log_api, log_success, log_info


class DeepAnalysis:
    @staticmethod
    def build_deep_prompt(
        video_info: dict[str, Any],
        subtitle_content: str,
        danmaku_samples: str,
        peak_danmaku: list[str],
        digest: str = "",
    ) -> str:
        peaks = "\n".join(peak_danmaku) or "（无明显高峰）"
        return f"""分析一个B站视频的字幕和弹幕数据。字幕代表视频讲了什么，弹幕代表观众在对应时间的即时反应；请把两者按时间对齐后再判断。

视频信息：
{AIAnalyzer.video_header(video_info)}

数据摘要（程序统计，可直接引用）：
{digest or '（无）'}

字幕内容（[mm:ss] 为视频内时间；没有时间标记的字幕只能按顺序理解）：
{subtitle_content}

高峰片段弹幕：
{peaks}

弹幕样本（按时间顺序）：
{danmaku_samples}

{EVIDENCE_RULES}
5. 商业属性只在字幕或弹幕中有明确信号（口播、商品、链接、品牌）时才下结论，否则写明“未发现明确商业合作信号”。

请只返回一个扁平JSON对象：
{{
  "structure_time": "视频时间轴梳理（mm:ss，标注关键内容与转场）",
  "structure_analysis": "叙事节奏、转场衔接及情绪调动的分析",
  "commercial_value": "商业属性分析（引用关键对话）及广告呈现方式",
  "creative_highlights": "创意亮点、元素运用及独特性分析",
  "key_moments": ["mm:ss 关键时刻：字幕内容 + 弹幕反应"],
  "emotional_response": "用户情绪反应分析（引用典型弹幕）",
  "focus_points": "用户关注重点分析（结合互动数据）",
  "strategy": "目标受众、内容策略与传达效果分析",
  "communication": "传播亮点、用户反馈及传播潜力分析"
}}"""

    @staticmethod
    def prepare_deep_request(
        video_info: dict[str, Any],
        subtitle_content: str,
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
            max_samples_key="deep_max_samples",
        )
        danmaku_samples, peak_danmaku = AIAnalyzer.sample_danmaku(
            danmaku_list,
            time_density,
            video_duration,
            max_samples=normalized_options["max_samples"],
            analysis_options=normalized_options,
            with_logs=with_logs,
        )
        budget = split_budget(char_budget, {"subtitle": 0.55, "danmaku": 0.45})
        prompt = DeepAnalysis.build_deep_prompt(
            video_info,
            fit_lines(subtitle_content, budget["subtitle"], "字幕"),
            fit_lines(danmaku_samples, budget["danmaku"], "弹幕样本"),
            peak_danmaku,
            prompt_digest(danmaku_list, video_info),
        )
        sample_count = len([line for line in danmaku_samples.splitlines() if line.startswith("[")])
        return {
            "prompt": prompt,
            "sample_mode": normalized_options["sample_mode"],
            "sample_count": sample_count,
            "peak_count": len(peak_danmaku),
            "sample_options": normalized_options,
        }

    @staticmethod
    def analyze_subtitle_and_danmaku(
        video_info: dict[str, Any],
        subtitle_content: str,
        danmaku_list: list[dict[str, Any]],
        time_density: list[dict[str, Any]],
        analysis_options: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        log_info("阶段 1/4：准备深度分析数据")
        log_info("正在读取字幕文本并整理视频信息")
        log_info(f"已读取 {len(danmaku_list)} 条弹幕，正在统计互动分布")
        request_bundle = DeepAnalysis.prepare_deep_request(
            video_info,
            subtitle_content,
            danmaku_list,
            time_density,
            analysis_options=analysis_options,
            with_logs=True,
            char_budget=get_prompt_char_budget(),
        )
        log_info("阶段 3/4：按时间合并字幕文本和弹幕样本")
        log_success("深度分析材料已整理完成")
        log_api("阶段 4/4：正在提交字幕与弹幕文本分析任务...")
        result = LLMClient().chat_json(request_bundle["prompt"])
        if result:
            log_success("深度分析完成，报告已生成")
        return result

    @staticmethod
    def save_subtitle(file, bvid: str, analysis_id: str | None = None):
        return default_store.save_subtitle(file, bvid, analysis_id)
