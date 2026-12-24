"""Opt-in real model run from a requirement file to a verified local source archive."""

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.__main__ import _load_dotenv
from backend.app.planner.providers import HttpProvider
from backend.studio.acceptance import valid_evidence
from backend.studio.blueprint import compile_design
from backend.studio.execution_core import ExecutionCore
from backend.studio.flow import compile_flow
from backend.studio.iterations import ask
from backend.studio.long_runs import compile_stages
from backend.studio.models import DetailedDesign


def save(path, obj):
    path.write_text(json.dumps(obj, indent=2, ensure_ascii=False), encoding="utf8")


def plan_project(provider, demand, engine, usage):
    prompt = """从需求完成详细设计、拆分工作包及验收。只输出 JSON 对象，顶层必须恰好三个键 design、plan、milestones，注意 milestones 是独立顶层字段。role 只能是 contract,backend,frontend,test。
design 结构为 title,summary,introduction:{purpose},overview:{scope},flows:[{name,steps:字符串数组}],
repo_layout:[{path,role,owner_module:组件id,responsibility}],engineering_v2。
双端最小技术方案，服务端 service 目录仅 main.py (backend, FastAPI main:app, SQLite 使用工作目录文件, /health)、
api.json(contract,完整 OpenAPI JSON) 和一个 http 场景 JSON(test)。
web 目录仅 index.html(内联JS CSS)、build.mjs、server.mjs (均 frontend, Node 内置库，
构建复制到 dist，监听127.0.0.1 PORT，根路径返回页面，API原样转发至 WF_SERVICE_URL)，以及一个 browser 场景 JSON(test)。
每个按钮固定唯一且不同的 CSS id，不得复用。服务端必须数据库唯一约束防并发冲突。查询结果每条记录必须独立渲染在一个子元素（如 <li> 或 <div>）中，仅展示稳定业务字段并用单空格分隔，不包含数据库自增 ID，且明确例子。浏览器场景严禁依赖或断言数据库自增 ID（因为累计验收多场景共享数据库）。使用文本输入框。
在 summary、flows 和文件职责中明确所有 API 路径、状态码、请求及响应字段，页面固定 CSS id、操作顺序和每步精确提示文案，供独立开发和 QA 对齐。
engineering_v2={schema_version:2,components:[{id:service,root:service,adapter:python.pytest,health_path:/health,provides:[api]},
{id:web,root:web,adapter:web.node,health_path:/,consumes:[api]}],contracts:[{id:api,source:service/api.json,kind:openapi,version:1}],
requirements:[{id,scenarios:场景ID数组}],scenarios:[{id,driver:http,spec:服务端测试文件路径,targets:[service],contracts:[api]},
{id,driver:browser,spec:网页测试文件路径,targets:[web,service]}],profiles:{local:{required:[]}}}，id 均英文。只生成两个场景，分别 service/http.json 和 web/browser.json 各一个长步骤数组，按顺序覆盖所有功能，禁止拆成多个场景，严禁使用 .py 作为场景文件。采用稳定返回字段和固定文案，查询单条预约使用完整固定文本。场景 ID 必须都被需求引用。
plan={tasks:[{id,title,description,acceptance:字符串数组,component_id,requirement_ids:需求ID数组,kind:implementation或verification,
target_files:数组,test_files:数组,depends_on:[{task_id}]}],workstreams:[{id,title,summary,layer:整数,task_ids:数组}]}。
每个文件仅一个任务写入，路径均含目录前缀。每个工作包一个任务，层0仅契约，层1服务端实现，层2服务端验证，
层3前端实现，层4前端验证，严格链式依赖。验证任务只写test_files，其他只写target_files。每个任务均输出两个数组。
milestones=[{id,lanes:层1和2工作包id数组,checks:[http场景ID]},{id,lanes:层3和4工作包id数组,checks:[browser场景ID]}]。"""
    error = ""
    for _ in range(4):
        result = ask(
            provider,
            prompt,
            dict(requirement=demand, previous_error=error),
            usage.append,
        )
        try:
            design = DetailedDesign.model_validate(result["design"]).model_dump(
                by_alias=True
            )
            plan = result["plan"]
            specs = design["engineering_v2"]["scenarios"]
            if (
                len(specs) != 2
                or {c["driver"] for c in specs} != {"http", "browser"}
                or any(not c["spec"].endswith(".json") for c in specs)
            ):
                raise ValueError(
                    "仅允许一个 HTTP 和一个 browser 场景，场景文件必须以 .json 结尾"
                )
            engine.validate(design, plan)
            opts = dict(
                timeout=100,
                token_budget=16000,
                recovery=True,
                max_retries=2,
                milestones=result["milestones"],
                run_budget=dict(calls=45, seconds=1500, repairs=5),
            )
            opts["flow"] = compile_flow(plan, design, opts, {})
            compile_stages(
                design,
                plan,
                opts["flow"]["deps"],
                opts["milestones"],
                compile_design(design, plan)["required"],
            )
            return dict(design=design, plan=plan, options=opts)
        except (KeyError, TypeError, ValueError) as exc:
            error = str(exc)[:1200]
            print(error, flush=True)
    raise ValueError(error)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument(
        "--demand", type=Path, default=ROOT / "examples/reservation-demand.txt"
    )
    args = parser.parse_args()
    if os.getenv("E2E_ALLOW_REAL") != "1":
        parser.error(
            "Set E2E_ALLOW_REAL=1 to call the configured model and run generated code"
        )
    _load_dotenv(ROOT / ".env")
    folder = args.directory.resolve()
    provider = HttpProvider.from_env()
    engine = ExecutionCore(folder / "state", provider)
    rid = "RUN-LIVE"
    demand = args.demand.read_text("utf8")
    binding = folder / "input.json"
    try:
        if not binding.exists():
            usage = []
            project = plan_project(provider, demand, engine, usage)
            save(
                binding,
                dict(
                    demand=demand,
                    model=os.environ["PM_MODEL"],
                    usage=usage,
                    project=project,
                ),
            )
        data = json.loads(binding.read_text("utf8"))
        if data["demand"] != demand or data["model"] != os.environ["PM_MODEL"]:
            raise ValueError("需求或模型已变化，请使用新目录")
        print("Executing", data["model"], flush=True)
        result = engine.execute(rid, **data["project"])
        report = result.get("report") or {}
        evidence = {
            k: result.get(k)
            for k in (
                "status",
                "model_usage",
                "regressions",
                "lane_failures",
                "budget_stop",
                "observability",
            )
        }
        evidence.update(
            model=data["model"],
            planning_usage=data["usage"],
            interventions=[
                {
                    k: row.get(k)
                    for k in ("lane", "task", "edited", "comment", "recheck")
                }
                for row in result.get("recovery_log", [])
                if row["kind"] == "takeover"
            ],
            demand=demand,
            report={
                k: report.get(k)
                for k in (
                    "commit_sha",
                    "acceptance_digest",
                    "checks",
                    "cleanup",
                    "test_summary",
                )
            },
        )
        save(folder / "evidence.json", evidence)
        root = engine.workspace(rid)
        commit = (
            root.git("rev-parse", "HEAD") if result["status"] == "complete" else None
        )
        if (
            result["status"] != "complete"
            or not report.get("cleanup")
            or root.git("status", "--porcelain")
            or not valid_evidence(
                report, commit, result["options"]["acceptance_digest"]
            )
        ):
            raise RuntimeError(
                (
                    result["status"],
                    report.get("test_summary"),
                    result.get("lane_failures", []),
                )
            )
        archive = folder / "source.zip"
        from backend.studio.release import approved_commit, pack, sha, source_candidate, rebuild, verify_package_bytes
        package,manifest=source_candidate(root,result)
        evidence["rebuild"]=rebuild(package,root,result,folder/"rebuild")
        evidence["manifest"]=manifest
        evidence["manifest_digest"]=manifest.get("manifest_digest")
        archive.write_bytes(package)
        with ZipFile(archive) as zf:
            for item in result["design"]["repo_layout"]:
                name = item["path"]
                if zf.read(name) != (root.root / name).read_bytes():
                    raise ValueError(name)
        if root.git("rev-parse", "HEAD") != commit or root.git("status", "--porcelain"):
            raise ValueError("归档期间工作区已变化")
        pkg_sha = sha(archive.read_bytes())
        evidence["sha256"] = pkg_sha
        # Negative tamper check: replacing any file must reject manifest check and approval reuse.
        first_file = result["design"]["repo_layout"][0]["path"]
        raw_files = {item["path"]: (root.root / item["path"]).read_bytes() for item in result["design"]["repo_layout"]}
        tampered_files = dict(raw_files)
        tampered_files[first_file] = tampered_files[first_file] + b"\n# tamper\n"
        tampered_pkg = pack(tampered_files, manifest)
        tamper_rejected = False
        try:
            verify_package_bytes(tampered_pkg)
        except ValueError:
            tamper_rejected = True
        fake_review = dict(
            downstream_ready=True,
            current=dict(
                mode="live",
                status="approved",
                commit_sha=commit,
                decision={"reviewer": "verify"},
                release_digest=pkg_sha,
                manifest_digest=manifest.get("manifest_digest"),
            ),
        )
        approval_invalidated = (
            approved_commit(fake_review, commit, pkg_sha, manifest.get("manifest_digest")) is not None
            and approved_commit(fake_review, commit, sha(tampered_pkg), manifest.get("manifest_digest")) is None
        )
        evidence["tamper_check"] = dict(
            tampered_file=first_file,
            manifest_rejected=tamper_rejected,
            approval_invalidated=approval_invalidated,
        )
        if not (tamper_rejected and approval_invalidated):
            raise RuntimeError("篡改负向校验未通过")
        save(folder / "evidence.json", evidence)
        print(commit, evidence["sha256"])
    finally:
        engine.close()


if __name__ == "__main__":
    main()
