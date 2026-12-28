"""P4.5: exclusive, commit-bound integration repair and replay."""
import copy
import json
import os
import re
import tempfile
import time
from pathlib import Path

from . import acceptance, arbitration, coding_worker, iterations, long_runs, recovery, supervisor
from .candidate import promote, verify_tree
from .sandbox import Sandbox, command_args, resolve_file, verification_command
from .smoke_runner import SCRIPT


class Blocked(ValueError):
    """Only fixed, non-sensitive reasons are recorded."""


def configure(options):
    options["integration_repair"] = bool(options.get("recovery") and os.getenv("WF_INTEGRATION_REPAIR")=="1")


def enabled(state):
    return bool(state["options"].get("integration_repair") and state["options"].get("recovery"))


def _issues(state):
    return [q for q in state.get("qa",[]) if q.get("key") and q["status"]!="verified"]


def _paths(state, issue):
    tasks=state["plan"]["tasks"]
    known={p for t in tasks for p in t.get("target_files",[])}
    if issue.get("source"):
        return {issue["source"]}
    evidence=issue.get("evidence","")
    paths={p for p in known if re.search(r"(?<![\w./-])"+re.escape(p)+r"(?![\w./-])",evidence)}
    if issue['key'].startswith("test:"):
        test=issue["key"][5:].split("::")[0]
        checks=[t for t in tasks if test in t.get("test_files",[])]
        # A frozen verifier can identify the participants without a traceback.
        direct={d["task_id"] for t in checks for d in t.get("depends_on",[])}
        participants={p for t in tasks if t["id"] in direct for p in t.get("target_files",[])}
        if not paths and len(direct)>=2 and all(len(t.get("target_files",[]))==1 for t in tasks if t["id"] in direct):
            paths=participants
    return paths


def plan(state):
    opts,report=state["options"],state.get("report") or {}
    issues=_issues(state)
    if not issues or any(q["status"]!="open" for q in issues):
        raise Blocked("manual")
    if not report.get("commit_sha") or not report.get("acceptance_digest") or report["acceptance_digest"]!=opts.get("acceptance_digest"):
        raise Blocked("stale")
    if state["design"]["target_stack"].get("backend")!="fastapi" or state["design"].get("engineering_v2"):
        raise Blocked("unsupported")
    tasks=state["plan"]["tasks"]
    streams=state["plan"]["workstreams"]
    merged={w["id"] for w in streams if state["lanes"].get(w["id"],{}).get("status")=="merged"}
    if len(merged)!=len(streams):
        raise Blocked("not_merged")
    merged_tasks={tid for w in streams if w["id"] in merged for tid in w["task_ids"]}
    paths=set()
    for q in issues:
        category=recovery.classify(q.get("evidence",""))[0]
        if not q.get("evidence") or {category,q.get("category")} & {"contract","billing","environment","high_risk","test","review_transport"}:
            raise Blocked("non_code")
        if q.get("checks") and q["checks"][-1].get("commit")!=report["commit_sha"]:
            raise Blocked("stale")
        scope=_paths(state,q)
        if not scope:
            raise Blocked("unknown_owner")
        paths.update(scope)
    protected=acceptance.frozen_paths(opts)|{p for t in tasks for p in t.get("test_files",[])}
    permitted=iterations.writable(state["design"])-protected
    if opts.get("iteration"):
        permitted.intersection_update(opts["iteration"]["delta"]["files"])
    if not paths<=permitted or any(not p.endswith(".py") for p in paths):
        raise Blocked("protected")
    owners=supervisor.integration_owners({"merged_tasks":merged_tasks},paths,tasks)
    expected={t["id"] for t in tasks if paths.intersection(t.get("target_files",[]))}
    if not expected or set(owners)!=expected or not expected<=merged_tasks or any(
        sum(p in t.get("target_files",[]) for t in tasks)!=1 for p in paths):
        raise Blocked("ambiguous_owner")
    owner_lanes={w["id"] for w in streams if expected.intersection(w["task_ids"])}
    from . import codex_worker
    codex_owners = {lane for lane in owner_lanes if codex_worker.selected(state, lane) == codex_worker.BACKEND}
    if codex_owners and codex_owners != owner_lanes:
        raise Blocked("mixed_executor")
    affected=iterations.affected_tasks(state["plan"],state["design"],paths)
    lanes=sorted(w["id"] for w in streams if affected.intersection(w["task_ids"]))
    interfaces=sorted({ref for t in tasks if t["id"] in expected for ref in t.get("contract_refs",[]) or []})
    route="integration_repair" if len(owner_lanes)>1 or any(t.get("kind")=="integration" and t["id"] in expected for t in tasks) else "qa_rework"
    if route=="integration_repair":
        if any(not q["key"].startswith(("test:","smoke:")) for q in issues):
            raise Blocked("not_reproducible")
        # Do not combine unrelated modules merely because two tests failed.
        connected=any(expected <= {d["task_id"] for d in t.get("depends_on",[])} | {t["id"]} for t in tasks)
        shared=set.intersection(*(set(t.get("contract_refs") or []) for t in tasks if t["id"] in expected))
        if not connected and not shared:
            raise Blocked("unrelated")
    roots=sorted({recovery.digest([opts["acceptance_digest"],q["key"],interfaces,q.get("error_type") or q.get("category","code")]) for q in issues})
    return dict(parent_sha=report["commit_sha"],acceptance_digest=opts["acceptance_digest"],
                issue_ids=sorted(q["id"] for q in issues),owners=owners,affected_lanes=lanes,
                allowed_files=sorted(paths),interfaces=interfaces,roots=roots,route=route,
                **({"executor": codex_worker.BACKEND} if codex_owners else {}))


