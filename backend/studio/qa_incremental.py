"""Check and repair independent Python acceptance tests without regenerating files."""
import ast
import json
import re
import tempfile
from pathlib import Path

from . import contract_gate as gate, debug_agent
from .sandbox import resolve_file


class Progress:
    def __init__(self, core, rid, key):
        self.core, self.rid, self.key = core, rid, "qa-review:" + key

    def load(self):
        if not self.core:
            return {}
        with self.core.db() as db:
            row = db.execute("SELECT output FROM execution_outputs WHERE run_id=? AND key=?",
                             (self.rid, self.key)).fetchone()
        return json.loads(row[0]) if row else {}

    def save(self, code, passed):
        if self.core:
            data = json.dumps(dict(code=code, passed=passed), ensure_ascii=False)
            with self.core.db() as db:
                db.execute("INSERT OR REPLACE INTO execution_outputs(run_id,key,output) VALUES (?,?,?)",
                           (self.rid, self.key, data))


def _spans(code):
    spans = {}
    for node in ast.parse(code).body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_ac_"):
            if node.name in spans:
                raise ValueError(f"验收测试函数重复：{node.name}")
            start = min([node.lineno] + [d.lineno for d in node.decorator_list])
            spans[node.name] = (start - 1, node.end_lineno)
    return spans


def _select(code, selected):
    lines = code.splitlines(keepends=True)
    for name, (start, end) in _spans(code).items():
        if name not in selected:
            lines[start:end] = [""] * (end - start)
    return "".join(lines)


def merge_functions(original, candidate, allowed, *, editable=None):
    """Only transplant function bodies from the failed set. Shared code stays byte-identical."""
    old, new = _spans(original), _spans(candidate)
    lines, proposed = original.splitlines(True), candidate.splitlines(True)
    baseline = original if editable is None else editable
    if _select(baseline, set(old) - allowed).strip() != _select(candidate, set(new) - allowed).strip():
        # Appending a missing test may add blank lines, but never executable content.
        raise ValueError("Debug Agent 修改了共享代码或已通过的验收项")
    updates = []
    for name in allowed:
        if name not in new:
            raise ValueError(f"缺少定向修复函数 {name}")
        start, end = new[name]
        text = "".join(proposed[start:end]).rstrip("\r\n") + "\n"
        if name in old:
            updates.append((*old[name], text))
        else:
            updates.append((len(lines), len(lines), "\n\n" + text))
    for start, end, text in sorted(updates, reverse=True):
        lines[start:end] = [text]
    result = "".join(lines)
    compile(result, "<independent QA>", "exec")
    return result


def _repair(name, code, failures, context, core, rid):
    allowed = {gate.test_name(ac) for ac in failures}
    with tempfile.TemporaryDirectory(prefix="qa-debug-") as tmp:
        root = Path(tmp)
        target = resolve_file(root, name)
        target.parent.mkdir(parents=True, exist_ok=True)
        # The editable file contains just the affected tests and their read-only helpers.
        draft = _select(code, allowed)
        for func in sorted(allowed - _spans(code).keys()):
            draft += f"\n\ndef {func}():\n    raise AssertionError('missing {func}')\n"
        inputs = context.pop("workspace_inputs", {})
        for path, content in {**inputs, **context["fixtures"]}.items():
            if path == name:
                continue
            source = resolve_file(root, path)
            source.parent.mkdir(parents=True, exist_ok=True)
            source.write_text(content, encoding="utf8")
        target.write_text(draft, encoding="utf8")
        detail = ("只允许修改以下未通过的独立测试函数，缺失的函数已放入临时锚点，请完整替换。"
                  "保留已有断言。禁止改动其他函数、全局导入、共享夹具或测试契约。需要导入时在目标函数内部导入。\n"
                  + "\n".join(f"{gate.test_name(ac)} {msg}" for ac, msg in failures.items()))
        result = debug_agent.run_debug_agent(
            core=core, run_id=rid or "qa_contract", workdir=root, stage="qa_contract", lane_id="WP1",
            error_detail=detail, allowed_files=[name], protected_files=list(set(context["fixtures"]) | set(inputs)),
            extra_context=context, budget_scope=",".join(sorted(failures)))
        if result.get("status") != "fixed" or not target.is_file():
            raise ValueError(result.get("error") or result.get("root_cause") or "未产生有效补丁")
        candidate = target.read_text(encoding="utf8")
        if not _spans(candidate).keys() <= allowed:
            raise ValueError("补丁含未授权验收函数")
        patched = merge_functions(code, candidate, allowed, editable=draft)
        if patched == code:
            raise ValueError("补丁没有更改失败项")
        return patched


