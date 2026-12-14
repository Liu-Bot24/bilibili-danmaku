from __future__ import annotations

import importlib
import os
import tempfile
from pathlib import Path


def assert_true(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


class StubResponse:
    status_code = 200

    def __init__(self, payload: dict):
        self.payload = payload

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict:
        return self.payload


def view_payload(title: str = "缓存测试视频") -> dict:
    return {
        "code": 0,
        "data": {
            "title": title,
            "desc": "测试描述",
            "pubdate": 1_700_000_000,
            "duration": 125,
            "tid": 138,
            "tname": "搞笑",
            "pic": "//example.com/cover.jpg",
            "owner": {"name": "测试作者"},
            "stat": {
                "view": 100,
                "danmaku": 10,
                "like": 20,
                "coin": 5,
                "favorite": 6,
                "share": 2,
            },
            "pages": [{"cid": 123456, "first_frame": "//example.com/frame.jpg"}],
        },
    }


def assert_video_metadata_cache(root: Path) -> None:
    os.environ["BILI_DANMAKU_STATE_DB"] = str(root / "state.sqlite3")

    from danmaku_backend.services import database as database_module
    from danmaku_backend.services import bilibili as bilibili_module

    importlib.reload(database_module)
    bilibili = importlib.reload(bilibili_module)
    calls: list[str] = []

    def fake_get(url: str, **_kwargs):
        if "/finger/spi" in url:
            return StubResponse({"code": 0, "data": {"b_3": "test-buvid3", "b_4": "test-buvid4"}})
        calls.append(url)
        if "/view?" in url:
            return StubResponse(view_payload())
        if "/tags?" in url:
            return StubResponse({"code": 0, "data": [{"tag_name": "测试标签"}]})
        raise AssertionError(f"unexpected URL: {url}")

    bilibili.requests.get = fake_get
    first = bilibili.get_video_info("BV1xx411c7mD")
    second = bilibili.get_video_info("BV1xx411c7mD")
    assert_true(first == second, "cached metadata should preserve the complete payload")
    assert_true(len(calls) == 2, "a repeated metadata lookup should not call Bilibili again")
    assert_true(first and first.get("cid") == 123456, "view metadata should expose the first page CID")

    calls.clear()

    def tag_failure_get(url: str, **_kwargs):
        if "/finger/spi" in url:
            return StubResponse({"code": 0, "data": {"b_3": "test-buvid3", "b_4": "test-buvid4"}})
        calls.append(url)
        if "/view?" in url:
            return StubResponse(view_payload("标签降级测试"))
        raise RuntimeError("tag service unavailable")

    bilibili.requests.get = tag_failure_get
    degraded = bilibili.get_video_info("BV1yy411c7mD")
    assert_true(degraded is not None, "optional tag failure must not fail video metadata")
    assert_true(degraded.get("tags") == [], "optional tag failure should return an empty tag list")
    before_cid_lookup = len(calls)
    assert_true(
        bilibili.get_cid("BV1yy411c7mD", degraded) == 123456,
        "CID should be reused from the view response",
    )
    assert_true(len(calls) == before_cid_lookup, "CID reuse should not make a pagelist request")


def assert_limits_and_analytics() -> None:
    import worker
    from danmaku_backend.services.analytics import API_CATEGORIES

    limits = worker.analysis_kind_limits(
        {
            "max_concurrent_jobs": 3,
            "content_max_concurrent_jobs": 2,
            "deep_max_concurrent_jobs": 1,
            "full_max_concurrent_jobs": 1,
        }
    )
    assert_true(limits["full_analysis"] == 1, "full analysis must have an explicit concurrency limit")
    expected_categories = {
        "comment_upload",
        "comment_analysis",
        "full_analysis",
        "custom_comment",
        "custom_full",
    }
    assert_true(expected_categories <= API_CATEGORIES, "new comment/full APIs must be included in API metrics")


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="production-optimization-smoke-") as tmp:
        assert_video_metadata_cache(Path(tmp))
        assert_limits_and_analytics()
    print("OK: metadata caching, optional tag fallback, CID reuse, full-analysis limits, and analytics categories verified.")


if __name__ == "__main__":
    main()