def route(state):
    try:
        return plan(state)["route"]
    except Blocked:
        return "human"


def install(db):
    db.execute("""CREATE TABLE IF NOT EXISTS integration_jobs(
        run TEXT, id TEXT PRIMARY KEY, ticket TEXT NOT NULL, phase TEXT NOT NULL,
        commit_sha TEXT, deadline REAL NOT NULL)""")
    db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS integration_active ON integration_jobs(run)
        WHERE phase IN ('planned','started','prepared','committed')""")
    db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS integration_event ON recovery_log(
        run,revision,json_extract(data,'$.phase')) WHERE kind='integration_repair'""")


def _event(core,db,rid,job,phase,**extra):
    key=job["repair_id"]
    if db.execute("""SELECT 1 FROM recovery_log WHERE run=? AND revision=? AND kind='integration_repair'
                       AND json_extract(data,'$.phase')=?""",(rid,key,phase)).fetchone():
        return
    recovery.record(core,rid,"integration","integration_repair",key,dict(job,phase=phase,**extra),db=db)


def transition(core,rid,job,phase,commit=None,**extra):
    with core.db() as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("UPDATE integration_jobs SET phase=?,commit_sha=coalesce(?,commit_sha) WHERE run=? AND id=?",
                   (phase,commit,rid,job["repair_id"]))
        _event(core,db,rid,job,phase,commit=commit,**extra)


def reserve(core,state,proposed):
    rid=state["run_id"]
    opts=state["options"]
    limits=opts.get("run_budget") or {}
    with core.db() as db:
        db.execute("BEGIN IMMEDIATE")
        rows=db.execute("SELECT ticket,phase,deadline FROM integration_jobs WHERE run=? ORDER BY rowid",(rid,)).fetchall()
        if any(phase not in ("retested","rejected") for _,phase,_ in rows):
            raise Blocked("in_progress")
        history=[json.loads(row[0]) for row in rows]
        if len(rows)>=min(3,limits.get("repairs",3),opts.get("qa_budget",3)):
            raise Blocked("run_budget")
        if any(sum(root in item["roots"] for item in history)>=2 for root in proposed["roots"]):
            raise Blocked("root_budget")
        if rows and rows[-1][1]=="rejected" and history[-1]["parent_sha"]==proposed["parent_sha"]:
            raise Blocked("previous_rejection")
        deadline=rows[0][2] if rows else time.time()+min(1200,limits.get("seconds",1200))
        if deadline<=time.time():
            raise Blocked("timeout")
        attempt=len(rows)+1
        key=recovery.digest([rid,proposed,attempt])
        job=dict(proposed,repair_id=key,attempt=attempt)
        db.execute("INSERT INTO integration_jobs VALUES(?,?,?,'planned',NULL,?)",(rid,key,json.dumps(job),deadline))
        _event(core,db,rid,job,"planned")
    return job,deadline


def _matches(root,job,commit):
    from .sandbox import is_workspace_dirty
    return bool(commit and root.git("rev-parse","HEAD")==commit
                and root.git("show","-s","--format=%P",commit)==job["parent_sha"]
                and root.git("show","-s","--format=%s",commit)=="Integration repair "+job["repair_id"]
                and not is_workspace_dirty(root))


