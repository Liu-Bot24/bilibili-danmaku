from __future__ import annotations

import gzip
import json
import os
from pathlib import Path
import sys
import tempfile
import time


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


def assert_true(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def configure_test_paths(root: Path) -> tuple[Path, Path]:
    state_dir = root / ".state"
    access_log = root / "access.log"
    en_access_log = root / "access-en.log"
    os.environ["BILI_DANMAKU_PROJECT_ROOT"] = str(root)
    os.environ["BILI_DANMAKU_STATE_DIR"] = str(state_dir)
    os.environ["BILI_DANMAKU_STATE_DB"] = str(state_dir / "state.sqlite3")
    os.environ["BILI_DANMAKU_LOG_FILE"] = str(root / "app.log")
    os.environ["BILI_DANMAKU_ACCESS_LOG_FILE"] = str(access_log)
    os.environ["BILI_DANMAKU_EN_ACCESS_LOG_FILE"] = str(en_access_log)
    return access_log, en_access_log


def nginx_line(date_value: str, path: str = "/") -> str:
    return (
        f'127.0.0.1 - - [{date_value}:12:00:00 +0800] '
        f'"GET {path} HTTP/1.1" 200 123 "-" "Mozilla/5.0"\n'
    )


def visitor_line(date_value: str, visitor: str, peer: str, path: str = "/") -> str:
    # nginx log_format danmu_client: the visitor's address first, the connection peer appended.
    return (
        f'{visitor} - - [{date_value}:12:00:00 +0800] '
        f'"GET {path} HTTP/1.1" 200 123 "-" "Mozilla/5.0" "{peer}"\n'
    )


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="danmu-p2-smoke-") as tmp:
        root = Path(tmp)
        access_log, en_access_log = configure_test_paths(root)
        access_log.write_text(
            nginx_line("11/Aug/2026", "/old") + nginx_line("12/Aug/2026", "/current")
            + visitor_line("13/Aug/2026", "2001:db8::7", "127.0.0.2", "/first")
            + visitor_line("13/Aug/2026", "2001:db8::7", "127.0.0.3", "/second"),
            encoding="utf-8",
        )
        en_access_log.write_text("", encoding="utf-8")
        with gzip.open(f"{access_log}-20260810.gz", "wt", encoding="utf-8") as file:
            file.write(nginx_line("10/Aug/2026", "/rotated"))
        # Timestamped rotations (used in production since 2026-10-24), plain and gzipped.
        Path(f"{access_log}-20260809-000110").write_text(nginx_line("09/Aug/2026", "/stamped"), encoding="utf-8")
        with gzip.open(f"{access_log}-20260808-223001.gz", "wt", encoding="utf-8") as file:
            file.write(nginx_line("08/Aug/2026", "/stamped-gz"))
        Path(f"{access_log}-backup").write_text(nginx_line("07/Aug/2026", "/not-a-rotation"), encoding="utf-8")

        from danmaku_backend.services import analytics as analytics_module
        from danmaku_backend.services.analytics import _access_log_sources, _iter_access_log
        from danmaku_backend.services.database import ensure_state_db
        import app as app_module

        ensure_state_db(app_module.STATE_DB_PATH)
        worker_lock = app_module.STATE_DB_PATH.parent / "worker.lock"
        worker_lock.write_text(f"{os.getpid()}\n", encoding="utf-8")

        rows = list(_iter_access_log(access_log, {"2026-08-12"}))
        assert_true(len(rows) == 1 and rows[0]["path"] == "/current", "access-log date filtering failed")
        assert_true(rows[0]["ip"] == "127.0.0.1", "a line without the appended peer lost its address")
        # One visitor reaching the origin through two CDN nodes is one address, not two.
        visitor_rows = list(_iter_access_log(access_log, {"2026-08-13"}))
        assert_true(
            [row["path"] for row in visitor_rows] == ["/first", "/second"]
            and {row["ip"] for row in visitor_rows} == {"2001:db8::7"},
            "a log line with the peer appended was not read under the visitor's address",
        )
        sources = _access_log_sources("cn")
        assert_true(any(str(item["path"]).endswith(".gz") for item in sources), "rotated gzip log was not discovered")
        names = {Path(item["path"]).name for item in sources}
        assert_true(
            f"{access_log.name}-20260809-000110" in names and f"{access_log.name}-20260808-223001.gz" in names,
            "timestamped rotated logs were not discovered",
        )
        assert_true(f"{access_log.name}-backup" not in names, "a non-rotation file was read as a log")

        date_keys = analytics_module._date_keys_for_range(None, None, 1)
        cache_key = (
            f"{analytics_module.OPS_DASHBOARD_CACHE_SCHEMA}:{date_keys[0]}:{date_keys[-1]}:"
            "exclude:none:site:all"
        )
        analytics_module.OPS_DASHBOARD_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
        analytics_module.OPS_DASHBOARD_CACHE_FILE.write_text(
            json.dumps({cache_key: {"cached_at": time.time(), "data": {"marker": "recent"}}}),
            encoding="utf-8",
        )
        original_builder = analytics_module._dashboard_metrics_for_dates
        analytics_module._dashboard_metrics_for_dates = lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("a repeated forced refresh should reuse the recent shared cache")
        )
        try:
            cached_dashboard = analytics_module.build_ops_dashboard(days=1, force_refresh=True)
        finally:
            analytics_module._dashboard_metrics_for_dates = original_builder
        assert_true(cached_dashboard.get("marker") == "recent", "forced-refresh cooldown did not reuse cache")

        client = app_module.app.test_client()
        home = client.get("/", headers={"Host": "danmu.liu-qi.cn"})
        result = client.get("/result?bvid=invalid", headers={"Host": "danmu.liu-qi.cn"})
        en_sitemap = client.get("/sitemap-google.xml", headers={"Host": "en.danmu.liu-qi.cn"})
        health = client.get("/health", headers={"Host": "danmu.liu-qi.cn"})

        home_html = home.get_data(as_text=True)
        result_html = result.get_data(as_text=True)
        assert_true("d3-5.16.0" not in home_html, "home page should not preload result chart libraries")
        assert_true("d3-5.16.0" in result_html, "result page should load chart libraries")
        assert_true('meta name="robots" content="noindex,follow"' in result_html, "invalid result should be noindex")
        assert_true(result.headers.get("X-Robots-Tag") == "noindex, follow", "invalid result needs X-Robots-Tag")
        assert_true(en_sitemap.status_code == 200, "English secondary sitemap should resolve")
        assert_true("https://en.danmu.liu-qi.cn/" in en_sitemap.get_data(as_text=True), "English sitemap must use English URLs")
        assert_true(health.status_code == 200, "deep health check should keep the web service available")
        health_data = health.get_json()
        assert_true(set(health_data["checks"]) == {"database", "worker", "storage", "memory", "swap"}, "health checks are incomplete")

        ops_html = (Path(app_module.app.template_folder or "templates") / "ops_dashboard.html").read_text(encoding="utf-8")
        index_html = (Path(app_module.app.static_folder) / "app" / "app.js").read_text(encoding="utf-8")
        assert_true("scheduleDashboardPrefetch" not in ops_html, "ops dashboard must not prefetch expensive ranges")
        assert_true("orientationchange" in index_html and "visualViewport" in index_html, "chart viewport resize hooks are incomplete")

    print("OK: P2 SEO, asset loading, access-log rotation, dashboard loading, health, and resize checks passed.")


if __name__ == "__main__":
    main()
