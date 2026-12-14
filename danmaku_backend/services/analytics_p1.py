"""Website integration for the audited Flask app. Disabled unless explicitly enabled."""

from __future__ import annotations

import hashlib
import ipaddress
import os
import re
import sqlite3
import time
from collections import defaultdict, deque
from datetime import datetime, timezone
from functools import wraps
from pathlib import Path
from uuid import uuid4

from danmaku_backend.services.analytics_p1_store import CLIENT_EVENTS, Collector

enabled = os.getenv("ANALYTICS_P1_ENABLED", "0") == "1"
collector = Collector(os.getenv("ANALYTICS_P1_DB"), enabled=enabled, site_id="danmu")
HOSTS = {"danmu.liu-qi.cn": "cn", "dm.liu-qi.cn": "cn", "en.danmu.liu-qi.cn": "en"}
RESULT_ACTIONS = {"share_report_click", "share_copy_link_click", "share_card_download_click"}
OPERATIONS = {
    "/download",
    "/analyze_content",
    "/deep_analysis",
    "/comment_analysis",
    "/full_analysis",
}
_rate = defaultdict(deque)
_regions_at = 0.0
_regions = {}


def non_blocking(default=None):
    def decorator(fn):
        @wraps(fn)
        def wrapped(*args, **kwargs):
            if not enabled:
                return {} if default == "dict" else default
            try:
                return fn(*args, **kwargs)
            except Exception:
                collector._drop("integration_error")
                return {} if default == "dict" else default

        return wrapped

    return decorator


def _trusted_ip(request):
    peer = request.remote_addr or ""
    # X-Real-IP is accepted only from the configured immediate proxy.
    trusted = {
        v.strip() for v in os.getenv("ANALYTICS_TRUSTED_PROXY_IPS", "127.0.0.1,::1").split(",")
    }
    candidate = request.headers.get("X-Real-IP", "") if peer in trusted else peer
    try:
        ip = str(ipaddress.ip_address(candidate))
    except ValueError:
        return None
    return ip


def _network(request):
    ip = _trusted_ip(request)
    return hashlib.sha256(("danmu-ops-v1:" + ip).encode()).hexdigest()[:16] if ip else None


def _observation_binding(request):
    """Bind a receipt to this request's existing nonce without inventing a visit join."""
    nonce = request.cookies.get("danmu_ops_visit", "")
    network = _network(request)
    if not network or not re.fullmatch(r"[0-9a-f]{32}", nonce):
        return None
    return hashlib.sha256(("p1-observation-v1:" + network + ":" + nonce).encode()).hexdigest()


def _metadata(bvid, request):
    from danmaku_backend.services.analytics import _ip_segment, _read_ip_region_cache
    from danmaku_backend.settings import STATE_DB_PATH

    output = {}
    try:
        with sqlite3.connect(
            Path(STATE_DB_PATH).resolve().as_uri() + "?mode=ro", uri=True, timeout=0.02
        ) as db:
            row = db.execute(
                "SELECT json_extract(data_json,'$.creator_id'),json_extract(data_json,'$.duration_seconds') FROM video_metadata_cache WHERE bvid=? AND json_valid(data_json)",
                (bvid,),
            ).fetchone()
        if row:
            output.update(video_dimensions({"creator_id": row[0], "duration_seconds": row[1]}))
    except (sqlite3.Error, OSError):
        collector._drop("metadata_lookup_error")
    global _regions, _regions_at
    if time.monotonic() - _regions_at > 60:
        _regions = _read_ip_region_cache()
        _regions_at = time.monotonic()
    ip = _trusted_ip(request)
    region = _regions.get(_ip_segment(ip), {}) if ip else {}
    output["region"] = region.get("label") if isinstance(region, dict) else None
    return output