def resume(core,state,root):
    if not enabled(state):
        return None
    rid=state["run_id"]
    with core.db() as db:
        row=db.execute("SELECT ticket,phase,commit_sha FROM integration_jobs WHERE run=? ORDER BY rowid DESC LIMIT 1",(rid,)).fetchone()
    if not row or row[1] not in ("prepared","committed"):
        return None
    job=json.loads(row[0])
    if job["acceptance_digest"]!=state["options"].get("acceptance_digest") or not _matches(root,job,row[2]):
        return None
    if row[1]=="prepared":
        transition(core,rid,job,"committed",row[2])
    return _retesting(state,job,row[2])


def _retesting(state,job,commit):
    qa=copy.deepcopy(state["qa"])
    for issue in qa:
        if issue["id"] in job["issue_ids"]:
            issue.update(status="retesting",commit=commit,owners=job["owners"],repair_id=job["repair_id"])
            if not any(a.get("commit")==commit for a in issue.setdefault("attempts",[])):
                issue["attempts"].append(dict(baseline=job["parent_sha"],commit=commit,repair_id=job["repair_id"]))
    return dict(status="running",main_commit=commit,qa=qa,report={})


def retested(core,state,result):
    if not enabled(state):
        return result
    rid=state["run_id"]
    with core.db() as db:
        row=db.execute("SELECT ticket,commit_sha FROM integration_jobs WHERE run=? AND phase='committed'",(rid,)).fetchone()
    if row:
        job=json.loads(row[0])
        report=result["report"]
        verified={q["id"] for q in result.get("qa",[]) if q.get("verified_at")==row[1] and q["status"]=="verified"}
        if report["commit_sha"]!=row[1] or report.get("acceptance_digest")!=job["acceptance_digest"]:
            raise Blocked("stale_retest")
        resolved=set(job["issue_ids"])<=verified
        if not resolved:
            report["passed"]=False
            result["status"]="failed"
        transition(core,rid,job,"retested",row[1],resolved=resolved,passed=report["passed"])
    return result


PYTEST = """
import json,sys,pytest,coverage
sys.path.insert(0,'.')
class Cases:
    def __init__(self):
        self.passed=[]; self.failed=[]; self.skipped=[]
    def pytest_runtest_logreport(self,report):
        if report.skipped: self.skipped.append(report.nodeid)
        elif report.failed: self.failed.append(report.nodeid)
        elif report.when=='call': self.passed.append(report.nodeid)
cases=Cases()
cov=coverage.Coverage(data_file=None,branch=True,source=['app'],config_file=False)
cov.start()
rc=pytest.main(sys.argv[1:],plugins=[cases])
cov.stop()
print('REPAIR_CASES='+json.dumps(dict(vars(cases),coverage=cov.report())))
sys.exit(rc)
"""


def _check(state,job,box,invoke,before):
    from .sandbox import _pytest_addopts_override
    args=command_args(verification_command(state["design"],state["options"]))
    if args[1:3]!=["-m","pytest"]:
        raise Blocked("unsupported_command")
    tests=invoke(["-c",PYTEST,"-s","-p","no:cacheprovider",*_pytest_addopts_override(box.root),*args[3:]],test=True)
    cases=[json.loads(line[13:]) for line in tests["stdout"].splitlines() if line.startswith("REPAIR_CASES=")]
    if len(cases)!=1 or tests["exit_code"] not in (0,1) or cases[0]["skipped"]:
        raise Blocked("invalid_test_evidence")
    cases=cases[0]
    failed={"test:"+name for name in cases["failed"]}
    passed={"test:"+name for name in cases["passed"]}
    if not tests["exit_code"]:
        scenarios=state["design"].get("smoke_scenarios",[])
        if not scenarios:
            raise Blocked("missing_smoke")
        smoke=invoke(["-c","import sys;sys.path.insert(0,'.')\n"+SCRIPT,json.dumps(scenarios)],test=True)
        rows=[json.loads(line[13:]) for line in smoke["stdout"].splitlines() if line.startswith("SMOKE_RESULT=")]
        if smoke["exit_code"] or len(rows)!=1 or [r["name"] for r in rows[0]]!=[r["name"] for r in scenarios]:
            raise Blocked("invalid_smoke")
        for row in rows[0]:
            (passed if row["passed"] else failed).add("smoke:"+row["name"])
    required={q["key"] for q in _issues(state) if q["id"] in job["issue_ids"] and q["key"].startswith(("test:","smoke:"))}
    if before:
        if not required or failed!=required:
            raise Blocked("not_reproduced")
        return passed
    if tests["exit_code"] or failed or not cases["passed"] or not required<=passed or cases["coverage"]<(state["options"].get("coverage_threshold") or 0):
        raise Blocked("regression")
    return passed


