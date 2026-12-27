"""Speculate on one immutable prompt. Only the regular worker may write or approve files."""
import json
import re
from contextvars import copy_context
from dataclasses import dataclass
from concurrent.futures import Future

from . import acceptance, execution_limits, long_runs, provenance, supervisor
from .codegen import module_coder
from .file_scopes import scopes, overlap
from .sandbox import resolve_file, uses_maven

_SENSITIVE = re.compile(r"auth|secret|credential|payment|permission|security|migrat|password|billing|deploy|支付|权限|鉴权|密钥|迁移", re.I)


def low_risk(task):
    paths = task.get("target_files") or []
    return (task.get("kind") not in ("verification", "integration", "contract", "scaffold")
            and task.get("start_when", "quick") == "quick"
            and not task.get("high_risk") and task.get("risk_level", "low") == "low"
            and task.get("risk", "low") == "low" and not task.get("requires_approval")
            and paths and all(p.endswith(".py") and p.split("/")[-1] not in
                              ("main.py", "app.py", "settings.py", "__init__.py") for p in paths)
            and not _SENSITIVE.search(str(task.get("title", "")) + " ".join(paths)))


def fingerprint(messages, options):
    payload = json.loads(messages[1]["content"])
    # Automatically issued delivery receipts only exist after merge. Keep all human notes.
    payload["constraints"] = [c for c in payload["constraints"] if not (
        isinstance(c, dict) and c.get("scope") == "handoff" and set(c) == {"scope", "comment"}
        and re.fullmatch(r"已交付的上游工作包 .+ · [a-f0-9]{12}", c["comment"]))]
    return acceptance.fingerprint([options.get("acceptance_digest"), messages[0], payload])


@dataclass
class Candidate:
    parent: str
    child: str
    files: dict
    prompt: str
    future: Future
    merged: bool = False


class Drafts:
    def __init__(self, pool):
        self.pool = pool
        self.armed = None
        self.pending = None

    def arm(self, core, state, parent):
        self.armed = None
        opts = state["options"]
        design = state["design"]
        if (opts.get("parallelism", 4) < 2
                or not opts.get("dynamic_dispatch", True) or opts.get("iteration")
                or opts.get("run_budget") or supervisor.mode(opts) != "off"
                or design.get("engineering_v2") or uses_maven(design)
                or design["target_stack"].get("backend") not in (None, "fastapi", "python-cli")
                or any(v["status"] == "awaiting_approval" for v in state["lanes"].values())):
            return
        plan = state["plan"]
        tasks = {t["id"]: t for t in plan["tasks"]}
        if not all(low_risk(tasks[k]) for k in parent["task_ids"]):
            return
        deps = core._deps(state)
        merged = {k for k,v in state["lanes"].items() if v["status"] == "merged"}
        stage = long_runs.current(state)
        paths = scopes(plan)
        key = parent["id"]
        for child in plan["workstreams"]:
            cid = child["id"]
            if (cid in state["lanes"] or deps[cid] - merged != {key}
                    or (stage and cid not in stage["lanes"]) or len(child["task_ids"]) != 1
                    or child.get("start_when", "quick") != "quick"
                    or child.get("risk_level", "low") != "low" or child.get("high_risk")
                    or child.get("risk", "low") != "low" or child.get("requires_approval")
                    or not low_risk(tasks[child["task_ids"][0]])):
                continue
            routes = opts.get("flow", {}).get("routes", {})
            if any(routes.get(prefix + cid) for prefix in ("l2:", "l3:")):
                continue
            reads, writes = paths[key]
            if overlap(reads | writes, paths[cid][1]):
                continue
            payload = core._payload(state, child)
            if payload["options"].get("coding_worker"):
                continue
            self.armed = key, payload
            return

    def start(self, core, state, sandbox):
        if not self.armed or self.armed[0] != state["lane"]["id"]:
            return
        key, payload = self.armed
        self.armed = None
        if state.get("retry_count") or self.pending:
            return
        rid, cid = state["run_id"], payload["lane"]["id"]
        try:
            worker = core._worker_input(payload)
            lane, opts = worker["lane"], worker["options"]
            if any(p in state["lane"]["allowed_files"] for p in lane["allowed_files"]):
                return
            paths = sorted(set(lane["allowed_files"]) - acceptance.frozen_paths(opts))
            if not paths or any(resolve_file(sandbox.root, p).exists() for p in paths):
                return
            # Static check only. Policy, frozen assets and contracts were checked by _gate.
            parent = state["lane"]["allowed_files"]
            if not parent or any(not p.endswith(".py") for p in parent):
                return
            for path in parent:
                data = resolve_file(sandbox.root, path).read_bytes()
                if not data.strip():
                    return
                compile(data, path, "exec", dont_inherit=True)
            inputs = set(parent) | set(lane["tasks"][0].get("read_files") or [])
            files = {p: provenance.sha(resolve_file(sandbox.root, p)) for p in inputs}
            if not all(files.values()):
                return
            view = dict(lane, allowed_files=paths)
            scope = lane["task_ids"][0]
            if opts.get("milestones") or ("qa_budget" in opts and worker["design"]["target_stack"].get("backend") == "fastapi"):
                split = len(paths) > 1
                batch = paths[:1] if split else paths
                messages, _ = core._batch_prompt(worker, lane, batch, view, split, sandbox)
                scope += ":" + ",".join(batch)
            else:
                ctx = core._context(worker, sandbox)["context"]
                messages = module_coder.messages(view, ctx, worker["constraints"], worker["design"])
            digest = fingerprint(messages, opts)
        except (ValueError, SyntaxError, OSError):
            return

        def produce():
            def usage(value):
                core.emit(rid, "model.usage", dict(node="quick_draft", workstream_id=cid, usage=value))
            with execution_limits.task_scope(lane["task_ids"][0]):
                if limits := execution_limits.active.get():
                    limits.reserve(("generations", scope))
                return module_coder.generate(messages, core.provider, usage)

        core.emit(rid, "draft.started", dict(parent=key, lane=cid, digest=digest))
        self.pending = Candidate(key, cid, files, digest, self.pool.submit(copy_context().run, produce))

    def reject(self, core, rid, parent):
        item = self.pending
        if item and item.parent == parent:
            self.pending = None
            item.future.cancel()
            core.emit(rid, "draft.discarded", dict(lane=item.child, reason="upstream"))

    def confirm(self, core, rid, lanes):
        item = self.pending
        if item and not item.merged:
            if lanes.get(item.parent, {}).get("status") != "merged":
                self.reject(core, rid, item.parent)
            else:
                item.merged = True

    def take(self, core, state, messages, sandbox):
        item = self.pending
        if not item or item.child != state["lane"]["id"]:
            return None
        self.pending = None
        rid = state["run_id"]
        if (not item.merged or state.get("retry_count") or state.get("feedback")
                or item.prompt != fingerprint(messages, state["options"])
                or any(provenance.sha(resolve_file(sandbox.root, p)) != value
                       for p, value in item.files.items())):
            item.future.cancel()
            core.emit(rid, "draft.discarded", dict(lane=item.child, reason="changed_inputs"))
            return None
        try:
            result = item.future.result()
        except Exception:
            core.emit(rid, "draft.discarded", dict(lane=item.child, reason="generation"))
            return None
        core.emit(rid, "draft.reused", dict(lane=item.child, digest=item.prompt))
        return result
