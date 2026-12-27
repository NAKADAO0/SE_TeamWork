"""Narrow adaptations for independent browser test infrastructure."""
import ast
import re
from .sandbox import is_workspace_dirty



def adapt(source, frontend):
    """Keep assertion statements intact. Only change harness APIs and locators."""
    changes = {}
    for node in ast.parse(source).body:
        if not isinstance(node, ast.FunctionDef) or not node.name.startswith("test_ac_"):
            continue
        original = ast.get_source_segment(source, node)
        candidate = original.replace("httpx.Client(cookies=client.cookies,",
                                     "httpx.Client(cookies=dict(client.cookies),")
        if "element('article'" in frontend and "loan.reader_name" in frontend:
            candidate = candidate.replace("page.get_by_role('row').filter(has_text=",
                                          "page.locator('tr, [role=row], article').filter(has_text=")
        if "page.locator('tr, [role=row], article')" in candidate:
            candidate = candidate.replace("page.goto(base_url)", "page.goto(base_url, wait_until='networkidle')")
        if "chrome://settings/appearance" in candidate:
            candidate = re.sub(r"browser = playwright\.chromium\.launch\(\)\n( +)try:\n( +)context = browser\.new_context\(\)",
                               r"browser = playwright.chromium.launch_persistent_context('', channel='chromium')\n\1try:\n\2context = browser", candidate)
        if candidate != original:
            changes[node.name] = (original, candidate)
    return changes


def apply(source, changes):
    for original, candidate in changes.values():
        if source.count(original) != 1:
            raise ValueError("ambiguous harness patch")
        source = source.replace(original, candidate, 1)
    ast.parse(source)
    return source


def requested(state):
    import os
    name = os.getenv("WF_QA_HARNESS_FILE", "")
    if (os.getenv("WF_SUPERVISE_RUN") == state.get("run_id")
            and state["options"].get("turbo") and name in state["options"].get("browser_checks", {})
            and re.fullmatch(r"tests/(?:[A-Za-z0-9_]+/)*test_\w+\.py", name)):
        return name


def revise(engine, state, name):
    from . import acceptance, contract_gate as gate, qa_incremental as qa
    from .sandbox import resolve_file, Sandbox
    import copy
    import tempfile
    rid = state["run_id"]
    root = engine.workspace(rid)
    opts = copy.deepcopy(state["options"])
    files = gate.sources(root.root, [i["path"] for i in state["design"]["repo_layout"]])
    original = files[name]
    if (acceptance.fingerprint(original) != opts["baseline"]["files"][name]
            or is_workspace_dirty(root) or root.git("rev-parse", "HEAD") != state["main_commit"]):
        raise ValueError("QA revision requires a clean verified baseline")
    changes = adapt(original, "\n".join(v for p,v in files.items() if p.endswith(".js")))
    if not changes:
        return {}
    candidate = apply(original, changes)
    doc = opts["project_policy"]["structured"]
    pairs = [p for p in gate.criteria(doc) if gate.test_name(p[1]["ac_id"]) in changes]
    if len(pairs) != len(changes) or gate.test_errors(pairs, candidate):
        raise ValueError("QA revision violates acceptance contract")
    engine._step(state, "browser_qa", "running", f"{name} 候选版本运行时验证")
    with tempfile.TemporaryDirectory() as tmp:
        box = Sandbox(tmp)
        for path, text in files.items():
            if not path.startswith(("app/", "tests/")):
                continue
            target = resolve_file(box.root, path)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(candidate if path == name else text, encoding="utf8")
        result = box.run("python -m pytest -q --tb=short " + name, opts["timeout"], measure_coverage=True)
        if (result.get("exit_code") != 0 or result.get("timed_out") or result.get("skipped")
                or result.get("failed") or not result.get("passed")):
            raise ValueError("候选版本运行未通过 " + str(result.get("stdout"))[:1200])
    engine._step(state, "browser_qa", "running", f"{name} 实测通过 {result['passed']} 项，独立复审")
    fixtures = {k:v for k,v in files.items() if k.endswith("conftest.py")}
    matrix = gate.audit(doc, "tests", {name:qa._select(candidate,set(changes)), **fixtures},
                        provider=engine.provider, subset=pairs)
    if {r["ac_id"] for r in matrix["rows"] if r["passed"] and r.get("evidence")} != {a["ac_id"] for _,a in pairs}:
        raise ValueError("独立复审未通过 " + str([r for r in matrix["rows"] if not r["passed"]])[:800])
    if is_workspace_dirty(root) or root.git("rev-parse", "HEAD") != state["main_commit"]:
        raise ValueError("QA revision raced with workspace changes")
    root.write_files([dict(path=name,content=candidate)], [name], source="independent_qa")
    root.git("add", "--", name)
    root.git("commit", "-m", "Revise independently verified browser harness", "--", name)
    opts["baseline"]["files"][name] = acceptance.fingerprint(candidate)
    opts["acceptance_digest"] = acceptance.fingerprint([opts["acceptance_digest"], opts["baseline"]["files"]])
    commit = root.git("rev-parse", "HEAD")
    engine.emit(rid, "qa.harness_verified", dict(file=name, commit=commit, previous=state["main_commit"],
                passed=result["passed"], review=matrix, acceptance_digest=opts["acceptance_digest"]))
    return dict(options=opts, main_commit=commit)