def _guard(core,state,job,root,deadline):
    opts=state["options"]
    from . import codex_worker
    worker_flag = "WF_CODEX_WORKSPACE" if job.get("executor") == codex_worker.BACKEND else "WF_SUPER_AGENT_WORKER"
    if os.getenv("WF_INTEGRATION_REPAIR")!="1" or os.getenv(worker_flag)!="1" or os.getenv("WF_CLI_WATCHDOG","1")!="1" or supervisor.mode(opts)!="bounded":
        raise Blocked("disabled")
    if time.time()>=deadline:
        raise Blocked("timeout")
    from .sandbox import is_workspace_dirty
    if root.git("rev-parse","HEAD")!=job["parent_sha"] or is_workspace_dirty(root):
        raise Blocked("stale")
    current=core.graph.get_state(core.config(state["run_id"])).values
    if opts["acceptance_digest"]!=job["acceptance_digest"] or (current and current["options"].get("acceptance_digest")!=job["acceptance_digest"]):
        raise Blocked("stale")
    if acceptance.inspect_files(root.root,state["design"],opts,final=False):
        raise Blocked("baseline_changed")
    events=recovery.history(core,state["run_id"])
    if any(arbitration.pending(events,key) for key in state["lanes"]):
        raise Blocked("arbitration")


def _candidate(core,state,job,root,work,box,deadline):
    rid=state["run_id"]
    opts=state["options"]
    allowed=job["allowed_files"]
    def cancelled():
        with core.db() as db:
            row=db.execute("SELECT requested FROM execution_pause WHERE run_id=?",(rid,)).fetchone()
        return (bool(row and row[0]) or os.getenv("WF_INTEGRATION_REPAIR")!="1"
                or (job.get("executor") == "codex_workspace" and os.getenv("WF_CODEX_WORKSPACE")!="1"))
    def invoke(args,stdin=b"",test=False):
        left=deadline-time.time()
        if left<=0 or cancelled():
            raise Blocked("cancelled_or_expired")
        response=coding_worker.run_cli(args,box.root,dict(isolated=True,test_data=test,input=stdin,
            timeout=min(left,opts.get("timeout",300)) if test else left),cancel=cancelled)
        if response["reason"]!="exit":
            raise Blocked("process_stopped")
        return response

    original={}
    for name in work.git("ls-files","-z",strip=False).split("\0"):
        if not name:
            continue
        src=resolve_file(work.root,name)
        if not src.is_file() or src.stat().st_nlink!=1:
            raise Blocked("unsafe_tree")
        data=src.read_bytes()
        dest=resolve_file(box.root,name)
        dest.parent.mkdir(parents=True,exist_ok=True)
        dest.write_bytes(data)
        original[name]=data
    if not set(allowed)<=original.keys():
        raise Blocked("missing_source")
    if root.guard:
        for name in allowed:
            root.guard.check_path(root.root,name,allowed)
    issues=_issues(state)
    sources={name:original[name].decode("utf8") for name in allowed}
    from . import codex_worker
    if job.get("executor") == codex_worker.BACKEND:
        prior = _check(state, job, box, invoke, True)
        try:
            changed = codex_worker.integration_candidate(core, state, job, work, deadline, cancelled)
        except codex_worker.Blocked as exc:
            raise Blocked(str(exc)) from exc
        edits = [dict(path=name,before=sources[name],after=value) for name,value in changed.items()]
        promote(box,sources,{**sources,**changed},allowed,acceptance.frozen_paths(opts),
                lambda:{p:resolve_file(box.root,p).read_bytes().decode("utf8") for p in allowed},
                source=codex_worker.BACKEND)
    elif job["route"]=="integration_repair":
        prior=_check(state,job,box,invoke,True)
        script=os.getenv("WF_WORKER_CLI")
        if script and not Path(script).is_absolute():
            raise Blocked("invalid_cli")
        model=None if script else coding_worker.ClaudeCodeProvider.from_env()
        if window:=long_runs.active.get():
            window.reserve("calls")
        req=dict(job,run_id=rid,lane_id="integration",files=sources,allowed=allowed,
                 remaining_s=deadline-time.time(),failure=[dict(case=q["key"],evidence=q["evidence"][-1800:]) for q in issues],
                 contract=[t for t in state["plan"]["tasks"] if t["id"] in job["owners"]])
        response=coding_worker.request_files(core,rid,req,model,Path(script).read_text("utf8") if script else None,invoke,cancelled)
        if response["exit_code"]:
            raise Blocked("worker_failed")
        changed=json.loads(response["stdout"])["files"]
        if not isinstance(changed,dict) or not changed or set(changed)-set(allowed):
            raise Blocked("outside_scope")
        edits=[dict(path=name,before=sources[name],after=value) for name,value in changed.items() if sources[name]!=value]
        promote(box,sources,{**sources,**changed},allowed,acceptance.frozen_paths(opts),lambda:{p:resolve_file(box.root,p).read_bytes().decode("utf8") for p in allowed})
    else:
        from . import qa_checks
        prior=set()
        edits=qa_checks.repair(core,state,box,issues,candidate_files=allowed)
        iterations.apply_edits(box,allowed,edits)
    if not edits:
        raise Blocked("empty_patch")
    files=sorted({e["path"] for e in edits})
    expected=original.copy()
    for p in files:
        data=resolve_file(box.root,p).read_bytes()
        compile(data,p,"exec")
        expected[p]=data
    verify_tree(box.root,expected)
    if acceptance.inspect_files(box.root,state["design"],opts):
        raise Blocked("static_gate")
    recovery.approve_patch(core,state,root,allowed,edits,issues,context_extra=dict(repair_id=job["repair_id"],owners=job["owners"]))
    if not prior<=_check(state,job,box,invoke,False):
        raise Blocked("missing_regression")
    verify_tree(box.root,expected)
    if cancelled():
        raise Blocked("cancelled")
    work.write_files([dict(path=p,content=expected[p].decode("utf8")) for p in files],allowed)
    if set(work.git("diff","--name-only","-z",strip=False).split("\0"))-{""}!=set(files):
        raise Blocked("diff_mismatch")
    work.git("add","--",*files)
    work.git("commit","-m","Integration repair "+job["repair_id"])
    commit=work.git("rev-parse","HEAD")
    if set(work.git("diff","--name-only","-z",job["parent_sha"],commit,strip=False).split("\0"))-{""}!=set(files):
        raise Blocked("diff_mismatch")
    return commit


