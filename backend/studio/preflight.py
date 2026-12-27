"""Checks shared by the generation, acceptance and recovery stages."""
import ast
import hashlib
import json
import re


def service_contracts(design):
    paths = {r["path"] for r in design.get("repo_layout", [])}
    if not {"app/routes.py", "app/services.py"} <= paths:
        return {}
    contracts = {}
    for api in design.get("api_contracts", []):
        schema = api.get("response_schema")
        if api.get("method") != "POST" or not isinstance(schema, dict) or len(schema) < 2:
            continue
        if not all(re.fullmatch("[a-z][a-z_0-9]*", key) and
                   (str(value).lower().startswith("object") or
                    (isinstance(value, dict) and value.get("type") == "object") or
                    re.match(r"^[^，,。]{0,20}对象", str(value)))
                   and not re.search(r"列表|数组|array|list\[",str(value),re.I) for key,value in schema.items()):
            continue
        primary = next(iter(schema))
        path = api["path"].rstrip("/")
        if path.endswith("/" + primary + "s"):
            verb = "create"
        elif re.search("/" + primary + r"s/\{[^/]+\}/[a-z_]+$", path):
            verb = path.split("/")[-1]
        else:
            continue
        contracts[verb+"_"+primary] = list(schema)
    return contracts


def contract_note(contracts):
    return ("跨工作包服务契约。app/services.py 必须在写事务内返回有类型注解的 tuple，每个位置为单个对象，"
            "app/routes.py 必须按以下字段顺序解包对应服务调用。禁止另行查询快照。"
            + json.dumps(contracts, ensure_ascii=False))


def check_contracts(contracts, path, source):
    if not contracts or path not in ("app/services.py", "app/routes.py"):
        return []
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        return [str(exc)]
    errors = []
    for method, fields in contracts.items():
        message = f"{path}: {method} 应按顺序返回并解包单个对象 {fields}"
        if path == "app/services.py":
            fn = next((n for n in tree.body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef))
                       and n.name == method), None)
            ann = fn and fn.returns
            if not (isinstance(ann,ast.Subscript) and ast.unparse(ann.value).split(".")[-1] in ("tuple","Tuple")
                    and isinstance(ann.slice,ast.Tuple) and len(ann.slice.elts) == len(fields)):
                errors.append(message)
                continue
            types = [ast.unparse(t).split(".")[-1].lower().replace("_","") for t in ann.slice.elts]
            if any(isinstance(t,ast.Subscript) or not name.startswith(field.replace("_",""))
                   for t,name,field in zip(ann.slice.elts,types,fields)):
                errors.append(message)
        else:
            calls = []
            for node in ast.walk(tree):
                if not isinstance(node,ast.Assign):
                    continue
                call = node.value
                if isinstance(call,ast.Await):
                    call = call.value
                if not isinstance(call,ast.Call):
                    continue
                func = ast.unparse(call.func)
                if func == "call_service" and call.args:
                    func = ast.unparse(call.args[0])
                if func in (method,"services."+method):
                    calls.append(node.targets[0])
            if not calls or any(not isinstance(t,ast.Tuple) or
                                [ast.unparse(v) for v in t.elts] != fields for t in calls):
                errors.append(message)
    return errors


def failure_key(commit, baseline, diff, result):
    stdout = result.get("stdout") or ""
    details = [line for line in stdout.splitlines() if line.startswith(("FAILED ", "ERROR ", "E   "))]
    message = "\n".join(details) or ((result.get("stderr") or "") + "\n" + stdout)
    stable = re.sub(r"0x[0-9a-fA-F]+|\b\d+(?:\.\d+)?\s*(?:ms|seconds?|s)\b", "#", message)
    stable = re.sub(r"127\.0\.0\.1:\d+", "127.0.0.1:#", stable)
    return hashlib.sha256(json.dumps([commit,baseline,diff,stable.strip()],sort_keys=True,
                                     default=str).encode()).hexdigest()