def review(name, draft, doc, pairs, provider, fixtures, progress, context, self_check, report, core, rid,
           *, defer=None, browser=False):
    state = progress.load()
    code = state.get("code", draft)
    passed = state.get("passed", {})
    by_id = {a["ac_id"]: (r, a) for r, a in pairs}
    if defer is not None:
        ui = [ac for ac, (_, a) in by_id.items() if a.get("verify_method") == "manual_or_browser_check"]
        if ui:
            pending_ui = [ac for ac in ui if ac not in passed]
            defer[name] = dict(ids=ui, pending=pending_ui)
            report(f"{name} 前端合并后执行浏览器验收，待补充 {', '.join(pending_ui) or '无'}")
            for ac in pending_ui:
                del by_id[ac]
    max_rounds = min(debug_agent.max_rounds(), 3) if debug_agent.enabled() else 0
    attempts = dict.fromkeys(by_id, 0)
    failures = {}
    while True:
        pending = [ac for ac in by_id if ac not in passed and ac not in failures]
        batches = []
        for offset in range(0, len(pending), 6):
            batch = pending[offset:offset + 6]
            selected = []
            for ac in batch:
                errors = gate.test_errors([by_id[ac]], code)
                if browser and not errors:
                    source = _select(code, {gate.test_name(ac)})
                    if "playwright" not in source and "selenium" not in source:
                        errors.append("须通过真实浏览器操作已实现的页面，并断言实际交互或布局，不能只验证 HTTP")
                if errors:
                    failures[ac] = "；".join(errors)
                else:
                    selected.append(ac)
            if not selected:
                continue
            report(f"{name} 独立审查 {', '.join(selected)}，已通过 {len(passed)}/{len(by_id)}")
            batches.append(selected)

        from . import review_cache, chat_models, execution_limits
        def audit_batch(i):
            selected = batches[i]
            source = _select(code, {gate.test_name(ac) for ac in selected})
            return gate.audit(doc, "tests", {name: source, **fixtures},
                              provider=review_cache.isolated(provider),
                              subset=[by_id[ac] for ac in selected])

        def persist(i, matrix):
            selected = batches[i]
            rows = {r["ac_id"]: r for r in matrix["rows"]}
            for ac in selected:
                row = rows.get(ac, {})
                if row.get("passed") is True and row.get("evidence"):
                    passed[ac] = row
                else:
                    failures[ac] = row.get("evidence") or "缺少独立审查结果"
            progress.save(code, passed)

        if batches:
            # Only the coordinator mutates the checkpoint; workers read one immutable draft.
            client = (chat_models.provider("review", provider, selector="review")
                      if execution_limits.active.get() else provider)
            review_cache.execute(client, range(len(batches)), dict(chunks=[{} for _ in batches]),
                                 audit_batch, on_result=persist)
        if not failures:
            error = None if defer is not None and name in defer else self_check(code)
            if not error:
                progress.save(code, passed)
                report(f"{name} 已通过 {len(passed)}/{len(by_id)}，保留审查结果")
                return code
            failed_tests = set(re.findall(r"(?:FAILED|ERROR) [^\n]*?::(test_ac_\w+)", error))
            failures = {ac: error for ac in by_id if gate.test_name(ac) in failed_tests}
            if not failures:
                raise ValueError(error)
            for ac in failures:
                passed.pop(ac, None)
            progress.save(code, passed)
        repairable = [ac for ac in failures if attempts[ac] < max_rounds]
        if not repairable:
            break
        # Isolate each verdict. One blocked repair must not discard sibling edits.
        for ac in repairable:
            attempts[ac] += 1
            report(f"{name} Debug Agent 单独修复 {ac}，保留 {len(passed)} 项")
            try:
                patched = _repair(name, code, {ac: failures[ac]}, context([by_id[ac]]), core, rid)
            except (ValueError, SyntaxError) as exc:
                report(f"{ac} 定向补丁未应用：{exc}")
                failures[ac] = f"{failures[ac]}。补丁被拒绝：{exc}"
                continue
            code = patched
            del failures[ac]
            progress.save(code, passed)
    raise ValueError("独立测试未通过：" + "；".join(f"{k} {v}" for k, v in failures.items()))


