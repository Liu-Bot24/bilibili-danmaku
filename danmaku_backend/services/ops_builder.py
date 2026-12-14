"""Builds ops dashboard data in a short-lived process of its own.

The web workers only read finished results from disk. When a view is missing or out of date
they drop a request file here and start this module as a separate low-priority process, which
builds every queued view and exits. A build reads weeks of access logs and holds large visitor
sets; done inside a web worker, that memory stays with the worker for the rest of its life and
is paged in and out with every later request on the small production host.

    python -m danmaku_backend.services.ops_builder
"""

from __future__ import annotations

import fcntl
from contextlib import contextmanager
import hashlib
import json
import logging
import os
import resource
import shlex
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from danmaku_backend.settings import OPS_DASHBOARD_CACHE_FILE

log = logging.getLogger(__name__)

CODE_ROOT = Path(__file__).resolve().parents[2]
# Tests switch this off and call run_pending() themselves.
START_BUILDER = True
QUEUE_DIR = OPS_DASHBOARD_CACHE_FILE.parent / "ops_build_queue"
LOCK_FILE = QUEUE_DIR / "builder.lock"
LOG_FILE = QUEUE_DIR / "builder.log"
LOW_MEMORY_FILE = QUEUE_DIR / "low-memory"
MAX_ATTEMPTS = 3
FAILURE_SECONDS = 120
# A build peaks near 100 MB. Below this much available memory it waits for a later request,
# leaving the reserve to the database and the sites sharing the host.
MIN_AVAILABLE_KB = 160 * 1024
RUN_SECONDS = 240
_spawn_guard = threading.Lock()
_last_spawn = 0.0


def _queued_view(scope: dict[str, Any]):
    from danmaku_backend.services.analytics import _scope_cache_key

    key, dates = _scope_cache_key(scope.get("days", 30), scope.get("start_date"), scope.get("end_date"),
                                  scope.get("site_filter", "all"), scope.get("viewer_ip"))
    # The job might run tomorrow. Pin its payload to the dates used to deduplicate it.
    return hashlib.sha1(key.encode("utf-8")).hexdigest(), {**scope, "start_date": dates[0], "end_date": dates[-1]}


def _job_id(scope: dict[str, Any]) -> str:
    return _queued_view(scope)[0]


def _private(path_or_fd: Any, mode: int) -> None:
    """uWSGI runs with umask 0: keep what is created here to the site's user and group."""
    try:
        os.chmod(path_or_fd, mode)
    except OSError:
        pass


def _queue_dir() -> Path:
    QUEUE_DIR.mkdir(parents=True, exist_ok=True)
    if QUEUE_DIR.stat().st_mode & 0o007:
        _private(QUEUE_DIR, 0o770)
    return QUEUE_DIR


def _write_json(path: Path, value: Any) -> None:
    _queue_dir()
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=str(path.parent), delete=False) as handle:
        json.dump(value, handle, ensure_ascii=False)
        temp_name = handle.name
    os.chmod(temp_name, 0o660)
    os.replace(temp_name, path)


@contextmanager
def _edit_queue():
    # Only queue metadata is locked here. A worker never waits for a dashboard build.
    with (_queue_dir() / "requests.lock").open("a+") as lock:
        _private(lock.fileno(), 0o660)
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def request_build(scope: dict[str, Any], force: bool = False) -> None:
    """Queue a build of this view (once, however often it is asked for) and make sure a builder runs."""
    job_id, view = _queued_view(scope)
    job_file = QUEUE_DIR / f"{job_id}.json"
    try:
        with _edit_queue():
            if force or not (job_file.exists() or _recent_failure(job_file.with_suffix(".error"))):
                _write_json(job_file, {"scope": view, "force": bool(force), "queued_at": time.time(), "attempts": 0})
        if START_BUILDER:
            _start_builder()
    except OSError:
        log.exception("Unable to queue an ops dashboard build")


def build_failed(scope: dict[str, Any]) -> bool:
    """True for a couple of minutes after the builder gave up on this view."""
    return _recent_failure(QUEUE_DIR / f"{_job_id(scope)}.error")


def _recent_failure(path: Path) -> bool:
    try:
        return time.time() - path.stat().st_mtime < FAILURE_SECONDS
    except OSError:
        return False


def waiting_for_memory() -> bool:
    try:
        return time.time() - LOW_MEMORY_FILE.stat().st_mtime < FAILURE_SECONDS
    except OSError:
        return False


def _builder_running() -> bool:
    _queue_dir()
    with LOCK_FILE.open("a+") as handle:
        _private(handle.fileno(), 0o660)
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return True
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    return False


def _python_command() -> list[str] | None:
    override = shlex.split(os.getenv("BILI_DANMAKU_OPS_BUILDER_PYTHON", ""))
    if override:
        return override
    # Under uWSGI sys.executable is the uwsgi binary; the interpreter sits next to it in the virtualenv.
    for candidate in (Path(sys.prefix) / "bin" / "python", Path(sys.exec_prefix) / "bin" / "python", Path(sys.executable)):
        if candidate.name.startswith("python") and candidate.exists():
            return [str(candidate)]
    return None


