"""Observability aggregation and requirement-to-evidence traceability for Studio executions."""
from __future__ import annotations

import os
from datetime import datetime

_PLATFORM_CATEGORIES = {"environment", "transient", "review_transport", "billing", "quota"}
_MODEL_CATEGORIES = {"code", "test", "contract", "high_risk", "unknown", "repair_exhausted"}


def _parse_iso(value: str | None) -> float | None:
    if not value or not isinstance(value, str):
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(text).timestamp()
    except ValueError:
        return None


def _cost_rate(env_name: str) -> float | None:
    raw = os.getenv(env_name, "").strip()
    if not raw:
        return None
    try:
        value = float(raw)
        return value if value >= 0 else None
    except ValueError:
        return None


def _extract_event(item) -> tuple[str, dict, str]:
    if isinstance(item, tuple) and len(item) >= 3:
        kind = str(item[1])
        data = item[2] if isinstance(item[2], dict) else {}
        ts = str(item[3]) if len(item) >= 4 and item[3] else ""
        return kind, data, ts
    if isinstance(item, dict):
        kind = str(item.get("type") or item.get("kind") or "")
        data = item.get("data") if isinstance(item.get("data"), dict) else {}
        ts = str(item.get("created_at") or item.get("time") or "")
        return kind, data, ts
    return "", {}, ""


def _stage_summary(state: dict, report: dict, review: dict | None, release: dict | None) -> dict:
    checks = report.get("checks") or []
    multi = bool((state.get("design") or {}).get("engineering_v2"))

    if checks:
        build_checks = [
            c for c in checks
            if c.get("action") == "build"
            or str(c.get("check_id") or "").endswith(".build")
            or c.get("check_id") == "main.verify"
        ]
        if build_checks:
            build_passed = all(c.get("status") == "passed" for c in build_checks)
        else:
            build_passed = bool(report.get("passed"))
        mock_checks = [
            c for c in checks
            if (c.get("mode") or "local") in ("local", "mock")
            and c not in build_checks
        ]
        if mock_checks:
            mock_passed = all(c.get("status") == "passed" for c in mock_checks)
        else:
            mock_passed = bool(report.get("passed")) if not multi else build_passed
        live_checks = [c for c in checks if c.get("mode") in ("test", "live")]
        if live_checks:
            live_passed: bool | None = all(c.get("status") == "passed" for c in live_checks)
        else:
            live_passed = None
    else:
        ts = report.get("test_summary") or {}
        smoke = report.get("smoke_scenarios") or []
        build_passed = bool(report) and ts.get("exit_code") == 0 and bool(ts.get("passed"))
        mock_passed = bool(smoke) and all(bool(s.get("passed")) for s in smoke)
        live_passed = None

    current_review = (review or {}).get("current") or {}
    same_commit = (
        bool(report.get("commit_sha"))
        and current_review.get("commit_sha") == report.get("commit_sha")
        and not (review or {}).get("stale")
    )
    published = bool((release or {}).get("approval")) or (
        same_commit and current_review.get("status") == "approved"
    )
    status = state.get("status")
    awaiting_approval = (
        status == "awaiting_approval"
        or (status == "complete" and bool(report.get("passed")) and not published)
    )
    modes_covered = sorted({str(c.get("mode") or "local") for c in checks}) if checks else (["local"] if report else [])
    return {
        "build_passed": build_passed,
        "mock_integration_passed": mock_passed,
        "live_integration_passed": live_passed,
        "live_status": "not_configured" if live_passed is None else ("passed" if live_passed else "failed"),
        "awaiting_human_approval": awaiting_approval,
        "published": published,
        "modes_covered": modes_covered,
    }


