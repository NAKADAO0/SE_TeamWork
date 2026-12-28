"""Opt-in execution windows and cumulative verification for engineering blueprints."""

import json
import threading
import time
from contextvars import ContextVar

from ..app.planner.providers import HttpProvider
from .acceptance import fingerprint

active = ContextVar("execution_window", default=None)


class Exhausted(BaseException):
    """Escape model retry handlers without converting a pause into a code defect."""


class Window:
    def __init__(self, limits, provider):
        self.limits = limits
        if not limits.keys() <= {"calls", "seconds", "repairs"} or any(
            type(v) is not int or v < 1 for v in limits.values()
        ):
            raise ValueError("执行预算必须是正整数 calls/seconds/repairs")
        self.provider = provider
        self.started = time.monotonic()
        self.counts = dict(calls=0, repairs=0)
        self.lock = threading.Lock()

    def reserve(self, kind=None):
        with self.lock:
            seconds = time.monotonic() - self.started
            reason = (
                "seconds"
                if seconds >= self.limits.get("seconds", float("inf"))
                else kind
            )
            if reason == "seconds" or (
                kind in self.limits and self.counts[kind] >= self.limits[kind]
            ):
                raise Exhausted(
                    dict(reason=reason, seconds=round(seconds, 3), **self.counts)
                )
            if kind:
                self.counts[kind] += 1

    def complete(self, messages, **kwargs):
        self.reserve("calls")
        if self.provider is None:
            self.provider = HttpProvider.from_env()
        if isinstance(self.provider, HttpProvider):
            kwargs.setdefault("json_object", True)
        return self.provider.complete(messages, **kwargs)

    @property
    def last_usage(self):
        return getattr(self.provider, "last_usage", None)


def compile_stages(design, plan, deps, stages, required):
    if not stages:
        return []
    if not design.get("engineering_v2"):
        raise ValueError("里程碑需要多组件工程")
    base = {w["id"] for w in plan["workstreams"] if w.get("layer") == 0}
    seen = base.copy()
    ids, checks, result = set(), set(), []
    for stage in stages:
        key = stage["id"]
        lanes = set(stage["lanes"])
        checks.update(stage["checks"])
        if (
            len(lanes) != len(stage["lanes"])
            or not key
            or key in ids
            or not lanes
            or lanes & seen
            or not lanes <= deps.keys()
            or not checks <= set(required)
            or any(set(deps[k]) - seen - lanes for k in lanes)
        ):
            raise ValueError("里程碑重复、缺失或依赖顺序错误")
        ids.add(key)
        seen.update(lanes)
        if seen != deps.keys() and not checks:
            raise ValueError("中间里程碑需要可执行检查")
        result.append(dict(id=key, lanes=sorted(lanes), checks=sorted(checks)))
    if seen != deps.keys():
        raise ValueError("里程碑未覆盖全部工作包")
    result[-1]["checks"] = sorted(required)
    return result


def current(state):
    stages = state["options"].get("milestones") or []
    index = len(state.get("regressions", []))
    return stages[index] if index < len(stages) else None


def scope(state, compiled):
    """Run the cumulative checks with their transitive build dependencies."""
    stage = current(state)
    required = set(stage["checks"])
    targets = {
        cid
        for c in compiled["checks"]
        if c["check_id"] in required
        for cid in c["targets"]
    }
    for cid in reversed(compiled["build_order"]):
        if cid in targets:
            targets.update(compiled["build_deps"][cid])
    required.update(cid + ".build" for cid in targets)
    components = [c for c in compiled["components"] if c["id"] in targets]
    checks = [c for c in compiled["checks"] if c["check_id"] in required]
    resources = {r for c in components for r in c["requires"]} | {
        r for c in checks for r in c.get("resources", [])
    }
    compiled.update(
        components=components,
        checks=checks,
        required=sorted(required),
        build_order=[k for k in compiled["build_order"] if k in targets],
        resources=[r for r in compiled["resources"] if r["id"] in resources],
    )
    options = state["options"]
    merged = {
        t
        for w in state["plan"]["workstreams"]
        if state["lanes"].get(w["id"], {}).get("status") == "merged"
        for t in w["task_ids"]
    }
    paths = set(options["baseline"]["files"])
    paths.update(
        p
        for t in state["plan"]["tasks"]
        if t["id"] in merged
        for p in t["target_files"]
    )
    design = dict(
        state["design"],
        repo_layout=[f for f in state["design"]["repo_layout"] if f["path"] in paths],
    )
    baseline = dict(options["baseline"], required=sorted(required))
    return (
        design,
        compiled,
        dict(
            options,
            baseline=baseline,
            acceptance_digest=fingerprint(
                [options["acceptance_digest"], stage, sorted(required)]
            ),
        ),
    )


def evidence(stage, report):
    return dict(
        id=stage["id"],
        required=report["baseline"]["required"],
        **{
            k: report[k]
            for k in (
                "passed",
                "commit_sha",
                "acceptance_digest",
                "checks",
                "cleanup",
                "test_summary",
            )
        },
    )


def checkpoint(core, rid, key, produce, *, persist=False):
    """Save validated baseline outputs individually so tiny windows still progress."""
    if not persist and not active.get():
        return produce()
    with core.db() as db:
        row = db.execute(
            "SELECT output FROM execution_outputs WHERE run_id=? AND key=?", (rid, key)
        ).fetchone()
    if row:
        return json.loads(row[0])
    result = produce()
    with core.db() as db:
        db.execute(
            "INSERT OR REPLACE INTO execution_outputs VALUES (?,?,?)",
            (rid, key, json.dumps(result)),
        )
    return result


