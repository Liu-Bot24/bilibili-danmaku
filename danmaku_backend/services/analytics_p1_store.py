"""Optional P1 sidecar collector; stdlib only, safe to vendor into the website.

Disabled by default. Initialization is an explicit deployment step, never an
implicit request-time migration. Failure is non-blocking and observable.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import sqlite3
import threading
import time
from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

UTC = timezone.utc
EVENTS = frozenset(
    {
        "attempt_created",
        "parse_completed",
        "parse_failed",
        "request_observed",
        "task_created",
        "task_started",
        "task_finished",
        "llm_call",
        "result_presented",
        "result_engaged",
        "export_clicked",
        "page_presented",
        "outbound_clicked",
    }
)
CLIENT_EVENTS = frozenset(
    {"result_presented", "result_engaged", "export_clicked", "page_presented", "outbound_clicked"}
)
CONTEXT_FIELDS = frozenset(
    {
        "locale",
        "content_id",
        "creator_id",
        "attempt_id",
        "request_id",
        "task_id",
        "analysis_id",
        "session_id",
        "browser_id",
        "network_hash",
        "observation_binding",
        "is_bot",
        "request_source",
        "session_source",
        "source_content",
        "source_position",
        "browser",
        "device",
        "region",
        "provider",
        "model",
        "kind",
        "outcome",
        "usage_source",
        "http_status",
        "environment",
        "evidence_basis",
        "retry_index",
        "retry_state",
        "workflow_version",
        "device_classifier",
        "input_size_bucket",
        "content_type",
        "legacy_actor_hash",
        "mode",
        "target_site_id",
        "link_placement_id",
        "result_action",
        "duration_bucket",
    }
)
MEASURES = frozenset(
    {
        "tokens",
        "input_tokens",
        "output_tokens",
        "duration_ms",
        "input_chars",
        "cache_input_tokens",
        "queue_ms",
        "elapsed_ms",
    }
)
SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS analytics_facts (
 event_id TEXT PRIMARY KEY, event_time TEXT NOT NULL, ingested_at TEXT NOT NULL,
 site_id TEXT NOT NULL, event_name TEXT NOT NULL,
 context_json TEXT NOT NULL, measures_json TEXT NOT NULL, payload_hash TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS analytics_facts_time ON analytics_facts(event_time);
CREATE INDEX IF NOT EXISTS analytics_facts_site_time ON analytics_facts(site_id,event_time,event_id);
CREATE INDEX IF NOT EXISTS analytics_facts_task ON analytics_facts(site_id,json_extract(context_json,'$.task_id'),event_time);
CREATE INDEX IF NOT EXISTS analytics_facts_analysis ON analytics_facts(site_id,json_extract(context_json,'$.analysis_id'),event_time);
CREATE INDEX IF NOT EXISTS analytics_facts_attempt ON analytics_facts(site_id,json_extract(context_json,'$.attempt_id'),event_time);
CREATE INDEX IF NOT EXISTS analytics_facts_session ON analytics_facts(site_id,json_extract(context_json,'$.session_id'),event_time);
CREATE INDEX IF NOT EXISTS analytics_facts_page ON analytics_facts(site_id,json_extract(context_json,'$.page_id'),event_time);
CREATE TABLE IF NOT EXISTS collector_quality (
 date TEXT NOT NULL, process_id TEXT NOT NULL, metric TEXT NOT NULL, value INTEGER NOT NULL,
 updated_at TEXT NOT NULL, PRIMARY KEY(date,process_id,metric)
);
PRAGMA user_version=2;
"""
_job_context: ContextVar[dict | None] = ContextVar("analytics_p1_job", default=None)


def now_utc():
    return datetime.now(UTC).isoformat(timespec="microseconds")


def bounded_context(context):
    if not isinstance(context, dict) or set(context) - CONTEXT_FIELDS:
        raise ValueError("Unknown context fields")
    output = {}
    for key, value in context.items():
        if value is None:
            output[key] = None
        elif key == "is_bot":
            if not isinstance(value, bool):
                raise ValueError("Bot status must be a server boolean")
            output[key] = value
        elif key in {"retry_index", "http_status"}:
            if not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= 1000:
                raise ValueError("Invalid numeric context")
            output[key] = value
        elif isinstance(value, str) and len(value) <= 300 and not re.search(r"[\x00-\x1f]", value):
            output[key] = value
        else:
            raise ValueError("Context value violates scalar/size contract")
    if output.get("locale") not in {"cn", "en", "unknown"}:
        raise ValueError("Invalid locale")
    if output.get("environment", "production") not in {"production", "test", "synthetic"}:
        raise ValueError("Invalid environment")
    return output