def route_ui_failure(engine, state, name):
    from . import recovery, arbitration
    rid = state["run_id"]
    history = recovery.history(engine, rid)
    if any(e["kind"] == "ui_runtime_repair" and e["source"] == name for e in history):
        return {}
    with engine.db() as db:
        row = db.execute("SELECT body FROM execution_events WHERE run_id=? AND type='execution.error' ORDER BY seq DESC LIMIT 1", (rid,)).fetchone()
    import json
    error = json.loads(row[0]).get("error", "") if row else ""
    if not (error.startswith("候选版本运行未通过") and name.split("/")[-1] in error
            and "Locator expected to contain text" in error and "Actual value:" in error):
        return {}
    targets = [(w["id"], t["id"], p) for w in state["plan"]["workstreams"]
               for t in state["plan"]["tasks"] if t["id"] in w["task_ids"]
               for p in t.get("target_files", []) if p.endswith(".js") and p.startswith("app/")]
    if len(targets) != 1:
        return {}
    lane, task, path = targets[0]
    if state["lanes"][lane]["status"] != "merged" or arbitration.pending(history, lane):
        return {}
    cfg = engine.config(rid, lane)
    worker = engine.worker.get_state(cfg).values
    box = engine.workspace(rid).worktree(lane)
    if path not in worker["lane"]["allowed_files"] or is_workspace_dirty(box):
        return {}
    box.git("merge", "--ff-only", "main")
    note = dict(task_id=task, file_path=path, line_number=1, verifier_repair=True,
                comment=error + " 实测存在偶发失败，检查并行列表加载先后顺序、关联数据回填后的重新渲染，保留原断言及权限检查。")
    engine.worker.update_state(cfg, dict(options=state["options"], error="", retry_count=0,
        constraints=[*worker.get("constraints", []), note], status="awaiting_approval"), as_node="generator_node")
    recovery.record(engine,rid,lane,"ui_runtime_repair",state["main_commit"],dict(actor="superagent",source=name))
    return dict(lanes={lane:dict(state["lanes"][lane],status="pending")})


def proposal(state):
    import os, json
    from pathlib import Path
    path = os.getenv("WF_QA_PROPOSAL")
    if not path or os.getenv("WF_SUPERVISE_RUN") != state.get("run_id") or not state["options"].get("turbo"):
        return None
    data = json.loads(Path(path).read_text(encoding="utf8"))
    if data["run"] == state["run_id"] and data["commit"] == state.get("main_commit"):
        return data
    # A reviewed implementation repair may land between proposing the tests and running them.
    if data["run"] == state["run_id"] and data.get("expected_sources") and not state["options"].get("smoke_inputs"):
        from .acceptance import fingerprint
        from .sandbox import resolve_file
        root = Path(state["blackboard"]["workspace_root"])
        if all(fingerprint(resolve_file(root,p).read_text(encoding="utf8")) == digest
               for p,digest in data["expected_sources"].items()):
            return dict(data,commit=state["main_commit"])