def video_dimensions(metadata):
    metadata = metadata if isinstance(metadata, dict) else {}
    duration = metadata.get("duration_seconds")
    return {
        "creator_id": "danmu:creator:" + str(metadata["creator_id"])
        if metadata.get("creator_id")
        else None,
        "duration_bucket": (
            "<5m"
            if duration < 300
            else "5–20m"
            if duration < 1200
            else "20–60m"
            if duration < 3600
            else ">=60m"
        )
        if isinstance(duration, (int, float)) and duration >= 0
        else None,
    }


def _visit(request, locale, network):
    value = request.cookies.get("danmu_ops_visit", "")
    if not re.fullmatch(r"[0-9a-f]{32}", value):
        return {}
    from danmaku_backend.settings import STATE_DB_PATH

    try:
        with sqlite3.connect(
            Path(STATE_DB_PATH).resolve().as_uri() + "?mode=ro", uri=True, timeout=0.02
        ) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA query_only=ON")
            row = db.execute(
                "SELECT started_at,source_domain,source_content,source_position,ip_hash FROM ops_visits WHERE site=? AND visit_id=?",
                (locale, value),
            ).fetchone()
        if (
            not row
            or row["ip_hash"] != network
            or not 0
            <= (
                datetime.now(timezone.utc) - datetime.fromisoformat(row["started_at"])
            ).total_seconds()
            <= 86400
        ):
            return {}
        return {
            "session_id": value,
            "session_source": row["source_domain"],
            "source_content": row["source_content"] or None,
            "source_position": row["source_position"] or None,
        }
    except (sqlite3.Error, ValueError, OSError):
        collector._drop("visit_lookup_error")
        return {}


def request_context(request, bvid, analysis_id=None, kind=None):
    if not enabled or privacy_optout(request):
        return {}
    host = (request.host or "").split(":", 1)[0].lower()
    if host not in HOSTS or not re.fullmatch(r"BV[0-9A-Za-z]{10}", str(bvid or "")):
        collector._drop("invalid_host_or_content")
        return {}
    from danmaku_backend.services.analytics import _is_bot, _referer_domain, _user_agent_family

    ua = request.headers.get("User-Agent", "")
    locale = HOSTS[host]
    network = _network(request)
    visit = _visit(request, locale, network)
    client_id = request.headers.get("X-Analytics-Attempt", "")
    if not re.fullmatch(r"[0-9a-f]{32}", client_id):
        client_id = uuid4().hex
    attempt = hashlib.sha256(
        (
            "p1:"
            + locale
            + ":"
            + str(visit.get("session_id") or network)
            + ":"
            + bvid
            + ":"
            + client_id
        ).encode()
    ).hexdigest()[:32]
    context = {
        "locale": locale,
        "content_id": "danmu:video:" + bvid,
        "network_hash": network,
        # Legacy XFF and trusted proxy-peer identities can differ behind a CDN.
        # Keep an unverified legacy visit/source unknown; only receipt ownership
        # uses this binding of the existing page nonce and trusted network.
        "observation_binding": _observation_binding(request),
        "attempt_id": attempt,
        "request_id": uuid4().hex,
        "browser": _user_agent_family(ua),
        "device": "tablet"
        if re.search(r"ipad|tablet", ua, re.I)
        else "mobile"
        if re.search(r"mobile|iphone|android", ua, re.I)
        else "desktop"
        if re.search(r"windows|macintosh|x11|linux", ua, re.I)
        else "unknown",
        "device_classifier": "server-ua-heuristic-v1",
        "is_bot": _is_bot(ua),
        "request_source": _referer_domain(request.headers.get("Referer", "")) or None,
        **visit,
        **_metadata(bvid, request),
    }
    if analysis_id:
        context["analysis_id"] = analysis_id
    if kind:
        context["kind"] = kind
    if not collector.context_for("attempt_id", attempt, event_name="attempt_created"):
        collector.emit("attempt_created", context, event_id="attempt:" + attempt)
    return context


def privacy_optout(request):
    return (
        request.headers.get("Sec-GPC") == "1"
        or request.headers.get("DNT") == "1"
        or request.cookies.get("analytics_p1_optout") == "1"
    )