def dependencies(plan, deps, deferred):
    """Do not dispatch a browser verification lane before the UI owner has merged."""
    frontend, verify = set(), set()
    tasks = {t["id"]: t for t in plan["tasks"]}
    for lane in plan["workstreams"]:
        for tid in lane["task_ids"]:
            task = tasks[tid]
            if any(p.endswith((".html", ".css", ".js", ".tsx", ".vue")) for p in task.get("target_files", [])):
                frontend.add(lane["id"])
            if set(task.get("test_files", [])).intersection(deferred):
                verify.add(lane["id"])
    if not frontend or not verify:
        raise ValueError("浏览器验收缺少前端或验证任务")
    for key in verify:
        deps[key].update(frontend - {key})
    return verify


def finalize_ui(engine, state, root, options):
    """Fill only previously deferred functions before the verification worktree is created."""
    from . import acceptance, qa_checks
    rid = state["run_id"]
    design = state["design"]
    doc = options["project_policy"]["structured"]
    pairs = gate.criteria(doc)
    files = gate.sources(root.root, [i["path"] for i in design["repo_layout"]])
    fixtures = {k: v for k, v in files.items() if k.endswith("conftest.py")}
    if not any(p.endswith(".html") and text.strip() for p, text in files.items()):
        raise ValueError("前端页面尚未实现，不能执行浏览器验收")
    changed = {}
    def report(note):
        engine._step(state, "browser_qa", "running", note)
    for name, item in options["deferred_ui"].items():
        code = files[name]
        if acceptance.fingerprint(code) != options["baseline"]["files"][name]:
            raise ValueError(f"验收文件意外变化 {name}")
        targets = [pair for pair in pairs if pair[1]["ac_id"] in item["pending"]]
        if not targets:
            continue
        def context(failed):
            value = qa_checks._qa_debug_context(name, design, failed, fixtures, {})
            value.update(workspace_inputs={k: v for k, v in files.items() if k != name},
                         instruction="前端已实现，读取副本中的实际页面和脚本，使用 playwright.sync_api 和真实 Chromium "
                                     "在本机回环地址执行交互和布局断言，保留已有断言，不模拟浏览器。")
            return value
        key = gate.fingerprint(["ui", name, files, doc])
        patched = review(name, code, doc, targets, engine.provider, fixtures, Progress(engine, rid, key),
                         context, lambda _: None, report, engine, rid, browser=True)
        if patched != code:
            changed[name] = patched
    if changed:
        if root.git("status", "--porcelain"):
            raise ValueError("等待浏览器用例写入时工作区发生变化")
        root.write_files([dict(path=k, content=v) for k, v in changed.items()], list(changed), source="independent_qa")
        root.git("add", "--", *changed)
        root.git("commit", "-m", "Complete deferred browser acceptance tests", "--", *changed)
        for path, code in changed.items():
            options["baseline"]["files"][path] = acceptance.fingerprint(code)
        options["acceptance_digest"] = acceptance.fingerprint([options["acceptance_digest"], options["baseline"]["files"]])
    options["browser_checks"] = options.pop("deferred_ui")
    engine.emit(rid, "qa.browser_ready", dict(files=list(options["browser_checks"]), status="pending_execution"))