def normalized_usage(response_data):
    """Do not persist prompts, replies, error bodies or raw provider objects."""
    usage = response_data.get("usage") if isinstance(response_data, dict) else None
    if not isinstance(usage, dict):
        return {"tokens": None, "input_tokens": None, "output_tokens": None}, "unavailable"

    def integer(*keys):
        for key in keys:
            value = usage.get(key)
            if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 2**53:
                return value
        return None

    inp = integer("prompt_tokens", "input_tokens")
    out = integer("completion_tokens", "output_tokens")
    total = integer("total_tokens")
    if total is None and inp is not None and out is not None:
        total = inp + out
    cache = integer("prompt_cache_hit_tokens")
    for name in ("prompt_tokens_details", "input_tokens_details"):
        details = usage.get(name)
        value = details.get("cached_tokens") if isinstance(details, dict) else None
        if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 2**53:
            cache = value
            break
    if cache is not None and inp is not None and cache > inp:
        cache = None
    # Reasoning/cache fields are subsets; never add them to total again.
    return {
        "tokens": total,
        "input_tokens": inp,
        "output_tokens": out,
        "cache_input_tokens": cache,
    }, "provider_returned" if total is not None else "unavailable"


def task_durations(job, finished_at):
    """Wall-clock duration from trusted job timestamps, not inferred activity."""

    def duration(first, last):
        if not first or not last:
            return None
        try:
            a = datetime.fromisoformat(first.replace("Z", "+00:00"))
            b = datetime.fromisoformat(last.replace("Z", "+00:00"))
            delta = (b - a).total_seconds() * 1000
            return round(delta, 3) if a.tzinfo and b.tzinfo and 0 <= delta <= 2**53 else None
        except (ValueError, TypeError, AttributeError):
            return None

    return {
        "duration_ms": duration(job.get("started_at"), finished_at),
        "elapsed_ms": duration(job.get("created_at"), finished_at),
        "queue_ms": duration(job.get("created_at"), job.get("started_at")),
    }