@non_blocking("dict")
def payload_fields(request, bvid, analysis_id, kind, analysis_options=None):
    c = request_context(request, bvid, analysis_id, kind)
    if c:
        from flask import g

        c["mode"] = (analysis_options or {}).get("sample_mode")
        g.analytics_p1_context = c
    return {"analytics_context": c} if c else {}


@non_blocking()
def task_created(job):
    c = (job.get("payload") or {}).get("analytics_context") or {}
    if c:
        collector.emit(
            "task_created",
            {**c, "task_id": job["job_id"], "kind": job["kind"]},
            event_id="task-created:" + job["job_id"],
            event_time=job["created_at"],
        )


@non_blocking()
def parse_outcome(context, success, analysis_id=None, status=200, metadata=None):
    if not context:
        return
    c = {**context, "http_status": status, "outcome": "succeeded" if success else "failed"}
    if analysis_id:
        c["analysis_id"] = analysis_id
    if metadata:
        c.update(video_dimensions(metadata))
    from flask import g, has_request_context

    if has_request_context():
        g.analytics_p1_parse_recorded = True
    collector.emit("parse_completed" if success else "parse_failed", c)


def install(app):
    """Register only a client-observation endpoint; no admin mutation endpoints."""
    from flask import jsonify, request

    @app.route("/api/v2/analytics-events", methods=["POST"])
    def analytics_p1_events():
        if not enabled:
            return jsonify({"recorded": False, "reason": "not_enabled"}), 404
        if privacy_optout(request):
            return jsonify({"recorded": False, "reason": "privacy_preference"}), 200
        if request.content_length is None or request.content_length > 4096:
            return jsonify({"recorded": False, "reason": "size_limit"}), 413
        origin = request.headers.get("Origin", "")
        if origin != "https://" + request.host or (request.host or "").split(":")[0] not in HOSTS:
            return jsonify({"recorded": False, "reason": "origin"}), 403
        payload = request.get_json(silent=True) or {}
        if not isinstance(payload, dict):
            return jsonify({"recorded": False, "reason": "object_required"}), 400
        if set(payload) - {"event_id", "event_name", "task_id", "analysis_id", "result_action"}:
            return jsonify({"recorded": False, "reason": "unknown_field"}), 400
        name = payload.get("event_name")
        if name not in CLIENT_EVENTS or name in {"page_presented", "outbound_clicked"}:
            return jsonify({"recorded": False, "reason": "event"}), 400
        action = payload.get("result_action")
        if (name == "result_engaged" and action not in RESULT_ACTIONS) or (
            name != "result_engaged" and action is not None
        ):
            return jsonify({"recorded": False, "reason": "result_action"}), 400
        client_id = str(payload.get("event_id", ""))
        if not re.fullmatch(r"[0-9a-f]{32}", client_id):
            return jsonify({"recorded": False, "reason": "event_id"}), 400
        field = "task_id" if payload.get("task_id") else "analysis_id"
        value = str(payload.get(field, ""))
        if not re.fullmatch(r"[0-9a-f]{32}", value):
            return jsonify({"recorded": False, "reason": "context"}), 400
        binding = _observation_binding(request)
        if not binding:
            return jsonify({"recorded": False, "reason": "browser_context"}), 403
        context = collector.context_for(
            field,
            value,
            network_hash=_network(request),
            observation_binding=binding,
            event_name="task_created" if field == "task_id" else "parse_completed",
        )
        if not context:
            # Compatibility for older records with a verified, stored visit.
            context = collector.context_for(
                field,
                value,
                network_hash=_network(request),
                session_id=request.cookies.get("danmu_ops_visit", ""),
                event_name="task_created" if field == "task_id" else "parse_completed",
            )
        if not context or context.get("network_hash") != _network(request):
            collector._drop("client_context_unlinked")
            return jsonify({"recorded": False, "reason": "unlinked_context"}), 403
        if context.get("session_id") and context["session_id"] != request.cookies.get(
            "danmu_ops_visit"
        ):
            collector._drop("client_session_unlinked")
            return jsonify({"recorded": False, "reason": "session"}), 403
        if field == "task_id" and name in {"result_presented", "result_engaged"}:
            # Business commit can precede the non-blocking sidecar write. Read
            # the authoritative state rather than reject a legitimately visible
            # result during that race or after a worker restart.
            from danmaku_backend.settings import STATE_DB_PATH

            try:
                with sqlite3.connect(
                    Path(STATE_DB_PATH).resolve().as_uri() + "?mode=ro", uri=True, timeout=0.02
                ) as source:
                    source.execute("PRAGMA query_only=ON")
                    finished = source.execute(
                        "SELECT status,finished_at FROM jobs WHERE job_id=?", (value,)
                    ).fetchone()
            except (sqlite3.Error, OSError):
                collector._drop("client_result_state_unavailable")
                return jsonify({"recorded": False, "reason": "state_unavailable"}), 503
            if not finished or finished[0] != "succeeded" or not finished[1]:
                collector._drop("client_result_not_confirmed")
                return jsonify({"recorded": False, "reason": "task_not_succeeded"}), 409
        # A material export outside a task card must not inherit a random task.
        if field == "analysis_id":
            context.pop("task_id", None)
        key = context.get("network_hash") or "unknown"
        now = time.monotonic()
        bucket = _rate[key]
        while bucket and bucket[0] < now - 60:
            bucket.popleft()
        if len(bucket) >= 60:
            collector._drop("client_rate_limited")
            return jsonify({"recorded": False, "reason": "rate_limit"}), 429
        bucket.append(now)
        if len(_rate) > 5000:
            for k in list(_rate):
                if not _rate[k] or _rate[k][-1] < now - 60:
                    del _rate[k]
        context["evidence_basis"] = "client_reported"
        if action:
            context["result_action"] = action
        eid = (
            "client:"
            + hashlib.sha256(
                (context.get("locale", "") + ":" + key + ":" + client_id).encode()
            ).hexdigest()
        )
        recorded = collector.emit(name, context, event_id=eid)
        return jsonify({"recorded": recorded}), 200 if recorded else 503


