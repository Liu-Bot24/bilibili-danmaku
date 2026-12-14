from __future__ import annotations

import io
import json
import os
import sqlite3
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


def assert_true(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


class UploadStub:
    def __init__(self, filename: str, content: str | bytes):
        self.filename = filename
        if isinstance(content, str):
            content = content.encode("utf-8")
        self.stream = io.BytesIO(content)

    def read(self) -> bytes:
        return self.stream.read()


def prepare_env(root: Path) -> None:
    os.environ["BILI_DANMAKU_PROJECT_ROOT"] = str(root)
    os.environ["BILI_DANMAKU_DOWNLOAD_DIR"] = str(root / "downloads")
    os.environ["BILI_DANMAKU_SUBTITLE_DIR"] = str(root / "subtitles")
    os.environ["BILI_DANMAKU_STATE_DIR"] = str(root / ".state")
    os.environ["BILI_DANMAKU_STATE_DB"] = str(root / ".state" / "state.sqlite3")
    os.environ["BILI_DANMAKU_JOB_DIR"] = str(root / ".jobs")
    os.environ["BILI_DANMAKU_LOG_FILE"] = str(root / "app.log")
    os.environ["BILI_DANMAKU_SECRET_FILE"] = str(root / "secrets.json")
    os.environ["BILI_DANMAKU_MODEL_CONFIG_FILE"] = str(root / "model_config.json")
    (root / "secrets.json").write_text(
        json.dumps({"BILI_DANMAKU_APP_TOKEN": "operator-secret"}, ensure_ascii=False),
        encoding="utf-8",
    )
    (root / "model_config.json").write_text(
        json.dumps(
            {
                "active_provider": "missing-provider",
                "fallback_order": ["example-openai-compatible"],
                "analysis": {"max_concurrent_jobs": 1},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )


def assert_old_artifact_schema_migrates(root: Path) -> None:
    from danmaku_backend.services.artifacts import ArtifactStore
    from danmaku_backend.services.database import ensure_state_db

    db_path = root / ".state" / "legacy-artifacts.sqlite3"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(str(db_path)) as conn:
        conn.executescript(
            """
            CREATE TABLE state_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE artifact_records (
                analysis_id TEXT PRIMARY KEY,
                bvid TEXT NOT NULL,
                csv_filename TEXT,
                txt_filename TEXT,
                subtitle_filename TEXT,
                subtitle_original_filename TEXT,
                count INTEGER,
                created_at TEXT NOT NULL,
                updated_at TEXT,
                data_json TEXT NOT NULL
            );
            """
        )

    ensure_state_db(db_path)
    with sqlite3.connect(str(db_path)) as conn:
        row = conn.execute("PRAGMA table_info(artifact_records)").fetchall()[-1]
        assert_true(row[1] == "data_json" and row[3] == 0, "data_json should be nullable after migration")

    store = ArtifactStore(root / "downloads", root / "subtitles", db_path)
    record = store.save_danmaku_files(
        "BV1xx411c7mD",
        [
            {
                "text": "hello",
                "appear_time": 1,
                "send_time": "2026-04-21 10:00:00",
                "type": "scroll",
                "size": 25,
                "color": "#ffffff",
                "sender": "user",
            }
        ],
    )
    assert_true(store.latest_danmaku_txt("BV1xx411c7mD", record.analysis_id) is not None, "saved TXT should be indexed")
    assert_true(record.csv_filename.startswith("CSV/"), "CSV exports should be stored under downloads/CSV")
    assert_true(record.txt_filename.startswith("TXT/"), "TXT exports should be stored under downloads/TXT")
    assert_true((root / "downloads" / record.csv_filename).exists(), "CSV export should exist in CSV subdirectory")
    assert_true((root / "downloads" / record.txt_filename).exists(), "TXT export should exist in TXT subdirectory")
    assert_true(
        store.resolve_download_path(Path(record.csv_filename).name).exists(),
        "legacy flat CSV download links should resolve to CSV subdirectory",
    )
    assert_true(
        store.resolve_download_path(Path(record.txt_filename).name).exists(),
        "legacy flat TXT download links should resolve to TXT subdirectory",
    )

    md_subtitle = store.save_subtitle(
        UploadStub("outline.md", "# 开场\n\n这是 Markdown 字幕"),
        "BV1xx411c7mD",
        record.analysis_id,
    )
    assert_true(md_subtitle.read_text(encoding="utf-8") == "# 开场\n\n这是 Markdown 字幕", "MD subtitle should be accepted")

    srt_subtitle = store.save_subtitle(
        UploadStub(
            "captions.srt",
            """1
00:00:01,000 --> 00:00:03,000
<i>Hello &amp; welcome</i>

2
00:00:04,000 --> 00:00:05,500
Second line
continues here
""",
        ),
        "BV1xx411c7mD",
        record.analysis_id,
    )
    cleaned_srt = srt_subtitle.read_text(encoding="utf-8")
    assert_true("00:00:01" not in cleaned_srt and "1\n" not in cleaned_srt, "SRT timing metadata should be removed")
    assert_true("Hello & welcome" in cleaned_srt, "SRT HTML entities should be decoded")
    assert_true("Second line continues here" in cleaned_srt, "multi-line SRT cues should be joined")

    try:
        store.save_subtitle(UploadStub("captions.ass", "unsupported"), "BV1xx411c7mD", record.analysis_id)
    except ValueError:
        pass
    else:
        raise AssertionError("unsupported subtitle extensions should be rejected")

    orphan_download = root / "downloads" / "TXT" / "danmaku_BV1xx411c7mD_20000101_000000_orphan.txt"
    orphan_download.parent.mkdir(parents=True, exist_ok=True)
    orphan_download.write_text("orphan", encoding="utf-8")
    recent_download = root / "downloads" / "CSV" / "danmaku_BV1xx411c7mD_recent.csv"
    recent_download.parent.mkdir(parents=True, exist_ok=True)
    recent_download.write_text("recent", encoding="utf-8")
    orphan_subtitle = root / "subtitles" / "subtitle_BV1xx411c7mD_20000101_000000_orphan.txt"
    orphan_subtitle.write_text("orphan", encoding="utf-8")
    stale_tmp = root / "downloads" / ".tmp-old"
    stale_tmp.write_text("tmp", encoding="utf-8")
    old_time = datetime.now().timestamp() - 10_000
    os.utime(orphan_download, (old_time, old_time))
    os.utime(orphan_subtitle, (old_time, old_time))
    os.utime(stale_tmp, (old_time, old_time))
    cleanup = store.cleanup(retention_seconds=1)
    assert_true(
        cleanup["deleted_files"] >= 2
        and not orphan_download.exists()
        and recent_download.exists()
        and not orphan_subtitle.exists()
        and not stale_tmp.exists(),
        "expired exports and internal artifacts should be cleaned while recent exports remain",
    )


def assert_job_lease_rules(root: Path) -> None:
    from danmaku_backend.services.database import connect_state_db
    from danmaku_backend.services.jobs import JobStore

    store = JobStore(root / ".jobs", root / ".state" / "jobs.sqlite3")
    queued = store.create("content_analysis", {"bvid": "BV1xx411c7mD", "analysis_id": None})
    job = store.claim_next(1, owner_id="smoke", lease_seconds=3600)
    assert_true(job and job["job_id"] == queued["job_id"], "queued job should be claimed")

    future_lease = (datetime.now().astimezone() + timedelta(hours=1)).isoformat(timespec="seconds")
    old_start = (datetime.now().astimezone() - timedelta(hours=2)).isoformat(timespec="seconds")
    with connect_state_db(store.db_path) as conn:
        conn.execute(
            "UPDATE jobs SET started_at = ?, updated_at = ?, lease_expires_at = ? WHERE job_id = ?",
            (old_start, datetime.now().astimezone().isoformat(timespec="seconds"), future_lease, job["job_id"]),
        )
    assert_true(store.recover_stale_running(60) == 0, "active lease should not be recovered as stale")
    assert_true(not store.add_event(job["job_id"], "info", "wrong lease", lease_token="wrong"), "wrong lease must not write events")
    assert_true(
        store.add_event(job["job_id"], "info", "right lease", lease_token=job["lease_token"]),
        "current lease should write events",
    )

    expired_lease = (datetime.now().astimezone() - timedelta(seconds=5)).isoformat(timespec="seconds")
    with connect_state_db(store.db_path) as conn:
        conn.execute("UPDATE jobs SET lease_expires_at = ? WHERE job_id = ?", (expired_lease, job["job_id"]))
    assert_true(store.recover_stale_running(60) == 1, "expired lease should be recovered")
    assert_true(not store.add_event(job["job_id"], "info", "after recovery", lease_token=job["lease_token"]), "expired lease must not write events")


def assert_web_auth_contract() -> None:
    from app import app
    from danmaku_backend.services.database import connect_state_db
    from danmaku_backend.services.jobs import default_job_store
    from danmaku_backend.settings import STATE_DB_PATH

    anonymous = app.test_client()
    protected = anonymous.post("/api/v2/maintenance/cleanup")
    assert_true(protected.status_code == 403, "maintenance cleanup should require operator token")

    page = anonymous.get("/")
    html = page.get_data(as_text=True)
    assert_true("operator-secret" not in html, "operator token must not be rendered in public HTML")
    script_url = html.split('src="/assets/', 1)[1].split('"', 1)[0]
    script = anonymous.get("/assets/" + script_url).get_data(as_text=True)
    assert_true("X-Bili-Danmaku-CSRF" in script, "frontend should use CSRF header")

    authorized = anonymous.post(
        "/api/v2/maintenance/cleanup",
        headers={"X-Bili-Danmaku-Token": "operator-secret"},
    )
    assert_true(authorized.status_code == 200, "operator token should allow maintenance cleanup")

    queued = default_job_store.create("content_analysis", {"bvid": "BV1xx411c7mD", "analysis_id": None})
    claimed = default_job_store.claim_next(1, owner_id="web-smoke", lease_seconds=3600)
    assert_true(claimed and claimed["job_id"] == queued["job_id"], "web smoke job should be claimed")
    job_response = anonymous.get(f"/api/v2/jobs/{claimed['job_id']}")
    assert_true(job_response.status_code == 200, "same-site client should read job status")
    job_data = job_response.get_json()["data"]
    assert_true("lease_token" not in job_data and "payload" not in job_data, "public job status must hide internals")
    with connect_state_db(STATE_DB_PATH) as conn:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()}
    assert_true("request_rate_limits" in tables, "rate limits should be backed by SQLite")


def assert_model_config_fallback() -> None:
    from config import get_model_runtime_config

    runtime = get_model_runtime_config()
    assert_true(runtime["active_provider"] == "example-openai-compatible", "invalid active provider should fall back")
    assert_true(runtime["fallback_order"][0] == "example-openai-compatible", "fallback order should start with valid fallback")


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="backend-hardening-smoke-") as tmp:
        root = Path(tmp)
        prepare_env(root)
        assert_model_config_fallback()
        assert_old_artifact_schema_migrates(root)
        assert_job_lease_rules(root)
        assert_web_auth_contract()
    print("OK: backend auth, lease recovery, artifact schema migration, subtitle upload formats, orphan cleanup, and model fallback verified.")


if __name__ == "__main__":
    main()
