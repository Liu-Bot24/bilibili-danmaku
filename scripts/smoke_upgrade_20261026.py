"""Smoke checks for the 2026-10-26 upgrade: signals, prompts, ops access, SEO and assets."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


def assert_true(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def configure(root: Path) -> None:
    state = root / ".state"
    os.environ.update(
        BILI_DANMAKU_PROJECT_ROOT=str(root),
        BILI_DANMAKU_STATE_DIR=str(state),
        BILI_DANMAKU_STATE_DB=str(state / "state.sqlite3"),
        BILI_DANMAKU_OPS_CACHE_FILE=str(state / "ops_dashboard_cache.json"),
        BILI_DANMAKU_LOG_FILE=str(root / "app.log"),
        BILI_DANMAKU_REPORT_DIR=str(root / "reports"),
        BILI_DANMAKU_DOWNLOAD_DIR=str(root / "downloads"),
        BILI_DANMAKU_SUBTITLE_DIR=str(root / "subtitles"),
        BILI_DANMAKU_COMMENT_DIR=str(root / "comments"),
        BILI_DANMAKU_ACCESS_LOG_FILE=str(root / "access.log"),
        BILI_DANMAKU_EN_ACCESS_LOG_FILE=str(root / "access-en.log"),
        BILI_DANMAKU_SECRET_FILE=str(root / "secrets.json"),
        BILI_DANMAKU_OPS_ALLOW_IPS="",
    )
    import hashlib
    salt = b"0123456789abcdef"
    digest = hashlib.pbkdf2_hmac("sha256", b"135790", salt, 1000).hex()
    (root / "secrets.json").write_text(json.dumps({
        "BILI_DANMAKU_APP_TOKEN": "operator-secret",
        "BILI_DANMAKU_OPS_PASSCODE_HASH": f"pbkdf2_sha256$1000${salt.hex()}${digest}",
    }), encoding="utf-8")


def check_signals() -> None:
    from danmaku_backend.analysis.signals import date_density, find_peaks, normalize_phrase, repeated_phrases

    danmaku = [{"text": "前方高能", "appear_time": 100 + i * 0.1, "send_time": "2026-10-01 12:00:00"} for i in range(40)]
    danmaku += [{"text": "前方高能", "appear_time": 103, "send_time": "2026-10-02 12:00:00"} for _ in range(20)]
    danmaku += [{"text": f"普通{i}", "appear_time": i * 6, "send_time": "2026-10-03 12:00:00"} for i in range(100)]
    peaks = find_peaks(danmaku, 600)
    starts = [peak["start"] for peak in peaks]
    assert_true(peaks and all(abs(a - b) > 2 * 6 for a in starts for b in starts if a != b), "peaks must be separated windows")
    assert_true(normalize_phrase("哈哈哈哈哈哈") == normalize_phrase("哈哈哈哈") == "哈哈哈", "laughter variants should fold")
    assert_true(normalize_phrase("？？？") == normalize_phrase("???"), "full-width and half-width marks should fold")
    assert_true(repeated_phrases(danmaku)[0]["count"] == 60, "repeated phrase count")
    density = date_density(danmaku, "2026-10-01 08:00:00")
    assert_true(density["mode"] == "day" and len(density["points"]) == 3, "date density by day")
    month = date_density([{"send_time": "2026-01-02 00:00:00"}, {"send_time": "2026-06-02 00:00:00"}], "2026-01-01 00:00:00")
    assert_true(month["mode"] == "month", "long spans group by month")


def check_prompt_materials(root: Path) -> None:
    from danmaku_backend.analysis.ai_analyzer import AIAnalyzer
    from danmaku_backend.analysis.prompt_material import compact_comments, fit_lines

    txt = root / "sample.txt"
    txt.write_text("[01:05] 第一条\n[100:07] 很长视频\n[02:00] 带换行\n的弹幕\n", encoding="utf-8")
    parsed = AIAnalyzer.parse_danmaku_txt(str(txt))
    assert_true(parsed is not None and len(parsed) == 3, "multi-line danmaku must not break parsing")
    assert_true(parsed[1]["appear_time"] == 6007, "minutes above 99 keep their seconds")
    assert_true(parsed[2]["text"] == "带换行 的弹幕", "continuation lines join the previous danmaku")

    export = {
        "summary": {"rootCommentCount": 2, "nestedReplyCount": 1},
        "threads": [
            {"rootComment": {"text": "低赞", "likeCount": 1, "authorName": "someone", "commentId": "1"}, "replies": []},
            {"rootComment": {"text": "高赞", "likeCount": 99, "authorName": "someone"},
             "replies": [{"text": "UP 回复", "likeCount": 3, "isVideoOwner": True}]},
        ],
    }
    text = compact_comments(export)
    assert_true(text.index("高赞") < text.index("低赞"), "comments ordered by likes")
    assert_true("someone" not in text and "UP主" in text, "names dropped, owner replies marked")
    long_text = "\n".join(f"[{i // 60:02d}:{i % 60:02d}] line {i}" for i in range(2000))
    fitted = fit_lines(long_text, 5000, "字幕")
    assert_true(len(fitted) <= 5200 and "line 0" in fitted and "line 19" in fitted.splitlines()[-1], "thinning keeps the whole timeline")


def check_srt(root: Path) -> None:
    from danmaku_backend.services.artifacts import ArtifactStore

    srt = "1\n00:01:05,000 --> 00:01:07,000\n你好\n\n2\n01:00:00,500 --> 01:00:02,000\n<i>再见</i>\n"
    cleaned = ArtifactStore._clean_srt_content(srt.encode("utf-8"))
    assert_true(cleaned == "[01:05] 你好\n[60:00] 再见\n", f"SRT keeps cue start times: {cleaned!r}")


def check_dashboard_never_waits(app_module, client, outsider: dict[str, str], built: dict) -> None:
    """Web requests only read what the builder saved; this test plays the builder with run_pending()."""
    import time
    from danmaku_backend.services import analytics, ops_builder

    def queued() -> int:
        return len(list(ops_builder.QUEUE_DIR.glob("*.json")))

    viewer = outsider["X-Forwarded-For"]
    window = analytics._date_keys_for_range(None, None, 30)
    earlier = analytics._previous_date_keys(window)
    earlier_copy = {**built, "meta": {**built["meta"], "days": 30, "range_start": earlier[0], "range_end": earlier[-1]}}
    saved = json.loads(analytics.OPS_DASHBOARD_CACHE_FILE.read_text(encoding="utf-8"))
    saved[analytics._dashboard_cache_key(earlier, "all", viewer)] = {"cached_at": time.time() - 3 * 86400, "data": earlier_copy}
    analytics._write_state_json(analytics.OPS_DASHBOARD_CACHE_FILE, saved)
    shown, fresh = app_module.cached_ops_dashboard(30, None, None, "all", viewer)
    assert_true(shown == earlier_copy and not fresh, "a rolling window shows its newest earlier copy instead of waiting")
    assert_true(app_module.cached_ops_dashboard(30, None, None, "all", "2001:db8::7")[0] == earlier_copy,
                "the same window from another viewer address borrows the copy too")
    assert_true(app_module.cached_ops_dashboard(30, None, None, "all", None)[0] is None,
                "a view without viewer exclusion never borrows one with it")
    assert_true(app_module.cached_ops_dashboard(30, None, None, "cn", viewer)[0] is None, "another site never borrows the copy")
    assert_true(app_module.cached_ops_dashboard(30, window[0], window[-1], "all", viewer)[0] is None,
                "explicit dates never borrow another range")
    served = client.get("/api/v2/dashboard-data?days=30", headers=outsider).get_json()["data"]["meta"]
    assert_true(served["refreshing"] and served["range_end"] == earlier[-1], "the earlier copy is served marked as refreshing")
    assert_true(queued() == 1, "serving an earlier copy queues one build of the current window")
    client.get("/api/v2/dashboard-data?days=30", headers=outsider)
    client.get("/api/v2/dashboard-journeys?days=30", headers=outsider)
    assert_true(queued() == 1, "repeated requests for a view share one queued build")
    # Each request of a page reaches nginx through another CDN node; the viewer stays the same.
    client.get("/api/v2/dashboard-data?days=30", headers={**outsider, "X-Real-IP": "2001:db8::61"})
    client.get("/api/v2/dashboard-journeys?days=30", headers={**outsider, "X-Real-IP": "2001:db8::62"})
    assert_true(queued() == 1, "requests arriving through other CDN nodes are still the same view")
    assert_true(ops_builder.run_pending() == 1 and queued() == 0, "the builder builds the queued view")
    current = client.get("/api/v2/dashboard-data?days=30", headers=outsider).get_json()["data"]["meta"]
    assert_true(current["refreshing"] is False and current["range_end"] == window[-1], "the next poll gets today's window")
    assert_true(client.get("/api/v2/dashboard-journeys?days=30", headers=outsider).status_code == 200, "paths were built with it")

    busy = client.get("/api/v2/dashboard-data?days=14", headers=outsider)
    assert_true(busy.status_code == 202 and busy.get_json()["error"]["code"] == "BUILDING",
                "a view nobody has built answers 202 instead of holding the request")
    ops_builder.run_pending()
    ready = client.get("/api/v2/dashboard-data?days=14", headers=outsider)
    assert_true(ready.status_code == 200 and ready.get_json()["data"]["meta"]["refreshing"] is False,
                "the next poll gets the finished build")
    again = client.get("/api/v2/dashboard-data?days=14&refresh=1", headers=outsider)
    assert_true(again.get_json()["data"]["meta"]["refreshing"] is False and queued() == 0,
                "refreshing a view built under a minute ago serves it as it is")

    scope = {"days": "21", "start_date": None, "end_date": None, "site_filter": "all", "viewer_ip": viewer}
    assert_true(client.get("/api/v2/dashboard-data?days=21", headers=outsider).status_code == 202, "a new view is queued")
    job_file = ops_builder.QUEUE_DIR / f"{ops_builder._job_id(scope)}.json"
    job = json.loads(job_file.read_text(encoding="utf-8"))
    job_file.write_text(json.dumps({**job, "attempts": ops_builder.MAX_ATTEMPTS}), encoding="utf-8")
    ops_builder.run_pending()
    failed = client.get("/api/v2/dashboard-data?days=21", headers=outsider)
    assert_true(failed.status_code == 500 and failed.get_json()["error"]["code"] == "BUILD_FAILED" and queued() == 0,
                "a view the builder gave up on reports the failure and is not queued again at once")


def check_web(root: Path) -> None:
    import app as app_module
    from danmaku_backend.services.database import ensure_state_db
    from danmaku_backend.services.reports import default_report_store

    ensure_state_db(app_module.STATE_DB_PATH)
    client = app_module.app.test_client()
    # As in production: nginx reports a CDN node as its peer, the CDN reports the visitor.
    outsider = {"X-Real-IP": "2001:db8::60", "X-Forwarded-For": "2001:db8::9"}

    page = client.get("/dashboard", headers=outsider)
    assert_true(page.status_code == 200 and b"dashboard/login" in page.data, "ops shows the login form to outsiders")
    assert_true(client.get("/api/v2/dashboard-data", headers=outsider).status_code == 401, "ops API needs auth")
    claimed_local = {"X-Real-IP": "2001:db8::60", "X-Forwarded-For": "127.0.0.1"}
    assert_true(client.get("/api/v2/dashboard-data", headers=claimed_local).status_code == 401,
                "a client-supplied address never passes for the allowed loopback address")
    wrong = client.post("/dashboard/login", data={"token": "nope"}, headers={**outsider, "Origin": "http://localhost"})
    assert_true(wrong.status_code == 403, "wrong ops token is rejected")
    assert_true(client.get("/api/v2/dashboard-journeys", headers=outsider).status_code == 401, "journey API needs auth")
    near = client.post("/dashboard/login", data={"token": "135791"}, headers={**outsider, "Origin": "http://localhost"})
    assert_true(near.status_code == 403, "a wrong passcode is rejected")
    login = client.post("/dashboard/login", data={"token": "135790"}, headers={**outsider, "Origin": "http://localhost"})
    assert_true(login.status_code == 303 and "danmu_ops_session" in login.headers.get("Set-Cookie", ""), "passcode login sets a session")
    assert_true(b"/api/v2/dashboard-data" in client.get("/dashboard", headers=outsider).data, "session opens the dashboard")
    from danmaku_backend.services import ops_builder
    ops_builder.START_BUILDER = False
    app_module.OPS_DASHBOARD_WAIT_SECONDS = 0.2
    waiting = client.get("/api/v2/dashboard-journeys?days=7", headers=outsider)
    assert_true(waiting.status_code == 202 and waiting.get_json()["error"]["code"] == "BUILDING",
                "paths nobody has built answer 202 and queue a build")
    assert_true(ops_builder.run_pending() == 1, "the builder builds the queued view")
    journeys = client.get("/api/v2/dashboard-journeys?days=7", headers=outsider)
    assert_true(journeys.status_code == 200 and "sankey" in journeys.get_json()["data"], "journey API returns paths")
    assert_true(client.get("/api/v2/dashboard-journeys/cn/" + "0" * 32, headers=outsider).status_code == 404, "unknown visit is 404")
    everyone = client.get("/api/v2/dashboard-journeys?days=7", headers=outsider).get_json()["data"]["visits_matched"]
    failed_only = client.get("/api/v2/dashboard-journeys?days=7&kind=failed", headers=outsider).get_json()["data"]["visits_matched"]
    assert_true(failed_only <= everyone, "a visit filter only narrows the cached path build")
    built = client.get("/api/v2/dashboard-data?days=7", headers=outsider).get_json()["data"]
    cached, fresh = app_module.cached_ops_dashboard(7, None, None, "all", outsider["X-Forwarded-For"])
    assert_true(built["meta"]["refreshing"] is False and fresh and cached["meta"]["generated_at"] == built["meta"]["generated_at"],
                "a dashboard the builder saved is served as it is")
    check_dashboard_never_waits(app_module, client, outsider, built)
    token_client = app_module.app.test_client()
    by_token = token_client.post("/dashboard/login", data={"token": "operator-secret"}, headers={**outsider, "Origin": "http://localhost"})
    assert_true(by_token.status_code == 303, "operator token still opens the dashboard")

    client.get("/")
    assert_true(client.get("/logs").status_code == 400, "process-wide log stream is closed")
    bot = client.post("/download", data={"bvid": "BV1xx411c7mD"},
                      headers={"User-Agent": "Mozilla/5.0 (compatible; Googlebot/2.1)", "Origin": "http://localhost"})
    assert_true(bot.status_code == 403, "crawlers cannot trigger parsing")

    home = client.get("/").get_data(as_text=True)
    assert_true("fonts.googleapis.com" not in home and "cdn.jsdelivr.net" not in home, "no third-party fonts or CDN scripts")
    script_path = home.split('src="/assets/', 1)[1].split('"', 1)[0]
    script = client.get("/assets/" + script_path)
    assert_true("immutable" in script.headers.get("Cache-Control", ""), "versioned app script is immutable")
    english = client.get("/", headers={"Host": "en.danmu.liu-qi.cn"}).get_data(as_text=True)
    en_path = english.split('src="/assets/', 1)[1].split('"', 1)[0]
    assert_true(en_path.startswith("app.en.js"), "English page loads the English script")
    en_script = client.get("/assets/" + en_path, headers={"Host": "en.danmu.liu-qi.cn"}).get_data(as_text=True)
    assert_true("Download failed: " in en_script and "下载失败：" not in en_script, "English script reuses the UI replacements")

    snapshot = {"video_info": {"title": "示例视频", "author": "UP"}, "charts": {}}
    report = default_report_store.save_report(bvid="BV1xx411c7mD", snapshot=snapshot, content_analysis={"content_summary": "x"})
    ordinary = client.get(f"/result?bvid=BV1xx411c7mD&report={report['report_id']}").get_data(as_text=True)
    assert_true('content="noindex,follow"' in ordinary, "ordinary result pages are noindex")
    default_report_store.promote(report["report_id"])
    showcase = client.get(f"/result?bvid=BV1xx411c7mD&report={report['report_id']}").get_data(as_text=True)
    assert_true('content="index,follow"' in showcase and f"report={report['report_id']}" in showcase, "promoted reports are indexable")
    sitemap = client.get("/sitemap.xml").get_data(as_text=True)
    assert_true(report["report_id"] in sitemap, "promoted reports are listed in the sitemap")

    theme_client = app_module.app.test_client()
    plain = theme_client.get("/").get_data(as_text=True)
    assert_true('data-theme="b"' in plain and "theme-b.css" in plain, "the dark theme is the default")
    assert_true('data-theme="b"' in theme_client.get("/?theme=original").get_data(as_text=True), "visitors cannot switch themes")
    os.environ["BILI_DANMAKU_THEME"] = "original"
    try:
        rollback = theme_client.get("/").get_data(as_text=True)
        assert_true('data-theme="original"' in rollback and "theme-b.css" not in rollback, "BILI_DANMAKU_THEME=original restores the original look")
        os.environ["BILI_DANMAKU_THEME"] = "evil"
        assert_true('data-theme="b"' in theme_client.get("/").get_data(as_text=True), "an unknown setting falls back to the dark theme")
    finally:
        os.environ.pop("BILI_DANMAKU_THEME", None)


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="danmu-upgrade-smoke-") as tmp:
        root = Path(tmp)
        configure(root)
        check_signals()
        check_prompt_materials(root)
        check_srt(root)
        check_web(root)
    print("OK: signals, prompt materials, SRT timing, ops passcode and journeys, crawler guard, assets, SEO showcase, dark theme default verified.")


if __name__ == "__main__":
    main()