def _start_builder() -> None:
    global _last_spawn
    with _spawn_guard:
        if time.monotonic() - _last_spawn < 2 or _builder_running():
            return
        _last_spawn = time.monotonic()
    command = _python_command()
    if command is None:
        # No interpreter to start: build here rather than leave the dashboard without data.
        log.error("No Python interpreter found for the ops builder; building inside this process")
        threading.Thread(target=run_pending, name="ops-dashboard-build", daemon=True).start()
        return
    with LOG_FILE.open("ab") as output:
        _private(output.fileno(), 0o660)
        process = subprocess.Popen(
            [*command, "-m", "danmaku_backend.services.ops_builder"],
            cwd=str(CODE_ROOT),
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=output,
            start_new_session=True,
        )
    threading.Thread(target=process.wait, name="ops-builder-reaper", daemon=True).start()


def _available_kb() -> int | None:
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1])
    except (OSError, ValueError, IndexError):
        pass
    return None


def _next_job() -> tuple[Path, dict[str, Any]] | None:
    try:
        files = sorted(QUEUE_DIR.glob("*.json"), key=lambda item: item.stat().st_mtime)
    except OSError:
        return None
    for job_file in files:
        try:
            job = json.loads(job_file.read_text(encoding="utf-8"))
            if not isinstance(job.get("scope"), dict):
                raise ValueError("no scope")
        except (OSError, ValueError, AttributeError):
            job_file.unlink(missing_ok=True)
            continue
        return job_file, job
    return None


def _build(scope: dict[str, Any], force: bool) -> None:
    import ipaddress

    from danmaku_backend.services import analytics
    from danmaku_backend.services.ops_extras import store_extras
    from danmaku_backend.services.ops_journeys import store_journeys

    # What the web workers read next to a dashboard is saved first, so that it is already there
    # when the dashboard appears. A failure here must not keep the dashboard itself from being built.
    date_keys = analytics._date_keys_for_range(scope.get("start_date"), scope.get("end_date"), scope.get("days", 30))
    site = analytics._normalize_site_filter(scope.get("site_filter"))
    try:
        viewer_ip = str(ipaddress.ip_address(scope.get("viewer_ip"))) if scope.get("viewer_ip") else None
    except ValueError:
        viewer_ip = None
    excluded = {analytics._ip_hash(viewer_ip)} if viewer_ip else set()
    for store in (lambda: store_extras(date_keys, site, excluded), lambda: store_journeys(date_keys, site, excluded, force=force)):
        try:
            store()
        except Exception:
            log.exception("ops builder: a companion of the dashboard could not be saved")
    analytics.build_ops_dashboard(force_refresh=force, **scope)


def run_pending() -> int:
    """Build every queued view, one at a time. Returns how many were built. Only one process does this at once."""
    _queue_dir()
    built = 0
    with LOCK_FILE.open("a+") as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return 0
        deadline = time.monotonic() + RUN_SECONDS
        while time.monotonic() < deadline:
            with _edit_queue():
                found = _next_job()
                if found is None:
                    break
                job_file, job = found
                error_file = job_file.with_suffix(".error")
                if int(job.get("attempts") or 0) >= MAX_ATTEMPTS:
                    error_file.touch()
                    job_file.unlink(missing_ok=True)
                    continue
                available = _available_kb()
                if available is not None and available < MIN_AVAILABLE_KB:
                    LOW_MEMORY_FILE.touch()
                    log.warning("ops builder: %d MB available, leaving %s queued", available // 1024, job_file.name)
                    break
                LOW_MEMORY_FILE.unlink(missing_ok=True)
                job["attempts"] = int(job.get("attempts") or 0) + 1
                _write_json(job_file, job)
            started = time.monotonic()
            try:
                _build(job["scope"], bool(job.get("force")))
            except Exception:
                log.exception("ops builder: build failed for %s", job_file.name)
                continue
            # Compare and remove in one critical section. A new refresh resets attempts
            # to zero, even if its timestamp happens to equal the previous request's.
            with _edit_queue():
                try:
                    if json.loads(job_file.read_text(encoding="utf-8")) == job:
                        job_file.unlink(missing_ok=True)
                except (OSError, ValueError):
                    log.warning("Unable to acknowledge queued build %s", job_file.name)
                error_file.unlink(missing_ok=True)
            built += 1
            log.info(
                "ops builder: built %s in %.1fs, peak %d MB",
                {key: value for key, value in job["scope"].items() if key != "viewer_ip"},
                time.monotonic() - started,
                resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024,
            )
    return built


def _lower_priority() -> None:
    """Yield CPU, disk and, if the host runs out of memory, this process itself to everything else."""
    try:
        os.nice(15)
    except OSError:
        pass
    try:
        Path("/proc/self/oom_score_adj").write_text("800")
    except OSError:
        pass
    try:
        subprocess.run(["ionice", "-c", "3", "-p", str(os.getpid())], check=False, timeout=5,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        pass


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        if LOG_FILE.stat().st_size > 512 * 1024:
            LOG_FILE.write_bytes(LOG_FILE.read_bytes()[-128 * 1024:])
    except OSError:
        pass
    _lower_priority()
    if run_pending():
        # A build starts region lookups on helper threads. Let them save what they find, briefly.
        from danmaku_backend.services.ops_perf import wait_for_regions

        wait_for_regions(20)
    logging.shutdown()
    os._exit(0)


if __name__ == "__main__":
    main()