def _metrics_summary(
    state: dict,
    events: list,
    recovery_log: list[dict],
    report: dict,
) -> dict:
    platform_failures = 0
    model_failures = 0
    human_edits = 0
    human_interventions = 0
    retries = 0
    model_calls = 0
    prompt_tokens = 0
    completion_tokens = 0
    total_tokens = 0
    unknown_token_calls = 0
    timestamps: list[float] = []

    for row in recovery_log or []:
        kind = row.get("kind")
        if kind == "route":
            category = str(row.get("category") or "unknown")
            if category in _PLATFORM_CATEGORIES:
                platform_failures += 1
            elif category in _MODEL_CATEGORIES:
                model_failures += 1
        elif kind == "review" and row.get("outcome") == "rejected":
            model_failures += 1
        elif kind == "takeover":
            human_interventions += 1
            if row.get("edited"):
                human_edits += 1

    for item in events or []:
        kind, data, ts = _extract_event(item)
        parsed = _parse_iso(ts)
        if parsed is not None:
            timestamps.append(parsed)
        if kind in ("retry.triggered", "qa.rework", "milestone.repaired"):
            retries += 1
        elif kind == "execution.error":
            platform_failures += 1
        elif kind == "runtime.cleanup_failed":
            platform_failures += 1
        elif kind == "qa.opened":
            model_failures += 1
        elif kind == "model.usage":
            model_calls += 1
            usage = data.get("usage")
            if isinstance(usage, dict):
                pt = usage.get("prompt_tokens")
                ct = usage.get("completion_tokens")
                tt = usage.get("total_tokens")
                if isinstance(pt, int):
                    prompt_tokens += pt
                if isinstance(ct, int):
                    completion_tokens += ct
                if isinstance(tt, int):
                    total_tokens += tt
                elif isinstance(pt, int) and isinstance(ct, int):
                    total_tokens += pt + ct
                else:
                    unknown_token_calls += 1
            else:
                unknown_token_calls += 1

    usage_fallback = state.get("model_usage") or {}
    if model_calls == 0 and usage_fallback.get("calls"):
        model_calls = int(usage_fallback["calls"])
        total_tokens = int(usage_fallback.get("reported_total_tokens") or 0)
        unknown_token_calls = int(usage_fallback.get("unknown_calls") or 0)

    if not recovery_log:
        # Legacy runs without recovery_log still record lane_failures / qa.
        model_failures += len(state.get("lane_failures") or [])

    checks = report.get("checks") or []
    check_duration = round(
        sum(float(c.get("duration") or 0.0) for c in checks if isinstance(c.get("duration"), (int, float))),
        3,
    )
    total_duration = (
        round(max(timestamps) - min(timestamps), 3)
        if len(timestamps) >= 2
        else (check_duration if check_duration > 0 else None)
    )

    in_rate = _cost_rate("STUDIO_INPUT_COST_PER_1M")
    out_rate = _cost_rate("STUDIO_OUTPUT_COST_PER_1M")
    estimated_cost = None
    cost_basis = "tokens_only"
    if in_rate is not None and out_rate is not None and (prompt_tokens or completion_tokens):
        estimated_cost = round((prompt_tokens / 1_000_000) * in_rate + (completion_tokens / 1_000_000) * out_rate, 6)
        cost_basis = "env_rate"

    return {
        "platform_failures": platform_failures,
        "model_failures": model_failures,
        "human_edits": human_edits,
        "human_interventions": human_interventions,
        "retries": retries,
        "check_duration_seconds": check_duration,
        "total_duration_seconds": total_duration,
        "model_calls": model_calls,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": total_tokens if unknown_token_calls < model_calls or model_calls == 0 else None,
        "reported_total_tokens": total_tokens,
        "unknown_token_calls": unknown_token_calls,
        "estimated_cost_usd": estimated_cost,
        "cost_basis": cost_basis,
    }


