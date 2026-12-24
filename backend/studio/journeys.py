"""Isolated role sessions and assertions over explicitly declared targets."""

import json
import os
import re
import time
from contextlib import ExitStack
from pathlib import Path

import httpx


def pointer(obj, path):
    for key in path.split(".") if path else ():
        obj = obj[int(key)] if isinstance(obj, list) else obj[key]
    return obj


def substitute(data, values):
    if isinstance(data, list):
        return [substitute(x, values) for x in data]
    if isinstance(data, dict):
        return {k: substitute(v, values) for k, v in data.items()}
    if not isinstance(data, str):
        return data

    def lookup(match):
        key = match[1]
        if key not in values:
            raise ValueError("未提取的场景变量 " + key)
        return values[key]

    pattern = r"\{([a-zA-Z_][a-zA-Z_0-9]*)\}"
    match = re.fullmatch(pattern, data)
    return lookup(match) if match else re.sub(pattern, lambda m: str(lookup(m)), data)


def adapter(check):
    # Installed by the operator. The project cannot supply an executable path.
    kind = check["driver"]
    mode = check.get("mode") or "local"
    if kind == "device" or (kind == "external" and mode in ("test", "live")):
        if mode not in ("local", "test", "live", "mock"):
            return None
        path = os.getenv(f"STUDIO_{kind.upper()}_{mode.upper()}_DRIVER", "")
        if Path(path).is_absolute() and Path(path).is_file():
            return path
    return None


def run(spec, check, urls, lease, registry, resources):
    targets = {k: urls[k] for k in check["targets"]}
    mode = check.get("mode") or "local"
    if check["driver"] == "device" or (check["driver"] == "external" and mode != "mock"):
        command = adapter(check)
        if not command:
            raise ValueError("缺少受信任的客户端或外部服务驱动")
        data = lease.path / ("driver-" + os.urandom(8).hex() + ".json")
        data.write_text(json.dumps(dict(check=check, steps=spec, targets=targets)), encoding="utf8")
        reply = json.loads(lease.run([command, str(data)], lease.path, {}).strip().splitlines()[-1])
        if (
            reply.get("mode") != mode
            or reply.get("check_id") != check["check_id"]
            or reply.get("passed") is not True
            or not reply.get("evidence")
        ):
            raise ValueError("驱动证据缺失或模式不符")
        if set(check.get("contracts", [])) - set(reply.get("contracts", [])):
            raise ValueError("驱动未提供所要求的契约验证证据")
        return lease.redact(json.dumps(reply["evidence"], ensure_ascii=False))

    if isinstance(spec, list):
        spec = {"steps": spec}
    steps = spec["steps"]
    if not isinstance(steps, list) or not steps:
        raise ValueError("场景步骤为空")
    values, clients, events = {}, {}, {}
    clock = 0
    results = []
    verified = set()
    with ExitStack() as stack:

        def step(raw):
            nonlocal clock
            item = substitute(raw, values)
            op = item.get("op", "http")
            if item.get("contract") and item["contract"] not in check.get("contracts", []):
                raise ValueError("步骤引用了场景未声明的契约")
            deadline = time.monotonic() + min(float(item.get("timeout", lease.timeout)), lease.timeout)
            lease.check(deadline)
            if op == "clock":
                if mode != "mock" or item["advance"] < 0:
                    raise ValueError("仅模拟环境支持虚拟时间")
                clock += item["advance"]
                return
            if op == "subscribe":
                import redis

                resource = item["resource"]
                url = resources[resource]
                if not url.startswith("redis://") or resource not in check.get("resources", []):
                    raise ValueError("未授权事件资源")
                client = stack.enter_context(redis.Redis.from_url(url, socket_timeout=2))
                stream = stack.enter_context(client.pubsub())
                stream.subscribe(item["channel"])
                if not stream.get_message(timeout=2):
                    raise ValueError("订阅未就绪")
                events[item["id"]] = stream
                return
            if op == "event":
                while True:
                    lease.check(deadline)
                    msg = events[item["id"]].get_message(timeout=0.15)
                    if msg and msg["type"] == "message":
                        try:
                            value = json.loads(msg["data"])
                        except json.JSONDecodeError as exc:
                            raise ValueError(
                                registry.impact(item["contract"]) + " 消息不是有效 JSON"
                            ) from exc
                        break
                registry.event(item["contract"], value)
                verified.add(item["contract"])
                results.append(dict(event=item["id"]))
            elif op == "transition":
                registry.transition(item["contract"], item["before"], item["after"])
                verified.add(item["contract"])
                results.append(dict(transition=item["contract"]))
                return
            elif op in ("http", "callback"):
                role = item.get("role", "default")
                target = item["target"]
                path = item["path"]
                if not path.startswith("/") or path.startswith("//") or "\\" in path:
                    raise ValueError("无效 HTTP 路径")
                if op == "callback" and mode != "mock":
                    raise ValueError("仅 mock 驱动可以模拟回调")
                key = (target, role)
                if key not in clients:
                    clients[key] = stack.enter_context(
                        httpx.Client(trust_env=False, follow_redirects=False)
                    )
                method = item.get("method", "POST" if op == "callback" else "GET").upper()
                headers = dict(item.get("headers", {}))
                if mode == "mock":
                    headers["X-WF-Time"] = str(clock)
                for _ in range(int(item.get("repeat", 1))):
                    lease.check(deadline)
                    response = clients[key].request(
                        method,
                        targets[target] + path,
                        json=item.get("json"),
                        headers=headers,
                        timeout=max(0.01, deadline - time.monotonic()),
                    )
                    if response.status_code != item["status"]:
                        raise ValueError(
                            f"{target} {path} 预期 {item['status']} 实际 {response.status_code}"
                        )
                    value = (
                        response.json()
                        if response.content
                        and any(k in item for k in ("contract", "extract", "expect", "assert"))
                        else None
                    )
                    if item.get("contract"):
                        registry.http(
                            item["contract"],
                            target,
                            method,
                            path,
                            response.status_code,
                            item.get("json"),
                            value,
                        )
                        verified.add(item["contract"])
                    results.append(
                        dict(target=target, role=role, method=method, status=response.status_code)
                    )
            else:
                raise ValueError("未注册步骤 " + op)
            if "expect" in item and item["expect"] != value:
                raise ValueError("响应值不符")
            for name, expected in item.get("assert", {}).items():
                try:
                    actual = pointer(value, name)
                except (KeyError, IndexError, TypeError, ValueError) as exc:
                    raise ValueError(f"断言路径不存在 {name}（实际响应 keys={list(value.keys()) if isinstance(value, dict) else type(value).__name__}）") from exc
                if actual != expected:
                    raise ValueError(f"断言失败 {name}：预期 {expected!r} 实际 {actual!r}")
            if "expect" in item or "assert" in item:
                results[-1]["verified_fields"] = list(item.get("assert", {})) or (
                    list(item["expect"]) if isinstance(item.get("expect"), dict) else ["$"]
                )
            for name, field in item.get("extract", {}).items():
                values[name] = pointer(value, field)

        try:
            for action in steps:
                if action.get("repeat", 1) not in range(1, 51):
                    raise ValueError("重复次数超限")
                step(action)
            if not results:
                raise ValueError("场景缺少断言")
            if set(check.get("contracts", [])) - verified:
                raise ValueError("场景没有覆盖声明的契约")
            return dict(steps=results.copy(), contracts=sorted(verified), mode=mode)
        finally:
            for action in spec.get("cleanup", []):
                step(action)
