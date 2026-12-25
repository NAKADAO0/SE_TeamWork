"""Chat-only trusted local Git imports and read-only verification views.

STUDIO_REPOSITORIES maps administrator-approved IDs to absolute local Git
directories. A worktree is NOT an OS sandbox: only register trusted projects.
"""
import json
import os
from pathlib import Path
import re
import subprocess
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from . import chat_guard, storage
from .iterations import delta_for
from .sandbox import clean_env, resolve_file

BENCHMARK_PATH = Path(__file__).resolve().parents[2] / ".local" / "chat-benchmark.json"


class ImportBody(BaseModel):
    repo_id: str = Field(min_length=1, max_length=100)
    revision: str = Field(default="HEAD", max_length=200)
    committed_only: bool = False
    trusted_local_tests: bool = False
    files: list[str] = Field(default_factory=list, max_length=80)
    change: str = Field(default="", max_length=2400)


def registry():
    try:
        raw = json.loads(os.getenv("STUDIO_REPOSITORIES", "{}"))
        if isinstance(raw, dict):
            return {key: Path(path).resolve() for key, path in raw.items()
                    if isinstance(path, str) and Path(path).is_absolute()
                    and not path.startswith(("//", "\\\\")) and (Path(path) / ".git").is_dir()}
    except (ValueError, OSError):
        pass
    raise HTTPException(503, "本机受信仓库登记表无效")


def git(root, *args, data=None, binary=False):
    env = dict(clean_env(), GIT_CONFIG_GLOBAL=os.devnull,
               GIT_OPTIONAL_LOCKS="0", GIT_NO_REPLACE_OBJECTS="1", GIT_NO_LAZY_FETCH="1")
    result = subprocess.run(["git", "-c", "core.hooksPath=" + os.devnull, "-c", "core.fsmonitor=false",
                             *args], env=env, cwd=root, input=data, capture_output=True, timeout=60)
    if result.returncode:
        raise ValueError("Git 版本不存在或对象不完整")
    return result.stdout if binary else result.stdout.decode().rstrip("\n")


def inspect(root):
    return dict(head=git(root, "rev-parse", "--verify", "HEAD"),
                branch=git(root, "rev-parse", "--abbrev-ref", "HEAD"),
                dirty=bool(git(root, "status", "--porcelain", "--ignore-submodules=all")))


def import_commit(root, path, revision, files):
    if not re.fullmatch(r"[a-zA-Z0-9_][\w./-]*", revision) or ".." in revision:
        raise ValueError("版本名不合法")
    commit = git(root, "rev-parse", "--verify", "--end-of-options", revision + "^{commit}")
    declared = set()
    for row in git(root, "ls-tree", "-rz", commit).split("\0"):
        if not row:
            continue
        meta, name = row.split("\t", 1)
        if not meta.startswith(("100644 ", "100755 ")) or name == ".gitmodules":
            raise ValueError("不支持子模块或链接")
        resolve_file(path, name)
        declared.add(name)
    if not set(files) <= declared:
        raise ValueError("变更范围必须是该版本已有的文件")
    if path.is_relative_to(root):
        raise ValueError("原仓库与内部工作区必须分离")
    path.mkdir(parents=True, exist_ok=False)
    git(path, "init", "-b", "main", "--template=")
    git(path, "config", "core.autocrlf", "false")
    git(path, "config", "core.hooksPath", os.devnull)
    # Transfer only reachable Git objects. Never inherit refs, hooks, remotes or hardlinks.
    pack = git(root, "pack-objects", "--revs", "--stdout", data=(commit + "\n").encode(), binary=True)
    git(path, "index-pack", "--stdin", data=pack)
    git(path, "reset", "--hard", commit)
    for name in declared:
        with resolve_file(path, name).open("rb") as stream:
            if stream.read(48).startswith(b"version https://git-lfs.github.com/spec/v1"):
                raise ValueError("未还原的 LFS 文件无法作为基线")
    return commit, git(path, "rev-parse", "HEAD^{tree}"), sorted(declared)