def _traceability(state: dict, report: dict, recovery_log: list[dict]) -> list[dict]:
    design = state.get("design") or {}
    plan = state.get("plan") or {}
    tasks = [t for t in (plan.get("tasks") or []) if isinstance(t, dict)]
    lanes_state = state.get("lanes") or {}
    workstreams = [w for w in (plan.get("workstreams") or []) if isinstance(w, dict)]
    task_to_lane = {tid: w["id"] for w in workstreams for tid in (w.get("task_ids") or [])}
    checks_by_id = {c.get("check_id"): c for c in (report.get("checks") or []) if c.get("check_id")}
    lane_failures = state.get("lane_failures") or []
    qa_issues = state.get("qa") or []

    spec_v2 = design.get("engineering_v2") or {}
    reqs_raw = spec_v2.get("requirements") or []
    if not reqs_raw:
        # Fallback for single-stack designs
        req_ids = sorted({
            str(rid)
            for t in tasks
            for rid in (t.get("requirement_ids") or [])
            if rid
        })
        if not req_ids and design.get("introduction"):
            req_ids = ["MAIN"]
        reqs_raw = [
            {
                "id": rid,
                "required": True,
                "scenarios": [s.get("name") for s in (design.get("smoke_scenarios") or []) if s.get("name")],
            }
            for rid in req_ids
        ]

    trace = []
    for req in reqs_raw:
        rid = str(req.get("id") or "")
        if not rid:
            continue
        linked_tasks = [t for t in tasks if rid in (t.get("requirement_ids") or [])]
        if not linked_tasks and rid == "MAIN":
            linked_tasks = tasks
        lane_ids = sorted({task_to_lane[t["id"]] for t in linked_tasks if t.get("id") in task_to_lane})
        ws_entries = []
        for lid in lane_ids:
            meta = next((w for w in workstreams if w["id"] == lid), {})
            live = lanes_state.get(lid) or {}
            retries_count = sum(
                int((t.get("retry") or {}).get("count") or 0)
                for t in (live.get("tasks") or [])
            )
            interventions_count = sum(
                1 for row in recovery_log
                if row.get("kind") == "takeover" and row.get("lane") == lid
            )
            ws_entries.append({
                "id": lid,
                "title": meta.get("title") or live.get("title") or lid,
                "status": live.get("status") or "pending",
                "retries": retries_count,
                "interventions": interventions_count,
            })

        scenario_ids = list(req.get("scenarios") or [])
        scenario_entries = []
        for sid in scenario_ids:
            row = checks_by_id.get(sid) or checks_by_id.get("scenario." + str(sid))
            if row:
                scenario_entries.append({
                    "check_id": row.get("check_id") or sid,
                    "driver": row.get("driver") or "",
                    "mode": row.get("mode") or "local",
                    "status": row.get("status") or "unverified",
                    "duration": row.get("duration"),
                    "evidence": row.get("evidence"),
                })
            else:
                smoke = next(
                    (s for s in (report.get("smoke_scenarios") or []) if s.get("name") == sid),
                    None,
                )
                scenario_entries.append({
                    "check_id": sid,
                    "driver": "smoke" if smoke else "",
                    "mode": "local",
                    "status": ("passed" if smoke.get("passed") else "failed") if smoke else "unverified",
                    "duration": None,
                    "evidence": smoke if smoke else None,
                })

        repairs = []
        lane_set = set(lane_ids)
        scenario_set = set(scenario_ids)
        for fail in lane_failures:
            if fail.get("lane") in lane_set:
                repairs.append({
                    "source": "lane_failure",
                    "id": fail.get("id"),
                    "lane": fail.get("lane"),
                    "resolved": bool(fail.get("resolved")),
                    "summary": str(fail.get("key") or fail.get("evidence") or "")[:300],
                })
        for row in recovery_log or []:
            if row.get("lane") in lane_set and row.get("kind") in ("review", "route", "takeover"):
                if row.get("kind") == "review" and row.get("outcome") != "rejected":
                    continue
                repairs.append({
                    "source": "recovery." + str(row.get("kind")),
                    "lane": row.get("lane"),
                    "rule_ids": row.get("rule_ids") or [],
                    "owner": row.get("owner") or "",
                    "summary": str(row.get("reason") or row.get("comment") or row.get("outcome") or "")[:300],
                })
        for q in qa_issues:
            if q.get("lane") in lane_set or q.get("key") in scenario_set:
                repairs.append({
                    "source": "qa",
                    "id": q.get("id"),
                    "lane": q.get("lane") or "integration",
                    "status": q.get("status"),
                    "summary": str(q.get("summary") or q.get("evidence") or "")[:300],
                })

        trace.append({
            "id": rid,
            "required": bool(req.get("required", True)),
            "workstreams": ws_entries,
            "scenarios": scenario_entries,
            "repairs": repairs,
        })
    return trace


def build_observability(
    state: dict,
    events: list | None = None,
    recovery_log: list[dict] | None = None,
    review: dict | None = None,
    release: dict | None = None,
) -> dict:
    """Aggregate PR6 four-state verification status, failure/cost metrics, and traceability."""
    report = state.get("report") or {}
    rec_log = list(recovery_log if recovery_log is not None else (state.get("recovery_log") or []))
    return {
        "stages": _stage_summary(state, report, review, release),
        "metrics": _metrics_summary(state, list(events or []), rec_log, report),
        "traceability": _traceability(state, report, rec_log),
    }


def git_delivery_observability(job: dict) -> dict:
    """Lightweight observability summary for trusted-repository git-delivery jobs."""
    events = job.get("events") or []
    platform_failures = 0
    model_failures = 0
    retries = 0
    model_calls = 0
    total_tokens = 0
    times: list[float] = []
    for ev in events:
        if not isinstance(ev, dict):
            continue
        parsed = _parse_iso(ev.get("time"))
        if parsed is not None:
            times.append(parsed)
        action = str(ev.get("action") or "")
        usage = ev.get("usage")
        if isinstance(usage, dict):
            model_calls += 1
            if isinstance(usage.get("total_tokens"), int):
                total_tokens += usage["total_tokens"]
        if ev.get("passed") is False and action in ("baseline", "green", "regression"):
            model_failures += 1
        elif action in ("取消", "错误", "失败", "ci-failed"):
            platform_failures += 1
        if "retry" in action.lower() or action in ("返工", "回修"):
            retries += 1
    duration = round(max(times) - min(times), 3) if len(times) >= 2 else None
    return {
        "platform_failures": platform_failures,
        "model_failures": model_failures,
        "retries": retries,
        "model_calls": model_calls,
        "total_tokens": total_tokens,
        "duration_seconds": duration,
    }