def execute(core,state,route_name):
    rid=state["run_id"]
    root=core.workspace(rid)
    restored=resume(core,state,root)
    if restored:
        return restored
    job=None
    try:
        proposal=plan(state)
        if proposal["route"]!=route_name:
            raise Blocked("route_changed")
        job,deadline=reserve(core,state,proposal)
        _guard(core,state,job,root,deadline)
        if not coding_worker.isolation_available():
            raise Blocked("isolation")
        transition(core,rid,job,"started")
        with tempfile.TemporaryDirectory(prefix="integration-") as temp:
            path=Path(temp)/"work"
            root.git("worktree","add","--detach",str(path),job["parent_sha"])
            try:
                commit=_candidate(core,state,job,root,Sandbox(path),Sandbox(Path(temp)/"candidate"),deadline)
                _guard(core,state,job,root,deadline)
                transition(core,rid,job,"prepared",commit)
                from . import provenance
                prev = {p: provenance.sha(resolve_file(root.root, p)) for p in job["allowed_files"]}
                root.git("merge","--ff-only",commit)
                if not _matches(root,job,commit):
                    raise Blocked("commit_mismatch")
                for name, before in prev.items():
                    provenance.record(root, name, before, provenance.sha(resolve_file(root.root, name)),
                                      job.get("executor", "integration_repair"), ",".join(job["owners"]))
            finally:
                root.git("worktree","remove","--force",str(path),check=False)
        transition(core,rid,job,"committed",commit)
        return _retesting(state,job,commit)
    except (Exception,long_runs.Exhausted) as exc:
        reason=str(exc) if isinstance(exc,Blocked) else type(exc).__name__
        if job:
            restored=resume(core,state,root)
            if restored:
                return restored
            transition(core,rid,job,"rejected",reason=reason)
        else:
            core.emit(rid,"integration_repair.blocked",dict(reason=reason))
        return dict(status="awaiting_approval")