def attach(store, state, body, *, prepare=False):
    from .execution_api import core_for
    body = ImportBody.model_validate(body)
    if not body.trusted_local_tests:
        raise HTTPException(403, "需确认允许在本机运行受信仓库的测试")
    if not body.files:
        raise HTTPException(422, "请指定允许修改的已有文件")
    root = registry().get(body.repo_id)
    if not root:
        raise HTTPException(404, "未登记的本机仓库")
    engine = core_for(store)
    rid = state.get("id")
    if state.get("iteration") or state.get("repository") or (rid and engine.read(rid)):
        raise HTTPException(409, "版本已绑定基线或已执行")
    parent = "BASE-" + uuid4().hex
    try:
        info = inspect(root)
        if info["dirty"] and not body.committed_only:
            raise HTTPException(409, "仓库有未提交修改，请明确选择仅导入提交")
        commit, tree, names = import_commit(root, engine.directory_for(parent), body.revision, body.files)
        binding = dict(body.model_dump(), **info, baseline_commit=commit, tree=tree, parent=parent,
                       file_count=len(names))
        update = dict(repository=binding, source_mode="brownfield", baseline_commit=commit)
        if state.get("plan_ref") and state.get("detailed_design"):
            ref = state["plan_ref"]
            plan = store.read(ref["plan_id"], ref["revision"])["plan"]
            update["iteration"] = iteration_for(dict(state, **update), plan)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise HTTPException(422, str(exc) if isinstance(exc, ValueError) else "无法读取受信仓库") from exc

    def bind(current):
        current.update(update)
        if not current.get("plan_ref"):
            # Provide the planner with paths only, never local configuration or credentials.
            inventory = [n for n in names if not n.startswith(".") and n.endswith(
                (".py", ".java", ".kt", ".css", ".html", ".ts", ".tsx", ".js", ".cs", ".vue"))]
            current.setdefault("input_attachments", []).append(dict(
                name="repository-layout.json", text=json.dumps(dict(
                    baseline=commit, existing_files=inventory[:250], writable=body.files), ensure_ascii=False)[:60000]))

    if prepare:
        return bind
    return storage.change(store, rid, "repository.pinned", dict(repo_id=body.repo_id, commit=commit),
                          bind, expected=state["sequence"])


def iteration_for(state, plan):
    binding = state["repository"]
    existing = state.get("iteration")
    if existing and existing["parent"] != binding["parent"]:
        return existing
    if not binding.get("trusted_local_tests") or not binding["files"]:
        raise ValueError("导入项目必须确认本机测试并选择允许修改的已有文件")
    delta = delta_for(plan, state["detailed_design"], binding["files"])
    return dict(parent=binding["parent"], baseline=binding["baseline_commit"],
                change=binding["change"] or state["source"], delta=delta)


def lineage(store, rid):
    selected = storage.read(store, rid)
    root = selected.get("project_id") or rid
    versions = []
    for state in storage.list_runs(store, limit=-1):
        if (state.get("project_id") or state["id"]) != root:
            continue
        iteration = state.get("iteration") or {}
        repo = state.get("repository") or {}
        releases = (state.get("git_delivery") or {}).get("releases") or []
        checkpoint = state.get("architecture_checkpoint") or {}
        versions.append(dict(run_id=state["id"], version=state.get("version", 0),
                             parent_run_id=None if repo else iteration.get("parent") or state.get("rerun_from") or state.get("rewind_from"),
                             baseline_commit=repo.get("baseline_commit") or iteration.get("baseline"),
                             delivery_commit=(releases[-1] if releases else checkpoint).get("commit_sha"),
                             repo_id=repo.get("repo_id"), change=iteration.get("change") or repo.get("change")))
    return dict(root_run_id=root, versions=sorted(versions, key=lambda row: row["version"]))


def router(store):
    from .execution_api import core_for
    from .iteration_api import require_local
    routes = APIRouter()
    @routes.get("/repositories")
    def repositories(request: Request):
        require_local(request)
        result = []
        for key, path in registry().items():
            try:
                result.append(dict(repo_id=key, **inspect(path)))
            except (ValueError, OSError, subprocess.SubprocessError):
                continue
        return result

    @routes.post("/runs/{rid}/import-baseline")
    def bind(rid: str, body: ImportBody, request: Request):
        require_local(request)
        return attach(store, storage.read(store, rid), body)

    @routes.get("/runs/{rid}/lineage")
    def versions(rid: str, request: Request):
        require_local(request)
        return lineage(store, rid)

    @routes.get("/runs/{rid}/rtm")
    def matrix(rid: str, request: Request):
        require_local(request)
        return rtm(core_for(store), storage.read(store, rid))

    @routes.get("/chat-benchmark")
    def benchmark(request: Request):
        require_local(request)
        if BENCHMARK_PATH.is_file():
            return json.loads(BENCHMARK_PATH.read_text("utf8"))
        return dict(suite="chat-delivery-v1", status="not_run", passed=0, total=0, cases=[],
                    false_green_rate=None, coverage=None, generated_at=None)
    return routes