def supplement(scenarios, fixtures):
    import copy
    result = copy.deepcopy(scenarios)
    for index, values in fixtures.items():
        if not re.fullmatch(r"[0-9]+[.][0-9]+", index):
            raise ValueError("invalid smoke step")
        i, j = map(int,index.split("."))
        step = result[i]["steps"][j]
        if set(values) - {"headers","anonymous","json"} or any(step.get(k) is not None for k in values):
            raise ValueError("only absent smoke inputs can be supplied")
        step.update(values)
    return result


def changed_tests(before, after):
    def split(code):
        tests, rest = {}, []
        for node in ast.parse(code).body:
            if isinstance(node,ast.FunctionDef) and node.name.startswith("test_"):
                if node.name in tests:
                    raise ValueError("duplicate test")
                tests[node.name] = node
            else:
                rest.append(ast.dump(node))
        return tests, rest
    old, common = split(before)
    new, updated = split(after)
    if common != updated or old.keys() != new.keys():
        raise ValueError("QA proposal changed shared fixtures or test inventory")
    for name,node in new.items():
        if ast.dump(node) == ast.dump(old[name]):
            continue
        def assertions(fn):
            return sum(isinstance(n,ast.Assert) or isinstance(n,ast.Call) and ast.unparse(n.func)=="expect"
                       for n in ast.walk(fn))
        if (assertions(node) < assertions(old[name]) or [ast.dump(d) for d in node.decorator_list] != [ast.dump(d) for d in old[name].decorator_list]
                or any(isinstance(n,ast.Attribute) and n.attr in ("skip","xfail") for n in ast.walk(node))):
            raise ValueError("test protections changed: "+name)
        yield name, ast.unparse(node)