def route_failure(report):
    from .recovery import classify

    message = report["test_summary"]["stderr"]
    category, _ = classify(message)
    failed = next((row for row in report["checks"] if row["status"] == "failed"), {})
    owners = failed.get("targets", [])
    if category == "contract" or "契约内容" in message:
        owner = "design"
    elif category == "test" or "JSONDecodeError" in message or "验收歧义" in message:
        owner = "qa"
    elif category == "environment" or not failed:
        owner = "environment"
    else:
        owner = "implementation" if owners else "qa"
    return dict(
        owner=owner,
        owners=owners,
        check_id=failed.get("check_id"),
        reason=message[-1300:],
    )


def input_digest(design, plan, options):
    fields = (
        "iteration",
        "project_policy_digest",
        "scope_paths",
        "token_budget",
        "lane_config",
        "recovery",
        "verify_command",
        "coverage_threshold",
        "stage_input",
    )
    inputs = {key: options.get(key) for key in fields}
    inputs["flow"] = (options.get("flow") or {}).get("digest")
    return fingerprint([design, plan, inputs])


def repair_scope(state, route):
    from .iterations import writable

    if route["owner"] != "implementation":
        return []
    merged = {
        tid
        for w in state["plan"]["workstreams"]
        if state["lanes"].get(w["id"], {}).get("status") == "merged"
        for tid in w["task_ids"]
    }
    options = state["options"]
    allowed = writable(state["design"]) - set(options["baseline"]["files"])
    if iteration := options.get("iteration"):
        allowed.intersection_update(iteration["delta"]["files"])
    return sorted(
        {
            p
            for task in state["plan"]["tasks"]
            if task["id"] in merged and task["component_id"] in route["owners"]
            for p in task["target_files"]
            if p in allowed
        }
    )


def needs_patch(state):
    options = state["options"]
    return (
        current(state)
        and options.get("recovery")
        and (options.get("run_budget") or {}).get("repairs")
        and repair_scope(
            state, state.get("report", {}).get("route", {"owner": "manual"})
        )
    )


def repair(core, state):
    """Only an independently reviewed implementation patch can restart verification."""
    from . import recovery
    from .codegen.policy import compact_policy_for_prompt
    from .contracts import Registry
    from .iterations import apply_edits, propose_patch
    from .sandbox import resolve_file

    report = state["report"]
    route = report["route"]
    rid = state["run_id"]
    root = core.workspace(rid)
    allowed = repair_scope(state, route)
    spec = state["design"]["engineering_v2"]
    issue = dict(id=route["check_id"], evidence=route["reason"], owners=route["owners"])
    try:
        if root.git("rev-parse", "HEAD") != report["commit_sha"] or root.git(
            "status", "--porcelain"
        ):
            raise ValueError("工作区与回归提交不一致")
        registry = Registry(spec, root.root)
        registry.assert_frozen(state["options"]["baseline"]["registry"])
        scenario = next((c for c in spec["scenarios"] if c["id"] == issue["id"]), None)
        steps = (
            json.loads(resolve_file(root.root, scenario["spec"]).read_text("utf8"))[
                issue["id"]
            ]
            if scenario
            else []
        )
        policy_brief = compact_policy_for_prompt(
            state["options"].get("project_policy"), allowed
        )
        extra_ctx = dict(steps=steps, policy=policy_brief)
        prior_error = ""
        files = []
        note = ""
        for attempt in range(2):
            context = dict(
                issue,
                steps=steps,
                contracts=registry.context(set(route["owners"]), 64000),
            )
            if prior_error:
                context["previous_patch_error"] = prior_error
            try:
                edits, note = propose_patch(
                    core.provider,
                    root,
                    state["design"],
                    allowed,
                    context,
                    lambda usage: core.emit(
                        rid, "model.usage", dict(node="milestone_repair", usage=usage)
                    ),
                )
                recovery.approve_patch(
                    core,
                    state,
                    root,
                    allowed,
                    edits,
                    [issue],
                    context_extra=extra_ctx,
                )
                files = apply_edits(root, allowed, edits)
                break
            except Exception as exc:
                msg = str(exc)
                non_retryable = any(
                    k in msg
                    for k in ("基线已改变", "工作区与回归提交不一致", "没有可审查的授权修改", "越界")
                )
                window = active.get()
                can_retry = (
                    attempt == 0
                    and not non_retryable
                    and window is not None
                    and window.counts.get("repairs", 0) < window.limits.get("repairs", 0)
                )
                if not can_retry:
                    raise
                window.reserve("repairs")
                prior_error = msg[:800]
        root.git("add", "--", *files)
        root.git("commit", "-m", "Repair failed check " + issue["id"], "--", *files)
        commit = root.git("rev-parse", "HEAD")
        core.emit(
            rid,
            "milestone.repaired",
            dict(issue, commit=commit, files=files, note=note),
        )
        return dict(status="running", main_commit=commit)
    except Exception as exc:
        core.emit(rid, "milestone.blocked", dict(issue, error=str(exc)[:900]))
        return dict(status="awaiting_approval")


def ordered(checks, stages):
    """Keep earlier regression steps ahead of newly introduced checks on a shared lease."""
    rank = {}
    for index, stage in enumerate(stages or []):
        for key in stage["checks"]:
            rank.setdefault(key, index)
    return sorted(checks, key=lambda row: rank.get(row["check_id"], -1))
