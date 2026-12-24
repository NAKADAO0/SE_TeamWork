"""Versioned, project-owned interface definitions and consumer diagnostics."""

import hashlib
import json
import re
from urllib.parse import urlsplit

from ..sandbox import resolve_file


def _expand(node, root, seen=()):
    """Only local JSON pointers are allowed, never network or filesystem references."""
    if isinstance(node, list):
        return [_expand(v, root, seen) for v in node]
    if not isinstance(node, dict):
        return node
    if "$dynamicRef" in node or "$recursiveRef" in node:
        raise ValueError("不支持动态引用")
    if "$ref" in node:
        ref = node["$ref"]
        if not ref.startswith("#/") or ref in seen:
            raise ValueError("只允许无环文档内引用")
        target = root
        for part in ref[2:].split("/"):
            target = target[part.replace("~1", "/").replace("~0", "~")]
        return {
            **_expand(target, root, (*seen, ref)),
            **_expand({k: v for k, v in node.items() if k != "$ref"}, root, seen),
        }
    return {k: _expand(v, root, seen) for k, v in node.items()}


def _validate(schema, value):
    from jsonschema import Draft202012Validator

    Draft202012Validator.check_schema(schema)
    error = next(Draft202012Validator(schema).iter_errors(value), None)
    if error:
        raise ValueError(f"{error.json_path} 不满足 {error.validator} {error.validator_value}")


class Registry:
    def __init__(self, plan, root):
        self.root = root
        self.manifest = {}
        self.documents = {}
        self.raw = {}
        for contract in plan.get("contracts", []):
            key = contract["id"]
            components = plan["components"]
            (provider,) = [c["id"] for c in components if key in c.get("provides", [])]
            consumers = sorted(c["id"] for c in components if key in c.get("consumes", []))
            text = resolve_file(root, contract["source"]).read_text("utf8")
            self.raw[key] = text
            self.manifest[key] = dict(
                contract,
                provider=provider,
                consumers=consumers,
                sha256=hashlib.sha256(text.encode()).hexdigest(),
            )
            if not text.strip():
                raise ValueError("契约为空 " + key)
            kind = contract["kind"]
            if kind in ("openapi", "event", "state", "jsonschema"):
                import yaml

                doc = yaml.safe_load(text)
                if not isinstance(doc, dict):
                    raise ValueError("无效契约 " + key)
                if kind == "openapi" and not (doc.get("openapi") and doc.get("paths")):
                    raise ValueError("无效 OpenAPI " + key)
                if kind == "state" and not doc.get("transitions"):
                    raise ValueError("缺少状态表 " + key)
                self.documents[key] = _expand(doc, doc)

    def assert_frozen(self, expected=None):
        if expected is not None and expected != self.manifest:
            raise ValueError("契约内容、版本或依赖关系变化，请重新冻结")
        for key, meta in self.manifest.items():
            if resolve_file(self.root, meta["source"]).read_text("utf8") != self.raw[key]:
                raise ValueError(self.impact(key) + " 定义发生变化")

    def impact(self, key):
        m = self.manifest[key]
        return f"{key}@{m['version']} 提供方 {m['provider']} 受影响消费者 {', '.join(m['consumers']) or '无'}"

    def context(self, components, budget):
        exact = {
            k: dict(m, content=self.raw[k])
            for k, m in self.manifest.items()
            if set(components).intersection([m["provider"], *m["consumers"]])
        }
        if exact and len(json.dumps(exact, ensure_ascii=False).encode()) > budget:
            raise ValueError("必读契约超出预算，请拆分工作包或增加上下文预算")
        return exact

    def http(self, key, target, method, path, status, body, response):
        try:
            if self.manifest[key]["provider"] != target or self.manifest[key]["kind"] != "openapi":
                raise ValueError("请求目标与接口提供方不一致")
            paths = self.documents[key]["paths"]
            route = urlsplit(path).path
            if route not in paths:
                matches = [
                    p
                    for p in paths
                    if re.fullmatch(
                        "/".join(
                            "[^/]+" if part.startswith("{") and part.endswith("}") else re.escape(part)
                            for part in p.split("/")
                        ),
                        route,
                    )
                ]
                if len(matches) != 1:
                    raise ValueError("路径无法唯一匹配 " + route)
                route = matches[0]
            operation = paths[route][method.lower()]
            request = operation.get("requestBody", {})
            # Negative input-validation tests (400/422) intentionally send invalid or empty bodies;
            # still enforce that the response status and response body match the declared contract.
            if int(status) not in (400, 422):
                if request.get("required") and body is None:
                    raise ValueError("缺少请求体")
                if body is not None and request:
                    _validate(request["content"]["application/json"]["schema"], body)
            responses = operation["responses"]
            result = responses.get(str(status), responses.get(status, responses.get("default")))
            if result is None:
                raise ValueError("未声明响应状态 " + str(status))
            if "content" in result:
                _validate(result["content"]["application/json"]["schema"], response)
            elif response is not None:
                raise ValueError("缺少响应 schema")
        except (ValueError, KeyError, TypeError) as exc:
            raise ValueError(self.impact(key) + " " + str(exc)) from exc

    def event(self, key, value):
        if self.manifest[key]["kind"] not in ("event", "jsonschema"):
            raise ValueError("需要事件 schema")
        try:
            _validate(self.documents[key], value)
        except ValueError as exc:
            raise ValueError(self.impact(key) + " " + str(exc)) from exc

    def transition(self, key, before, after):
        if (
            self.manifest[key]["kind"] != "state"
            or [before, after] not in self.documents[key]["transitions"]
        ):
            raise ValueError(self.impact(key) + f" 非法状态转换 {before} → {after}")