def verify_proposal(engine, state, data):
    from . import acceptance, contract_gate as gate
    from .smoke_runner import run_smoke
    from .sandbox import resolve_file, Sandbox
    import tempfile, copy
    rid = state["run_id"]
    root = engine.workspace(rid)
    opts = copy.deepcopy(state["options"])
    doc = opts["project_policy"]["structured"]
    def clean():
        if (is_workspace_dirty(root) or root.git("rev-parse","HEAD") != data["commit"]
                or acceptance.inspect_files(root.root,state["design"],state["options"],final=False)):
            raise ValueError("验收版本已变化，请重新核对候选版本")
    clean()
    files = gate.sources(root.root,[i["path"] for i in state["design"]["repo_layout"]])
    changed, selected = {}, {}
    for path,code in data["tests"].items():
        if path not in opts["baseline"]["files"] or not re.fullmatch(r"tests/(?:[A-Za-z0-9_]+/)*test_[a-zA-Z0-9_]+[.]py",path):
            raise ValueError("not a frozen test")
        diff = dict(changed_tests(files[path],code))
        if diff:
            changed[path] = code
            helpers = [ast.unparse(n) for n in ast.parse(code).body
                       if not isinstance(n, ast.FunctionDef) or not n.name.startswith("test_")]
            selected[path] = "\n".join([*helpers,*diff.values()])
    pairs = [p for p in gate.criteria(doc) if any("def "+gate.test_name(p[1]["ac_id"])+"(" in text
                                                 for text in selected.values())]
    if not pairs and changed:
        pairs = list(gate.criteria(doc))
    if not pairs and data.get("fixtures"):
        pairs = [p for p in gate.criteria(doc) if p[1].get("verify_method")=="live_http_smoke"]
    if not pairs:
        raise ValueError("missing independent review criteria")
    fixtures = data.get("fixtures",{})
    smoke = supplement(state["design"]["smoke_scenarios"],fixtures)
    timeout = min(300,max(opts["timeout"],len(opts.get("browser_checks",{}))*opts["timeout"]))
    engine._step(state,"browser_qa","running","独立验收候选版本：完整 pytest、覆盖率和冒烟验证")
    with tempfile.TemporaryDirectory() as tmp:
        box = Sandbox(tmp,guard=getattr(root,"guard",None))
        assets = {}
        if opts.get("browser_package"):
            from .web_assets import verified_files
            assets = verified_files(root.root)
        for path,code in {**files,**changed,**assets}.items():
            p = resolve_file(box.root,path)
            p.parent.mkdir(parents=True,exist_ok=True)
            p.write_text(code,encoding="utf8")
        result = box.run("python -m pytest -q --tb=short",timeout,measure_coverage=True)
        if not acceptance.assess(result,opts):
            raise ValueError("版本实测失败 "+str(result.get("stdout"))[:1200]+str(result.get("stderr"))[-400:])
        checks = run_smoke(box,smoke,opts["timeout"])
        if len(checks)!=len(smoke) or not all(c["passed"] for c in checks):
            raise ValueError("冒烟失败 "+str([c for c in checks if not c["passed"]])[:600])
    engine._step(state,"browser_qa","running",f"候选通过 {result['passed']} 项，冒烟 {len(checks)} 项，独立复审")
    selected.update({k:v for k,v in files.items() if k.endswith("conftest.py")})
    if fixtures:
        selected["smoke_scenarios"] = smoke
        selected["smoke_results"] = checks
        for path,text in files.items():
            if path.startswith("tests/test_") and path not in selected:
                selected[path] = text
    selected["runtime_evidence"] = dict(passed_cases=result.get("passed_cases",[]),
                                        coverage=result.get("coverage"), smoke=[c["name"] for c in checks])
    previous = data.get("prior_artifact", {})
    cached = {}
    if previous and not fixtures:
        import json
        with engine.db() as db:
            prior_rows = db.execute("SELECT body FROM execution_events WHERE run_id=? AND type='qa.revision_review' ORDER BY seq DESC",(rid,)).fetchall()
        for raw, in prior_rows:
            event = json.loads(raw)
            if event.get("base") == data["commit"]:
                cached = reusable_rows(previous, selected, event["review"], doc)
                if cached:
                    break
    pending = [p for p in pairs if p[1]["ac_id"] not in cached]
    matrix = gate.audit(doc,"tests",selected,provider=engine.provider,subset=pending)
    matrix["rows"].extend(cached[p[1]["ac_id"]] for p in pairs if p[1]["ac_id"] in cached)
    matrix["reused"] = sorted(cached)

    engine.emit(rid,"qa.revision_review",dict(review=matrix,base=data["commit"]))
    rejected = [r for r in matrix["rows"] if not r["passed"] or not r.get("evidence")]
    if rejected or len(matrix["rows"]) != len(pairs):
        raise ValueError("验收复审未通过 "+str(rejected)[:1200])
    clean()
    if changed:
        root.write_files([dict(path=k,content=v) for k,v in changed.items()],list(changed),source="independent_qa")
        root.git("add","--",*changed)
        root.git("commit","-m","Verify revised acceptance fixtures and browser interactions","--",*changed)
    opts["baseline"]["files"].update({k:acceptance.fingerprint(v) for k,v in changed.items()})
    opts["smoke_inputs"] = fixtures
    opts["timeout"] = timeout
    opts["acceptance_digest"] = acceptance.fingerprint([opts["acceptance_digest"],opts["baseline"]["files"],fixtures])
    commit = root.git("rev-parse","HEAD")
    engine.emit(rid,"qa.harness_verified",dict(commit=commit,previous=data["commit"],review=matrix,
        passed=result["passed"],coverage=result["coverage"],smoke=checks,acceptance_digest=opts["acceptance_digest"]))
    return dict(options=opts,main_commit=commit)


def reusable_rows(previous, current, matrix, doc):
    from . import contract_gate as gate
    if (gate.fingerprint(previous) != matrix["artifact"] or gate.fingerprint(doc) != matrix["contract"]
            or matrix["stage"] != "tests" or matrix["version"] != gate.VERSION):
        return {}
    def parts(files):
        shared, cases = {}, {}
        for path,code in files.items():
            if path == "runtime_evidence":
                continue
            shared[path] = []
            for n in ast.parse(code).body:
                if isinstance(n,ast.FunctionDef) and n.name.startswith("test_ac_"):
                    cases[n.name] = (path,ast.dump(n))
                else:
                    shared[path].append(ast.dump(n))
        return shared, cases
    shared, old = parts(previous)
    updated, new = parts(current)
    if shared != updated:
        return {}
    return {r["ac_id"]:r for r in matrix["rows"] if r["passed"] and r.get("evidence")
            and old.get(gate.test_name(r["ac_id"])) == new.get(gate.test_name(r["ac_id"]))
            and gate.test_name(r["ac_id"]) in new}