job_context = collector.job_context
finish_job = collector.finish_job
observe_call = collector.observe_call


@non_blocking()
def request_finished(request, response, duration_ms):
    if not enabled:
        return
    from flask import g

    c = getattr(g, "analytics_p1_context", None)
    if not c:
        return
    if (
        request.path == "/download"
        and int(response.status_code) >= 400
        and not getattr(g, "analytics_p1_parse_recorded", False)
    ):
        parse_outcome(c, False, status=int(response.status_code))
    collector.emit(
        "request_observed",
        {**c, "http_status": int(response.status_code)},
        {"duration_ms": duration_ms},
    )


@non_blocking("dict")
def begin_parse(request, bvid):
    c = request_context(request, bvid)
    if c:
        from flask import g

        g.analytics_p1_context = c
    return c


@non_blocking()
def finish_job_verified(job):
    if not enabled:
        return
    from danmaku_backend.settings import STATE_DB_PATH

    try:
        with sqlite3.connect(
            Path(STATE_DB_PATH).resolve().as_uri() + "?mode=ro", uri=True, timeout=0.02
        ) as db:
            db.execute("PRAGMA query_only=ON")
            row = db.execute(
                "SELECT status,finished_at,attempts FROM jobs WHERE job_id=?", (job["job_id"],)
            ).fetchone()
        if (
            row
            and row[0] in {"succeeded", "failed", "cancelled"}
            and row[1]
            and row[2] == job.get("attempts", 1)
        ):
            collector.finish_job(job, row[0], event_time=row[1])
        else:
            collector._drop("terminal_state_not_confirmed")
    except (sqlite3.Error, OSError, ValueError):
        collector._drop("terminal_verification_error")