def trace_rows(spec, execution, evidence_status, commits):
    """Join explicit IDs only. Never infer test or design links from display titles."""
    engineering = (execution.get("design") or {}).get("engineering_v2") or {}
    requirements = {r["id"]: r for r in spec.get("requirements", []) if r.get("id")}
    for item in engineering.get("requirements", []):
        requirements[item["id"]] = {**requirements.get(item["id"], {}), **item}
    modules = {m["id"]: m for m in spec.get("modules", []) if m.get("id")}
    tasks = (execution.get("plan") or {}).get("tasks", [])
    report = execution.get("report") or {}
    checks = {c["check_id"]: c for c in report.get("checks", [])}
    digest = (execution.get("options") or {}).get("acceptance_digest")
    rows = []
    for rid, requirement in requirements.items():
        links = [t for t in tasks if rid in t.get("requirement_ids", [])]
        gaps, designs, revisions = [], set(), set()
        tests = set(requirement.get("scenarios", []))
        if rid in (report.get("baseline") or {}).get("cases", {}):
            tests.add("case." + rid)
        if not links:
            gaps.append("missing_task")
        for task in links:
            owners = {m for m in task.get("module_ids", []) if m in modules
                      and rid in modules[m].get("requirement_ids", [])}
            if task.get("component_id") in {c["id"] for c in engineering.get("components", [])}:
                owners.add(task["component_id"])
            if not owners:
                gaps.append("missing_design")
            designs.update(owners)
            commit = commits.get(task["id"])
            if commit:
                revisions.add(commit)
            else:
                gaps.append("missing_commit")
            tests.update(task.get("test_ids", []))
        if not tests or tests - checks.keys():
            gaps.append("missing_test")
        if evidence_status != "verified" or not report.get("evidence_id"):
            gaps.append("stale" if evidence_status == "stale" else "unverified")
        for key in tests.intersection(checks):
            check = checks[key]
            if not digest or check.get("commit") != report.get("commit_sha") or check.get("baseline_digest") != digest:
                gaps.append("stale")
            elif check.get("status") != "passed":
                gaps.append("failed")
        rows.append(dict(requirement_id=rid, required=requirement.get("required", True),
                         designs=sorted(designs), tasks=sorted({t["id"] for t in links}),
                         commits=sorted(revisions), tests=sorted(tests), gaps=list(dict.fromkeys(gaps)),
                         status=gaps[0] if gaps else "passed"))
    required = [row for row in rows if row["required"]]
    passed = sum(row["status"] == "passed" for row in required)
    return dict(rows=rows, coverage=passed / len(required) if required else None,
                evidence_id=report.get("evidence_id"), evidence_status=evidence_status,
                releasable=bool(required and passed == len(required) and report.get("passed")
                                and execution.get("status") == "complete" and evidence_status == "verified"),
                orphans=[t["id"] for t in tasks if not set(requirements).intersection(t.get("requirement_ids", []))])


def rtm(engine, state):
    rid = state["id"]
    execution = engine.read(rid) or {}
    report = execution.get("report") or {}
    status, commits = "unverified", {}
    if report.get("evidence_id") and chat_guard.for_run(engine, rid):
        try:
            chat_guard.require(engine, rid, execution, state)
            status = "verified"
        except HTTPException:
            status = "stale"
    if status == "verified":
        box = engine.workspace(rid)
        head = report["commit_sha"]
        reachable = set(box.git("rev-list", head).splitlines())
        tasks = {t["id"]: t for t in execution["plan"]["tasks"]}
        for lane in execution.get("lanes", {}).values():
            if lane.get("status") != "merged":
                continue
            for task in lane.get("tasks", []):
                if task.get("status") != "done":
                    continue
                tid = task["id"]
                commit = (lane.get("sandbox") or {}).get("commit_sha")
                paths = tasks.get(tid, {}).get("target_files", [])
                if not commit and paths:
                    commit = box.git("--literal-pathspecs", "log", "-1", "--format=%H", head, "--", *paths)
                if commit in reachable:
                    commits[tid] = commit
    return trace_rows(state.get("spec") or {}, execution, status, commits)
