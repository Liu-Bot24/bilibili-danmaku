from __future__ import annotations

import re
from collections import Counter
from functools import lru_cache

STOP_WORDS = {
    "的", "了", "是", "都", "在", "吗", "啊", "这", "有", "和", "就", "我", "你", "他", "她", "它", "们",
    "啦", "呢", "吧", "哈哈", "哈哈哈", "什么", "好", "也", "被", "不", "说", "刚刚", "怎么", "还是",
    "现在", "太", "很", "能", "要", "啥", "去", "会", "到", "这个", "那个", "没有", "自己", "这样",
    "那样", "看看",
    # Filler words that dominated real result pages without saying anything about the video.
    "真的", "就是", "觉得", "可以", "还有", "这么", "那么", "不是", "一个", "我们", "你们", "他们",
    "因为", "所以", "但是", "然后", "如果", "已经", "感觉", "知道", "时候", "应该", "可能", "直接",
    "其实", "还是", "只是", "不会", "不要", "一下", "一样", "怎么样", "为什么", "出来", "起来", "这里",
    "那里", "东西", "所有", "没", "有点", "一点", "这是", "还要", "不能", "不了", "好像", "确实",
    "弹幕", "视频", "这种", "这些", "那些",
}
_REPEATED_CHAR_RE = re.compile(r"^(.)\1+$")
_NOISE_RE = re.compile(r"^[\d\W_]+$")


def _keep(word: str) -> bool:
    return (
        len(word) > 1
        and word not in STOP_WORDS
        and not _REPEATED_CHAR_RE.match(word)
        and not _NOISE_RE.match(word)
    )


def analyze_word_frequency(texts: list[str], max_words: int = 150) -> list[dict[str, int | str]]:
    import jieba

    # Counter visits distinct texts in first-occurrence order. This also preserves
    # the first occurrence of every token, including the tie-break in most_common.
    word_freq: Counter[str] = Counter()
    keep = lru_cache(maxsize=512)(_keep)
    for text, copies in Counter(text or "" for text in texts).items():
        for word in jieba.cut(text):
            if keep(word.strip()):
                word_freq[word.lower()] += copies
    return [{"text": word, "value": count} for word, count in word_freq.most_common(max_words)]