class Collector:
    def __init__(self, path: Path | str | None = None, *, enabled=False, site_id="danmu"):
        self.path = Path(path) if path else None
        self.enabled = bool(enabled)
        self.site_id = site_id
        self.counters = Counter()
        self._day_counts = {}
        self._dirty_days = set()
        self._lock = threading.Lock()
        self._last_log = 0.0
        self._process_seed = uuid4().hex
        self._process_pid = os.getpid()
        self.process_id = str(self._process_pid) + ":" + self._process_seed
        if hasattr(os, "register_at_fork"):
            os.register_at_fork(after_in_child=self._ensure_process)

    def _ensure_process(self):
        # uWSGI may import this object in the master before forking workers.
        # A child must not overwrite another process's cumulative quality row.
        pid = os.getpid()
        if pid != self._process_pid:
            self._lock = threading.Lock()
            self.counters = Counter()
            self._day_counts = {}
            self._dirty_days = set()
            self._last_log = 0.0
            self.process_id = str(pid) + ":" + self._process_seed
            self._process_pid = pid

    @staticmethod
    def initialize(path: Path | str):
        path = Path(path)
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        # Never migrate, chmod or overwrite an existing business/sidecar DB.
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.close(fd)
        with sqlite3.connect(path) as db:
            db.executescript(SCHEMA)
        os.chmod(path, 0o600)

    def _drop(self, reason):
        self._ensure_process()
        with self._lock:
            self._bump_locked(reason)
            should_log = time.monotonic() - self._last_log >= 60
            if should_log:
                self._last_log = time.monotonic()
        if should_log:
            logging.getLogger("analytics_p1").warning(
                "Analytics collection degraded: %s; aggregate counters=%s",
                reason,
                dict(self.counters),
            )

    def _bump_locked(self, reason):
        day = datetime.now(UTC).date().isoformat()
        self.counters[reason] += 1
        self._day_counts.setdefault(day, Counter())[reason] += 1
        self._dirty_days.add(day)

    def _commit_with_quality(self, db, reason):
        # Serialize only this process's counter snapshot. Update memory after a
        # successful commit so a failed transaction never increments saved.
        with self._lock:
            day = datetime.now(UTC).date().isoformat()
            days = self._dirty_days | {day}
            for bucket in sorted(days):
                counters = self._day_counts.get(bucket, Counter()).copy()
                if bucket == day:
                    counters[reason] += 1
                for metric, value in counters.items():
                    db.execute(
                        """INSERT INTO collector_quality VALUES(?,?,?,?,?)
                        ON CONFLICT(date,process_id,metric) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at""",
                        (bucket, self.process_id, metric, value, now_utc()),
                    )
            db.commit()
            self.counters[reason] += 1
            self._day_counts.setdefault(day, Counter())[reason] += 1
            self._dirty_days.difference_update(days)

    def emit(self, event_name, context, measures=None, *, event_id=None, event_time=None):
        self._ensure_process()
        if not self.enabled:
            return False
        try:
            if event_name not in EVENTS or self.site_id not in {"danmu", "blog"}:
                raise ValueError("Unknown event/site")
            c = bounded_context(context)
            c.setdefault("environment", "production")
            c.setdefault("workflow_version", "analytics-p1-v2")
            m = measures or {}
            if set(m) - MEASURES or any(
                v is not None
                and (not isinstance(v, (int, float)) or isinstance(v, bool) or not 0 <= v <= 2**53)
                for v in m.values()
            ):
                raise ValueError("Invalid measures")
            eid = event_id or uuid4().hex
            if not isinstance(eid, str) or not re.fullmatch(r"[a-zA-Z0-9_.:-]{1,160}", eid):
                raise ValueError("Invalid event ID")
            occurred = datetime.fromisoformat(event_time) if event_time else datetime.now(UTC)
            if occurred.tzinfo is None:
                raise ValueError("Event time needs timezone")
            at = occurred.astimezone(UTC).isoformat(timespec="microseconds")
            cj, mj = (
                json.dumps(c, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
                json.dumps(m, sort_keys=True, separators=(",", ":"), allow_nan=False),
            )
            digest = hashlib.sha256((self.site_id + event_name + cj + mj).encode()).hexdigest()
            if self.path is None or not self.path.is_file():
                self._drop("not_initialized")
                return False
            # Do not create/migrate a database while serving a website request.
            with sqlite3.connect(
                self.path.resolve().as_uri() + "?mode=rw", uri=True, timeout=0.02
            ) as db:
                db.execute("PRAGMA busy_timeout=20")
                db.execute("BEGIN IMMEDIATE")
                existing = db.execute(
                    "SELECT payload_hash FROM analytics_facts WHERE event_id=?", (eid,)
                ).fetchone()
                if existing:
                    if existing[0] != digest:
                        self._drop("conflicting_event_id")
                        return False
                    self._commit_with_quality(db, "deduplicated")
                    return True
                db.execute(
                    "INSERT OR IGNORE INTO analytics_facts VALUES(?,?,?,?,?,?,?,?)",
                    (eid, at, now_utc(), self.site_id, event_name, cj, mj, digest),
                )
                self._commit_with_quality(db, "saved")
            return True
        except (ValueError, TypeError, OverflowError):
            self._drop("invalid_record")
            return False
        except (sqlite3.Error, OSError):
            self._drop("storage_error")
            return False

    def context_for(
        self,
        field,
        value,
        *,
        network_hash=None,
        session_id=None,
        observation_binding=None,
        event_name=None,
    ):
        if not self.enabled or self.path is None or not self.path.is_file():
            return None
        if (
            field not in {"task_id", "analysis_id", "attempt_id"}
            or not isinstance(value, str)
            or len(value) > 160
        ):
            return None
        try:
            with sqlite3.connect(
                self.path.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.02
            ) as db:
                db.execute("PRAGMA query_only=ON")
                sql = (
                    "SELECT context_json FROM analytics_facts WHERE site_id=? AND json_extract(context_json,'$."
                    + field
                    + "')=?"
                )
                args = [self.site_id, value]
                if network_hash is not None:
                    sql += " AND json_extract(context_json,'$.network_hash')=?"
                    args.append(network_hash)
                if session_id is not None:
                    sql += " AND COALESCE(json_extract(context_json,'$.session_id'),'')=?"
                    args.append(session_id)
                if observation_binding is not None:
                    sql += " AND json_extract(context_json,'$.observation_binding')=?"
                    args.append(observation_binding)
                if event_name is not None:
                    if event_name not in EVENTS:
                        return None
                    sql += " AND event_name=?"
                    args.append(event_name)
                row = db.execute(sql + " ORDER BY event_time DESC LIMIT 1", args).fetchone()
                return json.loads(row[0]) if row else None
        except (sqlite3.Error, ValueError, OSError):
            self._drop("lookup_error")
            return None

    @staticmethod
    def job_metadata(job):
        payload = job.get("payload") or {}
        c = payload.get("analytics_context") or {}
        if not c:
            # Older queued jobs still contain real task/content keys. Reuse
            # them without inventing an actor, session or user attempt.
            bvid = str(payload.get("bvid") or "")
            c = {
                "locale": payload.get("site") if payload.get("site") in {"cn", "en"} else "unknown",
                "content_id": "danmu:video:" + bvid
                if re.fullmatch(r"BV[0-9A-Za-z]{10}", bvid)
                else None,
                "analysis_id": payload.get("analysis_id") or None,
                "evidence_basis": "recovered_task_metadata",
            }
        return {**c, "task_id": job["job_id"], "kind": job["kind"]}

    @contextmanager
    def job_context(self, job):
        if not self.enabled:
            yield
            return
        c = self.job_metadata(job)
        token = _job_context.set(c)
        # The context is durably in the existing job payload; replaying worker
        # pickup can restore a missed task_created sidecar event idempotently.
        self.emit(
            "task_created",
            c,
            event_id="task-created:" + job["job_id"],
            event_time=job["created_at"],
        )
        self.emit(
            "task_started",
            c,
            event_id="task-started:" + job["job_id"] + ":" + str(job.get("attempts", 1)),
        )
        try:
            yield
        finally:
            _job_context.reset(token)

    def finish_job(self, job, outcome, event_time=None):
        if self.enabled:
            c = self.job_metadata(job)
            self.emit(
                "task_finished",
                {**c, "task_id": job["job_id"], "kind": job["kind"], "outcome": outcome},
                task_durations(job, event_time),
                event_id="task-finished:" + job["job_id"] + ":" + str(job.get("attempts", 1)),
                event_time=event_time,
            )

    def observe_call(self, call, *, provider, model, retry_index=0, input_chars=0):
        """Wrap exactly one real provider attempt, rethrowing original failures."""
        if not self.enabled:
            return call()
        context = _job_context.get() or {}
        started = time.monotonic()
        response = None
        result_data = {}
        outcome = "failed"
        try:
            response = call()
            try:
                candidate = response.json()
                if isinstance(candidate, dict):
                    result_data = candidate
            except (ValueError, TypeError):
                pass  # Usage remains unavailable, explicitly recorded below.
            outcome = "succeeded" if response.status_code == 200 else "failed"
            return response
        finally:
            measures, usage_source = normalized_usage(result_data)
            measures.update(
                duration_ms=round((time.monotonic() - started) * 1000, 3),
                input_chars=max(0, input_chars),
            )
            returned_model = result_data.get("model")
            c = {
                **context,
                "locale": context.get("locale", "unknown"),
                "provider": str(provider)[:100],
                "model": str(returned_model or model)[:150],
                "outcome": outcome,
                "usage_source": usage_source,
                "retry_index": int(retry_index),
                "retry_state": "retry" if retry_index else "initial",
                "input_size_bucket": "<2k"
                if input_chars < 2000
                else "2k–10k"
                if input_chars < 10000
                else ">=10k",
            }
            if response is not None:
                c["http_status"] = response.status_code
            self.emit("llm_call", c, measures)

    def health(self):
        return {
            "enabled": self.enabled,
            "initialized": bool(self.path and self.path.is_file()),
            "process_counters": dict(self.counters),
            "limitation": "存储故障期间计数暂存进程，恢复后落库；进程被杀可能丢失未刷计数。",
        }
